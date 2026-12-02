"""End-to-end tests for Phase 2: Intake, Gates 1-5, Pipelines A/B/C, Blueprint & Verified PR."""

from __future__ import annotations

import asyncio
import io
import subprocess
import time
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from agent_bench.dashboard import create_app
from agent_bench.delivery.blueprint import export_reference_blueprint_zip
from agent_bench.delivery.github_pr import (
    deliver_verified_pull_request,
    validate_branch_name,
)
from agent_bench.intake import (
    CustomerTask,
    CustomerWorkflow,
    GateNotApprovedError,
    GraderRule,
    GuardrailScope,
    default_tasks_for_spec,
    load_demo_preset,
    parse_diagram_image,
    parse_guided_form,
    parse_langgraph_repo,
    parse_langgraph_source,
    parse_plain_english,
    parse_sanitized_trace,
)
from agent_bench.missions.auto import numbers_consistent
from agent_bench.pipelines import run_workflow_pipeline

ROOT = Path(__file__).resolve().parents[1]

SAMPLE_ENGLISH = """
We run a central supervisor claims triage team:
- Claims Supervisor: Coordinates the desk and writes the final settlement memo using `submit_claim`.
- Policy Analyst: Looks up coverage limits with `lookup_policy`.
- Fraud Auditor: Screens suspicious claims for anomalies using `check_fraud_signals`.
- Medical Reviewer: Validates submitted invoices using `verify_invoice`.
"""

SAMPLE_LANGGRAPH = '''
from langgraph.graph import StateGraph, START, END
from langchain_core.tools import tool

@tool
def query_kb(topic: str) -> str:
    """Search the support knowledge base."""
    return "kb_hit"

@tool
def issue_ticket(summary: str) -> str:
    """Create an escalation ticket."""
    return "ticket_42"

def researcher(state):
    """Research customer issue using KB."""
    query_kb("billing")
    return state

def reviewer(state):
    """Compliance check before escalation."""
    return state

def lead_responder(state):
    """Lead supervisor that synthesises final response and files tickets."""
    issue_ticket("resolved")
    return state

builder = StateGraph(dict)
builder.add_node("researcher", researcher)
builder.add_node("reviewer", reviewer)
builder.add_node("lead_responder", lead_responder)
builder.add_edge(START, "researcher")
builder.add_edge("researcher", "reviewer")
builder.add_edge("reviewer", "lead_responder")
builder.add_edge("lead_responder", END)
graph = builder.compile()
'''


def test_all_four_intake_parsers_produce_valid_6topology_teams() -> None:
    s_eng = parse_plain_english(SAMPLE_ENGLISH, workflow_name="Claims Desk")
    assert s_eng.current_topology == "star"
    assert len(s_eng.agents) == 4
    assert {t.name for t in s_eng.tools} == {
        "submit_claim",
        "lookup_policy",
        "check_fraud_signals",
        "verify_invoice",
    }
    team = s_eng.to_team()
    for topo in ("star", "tree", "chain", "mesh", "blackboard", "debate"):
        assert len(team.arrange(topo).order) == 4  # type: ignore[arg-type]

    s_form = parse_guided_form(
        {
            "workflow_name": "KYC Team",
            "current_topology": "tree",
            "agents": [
                {
                    "agent_id": "LEAD",
                    "codename": "LEAD",
                    "title": "KYC Lead",
                    "persona": "Lead",
                    "is_lead": True,
                    "tools": [],
                },
                {
                    "agent_id": "SANCTIONS",
                    "codename": "SANC",
                    "title": "Sanctions",
                    "persona": "Check",
                    "tools": ["screen_entity"],
                },
                {
                    "agent_id": "RISK",
                    "codename": "RISK",
                    "title": "Risk Officer",
                    "persona": "Veto",
                    "is_veto": True,
                    "tools": ["screen_entity"],
                },
            ],
        }
    )
    assert s_form.lead_id == "LEAD" and len(s_form.tools) == 1

    s_trace = parse_sanitized_trace(
        {
            "spans": [
                {
                    "attributes": {
                        "agent_id": "TRIAGE",
                        "sender_id": "USER",
                        "tool_name": "fetch_order",
                    }
                },
                {
                    "attributes": {
                        "agent_id": "BILLING",
                        "sender_id": "TRIAGE",
                        "tool_name": "calc_refund",
                    }
                },
                {"attributes": {"agent_id": "SUPERVISOR_LEAD", "sender_id": "BILLING"}},
            ]
        },
        workflow_name="Support Trace",
    )
    assert s_trace.current_topology == "chain"
    assert s_trace.lead_id == "SUPERVISOR_LEAD"
    assert {t.name for t in s_trace.tools} == {"fetch_order", "calc_refund"}

    s_lg = parse_langgraph_source(SAMPLE_LANGGRAPH, workflow_name="Support LG")
    assert s_lg.current_topology == "chain"
    assert s_lg.lead_id == "lead_responder"
    assert {t.name for t in s_lg.tools} == {"query_kb", "issue_ticket"}


