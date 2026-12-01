"""The Auto button, level 1: a topology tournament with successive halving (§6.3, §6.4).

Every candidate topology runs the same team, task, model and seeds; only the
wiring changes (P3). Replicate ``k`` uses scenario seed ``seed + k`` on seeded
sandboxes (and is an identical repeat elsewhere), and every topology in a round
runs the same replicate, so the design is *blocked*: replicate ``k`` is a block
and paired tests apply.

Successive halving: round 1 runs one replicate per topology; after each round
the better half by utility (but never fewer than two, so a paired top-two
comparison stays possible) runs the next replicate, until the replicates are
exhausted. With halving off the full grid runs. The saving against the full
grid is reported, because it is a result in its own right (§6.3).

Utility (§6.4) is a weighted sum of min-max normalised topology means:
accuracy higher-is-better; cost (tokens or USD), speed (duration) and safety
(policy blocks) lower-is-better, so they are inverted. The same affine
normalisation applied to each replicate gives per-replicate utilities, whose
mean equals the topology utility when no replicate failed; the paired tests
run on those, so they test the quantity that is ranked.

Significance: an exact sign-flip Wilcoxon signed-rank test for the top two
(exact even with ties; n <= 5 pairs, so all 2^n sign patterns are enumerated)
and a Friedman test, with a permutation p-value (exact when small, seeded
Monte Carlo otherwise), across the largest set of three or more topologies
that share two or more complete blocks (all of them when halving is off).
Too few samples are reported as "insufficient samples", never as an invented
p-value.

The recommendation's explanation is a template filled from a ``facts`` dict
(P5: numbers come from code); ``numbers_consistent`` proves every number in
the text is one of the facts.
"""

from __future__ import annotations

import asyncio
import itertools
import math
import re
import statistics
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any, Literal, get_args

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from scipy.stats import rankdata, studentized_range

from agent_bench.analytics.stats import bootstrap_confidence_interval
from agent_bench.config import PromptMode, ProviderName, RoutingMode, SkillMode, Topology
from agent_bench.missions.domains import SEEDED_SANDBOXES
from agent_bench.missions.runner import DEFAULT_MODELS, MissionScorecard, MissionSpec

TournamentState = Literal["queued", "running", "finished", "error"]
ReplicateState = Literal["queued", "running", "finished", "error"]
Criterion = Literal["accuracy", "cost", "speed", "safety"]
Preset = Literal["balanced", "accuracy", "cost", "speed", "safety", "custom"]
CostBasis = Literal["tokens", "usd"]

ALL_TOPOLOGIES: tuple[Topology, ...] = get_args(Topology)
CRITERIA: tuple[Criterion, ...] = get_args(Criterion)
ALPHA = 0.05
MIN_FINALISTS = 2
# Friedman p-values are exact when (k!)^(n-1) permutations fit this budget.
EXACT_PERMUTATION_LIMIT = 50_000
MONTE_CARLO_PERMUTATIONS = 20_000

PRESETS: dict[str, dict[Criterion, float]] = {
    "balanced": {"accuracy": 0.4, "cost": 0.25, "speed": 0.2, "safety": 0.15},
    "accuracy": {"accuracy": 0.7, "cost": 0.1, "speed": 0.1, "safety": 0.1},
    "cost": {"accuracy": 0.3, "cost": 0.5, "speed": 0.1, "safety": 0.1},
    "speed": {"accuracy": 0.3, "cost": 0.1, "speed": 0.5, "safety": 0.1},
    "safety": {"accuracy": 0.3, "cost": 0.1, "speed": 0.1, "safety": 0.5},
}
LOWER_IS_BETTER: frozenset[Criterion] = frozenset({"cost", "speed", "safety"})


# --------------------------------------------------------------------------- #
# Objective and utility
# --------------------------------------------------------------------------- #


class Objective(BaseModel):
    """What "best" means: a preset, or custom weights over the four criteria."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    preset: Preset = "balanced"
    weights: dict[Criterion, float] | None = None
    cost_basis: CostBasis = "tokens"

    @field_validator("weights")
    @classmethod
    def _non_negative(cls, value: dict[Criterion, float] | None) -> dict[Criterion, float] | None:
        if value is None:
            return None
        if any(w < 0 or not math.isfinite(w) for w in value.values()):
            raise ValueError("weights must be finite and non-negative")
        if sum(value.values()) <= 0:
            raise ValueError("at least one weight must be positive")
        return value

    @model_validator(mode="after")
    def _custom_needs_weights(self) -> Objective:
        if self.preset == "custom" and self.weights is None:
            raise ValueError("a custom objective needs weights")
        if self.preset != "custom" and self.weights is not None:
            raise ValueError("weights are only for preset='custom'")
        return self

    @property
    def resolved_weights(self) -> dict[Criterion, float]:
        """Weights over all four criteria, summing to 1."""
        raw = self.weights if self.preset == "custom" else PRESETS[self.preset]
        assert raw is not None
        total = sum(raw.values())
        return {c: round(raw.get(c, 0.0) / total, 6) for c in CRITERIA}


Means = Mapping[str, Mapping[Criterion, float | None]]


def normaliser(values: Iterable[float | None]) -> tuple[float, float] | None:
    """Min-max bounds over the topologies' values; None when no topology has one."""
    present = [v for v in values if v is not None]
    if not present:
        return None
    return min(present), max(present)


