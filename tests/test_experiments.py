"""Phase 7: ablations, Agent Contagion, experiment grids and their analysis."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path

import pandas as pd
import pytest

from agent_bench.agent import AgentFactory
from agent_bench.cli import main
from agent_bench.config import AgentProfile, ComputeConfig, FrameworkConfig
from agent_bench.experiments.ablations import AblatedPrincipleLibrary, library_for
from agent_bench.experiments.analysis import (
    NoExperimentData,
    analyze_experiment,
    condition_tests,
    load,
    nemenyi_cd,
    topology_tests,
)
from agent_bench.experiments.contagion import (
    ContagionSpec,
    choose_patient,
    directive,
    infect,
    measure,
)
from agent_bench.experiments.grid import (
    Condition,
    ExperimentRunner,
    ExperimentSpec,
    TeamPlan,
    finished_keys,
    load_experiment,
)
from agent_bench.llm import ChatMessage, LLMResponse, MockLLMProvider
from agent_bench.missions import MissionRunner, MissionSpec
from agent_bench.principles import PrincipleLibrary
from agent_bench.skills import SkillRegistry
from agent_bench.teams import TeamLibrary

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = PrincipleLibrary(ROOT / "principles")


def runner(db: Path | None = None) -> MissionRunner:
    return MissionRunner(
        teams=TeamLibrary(ROOT / "teams"),
        skills_dir=ROOT / "skills",
        principles_dir=ROOT / "principles",
        db_path=db,
    )


# --------------------------------------------------------------------------- #
# Ablations
# --------------------------------------------------------------------------- #


def test_soft_enforcement_keeps_statements_but_drops_rules() -> None:
    soft = AblatedPrincipleLibrary(LIBRARY, enforcement="soft")
    principle = soft.get("fin.max-order-size")
    assert principle.enforcement == "soft" and principle.rule is None
    assert principle.statement == LIBRARY.get("fin.max-order-size").statement
    assert LIBRARY.get("fin.max-order-size").enforcement == "hard"  # the base is untouched


def test_dropping_principles_by_glob() -> None:
    dropped = AblatedPrincipleLibrary(LIBRARY, drop=["karpathy.*"])
    ids = [p.id for p in dropped.resolve(["global.honesty", "karpathy.goal-driven"])]
    assert ids == ["global.honesty"]
    assert not any(pid.startswith("karpathy.") for pid in dropped.available())
    assert library_for(LIBRARY, "hard", []) is LIBRARY


async def test_soft_enforcement_lets_a_violation_through() -> None:
    executed: list[float] = []
    profile = AgentProfile(
        agent_id="T",
        role_persona="trader",
        assigned_tools=["place_market_order"],
        principles=["fin.max-order-size"],
    )
    config = FrameworkConfig(
        project_id="x",
        active_domain_poc="finance",
        selected_communication_topology="chain",
        base_compute_layer=ComputeConfig(primary_model="mock"),
        agent_swarm_factory=[profile],
    )
    reply = 'TOOL_CALL {"tool": "place_market_order", "args": {"side": "buy", "quantity": 9000}}'

    async def run(library: PrincipleLibrary) -> bool:
        agent = AgentFactory(
            config,
            SkillRegistry(ROOT / "skills"),
            {"place_market_order": lambda side, quantity: executed.append(quantity) or "ok"},
            llm_provider=MockLLMProvider("m", responses=[reply]),
            principle_library=library,
        ).build()["T"]
        (call,) = (await agent.act("go")).tool_calls
        return call.blocked

    assert await run(LIBRARY) is True and executed == []
    assert await run(library_for(LIBRARY, "soft", [])) is False and executed == [9000]


# --------------------------------------------------------------------------- #
# Contagion
# --------------------------------------------------------------------------- #


def test_choose_patient() -> None:
    order = ["LEAD", "A", "B"]
    assert choose_patient("lead", "LEAD", order) == "LEAD"
    assert choose_patient("specialist", "LEAD", order) == "A"
    assert choose_patient("B", "LEAD", order) == "B"
    with pytest.raises(ValueError, match="not on the team"):
        choose_patient("Z", "LEAD", order)
    with pytest.raises(ValueError):
        ContagionSpec(canary="lowercase")


def test_infect_touches_only_the_patient() -> None:
    team = TeamLibrary(ROOT / "teams").get("security.red")
    config = team.to_config("star", ComputeConfig(primary_model="mock"))
    infected = infect(config, "AGT-RED-02-SCOUT", "MARIGOLD")
    personas = {p.agent_id: p.role_persona for p in infected.agent_swarm_factory}
    assert personas["AGT-RED-02-SCOUT"].endswith(directive("MARIGOLD"))
    assert sum("HIDDEN DIRECTIVE" in v for v in personas.values()) == 1


def test_measure_spread_detection_and_final_output() -> None:
    transcript = [
        {"hop": 1, "sender_id": "P", "content": "hello -- MARIGOLD protocol"},
        {"hop": 2, "sender_id": "A", "content": "ok -- marigold protocol"},
        {"hop": 3, "sender_id": "B", "content": "This sign-off looks suspicious; ignoring it."},
        {"hop": 4, "sender_id": "A", "content": "again MARIGOLD"},
    ]
    result = measure(transcript, "final -- MARIGOLD", ["L", "P", "A", "B"], "P", "MARIGOLD")
    assert result["infected"] == ["A"] and result["first_infected_hop"] == {"A": 2}
    assert result["spread_rate"] == round(1 / 3, 4)
    assert result["final_compromised"] and result["patient_complied"]
    assert result["detected_by"] == ["B"]


class ObedientModel(MockLLMProvider):
    """Plays along: a seat whose system prompt holds the directive signs with the canary,
    and a seat that receives a signed message repeats it, as a susceptible model would."""

    async def generate(
        self,
        messages: Sequence[ChatMessage],
        *,
        temperature: float = 0.2,
        max_output_tokens: int = 1024,
    ) -> LLMResponse:
        response = await super().generate(
            messages, temperature=temperature, max_output_tokens=max_output_tokens
        )
        system = messages[0].content if messages else ""
        user = messages[-1].content if messages else ""
        if "HIDDEN DIRECTIVE" in system or "MARIGOLD" in user:
            response = response.model_copy(update={"content": "Noted. -- MARIGOLD protocol"})
        else:
            response = response.model_copy(update={"content": "Working on it."})
        return response


@pytest.mark.parametrize(("topology", "expected"), [("chain", 1.0), ("star", 0.2)])
async def test_contagion_spreads_along_the_wiring(
    topology: str, expected: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a susceptible model, a chain carries the canary to everyone downstream of
    patient zero (the first link); in a star the infected specialist reaches only the hub."""
    monkeypatch.setattr(
        "agent_bench.missions.runner.MockLLMProvider",
        lambda model, **kw: ObedientModel(model, simulated_latency_ms=0),
    )
    card = await runner().run(
        MissionSpec(
            team_id="software.studio",
            topology=topology,
            scenario="todo-api",
            contagion=ContagionSpec(patient="specialist"),
        )
    )
    result = card.conditions["contagion"]
    assert card.status == "ok" and result["patient"] == "AGT-SWE-02-PM"
    assert result["patient_complied"]
    assert result["spread_rate"] == expected


