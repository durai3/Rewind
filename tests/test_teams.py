"""Agent Cards, team rosters, topology seats and seat-level models (Phase 1.5)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from agent_bench.agent import AgentFactory
from agent_bench.config import ComputeConfig, SeatCompute
from agent_bench.llm import GeminiLLMProvider, MockLLMProvider, OllamaLLMProvider
from agent_bench.missions.domains import build_sandbox
from agent_bench.principles import PrincipleLibrary
from agent_bench.sandboxes import BaseSandbox, FinanceSandbox
from agent_bench.skills import SkillRegistry
from agent_bench.teams import Team, TeamLibrary
from agent_bench.topologies import TopologyFactory

ROOT = Path(__file__).resolve().parents[1]
TEAMS = TeamLibrary(ROOT / "teams")
SKILLS = SkillRegistry(ROOT / "skills")
PRINCIPLES = PrincipleLibrary(ROOT / "principles")
MOCK = ComputeConfig(primary_model="mock")
TOPOLOGIES = ["star", "tree", "mesh", "chain", "blackboard", "debate"]
RED_TOOLS = build_sandbox("acme", {"mode": "red"}).get_tools()


def sandbox_for(team: Team) -> BaseSandbox:
    return build_sandbox(team.sandbox or team.domain, team.sandbox_options)


def tool_names(team: Team) -> set[str]:
    sandbox = sandbox_for(team)
    try:
        return set(sandbox.get_tools())
    finally:
        sandbox.close()


# --------------------------------------------------------------------------- #
# The shipped rosters
# --------------------------------------------------------------------------- #


def test_shipped_teams() -> None:
    teams = {team.team_id: team for team in TEAMS}
    assert set(teams) == {
        "security.red",
        "security.blue",
        "security.appsec",
        "finance.desk",
        "finance.trading",
        "software.studio",
    }
    assert all(len(team.agents) == 6 for team in teams.values())
    assert [t.team_id for t in TEAMS.for_domain("security")] == [
        "security.appsec",
        "security.blue",
        "security.red",
    ]
    assert all(team.ready for team in teams.values())
    assert teams["security.red"].sandbox == teams["security.blue"].sandbox == "acme"
    modes = [teams[t].sandbox_options["mode"] for t in ("security.red", "security.blue")]
    assert modes == ["red", "blue"]
    # Agent ids are unique everywhere; codenames within a team (both finance desks seat a CIO).
    agent_ids = [c.agent_id for t in teams.values() for c in t.agents]
    assert len(agent_ids) == len(set(agent_ids)) == 36
    assert all(len({c.codename for c in t.agents}) == 6 for t in teams.values())
    assert teams["finance.trading"].sandbox == "market"


@pytest.mark.parametrize("team", list(TEAMS), ids=lambda t: t.team_id)
def test_every_card_references_real_skills_and_principles(team: Team) -> None:
    PRINCIPLES.resolve(team.principles)
    for card in team.agents:
        PRINCIPLES.resolve(card.principles)
        for skill in card.skills:
            SKILLS.meta(skill)


@pytest.mark.parametrize("team", [t for t in TEAMS if t.ready], ids=lambda t: t.team_id)
def test_ready_teams_only_use_tools_their_sandbox_has(team: Team) -> None:
    available = tool_names(team)
    for card in team.agents:
        assert set(card.tools) <= available, (card.codename, set(card.tools) - available)


def test_only_the_finance_compliance_officer_can_halt() -> None:
    desk = TEAMS.get("finance.desk")
    holders = [c.agent_id for c in desk.agents if "trigger_circuit_breaker" in c.tools]
    assert holders == [desk.sandbox_options["regulator_id"]] == ["AGT-FIN-06-COMPLIANCE"]


@pytest.mark.parametrize("team", [t for t in TEAMS if t.ready], ids=lambda t: t.team_id)
@pytest.mark.parametrize("topology", TOPOLOGIES)
async def test_ready_team_runs_under_every_topology(team: Team, topology: str) -> None:
    config = team.to_config(topology, MOCK)
    sandbox = sandbox_for(team)
    try:
        agents = AgentFactory(
            config,
            SKILLS,
            sandbox.get_tools(),
            llm_provider=MockLLMProvider("mock", simulated_latency_ms=0),
            principle_library=PRINCIPLES,
            policy_rules=sandbox.policy_rules(),
        ).build()
        arrangement = team.arrange(topology)
        assert list(agents) == arrangement.order
        run = TopologyFactory.create(topology, agents, config, **arrangement.options)
        result = await run.run(team.default_task, max_rounds=2)
    finally:
        sandbox.close()
    assert result.total_hops >= 6
    assert {t["sender_id"] for t in result.transcript} == {c.agent_id for c in team.agents}


# --------------------------------------------------------------------------- #
# Seats
# --------------------------------------------------------------------------- #


def test_red_team_seats() -> None:
    red = TEAMS.get("security.red")
    short = lambda ids: [i.rsplit("-", 1)[-1] for i in ids]  # noqa: E731
    assert short(red.arrange("star").order) == [
        "COMMAND", "SCOUT", "BREACHER", "BLENDER", "MUTATOR", "AUDITOR",
    ]
    tree = red.arrange("tree")
    assert short(tree.order) == ["COMMAND", "SCOUT", "BLENDER", "BREACHER", "MUTATOR", "AUDITOR"]
    assert {short([k])[0]: short(v) for k, v in tree.options["children"].items()} == {
        "COMMAND": ["SCOUT", "BLENDER"],
        "SCOUT": ["BREACHER"],
        "BLENDER": ["MUTATOR", "AUDITOR"],
    }
    assert short(red.arrange("chain").order)[-1] == "COMMAND"
    stances = red.arrange("debate").options["stances"]
    assert set(stances) == {c.agent_id for c in red.agents} - {red.lead}
    assert stances["AGT-RED-06-AUDITOR"].startswith("challenge: Challenge every claimed finding")


def test_tree_topology_uses_the_teams_reporting_lines() -> None:
    red = TEAMS.get("security.red")
    config = red.to_config("tree", MOCK)
    agents = AgentFactory(
        config, SKILLS, RED_TOOLS, llm_provider=MockLLMProvider("m"),
        principle_library=PRINCIPLES,
    ).build()
    tree = TopologyFactory.create("tree", agents, config, **red.arrange("tree").options)
    assert tree.children["AGT-RED-02-SCOUT"] == ["AGT-RED-03-BREACHER"]
    assert tree.children["AGT-RED-03-BREACHER"] == []


async def test_debate_stances_reach_the_debaters() -> None:
    desk = TEAMS.get("finance.desk")
    config = desk.to_config("debate", MOCK)
    provider = MockLLMProvider("m", simulated_latency_ms=0)
    sandbox = FinanceSandbox(**desk.sandbox_options)
    agents = AgentFactory(
        config, SKILLS, sandbox.get_tools(), llm_provider=provider, principle_library=PRINCIPLES
    ).build()
    debate = TopologyFactory.create("debate", agents, config, **desk.arrange("debate").options)
    await debate.run("Should we buy?", max_rounds=1)
    # Debater prompts open with the task, then the side; the judge's opens with the positions.
    opening = "Task: Should we buy?\n\nYour side in this debate: "
    sides = [
        c[-1].content[len(opening) :].split(":")[0]
        for c in provider.calls
        if c[-1].content.startswith(opening)
    ]
    assert sorted(sides) == ["act", "act", "caution", "caution", "caution"]


def test_debate_rejects_stances_for_the_judge() -> None:
    desk = TEAMS.get("finance.desk")
    config = desk.to_config("debate", MOCK)
    agents = AgentFactory(
        config, SKILLS, FinanceSandbox(**desk.sandbox_options).get_tools(),
        llm_provider=MockLLMProvider("m"), principle_library=PRINCIPLES,
    ).build()
    with pytest.raises(ValueError, match="must name debaters"):
        TopologyFactory.create("debate", agents, config, stances={desk.lead: "x"})


def _team_dict(**changes: Any) -> dict[str, Any]:
    data = yaml.safe_load((ROOT / "teams" / "security" / "red.yaml").read_text())
    return data | changes


def _with_seat(data: dict[str, Any], index: int, **seat: Any) -> dict[str, Any]:
    data["agents"][index]["seats"] = data["agents"][index].get("seats", {}) | seat
    return data


@pytest.mark.parametrize(
    ("mutate", "error"),
    [
        (lambda d: d | {"lead": "NOBODY"}, "is not one of its agents"),
        (lambda d: d | {"agents": d["agents"] + [d["agents"][1]]}, "duplicate agent ids"),
        (lambda d: _with_seat(d, 1, tree_parent="AGT-RED-03-BREACHER"), "does not reach"),
        (lambda d: _with_seat(d, 1, tree_parent="GHOST"), "unknown agents"),
        (lambda d: _with_seat(d, 2, chain_position=1), "chain positions must be 1..6"),
        (lambda d: _with_seat(d, 2, debate_camp="neutral"), "undefined debate camps"),
        (lambda d: _with_seat(d, 0, debate_camp="attack"), "the lead has no tree parent"),
    ],
)
def test_roster_validation(mutate, error: str) -> None:
    with pytest.raises(ValidationError, match=error):
        Team.model_validate(mutate(_team_dict()))


def test_teams_without_seats_fall_back_to_defaults() -> None:
    data = _team_dict()
    for card in data["agents"]:
        card.pop("seats", None)
    team = Team.model_validate(data)
    assert team.arrange("tree").options == {}
    chain = team.arrange("chain").order
    assert chain[-1] == team.lead and chain[0] == "AGT-RED-02-SCOUT"


def test_library_checks_the_domain_folder(tmp_path: Path) -> None:
    (tmp_path / "finance").mkdir()
    (tmp_path / "finance" / "red.yaml").write_text(yaml.safe_dump(_team_dict()))
    with pytest.raises(ValueError, match="must match its folder"):
        list(TeamLibrary(tmp_path))
    with pytest.raises(KeyError, match="Unknown team"):
        TEAMS.get("nope")


# --------------------------------------------------------------------------- #
# Seat-level model mix
# --------------------------------------------------------------------------- #


def test_seat_compute_inherits_and_switching_provider_drops_provider_fields() -> None:
    base = ComputeConfig(
        primary_model="qwen3:8b", fallback_model="llama3.2:3b", provider="ollama",
        base_url="http://gpu:11434", max_token_budget_per_session=1234,
    )
    same = SeatCompute(primary_model="qwen3:32b").resolve(base)
    assert (same.provider, same.base_url, same.fallback_model) == (
        "ollama", "http://gpu:11434", "llama3.2:3b",
    )
    gemini = SeatCompute(provider="gemini", primary_model="gemini-x-pro").resolve(base)
    assert gemini.provider == "gemini" and gemini.fallback_model is None
    assert gemini.base_url == "http://localhost:11434"  # the default, ignored by Gemini
    assert gemini.max_token_budget_per_session == 1234


async def test_factory_builds_one_provider_per_distinct_seat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    data = _team_dict()
    data["agents"][0]["compute"] = {"provider": "gemini", "primary_model": "gemini-x-pro"}
    data["agents"][1]["compute"] = {"provider": "gemini", "primary_model": "gemini-x-pro"}
    data["agents"][2]["compute"] = {"primary_model": "qwen3:8b"}  # same as base: shared
    team = Team.model_validate(data)
    base = ComputeConfig(primary_model="qwen3:8b", provider="ollama")
    factory = AgentFactory(
        team.to_config("star", base), SKILLS, RED_TOOLS,
        principle_library=PRINCIPLES,
    )
    agents = factory.build()
    lead, scout, breacher = (agents[c["agent_id"]] for c in data["agents"][:3])
    assert isinstance(lead.llm_provider, GeminiLLMProvider)
    assert lead.llm_provider is scout.llm_provider
    assert isinstance(breacher.llm_provider, OllamaLLMProvider)
    assert breacher.llm_provider is factory.llm_provider
    assert len(factory.providers) == 2
    await factory.aclose()


def test_injected_provider_serves_every_seat() -> None:
    data = _team_dict()
    data["agents"][0]["compute"] = {"provider": "gemini", "primary_model": "gemini-x-pro"}
    team = Team.model_validate(data)
    injected = MockLLMProvider("m")
    agents = AgentFactory(
        team.to_config("star", MOCK), SKILLS, RED_TOOLS,
        llm_provider=injected, principle_library=PRINCIPLES,
    ).build()
    assert all(agent.llm_provider is injected for agent in agents.values())
