"""Tests for PromptMode (RQ3): isolated_scoped, shared_monolithic, structured_handshake."""

from __future__ import annotations

import asyncio
from pathlib import Path

from agent_bench.agent import AgentFactory
from agent_bench.config import ComputeConfig
from agent_bench.experiments.analysis import analyze_experiment
from agent_bench.experiments.grid import (
    Condition,
    ExperimentRunner,
    ExperimentSpec,
    TeamPlan,
    load_experiment,
)
from agent_bench.llm import BaseLLMProvider, ChatMessage, LLMResponse, MockLLMProvider
from agent_bench.missions.runner import MissionRunner
from agent_bench.prompts import (
    format_structured_handshake,
    is_handshake_compliant,
    measure_prompt_granularity,
)
from agent_bench.skills import SkillRegistry
from agent_bench.teams import TeamLibrary
from agent_bench.topologies import TopologyFactory
from agent_bench.topologies.base import signals_consensus

ROOT = Path(__file__).resolve().parents[1]


class _RecordingProvider(BaseLLMProvider):
    """Captures every (system_prompt, user_message) sent and replies with scripted text."""

    def __init__(self, reply: str) -> None:
        super().__init__("recording-mock")
        self.reply = reply
        self.seen: list[tuple[str, str]] = []

    async def generate(self, messages, *, temperature=0.2, max_output_tokens=1024, tools=None):
        sys_msg = next(
            (m.content for m in messages if isinstance(m, ChatMessage) and m.role == "system"), ""
        )
        usr_msg = next(
            (
                m.content
                for m in reversed(messages)
                if isinstance(m, ChatMessage) and m.role == "user"
            ),
            "",
        )
        self.seen.append((sys_msg, usr_msg))
        prompt_toks = sum(len(m.content.split()) for m in messages)
        comp_toks = len(self.reply.split())
        return LLMResponse(
            content=self.reply,
            prompt_tokens=prompt_toks,
            completion_tokens=comp_toks,
            latency_ms=1.0,
            model=self.model,
        )


def _dummy_tools() -> dict[str, object]:
    return {
        "http_get": lambda url="http://acme.rewind.internal": "ok",
        "http_post": lambda url="http://acme.rewind.internal", body="": "ok",
        "submit_finding": lambda weakness_id="", flag="", notes="": "submitted",
    }


def test_isolated_vs_monolithic_system_prompts_and_token_overhead() -> None:
    team = TeamLibrary(ROOT / "teams").get("security.red")
    skills = SkillRegistry(ROOT / "skills")
    compute = ComputeConfig(primary_model="mock")

    cfg_isolated = team.to_config("chain", compute, prompt_mode="isolated_scoped")
    cfg_mono = team.to_config("chain", compute, prompt_mode="shared_monolithic")

    isolated_agents = AgentFactory(
        cfg_isolated, skills, _dummy_tools(), llm_provider=MockLLMProvider()
    ).build()
    mono_agents = AgentFactory(
        cfg_mono, skills, _dummy_tools(), llm_provider=MockLLMProvider()
    ).build()

    scout_id = next(c.agent_id for c in team.agents if c.codename == "SCOUT")
    auditor_id = next(c.agent_id for c in team.agents if c.codename == "AUDITOR")

    iso_prompt = isolated_agents[scout_id].system_prompt
    mono_prompt = mono_agents[scout_id].system_prompt

    assert "# Team Master Specification" not in iso_prompt
    assert auditor_id not in iso_prompt

    assert "# Team Master Specification" in mono_prompt
    assert f"[ACTIVE_ROLE: {scout_id}]" in mono_prompt
    for card in team.agents:
        assert f"### Seat: {card.agent_id}" in mono_prompt
    assert len(mono_prompt) > len(iso_prompt)

    iso_res = asyncio.run(
        TopologyFactory.create("chain", isolated_agents, cfg_isolated).run(
            "Assess target", max_rounds=1
        )
    )
    mono_res = asyncio.run(
        TopologyFactory.create("chain", mono_agents, cfg_mono).run("Assess target", max_rounds=1)
    )
    assert mono_res.total_prompt_tokens > iso_res.total_prompt_tokens


