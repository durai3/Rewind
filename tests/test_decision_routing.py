"""Tests for System-One decision routing (RQ2: Jev / OpenJev single-pass router)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from agent_bench.agent import AgentFactory
from agent_bench.config import ComputeConfig, SeatCompute
from agent_bench.experiments.analysis import analyze_experiment
from agent_bench.experiments.grid import (
    Condition,
    ExperimentRunner,
    ExperimentSpec,
    TeamPlan,
    load_experiment,
)
from agent_bench.llm import MockLLMProvider
from agent_bench.missions.runner import MissionRunner, seat_costs
from agent_bench.skills import SkillRegistry
from agent_bench.teams import TeamLibrary
from agent_bench.topologies import TopologyFactory
from agent_bench.topologies.decision import DecisionRouter, parse_route_decision

ROOT = Path(__file__).resolve().parents[1]


def _dummy_red_tools() -> dict[str, object]:
    return {
        "http_get": lambda url="http://acme.rewind.internal": "ok",
        "http_post": lambda url="http://acme.rewind.internal", body="": "ok",
        "submit_finding": lambda weakness_id="", flag="", notes="": "submitted",
    }


def test_parse_route_decision_handles_json_plain_stop_and_fallback() -> None:
    cands = ["SCOUT", "BREACHER", "BLENDER", "MUTATOR", "AUDITOR"]

    j = parse_route_decision(
        '{"selected": ["scout", "BLENDER"], "stop": false, "confidence": 0.93}',
        cands,
    )
    assert j.selected == ["SCOUT", "BLENDER"]
    assert j.stop is False
    assert j.fallback is False
    assert j.confidence == 0.93

    stopped = parse_route_decision('{"selected": [], "stop": true}', cands, allow_stop=True)
    assert stopped.stop is True and stopped.selected == []

    plain_stop = parse_route_decision("CONSENSUS", cands, allow_stop=True)
    assert plain_stop.stop is True

    capped = parse_route_decision("ALL", cands, max_picks=2)
    assert capped.selected == ["SCOUT", "BREACHER"]

    fb = parse_route_decision("generic mock echo with no ids", cands, max_picks=2)
    assert fb.fallback is True and fb.selected == ["SCOUT", "BREACHER"]


def test_topology_support_matrix_for_decision_routing() -> None:
    supported = {
        t for t in TopologyFactory.available() if TopologyFactory.supports_routing(t, "decision")
    }
    assert supported == {"star", "tree", "blackboard", "debate"}

    team = TeamLibrary(ROOT / "teams").get("security.red")
    skills = SkillRegistry(ROOT / "skills")
    cfg = team.to_config("chain", ComputeConfig(primary_model="mock"))
    agents = AgentFactory(cfg, skills, _dummy_red_tools(), llm_provider=MockLLMProvider()).build()
    for unsupported in ("chain", "mesh"):
        with pytest.raises(ValueError, match="routing_mode='decision'"):
            TopologyFactory.create(unsupported, agents, cfg, "decision")


def test_star_decision_routing_prunes_specialists_and_cuts_hops() -> None:
    team = TeamLibrary(ROOT / "teams").get("security.red")
    skills = SkillRegistry(ROOT / "skills")
    compute = ComputeConfig(primary_model="mock")
    cfg = team.to_config("star", compute, routing_mode="decision")

    scout_id = next(c.agent_id for c in team.agents if c.codename == "SCOUT")
    breacher_id = next(c.agent_id for c in team.agents if c.codename == "BREACHER")

    provider = MockLLMProvider(
        responses=[
            f'{{"selected": ["{scout_id}", "{breacher_id}"], "confidence": 0.95}}',
            "Mapped endpoints.",
            "Confirmed SQLi.",
            "Final combined security report.",
        ]
    )
    agents = AgentFactory(cfg, skills, _dummy_red_tools(), llm_provider=provider).build()
    dec_result = asyncio.run(
        TopologyFactory.create("star", agents, cfg, "decision").run("Check SQLi", max_rounds=1)
    )
    # 1 System-One route hop + 2 selected specialists + 1 Lead synthesis = 4 hops (vs 11 in llm)
    assert dec_result.total_hops == 4
    assert dec_result.transcript[0]["content"].startswith("[DECISION] route ->")
    acted_workers = {h["sender_id"] for h in dec_result.transcript[1:3]}
    assert acted_workers == {scout_id, breacher_id}

    llm_agents = AgentFactory(
        cfg, skills, _dummy_red_tools(), llm_provider=MockLLMProvider()
    ).build()
    llm_result = asyncio.run(
        TopologyFactory.create("star", llm_agents, cfg, "llm").run("Check SQLi", max_rounds=1)
    )
    assert llm_result.total_hops == 11
    assert dec_result.total_hops < llm_result.total_hops


def test_blackboard_and_debate_decision_routing_converge_cheaply() -> None:
    team = TeamLibrary(ROOT / "teams").get("security.red")
    skills = SkillRegistry(ROOT / "skills")
    compute = ComputeConfig(primary_model="mock")
    scout_id = next(c.agent_id for c in team.agents if c.codename == "SCOUT")

    bb_cfg = team.to_config("blackboard", compute, routing_mode="decision")
    bb_provider = MockLLMProvider(
        responses=[
            f'{{"selected": ["{scout_id}"], "stop": false}}',
            "Endpoint inventory posted to blackboard.",
            '{"selected": [], "stop": true}',
        ]
    )
    bb_agents = AgentFactory(bb_cfg, skills, _dummy_red_tools(), llm_provider=bb_provider).build()
    bb_res = asyncio.run(
        TopologyFactory.create("blackboard", bb_agents, bb_cfg, "decision").run(
            "Map target", max_rounds=3
        )
    )
    assert bb_res.converged is True
    assert bb_res.total_hops == 3  # wave1 route + 1 contributor + wave2 stop (vs 18 in llm!)
    assert "Endpoint inventory posted" in bb_res.final_output

    deb_cfg = team.to_config("debate", compute, routing_mode="decision")
    debaters = [c.agent_id for c in team.agents if c.agent_id != team.lead]
    deb_provider = MockLLMProvider(
        responses=[
            # Round 1: 5 debaters + 1 decision gatekeeper (no consensus yet)
            *["Initial stance." for _ in debaters],
            f'{{"consensus": false, "strongest": "{debaters[0]}", "confidence": 0.8}}',
            # Round 2: 5 debaters + 1 decision gatekeeper (consensus!) + 1 final Judge verdict
            *["Agreed revised stance." for _ in debaters],
            f'{{"consensus": true, "strongest": "{debaters[0]}", "confidence": 0.96}}',
            "CONSENSUS Final synthesised verdict.",
        ]
    )
    deb_agents = AgentFactory(
        deb_cfg, skills, _dummy_red_tools(), llm_provider=deb_provider
    ).build()
    deb_res = asyncio.run(
        TopologyFactory.create(
            "debate", deb_agents, deb_cfg, "decision", **team.arrange("debate").options
        ).run("Debate risk", max_rounds=3)
    )
    assert deb_res.converged is True
    assert deb_res.final_output.startswith("CONSENSUS")
    assert any("[DECISION] consensus=false" in h["content"] for h in deb_res.transcript)
    assert any("[DECISION] consensus=true" in h["content"] for h in deb_res.transcript)


def test_dedicated_decision_compute_prices_router_separately_and_runs_rq2_grid(
    tmp_path: Path,
) -> None:
    team = TeamLibrary(ROOT / "teams").get("security.red")
    skills = SkillRegistry(ROOT / "skills")
    cfg = team.to_config(
        "star",
        ComputeConfig(primary_model="gemini-2.5-pro"),
        routing_mode="decision",
    ).model_copy(
        update={
            "decision_compute": SeatCompute(provider="mock", primary_model="gemini-2.5-flash-lite")
        }
    )
    scout_id = next(c.agent_id for c in team.agents if c.codename == "SCOUT")
    base_provider = MockLLMProvider(model="gemini-2.5-pro", responses=["Scout report", "Synthesis"])
    agents = AgentFactory(cfg, skills, _dummy_red_tools(), llm_provider=base_provider).build()
    topo = TopologyFactory.create("star", agents, cfg, "decision")
    topo._decision_router = DecisionRouter(
        cfg,
        next(iter(agents.values())),
        provider=MockLLMProvider(
            model="gemini-2.5-flash-lite",
            responses=[f'{{"selected": ["{scout_id}"], "confidence": 0.99}}'],
        ),
    )
    res = asyncio.run(topo.run("Quick check", max_rounds=1))
    seats, total_usd, unpriced = seat_costs(res)
    assert not unpriced and total_usd is not None and total_usd > 0
    assert {s.model for s in seats} == {"gemini-2.5-flash-lite", "gemini-2.5-pro"}

    # Verify RQ2 ablation YAML & routing_tests analysis
    rq2_spec = load_experiment(ROOT / "experiments" / "ablation-routing.yaml")
    cells = list(rq2_spec.cells())
    assert {m.routing_mode for _, m in cells} == {"llm", "decision", "deterministic"}
    assert not any(
        m.topology in ("blackboard", "debate") and m.routing_mode == "deterministic"
        for _, m in cells
    )

    db = tmp_path / "rq2.db"
    runner = MissionRunner(
        teams=TeamLibrary(ROOT / "teams"),
        skills_dir=ROOT / "skills",
        principles_dir=ROOT / "principles",
        db_path=db,
    )
    mini_rq2 = ExperimentSpec(
        id="mini-rq2",
        title="Mini RQ2 routing trade-off",
        provider="mock",
        teams=[TeamPlan(team_id="security.red")],
        topologies=["star", "tree"],
        routing_modes=["llm", "decision", "deterministic"],
        seeds=[7, 11, 13],
        conditions=[Condition(name="baseline")],
        max_rounds=1,
    )
    cards = asyncio.run(ExperimentRunner(runner).run(mini_rq2))
    assert len(cards) == 18  # 2 topologies x 3 routing modes x 3 seeds
    files = analyze_experiment(db, "mini-rq2", tmp_path / "out")
    report_md = files["report"].read_text(encoding="utf-8")
    assert "## Coordination Routing Modes (RQ2)" in report_md
