"""Native tool calling: provider request/response shapes, schemas, and the agent's native mode."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

import httpx
import pytest
from opentelemetry.sdk.trace import TracerProvider
from pydantic import BaseModel

from agent_bench.agent import (
    MAX_TOOL_CALLS_PER_ACT,
    MAX_TOOL_STEPS,
    AgentFactory,
    SwarmAgent,
    describe_tools,
    resolve_tool_calling,
)
from agent_bench.config import (
    TOOL_CALLING_ENV,
    AgentProfile,
    ComputeConfig,
    FrameworkConfig,
    PrincipalConfig,
    SeatCompute,
)
from agent_bench.events import EventEmitter, RunEvent, emitting
from agent_bench.llm import (
    ChatMessage,
    GeminiLLMProvider,
    LLMResponse,
    MockLLMProvider,
    MockReply,
    NativeToolCall,
    OllamaLLMProvider,
    OpenAICompatibleProvider,
    ToolSpec,
    gemini_function,
    gemini_schema,
)
from agent_bench.policy import PolicyEngine
from agent_bench.principles import Principle, RuleRef
from agent_bench.protocols import MCPToolBridge
from agent_bench.skills import SkillRegistry
from agent_bench.telemetry import init_telemetry
from agent_bench.tool_schema import tool_spec, tool_specs

ROOT = Path(__file__).resolve().parents[1]
MESSAGES = [
    ChatMessage(role="system", content="You are terse."),
    ChatMessage(role="user", content="ping"),
]


def write_file(path: str, content: str, agent_id: str = "") -> str:
    """Write a file in the workspace."""
    return f"{agent_id} wrote {path}"


def read_spec() -> str:
    """The app's contract."""
    return "SPEC"


SPECS = tool_specs({"write_file": write_file, "read_spec": read_spec})


