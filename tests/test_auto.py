"""The Auto button (Phase 6): tournament, statistics, recommendation, Advisor, API."""

from __future__ import annotations

import asyncio
import itertools
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from scipy import stats as sps

from agent_bench.dashboard import create_app
from agent_bench.missions import MissionBroker, MissionRunner, MissionScorecard
from agent_bench.missions.advisor import Advice, Advisor, advise, load_history, regret
from agent_bench.missions.auto import (
    ALPHA,
    CRITERIA,
    PRESETS,
    Objective,
    Observation,
    Tournaments,
    TournamentSpec,
    analyse,
    friedman_permutation,
    friedman_set,
    friedman_test,
    halving_schedule,
    normalise,
    numbers_consistent,
    pareto_set,
    survivors,
    top_two_test,
    unexplained_numbers,
    utilities,
    wilcoxon_exact,
)
from agent_bench.runner.benchmark import BenchmarkRecord, ensure_schema, insert_record
from agent_bench.teams import TeamLibrary

ROOT = Path(__file__).resolve().parents[1]
TEAMS = TeamLibrary(ROOT / "teams")


def runner(db_path: Path | None = None) -> MissionRunner:
    return MissionRunner(
        teams=TEAMS,
        skills_dir=ROOT / "skills",
        principles_dir=ROOT / "principles",
        db_path=db_path,
    )


def card(
    topology: str,
    *,
    accuracy: float = 1.0,
    tokens: int = 1000,
    duration_ms: float = 100.0,
    blocks: int = 0,
    cost_usd: float | None = 0.0,
    status: str = "ok",
) -> MissionScorecard:
    """A deterministic synthetic scorecard: only the compared fields matter."""
    return MissionScorecard(
        mission_id=uuid.uuid4().hex,
        run_id=uuid.uuid4().hex,
        status=status,  # type: ignore[arg-type]
        error=None if status == "ok" else "boom",
        team_id="finance.desk",
        domain="finance",
        topology=topology,  # type: ignore[arg-type]
        routing_mode="llm",
        skill_mode="eager",
        provider="mock",
        model="mock",
        task="t",
        started_at=datetime.now(UTC),
        duration_ms=duration_ms,
        accuracy_score=accuracy,
        total_tokens=tokens,
        policy_blocks=blocks,
        cost_usd=cost_usd,
    )


def obs(topology: str, replicate: int, **kwargs: Any) -> Observation:
    return Observation.from_scorecard(card(topology, **kwargs), replicate)


# --------------------------------------------------------------------------- #
# Objective, normalisation, utility
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_presets_cover_every_criterion_and_sum_to_one(preset: str) -> None:
    weights = Objective(preset=preset).resolved_weights  # type: ignore[arg-type]
    assert set(weights) == set(CRITERIA)
    assert sum(weights.values()) == pytest.approx(1.0)
    if preset != "balanced":
        assert max(weights, key=weights.__getitem__) == preset


def test_balanced_preset_is_the_plans_default() -> None:
    assert Objective().resolved_weights == {
        "accuracy": 0.4,
        "cost": 0.25,
        "speed": 0.2,
        "safety": 0.15,
    }


def test_custom_weights_are_normalised_and_validated() -> None:
    custom = Objective(preset="custom", weights={"accuracy": 3, "cost": 1})
    assert custom.resolved_weights == {"accuracy": 0.75, "cost": 0.25, "speed": 0.0, "safety": 0.0}
    with pytest.raises(ValueError, match="needs weights"):
        Objective(preset="custom")
    with pytest.raises(ValueError, match="only for preset='custom'"):
        Objective(preset="cost", weights={"cost": 1})
    with pytest.raises(ValueError, match="non-negative"):
        Objective(preset="custom", weights={"accuracy": -1, "cost": 2})
    with pytest.raises(ValueError, match="positive"):
        Objective(preset="custom", weights={"accuracy": 0})


def test_normalise_is_min_max_and_inverts_lower_is_better() -> None:
    assert normalise(0.8, (0.2, 1.0), "accuracy") == pytest.approx(0.75)
    assert normalise(200, (100, 500), "cost") == pytest.approx(0.75)
    assert normalise(7, (7, 7), "speed") == 1.0  # a tie separates nobody
    assert normalise(None, (0, 1), "accuracy") == 0.0  # missing scores worst
    assert normalise(3, None, "safety") == 0.0


