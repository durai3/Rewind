import { fmtCount, fmtScore, fmtUsd, titleCase } from "../lib/format";
import { type WorkflowView, workflowsApi } from "../lib/workflows";
import { type NodeMeta, TopologyGraph } from "./TopologyGraph";
import { Badge, StatTile } from "./ui";
import { ConversationRewindPlayer } from "./WizardWidgets";

function formatPromptLabel(mode: string): string {
  if (mode === "isolated_scoped") return "Role-Isolated Prompts";
  if (mode === "shared_monolithic") return "Shared Monolithic Prompt";
  if (mode === "structured_handshake") return "Structured Handshake";
  return mode;
}

function formatRoutingLabel(mode: string): string {
  if (mode === "decision") return "System-One Decision Router";
  if (mode === "deterministic") return "Zero-Token Deterministic";
  return "Generative LLM Routing";
}

function formatTierLabel(tier: string): string {
  if (tier === "all_frontier") return "All Seats on Frontier Model";
  if (tier === "frontier_lead_and_veto") return "Frontier on Lead + Veto Seats Only (Recommended)";
  if (tier === "frontier_lead_only") return "Frontier on Lead Seat Only + Fast Specialists";
  if (tier === "all_cheap") return "All Seats on Fast / Local 8B Model";
  return tier;
}

