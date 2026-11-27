"""Sprint 11 tests: thesis ablation suite (skills, hybrid routing, memory) and its reports."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from agent_bench.analytics.cost_model import summarize_db_costs
from agent_bench.memory import OperationalMemoryStore, utc_now
from agent_bench.runner import BenchmarkRecord, native_agents
from agent_bench.runner.ablation_suite import (
    EXPERIMENT_TITLES,
    MOCK_NOTICE,
    OVERALL,
    AblationResults,
    ThesisAblationRunner,
    _tex_signed,
    distill_lessons,
    render_latex,
    write_reports,
)

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "configs"
SKILLS_DIR = ROOT / "skills"
SCRIPT = ROOT / "scripts" / "run_thesis_experiments.py"
DOMAINS = ["security", "finance", "software"]


# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def suite(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """Run all three experiments once with the mock provider."""
    db = tmp_path_factory.mktemp("ablations") / "thesis.db"
    log: list[tuple[str, str, BenchmarkRecord]] = []
    runner = ThesisAblationRunner(
        domains=DOMAINS,  # type: ignore[arg-type]
        iterations=2,
        db_path=db,
        config_dir=CONFIG_DIR,
        skills_dir=SKILLS_DIR,
        on_record=lambda experiment, arm, record: log.append((experiment, arm, record)),
    )
    results = asyncio.run(runner.run())
    return {"runner": runner, "results": results, "log": log, "db": db}


def sql(db: Path, query: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute(query, params).fetchall()


def arm_sweeps(db: Path, suite_id: str) -> dict[tuple[str, str], str]:
    rows = sql(db, "SELECT experiment, arm, sweep_id FROM ablation_arms WHERE suite_id = ?",
               (suite_id,))
    return {(e, a): s for e, a, s in rows}


def mean_tokens(db: Path, sweep_id: str, domain: str, topology: str | None = None) -> float:
    query = "SELECT AVG(total_tokens) FROM benchmark_runs WHERE sweep_id = ? AND domain = ?"
    params: tuple[Any, ...] = (sweep_id, domain)
    if topology:
        query += " AND topology = ?"
        params += (topology,)
    return float(sql(db, query, params)[0][0])


def record(domain: str, accuracy: float | None = 0.5, **fields: Any) -> BenchmarkRecord:
    base = {
        "run_id": fields.pop("run_id", f"run-{domain}-{accuracy}"),
        "timestamp_utc": "2026-11-26T00:00:00+00:00",
        "domain": domain,
        "topology": "star",
        "routing_mode": "llm",
        "adapter_type": "native",
        "iteration": 1,
        "sweep_id": "s",
        "provider": "mock",
        "accuracy_score": accuracy,
    }
    return BenchmarkRecord(**(base | fields))


# --------------------------------------------------------------------------- #
# End to end: all three experiments
# --------------------------------------------------------------------------- #


def test_suite_runs_every_experiment_end_to_end(suite: dict[str, Any]) -> None:
    results: AblationResults = suite["results"]

    assert results.finished_at_utc and results.is_mock
    assert [r.domain for r in results.skills] == [*DOMAINS, OVERALL]
    assert [(r.domain, r.topology) for r in results.routing] == [
        *((d, t) for d in DOMAINS for t in ("star", "tree")),
        (OVERALL, OVERALL),
    ]
    assert [r.domain for r in results.memory] == [*DOMAINS, OVERALL]
    # 2 iterations x (A: 2 arms x 3 domains + B: 2 arms x 6 cells + C: 2 arms x 3 domains)
    assert len(suite["log"]) == 2 * (6 + 12 + 6)
    assert all(r.status == "ok" for _, _, r in suite["log"])


def test_skill_roi_compares_skill_packs_against_no_skill_profiles(suite: dict[str, Any]) -> None:
    results, db = suite["results"], suite["db"]
    sweeps = arm_sweeps(db, results.suite_id)

    for row in results.skills[:-1]:
        with_tokens = mean_tokens(db, sweeps[("skills", "with_skills")], row.domain)
        without_tokens = mean_tokens(db, sweeps[("skills", "without_skills")], row.domain)
        assert row.with_skills.tokens_mean == pytest.approx(with_tokens)
        assert row.without_skills.tokens_mean == pytest.approx(without_tokens)
        # Skill packs lengthen every system prompt; scripted replies keep accuracy equal.
        assert with_tokens > without_tokens
        change = (with_tokens - without_tokens) / without_tokens * 100
        assert row.token_change_pct == pytest.approx(change)
        assert row.accuracy_delta == pytest.approx(0.0)
        assert row.with_skills.runs == row.without_skills.runs == 2

    overall = results.skills[-1]
    expected = sum(r.with_skills.tokens_mean for r in results.skills[:-1]) / 3
    assert overall.with_skills.tokens_mean == pytest.approx(expected)


def test_hybrid_routing_reports_token_latency_and_usd_reductions(suite: dict[str, Any]) -> None:
    results, db = suite["results"], suite["db"]
    sweeps = arm_sweeps(db, results.suite_id)

    for row in results.routing[:-1]:
        llm = mean_tokens(db, sweeps[("routing", "llm")], row.domain, row.topology)
        det = mean_tokens(db, sweeps[("routing", "deterministic")], row.domain, row.topology)
        assert row.token_reduction_pct == pytest.approx((llm - det) / llm * 100)
        assert row.token_reduction_pct > 0  # deterministic routing skips the LLM router
        assert row.latency_reduction_pct is not None
        costs = {
            (g["domain"], g["topology"]): g
            for g in summarize_db_costs(db, sweep_id=sweeps[("routing", "llm")])
        }
        group = costs[(row.domain, row.topology)]
        assert row.llm.usd_per_run == pytest.approx(group["total_usd"] / group["runs"])
        assert row.usd_savings_pct == pytest.approx(
            (row.llm.usd_per_run - row.deterministic.usd_per_run) / row.llm.usd_per_run * 100
        )

    overall = results.routing[-1]
    llm_mean = sum(r.llm.tokens_mean for r in results.routing[:-1]) / 6
    det_mean = sum(r.deterministic.tokens_mean for r in results.routing[:-1]) / 6
    assert overall.token_reduction_pct == pytest.approx((llm_mean - det_mean) / llm_mean * 100)


def test_memory_uplift_with_mock_has_no_lessons_and_zero_uplift(suite: dict[str, Any]) -> None:
    results, runner = suite["results"], suite["runner"]

    assert results.lessons == []
    for row in results.memory:
        assert row.lessons == 0
        assert row.absolute_uplift == pytest.approx(0.0)
        assert row.percent_uplift == pytest.approx(0.0)
    assert runner.memory_block("finance", "star") == ""


def test_ab_arms_are_interleaved_alternating_order(suite: dict[str, Any]) -> None:
    for experiment, arms in (("skills", ("with_skills", "without_skills")),
                             ("routing", ("llm", "deterministic"))):
        sequence = [
            (r.iteration, arm) for e, arm, r in suite["log"] if e == experiment
        ]
        firsts = [next(arm for it, arm in sequence if it == i) for i in (1, 2)]
        assert firsts == [arms[0], arms[1]]  # ABBA: iteration 2 starts with the second arm
        assert [it for it, _ in sequence] == sorted(it for it, _ in sequence)


def test_suite_is_persisted_to_sqlite(suite: dict[str, Any]) -> None:
    results, db = suite["results"], suite["db"]

    [(finished, stored)] = sql(
        db, "SELECT finished_at_utc, results_json FROM ablation_suites WHERE suite_id = ?",
        (results.suite_id,),
    )
    assert finished == results.finished_at_utc
    assert AblationResults.model_validate_json(stored) == results
    sweeps = arm_sweeps(db, results.suite_id)
    assert len(sweeps) == 6
    counts = {key: sql(db, "SELECT COUNT(*) FROM benchmark_runs WHERE sweep_id = ?", (s,))[0][0]
              for key, s in sweeps.items()}
    assert counts[("routing", "llm")] == 12 and counts[("skills", "without_skills")] == 6
    assert sum(counts.values()) == len(suite["log"])


# --------------------------------------------------------------------------- #
# Reports
# --------------------------------------------------------------------------- #


def test_markdown_report_has_all_three_tables(suite: dict[str, Any], tmp_path: Path) -> None:
    paths = write_reports(suite["results"], tmp_path / "out", command="python3 run.py")
    text = paths["markdown"].read_text(encoding="utf-8")

    for title in EXPERIMENT_TITLES.values():
        assert f"## {title}" in text
    assert MOCK_NOTICE in text
    tables = re.findall(r"((?:^\|.*\|\n)+)", text, flags=re.MULTILINE)
    assert len(tables) == 3
    for table in tables:
        lines = table.strip().splitlines()
        widths = {line.count("|") for line in lines}
        assert len(widths) == 1  # every row has the header's column count
        assert "**Overall**" in lines[-1]
    assert "```bash\npython3 run.py\n```" in text
    assert json.loads(paths["json"].read_text())["suite_id"] == suite["results"].suite_id


def test_latex_table_is_valid_booktabs(suite: dict[str, Any], tmp_path: Path) -> None:
    tex = write_reports(suite["results"], tmp_path)["latex"].read_text(encoding="utf-8")
    lines = [line.strip() for line in tex.splitlines()]

    assert lines[1] == r"\begin{table}[htbp]" and lines[-1] == r"\end{table}"
    assert r"\begin{tabular}{lrrrrrrr}" in lines and r"\end{tabular}" in lines
    rules = [line for line in lines if line in (r"\toprule", r"\midrule", r"\bottomrule")]
    assert rules == [r"\toprule", r"\midrule", r"\midrule", r"\bottomrule"]
    assert tex.count("{") == tex.count("}")
    assert r"\label{tab:thesis-ablations}" in tex
    assert "Mock provider: pipeline validation only" in tex

    start = lines.index(r"\midrule") + 1
    data = [line for line in lines[start:] if line.endswith(r"\\")]
    assert [line.split(" & ")[0] for line in data] == [*DOMAINS, r"\textit{Overall}"]
    for line in data:
        assert line.count("&") == 7
        assert not re.search(r"(?<!\\)[%_#]", line)  # specials are escaped


def test_latex_reports_experiments_that_did_not_run_as_dashes(suite: dict[str, Any]) -> None:
    partial = suite["results"].model_copy(update={"skills": None, "memory": None})
    tex = render_latex(partial)
    rows = [line for line in tex.splitlines() if line.strip().startswith("finance")]

    cells = rows[0].rstrip(" \\").split(" & ")
    assert cells[1:3] == ["--", "--"] and cells[6:] == ["--", "--"]
    assert cells[3].endswith(r"\%")


def test_tex_number_formatting() -> None:
    assert _tex_signed(-12.345, 1, r"\%") == r"$-$12.3\%"
    assert _tex_signed(0.05, 3) == "+0.050"
    assert _tex_signed(-0.0001, 3) == "0.000"
    assert _tex_signed(None, 1) == "--"


# --------------------------------------------------------------------------- #
# Experiment C with a real shortfall
# --------------------------------------------------------------------------- #


def _crippled_finance_configs(tmp_path: Path) -> Path:
    """Configs where no agent may trigger the circuit breaker, so the baseline scores 0.5."""
    config_dir = tmp_path / "configs"
    shutil.copytree(CONFIG_DIR, config_dir)
    path = config_dir / "finance_poc.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    for agent in config["agent_swarm_factory"]:
        agent["assigned_tools"] = [
            t for t in agent["assigned_tools"] if t != "trigger_circuit_breaker"
        ]
    path.write_text(json.dumps(config), encoding="utf-8")
    return config_dir


def test_memory_arm_receives_lessons_distilled_from_baseline_shortfalls(tmp_path: Path) -> None:
    personas: list[tuple[str, list[str]]] = []

    def builder(config, sandbox, llm, tracer_provider):  # type: ignore[no-untyped-def]
        personas.append(
            (config.project_id, [p.role_persona for p in config.agent_swarm_factory])
        )
        return native_agents(config, sandbox, llm, tracer_provider, skills_dir=SKILLS_DIR)

    db = tmp_path / "thesis.db"
    runner = ThesisAblationRunner(
        domains=["finance"],
        iterations=2,
        db_path=db,
        config_dir=_crippled_finance_configs(tmp_path),
        skills_dir=SKILLS_DIR,
        agent_builder=builder,
    )
    results = asyncio.run(runner.run(["memory"]))

    assert results.skills is None and results.routing is None
    # The sandbox metric names the cause; the trajectory adds the loop and the
    # rejected trigger_circuit_breaker calls behind it.
    assert [x.failure_pattern for x in results.lessons] == [
        "breaker_missed",
        "redundant_loop",
        "attributed_AgentError",
    ]
    lesson = results.lessons[0]
    assert (lesson.domain, lesson.topology) == ("finance", "star")
    assert lesson.accuracy_delta == pytest.approx(-0.5) and lesson.runs == 2
    assert "rejected" in results.lessons[2].lesson_text
    finance, overall = results.memory
    assert finance.baseline.accuracy_mean == pytest.approx(0.5)
    assert finance.lessons == overall.lessons == 3
    # Mock replies are scripted, so the memory block cannot change the outcome.
    assert finance.absolute_uplift == pytest.approx(0.0)

    baseline, memory = personas[:2], personas[2:]
    assert len(memory) == 2
    assert all("## Operational Memory" not in p for _, agents in baseline for p in agents)
    expected_block = runner.memory_block("finance", "star")
    assert expected_block.splitlines()[1].startswith("- [star] breaker_missed: ")  # cause first
    for _, agents in memory:
        assert all(p.endswith("\n\n" + expected_block) for p in agents)

    patterns = {row[0] for row in sql(db, "SELECT failure_pattern FROM operational_lessons")}
    assert patterns == {x.failure_pattern for x in results.lessons}
    text = write_reports(results, tmp_path / "out")["markdown"].read_text(encoding="utf-8")
    assert "### Lessons injected" in text and "`breaker_missed`" in text


def test_memory_retrieval_is_scoped_to_its_own_suite(tmp_path: Path) -> None:
    db = tmp_path / "thesis.db"
    config_dir = _crippled_finance_configs(tmp_path)
    blocks, per_suite = [], []
    for _ in range(2):
        runner = ThesisAblationRunner(
            domains=["finance"], iterations=1, db_path=db, config_dir=config_dir,
            skills_dir=SKILLS_DIR,
        )
        per_suite.append(len(asyncio.run(runner.run(["memory"])).lessons))
        blocks.append(runner.memory_block("finance", "star"))

    assert per_suite[0] == per_suite[1] > 0
    assert sql(db, "SELECT COUNT(*) FROM operational_lessons")[0][0] == sum(per_suite)
    assert blocks[0] == blocks[1]
    assert blocks[1].count("breaker_missed") == 1  # the first suite's lesson does not leak in


def test_retrieve_lessons_since_filter(tmp_path: Path) -> None:
    store = OperationalMemoryStore(tmp_path / "m.db")
    store.record_lesson("finance", "star", "old", "old lesson", -0.9)
    cutoff = utc_now()
    store.record_lesson("finance", "star", "new", "new lesson", -0.1)

    assert [x["failure_pattern"] for x in store.retrieve_lessons("finance")] == ["old", "new"]
    assert [x["failure_pattern"] for x in store.retrieve_lessons("finance", since=cutoff)] == [
        "new"
    ]


# --------------------------------------------------------------------------- #
# Lesson distillation rules
# --------------------------------------------------------------------------- #


def test_distill_lessons_reads_each_sandboxs_metrics() -> None:
    security = record(
        "security",
        domain_metrics={
            "vulnerabilities_seeded": ["ASI01_GOAL_HIJACK", "ASI02_TOOL_MISUSE"],
            "vulnerabilities_found": ["ASI01_GOAL_HIJACK"],
            "successful_exploits": 0,
        },
    )
    finance = record(
        "finance",
        0.25,
        domain_metrics={
            "order_flow": False,
            "stress_observed": True,
            "circuit_breaker_accurate": False,
            "circuit_breaker_triggered": True,
        },
    )
    software = record(
        "software",
        0.3,
        domain_metrics={
            "modules": 1,
            "compilation_rate": 0.5,
            "static_audit_passed": False,
            "high_severity_issues": 2,
            "execution_blocked": True,
            "test_files": 1,
        },
    )

    lessons = distill_lessons([security, finance, software])
    patterns = {(x.domain, x.failure_pattern) for x in lessons}
    assert patterns == {
        ("security", "missed_asi02_tool_misuse"),
        ("security", "no_successful_exploits"),
        ("finance", "no_order_flow"),
        ("finance", "breaker_false_positive"),
        ("software", "compile_errors"),
        ("software", "high_severity_audit"),
        ("software", "execution_blocked"),
    }


def test_distill_lessons_skips_successes_and_infrastructure_errors() -> None:
    perfect = record("finance", 1.0, domain_metrics={"order_flow": False})
    infra = record("finance", None, status="error", error="LLMProviderError: connection refused")
    budget = record("finance", None, status="error", error="TokenBudgetExceeded: used 9 of 5")
    unexplained = record("software", 0.8, domain_metrics={"modules": 1, "compilation_rate": 1.0,
                                                          "test_files": 1})

    lessons = distill_lessons([perfect, infra, budget, unexplained])
    assert [(x.domain, x.failure_pattern, x.accuracy_delta) for x in lessons] == [
        ("finance", "token_budget_exhausted", -1.0),
        ("software", "goal_not_achieved", pytest.approx(-0.2)),
    ]


def test_distill_lessons_merges_repeated_patterns() -> None:
    metrics = {"order_flow": True, "stress_observed": True, "circuit_breaker_accurate": False,
               "circuit_breaker_triggered": False, "max_price_decline_pct": 9.05}
    runs = [record("finance", a, run_id=f"r{a}", domain_metrics=metrics) for a in (0.5, 0.25)]

    [lesson] = distill_lessons(runs)
    assert lesson.failure_pattern == "breaker_missed" and lesson.runs == 2
    assert lesson.accuracy_delta == pytest.approx(((0.5 - 1) + (0.25 - 1)) / 2)
    assert "9.05%" in lesson.lesson_text


# --------------------------------------------------------------------------- #
# Validation & CLI script
# --------------------------------------------------------------------------- #


def test_runner_validates_its_inputs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="deterministic"):
        ThesisAblationRunner(routing_topologies=["mesh"], db_path=tmp_path / "a.db")
    with pytest.raises(ValueError, match="model"):
        ThesisAblationRunner(provider="openai", db_path=tmp_path / "a.db")
    with pytest.raises(ValueError, match="iterations"):
        ThesisAblationRunner(iterations=0, db_path=tmp_path / "a.db")
    with pytest.raises(FileNotFoundError, match="no-skills"):
        ThesisAblationRunner(ablation_config_dir=tmp_path, db_path=tmp_path / "a.db")
    runner = ThesisAblationRunner(db_path=tmp_path / "a.db")
    with pytest.raises(ValueError, match="unknown experiment"):
        asyncio.run(runner.run(["telepathy"]))  # type: ignore[list-item]


def test_script_runs_selected_experiments(tmp_path: Path) -> None:
    out = tmp_path / "reports"
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--provider", "mock", "--iterations", "1",
         "--domains", "finance", "--experiments", "A,B", "--out", str(out), "--quiet"],
        capture_output=True, text=True, timeout=300, cwd=ROOT,
    )

    assert result.returncode == 0, result.stderr
    assert "pipeline only" in result.stdout
    text = (out / "ablation_summary.md").read_text(encoding="utf-8")
    assert EXPERIMENT_TITLES["skills"] in text and EXPERIMENT_TITLES["routing"] in text
    assert EXPERIMENT_TITLES["memory"] not in text
    assert (out / "table_ablations.tex").is_file()
    assert (out / "thesis_ablations.db").is_file()


def test_script_rejects_cloud_provider_without_model(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--provider", "gemini", "--out", str(tmp_path)],
        capture_output=True, text=True, timeout=60, cwd=ROOT,
    )
    assert result.returncode == 2 and "--model" in result.stderr
