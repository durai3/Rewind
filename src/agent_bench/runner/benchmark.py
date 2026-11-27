"""Cross-domain benchmark runner: sweep, persist to SQLite, export CSV/JSON."""

from __future__ import annotations

import csv
import json
import sqlite3
import statistics
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, get_args

from opentelemetry.sdk.trace import TracerProvider
from pydantic import BaseModel, ConfigDict, Field

from agent_bench.adapters import NativeSwarmAdapter
from agent_bench.agent import TRACER_NAME, AgentFactory, Participant
from agent_bench.config import FrameworkConfig, ProviderName, RoutingMode, Topology, load_config
from agent_bench.llm import BaseLLMProvider, MockLLMProvider, create_llm_provider
from agent_bench.runner.scenarios import SCENARIOS, Domain, DomainScenario
from agent_bench.sandboxes import BaseSandbox
from agent_bench.skills import SkillRegistry
from agent_bench.telemetry import init_telemetry
from agent_bench.topologies import TopologyFactory

DOMAINS: tuple[str, ...] = get_args(Domain)
TOPOLOGIES: tuple[str, ...] = get_args(Topology)
ROUTING_MODES: tuple[str, ...] = get_args(RoutingMode)

AgentBuilder = Callable[
    [FrameworkConfig, BaseSandbox, BaseLLMProvider, TracerProvider],
    Mapping[str, Participant],
]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS benchmark_runs (
    run_id                  TEXT PRIMARY KEY,
    timestamp_utc           TEXT    NOT NULL,
    domain                  TEXT    NOT NULL,
    topology                TEXT    NOT NULL,
    routing_mode            TEXT    NOT NULL,
    adapter_type            TEXT    NOT NULL,
    iteration               INTEGER NOT NULL,
    duration_ms             REAL,
    total_hops              INTEGER,
    total_prompt_tokens     INTEGER,
    total_completion_tokens INTEGER,
    total_tokens            INTEGER,
    accuracy_score          REAL,
    goal_achieved           INTEGER,
    converged               INTEGER,
    budget_exceeded         INTEGER,
    domain_metrics_json     TEXT    NOT NULL,
    artifacts_json          TEXT    NOT NULL,
    sweep_id                TEXT    NOT NULL,
    provider                TEXT    NOT NULL,
    model                   TEXT,
    status                  TEXT    NOT NULL,
    error                   TEXT
);
CREATE INDEX IF NOT EXISTS idx_benchmark_runs_group
    ON benchmark_runs (domain, topology, routing_mode);