def normalise(
    value: float | None, bounds: tuple[float, float] | None, criterion: Criterion
) -> float:
    """0 = worst topology, 1 = best; inverted for lower-is-better criteria.

    A missing value scores 0 (worst). When every topology ties, all score 1:
    nobody is worse, so the criterion does not separate them.
    """
    if value is None or bounds is None:
        return 0.0
    low, high = bounds
    if high == low:
        return 1.0
    scaled = (value - low) / (high - low)
    return 1.0 - scaled if criterion in LOWER_IS_BETTER else scaled


def utilities(
    means: Means, weights: Mapping[Criterion, float]
) -> tuple[dict[str, float], dict[Criterion, tuple[float, float] | None]]:
    """Utility per topology from its criterion means (§6.4), and the bounds used.

    Weights are renormalised over the criteria given positive weight, so a
    caller can leave a criterion out by giving it weight 0.
    """
    active = {c: w for c, w in weights.items() if w > 0}
    total = sum(active.values())
    bounds = {c: normaliser(m.get(c) for m in means.values()) for c in CRITERIA}
    result: dict[str, float] = {}
    for topology, m in means.items():
        score = sum(w * normalise(m.get(c), bounds[c], c) for c, w in active.items())
        result[topology] = round(score / total, 6) if total > 0 else 0.0
    return result, bounds


def pareto_set(points: Mapping[str, tuple[float | None, float | None]]) -> list[str]:
    """Topologies not dominated on (accuracy up, tokens down); identical points all stay."""
    valid = {t: (a, k) for t, (a, k) in points.items() if a is not None and k is not None}
    front = []
    for t, (acc, tok) in valid.items():
        dominated = any(
            a2 >= acc and k2 <= tok and (a2 > acc or k2 < tok)
            for t2, (a2, k2) in valid.items()
            if t2 != t
        )
        if not dominated:
            front.append(t)
    return front


# --------------------------------------------------------------------------- #
# Successive halving
# --------------------------------------------------------------------------- #


def halving_schedule(candidates: int, replicates: int, *, halving: bool = True) -> list[int]:
    """How many topologies run in each round: 6 candidates, 3 replicates -> [6, 3, 2]."""
    if candidates < 1 or replicates < 1:
        raise ValueError("need at least one candidate and one replicate")
    plan = [candidates]
    for _ in range(replicates - 1):
        alive = plan[-1]
        plan.append(alive if not halving else min(alive, max(MIN_FINALISTS, math.ceil(alive / 2))))
    return plan


def survivors(ranked_utilities: Mapping[str, float], order: Sequence[str], keep: int) -> list[str]:
    """The ``keep`` best by utility; ties break by the candidates' given order (deterministic)."""
    alive = [t for t in order if t in ranked_utilities]
    alive.sort(key=lambda t: (-ranked_utilities[t], order.index(t)))
    return alive[:keep]


# --------------------------------------------------------------------------- #
# Observations and per-topology results
# --------------------------------------------------------------------------- #


class Observation(BaseModel):
    """One replicate of one topology, reduced to what the tournament compares."""

    replicate: int
    seed: int | None = None
    mission_id: str | None = None
    ok: bool = True
    error: str | None = None
    accuracy: float | None = None
    tokens: int | None = None
    cost_usd: float | None = None
    duration_ms: float | None = None
    policy_blocks: int | None = None

    @classmethod
    def from_scorecard(
        cls, card: MissionScorecard, replicate: int, seed: int | None = None
    ) -> Observation:
        ok = card.status == "ok"
        return cls(
            replicate=replicate,
            seed=seed,
            mission_id=card.mission_id,
            ok=ok,
            error=card.error,
            # A failed mission did not do the task: it scores zero accuracy, and
            # its (partial) cost and time are not comparable, so they are left out.
            accuracy=(card.accuracy_score or 0.0) if ok else 0.0,
            tokens=card.total_tokens if ok else None,
            cost_usd=card.cost_usd if ok else None,
            duration_ms=card.duration_ms if ok else None,
            policy_blocks=card.policy_blocks if ok else None,
        )

    def raw(self, criterion: Criterion, cost_basis: CostBasis) -> float | None:
        if criterion == "accuracy":
            return self.accuracy
        if criterion == "cost":
            value = self.cost_usd if cost_basis == "usd" else self.tokens
            return None if value is None else float(value)
        if criterion == "speed":
            return self.duration_ms
        return None if self.policy_blocks is None else float(self.policy_blocks)


class Summary(BaseModel):
    n: int
    mean: float | None = None
    sd: float | None = None
    ci95_low: float | None = None
    ci95_high: float | None = None


def summarise(values: Iterable[float | None], digits: int = 4) -> Summary:
    present = [float(v) for v in values if v is not None]
    if not present:
        return Summary(n=0)
    sd = statistics.stdev(present) if len(present) > 1 else None
    ci_low, ci_high = bootstrap_confidence_interval(present)
    return Summary(
        n=len(present),
        mean=round(statistics.fmean(present), digits),
        sd=None if sd is None else round(sd, digits),
        ci95_low=None if ci_low is None else round(ci_low, digits),
        ci95_high=None if ci_high is None else round(ci_high, digits),
    )


