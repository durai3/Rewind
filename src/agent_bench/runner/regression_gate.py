"""CI/CD quality gate over ``benchmark_runs``: block accuracy, token and latency regressions.

    python -m agent_bench.runner.regression_gate --db logs/demo_telemetry.db --min-accuracy 0.7
    python -m agent_bench.runner.regression_gate --db candidate.db --baseline-db baseline.db \\
        --markdown-out gate.md

Every ``(domain, topology, routing_mode)`` group in the candidate database is
checked against absolute thresholds (mean accuracy, budget overruns) and, when
a baseline database is given, against the matching baseline group's mean
tokens and latency. Means are taken over successful runs only, as in the
dashboard. Groups that exist on one side only are reported but never compared.

Exit code 0 means the gate passed, 1 that it failed, 2 a usage error.
"""

from __future__ import annotations

import argparse
import sqlite3
import statistics
import sys
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

GroupKey = tuple[str, str, str]
Rule = Literal[
    "no_runs",
    "no_successful_runs",
    "accuracy_missing",
    "min_accuracy",
    "token_increase",
    "latency_increase",
    "budget_exceeded",
]


class _GateModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class GateThresholds(_GateModel):
    min_accuracy: float = Field(default=0.75, ge=0.0, le=1.0)
    max_token_increase_pct: float = Field(default=15.0, ge=0.0)
    max_latency_increase_pct: float = Field(default=20.0, ge=0.0)
    require_zero_budget_exceeded: bool = True


class GroupMetrics(_GateModel):
    domain: str
    topology: str
    routing_mode: str
    runs: int
    ok_runs: int
    avg_accuracy: float | None
    avg_tokens: float | None
    avg_latency_ms: float | None
    budget_exceeded_runs: int

    @property
    def key(self) -> GroupKey:
        return (self.domain, self.topology, self.routing_mode)

    @property
    def label(self) -> str:
        return "/".join(self.key)


class Violation(_GateModel):
    rule: Rule
    group: str | None
    message: str
    observed: float | None = None
    limit: float | None = None


class GroupResult(_GateModel):
    candidate: GroupMetrics
    baseline: GroupMetrics | None
    token_change_pct: float | None
    latency_change_pct: float | None
    passed: bool


class GateReport(_GateModel):
    passed: bool
    thresholds: GateThresholds
    candidate_db: str
    baseline_db: str | None
    candidate_runs: int
    baseline_runs: int | None
    groups: list[GroupResult]
    violations: list[Violation]
    missing_groups: list[str] = Field(description="baseline groups absent from the candidate")
    notes: list[str]

    def to_markdown(self) -> str:
        """Summary table plus violations, ready for ``$GITHUB_STEP_SUMMARY`` or a PR comment."""
        verdict = "✅ PASSED" if self.passed else "❌ FAILED"
        t = self.thresholds
        source = f"Candidate: `{self.candidate_db}` ({self.candidate_runs} runs)"
        if self.baseline_db is not None:
            source += f" · Baseline: `{self.baseline_db}` ({self.baseline_runs or 0} runs)"
        budget = "none allowed" if t.require_zero_budget_exceeded else "allowed"
        lines = [
            f"## Benchmark regression gate: {verdict}",
            "",
            source,
            "",
            f"Thresholds: accuracy ≥ {t.min_accuracy:.2f} · "
            f"tokens ≤ +{t.max_token_increase_pct:g}% · "
            f"latency ≤ +{t.max_latency_increase_pct:g}% · budget overruns: {budget}",
            "",
        ]
        if self.groups:
            lines += [
                "| | Domain | Topology | Routing | Runs (ok/total) | Accuracy | Tokens "
                "| Δ Tokens | Latency (ms) | Δ Latency | Budget exceeded |",
                "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|",
            ]
            for g in self.groups:
                c = g.candidate
                new = g.baseline is None and self.baseline_db is not None
                lines.append(
                    f"| {'✅' if g.passed else '❌'} | {c.domain} | {c.topology} "
                    f"| {c.routing_mode} | {c.ok_runs}/{c.runs} "
                    f"| {_fmt(c.avg_accuracy, '{:.2f}')} | {_fmt(c.avg_tokens, '{:,.0f}')} "
                    f"| {'new' if new else _fmt(g.token_change_pct, '{:+.1f}%')} "
                    f"| {_fmt(c.avg_latency_ms, '{:,.1f}')} "
                    f"| {'new' if new else _fmt(g.latency_change_pct, '{:+.1f}%')} "
                    f"| {c.budget_exceeded_runs} |"
                )
            lines.append("")
        if self.violations:
            lines += [f"### Violations ({len(self.violations)})", ""]
            lines += [f"- **{v.group or 'gate'}**: {v.message}" for v in self.violations]
            lines.append("")
        if self.missing_groups:
            lines.append(
                "Baseline groups not run by the candidate: "
                + ", ".join(f"`{g}`" for g in self.missing_groups)
            )
            lines.append("")
        lines += [f"> {note}" for note in self.notes]
        return "\n".join(lines).rstrip() + "\n"


