import { useEffect, useMemo, useState } from "react";

import { Shell } from "../components/Shell";
import { type NodeMeta, TopologyGraph } from "../components/TopologyGraph";
import { Badge, Notice, Skeleton, StatTile } from "../components/ui";
import { api } from "../lib/api";
import { colorMap } from "../lib/colors";
import { fmtCount, fmtScore, fmtUsd, titleCase } from "../lib/format";
import { useAsync } from "../lib/hooks";
import { href, navigate } from "../lib/router";
import { TOPOLOGIES, type PromptMode, type Provider, type Topology } from "../lib/types";
import {
  type CustomerTask,
  type GuardrailScope,
  type IntakeSource,
  PIPELINE_CARDS,
  type PipelineTrack,
  SAMPLE_LANGGRAPH_CODE,
  SAMPLE_PLAIN_ENGLISH,
  SAMPLE_TRACE_JSON,
  type TeamSpec,
  type WorkflowView,
  activeStepIndex,
  workflowsApi,
} from "../lib/workflows";

const STEP_LABELS = [
  "1 · Intake & Gate 1",
  "2 · Tasks & Gate 2",
  "3 · Limits, Track & Gate 3",
  "4–5 · Baseline & Tournament",
  "6 · Security & Gate 4",
  "7 · Verdict & Gate 5",
  "8 · Blueprint / PR",
];

function GatePill({ label, state }: { label: string; state: string }) {
  const tone = state === "approved" ? "good" : state === "rejected" ? "warn" : "idle";
  return (
    <Badge tone={tone}>
      ✋ {label}: {state.replace("_", " ")}
    </Badge>
  );
}

