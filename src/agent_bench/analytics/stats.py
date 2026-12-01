"""Statistical analysis of ``benchmark_runs``: descriptive stats, CIs, and significance tests.

Conventions:
- Only successful runs are analysed; failed runs are counted separately.
- 95% CIs use Student's t (``mean +/- t(0.975, n-1) * std / sqrt(n)``, sample std).
- Kruskal-Wallis compares the six topologies per domain and metric, using
  llm routing so every topology is measured under the same routing.
- Mann-Whitney U compares llm vs. deterministic routing on star and tree
  per domain and metric (two-sided). Effect sizes: epsilon-squared (H / (n-1))
  and rank-biserial r (positive = llm higher).
- p-values are Holm-adjusted within each test family.
- Groups with n < 2 report ``note="insufficient_samples"``; groups whose
  values are all identical report ``note="no_variance"``; both get ``p_value=None``.
"""

from __future__ import annotations

import math
import sqlite3
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats as sps

METRICS = ("accuracy_score", "total_tokens", "duration_ms", "total_hops")
GROUP_KEYS = ("domain", "topology", "routing_mode")
TOPOLOGY_ORDER = ("star", "mesh", "tree", "chain", "blackboard", "debate")
DOMAIN_ORDER = ("security", "finance", "software")
HYBRID_TOPOLOGIES = ("star", "tree")
ROUTING_TESTED_METRICS = ("total_tokens", "duration_ms", "accuracy_score")

_RUN_COLUMNS = [
    "run_id", "sweep_id", "timestamp_utc", "domain", "topology", "routing_mode",
    "adapter_type", "provider", "model", "iteration", "status", "error", "duration_ms",
    "total_hops", "total_prompt_tokens", "total_completion_tokens", "total_tokens",
    "accuracy_score", "goal_achieved", "converged", "budget_exceeded",
]


