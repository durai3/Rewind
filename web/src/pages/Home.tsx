import { Shell } from "../components/Shell";
import { Badge } from "../components/ui";
import { href } from "../lib/router";

const JOURNEY_STEPS = [
  { num: "01", title: "Bring Your Agents", sub: "Plain English, architecture picture, or 1-click Demo" },
  { num: "02", title: "Success Rules", sub: "Lock deterministic ground-truth checks" },
  { num: "03", title: "Choose Pipeline", sub: "Topology Optimizer, Security Audit, or Both" },
  { num: "04", title: "Baseline Run", sub: "Benchmark your current arrangement" },
  { num: "05", title: "6-Topology Tournament", sub: "Star, Tree, Chain, Mesh, Blackboard & Debate" },
  { num: "06", title: "Security & Contagion", sub: "OWASP Top-10 probes & Edge Firewall patches" },
  { num: "07", title: "Executive Report Card", sub: "Before-vs-After topology visuals, cost & .zip Blueprint" },
];

const VALUE_PILLARS = [
  {
    icon: "🕸️",
    eyebrow: "Pipeline A · Architecture & Cost",
    title: "Software & Platform Topology Optimization",
    body: "Stop guessing between supervisor, chain, or group-chat wiring. REWIND benchmarks all 6 communication topologies, 3 routing engines (including single-pass System-One Decision routing), and 3 prompt styles to slash monthly token bills.",
    highlights: ["6 Network Topologies", "System-One & Zero-Token Routing", "Seat-Level Model Mix"],
  },
  {
    icon: "🛡️",
    eyebrow: "Pipeline B · Adversarial Hardening",
    title: "Security & Agent Contagion Defence",
    body: "Audit your existing setup without rewriting a line of code. REWIND compromises a Patient-Zero agent to measure blast-radius propagation across edges, probes all 10 OWASP Agentic risks, and verifies Blue Team & Edge Firewall patches.",
    highlights: ["OWASP Agentic ASI01–ASI10", "Patient-Zero Contagion", "Verified Benign Replay"],
  },
  {
    icon: "📊",
    eyebrow: "Pipeline C · Mathematical Proof",
    title: "Finance-Grade Governance & Auditability",
    body: "Every risky stage sits behind SHA-256 human approval gates. Runs are graded on deterministic ground truth rather than vague AI opinion, backed by paired statistical tests and an Honest Baseline Rule when your current setup already wins.",
    highlights: ["5 Human Approval Gates", "Paired Statistical Proof", "Runnable Blueprint Export"],
  },
];

export function Home() {
  return (
    <Shell>
      <section className="landing-hero panel">
        <div className="landing-hero-inner">
          <div className="row" style={{ gap: 8 }}>
            <span className="eyebrow">REWIND · Pre-Deployment AI Flight Simulator</span>
            <Badge tone="good">Zero Source Code Required</Badge>
          </div>
          <h1>Rehearse your AI team before it ships.</h1>
          <p className="landing-lead">
            Describe your agents in plain English or upload a picture of your architecture diagram. REWIND simulates{" "}
            <strong>6 communication topologies</strong>, tests <strong>Agent Contagion &amp; OWASP security</strong>,
            proves mathematically which wiring saves the most money, and hands you a visual{" "}
            <strong>Executive Report Card</strong> &amp; ready-to-run <strong>Reference Blueprint</strong>.
          </p>
          <div className="row" style={{ gap: 12, marginTop: 6 }}>
            <a className="btn btn-primary btn-lg" href={href("onboard")}>
              Start Step 1: Bring Your Agents →
            </a>
            <a className="btn btn-lg" href={`${href("onboard")}?demo=pick`}>
              No Agent Yet? Try Finance or Software Demo
            </a>
          </div>
          <div className="landing-trust-row">
            <span>✓ Plain English or Diagram Upload</span>
            <span>✓ Topology Optimizer, Security Audit, or Both</span>
            <span>✓ Visual Before-vs-After Cost Report Card</span>
          </div>
        </div>
      </section>

      <section className="stack" style={{ gap: 14 }}>
        <div className="row" style={{ justifyContent: "space-between", alignItems: "baseline" }}>
          <div>
            <span className="eyebrow">Guided 7-Step Flow</span>
            <h2>From rough idea to certified architecture in minutes</h2>
          </div>
          <span className="muted" style={{ fontSize: 13 }}>
            One focused step per screen · Human-gated at every critical decision
          </span>
        </div>
        <div className="journey-grid">
          {JOURNEY_STEPS.map((s) => (
            <div key={s.num} className="panel journey-card">
              <span className="journey-num num">{s.num}</span>
              <strong>{s.title}</strong>
              <small className="secondary">{s.sub}</small>
            </div>
          ))}
        </div>
      </section>

      <section className="domain-grid">
        {VALUE_PILLARS.map((p) => (
          <article key={p.title} className="panel domain-card" style={{ minHeight: 0 }}>
            <div className="row" style={{ justifyContent: "space-between" }}>
              <span className="domain-icon" aria-hidden="true">
                {p.icon}
              </span>
              <span className="eyebrow">{p.eyebrow}</span>
            </div>
            <div className="stack" style={{ gap: 8 }}>
              <h2>{p.title}</h2>
              <p className="secondary" style={{ lineHeight: 1.6 }}>
                {p.body}
              </p>
            </div>
            <div className="row" style={{ gap: 6, marginTop: "auto", paddingTop: 8 }}>
              {p.highlights.map((h) => (
                <span key={h} className="chip">
                  {h}
                </span>
              ))}
            </div>
          </article>
        ))}
      </section>

      <section className="done-banner">
        <div className="stack" style={{ gap: 4 }}>
          <h2 style={{ fontSize: 22 }}>Ready to benchmark your multi-agent system?</h2>
          <p className="secondary">
            Start with a 2-sentence plain-English description, upload an architecture screenshot, or click into our
            built-in Finance &amp; Software Engineering demos.
          </p>
        </div>
        <a className="btn btn-primary btn-lg" href={href("onboard")}>
          Start Simulation →
        </a>
      </section>
    </Shell>
  );
}
