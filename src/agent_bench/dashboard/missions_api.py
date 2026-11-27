"""REST + Server-Sent Events API (v2) behind the Mission Select, Team Room,
Mission Setup and Mission Control screens.

    GET  /api/v2/domains                  home-screen cards with their teams
    GET  /api/v2/topologies               the six wirings, for the picker
    GET  /api/v2/teams/{team_id}          a team's persona cards and seats
    POST /api/v2/missions                 start a mission (202), unless read-only
    GET  /api/v2/missions                 recent missions
    GET  /api/v2/missions/{id}            state and scorecard
    GET  /api/v2/missions/{id}/events     live event stream (text/event-stream)

The event stream honours ``Last-Event-ID`` (or ``?after=``), so a viewer that
reconnects resumes where it left off; the final ``END`` event carries the
mission's state. Paid cloud providers are refused unless the app was created
with ``allow_cloud=True``, because the API has no authentication.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any, get_args

from fastapi import APIRouter, Header, HTTPException, Query
from fastapi.responses import StreamingResponse

from agent_bench.config import Topology
from agent_bench.missions import (
    DOMAINS,
    MissionBroker,
    MissionError,
    MissionRecord,
    MissionSpec,
)
from agent_bench.missions.domains import TOPOLOGY_GUIDE
from agent_bench.principles import Principle, PrincipleLibrary
from agent_bench.skills import SkillRegistry
from agent_bench.teams import Team, TeamLibrary
from agent_bench.topologies import TopologyFactory

LOCAL_PROVIDERS = frozenset({"mock", "ollama"})
HEARTBEAT_S = 15.0


def _principle(p: Principle) -> dict[str, Any]:
    return {"id": p.id, "statement": p.statement, "enforcement": p.enforcement, "tier": p.tier}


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


def team_detail(team: Team, skills: SkillRegistry, principles: PrincipleLibrary) -> dict[str, Any]:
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
                "principles": [_principle(p) for p in principles.resolve(card.principles)],
                "principal": {
                    "identity": card.principal.identity or f"rewind://agents/{card.agent_id}",
                    "scope": card.principal.scope,
                    "max_tool_calls": card.principal.max_tool_calls,
                },
                "execution": card.execution.model_dump(),
                "compute": card.compute.model_dump(exclude_none=True) if card.compute else None,
                "seats": card.seats.model_dump(exclude_none=True),
            }
            for card in team.agents
        ],
        "seats": {
            topology: team.arrange(topology).model_dump() for topology in get_args(Topology)
        },
    }


def _sse(event_type: str, data: str, event_id: int | None = None) -> str:
    head = f"id: {event_id}\n" if event_id is not None else ""
    return f"{head}event: {event_type}\ndata: {data}\n\n"


def build_mission_router(
    broker: MissionBroker,
    *,
    teams: TeamLibrary,
    skills: SkillRegistry,
    principles: PrincipleLibrary,
    read_only: bool = False,
    allow_cloud: bool = False,
) -> APIRouter:
    router = APIRouter(prefix="/api/v2", tags=["missions"])

    @router.get("/domains")
    def domains() -> list[dict[str, Any]]:
        return [
            card.model_dump() | {"teams": [team_summary(t) for t in teams.for_domain(key)]}
            for key, card in DOMAINS.items()
        ]

    @router.get("/topologies")
    def topologies() -> list[dict[str, Any]]:
        return [
            g.model_dump()
            | {"supports_deterministic": TopologyFactory.supports_routing(g.key, "deterministic")}
            for g in TOPOLOGY_GUIDE
        ]

    @router.get("/teams/{team_id}")
    def team(team_id: str) -> dict[str, Any]:
        try:
            found = teams.get(team_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from None
        return team_detail(found, skills, principles)

    @router.post("/missions", status_code=202)
    async def start_mission(spec: MissionSpec) -> dict[str, Any]:
        if read_only:
            raise HTTPException(status_code=403, detail="dashboard is running read-only")
        if spec.provider not in LOCAL_PROVIDERS and not allow_cloud:
            raise HTTPException(
                status_code=403,
                detail=(
                    f"provider '{spec.provider}' is paid; start the dashboard with --allow-cloud"
                ),
            )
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
            async for event in broker.events(mission_id, after=after, heartbeat_s=HEARTBEAT_S):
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
