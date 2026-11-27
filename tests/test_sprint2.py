"""Sprint 2 tests: the six topologies, hybrid routing, budgets, and trace hierarchy."""

from __future__ import annotations

import asyncio
import json
import sqlite3
from contextlib import closing
from collections.abc import Callable, Collection, Iterator, Sequence
from pathlib import Path
from typing import Any, get_args

import pytest
from opentelemetry.sdk.trace import TracerProvider

from agent_bench import (
    AgentFactory,
    BaseLLMProvider,
    ChatMessage,
    FrameworkConfig,
    LLMProviderError,
    LLMResponse,
    MockLLMProvider,
    RunResult,
    SkillRegistry,
    SwarmAgent,
    TopologyFactory,
    init_telemetry,
)
from agent_bench.config import RoutingMode, Topology
from agent_bench.llm import count_mock_tokens
from agent_bench.topologies import (
    BLACKBOARD,
    BROADCAST,
    USER,
    BlackboardState,
    BoardEntry,
    BusMessage,
    MessageBus,
    StarTopology,
    TreeTopology,
)
from agent_bench.topologies.base import signals_consensus

ROOT = Path(__file__).resolve().parents[1]
SAMPLE_CONFIG = ROOT / "configs" / "sample_profile.json"
SKILLS_DIR = ROOT / "skills"

TOPOLOGIES: list[str] = sorted(get_args(Topology))
TASK = "Inventory the exposed services on staging.example.internal"
TREE_IDS = ["director", "lead_a", "lead_b", "w1", "w2", "w3", "w4"]
TOOLS = {"dns_lookup": lambda host: "10.0.0.1", "port_inventory": lambda host: [22, 443]}


# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


class ScriptedProvider(BaseLLMProvider):
    """Replies with ``reply(agent_id, prompt)``, where agent_id comes from the
    ``agent:<id>`` persona. Records every call and peak concurrency."""

    def __init__(
        self,
        reply: Callable[[str, str], str] | None = None,
        *,
        latency_ms: float = 0.0,
        fail_for: Collection[str] = (),
    ) -> None:
        super().__init__("scripted")
        self.reply = reply or (lambda agent_id, prompt: f"{agent_id} answer")
        self.latency_ms = latency_ms
        self.fail_for = set(fail_for)
        self.calls: list[tuple[str, str]] = []
        self.in_flight = 0
        self.peak_in_flight = 0

    def prompts_for(self, agent_id: str) -> list[str]:
        return [prompt for aid, prompt in self.calls if aid == agent_id]

    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float = 0.2,
        max_output_tokens: int = 1024,
    ) -> LLMResponse:
        agent_id = messages[0].content.removeprefix("agent:")
        prompt = messages[-1].content
        self.calls.append((agent_id, prompt))
        if agent_id in self.fail_for:
            raise LLMProviderError(f"{agent_id} offline")
        self.in_flight += 1
        self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
        try:
            await asyncio.sleep(self.latency_ms / 1000)
        finally:
            self.in_flight -= 1
        content = self.reply(agent_id, prompt)
        return LLMResponse(
            content=content,
            prompt_tokens=sum(count_mock_tokens(m.content) for m in messages),
            completion_tokens=count_mock_tokens(content),
            latency_ms=self.latency_ms,
            model=self.model,
        )


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "logs" / "telemetry.db"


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


def sample_config(*, budget: int = 500_000) -> FrameworkConfig:
    data = json.loads(SAMPLE_CONFIG.read_text())
    data["base_compute_layer"]["max_token_budget_per_session"] = budget
    return FrameworkConfig.model_validate(data)


def swarm_config(
    agent_ids: Sequence[str], *, budget: int = 500_000, **overrides: Any
) -> FrameworkConfig:
    return FrameworkConfig.model_validate(
        {
            "project_id": "sprint2",
            "active_domain_poc": "tests",
            "selected_communication_topology": "star",
            "base_compute_layer": {"primary_model": "m", "max_token_budget_per_session": budget},
            "agent_swarm_factory": [{"agent_id": a, "role_persona": f"agent:{a}"} for a in agent_ids],
        }
        | overrides
    )


def build_agents(
    config: FrameworkConfig, provider: BaseLLMProvider, tracer_provider: TracerProvider | None = None
) -> dict[str, SwarmAgent]:
    return AgentFactory(
        config,
        SkillRegistry(SKILLS_DIR),
        TOOLS,
        llm_provider=provider,
        tracer_provider=tracer_provider,
    ).build()


