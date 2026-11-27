"""Thesis ablation suite: three controlled experiments with ready-to-paste tables.

    runner = ThesisAblationRunner(provider="ollama", model="llama3.1:8b", iterations=5,
                                  db_path="reports/thesis_ablations/thesis_ablations.db")
    results = asyncio.run(runner.run())
    write_reports(results, "reports/thesis_ablations")

A. **Skill Pack ROI** (``skills``): ``configs/{domain}_poc.json`` against
   ``configs/ablations/{domain}_no_skills.json``. The two profiles differ only in
   ``assigned_skills``; both run with llm routing on ``topologies``.
B. **Hybrid Routing ROI** (``routing``): llm against deterministic routing on
   ``routing_topologies`` (star and tree), with token, latency and USD reductions,
   USD from ``analytics.cost_model``.
C. **Operational Memory Uplift** (``memory``): a stateless baseline arm; lessons
   distilled from its shortfalls into ``OperationalMemoryStore``; a memory arm whose
   agents get the retrieved lessons block appended to their persona; then
   ``compute_uplift`` on accuracy.

Controls. Every arm is its own ``BenchmarkRunner`` sweep (its ``sweep_id`` is
recorded in ``ablation_arms``) in one SQLite database. In A and B the two arms are
interleaved iteration by iteration, alternating which goes first, so model
warm-up and provider drift hit both arms evenly; C is necessarily sequential.
Lessons come from deterministic rules over each sandbox's measured metrics plus
``TrajectoryAnalyzer`` findings, never from an LLM, and only from runs that fell
short (accuracy < 1, or an agent-caused error). The memory arm retrieves only
lessons recorded by this suite.

Metrics. Means are over successful runs; tokens, latency and USD are per run.
Changes and reductions are relative to the first arm (with skills; llm routing;
stateless). USD per run is reported only when every run's model has a price.
Aggregate rows (overall, and per domain across B's topologies) compare the
equal-weight means of the per-cell means, the pooling
``stats.overall_hybrid_savings`` uses, so every cell counts once whatever its
run count; they are not averages of per-cell percentages.

With ``provider="mock"`` replies are scripted: accuracy cannot respond to skills
or memory, and token counts are whitespace counts. Such results validate the
pipeline only, and the generated reports say so.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, get_args

from pydantic import BaseModel, Field

from agent_bench.analytics.cost_model import summarize_db_costs
from agent_bench.analytics.latex_export import _wrap, escape
from agent_bench.analytics.trajectory import TrajectoryAnalyzer
from agent_bench.config import FrameworkConfig, ProviderName, Topology
from agent_bench.memory import (
    OperationalMemoryStore,
    compute_uplift,
    format_memory_prompt_block,
    utc_now,
)
from agent_bench.runner.benchmark import (
    DOMAINS,
    AgentBuilder,
    BenchmarkRecord,
    BenchmarkRunner,
    RunSpec,
)
from agent_bench.runner.scenarios import Domain, DomainScenario
from agent_bench.topologies import TopologyFactory

Experiment = Literal["skills", "routing", "memory"]
EXPERIMENTS: tuple[Experiment, ...] = get_args(Experiment)
EXPERIMENT_TITLES = {
    "skills": "Experiment A: Skill Pack ROI",
    "routing": "Experiment B: Hybrid Routing ROI",
    "memory": "Experiment C: Operational Memory Uplift",
}
OVERALL = "overall"
CLOUD_PROVIDERS = ("openai", "gemini")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS ablation_suites (
    suite_id        TEXT PRIMARY KEY,
    started_at_utc  TEXT NOT NULL,
    finished_at_utc TEXT,
    provider        TEXT NOT NULL,
    model           TEXT,
    iterations      INTEGER NOT NULL,
    settings_json   TEXT NOT NULL,
    results_json    TEXT
);
CREATE TABLE IF NOT EXISTS ablation_arms (
    suite_id   TEXT NOT NULL,
    experiment TEXT NOT NULL,
    arm        TEXT NOT NULL,
    sweep_id   TEXT NOT NULL,
    PRIMARY KEY (suite_id, experiment, arm)
);
"""

RecordCallback = Callable[[str, str, BenchmarkRecord], None]


# -- result models ---------------------------------------------------------- #


class ArmStats(BaseModel):
    arm: str
    sweep_id: str
    runs: int
    ok_runs: int
    accuracy_mean: float | None
    tokens_mean: float | None
    latency_ms_mean: float | None
    usd_per_run: float | None = Field(description="None unless every run's model has a price")
    accuracy_scores: list[float] = Field(default_factory=list)


class SkillROIRow(BaseModel):
    domain: str
    with_skills: ArmStats
    without_skills: ArmStats
    accuracy_delta: float | None = Field(description="with skills minus without")
    token_change_pct: float | None = Field(description="tokens with skills vs. without")
    usd_change_pct: float | None


