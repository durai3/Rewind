"""Sprint 1 tests: config, skills, LLM providers, agent factory, SQLite telemetry."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SpanExportResult
from pydantic import ValidationError

from agent_bench import (
    AgentFactory,
    AgentMessage,
    BaseLLMProvider,
    ChatMessage,
    FrameworkConfig,
    LLMProviderError,
    LLMResponse,
    MockLLMProvider,
    OllamaLLMProvider,
    SkillRegistry,
    SQLiteSpanExporter,
    SwarmAgent,
    TelemetryConfig,
    TokenBudgetExceeded,
    create_llm_provider,
    init_telemetry,
    load_config,
    setup_telemetry,
)
from agent_bench.config import AgentProfile, ComputeConfig

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_CONFIG = ROOT / "configs" / "sample_profile.json"
SKILLS_DIR = ROOT / "skills"


# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


def dns_lookup(host: str) -> str:
    return "10.0.0.1"


def port_inventory(host: str) -> list[int]:
    return [22, 443]


TOOLS = {"dns_lookup": dns_lookup, "port_inventory": port_inventory}


@pytest.fixture
def config() -> FrameworkConfig:
    return load_config(SAMPLE_CONFIG)


@pytest.fixture
def skills() -> SkillRegistry:
    return SkillRegistry(SKILLS_DIR)


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "nested" / "logs" / "telemetry.db"


@pytest.fixture
def tracer_provider(db_path: Path) -> Iterator[TracerProvider]:
    provider = init_telemetry(db_path)
    yield provider
    provider.shutdown()


def fetch_spans(db_path: Path, name: str | None = None) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        sql = "SELECT * FROM spans" + (" WHERE name = ?" if name else "") + " ORDER BY start_time_ns"
        rows = conn.execute(sql, (name,) if name else ()).fetchall()
    return [dict(row) | {"attributes": json.loads(row["attributes_json"])} for row in rows]


def raw_config(**overrides: Any) -> dict[str, Any]:
    data = json.loads(SAMPLE_CONFIG.read_text())
    data.update(overrides)
    return data


class FailingProvider(BaseLLMProvider):
    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float = 0.2,
        max_output_tokens: int = 1024,
    ) -> LLMResponse:
        raise LLMProviderError("model offline")


# --------------------------------------------------------------------------- #
# 1. Configuration
# --------------------------------------------------------------------------- #


def test_sample_config_loads_and_validates(config: FrameworkConfig) -> None:
    assert config.project_id == "agent-bench-sprint1"
    assert config.selected_communication_topology == "star"
    assert config.base_compute_layer.provider == "mock"
    assert config.base_compute_layer.primary_model == "llama3:8b"
    assert config.base_compute_layer.max_token_budget_per_session == 500_000
    assert [p.agent_id for p in config.agent_swarm_factory] == [
        "orchestrator",
        "recon_analyst",
        "report_writer",
    ]
    recon = config.get_agent_profile("recon_analyst")
    assert recon.assigned_skills == ["recon_basic"]
    assert recon.execution_parameters.max_output_tokens == 768
    assert config.telemetry.db_path == "logs/telemetry_metrics.db"


def test_config_defaults_applied() -> None:
    cfg = FrameworkConfig.model_validate(
        {
            "project_id": "p",
            "active_domain_poc": "d",
            "selected_communication_topology": "mesh",
            "base_compute_layer": {"primary_model": "m"},
            "agent_swarm_factory": [{"agent_id": "a", "role_persona": "r"}],
        }
    )
    compute = cfg.base_compute_layer
    assert (compute.provider, compute.base_url, compute.fallback_model) == (
        "mock",
        "http://localhost:11434",
        None,
    )
    agent = cfg.agent_swarm_factory[0]
    assert agent.execution_parameters.temperature == 0.2
    assert agent.execution_parameters.max_output_tokens == 1024
    assert agent.assigned_tools == [] and agent.assigned_skills == []
    assert cfg.telemetry == TelemetryConfig()


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"selected_communication_topology": "ring"}, "selected_communication_topology"),
        ({"unexpected_key": 1}, "unexpected_key"),
        ({"agent_swarm_factory": []}, "agent_swarm_factory"),
        (
            {
                "agent_swarm_factory": [
                    {"agent_id": "dup", "role_persona": "a"},
                    {"agent_id": "dup", "role_persona": "b"},
                ]
            },
            "Duplicate agent_id",
        ),
        (
            {
                "agent_swarm_factory": [
                    {
                        "agent_id": "a",
                        "role_persona": "r",
                        "execution_parameters": {"temperature": 5},
                    }
                ]
            },
            "temperature",
        ),
    ],
)
def test_config_rejects_invalid_profiles(overrides: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        FrameworkConfig.model_validate(raw_config(**overrides))


def test_load_config_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Config file not found"):
        load_config(tmp_path / "nope.json")


def test_get_agent_profile_unknown(config: FrameworkConfig) -> None:
    with pytest.raises(KeyError, match="ghost"):
        config.get_agent_profile("ghost")


# --------------------------------------------------------------------------- #
# 2. Skill registry
# --------------------------------------------------------------------------- #


def test_skill_registry_loads_and_injects_recon_basic(skills: SkillRegistry) -> None:
    content = skills.load("recon_basic")
    assert content.startswith("# Recon Basic")
    # available() lists Agent Skills spec names (hyphens); underscores still resolve.
    assert "recon-basic" in skills.available()

    persona = "You are a defensive security analyst."
    prompt = skills.build_system_prompt(persona, ["recon_basic"])
    assert prompt.startswith(persona)
    assert "## Skill: recon_basic" in prompt
    assert prompt.endswith(content)


def test_skill_prompt_without_skills_is_persona(skills: SkillRegistry) -> None:
    assert skills.build_system_prompt("  Persona.  ", []) == "Persona."


def test_skill_prompt_deduplicates(skills: SkillRegistry) -> None:
    prompt = skills.build_system_prompt("P", ["recon_basic", "recon_basic"])
    assert prompt.count("## Skill: recon_basic") == 1


def test_missing_skill_raises_clear_error(skills: SkillRegistry) -> None:
    with pytest.raises(FileNotFoundError, match="Skill pack 'does_not_exist' not found"):
        skills.load("does_not_exist")


@pytest.mark.parametrize("bad_name", ["../secrets", "a/b", "", ".hidden"])
def test_skill_name_cannot_escape_directory(skills: SkillRegistry, bad_name: str) -> None:
    with pytest.raises(ValueError, match="Invalid skill name"):
        skills.load(bad_name)


def test_skill_cache_and_clear(tmp_path: Path) -> None:
    (tmp_path / "s.md").write_text("v1")
    registry = SkillRegistry(tmp_path)
    assert registry.load("s") == "v1"
    (tmp_path / "s.md").write_text("v2")
    assert registry.load("s") == "v1"
    registry.clear_cache()
    assert registry.load("s") == "v2"


def test_skill_registry_missing_directory(tmp_path: Path) -> None:
    registry = SkillRegistry(tmp_path / "absent")
    assert registry.available() == []
    with pytest.raises(FileNotFoundError, match="Available skills: none"):
        registry.load("x")


# --------------------------------------------------------------------------- #
# 3. LLM providers
# --------------------------------------------------------------------------- #


async def test_mock_provider_is_deterministic() -> None:
    provider = MockLLMProvider("mock-x", simulated_latency_ms=0)
    messages = [
        ChatMessage(role="system", content="be brief"),
        ChatMessage(role="user", content="scan the subnet"),
    ]
    first = await provider.generate(messages)
    second = await provider.generate(messages)
    assert first == second
    assert first.content == "[mock-x] Acknowledged: scan the subnet"
    assert first.prompt_tokens == 5  # "be brief" + "scan the subnet"
    assert first.completion_tokens == 5
    assert first.latency_ms == 0
    assert first.total_tokens == 10
    assert len(provider.calls) == 2


async def test_mock_provider_scripted_responses_and_truncation() -> None:
    provider = MockLLMProvider(simulated_latency_ms=0, responses=["one two three", "four"])
    msgs = [ChatMessage(role="user", content="hi")]
    assert (await provider.generate(msgs, max_output_tokens=2)).content == "one two"
    assert (await provider.generate(msgs)).content == "four"
    assert (await provider.generate(msgs)).content == "one two three"


def test_mock_provider_rejects_negative_latency() -> None:
    with pytest.raises(ValueError):
        MockLLMProvider(simulated_latency_ms=-1)


def ollama_transport(
    handler_log: list[dict[str, Any]], *, fail_models: set[str] = frozenset()
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        handler_log.append({"path": request.url.path, "body": body})
        if body["model"] in fail_models:
            return httpx.Response(404, json={"error": f"model '{body['model']}' not found"})
        return httpx.Response(
            200,
            json={
                "model": body["model"],
                "message": {"role": "assistant", "content": "pong"},
                "done": True,
                "prompt_eval_count": 42,
                "eval_count": 7,
            },
        )

    return httpx.MockTransport(handler)


async def test_ollama_provider_extracts_real_token_metrics() -> None:
    log: list[dict[str, Any]] = []
    async with OllamaLLMProvider("llama3:8b", transport=ollama_transport(log)) as provider:
        response = await provider.generate(
            [ChatMessage(role="user", content="ping")], temperature=0.3, max_output_tokens=64
        )
    assert response.content == "pong"
    assert (response.prompt_tokens, response.completion_tokens) == (42, 7)
    assert response.model == "llama3:8b"
    assert response.latency_ms > 0
    assert log == [
        {
            "path": "/api/chat",
            "body": {
                "model": "llama3:8b",
                "messages": [{"role": "user", "content": "ping"}],
                "stream": False,
                "options": {"temperature": 0.3, "num_predict": 64},
                "think": False,
            },
        }
    ]


async def test_ollama_provider_falls_back_to_secondary_model() -> None:
    log: list[dict[str, Any]] = []
    provider = OllamaLLMProvider(
        "llama3:8b",
        fallback_model="llama3.2:3b",
        transport=ollama_transport(log, fail_models={"llama3:8b"}),
    )
    response = await provider.generate([ChatMessage(role="user", content="ping")])
    await provider.aclose()
    assert response.model == "llama3.2:3b"
    assert [entry["body"]["model"] for entry in log] == ["llama3:8b", "llama3.2:3b"]


async def test_ollama_provider_raises_without_fallback() -> None:
    provider = OllamaLLMProvider(
        "llama3:8b", transport=ollama_transport([], fail_models={"llama3:8b"})
    )
    with pytest.raises(LLMProviderError, match="llama3:8b"):
        await provider.generate([ChatMessage(role="user", content="ping")])
    await provider.aclose()


async def test_ollama_provider_rejects_malformed_payload() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json={"done": True}))
    provider = OllamaLLMProvider("llama3:8b", transport=transport)
    with pytest.raises(LLMProviderError, match="Malformed"):
        await provider.generate([ChatMessage(role="user", content="ping")])
    await provider.aclose()


async def test_ollama_provider_handles_missing_prompt_eval_count() -> None:
    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, json={"message": {"role": "assistant", "content": "ok"}, "eval_count": 3}
        )
    )
    provider = OllamaLLMProvider("llama3:8b", transport=transport)
    response = await provider.generate([ChatMessage(role="user", content="ping")])
    await provider.aclose()
    assert (response.prompt_tokens, response.completion_tokens) == (0, 3)
    assert response.model == "llama3:8b"


async def test_create_llm_provider_selects_backend() -> None:
    mock = create_llm_provider(ComputeConfig(primary_model="m"))
    assert isinstance(mock, MockLLMProvider) and mock.model == "m"

    ollama = create_llm_provider(
        ComputeConfig(primary_model="llama3:8b", fallback_model="f", provider="ollama")
    )
    assert isinstance(ollama, OllamaLLMProvider)
    assert ollama.fallback_model == "f"
    await ollama.aclose()


# --------------------------------------------------------------------------- #
# 4. Agent factory
# --------------------------------------------------------------------------- #


def test_factory_builds_all_agents_from_sample_config(
    config: FrameworkConfig, skills: SkillRegistry, tracer_provider: TracerProvider
) -> None:
    provider = MockLLMProvider(config.base_compute_layer.primary_model)
    agents = AgentFactory(
        config, skills, TOOLS, llm_provider=provider, tracer_provider=tracer_provider
    ).build()

    assert set(agents) == {"orchestrator", "recon_analyst", "report_writer"}
    assert all(isinstance(a, SwarmAgent) for a in agents.values())
    assert all(a.llm_provider is provider for a in agents.values())

    recon = agents["recon_analyst"]
    assert recon.agent_id == "recon_analyst"
    assert recon.profile == config.get_agent_profile("recon_analyst")
    assert recon.tools == TOOLS
    assert recon.system_prompt.startswith(recon.profile.role_persona)
    assert skills.load("recon_basic") in recon.system_prompt

    orchestrator = agents["orchestrator"]
    assert orchestrator.tools == {}
    assert orchestrator.system_prompt == orchestrator.profile.role_persona

    # One budget per build, shared by every agent in the session.
    budgets = {id(a.token_budget) for a in agents.values()}
    assert len(budgets) == 1
    assert recon.token_budget.limit == 500_000


def test_factory_defaults_to_provider_from_config(
    config: FrameworkConfig, skills: SkillRegistry
) -> None:
    factory = AgentFactory(config, skills, TOOLS)
    assert isinstance(factory.llm_provider, MockLLMProvider)
    assert factory.llm_provider.model == "llama3:8b"


def test_factory_rejects_unregistered_tools(
    config: FrameworkConfig, skills: SkillRegistry
) -> None:
    with pytest.raises(ValueError, match=r"recon_analyst.*port_inventory"):
        AgentFactory(config, skills, {"dns_lookup": dns_lookup}).build()


def test_factory_surfaces_missing_skill(config: FrameworkConfig, tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="recon_basic"):
        AgentFactory(config, SkillRegistry(tmp_path), TOOLS).build()


# --------------------------------------------------------------------------- #
# 5. agent.act() + SQLite telemetry
# --------------------------------------------------------------------------- #


async def test_act_returns_message_and_persists_span(
    config: FrameworkConfig,
    skills: SkillRegistry,
    tracer_provider: TracerProvider,
    db_path: Path,
) -> None:
    provider = MockLLMProvider("llama3:8b", simulated_latency_ms=15)
    agents = AgentFactory(
        config, skills, TOOLS, llm_provider=provider, tracer_provider=tracer_provider
    ).build()
    agent = agents["recon_analyst"]

    reply = await agent.act("Enumerate hosts for example.internal", sender_id="orchestrator", run_id="run-001")

    # The returned message is valid and mirrors the provider response.
    assert isinstance(reply, AgentMessage)
    AgentMessage.model_validate(reply.model_dump())
    assert reply.sender_id == "recon_analyst"
    assert reply.recipient_id == "orchestrator"
    assert reply.run_id == "run-001"
    assert reply.model == "llama3:8b"
    assert reply.content == "[llama3:8b] Acknowledged: Enumerate hosts for example.internal"
    expected_prompt_tokens = len(agent.system_prompt.split()) + 4
    assert reply.prompt_tokens == expected_prompt_tokens
    assert reply.completion_tokens == len(reply.content.split())
    assert reply.latency_ms == 15

    # The provider saw the skill-injected system prompt and execution params.
    sent = provider.calls[-1]
    assert sent[0] == ChatMessage(role="system", content=agent.system_prompt)
    assert sent[1] == ChatMessage(role="user", content="Enumerate hosts for example.internal")

    # Exactly one real span row was flushed to SQLite immediately.
    rows = fetch_spans(db_path, "agent.act")
    assert len(rows) == 1
    row = rows[0]
    attrs = row["attributes"]
    assert row["trace_id"] == reply.trace_id and len(row["trace_id"]) == 32
    assert row["span_id"] == reply.span_id and len(row["span_id"]) == 16
    assert row["parent_span_id"] is None
    assert row["status_code"] == "OK"
    assert row["end_time_ns"] > row["start_time_ns"]
    assert row["duration_ms"] == pytest.approx(
        (row["end_time_ns"] - row["start_time_ns"]) / 1e6
    )
    # Span wall-clock covers the (simulated) model latency.
    assert row["duration_ms"] >= reply.latency_ms

    assert attrs["agent_id"] == "recon_analyst"
    assert attrs["sender_id"] == "orchestrator"
    assert attrs["run_id"] == "run-001"
    assert attrs["model"] == "llama3:8b"
    assert attrs["prompt_tokens"] == reply.prompt_tokens
    assert attrs["completion_tokens"] == reply.completion_tokens
    assert attrs["latency_ms"] == reply.latency_ms
    assert attrs["input_preview"] == "Enumerate hosts for example.internal"
    assert attrs["output_preview"] == reply.content

    assert agent.token_budget.used == reply.total_tokens


async def test_act_defaults_and_preview_truncation(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    profile = AgentProfile(agent_id="solo", role_persona="p")
    agent = SwarmAgent(
        profile,
        MockLLMProvider(simulated_latency_ms=0),
        tracer=tracer_provider.get_tracer("test"),
    )
    long_message = "x" * 1000
    reply = await agent.act(long_message)
    assert (reply.recipient_id, reply.run_id) == ("SYSTEM", "default")

    attrs = fetch_spans(db_path, "agent.act")[0]["attributes"]
    assert attrs["sender_id"] == "SYSTEM"
    assert len(attrs["input_preview"]) == 256
    assert attrs["input_preview"].endswith("...")


async def test_act_span_nests_under_parent_span(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    tracer = tracer_provider.get_tracer("test")
    agent = SwarmAgent(
        AgentProfile(agent_id="child", role_persona="p"),
        MockLLMProvider(simulated_latency_ms=0),
        tracer=tracer,
    )
    with tracer.start_as_current_span("topology.round") as parent:
        reply = await agent.act("hello", run_id="r")
    parent_ctx = parent.get_span_context()

    rows = {row["name"]: row for row in fetch_spans(db_path)}
    assert set(rows) == {"topology.round", "agent.act"}
    assert rows["agent.act"]["parent_span_id"] == format(parent_ctx.span_id, "016x")
    assert rows["agent.act"]["trace_id"] == rows["topology.round"]["trace_id"] == reply.trace_id


async def test_act_failure_still_records_error_span(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    agent = SwarmAgent(
        AgentProfile(agent_id="flaky", role_persona="p"),
        FailingProvider("dead-model"),
        tracer=tracer_provider.get_tracer("test"),
    )
    with pytest.raises(LLMProviderError):
        await agent.act("hello", run_id="r-err")

    row = fetch_spans(db_path, "agent.act")[0]
    assert row["status_code"] == "ERROR"
    assert row["attributes"]["agent_id"] == "flaky"
    assert row["attributes"]["model"] == "dead-model"
    assert "prompt_tokens" not in row["attributes"]


async def test_token_budget_blocks_calls_once_exhausted(
    skills: SkillRegistry, tracer_provider: TracerProvider, db_path: Path
) -> None:
    cfg = FrameworkConfig.model_validate(
        raw_config(
            base_compute_layer={"primary_model": "m", "max_token_budget_per_session": 10},
            agent_swarm_factory=[
                {"agent_id": "a", "role_persona": "p"},
                {"agent_id": "b", "role_persona": "p"},
            ],
        )
    )
    agents = AgentFactory(
        cfg,
        skills,
        llm_provider=MockLLMProvider("m", simulated_latency_ms=0),
        tracer_provider=tracer_provider,
    ).build()

    await agents["a"].act("one two three four five six")  # 7 prompt + 8 completion tokens
    assert agents["b"].token_budget.remaining == 0
    with pytest.raises(TokenBudgetExceeded, match="used 15 of 10"):
        await agents["b"].act("hi")

    statuses = [row["status_code"] for row in fetch_spans(db_path, "agent.act")]
    assert statuses == ["OK", "ERROR"]


async def test_agent_without_tracer_uses_global_noop() -> None:
    agent = SwarmAgent(
        AgentProfile(agent_id="untraced", role_persona="p"),
        MockLLMProvider(simulated_latency_ms=0),
    )
    reply = await agent.act("hi")
    assert reply.content.endswith("hi")
    assert repr(agent) == "SwarmAgent(agent_id='untraced', model='mock-model')"


# --------------------------------------------------------------------------- #
# 6. SQLite exporter internals
# --------------------------------------------------------------------------- #


def test_init_telemetry_creates_parent_dirs_and_schema(tmp_path: Path) -> None:
    db = tmp_path / "a" / "b" / "logs" / "telemetry_metrics.db"
    provider = init_telemetry(db)
    try:
        assert db.is_file()
        with closing(sqlite3.connect(db)) as conn:
            columns = [r[1] for r in conn.execute("PRAGMA table_info(spans)")]
        assert columns == [
            "trace_id",
            "span_id",
            "parent_span_id",
            "name",
            "start_time_ns",
            "end_time_ns",
            "duration_ms",
            "status_code",
            "attributes_json",
        ]
    finally:
        provider.shutdown()


def test_exporter_serialises_sequence_attributes(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    with tracer_provider.get_tracer("test").start_as_current_span("seq") as span:
        span.set_attribute("tags", ["a", "b"])
        span.set_attribute("n", 3)
    attrs = fetch_spans(db_path, "seq")[0]["attributes"]
    assert attrs == {"tags": ["a", "b"], "n": 3}


def test_exporter_after_shutdown_reports_failure(tmp_path: Path) -> None:
    exporter = SQLiteSpanExporter(tmp_path / "t.db")
    assert exporter.force_flush() is True
    exporter.shutdown()
    exporter.shutdown()  # idempotent
    assert exporter.export([]) is SpanExportResult.FAILURE


def test_exporter_supports_in_memory_db() -> None:
    exporter = SQLiteSpanExporter(":memory:")
    exporter.shutdown()


def test_setup_telemetry_respects_enabled_flag(tmp_path: Path) -> None:
    assert setup_telemetry(TelemetryConfig(enabled=False, db_path=str(tmp_path / "x.db"))) is None
    assert not (tmp_path / "x.db").exists()

    provider = setup_telemetry(TelemetryConfig(db_path=str(tmp_path / "y.db")))
    assert isinstance(provider, TracerProvider)
    assert (tmp_path / "y.db").is_file()
    provider.shutdown()


def test_exporter_reports_failure_on_sqlite_error(
    tracer_provider: TracerProvider, db_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute("DROP TABLE spans")
        conn.commit()
    with tracer_provider.get_tracer("test").start_as_current_span("lost"):
        pass
    assert "Failed to write 1 span(s)" in caplog.text


def test_init_telemetry_can_register_global_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Patched so the real once-per-process global provider is left untouched.
    registered: list[TracerProvider] = []
    monkeypatch.setattr("agent_bench.telemetry.trace.set_tracer_provider", registered.append)
    provider = init_telemetry(tmp_path / "g.db", set_global=True)
    assert registered == [provider]
    provider.shutdown()


async def test_base_provider_async_context_manager() -> None:
    async with FailingProvider("m") as provider:
        assert provider.model == "m"
