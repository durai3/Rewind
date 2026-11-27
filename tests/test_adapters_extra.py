"""Google ADK and CrewAI adapters: span conventions, token accounting, topologies."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider

from agent_bench import FrameworkConfig, TopologyFactory, init_telemetry
from agent_bench.adapters import BaseAgentAdapter
from agent_bench.adapters.adk_adapter import (
    FakeADKRunner,
    GoogleADKAdapter,
    event_text,
    event_usage,
)
from agent_bench.adapters.crewai_adapter import (
    CrewAIAdapter,
    FakeCrew,
    output_text,
    output_usage,
)
from agent_bench.agent import Participant

SPAN_KEYS = ("adapter_type", "agent_id", "sender_id", "run_id")
TOKEN_KEYS = ("prompt_tokens", "completion_tokens", "latency_ms")


# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "logs" / "telemetry_metrics.db"


@pytest.fixture
def tracer_provider(db_path: Path) -> Iterator[TracerProvider]:
    provider = init_telemetry(db_path)
    yield provider
    provider.shutdown()


def spans(db_path: Path, name: str) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM spans WHERE name = ? ORDER BY start_time_ns", (name,)
            )
        ]
    return [r | {"attributes": json.loads(r["attributes_json"])} for r in rows]


def swarm_config(ids: list[str]) -> FrameworkConfig:
    return FrameworkConfig.model_validate(
        {
            "project_id": "adapters_extra",
            "active_domain_poc": "adapters",
            "selected_communication_topology": "star",
            "base_compute_layer": {"primary_model": "m"},
            "agent_swarm_factory": [{"agent_id": a, "role_persona": f"{a} persona"} for a in ids],
        }
    )


def adk_event(
    text: str | None = None,
    *,
    author: str = "agent",
    usage: tuple[int, int] | None = None,
    partial: bool = False,
    final: bool = True,
    model: str | None = None,
) -> SimpleNamespace:
    parts = [] if text is None else [SimpleNamespace(text=text)]
    return SimpleNamespace(
        author=author,
        partial=partial,
        content=SimpleNamespace(role="model", parts=parts),
        usage_metadata=(
            SimpleNamespace(prompt_token_count=usage[0], candidates_token_count=usage[1])
            if usage
            else None
        ),
        model_version=model,
        is_final_response=lambda: final,
    )


def adk_swarm(
    ids: list[str], tracer_provider: TracerProvider, **runner_kwargs: Any
) -> dict[str, GoogleADKAdapter]:
    return {
        aid: GoogleADKAdapter(
            aid,
            FakeADKRunner(description=f"{aid} specialist", **runner_kwargs),
            tracer=tracer_provider.get_tracer("adk"),
        )
        for aid in ids
    }


def crewai_swarm(
    ids: list[str], tracer_provider: TracerProvider, **crew_kwargs: Any
) -> dict[str, CrewAIAdapter]:
    return {
        aid: CrewAIAdapter(
            aid,
            FakeCrew(**crew_kwargs),
            role_description=f"{aid} specialist",
            tracer=tracer_provider.get_tracer("crewai"),
        )
        for aid in ids
    }


def assert_valid_act_span(row: dict[str, Any], expected: dict[str, str]) -> None:
    attrs = row["attributes"]
    assert row["status_code"] == "OK"
    assert {k: attrs[k] for k in SPAN_KEYS} == expected
    assert all(isinstance(attrs[k], int) and attrs[k] >= 0 for k in TOKEN_KEYS[:2])
    assert isinstance(attrs["latency_ms"], float) and attrs["latency_ms"] >= 0


# --------------------------------------------------------------------------- #
# 1. Optional dependencies & parsing primitives
# --------------------------------------------------------------------------- #


def test_frameworks_are_optional_dependencies() -> None:
    assert "google.adk" not in sys.modules and "crewai" not in sys.modules
    with pytest.raises(TypeError, match="ADK Runner"):
        GoogleADKAdapter("bad", object())
    with pytest.raises(TypeError, match="kickoff"):
        CrewAIAdapter("bad", object())


@pytest.mark.skipif(
    importlib.util.find_spec("google") is not None
    and importlib.util.find_spec("google.adk") is not None,
    reason="google-adk is installed",
)
def test_wrapping_an_adk_agent_without_google_adk_explains_the_extra() -> None:
    class AgentShaped:  # ADK BaseAgent.run_async(parent_context), not a Runner
        async def run_async(self, parent_context: Any) -> Any:
            yield None

    with pytest.raises(ImportError, match="google-adk"):
        GoogleADKAdapter("agent", AgentShaped())


def test_event_text_and_usage_read_adk_shapes() -> None:
    thought = SimpleNamespace(text="hidden", thought=True)
    event = SimpleNamespace(
        content=SimpleNamespace(parts=[thought, SimpleNamespace(text="a"), SimpleNamespace(text="b")])
    )
    assert event_text(event) == "ab"
    assert event_text("plain") == "plain"
    assert event_text({"text": "from dict"}) == "from dict"
    assert event_usage(adk_event("x", usage=(7, 3))) == (7, 3)
    assert event_usage({"usage": {"input_tokens": 4, "output_tokens": 1}}) == (4, 1)
    assert event_usage({"usage_metadata": {"prompt_tokens": 2, "completion_tokens": 5}}) == (2, 5)
    assert event_usage(adk_event("x")) is None


def test_output_text_and_usage_read_crewai_shapes() -> None:
    crew_output = SimpleNamespace(
        raw="crew answer", token_usage=SimpleNamespace(prompt_tokens=9, completion_tokens=4)
    )
    assert output_text(crew_output) == "crew answer"
    assert output_usage(crew_output) == (9, 4)
    lite = {"raw": "agent answer", "usage_metrics": {"prompt_tokens": 3, "completion_tokens": 2}}
    assert (output_text(lite), output_usage(lite)) == ("agent answer", (3, 2))
    assert output_usage({"token_usage": {"prompt_tokens": 0, "completion_tokens": 0}}) is None
    assert output_text("plain") == "plain" and output_usage("plain") is None


# --------------------------------------------------------------------------- #
# 2. GoogleADKAdapter
# --------------------------------------------------------------------------- #


async def test_adk_adapter_reports_usage_in_agent_act_span(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    runner = FakeADKRunner(
        lambda text: "adk answer", usage=(12, 5), model="gemini-x", description="researcher"
    )
    adapter = GoogleADKAdapter("adk-1", runner, tracer=tracer_provider.get_tracer("t"))
    first = await adapter.act("What is 2+2?", sender_id="boss", run_id="run-adk")
    await adapter.act("And 3+3?", sender_id="boss", run_id="run-adk")

    assert isinstance(adapter, BaseAgentAdapter) and isinstance(adapter, Participant)
    assert adapter.role_description == "researcher"
    assert (first.content, first.prompt_tokens, first.completion_tokens) == ("adk answer", 12, 5)
    assert (first.sender_id, first.recipient_id, first.run_id, first.model) == (
        "adk-1",
        "boss",
        "run-adk",
        "gemini-x",
    )
    # One session per (run, agent), created on first use and reused after.
    assert [c["session_id"] for c in runner.calls] == ["run-adk:adk-1"] * 2
    assert [c["text"] for c in runner.calls] == ["What is 2+2?", "And 3+3?"]
    assert len(runner.session_service.sessions) == 1

    rows = spans(db_path, "agent.act")
    assert len(rows) == 2 and rows[0]["span_id"] == first.span_id
    assert_valid_act_span(
        rows[0],
        {"adapter_type": "google_adk", "agent_id": "adk-1", "sender_id": "boss", "run_id": "run-adk"},
    )
    attrs = rows[0]["attributes"]
    assert (attrs["prompt_tokens"], attrs["completion_tokens"]) == (12, 5)
    assert attrs["token_source"] == "reported" and attrs["model"] == "gemini-x"


async def test_adk_adapter_estimates_tokens_without_usage(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    adapter = GoogleADKAdapter(
        "adk", FakeADKRunner(lambda text: "x" * 41), tracer=tracer_provider.get_tracer("t")
    )
    reply = await adapter.act("y" * 10)
    assert (reply.prompt_tokens, reply.completion_tokens) == (3, 11)  # ceil(10/4), ceil(41/4)
    assert reply.model == "google_adk"
    assert spans(db_path, "agent.act")[0]["attributes"]["token_source"] == "estimated"


async def test_adk_adapter_sums_multi_step_events_and_skips_partials() -> None:
    class SyncToolRunner:
        """run() only, no session service: a tool step, a stream, a final reply."""

        def run(self, *, user_id: str, session_id: str, new_message: Any) -> Iterator[Any]:
            yield adk_event(None, usage=(10, 2), final=False)  # function call
            yield adk_event("tool result", author="tool", final=False)
            yield adk_event("fin", usage=(99, 99), partial=True, final=False)  # streamed chunk
            yield adk_event("final", usage=(20, 4), model="gemini-2")

    reply = await GoogleADKAdapter("sync", SyncToolRunner()).act("question")
    assert reply.content == "final" and reply.model == "gemini-2"
    assert (reply.prompt_tokens, reply.completion_tokens) == (30, 6)


@pytest.mark.parametrize("is_async", [True, False])
async def test_adk_adapter_wraps_plain_callables(is_async: bool) -> None:
    response = {"text": "called", "usage_metadata": {"prompt_token_count": 6, "candidates_token_count": 2}}

    async def async_agent(message: str) -> dict[str, Any]:
        return response

    def sync_agent(message: str) -> dict[str, Any]:
        return response

    adapter = GoogleADKAdapter("fn", async_agent if is_async else sync_agent)
    reply = await adapter.act("hi")
    assert (reply.content, reply.prompt_tokens, reply.completion_tokens) == ("called", 6, 2)
    assert adapter.runner is None


async def test_adk_adapter_failures_are_traced(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    class Broken:
        async def run_async(self, *, user_id: str, session_id: str, new_message: Any) -> Any:
            raise RuntimeError("adk crashed")
            yield  # pragma: no cover - makes this an async generator

    class Silent:
        async def run_async(self, *, user_id: str, session_id: str, new_message: Any) -> Any:
            return
            yield  # pragma: no cover

    tracer = tracer_provider.get_tracer("t")
    with pytest.raises(RuntimeError, match="adk crashed"):
        await GoogleADKAdapter("b", Broken(), tracer=tracer).act("hi")
    with pytest.raises(ValueError, match="no events"):
        await GoogleADKAdapter("s", Silent(), tracer=tracer).act("hi")
    rows = spans(db_path, "agent.act")
    assert [r["status_code"] for r in rows] == ["ERROR", "ERROR"]
    assert {r["attributes"]["adapter_type"] for r in rows} == {"google_adk"}


# --------------------------------------------------------------------------- #
# 3. CrewAIAdapter
# --------------------------------------------------------------------------- #


async def test_crewai_adapter_reports_usage_in_agent_act_span(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    crew = FakeCrew(lambda text: "crew answer", usage=(15, 6))
    adapter = CrewAIAdapter("crew-1", crew, tracer=tracer_provider.get_tracer("t"))
    reply = await adapter.act("Audit the API.", sender_id="boss", run_id="run-crew")

    assert isinstance(adapter, BaseAgentAdapter) and isinstance(adapter, Participant)
    assert (reply.content, reply.prompt_tokens, reply.completion_tokens) == ("crew answer", 15, 6)
    assert (reply.sender_id, reply.recipient_id, reply.run_id, reply.model) == (
        "crew-1",
        "boss",
        "run-crew",
        "crewai",
    )
    assert crew.calls == [{"input": "Audit the API."}]

    [row] = spans(db_path, "agent.act")
    assert row["span_id"] == reply.span_id
    assert_valid_act_span(
        row,
        {"adapter_type": "crewai", "agent_id": "crew-1", "sender_id": "boss", "run_id": "run-crew"},
    )
    attrs = row["attributes"]
    assert (attrs["prompt_tokens"], attrs["completion_tokens"]) == (15, 6)
    assert attrs["token_source"] == "reported"


async def test_crewai_adapter_estimates_zero_filled_usage(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    crew = FakeCrew(lambda text: "x" * 41, input_key="topic")
    adapter = CrewAIAdapter("crew", crew, input_key="topic", tracer=tracer_provider.get_tracer("t"))
    reply = await adapter.act("y" * 10)
    assert crew.calls == [{"topic": "y" * 10}]
    assert (reply.prompt_tokens, reply.completion_tokens) == (3, 11)
    assert spans(db_path, "agent.act")[0]["attributes"]["token_source"] == "estimated"


async def test_crewai_adapter_supports_sync_agent_kickoff() -> None:
    class AgentShaped:
        """CrewAI Agent: kickoff(messages) returning a LiteAgentOutput."""

        role = "Reviewer"
        goal = "Find defects"
        llm = SimpleNamespace(model="gpt-4o-mini")

        def __init__(self) -> None:
            self.received: list[Any] = []

        def kickoff(self, messages: str | list[dict[str, str]]) -> Any:
            self.received.append(messages)
            return SimpleNamespace(
                raw="reviewed", usage_metrics={"prompt_tokens": 8, "completion_tokens": 3}
            )

    agent = AgentShaped()
    adapter = CrewAIAdapter("reviewer", agent)
    reply = await adapter.act("review this")
    assert agent.received == ["review this"]
    assert adapter.role_description == "Find defects" and reply.model == "gpt-4o-mini"
    assert (reply.content, reply.prompt_tokens, reply.completion_tokens) == ("reviewed", 8, 3)


async def test_crewai_adapter_wraps_plain_callables() -> None:
    reply = await CrewAIAdapter("fn", lambda message: f"echo {message}").act("abcd")
    assert (reply.content, reply.prompt_tokens, reply.completion_tokens) == ("echo abcd", 1, 3)


async def test_crewai_adapter_failures_are_traced(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    class Broken:
        async def kickoff_async(self, inputs: dict[str, Any] | None = None) -> Any:
            raise RuntimeError("crew crashed")

    class Empty:
        def kickoff(self, inputs: dict[str, Any] | None = None) -> Any:
            return None

    tracer = tracer_provider.get_tracer("t")
    with pytest.raises(RuntimeError, match="crew crashed"):
        await CrewAIAdapter("b", Broken(), tracer=tracer).act("hi")
    with pytest.raises(ValueError, match="no output"):
        await CrewAIAdapter("e", Empty(), tracer=tracer).act("hi")
    rows = spans(db_path, "agent.act")
    assert [r["status_code"] for r in rows] == ["ERROR", "ERROR"]
    assert {r["attributes"]["adapter_type"] for r in rows} == {"crewai"}


# --------------------------------------------------------------------------- #
# 4. Adapters inside StarTopology and ChainTopology
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("topology", ["star", "chain"])
@pytest.mark.parametrize("framework", ["google_adk", "crewai"])
async def test_adapters_run_inside_topologies(
    topology: str, framework: str, tracer_provider: TracerProvider, db_path: Path
) -> None:
    ids = ["lead", "worker_a", "worker_b"]
    build = adk_swarm if framework == "google_adk" else crewai_swarm
    agents = build(ids, tracer_provider, usage=(8, 3))
    result = await TopologyFactory.create(topology, agents, swarm_config(ids)).run("Plan a launch.")

    assert result.total_hops == (5 if topology == "star" else 3)
    assert result.total_tokens == 11 * result.total_hops
    assert result.final_output and not result.budget_exceeded
    [root] = spans(db_path, "topology.run")
    acts = spans(db_path, "agent.act")
    assert len(acts) == result.total_hops
    assert all(a["parent_span_id"] == root["span_id"] for a in acts)
    assert {a["span_id"] for a in acts} == {e["span_id"] for e in result.transcript}
    for act in acts:
        attrs = act["attributes"]
        assert_valid_act_span(
            act,
            {
                "adapter_type": framework,
                "agent_id": attrs["agent_id"],
                "sender_id": attrs["sender_id"],
                "run_id": result.run_id,
            },
        )
        assert attrs["agent_id"] in ids
        assert (attrs["prompt_tokens"], attrs["completion_tokens"]) == (8, 3)
    if topology == "chain":
        assert [a["attributes"]["agent_id"] for a in acts] == ids
        assert [a["attributes"]["sender_id"] for a in acts] == ["USER", "lead", "worker_a"]


@pytest.mark.parametrize("topology", ["star", "chain"])
async def test_mixed_adk_and_crewai_swarm(
    topology: str, tracer_provider: TracerProvider, db_path: Path
) -> None:
    ids = ["adk_lead", "crew_one", "crew_two"]
    agents: dict[str, Participant] = {**adk_swarm(ids[:1], tracer_provider)}
    agents |= crewai_swarm(ids[1:], tracer_provider)

    result = await TopologyFactory.create(topology, agents, swarm_config(ids)).run("Coordinate.")

    assert result.total_hops > 0 and not result.budget_exceeded
    [root] = spans(db_path, "topology.run")
    acts = spans(db_path, "agent.act")
    assert all(a["parent_span_id"] == root["span_id"] for a in acts)
    assert {a["attributes"]["adapter_type"] for a in acts} == {"google_adk", "crewai"}
    assert {a["attributes"]["token_source"] for a in acts} == {"estimated"}