def _fmt(value: float | None, fmt: str) -> str:
    return "—" if value is None else fmt.format(value)


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 4) if values else None


def _change_pct(candidate: float | None, baseline: float | None) -> float | None:
    if candidate is None or not baseline:
        return None
    return round((candidate - baseline) / baseline * 100, 2)


def load_groups(db_path: str | Path, *, sweep_id: str | None = None) -> list[GroupMetrics]:
    """Per-group aggregates from ``benchmark_runs``; empty if the file or table is missing."""
    path = Path(db_path)
    if not path.is_file():
        return []
    sql = (
        "SELECT domain, topology, routing_mode, status, accuracy_score, total_tokens, "
        "duration_ms, budget_exceeded FROM benchmark_runs"
    )
    params: tuple[str, ...] = ()
    if sweep_id:
        sql += " WHERE sweep_id = ?"
        params = (sweep_id,)
    # mode=ro: the gate must never create or modify the database it judges.
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "benchmark_runs" not in tables:
            return []
        rows = [dict(r) for r in conn.execute(sql, params)]

    buckets: dict[GroupKey, list[dict[str, Any]]] = {}
    for row in rows:
        buckets.setdefault((row["domain"], row["topology"], row["routing_mode"]), []).append(row)
    groups = []
    for (domain, topology, routing_mode), members in sorted(buckets.items()):
        ok = [r for r in members if r["status"] == "ok"]

        def column(name: str, ok: list[dict[str, Any]] = ok) -> list[float]:
            return [float(r[name]) for r in ok if r[name] is not None]

        groups.append(
            GroupMetrics(
                domain=domain,
                topology=topology,
                routing_mode=routing_mode,
                runs=len(members),
                ok_runs=len(ok),
                avg_accuracy=_mean(column("accuracy_score")),
                avg_tokens=_mean(column("total_tokens")),
                avg_latency_ms=_mean(column("duration_ms")),
                budget_exceeded_runs=sum(bool(r["budget_exceeded"]) for r in members),
            )
        )
    return groups


class RegressionGate:
    def __init__(
        self,
        candidate_db: str | Path,
        baseline_db: str | Path | None = None,
        thresholds: GateThresholds | None = None,
        *,
        candidate_sweep_id: str | None = None,
        baseline_sweep_id: str | None = None,
    ) -> None:
        self.candidate_db = Path(candidate_db)
        self.baseline_db = Path(baseline_db) if baseline_db is not None else None
        self.thresholds = thresholds or GateThresholds()
        self.candidate_sweep_id = candidate_sweep_id
        self.baseline_sweep_id = baseline_sweep_id

    def evaluate(self) -> GateReport:
        candidate = load_groups(self.candidate_db, sweep_id=self.candidate_sweep_id)
        baseline: dict[GroupKey, GroupMetrics] = {}
        notes: list[str] = []
        if self.baseline_db is not None:
            baseline = {
                g.key: g for g in load_groups(self.baseline_db, sweep_id=self.baseline_sweep_id)
            }
            if not baseline:
                notes.append(
                    f"⚠️ Baseline `{self.baseline_db}` has no benchmark runs: "
                    "token and latency checks were skipped."
                )
        else:
            notes.append("No baseline given: only absolute thresholds were checked.")

        violations: list[Violation] = []
        if not candidate:
            violations.append(
                Violation(
                    rule="no_runs",
                    group=None,
                    message=f"no benchmark runs found in `{self.candidate_db}`",
                )
            )
        results = []
        for group in candidate:
            base = baseline.get(group.key)
            found = self._check(group, base)
            violations += found
            results.append(
                GroupResult(
                    candidate=group,
                    baseline=base,
                    token_change_pct=_change_pct(group.avg_tokens, base and base.avg_tokens),
                    latency_change_pct=_change_pct(
                        group.avg_latency_ms, base and base.avg_latency_ms
                    ),
                    passed=not found,
                )
            )
        seen = {g.key for g in candidate}
        return GateReport(
            passed=not violations,
            thresholds=self.thresholds,
            candidate_db=str(self.candidate_db),
            baseline_db=str(self.baseline_db) if self.baseline_db is not None else None,
            candidate_runs=sum(g.runs for g in candidate),
            baseline_runs=(
                sum(g.runs for g in baseline.values()) if self.baseline_db is not None else None
            ),
            groups=results,
            violations=violations,
            missing_groups=["/".join(k) for k in sorted(baseline) if k not in seen],
            notes=notes,
        )

    def _check(self, group: GroupMetrics, base: GroupMetrics | None) -> list[Violation]:
        t = self.thresholds
        label = group.label
        if group.ok_runs == 0:
            return [
                Violation(
                    rule="no_successful_runs",
                    group=label,
                    message=f"all {group.runs} runs failed",
                    observed=0,
                )
            ]
        found = []
        if group.avg_accuracy is None:
            found.append(
                Violation(rule="accuracy_missing", group=label, message="no accuracy recorded")
            )
        elif group.avg_accuracy < t.min_accuracy:
            found.append(
                Violation(
                    rule="min_accuracy",
                    group=label,
                    message=f"accuracy {group.avg_accuracy:.4g} < {t.min_accuracy:g}",
                    observed=group.avg_accuracy,
                    limit=t.min_accuracy,
                )
            )
        if t.require_zero_budget_exceeded and group.budget_exceeded_runs:
            found.append(
                Violation(
                    rule="budget_exceeded",
                    group=label,
                    message=f"{group.budget_exceeded_runs} of {group.runs} runs exceeded the "
                    "token budget",
                    observed=group.budget_exceeded_runs,
                    limit=0,
                )
            )
        if base is None:
            return found
        for rule, metric, unit, limit, candidate_value, baseline_value in (
            ("token_increase", "tokens", "", t.max_token_increase_pct,
             group.avg_tokens, base.avg_tokens),
            ("latency_increase", "latency", " ms", t.max_latency_increase_pct,
             group.avg_latency_ms, base.avg_latency_ms),
        ):
            change = _change_pct(candidate_value, baseline_value)
            if change is not None and change > limit:
                found.append(
                    Violation(
                        rule=rule,
                        group=label,
                        message=f"{metric} +{change:.1f}% vs baseline "
                        f"({baseline_value:,.1f} → {candidate_value:,.1f}{unit}; "
                        f"limit +{limit:g}%)",
                        observed=change,
                        limit=limit,
                    )
                )
        return found


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m agent_bench.runner.regression_gate",
        description=__doc__.split("\n")[0],
    )
    add_gate_arguments(parser)
    return parser