CREATE INDEX IF NOT EXISTS idx_benchmark_runs_sweep ON benchmark_runs (sweep_id);
"""

# Everything except artifacts_json, which can exceed spreadsheet cell limits.
CSV_COLUMNS = [
    "run_id",
    "sweep_id",
    "timestamp_utc",
    "domain",
    "topology",
    "routing_mode",
    "adapter_type",
    "provider",
    "model",
    "iteration",
    "status",
    "error",
    "duration_ms",
    "total_hops",
    "total_prompt_tokens",
    "total_completion_tokens",
    "total_tokens",
    "accuracy_score",
    "goal_achieved",
    "converged",
    "budget_exceeded",
    "domain_metrics_json",
]
_SUMMARY_METRICS = ("duration_ms", "total_tokens", "total_hops", "accuracy_score")


class RunSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    domain: Domain
    topology: Topology
    routing_mode: RoutingMode
    iteration: int


class BenchmarkRecord(BaseModel):
    """One row of ``benchmark_runs``. Failed runs keep their spec and error."""

    run_id: str
    timestamp_utc: str
    domain: Domain
    topology: Topology
    routing_mode: RoutingMode
    adapter_type: str
    iteration: int
    duration_ms: float | None = None
    total_hops: int | None = None
    total_prompt_tokens: int | None = None
    total_completion_tokens: int | None = None
    total_tokens: int | None = None
    accuracy_score: float | None = None
    goal_achieved: bool | None = None
    converged: bool | None = None
    budget_exceeded: bool | None = None
    domain_metrics: dict[str, Any] = Field(default_factory=dict)
    artifacts: dict[str, Any] = Field(default_factory=dict)
    sweep_id: str
    provider: ProviderName
    model: str | None = None
    status: Literal["ok", "error"] = "ok"
    error: str | None = None

    def to_row(self) -> dict[str, Any]:
        row = self.model_dump(exclude={"domain_metrics", "artifacts"})
        for key in ("goal_achieved", "converged", "budget_exceeded"):
            row[key] = None if row[key] is None else int(row[key])
        row["domain_metrics_json"] = json.dumps(self.domain_metrics, default=str, sort_keys=True)
        row["artifacts_json"] = json.dumps(self.artifacts, default=str, sort_keys=True)
        return row


def ensure_schema(db_path: str | Path) -> None:
    """Create ``benchmark_runs`` (and its indexes) in ``db_path`` if missing."""
    with closing(sqlite3.connect(db_path)) as conn:
        conn.executescript(_SCHEMA)


def insert_record(db_path: str | Path, record: BenchmarkRecord) -> None:
    """Append one run to ``benchmark_runs``; call :func:`ensure_schema` first."""
    row = record.to_row()
    columns = ", ".join(row)
    placeholders = ", ".join(f":{key}" for key in row)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(f"INSERT INTO benchmark_runs ({columns}) VALUES ({placeholders})", row)


def native_agents(
    config: FrameworkConfig,
    sandbox: BaseSandbox,
    llm_provider: BaseLLMProvider,
    tracer_provider: TracerProvider,
    *,
    skills_dir: str | Path = "skills",
) -> dict[str, Participant]:
    """Default builder: SwarmAgents with the sandbox's tools, behind NativeSwarmAdapter."""
    agents = AgentFactory(
        config,
        SkillRegistry(skills_dir),
        sandbox.get_tools(),
        llm_provider=llm_provider,
        tracer_provider=tracer_provider,
    ).build()
    return {aid: NativeSwarmAdapter(agent) for aid, agent in agents.items()}