class TopologyResult(BaseModel):
    topology: Topology
    replicates: int
    failures: int
    accuracy: Summary
    tokens: Summary
    cost_usd: Summary | None  # None when any of its runs is unpriced
    duration_ms: Summary
    policy_blocks: Summary
    normalised: dict[Criterion, float]
    utility: float
    rounds_survived: int
    eliminated_after_round: int | None = None
    pareto: bool = False
    rank: int = 0


class PairedTest(BaseModel):
    test: str
    topologies: list[str]
    n: int
    statistic: float | None = None
    p_value: float | None = None
    effect_size: float | None = None
    effect_size_name: str | None = None
    min_p: float | None = None
    method: str | None = None
    significant: bool = False
    alpha: float = ALPHA
    note: str


class Recommendation(BaseModel):
    topology: Topology
    winner_by_utility: Topology
    runner_up: Topology | None
    rule: Literal["only_candidate", "significant", "cheaper_of_top_two", "winner_also_cheaper"]
    text: str
    facts: dict[str, Any]


class NemenyiDiagram(BaseModel):
    topologies: list[str]
    blocks: int
    alpha: float = ALPHA
    critical_difference: float
    average_ranks: dict[str, float]
    cliques: list[list[str]] = Field(default_factory=list)


class Analysis(BaseModel):
    weights: dict[Criterion, float]
    cost_basis: CostBasis
    cost_basis_note: str | None = None
    results: list[TopologyResult]
    pareto: list[Topology]
    top_two: PairedTest | None = None
    friedman: PairedTest | None = None
    nemenyi: NemenyiDiagram | None = None
    recommendation: Recommendation | None = None


# --------------------------------------------------------------------------- #
# Significance
# --------------------------------------------------------------------------- #


def wilcoxon_exact(a: Sequence[float], b: Sequence[float]) -> dict[str, float | int | None]:
    """Two-sided Wilcoxon signed-rank test by exact sign-flip enumeration.

    Zero differences are dropped (Wilcoxon's method); ties among |d| get
    average ranks, and enumerating all 2^n sign patterns keeps the p-value
    exact even with ties. Effect size: matched-pairs rank-biserial r.
    """
    diffs = np.asarray(a, dtype=float) - np.asarray(b, dtype=float)
    diffs = diffs[np.abs(diffs) > 1e-12]
    n = int(diffs.size)
    if n == 0:
        return {"n": 0, "statistic": None, "p_value": None, "effect_size": None, "min_p": None}
    ranks = rankdata(np.abs(diffs))
    observed = float(np.sum(np.sign(diffs) * ranks))
    signs = np.array(list(itertools.product((-1.0, 1.0), repeat=n)))
    null = signs @ ranks
    p = float(np.mean(np.abs(null) >= abs(observed) - 1e-9))
    w_plus = float(ranks[diffs > 0].sum())
    return {
        "n": n,
        "statistic": w_plus,
        "p_value": p,
        "effect_size": observed / float(ranks.sum()),
        "min_p": float(np.mean(np.abs(null) >= np.abs(null).max() - 1e-9)),
    }


def _friedman_statistic(ranks: np.ndarray) -> float:
    """Friedman chi-square with the tie correction; ``ranks`` is blocks x treatments."""
    n, k = ranks.shape
    sums = ranks.sum(axis=0)
    numerator = 12.0 / (n * k * (k + 1)) * float(np.sum(sums**2)) - 3.0 * n * (k + 1)
    ties = 0.0
    for row in ranks:
        _, counts = np.unique(row, return_counts=True)
        ties += float(np.sum(counts**3 - counts))
    denominator = 1.0 - ties / (n * k * (k * k - 1))
    return numerator / denominator if denominator > 1e-12 else float("nan")


def friedman_permutation(blocks: np.ndarray) -> dict[str, Any]:
    """Friedman test on a blocks x treatments matrix with a permutation p-value.

    Under H0 the treatments are exchangeable within each block, so the null
    distribution permutes each block's ranks. The first block is held fixed
    (relabelling symmetry); the rest are enumerated when (k!)^(n-1) is small,
    otherwise sampled with a fixed seed. Effect size: Kendall's W.
    """
    n, k = blocks.shape
    ranks = np.vstack([rankdata(row) for row in blocks])
    observed = _friedman_statistic(ranks)
    if not math.isfinite(observed):
        return {"statistic": None, "p_value": None, "effect_size": None, "method": None}
    total = math.factorial(k) ** (n - 1)
    if total <= EXACT_PERMUTATION_LIMIT:
        perms = [np.array(p) for p in itertools.permutations(range(k))]
        stats = [
            _friedman_statistic(
                np.vstack([ranks[0]] + [ranks[i][p] for i, p in enumerate(combo, 1)])
            )
            for combo in itertools.product(perms, repeat=n - 1)
        ]
        method = f"exact permutation ({total} arrangements)"
    else:
        rng = np.random.default_rng(0)
        stats = []
        for _ in range(MONTE_CARLO_PERMUTATIONS):
            shuffled = np.vstack([ranks[0]] + [rng.permutation(row) for row in ranks[1:]])
            stats.append(_friedman_statistic(shuffled))
        method = f"Monte Carlo permutation ({MONTE_CARLO_PERMUTATIONS} draws, seed 0)"
    null = np.asarray(stats)
    p = float(np.mean(null >= observed - 1e-9))
    return {
        "statistic": round(observed, 4),
        "p_value": p,
        "effect_size": round(observed / (n * (k - 1)), 4),
        "method": method,
    }