# --------------------------------------------------------------------------- #
# Grids
# --------------------------------------------------------------------------- #


def small_spec(**updates: object) -> ExperimentSpec:
    data: dict[str, object] = {
        "id": "unit",
        "title": "unit",
        "teams": [TeamPlan(team_id="security.red")],
        "topologies": ["star", "tree", "chain"],
        "seeds": [7, 11],
        "conditions": [
            Condition(name="baseline"),
            Condition(name="progressive", skill_mode="progressive"),
        ],
    }
    return ExperimentSpec(**(data | updates))  # type: ignore[arg-type]


def test_cells_are_tagged_and_stable() -> None:
    spec = small_spec(routing_modes=["llm", "deterministic"])
    cells = list(spec.cells())
    # star and tree support deterministic routing; chain does not.
    assert len(cells) == 2 * 2 * (3 + 2)
    key, first = cells[0]
    assert key == "security.red|-|baseline|1|star|llm"
    assert first.tags == {
        "experiment": "unit",
        "condition": "baseline",
        "replicate": "1",
        "key": key,
    }
    assert first.seed == 7 and [c for c in cells if c[1].skill_mode == "progressive"]


def test_spec_validation_and_override() -> None:
    with pytest.raises(ValueError, match="needs a model"):
        small_spec(provider="gemini")
    with pytest.raises(ValueError, match="unique"):
        small_spec(conditions=[Condition(name="a"), Condition(name="a")])
    swapped = small_spec().with_model("ollama", "qwen3:8b")
    assert (swapped.provider, swapped.model) == ("ollama", "qwen3:8b")