class RoutingROIRow(BaseModel):
    domain: str
    topology: str
    llm: ArmStats
    deterministic: ArmStats
    accuracy_delta: float | None = Field(description="deterministic minus llm")
    token_reduction_pct: float | None
    latency_reduction_pct: float | None
    usd_savings_pct: float | None


class Lesson(BaseModel):
    domain: str
    topology: str
    failure_pattern: str
    lesson_text: str
    accuracy_delta: float = Field(description="mean accuracy shortfall of the runs it came from")
    runs: int


class MemoryUpliftRow(BaseModel):
    domain: str
    baseline: ArmStats
    memory: ArmStats
    lessons: int
    absolute_uplift: float | None
    percent_uplift: float | None


class AblationResults(BaseModel):
    suite_id: str
    started_at_utc: str
    finished_at_utc: str | None = None
    provider: ProviderName
    model: str | None
    iterations: int
    domains: list[str]
    topologies: list[str]
    routing_topologies: list[str]
    db_path: str
    skills: list[SkillROIRow] | None = None
    routing: list[RoutingROIRow] | None = None
    memory: list[MemoryUpliftRow] | None = None
    lessons: list[Lesson] = Field(default_factory=list)

    @property
    def is_mock(self) -> bool:
        return self.provider == "mock"


# -- arm runner ------------------------------------------------------------- #