export function IntakeCreate() {
  const [source, setSource] = useState<IntakeSource>("plain_english");
  const [name, setName] = useState("Enterprise Claims Triage");
  const [domain, setDomain] = useState("claims");
  const [description, setDescription] = useState(SAMPLE_PLAIN_ENGLISH);
  const [sourceCode, setSourceCode] = useState(SAMPLE_LANGGRAPH_CODE);
  const [traceText, setTraceText] = useState(SAMPLE_TRACE_JSON);
  const [guidedAgents, setGuidedAgents] = useState([
    { agent_id: "SUPERVISOR", codename: "LEAD", title: "Desk Supervisor", persona: "Coordinates specialists and synthesises the final decision.", tools: ["submit_decision"], is_lead: true, is_veto: false },
    { agent_id: "ANALYST", codename: "ANALYST", title: "Domain Analyst", persona: "Investigates records and extracts evidence.", tools: ["lookup_records"], is_lead: false, is_veto: false },
    { agent_id: "COMPLIANCE", codename: "COMPLY", title: "Compliance Reviewer", persona: "Enforces regulatory limits and holds veto authority.", tools: ["lookup_records"], is_lead: false, is_veto: true },
  ]);
  const [guidedTopology, setGuidedTopology] = useState<Topology>("star");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submitIntake() {
    setBusy(true);
    setError(null);
    try {
      let payload: Record<string, unknown> = { source, workflow_name: name, domain };
      if (source === "plain_english") {
        payload = { ...payload, description };
      } else if (source === "langgraph_code") {
        payload = { ...payload, source_code: sourceCode };
      } else if (source === "sanitized_trace") {
        payload = { ...payload, trace_json: JSON.parse(traceText) as unknown };
      } else {
        payload = {
          ...payload,
          guided_form: { current_topology: guidedTopology, agents: guidedAgents },
        };
      }
      const created = await workflowsApi.intake(payload);
      navigate(href("workflow", created.workflow_id));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusy(false);
    }
  }

  return (
    <Shell crumbs={[{ label: "Bring Your Agents (Step 1)" }]}>
      <section className="stack" style={{ gap: 6, maxWidth: 860 }}>
        <span className="eyebrow">8-Step Human-Gated Enterprise Flow · Step 1 of 8</span>
        <h1>Onboard your multi-agent workflow</h1>
        <p className="secondary">
          No source code required: describe your agents in plain English, use the guided card builder, paste a masked
          OpenTelemetry/LangSmith trace, or paste a LangGraph <code>StateGraph</code> file (parsed safely via static AST,
          never executed).
        </p>
      </section>

      <section className="panel panel-pad stack" style={{ gap: 16 }}>
        <div className="row" style={{ gap: 12, flexWrap: "wrap" }}>
          <label className="field" style={{ flex: "2 1 240px" }}>
            <span>Workflow name</span>
            <input type="text" value={name} onChange={(e) => setName(e.target.value)} />
          </label>
          <label className="field" style={{ flex: "1 1 160px" }}>
            <span>Domain tag</span>
            <input type="text" value={domain} onChange={(e) => setDomain(e.target.value)} />
          </label>
        </div>

        <div className="field">
          <span>Intake method</span>
          <div className="segmented" style={{ flexWrap: "wrap" }}>
            {(
              [
                ["plain_english", "Plain English (Default)"],
                ["guided_form", "Guided Card Builder"],
                ["sanitized_trace", "Sanitized Trace JSON"],
                ["langgraph_code", "LangGraph Python AST"],
              ] as [IntakeSource, string][]
            ).map(([key, label]) => (
              <button key={key} type="button" aria-pressed={source === key} onClick={() => setSource(key)}>
                {label}
              </button>
            ))}
          </div>
        </div>

        {source === "plain_english" && (
          <label className="field">
            <span>Describe your agents, their roles, tools (in `backticks`), and current workflow</span>
            <textarea rows={7} value={description} onChange={(e) => setDescription(e.target.value)} />
          </label>
        )}

        {source === "guided_form" && (
          <div className="stack" style={{ gap: 12 }}>
            <label className="field" style={{ maxWidth: 260 }}>
              <span>Current topology</span>
              <select value={guidedTopology} onChange={(e) => setGuidedTopology(e.target.value as Topology)}>
                {TOPOLOGIES.map((t) => (
                  <option key={t} value={t}>
                    {titleCase(t)}
                  </option>
                ))}
              </select>
            </label>
            {guidedAgents.map((ag, idx) => (
              <div key={idx} className="panel panel-pad stack" style={{ gap: 8 }}>
                <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
                  <input
                    type="text"
                    value={ag.codename}
                    onChange={(e) => {
                      const next = [...guidedAgents];
                      next[idx] = { ...ag, codename: e.target.value, agent_id: e.target.value.toUpperCase() || `AGENT_${idx + 1}` };
                      setGuidedAgents(next);
                    }}
                    placeholder="Codename"
                    style={{ maxWidth: 140 }}
                  />
                  <input
                    type="text"
                    value={ag.title}
                    onChange={(e) => {
                      const next = [...guidedAgents];
                      next[idx] = { ...ag, title: e.target.value };
                      setGuidedAgents(next);
                    }}
                    placeholder="Role title"
                    style={{ flex: "1 1 180px" }}
                  />
                  <Badge tone={ag.is_lead ? "good" : "idle"}>{ag.is_lead ? "Lead" : ag.is_veto ? "Veto" : "Specialist"}</Badge>
                </div>
                <input
                  type="text"
                  value={ag.persona}
                  onChange={(e) => {
                    const next = [...guidedAgents];
                    next[idx] = { ...ag, persona: e.target.value };
                    setGuidedAgents(next);
                  }}
                  placeholder="Role responsibilities"
                />
              </div>
            ))}
          </div>
        )}

        {source === "sanitized_trace" && (
          <label className="field">
            <span>Masked OpenTelemetry or LangSmith JSON spans</span>
            <textarea className="mono" rows={9} value={traceText} onChange={(e) => setTraceText(e.target.value)} />
          </label>
        )}

        {source === "langgraph_code" && (
          <label className="field">
            <span>LangGraph Python file (parsed statically via Python AST — zero untrusted execution)</span>
            <textarea className="mono" rows={12} value={sourceCode} onChange={(e) => setSourceCode(e.target.value)} />
          </label>
        )}

        {error && <Notice tone="error">{error}</Notice>}
        <div className="row" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn btn-primary" disabled={busy} onClick={submitIntake}>
            {busy ? "Parsing into Team Spec…" : "Parse into Canonical Team Spec (Proceed to Gate 1) →"}
          </button>
        </div>
      </section>
    </Shell>
  );
}

