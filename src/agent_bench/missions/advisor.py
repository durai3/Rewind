"""The Auto button, level 2: recommend a topology from history, without running anything.

The Advisor reads ``benchmark_runs`` (missions record their team in
``domain_metrics_json``; benchmark sweeps do not) and applies the
tournament's own utility (§6.4) to per-topology history means. It looks for
evidence in the narrowest scope that has any, and says which one it used:

1. ``team+scenario``: the same team on the same scenario (e.g. AppBench app);
2. ``team``: the same team, any scenario;
3. ``domain``: anything in the same domain, including benchmark sweeps;
4. ``none``: no history, so no pick ("not enough history").

Each scope is also filtered by routing mode and, when given, provider and
model: a mock run says nothing about qwen3:8b.

Confidence (0-1) grows with evidence and agreement::

    confidence = agreement x n / (n + 4) x coverage

* ``agreement``: the share of 200 bootstrap resamples (each topology's runs
  resampled with replacement, seed 0, so it is deterministic) in which the
  pick still has the best utility;
* ``n``: the run count of the weaker of the top two (the pick's own count
  when only one topology has history); 4 runs each gives half credit;
* ``coverage``: the share of candidate topologies that have any history,
  since an untried topology could be the real winner.

Regret (§6.3) is the utility gap, inside a finished tournament, between the
tournament's winner and what the Advisor picked from history beforehand.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
from collections import defaultdict
from collections.abc import Sequence
from contextlib import closing
from pathlib import Path
from typing import Any, Literal

import numpy as np
from pydantic import BaseModel, Field

from agent_bench.config import RoutingMode, Topology
from agent_bench.missions.auto import (
    ALL_TOPOLOGIES,
    CRITERIA,
    Analysis,
    Criterion,
    Objective,
    TournamentSpec,
    utilities,
)
from agent_bench.missions.runner import DEFAULT_MODELS
from agent_bench.teams import TeamLibrary

Basis = Literal["team+scenario", "team", "domain", "none"]
BOOTSTRAP_RESAMPLES = 200
HALF_CREDIT_RUNS = 4
NOT_ENOUGH_HISTORY = "not enough history"


class HistoryRow(BaseModel):
    """The columns of one ``benchmark_runs`` row the Advisor and Insights use."""

    run_id: str
    timestamp_utc: str
    sweep_id: str
    domain: str
    topology: str
    routing_mode: str
    provider: str
    model: str | None = None
    status: str
    team_id: str | None = None
    scenario: str | None = None
    accuracy: float | None = None
    tokens: int | None = None
    duration_ms: float | None = None
    policy_blocks: int | None = None
    goal_achieved: bool | None = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    @property
    def is_mission(self) -> bool:
        return self.sweep_id.startswith("mission-")

    def raw(self, criterion: Criterion) -> float | None:
        """The tournament's convention: a failed run scored zero and its cost is not comparable."""
        if criterion == "accuracy":
            return (self.accuracy or 0.0) if self.ok else 0.0
        if not self.ok:
            return None
        value = {"cost": self.tokens, "speed": self.duration_ms, "safety": self.policy_blocks}[
            criterion
        ]
        return None if value is None else float(value)


def load_history(db_path: str | Path | None) -> list[HistoryRow]:
    """Every recorded run, oldest first; empty when there is no database yet."""
    if db_path is None or not Path(db_path).is_file():
        return []
    sql = """
        SELECT run_id, timestamp_utc, sweep_id, domain, topology, routing_mode, provider, model,
               status, accuracy_score, total_tokens, duration_ms, goal_achieved,
               domain_metrics_json
        FROM benchmark_runs ORDER BY timestamp_utc
    """
    try:
        with closing(sqlite3.connect(db_path)) as conn:
            rows = conn.execute(sql).fetchall()
    except sqlite3.OperationalError:  # the table does not exist yet
        return []
    history = []
    for row in rows:
        try:
            metrics = json.loads(row[13] or "{}")
        except json.JSONDecodeError:
            metrics = {}
        metrics = metrics if isinstance(metrics, dict) else {}
        blocks = metrics.get("policy_blocks")
        scenario = metrics.get("scenario", metrics.get("app"))
        history.append(
            HistoryRow(
                run_id=row[0],
                timestamp_utc=row[1],
                sweep_id=row[2],
                domain=row[3],
                topology=row[4],
                routing_mode=row[5],
                provider=row[6],
                model=row[7],
                status=row[8],
                accuracy=row[9],
                tokens=row[10],
                duration_ms=row[11],
                goal_achieved=None if row[12] is None else bool(row[12]),
                team_id=metrics.get("team_id") if isinstance(metrics.get("team_id"), str) else None,
                scenario=scenario if isinstance(scenario, str) else None,
                policy_blocks=blocks if isinstance(blocks, int) else None,
            )
        )
    return history