class BenchmarkRunner:
    """Runs every ``(domain, topology, routing_mode, iteration)`` combination.

    Deterministic routing is only planned for topologies that support it
    (star, tree). Each run gets a fresh sandbox and agents, a UUID ``run_id``
    shared by its spans and its ``benchmark_runs`` row, and is persisted as
    soon as it finishes. A run that raises is recorded with ``status="error"``
    and the sweep continues.
    """

    def __init__(
        self,
        domains: Sequence[Domain],
        topologies: Sequence[Topology],
        routing_modes: Sequence[RoutingMode] = ("llm",),
        iterations: int = 1,
        provider: ProviderName = "mock",
        db_path: str | Path = "logs/telemetry_metrics.db",
        *,
        config_dir: str | Path = "configs",
        skills_dir: str | Path = "skills",
        max_rounds: int = 2,
        mock_latency_ms: float = 0.0,
        model: str | None = None,
        agent_builder: AgentBuilder | None = None,
        on_record: Callable[[BenchmarkRecord], None] | None = None,
    ) -> None:
        _check_choices("domain", domains, DOMAINS)
        _check_choices("topology", topologies, TOPOLOGIES)
        _check_choices("routing mode", routing_modes, ROUTING_MODES)
        if provider not in get_args(ProviderName):
            raise ValueError(f"Unknown provider '{provider}'")
        if iterations < 1:
            raise ValueError("iterations must be >= 1")
        self.domains = list(dict.fromkeys(domains))
        self.topologies = list(dict.fromkeys(topologies))
        self.routing_modes = list(dict.fromkeys(routing_modes))
        self.iterations = iterations
        self.provider: ProviderName = provider
        self.db_path = Path(db_path)
        self.config_dir = Path(config_dir)
        self.skills_dir = Path(skills_dir)
        self.max_rounds = max_rounds
        self.mock_latency_ms = mock_latency_ms
        self.model = model  # overrides each profile's primary_model when set
        self.agent_builder = agent_builder
        self.on_record = on_record
        self.sweep_id = uuid.uuid4().hex
        self.records: list[BenchmarkRecord] = []

    def plan(self) -> list[RunSpec]:
        return [
            RunSpec(domain=d, topology=t, routing_mode=m, iteration=i)
            for d in self.domains
            for t in self.topologies
            for m in self.routing_modes
            if TopologyFactory.supports_routing(t, m)
            for i in range(1, self.iterations + 1)
        ]

    def pending(self) -> list[RunSpec]:
        """Specs :meth:`run` will execute; subclasses filter this (e.g. to resume)."""
        return self.plan()

    async def execute(self, spec: RunSpec, tracer_provider: TracerProvider) -> BenchmarkRecord:
        """Run one spec; subclasses wrap this (e.g. with a timeout)."""
        return await self.run_one(spec, tracer_provider)

    async def run(self) -> list[BenchmarkRecord]:
        tracer_provider = init_telemetry(self.db_path)
        try:
            self._ensure_schema()
            for spec in self.pending():
                record = await self.execute(spec, tracer_provider)
                self._insert(record)
                self.records.append(record)
                if self.on_record:
                    self.on_record(record)
        finally:
            tracer_provider.shutdown()
        return list(self.records)

    def _base_fields(self, spec: RunSpec, run_id: str | None = None) -> dict[str, Any]:
        return {
            "run_id": run_id or uuid.uuid4().hex,
            "timestamp_utc": datetime.now(UTC).isoformat(timespec="milliseconds"),
            **spec.model_dump(),
            "sweep_id": self.sweep_id,
            "provider": self.provider,
            "model": self.model,
            "adapter_type": "unknown",
        }

    def error_record(self, spec: RunSpec, error: str, **fields: Any) -> BenchmarkRecord:
        return BenchmarkRecord(
            **(self._base_fields(spec) | fields), status="error", error=error
        )

    async def run_one(self, spec: RunSpec, tracer_provider: TracerProvider) -> BenchmarkRecord:
        scenario = SCENARIOS[spec.domain]
        run_id = uuid.uuid4().hex
        base = self._base_fields(spec, run_id)
        sandbox = scenario.sandbox_factory()
        llm: BaseLLMProvider | None = None
        try:
            sandbox.reset()
            if hasattr(sandbox, "tracer"):
                sandbox.tracer = tracer_provider.get_tracer(TRACER_NAME)
            config = self._config_for(scenario, spec)
            base["model"] = config.base_compute_layer.primary_model
            llm = self._llm_for(config, scenario)
            agents = self._build_agents(config, sandbox, llm, tracer_provider)
            base["adapter_type"] = _adapter_type(agents.values())
            topology = TopologyFactory.create(spec.topology, agents, config, spec.routing_mode)
            result = await topology.run(scenario.task, run_id=run_id, max_rounds=self.max_rounds)
            evaluation = await sandbox.evaluate(result)
            return BenchmarkRecord(
                **base,
                duration_ms=round(result.duration_ms, 3),
                total_hops=result.total_hops,
                total_prompt_tokens=result.total_prompt_tokens,
                total_completion_tokens=result.total_completion_tokens,
                total_tokens=result.total_tokens,
                accuracy_score=evaluation.accuracy_score,
                goal_achieved=evaluation.goal_achieved,
                converged=result.converged,
                budget_exceeded=result.budget_exceeded,
                domain_metrics=evaluation.domain_metrics,
                artifacts=evaluation.artifacts,
            )
        except Exception as exc:  # one broken run must not abort the sweep
            return BenchmarkRecord(**base, status="error", error=f"{type(exc).__name__}: {exc}")
        finally:
            if llm is not None:
                await llm.aclose()
            sandbox.close()

    # -- persistence & export ------------------------------------------------ #

    def fetch_rows(self, *, all_sweeps: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM benchmark_runs"
        params: tuple[str, ...] = ()
        if not all_sweeps:
            sql, params = sql + " WHERE sweep_id = ?", (self.sweep_id,)
        with closing(sqlite3.connect(self.db_path)) as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute(sql + " ORDER BY rowid", params)]

    def export_results(
        self, output_dir: str | Path, *, all_sweeps: bool = False
    ) -> dict[str, Path]:
        """Write ``benchmark_results.csv`` and ``benchmark_summary.json``.

        Exports this sweep's runs, or every run in the database with ``all_sweeps``.
        Summary means cover successful runs only.
        """
        rows = self.fetch_rows(all_sweeps=all_sweeps)
        output = Path(output_dir)
        output.mkdir(parents=True, exist_ok=True)
        csv_path = output / "benchmark_results.csv"
        with csv_path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

        summary = {
            "sweep_id": None if all_sweeps else self.sweep_id,
            "generated_at_utc": datetime.now(UTC).isoformat(timespec="seconds"),
            "total_runs": len(rows),
            "failed_runs": sum(r["status"] != "ok" for r in rows),
            "groups": _summarise(rows, ("domain", "topology", "routing_mode")),
            "by_topology": _summarise(rows, ("topology", "routing_mode")),
        }
        json_path = output / "benchmark_summary.json"
        json_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        return {"csv": csv_path, "json": json_path}

    # -- internals ----------------------------------------------------------- #

    def config_path(self, scenario: DomainScenario, spec: RunSpec) -> Path:
        """The profile a run loads; subclasses swap it (e.g. for ablation configs)."""
        return self.config_dir / scenario.config_file

    def _config_for(self, scenario: DomainScenario, spec: RunSpec) -> FrameworkConfig:
        config = load_config(self.config_path(scenario, spec))
        overrides: dict[str, Any] = {"provider": self.provider}
        if self.model:
            overrides["primary_model"] = self.model
        compute = config.base_compute_layer.model_copy(update=overrides)
        return config.model_copy(
            update={
                "selected_communication_topology": spec.topology,
                "routing_mode": spec.routing_mode,
                "base_compute_layer": compute,
            }
        )

    def _llm_for(self, config: FrameworkConfig, scenario: DomainScenario) -> BaseLLMProvider:
        if self.provider == "mock":
            return MockLLMProvider(
                config.base_compute_layer.primary_model,
                simulated_latency_ms=self.mock_latency_ms,
                responses=scenario.mock_responses,
            )
        return create_llm_provider(config.base_compute_layer)

    def _build_agents(
        self,
        config: FrameworkConfig,
        sandbox: BaseSandbox,
        llm: BaseLLMProvider,
        tracer_provider: TracerProvider,
    ) -> Mapping[str, Participant]:
        if self.agent_builder:
            return self.agent_builder(config, sandbox, llm, tracer_provider)
        return native_agents(config, sandbox, llm, tracer_provider, skills_dir=self.skills_dir)

    def _ensure_schema(self) -> None:
        ensure_schema(self.db_path)

    def _insert(self, record: BenchmarkRecord) -> None:
        insert_record(self.db_path, record)


