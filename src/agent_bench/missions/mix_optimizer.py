"""Seat-level model mix optimizer and monthly production cost forecaster (§2.6, §17.3).

Enterprises rarely need a frontier model on every specialist seat. This module:

1. **Forecasts production spend** (``forecast_seat_mixes``) from any completed
   mission's per-seat token usage across four canonical seat-mix tiers
   (``all_frontier``, ``frontier_lead_and_veto``, ``frontier_lead_only``,
   ``all_cheap``), scaling to a monthly run volume (``tasks_per_day * days_per_month``).
2. **Empirically searches seat mixes** (``run_mix_search`` / ``MixExperiments``)
   across replicates and picks the cheapest mix whose mean accuracy stays within
   ``accuracy_tolerance`` of ``all_frontier``.

Every generated explanation is built strictly from a ``facts`` dictionary and
verified by ``numbers_consistent`` (Design Principle P5).
"""

from __future__ import annotations

import asyncio
import statistics
import uuid
from collections import OrderedDict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_bench.analytics.cost_model import resolve_pricing
from agent_bench.config import (
    PromptMode,
    ProviderName,
    RoutingMode,
    SeatCompute,
    SkillMode,
    Topology,
)
from agent_bench.missions.auto import numbers_consistent
from agent_bench.missions.broker import MissionBroker
from agent_bench.missions.domains import SEEDED_SANDBOXES
from agent_bench.missions.runner import MissionRunner, MissionScorecard, MissionSpec, SeatCost
from agent_bench.principles import PrincipleLibrary
from agent_bench.teams import Team

VETO_KEYWORDS = ("risk", "compliance", "auditor", "verifier", "reviewer", "warden", "sentinel")

MixTier = Literal[
    "all_frontier",
    "frontier_lead_and_veto",
    "frontier_lead_only",
    "all_cheap",
]
MIX_ORDER: tuple[MixTier, ...] = (
    "all_frontier",
    "frontier_lead_and_veto",
    "frontier_lead_only",
    "all_cheap",
)
MixState = Literal["queued", "running", "finished", "error"]


def identify_critical_seats(
    team: Team, principles: PrincipleLibrary | None = None
) -> list[str]:
    """Seats holding leadership, hard-veto, or final verification duties."""
    critical = [team.lead]
    for card in team.agents:
        if card.agent_id in critical:
            continue
        label = f"{card.codename} {card.title}".lower()
        has_veto_role = any(kw in label for kw in VETO_KEYWORDS)
        has_hard_rule = False
        if principles is not None and card.principles:
            has_hard_rule = any(
                p.enforcement == "hard" for p in principles.resolve(card.principles)
            )
        if has_veto_role or has_hard_rule:
            critical.append(card.agent_id)
    return critical


def build_candidate_mixes(
    team: Team,
    *,
    frontier_provider: ProviderName,
    frontier_model: str,
    cheap_provider: ProviderName,
    cheap_model: str,
    principles: PrincipleLibrary | None = None,
) -> dict[MixTier, dict[str, SeatCompute]]:
    """Map each canonical tier to per-seat ``SeatCompute`` assignments."""
    frontier_seat = SeatCompute(provider=frontier_provider, primary_model=frontier_model)
    cheap_seat = SeatCompute(provider=cheap_provider, primary_model=cheap_model)
    critical = set(identify_critical_seats(team, principles))
    ids = [c.agent_id for c in team.agents]

    return {
        "all_frontier": {aid: frontier_seat for aid in ids},
        "frontier_lead_and_veto": {
            aid: (frontier_seat if aid in critical else cheap_seat) for aid in ids
        },
        "frontier_lead_only": {
            aid: (frontier_seat if aid == team.lead else cheap_seat) for aid in ids
        },
        "all_cheap": {aid: cheap_seat for aid in ids},
    }


class MixForecastRow(BaseModel):
    tier: MixTier
    seat_models: dict[str, str]
    frontier_seats: int
    cheap_seats: int
    per_run_usd: float
    daily_usd: float
    monthly_usd: float
    monthly_savings_usd: float
    savings_pct: float


class CostForecast(BaseModel):
    team_id: str
    frontier_model: str
    cheap_model: str
    tasks_per_day: int
    days_per_month: int
    monthly_runs: int
    tiers: list[MixForecastRow]
    recommended_tier: MixTier
    summary: str
    facts: dict[str, Any]