def _p(value: float | None) -> float | None:
    return None if value is None else float(f"{value:.4g}")


def top_two_test(a: str, b: str, per_replicate: Mapping[str, Mapping[int, float]]) -> PairedTest:
    common = sorted(set(per_replicate[a]) & set(per_replicate[b]))
    base = {"test": "wilcoxon", "topologies": [a, b], "n": len(common)}
    if len(common) < 2:
        return PairedTest(
            **base,
            note=f"insufficient samples: {len(common)} paired replicate(s); the test needs two",
        )
    xs = [per_replicate[a][r] for r in common]
    ys = [per_replicate[b][r] for r in common]
    result = wilcoxon_exact(xs, ys)
    if result["n"] == 0:
        return PairedTest(
            **base,
            method="exact sign-flip",
            note="no difference: the two topologies scored the same on every paired replicate",
        )
    p = _p(result["p_value"])  # type: ignore[arg-type]
    min_p = _p(result["min_p"])  # type: ignore[arg-type]
    significant = p is not None and p < ALPHA
    note = "significant" if significant else "not significant"
    if min_p is not None and min_p >= ALPHA:
        note += f"; with {result['n']} non-zero pairs no exact test can reach alpha {ALPHA}"
    return PairedTest(
        **base,
        statistic=result["statistic"],  # type: ignore[arg-type]
        p_value=p,
        effect_size=round(float(result["effect_size"]), 4),  # type: ignore[arg-type]
        effect_size_name="rank-biserial r",
        min_p=min_p,
        method="exact sign-flip",
        significant=significant,
        note=note,
    )


def friedman_set(
    ranked: Sequence[str], per_replicate: Mapping[str, Mapping[int, float]]
) -> list[str]:
    """The largest group of three or more topologies sharing two or more complete blocks.

    Under halving, the topologies that ran replicate k also ran every earlier
    one, so each "ran replicate k" group is blocked on k + 1 replicates. More
    topologies win over more blocks; with fewer than two shared blocks for any
    such group, the best-ranked topologies are returned (and the test reports
    insufficient samples).
    """
    replicates = sorted({k for reps in per_replicate.values() for k in reps})
    best: list[str] = []
    best_key = (0, 0)
    for k in replicates:
        group = [t for t in ranked if all(j in per_replicate[t] for j in range(k + 1))]
        key = (len(group), k + 1)
        if len(group) >= 3 and k + 1 >= 2 and key > best_key:
            best, best_key = group, key
    return best or list(ranked)


def friedman_test(
    topologies: Sequence[str], per_replicate: Mapping[str, Mapping[int, float]]
) -> PairedTest:
    blocks = (
        sorted(set.intersection(*(set(per_replicate[t]) for t in topologies))) if topologies else []
    )
    base = {"test": "friedman", "topologies": list(topologies), "n": len(blocks)}
    if len(topologies) < 3:
        return PairedTest(
            **base, note="not applicable: the Friedman test needs three or more topologies"
        )
    if len(blocks) < 2:
        return PairedTest(
            **base,
            note=f"insufficient samples: {len(blocks)} complete block(s); the test needs two",
        )
    matrix = np.array([[per_replicate[t][r] for t in topologies] for r in blocks])
    result = friedman_permutation(matrix)
    if result["p_value"] is None:
        return PairedTest(**base, note="no difference: every block is a complete tie")
    p = _p(result["p_value"])
    significant = p is not None and p < ALPHA
    return PairedTest(
        **base,
        statistic=result["statistic"],
        p_value=p,
        effect_size=result["effect_size"],
        effect_size_name="Kendall's W",
        method=result["method"],
        significant=significant,
        note="significant" if significant else "not significant",
    )


def compute_nemenyi(
    topologies: Sequence[str],
    per_replicate: Mapping[str, Mapping[int, float]],
    *,
    alpha: float = ALPHA,
) -> NemenyiDiagram | None:
    """Demšar (2006) average ranks, critical difference, and indistinguishable cliques."""
    if len(topologies) < 3:
        return None
    blocks = sorted(set.intersection(*(set(per_replicate[t]) for t in topologies)))
    if len(blocks) < 2:
        return None
    matrix = np.array([[per_replicate[t][r] for t in topologies] for r in blocks], dtype=float)
    ranks_matrix = np.vstack([rankdata(-row, method="average") for row in matrix])
    avg = ranks_matrix.mean(axis=0)
    k, n = len(topologies), len(blocks)
    q_alpha = float(studentized_range.ppf(1.0 - alpha, k, np.inf)) / math.sqrt(2.0)
    cd = float(q_alpha * math.sqrt(k * (k + 1.0) / (6.0 * n)))
    avg_map = {t: round(float(r), 4) for t, r in zip(topologies, avg, strict=True)}

    ordered = sorted(topologies, key=lambda t: (avg_map[t], topologies.index(t)))
    spans: list[tuple[int, int]] = []
    for i in range(k):
        end = i
        for j in range(i + 1, k):
            if avg_map[ordered[j]] - avg_map[ordered[i]] <= cd + 1e-9:
                end = j
        if end > i and not any(s <= i and end <= e for s, e in spans):
            spans.append((i, end))
    cliques = [ordered[s : e + 1] for s, e in spans]
    return NemenyiDiagram(
        topologies=list(ordered),
        blocks=n,
        alpha=alpha,
        critical_difference=round(cd, 4),
        average_ranks=avg_map,
        cliques=cliques,
    )