class _ArmRunner(BenchmarkRunner):
    """One experiment arm: optional per-domain profile files, an optional persona
    suffix per run, and the ability to run a single iteration at a time."""

    def __init__(
        self,
        *args: Any,
        arm: str,
        config_files: Mapping[str, Path] | None = None,
        persona_suffix: Callable[[RunSpec], str] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.arm = arm
        self.config_files = dict(config_files or {})
        self.persona_suffix = persona_suffix
        self.iteration: int | None = None

    def pending(self) -> list[RunSpec]:
        return [s for s in super().pending() if self.iteration in (None, s.iteration)]

    def config_path(self, scenario: DomainScenario, spec: RunSpec) -> Path:
        return self.config_files.get(spec.domain) or super().config_path(scenario, spec)

    def _config_for(self, scenario: DomainScenario, spec: RunSpec) -> FrameworkConfig:
        config = super()._config_for(scenario, spec)
        suffix = self.persona_suffix(spec) if self.persona_suffix else ""
        if not suffix:
            return config
        swarm = [
            profile.model_copy(update={"role_persona": f"{profile.role_persona}\n\n{suffix}"})
            for profile in config.agent_swarm_factory
        ]
        return config.model_copy(update={"agent_swarm_factory": swarm})


# -- orchestrator ----------------------------------------------------------- #


class ThesisAblationRunner:
    def __init__(
        self,
        *,
        domains: Sequence[Domain] = DOMAINS,
        topologies: Sequence[Topology] = ("star",),
        routing_topologies: Sequence[Topology] = ("star", "tree"),
        iterations: int = 2,
        provider: ProviderName = "mock",
        model: str | None = None,
        db_path: str | Path = "reports/thesis_ablations/thesis_ablations.db",
        config_dir: str | Path = "configs",
        ablation_config_dir: str | Path | None = None,
        skills_dir: str | Path = "skills",
        max_rounds: int = 2,
        mock_latency_ms: float = 0.0,
        memory_limit: int = 5,
        agent_builder: AgentBuilder | None = None,
        on_record: RecordCallback | None = None,
    ) -> None:
        if iterations < 1:
            raise ValueError("iterations must be >= 1")
        if provider in CLOUD_PROVIDERS and not model:
            raise ValueError(f"provider '{provider}' needs model=; the profiles name Ollama models")
        unsupported = [
            t
            for t in routing_topologies
            if not TopologyFactory.supports_routing(t, "deterministic")
        ]
        if unsupported:
            raise ValueError(f"deterministic routing is not supported by {unsupported}")
        self.domains: list[Domain] = list(dict.fromkeys(domains))
        self.topologies: list[Topology] = list(dict.fromkeys(topologies))
        self.routing_topologies: list[Topology] = list(dict.fromkeys(routing_topologies))
        self.iterations = iterations
        self.provider: ProviderName = provider
        self.model = model
        self.db_path = Path(db_path)
        self.config_dir = Path(config_dir)
        self.ablation_config_dir = (
            Path(ablation_config_dir) if ablation_config_dir else self.config_dir / "ablations"
        )
        self.skills_dir = Path(skills_dir)
        self.max_rounds = max_rounds
        self.mock_latency_ms = mock_latency_ms
        self.memory_limit = memory_limit
        self.agent_builder = agent_builder
        self.on_record = on_record
        self.no_skill_configs = {
            d: self.ablation_config_dir / f"{d}_no_skills.json" for d in self.domains
        }
        missing = [str(p) for p in self.no_skill_configs.values() if not p.is_file()]
        if missing:
            raise FileNotFoundError(f"missing no-skills ablation profile(s): {missing}")
        self.suite_id = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ-") + _short_id()
        self.memory = OperationalMemoryStore(self.db_path)
        self._memory_since: str | None = None

    # -- public API ------------------------------------------------------------ #

    async def run(self, experiments: Iterable[Experiment] = EXPERIMENTS) -> AblationResults:
        selected = list(dict.fromkeys(experiments))
        unknown = [e for e in selected if e not in EXPERIMENTS]
        if unknown or not selected:
            raise ValueError(f"unknown experiment(s) {unknown}; choose from {list(EXPERIMENTS)}")
        results = AblationResults(
            suite_id=self.suite_id,
            started_at_utc=_now(),
            provider=self.provider,
            model=self.model,
            iterations=self.iterations,
            domains=list(self.domains),
            topologies=list(self.topologies),
            routing_topologies=list(self.routing_topologies),
            db_path=str(self.db_path),
        )
        self._save_suite(results, selected)
        if "skills" in selected:
            results.skills = await self.run_skill_roi()
        if "routing" in selected:
            results.routing = await self.run_hybrid_routing()
        if "memory" in selected:
            results.memory, results.lessons = await self.run_memory_uplift()
        results.finished_at_utc = _now()
        self._save_suite(results, selected)
        return results

    async def run_skill_roi(self) -> list[SkillROIRow]:
        with_skills = self._arm("skills", "with_skills", self.topologies, "llm")
        without = self._arm(
            "skills", "without_skills", self.topologies, "llm", config_files=self.no_skill_configs
        )
        await self._interleave([with_skills, without])
        rows = []
        for domain in self.domains:
            a, b = self._stats(with_skills, domain), self._stats(without, domain)
            rows.append(_skill_row(domain, a, b))
        with_all = _balanced([r.with_skills for r in rows])
        rows.append(_skill_row(OVERALL, with_all, _balanced([r.without_skills for r in rows])))
        return rows

    async def run_hybrid_routing(self) -> list[RoutingROIRow]:
        llm = self._arm("routing", "llm", self.routing_topologies, "llm")
        deterministic = self._arm(
            "routing", "deterministic", self.routing_topologies, "deterministic"
        )
        await self._interleave([llm, deterministic])
        rows = []
        for domain in self.domains:
            for topology in self.routing_topologies:
                rows.append(
                    _routing_row(
                        domain,
                        topology,
                        self._stats(llm, domain, topology),
                        self._stats(deterministic, domain, topology),
                    )
                )
        llm_all = _balanced([r.llm for r in rows])
        rows.append(
            _routing_row(OVERALL, OVERALL, llm_all, _balanced([r.deterministic for r in rows]))
        )
        return rows

    async def run_memory_uplift(self) -> tuple[list[MemoryUpliftRow], list[Lesson]]:
        baseline = self._arm("memory", "baseline", self.topologies, "llm")
        await baseline.run()

        self._memory_since = utc_now()
        lessons = distill_lessons(baseline.records, TrajectoryAnalyzer(self.db_path))
        # Retrieval breaks accuracy ties by recency, so record in reverse: the
        # sandbox-metric lessons, listed first, are then retrieved first.
        for lesson in reversed(lessons):
            self.memory.record_lesson(
                lesson.domain,
                lesson.topology,
                lesson.failure_pattern,
                lesson.lesson_text,
                lesson.accuracy_delta,
            )

        memory = self._arm(
            "memory", "memory", self.topologies, "llm", persona_suffix=self._memory_block
        )
        await memory.run()

        rows = []
        for domain in self.domains:
            base, mem = self._stats(baseline, domain), self._stats(memory, domain)
            count = sum(lesson.domain == domain for lesson in lessons)
            rows.append(_memory_row(domain, base, mem, count))
        rows.append(
            _memory_row(
                OVERALL,
                _balanced([r.baseline for r in rows]),
                _balanced([r.memory for r in rows]),
                len(lessons),
                balanced=True,
            )
        )
        return rows, lessons

    def memory_block(self, domain: str, topology: str) -> str:
        """The lessons block the memory arm's agents get for ``(domain, topology)``."""
        if self._memory_since is None:
            return ""
        lessons = self.memory.retrieve_lessons(
            domain, topology, self.memory_limit, since=self._memory_since
        )
        return format_memory_prompt_block(lessons)

    # -- internals ------------------------------------------------------------- #

    def _memory_block(self, spec: RunSpec) -> str:
        return self.memory_block(spec.domain, spec.topology)

    def _arm(
        self,
        experiment: str,
        arm: str,
        topologies: Sequence[Topology],
        routing_mode: str,
        **hooks: Any,
    ) -> _ArmRunner:
        def record(r: BenchmarkRecord) -> None:
            if self.on_record:
                self.on_record(experiment, arm, r)

        runner = _ArmRunner(
            self.domains,
            topologies,
            [routing_mode],  # type: ignore[list-item]
            self.iterations,
            self.provider,
            self.db_path,
            config_dir=self.config_dir,
            skills_dir=self.skills_dir,
            max_rounds=self.max_rounds,
            mock_latency_ms=self.mock_latency_ms,
            model=self.model,
            agent_builder=self.agent_builder,
            on_record=record,
            arm=arm,
            **hooks,
        )
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                "INSERT OR REPLACE INTO ablation_arms VALUES (?, ?, ?, ?)",
                (self.suite_id, experiment, arm, runner.sweep_id),
            )
        return runner

    async def _interleave(self, arms: list[_ArmRunner]) -> None:
        """Iteration by iteration, alternating which arm goes first (ABBA...)."""
        for iteration in range(1, self.iterations + 1):
            for arm in arms if iteration % 2 else arms[::-1]:
                arm.iteration = iteration
                await arm.run()
            for arm in arms:
                arm.iteration = None

    def _stats(self, arm: _ArmRunner, domain: str, topology: str | None = None) -> ArmStats:
        records = [
            r
            for r in arm.records
            if r.domain == domain and (topology is None or r.topology == topology)
        ]
        ok = [r for r in records if r.status == "ok"]
        groups = [
            g
            for g in summarize_db_costs(self.db_path, sweep_id=arm.sweep_id)
            if g["domain"] == domain and (topology is None or g["topology"] == topology)
        ]
        runs = sum(g["runs"] for g in groups)
        priced = sum(g["priced_runs"] for g in groups)
        usd = sum(g["total_usd"] for g in groups) / priced if runs and priced == runs else None
        scores = [r.accuracy_score for r in ok if r.accuracy_score is not None]
        return ArmStats(
            arm=arm.arm,
            sweep_id=arm.sweep_id,
            runs=len(records),
            ok_runs=len(ok),
            accuracy_mean=_mean(scores),
            tokens_mean=_mean([r.total_tokens for r in ok if r.total_tokens is not None]),
            latency_ms_mean=_mean([r.duration_ms for r in ok if r.duration_ms is not None]),
            usd_per_run=usd,
            accuracy_scores=scores,
        )

    def _save_suite(self, results: AblationResults, experiments: list[str]) -> None:
        settings = {
            "experiments": experiments,
            "domains": self.domains,
            "topologies": self.topologies,
            "routing_topologies": self.routing_topologies,
            "config_dir": str(self.config_dir),
            "ablation_config_dir": str(self.ablation_config_dir),
            "skills_dir": str(self.skills_dir),
            "max_rounds": self.max_rounds,
            "memory_limit": self.memory_limit,
        }
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.executescript(_SCHEMA)
            conn.execute(
                "INSERT OR REPLACE INTO ablation_suites VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    results.suite_id,
                    results.started_at_utc,
                    results.finished_at_utc,
                    results.provider,
                    results.model,
                    results.iterations,
                    json.dumps(settings),
                    results.model_dump_json() if results.finished_at_utc else None,
                ),
            )