@pytest.fixture(autouse=True)
def _no_tool_calling_override(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests pin the documented default, whatever the developer's shell sets."""
    monkeypatch.delenv(TOOL_CALLING_ENV, raising=False)


def recording_transport(
    body: dict[str, Any], log: list[dict[str, Any]]
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        log.append(json.loads(request.content))
        return httpx.Response(200, json=body)

    return httpx.MockTransport(handler)


def native(name: str, call_id: str | None = None, **arguments: Any) -> NativeToolCall:
    return NativeToolCall(name=name, arguments=arguments, call_id=call_id)


def text_call(tool: str, **args: Any) -> str:
    return "TOOL_CALL " + json.dumps({"tool": tool, "args": args})


# --------------------------------------------------------------------------- #
# Tool schemas
# --------------------------------------------------------------------------- #


def test_tool_spec_hides_agent_id_and_drops_titles() -> None:
    spec = tool_spec("write_file", write_file)
    assert (
        spec.name == "write_file"
        and spec.description == "Write a file in the workspace."
    )
    assert spec.parameters == {
        "type": "object",
        "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
        "required": ["path", "content"],
        "additionalProperties": False,
    }


def test_tool_spec_keeps_a_property_named_title_and_allows_kwargs() -> None:
    def post(title: str, body: str = "", **extra: Any) -> str:
        return title

    params = tool_spec("post", post).parameters
    assert set(params["properties"]) == {"title", "body"}
    assert params["properties"]["body"] == {"type": "string", "default": ""}
    assert "additionalProperties" not in params  # **extra accepts more


def test_mcp_bridge_still_serves_the_shared_schema() -> None:
    (listed,) = MCPToolBridge({"write_file": write_file}).list_tools()
    assert set(listed["inputSchema"]["properties"]) == {"path", "content"}
    assert (
        listed["inputSchema"]["properties"]["path"]["title"] == "Path"
    )  # unchanged for MCP


# --------------------------------------------------------------------------- #
# Ollama
# --------------------------------------------------------------------------- #


async def test_ollama_sends_tools_and_parses_native_calls() -> None:
    log: list[dict[str, Any]] = []
    body = {
        "model": "qwen3:8b",
        "message": {
            "content": "",
            "tool_calls": [
                {
                    "function": {
                        "name": "write_file",
                        "arguments": {"path": "a.py", "content": "x"},
                    }
                },
                {"id": "c2", "function": {"name": "read_spec", "arguments": "{}"}},
            ],
        },
        "eval_count": 12,
    }
    async with OllamaLLMProvider(
        "qwen3:8b", transport=recording_transport(body, log)
    ) as llm:
        response = await llm.generate(MESSAGES, tools=SPECS)

    (payload,) = log
    assert payload["think"] is False  # unchanged by tools
    assert [t["type"] for t in payload["tools"]] == ["function", "function"]
    function = payload["tools"][0]["function"]
    assert function["name"] == "write_file" and "agent_id" not in json.dumps(
        payload["tools"]
    )
    assert function["parameters"]["required"] == ["path", "content"]
    assert response.content == ""
    assert response.tool_calls == [
        native("write_file", path="a.py", content="x"),
        native("read_spec", call_id="c2"),
    ]


async def test_ollama_without_tools_sends_the_plain_request() -> None:
    log: list[dict[str, Any]] = []
    body = {"message": {"content": "pong", "tool_calls": [{"function": {"name": "x"}}]}}
    async with OllamaLLMProvider(
        "llama3:8b", transport=recording_transport(body, log)
    ) as llm:
        response = await llm.generate(MESSAGES)

    assert set(log[0]) == {"model", "messages", "stream", "options", "think"}
    assert response.content == "pong" and response.tool_calls == []


async def test_fallback_model_gets_the_tools_too() -> None:
    log: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        log.append(json.loads(request.content))
        if len(log) == 1:
            return httpx.Response(404, json={"error": "model not found"})
        return httpx.Response(200, json={"message": {"content": "ok"}})

    async with OllamaLLMProvider(
        "big", fallback_model="small", transport=httpx.MockTransport(handler)
    ) as llm:
        await llm.generate(MESSAGES, tools=SPECS)
    assert [p["model"] for p in log] == ["big", "small"] and all(
        "tools" in p for p in log
    )


# --------------------------------------------------------------------------- #
# OpenAI-compatible
# --------------------------------------------------------------------------- #


def openai_body(message: dict[str, Any]) -> dict[str, Any]:
    return {
        "model": "gpt-4o-mini",
        "choices": [{"message": {"role": "assistant", **message}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }


async def test_openai_sends_tools_and_decodes_string_arguments() -> None:
    log: list[dict[str, Any]] = []
    body = openai_body(
        {
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps(
                            {"path": "app.py", "content": "a\nb\n"}
                        ),
                    },
                }
            ],
        }
    )
    async with OpenAICompatibleProvider(
        "gpt-4o-mini", api_key="k", transport=recording_transport(body, log)
    ) as llm:
        response = await llm.generate(MESSAGES, tools=SPECS)

    tools = log[0]["tools"]
    assert tools[1] == {
        "type": "function",
        "function": {
            "name": "read_spec",
            "description": "The app's contract.",
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    }
    assert "agent_id" not in json.dumps(tools)
    assert response.content == ""
    assert response.tool_calls == [
        native("write_file", call_id="call_1", path="app.py", content="a\nb\n")
    ]


@pytest.mark.parametrize(
    ("function", "error"),
    [
        (
            {
                "name": "write_file",
                "arguments": '{"path": "a.py", "content": "unterminated',
            },
            "JSON",
        ),
        ({"name": "write_file", "arguments": "[1, 2]"}, "must be a JSON object"),
        ({"arguments": "{}"}, "without a function name"),
    ],
)
async def test_openai_malformed_tool_calls_are_reported_not_raised(
    function: dict[str, Any], error: str
) -> None:
    body = openai_body(
        {"content": "", "tool_calls": [{"id": "c", "function": function}]}
    )
    async with OpenAICompatibleProvider(
        "m", api_key="k", transport=recording_transport(body, [])
    ) as llm:
        response = await llm.generate(MESSAGES, tools=SPECS)
    (call,) = response.tool_calls
    assert call.error is not None and error in call.error and call.arguments == {}


async def test_openai_legacy_function_call_and_plain_requests() -> None:
    legacy = openai_body(
        {"content": "", "function_call": {"name": "read_spec", "arguments": ""}}
    )
    async with OpenAICompatibleProvider(
        "m", api_key="k", transport=recording_transport(legacy, [])
    ) as llm:
        assert (await llm.generate(MESSAGES, tools=SPECS)).tool_calls == [
            native("read_spec")
        ]

    log: list[dict[str, Any]] = []
    async with OpenAICompatibleProvider(
        "m",
        api_key="k",
        transport=recording_transport(openai_body({"content": "hi"}), log),
    ) as llm:
        response = await llm.generate(MESSAGES)
    assert set(log[0]) == {"model", "messages", "temperature", "max_tokens"}
    assert response.content == "hi" and response.tool_calls == []


# --------------------------------------------------------------------------- #
# Gemini
# --------------------------------------------------------------------------- #


async def test_gemini_sends_function_declarations_and_parses_function_calls() -> None:
    log: list[dict[str, Any]] = []
    body = {
        "candidates": [
            {
                "content": {
                    "parts": [
                        {"text": "Writing it."},
                        {
                            "functionCall": {
                                "name": "write_file",
                                "args": {"path": "a", "content": "b"},
                            }
                        },
                        {"functionCall": {"name": "read_spec", "id": "g1"}},
                        {"functionCall": {"args": {}}},
                    ]
                }
            }
        ],
        "usageMetadata": {"promptTokenCount": 9, "candidatesTokenCount": 4},
    }
    async with GeminiLLMProvider(
        "gemini-2.5-flash", api_key="k", transport=recording_transport(body, log)
    ) as llm:
        response = await llm.generate(MESSAGES, tools=SPECS)

    (declarations,) = log[0]["tools"]
    write, spec = declarations["functionDeclarations"]
    assert write == {
        "name": "write_file",
        "description": "Write a file in the workspace.",
        "parameters": {
            "type": "OBJECT",
            "properties": {"path": {"type": "STRING"}, "content": {"type": "STRING"}},
            "required": ["path", "content"],
        },
    }
    assert spec == {
        "name": "read_spec",
        "description": "The app's contract.",
    }  # no empty OBJECT
    assert response.content == "Writing it."
    assert response.tool_calls[:2] == [
        native("write_file", path="a", content="b"),
        native("read_spec", call_id="g1"),
    ]
    assert (
        response.tool_calls[2].error
        and "malformed functionCall" in response.tool_calls[2].error
    )


async def test_gemini_without_tools_sends_the_plain_request() -> None:
    log: list[dict[str, Any]] = []
    body = {"candidates": [{"content": {"parts": [{"text": "pong"}]}}]}
    async with GeminiLLMProvider(
        "g", api_key="k", transport=recording_transport(body, log)
    ) as llm:
        response = await llm.generate(MESSAGES)
    assert set(log[0]) == {"contents", "generationConfig", "systemInstruction"}
    assert response.content == "pong" and response.tool_calls == []


class Step(BaseModel):
    method: Literal["GET", "POST"] = "GET"
    path: str


def rich_tool(
    steps: list[Step],
    retries: int | None = None,
    mode: Literal[1, 2] = 1,
    headers: dict[str, Any] | None = None,
    when: str = "",
    body: Any = None,
) -> str:
    """A tool whose schema uses most of what Pydantic emits."""
    return ""


def test_gemini_schema_sanitises_unsupported_json_schema() -> None:
    raw = tool_spec("rich_tool", rich_tool).parameters
    assert "$defs" in raw and raw["additionalProperties"] is False
    schema = gemini_schema(raw)
    assert schema == {
        "type": "OBJECT",
        "properties": {
            "steps": {
                "type": "ARRAY",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "method": {"type": "STRING", "enum": ["GET", "POST"]},
                        "path": {"type": "STRING"},
                    },
                    "required": ["path"],
                },
            },
            "retries": {"type": "INTEGER", "nullable": True},
            "mode": {"type": "INTEGER"},  # integer enums are not allowed
            "headers": {
                "type": "STRING",
                "description": "Any JSON value",
                "nullable": True,
            },
            "when": {"type": "STRING"},
            "body": {"type": "STRING", "description": "Any JSON value"},
        },
        "required": ["steps"],
    }
    banned = (
        "additionalProperties",
        "title",
        "default",
        "$ref",
        "$defs",
        "anyOf",
        "const",
    )
    assert not any(f'"{key}"' in json.dumps(schema) for key in banned)