def test_utility_matches_a_hand_computation() -> None:
    means = {
        "star": {"accuracy": 1.0, "cost": 1000.0, "speed": 10.0, "safety": 0.0},
        "mesh": {"accuracy": 0.5, "cost": 3000.0, "speed": 30.0, "safety": 2.0},
        "chain": {"accuracy": 0.75, "cost": 2000.0, "speed": 10.0, "safety": 1.0},
    }
    scores, bounds = utilities(means, Objective().resolved_weights)
    assert bounds["cost"] == (1000.0, 3000.0)
    assert scores["star"] == pytest.approx(1.0)
    assert scores["mesh"] == pytest.approx(0.0)
    # chain: 0.4*0.5 + 0.25*0.5 + 0.2*1 + 0.15*0.5
    assert scores["chain"] == pytest.approx(0.6)
    only_cost, _ = utilities(means, {"accuracy": 0, "cost": 1, "speed": 0, "safety": 0})
    assert only_cost == {"star": 1.0, "mesh": 0.0, "chain": 0.5}


def test_pareto_set_keeps_non_dominated_and_identical_points() -> None:
    points = {
        "star": (1.0, 5000.0),
        "chain": (0.6, 1000.0),
        "mesh": (0.6, 6000.0),  # dominated by star and chain
        "tree": (1.0, 5000.0),  # identical to star: both stay
        "debate": (None, 10.0),  # no data, not plotted
        "blackboard": (0.9, 5000.0),  # dominated by star (same tokens, lower accuracy)
    }
    assert pareto_set(points) == ["star", "chain", "tree"]


# --------------------------------------------------------------------------- #
# Successive halving
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("candidates", "replicates", "halving", "plan"),
    [
        (6, 1, True, [6]),
        (6, 2, True, [6, 3]),
        (6, 3, True, [6, 3, 2]),
        (6, 5, True, [6, 3, 2, 2, 2]),
        (5, 3, True, [5, 3, 2]),
        (3, 2, True, [3, 2]),
        (2, 3, True, [2, 2, 2]),
        (1, 3, True, [1, 1, 1]),
        (6, 3, False, [6, 6, 6]),
    ],
)
def test_halving_schedule(candidates: int, replicates: int, halving: bool, plan: list[int]) -> None:
    assert halving_schedule(candidates, replicates, halving=halving) == plan


def test_halving_schedule_rejects_empty_tournaments() -> None:
    with pytest.raises(ValueError):
        halving_schedule(0, 2)


def test_survivors_are_the_best_by_utility_with_stable_ties() -> None:
    order = ["star", "tree", "mesh", "chain"]
    scores = {"star": 0.2, "tree": 0.9, "mesh": 0.9, "chain": 0.5}
    assert survivors(scores, order, 2) == ["tree", "mesh"]
    assert survivors(scores, order, 3) == ["tree", "mesh", "chain"]


class FakeMission:
    def __init__(self, spec: Any, scorecard: MissionScorecard) -> None:
        self.mission_id = scorecard.mission_id
        self.spec = spec
        self.scorecard = scorecard
        self.state = "finished"
        self.error = None


class FakeBroker:
    """Validates with the real runner, then answers each mission with a synthetic scorecard."""

    def __init__(self, table: dict[str, dict[str, Any]]) -> None:
        self.runner = runner()
        self.table = table
        self.submitted: list[FakeMission] = []

    def submit(self, spec: Any) -> FakeMission:
        mission = FakeMission(spec, card(spec.topology, **self.table[spec.topology]))
        self.submitted.append(mission)
        return mission

    async def wait(self, mission_id: str) -> FakeMission:
        return next(m for m in self.submitted if m.mission_id == mission_id)

    def get(self, mission_id: str) -> FakeMission:
        return next(m for m in self.submitted if m.mission_id == mission_id)


SYNTHETIC = {
    "star": {"accuracy": 0.9, "tokens": 4000},
    "tree": {"accuracy": 0.8, "tokens": 3000},
    "mesh": {"accuracy": 0.3, "tokens": 9000},
    "chain": {"accuracy": 0.7, "tokens": 1000},
    "blackboard": {"accuracy": 0.2, "tokens": 8000},
    "debate": {"accuracy": 0.4, "tokens": 7000},
}