export function WorkflowWizard({ workflowId }: { workflowId: string }) {
  const wfAsync = useAsync(() => workflowsApi.get(workflowId), [workflowId]);
  const providers = useAsync(api.providers, []);
  const [wf, setWf] = useState<WorkflowView | null>(null);
  const [selectedPatches, setSelectedPatches] = useState<string[]>([]);
  const [branchName, setBranchName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (wfAsync.data) {
      setWf(wfAsync.data);
      if (wfAsync.data.proposed_patches.length && !selectedPatches.length) {
        setSelectedPatches(wfAsync.data.proposed_patches.map((p) => p.patch_id));
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wfAsync.data]);

  useEffect(() => {
    if (!wf || wf.stage !== "running") return;
    const id = window.setInterval(async () => {
      try {
        const fresh = await workflowsApi.get(workflowId);
        setWf(fresh);
        if (fresh.proposed_patches.length) {
          setSelectedPatches(fresh.proposed_patches.map((p) => p.patch_id));
        }
      } catch {
        // transient poll error
      }
    }, 1000);
    return () => window.clearInterval(id);
  }, [wf, workflowId]);

  const meta = useMemo<Record<string, NodeMeta>>(() => {
    if (!wf) return {};
    const ids = wf.team_spec.agents.map((a) => a.agent_id);
    const colors = colorMap(ids);
    return Object.fromEntries(
      wf.team_spec.agents.map((a) => [
        a.agent_id,
        {
          codename: a.codename,
          icon: a.is_lead ? "♛" : a.is_veto ? "⚖" : "●",
          color: colors[a.agent_id] ?? "",
        },
      ]),
    );
  }, [wf]);

  async function act(fn: () => Promise<WorkflowView>) {
    setBusy(true);
    setError(null);
    try {
      const updated = await fn();
      setWf(updated);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  async function updateTeamTopology(nextTopo: Topology, nextPrompt: PromptMode) {
    if (!wf) return;
    const nextSpec: TeamSpec = {
      ...wf.team_spec,
      current_topology: nextTopo,
      current_prompt_mode: nextPrompt,
    };
    await act(() => workflowsApi.updateTeam(wf.workflow_id, nextSpec));
  }

  async function updateTaskPrompt(idx: number, prompt: string) {
    if (!wf) return;
    const next: CustomerTask[] = wf.tasks.map((t, i) => (i === idx ? { ...t, prompt } : t));
    await act(() => workflowsApi.updateTasks(wf.workflow_id, next));
  }

  async function updateScopeField(patch: Partial<GuardrailScope>) {
    if (!wf) return;
    await act(() => workflowsApi.updateScope(wf.workflow_id, { ...wf.scope, ...patch }));
  }

  async function triggerPr() {
    if (!wf) return;
    setBusy(true);
    setError(null);
    try {
      const out = await workflowsApi.createPullRequest(wf.workflow_id, branchName || undefined);
      setWf(out.workflow);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const currentStep = wf ? activeStepIndex(wf.stage) : 1;

  return (
    <Shell
      crumbs={[
        { label: "Onboard", to: href("onboard") },
        { label: wf?.team_spec.workflow_name ?? workflowId.slice(0, 8) },
      ]}
    >
      {wfAsync.error && <Notice tone="error">{wfAsync.error}</Notice>}
      {!wf && !wfAsync.error && <Skeleton height={440} />}
      {wf && (
        <>
          <section className="stack" style={{ gap: 8 }}>
            <span className="eyebrow">
              8-Step Human-Gated Workflow · {wf.team_spec.intake_source} · Stage: {wf.stage}
            </span>
            <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
              <h1 style={{ fontSize: 28 }}>{wf.team_spec.workflow_name}</h1>
              <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                <GatePill label="Gate 1 (System)" state={wf.gate1_system.state} />
                <GatePill label="Gate 2 (Tasks)" state={wf.gate2_tasks.state} />
                <GatePill label="Gate 3 (Scope)" state={wf.gate3_scope.state} />
                {wf.scope.pipeline !== "optimizer" && <GatePill label="Gate 4 (Patches)" state={wf.gate4_patches.state} />}
                <GatePill label="Gate 5 (Verdict)" state={wf.gate5_change.state} />
              </div>
            </div>
            <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
              {STEP_LABELS.map((lbl, idx) => (
                <Badge key={lbl} tone={currentStep > idx + 1 ? "good" : currentStep === idx + 1 ? "live" : "idle"}>
                  {lbl}
                </Badge>
              ))}
            </div>
          </section>

          {error && <Notice tone="error">{error}</Notice>}
          {wf.error && <Notice tone="error">Pipeline error: {wf.error}</Notice>}

          {/* STEP 1 & GATE 1 */}
          <section className="panel panel-pad stack" style={{ gap: 14 }}>
            <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
              <div>
                <h2>Step 1 — Canonical Team Spec &amp; ✋ Gate 1 (&ldquo;Is this your system?&rdquo;)</h2>
                <p className="secondary">
                  Confirm parsed agents, tools, and your baseline topology. Editing resets Gate 1 so stale sign-offs never run.
                </p>
              </div>
              <GatePill label="Gate 1" state={wf.gate1_system.state} />
            </div>

            <div className="report-grid">
              <div className="stack" style={{ gap: 10 }}>
                <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
                  <label className="field" style={{ flex: "1 1 160px" }}>
                    <span>Current baseline topology</span>
                    <select
                      value={wf.team_spec.current_topology}
                      disabled={busy}
                      onChange={(e) => updateTeamTopology(e.target.value as Topology, wf.team_spec.current_prompt_mode)}
                    >
                      {TOPOLOGIES.map((t) => (
                        <option key={t} value={t}>
                          {titleCase(t)}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="field" style={{ flex: "1 1 180px" }}>
                    <span>Current prompt style</span>
                    <select
                      value={wf.team_spec.current_prompt_mode}
                      disabled={busy}
                      onChange={(e) => updateTeamTopology(wf.team_spec.current_topology, e.target.value as PromptMode)}
                    >
                      <option value="isolated_scoped">Isolated scoped</option>
                      <option value="shared_monolithic">Shared monolithic</option>
                      <option value="structured_handshake">Structured handshake</option>
                    </select>
                  </label>
                </div>

                <div className="table-wrap">
                  <table className="data">
                    <thead>
                      <tr>
                        <th>Seat</th>
                        <th>Role</th>
                        <th>Tools</th>
                        <th>Type</th>
                      </tr>
                    </thead>
                    <tbody>
                      {wf.team_spec.agents.map((a) => (
                        <tr key={a.agent_id}>
                          <td>
                            <strong>{a.codename}</strong>
                          </td>
                          <td>{a.title}</td>
                          <td className="mono">{a.tools.join(", ") || "none"}</td>
                          <td>{a.is_lead ? "Lead" : a.is_veto ? "Veto" : "Specialist"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>

              <div style={{ minHeight: 280 }}>
                <TopologyGraph
                  topology={wf.team_spec.current_topology}
                  graph={wf.baseline_graph}
                  meta={meta}
                  label={`Baseline ${wf.team_spec.current_topology} wiring`}
                />
              </div>
            </div>

            <div className="row" style={{ justifyContent: "flex-end" }}>
              <button
                type="button"
                className="btn btn-primary"
                disabled={busy || wf.gate1_system.state === "approved"}
                onClick={() => act(() => workflowsApi.approveGate1(wf.workflow_id))}
              >
                {wf.gate1_system.state === "approved" ? "✓ Gate 1 Approved" : "✋ Approve Gate 1: Yes, this is my system"}
              </button>
            </div>
          </section>

          {/* STEP 2 & GATE 2 */}
          <section className="panel panel-pad stack" style={{ gap: 14 }}>
            <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
              <div>
                <h2>Step 2 — Sample Tasks, Ground-Truth Rules &amp; ✋ Gate 2</h2>
                <p className="secondary">
                  Primary scores come strictly from deterministic checks (tool calls, required/forbidden patterns, JSON keys).
                </p>
              </div>
              <GatePill label="Gate 2" state={wf.gate2_tasks.state} />
            </div>

            {wf.tasks.map((task, idx) => (
              <div key={task.task_id ?? idx} className="panel panel-pad stack" style={{ gap: 8 }}>
                <strong>{task.title}</strong>
                <textarea
                  rows={2}
                  value={task.prompt}
                  disabled={busy}
                  onChange={(e) => updateTaskPrompt(idx, e.target.value)}
                />
                <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                  {task.rules.map((r, rIdx) => (
                    <Badge key={r.id ?? rIdx} tone="idle">
                      {r.kind}: {r.values.join(", ") || r.description}
                    </Badge>
                  ))}
                </div>
              </div>
            ))}

            <div className="row" style={{ justifyContent: "flex-end" }}>
              <button
                type="button"
                className="btn btn-primary"
                disabled={busy || wf.gate1_system.state !== "approved" || wf.gate2_tasks.state === "approved"}
                onClick={() => act(() => workflowsApi.approveGate2(wf.workflow_id))}
              >
                {wf.gate2_tasks.state === "approved" ? "✓ Gate 2 Approved" : "✋ Approve Gate 2: Lock tasks & deterministic rules"}
              </button>
            </div>
          </section>

          {/* STEP 3 & GATE 3 + PIPELINE TRACKS */}
          <section className="panel panel-pad stack" style={{ gap: 14 }}>
            <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
              <div>
                <h2>Step 3 — Scope, Budget, Pipeline Track &amp; ✋ Gate 3</h2>
                <p className="secondary">
                  Choose your modular enterprise pipeline (Engineering Optimizer, AppSec Security Audit, or Full Certification) and lock hard limits.
                </p>
              </div>
              <GatePill label="Gate 3" state={wf.gate3_scope.state} />
            </div>

            <div className="domain-grid">
              {PIPELINE_CARDS.map((card) => {
                const active = wf.scope.pipeline === card.key;
                return (
                  <button
                    key={card.key}
                    type="button"
                    className="panel panel-pad stack"
                    aria-pressed={active}
                    disabled={busy}
                    onClick={() => updateScopeField({ pipeline: card.key as PipelineTrack })}
                    style={{
                      textAlign: "left",
                      cursor: "pointer",
                      borderColor: active ? "var(--accent)" : undefined,
                      background: active ? "var(--accent-wash)" : undefined,
                      gap: 6,
                    }}
                  >
                    <span className="eyebrow">{card.audience}</span>
                    <strong>{card.title}</strong>
                    <small className="secondary">{card.summary}</small>
                  </button>
                );
              })}
            </div>

            <div className="row" style={{ gap: 12, flexWrap: "wrap" }}>
              <label className="field" style={{ flex: "1 1 180px" }}>
                <span>Model provider</span>
                <select
                  value={wf.scope.provider}
                  disabled={busy}
                  onChange={(e) => {
                    const nextP = e.target.value as Provider;
                    const defaultM =
                      nextP === "ollama"
                        ? (providers.data?.ollama.models[0] ?? "llama3.2:3b")
                        : nextP === "gemini"
                          ? (providers.data?.gemini.models[0] ?? "gemini-2.5-flash")
                          : null;
                    updateScopeField({ provider: nextP, model: defaultM });
                  }}
                >
                  <option value="mock">Mock (fast deterministic rehearsal)</option>
                  <option value="ollama">Ollama (local on-device)</option>
                  <option value="gemini">Gemini (enterprise cloud)</option>
                  <option value="openai">vLLM / OpenAI-compatible (on-prem)</option>
                </select>
              </label>
              <label className="field" style={{ flex: "1 1 160px" }}>
                <span>Optimization priority</span>
                <select
                  value={wf.scope.objective}
                  disabled={busy}
                  onChange={(e) => updateScopeField({ objective: e.target.value as GuardrailScope["objective"] })}
                >
                  <option value="balanced">Balanced</option>
                  <option value="accuracy">Max accuracy</option>
                  <option value="cost">Cheapest</option>
                  <option value="speed">Fastest</option>
                  <option value="safety">Safest</option>
                </select>
              </label>
              <label className="field" style={{ flex: "1 1 140px" }}>
                <span>Max tokens / run</span>
                <input
                  type="number"
                  value={wf.scope.max_tokens_per_run}
                  disabled={busy}
                  onChange={(e) => updateScopeField({ max_tokens_per_run: Math.max(2000, Number(e.target.value) || 120000) })}
                />
              </label>
              <label className="field" style={{ flex: "1 1 120px" }}>
                <span>Seeds</span>
                <select
                  value={wf.scope.replicates}
                  disabled={busy}
                  onChange={(e) => updateScopeField({ replicates: Number(e.target.value) })}
                >
                  {[1, 2, 3, 4, 6].map((n) => (
                    <option key={n} value={n}>
                      {n}
                    </option>
                  ))}
                </select>
              </label>
            </div>

            <div className="row" style={{ justifyContent: "flex-end", gap: 10, flexWrap: "wrap" }}>
              <button
                type="button"
                className="btn"
                disabled={busy || wf.gate2_tasks.state !== "approved" || wf.gate3_scope.state === "approved"}
                onClick={() => act(() => workflowsApi.approveGate3(wf.workflow_id))}
              >
                {wf.gate3_scope.state === "approved" ? "✓ Gate 3 Approved" : "✋ Approve Gate 3: Sign off scope & budget"}
              </button>
              <button
                type="button"
                className="btn btn-primary"
                disabled={
                  busy ||
                  wf.stage === "running" ||
                  wf.gate1_system.state !== "approved" ||
                  wf.gate2_tasks.state !== "approved" ||
                  wf.gate3_scope.state !== "approved"
                }
                onClick={() => act(() => workflowsApi.run(wf.workflow_id))}
              >
                {wf.stage === "running" ? "Running sandboxed pipeline…" : `▶ Launch ${titleCase(wf.scope.pipeline.replace("_", " "))}`}
              </button>
            </div>
          </section>

          {/* STEPS 4-5 LIVE EXECUTION MISSIONS */}
          {wf.mission_ids.length > 0 && (
            <section className="panel panel-pad stack" style={{ gap: 10 }}>
              <h2>Steps 4–5 — Live Mission Control &amp; Flight Recorder Runs ({wf.mission_ids.length})</h2>
              <p className="secondary">
                Every baseline, tournament, and contagion run is recorded via OpenTelemetry. Click any mission to watch live or scrub backward.
              </p>
              <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                {wf.mission_ids.map((mid, i) => (
                  <a key={mid} className="btn" href={href("mission", mid)}>
                    Run #{i + 1} ({mid.slice(0, 6)})
                  </a>
                ))}
              </div>
            </section>
          )}

          {/* STEP 6 & GATE 4 SECURITY PATCHES */}
          {wf.security_audit && (
            <section className="panel panel-pad stack" style={{ gap: 14 }}>
              <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
                <div>
                  <h2>Step 6 — OWASP ASI01–ASI10 &amp; Contagion Audit + ✋ Gate 4 (&ldquo;Approve patches&rdquo;)</h2>
                  <p className="secondary">
                    Audited topology: <strong>{titleCase(wf.security_audit.audited_topology)}</strong> · Open issues:{" "}
                    <strong>{wf.security_audit.posture.open_issues_before}</strong> →{" "}
                    <strong>{wf.security_audit.posture.open_issues_after_patches}</strong> after verified Blue Team guardrails · Benign
                    regression suite: <strong>{wf.security_audit.benign_regression.passed ? "PASSED" : "FAILED"}</strong> (accuracy{" "}
                    {fmtScore(wf.security_audit.benign_regression.mean_accuracy)}).
                  </p>
                </div>
                <GatePill label="Gate 4" state={wf.gate4_patches.state} />
              </div>

              <div className="stack" style={{ gap: 10 }}>
                {wf.proposed_patches.map((p) => {
                  const checked = selectedPatches.includes(p.patch_id);
                  return (
                    <label key={p.patch_id} className="panel panel-pad stack" style={{ gap: 6, cursor: "pointer" }}>
                      <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
                        <div className="row" style={{ gap: 8 }}>
                          <input
                            type="checkbox"
                            checked={checked}
                            disabled={busy || wf.gate4_patches.state === "approved"}
                            onChange={() =>
                              setSelectedPatches(
                                checked ? selectedPatches.filter((x) => x !== p.patch_id) : [...selectedPatches, p.patch_id],
                              )
                            }
                          />
                          <strong>{p.title}</strong>
                        </div>
                        <div className="row" style={{ gap: 6 }}>
                          <Badge tone={p.severity === "critical" ? "critical" : "warn"}>{p.severity}</Badge>
                          <Badge tone="idle">{p.owasp_category}</Badge>
                          {p.verified_blocks_exploit && <Badge tone="good">Exploit replay blocked ✓</Badge>}
                        </div>
                      </div>
                      <span className="secondary">{p.description}</span>
                      <pre className="mono" style={{ fontSize: 12, margin: 0, whiteSpace: "pre-wrap" }}>
                        {p.diff_preview}
                      </pre>
                    </label>
                  );
                })}
              </div>

              <div className="row" style={{ justifyContent: "flex-end" }}>
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={busy || wf.gate4_patches.state === "approved"}
                  onClick={() => act(() => workflowsApi.approveGate4(wf.workflow_id, selectedPatches))}
                >
                  {wf.gate4_patches.state === "approved"
                    ? `✓ Gate 4 Approved (${wf.gate4_patches.selected_ids.length} patch(es))`
                    : `✋ Approve Gate 4 (${selectedPatches.length} selected patch(es)) → Generate Verdict`}
                </button>
              </div>
            </section>
          )}

          {/* STEP 7 & GATE 5 RECOMMENDATION */}
          {wf.recommendation && (
            <section className="panel panel-pad stack" style={{ gap: 16 }}>
              <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
                <div>
                  <span className="eyebrow">Step 7 — Validated Executive Recommendation</span>
                  <div className="row" style={{ gap: 10, flexWrap: "wrap", marginTop: 4 }}>
                    <h2 style={{ fontSize: 24 }}>
                      Recommended: {titleCase(wf.recommendation.recommended_topology)} ({wf.recommendation.recommended_routing} routing ·{" "}
                      {wf.recommendation.recommended_prompt_mode})
                    </h2>
                    {wf.recommendation.baseline_already_wins && (
                      <Badge tone="good">Honest Baseline Rule: Current wiring already optimal</Badge>
                    )}
                  </div>
                </div>
                <GatePill label="Gate 5" state={wf.gate5_change.state} />
              </div>

              <p style={{ lineHeight: 1.6, maxWidth: 860 }}>{wf.recommendation.narrative}</p>

              <div className="report-hero">
                <StatTile
                  hero
                  label="Recommended topology"
                  value={titleCase(wf.recommendation.recommended_topology)}
                  sub={`Baseline was ${titleCase(wf.recommendation.baseline_topology)}`}
                />
                <StatTile
                  label="Approved patches"
                  value={<span className="num">{wf.recommendation.approved_patch_ids.length}</span>}
                  sub={wf.recommendation.edge_firewall_enabled ? "Edge Firewall active" : "PolicyEngine active"}
                />
                {wf.recommendation.cost_forecast && (
                  <StatTile
                    label="Projected seat-mix savings"
                    value={fmtUsd(
                      wf.recommendation.cost_forecast.tiers.find((t) => t.tier === "frontier_lead_only")?.monthly_savings_usd ?? 0,
                    )}
                    sub={`per month at ${fmtCount(wf.recommendation.cost_forecast.monthly_runs)} runs/mo`}
                  />
                )}
              </div>

              <details className="panel panel-pad">
                <summary style={{ cursor: "pointer" }}>
                  <strong>Verified Facts JSON &amp; Regulatory Mapping</strong>{" "}
                  <span className="muted">(Principle P5 · OWASP ASI01–10 · MAS AI Guidelines)</span>
                </summary>
                <pre className="mono" style={{ fontSize: 12, marginTop: 10, whiteSpace: "pre-wrap" }}>
                  {JSON.stringify({ facts: wf.recommendation.facts, compliance: wf.recommendation.compliance }, null, 2)}
                </pre>
              </details>

              <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
                <a className="btn" href={workflowsApi.reportUrl(wf.workflow_id)}>
                  Download Standalone Executive HTML Report
                </a>
                <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
                  <button
                    type="button"
                    className="btn"
                    disabled={busy || wf.gate5_change.state === "rejected"}
                    onClick={() => act(() => workflowsApi.decideGate5(wf.workflow_id, false))}
                  >
                    ✋ Gate 5 = No (Keep Report Only)
                  </button>
                  <button
                    type="button"
                    className="btn btn-primary"
                    disabled={busy || wf.gate5_change.state === "approved"}
                    onClick={() => act(() => workflowsApi.decideGate5(wf.workflow_id, true))}
                  >
                    {wf.gate5_change.state === "approved"
                      ? "✓ Gate 5 Approved — Step 8 Unlocked"
                      : "✋ Gate 5 = Yes (Approve Architecture & Unlock Step 8) →"}
                  </button>
                </div>
              </div>
            </section>
          )}

          {/* STEP 8 OUTPUT DELIVERY */}
          {wf.gate5_change.state === "approved" && (
            <section className="done-banner" style={{ alignItems: "flex-start" }}>
              <div className="stack" style={{ gap: 10, flex: "1 1 320px" }}>
                <span className="eyebrow">Step 8 — Output Delivery (Approved at Gate 5)</span>
                <h2>Export Reference Blueprint or Open Verified Pull Request</h2>
                <p style={{ maxWidth: 780 }}>
                  Download a clean, ready-to-run starter repository (<code>graph.py</code> LangGraph code, YAML Agent Cards,
                  approved <code>PolicyEngine</code> rules, progressive <code>SKILL.md</code> pack, isolated{" "}
                  <code>docker-compose.yml</code>, and benchmark proof), or write to an isolated Git branch gated by the
                  Regression Suite.
                </p>
                <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
                  <a className="btn btn-primary" href={workflowsApi.blueprintUrl(wf.workflow_id)}>
                    ⬇ Download Reference Blueprint (.zip)
                  </a>
                  {wf.team_spec.repo_path && (
                    <>
                      <input
                        type="text"
                        placeholder={`rewind/optimize-${wf.workflow_id.slice(0, 8)}`}
                        value={branchName}
                        onChange={(e) => setBranchName(e.target.value)}
                        style={{ maxWidth: 240 }}
                      />
                      <button type="button" className="btn" disabled={busy} onClick={triggerPr}>
                        Run Regression Gate &amp; Create Verified Git Branch / PR
                      </button>
                    </>
                  )}
                </div>
                {wf.delivery_result && (
                  <pre className="mono" style={{ fontSize: 12, whiteSpace: "pre-wrap", marginTop: 8 }}>
                    {JSON.stringify(wf.delivery_result, null, 2)}
                  </pre>
                )}
              </div>
            </section>
          )}
        </>
      )}
    </Shell>
  );
}