def test_gemini_schema_edge_cases() -> None:
    recursive = {
        "type": "object",
        "properties": {"node": {"$ref": "#/$defs/Node", "description": "a tree"}},
        "$defs": {
            "Node": {
                "type": "object",
                "properties": {"child": {"$ref": "#/$defs/Node"}},
            }
        },
    }
    node = gemini_schema(recursive)["properties"]["node"]
    assert node["description"] == "a tree"
    assert (
        node["properties"]["child"]["type"] == "STRING"
    )  # recursion cut, not infinite
    formats = gemini_schema(
        {
            "type": "object",
            "properties": {
                "at": {"type": "string", "format": "date-time"},
                "url": {"type": "string", "format": "uri"},
                "n": {"type": ["integer", "null"], "format": "int64"},
                "kind": {"const": "x"},
                "tags": {"type": "array"},
            },
        }
    )["properties"]
    assert formats["at"] == {"type": "STRING", "format": "date-time"}
    assert formats["url"] == {"type": "STRING"}
    assert formats["n"] == {"type": "INTEGER", "format": "int64", "nullable": True}
    assert formats["kind"] == {"type": "STRING", "enum": ["x"]}
    assert formats["tags"]["items"]["type"] == "STRING"
    no_params = ToolSpec(name="ping", description="Ping.")
    assert gemini_function(no_params) == {"name": "ping", "description": "Ping."}


