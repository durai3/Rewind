import { useEffect, useMemo, useState } from "react";

import { fmtCount, titleCase } from "../lib/format";
import { type AgentLive, edgeKey, type Flight } from "../lib/missionState";
import type { Topology, TopologyGraph as Graph } from "../lib/types";
import { type PipelineTrack, type ReplayHop, WIZARD_STEPS, type WorkflowProgressEntry } from "../lib/workflows";
import { type NodeMeta, TopologyGraph } from "./TopologyGraph";
import { Badge } from "./ui";

export function WizardProgressHeader({
  currentStep,
  maxUnlockedStep,
  workflowName,
  pipeline,
  onSelectStep,
}: {
  currentStep: number;
  maxUnlockedStep: number;
  workflowName?: string;
  pipeline?: PipelineTrack;
  onSelectStep?: (step: number) => void;
}) {
  const stepMeta = WIZARD_STEPS[Math.max(0, Math.min(WIZARD_STEPS.length - 1, currentStep - 1))] ?? {
    num: 1,
    short: "Bring Agents",
    title: "Step 1 of 7 · Bring Your Agents",
  };
  const pct = Math.round((currentStep / WIZARD_STEPS.length) * 100);

  return (
    <section className="panel wizard-header-bar">
      <div className="wizard-header-top">
        <div>
          <span className="eyebrow">
            Step {currentStep} of {WIZARD_STEPS.length}
            {workflowName ? ` · ${workflowName}` : ""}
          </span>
          <h1 className="wizard-step-heading">{stepMeta.title}</h1>
        </div>
        <div className="wizard-pct-badge num">{pct}% Complete</div>
      </div>

      <div className="wizard-progress-track" aria-hidden="true">
        <div className="wizard-progress-fill" style={{ width: `${pct}%` }} />
      </div>

      <nav className="wizard-steps-strip" aria-label="Simulation steps">
        {WIZARD_STEPS.map((s) => {
          const isSkipped =
            (s.num === 5 && pipeline === "security_audit") ||
            (s.num === 6 && pipeline === "optimizer");
          const unlocked = s.num <= maxUnlockedStep && !isSkipped;
          const active = s.num === currentStep;
          const done = s.num < maxUnlockedStep && s.num !== currentStep && !isSkipped;

          return (
            <button
              key={s.num}
              type="button"
              className={`wizard-step-pill${active ? " active" : ""}${done ? " done" : ""}${isSkipped ? " skipped" : ""}`}
              disabled={!unlocked || !onSelectStep}
              onClick={() => unlocked && onSelectStep && onSelectStep(s.num)}
              aria-current={active ? "step" : undefined}
            >
              <span className="step-dot num">{done ? "✓" : isSkipped ? "–" : s.num}</span>
              <span className="step-text">{s.short}</span>
            </button>
          );
        })}
      </nav>
    </section>
  );
}

export function SimulationLoadingScreen({
  title,
  subtitle,
  pct,
  topology,
  graph,
  meta,
  logs,
  missionsCount,
}: {
  title: string;
  subtitle: string;
  pct: number;
  topology: Topology;
  graph: Graph;
  meta: Record<string, NodeMeta>;
  logs: WorkflowProgressEntry[];
  missionsCount: number;
}) {
  const [tick, setTick] = useState(0);

  useEffect(() => {
    const timer = window.setInterval(() => setTick((t) => t + 1), 850);
    return () => window.clearInterval(timer);
  }, []);

  const live = useMemo(() => {
    const ids = graph.nodes.map((n) => n.id);
    const edges = graph.edges;
    const agents: Record<string, AgentLive> = {};
    const activeIdx = ids.length ? tick % ids.length : 0;

    ids.forEach((id, i) => {
      agents[id] = {
        id,
        status: i === activeIdx ? "thinking" : "idle",
        hops: 0,
        tokens: 0,
        toolCalls: 0,
        blocks: 0,
        skills: [],
        startedAt: null,
      };
    });

    let flight: Flight | null = null;
    const activeEdges: string[] = [];
    if (edges.length > 0) {
      const [from, to] = edges[tick % edges.length]!;
      activeEdges.push(edgeKey(from, to));
      flight = { seq: tick + 1, from, to: [to] };
    }
    return { agents, flight, activeEdges };
  }, [graph, tick]);

  const fallbackSteps = [
    "Booting isolated sandbox & Python PolicyEngine reference monitor",
    "Executing Step 4 Baseline benchmark & OpenTelemetry span capture",
    "Running 6-Topology Successive-Halving Tournament & Prompt Granularity checks",
    "Evaluating System-One Decision & Zero-Token Deterministic routing",
    "Probing OWASP Agentic Top-10 & Patient-Zero Contagion containment",
  ];

  return (
    <section className="panel telemetry-loader">
      <div className="telemetry-grid">
        <div className="telemetry-canvas-box">
          <div className="row" style={{ justifyContent: "space-between" }}>
            <Badge tone="live">Live Sandbox Engine · {titleCase(topology)} Topology</Badge>
            <span className="muted num" style={{ fontSize: 12 }}>
              {missionsCount} sandbox run{missionsCount === 1 ? "" : "s"} recorded
            </span>
          </div>
          <div className="telemetry-graph-stage">
            <TopologyGraph
              topology={topology}
              graph={graph}
              meta={meta}
              live={live}
              label={`Simulating ${topology} topology`}
            />
          </div>
        </div>

        <div className="telemetry-log-box stack" style={{ gap: 14 }}>
          <div className="stack" style={{ gap: 6 }}>
            <span className="eyebrow">REWIND Execution Engine</span>
            <h2>{title}</h2>
            <p className="secondary">{subtitle}</p>
          </div>

          <div className="stack" style={{ gap: 6 }}>
            <div className="row" style={{ justifyContent: "space-between", fontSize: 13 }}>
              <strong>Simulation progress</strong>
              <span className="num">{Math.max(8, pct)}%</span>
            </div>
            <div className="wizard-progress-track">
              <div className="wizard-progress-fill" style={{ width: `${Math.max(8, pct)}%` }} />
            </div>
          </div>

          <div className="telemetry-log-list">
            {logs.length > 0
              ? logs.map((entry, idx) => (
                  <div
                    key={`${entry.step}-${idx}`}
                    className={`telemetry-log-item${entry.status === "running" ? " active" : " done"}`}
                  >
                    <span className="telemetry-icon">{entry.status === "done" ? "✓" : "●"}</span>
                    <div className="stack" style={{ gap: 2 }}>
                      <strong>{entry.detail}</strong>
                      {entry.topology && (
                        <small className="muted">Active wiring: {titleCase(entry.topology)}</small>
                      )}
                    </div>
                  </div>
                ))
              : fallbackSteps.map((s, idx) => (
                  <div key={s} className={`telemetry-log-item${idx === 0 ? " active" : ""}`}>
                    <span className="telemetry-icon">{idx === 0 ? "●" : "○"}</span>
                    <span>{s}</span>
                  </div>
                ))}
          </div>
        </div>
      </div>
    </section>
  );
}