def _mean(values: Sequence[float | None], digits: int = 4) -> float | None:
    present = [v for v in values if v is not None]
    return round(statistics.fmean(present), digits) if present else None


class TopologyHistory(BaseModel):
    topology: str
    runs: int
    ok_runs: int
    accuracy_mean: float | None = None
    tokens_mean: float | None = None
    duration_ms_mean: float | None = None
    policy_blocks_mean: float | None = None
    success_rate: float | None = None
    utility: float | None = None


def topology_history(topology: str, rows: Sequence[HistoryRow]) -> TopologyHistory:
    return TopologyHistory(
        topology=topology,
        runs=len(rows),
        ok_runs=sum(r.ok for r in rows),
        accuracy_mean=_mean([r.raw("accuracy") for r in rows]),
        tokens_mean=_mean([r.raw("cost") for r in rows], 1),
        duration_ms_mean=_mean([r.raw("speed") for r in rows], 1),
        policy_blocks_mean=_mean([r.raw("safety") for r in rows], 2),
        success_rate=round(sum(bool(r.goal_achieved) for r in rows) / len(rows), 4)
        if rows
        else None,
    )


class Advice(BaseModel):
    team_id: str
    domain: str | None
    scenario: str | None
    objective: str
    weights: dict[Criterion, float]
    basis: Basis
    total_runs: int
    ranking: list[TopologyHistory] = Field(default_factory=list)
    pick: Topology | None = None
    confidence: float = 0.0
    agreement: float | None = None
    sample_factor: float | None = None
    coverage: float | None = None
    dropped_criteria: list[Criterion] = Field(default_factory=list)
    note: str | None = None


def _means(rows_by_topology: dict[str, list[HistoryRow]]) -> dict[str, dict[Criterion, Any]]:
    return {
        t: {c: _mean([r.raw(c) for r in rows]) for c in CRITERIA}
        for t, rows in rows_by_topology.items()
    }


def _argmax(scores: dict[str, float], order: Sequence[str]) -> str:
    return min(scores, key=lambda t: (-scores[t], order.index(t)))


def advise(
    history: Sequence[HistoryRow],
    *,
    team_id: str,
    domain: str | None,
    scenario: str | None = None,
    objective: Objective | None = None,
    candidates: Sequence[Topology] = ALL_TOPOLOGIES,
    routing_mode: RoutingMode = "llm",
    provider: str | None = None,
    model: str | None = None,
) -> Advice:
    objective = objective or Objective()
    weights = objective.resolved_weights
    usable = [
        r
        for r in history
        if r.topology in candidates
        and r.routing_mode == routing_mode
        and (provider is None or r.provider == provider)
        and (model is None or r.model == model)
    ]
    scopes: list[tuple[Basis, list[HistoryRow]]] = [
        (
            "team+scenario",
            [r for r in usable if r.team_id == team_id and r.scenario == scenario]
            if scenario
            else [],
        ),
        ("team", [r for r in usable if r.team_id == team_id]),
        ("domain", [r for r in usable if domain is not None and r.domain == domain]),
    ]
    basis, rows = next(((b, rs) for b, rs in scopes if rs), ("none", []))
    advice = Advice(
        team_id=team_id,
        domain=domain,
        scenario=scenario,
        objective=objective.preset,
        weights=weights,
        basis=basis,
        total_runs=len(rows),
    )
    if not rows:
        advice.note = NOT_ENOUGH_HISTORY
        return advice
    if objective.cost_basis == "usd":
        advice.note = "history records tokens, not USD, so cost is measured in tokens"

    order = list(candidates)
    by_topology: dict[str, list[HistoryRow]] = defaultdict(list)
    for r in rows:
        by_topology[r.topology].append(r)
    by_topology = {t: by_topology[t] for t in order if t in by_topology}
    # A criterion no run in scope ever recorded (benchmark sweeps have no policy-block
    # count) is unknown, not bad: leave it out rather than score everyone the same.
    dropped = [
        c
        for c in CRITERIA
        if weights[c] > 0
        and all(r.raw(c) is None for rs in by_topology.values() for r in rs if r.ok)
    ]
    active = {c: (0.0 if c in dropped else w) for c, w in weights.items()}
    scores, _ = utilities(_means(by_topology), active)
    ranking = []
    for t, t_rows in by_topology.items():
        row = topology_history(t, t_rows)
        row.utility = round(scores[t], 4)
        ranking.append(row)
    ranking.sort(key=lambda r: (-(r.utility or 0.0), order.index(r.topology)))
    pick = ranking[0].topology

    rng = np.random.default_rng(0)
    wins = 0
    for _ in range(BOOTSTRAP_RESAMPLES):
        resampled = {
            t: [t_rows[i] for i in rng.integers(0, len(t_rows), len(t_rows))]
            for t, t_rows in by_topology.items()
        }
        boot, _ = utilities(_means(resampled), active)
        wins += _argmax(boot, order) == pick
    agreement = wins / BOOTSTRAP_RESAMPLES
    n = min(r.runs for r in ranking[:2])
    sample_factor = n / (n + HALF_CREDIT_RUNS)
    coverage = len(by_topology) / len(candidates)
    advice.ranking = ranking
    advice.pick = pick  # type: ignore[assignment]
    advice.agreement = round(agreement, 4)
    advice.sample_factor = round(sample_factor, 4)
    advice.coverage = round(coverage, 4)
    advice.confidence = round(agreement * sample_factor * coverage, 2)
    advice.dropped_criteria = dropped
    return advice