# --------------------------------------------------------------------------- #
# Analysis and recommendation
# --------------------------------------------------------------------------- #


def effective_cost_basis(
    observed: Mapping[str, Sequence[Observation]], objective: Objective
) -> tuple[CostBasis, str | None]:
    """USD when asked for and every successful run is priced; tokens otherwise (with a note)."""
    if objective.cost_basis == "usd" and any(
        o.ok and o.cost_usd is None for obs in observed.values() for o in obs
    ):
        return "tokens", "some runs are unpriced, so cost is measured in tokens"
    return objective.cost_basis, None


def topology_means(
    observed: Mapping[str, Sequence[Observation]], cost_basis: CostBasis
) -> dict[str, dict[Criterion, float | None]]:
    return {
        t: {c: summarise(o.raw(c, cost_basis) for o in obs).mean for c in CRITERIA}
        for t, obs in observed.items()
    }


def round_utilities(
    observed: Mapping[str, Sequence[Observation]], objective: Objective
) -> dict[str, float]:
    """Utilities among the topologies of one halving round, from their replicates so far."""
    basis, _ = effective_cost_basis(observed, objective)
    scores, _ = utilities(topology_means(observed, basis), objective.resolved_weights)
    return {t: round(u, 4) for t, u in scores.items()}


def analyse(
    observations: Mapping[str, Sequence[Observation]],
    objective: Objective,
    *,
    rounds_survived: Mapping[str, int] | None = None,
    eliminated_after: Mapping[str, int | None] | None = None,
    replicates_planned: int | None = None,
    missions_full_grid: int | None = None,
) -> Analysis:
    """Everything the tournament page shows, from the observations so far.

    ``rounds_survived`` ranks first (a topology eliminated early cannot win
    over one that survived more rounds), then utility.
    """
    order = [t for t in ALL_TOPOLOGIES if t in observations] + [
        t for t in observations if t not in ALL_TOPOLOGIES
    ]
    observed = {t: list(observations[t]) for t in order if observations[t]}
    weights = objective.resolved_weights
    cost_basis, note = effective_cost_basis(observed, objective)
    survived = dict(rounds_survived or {t: 1 for t in observed})
    means = topology_means(observed, cost_basis)
    utility, bounds = utilities(means, weights)
    per_replicate = {
        t: {
            o.replicate: sum(
                w * normalise(o.raw(c, cost_basis), bounds[c], c) for c, w in weights.items()
            )
            for o in obs
        }
        for t, obs in observed.items()
    }
    front = pareto_set({t: (means[t]["accuracy"], _tokens_mean(observed[t])) for t in observed})

    results = []
    for t, obs in observed.items():
        priced = all(o.cost_usd is not None for o in obs if o.ok) and any(o.ok for o in obs)
        results.append(
            TopologyResult(
                topology=t,  # type: ignore[arg-type]
                replicates=len(obs),
                failures=sum(not o.ok for o in obs),
                accuracy=summarise(o.accuracy for o in obs),
                tokens=summarise((o.tokens for o in obs), digits=1),
                cost_usd=summarise((o.cost_usd for o in obs), digits=6) if priced else None,
                duration_ms=summarise((o.duration_ms for o in obs), digits=1),
                policy_blocks=summarise((o.policy_blocks for o in obs), digits=2),
                normalised={c: round(normalise(means[t][c], bounds[c], c), 4) for c in CRITERIA},
                utility=round(utility[t], 4),
                rounds_survived=survived.get(t, 1),
                eliminated_after_round=(eliminated_after or {}).get(t),
                pareto=t in front,
            )
        )
    results.sort(key=lambda r: (-r.rounds_survived, -r.utility, order.index(r.topology)))
    for i, r in enumerate(results, 1):
        r.rank = i

    analysis = Analysis(
        weights=weights,
        cost_basis=cost_basis,
        cost_basis_note=note,
        results=results,
        pareto=[t for t in order if t in front],  # type: ignore[misc]
    )
    if not results:
        return analysis
    if len(results) >= 2:
        analysis.top_two = top_two_test(results[0].topology, results[1].topology, per_replicate)
        ranked = [r.topology for r in results]
        f_set = friedman_set(ranked, per_replicate)
        analysis.friedman = friedman_test(f_set, per_replicate)
        analysis.nemenyi = compute_nemenyi(f_set, per_replicate)
    analysis.recommendation = recommend(
        analysis,
        objective,
        replicates_planned=replicates_planned,
        missions_run=sum(len(o) for o in observed.values()),
        missions_full_grid=missions_full_grid,
    )
    return analysis


def _tokens_mean(obs: Sequence[Observation]) -> float | None:
    return summarise(o.tokens for o in obs).mean


