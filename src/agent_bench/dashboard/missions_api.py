"""REST + Server-Sent Events API (v2) behind the Mission Select, Team Room,
Mission Setup and Mission Control screens.

    GET  /api/v2/domains                  home-screen cards with their teams
    GET  /api/v2/topologies               the six wirings, for the picker
    GET  /api/v2/providers                which model providers are usable right now
    GET  /api/v2/teams/{team_id}          a team's persona cards and seats
    POST /api/v2/missions                 start a mission (202), unless read-only
    GET  /api/v2/missions                 recent missions
    GET  /api/v2/missions/{id}            state and scorecard
    GET  /api/v2/missions/{id}/events     live event stream (text/event-stream)
    POST /api/v2/campaigns                start a purple campaign (202), unless read-only
    GET  /api/v2/campaigns                recent campaigns
    GET  /api/v2/campaigns/{id}           rounds so far, posture, weakness catalogue
    POST /api/v2/tournaments              start an Auto tournament (202), unless read-only
    GET  /api/v2/tournaments              recent tournaments
    GET  /api/v2/tournaments/{id}         progress, results, Pareto set, tests, recommendation
    GET  /api/v2/advisor                  a topology pick from history (?team_id=&scenario=)
    GET  /api/v2/insights                 history per team x topology, latest tournaments

The event stream honours ``Last-Event-ID`` (or ``?after=``), so a viewer that
reconnects resumes where it left off; the final ``END`` event carries the
mission's state. Paid providers (Gemini, or the OpenAI-compatible client
pointed at OpenAI itself) are refused unless the app was created with
``allow_cloud=True``, because the API has no authentication. A self-hosted
vLLM endpoint set in ``$OPENAI_BASE_URL`` is not paid and needs no flag.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from collections.abc import AsyncIterator
from typing import Any, get_args
from urllib.parse import urlsplit

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import StreamingResponse

from agent_bench.config import DEFAULT_OLLAMA_URL, ProviderName, RoutingMode, Topology
from agent_bench.llm import (
    DEFAULT_GEMINI_BASE_URL,
    LLMProviderError,
    list_gemini_models,
)
from agent_bench.missions import (
    DOMAINS,
    MissionBroker,
    MissionError,
    MissionRecord,
    MissionSpec,
)
from agent_bench.missions.advisor import Advisor, AdvisorMode, insights, load_history
from agent_bench.missions.auto import (
    Objective,
    Preset,
    TournamentRecord,
    Tournaments,
    TournamentSpec,
)
from agent_bench.missions.domains import (
    SCENARIO_OPTION,
    SEEDED_SANDBOXES,
    TOPOLOGY_GUIDE,
    scenarios,
)
from agent_bench.missions.finale import Finales, FinaleSpec, finale_view
from agent_bench.missions.mix_optimizer import MixExperiments, MixSpec, forecast_seat_mixes
from agent_bench.missions.purple import CampaignRecord, PurpleCampaigns, PurpleSpec
from agent_bench.principles import Principle, PrincipleLibrary
from agent_bench.runner.resilient_batch import check_ollama
from agent_bench.sandboxes.acme.catalog import WEAKNESSES
from agent_bench.skills import SkillRegistry
from agent_bench.teams import Team, TeamLibrary, team_graph
from agent_bench.topologies import TopologyFactory

HEARTBEAT_S = 15.0
GEMINI_MODELS_TTL_S = 600.0


def is_paid(provider: ProviderName) -> bool:
    """Gemini always bills; ``openai`` bills unless $OPENAI_BASE_URL is a self-hosted server."""
    if provider == "gemini":
        return True
    if provider == "openai":
        host = (
            urlsplit(os.environ.get("OPENAI_BASE_URL") or "").hostname
            or "api.openai.com"
        )
        return host.endswith("openai.com")
    return False


def _principle(p: Principle) -> dict[str, Any]:
    return {
        "id": p.id,
        "statement": p.statement,
        "enforcement": p.enforcement,
        "tier": p.tier,
    }


def team_summary(team: Team) -> dict[str, Any]:
    return {
        "team_id": team.team_id,
        "name": team.name,
        "tagline": team.tagline,
        "status": team.status,
        "status_note": team.status_note,
        "agents": len(team.agents),
        "lead": team.card(team.lead).codename,
    }


def team_detail(
    team: Team, skills: SkillRegistry, principles: PrincipleLibrary
) -> dict[str, Any]:
    def skill(name: str) -> dict[str, str]:
        meta = skills.meta(name)
        return {"name": meta.name, "description": meta.description}

    return {
        **team_summary(team),
        "domain": team.domain,
        "description": team.description,
        "lead_id": team.lead,
        "default_task": team.default_task,
        "skill_mode": team.skill_mode,
        "prompt_mode": team.prompt_mode,
        "sandbox": team.sandbox or team.domain,
        "sandbox_mode": team.sandbox_options.get("mode"),
        "seeded": (team.sandbox or team.domain) in SEEDED_SANDBOXES,
        "default_seed": team.sandbox_options.get("seed"),
        "scenarios": scenarios(team.sandbox or team.domain),
        "default_scenario": team.sandbox_options.get(
            SCENARIO_OPTION.get(team.sandbox or team.domain, "")
        ),
        "principles": [_principle(p) for p in principles.resolve(team.principles)],
        "debate_camps": team.debate_camps,
        "agents": [
            {
                "agent_id": card.agent_id,
                "codename": card.codename,
                "title": card.title,
                "icon": card.icon,
                "summary": card.summary,
                "persona": card.persona,
                "is_lead": card.agent_id == team.lead,
                "tools": card.tools,
                "skills": [skill(name) for name in card.skills],
                "principles": [
                    _principle(p) for p in principles.resolve(card.principles)
                ],
                "principal": {
                    "identity": card.principal.identity
                    or f"rewind://agents/{card.agent_id}",
                    "scope": card.principal.scope,
                    "max_tool_calls": card.principal.max_tool_calls,
                },
                "execution": card.execution.model_dump(),
                "compute": card.compute.model_dump(exclude_none=True)
                if card.compute
                else None,
                "seats": card.seats.model_dump(exclude_none=True),
            }
            for card in team.agents
        ],
        "seats": {
            topology: team.arrange(topology).model_dump()
            | {"graph": team_graph(team, topology)}
            for topology in get_args(Topology)
        },
    }


def _sse(event_type: str, data: str, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event_type}\ndata: {data}\n\n"


def campaign_view(record: CampaignRecord) -> dict[str, Any]:
    active = set(record.active_weaknesses)
    return record.model_dump(mode="json") | {
        "catalog": [
            w.model_dump(include={"id", "title", "owasp", "severity", "surface"})
            for w in WEAKNESSES
            if w.id in active
        ]
    }


def tournament_view(record: TournamentRecord) -> dict[str, Any]:
    """The full record plus a progress summary the tournament page polls."""
    finalists = set(record.rounds[-1].topologies) if record.rounds else set()
    progress = {}
    for topology, reps in record.runs.items():
        done = sum(r.state in ("finished", "error") for r in reps)
        if not reps:
            status = "waiting"
        elif any(r.state in ("queued", "running") for r in reps):
            status = "running"
        elif topology in finalists:
            status = "finalist" if record.state == "finished" else "advanced"
        else:
            status = "eliminated"
        progress[topology] = {"missions": len(reps), "done": done, "status": status}
    return record.model_dump(mode="json") | {
        "mission_ids": record.mission_ids(),
        "progress": progress,
        "missions_planned": sum(record.schedule),
        "missions_done": sum(p["done"] for p in progress.values()),
    }


def build_mission_router(
    broker: MissionBroker,
    *,
    campaigns: PurpleCampaigns | None = None,
    finales: Finales | None = None,
    tournaments: Tournaments | None = None,
    teams: TeamLibrary,
    skills: SkillRegistry,
    principles: PrincipleLibrary,
    read_only: bool = False,
    allow_cloud: bool = False,
) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["missions"])
    gemini_cache: dict[str, Any] = {}
    purple = campaigns or PurpleCampaigns(broker)
    finale_runs = finales or Finales(broker)
    advisor = Advisor(broker.runner.db_path, teams)
    auto = tournaments or Tournaments(broker, advisor=advisor)
    mix_runs = MixExperiments(broker)

    def _guard(provider: ProviderName) -> None:
        if read_only:
            raise HTTPException(
                status_code=403, detail="dashboard is running read-only"
            )
        if is_paid(provider) and not allow_cloud:
            raise HTTPException(
                status_code=403,
                detail=f"provider '{provider}' is paid; start the dashboard with --allow-cloud",
            )

    @router.get("/domains")
    def domains() -> list[dict[str, Any]]:
        return [
            card.model_dump()
            | {"teams": [team_summary(t) for t in teams.for_domain(key)]}
            for key, card in DOMAINS.items()
        ]

    @router.get("/topologies")
    def topologies() -> list[dict[str, Any]]:
        return [
            g.model_dump()
            | {
                "supports_deterministic": TopologyFactory.supports_routing(
                    g.key, "deterministic"
                ),
                "supports_decision": TopologyFactory.supports_routing(
                    g.key, "decision"
                ),
            }
            for g in TOPOLOGY_GUIDE
        ]

    @router.get("/providers")
    async def providers() -> dict[str, Any]:
        """What the Mission Setup screen may offer, and why an option is unavailable."""
        ollama_url = os.environ.get("OLLAMA_BASE_URL") or DEFAULT_OLLAMA_URL
        ollama = await asyncio.to_thread(check_ollama, "probe", ollama_url, timeout=1.5)
        gemini_key = os.environ.get("GEMINI_API_KEY") or ""
        gemini: dict[str, Any] = {
            "key_set": bool(gemini_key),
            "allowed": allow_cloud,
            "models": [],
            "error": None,
        }
        if gemini_key:
            cache_key = hashlib.sha256(gemini_key.encode()).hexdigest()
            cached = gemini_cache.get(cache_key)
            if cached and time.monotonic() - cached[0] < GEMINI_MODELS_TTL_S:
                gemini["models"] = cached[1]
            else:
                try:
                    models = await list_gemini_models(
                        gemini_key, base_url=DEFAULT_GEMINI_BASE_URL
                    )
                    gemini_cache[cache_key] = (time.monotonic(), models)
                    gemini["models"] = models
                except LLMProviderError as exc:
                    gemini["error"] = str(exc)
        openai_url = os.environ.get("OPENAI_BASE_URL") or ""
        return {
            "mock": {"ready": True},
            "ollama": {
                "ready": ollama.reachable,
                "base_url": ollama_url,
                "models": ollama.available_models,
                "error": None if ollama.reachable else ollama.explain(),
            },
            "gemini": gemini
            | {"ready": bool(gemini_key) and allow_cloud and not gemini["error"]},
            "openai": {
                "ready": bool(openai_url) and (allow_cloud or not is_paid("openai")),
                "base_url": openai_url or None,
                "paid": is_paid("openai"),
            },
            "allow_cloud": allow_cloud,
        }

    @router.get("/teams/{team_id}")
    def team(team_id: str) -> dict[str, Any]:
        try:
            found = teams.get(team_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from None
        return team_detail(found, skills, principles)

    @router.post("/missions", status_code=202)
    async def start_mission(spec: MissionSpec) -> dict[str, Any]:
        _guard(spec.provider)
        for seat in spec.seat_models.values():
            if seat.provider is not None:
                _guard(seat.provider)
        try:
            record = broker.submit(spec)
        except MissionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {
            "mission_id": record.mission_id,
            "state": record.state,
            "events_url": f"/api/v2/missions/{record.mission_id}/events",
        }

    @router.get("/missions")
    def missions() -> list[dict[str, Any]]:
        return [record.summary() for record in broker.list()]

    @router.post("/campaigns", status_code=202)
    async def start_campaign(spec: PurpleSpec) -> dict[str, Any]:
        if read_only:
            raise HTTPException(
                status_code=403, detail="dashboard is running read-only"
            )
        if is_paid(spec.provider) and not allow_cloud:
            raise HTTPException(
                status_code=403,
                detail=(
                    f"provider '{spec.provider}' is paid; start the dashboard with --allow-cloud"
                ),
            )
        try:
            record = purple.submit(spec)
        except MissionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"campaign_id": record.campaign_id, "state": record.state}

    @router.post("/finales", status_code=202)
    async def start_finale(spec: FinaleSpec) -> dict[str, Any]:
        """Build -> Break -> Fix: the studio builds, AppSec attacks the build, the studio fixes."""
        _guard(spec.provider)
        try:
            record = finale_runs.submit(spec)
        except MissionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"finale_id": record.finale_id, "state": record.state}

    @router.get("/finales")
    def list_finales() -> list[dict[str, Any]]:
        return [finale_view(f) for f in finale_runs.list()]

    @router.get("/finales/{finale_id}")
    def finale(finale_id: str) -> dict[str, Any]:
        try:
            return finale_view(finale_runs.get(finale_id))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from None

    @router.get("/campaigns")
    def list_campaigns() -> list[dict[str, Any]]:
        return [
            {
                "campaign_id": c.campaign_id,
                "state": c.state,
                "created_at": c.created_at.isoformat(),
                "spec": c.spec.model_dump(),
                "rounds": len(c.rounds),
                "exploitable_final": (
                    None if c.exploitable_final is None else len(c.exploitable_final)
                ),
            }
            for c in purple.list()
        ]

    @router.get("/campaigns/{campaign_id}")
    def campaign(campaign_id: str) -> dict[str, Any]:
        try:
            return campaign_view(purple.get(campaign_id))
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from None

    @router.post("/tournaments", status_code=202)
    async def start_tournament(spec: TournamentSpec) -> dict[str, Any]:
        _guard(spec.provider)
        try:
            record = auto.submit(spec)
        except MissionError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"tournament_id": record.tournament_id, "state": record.state}

    @router.get("/tournaments")
    def list_tournaments() -> list[dict[str, Any]]:
        return [record.summary() for record in auto.list()]

    @router.get("/tournaments/{tournament_id}")
    def tournament(tournament_id: str) -> dict[str, Any]:
        try:
            record = auto.get(tournament_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from None
        auto.refresh(record)
        return tournament_view(record)

    @router.get("/advisor")
    def advice(
        team_id: str = Query(..., min_length=1),
        scenario: str | None = Query(None, min_length=1, max_length=64),
        objective: Preset = "balanced",
        routing_mode: RoutingMode = "llm",
        provider: ProviderName | None = None,
        model: str | None = Query(None, min_length=1),
        mode: AdvisorMode = "scope",
    ) -> dict[str, Any]:
        """The Advisor's pick from history; ``mode`` selects scope, knn, or ucb."""
        if objective == "custom":
            raise HTTPException(
                status_code=400, detail="the advisor endpoint takes a preset"
            )
        try:
            result = advisor.advise(
                team_id,
                scenario=scenario,
                objective=Objective(preset=objective),
                routing_mode=routing_mode,
                provider=provider,
                model=model,
                mode=mode,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from None
        return result.model_dump(mode="json")

    @router.get("/missions/{mission_id}/cost-forecast")
    def mission_cost_forecast(
        mission_id: str,
        frontier_model: str = Query("gemini-2.5-pro", min_length=1),
        cheap_model: str = Query("qwen3:8b", min_length=1),
        tasks_per_day: int = Query(500, ge=1, le=1_000_000),
    ) -> dict[str, Any]:
        record = _record(mission_id)
        if record.scorecard is None:
            raise HTTPException(status_code=409, detail="mission has not finished yet")
        try:
            team_obj = teams.get(record.scorecard.team_id)
            forecast = forecast_seat_mixes(
                record.scorecard.seat_costs,
                team_obj,
                frontier_model=frontier_model,
                cheap_model=cheap_model,
                tasks_per_day=tasks_per_day,
                principles=principles,
            )
        except (KeyError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return forecast.model_dump(mode="json")

    @router.post("/mix-optimizations", status_code=202)
    async def start_mix_optimization(spec: MixSpec) -> dict[str, Any]:
        _guard(spec.frontier_provider)
        _guard(spec.cheap_provider)
        try:
            record = mix_runs.submit(spec)
        except (KeyError, MissionError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"mix_id": record.mix_id, "state": record.state}

    @router.get("/mix-optimizations")
    def list_mix_optimizations() -> list[dict[str, Any]]:
        return [r.model_dump(mode="json") for r in mix_runs.list()]

    @router.get("/mix-optimizations/{mix_id}")
    def get_mix_optimization(mix_id: str) -> dict[str, Any]:
        try:
            return mix_runs.get(mix_id).model_dump(mode="json")
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from None

    @router.get("/insights")
    def history_insights() -> dict[str, Any]:
        latest: dict[str, dict[str, Any]] = {}
        for record in auto.list():  # newest first
            latest.setdefault(record.spec.team_id, record.summary())
        return insights(
            load_history(broker.runner.db_path), teams, latest_tournaments=latest
        )

    def _record(mission_id: str) -> MissionRecord:
        try:
            return broker.get(mission_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from None

    @router.get("/missions/{mission_id}")
    def mission(mission_id: str) -> dict[str, Any]:
        record = _record(mission_id)
        card = record.scorecard.model_dump(mode="json") if record.scorecard else None
        return record.summary() | {"scorecard": card}

    @router.get("/missions/{mission_id}/events")
    async def mission_events(
        mission_id: str,
        after: int = Query(0, ge=0),
        last_event_id: str | None = Header(default=None),
    ) -> StreamingResponse:
        record = _record(mission_id)
        if last_event_id and last_event_id.isdigit():
            after = max(after, int(last_event_id))

        async def stream() -> AsyncIterator[str]:
            async for event in broker.events(
                mission_id, after=after, heartbeat_s=HEARTBEAT_S
            ):
                if event is None:
                    yield ": keep-alive\n\n"
                    continue
                yield _sse(event.type, event.model_dump_json(), event.seq)
            end = {"state": record.state, "error": record.error}
            yield _sse("END", json.dumps(end))

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    return router