async def run_sample(
    topology: str,
    tracer_provider: TracerProvider,
    *,
    budget: int = 500_000,
    routing_mode: RoutingMode = "llm",
    **run_kwargs: Any,
) -> RunResult:
    config = sample_config(budget=budget)
    agents = build_agents(config, MockLLMProvider(simulated_latency_ms=0), tracer_provider)
    topo = TopologyFactory.create(topology, agents, config, routing_mode)
    return await topo.run(TASK, **run_kwargs)


def edges(result: RunResult) -> list[tuple[str, str]]:
    return [(e["sender_id"], e["receiver_id"]) for e in result.transcript]


# --------------------------------------------------------------------------- #
# 1. TopologyFactory & construction
# --------------------------------------------------------------------------- #


def test_factory_registers_every_topology() -> None:
    assert TopologyFactory.available() == TOPOLOGIES


def test_factory_rejects_unknown_topology() -> None:
    config = sample_config()
    agents = build_agents(config, MockLLMProvider())
    with pytest.raises(ValueError, match=r"Unknown topology 'ring'.*'star'"):
        TopologyFactory.create("ring", agents, config)


def test_factory_routing_mode_defaults_to_config() -> None:
    assert sample_config().routing_mode == "llm"
    config = swarm_config(["c", "w"], routing_mode="deterministic")
    agents = build_agents(config, ScriptedProvider())

    topo = TopologyFactory.create("star", agents, config)
    assert isinstance(topo, StarTopology) and topo.routing_mode == "deterministic"
    assert TopologyFactory.create("star", agents, config, "llm").routing_mode == "llm"


def test_factory_passes_options_to_topology() -> None:
    config = swarm_config(TREE_IDS)
    agents = build_agents(config, ScriptedProvider())
    topo = TopologyFactory.create("tree", agents, config, branching_factor=3)
    assert isinstance(topo, TreeTopology)
    assert topo.children["director"] == ["lead_a", "lead_b", "w1"]


@pytest.mark.parametrize("topology", ["chain", "mesh", "blackboard", "debate"])
def test_deterministic_routing_rejected_where_unsupported(topology: str) -> None:
    config = sample_config()
    agents = build_agents(config, MockLLMProvider())
    with pytest.raises(ValueError, match="only supports routing_mode='llm'"):
        TopologyFactory.create(topology, agents, config, "deterministic")


@pytest.mark.parametrize(("topology", "minimum"), [("star", 2), ("tree", 2), ("mesh", 2), ("debate", 3)])
def test_topologies_enforce_minimum_agents(topology: str, minimum: int) -> None:
    config = swarm_config([f"a{i}" for i in range(minimum - 1)])
    agents = build_agents(config, ScriptedProvider())
    with pytest.raises(ValueError, match=f"at least {minimum} agents"):
        TopologyFactory.create(topology, agents, config)


@pytest.mark.parametrize("topology", ["chain", "blackboard"])
async def test_single_agent_topologies_run(topology: str) -> None:
    config = swarm_config(["solo"])
    agents = build_agents(config, ScriptedProvider())
    result = await TopologyFactory.create(topology, agents, config).run(TASK, max_rounds=1)
    assert result.total_hops == 1


async def test_run_rejects_non_positive_max_rounds() -> None:
    config = sample_config()
    topo = TopologyFactory.create("mesh", build_agents(config, MockLLMProvider()), config)
    with pytest.raises(ValueError, match="max_rounds"):
        await topo.run(TASK, max_rounds=0)


def test_tree_rejects_bad_branching_factor() -> None:
    config = swarm_config(TREE_IDS)
    with pytest.raises(ValueError, match="branching_factor"):
        TreeTopology(build_agents(config, ScriptedProvider()), config, branching_factor=0)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("CONSENSUS: port 22 is exposed", True),
        ("  **Consensus** reached", True),
        ("I do not agree. Reply CONSENSUS if you do.", False),
        ("", False),
    ],
)
def test_signals_consensus_is_a_prefix_match(text: str, expected: bool) -> None:
    assert signals_consensus(text) is expected