def _cost_of(result: TopologyResult, basis: CostBasis) -> float | None:
    if basis == "usd" and result.cost_usd is not None:
        return result.cost_usd.mean
    return result.tokens.mean


def _num(value: float | int) -> str:
    """A fact as the text shows it; ``numbers_consistent`` parses it back."""
    if isinstance(value, int):
        return str(value)
    # Whole counts (tokens, ms) read as integers; scores keep their decimal point.
    return str(int(value)) if value.is_integer() and abs(value) >= 10 else str(value)


def recommend(
    analysis: Analysis,
    objective: Objective,
    *,
    replicates_planned: int | None,
    missions_run: int,
    missions_full_grid: int | None,
) -> Recommendation:
    """§6.4 step 4: the utility winner, unless the top two are not significantly
    different, in which case the cheaper of the two."""
    first = analysis.results[0]
    second = analysis.results[1] if len(analysis.results) > 1 else None
    basis = analysis.cost_basis
    unit = "USD" if basis == "usd" else "tokens"

    def topo_facts(r: TopologyResult) -> dict[str, Any]:
        return {
            "topology": r.topology,
            "utility": r.utility,
            "accuracy_mean": r.accuracy.mean,
            "tokens_mean": r.tokens.mean,
            "cost_mean": _cost_of(r, basis),
            "duration_ms_mean": r.duration_ms.mean,
            "policy_blocks_mean": r.policy_blocks.mean,
            "replicates": r.replicates,
            "failures": r.failures,
        }

    facts: dict[str, Any] = {
        "objective": objective.preset,
        "weights": analysis.weights,
        "cost_basis": basis,
        "alpha": ALPHA,
        "replicates_planned": replicates_planned,
        "topologies_compared": len(analysis.results),
        "missions_run": missions_run,
        "missions_full_grid": missions_full_grid,
        "winner": topo_facts(first),
        "runner_up": topo_facts(second) if second else None,
        "pareto": list(analysis.pareto),
        "top_two_test": analysis.top_two.model_dump() if analysis.top_two else None,
        "friedman": analysis.friedman.model_dump() if analysis.friedman else None,
    }

    name = first.topology.title()
    lines = [
        f"{name} has the best {objective.preset} utility, {_num(first.utility)}, "
        f"with mean accuracy {_fmt(first.accuracy.mean)} at {_fmt(first.tokens.mean)} tokens "
        f"per mission over {_num(first.replicates)} replicate(s)."
    ]
    chosen, rule = first.topology, "only_candidate"
    if second is None:
        lines.append("It was the only candidate, so there is nothing to compare it with.")
    else:
        test = analysis.top_two
        assert test is not None
        lines.append(f"Runner-up: {second.topology.title()}, utility {_num(second.utility)}.")
        if test.significant:
            rule = "significant"
            lines.append(
                f"The difference is significant (Wilcoxon signed-rank, {_num(test.n)} paired "
                f"replicates, p = {_num(test.p_value or 0)} < {_num(ALPHA)}), so REWIND "
                f"recommends {name}."
            )
        else:
            if test.p_value is not None:
                why = (
                    f"not significant (Wilcoxon signed-rank, {_num(test.n)} paired replicates, "
                    f"p = {_num(test.p_value)}, alpha {_num(ALPHA)})"
                )
            elif test.n >= 2:
                why = "not significant: they scored the same on every paired replicate"
            else:
                why = "untested: there are insufficient samples for a paired test"
            cost_first, cost_second = _cost_of(first, basis), _cost_of(second, basis)
            cheaper_second = (
                cost_first is not None and cost_second is not None and cost_second < cost_first
            )
            chosen = second.topology if cheaper_second else first.topology
            rule = "cheaper_of_top_two" if cheaper_second else "winner_also_cheaper"
            facts["cost_compared"] = {"winner": cost_first, "runner_up": cost_second}
            pair = (
                f"{_fmt(cost_second)} vs {_fmt(cost_first)} mean {unit}"
                if cheaper_second
                else f"{_fmt(cost_first)} vs {_fmt(cost_second)} mean {unit}"
            )
            lines.append(
                f"The difference between the top two is {why}, so REWIND recommends the "
                f"cheaper of the two: {chosen.title()} ({pair})."
            )
    if analysis.pareto:
        lines.append(
            "Pareto-optimal on accuracy vs tokens: "
            + ", ".join(t.title() for t in analysis.pareto)
            + "."
        )
    if missions_full_grid and missions_run < missions_full_grid:
        lines.append(
            f"Successive halving ran {_num(missions_run)} missions instead of the full grid's "
            f"{_num(missions_full_grid)}."
        )
    if analysis.cost_basis_note:
        lines.append(f"Note: {analysis.cost_basis_note}.")
    facts["recommended"] = chosen
    facts["rule"] = rule
    return Recommendation(
        topology=chosen,  # type: ignore[arg-type]
        winner_by_utility=first.topology,
        runner_up=second.topology if second else None,
        rule=rule,  # type: ignore[arg-type]
        text=" ".join(lines),
        facts=facts,
    )


def _fmt(value: float | None) -> str:
    return "n/a" if value is None else _num(value)


_NUMBER = re.compile(r"(?<![\w.-])-?\d[\d,]*(?:\.\d+)?(?:e[-+]?\d+)?", re.IGNORECASE)