def test_gates_enforce_order_and_invalidate_when_edited() -> None:
    spec = parse_plain_english(SAMPLE_ENGLISH, workflow_name="Claims Desk")
    wf = CustomerWorkflow(team_spec=spec, tasks=default_tasks_for_spec(spec))

    with pytest.raises(GateNotApprovedError, match="Gate 1"):
        wf.approve_gate2()
    with pytest.raises(GateNotApprovedError, match="Gate 1"):
        wf.require_execution_gates()

    wf.approve_gate1()
    wf.approve_gate2()
    wf.approve_gate3()
    wf.require_execution_gates()  # passes!

    # Editing tasks invalidates Gate 2 and Gate 3 automatically
    wf.update_tasks(
        [
            CustomerTask(
                title="Updated task",
                prompt="Check policy 99",
                rules=[GraderRule(kind="required_keywords", values=["verified"])],
            )
        ]
    )
    assert wf.gate1_system.state == "approved"
    assert wf.gate2_tasks.state == "pending"
    assert wf.gate3_scope.state == "pending"
    with pytest.raises(GateNotApprovedError, match="Gate 2"):
        wf.require_execution_gates()


def test_pipelines_a_b_c_honest_baseline_and_blueprint_export(tmp_path: Path) -> None:
    spec = parse_plain_english(SAMPLE_ENGLISH, workflow_name="Claims Desk")
    tasks = default_tasks_for_spec(spec)

    # --- Pipeline B: Security & Contagion Audit on locked topology ---
    wf_b = CustomerWorkflow(
        team_spec=spec.model_copy(update={"current_prompt_mode": "shared_monolithic"}),
        tasks=tasks,
        scope=GuardrailScope(pipeline="security_audit", replicates=1, max_rounds=1),
    )
    wf_b.approve_gate1()
    wf_b.approve_gate2()
    wf_b.approve_gate3()
    asyncio.run(
        run_workflow_pipeline(
            wf_b,
            skills_dir=ROOT / "skills",
            principles_dir=ROOT / "principles",
            db_path=tmp_path / "b.db",
        )
    )
    assert wf_b.stage == "step6_gate4_patches"
    assert wf_b.optimizer_result is None  # Pipeline B never alters topology!
    assert len(wf_b.proposed_patches) >= 3

    # Gate 5 cannot be decided before Gate 4 in Pipeline B!
    with pytest.raises(GateNotApprovedError):
        wf_b.decide_gate5_change(approved=True)

    wf_b.decide_gate4_patches(approved_patch_ids=[p.patch_id for p in wf_b.proposed_patches])
    wf_b.recommendation = None
    from agent_bench.analytics.executive import build_executive_recommendation

    wf_b.recommendation = build_executive_recommendation(wf_b)
    assert wf_b.recommendation["recommended_topology"] == spec.current_topology
    assert wf_b.recommendation["recommended_prompt_mode"] == "isolated_scoped"
    assert numbers_consistent(wf_b.recommendation["narrative"], wf_b.recommendation["facts"])

    # Choosing 'No' at Gate 5 stops at report-only and blocks Blueprint export!
    wf_b.decide_gate5_change(approved=False)
    assert wf_b.stage == "completed_report_only"
    with pytest.raises(GateNotApprovedError, match="Gate 5"):
        export_reference_blueprint_zip(wf_b)

    # --- Pipeline A: Optimizer Track ---
    wf_a = CustomerWorkflow(
        team_spec=spec,
        tasks=tasks,
        scope=GuardrailScope(pipeline="optimizer", replicates=1, max_rounds=1),
    )
    wf_a.approve_gate1()
    wf_a.approve_gate2()
    wf_a.approve_gate3()
    asyncio.run(
        run_workflow_pipeline(
            wf_a,
            skills_dir=ROOT / "skills",
            principles_dir=ROOT / "principles",
            db_path=tmp_path / "a.db",
        )
    )
    assert wf_a.stage == "step7_gate5_verdict"
    assert wf_a.gate4_patches.state == "not_applicable"
    assert wf_a.recommendation is not None
    assert numbers_consistent(wf_a.recommendation["narrative"], wf_a.recommendation["facts"])

    wf_a.decide_gate5_change(approved=True)
    raw_zip = export_reference_blueprint_zip(wf_a)
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
        names = set(zf.namelist())
        assert {
            "README.md",
            "graph.py",
            "principles/hard_rules.yaml",
            "skills/workflow-playbook/SKILL.md",
            "docker-compose.yml",
            "reports/executive_report.html",
            "reports/benchmark_proof.json",
        }.issubset(names)
        # Generated LangGraph code parses back into the exact agent count!
        reparsed = parse_langgraph_source(zf.read("graph.py").decode("utf-8"))
        assert len(reparsed.agents) == len(spec.agents)