async def test_successive_halving_keeps_the_better_half_each_round() -> None:
    broker = FakeBroker(SYNTHETIC)
    tournaments = Tournaments(broker)
    record = tournaments.submit(
        TournamentSpec(team_id="finance.desk", seeds=3, objective=Objective(preset="accuracy"))
    )
    await tournaments.wait(record.tournament_id)
    assert record.state == "finished", record.error
    assert record.schedule == [6, 3, 2]
    assert [len(r.topologies) for r in record.rounds] == [6, 3, 2]
    # Accuracy-heavy utility: star, tree, chain beat the rest; then star and tree.
    assert record.rounds[0].advanced == ["star", "tree", "chain"]
    assert record.rounds[1].advanced == ["star", "tree"]
    assert {t: len(ids) for t, ids in record.mission_ids().items()} == {
        "star": 3,
        "tree": 3,
        "chain": 2,
        "mesh": 1,
        "blackboard": 1,
        "debate": 1,
    }
    assert len(broker.submitted) == 11 and record.missions_full_grid == 18
    analysis = record.analysis
    assert analysis is not None
    assert [r.topology for r in analysis.results[:3]] == ["star", "tree", "chain"]
    assert analysis.results[3].eliminated_after_round == 1
    assert analysis.results[2].eliminated_after_round == 2


async def test_halving_off_runs_the_full_grid() -> None:
    broker = FakeBroker(SYNTHETIC)
    tournaments = Tournaments(broker)
    record = tournaments.submit(
        TournamentSpec(team_id="finance.desk", seeds=2, successive_halving=False)
    )
    await tournaments.wait(record.tournament_id)
    assert len(broker.submitted) == 12 == record.missions_full_grid
    assert record.analysis is not None and record.analysis.friedman is not None
    assert record.analysis.friedman.n == 2 and len(record.analysis.friedman.topologies) == 6


async def test_a_tournament_whose_every_mission_fails_is_an_error() -> None:
    broker = FakeBroker({t: {"status": "error"} for t in SYNTHETIC})
    tournaments = Tournaments(broker)
    record = tournaments.submit(TournamentSpec(team_id="finance.desk", topologies=["star", "tree"]))
    await tournaments.wait(record.tournament_id)
    assert record.state == "error" and "every mission failed" in (record.error or "")


def test_spec_validation() -> None:
    spec = TournamentSpec(team_id="finance.desk", topologies=["mesh", "star"])
    assert spec.topologies == ["star", "mesh"]  # canonical order
    with pytest.raises(ValueError, match="must not repeat"):
        TournamentSpec(team_id="x", topologies=["star", "star"])
    with pytest.raises(ValueError):
        TournamentSpec(team_id="x", seeds=6)
    with pytest.raises(ValueError):
        TournamentSpec(team_id="x", topologies=[])
    with pytest.raises(ValueError, match="explicit model"):
        TournamentSpec(team_id="x", provider="gemini")


def test_submit_rejects_unusable_candidates() -> None:
    tournaments = Tournaments(FakeBroker(SYNTHETIC))
    with pytest.raises(Exception, match="routing_mode"):
        tournaments.submit(
            TournamentSpec(
                team_id="finance.desk", topologies=["star", "mesh"], routing_mode="deterministic"
            )
        )
    with pytest.raises(Exception, match="Unknown team"):
        tournaments.submit(TournamentSpec(team_id="nope"))


# --------------------------------------------------------------------------- #
# Significance
# --------------------------------------------------------------------------- #


def test_wilcoxon_exact_matches_scipy_without_ties() -> None:
    a = [0.9, 0.7, 0.8, 0.95, 0.6, 0.85]
    b = [0.5, 0.65, 0.9, 0.55, 0.2, 0.84]
    ours = wilcoxon_exact(a, b)
    theirs = sps.wilcoxon(a, b, method="exact")
    assert ours["p_value"] == pytest.approx(theirs.pvalue)
    assert ours["n"] == 6


def test_wilcoxon_exact_handles_ties_and_zero_differences() -> None:
    same = wilcoxon_exact([1, 1, 1], [1, 1, 1])
    assert same["n"] == 0 and same["p_value"] is None
    constant = wilcoxon_exact([2, 2, 2, 2, 2], [1, 1, 1, 1, 1])  # all |d| tie
    assert constant["p_value"] == pytest.approx(2 / 32) == constant["min_p"]
    assert constant["effect_size"] == 1.0


def per_rep(values: dict[str, list[float]]) -> dict[str, dict[int, float]]:
    return {t: dict(enumerate(v)) for t, v in values.items()}


def test_too_few_samples_are_reported_not_tested() -> None:
    one = top_two_test("star", "tree", per_rep({"star": [0.9], "tree": [0.1]}))
    assert one.p_value is None and not one.significant
    assert one.note.startswith("insufficient samples")
    blocks = friedman_test(
        ["star", "tree", "mesh"], per_rep({"star": [1], "tree": [0], "mesh": [0.5]})
    )
    assert blocks.p_value is None and blocks.note.startswith("insufficient samples")
    pair = friedman_test(["star", "tree"], per_rep({"star": [1, 1], "tree": [0, 0]}))
    assert pair.p_value is None and pair.note.startswith("not applicable")