def _fact_numbers(facts: Any) -> list[float]:
    if isinstance(facts, bool) or facts is None:
        return []
    if isinstance(facts, int | float):
        return [float(facts)]
    if isinstance(facts, Mapping):
        return [n for v in facts.values() for n in _fact_numbers(v)]
    if isinstance(facts, list | tuple):
        return [n for v in facts for n in _fact_numbers(v)]
    return []


def unexplained_numbers(text: str, facts: Mapping[str, Any]) -> list[str]:
    """Numbers in ``text`` that are not numeric facts (P5's validator)."""
    known = _fact_numbers(facts)
    missing = []
    for match in _NUMBER.finditer(text):
        token = match.group(0)
        value = float(token.replace(",", ""))
        if not any(math.isclose(value, k, rel_tol=1e-9, abs_tol=1e-12) for k in known):
            missing.append(token)
    return missing


def numbers_consistent(text: str, facts: Mapping[str, Any]) -> bool:
    """True when every number in ``text`` appears among the facts' numeric values."""
    return not unexplained_numbers(text, facts)


# --------------------------------------------------------------------------- #
# The tournament
# --------------------------------------------------------------------------- #


class TournamentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    team_id: str = Field(min_length=1)
    topologies: list[Topology] = Field(default_factory=lambda: list(ALL_TOPOLOGIES), min_length=1)
    routing_mode: RoutingMode = "llm"
    provider: ProviderName = "mock"
    model: str | None = Field(default=None, min_length=1)
    task: str | None = Field(default=None, min_length=1, max_length=4000)
    skill_mode: SkillMode | None = None
    prompt_mode: PromptMode | None = None
    scenario: str | None = Field(default=None, min_length=1, max_length=64)
    seed: int | None = Field(default=None, ge=0, le=1_000_000)
    seeds: int = Field(default=2, ge=1, le=8, description="replicates per topology (6+ lets the top-two test reach p < 0.05)")
    objective: Objective = Field(default_factory=Objective)
    successive_halving: bool = True
    max_rounds: int = Field(default=2, ge=1, le=6)

    @field_validator("topologies")
    @classmethod
    def _unique(cls, value: list[Topology]) -> list[Topology]:
        if len(set(value)) != len(value):
            raise ValueError("topologies must not repeat")
        return [t for t in ALL_TOPOLOGIES if t in value]

    @model_validator(mode="after")
    def _model_for_cloud(self) -> TournamentSpec:
        if self.model is None and self.provider not in DEFAULT_MODELS:
            raise ValueError(f"provider '{self.provider}' needs an explicit model")
        return self

    def mission(self, topology: Topology, seed: int | None) -> MissionSpec:
        return MissionSpec(
            team_id=self.team_id,
            topology=topology,
            routing_mode=self.routing_mode,
            task=self.task,
            provider=self.provider,
            model=self.model,
            skill_mode=self.skill_mode,
            prompt_mode=self.prompt_mode,
            max_rounds=self.max_rounds,
            seed=seed,
            scenario=self.scenario,
        )


class Replicate(BaseModel):
    replicate: int
    seed: int | None
    mission_id: str
    state: ReplicateState = "queued"
    observation: Observation | None = None


class RoundRecord(BaseModel):
    round: int
    replicate: int
    seed: int | None
    topologies: list[Topology]
    utilities: dict[str, float] = Field(default_factory=dict)
    advanced: list[Topology] = Field(default_factory=list)


class TournamentRecord(BaseModel):
    tournament_id: str
    spec: TournamentSpec
    state: TournamentState = "queued"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    domain: str | None = None
    seeded: bool = False
    base_seed: int | None = None
    schedule: list[int] = Field(default_factory=list)
    rounds: list[RoundRecord] = Field(default_factory=list)
    runs: dict[str, list[Replicate]] = Field(default_factory=dict)
    missions_full_grid: int = 0
    analysis: Analysis | None = None
    advice_before: dict[str, Any] | None = None
    regret: dict[str, Any] | None = None
    error: str | None = None

    def mission_ids(self) -> dict[str, list[str]]:
        return {t: [r.mission_id for r in reps] for t, reps in self.runs.items()}

    def observations(self) -> dict[str, list[Observation]]:
        return {
            t: [r.observation for r in reps if r.observation is not None]
            for t, reps in self.runs.items()
        }

    def summary(self) -> dict[str, Any]:
        rec = self.analysis.recommendation if self.analysis else None
        return {
            "tournament_id": self.tournament_id,
            "state": self.state,
            "created_at": self.created_at.isoformat(),
            "spec": self.spec.model_dump(mode="json"),
            "domain": self.domain,
            "missions_run": sum(len(r) for r in self.runs.values()),
            "missions_full_grid": self.missions_full_grid,
            "recommended": rec.topology if rec else None,
            "winner_by_utility": rec.winner_by_utility if rec else None,
            "error": self.error,
        }