# --------------------------------------------------------------------------- #
# 2. End-to-end execution of all six topologies
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("topology", TOPOLOGIES)
async def test_every_topology_runs_end_to_end(
    topology: str, tracer_provider: TracerProvider
) -> None:
    result = await run_sample(topology, tracer_provider, run_id=f"e2e-{topology}")

    assert isinstance(result, RunResult)
    assert (result.run_id, result.topology, result.routing_mode) == (f"e2e-{topology}", topology, "llm")
    assert result.total_hops > 0 and result.total_hops == len(result.transcript)
    assert result.final_output
    assert not result.budget_exceeded
    assert result.duration_ms > 0

    assert [e["hop"] for e in result.transcript] == list(range(1, result.total_hops + 1))
    hop_keys = {
        "hop", "round", "sender_id", "receiver_id", "content", "tokens", "span_id",
        # Per-hop cost inputs and policy counts (Phase 1.3).
        "prompt_tokens", "completion_tokens", "model", "tool_calls", "policy_blocks",
    }
    assert all(set(e) == hop_keys for e in result.transcript)
    assert all(
        e["tokens"] == e["prompt_tokens"] + e["completion_tokens"] for e in result.transcript
    )
    assert result.total_tokens == result.total_prompt_tokens + result.total_completion_tokens
    assert result.total_tokens == sum(e["tokens"] for e in result.transcript)
    assert result.total_tool_calls == sum(e["tool_calls"] for e in result.transcript)
    assert result.policy_blocks == 0


# --------------------------------------------------------------------------- #
# 3. Hybrid routing: deterministic vs. LLM
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("topology", "agent_ids"),
    [("star", ["commander", "w1", "w2", "w3"]), ("tree", TREE_IDS)],
)
async def test_deterministic_routing_uses_fewer_tokens(
    topology: str, agent_ids: list[str]
) -> None:
    config = swarm_config(agent_ids)
    results = {}
    modes: tuple[RoutingMode, ...] = ("llm", "deterministic")
    for mode in modes:
        agents = build_agents(config, MockLLMProvider(simulated_latency_ms=0))
        results[mode] = await TopologyFactory.create(topology, agents, config, mode).run(TASK)

    llm, det = results["llm"], results["deterministic"]
    assert det.routing_mode == "deterministic" and llm.routing_mode == "llm"
    assert 0 < det.total_tokens < llm.total_tokens
    assert det.total_hops < llm.total_hops
    assert det.converged and llm.converged


async def test_star_deterministic_fans_out_in_parallel_without_commander_llm() -> None:
    workers = ["w1", "w2", "w3", "w4"]
    config = swarm_config(["commander", *workers])
    provider = ScriptedProvider(latency_ms=20)
    topo = TopologyFactory.create("star", build_agents(config, provider), config, "deterministic")

    result = await topo.run(TASK)

    assert provider.peak_in_flight == len(workers)
    assert provider.prompts_for("commander") == []
    assert all(provider.prompts_for(w) == [f"Task: {TASK}"] for w in workers)
    assert sorted(edges(result)) == [(w, "commander") for w in workers]
    for w in workers:
        assert f"[{w}]\n{w} answer" in result.final_output


async def test_star_llm_commander_briefs_workers_and_synthesises() -> None:
    config = swarm_config(["commander", "w1", "w2"])
    provider = ScriptedProvider(lambda aid, prompt: f"{aid} says hi")
    result = await TopologyFactory.create("star", build_agents(config, provider), config).run(TASK)

    assert result.total_hops == 5  # 2 briefs + 2 reports + 1 synthesis
    assert edges(result)[-1] == ("commander", USER)
    assert result.final_output == "commander says hi"
    brief = "Instructions from commander:\ncommander says hi"
    assert all(brief in p for p in provider.prompts_for("w1"))
    synthesis = provider.prompts_for("commander")[-1]
    assert "[w1]\nw1 says hi" in synthesis and "[w2]\nw2 says hi" in synthesis


# --------------------------------------------------------------------------- #
# 4. Structural isolation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("mode", ["llm", "deterministic"])
async def test_star_workers_never_talk_to_each_other(mode: RoutingMode) -> None:
    workers = {"w1", "w2", "w3"}
    config = swarm_config(["commander", *sorted(workers)])
    topo = TopologyFactory.create("star", build_agents(config, ScriptedProvider()), config, mode)
    result = await topo.run(TASK)

    assert result.total_hops > 0
    for sender, receiver in edges(result):
        assert not (sender in workers and receiver in workers)
        assert "commander" in (sender, receiver)