def test_five_pairs_cannot_reach_alpha_and_say_so() -> None:
    test = top_two_test("star", "tree", per_rep({"star": [1.0] * 5, "tree": [0.5] * 5}))
    assert test.p_value == 0.0625 and test.min_p == 0.0625 and not test.significant
    assert "no exact test can reach alpha" in test.note


def test_six_consistent_pairs_are_significant() -> None:
    test = top_two_test("star", "tree", per_rep({"star": [1.0] * 6, "tree": [0.5] * 6}))
    assert test.p_value == 0.03125 and test.significant
    assert test.effect_size == 1.0 and test.effect_size_name == "rank-biserial r"


def test_friedman_statistic_matches_scipy_and_p_is_exact_when_small() -> None:
    rng = np.random.default_rng(3)
    matrix = rng.random((4, 3))
    ours = friedman_permutation(matrix)
    theirs = sps.friedmanchisquare(*matrix.T)
    assert ours["statistic"] == pytest.approx(theirs.statistic, abs=1e-4)
    assert ours["method"].startswith("exact permutation")
    # Brute-force the exact p over every within-block arrangement.
    ranks = np.vstack([sps.rankdata(r) for r in matrix])
    observed = sps.friedmanchisquare(*ranks.T).statistic
    count = total = 0
    for combo in itertools.product(itertools.permutations(range(3)), repeat=4):
        shuffled = np.vstack([ranks[i][list(p)] for i, p in enumerate(combo)])
        total += 1
        count += sps.friedmanchisquare(*shuffled.T).statistic >= observed - 1e-9
    assert ours["p_value"] == pytest.approx(count / total)
    assert ours["effect_size"] == pytest.approx(theirs.statistic / (4 * 2), abs=1e-4)


def test_friedman_uses_monte_carlo_when_large_and_is_deterministic() -> None:
    matrix = np.array([[6, 5, 4, 3, 2, 1]] * 3, dtype=float)
    first, second = friedman_permutation(matrix), friedman_permutation(matrix)
    assert first == second and first["method"].startswith("Monte Carlo")
    assert first["p_value"] < ALPHA and first["effect_size"] == 1.0


def test_friedman_reports_complete_ties_as_no_difference() -> None:
    test = friedman_test(
        ["star", "tree", "mesh"], per_rep({"star": [1, 1], "tree": [1, 1], "mesh": [1, 1]})
    )
    assert test.p_value is None and test.note.startswith("no difference")


def test_friedman_set_prefers_more_topologies_then_more_blocks() -> None:
    reps = {
        "star": {0: 1, 1: 1, 2: 1},
        "tree": {0: 1, 1: 1, 2: 1},
        "mesh": {0: 1, 1: 1},
        "chain": {0: 1},
    }
    assert friedman_set(["star", "tree", "mesh", "chain"], reps) == ["star", "tree", "mesh"]


# --------------------------------------------------------------------------- #
# Recommendation and the facts validator
# --------------------------------------------------------------------------- #


def test_non_significant_top_two_recommends_the_cheaper() -> None:
    observations = {
        "star": [obs("star", k, accuracy=1.0, tokens=6000) for k in range(2)],
        "chain": [obs("chain", k, accuracy=0.9, tokens=2000) for k in range(2)],
        "mesh": [obs("mesh", k, accuracy=0.2, tokens=9000) for k in range(2)],
    }
    analysis = analyse(observations, Objective(preset="accuracy"))
    rec = analysis.recommendation
    assert rec is not None
    assert rec.winner_by_utility == "star" and rec.runner_up == "chain"
    assert rec.topology == "chain" and rec.rule == "cheaper_of_top_two"
    assert "cheaper of the two: Chain" in rec.text and "not significant" in rec.text
    assert rec.facts["recommended"] == "chain"
    assert numbers_consistent(rec.text, rec.facts), unexplained_numbers(rec.text, rec.facts)


def test_winner_is_kept_when_it_is_also_cheaper() -> None:
    observations = {
        "chain": [obs("chain", k, accuracy=1.0, tokens=1000) for k in range(2)],
        "star": [obs("star", k, accuracy=0.9, tokens=5000) for k in range(2)],
    }
    rec = analyse(observations, Objective()).recommendation
    assert rec is not None and rec.topology == "chain" and rec.rule == "winner_also_cheaper"
    assert numbers_consistent(rec.text, rec.facts)