# --------------------------------------------------------------------------- #
# Mode selection
# --------------------------------------------------------------------------- #


def test_resolve_tool_calling() -> None:
    text_only, capable = MockLLMProvider(), MockLLMProvider(native_tools=True)
    assert resolve_tool_calling("auto", text_only) is False
    assert resolve_tool_calling("auto", capable) is True
    assert resolve_tool_calling("auto", capable, has_tools=False) is False
    assert resolve_tool_calling("text", capable) is False
    assert resolve_tool_calling("native", capable) is True
    with pytest.raises(ValueError, match="does not support native tool calls"):
        resolve_tool_calling("native", text_only)
    assert (
        OllamaLLMProvider.supports_native_tools
        and not MockLLMProvider.supports_native_tools
    )


def test_compute_config_tool_calling_defaults_and_seat_override() -> None:
    base = ComputeConfig(primary_model="m")
    assert base.tool_calling == "auto"
    assert SeatCompute(tool_calling="text").resolve(base).tool_calling == "text"
    assert SeatCompute(primary_model="x").resolve(base).tool_calling == "auto"
    with pytest.raises(ValueError):
        ComputeConfig(primary_model="m", tool_calling="sometimes")  # type: ignore[arg-type]


def test_environment_overrides_only_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(TOOL_CALLING_ENV, " Text ")
    assert ComputeConfig(primary_model="m").tool_calling == "text"
    assert (
        ComputeConfig(primary_model="m", tool_calling="native").tool_calling == "native"
    )
    monkeypatch.setenv(TOOL_CALLING_ENV, "sometimes")
    with pytest.raises(ValueError, match="REWIND_TOOL_CALLING='sometimes'"):
        ComputeConfig(primary_model="m")


def framework(*profiles: AgentProfile, **compute: Any) -> FrameworkConfig:
    return FrameworkConfig(
        project_id="native",
        active_domain_poc="test",
        selected_communication_topology="chain",
        base_compute_layer=ComputeConfig(**({"primary_model": "mock"} | compute)),
        agent_swarm_factory=list(profiles),
    )