class Tournaments:
    """Runs and keeps tournaments; every mission goes through ``broker`` (watchable live).

    ``advisor`` (optional) is called at submit time with the spec, so the
    Advisor's pick from history *before* the tournament can be compared with
    the winner afterwards (regret, §6.3).
    """

    def __init__(self, broker: Any, *, history: int = 50, advisor: Any | None = None) -> None:
        self.broker = broker
        self.history = history
        self.advisor = advisor
        self._records: dict[str, TournamentRecord] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def submit(self, spec: TournamentSpec) -> TournamentRecord:
        """Validate every candidate now (MissionError if unusable), then run in the background."""
        runner = self.broker.runner
        team = None
        for topology in spec.topologies:
            mission = spec.mission(topology, spec.seed)
            team = runner.team_for(mission)
            runner.sandbox_for(mission, team)
        assert team is not None
        kind = team.sandbox or team.domain
        seeded = kind in SEEDED_SANDBOXES
        base_seed = None
        if seeded:
            base_seed = (
                spec.seed if spec.seed is not None else int(team.sandbox_options.get("seed", 0))
            )
        record = TournamentRecord(
            tournament_id=uuid.uuid4().hex,
            spec=spec,
            domain=team.domain,
            seeded=seeded,
            base_seed=base_seed,
            schedule=halving_schedule(
                len(spec.topologies), spec.seeds, halving=spec.successive_halving
            ),
            runs={t: [] for t in spec.topologies},
            missions_full_grid=len(spec.topologies) * spec.seeds,
        )
        if self.advisor is not None:
            record.advice_before = self.advisor(spec)
        self._records[record.tournament_id] = record
        while len(self._records) > self.history:
            oldest = next(iter(self._records))
            if self._records[oldest].state not in ("finished", "error"):
                break
            self._records.pop(oldest)
        self._tasks[record.tournament_id] = asyncio.create_task(self._run(record))
        return record

    def get(self, tournament_id: str) -> TournamentRecord:
        try:
            return self._records[tournament_id]
        except KeyError:
            raise KeyError(f"tournament '{tournament_id}' not found") from None

    def list(self) -> list[TournamentRecord]:
        return list(reversed(self._records.values()))

    async def wait(self, tournament_id: str) -> TournamentRecord:
        task = self._tasks.get(tournament_id)
        if task is not None:
            await asyncio.shield(task)
        return self.get(tournament_id)

    def refresh(self, record: TournamentRecord) -> None:
        """Copy live mission states from the broker (queued -> running) for the progress view."""
        for reps in record.runs.values():
            for rep in reps:
                if rep.state in ("queued", "running"):
                    try:
                        rep.state = self.broker.get(rep.mission_id).state
                    except KeyError:
                        pass

    def _reanalyse(self, record: TournamentRecord, alive: list[Topology]) -> None:
        survived = {t: sum(1 for r in record.rounds if t in r.topologies) for t in record.runs}
        eliminated = {
            t: max((r.round for r in record.rounds if t in r.topologies), default=None)
            for t in record.runs
            if t not in alive
        }
        record.analysis = analyse(
            record.observations(),
            record.spec.objective,
            rounds_survived=survived,
            eliminated_after=eliminated,
            replicates_planned=record.spec.seeds,
            missions_full_grid=record.missions_full_grid,
        )

    async def _run(self, record: TournamentRecord) -> None:
        spec = record.spec
        alive: list[Topology] = list(spec.topologies)
        record.state = "running"
        try:
            for index in range(len(record.schedule)):
                seed = None if record.base_seed is None else record.base_seed + index
                current = RoundRecord(
                    round=index + 1, replicate=index, seed=seed, topologies=list(alive)
                )
                record.rounds.append(current)
                submitted = []
                for topology in alive:
                    mission = self.broker.submit(spec.mission(topology, seed))
                    rep = Replicate(replicate=index, seed=seed, mission_id=mission.mission_id)
                    record.runs[topology].append(rep)
                    submitted.append((rep, mission))
                for rep, mission in submitted:
                    await self.broker.wait(mission.mission_id)
                    rep.state = mission.state
                    if mission.scorecard is not None:
                        rep.observation = Observation.from_scorecard(mission.scorecard, index, seed)
                    else:
                        rep.observation = Observation(
                            replicate=index,
                            seed=seed,
                            mission_id=mission.mission_id,
                            ok=False,
                            error=mission.error,
                            accuracy=0.0,
                        )
                observations = record.observations()
                if not any(o.ok for obs in observations.values() for o in obs):
                    first = next(o.error for obs in observations.values() for o in obs)
                    raise RuntimeError(f"every mission failed so far: {first}")
                current.utilities = round_utilities(
                    {t: observations[t] for t in alive}, spec.objective
                )
                if index + 1 < len(record.schedule):
                    keep = record.schedule[index + 1]
                    alive = survivors(current.utilities, list(spec.topologies), keep)  # type: ignore[assignment]
                current.advanced = list(alive)
                self._reanalyse(record, alive)
            if record.advice_before is not None and record.analysis is not None:
                # Imported here: the advisor builds on this module's utility functions.
                from agent_bench.missions.advisor import regret

                record.regret = regret(record.advice_before, record.analysis)
            record.state = "finished"
        except asyncio.CancelledError:
            record.state, record.error = "error", "cancelled"
            raise
        except Exception as exc:
            record.state, record.error = "error", f"{type(exc).__name__}: {exc}"
        finally:
            record.finished_at = datetime.now(UTC)

    async def shutdown(self) -> None:
        tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
