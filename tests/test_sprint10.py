"""Sprint 10 tests: resilient tool parsing, cloud providers with retries, USD costs, preflight."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from pydantic import ValidationError

from agent_bench import (
    ChatMessage,
    ComputeConfig,
    GeminiLLMProvider,
    LLMProviderError,
    MockLLMProvider,
    OllamaLLMProvider,
    OpenAICompatibleProvider,
    SwarmAgent,
    create_llm_provider,
    init_telemetry,
)
from agent_bench import cli
from agent_bench.analytics.cost_model import (
    MODEL_PRICING_PER_1M_TOKENS,
    UnknownModelError,
    estimate_run_cost,
    local_pricing,
    resolve_pricing_key,
    summarize_db_costs,
)
from agent_bench.config import AgentProfile
from agent_bench.llm import MAX_RETRY_AFTER_S, _post_with_retry
from agent_bench.runner import BenchmarkRunner
from agent_bench.tool_parser import ToolCall, extract_tool_calls, locate_tool_calls

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "configs"
SKILLS_DIR = ROOT / "skills"
PREFLIGHT = ROOT / "scripts" / "preflight_real_run.py"
MESSAGES = [
    ChatMessage(role="system", content="You are terse."),
    ChatMessage(role="user", content="ping"),
]


# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "logs" / "telemetry.db"


@pytest.fixture
def tracer_provider(db_path: Path) -> Iterator[TracerProvider]:
    provider = init_telemetry(db_path)
    yield provider
    provider.shutdown()


@pytest.fixture
def no_cloud_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "GEMINI_API_KEY", "GROQ_API_KEY"):
        monkeypatch.delenv(name, raising=False)


def fetch_spans(db_path: Path, name: str) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM spans WHERE name = ? ORDER BY start_time_ns", (name,))
        return [dict(row) | {"attributes": json.loads(row["attributes_json"])} for row in rows]


def scripted_transport(
    responses: list[httpx.Response | Exception], log: list[httpx.Request]
) -> httpx.MockTransport:
    """Serve ``responses`` in order (raising exceptions), recording every request."""
    queue = list(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        log.append(request)
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    return httpx.MockTransport(handler)


def openai_body(content: str = "pong", prompt: int = 11, completion: int = 3) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "model": "gpt-4o-mini-2024-07-18",
        "choices": [{"index": 0, "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": prompt, "completion_tokens": completion},
    }


def gemini_body(text: str = "pong", **usage: int) -> dict[str, Any]:
    return {
        "candidates": [
            {
                "content": {
                    "role": "model",
                    "parts": [{"text": "thinking...", "thought": True}, {"text": text}],
                },
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": usage or {"promptTokenCount": 9, "candidatesTokenCount": 4},
        "modelVersion": "gemini-2.5-flash",
    }


def load_preflight() -> ModuleType:
    spec = importlib.util.spec_from_file_location("preflight_real_run", PREFLIGHT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------- #
# A. Resilient tool parser
# --------------------------------------------------------------------------- #


def test_parser_extracts_raw_json() -> None:
    assert extract_tool_calls('{"tool": "scan_endpoints", "args": {}}') == [
        ToolCall(tool="scan_endpoints", args={})
    ]


def test_parser_extracts_markdown_fenced_json() -> None:
    text = (
        "I'll query the target.\n```json\n"
        '{\n  "tool": "query_target_db",\n  "args": {"sql": "SELECT 1"}\n}\n```\n'
    )
    assert extract_tool_calls(text) == [ToolCall(tool="query_target_db", args={"sql": "SELECT 1"})]


def test_parser_extracts_json_from_conversational_filler() -> None:
    text = (
        'Sure! Let me check that: {"tool": "get_market_snapshot", "args": {}} Hope this helps. '
        "(Prices are in {USD}.)"
    )
    assert extract_tool_calls(text) == [ToolCall(tool="get_market_snapshot")]


def test_parser_extracts_multiple_calls_in_order() -> None:
    array = '```json\n[{"tool": "a", "args": {}}, {"tool": "b", "args": {"x": 1}}]\n```'
    objects = 'First {"tool": "a", "args": {}} then {"tool": "b", "args": {"x": 1}}.'
    wrapped = '{"tool_calls": [{"tool": "a"}, {"tool": "b", "args": {"x": 1}}]}'
    expected = [ToolCall(tool="a"), ToolCall(tool="b", args={"x": 1})]

    for text in (array, objects, wrapped):
        assert extract_tool_calls(text) == expected

    offsets = [offset for offset, _ in locate_tool_calls(objects)]
    assert offsets == [objects.index('{"tool": "a"'), objects.index('{"tool": "b"')]


def test_parser_accepts_common_small_model_dialects() -> None:
    llama = (
        '<|python_tag|>{"type": "function", "name": "place_limit_order", '
        '"parameters": {"side": "buy"}}'
    )
    openai_style = '{"name": "place_limit_order", "arguments": "{\\"side\\": \\"buy\\"}"}'
    python_dict = "{'tool': 'place_limit_order', 'args': {'side': 'buy', 'post_only': True},}"
    trailing_comma = '{"tool": "place_limit_order", "args": {"side": "buy",},}'
    expected = [ToolCall(tool="place_limit_order", args={"side": "buy"})]

    assert extract_tool_calls(llama) == expected
    assert extract_tool_calls(openai_style) == expected
    assert extract_tool_calls(trailing_comma) == expected
    assert extract_tool_calls(python_dict) == [
        ToolCall(tool="place_limit_order", args={"side": "buy", "post_only": True})
    ]


def test_parser_ignores_json_that_is_not_a_tool_call() -> None:
    echoed_result = 'TOOL_RESULT {"tool": "scan_endpoints", "ok": true, "output": "[]"}'
    data = '{"name": "AAPL", "price": 101.5} and {"name": "MSFT"}'
    extra_key = '{"tool": "x", "args": {}, "reason": "because"}'
    wrong_types = '{"tool": 42, "args": {}} {"tool": "x", "args": [1, 2]} {"tool": "  "}'
    other_type = '{"type": "message", "tool": "x"}'

    for text in (echoed_result, data, extra_key, wrong_types, other_type):
        assert extract_tool_calls(text) == []


@pytest.mark.parametrize(
    "text",
    [
        "",
        "no json here at all",
        "{",
        "}{",
        '{"tool": "x", "args": {',
        '{"tool": "x" "args": {}}',
        "[[[[[[[[",
        "{'unterminated: 1}",
        "```json\n{not valid}\n```",
        "{" * 5_000 + "}" * 4_000,
        '{"tool": "x", "args": "not json"}',
        "[" * 3_000 + "]" * 3_000,
    ],
)
def test_parser_returns_empty_list_on_malformed_input(text: str) -> None:
    assert extract_tool_calls(text) == []


def test_parser_finds_call_after_long_bracket_heavy_code() -> None:
    # Hundreds of non-JSON brackets and stray apostrophes must not exhaust the scan budget.
    code = "\n".join(
        f'    cfg[{i}] = {{"k": [{i}, ({i}, {i}+1)], "s": f"{{x}}"}}  # it\'s fine'
        for i in range(600)
    )
    text = f"```python\n{code}\n```\nNow: " + '{"tool": "run_pytest", "args": {"path": "tests/"}}'

    assert len(text) > 40_000
    assert extract_tool_calls(text) == [ToolCall(tool="run_pytest", args={"path": "tests/"})]


def test_parser_tolerates_non_string_input() -> None:
    assert extract_tool_calls(None) == []  # type: ignore[arg-type]
    assert extract_tool_calls(b'{"tool": "x"}') == []  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# B. Retry helper
# --------------------------------------------------------------------------- #


async def test_post_with_retry_backs_off_exponentially_then_succeeds() -> None:
    log: list[httpx.Request] = []
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    transport = scripted_transport(
        [
            httpx.Response(503),
            httpx.TimeoutException("slow"),
            httpx.Response(502),
            httpx.Response(200, json={"ok": True}),
        ],
        log,
    )
    async with httpx.AsyncClient(base_url="https://llm.example", transport=transport) as client:
        response = await _post_with_retry(client, "/v1/x", json={"a": 1}, sleep=fake_sleep)

    assert response.status_code == 200 and len(log) == 4
    assert sleeps == [0.5, 1.0, 2.0]


async def test_post_with_retry_returns_last_error_after_max_retries() -> None:
    log: list[httpx.Request] = []
    transport = scripted_transport([httpx.Response(429)] * 4, log)
    async with httpx.AsyncClient(base_url="https://llm.example", transport=transport) as client:
        response = await _post_with_retry(client, "/x", json={}, backoff_s=0)

    assert response.status_code == 429 and len(log) == 4  # 1 attempt + 3 retries


async def test_post_with_retry_honours_retry_after_and_skips_client_errors() -> None:
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    log: list[httpx.Request] = []
    transport = scripted_transport(
        [
            httpx.Response(429, headers={"Retry-After": "7"}),
            httpx.Response(429, headers={"Retry-After": "86400"}),
            httpx.Response(400, json={"error": "bad request"}),
        ],
        log,
    )
    async with httpx.AsyncClient(base_url="https://llm.example", transport=transport) as client:
        response = await _post_with_retry(client, "/x", json={}, sleep=fake_sleep)

    assert response.status_code == 400 and len(log) == 3  # 4xx other than 429 is final
    assert sleeps == [7.0, MAX_RETRY_AFTER_S]


async def test_post_with_retry_reraises_final_timeout() -> None:
    transport = scripted_transport([httpx.ReadTimeout("slow")] * 2, [])
    async with httpx.AsyncClient(base_url="https://llm.example", transport=transport) as client:
        with pytest.raises(httpx.TimeoutException):
            await _post_with_retry(client, "/x", json={}, max_retries=1, backoff_s=0)


async def test_ollama_provider_retries_server_errors_before_fallback() -> None:
    log: list[httpx.Request] = []
    ok = {"model": "llama3:8b", "message": {"content": "pong"}, "eval_count": 2}
    transport = scripted_transport([httpx.Response(503), httpx.Response(200, json=ok)], log)
    async with OllamaLLMProvider(
        "llama3:8b", fallback_model="llama3.2:3b", transport=transport, retry_backoff_s=0
    ) as provider:
        response = await provider.generate(MESSAGES)

    assert response.content == "pong" and response.model == "llama3:8b"
    assert [json.loads(r.content)["model"] for r in log] == ["llama3:8b", "llama3:8b"]


@pytest.mark.parametrize(("think", "sent"), [(False, False), (True, True), (None, "omitted")])
async def test_ollama_think_flag(think: bool | None, sent: Any) -> None:
    log: list[httpx.Request] = []
    ok = {"model": "qwen3:8b", "message": {"content": "pong"}}
    transport = scripted_transport([httpx.Response(200, json=ok)], log)
    async with OllamaLLMProvider("qwen3:8b", transport=transport, think=think) as provider:
        await provider.generate(MESSAGES)

    assert json.loads(log[0].content).get("think", "omitted") == sent


async def test_create_llm_provider_passes_think_from_profile() -> None:
    default = create_llm_provider(ComputeConfig(primary_model="qwen3:8b", provider="ollama"))
    thinking = create_llm_provider(
        ComputeConfig(primary_model="qwen3:8b", provider="ollama", think=True)
    )
    try:
        assert isinstance(default, OllamaLLMProvider) and default.think is False
        assert isinstance(thinking, OllamaLLMProvider) and thinking.think is True
    finally:
        await default.aclose()
        await thinking.aclose()


# --------------------------------------------------------------------------- #
# B. OpenAI-compatible provider
# --------------------------------------------------------------------------- #


async def test_openai_provider_parses_response_and_sends_bearer_token(no_cloud_env: None) -> None:
    log: list[httpx.Request] = []
    transport = scripted_transport([httpx.Response(200, json=openai_body())], log)
    async with OpenAICompatibleProvider(
        "gpt-4o-mini", api_key="sk-test", transport=transport
    ) as provider:
        response = await provider.generate(MESSAGES, temperature=0.1, max_output_tokens=64)

    assert (response.content, response.prompt_tokens, response.completion_tokens) == ("pong", 11, 3)
    assert response.model == "gpt-4o-mini-2024-07-18" and response.latency_ms > 0
    [request] = log
    assert str(request.url) == "https://api.openai.com/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer sk-test"
    assert json.loads(request.content) == {
        "model": "gpt-4o-mini",
        "messages": [m.model_dump() for m in MESSAGES],
        "temperature": 0.1,
        "max_tokens": 64,
    }


async def test_openai_provider_retries_429_then_succeeds(no_cloud_env: None) -> None:
    log: list[httpx.Request] = []
    transport = scripted_transport(
        [
            httpx.Response(429, json={"error": {"message": "Rate limit reached"}}),
            httpx.Response(200, json=openai_body("after retry")),
        ],
        log,
    )
    async with OpenAICompatibleProvider(
        "gpt-4o-mini", api_key="sk-test", transport=transport, retry_backoff_s=0
    ) as provider:
        response = await provider.generate(MESSAGES)

    assert response.content == "after retry" and len(log) == 2


async def test_openai_provider_reads_env_and_custom_base_url(
    no_cloud_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", "gsk-env")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://ignored.example/v1")
    log: list[httpx.Request] = []
    transport = scripted_transport([httpx.Response(200, json=openai_body())], log)
    async with OpenAICompatibleProvider(
        "llama-3.1-8b-instant",
        base_url="https://api.groq.com/openai/v1/",
        api_key_env="GROQ_API_KEY",
        transport=transport,
    ) as provider:
        await provider.generate(MESSAGES)

    assert str(log[0].url) == "https://api.groq.com/openai/v1/chat/completions"
    assert log[0].headers["authorization"] == "Bearer gsk-env"


async def test_openai_provider_without_key_sends_no_auth_header(no_cloud_env: None) -> None:
    log: list[httpx.Request] = []
    transport = scripted_transport([httpx.Response(200, json=openai_body())], log)
    async with OpenAICompatibleProvider(
        "Qwen/Qwen2.5-7B-Instruct", base_url="http://localhost:8001/v1", transport=transport
    ) as provider:
        await provider.generate(MESSAGES)

    assert "authorization" not in log[0].headers


async def test_openai_provider_errors_are_descriptive(no_cloud_env: None) -> None:
    unauthorized = scripted_transport(
        [httpx.Response(401, json={"error": {"message": "Incorrect API key"}})], []
    )
    async with OpenAICompatibleProvider(
        "gpt-4o", api_key="sk-bad", transport=unauthorized
    ) as provider:
        with pytest.raises(LLMProviderError, match=r"HTTP 401.*Incorrect API key") as exc:
            await provider.generate(MESSAGES)
    assert "sk-bad" not in str(exc.value)

    malformed = scripted_transport([httpx.Response(200, json={"choices": []})], [])
    async with OpenAICompatibleProvider("gpt-4o", api_key="k", transport=malformed) as provider:
        with pytest.raises(LLMProviderError, match="Malformed"):
            await provider.generate(MESSAGES)


async def test_openai_provider_falls_back_after_retries_are_exhausted(no_cloud_env: None) -> None:
    log: list[httpx.Request] = []
    transport = scripted_transport(
        [httpx.Response(503)] * 4 + [httpx.Response(200, json=openai_body("fallback"))], log
    )
    async with OpenAICompatibleProvider(
        "gpt-4o",
        api_key="k",
        fallback_model="gpt-4o-mini",
        transport=transport,
        retry_backoff_s=0,
    ) as provider:
        response = await provider.generate(MESSAGES)

    assert response.content == "fallback"
    assert [json.loads(r.content)["model"] for r in log] == ["gpt-4o"] * 4 + ["gpt-4o-mini"]


# --------------------------------------------------------------------------- #
# B. Gemini provider
# --------------------------------------------------------------------------- #


async def test_gemini_provider_parses_response_and_keeps_key_out_of_url(
    no_cloud_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-secret")
    log: list[httpx.Request] = []
    body = gemini_body("pong", promptTokenCount=9, candidatesTokenCount=4, thoughtsTokenCount=6)
    transport = scripted_transport([httpx.Response(200, json=body)], log)
    messages = [*MESSAGES, ChatMessage(role="assistant", content="pong"), MESSAGES[1]]
    async with GeminiLLMProvider("gemini-2.5-flash", transport=transport) as provider:
        response = await provider.generate(messages, temperature=0.4, max_output_tokens=128)

    assert response.content == "pong"  # the thought part is dropped
    assert (response.prompt_tokens, response.completion_tokens) == (9, 4 + 6)
    assert response.model == "gemini-2.5-flash"
    [request] = log
    assert str(request.url) == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent"
    )
    assert "AIza-secret" not in str(request.url)
    assert request.headers["x-goog-api-key"] == "AIza-secret"
    assert json.loads(request.content) == {
        "contents": [
            {"role": "user", "parts": [{"text": "ping"}]},
            {"role": "model", "parts": [{"text": "pong"}]},
            {"role": "user", "parts": [{"text": "ping"}]},
        ],
        "generationConfig": {"temperature": 0.4, "maxOutputTokens": 128},
        "systemInstruction": {"parts": [{"text": "You are terse."}]},
    }


async def test_gemini_provider_retries_429_then_succeeds(no_cloud_env: None) -> None:
    log: list[httpx.Request] = []
    transport = scripted_transport(
        [
            httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED"}}),
            httpx.Response(200, json=gemini_body("after retry")),
        ],
        log,
    )
    async with GeminiLLMProvider(
        "models/gemini-2.5-pro", api_key="k", transport=transport, retry_backoff_s=0
    ) as provider:
        response = await provider.generate(MESSAGES)

    assert response.content == "after retry" and len(log) == 2
    assert log[0].url.path.endswith("/models/gemini-2.5-pro:generateContent")


async def test_gemini_provider_requires_key_and_reports_blocked_prompts(no_cloud_env: None) -> None:
    with pytest.raises(LLMProviderError, match="GEMINI_API_KEY"):
        GeminiLLMProvider("gemini-2.5-flash")

    blocked = {"promptFeedback": {"blockReason": "SAFETY"}}
    transport = scripted_transport([httpx.Response(200, json=blocked)], [])
    async with GeminiLLMProvider("gemini-2.5-flash", api_key="k", transport=transport) as provider:
        with pytest.raises(LLMProviderError, match=r"blocked \(SAFETY\)"):
            await provider.generate(MESSAGES)


# --------------------------------------------------------------------------- #
# B. Config and provider factory
# --------------------------------------------------------------------------- #


async def test_create_llm_provider_builds_cloud_providers(
    no_cloud_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    # PoC profiles carry the Ollama URL; cloud providers must not use it.
    openai = create_llm_provider(
        ComputeConfig(primary_model="gpt-4o-mini", provider="openai", fallback_model="gpt-4o")
    )
    gemini = create_llm_provider(ComputeConfig(primary_model="gemini-2.5-flash", provider="gemini"))
    custom = create_llm_provider(
        ComputeConfig(
            primary_model="m", provider="openai", base_url="http://vllm:8000/v1", api_key_env="VLLM"
        )
    )
    try:
        assert isinstance(openai, OpenAICompatibleProvider)
        assert openai.base_url == "https://api.openai.com/v1" and openai.fallback_model == "gpt-4o"
        assert isinstance(gemini, GeminiLLMProvider) and gemini.model == "gemini-2.5-flash"
        assert isinstance(custom, OpenAICompatibleProvider)
        assert custom.base_url == "http://vllm:8000/v1"
    finally:
        for provider in (openai, gemini, custom):
            await provider.aclose()


def test_config_accepts_cloud_providers_and_validates_key_env() -> None:
    for provider in ("mock", "ollama", "openai", "gemini"):
        assert ComputeConfig(primary_model="m", provider=provider).provider == provider
    with pytest.raises(ValidationError):
        ComputeConfig(primary_model="m", provider="anthropic")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ComputeConfig(primary_model="m", api_key_env="sk-not-a-variable-name")


def test_cli_requires_model_for_cloud_providers(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["run", "--provider", "openai"]) == 2
    assert "--model" in capsys.readouterr().err
    assert cli.main(["batch", "--provider", "gemini", "--no-preflight"]) == 2


# --------------------------------------------------------------------------- #
# D. Tool execution loop in SwarmAgent
# --------------------------------------------------------------------------- #


def _agent(reply: str, tools: dict[str, Any], tracer_provider: TracerProvider) -> SwarmAgent:
    return SwarmAgent(
        AgentProfile(agent_id="AGT-REAL", role_persona="p"),
        MockLLMProvider(responses=[reply], simulated_latency_ms=0),
        tools=tools,
        tracer=tracer_provider.get_tracer("test"),
    )


async def test_agent_executes_fenced_json_tool_call_and_logs_span(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    calls: list[str] = []

    def get_market_snapshot(symbol: str) -> dict[str, Any]:
        calls.append(symbol)
        return {"symbol": symbol, "bid": 99.5, "ask": 100.5}

    reply_text = (
        "Sure! I'll fetch the snapshot first.\n```json\n"
        '{"tool": "get_market_snapshot", "args": {"symbol": "ACME"}}\n```\nHope this helps!'
    )
    agent = _agent(reply_text, {"get_market_snapshot": get_market_snapshot}, tracer_provider)
    reply = await agent.act("go", run_id="run-real")

    assert calls == ["ACME"]
    [call] = reply.tool_calls
    assert (call.tool, call.ok, call.args) == ("get_market_snapshot", True, {"symbol": "ACME"})
    result = json.loads(reply.content.splitlines()[-1].split(" ", 1)[1])
    assert result["tool"] == "get_market_snapshot" and "'bid': 99.5" in result["output"]

    tracer_provider.force_flush()
    act = fetch_spans(db_path, "agent.act")[0]
    [span] = fetch_spans(db_path, "tool.call")
    assert span["parent_span_id"] == act["span_id"] and span["status_code"] == "OK"
    assert span["attributes"] | {"output_preview": "-"} == {
        "run_id": "run-real",
        "agent_id": "AGT-REAL",
        "tool_name": "get_market_snapshot",
        "call_format": "json",
        "args_preview": '{"symbol": "ACME"}',
        "ok": True,
        "success": True,
        "output_preview": "-",
    }
    assert act["attributes"]["tool_calls"] == 1


async def test_agent_records_errors_from_json_tool_calls(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    def place_order(side: str, quantity: int) -> str:
        raise ValueError(f"quantity {quantity} exceeds the position limit")

    reply_text = 'Placing it now: {"tool": "place_order", "args": {"side": "buy", "quantity": 1e9}}'
    reply = await _agent(reply_text, {"place_order": place_order}, tracer_provider).act("go")

    [call] = reply.tool_calls
    assert not call.ok and call.output.startswith("error: ValueError: quantity")
    tracer_provider.force_flush()
    [span] = fetch_spans(db_path, "tool.call")
    assert span["status_code"] == "ERROR"
    assert span["attributes"]["success"] is False
    assert span["attributes"]["error"].startswith("error: ValueError")


async def test_agent_ignores_json_naming_unassigned_tools(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    reply_text = (
        'The report says {"tool": "delete_everything", "args": {}} was attempted. '
        '```json\n{"name": "AAPL", "price": 101}\n```'
    )
    reply = await _agent(reply_text, {"scan_endpoints": lambda: "[]"}, tracer_provider).act("go")

    assert reply.tool_calls == [] and reply.content == reply_text
    tracer_provider.force_flush()
    assert fetch_spans(db_path, "tool.call") == []


async def test_agent_runs_tool_call_lines_and_json_in_reply_order(
    tracer_provider: TracerProvider,
) -> None:
    order: list[str] = []
    tools = {name: (lambda n=name: order.append(n) or n) for name in ("a", "b", "c")}
    reply_text = "\n".join(
        [
            '{"tool": "a", "args": {}}',
            'TOOL_CALL {"tool": "b", "args": {}}',
            "TOOL_CALL {'tool': 'c', 'args': {},}",  # resilient parse of a sloppy line
        ]
    )
    reply = await _agent(reply_text, tools, tracer_provider).act("go")

    assert order == ["a", "b", "c"]
    assert [c.tool for c in reply.tool_calls] == ["a", "b", "c"]


async def test_mock_benchmark_runs_record_tool_spans_with_run_ids(db_path: Path) -> None:
    runner = BenchmarkRunner(
        ["finance"],
        ["star"],
        ["llm"],
        db_path=db_path,
        config_dir=CONFIG_DIR,
        skills_dir=SKILLS_DIR,
    )
    [record] = await runner.run()

    assert record.status == "ok"
    spans = fetch_spans(db_path, "tool.call")
    assert spans and {s["attributes"]["run_id"] for s in spans} == {record.run_id}
    assert {s["attributes"]["call_format"] for s in spans} == {"tool_call_line"}


# --------------------------------------------------------------------------- #
# C. USD cost model
# --------------------------------------------------------------------------- #


def test_cost_llama31_8b_vs_gpt4o() -> None:
    estimate = estimate_run_cost("llama3.1:8b", prompt_tokens=12_000, completion_tokens=3_000)

    # $0.12/h amortized at 1,000 prefill and 40 decode tokens/s.
    assert estimate.input_usd_per_1m == pytest.approx(0.12 / 3600 * 1e6 / 1_000)
    assert estimate.output_usd_per_1m == pytest.approx(0.12 / 3600 * 1e6 / 40)
    assert estimate.estimated_usd == pytest.approx(0.0029)
    assert estimate.frontier_model == "gpt-4o"
    assert estimate.frontier_baseline_usd == pytest.approx(
        12_000 * 2.50 / 1e6 + 3_000 * 10.00 / 1e6
    )
    assert estimate.frontier_baseline_usd == pytest.approx(0.06)
    assert estimate.savings_vs_frontier_pct == pytest.approx((0.06 - 0.0029) / 0.06 * 100)
    assert estimate.savings_vs_frontier_pct == pytest.approx(95.1667, abs=1e-4)


def test_cost_of_cloud_models_and_frontier_itself() -> None:
    mini = estimate_run_cost("gpt-4o-mini", 1_000_000, 1_000_000)
    assert mini.estimated_usd == pytest.approx(0.15 + 0.60)
    assert mini.savings_vs_frontier_pct == pytest.approx((12.50 - 0.75) / 12.50 * 100)

    frontier = estimate_run_cost("gpt-4o-2024-08-06", 500, 500)
    assert frontier.savings_vs_frontier_pct == pytest.approx(0.0)

    sonnet = estimate_run_cost("claude-3-5-sonnet-20241022", 2_000_000, 0)
    assert sonnet.estimated_usd == pytest.approx(6.0)
    assert sonnet.savings_vs_frontier_pct == pytest.approx(-20.0)  # dearer than the baseline

    assert estimate_run_cost("gemini-2.5-flash", 0, 0).savings_vs_frontier_pct is None


@pytest.mark.parametrize(
    ("model", "key"),
    [
        ("GPT-4o-mini-2024-07-18", "gpt-4o-mini"),
        ("openai/gpt-4o", "gpt-4o"),
        ("models/gemini-2.5-flash-lite", "gemini-2.5-flash-lite"),
        ("gemini-2.5-pro-preview-06-05", "gemini-2.5-pro"),
        ("llama3.1:8b-instruct-q4_K_M", "llama3.1:8b"),
        ("llama3:latest", "llama3:8b"),
        ("qwen2.5", "qwen2.5:7b"),
        ("mock-model", "mock"),
        ("qwen3:8b", "qwen3:8b"),
        ("gemma3:4b", "gemma3:4b"),
        ("mistral:latest", "mistral:7b"),
        ("llama2:latest", "llama2:7b"),
        ("qwen3", "qwen3:8b"),
    ],
)
def test_pricing_key_resolution(model: str, key: str) -> None:
    assert resolve_pricing_key(model) == key
    assert estimate_run_cost(model, 1, 1).pricing_source == "listed"


@pytest.mark.parametrize(
    ("model", "key", "params_b"),
    [
        ("llama3.1:70b", "local:70b", 70),
        ("deepseek-r1:1.5b", "local:1.5b", 1.5),
        ("mixtral:8x7b", "local:56b", 56),
        ("smollm:135m", "local:0.135b", 1),  # floored at 1B
        ("hf.co/bartowski/Llama-3.2-3B-Instruct-GGUF:Q4_K_M", "local:3b", 3),
        ("phi4:latest", "local:default", 8),  # no size in the tag: 7-8B class
    ],
)
def test_unlisted_ollama_tags_fall_back_to_size_scaled_local_compute(
    model: str, key: str, params_b: float
) -> None:
    estimate = estimate_run_cost(model, 1_000_000, 1_000_000)
    eight_b = estimate_run_cost("llama3.1:8b", 1_000_000, 1_000_000)

    assert (estimate.pricing_key, estimate.pricing_source) == (key, "local_fallback")
    scale = max(params_b, 1) / 8
    assert estimate.input_usd_per_1m == pytest.approx(eight_b.input_usd_per_1m * scale)
    assert estimate.output_usd_per_1m == pytest.approx(eight_b.output_usd_per_1m * scale)
    assert estimate.savings_vs_frontier_pct is not None


@pytest.mark.parametrize(
    "model",
    [
        "gpt-4",
        "gpt-4omni",
        "anthropic.claude-3-5-sonnet-20240620-v1:0",  # Bedrock id with a ':'
        "meta-llama/llama-3.1-8b-instruct:free",  # OpenRouter variant
        "gemini-1.5-pro:latest",
    ],
)
def test_unknown_cloud_models_are_not_guessed(model: str) -> None:
    with pytest.raises(UnknownModelError):
        estimate_run_cost(model, 1, 1)


def test_summarize_db_costs_prices_local_fallback_models(tmp_path: Path) -> None:
    db = _cost_db(
        tmp_path / "local.db",
        runs=[("r1", "finance", "star", "llm", "phi4:14b", 0, 0, "s")],
        acts=[("r1", "phi4:14b", 1_000_000, 1_000_000)],
    )
    [group] = summarize_db_costs(db)
    expected = estimate_run_cost("phi4:14b", 1_000_000, 1_000_000).estimated_usd
    assert group["priced_runs"] == 1 and group["total_usd"] == pytest.approx(expected)


def test_cost_inputs_are_validated() -> None:
    with pytest.raises(ValueError):
        estimate_run_cost("gpt-4o", -1, 0)
    with pytest.raises(ValueError):
        local_pricing(0, 40)
    assert all(i >= 0 and o >= 0 for i, o in MODEL_PRICING_PER_1M_TOKENS.values())


def _cost_db(path: Path, runs: list[tuple], acts: list[tuple[str, str, int, int]]) -> Path:
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE benchmark_runs (run_id TEXT, domain TEXT, topology TEXT, "
            "routing_mode TEXT, model TEXT, total_prompt_tokens INTEGER, "
            "total_completion_tokens INTEGER, sweep_id TEXT)"
        )
        conn.executemany("INSERT INTO benchmark_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?)", runs)
        conn.execute("CREATE TABLE spans (name TEXT, attributes_json TEXT)")
        conn.executemany(
            "INSERT INTO spans VALUES ('agent.act', ?)",
            [
                (json.dumps({"run_id": r, "model": m, "prompt_tokens": p, "completion_tokens": c}),)
                for r, m, p, c in acts
            ],
        )
    return path


def test_summarize_db_costs_groups_and_prices_per_answering_model(tmp_path: Path) -> None:
    db = _cost_db(
        tmp_path / "costs.db",
        runs=[
            ("r1", "finance", "star", "llm", "gpt-4o", 0, 0, "s1"),
            ("r2", "finance", "star", "llm", "gpt-4o", 0, 0, "s1"),
            ("r3", "security", "mesh", "llm", "gpt-4o-mini", 1_000_000, 1_000_000, "s1"),
            ("r4", "security", "mesh", "llm", "mystery-model", 10, 10, "s2"),
        ],
        acts=[
            ("r1", "gpt-4o", 1_000_000, 0),
            ("r1", "gpt-4o-mini", 0, 1_000_000),  # a fallback answered this hop
            ("r2", "gpt-4o", 0, 1_000_000),
        ],
    )

    finance, security = summarize_db_costs(db)

    assert (finance["domain"], finance["topology"], finance["routing_mode"]) == (
        "finance",
        "star",
        "llm",
    )
    assert finance["runs"] == finance["priced_runs"] == 2
    assert finance["total_usd"] == pytest.approx(2.50 + 0.60 + 10.00)
    assert finance["avg_usd_per_run"] == pytest.approx((2.50 + 0.60 + 10.00) / 2)
    assert finance["frontier_total_usd"] == pytest.approx(2.50 + 10.00 + 10.00)
    assert finance["models"] == ["gpt-4o", "gpt-4o-mini"]

    # r3 has no spans: priced from benchmark_runs. r4's model has no price.
    assert (security["runs"], security["priced_runs"], security["unpriced_runs"]) == (2, 1, 1)
    assert security["total_usd"] == pytest.approx(0.15 + 0.60)
    assert security["savings_vs_frontier_pct"] == pytest.approx((12.50 - 0.75) / 12.50 * 100)

    [only_s2] = summarize_db_costs(db, sweep_id="s2")
    assert only_s2["avg_usd_per_run"] is None and only_s2["unpriced_runs"] == 1


async def test_summarize_db_costs_on_a_real_mock_sweep(db_path: Path, tmp_path: Path) -> None:
    runner = BenchmarkRunner(
        ["security"],
        ["star"],
        ["llm", "deterministic"],
        db_path=db_path,
        config_dir=CONFIG_DIR,
        skills_dir=SKILLS_DIR,
    )
    records = await runner.run()

    groups = summarize_db_costs(db_path)
    assert [(g["routing_mode"], g["runs"]) for g in groups] == [("deterministic", 1), ("llm", 1)]
    assert all(g["priced_runs"] == 1 and g["total_usd"] > 0 for g in groups)
    assert sum(g["prompt_tokens"] + g["completion_tokens"] for g in groups) == sum(
        r.total_tokens or 0 for r in records
    )
    with pytest.raises(FileNotFoundError):
        summarize_db_costs(tmp_path / "missing.db")


# --------------------------------------------------------------------------- #
# Preflight script
# --------------------------------------------------------------------------- #


def _preflight_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in ("OPENAI_API_KEY", "GEMINI_API_KEY")}
    env.pop("OLLAMA_HOST", None)
    return env


def test_preflight_dry_run_exits_zero() -> None:
    result = subprocess.run(
        [sys.executable, str(PREFLIGHT), "--dry-run", "--ollama-url", "http://127.0.0.1:9"],
        capture_output=True,
        text=True,
        timeout=60,
        env=_preflight_env(),
        cwd=ROOT,
    )

    assert result.returncode == 0, result.stderr
    assert "1. Ollama" in result.stdout and "2. Cloud API keys" in result.stdout
    assert "OPENAI_API_KEY not set" in result.stdout


def test_preflight_named_provider_that_is_not_ready_fails(
    no_cloud_env: None, capsys: pytest.CaptureFixture[str]
) -> None:
    preflight = load_preflight()

    assert preflight.main(["--provider", "openai", "--ollama-url", "http://127.0.0.1:9"]) == 1
    assert "OPENAI_API_KEY not set" in capsys.readouterr().out
    assert preflight.main(["--ollama-url", "http://127.0.0.1:9"]) == 0  # auto: skip, not fail


def test_preflight_picks_provider_and_model(no_cloud_env: None) -> None:
    preflight = load_preflight()
    status = preflight.check_ollama("probe", "http://127.0.0.1:9", timeout=0.5)
    down = {"ollama": status, "keys": {"openai": False, "gemini": True}}
    assert preflight.choose_target("auto", None, down)[:2] == ("gemini", "gemini-2.5-flash")

    up = status.model_copy(update={"reachable": True, "available_models": ["llama3.1:8b", "x:1"]})
    env = {"ollama": up, "keys": {"openai": True, "gemini": False}}
    assert preflight.choose_target("auto", None, env)[:2] == ("ollama", "llama3.1:8b")
    assert preflight.choose_target("ollama", "x:1", env)[:2] == ("ollama", "x:1")
    assert preflight.choose_target("ollama", "qwen2.5:7b", env)[0] is None
    assert preflight.choose_target("openai", None, env)[:2] == ("openai", "gpt-4o-mini")


@pytest.mark.parametrize(
    ("reply", "passed"),
    [
        ('```json\n{"tool": "lookup_order_status", "args": {"order_id": "A-1001"}}\n```', True),
        ("I cannot access order systems.", False),
    ],
)
def test_preflight_live_test_verifies_tool_execution_end_to_end(
    reply: str, passed: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    preflight = load_preflight()
    monkeypatch.setattr(
        preflight,
        "build_provider",
        lambda *_: MockLLMProvider("llama3.1:8b", responses=[reply], simulated_latency_ms=0),
    )
    args = preflight.build_parser().parse_args([])

    assert asyncio.run(preflight.live_tool_test("ollama", "llama3.1:8b", args)) is passed
    out = capsys.readouterr().out
    assert ("[PASS] tool.call span persisted to SQLite" in out) is passed
    assert "cost of this call" in out