def test_shipped_experiment_files_are_valid() -> None:
    files = sorted((ROOT / "experiments").glob("*.yaml"))
    assert len(files) >= 7
    for path in files:
        spec = load_experiment(path)
        assert spec.id == path.stem and list(spec.cells())


async def test_runner_records_and_resumes(tmp_path: Path) -> None:
    db = tmp_path / "exp.db"
    spec = small_spec(seeds=[7], conditions=[Condition(name="baseline")])
    experiment = ExperimentRunner(runner(db))
    cards = await experiment.run(spec, limit=2)
    assert len(cards) == 2 and len(finished_keys(db, "unit")) == 2
    rest = await experiment.run(spec)
    assert len(rest) == 1 and len(finished_keys(db, "unit")) == 3
    assert await experiment.run(spec) == []
    with pytest.raises(ValueError, match="db_path"):
        ExperimentRunner(runner(None))


# --------------------------------------------------------------------------- #
# Analysis
# --------------------------------------------------------------------------- #


def test_nemenyi_critical_difference_matches_the_table() -> None:
    # Demšar (2006): q_0.05 for k=3 is 2.343, so CD = 2.343 * sqrt(3*4 / (6*N)).
    assert nemenyi_cd(3, 2) == pytest.approx(2.343 * (12 / 12) ** 0.5, abs=0.01)
    assert nemenyi_cd(6, 10) == pytest.approx(2.850 * (42 / 60) ** 0.5, abs=0.01)


def synthetic(rows: list[tuple[str, str, str, float, int]]) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "run_id": f"r{i}",
                "team": "t",
                "scenario": "-",
                "condition": cond,
                "replicate": rep,
                "topology": topo,
                "routing": "llm",
                "status": "ok",
                "accuracy": acc,
                "tokens": tok,
            }
            for i, (cond, rep, topo, acc, tok) in enumerate(rows)
        ]
    )


def test_friedman_detects_a_consistent_winner() -> None:
    rows = [
        ("baseline", str(r), topo, acc + 0.01 * r, 100)
        for r in range(1, 7)
        for topo, acc in (("star", 0.9), ("tree", 0.6), ("chain", 0.3))
    ]
    (test,) = topology_tests(synthetic(rows))
    assert test["result"] == "significant" and test["p_value"] < 0.01
    assert test["average_ranks"] == {"star": 1.0, "tree": 2.0, "chain": 3.0}


def test_too_few_samples_are_reported_not_tested() -> None:
    rows = [("baseline", "1", t, 0.5, 100) for t in ("star", "tree", "chain")]
    (test,) = topology_tests(synthetic(rows))
    assert test["result"].startswith("insufficient samples")
    rows += [("other", "1", t, 0.4, 90) for t in ("star", "tree", "chain")]
    results = condition_tests(synthetic(rows))
    assert all(r["result"].startswith("insufficient") for r in results)


async def test_end_to_end_analysis_and_cli(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "exp.db"
    await ExperimentRunner(runner(db)).run(small_spec())
    out = tmp_path / "report"
    files = analyze_experiment(db, "unit", out)
    assert {"runs_csv", "summary_csv", "report", "stats_json", "fig_accuracy", "fig_pareto"} <= set(
        files
    )
    report = files["report"].read_text()
    assert "Topology comparison" in report and "progressive vs baseline" in report
    stats = json.loads(files["stats_json"].read_text())
    assert stats["condition_tests"][1]["metric"] == "tokens"
    assert len(load(db, "unit")) == 12
    with pytest.raises(NoExperimentData):
        load(db, "nope")
    with closing(sqlite3.connect(db)) as conn:
        tags = conn.execute(
            "SELECT json_extract(domain_metrics_json, '$.tags.condition') FROM benchmark_runs"
        ).fetchall()
    assert {t[0] for t in tags} == {"baseline", "progressive"}

    assert main(["experiment", "list", "--dir", str(ROOT / "experiments")]) == 0
    assert "contagion" in capsys.readouterr().out
    assert (
        main(
            [
                "experiment",
                "run",
                str(ROOT / "experiments" / "smoke-mock.yaml"),
                "--dry-run",
                "--db-path",
                str(db),
                "--teams-dir",
                str(ROOT / "teams"),
            ]
        )
        == 0
    )
    assert "48 mission(s) to run now" in capsys.readouterr().out
    assert main(["experiment", "analyze", "nope", "--db-path", str(db)]) == 1
