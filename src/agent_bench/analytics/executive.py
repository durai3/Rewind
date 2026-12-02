"""Step 7 Executive Recommendation, Honest Baseline Rule, Compliance Mapping, and HTML Export.

Follows Design Principle P5 strictly: every number in the executive narrative is
drawn from the computed ``facts`` dictionary and verified with ``numbers_consistent``.
"""

from __future__ import annotations

import html
import json
from typing import Any

from agent_bench.config import PromptMode, RoutingMode, Topology
from agent_bench.intake.spec import CustomerWorkflow
from agent_bench.missions.auto import numbers_consistent


def build_compliance_mapping(workflow: CustomerWorkflow) -> dict[str, Any]:
    """Map workflow governance, policy blocks, and security posture to OWASP ASI & MAS AI Guidelines."""
    audit = workflow.security_audit or {}
    approved = workflow.approved_patches()
    has_veto = any(a.is_veto for a in workflow.team_spec.agents)
    has_hard = bool(workflow.scope.hard_rules) or any(p.hard_rule is not None for p in approved)
    return {
        "owasp_agentic_top_10": {
            "audited": workflow.scope.pipeline != "optimizer",
            "categories_covered": audit.get("owasp_categories_tested", []),
            "open_issues_before": audit.get("posture", {}).get("open_issues_before"),
            "open_issues_after_approved_patches": (
                audit.get("posture", {}).get("open_issues_after_patches")
                if approved
                else audit.get("posture", {}).get("open_issues_before")
            ),
            "approved_patches": [p.patch_id for p in approved],
        },
        "mas_ai_risk_management": [
            {
                "pillar": "Governance & Human Oversight",
                "status": "compliant",
                "evidence": "5 human approval gates with SHA-256 spec-digest binding.",
            },
            {
                "pillar": "Segregation of Duties & Hard Controls",
                "status": "compliant" if (has_veto or has_hard) else "advisory",
                "evidence": (
                    f"Lead ({workflow.team_spec.lead_id}) separated from specialists; "
                    f"hard PolicyEngine rules active={has_hard}."
                ),
            },
            {
                "pillar": "Testing, Evaluation & Adversarial Resilience",
                "status": "compliant",
                "evidence": (
                    "Deterministic ground-truth task graders + paired seed replicates"
                    + (
                        " + Patient-Zero contagion & exploit replay."
                        if workflow.scope.pipeline != "optimizer"
                        else "."
                    )
                ),
            },
            {
                "pillar": "Auditability & Traceability",
                "status": "compliant",
                "evidence": (
                    f"{len(workflow.mission_ids)} OpenTelemetry-recorded mission run(s) "
                    "available in the Flight Recorder."
                ),
            },
        ],
    }