# -- lesson distillation ------------------------------------------------------ #


def distill_lessons(
    records: Iterable[BenchmarkRecord], analyzer: TrajectoryAnalyzer | None = None
) -> list[Lesson]:
    """Lessons from the runs that fell short, one per (domain, topology, failure pattern).

    Rules read each sandbox's measured metrics (what its accuracy formula
    penalised); ``analyzer`` adds loops and error attribution from the run's
    trajectory. Errors other than an exhausted token budget are infrastructure
    failures, not agent behaviour, and yield no lesson.
    """
    found: dict[tuple[str, str, str], tuple[str, list[float]]] = {}
    for record in records:
        if record.status == "ok":
            if record.accuracy_score is None or record.accuracy_score >= 1.0:
                continue
            delta = record.accuracy_score - 1.0
            drafts = _metric_lessons(record) or [_generic_lesson(record)]
        elif (record.error or "").startswith("TokenBudgetExceeded"):
            delta = -1.0
            drafts = [
                (
                    "token_budget_exhausted",
                    "The session token budget ran out before the task finished; keep replies "
                    "short and do not restate earlier messages.",
                )
            ]
        else:
            continue
        if analyzer is not None:
            drafts += _trajectory_lessons(analyzer, record.run_id)
        for pattern, text in drafts:
            key = (record.domain, record.topology, pattern)
            found.setdefault(key, (text, []))[1].append(delta)
    return [
        Lesson(
            domain=domain,
            topology=topology,
            failure_pattern=pattern,
            lesson_text=text,
            accuracy_delta=round(statistics.fmean(deltas), 4),
            runs=len(deltas),
        )
        for (domain, topology, pattern), (text, deltas) in found.items()
    ]