def dev(agent_id: str = "DEV", **kwargs: Any) -> AgentProfile:
    return AgentProfile(
        agent_id=agent_id,
        role_persona="Developer",
        assigned_tools=["write_file"],
        **kwargs,
    )


def factory(cfg: FrameworkConfig, llm: MockLLMProvider | None = None) -> AgentFactory:
    return AgentFactory(
        cfg,
        SkillRegistry(ROOT / "skills"),
        {"write_file": write_file},
        llm_provider=llm,
    )


async def test_factory_auto_mode_goes_native_on_a_capable_provider() -> None:
    llm = MockLLMProvider(native_tools=True, responses=["done"], simulated_latency_ms=0)
    agents = factory(
        framework(dev(), AgentProfile(agent_id="PM", role_persona="PM")), llm
    ).build()
    agent = agents["DEV"]
    assert agent.uses_native_tools and not agents["PM"].uses_native_tools
    assert "TOOL_CALL" not in agent.system_prompt
    assert "function-calling interface" in agent.system_prompt
    assert "- write_file(path: str, content: str)" in agent.system_prompt
    await agent.act("build")
    (offered,) = llm.tools_offered
    assert offered is not None and [s.name for s in offered] == ["write_file"]
    assert "agent_id" not in json.dumps([s.parameters for s in offered])
    await agents["PM"].act("plan")
    assert llm.tools_offered[-1] is None  # no tools, no tools field


async def test_factory_text_mode_and_default_mock_keep_the_text_protocol() -> None:
    capable = MockLLMProvider(native_tools=True, simulated_latency_ms=0)
    agent = factory(framework(dev(), tool_calling="text"), capable).build()["DEV"]
    assert not agent.uses_native_tools and agent.tool_calling == "text"
    assert 'TOOL_CALL {"tool": "<name>"' in agent.system_prompt
    await agent.act("build")
    assert capable.tools_offered == [None]

    plain = MockLLMProvider(simulated_latency_ms=0)  # every existing mock run
    agent = factory(framework(dev()), plain).build()["DEV"]
    assert not agent.uses_native_tools and "TOOL_CALL" in agent.system_prompt


def test_factory_native_mode_on_an_unsupported_provider_fails_at_build() -> None:
    with pytest.raises(ValueError, match="Agent 'DEV': tool_calling='native'"):
        factory(framework(dev(), tool_calling="native"), MockLLMProvider()).build()


async def test_seat_tool_calling_override_shares_the_provider() -> None:
    cfg = framework(
        dev("A"),
        dev("B", compute=SeatCompute(tool_calling="text")),
        provider="ollama",
        primary_model="qwen3:8b",
    )
    built = factory(cfg)
    try:
        agents = built.build()
        assert agents["A"].uses_native_tools and not agents["B"].uses_native_tools
        assert agents["A"].llm_provider is agents["B"].llm_provider  # one Ollama client
        assert "TOOL_CALL" in agents["B"].system_prompt
    finally:
        await built.aclose()


# --------------------------------------------------------------------------- #
# The agent in native mode
# --------------------------------------------------------------------------- #


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "telemetry.db"


@pytest.fixture
def tracer_provider(db_path: Path) -> Iterator[TracerProvider]:
    provider = init_telemetry(db_path)
    yield provider
    provider.shutdown()


def spans(db_path: Path, name: str) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(db_path)) as conn:
        rows = conn.execute(
            "SELECT attributes_json, status_code FROM spans WHERE name = ? ORDER BY start_time_ns",
            (name,),
        ).fetchall()
    return [json.loads(attrs) | {"status": status} for attrs, status in rows]


def native_agent(
    reply: MockReply,
    tools: dict[str, Any],
    *,
    tracer_provider: TracerProvider | None = None,
    policy: PolicyEngine | None = None,
) -> tuple[SwarmAgent, MockLLMProvider]:
    llm = MockLLMProvider(native_tools=True, responses=[reply], simulated_latency_ms=0)
    profile = AgentProfile(
        agent_id="DEV", role_persona="dev", assigned_tools=list(tools)
    )
    agent = SwarmAgent(
        profile,
        llm,
        tools=tools,
        tracer=tracer_provider.get_tracer("agent_bench") if tracer_provider else None,
        policy=policy,
    )
    return agent, llm


