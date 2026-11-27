"""Live run events and topology graphs (Phase 1.4)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_bench.agent import AgentFactory, AgentMessage
from agent_bench.config import AgentProfile, ComputeConfig, FrameworkConfig
from agent_bench.events import EventEmitter, RunEvent, emit, emitting, listening
from agent_bench.llm import MockLLMProvider
from agent_bench.principles import PrincipleLibrary
from agent_bench.skills import LOAD_SKILL_TOOL, SkillRegistry
from agent_bench.topologies import BLACKBOARD, TopologyFactory

ROOT = Path(__file__).resolve().parents[1]
IDS = ["LEAD", "A1", "A2", "A3", "A4", "A5"]


def config(n: int = 6, **updates: object) -> FrameworkConfig:
    return FrameworkConfig(
        project_id="events",
        active_domain_poc="test",
        selected_communication_topology="star",
        base_compute_layer=ComputeConfig(primary_model="mock"),
        agent_swarm_factory=[
            AgentProfile(agent_id=aid, role_persona=f"Role {aid}") for aid in IDS[:n]
        ],
        **updates,  # type: ignore[arg-type]
    )


def build(cfg: FrameworkConfig, responses: list[str] | None = None, tools=None, **kw):
    return AgentFactory(
        cfg,
        SkillRegistry(ROOT / "skills"),
        tools or {},
        llm_provider=MockLLMProvider("mock", responses=responses),
        principle_library=PrincipleLibrary(ROOT / "principles"),
        **kw,
    ).build()


def test_emit_is_a_no_op_without_an_emitter() -> None:
    assert not listening()
    assert emit("RUN_STARTED", run_id="x") is None


def test_emitter_numbers_events_and_survives_a_broken_sink() -> None:
    seen: list[RunEvent] = []

    def sink(event: RunEvent) -> None:
        seen.append(event)
        raise RuntimeError("viewer crashed")

    emitter = EventEmitter(sink)
    with emitting(emitter):
        assert listening()
        first = emit("RUN_STARTED", run_id="r", topology="star")
        second = emit("RUN_FINISHED", run_id="r")
    assert not listening()
    assert first is not None and second is not None
    assert [e.seq for e in seen] == [1, 2]
    assert seen[0].data == {"topology": "star"}


@pytest.mark.parametrize(
    ("topology", "edge_count"),
    [("star", 5), ("tree", 5), ("chain", 5), ("mesh", 15), ("blackboard", 6), ("debate", 15)],
)
def test_every_topology_publishes_its_graph(topology: str, edge_count: int) -> None:
    agents = build(config())
    graph = TopologyFactory.create(topology, agents, config()).graph()
    assert [n["id"] for n in graph["nodes"]] == IDS
    assert len(graph["edges"]) == edge_count
    endpoints = {node for edge in graph["edges"] for node in edge}
    assert endpoints == set(IDS) | ({BLACKBOARD} if topology == "blackboard" else set())


def test_star_and_tree_edges_follow_the_hierarchy() -> None:
    agents = build(config())
    star = TopologyFactory.create("star", agents, config())
    assert star.edges() == [("LEAD", w) for w in IDS[1:]]
    tree = TopologyFactory.create("tree", agents, config())
    assert tree.edges() == [
        ("LEAD", "A1"), ("LEAD", "A2"), ("A1", "A3"), ("A1", "A4"), ("A2", "A5"),
    ]


@pytest.mark.parametrize("topology", ["star", "tree", "mesh", "chain", "blackboard", "debate"])
async def test_run_streams_a_consistent_event_sequence(topology: str) -> None:
    events: list[RunEvent] = []
    agents = build(config())
    with emitting(EventEmitter(events.append)):
        result = await TopologyFactory.create(topology, agents, config()).run(
            "Solve it.", run_id="run-1", max_rounds=2
        )

    types = [e.type for e in events]
    assert types[0] == "RUN_STARTED" and types[-1] == "RUN_FINISHED"
    assert [e.seq for e in events] == list(range(1, len(events) + 1))
    assert all(e.run_id == "run-1" for e in events)
    assert types.count("STEP_STARTED") == types.count("STEP_FINISHED") == result.total_hops

    started = events[0].data
    assert started["topology"] == topology and started["graph"]["nodes"][0]["id"] == "LEAD"

    steps = [e for e in events if e.type == "STEP_FINISHED"]
    assert [s.data["hop"] for s in steps] == list(range(1, result.total_hops + 1))
    assert [s.agent_id for s in steps] == [t["sender_id"] for t in result.transcript]
    assert sum(s.data["prompt_tokens"] + s.data["completion_tokens"] for s in steps) == (
        result.total_tokens
    )

    finished = events[-1].data
    assert finished["total_hops"] == result.total_hops
    assert finished["converged"] == result.converged
    assert finished["prompt_tokens"] == result.total_prompt_tokens


async def test_tool_policy_and_skill_events() -> None:
    profile = AgentProfile(
        agent_id="TRADER",
        role_persona="Trader",
        assigned_tools=["place_market_order"],
        assigned_skills=["secure_python_coding"],  # 2.5k chars: longer than the tool cap
        principles=["fin.max-order-size"],
    )
    cfg = config(1).model_copy(
        update={"agent_swarm_factory": [profile], "skill_mode": "progressive"}
    )

    def call(tool: str, **args: object) -> str:
        return "TOOL_CALL " + json.dumps({"tool": tool, "args": args})

    reply = "\n".join(
        [
            call(LOAD_SKILL_TOOL, name="secure-python-coding"),
            call("place_market_order", side="buy", quantity=9000),
            call("place_market_order", side="buy", quantity=10),
        ]
    )
    agents = build(cfg, [reply], {"place_market_order": lambda side, quantity: "filled"})
    events: list[RunEvent] = []
    with emitting(EventEmitter(events.append)):
        message: AgentMessage = await agents["TRADER"].act("Trade.", run_id="r")

    tool_events = [e for e in events if e.type == "TOOL_CALL_RESULT"]
    assert [(e.data["tool"], e.data["ok"], e.data["blocked"]) for e in tool_events] == [
        (LOAD_SKILL_TOOL, True, False),
        ("place_market_order", False, True),
        ("place_market_order", True, False),
    ]
    (blocked,) = [e for e in events if e.type == "POLICY_BLOCKED"]
    assert blocked.data["principle_id"] == "fin.max-order-size"
    assert blocked.data["rule"] == "max_value"

    (loaded,) = [e for e in events if e.type == "SKILL_LOADED"]
    skill_body = SkillRegistry(ROOT / "skills").load("secure-python-coding")
    assert loaded.data == {"skill": "secure-python-coding", "chars": len(skill_body)}
    assert len(skill_body) > 2000
    assert message.tool_calls[0].output == skill_body  # never truncated


async def test_failed_run_emits_run_error() -> None:
    class Exploding:
        agent_id = "BOOM"
        role_description = "fails"

        async def act(self, message: str, sender_id: str = "SYSTEM", run_id: str = "default"):
            raise RuntimeError("model down")

    events: list[RunEvent] = []
    topology = TopologyFactory.create("chain", {"BOOM": Exploding()}, config(1))
    with emitting(EventEmitter(events.append)), pytest.raises(RuntimeError, match="model down"):
        await topology.run("x", run_id="bad")
    assert [e.type for e in events] == ["RUN_STARTED", "STEP_STARTED", "RUN_ERROR"]
    assert events[-1].data == {"error": "RuntimeError: model down"}