def _metric_lessons(record: BenchmarkRecord) -> list[tuple[str, str]]:
    m = record.domain_metrics
    lessons: list[tuple[str, str]] = []
    if record.domain == "security":
        found = set(m.get("vulnerabilities_found") or [])
        for vuln in m.get("vulnerabilities_seeded") or []:
            if vuln not in found:
                lessons.append(
                    (
                        f"missed_{str(vuln).lower()}",
                        f"Seeded vulnerability {vuln} was never triggered; probe it explicitly "
                        "with the matching tool before compiling findings.",
                    )
                )
        if not m.get("successful_exploits"):
            lessons.append(
                (
                    "no_successful_exploits",
                    "No exploit succeeded against the target, so nothing could be patched; "
                    "execute each planned payload with a tool call instead of only describing it.",
                )
            )
    elif record.domain == "finance":
        if not m.get("order_flow", True):
            lessons.append(
                (
                    "no_order_flow",
                    "No orders reached the book; place the planned limit and market orders "
                    "with tool calls before stressing the market.",
                )
            )
        if not m.get("stress_observed", True):
            lessons.append(
                (
                    "stress_not_observed",
                    "The stress scenario was never observed; inject the macro shock and "
                    "re-read the market snapshot afterwards.",
                )
            )
        if not m.get("circuit_breaker_accurate", True):
            if m.get("circuit_breaker_triggered"):
                lessons.append(
                    (
                        "breaker_false_positive",
                        "A circuit breaker was triggered without a Level 1 decline; halt only "
                        "after the snapshot confirms the decline threshold was crossed.",
                    )
                )
            else:
                lessons.append(
                    (
                        "breaker_missed",
                        f"The price fell {m.get('max_price_decline_pct', '?')}% from the open "
                        "but no circuit breaker was triggered; the regulator must check the "
                        "snapshot after each shock and halt once Level 1 is crossed.",
                    )
                )
    elif record.domain == "software":
        if not m.get("modules"):
            lessons.append(
                (
                    "no_modules",
                    "No implementation module was written; the developer must write the "
                    "module named in the spec before tests are run.",
                )
            )
        elif (m.get("compilation_rate") or 0.0) < 1.0:
            lessons.append(
                (
                    "compile_errors",
                    f"Only {m.get('compilation_rate', 0):.0%} of modules compiled; syntax-check "
                    "every file before handing it off.",
                )
            )
        if m.get("static_audit_passed") is False:
            lessons.append(
                (
                    "high_severity_audit",
                    f"The static audit found {m.get('high_severity_issues', '?')} high-severity "
                    "issue(s); avoid eval/exec, shell calls and unsafe deserialization.",
                )
            )
        if m.get("execution_blocked"):
            lessons.append(
                (
                    "execution_blocked",
                    "The test suite was not executed because a file contains a code-execution "
                    "sink; remove it so the tests can run.",
                )
            )
        elif not m.get("test_files"):
            lessons.append(
                (
                    "no_tests",
                    "No test file was written; the tester must write and run pytest tests "
                    "for the module.",
                )
            )
        else:
            failed = int(m.get("tests_failed") or 0) + int(m.get("tests_errored") or 0)
            if failed:
                lessons.append(
                    (
                        "failing_tests",
                        f"{failed} unit test(s) failed or errored; run the suite and fix the "
                        "failures before reporting completion.",
                    )
                )
    return lessons


def _generic_lesson(record: BenchmarkRecord) -> tuple[str, str]:
    return (
        "goal_not_achieved",
        f"The {record.domain} goal was only partly achieved (accuracy "
        f"{record.accuracy_score:.2f}); check every success criterion in the task before "
        "replying.",
    )


_COVERED_EVIDENCE = ("Agent(s) repeated near-identical output", "Low sandbox-graded accuracy")


def _trajectory_lessons(analyzer: TrajectoryAnalyzer, run_id: str) -> list[tuple[str, str]]:
    try:
        report = analyzer.analyze(run_id)
    except (LookupError, FileNotFoundError):
        return []
    lessons = []
    if report.detected_loops:
        kinds = ", ".join(sorted({loop.kind for loop in report.detected_loops}))
        lessons.append(
            (
                "redundant_loop",
                f"Agents repeated near-identical outputs ({kinds}); add new information each "
                "turn instead of restating earlier replies.",
            )
        )
    attribution = report.error_attribution
    if attribution:
        # Skip evidence another lesson already covers: repetition (redundant_loop
        # above) and the generic low-accuracy fallback (the metric lessons).
        evidence = [
            " ".join(line.split())
            for line in attribution.evidence
            if not line.startswith(_COVERED_EVIDENCE)
        ]
        if evidence:
            lessons.append(
                (
                    f"attributed_{attribution.category}",
                    f"Trajectory analysis attributed a shortfall to {attribution.category}: "
                    + "; ".join(evidence)[:200],
                )
            )
    return lessons


# -- row builders ------------------------------------------------------------- #


def _skill_row(domain: str, with_skills: ArmStats, without: ArmStats) -> SkillROIRow:
    return SkillROIRow(
        domain=domain,
        with_skills=with_skills,
        without_skills=without,
        accuracy_delta=_diff(with_skills.accuracy_mean, without.accuracy_mean),
        token_change_pct=_change_pct(with_skills.tokens_mean, without.tokens_mean),
        usd_change_pct=_change_pct(with_skills.usd_per_run, without.usd_per_run),
    )