def test_significant_winner_is_recommended_even_if_dearer() -> None:
    observations = {
        "star": [obs("star", k, accuracy=1.0, tokens=6000) for k in range(6)],
        "chain": [obs("chain", k, accuracy=0.4, tokens=2000) for k in range(6)],
    }
    analysis = analyse(observations, Objective(preset="accuracy"))
    rec = analysis.recommendation
    assert analysis.top_two is not None and analysis.top_two.significant
    assert rec is not None and rec.topology == "star" and rec.rule == "significant"
    assert numbers_consistent(rec.text, rec.facts)


def test_single_replicate_says_insufficient_samples() -> None:
    observations = {
        "star": [obs("star", 0, accuracy=1.0, tokens=6000)],
        "chain": [obs("chain", 0, accuracy=0.5, tokens=2000)],
        "tree": [obs("tree", 0, accuracy=0.4, tokens=3000)],
    }
    analysis = analyse(observations, Objective(preset="accuracy"))
    assert analysis.top_two is not None and analysis.top_two.p_value is None
    assert analysis.friedman is not None and analysis.friedman.p_value is None
    rec = analysis.recommendation
    assert rec is not None and "insufficient samples" in rec.text
    assert numbers_consistent(rec.text, rec.facts)


def test_single_candidate_and_failures() -> None:
    lone = analyse({"star": [obs("star", 0)]}, Objective()).recommendation
    assert lone is not None and lone.rule == "only_candidate"
    failing = analyse(
        {
            "star": [obs("star", 0), obs("star", 1)],
            "tree": [obs("tree", 0, status="error"), obs("tree", 1, status="error")],
        },
        Objective(),
    )
    tree = next(r for r in failing.results if r.topology == "tree")
    assert tree.failures == 2 and tree.accuracy.mean == 0.0 and tree.tokens.n == 0
    assert tree.utility == 0.0 and tree.normalised["cost"] == 0.0


def test_usd_cost_falls_back_to_tokens_when_unpriced() -> None:
    observations = {
        "star": [obs("star", 0, cost_usd=None)],
        "tree": [obs("tree", 0, cost_usd=0.01)],
    }
    analysis = analyse(observations, Objective(cost_basis="usd"))
    assert analysis.cost_basis == "tokens" and analysis.cost_basis_note
    star = next(r for r in analysis.results if r.topology == "star")
    assert star.cost_usd is None
    priced = analyse(
        {"star": [obs("star", 0, cost_usd=0.02)], "tree": [obs("tree", 0, cost_usd=0.01)]},
        Objective(preset="cost", cost_basis="usd"),
    )
    assert priced.cost_basis == "usd" and priced.results[0].topology == "tree"


def test_number_validator_catches_numbers_not_in_the_facts() -> None:
    facts = {"a": 0.25, "b": [12345, {"c": 1.5e-05}], "flag": True, "name": "chain 7"}
    assert numbers_consistent("p = 0.25 with 12,345 tokens and p 1.5e-05", facts)
    assert unexplained_numbers("accuracy 0.26 over 7 runs", facts) == ["0.26", "7"]
    assert unexplained_numbers("effect -0.25", facts) == ["-0.25"]
    assert numbers_consistent("Wilcoxon signed-rank, top two, no digits", {})


# --------------------------------------------------------------------------- #
# A real mock tournament through the broker
# --------------------------------------------------------------------------- #


async def test_real_mock_tournament_through_the_broker(tmp_path: Path) -> None:
    db = tmp_path / "db.sqlite"
    broker = MissionBroker(runner(db))
    tournaments = Tournaments(broker, advisor=Advisor(db, TEAMS))
    spec = TournamentSpec(team_id="finance.desk", topologies=["star", "tree", "chain"], seeds=2)
    record = tournaments.submit(spec)
    assert record.advice_before is not None and record.advice_before["pick"] is None
    await tournaments.wait(record.tournament_id)
    assert record.state == "finished", record.error
    ids = [m for reps in record.mission_ids().values() for m in reps]
    assert len(ids) == 5 and set(ids) <= {m.mission_id for m in broker.list()}
    assert all(broker.get(m).state == "finished" for m in ids)
    analysis = record.analysis
    assert analysis is not None and analysis.recommendation is not None
    # Mock replies are scripted: chain is cheapest and as accurate as the others.
    assert analysis.results[0].topology == "chain"
    assert analysis.pareto == ["chain"]
    rec = analysis.recommendation
    assert numbers_consistent(rec.text, rec.facts), unexplained_numbers(rec.text, rec.facts)
    assert record.regret is not None and record.regret["note"]  # no history before the first
    # Missions are recorded, so the second tournament has history to be advised by.
    second = tournaments.submit(spec)
    assert second.advice_before is not None and second.advice_before["pick"] == "chain"
    await tournaments.wait(second.tournament_id)
    assert second.regret is not None and second.regret["regret"] == 0.0