def _check_choices(kind: str, values: Iterable[str], allowed: Iterable[str]) -> None:
    allowed = tuple(allowed)
    values = list(values)
    if not values:
        raise ValueError(f"at least one {kind} is required")
    unknown = [v for v in values if v not in allowed]
    if unknown:
        raise ValueError(f"Unknown {kind}(s) {unknown}; choose from {list(allowed)}")


def _adapter_type(agents: Iterable[Participant]) -> str:
    kinds = sorted({getattr(a, "adapter_type", "custom") for a in agents})
    return "+".join(kinds) or "unknown"


def _summarise(rows: list[dict[str, Any]], keys: tuple[str, ...]) -> list[dict[str, Any]]:
    groups: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(tuple(row[k] for k in keys), []).append(row)
    summary = []
    for group_key, members in groups.items():
        ok = [m for m in members if m["status"] == "ok"]
        entry: dict[str, Any] = dict(zip(keys, group_key))
        entry |= {"runs": len(members), "failed_runs": len(members) - len(ok)}
        for metric in _SUMMARY_METRICS:
            values = [m[metric] for m in ok if m[metric] is not None]
            entry[f"mean_{metric}"] = round(statistics.fmean(values), 4) if values else None
        accuracies = [m["accuracy_score"] for m in ok if m["accuracy_score"] is not None]
        entry["stdev_accuracy_score"] = (
            round(statistics.pstdev(accuracies), 4) if len(accuracies) > 1 else 0.0
        )
        goals = [m["goal_achieved"] for m in ok if m["goal_achieved"] is not None]
        entry["goal_achieved_rate"] = round(sum(goals) / len(goals), 4) if goals else None
        summary.append(entry)
    return summary


__all__ = [
    "CSV_COLUMNS",
    "DOMAINS",
    "ROUTING_MODES",
    "TOPOLOGIES",
    "AgentBuilder",
    "BenchmarkRecord",
    "BenchmarkRunner",
    "RunSpec",
    "ensure_schema",
    "insert_record",
    "native_agents",
]
