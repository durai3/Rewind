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

from agent_bench.config import PromptMode, RoutingMode, Topology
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
from agent_bench.teams import Team, TeamLibrary

Basis = Literal["team+scenario", "team", "domain", "knn", "ucb", "none"]
AdvisorMode = Literal["scope", "knn", "ucb"]
BOOTSTRAP_RESAMPLES = 200
HALF_CREDIT_RUNS = 4
DEFAULT_KNN_K = 12
DEFAULT_RBF_SIGMA = 0.65
DEFAULT_UCB_EXPLORATION = 0.20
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
    prompt_mode: str = "isolated_scoped"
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
                prompt_mode=(
                    metrics.get("prompt_mode")
                    if isinstance(metrics.get("prompt_mode"), str)
                    else "isolated_scoped"
                ),
                policy_blocks=blocks if isinstance(blocks, int) else None,
            )
        )
    return history


def _mean(values: Sequence[float | None], digits: int = 4) -> float | None:
    present = [v for v in values if v is not None]
    return round(statistics.fmean(present), digits) if present else None


class TaskFeatures(BaseModel):
    """Normalized [0, 1] feature vector characterizing a team + task for k-NN / UCB."""

    domain_security: float = 0.0
    domain_finance: float = 0.0
    domain_software: float = 0.0
    agent_count_norm: float = 0.6
    tool_density: float = 0.4
    has_hard_governance: float = 0.5
    model_tier: float = 0.25
    prompt_isolated: float = 1.0
    task_complexity: float = 0.5

    def vector(self) -> np.ndarray:
        return np.array(
            [
                self.domain_security,
                self.domain_finance,
                self.domain_software,
                self.agent_count_norm,
                self.tool_density,
                self.has_hard_governance,
                self.model_tier,
                self.prompt_isolated,
                self.task_complexity,
            ],
            dtype=float,
        )


def _model_tier_score(provider: str | None, model: str | None) -> float:
    p = (provider or "").lower()
    m = (model or "").lower()
    if p == "mock" or m == "mock":
        return 0.0
    if any(k in m for k in ("-pro", "gpt-4o", "sonnet", "120b", "70b")):
        if "-mini" not in m and "-lite" not in m:
            return 1.0
    if any(k in m for k in ("flash", "-mini", "haiku", "32b", "27b", "14b")):
        return 0.6 if "-lite" not in m else 0.4
    return 0.25


def _scenario_complexity(domain: str | None, scenario: str | None) -> float:
    s = (scenario or "").lower()
    if not s:
        return 0.5
    if any(k in s for k in ("masked", "covid", "svb", "yen", "ledger", "rate", "xss", "notes")):
        return 0.85
    if any(k in s for k in ("expenses", "inventory", "booking")):
        return 0.65
    return 0.4


def extract_features(
    *,
    domain: str | None,
    team: Team | None = None,
    scenario: str | None = None,
    provider: str | None = None,
    model: str | None = None,
    prompt_mode: str = "isolated_scoped",
) -> TaskFeatures:
    d = (domain or (team.domain if team else "") or "").lower()
    if team is not None:
        n_agents = min(1.0, len(team.agents) / 10.0)
        mean_tools = sum(len(c.tools) for c in team.agents) / max(len(team.agents), 1)
        tool_dens = min(1.0, mean_tools / 5.0)
        has_gov = (
            1.0
            if any(
                c.principal.scope
                or c.principal.max_tool_calls is not None
                or "risk" in c.codename.lower()
                or "compliance" in c.codename.lower()
                or "warden" in c.codename.lower()
                for c in team.agents
            )
            else 0.0
        )
    else:
        n_agents = 0.6
        tool_dens = 0.4
        has_gov = 1.0 if d in ("security", "finance") else 0.5
    return TaskFeatures(
        domain_security=1.0 if d == "security" else 0.0,
        domain_finance=1.0 if d == "finance" else 0.0,
        domain_software=1.0 if d == "software" else 0.0,
        agent_count_norm=round(n_agents, 4),
        tool_density=round(tool_dens, 4),
        has_hard_governance=has_gov,
        model_tier=_model_tier_score(provider, model),
        prompt_isolated=0.0 if prompt_mode == "shared_monolithic" else 1.0,
        task_complexity=_scenario_complexity(d, scenario),
    )