async def test_replicates_use_consecutive_seeds_on_seeded_sandboxes() -> None:
    broker = MissionBroker(runner())
    tournaments = Tournaments(broker)
    record = tournaments.submit(
        TournamentSpec(team_id="security.red", topologies=["star", "chain"], seeds=2, seed=11)
    )
    await tournaments.wait(record.tournament_id)
    assert record.state == "finished", record.error
    seeds = {broker.get(m).spec.seed for ids in record.mission_ids().values() for m in ids}
    assert seeds == {11, 12} and [r.seed for r in record.rounds] == [11, 12]
    unseeded = tournaments.submit(TournamentSpec(team_id="finance.desk", topologies=["star"]))
    await tournaments.wait(unseeded.tournament_id)
    assert unseeded.base_seed is None and unseeded.rounds[1].seed is None


# --------------------------------------------------------------------------- #
# Advisor and regret
# --------------------------------------------------------------------------- #


def seed_history(db: Path, rows: list[dict[str, Any]]) -> None:
    ensure_schema(db)
    for i, original in enumerate(rows):
        row = dict(original)
        team = row.pop("team_id", None)
        scenario = row.pop("scenario", None)
        blocks = row.pop("blocks", 0)
        metrics: dict[str, Any] = {}
        if team:
            metrics = {"team_id": team, "policy_blocks": blocks}
        if scenario:
            metrics["app"] = scenario
        insert_record(
            db,
            BenchmarkRecord(
                run_id=uuid.uuid4().hex,
                timestamp_utc=f"2026-11-27T10:00:{i:02d}.000",
                domain=row.pop("domain", "finance"),
                topology=row.pop("topology"),
                routing_mode=row.pop("routing_mode", "llm"),
                adapter_type="native",
                iteration=1,
                duration_ms=row.pop("duration_ms", 100.0),
                total_tokens=row.pop("tokens", 1000),
                accuracy_score=row.pop("accuracy", 1.0),
                goal_achieved=row.pop("goal", True),
                domain_metrics=metrics,
                sweep_id="mission-x" if team else "sweep-1",
                provider=row.pop("provider", "mock"),
                model=row.pop("model", "mock"),
                status=row.pop("status", "ok"),
            ),
        )


def test_empty_history_says_not_enough_history(tmp_path: Path) -> None:
    assert load_history(tmp_path / "missing.sqlite") == []
    ensure_schema(tmp_path / "empty.sqlite")
    advice = Advisor(tmp_path / "empty.sqlite", TEAMS).advise("finance.desk")
    assert advice.pick is None and advice.confidence == 0.0
    assert advice.note == "not enough history" and advice.basis == "none"


def test_advisor_ranks_history_with_the_tournament_utility(tmp_path: Path) -> None:
    db = tmp_path / "h.sqlite"
    seed_history(
        db,
        [{"team_id": "finance.desk", "topology": "chain", "tokens": 1000} for _ in range(4)]
        + [{"team_id": "finance.desk", "topology": "star", "tokens": 5000} for _ in range(4)]
        + [{"team_id": "finance.desk", "topology": "mesh", "status": "error"}],
    )
    advice = Advisor(db, TEAMS).advise("finance.desk", candidates=["star", "chain", "mesh"])
    assert advice.basis == "team" and advice.total_runs == 9 and advice.pick == "chain"
    assert [r.topology for r in advice.ranking] == ["chain", "star", "mesh"]
    mesh = advice.ranking[2]
    assert mesh.runs == 1 and mesh.ok_runs == 0 and mesh.accuracy_mean == 0.0
    # confidence = agreement x n / (n + 4) x coverage; mesh has 1 run, but n is the
    # weaker of the top two (chain 4, star 4), so n = 4.
    assert advice.agreement == 1.0 and advice.sample_factor == 0.5 and advice.coverage == 1.0
    assert advice.confidence == 0.5


def test_confidence_grows_with_samples_and_coverage(tmp_path: Path) -> None:
    def confidence(runs: int, topologies: list[str]) -> float:
        db = tmp_path / f"c{runs}{len(topologies)}.sqlite"
        rows = []
        for t, tokens in zip(topologies, [1000, 3000, 5000], strict=False):
            rows += [{"team_id": "finance.desk", "topology": t, "tokens": tokens}] * runs
        seed_history(db, rows)
        return Advisor(db, TEAMS).advise("finance.desk").confidence

    assert confidence(2, ["chain", "star"]) < confidence(8, ["chain", "star"])
    assert confidence(8, ["chain", "star"]) < confidence(8, ["chain", "star", "tree"])