export function FinalReportCard({
  wf,
  meta,
  busy,
  onDecideGate5,
  onBack,
}: {
  wf: WorkflowView;
  meta: Record<string, NodeMeta>;
  busy: boolean;
  onDecideGate5: (approved: boolean) => void;
  onBack: () => void;
}) {
  const rec = wf.recommendation;
  if (!rec) return null;

  const initArr = rec.initial_arrangement;
  const recArr = rec.recommended_arrangement;
  const initUsd = initArr?.monthly_usd ?? 0;
  const finalUsd = recArr?.monthly_usd ?? 0;
  const savedUsd = rec.monthly_savings_usd ?? Math.max(0, initUsd - finalUsd);
  const savedPct = rec.monthly_savings_pct ?? (initUsd > 0 ? Math.round((savedUsd / initUsd) * 1000) / 10 : 0);

  const initialGraph = wf.topology_graphs?.[rec.baseline_topology] ?? wf.baseline_graph;
  const winningGraph = wf.topology_graphs?.[rec.recommended_topology] ?? wf.graph_preview;

  return (
    <div className="stack" style={{ gap: 20 }}>
      {/* 1. Headline Verdict Card */}
      <section className="panel panel-pad stack" style={{ gap: 14 }}>
        <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
          <div className="stack" style={{ gap: 4 }}>
            <span className="eyebrow">Step 7 of 7 · Final Executive Report Card</span>
            <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
              <h2 style={{ fontSize: 26 }}>
                {rec.baseline_already_wins && !rec.architecture_changed
                  ? `Your Initial ${titleCase(rec.baseline_topology)} Setup Already Wins`
                  : `Switch from ${titleCase(rec.baseline_topology)} to ${titleCase(rec.recommended_topology)}`}
              </h2>
              {rec.baseline_already_wins ? (
                <Badge tone="good">Honest Baseline Verdict ✓</Badge>
              ) : (
                <Badge tone="good">Statistically Verified Upgrade ✓</Badge>
              )}
            </div>
          </div>
          <Badge tone={wf.gate5_change.state === "approved" ? "good" : wf.gate5_change.state === "rejected" ? "warn" : "live"}>
            ✋ Gate 5: {wf.gate5_change.state === "approved" ? "Approved" : wf.gate5_change.state === "rejected" ? "Report Only" : "Awaiting Sign-Off"}
          </Badge>
        </div>

        <p style={{ fontSize: 15.5, lineHeight: 1.65, maxWidth: 920 }} className="secondary">
          {rec.narrative}
        </p>

        <div className="report-hero">
          <StatTile
            hero
            label="Potential Monthly Savings"
            value={savedUsd > 0 ? fmtUsd(savedUsd) : "$0"}
            sub={savedPct > 0 ? `${savedPct}% lower monthly LLM bill (15k runs/mo)` : "Baseline cost preserved"}
          />
          <StatTile
            label="Winning Arrangement"
            value={titleCase(rec.recommended_topology)}
            sub={`${formatRoutingLabel(rec.recommended_routing)} · ${formatPromptLabel(rec.recommended_prompt_mode)}`}
          />
          <StatTile
            label="Verified Task Accuracy"
            value={fmtScore(recArr?.accuracy ?? wf.baseline_summary?.accuracy_mean ?? 0)}
            sub={`Initial was ${fmtScore(initArr?.accuracy ?? wf.baseline_summary?.accuracy_mean ?? 0)}`}
          />
          <StatTile
            label="Security & Contagion"
            value={
              rec.compliance.owasp_agentic_top_10.audited
                ? `${rec.approved_patch_ids.length} Patch(es) Active`
                : "Optimizer Only"
            }
            sub={rec.edge_firewall_enabled ? "Inter-Agent Edge Firewall ON" : "Python PolicyEngine Active"}
          />
        </div>
      </section>

      {/* 2. Side-by-Side Initial Topology vs Final Recommended Topology + Cost */}
      <section className="report-compare-grid">
        {/* INITIAL SETUP */}
        <article className="panel compare-card stack" style={{ gap: 14 }}>
          <div className="row" style={{ justifyContent: "space-between" }}>
            <div>
              <span className="eyebrow">Before · Customer Initial Setup</span>
              <h3>Initial: {titleCase(rec.baseline_topology)} Topology</h3>
            </div>
            <Badge tone="idle">Baseline</Badge>
          </div>

          <div className="compare-graph-box">
            <TopologyGraph
              topology={rec.baseline_topology}
              graph={initialGraph}
              meta={meta}
              label={`Initial ${rec.baseline_topology} topology diagram`}
            />
          </div>

          <div className="row" style={{ gap: 6 }}>
            <span className="chip">{formatRoutingLabel(rec.baseline_routing)}</span>
            <span className="chip">{formatPromptLabel(rec.baseline_prompt_mode)}</span>
          </div>

          <div className="compare-metrics-box">
            <div>
              <small className="muted">Initial Monthly Cost</small>
              <div className="compare-price num">{fmtUsd(initUsd)}/mo</div>
              <small className="muted">All seats on Frontier model</small>
            </div>
            <div>
              <small className="muted">Tokens / Run</small>
              <div className="compare-stat num">{fmtCount(initArr?.mean_tokens ?? wf.baseline_summary?.tokens_mean ?? 0)}</div>
              <small className="muted">Accuracy: {fmtScore(initArr?.accuracy ?? wf.baseline_summary?.accuracy_mean ?? 0)}</small>
            </div>
            {initArr?.contagion_spread_rate !== null && initArr?.contagion_spread_rate !== undefined && (
              <div>
                <small className="muted">Contagion Spread</small>
                <div className="compare-stat num">{fmtScore(initArr.contagion_spread_rate)}</div>
                <small className="muted">Unprotected edges</small>
              </div>
            )}
          </div>
        </article>

        {/* FINAL RECOMMENDED SETUP */}
        <article className="panel compare-card compare-card-winner stack" style={{ gap: 14 }}>
          <div className="row" style={{ justifyContent: "space-between" }}>
            <div>
              <span className="eyebrow">After · REWIND Optimized Arrangement</span>
              <h3>Recommended: {titleCase(rec.recommended_topology)} Topology</h3>
            </div>
            {savedPct > 0 ? (
              <Badge tone="good">Save {savedPct}% ({fmtUsd(savedUsd)}/mo)</Badge>
            ) : (
              <Badge tone="good">Verified Optimal</Badge>
            )}
          </div>

          <div className="compare-graph-box">
            <TopologyGraph
              topology={rec.recommended_topology}
              graph={winningGraph}
              meta={meta}
              label={`Recommended ${rec.recommended_topology} topology diagram`}
            />
          </div>

          <div className="row" style={{ gap: 6 }}>
            <span className="chip">{formatRoutingLabel(rec.recommended_routing)}</span>
            <span className="chip">{formatPromptLabel(rec.recommended_prompt_mode)}</span>
            {rec.edge_firewall_enabled && <span className="chip">Edge Firewall ✓</span>}
          </div>

          <div className="compare-metrics-box">
            <div>
              <small className="muted">Potential Monthly Cost</small>
              <div className="compare-price compare-price-good num">{fmtUsd(finalUsd)}/mo</div>
              <small className="muted">{formatTierLabel(recArr?.seat_mix_tier ?? "frontier_lead_only")}</small>
            </div>
            <div>
              <small className="muted">Tokens / Run</small>
              <div className="compare-stat num">{fmtCount(recArr?.mean_tokens ?? wf.baseline_summary?.tokens_mean ?? 0)}</div>
              <small className="muted">Accuracy: {fmtScore(recArr?.accuracy ?? wf.baseline_summary?.accuracy_mean ?? 0)}</small>
            </div>
            {recArr?.contagion_spread_rate !== null && recArr?.contagion_spread_rate !== undefined && (
              <div>
                <small className="muted">Contagion Spread</small>
                <div className="compare-stat num">{fmtScore(recArr.contagion_spread_rate)}</div>
                <small className="muted">Hardened &amp; verified</small>
              </div>
            )}
          </div>
        </article>
      </section>

      {/* 3. Interactive Winning Conversation Rewind */}
      {rec.replay_hops && rec.replay_hops.length > 0 && (
        <ConversationRewindPlayer
          title={`Watch how your agents collaborate in ${titleCase(rec.recommended_topology)}`}
          topology={rec.recommended_topology}
          graph={winningGraph}
          meta={meta}
          hops={rec.replay_hops}
        />
      )}

      {/* 4. Seat-Level Model Mix & Governance Breakdown */}
      <div className="report-grid">
        {rec.cost_forecast && (
          <section className="panel panel-pad stack" style={{ gap: 10 }}>
            <div>
              <span className="eyebrow">Seat-Level Model Mix Forecast</span>
              <h3>Monthly Production Spend ({fmtCount(rec.cost_forecast.monthly_runs)} runs/month)</h3>
            </div>
            <div className="table-wrap">
              <table className="data">
                <thead>
                  <tr>
                    <th>Model Mix Strategy</th>
                    <th className="num">Monthly Cost</th>
                    <th className="num">Savings</th>
                  </tr>
                </thead>
                <tbody>
                  {rec.cost_forecast.tiers.map((t) => (
                    <tr key={t.tier}>
                      <td>{formatTierLabel(t.tier)}</td>
                      <td className="num">
                        <strong>{fmtUsd(t.monthly_usd)}</strong>
                      </td>
                      <td className="num">{t.savings_pct > 0 ? `-${t.savings_pct.toFixed(1)}%` : "Baseline"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        )}

        <section className="panel panel-pad stack" style={{ gap: 10 }}>
          <div>
            <span className="eyebrow">Enterprise Governance &amp; Safety</span>
            <h3>OWASP Agentic &amp; MAS AI Risk Compliance</h3>
          </div>
          <div className="table-wrap">
            <table className="data">
              <thead>
                <tr>
                  <th>Governance Pillar</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                {rec.compliance.mas_ai_risk_management.map((m) => (
                  <tr key={m.pillar}>
                    <td>
                      <strong>{m.pillar}</strong>
                      <div className="muted" style={{ fontSize: 12 }}>
                        {m.evidence}
                      </div>
                    </td>
                    <td>
                      <Badge tone={m.status === "compliant" ? "good" : "warn"}>{m.status}</Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      </div>

      {/* 5. Expandable Statistical & P5 Proof Drawer (Great for FYP Defense) */}
      <details className="panel panel-pad">
        <summary style={{ cursor: "pointer" }}>
          <strong>View Academic &amp; Statistical Proof</strong>{" "}
          <span className="muted">(Friedman / Nemenyi / Wilcoxon stats &amp; Principle P5 verified JSON facts)</span>
        </summary>
        <pre className="mono" style={{ fontSize: 12, marginTop: 12, whiteSpace: "pre-wrap" }}>
          {JSON.stringify(
            {
              facts: rec.facts,
              pareto_frontier: rec.pareto_topologies,
              statistical_top_two: (wf.optimizer_result?.analysis as Record<string, unknown> | undefined)?.top_two ?? null,
              owasp_summary: rec.compliance.owasp_agentic_top_10,
            },
            null,
            2,
          )}
        </pre>
      </details>

      {/* 6. Gate 5 Sign-Off & Reference Blueprint Export */}
      <section className="done-banner">
        <div className="stack" style={{ gap: 6, flex: "1 1 340px" }}>
          <span className="eyebrow">✋ Gate 5 · Final Sign-Off &amp; Reference Blueprint</span>
          <h2>
            {wf.gate5_change.state === "approved"
              ? "Architecture Approved — Ready to Download"
              : "Approve this Report Card to export your Reference Blueprint"}
          </h2>
          <p className="secondary" style={{ maxWidth: 720 }}>
            Exports a complete, ready-to-run starter package (<code>graph.py</code> LangGraph state machine, Agent
            Cards, Python <code>PolicyEngine</code> rules, <code>SKILL.md</code> pack, and benchmark proof) plus a
            shareable HTML Report Card.
          </p>
        </div>

        <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
          <button type="button" className="btn" onClick={onBack}>
            ← Previous Step
          </button>
          <a className="btn" href={workflowsApi.reportUrl(wf.workflow_id)}>
            ⬇ Download Report Card (.html)
          </a>
          {wf.gate5_change.state !== "approved" ? (
            <>
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() => onDecideGate5(false)}
              >
                Keep Report Only
              </button>
              <button
                type="button"
                className="btn btn-primary btn-lg"
                disabled={busy}
                onClick={() => onDecideGate5(true)}
              >
                ✋ Approve &amp; Unlock Blueprint (.zip) →
              </button>
            </>
          ) : (
            <a className="btn btn-primary btn-lg" href={workflowsApi.blueprintUrl(wf.workflow_id)}>
              ⬇ Download Reference Blueprint (.zip)
            </a>
          )}
        </div>
      </section>
    </div>
  );
}