async def test_native_calls_run_inject_agent_id_and_append_tool_results(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    seen: list[dict[str, Any]] = []

    def write(path: str, content: str, agent_id: str) -> str:
        seen.append({"path": path, "content": content, "agent_id": agent_id})
        return "written"

    reply = MockReply(
        tool_calls=[
            native(
                "write_file", path="a.py", content="x\ny\n", agent_id="IMPOSTOR", z=1
            )
        ]
    )
    agent, _ = native_agent(
        reply, {"write_file": write}, tracer_provider=tracer_provider
    )
    message = await agent.act("build", run_id="r1")

    assert seen == [{"path": "a.py", "content": "x\ny\n", "agent_id": "DEV"}]
    (call,) = message.tool_calls
    assert call.ok and call.output == "(ignored unknown argument(s): z)\nwritten"
    # A native-only reply: the content is just the TOOL_RESULT line, as downstream agents see it.
    assert message.content.startswith("TOOL_RESULT ")
    assert json.loads(message.content.split(" ", 1)[1]) == {
        "tool": "write_file",
        "ok": True,
        "output": call.output,
    }

    tracer_provider.force_flush()
    (span,) = spans(db_path, "tool.call")
    assert span["call_format"] == "native" and span["tool_name"] == "write_file"
    assert span["status"] == "OK"
    (act,) = spans(db_path, "agent.act")
    assert act["tool_calling"] == "native" and act["native_tool_calls"] == 1
    assert act["tool_calls"] == 1


async def test_text_echo_of_a_native_call_is_not_run_twice(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    runs: list[str] = []
    tools = {"write_file": lambda path, content: runs.append(path) or "ok"}
    reply = MockReply(
        content="\n".join(
            [
                "Writing both files.",
                text_call(
                    "write_file", path="a.py", content="A"
                ),  # echo of the native call
                text_call("write_file", path="b.py", content="B"),  # a different call
            ]
        ),
        tool_calls=[native("write_file", path="a.py", content="A")],
    )
    agent, _ = native_agent(reply, tools, tracer_provider=tracer_provider)
    message = await agent.act("build")

    assert runs == ["a.py", "b.py"] and len(message.tool_calls) == 2
    assert message.content.startswith("Writing both files.\nTOOL_CALL")
    assert message.content.count("\nTOOL_RESULT ") == 2
    tracer_provider.force_flush()
    assert [s["call_format"] for s in spans(db_path, "tool.call")] == [
        "native",
        "tool_call_line",
    ]


async def test_two_identical_native_calls_both_run() -> None:
    runs: list[str] = []
    tools = {"write_file": lambda path, content: runs.append(path) or "ok"}
    call = native("write_file", path="a.py", content="A")
    agent, _ = native_agent(MockReply(tool_calls=[call, call]), tools)
    await agent.act("build")
    assert runs == ["a.py", "a.py"]


async def test_policy_blocks_native_calls(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    orders: list[int] = []
    principle = Principle(
        id="fin.size",
        statement="Orders stay small.",
        enforcement="hard",
        rule=RuleRef(name="max_value", params={"arg": "quantity", "max": 100}),
        applies_to_tools=["place_order"],
    )
    policy = PolicyEngine(
        principals={"DEV": PrincipalConfig()}, principles={"DEV": [principle]}
    )
    tools = {"place_order": lambda quantity: orders.append(quantity) or "filled"}
    reply = MockReply(
        tool_calls=[
            native("place_order", quantity=5000),
            native("place_order", quantity=5),
        ]
    )
    agent, _ = native_agent(
        reply, tools, tracer_provider=tracer_provider, policy=policy
    )
    events: list[RunEvent] = []
    with emitting(EventEmitter(events.append)):
        message = await agent.act("trade", run_id="r")

    assert orders == [5]
    blocked, allowed = message.tool_calls
    assert blocked.blocked and not blocked.ok and blocked.policy_rule == "max_value"
    assert blocked.principle_id == "fin.size" and allowed.ok
    results = [e for e in events if e.type == "TOOL_CALL_RESULT"]
    assert [(e.data["tool"], e.data["ok"], e.data["blocked"]) for e in results] == [
        ("place_order", False, True),
        ("place_order", True, False),
    ]
    (block,) = [e for e in events if e.type == "POLICY_BLOCKED"]
    assert block.data["principle_id"] == "fin.size"
    tracer_provider.force_flush()
    first, second = spans(db_path, "tool.call")
    assert first["call_format"] == "native" and first["policy.decision"] == "block"
    assert first["status"] == "ERROR" and second["policy.decision"] == "allow"


async def test_malformed_and_unknown_native_calls_fail_without_running() -> None:
    runs: list[str] = []
    tools = {"write_file": lambda path, content: runs.append(path) or "ok"}
    reply = MockReply(
        tool_calls=[
            NativeToolCall(name="write_file", error="arguments are not valid JSON"),
            native("delete_everything"),
        ]
    )
    agent, _ = native_agent(reply, tools)
    malformed, unknown = (await agent.act("x")).tool_calls
    assert runs == []
    assert (
        not malformed.ok and "malformed native call to 'write_file'" in malformed.output
    )
    assert (
        not unknown.ok and "tool 'delete_everything' is not available" in unknown.output
    )


async def test_native_and_text_calls_share_the_per_act_cap() -> None:
    runs: list[int] = []
    tools = {"count": lambda n: runs.append(n) or "ok"}
    reply = MockReply(
        content="\n".join(text_call("count", n=100 + i) for i in range(5)),
        tool_calls=[native("count", n=i) for i in range(5)],
    )
    agent, _ = native_agent(reply, tools)
    message = await agent.act("x")
    assert len(message.tool_calls) == MAX_TOOL_CALLS_PER_ACT
    assert runs == [
        0,
        1,
        2,
        3,
        4,
        100,
        101,
        102,
    ]  # native first, then text in reply order


async def test_scripted_native_calls_are_only_returned_when_tools_are_offered() -> None:
    llm = MockLLMProvider(
        native_tools=True,
        responses=[MockReply(content="hi", tool_calls=[native("read_spec")])],
        simulated_latency_ms=0,
    )
    assert (await llm.generate(MESSAGES)).tool_calls == []
    assert (await llm.generate(MESSAGES, tools=SPECS)).tool_calls == [
        native("read_spec")
    ]
    assert llm.tools_offered == [None, SPECS]


async def test_text_mode_agent_ignores_native_calls_and_sends_no_tools() -> None:
    runs: list[str] = []
    llm = MockLLMProvider(
        native_tools=True,
        responses=[
            MockReply(content=text_call("read_spec"), tool_calls=[native("read_spec")])
        ],
        simulated_latency_ms=0,
    )
    profile = AgentProfile(
        agent_id="DEV", role_persona="dev", assigned_tools=["read_spec"]
    )
    agent = SwarmAgent(
        profile,
        llm,
        tools={"read_spec": lambda: runs.append("x") or "S"},
        tool_calling="text",
    )
    message = await agent.act("x")
    assert (
        llm.tools_offered == [None] and runs == ["x"] and len(message.tool_calls) == 1
    )


async def test_agent_over_ollama_end_to_end_in_auto_mode() -> None:
    """The real provider path: the request carries tools and the call runs once."""
    log: list[dict[str, Any]] = []
    body = {
        "model": "qwen3:8b",
        "message": {
            "content": "",
            "tool_calls": [
                {
                    "function": {
                        "name": "write_file",
                        "arguments": {"path": "app.py", "content": 'print("hi")\n'},
                    }
                }
            ],
        },
        "prompt_eval_count": 50,
        "eval_count": 20,
    }
    async with OllamaLLMProvider(
        "qwen3:8b", transport=recording_transport(body, log)
    ) as llm:
        profile = AgentProfile(
            agent_id="DEV", role_persona="dev", assigned_tools=["write_file"]
        )
        tools = {"write_file": write_file}
        agent = SwarmAgent(
            profile,
            llm,
            system_prompt="dev\n\n" + describe_tools(tools, native=True),
            tools=tools,
        )
        message = await agent.act("build")

    assert agent.uses_native_tools and [
        t["function"]["name"] for t in log[0]["tools"]
    ] == ["write_file"]
    (call,) = message.tool_calls
    assert call.ok and call.output == "DEV wrote app.py"
    assert call.args == {
        "path": "app.py",
        "content": 'print("hi")\n',
        "agent_id": "DEV",
    }
    # The fake server answers every request with the same call: the second step sees the
    # repeat and stops without running it again, so both requests are counted, the call once.
    assert (
        len(log) == 2
        and message.prompt_tokens == 100
        and message.completion_tokens == 40
    )


# --------------------------------------------------------------------------- #
# Native tool loop: results go back to the model within one act
# --------------------------------------------------------------------------- #


async def test_native_loop_feeds_results_back_until_the_model_stops() -> None:
    files: dict[str, str] = {}

    def read_spec() -> str:
        return "build app.py"

    def write_file(path: str, content: str, agent_id: str) -> str:
        files[path] = content
        return f"{agent_id} wrote {path}"

    llm = MockLLMProvider(
        native_tools=True,
        simulated_latency_ms=0,
        responses=[
            MockReply(tool_calls=[native("read_spec")]),
            MockReply(
                tool_calls=[native("write_file", path="app.py", content="x = 1\n")]
            ),
            MockReply(content="Done: app.py written."),
        ],
    )
    profile = AgentProfile(
        agent_id="DEV", role_persona="dev", assigned_tools=["read_spec", "write_file"]
    )
    agent = SwarmAgent(
        profile, llm, tools={"read_spec": read_spec, "write_file": write_file}
    )
    message = await agent.act("build")

    assert files == {"app.py": "x = 1\n"}
    assert [c.tool for c in message.tool_calls] == ["read_spec", "write_file"]
    assert len(llm.calls) == 3
    # The second request carries the first step's result; the model saw it.
    second = llm.calls[1]
    assert [m.role for m in second] == ["system", "user", "assistant", "user"]
    assert "build app.py" in second[-1].content and "read_spec" in second[-2].content
    assert message.content.endswith("Done: app.py written.")
    assert "TOOL_RESULT" in message.content


async def test_native_loop_is_bounded() -> None:
    counter = iter(range(100))

    def ping(n: int) -> str:
        return "pong"

    llm = MockLLMProvider(native_tools=True, simulated_latency_ms=0)

    async def generate(messages, **kwargs):  # type: ignore[no-untyped-def]
        llm.calls.append(list(messages))
        return LLMResponse(
            content="",
            prompt_tokens=1,
            completion_tokens=1,
            latency_ms=0,
            model="mock",
            tool_calls=[native("ping", n=next(counter))],
        )

    llm.generate = generate  # type: ignore[method-assign]
    profile = AgentProfile(agent_id="DEV", role_persona="dev", assigned_tools=["ping"])
    agent = SwarmAgent(profile, llm, tools={"ping": ping})
    message = await agent.act("go")
    assert (
        len(llm.calls) == MAX_TOOL_STEPS and len(message.tool_calls) == MAX_TOOL_STEPS
    )


async def test_text_mode_stays_single_step() -> None:
    llm = MockLLMProvider(
        simulated_latency_ms=0, responses=['TOOL_CALL {"tool": "ping", "args": {}}']
    )
    profile = AgentProfile(agent_id="DEV", role_persona="dev", assigned_tools=["ping"])
    agent = SwarmAgent(profile, llm, tools={"ping": lambda: "pong"})
    message = await agent.act("go")
    assert len(llm.calls) == 1 and len(message.tool_calls) == 1