def test_noisy_history_lowers_agreement(tmp_path: Path) -> None:
    db = tmp_path / "noisy.sqlite"
    rows = []
    for acc_star, acc_chain in [(1.0, 0.0), (0.0, 1.0), (1.0, 0.0), (0.0, 1.0), (1.0, 0.9)]:
        rows.append({"team_id": "finance.desk", "topology": "star", "accuracy": acc_star})
        rows.append({"team_id": "finance.desk", "topology": "chain", "accuracy": acc_chain})
    seed_history(db, rows)
    advice = Advisor(db, TEAMS).advise("finance.desk", candidates=["star", "chain"])
    assert advice.agreement is not None and 0.0 < advice.agreement < 1.0


def test_advisor_scopes_scenario_then_team_then_domain(tmp_path: Path) -> None:
    db = tmp_path / "s.sqlite"
    seed_history(
        db,
        [
            {
                "team_id": "software.studio",
                "domain": "software",
                "topology": "star",
                "scenario": "todo",
            },
            {
                "team_id": "software.studio",
                "domain": "software",
                "topology": "tree",
                "scenario": "guestbook",
            },
            {"domain": "software", "topology": "mesh"},  # a benchmark sweep: no team
            {"domain": "finance", "topology": "chain", "provider": "ollama", "model": "qwen3:8b"},
        ],
    )
    advisor = Advisor(db, TEAMS)
    by_scenario = advisor.advise("software.studio", scenario="todo")
    assert by_scenario.basis == "team+scenario" and by_scenario.pick == "star"
    other = advisor.advise("software.studio", scenario="bank-ledger")
    assert other.basis == "team" and other.total_runs == 2
    sweep = advisor.advise("finance.desk")
    assert sweep.basis == "domain" and sweep.pick == "chain"
    assert sweep.dropped_criteria == ["safety"]  # sweeps never record policy blocks
    assert advisor.advise("finance.desk", provider="mock").pick is None
    assert advisor.advise("finance.desk", routing_mode="deterministic").pick is None
    with pytest.raises(KeyError):
        advisor.advise("nope")


def test_regret_is_the_utility_gap_to_the_winner() -> None:
    analysis = analyse(
        {
            "chain": [obs("chain", 0, tokens=1000)],
            "star": [obs("star", 0, tokens=3000)],
            "mesh": [obs("mesh", 0, tokens=5000)],
        },
        Objective(preset="cost"),
    )
    base = {"team_id": "finance.desk", "domain": "finance", "scenario": None}
    common = base | {"objective": "cost", "weights": {}, "basis": "team", "total_runs": 3}
    star = regret(Advice(**common, pick="star", confidence=0.4), analysis)
    winner = analysis.results[0]
    star_result = next(r for r in analysis.results if r.topology == "star")
    assert star["tournament_winner"] == "chain"
    assert star["regret"] == pytest.approx(winner.utility - star_result.utility)
    assert regret(Advice(**common, pick="chain").model_dump(), analysis)["regret"] == 0.0
    assert regret(Advice(**common), analysis)["note"] == "the Advisor had not enough history"
    assert "not among" in regret(Advice(**common, pick="debate"), analysis)["note"]


def test_advise_function_is_pure_over_rows() -> None:
    assert advise([], team_id="finance.desk", domain="finance").note == "not enough history"


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #


def client(tmp_path: Path, **kwargs: Any) -> TestClient:
    return TestClient(
        create_app(
            tmp_path / "db.sqlite",
            config_dir=ROOT / "configs",
            skills_dir=ROOT / "skills",
            teams_dir=ROOT / "teams",
            principles_dir=ROOT / "principles",
            mock_latency_ms=0,
            **kwargs,
        )
    )


def poll(c: TestClient, tid: str) -> dict[str, Any]:
    detail: dict[str, Any] = {}
    for _ in range(400):
        detail = c.get(f"/api/v2/tournaments/{tid}").json()
        if detail["state"] in ("finished", "error"):
            break
        asyncio.run(asyncio.sleep(0.02))
    return detail