@pytest.mark.parametrize("mode", ["llm", "deterministic"])
async def test_tree_messages_follow_parent_child_edges(mode: RoutingMode) -> None:
    config = swarm_config(TREE_IDS)
    provider = ScriptedProvider()
    topo = TopologyFactory.create("tree", build_agents(config, provider), config, mode)
    assert isinstance(topo, TreeTopology)
    assert topo.children == {
        "director": ["lead_a", "lead_b"],
        "lead_a": ["w1", "w2"],
        "lead_b": ["w3", "w4"],
        "w1": [],
        "w2": [],
        "w3": [],
        "w4": [],
    }

    result = await topo.run(TASK)

    parent_of = {c: p for p, kids in topo.children.items() for c in kids}
    for sender, receiver in edges(result):
        is_edge = parent_of.get(receiver) == sender or parent_of.get(sender) == receiver
        assert is_edge or (sender, receiver) == ("director", USER)

    if mode == "llm":
        assert result.total_hops == 13  # 6 briefs + 4 leaf reports + 3 syntheses
        assert edges(result)[-1] == ("director", USER)
    else:
        assert result.total_hops == 4
        assert {s for s, _ in edges(result)} == {"w1", "w2", "w3", "w4"}
        assert provider.prompts_for("director") == provider.prompts_for("lead_a") == []
        assert "[lead_a]\n[w1]\nw1 answer" in result.final_output


async def test_chain_runs_strictly_in_linear_order() -> None:
    ids = ["a0", "a1", "a2"]
    config = swarm_config(ids)
    provider = ScriptedProvider(lambda aid, prompt: f"{aid} output")
    result = await TopologyFactory.create("chain", build_agents(config, provider), config).run(TASK)

    assert edges(result) == [("a0", "a1"), ("a1", "a2"), ("a2", USER)]
    assert [aid for aid, _ in provider.calls] == ids
    assert provider.calls[0][1] == TASK
    assert "Input from a0:\na0 output" in provider.calls[1][1]
    assert "Input from a1:\na1 output" in provider.calls[2][1]
    assert result.final_output == "a2 output"
    assert result.converged


async def test_blackboard_writes_go_through_state(monkeypatch: pytest.MonkeyPatch) -> None:
    appended: list[tuple[int, str, str]] = []
    original = BlackboardState.append

    async def spy(self: BlackboardState, round_no: int, agent_id: str, content: str) -> BoardEntry:
        appended.append((round_no, agent_id, content))
        return await original(self, round_no, agent_id, content)

    monkeypatch.setattr(BlackboardState, "append", spy)
    config = swarm_config(["a", "b", "c"])
    provider = ScriptedProvider(lambda aid, prompt: f"{aid} insight")
    result = await TopologyFactory.create("blackboard", build_agents(config, provider), config).run(
        TASK, max_rounds=2
    )

    assert result.total_hops == 6 and not result.converged
    logged = [(e["round"], e["sender_id"], e["content"]) for e in result.transcript]
    assert sorted(appended) == sorted(logged)
    assert all(e["receiver_id"] == BLACKBOARD for e in result.transcript)
    assert all("Shared blackboard:\n(empty)" in p for _, p in provider.calls[:3])
    assert all("[round 1] b:\nb insight" in p for _, p in provider.calls[3:])
    assert result.final_output.count("insight") == 6


async def test_blackboard_converges_when_every_agent_signals_consensus() -> None:
    def reply(aid: str, prompt: str) -> str:
        return "CONSENSUS the board is complete" if "[round 1]" in prompt else f"{aid} insight"

    config = swarm_config(["a", "b"])
    result = await TopologyFactory.create(
        "blackboard", build_agents(config, ScriptedProvider(reply)), config
    ).run(TASK, max_rounds=5)

    assert result.converged
    assert result.total_hops == 4
    assert {e["round"] for e in result.transcript} == {1, 2}


async def test_blackboard_state_is_safe_under_concurrent_appends() -> None:
    board = BlackboardState()

    async def write(i: int) -> None:
        await asyncio.sleep(0)
        await board.append(1, f"agent{i}", f"note {i}")

    await asyncio.gather(*(write(i) for i in range(100)))
    snapshot = await board.snapshot()
    assert isinstance(snapshot, tuple) and len(snapshot) == 100
    assert {e.content for e in snapshot} == {f"note {i}" for i in range(100)}
    with pytest.raises(Exception):  # frozen pydantic model
        snapshot[0].content = "tampered"  # type: ignore[misc]
    assert BlackboardState.render(snapshot[:1]) == "[round 1] agent0:\nnote 0"