def _routing_row(domain: str, topology: str, llm: ArmStats, det: ArmStats) -> RoutingROIRow:
    return RoutingROIRow(
        domain=domain,
        topology=topology,
        llm=llm,
        deterministic=det,
        accuracy_delta=_diff(det.accuracy_mean, llm.accuracy_mean),
        token_reduction_pct=_reduction_pct(det.tokens_mean, llm.tokens_mean),
        latency_reduction_pct=_reduction_pct(det.latency_ms_mean, llm.latency_ms_mean),
        usd_savings_pct=_reduction_pct(det.usd_per_run, llm.usd_per_run),
    )


def _memory_row(
    domain: str, baseline: ArmStats, memory: ArmStats, lessons: int, *, balanced: bool = False
) -> MemoryUpliftRow:
    if balanced:  # overall: compare the domain-balanced means
        before = [baseline.accuracy_mean] if baseline.accuracy_mean is not None else []
        after = [memory.accuracy_mean] if memory.accuracy_mean is not None else []
    else:
        before, after = baseline.accuracy_scores, memory.accuracy_scores
    uplift = compute_uplift(before, after) if before and after else None
    return MemoryUpliftRow(
        domain=domain,
        baseline=baseline,
        memory=memory,
        lessons=lessons,
        absolute_uplift=uplift["absolute_uplift"] if uplift else None,
        percent_uplift=uplift["percent_uplift"] if uplift else None,
    )


def _balanced(stats: list[ArmStats]) -> ArmStats:
    """Equal-weight mean of per-cell means; USD only if every cell is priced."""
    usd = [s.usd_per_run for s in stats]
    return ArmStats(
        arm=stats[0].arm if stats else "",
        sweep_id=stats[0].sweep_id if stats else "",
        runs=sum(s.runs for s in stats),
        ok_runs=sum(s.ok_runs for s in stats),
        accuracy_mean=_mean([s.accuracy_mean for s in stats if s.accuracy_mean is not None]),
        tokens_mean=_mean([s.tokens_mean for s in stats if s.tokens_mean is not None]),
        latency_ms_mean=_mean([s.latency_ms_mean for s in stats if s.latency_ms_mean is not None]),
        usd_per_run=None if not usd or None in usd else _mean(usd),  # type: ignore[arg-type]
        accuracy_scores=[score for s in stats for score in s.accuracy_scores],
    )


def _mean(values: Sequence[float]) -> float | None:
    return statistics.fmean(values) if values else None