def test_tournament_api(tmp_path: Path) -> None:
    with client(tmp_path) as c:
        body = {"team_id": "finance.desk", "topologies": ["star", "tree", "chain"], "seeds": 2}
        assert c.post("/api/v2/tournaments", json={"team_id": "nope"}).status_code == 400
        assert c.post("/api/v2/tournaments", json=body | {"seeds": 9}).status_code == 422
        paid = body | {"provider": "gemini", "model": "gemini-2.5-flash"}
        assert c.post("/api/v2/tournaments", json=paid).status_code == 403
        started = c.post("/api/v2/tournaments", json=body)
        assert started.status_code == 202
        tid = started.json()["tournament_id"]
        detail = poll(c, tid)
        assert detail["state"] == "finished", detail.get("error")
        assert detail["missions_done"] == detail["missions_planned"] == 5
        assert detail["progress"]["chain"]["status"] == "finalist"
        assert sum(p["status"] == "eliminated" for p in detail["progress"].values()) == 1
        mission_id = detail["mission_ids"]["chain"][0]
        assert c.get(f"/api/v2/missions/{mission_id}").json()["state"] == "finished"
        rec = detail["analysis"]["recommendation"]
        assert numbers_consistent(rec["text"], rec["facts"])
        assert detail["analysis"]["pareto"] and detail["analysis"]["top_two"]["test"] == "wilcoxon"
        listed = c.get("/api/v2/tournaments").json()
        assert listed[0]["tournament_id"] == tid and listed[0]["recommended"] == rec["topology"]
        assert c.get("/api/v2/tournaments/nope").status_code == 404

        advice = c.get("/api/v2/advisor", params={"team_id": "finance.desk"}).json()
        assert advice["pick"] == "chain" and advice["basis"] == "team"
        assert advice["total_runs"] == 5
        assert c.get("/api/v2/advisor", params={"team_id": "nope"}).status_code == 404
        assert (
            c.get(
                "/api/v2/advisor", params={"team_id": "finance.desk", "objective": "custom"}
            ).status_code
            == 400
        )
        assert (
            c.get(
                "/api/v2/advisor", params={"team_id": "finance.desk", "objective": "x"}
            ).status_code
            == 422
        )
        assert c.get("/api/v2/advisor").status_code == 422

        insight = c.get("/api/v2/insights").json()
        desk = next(t for t in insight["teams"] if t["team_id"] == "finance.desk")
        assert desk["runs"] == 5 and desk["models"] == ["mock/mock"]
        assert {r["topology"] for r in desk["topologies"]} == {"star", "tree", "chain"}
        assert desk["latest_tournament"]["tournament_id"] == tid
        assert desk["advisor"]["pick"] == "chain"
        red = next(t for t in insight["teams"] if t["team_id"] == "security.red")
        assert red["runs"] == 0 and red["advisor"]["note"] == "not enough history"


def test_tournament_api_read_only(tmp_path: Path) -> None:
    with client(tmp_path, read_only=True) as c:
        response = c.post("/api/v2/tournaments", json={"team_id": "finance.desk"})
        assert response.status_code == 403 and "read-only" in response.json()["detail"]
        assert c.get("/api/v2/tournaments").json() == []
        assert c.get("/api/v2/insights").json()["total_runs"] == 0


def test_paid_tournament_allowed_with_cloud_flag_reaches_validation(tmp_path: Path) -> None:
    with client(tmp_path, allow_cloud=True) as c:
        body = {"team_id": "nope", "provider": "gemini", "model": "gemini-2.5-flash"}
        assert c.post("/api/v2/tournaments", json=body).status_code == 400


def _keys(value: Any) -> Any:
    """Keys, recursively (the first list item stands for all), without values."""
    if isinstance(value, dict):
        return {k: _keys(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [_keys(value[0])] if value and isinstance(value[0], dict) else []
    return None


def test_tournament_fixture_matches_the_live_api_shape(tmp_path: Path) -> None:
    """The web tests run on web/src/lib/__fixtures__/tournament.json; keep it in step."""
    recorded = json.loads((ROOT / "web/src/lib/__fixtures__/tournament.json").read_text())
    with client(tmp_path) as c:
        body = {"team_id": "finance.desk", "topologies": ["star", "tree", "chain"], "seeds": 2}
        poll(c, c.post("/api/v2/tournaments", json=body).json()["tournament_id"])
        live = poll(c, c.post("/api/v2/tournaments", json=body).json()["tournament_id"])
    assert live.keys() == recorded.keys()
    for key in ("analysis", "regret", "progress", "rounds", "advice_before"):
        assert _keys(live[key]) == _keys(recorded[key]), key
    assert _keys(live["runs"]["chain"]) == _keys(recorded["runs"]["chain"])