def _weighted_mean(
    pairs: Sequence[tuple[float | None, float]], digits: int = 4
) -> float | None:
    valid = [(val, w) for val, w in pairs if val is not None and w > 0]
    if not valid:
        return None
    w_sum = sum(w for _, w in valid)
    if w_sum <= 0:
        return None
    return round(sum(val * w for val, w in valid) / w_sum, digits)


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
    ucb_score: float | None = None
    effective_n: float | None = None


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
    features: TaskFeatures | None = None


def _means(rows_by_topology: dict[str, list[HistoryRow]]) -> dict[str, dict[Criterion, Any]]:
    return {
        t: {c: _mean([r.raw(c) for r in rows]) for c in CRITERIA}
        for t, rows in rows_by_topology.items()
    }


def _argmax(scores: dict[str, float], order: Sequence[str]) -> str:
    return min(scores, key=lambda t: (-scores[t], order.index(t)))


def _advise_learned(
    history: Sequence[HistoryRow],
    *,
    mode: Literal["knn", "ucb"],
    team_id: str,
    domain: str | None,
    team: Team | None = None,
    teams_lookup: dict[str, Team] | None = None,
    scenario: str | None = None,
    objective: Objective,
    candidates: Sequence[Topology] = ALL_TOPOLOGIES,
    routing_mode: RoutingMode = "llm",
    provider: str | None = None,
    model: str | None = None,
    prompt_mode: PromptMode = "isolated_scoped",
    k: int = DEFAULT_KNN_K,
    sigma: float = DEFAULT_RBF_SIGMA,
    ucb_c: float = DEFAULT_UCB_EXPLORATION,
) -> Advice:
    """Feature-based k-NN kernel regressor and Contextual UCB bandit (RQ5)."""
    weights = objective.resolved_weights
    query_is_mock = (provider or "").lower() == "mock" or (model or "").lower() == "mock"
    usable = [
        r
        for r in history
        if r.topology in candidates
        and r.routing_mode == routing_mode
        and (
            ((r.provider == "mock" or r.model == "mock") == query_is_mock)
            if provider is not None or model is not None
            else r.provider != "mock"
        )
    ]
    if not usable and provider is None and model is None:
        usable = [r for r in history if r.topology in candidates and r.routing_mode == routing_mode]

    query_feat = extract_features(
        domain=domain,
        team=team,
        scenario=scenario,
        provider=provider,
        model=model,
        prompt_mode=prompt_mode,
    )
    advice = Advice(
        team_id=team_id,
        domain=domain,
        scenario=scenario,
        objective=objective.preset,
        weights=weights,
        basis=mode if usable else "none",
        total_runs=len(usable),
        features=query_feat,
    )
    if not usable:
        advice.note = NOT_ENOUGH_HISTORY
        return advice

    q_vec = query_feat.vector()
    order = list(candidates)
    scored_by_topo: dict[str, list[tuple[HistoryRow, float]]] = defaultdict(list)
    for row in usable:
        row_team = (teams_lookup or {}).get(row.team_id or "") if row.team_id else None
        r_vec = extract_features(
            domain=row.domain,
            team=row_team,
            scenario=row.scenario,
            provider=row.provider,
            model=row.model,
            prompt_mode=row.prompt_mode,
        ).vector()
        dist_sq = float(np.sum((q_vec - r_vec) ** 2))
        weight = float(np.exp(-dist_sq / max(2.0 * sigma * sigma, 1e-6)))
        scored_by_topo[row.topology].append((row, weight))

    neighbors_by_topo: dict[str, list[tuple[HistoryRow, float]]] = {}
    for t in order:
        if t in scored_by_topo:
            top_k = sorted(scored_by_topo[t], key=lambda item: -item[1])[: max(1, k)]
            neighbors_by_topo[t] = top_k

    dropped = [
        c
        for c in CRITERIA
        if weights[c] > 0
        and all(r.raw(c) is None for items in neighbors_by_topo.values() for r, _ in items if r.ok)
    ]
    active = {c: (0.0 if c in dropped else w) for c, w in weights.items()}

    w_means = {
        t: {c: _weighted_mean([(r.raw(c), w) for r, w in items]) for c in CRITERIA}
        for t, items in neighbors_by_topo.items()
    }
    scores, _ = utilities(w_means, active)

    eff_counts = {t: sum(w for _, w in items) for t, items in neighbors_by_topo.items()}
    total_eff = sum(eff_counts.values())

    ranking: list[TopologyHistory] = []
    for t in order:
        if t in neighbors_by_topo:
            items = neighbors_by_topo[t]
            raw_rows = [r for r, _ in items]
            row_hist = TopologyHistory(
                topology=t,
                runs=len(raw_rows),
                ok_runs=sum(r.ok for r in raw_rows),
                accuracy_mean=_weighted_mean([(r.raw("accuracy"), w) for r, w in items]),
                tokens_mean=_weighted_mean([(r.raw("cost"), w) for r, w in items], 1),
                duration_ms_mean=_weighted_mean([(r.raw("speed"), w) for r, w in items], 1),
                policy_blocks_mean=_weighted_mean([(r.raw("safety"), w) for r, w in items], 2),
                success_rate=round(
                    sum((1.0 if r.goal_achieved else 0.0) * w for r, w in items)
                    / max(eff_counts[t], 1e-9),
                    4,
                ),
                utility=round(scores[t], 4),
                effective_n=round(eff_counts[t], 3),
            )
            if mode == "ucb":
                bonus = ucb_c * float(np.sqrt(np.log(1.0 + total_eff) / (1.0 + eff_counts[t])))
                row_hist.ucb_score = round(scores[t] + bonus, 4)
            ranking.append(row_hist)
        elif mode == "ucb":
            # Untried candidate topology receives pure optimistic UCB exploration bonus.
            bonus = ucb_c * float(np.sqrt(np.log(1.0 + max(total_eff, 1.0))))
            ranking.append(
                TopologyHistory(
                    topology=t,
                    runs=0,
                    ok_runs=0,
                    utility=0.5,
                    ucb_score=round(0.5 + bonus, 4),
                    effective_n=0.0,
                )
            )

    if mode == "ucb":
        ranking.sort(key=lambda r: (-(r.ucb_score or 0.0), order.index(r.topology)))
    else:
        ranking.sort(key=lambda r: (-(r.utility or 0.0), order.index(r.topology)))

    pick = ranking[0].topology
    rng = np.random.default_rng(0)
    wins = 0
    for _ in range(BOOTSTRAP_RESAMPLES):
        resampled_means = {}
        for t, items in neighbors_by_topo.items():
            probs = np.array([w for _, w in items], dtype=float)
            probs = probs / probs.sum() if probs.sum() > 0 else np.ones(len(items)) / len(items)
            idxs = rng.choice(len(items), size=len(items), replace=True, p=probs)
            sampled = [items[i] for i in idxs]
            resampled_means[t] = {
                c: _weighted_mean([(r.raw(c), w) for r, w in sampled]) for c in CRITERIA
            }
        boot, _ = utilities(resampled_means, active)
        if mode == "ucb":
            boot = {
                t: boot.get(t, 0.5)
                + ucb_c * float(np.sqrt(np.log(1.0 + total_eff) / (1.0 + eff_counts.get(t, 0.0))))
                for t in [r.topology for r in ranking]
            }
        wins += _argmax(boot, order) == pick

    agreement = wins / BOOTSTRAP_RESAMPLES
    eff_top2 = min(eff_counts.get(r.topology, 0.0) for r in ranking[:2])
    sample_factor = eff_top2 / (eff_top2 + HALF_CREDIT_RUNS)
    coverage = len(neighbors_by_topo) / len(candidates)
    advice.ranking = ranking
    advice.pick = pick  # type: ignore[assignment]
    advice.agreement = round(agreement, 4)
    advice.sample_factor = round(sample_factor, 4)
    advice.coverage = round(coverage, 4)
    advice.confidence = round(agreement * sample_factor * coverage, 2)
    advice.dropped_criteria = dropped
    return advice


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
    mode: AdvisorMode = "scope",
    team: Team | None = None,
    teams_lookup: dict[str, Team] | None = None,
    prompt_mode: PromptMode = "isolated_scoped",
) -> Advice:
    objective = objective or Objective()
    if mode in ("knn", "ucb"):
        return _advise_learned(
            history,
            mode=mode,
            team_id=team_id,
            domain=domain,
            team=team,
            teams_lookup=teams_lookup,
            scenario=scenario,
            objective=objective,
            candidates=candidates,
            routing_mode=routing_mode,
            provider=provider,
            model=model,
            prompt_mode=prompt_mode,
        )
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
        team = self.teams.get(team_id)  # KeyError for an unknown team
        lookup = {t.team_id: t for t in self.teams}
        return advise(
            load_history(self.db_path),
            team_id=team_id,
            domain=team.domain,
            team=team,
            teams_lookup=lookup,
            **kwargs,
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


def evaluate_advisor_methods(
    history: Sequence[HistoryRow],
    teams: TeamLibrary,
    *,
    objective: Objective | None = None,
) -> dict[str, dict[str, float | int | None]]:
    """RQ5 leave-one-context-out evaluation: mean regret & oracle hit-rate per mode.

    Groups historical runs into ``(team_id or domain, scenario, routing_mode, provider, model)``
    blocks that tested >= 2 topologies. For each block, holds out that exact
    ``(team_id, scenario)`` context so ``knn`` and ``ucb`` must generalise from
    other tasks/teams, and compares their predicted topology's realised utility
    against the block's empirical oracle winner.
    """
    objective = objective or Objective()
    weights = objective.resolved_weights
    lookup = {t.team_id: t for t in teams}
    blocks: dict[tuple[str, str | None, str, str, str | None], list[HistoryRow]] = defaultdict(list)
    for row in history:
        if not row.ok or row.topology not in ALL_TOPOLOGIES:
            continue
        key = (
            row.team_id or f"domain:{row.domain}",
            row.scenario,
            row.routing_mode,
            row.provider,
            row.model,
        )
        blocks[key].append(row)

    regrets: dict[str, list[float]] = {"scope": [], "knn": [], "ucb": []}
    hits: dict[str, int] = {"scope": 0, "knn": 0, "ucb": 0}
    evaluated = 0

    for (team_or_dom, scenario, routing, provider, model), block_rows in blocks.items():
        by_topo: dict[str, list[HistoryRow]] = defaultdict(list)
        for r in block_rows:
            by_topo[r.topology].append(r)
        if len(by_topo) < 2:
            continue
        cands: list[Topology] = [t for t in ALL_TOPOLOGIES if t in by_topo]
        dropped = [
            c
            for c in CRITERIA
            if weights[c] > 0
            and all(r.raw(c) is None for rs in by_topo.values() for r in rs)
        ]
        active = {c: (0.0 if c in dropped else w) for c, w in weights.items()}
        oracle_scores, _ = utilities(_means(by_topo), active)
        oracle_winner = _argmax(oracle_scores, cands)
        oracle_best = oracle_scores[oracle_winner]

        block_ids = {r.run_id for r in block_rows}
        train = [r for r in history if r.run_id not in block_ids]
        team_obj = lookup.get(team_or_dom)
        domain = team_obj.domain if team_obj else block_rows[0].domain

        evaluated += 1
        for mode in ("scope", "knn", "ucb"):
            pred = advise(
                train,
                team_id=team_or_dom,
                domain=domain,
                team=team_obj,
                teams_lookup=lookup,
                scenario=scenario,
                objective=objective,
                candidates=cands,
                routing_mode=routing,  # type: ignore[arg-type]
                provider=provider,
                model=model,
                mode=mode,  # type: ignore[arg-type]
            )
            picked = pred.pick if pred.pick in oracle_scores else cands[0]
            regrets[mode].append(max(0.0, oracle_best - oracle_scores[picked]))
            hits[mode] += int(picked == oracle_winner)

    return {
        mode: {
            "blocks": evaluated,
            "mean_regret": round(statistics.fmean(regrets[mode]), 4) if regrets[mode] else None,
            "oracle_hit_rate": round(hits[mode] / evaluated, 4) if evaluated else None,
        }
        for mode in ("scope", "knn", "ucb")
    }