# --------------------------------------------------------------------------- #
# 5. Mesh & debate dynamics
# --------------------------------------------------------------------------- #


async def test_message_bus_delivers_to_every_peer_but_the_sender() -> None:
    bus = MessageBus(["a", "b", "c"])
    await bus.broadcast(BusMessage(1, "c", "from c"))
    await bus.broadcast(BusMessage(1, "a", "from a"))

    assert bus.drain("b") == [BusMessage(1, "a", "from a"), BusMessage(1, "c", "from c")]
    assert bus.drain("a") == [BusMessage(1, "c", "from c")]
    assert bus.drain("b") == []


async def test_mesh_broadcasts_every_round_until_max_rounds() -> None:
    config = swarm_config(["a", "b", "c"])
    provider = ScriptedProvider(lambda aid, prompt: f"{aid} view {prompt.count('[')}")
    result = await TopologyFactory.create("mesh", build_agents(config, provider), config).run(
        TASK, max_rounds=3
    )

    assert result.total_hops == 9 and not result.converged
    assert [e["round"] for e in result.transcript] == [1, 1, 1, 2, 2, 2, 3, 3, 3]
    assert all(e["receiver_id"] == BROADCAST for e in result.transcript)

    first, second = provider.prompts_for("a")[:2]
    assert first == TASK
    assert "Your previous answer:\na view 0" in second
    assert "[b]\nb view 0" in second and "[c]\nc view 0" in second and "[a]" not in second


async def test_mesh_converges_on_unanimous_consensus() -> None:
    def reply(aid: str, prompt: str) -> str:
        return "CONSENSUS port 443" if "Messages from peers" in prompt else f"{aid} draft"

    config = swarm_config(["a", "b", "c"])
    result = await TopologyFactory.create(
        "mesh", build_agents(config, ScriptedProvider(reply)), config
    ).run(TASK, max_rounds=5)

    assert result.converged and result.total_hops == 6
    assert result.final_output.count("CONSENSUS port 443") == 3


async def test_mesh_requires_unanimity() -> None:
    def reply(aid: str, prompt: str) -> str:
        return "CONSENSUS" if aid == "a" else f"{aid} still thinking"

    config = swarm_config(["a", "b"])
    result = await TopologyFactory.create(
        "mesh", build_agents(config, ScriptedProvider(reply)), config
    ).run(TASK, max_rounds=3)
    assert not result.converged and result.total_hops == 6


async def test_debate_reaches_consensus_through_the_judge() -> None:
    def reply(aid: str, prompt: str) -> str:
        if aid == "judge":
            return "CONSENSUS port 22" if "Round 2" in prompt else "pro is stronger"
        return f"{aid} position"

    config = swarm_config(["judge", "pro", "con"])
    provider = ScriptedProvider(reply)
    result = await TopologyFactory.create("debate", build_agents(config, provider), config).run(
        TASK, max_rounds=5
    )

    assert result.converged
    assert result.final_output == "CONSENSUS port 22"
    assert result.total_hops == 6  # 2 rounds x (2 debaters + judge)
    assert edges(result)[2] == ("judge", BROADCAST)
    rebuttal = provider.prompts_for("pro")[1]
    assert "Your previous position:\npro position" in rebuttal
    assert "Opposing positions:\n\n[con]\ncon position" in rebuttal
    assert "Judge's feedback:\npro is stronger" in rebuttal


async def test_debate_without_consensus_ends_with_final_verdict() -> None:
    config = swarm_config(["judge", "pro", "con", "skeptic"])
    provider = ScriptedProvider(lambda aid, prompt: f"{aid} disagrees")
    result = await TopologyFactory.create("debate", build_agents(config, provider), config).run(
        TASK, max_rounds=3
    )

    assert not result.converged
    assert result.total_hops == 12
    assert result.final_output == "judge disagrees"
    judge_prompts = provider.prompts_for("judge")
    assert "final round" in judge_prompts[-1] and "final round" not in judge_prompts[0]


