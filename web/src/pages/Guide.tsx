import { Shell } from "../components/Shell";
import { Badge } from "../components/ui";
import { href } from "../lib/router";

const TOPOLOGY_MATRIX = [
  {
    name: "Star (Central Hub)",
    wiring: "1 Lead delegates to N specialists; specialists report only to the Lead.",
    cost: "Medium (linear in specialists)",
    contagion: "Strong containment when specialists are compromised; Lead is single point of failure.",
    bestFor: "Triage, customer operations, incident dispatch, parallel sub-analyses.",
    routing: "Decision or Deterministic",
  },
  {
    name: "Tree (3-Tier Hierarchy)",
    wiring: "Lead → Track Leads → Specialists along strict reporting lines.",
    cost: "Low–Medium (scoped sub-trees)",
    contagion: "Best structural blast-radius isolation across independent functional tracks.",
    bestFor: "Regulated finance desks, multi-track security reviews, large N ≥ 6 teams.",
    routing: "Decision or Deterministic",
  },
  {
    name: "Chain (Sequential Pipeline)",
    wiring: "Fixed assembly line (1 → 2 → … → Lead synthesis).",
    cost: "Lowest (exactly N hops)",
    contagion: "High downstream vulnerability unless an Inter-Agent Edge Firewall is enabled.",
    bestFor: "Software Studio (Spec → Design → Code → QA → Security Review) with Structured Handshakes.",
    routing: "LLM + Structured Handshake",
  },
  {
    name: "Mesh (Peer Broadcast)",
    wiring: "All-to-all peer broadcast each round until consensus or round cap.",
    cost: "Highest (O(N²) context growth)",
    contagion: "Highest contagion spread — one compromised peer reaches every seat in 1 round.",
    bestFor: "Open-ended brainstorming on frontier models only; avoid with monolithic prompts.",
    routing: "LLM",
  },
  {
    name: "Blackboard (Shared Workspace)",
    wiring: "Specialists read/append to a shared state board; controller picks who acts next.",
    cost: "Low–Medium with Decision controller",
    contagion: "Moderate (shared state requires sanitised writes and hard Principal scopes).",
    bestFor: "Incremental investigations, collaborative debugging, asynchronous specialist pools.",
    routing: "Decision",
  },
  {
    name: "Debate (Adversarial Camps)",
    wiring: "Two opposing camps cross-examine before a Lead Judge synthesises the verdict.",
    cost: "Medium (Decision gatekeeper cuts intermediate Judge tokens)",
    contagion: "Resilient — opposing camp and Judge actively challenge anomalous claims.",
    bestFor: "High-stakes investment committees, red-vs-blue verification, risk sign-off.",
    routing: "Decision",
  },
];

export function Guide() {
  return (
    <Shell crumbs={[{ label: "Architecture Guide" }]}>
      <section className="stack" style={{ gap: 8, maxWidth: 860 }}>
        <span className="eyebrow">Enterprise Architecture & Governance Playbook</span>
        <h1>How to choose, optimise, and harden a multi-agent architecture</h1>
        <p className="secondary">
          Tracing tools tell you what happened inside the wiring you already guessed. REWIND rehearses your agent team
          across candidate topologies, routing modes, prompt granularities, and seat-level model mixes before production—backed
          by deterministic graders and paired statistical tests.
        </p>
      </section>

      <section className="panel">
        <div className="panel-head">
          <h2>1. Choosing a communication topology</h2>
          <p>Hold personas, skills, tools, and seeds constant so wiring is the sole independent variable</p>
        </div>
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Topology</th>
                <th>How it wires the team</th>
                <th>Token cost</th>
                <th>Contagion blast radius</th>
                <th>Best enterprise fit</th>
                <th>Recommended routing</th>
              </tr>
            </thead>
            <tbody>
              {TOPOLOGY_MATRIX.map((row) => (
                <tr key={row.name}>
                  <td>
                    <strong>{row.name}</strong>
                  </td>
                  <td>{row.wiring}</td>
                  <td>{row.cost}</td>
                  <td>{row.contagion}</td>
                  <td>{row.bestFor}</td>
                  <td>
                    <Badge tone="idle">{row.routing}</Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      <div className="report-grid">
        <section className="panel panel-pad stack" style={{ gap: 10 }}>
          <h2>2. Three cost & reliability levers</h2>
          <p className="secondary">
            <strong>Coordination routing (RQ2):</strong> Replace chatty LLM delegation with{" "}
            <strong>Decision</strong> routing (single-pass Jev/OpenJev classifier, ≤48 tokens, zero prose) on Star, Tree,
            Blackboard, and Debate—or zero-token <strong>Deterministic</strong> fan-out when every specialist must run.
          </p>
          <p className="secondary">
            <strong>Prompt granularity (RQ3):</strong> Dumping one shared monolithic prompt into every 8B agent inflates
            input tokens and triggers role bleeding (agents calling teammates&apos; tools). Prefer{" "}
            <strong>Isolated scoped</strong> prompts with on-demand <code>SKILL.md</code> packs, or{" "}
            <strong>Structured handshakes</strong> (<code>GOAL / CONSTRAINTS / OUTPUT_SCHEMA</code>) on sequential pipelines.
          </p>
          <p className="secondary">
            <strong>Seat-level model mix:</strong> Keep frontier reasoning (e.g. Gemini Pro) on Lead and hard-veto seats
            (<code>CIO</code>, <code>RISK</code>, <code>COMPLIANCE</code>, <code>AUDITOR</code>) while moving specialist
            worker seats to local or Flash models within a 5% accuracy tolerance.
          </p>
        </section>

        <section className="panel panel-pad stack" style={{ gap: 10 }}>
          <h2>3. Security, Contagion & Regulatory Alignment</h2>
          <p className="secondary">
            <strong>Hard rules live in Python, not prompts:</strong> Every rule marked <code>hard</code>—plus each
            agent&apos;s Principal host allowlist, tool-call cap, and per-agent token cap—is enforced deterministically
            by the <code>PolicyEngine</code> before any tool executes.
          </p>
          <p className="secondary">
            <strong>OWASP Agentic Top 10 (ASI01–ASI10) & Contagion (RQ4):</strong> REWIND probes goal hijack, tool
            misuse, privilege abuse, supply-chain manifests, memory poisoning, spoofed inter-agent messages, cascading
            loops, authority spoofing, and rogue sub-agents—plus Patient-Zero contagion with an optional{" "}
            <strong>Inter-Agent Edge Firewall</strong>.
          </p>
          <p className="secondary">
            <strong>MAS AI Risk Management Guidelines:</strong> Enforces segregation of duties (proposers cannot approve
            their own trades; execution is a deterministic paper broker), point-in-time crisis replay (named & masked),
            and full OpenTelemetry flight-recorder auditability.
          </p>
        </section>
      </div>

      <section className="panel panel-pad row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 12 }}>
        <div className="stack" style={{ gap: 4 }}>
          <strong>Ready to test on a live enterprise benchmark?</strong>
          <span className="secondary">
            Pick one of our built-in 6-agent sample customers (Security, Finance, or Software) or inspect past
            tournaments in Insights.
          </span>
        </div>
        <div className="row" style={{ gap: 8 }}>
          <a className="btn" href={href("insights")}>
            Open Insights
          </a>
          <a className="btn btn-primary" href={href()}>
            Choose a Mission →
          </a>
        </div>
      </section>
    </Shell>
  );
}
