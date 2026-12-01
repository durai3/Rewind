"""Tests for Step 1: Seat-Level Model Mix Optimizer, Cost Forecaster, and Learned Advisor (RQ5)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent_bench.config import SeatCompute
from agent_bench.dashboard import create_app
from agent_bench.missions.advisor import (
    HistoryRow,
    advise,
    evaluate_advisor_methods,
    extract_features,
)
from agent_bench.missions.auto import numbers_consistent
from agent_bench.missions.mix_optimizer import (
    MixSpec,
    MixTierResult,
    build_candidate_mixes,
    forecast_seat_mixes,
    identify_critical_seats,
    run_mix_search,
    select_optimal_mix,
)
from agent_bench.missions.runner import MissionError, MissionRunner, MissionSpec, SeatCost
from agent_bench.principles import PrincipleLibrary
from agent_bench.teams import TeamLibrary

ROOT = Path(__file__).resolve().parents[1]
TEAMS = TeamLibrary(ROOT / "teams")
PRINCIPLES = PrincipleLibrary(ROOT / "principles")


def test_identify_critical_seats_and_monthly_cost_forecast() -> None:
    trading = TEAMS.get("finance.trading")
    critical = identify_critical_seats(trading, PRINCIPLES)
    codenames = {trading.card(aid).codename for aid in critical}
    # CIO (lead) + RISK + COMPLIANCE must all be treated as critical governance seats
    assert {"CIO", "RISK", "COMPLIANCE"}.issubset(codenames)

    mixes = build_candidate_mixes(
        trading,
        frontier_provider="gemini",
        frontier_model="gemini-2.5-pro",
        cheap_provider="ollama",
        cheap_model="qwen3:8b",
        principles=PRINCIPLES,
    )
    assert len(mixes) == 4
    assert all(sc.primary_model == "gemini-2.5-pro" for sc in mixes["all_frontier"].values())
    assert sum(
        1 for sc in mixes["frontier_lead_only"].values() if sc.primary_model == "gemini-2.5-pro"
    ) == 1

    seat_usage = [
        SeatCost(
            agent_id=c.agent_id, model="gemini-2.5-pro", prompt_tokens=4000, completion_tokens=1000
        )
        for c in trading.agents
    ]
    forecast = forecast_seat_mixes(
        seat_usage,
        trading,
        frontier_model="gemini-2.5-pro",
        cheap_model="qwen3:8b",
        tasks_per_day=200,
        days_per_month=30,
        principles=PRINCIPLES,
    )
    assert forecast.monthly_runs == 6000
    by_tier = {r.tier: r for r in forecast.tiers}
    assert (
        by_tier["all_frontier"].monthly_usd
        > by_tier["frontier_lead_and_veto"].monthly_usd
        > by_tier["frontier_lead_only"].monthly_usd
        > by_tier["all_cheap"].monthly_usd
    )
    assert by_tier["frontier_lead_only"].savings_pct > 75.0
    assert numbers_consistent(forecast.summary, forecast.facts)


def test_select_optimal_mix_respects_accuracy_tolerance_and_p5_facts() -> None:
    rows = [
        MixTierResult(
            tier="all_frontier",
            replicates=3,
            seat_models={},
            accuracy_mean=0.90,
            cost_usd_mean=0.10,
            tokens_mean=20000,
            within_tolerance=True,
            monthly_usd=1500.0,
        ),
        MixTierResult(
            tier="frontier_lead_and_veto",
            replicates=3,
            seat_models={},
            accuracy_mean=0.88,
            cost_usd_mean=0.05,
            tokens_mean=19500,
            within_tolerance=True,
            monthly_usd=750.0,
        ),
        MixTierResult(
            tier="frontier_lead_only",
            replicates=3,
            seat_models={},
            accuracy_mean=0.86,
            cost_usd_mean=0.02,
            tokens_mean=19000,
            within_tolerance=True,
            monthly_usd=300.0,
        ),
        MixTierResult(
            tier="all_cheap",
            replicates=3,
            seat_models={},
            accuracy_mean=0.62,
            cost_usd_mean=0.005,
            tokens_mean=18000,
            within_tolerance=False,
            monthly_usd=75.0,
        ),
    ]
    winner, text, facts = select_optimal_mix(rows, accuracy_tolerance=0.05, tasks_per_day=500)
    assert winner == "frontier_lead_only"
    assert facts["monthly_savings_usd"] == 1200.0
    assert numbers_consistent(text, facts)


def test_mission_seat_models_and_empirical_mix_search(tmp_path: Path) -> None:
    runner = MissionRunner(
        teams=TEAMS,
        skills_dir=ROOT / "skills",
        principles_dir=ROOT / "principles",
        db_path=tmp_path / "mix.db",
    )
    red = TEAMS.get("security.red")
    with pytest.raises(MissionError, match="unknown seat"):
        runner.team_for(
            MissionSpec(
                team_id="security.red",
                topology="star",
                seat_models={
                    "NOT_AN_AGENT": SeatCompute(provider="mock", primary_model="qwen3:8b")
                },
            )
        )

    card = asyncio.run(
        runner.run(
            MissionSpec(
                team_id="security.red",
                topology="star",
                provider="mock",
                model="gemini-2.5-pro",
                seat_models={
                    c.agent_id: SeatCompute(
                        provider="mock",
                        primary_model="gemini-2.5-pro" if c.agent_id == red.lead else "qwen3:8b",
                    )
                    for c in red.agents
                },
                max_rounds=1,
            )
        )
    )
    assert card.status == "ok"
    assert {s.model for s in card.seat_costs} == {"gemini-2.5-pro", "qwen3:8b"}
    assert card.cost_usd is not None and card.cost_usd > 0

    report = asyncio.run(
        run_mix_search(
            runner,
            MixSpec(
                team_id="security.red",
                topology="chain",
                frontier_provider="mock",
                frontier_model="gemini-2.5-pro",
                cheap_provider="mock",
                cheap_model="qwen3:8b",
                tiers=["all_frontier", "frontier_lead_only", "all_cheap"],
                seeds=1,
                max_rounds=1,
            ),
        )
    )
    assert report.state == "finished"
    assert report.recommended_tier == "all_cheap"  # mock scores tie, so cheapest wins!
    assert numbers_consistent(report.recommendation_text, report.facts)


def test_learned_knn_and_ucb_advisor_cold_start_and_regret_evaluation() -> None:
    lookup = {t.team_id: t for t in TEAMS}
    feat = extract_features(
        domain="finance",
        team=TEAMS.get("finance.trading"),
        scenario="svb-2023-masked",
        provider="gemini",
        model="gemini-2.5-pro",
    )
    assert feat.domain_finance == 1.0
    assert feat.has_hard_governance == 1.0
    assert feat.model_tier == 1.0
    assert feat.task_complexity == 0.85

    # Build synthetic cross-team history where Tree dominates Finance & Debate dominates Security
    rows: list[HistoryRow] = []
    idx = 0
    for topo, fin_acc, sec_acc in [
        ("tree", 0.92, 0.55),
        ("star", 0.72, 0.70),
        ("debate", 0.65, 0.94),
        ("mesh", 0.60, 0.62),
    ]:
        for rep in range(4):
            idx += 1
            rows.append(
                HistoryRow(
                    run_id=f"fin-{idx}",
                    timestamp_utc=f"2026-11-28T00:00:{idx:02d}Z",
                    sweep_id="s1",
                    domain="finance",
                    team_id="finance.desk",
                    scenario="stress",
                    topology=topo,
                    routing_mode="llm",
                    provider="ollama",
                    model="qwen3:8b",
                    status="ok",
                    accuracy=fin_acc,
                    tokens=4000,
                    duration_ms=1000,
                    policy_blocks=0,
                    goal_achieved=fin_acc > 0.8,
                )
            )
            idx += 1
            rows.append(
                HistoryRow(
                    run_id=f"sec-{idx}",
                    timestamp_utc=f"2026-11-28T01:00:{idx:02d}Z",
                    sweep_id="s1",
                    domain="security",
                    team_id="security.red",
                    scenario="seed7",
                    topology=topo,
                    routing_mode="llm",
                    provider="ollama",
                    model="qwen3:8b",
                    status="ok",
                    accuracy=sec_acc,
                    tokens=4500,
                    duration_ms=1100,
                    policy_blocks=0,
                    goal_achieved=sec_acc > 0.8,
                )
            )

    # Cold-start finance team (finance.trading has 0 runs in rows, only finance.desk does!)
    knn_fin = advise(
        rows,
        team_id="finance.trading",
        domain="finance",
        team=TEAMS.get("finance.trading"),
        teams_lookup=lookup,
        scenario="svb-2023-masked",
        provider="ollama",
        model="qwen3:8b",
        mode="knn",
    )
    assert knn_fin.basis == "knn"
    assert knn_fin.pick == "tree"
    assert knn_fin.confidence > 0

    # UCB mode surfaces an untried candidate ("chain") with high optimistic exploration bonus
    ucb_sec = advise(
        rows,
        team_id="security.appsec",
        domain="security",
        team=TEAMS.get("security.appsec"),
        teams_lookup=lookup,
        provider="ollama",
        model="qwen3:8b",
        candidates=["star", "debate", "chain"],
        mode="ucb",
        objective=None,
    )
    assert ucb_sec.basis == "ucb"
    assert any(
        r.topology == "chain" and r.runs == 0 and (r.ucb_score or 0) > 0.5
        for r in ucb_sec.ranking
    )

    eval_table = evaluate_advisor_methods(rows, TEAMS)
    assert eval_table["knn"]["blocks"] == 2
    assert eval_table["knn"]["mean_regret"] is not None


def test_api_guards_paid_seat_overrides_and_serves_cost_forecast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    c_locked = TestClient(
        create_app(
            tmp_path / "locked.db",
            config_dir=ROOT / "configs",
            skills_dir=ROOT / "skills",
            teams_dir=ROOT / "teams",
            principles_dir=ROOT / "principles",
            mock_latency_ms=0,
            allow_cloud=False,
        )
    )
    red = TEAMS.get("security.red")
    # Attempting to sneak a paid Gemini seat inside a mock mission is blocked without --allow-cloud!
    res_blocked = c_locked.post(
        "/api/v2/missions",
        json={
            "team_id": "security.red",
            "topology": "star",
            "provider": "mock",
            "seat_models": {red.lead: {"provider": "gemini", "primary_model": "gemini-2.5-pro"}},
        },
    )
    assert res_blocked.status_code == 403

    # Start a mock mission, wait briefly, then fetch /cost-forecast & /advisor?mode=knn
    res_ok = c_locked.post(
        "/api/v2/missions",
        json={"team_id": "finance.desk", "topology": "star", "provider": "mock"},
    )
    assert res_ok.status_code == 202
    mid = res_ok.json()["mission_id"]
    for _ in range(50):
        detail = c_locked.get(f"/api/v2/missions/{mid}").json()
        if detail["state"] == "finished":
            break
    forecast = c_locked.get(f"/api/v2/missions/{mid}/cost-forecast?tasks_per_day=300").json()
    assert forecast["monthly_runs"] == 9000
    assert len(forecast["tiers"]) == 4

    knn = c_locked.get("/api/v2/advisor?team_id=finance.desk&provider=mock&mode=knn").json()
    assert knn["basis"] == "knn" and knn["pick"] == "star"
