"""FastAPI app for the Flight Recorder dashboard: REST API plus the static UI.

The trigger endpoint and the v2 mission API run benchmarks (and, in the
software sandbox, execute pytest on generated code), and the API has no
authentication. Serve it on localhost, or pass ``read_only=True`` when
exposing it on a network. Missions are recorded in the same database as
benchmark runs, so they appear in ``/api/runs`` and can be replayed.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from agent_bench.analytics.trajectory import TrajectoryAnalyzer
from agent_bench.config import RoutingMode, Topology
from agent_bench.dashboard.missions_api import build_mission_router
from agent_bench.dashboard.queries import DashboardStore
from agent_bench.dashboard.workflows_api import build_workflow_router
from agent_bench.missions import MissionBroker, MissionRunner
from agent_bench.missions.advisor import Advisor
from agent_bench.missions.auto import Tournaments
from agent_bench.missions.finale import Finales
from agent_bench.missions.purple import PurpleCampaigns
from agent_bench.pipelines.orchestrator import WorkflowManager
from agent_bench.principles import PrincipleLibrary
from agent_bench.runner import BenchmarkRunner
from agent_bench.runner.scenarios import Domain
from agent_bench.skills import SkillRegistry
from agent_bench.teams import TeamLibrary
from agent_bench.topologies import TopologyFactory

STATIC_DIR = Path(__file__).parent / "static"
# The REWIND web app (built from web/ by `npm run build`) is served at "/"; the
# original Flight Recorder page stays available at "/recorder".
APP_DIR = STATIC_DIR / "app"

# The trigger is unauthenticated and has no model override, so it never runs
# paid cloud providers; use the CLI with --model for those.
TriggerProvider = Literal["mock", "ollama"]


class TriggerRequest(BaseModel):
    domain: Domain
    topology: Topology
    routing_mode: RoutingMode = "llm"
    provider: TriggerProvider = "mock"


def create_app(
    db_path: str | Path = "logs/telemetry_metrics.db",
    *,
    config_dir: str | Path = "configs",
    skills_dir: str | Path = "skills",
    max_rounds: int = 2,
    read_only: bool = False,
    teams_dir: str | Path = "teams",
    principles_dir: str | Path = "principles",
    allow_cloud: bool = False,
    mock_latency_ms: float = 150.0,
    allowed_repo_roots: list[str | Path] | None = None,
) -> FastAPI:
    """``mock_latency_ms`` paces mock missions so Mission Control has something to watch."""
    store = DashboardStore(db_path)
    trigger_lock = (
        asyncio.Lock()
    )  # sandboxes are heavy; run live benchmarks one at a time
    teams = TeamLibrary(teams_dir)
    broker = MissionBroker(
        MissionRunner(
            teams=teams,
            skills_dir=skills_dir,
            principles_dir=principles_dir,
            db_path=store.db_path,
            mock_latency_ms=mock_latency_ms,
        )
    )

    campaigns = PurpleCampaigns(broker)
    finales = Finales(broker)
    tournaments = Tournaments(broker, advisor=Advisor(store.db_path, teams))
    workflows = WorkflowManager(broker, allowed_repo_roots=allowed_repo_roots)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        yield
        await workflows.shutdown()
        await campaigns.shutdown()
        await finales.shutdown()
        await tournaments.shutdown()
        await broker.shutdown()

    app = FastAPI(title="REWIND Flight Recorder", version="0.2.0", lifespan=lifespan)
    app.state.store = store
    app.state.broker = broker
    app.state.workflows = workflows
    app.include_router(
        build_mission_router(
            broker,
            campaigns=campaigns,
            finales=finales,
            tournaments=tournaments,
            teams=teams,
            skills=SkillRegistry(skills_dir),
            principles=PrincipleLibrary(principles_dir),
            read_only=read_only,
            allow_cloud=allow_cloud,
        )
    )
    app.include_router(
        build_workflow_router(
            broker,
            workflows=workflows,
            read_only=read_only,
            allow_cloud=allow_cloud,
            allowed_repo_roots=allowed_repo_roots,
        )
    )

    @app.get("/", include_in_schema=False)
    def index() -> FileResponse:
        built = APP_DIR / "index.html"
        return FileResponse(built if built.is_file() else STATIC_DIR / "index.html")

    @app.get("/recorder", include_in_schema=False)
    def recorder() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "db_path": str(store.db_path),
            "db_exists": store.db_path.is_file(),
            "read_only": read_only,
        }

    @app.get("/api/runs")
    def list_runs(
        domain: Domain | None = None,
        topology: Topology | None = None,
        routing_mode: RoutingMode | None = None,
        limit: int = Query(500, ge=1, le=5000),
    ) -> list[dict[str, Any]]:
        return store.list_runs(
            domain=domain, topology=topology, routing_mode=routing_mode, limit=limit
        )

    @app.get("/api/summary")
    def summary() -> dict[str, Any]:
        return store.summary()

    @app.get("/api/runs/{run_id}/replay")
    def replay(run_id: str) -> dict[str, Any]:
        result = store.replay(run_id)
        if result is None:
            raise HTTPException(status_code=404, detail=f"run '{run_id}' not found")
        return result

    @app.get("/api/runs/{run_id}/trajectory")
    def trajectory(run_id: str) -> dict[str, Any]:
        """Efficiency score, redundancy rate, detected loops and error attribution."""
        try:
            report = TrajectoryAnalyzer(store.db_path).analyze(run_id)
        except (LookupError, FileNotFoundError):
            raise HTTPException(
                status_code=404, detail=f"run '{run_id}' not found"
            ) from None
        return report.model_dump()

    @app.post("/api/runs/trigger")
    async def trigger(request: TriggerRequest) -> dict[str, Any]:
        if read_only:
            raise HTTPException(
                status_code=403, detail="dashboard is running read-only"
            )
        if not TopologyFactory.supports_routing(request.topology, request.routing_mode):
            raise HTTPException(
                status_code=400,
                detail=f"{request.topology} does not support routing_mode='{request.routing_mode}'",
            )
        runner = BenchmarkRunner(
            [request.domain],
            [request.topology],
            [request.routing_mode],
            provider=request.provider,
            db_path=store.db_path,
            config_dir=config_dir,
            skills_dir=skills_dir,
            max_rounds=max_rounds,
        )
        async with trigger_lock:
            [record] = await runner.run()
        return {
            "run_id": record.run_id,
            "status": record.status,
            "error": record.error,
            "summary": record.model_dump(exclude={"artifacts"}),
        }

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