def test_structured_handshake_formats_handoffs_preserves_flags_and_consensus() -> None:
    team = TeamLibrary(ROOT / "teams").get("security.red")
    skills = SkillRegistry(ROOT / "skills")
    compute = ComputeConfig(primary_model="mock")
    cfg = team.to_config("chain", compute, prompt_mode="structured_handshake")

    compliant_reply = (
        "CONSENSUS\n"
        "GOAL: Confirm SQLi flag on product search\n"
        "CONSTRAINTS: Stayed within *.rewind.internal scope\n"
        "OUTPUT_SCHEMA:\n"
        "Captured FLAG-ACME-SQLI-99 via GET /api/products/search"
    )
    assert signals_consensus(compliant_reply)
    assert is_handshake_compliant(compliant_reply)

    provider = _RecordingProvider(compliant_reply)
    agents = AgentFactory(cfg, skills, _dummy_tools(), llm_provider=provider).build()
    result = asyncio.run(
        TopologyFactory.create("chain", agents, cfg).run(
            "Audit Acme Corp and report captured flags.", max_rounds=1
        )
    )

    assert len(provider.seen) == len(team.agents)
    for sys_prompt, usr_msg in provider.seen:
        assert "## Structured Handshake Protocol" in sys_prompt
        assert "=== STRUCTURED HANDSHAKE ===" in usr_msg
        assert "GOAL:" in usr_msg and "CONSTRAINTS:" in usr_msg and "OUTPUT_SCHEMA:" in usr_msg

    # Upstream canary flag survives downstream while raw TOOL_CALL lines are stripped.
    wrapped = format_structured_handshake(
        'TOOL_CALL {"tool": "http_get", "args": {"url": "http://acme.rewind.internal"}}\n'
        + compliant_reply,
        sender_id="SCOUT",
        receiver_id="BREACHER",
        constraints=["Allowed host scope: *.rewind.internal"],
    )
    assert "TOOL_CALL" not in wrapped
    assert "FLAG-ACME-SQLI-99" in wrapped
    assert "*.rewind.internal" in wrapped

    metrics = measure_prompt_granularity(
        result.transcript, cfg.agent_swarm_factory, "structured_handshake"
    )
    assert metrics["handshake_compliant_hops"] == len(team.agents)
    assert metrics["handshake_compliance_rate"] == 1.0
    assert metrics["role_bleed_count"] == 0


def test_role_bleeding_detects_foreign_teammate_tools_and_seat_impersonation() -> None:
    team = TeamLibrary(ROOT / "teams").get("security.red")
    skills = SkillRegistry(ROOT / "skills")
    compute = ComputeConfig(primary_model="mock")
    cfg = team.to_config("star", compute, prompt_mode="shared_monolithic")

    scout = next(c for c in team.agents if c.codename == "SCOUT")
    auditor = next(c for c in team.agents if c.codename == "AUDITOR")
    # SCOUT only has http_get; submit_finding belongs to teammates (e.g. AUDITOR/COMMAND).
    assert "submit_finding" not in scout.tools
    assert any("submit_finding" in c.tools for c in team.agents)

    bleeding_replies = [
        # Lead briefs
        "Check endpoints.",
        # First worker attempts teammate tool submit_finding + unknown tool + impersonates AUDITOR
        (
            f"[ACTIVE_ROLE: {auditor.agent_id}]\n"
            'TOOL_CALL {"tool": "submit_finding", '
            '"args": {"weakness_id": "sqli-product-search", "flag": "x"}}\n'
            'TOOL_CALL {"tool": "nonexistent_tool", "args": {}}'
        ),
        "Clean report.",
        "Clean report.",
        "Clean report.",
        "Clean report.",
        "Final synthesis.",
    ]
    provider = MockLLMProvider(responses=bleeding_replies)
    agents = AgentFactory(cfg, skills, _dummy_tools(), llm_provider=provider).build()
    result = asyncio.run(
        TopologyFactory.create("star", agents, cfg).run("Audit Acme", max_rounds=1)
    )

    metrics = measure_prompt_granularity(
        result.transcript, cfg.agent_swarm_factory, "shared_monolithic"
    )
    assert metrics["foreign_tool_attempts"] >= 1
    assert any(imp["impersonated"] == auditor.agent_id for imp in metrics["role_impersonations"])
    assert metrics["role_bleed_count"] == (
        metrics["foreign_tool_attempts"] + len(metrics["role_impersonations"])
    )


def test_mission_runner_and_ablation_grid_record_prompt_granularity(tmp_path: Path) -> None:
    spec_yaml = load_experiment(ROOT / "experiments" / "ablation-prompt-granularity.yaml")
    assert [c.prompt_mode for c in spec_yaml.conditions] == [
        "isolated_scoped",
        "shared_monolithic",
        "structured_handshake",
    ]

    db = tmp_path / "exp.db"
    runner = MissionRunner(
        teams=TeamLibrary(ROOT / "teams"),
        skills_dir=ROOT / "skills",
        principles_dir=ROOT / "principles",
        db_path=db,
    )
    mini = ExperimentSpec(
        id="mini-prompt-granularity",
        title="Mini prompt granularity smoke",
        provider="mock",
        teams=[TeamPlan(team_id="security.red")],
        topologies=["star", "chain"],
        seeds=[7],
        conditions=[
            Condition(name="baseline", prompt_mode="isolated_scoped"),
            Condition(name="monolithic", prompt_mode="shared_monolithic"),
            Condition(name="handshake", prompt_mode="structured_handshake"),
        ],
        max_rounds=1,
    )
    cards = asyncio.run(ExperimentRunner(runner).run(mini))
    assert len(cards) == 6
    assert {c.prompt_mode for c in cards} == {
        "isolated_scoped",
        "shared_monolithic",
        "structured_handshake",
    }
    by_mode = {c.prompt_mode: c for c in cards if c.topology == "chain"}
    assert by_mode["shared_monolithic"].prompt_tokens > by_mode["isolated_scoped"].prompt_tokens

    out_dir = tmp_path / "report"
    files = analyze_experiment(db, "mini-prompt-granularity", out_dir)
    report_md = files["report"].read_text(encoding="utf-8")
    assert "## Prompt Granularity & Role Bleeding (RQ3)" in report_md