def add_gate_arguments(parser: argparse.ArgumentParser) -> None:
    """Gate options, shared by this module's CLI and ``agent_bench.cli gate``."""
    defaults = GateThresholds()
    parser.add_argument("--db", default="logs/telemetry_metrics.db", help="candidate database")
    parser.add_argument("--baseline-db", default=None, help="baseline database to compare with")
    parser.add_argument("--sweep-id", default=None, help="gate one candidate sweep only")
    parser.add_argument("--baseline-sweep-id", default=None, help="compare with one baseline sweep")
    parser.add_argument("--min-accuracy", type=float, default=defaults.min_accuracy)
    parser.add_argument(
        "--max-token-increase-pct", type=float, default=defaults.max_token_increase_pct
    )
    parser.add_argument(
        "--max-latency-increase-pct", type=float, default=defaults.max_latency_increase_pct
    )
    parser.add_argument(
        "--allow-budget-exceeded",
        action="store_true",
        help="do not fail on runs that exceeded their token budget",
    )
    parser.add_argument("--markdown-out", default=None, help="also write the summary here")
    parser.add_argument("--json-out", default=None, help="write the full report as JSON")


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    return run_gate(parser.parse_args(argv), parser)


def run_gate(args: argparse.Namespace, parser: argparse.ArgumentParser) -> int:
    """Evaluate, print the Markdown summary, write optional outputs; 0 = passed, 1 = failed."""
    try:
        thresholds = GateThresholds(
            min_accuracy=args.min_accuracy,
            max_token_increase_pct=args.max_token_increase_pct,
            max_latency_increase_pct=args.max_latency_increase_pct,
            require_zero_budget_exceeded=not args.allow_budget_exceeded,
        )
    except ValidationError as exc:
        parser.error(f"invalid threshold: {exc.errors()[0]['loc'][0]}: {exc.errors()[0]['msg']}")
    report = RegressionGate(
        args.db,
        args.baseline_db,
        thresholds,
        candidate_sweep_id=args.sweep_id,
        baseline_sweep_id=args.baseline_sweep_id,
    ).evaluate()
    markdown = report.to_markdown()
    print(markdown, end="")
    if args.markdown_out:
        Path(args.markdown_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.markdown_out).write_text(markdown, encoding="utf-8")
    if args.json_out:
        Path(args.json_out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json_out).write_text(report.model_dump_json(indent=2), encoding="utf-8")
    return 0 if report.passed else 1


if __name__ == "__main__":
    sys.exit(main())