class Advisor:
    """Advice for a team from the dashboard's database; also called by Tournaments at submit."""

    def __init__(self, db_path: str | Path | None, teams: TeamLibrary) -> None:
        self.db_path = db_path
        self.teams = teams

    def domain_of(self, team_id: str) -> str:
        return self.teams.get(team_id).domain  # KeyError for an unknown team

    def advise(self, team_id: str, **kwargs: Any) -> Advice:
        return advise(
            load_history(self.db_path), team_id=team_id, domain=self.domain_of(team_id), **kwargs
        )

    def __call__(self, spec: TournamentSpec) -> dict[str, Any]:
        """The pick from history before ``spec`` runs, under the same conditions."""
        return self.advise(
            spec.team_id,
            scenario=spec.scenario,
            objective=spec.objective,
            candidates=spec.topologies,
            routing_mode=spec.routing_mode,
            provider=spec.provider,
            model=spec.model or DEFAULT_MODELS.get(spec.provider),
        ).model_dump(mode="json")


def regret(advice: Advice | dict[str, Any], analysis: Analysis) -> dict[str, Any]:
    """How much utility the Advisor's pick (made before the tournament) left on the table."""
    advice = advice if isinstance(advice, Advice) else Advice.model_validate(advice)
    by_topology = {r.topology: r.utility for r in analysis.results}
    winner = analysis.results[0].topology if analysis.results else None
    report: dict[str, Any] = {
        "advisor_pick": advice.pick,
        "advisor_confidence": advice.confidence,
        "advisor_basis": advice.basis,
        "tournament_winner": winner,
        "winner_utility": by_topology.get(winner) if winner else None,
        "advisor_utility": None,
        "regret": None,
        "note": None,
    }
    if advice.pick is None:
        report["note"] = f"the Advisor had {NOT_ENOUGH_HISTORY}"
    elif advice.pick not in by_topology or winner is None:
        report["note"] = "the Advisor's pick was not among the tournament's candidates"
    else:
        report["advisor_utility"] = by_topology[advice.pick]
        report["regret"] = round(by_topology[winner] - by_topology[advice.pick], 4)
    return report


def insights(
    history: Sequence[HistoryRow],
    teams: TeamLibrary,
    *,
    latest_tournaments: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """History per team x topology, the latest tournament per team and the Advisor's pick."""
    latest_tournaments = latest_tournaments or {}
    by_team: dict[str, list[HistoryRow]] = defaultdict(list)
    sweeps: dict[str, list[HistoryRow]] = defaultdict(list)
    for r in history:
        if r.team_id:
            by_team[r.team_id].append(r)
        else:
            sweeps[r.domain].append(r)

    def table(rows: Sequence[HistoryRow]) -> list[dict[str, Any]]:
        groups: dict[str, list[HistoryRow]] = defaultdict(list)
        for r in rows:
            groups[r.topology].append(r)
        ordered = [t for t in ALL_TOPOLOGIES if t in groups] + sorted(
            t for t in groups if t not in ALL_TOPOLOGIES
        )
        return [topology_history(t, groups[t]).model_dump(exclude={"utility"}) for t in ordered]

    known = [t.team_id for t in teams]
    team_ids = known + sorted(t for t in by_team if t not in known)
    result = []
    for team_id in team_ids:
        rows = by_team.get(team_id, [])
        try:
            team = teams.get(team_id)
            domain, name = team.domain, team.name
        except KeyError:
            domain, name = (rows[0].domain if rows else None), team_id
        pick = advise(history, team_id=team_id, domain=domain)
        result.append(
            {
                "team_id": team_id,
                "name": name,
                "domain": domain,
                "runs": len(rows),
                "models": sorted({f"{r.provider}/{r.model}" for r in rows}),
                "topologies": table(rows),
                "latest_tournament": latest_tournaments.get(team_id),
                "advisor": pick.model_dump(
                    include={"pick", "confidence", "basis", "total_runs", "note"}
                ),
            }
        )
    return {
        "teams": result,
        "benchmark_sweeps": [
            {"domain": d, "runs": len(rows), "topologies": table(rows)}
            for d, rows in sorted(sweeps.items())
        ],
        "total_runs": len(history),
    }
