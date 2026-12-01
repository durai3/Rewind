"""Step 8 Path 2: Verified Git Branch, CI Regression Gate, and GitHub Pull Request.

Safety invariants:
1. Requires Gate 5 ("Approve the change?") == ``approved`` and a connected git repo.
2. Validates branch names strictly (``^[A-Za-z0-9][A-Za-z0-9._/-]{1,80}$``, no ``..``)
   and runs all git/gh commands with ``shell=False``.
3. Never edits the user's checked-out working tree in place: writes to a temporary
   ``git worktree``, AST-validates the written file, and re-runs the customer's
   Step-2 task suite (the **Regression Gate**).
4. If the refactored branch fails to meet or beat the baseline, removes the
   worktree & candidate branch, resets Gate 5 to ``pending`` (bouncing back to
   Step 7 per the Master Plan), and refuses to open a PR.
"""

from __future__ import annotations

import re
import shutil
import statistics
import subprocess
import tempfile
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent_bench.analytics.executive import build_executive_recommendation
from agent_bench.config import DEFAULT_OLLAMA_URL, PromptMode, RoutingMode, Topology
from agent_bench.delivery.blueprint import (
    build_blueprint_files,
    generate_langgraph_code,
)
from agent_bench.intake.parsers import parse_langgraph_source
from agent_bench.intake.spec import CustomerWorkflow, GateApproval, GateNotApprovedError
from agent_bench.missions.broker import MissionBroker
from agent_bench.pipelines.orchestrator import execute_customer_mission
from agent_bench.pipelines.security_audit import apply_patches_to_specs

_SAFE_BRANCH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{1,80}$")


def validate_branch_name(branch: str) -> str:
    b = branch.strip()
    if not _SAFE_BRANCH.match(b) or ".." in b or b.endswith("/") or b.endswith(".lock"):
        raise ValueError(f"unsafe or invalid git branch name {branch!r}")
    return b


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repo), "--no-pager", *args],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )


async def deliver_verified_pull_request(
    workflow: CustomerWorkflow,
    *,
    branch_name: str | None = None,
    open_remote_pr: bool = False,
    allowed_repo_roots: Sequence[str | Path] | None = None,
    skills_dir: str | Path = "skills",
    principles_dir: str | Path = "principles",
    db_path: str | Path | None = None,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    broker: MissionBroker | None = None,
    accuracy_regression_override: float | None = None,
) -> dict[str, Any]:
    """Write refactored graph to a branch, run the Regression Gate, and commit / open PR."""
    if workflow.gate5_change.state != "approved":
        raise GateNotApprovedError(
            "Gate 5 ('Approve recommended change?') must be approved before creating a PR"
        )
    if not workflow.team_spec.repo_path:
        raise ValueError(
            "TeamSpec has no connected repo_path; use Reference Blueprint Export instead"
        )

    repo = Path(workflow.team_spec.repo_path).resolve()
    if allowed_repo_roots is not None:
        resolved_roots = [Path(r).resolve() for r in allowed_repo_roots]
        if not any(repo == ar or ar in repo.parents for ar in resolved_roots):
            raise PermissionError(f"repo_path '{repo}' is outside allowed repository roots")
    if not (repo / ".git").exists():
        raise ValueError(f"'{repo}' is not a git repository")

    branch = validate_branch_name(branch_name or f"rewind/optimize-{workflow.workflow_id[:8]}")
    rec = workflow.recommendation or build_executive_recommendation(workflow)
    rec_topo: Topology = rec["recommended_topology"]
    rec_routing: RoutingMode = rec["recommended_routing"]
    rec_prompt: PromptMode = rec["recommended_prompt_mode"]
    approved = workflow.approved_patches()

    h_spec, h_scope, final_prompt, edge_fw = apply_patches_to_specs(
        workflow.team_spec,
        workflow.scope,
        approved,
        prompt_mode=rec_prompt,
    )
    graph_rel = workflow.team_spec.graph_file or "graph.py"
    target_rel = Path(graph_rel)
    if target_rel.is_absolute() or ".." in target_rel.parts:
        raise ValueError(f"unsafe graph_file relative path {graph_rel!r}")

    tmp_worktree = Path(tempfile.mkdtemp(prefix="rewind-wt-"))
    worktree_created = False
    try:
        # Remove stale candidate branch if a previous dry-run left one
        subprocess.run(
            ["git", "-C", str(repo), "branch", "-D", branch],
            capture_output=True,
            text=True,
            timeout=15,
        )
        _git(repo, "worktree", "add", "-b", branch, str(tmp_worktree), "HEAD")
        worktree_created = True

        out_graph = (tmp_worktree / target_rel).resolve()
        if tmp_worktree.resolve() not in out_graph.parents:
            raise ValueError("graph_file escapes repository worktree")
        out_graph.parent.mkdir(parents=True, exist_ok=True)

        # Write refactored LangGraph code + REWIND policy & telemetry proof artifacts
        code = generate_langgraph_code(
            h_spec,
            topology=rec_topo,
            routing_mode=rec_routing,
            prompt_mode=final_prompt,
            edge_firewall=edge_fw,
        )
        out_graph.write_text(code, encoding="utf-8")

        bp_files = build_blueprint_files(workflow)
        rewind_dir = tmp_worktree / ".rewind"
        rewind_dir.mkdir(exist_ok=True)
        (rewind_dir / "hard_rules.yaml").write_text(
            bp_files["principles/hard_rules.yaml"], encoding="utf-8"
        )
        (rewind_dir / "benchmark_proof.json").write_text(
            bp_files["reports/benchmark_proof.json"], encoding="utf-8"
        )

        # Parse the written file via static AST to verify round-trip structural integrity
        reparsed = parse_langgraph_source(out_graph.read_text(encoding="utf-8"))

        # Run the Step-8 CI Regression Gate on the candidate configuration across all tasks
        verify_runs = []
        for idx, task in enumerate(workflow.tasks):
            res = await execute_customer_mission(
                team_spec=h_spec,
                task=task,
                scope=h_scope,
                topology=rec_topo,
                routing_mode=rec_routing,
                prompt_mode=final_prompt,
                skills_dir=skills_dir,
                principles_dir=principles_dir,
                db_path=db_path,
                ollama_url=ollama_url,
                broker=broker,
                edge_firewall=edge_fw,
                tag=f"step8_pr_regression_t{idx + 1}",
            )
            if res.get("mission_id"):
                workflow.mission_ids.append(res["mission_id"])
            verify_runs.append(res)

        cand_acc = (
            accuracy_regression_override
            if accuracy_regression_override is not None
            else (
                statistics.fmean(float(r["accuracy_score"] or 0.0) for r in verify_runs)
                if verify_runs
                else 0.0
            )
        )
        cand_tok = (
            statistics.fmean(float(r["total_tokens"] or 0) for r in verify_runs)
            if verify_runs
            else 0.0
        )
        base_acc = float((workflow.baseline_summary or {}).get("accuracy_mean") or 0.0)
        base_tok = float((workflow.baseline_summary or {}).get("tokens_mean") or 0.0)

        # Must not regress accuracy below baseline (tolerance 1e-6), and must either keep/improve
        # accuracy, cut/match tokens, or harden security via approved patches!
        regression_passed = len(reparsed.agents) == len(h_spec.agents) and (
            cand_acc + 1e-6 >= base_acc
        )

        if not regression_passed:
            # Bounce back to Step 7 per PDF Page 3 — abort PR & delete candidate branch!
            _git(repo, "worktree", "remove", "--force", str(tmp_worktree))
            worktree_created = False
            subprocess.run(
                ["git", "-C", str(repo), "branch", "-D", branch],
                capture_output=True,
                text=True,
                timeout=15,
            )
            workflow.gate5_change = GateApproval(
                gate="gate5_change",
                state="pending",
                notes="Reset automatically because the Step 8 regression check failed.",
            )
            workflow.stage = "step7_gate5_verdict"
            result_payload = {
                "mode": "github_pr",
                "status": "aborted_regression_failed",
                "regression_passed": False,
                "baseline_accuracy": round(base_acc, 4),
                "candidate_accuracy": round(cand_acc, 4),
                "branch": branch,
                "pr_url": None,
                "reason": (
                    f"Candidate branch scored {cand_acc:.4f} vs baseline {base_acc:.4f}; "
                    "aborted PR and returned workflow to Step 7."
                ),
            }
            workflow.delivery_result = result_payload
            workflow.updated_at = datetime.now(UTC)
            return result_payload

        # Stage and commit inside the isolated worktree
        _git(
            tmp_worktree,
            "add",
            str(target_rel),
            ".rewind/hard_rules.yaml",
            ".rewind/benchmark_proof.json",
        )
        commit_msg = (
            f"REWIND: apply verified {rec_topo} architecture & {len(approved)} security guardrail(s)\n\n"
            f"{rec['narrative']}\n\n"
            "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
        )
        _git(
            tmp_worktree,
            "-c",
            "user.name=REWIND Bot",
            "-c",
            "user.email=rewind-bot@rewind.internal",
            "commit",
            "-m",
            commit_msg,
        )
        commit_sha = _git(tmp_worktree, "rev-parse", "HEAD").stdout.strip()

        pr_body = (
            f"## REWIND Verified Architecture & Security Update\n\n"
            f"{rec['narrative']}\n\n"
            f"### Regression Gate Proof\n"
            f"- **Baseline (`{rec['baseline_topology']}`):** accuracy `{base_acc:.4f}`, mean tokens `{base_tok:.1f}`\n"
            f"- **Verified Branch (`{rec_topo}`):** accuracy `{cand_acc:.4f}`, mean tokens `{cand_tok:.1f}`\n"
            f"- **Approved Gate-4 Patches:** `{', '.join(rec['approved_patch_ids']) or 'none'}`\n"
            f"- **Commit:** `{commit_sha[:12]}`\n"
        )

        pr_url: str | None = None
        status = "branch_verified"
        if open_remote_pr and shutil.which("gh"):
            remotes = _git(repo, "remote").stdout.strip().splitlines()
            if remotes:
                _git(repo, "push", "-u", remotes[0], branch)
                gh_proc = subprocess.run(
                    [
                        "gh",
                        "pr",
                        "create",
                        "--head",
                        branch,
                        "--title",
                        f"REWIND: Verified {rec_topo.title()} topology & guardrails",
                        "--body",
                        pr_body,
                    ],
                    cwd=str(repo),
                    capture_output=True,
                    text=True,
                    timeout=45,
                )
                if gh_proc.returncode == 0:
                    pr_url = gh_proc.stdout.strip().splitlines()[-1]
                    status = "pr_opened"

        result_payload = {
            "mode": "github_pr",
            "status": status,
            "regression_passed": True,
            "branch": branch,
            "commit_sha": commit_sha,
            "graph_file": str(target_rel),
            "baseline_accuracy": round(base_acc, 4),
            "candidate_accuracy": round(cand_acc, 4),
            "candidate_tokens": round(cand_tok, 1),
            "pr_url": pr_url,
            "pr_body": pr_body,
            "delivered_at": datetime.now(UTC).isoformat(),
        }
        workflow.delivery_result = result_payload
        workflow.stage = "completed_delivered"
        workflow.updated_at = datetime.now(UTC)
        return result_payload
    finally:
        if worktree_created:
            subprocess.run(
                ["git", "-C", str(repo), "worktree", "remove", "--force", str(tmp_worktree)],
                capture_output=True,
                text=True,
                timeout=15,
            )
        shutil.rmtree(tmp_worktree, ignore_errors=True)