def load_runs(
    db_path: str | Path, *, sweep_id: str | None = None, include_failed: bool = False
) -> pd.DataFrame:
    """``benchmark_runs`` as a DataFrame (empty, with the usual columns, if absent)."""
    path = Path(db_path)
    if not path.is_file():
        return pd.DataFrame(columns=_RUN_COLUMNS)
    with closing(sqlite3.connect(path)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "benchmark_runs" not in tables:
            return pd.DataFrame(columns=_RUN_COLUMNS)
        sql = f"SELECT {', '.join(_RUN_COLUMNS)} FROM benchmark_runs"
        clauses, params = [], []
        if not include_failed:
            clauses.append("status = 'ok'")
        if sweep_id:
            clauses.append("sweep_id = ?")
            params.append(sweep_id)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        frame = pd.read_sql_query(sql + " ORDER BY rowid", conn, params=params)
    for column in ("goal_achieved", "converged", "budget_exceeded"):
        frame[column] = frame[column].astype("boolean")
    return frame


def confidence_interval(
    values: Sequence[float], level: float = 0.95
) -> tuple[float | None, float | None]:
    data = np.asarray([v for v in values if v is not None and not math.isnan(v)], dtype=float)
    if len(data) < 2:
        return None, None
    mean = float(data.mean())
    sem = float(data.std(ddof=1)) / math.sqrt(len(data))
    if sem == 0:
        return mean, mean
    margin = float(sps.t.ppf((1 + level) / 2, len(data) - 1)) * sem
    return mean - margin, mean + margin


def bootstrap_confidence_interval(
    values: Sequence[float | None],
    *,
    level: float = 0.95,
    n_resamples: int = 2000,
    seed: int = 0,
) -> tuple[float | None, float | None]:
    """Seeded percentile bootstrap CI of the sample mean (non-parametric)."""
    data = np.asarray(
        [v for v in values if v is not None and not math.isnan(float(v))], dtype=float
    )
    if len(data) < 2:
        return None, None
    if np.allclose(data, data[0]):
        val = float(data[0])
        return val, val
    rng = np.random.default_rng(seed)
    draws = rng.choice(data, size=(n_resamples, len(data)), replace=True).mean(axis=1)
    alpha = (1.0 - level) / 2.0
    low, high = np.quantile(draws, [alpha, 1.0 - alpha])
    return float(low), float(high)


def group_stats(
    runs: pd.DataFrame,
    by: Sequence[str] = GROUP_KEYS,
    metrics: Sequence[str] = METRICS,
) -> pd.DataFrame:
    """One row per group: ``n`` plus mean/std/median/ci95_low/ci95_high per metric."""
    columns = [*by, "n", "note"] + [
        f"{m}_{s}" for m in metrics for s in ("mean", "std", "median", "ci95_low", "ci95_high")
    ]
    if runs.empty:
        return pd.DataFrame(columns=columns)
    rows = []
    for key, members in runs.groupby(list(by), sort=True):
        key = key if isinstance(key, tuple) else (key,)
        row: dict[str, Any] = dict(zip(by, key))
        row["n"] = len(members)
        row["note"] = "insufficient_samples" if len(members) < 2 else ""
        for metric in metrics:
            values = members[metric].dropna().astype(float)
            low, high = confidence_interval(values.tolist())
            row |= {
                f"{metric}_mean": float(values.mean()) if len(values) else None,
                f"{metric}_std": float(values.std(ddof=1)) if len(values) > 1 else None,
                f"{metric}_median": float(values.median()) if len(values) else None,
                f"{metric}_ci95_low": low,
                f"{metric}_ci95_high": high,
            }
        rows.append(row)
    return pd.DataFrame(rows, columns=columns)


@dataclass
class TestResult:
    __test__ = False  # not a pytest class

    test: str
    family: str
    domain: str
    metric: str
    groups: list[str]
    n_per_group: list[int]
    statistic: float | None = None
    p_value: float | None = None
    p_adjusted: float | None = None
    effect_size: float | None = None
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def holm_adjust(p_values: Sequence[float | None]) -> list[float | None]:
    """Holm-Bonferroni step-down adjustment; ``None`` entries are skipped."""
    indexed = sorted((p, i) for i, p in enumerate(p_values) if p is not None)
    adjusted: list[float | None] = [None] * len(p_values)
    m = len(indexed)
    running = 0.0
    for rank, (p, i) in enumerate(indexed):
        running = max(running, min(1.0, (m - rank) * p))
        adjusted[i] = running
    return adjusted


def _all_identical(values: Sequence[np.ndarray]) -> bool:
    pooled = np.concatenate(values)
    return bool(len(pooled)) and bool(np.all(pooled == pooled[0]))


def kruskal_by_domain(
    runs: pd.DataFrame,
    metrics: Sequence[str] = METRICS,
    routing_mode: str = "llm",
) -> list[TestResult]:
    """Kruskal-Wallis H across topologies, per domain and metric."""
    results = []
    subset = runs[runs["routing_mode"] == routing_mode] if not runs.empty else runs
    for domain in _ordered(subset, "domain", DOMAIN_ORDER):
        in_domain = subset[subset["domain"] == domain]
        topologies = _ordered(in_domain, "topology", TOPOLOGY_ORDER)
        for metric in metrics:
            samples = [
                in_domain.loc[in_domain["topology"] == t, metric].dropna().to_numpy(float)
                for t in topologies
            ]
            result = TestResult(
                test="kruskal_wallis",
                family="topology",
                domain=domain,
                metric=metric,
                groups=list(topologies),
                n_per_group=[len(s) for s in samples],
            )
            if len(samples) < 2 or any(len(s) < 2 for s in samples):
                result.note = "insufficient_samples"
            elif _all_identical(samples):
                result.note = "no_variance"
            else:
                h, p = sps.kruskal(*samples)
                n = sum(len(s) for s in samples)
                result.statistic, result.p_value = float(h), float(p)
                # epsilon-squared, clamped to its [0, 1] range against float noise
                result.effect_size = min(1.0, max(0.0, float(h) / (n - 1)))
            results.append(result)
    _adjust(results)
    return results


def mannwhitney_routing(
    runs: pd.DataFrame,
    metrics: Sequence[str] = ROUTING_TESTED_METRICS,
    topologies: Sequence[str] = HYBRID_TOPOLOGIES,
) -> list[TestResult]:
    """Mann-Whitney U, llm vs. deterministic, per domain, topology, and metric."""
    results = []
    for domain in _ordered(runs, "domain", DOMAIN_ORDER):
        for topology in topologies:
            cell = runs[(runs["domain"] == domain) & (runs["topology"] == topology)]
            for metric in metrics:
                by_mode = cell.groupby("routing_mode")[metric]
                llm, det = (
                    by_mode.get_group(m).dropna().to_numpy(float)
                    if m in by_mode.groups
                    else np.array([])
                    for m in ("llm", "deterministic")
                )
                result = TestResult(
                    test="mann_whitney_u",
                    family=f"routing:{topology}",
                    domain=domain,
                    metric=metric,
                    groups=["llm", "deterministic"],
                    n_per_group=[len(llm), len(det)],
                )
                if len(llm) < 2 or len(det) < 2:
                    result.note = "insufficient_samples"
                elif _all_identical([llm, det]):
                    result.note = "no_variance"
                else:
                    u, p = sps.mannwhitneyu(llm, det, alternative="two-sided")
                    result.statistic, result.p_value = float(u), float(p)
                    result.effect_size = 2 * float(u) / (len(llm) * len(det)) - 1
                results.append(result)
    _adjust(results)
    return results


def hybrid_savings(runs: pd.DataFrame) -> pd.DataFrame:
    """Deterministic vs. llm routing per (domain, topology) where both modes ran.

    ``*_savings_pct = (llm_mean - deterministic_mean) / llm_mean * 100``.
    """
    columns = [
        "domain", "topology", "n_llm", "n_deterministic",
        "llm_tokens_mean", "deterministic_tokens_mean", "token_savings_pct",
        "llm_latency_mean", "deterministic_latency_mean", "latency_savings_pct",
    ]
    rows = []
    for domain in _ordered(runs, "domain", DOMAIN_ORDER):
        for topology in HYBRID_TOPOLOGIES:
            cell = runs[(runs["domain"] == domain) & (runs["topology"] == topology)]
            llm = cell[cell["routing_mode"] == "llm"]
            det = cell[cell["routing_mode"] == "deterministic"]
            if llm.empty or det.empty:
                continue
            llm_tokens, det_tokens = llm["total_tokens"].mean(), det["total_tokens"].mean()
            llm_latency, det_latency = llm["duration_ms"].mean(), det["duration_ms"].mean()
            rows.append(
                {
                    "domain": domain,
                    "topology": topology,
                    "n_llm": len(llm),
                    "n_deterministic": len(det),
                    "llm_tokens_mean": float(llm_tokens),
                    "deterministic_tokens_mean": float(det_tokens),
                    "token_savings_pct": _savings(llm_tokens, det_tokens),
                    "llm_latency_mean": float(llm_latency),
                    "deterministic_latency_mean": float(det_latency),
                    "latency_savings_pct": _savings(llm_latency, det_latency),
                }
            )
    return pd.DataFrame(rows, columns=columns)


def overall_hybrid_savings(savings: pd.DataFrame) -> float | None:
    """Pooled token savings across every compared (domain, topology) pair."""
    if savings.empty:
        return None
    return _savings(savings["llm_tokens_mean"].mean(), savings["deterministic_tokens_mean"].mean())


def best_topology_per_domain(groups: pd.DataFrame) -> pd.DataFrame:
    """Highest mean accuracy per domain; ties go to the cheaper (fewer tokens) setup."""
    if groups.empty:
        return groups
    ranked = groups.sort_values(
        ["domain", "accuracy_score_mean", "total_tokens_mean"], ascending=[True, False, True]
    )
    return ranked.groupby("domain", sort=False).head(1).reset_index(drop=True)


def domain_balanced(groups: pd.DataFrame) -> pd.DataFrame:
    """Per (topology, routing_mode): the average of per-domain means.

    Each domain weighs equally however many runs it has, so an unbalanced
    database (e.g. extra live runs in one domain) cannot skew rankings.
    """
    columns = ["topology", "routing_mode", "domains", "n"] + [f"{m}_mean" for m in METRICS]
    if groups.empty:
        return pd.DataFrame(columns=columns)
    rows = []
    by_combo = groups.groupby(["topology", "routing_mode"], sort=True)
    for (topology, routing_mode), members in by_combo:
        row: dict[str, Any] = {
            "topology": topology,
            "routing_mode": routing_mode,
            "domains": len(members),
            "n": int(members["n"].sum()),
        }
        row |= {f"{m}_mean": float(members[f"{m}_mean"].mean()) for m in METRICS}
        rows.append(row)
    return pd.DataFrame(rows, columns=columns)


def cheapest_topology(groups: pd.DataFrame) -> dict[str, Any] | None:
    """Lowest domain-balanced mean total tokens, per (topology, routing_mode)."""
    balanced = domain_balanced(groups)
    if balanced.empty:
        return None
    best = balanced.sort_values(
        ["total_tokens_mean", "accuracy_score_mean"], ascending=[True, False]
    ).iloc[0]
    return {
        "topology": best["topology"],
        "routing_mode": best["routing_mode"],
        "mean_tokens": float(best["total_tokens_mean"]),
        "mean_accuracy": float(best["accuracy_score_mean"]),
        "domains": int(best["domains"]),
        "n": int(best["n"]),
    }


@dataclass
class AnalysisResult:
    runs: pd.DataFrame
    groups: pd.DataFrame
    kruskal: list[TestResult]
    mannwhitney: list[TestResult]
    savings: pd.DataFrame
    best_per_domain: pd.DataFrame
    cheapest: dict[str, Any] | None
    overall_savings_pct: float | None
    failed_runs: int = 0
    providers: list[str] = field(default_factory=list)
    models: list[str] = field(default_factory=list)

    @property
    def n_runs(self) -> int:
        return len(self.runs)


def analyze(runs: pd.DataFrame, *, failed_runs: int = 0) -> AnalysisResult:
    groups = group_stats(runs)
    savings = hybrid_savings(runs)
    return AnalysisResult(
        runs=runs,
        groups=groups,
        kruskal=kruskal_by_domain(runs),
        mannwhitney=mannwhitney_routing(runs),
        savings=savings,
        best_per_domain=best_topology_per_domain(groups),
        cheapest=cheapest_topology(groups),
        overall_savings_pct=overall_hybrid_savings(savings),
        failed_runs=failed_runs,
        providers=sorted(runs["provider"].dropna().unique().tolist()) if not runs.empty else [],
        models=sorted(runs["model"].dropna().unique().tolist()) if not runs.empty else [],
    )


def analyze_db(db_path: str | Path, *, sweep_id: str | None = None) -> AnalysisResult:
    everything = load_runs(db_path, sweep_id=sweep_id, include_failed=True)
    ok = everything[everything["status"] == "ok"].reset_index(drop=True)
    return analyze(ok, failed_runs=len(everything) - len(ok))


# -- helpers ------------------------------------------------------------------- #


def _ordered(frame: pd.DataFrame, column: str, preferred: Sequence[str]) -> list[str]:
    if frame.empty:
        return []
    present = set(frame[column].dropna().unique())
    return [v for v in preferred if v in present] + sorted(present - set(preferred))


def _adjust(results: list[TestResult]) -> None:
    families: dict[tuple[str, str], list[TestResult]] = {}
    for result in results:
        families.setdefault((result.family, result.metric), []).append(result)
    for members in families.values():
        for result, adjusted in zip(members, holm_adjust([r.p_value for r in members])):
            result.p_adjusted = adjusted


def _savings(llm: float, deterministic: float) -> float | None:
    if not llm or math.isnan(llm) or math.isnan(deterministic):
        return None
    return round(float((llm - deterministic) / llm * 100), 2)
