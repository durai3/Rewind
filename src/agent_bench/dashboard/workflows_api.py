"""REST API (/api/v2/workflows/*) for the 8-step human-gated B2B customer flow.

Endpoints:
    POST /api/v2/workflows/intake              Step 1: parse intake -> CustomerWorkflow
    GET  /api/v2/workflows                     List customer workflows
    GET  /api/v2/workflows/{id}                Full workflow state + topology preview
    PUT  /api/v2/workflows/{id}/team           Edit TeamSpec (resets Gate 1+)
    POST /api/v2/workflows/{id}/gate1          Approve Gate 1 ("Is this your system?")
    PUT  /api/v2/workflows/{id}/tasks          Edit Step-2 tasks + deterministic rules
    POST /api/v2/workflows/{id}/gate2          Approve Gate 2 ("Approve tasks + rules")
    PUT  /api/v2/workflows/{id}/scope          Edit Step-3 scope, budget & pipeline (A/B/C)
    POST /api/v2/workflows/{id}/gate3          Approve Gate 3 ("Approve scope + budget")
    POST /api/v2/workflows/{id}/run            Launch selected pipeline (requires Gates 1-3)
    POST /api/v2/workflows/{id}/gate4          Approve Gate 4 security patches (Pipelines B/C)
    POST /api/v2/workflows/{id}/gate5          Decide Gate 5 ("Approve change?" Yes/No)
    GET  /api/v2/workflows/{id}/report.html    Download standalone HTML report (Step 7+)
    GET  /api/v2/workflows/{id}/blueprint.zip  Step 8 Path 1: Reference Blueprint .zip
    POST /api/v2/workflows/{id}/pull-request   Step 8 Path 2: Verified branch + Regression Gate + PR
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import HTMLResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from agent_bench.analytics.executive import render_workflow_html_report
from agent_bench.config import ProviderName, Topology
from agent_bench.dashboard.missions_api import is_paid
from agent_bench.delivery.blueprint import export_reference_blueprint_zip
from agent_bench.delivery.github_pr import deliver_verified_pull_request
from agent_bench.intake.parsers import (
    DemoPresetId,
    default_tasks_for_spec,
    load_demo_preset,
    parse_diagram_image,
    parse_guided_form,
    parse_langgraph_repo,
    parse_langgraph_source,
    parse_plain_english,
    parse_sanitized_trace,
)
from agent_bench.intake.spec import (
    CustomerTask,
    CustomerWorkflow,
    GateNotApprovedError,
    GuardrailScope,
    IntakeSource,
    TeamSpec,
)
from agent_bench.missions.auto import ALL_TOPOLOGIES
from agent_bench.missions.broker import MissionBroker
from agent_bench.pipelines.orchestrator import WorkflowManager
from agent_bench.teams import team_graph

ALLOWED_REPO_ROOTS_ENV = "REWIND_ALLOWED_REPO_ROOTS"


class IntakeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source: IntakeSource = "plain_english"
    workflow_name: str = Field(default="Customer Agent System", min_length=1, max_length=120)
    domain: str = Field(default="custom", min_length=1, max_length=40)
    description: str | None = Field(default=None, max_length=12_000)
    image_data: str | None = Field(default=None, max_length=9_000_000)
    mime_type: str | None = Field(default=None, max_length=80)
    filename: str | None = Field(default=None, max_length=160)
    caption: str | None = Field(default=None, max_length=2_000)
    demo_preset: DemoPresetId | None = None
    guided_form: dict[str, Any] | None = None
    trace_json: dict[str, Any] | list[dict[str, Any]] | None = None
    source_code: str | None = Field(default=None, max_length=200_000)
    repo_path: str | None = Field(default=None, max_length=500)
    graph_file: str | None = Field(default=None, max_length=240)


class GateNoteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewer: str = Field(default="owner", min_length=1, max_length=80)
    notes: str = Field(default="", max_length=1000)


class TasksUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tasks: list[CustomerTask] = Field(min_length=1, max_length=20)


class Gate4Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approved_patch_ids: list[str] = Field(default_factory=list)
    reviewer: str = Field(default="owner", min_length=1, max_length=80)
    notes: str = Field(default="", max_length=1000)


class Gate5Request(BaseModel):
    model_config = ConfigDict(extra="forbid")

    approved: bool
    reviewer: str = Field(default="owner", min_length=1, max_length=80)
    notes: str = Field(default="", max_length=1000)


class PullRequestTrigger(BaseModel):
    model_config = ConfigDict(extra="forbid")

    branch_name: str | None = Field(default=None, max_length=80)
    open_remote_pr: bool = False


def _resolve_allowed_roots(
    explicit: Sequence[str | Path] | None,
) -> list[Path] | None:
    if explicit is not None:
        return [Path(p).resolve() for p in explicit]
    env_val = os.environ.get(ALLOWED_REPO_ROOTS_ENV, "").strip()
    if env_val:
        return [Path(p).resolve() for p in env_val.split(os.pathsep) if p.strip()]
    return None


def _safe_team_graph(team: Any, topology: Topology) -> dict[str, Any] | None:
    try:
        return team_graph(team, topology)
    except ValueError:
        return None


def workflow_view(wf: CustomerWorkflow) -> dict[str, Any]:
    team = wf.team_spec.to_team()
    preview_topo = (wf.recommendation or {}).get(
        "recommended_topology"
    ) or wf.team_spec.current_topology
    all_graphs = {
        topo: g for topo in ALL_TOPOLOGIES if (g := _safe_team_graph(team, topo)) is not None
    }
    fallback_graph = next(iter(all_graphs.values()), {"nodes": [], "edges": []})
    return wf.model_dump(mode="json") | {
        "graph_preview": all_graphs.get(preview_topo) or fallback_graph,
        "baseline_graph": all_graphs.get(wf.team_spec.current_topology) or fallback_graph,
        "topology_graphs": all_graphs,
    }


def build_workflow_router(
    broker: MissionBroker,
    *,
    workflows: WorkflowManager | None = None,
    read_only: bool = False,
    allow_cloud: bool = False,
    allowed_repo_roots: Sequence[str | Path] | None = None,
) -> APIRouter:
    router = APIRouter(prefix="/api/v2/workflows", tags=["workflows"])
    manager = workflows or WorkflowManager(
        broker, allowed_repo_roots=list(allowed_repo_roots) if allowed_repo_roots else None
    )

    def _require_writable() -> None:
        if read_only:
            raise HTTPException(status_code=403, detail="dashboard is running read-only")

    def _guard_provider(provider: ProviderName) -> None:
        _require_writable()
        if is_paid(provider) and not allow_cloud:
            raise HTTPException(
                status_code=403,
                detail=f"provider '{provider}' is paid; start the dashboard with --allow-cloud",
            )

    def _get(workflow_id: str) -> CustomerWorkflow:
        try:
            return manager.get(workflow_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from None

    @router.get("")
    def list_workflows() -> list[dict[str, Any]]:
        return [
            {
                "workflow_id": wf.workflow_id,
                "workflow_name": wf.team_spec.workflow_name,
                "intake_source": wf.team_spec.intake_source,
                "pipeline": wf.scope.pipeline,
                "stage": wf.stage,
                "agents": len(wf.team_spec.agents),
                "current_topology": wf.team_spec.current_topology,
                "recommended_topology": (wf.recommendation or {}).get("recommended_topology"),
                "created_at": wf.created_at.isoformat(),
                "updated_at": wf.updated_at.isoformat(),
            }
            for wf in manager.list()
        ]

    @router.post("/intake", status_code=201)
    def create_from_intake(req: IntakeRequest) -> dict[str, Any]:
        _require_writable()
        roots = _resolve_allowed_roots(allowed_repo_roots)
        preset_tasks: list[CustomerTask] | None = None
        try:
            if req.source == "plain_english":
                if not req.description:
                    raise ValueError("description is required for plain_english intake")
                spec = parse_plain_english(
                    req.description, workflow_name=req.workflow_name, domain=req.domain
                )
            elif req.source == "diagram_image":
                if not req.image_data:
                    raise ValueError("image_data is required for diagram_image intake")
                spec = parse_diagram_image(
                    req.image_data,
                    mime_type=req.mime_type,
                    workflow_name=req.workflow_name,
                    domain=req.domain,
                    caption=req.caption,
                    filename=req.filename,
                    use_vision_api=bool(allow_cloud and os.environ.get("GEMINI_API_KEY")),
                )
            elif req.source == "demo_preset":
                if not req.demo_preset:
                    raise ValueError("demo_preset ('finance' or 'software') is required")
                spec, preset_tasks = load_demo_preset(req.demo_preset)
            elif req.source == "guided_form":
                if not req.guided_form:
                    raise ValueError("guided_form payload is required")
                spec = parse_guided_form(
                    {"workflow_name": req.workflow_name, "domain": req.domain} | req.guided_form
                )
            elif req.source == "sanitized_trace":
                if not req.trace_json:
                    raise ValueError("trace_json is required for sanitized_trace intake")
                spec = parse_sanitized_trace(req.trace_json, workflow_name=req.workflow_name)
            elif req.source == "langgraph_code":
                if req.repo_path:
                    if roots is None:
                        raise PermissionError(
                            f"local repo_path requires ${ALLOWED_REPO_ROOTS_ENV}; "
                            "paste source_code directly instead"
                        )
                    spec = parse_langgraph_repo(
                        req.repo_path, graph_file=req.graph_file, allowed_roots=roots
                    )
                elif req.source_code:
                    spec = parse_langgraph_source(
                        req.source_code,
                        workflow_name=req.workflow_name,
                        graph_file=req.graph_file,
                    )
                else:
                    raise ValueError("langgraph_code requires source_code or repo_path")
            else:
                raise ValueError(f"unsupported intake source {req.source!r}")
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from None
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

        wf = manager.create(spec, tasks=preset_tasks or default_tasks_for_spec(spec))
        if allow_cloud and os.environ.get("GEMINI_API_KEY"):
            wf.scope = wf.scope.model_copy(
                update={"provider": "gemini", "model": "gemini-2.5-flash", "replicates": 1}
            )
        return workflow_view(wf)

    @router.get("/{workflow_id}")
    def get_workflow(workflow_id: str) -> dict[str, Any]:
        return workflow_view(_get(workflow_id))

    @router.put("/{workflow_id}/team")
    def update_team(workflow_id: str, spec: TeamSpec) -> dict[str, Any]:
        _require_writable()
        wf = _get(workflow_id)
        wf.update_team_spec(spec)
        return workflow_view(wf)

    @router.post("/{workflow_id}/gate1")
    def approve_gate1(workflow_id: str, body: GateNoteRequest) -> dict[str, Any]:
        _require_writable()
        wf = _get(workflow_id)
        wf.approve_gate1(reviewer=body.reviewer, notes=body.notes)
        return workflow_view(wf)

    @router.put("/{workflow_id}/tasks")
    def update_tasks(workflow_id: str, body: TasksUpdateRequest) -> dict[str, Any]:
        _require_writable()
        wf = _get(workflow_id)
        wf.update_tasks(body.tasks)
        return workflow_view(wf)

    @router.post("/{workflow_id}/gate2")
    def approve_gate2(workflow_id: str, body: GateNoteRequest) -> dict[str, Any]:
        _require_writable()
        wf = _get(workflow_id)
        try:
            wf.approve_gate2(reviewer=body.reviewer, notes=body.notes)
        except GateNotApprovedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return workflow_view(wf)

    @router.put("/{workflow_id}/scope")
    def update_scope(workflow_id: str, scope: GuardrailScope) -> dict[str, Any]:
        _require_writable()
        wf = _get(workflow_id)
        wf.update_scope(scope)
        return workflow_view(wf)

    @router.post("/{workflow_id}/gate3")
    def approve_gate3(workflow_id: str, body: GateNoteRequest) -> dict[str, Any]:
        _require_writable()
        wf = _get(workflow_id)
        try:
            wf.approve_gate3(reviewer=body.reviewer, notes=body.notes)
        except GateNotApprovedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return workflow_view(wf)

    @router.post("/{workflow_id}/run", status_code=202)
    async def run_pipeline(workflow_id: str) -> dict[str, Any]:
        wf = _get(workflow_id)
        _guard_provider(wf.scope.provider)
        try:
            launched = manager.launch(workflow_id)
        except GateNotApprovedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return workflow_view(launched)

    @router.post("/{workflow_id}/gate4")
    def approve_gate4(workflow_id: str, body: Gate4Request) -> dict[str, Any]:
        _require_writable()
        try:
            wf = manager.submit_gate4(
                workflow_id,
                approved_patch_ids=body.approved_patch_ids,
                reviewer=body.reviewer,
                notes=body.notes,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from None
        except (ValueError, GateNotApprovedError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return workflow_view(wf)

    @router.post("/{workflow_id}/gate5")
    def decide_gate5(workflow_id: str, body: Gate5Request) -> dict[str, Any]:
        _require_writable()
        try:
            wf = manager.submit_gate5(
                workflow_id,
                approved=body.approved,
                reviewer=body.reviewer,
                notes=body.notes,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc.args[0])) from None
        except GateNotApprovedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return workflow_view(wf)

    @router.get("/{workflow_id}/report.html")
    def download_html_report(workflow_id: str) -> HTMLResponse:
        wf = _get(workflow_id)
        if wf.recommendation is None and wf.baseline_summary is None:
            raise HTTPException(
                status_code=409, detail="run the pipeline first before downloading the report"
            )
        html_doc = render_workflow_html_report(wf)
        return HTMLResponse(
            content=html_doc,
            headers={
                "Content-Disposition": (
                    f'attachment; filename="rewind-report-{wf.workflow_id[:8]}.html"'
                )
            },
        )

    @router.get("/{workflow_id}/blueprint.zip")
    def download_blueprint_zip(workflow_id: str) -> Response:
        wf = _get(workflow_id)
        try:
            archive = export_reference_blueprint_zip(wf)
        except GateNotApprovedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return Response(
            content=archive,
            media_type="application/zip",
            headers={
                "Content-Disposition": (
                    f'attachment; filename="rewind-blueprint-{wf.workflow_id[:8]}.zip"'
                )
            },
        )

    @router.post("/{workflow_id}/pull-request")
    async def create_pull_request(workflow_id: str, body: PullRequestTrigger) -> dict[str, Any]:
        wf = _get(workflow_id)
        _guard_provider(wf.scope.provider)
        roots = _resolve_allowed_roots(allowed_repo_roots)
        if roots is None:
            raise HTTPException(
                status_code=403,
                detail=(
                    f"local git PR delivery requires ${ALLOWED_REPO_ROOTS_ENV}; "
                    "use Reference Blueprint (.zip) export instead"
                ),
            )
        runner = broker.runner
        try:
            result = await deliver_verified_pull_request(
                wf,
                branch_name=body.branch_name,
                open_remote_pr=body.open_remote_pr,
                allowed_repo_roots=roots,
                skills_dir=runner.skills.skills_dir,
                principles_dir=runner.principles.principles_dir,
                db_path=runner.db_path,
                ollama_url=runner.ollama_url,
                broker=broker,
            )
        except GateNotApprovedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from None
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"delivery": result, "workflow": workflow_view(wf)}

    return router