def test_langgraph_repo_pr_regression_bounce_back_and_verified_branch(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        validate_branch_name("-flag-injection")
    with pytest.raises(ValueError):
        validate_branch_name("bad..branch")

    repo = tmp_path / "customer-lg-repo"
    repo.mkdir()
    (repo / "graph.py").write_text(SAMPLE_LANGGRAPH, encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "init", "-b", "main"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "add", "graph.py"], check=True, capture_output=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.name=Dev",
            "-c",
            "user.email=dev@example.com",
            "commit",
            "-m",
            "Initial LangGraph workflow",
        ],
        check=True,
        capture_output=True,
    )
    original_source = (repo / "graph.py").read_text(encoding="utf-8")

    # Outside allowed_roots is rejected
    with pytest.raises(PermissionError):
        parse_langgraph_repo(repo, allowed_roots=[tmp_path / "other"])

    spec = parse_langgraph_repo(repo, allowed_roots=[tmp_path])
    wf = CustomerWorkflow(
        team_spec=spec,
        tasks=default_tasks_for_spec(spec),
        scope=GuardrailScope(pipeline="full_certification", replicates=1, max_rounds=1),
    )
    wf.approve_gate1()
    wf.approve_gate2()
    wf.approve_gate3()
    asyncio.run(
        run_workflow_pipeline(
            wf,
            skills_dir=ROOT / "skills",
            principles_dir=ROOT / "principles",
            db_path=tmp_path / "c.db",
        )
    )
    assert wf.stage == "step6_gate4_patches"
    wf.decide_gate4_patches(approved_patch_ids=[p.patch_id for p in wf.proposed_patches])
    from agent_bench.analytics.executive import build_executive_recommendation

    wf.recommendation = build_executive_recommendation(wf)
    wf.decide_gate5_change(approved=True)

    # 1. Simulate a regression failure -> must abort PR, delete branch, and bounce back to Step 7!
    failed = asyncio.run(
        deliver_verified_pull_request(
            wf,
            branch_name="rewind/fail-test",
            allowed_repo_roots=[tmp_path],
            skills_dir=ROOT / "skills",
            principles_dir=ROOT / "principles",
            accuracy_regression_override=0.0,
        )
    )
    assert failed["status"] == "aborted_regression_failed"
    assert wf.stage == "step7_gate5_verdict"
    assert wf.gate5_change.state == "pending"
    branches_after_fail = subprocess.run(
        ["git", "-C", str(repo), "branch", "--list", "rewind/fail-test"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert branches_after_fail == ""

    # 2. Re-approve Gate 5 and run real Regression Gate -> verifies & commits on isolated branch!
    wf.decide_gate5_change(approved=True)
    passed = asyncio.run(
        deliver_verified_pull_request(
            wf,
            branch_name="rewind/verified-opt",
            allowed_repo_roots=[tmp_path],
            skills_dir=ROOT / "skills",
            principles_dir=ROOT / "principles",
        )
    )
    assert passed["status"] == "branch_verified"
    assert passed["regression_passed"] is True
    assert wf.stage == "completed_delivered"
    # Main checkout was NEVER modified in place!
    assert (repo / "graph.py").read_text(encoding="utf-8") == original_source
    # Branch exists with commit & proof artifacts!
    branch_files = subprocess.run(
        ["git", "-C", str(repo), "ls-tree", "-r", "--name-only", "rewind/verified-opt"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    assert {"graph.py", ".rewind/hard_rules.yaml", ".rewind/benchmark_proof.json"}.issubset(
        set(branch_files)
    )


def test_workflows_http_api_and_security_guards(tmp_path: Path) -> None:
    c_ro = TestClient(
        create_app(
            tmp_path / "ro.db",
            config_dir=ROOT / "configs",
            skills_dir=ROOT / "skills",
            teams_dir=ROOT / "teams",
            principles_dir=ROOT / "principles",
            read_only=True,
        )
    )
    assert (
        c_ro.post(
            "/api/v2/workflows/intake",
            json={"source": "plain_english", "description": SAMPLE_ENGLISH},
        ).status_code
        == 403
    )

    app = create_app(
        tmp_path / "live.db",
        config_dir=ROOT / "configs",
        skills_dir=ROOT / "skills",
        teams_dir=ROOT / "teams",
        principles_dir=ROOT / "principles",
        mock_latency_ms=0,
    )
    with TestClient(app) as c:
        # Local filesystem repo_path is blocked by default when allowed_repo_roots is unset!
        assert (
            c.post(
                "/api/v2/workflows/intake",
                json={"source": "langgraph_code", "repo_path": str(tmp_path)},
            ).status_code
            == 403
        )

        # Full 8-step journey over HTTP
        created = c.post(
            "/api/v2/workflows/intake",
            json={
                "source": "plain_english",
                "workflow_name": "Claims Desk",
                "description": SAMPLE_ENGLISH,
            },
        )
        assert created.status_code == 201
        wid = created.json()["workflow_id"]

        # Launching before Gates 1-3 -> 409 Conflict
        assert c.post(f"/api/v2/workflows/{wid}/run").status_code == 409

        assert c.post(f"/api/v2/workflows/{wid}/gate1", json={}).status_code == 200
        assert c.post(f"/api/v2/workflows/{wid}/gate2", json={}).status_code == 200
        assert (
            c.put(
                f"/api/v2/workflows/{wid}/scope",
                json={"pipeline": "full_certification", "replicates": 1, "max_rounds": 1},
            ).status_code
            == 200
        )
        assert c.post(f"/api/v2/workflows/{wid}/gate3", json={}).status_code == 200

        assert c.post(f"/api/v2/workflows/{wid}/run").status_code == 202
        state: dict[str, Any] = {}
        for _ in range(300):
            state = c.get(f"/api/v2/workflows/{wid}").json()
            if state["stage"] != "running":
                break
            time.sleep(0.02)
        assert state["stage"] == "step6_gate4_patches"
        patch_ids = [p["patch_id"] for p in state["proposed_patches"]]
        after_g4 = c.post(
            f"/api/v2/workflows/{wid}/gate4", json={"approved_patch_ids": patch_ids}
        ).json()
        assert after_g4["stage"] == "step7_gate5_verdict"

        # Report HTML is available at Step 7 even before Gate 5!
        rep_html = c.get(f"/api/v2/workflows/{wid}/report.html")
        assert rep_html.status_code == 200 and "REWIND Executive Report" in rep_html.text

        after_g5 = c.post(f"/api/v2/workflows/{wid}/gate5", json={"approved": True}).json()
        assert after_g5["stage"] == "step8_ready"

        bp = c.get(f"/api/v2/workflows/{wid}/blueprint.zip")
        assert bp.status_code == 200 and bp.headers["content-type"] == "application/zip"


def test_diagram_image_intake_demo_presets_and_before_after_report_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import base64

    # 1. SVG diagram extraction & XXE safety rejection
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg"><text>Mesh Architecture</text>'
        "<text>Support Supervisor Lead</text><text>Billing Specialist</text>"
        "<text>Compliance Risk Reviewer</text></svg>"
    )
    svg_b64 = "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()
    spec_svg = parse_diagram_image(svg_b64, workflow_name="Support Diagram")
    assert spec_svg.intake_source == "diagram_image"
    assert spec_svg.current_topology == "mesh"
    assert len(spec_svg.agents) >= 3

    malicious_svg = '<!DOCTYPE svg [<!ENTITY xxe "boom">]><svg><text>&xxe;</text></svg>'
    bad_b64 = "data:image/svg+xml;base64," + base64.b64encode(malicious_svg.encode()).decode()
    with pytest.raises(ValueError, match="DOCTYPE"):
        parse_diagram_image(bad_b64)

    # 2. PNG fallback & Gemini cloud auto-default over HTTP
    fake_png = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    png_b64 = "data:image/png;base64," + base64.b64encode(fake_png).decode()
    monkeypatch.setenv("GEMINI_API_KEY", "test-enterprise-key")
    app = create_app(
        tmp_path / "demo.db",
        config_dir=ROOT / "configs",
        skills_dir=ROOT / "skills",
        teams_dir=ROOT / "teams",
        principles_dir=ROOT / "principles",
        allow_cloud=True,
        mock_latency_ms=0,
    )
    with TestClient(app) as c:
        fin = c.post(
            "/api/v2/workflows/intake",
            json={"source": "demo_preset", "demo_preset": "finance"},
        )
        assert fin.status_code == 201
        fin_data = fin.json()
        assert fin_data["team_spec"]["intake_source"] == "demo_preset"
        assert len(fin_data["team_spec"]["agents"]) == 6
        assert fin_data["scope"]["provider"] == "gemini"
        assert set(fin_data["topology_graphs"].keys()) == {
            "star",
            "tree",
            "chain",
            "mesh",
            "blackboard",
            "debate",
        }

        diag = c.post(
            "/api/v2/workflows/intake",
            json={
                "source": "diagram_image",
                "workflow_name": "Whiteboard Sketch",
                "image_data": png_b64,
                "caption": "Central supervisor with Research Analyst and Compliance Reviewer",
            },
        )
        assert diag.status_code == 201
        assert diag.json()["team_spec"]["intake_source"] == "diagram_image"

    # 3. Built-in Software demo full run -> verify progress telemetry, replay_hops & cost savings
    swe_spec, swe_tasks = load_demo_preset("software")
    wf_swe = CustomerWorkflow(
        team_spec=swe_spec,
        tasks=swe_tasks,
        scope=GuardrailScope(pipeline="optimizer", replicates=1, max_rounds=1),
    )
    wf_swe.approve_gate1()
    wf_swe.approve_gate2()
    wf_swe.approve_gate3()
    asyncio.run(
        run_workflow_pipeline(
            wf_swe,
            skills_dir=ROOT / "skills",
            principles_dir=ROOT / "principles",
            db_path=tmp_path / "swe.db",
        )
    )
    assert wf_swe.stage == "step7_gate5_verdict"
    assert wf_swe.progress_pct == 100 and len(wf_swe.progress_log) >= 4
    rec = wf_swe.recommendation
    assert rec is not None
    assert rec["initial_arrangement"]["topology"] == "mesh"
    assert rec["initial_arrangement"]["monthly_usd"] >= rec["recommended_arrangement"]["monthly_usd"]
    assert len(rec["replay_hops"]) >= 1
    assert numbers_consistent(rec["narrative"], rec["facts"])