def build_executive_recommendation(workflow: CustomerWorkflow) -> dict[str, Any]:
    """Compute the Step 7 verdict, enforcing the Honest Baseline Rule and P5 validation."""
    spec = workflow.team_spec
    base = workflow.baseline_summary or {}
    opt = workflow.optimizer_result or {}
    audit = workflow.security_audit or {}
    approved_patches = workflow.approved_patches()

    base_topo: Topology = spec.current_topology
    base_routing: RoutingMode = spec.current_routing
    base_prompt: PromptMode = spec.current_prompt_mode
    base_acc = round(float(base.get("accuracy_mean") or 0.0), 4)
    base_tok = round(float(base.get("tokens_mean") or 0.0), 1)
    base_util = round(float(base.get("utility") or 0.0), 4)

    if workflow.scope.pipeline == "security_audit" or not opt:
        rec_topo = base_topo
        rec_routing = base_routing
        rec_prompt = (
            "isolated_scoped"
            if any(p.enforce_isolated_prompts for p in approved_patches)
            and base_prompt == "shared_monolithic"
            else base_prompt
        )
        baseline_already_wins = True
        arch_changed = rec_prompt != base_prompt
        win_acc = base_acc
        win_tok = base_tok
        win_util = base_util
        open_before = int(audit.get("posture", {}).get("open_issues_before") or 0)
        open_after = (
            int(audit.get("posture", {}).get("open_issues_after_patches") or 0)
            if approved_patches
            else open_before
        )
        n_patches = len(approved_patches)
        facts: dict[str, Any] = {
            "baseline_accuracy": base_acc,
            "baseline_tokens": base_tok,
            "open_issues_before": open_before,
            "open_issues_after": open_after,
            "approved_patches_count": n_patches,
        }
        narrative = (
            f"Security audit on locked {base_topo.title()} topology recorded baseline "
            f"accuracy {base_acc} at {base_tok} mean tokens. Adversarial probes identified "
            f"{open_before} issue(s); applying the {n_patches} approved guardrail patch(es) "
            f"reduces residual issues to {open_after} without breaking benign tasks."
        )
        assert numbers_consistent(narrative, facts)
    else:
        cand_topo: Topology = opt.get("recommended_topology") or base_topo
        cand_routing: RoutingMode = opt.get("recommended_routing") or base_routing
        cand_prompt: PromptMode = opt.get("recommended_prompt_mode") or base_prompt
        if (
            any(p.enforce_isolated_prompts for p in approved_patches)
            and cand_prompt == "shared_monolithic"
        ):
            cand_prompt = "isolated_scoped"

        by_topo = {r["topology"]: r for r in (opt.get("analysis", {}).get("results") or [])}
        cand_row = by_topo.get(cand_topo) or {}
        base_row = by_topo.get(base_topo) or {}

        cand_acc = round(float((cand_row.get("accuracy") or {}).get("mean") or base_acc), 4)
        cand_tok = round(float((cand_row.get("tokens") or {}).get("mean") or base_tok), 1)
        cand_util = round(float(cand_row.get("utility") or base_util), 4)
        t_base_util = round(float(base_row.get("utility") or base_util), 4)
        t_base_acc = round(float((base_row.get("accuracy") or {}).get("mean") or base_acc), 4)
        t_base_tok = round(float((base_row.get("tokens") or {}).get("mean") or base_tok), 1)
        sig = bool((opt.get("analysis", {}).get("top_two") or {}).get("significant"))

        # Honest Baseline Rule: if the customer's original topology already wins, or ties
        # statistically while costing <= candidate tokens at >= candidate accuracy, keep baseline!
        baseline_ties_or_beats = (
            cand_topo == base_topo
            or (cand_util <= t_base_util + 1e-9)
            or (not sig and t_base_acc >= cand_acc - 1e-9 and t_base_tok <= cand_tok + 1e-9)
        )
        if baseline_ties_or_beats:
            rec_topo = base_topo
            win_acc, win_tok, win_util = t_base_acc, t_base_tok, t_base_util
            baseline_already_wins = True
        else:
            rec_topo = cand_topo
            win_acc, win_tok, win_util = cand_acc, cand_tok, cand_util
            baseline_already_wins = False

        rec_routing = cand_routing if not baseline_already_wins else base_routing
        rec_prompt = cand_prompt
        arch_changed = (
            rec_topo != base_topo or rec_routing != base_routing or rec_prompt != base_prompt
        )
        monthly = opt.get("cost_forecast") or {}
        mo_saved = round(
            float((monthly.get("facts") or {}).get("lead_only_monthly_savings_usd") or 0.0), 2
        )
        n_patches = len(approved_patches)
        facts = {
            "baseline_accuracy": t_base_acc,
            "baseline_tokens": t_base_tok,
            "baseline_utility": t_base_util,
            "recommended_accuracy": win_acc,
            "recommended_tokens": win_tok,
            "recommended_utility": win_util,
            "monthly_seat_mix_savings_usd": mo_saved,
            "approved_patches_count": n_patches,
        }
        if baseline_already_wins:
            narrative = (
                f"Your current {base_topo.title()} topology already achieves utility {win_util} "
                f"(accuracy {win_acc}, {win_tok} mean tokens), so REWIND recommends keeping "
                f"{base_topo.title()} with no topology rewrite. Seat-level model mix projects "
                f"${mo_saved}/month in optional specialist savings, with {n_patches} approved "
                f"security patch(es)."
            )
        else:
            narrative = (
                f"REWIND recommends switching from {base_topo.title()} (utility {t_base_util}, "
                f"accuracy {t_base_acc}, {t_base_tok} mean tokens) to {rec_topo.title()} "
                f"(utility {win_util}, accuracy {win_acc}, {win_tok} mean tokens). Seat-level "
                f"model mix projects ${mo_saved}/month in specialist savings, with {n_patches} "
                f"approved security patch(es)."
            )
        assert numbers_consistent(narrative, facts)

    compliance = build_compliance_mapping(workflow)

    # Monthly production spend comparison (15,000 runs/month = 500 tasks/day)
    base_fc = base.get("cost_forecast") or opt.get("cost_forecast") or {}
    win_fc = opt.get("cost_forecast") or base_fc
    base_tiers = {t["tier"]: t for t in (base_fc.get("tiers") or []) if isinstance(t, dict)}
    win_tiers = {t["tier"]: t for t in (win_fc.get("tiers") or []) if isinstance(t, dict)}
    has_veto_seat = any(a.is_veto for a in spec.agents)
    preferred_mix_tier = "frontier_lead_and_veto" if has_veto_seat else "frontier_lead_only"

    initial_monthly_usd = round(
        float(
            (base_tiers.get("all_frontier") or {}).get("monthly_usd")
            or (base_tok * 0.000004 * 15_000)
        ),
        2,
    )
    rec_frontier_monthly_usd = round(
        float(
            (win_tiers.get("all_frontier") or {}).get("monthly_usd")
            or (win_tok * 0.000004 * 15_000)
        ),
        2,
    )
    rec_mix_monthly_usd = round(
        float(
            (win_tiers.get(preferred_mix_tier) or win_tiers.get("frontier_lead_only") or {}).get(
                "monthly_usd"
            )
            or rec_frontier_monthly_usd
        ),
        2,
    )
    if workflow.scope.pipeline == "security_audit":
        rec_mix_monthly_usd = initial_monthly_usd
        preferred_mix_tier = "all_frontier"
    total_monthly_savings_usd = round(max(0.0, initial_monthly_usd - rec_mix_monthly_usd), 2)
    total_savings_pct = (
        round((total_monthly_savings_usd / initial_monthly_usd) * 100.0, 1)
        if initial_monthly_usd > 0
        else 0.0
    )
    reported_win_tok = round(float(opt.get("winner_tokens") or win_tok), 1)
    contagion_before = (audit.get("contagion_before") or {}).get("spread_rate")
    contagion_after = (
        (audit.get("contagion_after") or {}).get("spread_rate")
        if approved_patches
        else contagion_before
    )

    return {
        "pipeline": workflow.scope.pipeline,
        "baseline_topology": base_topo,
        "baseline_routing": base_routing,
        "baseline_prompt_mode": base_prompt,
        "recommended_topology": rec_topo,
        "recommended_routing": rec_routing,
        "recommended_prompt_mode": rec_prompt,
        "edge_firewall_enabled": any(p.enable_edge_firewall for p in approved_patches),
        "baseline_already_wins": baseline_already_wins,
        "architecture_changed": arch_changed,
        "approved_patch_ids": [p.patch_id for p in approved_patches],
        "pareto_topologies": (opt.get("analysis") or {}).get("pareto", [rec_topo]),
        "cost_forecast": opt.get("cost_forecast") or base.get("cost_forecast"),
        "initial_arrangement": {
            "topology": base_topo,
            "routing_mode": base_routing,
            "prompt_mode": base_prompt,
            "accuracy": base_acc,
            "mean_tokens": base_tok,
            "monthly_usd": initial_monthly_usd,
            "seat_mix_tier": "all_frontier",
            "contagion_spread_rate": contagion_before,
        },
        "recommended_arrangement": {
            "topology": rec_topo,
            "routing_mode": rec_routing,
            "prompt_mode": rec_prompt,
            "accuracy": win_acc,
            "mean_tokens": reported_win_tok if not baseline_already_wins else win_tok,
            "all_frontier_monthly_usd": rec_frontier_monthly_usd,
            "monthly_usd": rec_mix_monthly_usd,
            "seat_mix_tier": preferred_mix_tier,
            "contagion_spread_rate": contagion_after,
            "edge_firewall_enabled": any(p.enable_edge_firewall for p in approved_patches),
        },
        "monthly_savings_usd": total_monthly_savings_usd,
        "monthly_savings_pct": total_savings_pct,
        "replay_hops": opt.get("winner_replay_hops") or base.get("replay_hops") or [],
        "narrative": narrative,
        "facts": facts,
        "compliance": compliance,
    }