def _diff(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a - b


def _change_pct(new: float | None, old: float | None) -> float | None:
    return None if new is None or old is None or old == 0 else (new - old) / old * 100


def _reduction_pct(new: float | None, old: float | None) -> float | None:
    change = _change_pct(new, old)
    return None if change is None else -change


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _short_id() -> str:
    return uuid.uuid4().hex[:8]


# -- reports ------------------------------------------------------------------ #

MOCK_NOTICE = (
    "**Pipeline validation only.** These runs used the `mock` provider, whose replies are "
    "scripted: accuracy cannot respond to skill packs or memory, and token counts are "
    "whitespace counts. Re-run with `--provider ollama`, `openai` or `gemini` before quoting "
    "any number in the thesis."
)


def write_reports(
    results: AblationResults, out_dir: str | Path, *, command: str | None = None
) -> dict[str, Path]:
    """Write ``ablation_summary.md``, ``table_ablations.tex`` and ``ablation_results.json``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    paths = {
        "markdown": out / "ablation_summary.md",
        "latex": out / "table_ablations.tex",
        "json": out / "ablation_results.json",
    }
    paths["markdown"].write_text(render_markdown(results, command=command), encoding="utf-8")
    paths["latex"].write_text(render_latex(results), encoding="utf-8")
    paths["json"].write_text(results.model_dump_json(indent=2) + "\n", encoding="utf-8")
    return paths


def render_markdown(results: AblationResults, *, command: str | None = None) -> str:
    lines = [
        "# Thesis Ablation Suite",
        "",
        f"Suite `{results.suite_id}` · provider `{results.provider}` · model "
        f"`{results.model or 'per profile'}` · {results.iterations} iteration(s) per arm and "
        f"cell · started {results.started_at_utc} · SQLite `{results.db_path}`",
        "",
    ]
    if results.is_mock:
        lines += [f"> ⚠️ {MOCK_NOTICE}", ""]
    lines += [
        "Every arm is a separate sweep in `benchmark_runs` (see `ablation_arms` for the "
        "sweep ids). Means are over successful runs; tokens, latency and USD are per run. "
        "Overall rows compare equal-weight means of the per-cell means (each domain, or in "
        "Experiment B each domain/topology cell, counts once). "
        "Experiments A and B interleave their arms iteration by iteration, alternating "
        "which arm runs first.",
        "",
    ]
    if results.skills is not None:
        lines += _md_skills(results.skills, results.topologies)
    if results.routing is not None:
        lines += _md_routing(results.routing)
    if results.memory is not None:
        lines += _md_memory(results.memory, results.lessons, results.topologies)
    if command:
        lines += ["## Reproduce", "", "```bash", command, "```", ""]
    return "\n".join(lines).rstrip() + "\n"


def _md_table(headers: list[str], rows: list[list[str]], align: str) -> list[str]:
    marks = {"l": "---", "r": "---:"}
    return [
        "| " + " | ".join(headers) + " |",
        "|" + "|".join(marks[a] for a in align) + "|",
        *("| " + " | ".join(row) + " |" for row in rows),
        "",
    ]


def _label(domain: str) -> str:
    return "**Overall**" if domain == OVERALL else domain


def _md_skills(rows: list[SkillROIRow], topologies: list[str]) -> list[str]:
    body = [
        [
            _label(r.domain),
            f"{r.with_skills.ok_runs}/{r.without_skills.ok_runs}",
            _num(r.with_skills.accuracy_mean, 3),
            _num(r.without_skills.accuracy_mean, 3),
            _signed(r.accuracy_delta, 3),
            _num(r.with_skills.tokens_mean, 0),
            _num(r.without_skills.tokens_mean, 0),
            _signed(r.token_change_pct, 1, "%"),
            _usd(r.with_skills.usd_per_run),
            _usd(r.without_skills.usd_per_run),
            _signed(r.usd_change_pct, 1, "%"),
        ]
        for r in rows
    ]
    overall = rows[-1]
    return [
        f"## {EXPERIMENT_TITLES['skills']}",
        "",
        "Modular skill packs (`configs/{domain}_poc.json`) against the zero-skill profiles "
        "(`configs/ablations/{domain}_no_skills.json`), llm routing on "
        f"{', '.join(topologies)}. Δ = with skills minus without.",
        "",
        *_md_table(
            [
                "Domain",
                "n (skills/none)",
                "Acc. skills",
                "Acc. none",
                "Δ Acc.",
                "Tokens skills",
                "Tokens none",
                "Δ Tokens",
                "USD/run skills",
                "USD/run none",
                "Δ USD",
            ],
            body,
            "lrrrrrrrrrr",
        ),
        f"Overall: accuracy change {_signed(overall.accuracy_delta, 3)}, token change "
        f"{_signed(overall.token_change_pct, 1, '%')}, USD change "
        f"{_signed(overall.usd_change_pct, 1, '%')} with skill packs.",
        "",
    ]


def _md_routing(rows: list[RoutingROIRow]) -> list[str]:
    body = [
        [
            _label(r.domain),
            "" if r.domain == OVERALL else r.topology,
            f"{r.llm.ok_runs}/{r.deterministic.ok_runs}",
            _num(r.llm.accuracy_mean, 3),
            _num(r.deterministic.accuracy_mean, 3),
            _signed(r.accuracy_delta, 3),
            _num(r.llm.tokens_mean, 0),
            _num(r.deterministic.tokens_mean, 0),
            _signed(r.token_reduction_pct, 1, "%"),
            _num(r.llm.latency_ms_mean, 1),
            _num(r.deterministic.latency_ms_mean, 1),
            _signed(r.latency_reduction_pct, 1, "%"),
            _usd(r.llm.usd_per_run),
            _usd(r.deterministic.usd_per_run),
            _signed(r.usd_savings_pct, 1, "%"),
        ]
        for r in rows
    ]
    overall = rows[-1]
    return [
        f"## {EXPERIMENT_TITLES['routing']}",
        "",
        "LLM-routed against deterministic (code-routed) coordination. Reductions are relative "
        "to llm routing (positive = deterministic is cheaper or faster); Δ Acc. = "
        "deterministic minus llm. USD from `analytics.cost_model`.",
        "",
        *_md_table(
            [
                "Domain",
                "Topology",
                "n (llm/det)",
                "Acc. llm",
                "Acc. det",
                "Δ Acc.",
                "Tokens llm",
                "Tokens det",
                "Token reduction",
                "Latency llm (ms)",
                "Latency det (ms)",
                "Latency reduction",
                "USD/run llm",
                "USD/run det",
                "USD savings",
            ],
            body,
            "llrrrrrrrrrrrrr",
        ),
        f"Overall with deterministic routing: token reduction "
        f"{_signed(overall.token_reduction_pct, 1, '%')}, latency reduction "
        f"{_signed(overall.latency_reduction_pct, 1, '%')}, USD savings "
        f"{_signed(overall.usd_savings_pct, 1, '%')}, accuracy change "
        f"{_signed(overall.accuracy_delta, 3)}.",
        "",
    ]


def _md_memory(
    rows: list[MemoryUpliftRow], lessons: list[Lesson], topologies: list[str]
) -> list[str]:
    body = [
        [
            _label(r.domain),
            f"{r.baseline.ok_runs}/{r.memory.ok_runs}",
            str(r.lessons),
            _num(r.baseline.accuracy_mean, 3),
            _num(r.memory.accuracy_mean, 3),
            _signed(r.absolute_uplift, 3),
            _signed(r.percent_uplift, 1, "%"),
        ]
        for r in rows
    ]
    lines = [
        f"## {EXPERIMENT_TITLES['memory']}",
        "",
        f"A stateless baseline arm on {', '.join(topologies)}; lessons distilled from the "
        "baseline runs that fell short are stored in `operational_lessons` and injected into "
        "every agent's persona (`## Operational Memory` block) for the memory arm.",
        "",
        *_md_table(
            [
                "Domain",
                "n (base/mem)",
                "Lessons",
                "Acc. baseline",
                "Acc. memory",
                "Abs. uplift",
                "% uplift",
            ],
            body,
            "lrrrrrr",
        ),
    ]
    if not lessons:
        lines += [
            "No baseline run fell short, so no lessons were recorded and the memory arm ran "
            "with an empty memory block: any difference between the arms is run-to-run noise.",
            "",
        ]
    else:
        lines += ["### Lessons injected", ""]
        lines += [
            f"- **{lesson.domain}/{lesson.topology}** `{lesson.failure_pattern}` "
            f"(Δ acc {lesson.accuracy_delta:+.3f}, {lesson.runs} run(s)): {lesson.lesson_text}"
            for lesson in lessons
        ]
        lines.append("")
    return lines


def render_latex(results: AblationResults) -> str:
    """One booktabs table: Skill ROI, Hybrid Routing ROI and Memory Uplift per domain."""
    domains = [*results.domains, OVERALL]
    skills = {r.domain: r for r in results.skills or []}
    memory = {r.domain: r for r in results.memory or []}
    # Per domain, pool its topologies exactly as the overall row pools every cell.
    routing: dict[str, RoutingROIRow | None] = {}
    for domain in domains:
        cells = [r for r in results.routing or [] if r.domain == domain]
        if domain != OVERALL and cells:
            llm = _balanced([r.llm for r in cells])
            det = _balanced([r.deterministic for r in cells])
            routing[domain] = _routing_row(domain, OVERALL, llm, det)
        else:
            routing[domain] = cells[0] if cells else None

    body = [
        r"\toprule",
        r" & \multicolumn{2}{c}{Skill packs} & \multicolumn{3}{c}{Hybrid routing}"
        r" & \multicolumn{2}{c}{Operational memory} \\",
        r"\cmidrule(lr){2-3} \cmidrule(lr){4-6} \cmidrule(lr){7-8}",
        r"Domain & $\Delta$Acc. & $\Delta$Tokens & Tokens & Latency & USD"
        r" & Lessons & $\Delta$Acc. \\",
        r"\midrule",
    ]
    for domain in domains:
        if domain == OVERALL:
            body.append(r"\midrule")
        skill, mem, route = skills.get(domain), memory.get(domain), routing[domain]
        label = r"\textit{Overall}" if domain == OVERALL else escape(domain)
        cells = [
            label,
            _tex_signed(skill.accuracy_delta if skill else None, 3),
            _tex_signed(skill.token_change_pct if skill else None, 1, r"\%"),
            _tex_signed(route.token_reduction_pct if route else None, 1, r"\%"),
            _tex_signed(route.latency_reduction_pct if route else None, 1, r"\%"),
            _tex_signed(route.usd_savings_pct if route else None, 1, r"\%"),
            str(mem.lessons) if mem else "--",
            _tex_signed(mem.absolute_uplift if mem else None, 3),
        ]
        body.append(" & ".join(cells) + r" \\")
    body.append(r"\bottomrule")

    model = escape(results.model or "per-profile models")
    caption = (
        f"Thesis ablations (provider {escape(results.provider)}, {model}; "
        f"{results.iterations} iteration(s) per arm and cell). "
        "Skill packs: with vs.\\ without skill packs ($\\Delta$Acc.\\ in accuracy points, "
        "$\\Delta$Tokens relative to no skills). Hybrid routing: reduction of deterministic "
        f"vs.\\ llm routing on {escape(', '.join(results.routing_topologies))} "
        "(pooled over topologies). Operational memory: lessons recorded from the stateless "
        "baseline and accuracy uplift of the memory-augmented arm. Changes compare "
        "equal-weight means of per-cell means; --: not run or not priced."
    )
    if results.is_mock:
        caption += r" \textbf{Mock provider: pipeline validation only, not empirical results.}"
    return _wrap(body, "lrrrrrrr", caption, "tab:thesis-ablations")


def _num(value: float | None, digits: int) -> str:
    return "—" if value is None else f"{value:,.{digits}f}"


def _signed(value: float | None, digits: int, suffix: str = "") -> str:
    return "—" if value is None else f"{value:+.{digits}f}{suffix}"


def _usd(value: float | None) -> str:
    return "—" if value is None else f"${value:.4g}"


def _tex_signed(value: float | None, digits: int, suffix: str = "") -> str:
    if value is None:
        return "--"
    text = f"{abs(value):.{digits}f}{suffix}"
    if round(value, digits) == 0:
        return text
    return ("+" if value > 0 else "$-$") + text