# --------------------------------------------------------------------------- #
# 6. Token budget enforcement
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("topology", TOPOLOGIES)
async def test_budget_halts_every_topology_gracefully(
    topology: str, tracer_provider: TracerProvider, db_path: Path
) -> None:
    unlimited = await run_sample(topology, tracer_provider)
    limited = await run_sample(topology, tracer_provider, budget=10)

    assert limited.budget_exceeded and not limited.converged
    assert 0 < limited.total_hops < unlimited.total_hops
    assert limited.final_output == limited.transcript[-1]["content"]
    assert limited.total_tokens > 10

    roots = {r["attributes"]["run_id"]: r for r in fetch_spans(db_path, "topology.run")}
    root = roots[limited.run_id]
    assert root["status_code"] == "OK"
    assert root["attributes"]["budget_exceeded"] is True
    assert root["attributes"]["converged"] is False


async def test_run_budget_applies_even_when_agents_have_headroom() -> None:
    agents = build_agents(sample_config(), MockLLMProvider(simulated_latency_ms=0))
    assert all(a.token_budget.limit == 500_000 for a in agents.values())

    result = await TopologyFactory.create("chain", agents, sample_config(budget=10)).run(TASK)
    assert result.budget_exceeded and result.total_hops == 1


async def test_overshoot_on_the_final_call_is_still_reported() -> None:
    config = swarm_config(["solo"], budget=10)
    provider = ScriptedProvider(lambda aid, prompt: "a verbose answer " * 5)
    result = await TopologyFactory.create("chain", build_agents(config, provider), config).run(TASK)
    assert result.converged and result.budget_exceeded
    assert result.total_tokens > 10


# --------------------------------------------------------------------------- #
# 7. OpenTelemetry hierarchy in SQLite
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("topology", TOPOLOGIES)
async def test_topology_run_is_parent_of_every_agent_span(
    topology: str, tracer_provider: TracerProvider, db_path: Path
) -> None:
    result = await run_sample(topology, tracer_provider)

    roots = fetch_spans(db_path, "topology.run")
    assert len(roots) == 1
    root = roots[0]
    assert root["parent_span_id"] is None and root["status_code"] == "OK"
    assert root["attributes"] == {
        "run_id": result.run_id,
        "topology": topology,
        "routing_mode": "llm",
        "agent_count": 3,
        "max_rounds": 3,
        "total_hops": result.total_hops,
        "total_tokens": result.total_tokens,
        "converged": result.converged,
        "budget_exceeded": False,
        "total_tool_calls": result.total_tool_calls,
        "policy_blocks": 0,
    }
    assert len(result.run_id) == 32  # generated uuid4 hex

    acts = fetch_spans(db_path, "agent.act")
    assert len(acts) == result.total_hops
    assert all(a["parent_span_id"] == root["span_id"] for a in acts)
    assert all(a["trace_id"] == root["trace_id"] for a in acts)
    assert all(a["attributes"]["run_id"] == result.run_id for a in acts)
    assert {a["span_id"] for a in acts} == {e["span_id"] for e in result.transcript}


async def test_concurrent_runs_keep_separate_traces(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    config = sample_config()
    agents = build_agents(config, MockLLMProvider(simulated_latency_ms=2), tracer_provider)
    topo = TopologyFactory.create("star", agents, config, "deterministic")
    await asyncio.gather(topo.run(TASK, run_id="r1"), topo.run(TASK, run_id="r2"))

    roots = {r["attributes"]["run_id"]: r for r in fetch_spans(db_path, "topology.run")}
    assert set(roots) == {"r1", "r2"}
    assert roots["r1"]["trace_id"] != roots["r2"]["trace_id"]
    acts = fetch_spans(db_path, "agent.act")
    assert len(acts) == 4
    for act in acts:
        assert act["parent_span_id"] == roots[act["attributes"]["run_id"]]["span_id"]


async def test_failed_agent_propagates_only_after_siblings_settle(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    config = swarm_config(["commander", "broken", "slow"])
    provider = ScriptedProvider(latency_ms=20, fail_for={"broken"})
    topo = TopologyFactory.create(
        "star", build_agents(config, provider, tracer_provider), config, "deterministic"
    )
    with pytest.raises(LLMProviderError, match="broken offline"):
        await topo.run(TASK)

    root = fetch_spans(db_path, "topology.run")[0]
    assert root["status_code"] == "ERROR"
    assert root["attributes"]["total_hops"] == 1  # "slow" finished before the error surfaced
    acts = {a["attributes"]["agent_id"]: a for a in fetch_spans(db_path, "agent.act")}
    assert acts["broken"]["status_code"] == "ERROR" and acts["slow"]["status_code"] == "OK"
    assert all(a["parent_span_id"] == root["span_id"] for a in acts.values())