def render_workflow_html_report(workflow: CustomerWorkflow) -> str:
    """Self-contained offline HTML report (usable at Step 7 even when Gate 5 is 'No')."""
    rec = workflow.recommendation or build_executive_recommendation(workflow)
    esc = html.escape
    patches_rows = (
        "".join(
            f"<tr><td>{esc(p.patch_id)}</td><td>{esc(p.owasp_category)}</td>"
            f"<td>{esc(p.severity)}</td><td>{esc(p.title)}</td>"
            f"<td>{'Approved' if p.patch_id in rec['approved_patch_ids'] else 'Skipped'}</td></tr>"
            for p in workflow.proposed_patches
        )
        or "<tr><td colspan='5'>No security patches required (Optimizer-only track).</td></tr>"
    )

    init_arr = rec.get("initial_arrangement") or {}
    rec_arr = rec.get("recommended_arrangement") or {}
    facts_json = esc(json.dumps(rec["facts"], indent=2))
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <title>REWIND Executive Report Card — {esc(workflow.team_spec.workflow_name)}</title>
  <style>
    body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; max-width: 960px; margin: 32px auto; padding: 0 20px; color: #111; line-height: 1.55; }}
    h1, h2 {{ margin-bottom: 6px; }}
    .banner {{ background: #f4f7fb; border-left: 4px solid #256abf; padding: 16px 20px; border-radius: 6px; margin: 18px 0; }}
    .compare {{ display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin: 18px 0; }}
    .card {{ border: 1px solid #dde2ea; border-radius: 8px; padding: 16px; }}
    .card.after {{ border-color: #1c8850; background: #f4fbf7; }}
    table {{ width: 100%; border-collapse: collapse; margin: 14px 0 24px; font-size: 14px; }}
    th, td {{ border-bottom: 1px solid #e2e4e8; text-align: left; padding: 8px 10px; }}
    pre {{ background: #f6f6f4; padding: 12px; border-radius: 6px; overflow-x: auto; font-size: 12px; }}
    .meta {{ color: #555; font-size: 13px; }}
  </style>
</head>
<body>
  <div class="meta">REWIND Pre-Deployment Executive Report Card · Workflow {esc(workflow.workflow_id[:8])}</div>
  <h1>{esc(workflow.team_spec.workflow_name)}</h1>
  <p class="meta">Track: <strong>{esc(workflow.scope.pipeline)}</strong> · Intake: {esc(workflow.team_spec.intake_source)} · Gate 5: {esc(workflow.gate5_change.state)}</p>
  <div class="banner">
    <strong>Recommended Architecture: {esc(rec["recommended_topology"].title())} ({esc(rec["recommended_routing"])} routing, {esc(rec["recommended_prompt_mode"])})</strong>
    <p>{esc(rec["narrative"])}</p>
  </div>
  <div class="compare">
    <div class="card">
      <strong>Initial Setup ({esc(str(init_arr.get("topology", rec["baseline_topology"])).title())})</strong>
      <p>Routing: {esc(str(init_arr.get("routing_mode", rec["baseline_routing"])))} · Prompt: {esc(str(init_arr.get("prompt_mode", rec["baseline_prompt_mode"])))}</p>
      <p>Mean Tokens/Run: <strong>{esc(str(init_arr.get("mean_tokens", "–")))}</strong> · Est. Monthly Cost: <strong>${esc(str(init_arr.get("monthly_usd", 0)))}/mo</strong></p>
    </div>
    <div class="card after">
      <strong>REWIND Recommended ({esc(str(rec_arr.get("topology", rec["recommended_topology"])).title())})</strong>
      <p>Routing: {esc(str(rec_arr.get("routing_mode", rec["recommended_routing"])))} · Prompt: {esc(str(rec_arr.get("prompt_mode", rec["recommended_prompt_mode"])))}</p>
      <p>Mean Tokens/Run: <strong>{esc(str(rec_arr.get("mean_tokens", "–")))}</strong> · Est. Monthly Cost: <strong>${esc(str(rec_arr.get("monthly_usd", 0)))}/mo</strong> (Save {esc(str(rec.get("monthly_savings_pct", 0)))}%)</p>
    </div>
  </div>
  <h2>Security &amp; Guardrail Patches (Gate 4)</h2>
  <table>
    <thead><tr><th>ID</th><th>OWASP ASI</th><th>Severity</th><th>Control</th><th>Decision</th></tr></thead>
    <tbody>{patches_rows}</tbody>
  </table>
  <h2>Verified Facts JSON (Principle P5)</h2>
  <pre>{facts_json}</pre>
</body>
</html>
"""