def _price_tokens(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    _, (in_rate, out_rate), _ = resolve_pricing(model)
    return (prompt_tokens * in_rate + completion_tokens * out_rate) / 1_000_000


def forecast_seat_mixes(
    seat_usage: Sequence[SeatCost],
    team: Team,
    *,
    frontier_model: str = "gemini-2.5-pro",
    cheap_model: str = "qwen3:8b",
    tasks_per_day: int = 500,
    days_per_month: int = 30,
    principles: PrincipleLibrary | None = None,
) -> CostForecast:
    """Project per-run, daily and monthly USD bills across all 4 seat-mix tiers."""
    if tasks_per_day < 1 or days_per_month < 1:
        raise ValueError("tasks_per_day and days_per_month must be >= 1")
    usage_by_agent: dict[str, list[int]] = {c.agent_id: [0, 0] for c in team.agents}
    for row in seat_usage:
        bucket = usage_by_agent.setdefault(row.agent_id, [0, 0])
        bucket[0] += row.prompt_tokens
        bucket[1] += row.completion_tokens

    mixes = build_candidate_mixes(
        team,
        frontier_provider="gemini",
        frontier_model=frontier_model,
        cheap_provider="ollama",
        cheap_model=cheap_model,
        principles=principles,
    )
    monthly_runs = tasks_per_day * days_per_month

    per_run_by_tier: dict[MixTier, float] = {}
    for tier in MIX_ORDER:
        assignment = mixes[tier]
        per_run = sum(
            _price_tokens(
                assignment[aid].primary_model or frontier_model,
                toks[0],
                toks[1],
            )
            for aid, toks in usage_by_agent.items()
            if aid in assignment
        )
        per_run_by_tier[tier] = per_run

    baseline_monthly = per_run_by_tier["all_frontier"] * monthly_runs
    rows: list[MixForecastRow] = []
    for tier in MIX_ORDER:
        assignment = mixes[tier]
        models_map = {aid: (sc.primary_model or frontier_model) for aid, sc in assignment.items()}
        f_count = sum(1 for m in models_map.values() if m == frontier_model)
        c_count = len(models_map) - f_count
        per_run = round(per_run_by_tier[tier], 6)
        daily = round(per_run_by_tier[tier] * tasks_per_day, 2)
        monthly = round(per_run_by_tier[tier] * monthly_runs, 2)
        saved = round(max(0.0, baseline_monthly - per_run_by_tier[tier] * monthly_runs), 2)
        pct = round((saved / baseline_monthly * 100.0) if baseline_monthly > 0 else 0.0, 1)
        rows.append(
            MixForecastRow(
                tier=tier,
                seat_models=models_map,
                frontier_seats=f_count,
                cheap_seats=c_count,
                per_run_usd=per_run,
                daily_usd=daily,
                monthly_usd=monthly,
                monthly_savings_usd=saved,
                savings_pct=pct,
            )
        )

    lead_only = next(r for r in rows if r.tier == "frontier_lead_only")
    all_front = next(r for r in rows if r.tier == "all_frontier")
    facts: dict[str, Any] = {
        "tasks_per_day": tasks_per_day,
        "days_per_month": days_per_month,
        "monthly_runs": monthly_runs,
        "all_frontier_monthly_usd": all_front.monthly_usd,
        "lead_only_monthly_usd": lead_only.monthly_usd,
        "lead_only_monthly_savings_usd": lead_only.monthly_savings_usd,
        "lead_only_savings_pct": lead_only.savings_pct,
        "lead_only_frontier_seats": lead_only.frontier_seats,
        "lead_only_cheap_seats": lead_only.cheap_seats,
    }
    summary = (
        f"At {tasks_per_day} tasks/day over {days_per_month} days ({monthly_runs} runs/month), "
        f"keeping {lead_only.frontier_seats} Lead seat on the frontier tier and moving "
        f"{lead_only.cheap_seats} specialist seats to the local/light tier cuts projected spend "
        f"from ${all_front.monthly_usd:.2f}/month to ${lead_only.monthly_usd:.2f}/month, saving "
        f"${lead_only.monthly_savings_usd:.2f}/month ({lead_only.savings_pct:.1f}%)."
    )
    assert numbers_consistent(summary, facts)
    return CostForecast(
        team_id=team.team_id,
        frontier_model=frontier_model,
        cheap_model=cheap_model,
        tasks_per_day=tasks_per_day,
        days_per_month=days_per_month,
        monthly_runs=monthly_runs,
        tiers=rows,
        recommended_tier="frontier_lead_only",
        summary=summary,
        facts=facts,
    )


class MixSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    team_id: str = Field(min_length=1)
    topology: Topology = "star"
    routing_mode: RoutingMode = "llm"
    skill_mode: SkillMode | None = None
    prompt_mode: PromptMode | None = None
    frontier_provider: ProviderName = "mock"
    frontier_model: str = "gemini-2.5-pro"
    cheap_provider: ProviderName = "mock"
    cheap_model: str = "qwen3:8b"
    tiers: list[MixTier] = Field(default_factory=lambda: list(MIX_ORDER), min_length=1)
    seeds: int = Field(default=2, ge=1, le=6)
    seed: int | None = Field(default=7, ge=0, le=1_000_000)
    scenario: str | None = None
    task: str | None = Field(default=None, min_length=1, max_length=4000)
    max_rounds: int = Field(default=2, ge=1, le=6)
    accuracy_tolerance: float = Field(default=0.05, ge=0.0, le=0.5)
    tasks_per_day: int = Field(default=500, ge=1, le=1_000_000)


class MixTierResult(BaseModel):
    tier: MixTier
    replicates: int
    mission_ids: list[str] = Field(default_factory=list)
    seat_models: dict[str, str]
    accuracy_mean: float
    cost_usd_mean: float
    tokens_mean: float
    within_tolerance: bool
    monthly_usd: float


class MixReport(BaseModel):
    mix_id: str
    spec: MixSpec
    state: MixState = "queued"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None
    baseline_accuracy: float | None = None
    recommended_tier: MixTier | None = None
    results: list[MixTierResult] = Field(default_factory=list)
    recommendation_text: str = ""
    facts: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


def select_optimal_mix(
    results: Sequence[MixTierResult],
    *,
    accuracy_tolerance: float,
    tasks_per_day: int,
) -> tuple[MixTier, str, dict[str, Any]]:
    """Pick the lowest-cost tier within ``accuracy_tolerance`` of ``all_frontier``."""
    by_tier = {r.tier: r for r in results}
    ref = by_tier.get("all_frontier") or results[0]
    floor = round(ref.accuracy_mean - accuracy_tolerance, 6)
    eligible = [r for r in results if r.accuracy_mean + 1e-9 >= floor]
    winner = min(eligible, key=lambda r: (r.cost_usd_mean, -r.accuracy_mean))
    savings_monthly = round(max(0.0, ref.monthly_usd - winner.monthly_usd), 2)
    savings_pct = (
        round((ref.cost_usd_mean - winner.cost_usd_mean) / ref.cost_usd_mean * 100.0, 1)
        if ref.cost_usd_mean > 0
        else 0.0
    )
    tol_pct = round(accuracy_tolerance * 100.0, 1)
    ref_acc = round(ref.accuracy_mean, 4)
    win_acc = round(winner.accuracy_mean, 4)
    ref_mo = round(ref.monthly_usd, 2)
    win_mo = round(winner.monthly_usd, 2)
    facts: dict[str, Any] = {
        "baseline_accuracy": ref_acc,
        "winner_accuracy": win_acc,
        "accuracy_tolerance_pct": tol_pct,
        "tasks_per_day": tasks_per_day,
        "baseline_monthly_usd": ref_mo,
        "winner_monthly_usd": win_mo,
        "monthly_savings_usd": savings_monthly,
        "savings_pct": savings_pct,
        "recommended_tier": winner.tier,
    }
    if winner.tier == ref.tier:
        text = (
            f"Recommended mix: {winner.tier} (mean accuracy {win_acc}, "
            f"${win_mo}/month at {tasks_per_day} tasks/day). Cheaper mixes dropped "
            f"more than the {tol_pct}% accuracy tolerance."
        )
    else:
        text = (
            f"Recommended mix: {winner.tier} keeps accuracy at {win_acc} vs "
            f"{ref_acc} baseline (within {tol_pct}% tolerance) while cutting projected "
            f"spend at {tasks_per_day} tasks/day from ${ref_mo}/month to ${win_mo}/month, "
            f"saving ${savings_monthly}/month ({savings_pct}%)."
        )
    assert numbers_consistent(text, facts)
    return winner.tier, text, facts


async def run_mix_search(
    runner: MissionRunner,
    spec: MixSpec,
    *,
    broker: MissionBroker | None = None,
    mix_id: str | None = None,
) -> MixReport:
    """Execute every candidate tier in ``spec`` across ``spec.seeds`` replicates."""
    team = runner.teams.get(spec.team_id)
    kind = team.sandbox or team.domain
    seeded = kind in SEEDED_SANDBOXES
    base_seed = spec.seed if spec.seed is not None else (team.sandbox_options.get("seed") or 7)
    mixes = build_candidate_mixes(
        team,
        frontier_provider=spec.frontier_provider,
        frontier_model=spec.frontier_model,
        cheap_provider=spec.cheap_provider,
        cheap_model=spec.cheap_model,
        principles=runner.principles,
    )
    report = MixReport(mix_id=mix_id or uuid.uuid4().hex, spec=spec, state="running")
    cards_by_tier: dict[MixTier, list[MissionScorecard]] = {t: [] for t in spec.tiers}
    ids_by_tier: dict[MixTier, list[str]] = {t: [] for t in spec.tiers}

    for rep in range(spec.seeds):
        rep_seed = (int(base_seed) + rep) if seeded else None
        for tier in spec.tiers:
            assignment = mixes[tier]
            mspec = MissionSpec(
                team_id=spec.team_id,
                topology=spec.topology,
                routing_mode=spec.routing_mode,
                skill_mode=spec.skill_mode,
                prompt_mode=spec.prompt_mode,
                provider=spec.frontier_provider,
                model=spec.frontier_model,
                seat_models=assignment,
                seed=rep_seed,
                scenario=spec.scenario,
                task=spec.task,
                max_rounds=spec.max_rounds,
                tags={"mix_id": report.mix_id, "mix_tier": tier, "replicate": str(rep + 1)},
            )
            if broker is not None:
                rec = broker.submit(mspec)
                ids_by_tier[tier].append(rec.mission_id)
                finished = await broker.wait(rec.mission_id)
                if finished.scorecard is not None:
                    cards_by_tier[tier].append(finished.scorecard)
            else:
                card = await runner.run(mspec)
                ids_by_tier[tier].append(card.mission_id)
                cards_by_tier[tier].append(card)

    monthly_runs = spec.tasks_per_day * 30
    raw_results: list[MixTierResult] = []
    for tier in spec.tiers:
        cards = [c for c in cards_by_tier[tier] if c.status == "ok"]
        assignment = mixes[tier]
        models_map = {
            aid: (sc.primary_model or spec.frontier_model) for aid, sc in assignment.items()
        }
        acc = statistics.fmean((c.accuracy_score or 0.0) for c in cards) if cards else 0.0
        usd = statistics.fmean((c.cost_usd or 0.0) for c in cards) if cards else 0.0
        toks = statistics.fmean(c.total_tokens for c in cards) if cards else 0.0
        raw_results.append(
            MixTierResult(
                tier=tier,
                replicates=len(cards),
                mission_ids=ids_by_tier[tier],
                seat_models=models_map,
                accuracy_mean=round(acc, 4),
                cost_usd_mean=round(usd, 6),
                tokens_mean=round(toks, 1),
                within_tolerance=True,
                monthly_usd=round(usd * monthly_runs, 2),
            )
        )

    ref = next((r for r in raw_results if r.tier == "all_frontier"), raw_results[0])
    floor = round(ref.accuracy_mean - spec.accuracy_tolerance, 6)
    results = [
        r.model_copy(update={"within_tolerance": r.accuracy_mean + 1e-9 >= floor})
        for r in raw_results
    ]
    winner, text, facts = select_optimal_mix(
        results, accuracy_tolerance=spec.accuracy_tolerance, tasks_per_day=spec.tasks_per_day
    )
    return report.model_copy(
        update={
            "state": "finished",
            "finished_at": datetime.now(UTC),
            "baseline_accuracy": ref.accuracy_mean,
            "recommended_tier": winner,
            "results": results,
            "recommendation_text": text,
            "facts": facts,
        }
    )


class MixExperiments:
    """Background manager for seat-level model mix optimizations (/api/v2/mix-optimizations)."""

    def __init__(self, broker: MissionBroker, *, history: int = 50) -> None:
        self.broker = broker
        self.history = history
        self._records: OrderedDict[str, MixReport] = OrderedDict()
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def submit(self, spec: MixSpec) -> MixReport:
        self.broker.runner.teams.get(spec.team_id)  # KeyError on unknown team
        mix_id = uuid.uuid4().hex
        record = MixReport(mix_id=mix_id, spec=spec, state="queued")
        self._records[mix_id] = record
        while len(self._records) > self.history:
            oldest = next(iter(self._records))
            if self._records[oldest].state in ("finished", "error"):
                self._records.pop(oldest)
            else:
                break
        self._tasks[mix_id] = asyncio.create_task(self._execute(mix_id, spec))
        return record

    async def _execute(self, mix_id: str, spec: MixSpec) -> None:
        self._records[mix_id] = self._records[mix_id].model_copy(update={"state": "running"})
        try:
            done = await run_mix_search(
                self.broker.runner, spec, broker=self.broker, mix_id=mix_id
            )
            self._records[mix_id] = done
        except Exception as exc:
            self._records[mix_id] = self._records[mix_id].model_copy(
                update={
                    "state": "error",
                    "finished_at": datetime.now(UTC),
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )

    def get(self, mix_id: str) -> MixReport:
        try:
            return self._records[mix_id]
        except KeyError:
            raise KeyError(f"mix optimization '{mix_id}' not found") from None

    def list(self) -> list[MixReport]:
        return list(reversed(self._records.values()))

    async def wait(self, mix_id: str) -> MixReport:
        task = self._tasks.get(mix_id)
        if task is not None:
            await asyncio.shield(task)
        return self.get(mix_id)

    async def shutdown(self) -> None:
        running = [t for t in self._tasks.values() if not t.done()]
        for t in running:
            t.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)