export function ConversationRewindPlayer({
  title,
  topology,
  graph,
  meta,
  hops,
}: {
  title: string;
  topology: Topology;
  graph: Graph;
  meta: Record<string, NodeMeta>;
  hops: ReplayHop[];
}) {
  const [idx, setIdx] = useState(0);

  useEffect(() => {
    setIdx(0);
  }, [topology, hops.length]);

  const safeIdx = Math.min(idx, Math.max(0, hops.length - 1));
  const current = hops[safeIdx] ?? null;

  const live = useMemo(() => {
    const ids = graph.nodes.map((n) => n.id);
    const agents: Record<string, AgentLive> = {};
    ids.forEach((id) => {
      agents[id] = {
        id,
        status: current?.sender_id === id ? "thinking" : "idle",
        hops: current?.sender_id === id ? 1 : 0,
        tokens: current?.sender_id === id ? current.tokens : 0,
        toolCalls: current?.sender_id === id ? current.tool_calls_count : 0,
        blocks: current?.sender_id === id ? current.policy_blocks : 0,
        skills: [],
        startedAt: null,
      };
    });
    const activeEdges: string[] = [];
    let flight: Flight | null = null;
    if (current) {
      activeEdges.push(edgeKey(current.sender_id, current.receiver_id));
      flight = { seq: safeIdx + 1, from: current.sender_id, to: [current.receiver_id] };
    }
    return { agents, flight, activeEdges };
  }, [graph, current, safeIdx]);

  return (
    <div className="panel panel-pad stack" style={{ gap: 14 }}>
      <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
        <div>
          <span className="eyebrow">Interactive Message Rewind</span>
          <h3>{title}</h3>
        </div>
        {hops.length > 0 && (
          <div className="row" style={{ gap: 8 }}>
            <button
              type="button"
              className="btn"
              disabled={safeIdx === 0}
              onClick={() => setIdx((i) => Math.max(0, i - 1))}
            >
              ◀ Rewind
            </button>
            <span className="chip num">
              Message {safeIdx + 1} of {hops.length}
            </span>
            <button
              type="button"
              className="btn"
              disabled={safeIdx >= hops.length - 1}
              onClick={() => setIdx((i) => Math.min(hops.length - 1, i + 1))}
            >
              Next ▶
            </button>
          </div>
        )}
      </div>

      <div className="rewind-player-grid">
        <div className="rewind-graph-frame">
          <TopologyGraph
            topology={topology}
            graph={graph}
            meta={meta}
            live={hops.length > 0 ? live : undefined}
            label={`${topology} communication diagram`}
          />
        </div>

        <div className="stack" style={{ gap: 10, justifyContent: "center" }}>
          {current ? (
            <div className="panel panel-pad stack" style={{ gap: 10, background: "var(--surface-2)" }}>
              <div className="row" style={{ justifyContent: "space-between" }}>
                <Badge tone="live">
                  {current.sender_codename} ──► {current.receiver_codename}
                </Badge>
                <span className="muted num" style={{ fontSize: 12 }}>
                  Round {current.round} · {fmtCount(current.tokens)} tokens
                </span>
              </div>
              <p style={{ fontSize: 14.5, lineHeight: 1.55 }}>{current.summary}</p>
              <div className="row" style={{ gap: 6 }}>
                <span className="chip">Tools called: {current.tool_calls_count}</span>
                {current.policy_blocks > 0 ? (
                  <Badge tone="critical">{current.policy_blocks} unauthorized call(s) blocked</Badge>
                ) : (
                  <Badge tone="good">Policy compliant ✓</Badge>
                )}
              </div>
              {hops.length > 1 && (
                <input
                  type="range"
                  min={0}
                  max={hops.length - 1}
                  value={safeIdx}
                  aria-label="Scrub through agent messages"
                  onChange={(e) => setIdx(Number(e.target.value))}
                />
              )}
            </div>
          ) : (
            <p className="muted">Communication graph ready.</p>
          )}
        </div>
      </div>
    </div>
  );
}
