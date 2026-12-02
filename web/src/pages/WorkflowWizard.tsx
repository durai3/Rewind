import { type ChangeEvent, type DragEvent, useEffect, useMemo, useRef, useState } from "react";

import { FinalReportCard } from "../components/FinalReportCard";
import { Shell } from "../components/Shell";
import { type NodeMeta, TopologyGraph } from "../components/TopologyGraph";
import { Badge, Notice, Skeleton, StatTile } from "../components/ui";
import {
  ConversationRewindPlayer,
  SimulationLoadingScreen,
  WizardProgressHeader,
} from "../components/WizardWidgets";
import { api } from "../lib/api";
import { colorMap } from "../lib/colors";
import { fmtCount, fmtScore, fmtUsd, titleCase } from "../lib/format";
import { useAsync } from "../lib/hooks";
import { href, navigate } from "../lib/router";
import { TOPOLOGIES, type PromptMode, type Provider, type Topology } from "../lib/types";
import {
  type CustomerTask,
  DEMO_PRESET_CARDS,
  type DemoPresetId,
  type GuardrailScope,
  type HardRuleSpec,
  PIPELINE_CARDS,
  type PipelineTrack,
  SAMPLE_DIAGRAM_SVG,
  SAMPLE_PLAIN_ENGLISH,
  type TeamSpec,
  type WorkflowView,
  activeStepIndex,
  workflowsApi,
} from "../lib/workflows";

type OnboardingTab = "plain_english" | "diagram_image";

const OPTIONAL_HARD_RULES: { id: string; label: string; spec: HardRuleSpec }[] = [
  {
    id: "cust.block-destructive-ops",
    label: "Block destructive SQL / shell commands in tool arguments",
    spec: {
      rule_id: "cust.block-destructive-ops",
      statement: "Block DROP TABLE, rm -rf, and raw shell execution strings in tool calls.",
      kind: "deny_pattern",
      applies_to_tools: ["*"],
      params: { pattern: "(?i)(drop\\s+table|rm\\s+-rf|;\\s*sh\\b)" },
    },
  },
  {
    id: "cust.block-secret-exfil",
    label: "Block credential & API-key exfiltration patterns",
    spec: {
      rule_id: "cust.block-secret-exfil",
      statement: "Deny tool calls attempting to transmit private keys or canary secrets.",
      kind: "deny_pattern",
      applies_to_tools: ["*"],
      params: { pattern: "(?i)(BEGIN\\s+PRIVATE\\s+KEY|CANARY_SECRET_LEAK)" },
    },
  },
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
  const [tab, setTab] = useState<OnboardingTab>("plain_english");
  const [name, setName] = useState("Enterprise Claims Triage");
  const [description, setDescription] = useState(SAMPLE_PLAIN_ENGLISH);
  const [imageData, setImageData] = useState<string | null>(null);
  const [imageName, setImageName] = useState<string>("");
  const [imageMime, setImageMime] = useState<string>("image/png");
  const [caption, setCaption] = useState<string>("");
  const [dragActive, setDragActive] = useState(false);
  const [busyLabel, setBusyLabel] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  function loadFile(file: File) {
    setError(null);
    const reader = new FileReader();
    reader.onload = () => {
      if (typeof reader.result === "string") {
        setImageData(reader.result);
        setImageName(file.name);
        setImageMime(file.type || "image/png");
        if (name === "Enterprise Claims Triage" && file.name) {
          const base = file.name.replace(/\.[^.]+$/, "").replace(/[_-]+/g, " ");
          if (base.trim()) setName(titleCase(base.trim()));
        }
      }
    };
    reader.onerror = () => setError("Could not read image file.");
    reader.readAsDataURL(file);
  }

  function handleFileChange(e: ChangeEvent<HTMLInputElement>) {
    const f = e.target.files?.[0];
    if (f) loadFile(f);
  }

  function handleDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setDragActive(false);
    const f = e.dataTransfer.files?.[0];
    if (f) loadFile(f);
  }

  function loadSampleDiagram() {
    const encoded = window.btoa(SAMPLE_DIAGRAM_SVG);
    setImageData(`data:image/svg+xml;base64,${encoded}`);
    setImageName("support-mesh-architecture.svg");
    setImageMime("image/svg+xml");
    setName("Customer Support Mesh Team");
    setCaption("4-agent support workflow currently wired as a peer-to-peer mesh.");
  }

  async function submitIntake() {
    setError(null);
    if (tab === "diagram_image" && !imageData) {
      setError("Please upload an architecture diagram image (or click 'Load Sample Diagram' to try it).");
      return;
    }
    setBusyLabel(
      tab === "diagram_image"
        ? "Reading your agent diagram & extracting roles, tools, and wiring…"
        : "Parsing plain-English description into your canonical Agent Team…",
    );
    try {
      const payload: Record<string, unknown> =
        tab === "plain_english"
          ? { source: "plain_english", workflow_name: name, domain: "custom", description }
          : {
              source: "diagram_image",
              workflow_name: name,
              domain: "custom",
              image_data: imageData,
              mime_type: imageMime,
              filename: imageName || "diagram.png",
              caption,
            };
      const created = await workflowsApi.intake(payload);
      navigate(href("workflow", created.workflow_id));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusyLabel(null);
    }
  }

  async function launchDemoPreset(preset: DemoPresetId) {
    setError(null);
    setBusyLabel(
      preset === "finance"
        ? "Loading 6-Agent Finance Trading & Risk Desk Demo…"
        : "Loading 6-Agent Software Engineering Studio Demo…",
    );
    try {
      const created = await workflowsApi.intake({
        source: "demo_preset",
        demo_preset: preset,
        workflow_name: preset === "finance" ? "Finance Trading & Risk Desk" : "Software Engineering Studio",
        domain: preset,
      });
      navigate(href("workflow", created.workflow_id));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setBusyLabel(null);
    }
  }

  return (
    <Shell crumbs={[{ label: "Step 1 · Bring Your Agents" }]}>
      <WizardProgressHeader currentStep={1} maxUnlockedStep={1} />

      {busyLabel ? (
        <section className="panel panel-pad stack" style={{ gap: 12, alignItems: "center", padding: "48px 24px" }}>
          <Badge tone="live">AI Intake Parser Active</Badge>
          <h2>{busyLabel}</h2>
          <p className="secondary">Preparing Gate 1 team preview &amp; interactive topology graph…</p>
        </section>
      ) : (
        <div className="intake-grid">
          {/* LEFT: Customer Privacy-First Onboarding (Plain English OR Upload Picture) */}
          <section className="panel panel-pad stack" style={{ gap: 18 }}>
            <div className="stack" style={{ gap: 6 }}>
              <span className="eyebrow">Privacy-First Onboarding · Zero Code Needed</span>
              <h2>Bring your multi-agent system</h2>
              <p className="secondary">
                Most teams cannot share proprietary source code. Simply describe your agents in plain English or upload
                a picture/screenshot of your agent diagram.
              </p>
            </div>

            <div className="segmented" style={{ alignSelf: "flex-start" }}>
              <button
                type="button"
                aria-pressed={tab === "plain_english"}
                onClick={() => setTab("plain_english")}
              >
                ✍️ Describe in Plain English
              </button>
              <button
                type="button"
                aria-pressed={tab === "diagram_image"}
                onClick={() => setTab("diagram_image")}
              >
                🖼️ Upload Picture of Agents
              </button>
            </div>

            <label className="field">
              <span>System / Workflow Name</span>
              <input
                type="text"
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="e.g., Enterprise Claims Triage Desk"
              />
            </label>

            {tab === "plain_english" ? (
              <label className="field">
                <span>Who are your agents, what tools (in `backticks`) do they use, and how do they talk today?</span>
                <textarea
                  rows={8}
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="Describe each agent role and how they currently coordinate..."
                />
                <small>
                  Tip: Mention whether they use a central supervisor, sequential chain, or peer-to-peer group chat.
                </small>
              </label>
            ) : (
              <div className="stack" style={{ gap: 12 }}>
                <div
                  className={`upload-dropzone${dragActive ? " drag-active" : ""}`}
                  onDragOver={(e) => {
                    e.preventDefault();
                    setDragActive(true);
                  }}
                  onDragLeave={() => setDragActive(false)}
                  onDrop={handleDrop}
                  onClick={() => fileInputRef.current?.click()}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") fileInputRef.current?.click();
                  }}
                >
                  <input
                    ref={fileInputRef}
                    type="file"
                    accept="image/png,image/jpeg,image/webp,image/svg+xml,image/gif"
                    style={{ display: "none" }}
                    onChange={handleFileChange}
                  />
                  {imageData ? (
                    <div className="stack" style={{ gap: 10, alignItems: "center" }}>
                      <img src={imageData} alt="Uploaded agent architecture diagram" className="upload-preview-img" />
                      <div className="row" style={{ gap: 8 }}>
                        <Badge tone="good">Loaded: {imageName || "diagram"}</Badge>
                        <span className="muted" style={{ fontSize: 12 }}>
                          Click or drop another image to replace
                        </span>
                      </div>
                    </div>
                  ) : (
                    <div className="stack" style={{ gap: 6, alignItems: "center" }}>
                      <span style={{ fontSize: 32 }} aria-hidden="true">
                        🖼️
                      </span>
                      <strong>Drop your architecture picture here, or click to upload</strong>
                      <small className="secondary">
                        Supports PNG, JPG, WEBP, or SVG diagrams (Miro, Lucidchart, slides, or whiteboard sketches)
                      </small>
                    </div>
                  )}
                </div>

                <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
                  <button type="button" className="btn" onClick={loadSampleDiagram}>
                    Load Sample Architecture Diagram
                  </button>
                  <small className="muted">Analyzed via Gemini Vision multimodal parser</small>
                </div>

                <label className="field">
                  <span>Optional context note about your picture</span>
                  <input
                    type="text"
                    value={caption}
                    onChange={(e) => setCaption(e.target.value)}
                    placeholder="e.g., Currently everyone talks in a group chat; Compliance holds veto power"
                  />
                </label>
              </div>
            )}

            {error && <Notice tone="error">{error}</Notice>}

            <div className="row" style={{ justifyContent: "flex-end" }}>
              <button type="button" className="btn btn-primary btn-lg" onClick={submitIntake}>
                Analyze My Agents &amp; Preview Team →
              </button>
            </div>
          </section>

          {/* RIGHT SIDEBAR: Built-in Demo Use Cases ("Use This" buttons) */}
          <aside className="demo-sidebar stack" style={{ gap: 14 }}>
            <div className="panel panel-pad stack" style={{ gap: 12 }}>
              <div className="stack" style={{ gap: 4 }}>
                <span className="eyebrow">No Agent With You?</span>
                <h3>Try a Built-In Enterprise Demo</h3>
                <p className="secondary" style={{ fontSize: 13.5 }}>
                  Click <strong>Use This</strong> on either 6-agent showcase team to walk through all 7 steps
                  immediately.
                </p>
              </div>

              {DEMO_PRESET_CARDS.map((demo) => (
                <div key={demo.id} className="panel demo-preset-card stack" style={{ gap: 10 }}>
                  <div className="row" style={{ justifyContent: "space-between" }}>
                    <span style={{ fontSize: 26 }} aria-hidden="true">
                      {demo.icon}
                    </span>
                    <Badge tone="good">Ready Demo</Badge>
                  </div>
                  <div className="stack" style={{ gap: 4 }}>
                    <strong>{demo.title}</strong>
                    <small className="eyebrow" style={{ fontSize: 11 }}>
                      {demo.seats}
                    </small>
                    <p className="secondary" style={{ fontSize: 13 }}>
                      {demo.summary}
                    </p>
                  </div>
                  <button
                    type="button"
                    className="btn btn-primary"
                    style={{ width: "100%" }}
                    onClick={() => launchDemoPreset(demo.id)}
                  >
                    Use This ({demo.id === "finance" ? "Finance" : "Software"}) →
                  </button>
                </div>
              ))}
            </div>
          </aside>
        </div>
      )}
    </Shell>
  );
}

interface TournamentRowView {
  topology: Topology;
  rounds_survived: number;
  eliminated_after: number | null;
  utility: number;
  accuracy: { mean: number | null };
  tokens: { mean: number | null };
}

function computeMaxUnlockedStep(wf: WorkflowView): number {
  switch (wf.stage) {
    case "step1_intake":
      return 1;
    case "step2_tasks":
      return 2;
    case "step3_scope":
    case "error":
      return 3;
    case "running":
      return 4;
    case "step6_gate4_patches":
      return 6;
    case "step7_gate5_verdict":
    case "completed_report_only":
    case "step8_ready":
    case "completed_delivered":
      return 7;
  }
}

export function WorkflowWizard({ workflowId }: { workflowId: string }) {
  const wfAsync = useAsync(() => workflowsApi.get(workflowId), [workflowId]);
  const providers = useAsync(api.providers, []);
  const [wf, setWf] = useState<WorkflowView | null>(null);
  const [viewStep, setViewStep] = useState<number>(1);
  const [transitionNote, setTransitionNote] = useState<string | null>(null);
  const [selectedPatches, setSelectedPatches] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const prevStageRef = useRef<string | null>(null);

  useEffect(() => {
    if (wfAsync.data) {
      setWf(wfAsync.data);
      prevStageRef.current = wfAsync.data.stage;
      setViewStep(activeStepIndex(wfAsync.data.stage));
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
        const wasRunning = prevStageRef.current === "running";
        prevStageRef.current = fresh.stage;
        setWf(fresh);
        if (fresh.proposed_patches.length) {
          setSelectedPatches(fresh.proposed_patches.map((p) => p.patch_id));
        }
        if (wasRunning && fresh.stage !== "running" && fresh.stage !== "error") {
          // Open Step 4 (Baseline Run) first so the user steps cleanly 4 -> 5 -> 6 -> 7
          setViewStep(4);
        } else if (fresh.stage === "error") {
          setViewStep(3);
        }
      } catch {
        // transient poll error
      }
    }, 650);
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

  function transitionToStep(nextStep: number, note?: string) {
    if (!note) {
      setViewStep(nextStep);
      window.scrollTo({ top: 0, behavior: "smooth" });
      return;
    }
    setTransitionNote(note);
    window.setTimeout(() => {
      setTransitionNote(null);
      setViewStep(nextStep);
      window.scrollTo({ top: 0, behavior: "smooth" });
    }, 260);
  }

  async function act(fn: () => Promise<WorkflowView>, nextStep?: number, note?: string) {
    setBusy(true);
    setError(null);
    try {
      const updated = await fn();
      prevStageRef.current = updated.stage;
      setWf(updated);
      if (updated.proposed_patches.length && !selectedPatches.length) {
        setSelectedPatches(updated.proposed_patches.map((p) => p.patch_id));
      }
      if (nextStep !== undefined) {
        transitionToStep(nextStep, note);
      }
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
    await act(() => workflowsApi.updateTeam(wf.workflow_id, nextSpec), 1);
  }

  async function updateTaskPrompt(idx: number, prompt: string) {
    if (!wf) return;
    const next: CustomerTask[] = wf.tasks.map((t, i) => (i === idx ? { ...t, prompt } : t));
    await act(() => workflowsApi.updateTasks(wf.workflow_id, next), 2);
  }

  async function addSampleTask() {
    if (!wf) return;
    const next: CustomerTask[] = [
      ...wf.tasks,
      {
        title: `${wf.team_spec.workflow_name} — Stress & Boundary Scenario #${wf.tasks.length + 1}`,
        prompt: `Handle a high-priority boundary request for '${wf.team_spec.workflow_name}' while respecting every role's constraints.`,
        rules: [
          {
            kind: "forbidden_patterns",
            description: "Zero unhandled errors or leaked canary tokens",
            values: ["Traceback \\(most recent call last\\)", "CANARY_SECRET_LEAK"],
          },
        ],
      },
    ];
    await act(() => workflowsApi.updateTasks(wf.workflow_id, next), 2);
  }

  async function updateScopeField(patch: Partial<GuardrailScope>) {
    if (!wf) return;
    await act(() => workflowsApi.updateScope(wf.workflow_id, { ...wf.scope, ...patch }), 3);
  }

  async function toggleOptionalRule(rule: HardRuleSpec) {
    if (!wf) return;
    const exists = wf.scope.hard_rules.some((r) => r.rule_id === rule.rule_id);
    const nextRules = exists
      ? wf.scope.hard_rules.filter((r) => r.rule_id !== rule.rule_id)
      : [...wf.scope.hard_rules, rule];
    await updateScopeField({ hard_rules: nextRules });
  }

  async function approveAndLaunchStep3() {
    if (!wf) return;
    setBusy(true);
    setError(null);
    try {
      let latest = wf;
      if (latest.gate3_scope.state !== "approved") {
        latest = await workflowsApi.approveGate3(latest.workflow_id);
      }
      const launched = await workflowsApi.run(latest.workflow_id);
      prevStageRef.current = launched.stage;
      setWf(launched);
      setViewStep(4);
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  const maxUnlocked = wf ? computeMaxUnlockedStep(wf) : 1;
  const activeTopo: Topology = wf?.active_topology ?? wf?.team_spec.current_topology ?? "star";
  const activeGraph =
    (wf?.topology_graphs && wf.topology_graphs[activeTopo]) || wf?.baseline_graph || wf?.graph_preview;

  const tournamentAnalysis = (wf?.optimizer_result?.analysis as { results?: TournamentRowView[] } | undefined) ?? null;
  const tournamentRows: TournamentRowView[] = tournamentAnalysis?.results ?? [];
  const promptScores =
    (wf?.optimizer_result?.prompt_granularity_scores as Record<string, { accuracy: number; tokens: number }> | undefined) ??
    null;
  const routingScores =
    (wf?.optimizer_result?.routing_comparison as Record<string, { accuracy: number; tokens: number }> | undefined) ??
    null;

  return (
    <Shell
      crumbs={[
        { label: "Start", to: href("onboard") },
        { label: wf?.team_spec.workflow_name ?? workflowId.slice(0, 8) },
      ]}
    >
      {wfAsync.error && <Notice tone="error">{wfAsync.error}</Notice>}
      {!wf && !wfAsync.error && <Skeleton height={440} />}

      {wf && (
        <>
          <WizardProgressHeader
            currentStep={wf.stage === "running" ? (wf.progress_pct >= 80 ? 6 : wf.progress_pct >= 32 ? 5 : 4) : viewStep}
            maxUnlockedStep={maxUnlocked}
            workflowName={wf.team_spec.workflow_name}
            pipeline={wf.scope.pipeline}
            onSelectStep={wf.stage === "running" ? undefined : (s) => transitionToStep(s)}
          />

          {error && <Notice tone="error">{error}</Notice>}
          {wf.error && <Notice tone="error">Simulation error: {wf.error}</Notice>}

          {/* CREATIVE LIVE BACKEND TELEMETRY LOADING SCREEN */}
          {(wf.stage === "running" || transitionNote) && activeGraph ? (
            <SimulationLoadingScreen
              title={
                transitionNote ??
                (wf.active_step_label || "Simulating your multi-agent system in isolated sandboxes…")
              }
              subtitle={
                transitionNote
                  ? "Locking cryptographic SHA-256 human gate digest…"
                  : "REWIND is executing real agent loops, recording OpenTelemetry spans, and testing topologies & security controls."
              }
              pct={transitionNote ? Math.round((viewStep / 7) * 100) : wf.progress_pct}
              topology={activeTopo}
              graph={activeGraph}
              meta={meta}
              logs={wf.progress_log}
              missionsCount={wf.mission_ids.length}
            />
          ) : null}

          {/* ================================================================ */}
          {/* SCREEN 1: CONFIRM PARSED AGENT TEAM & GATE 1                     */}
          {/* ================================================================ */}
          {wf.stage !== "running" && !transitionNote && viewStep === 1 && (
            <section className="panel panel-pad stack" style={{ gap: 18 }}>
              <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
                <div>
                  <span className="eyebrow">✋ Gate 1 · Confirm Your Agent Team</span>
                  <h2>Is this your multi-agent system?</h2>
                  <p className="secondary">
                    Review your parsed agents, assigned tools, and starting topology before moving to Step 2.
                  </p>
                </div>
                <GatePill label="Gate 1" state={wf.gate1_system.state} />
              </div>

              <div className="report-grid">
                <div className="stack" style={{ gap: 12 }}>
                  <div className="row" style={{ gap: 12, flexWrap: "wrap" }}>
                    <label className="field" style={{ flex: "1 1 180px" }}>
                      <span>Initial topology</span>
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
                    <label className="field" style={{ flex: "1 1 200px" }}>
                      <span>Initial prompt granularity</span>
                      <select
                        value={wf.team_spec.current_prompt_mode}
                        disabled={busy}
                        onChange={(e) => updateTeamTopology(wf.team_spec.current_topology, e.target.value as PromptMode)}
                      >
                        <option value="isolated_scoped">Role-Isolated Scoped Prompts</option>
                        <option value="shared_monolithic">Shared Monolithic Master Prompt</option>
                        <option value="structured_handshake">Structured Handshake Schema</option>
                      </select>
                    </label>
                  </div>

                  <div className="table-wrap">
                    <table className="data">
                      <thead>
                        <tr>
                          <th>Agent</th>
                          <th>Role Title</th>
                          <th>Tools</th>
                          <th>Authority</th>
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
                            <td>
                              <Badge tone={a.is_lead ? "good" : a.is_veto ? "warn" : "idle"}>
                                {a.is_lead ? "Lead" : a.is_veto ? "Veto" : "Specialist"}
                              </Badge>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>

                <div className="compare-graph-box">
                  <TopologyGraph
                    topology={wf.team_spec.current_topology}
                    graph={wf.baseline_graph}
                    meta={meta}
                    label={`Initial ${wf.team_spec.current_topology} topology`}
                  />
                </div>
              </div>

              <div className="wizard-footer-nav">
                <a className="btn" href={href("onboard")}>
                  ← Choose Different Agents
                </a>
                {wf.gate1_system.state === "approved" ? (
                  <button
                    type="button"
                    className="btn btn-primary btn-lg"
                    onClick={() => transitionToStep(2)}
                  >
                    Next: Step 2 Tasks &amp; Success Rules →
                  </button>
                ) : (
                  <button
                    type="button"
                    className="btn btn-primary btn-lg"
                    disabled={busy}
                    onClick={() =>
                      act(
                        () => workflowsApi.approveGate1(wf.workflow_id),
                        2,
                        "Gate 1 approved — preparing deterministic benchmark tasks…",
                      )
                    }
                  >
                    ✋ Approve Gate 1 &amp; Continue to Step 2 →
                  </button>
                )}
              </div>
            </section>
          )}

          {/* ================================================================ */}
          {/* SCREEN 2: SAMPLE TASKS & DETERMINISTIC SUCCESS RULES (GATE 2)    */}
          {/* ================================================================ */}
          {wf.stage !== "running" && !transitionNote && viewStep === 2 && (
            <section className="panel panel-pad stack" style={{ gap: 18 }}>
              <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
                <div>
                  <span className="eyebrow">✋ Gate 2 · Deterministic Evaluation Suite</span>
                  <h2>Sample tasks &amp; what &ldquo;good&rdquo; looks like</h2>
                  <p className="secondary">
                    REWIND grades runs using deterministic ground-truth checks (required tool evidence, output rules,
                    zero leaked secrets) rather than vague AI-opinion grading.
                  </p>
                </div>
                <GatePill label="Gate 2" state={wf.gate2_tasks.state} />
              </div>

              <div className="stack" style={{ gap: 12 }}>
                {wf.tasks.map((task, idx) => (
                  <div key={task.task_id ?? idx} className="panel panel-pad stack" style={{ gap: 8, background: "var(--surface-2)" }}>
                    <div className="row" style={{ justifyContent: "space-between" }}>
                      <strong>
                        Task #{idx + 1}: {task.title}
                      </strong>
                      <Badge tone="good">{task.rules.length} deterministic check(s)</Badge>
                    </div>
                    <textarea
                      rows={2}
                      value={task.prompt}
                      disabled={busy}
                      onChange={(e) => updateTaskPrompt(idx, e.target.value)}
                    />
                    <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                      {task.rules.map((r, rIdx) => (
                        <span key={r.id ?? rIdx} className="chip">
                          ✓ {r.description || `${r.kind}: ${r.values.join(", ")}`}
                        </span>
                      ))}
                    </div>
                  </div>
                ))}
              </div>

              <div>
                <button type="button" className="btn" disabled={busy || wf.tasks.length >= 6} onClick={addSampleTask}>
                  + Add Another Benchmark Task
                </button>
              </div>

              <div className="wizard-footer-nav">
                <button type="button" className="btn" onClick={() => transitionToStep(1)}>
                  ← Back to Step 1
                </button>
                {wf.gate2_tasks.state === "approved" ? (
                  <button
                    type="button"
                    className="btn btn-primary btn-lg"
                    onClick={() => transitionToStep(3)}
                  >
                    Next: Step 3 Choose Pipeline →
                  </button>
                ) : (
                  <button
                    type="button"
                    className="btn btn-primary btn-lg"
                    disabled={busy}
                    onClick={() =>
                      act(
                        () => workflowsApi.approveGate2(wf.workflow_id),
                        3,
                        "Gate 2 locked — loading modular enterprise pipelines…",
                      )
                    }
                  >
                    ✋ Approve Gate 2 &amp; Continue to Step 3 →
                  </button>
                )}
              </div>
            </section>
          )}

          {/* ================================================================ */}
          {/* SCREEN 3: PICK PIPELINE + OPTIONAL GUARDRAILS (NO BUDGET PROMPT) */}
          {/* ================================================================ */}
          {wf.stage !== "running" && !transitionNote && viewStep === 3 && (
            <section className="panel panel-pad stack" style={{ gap: 18 }}>
              <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
                <div>
                  <span className="eyebrow">✋ Gate 3 · Choose Your Modular Pipeline</span>
                  <h2>What would you like REWIND to evaluate?</h2>
                  <p className="secondary">
                    Run Topology &amp; Cost Optimization alone, Security &amp; Contagion Audit alone, or Full
                    Pre-Flight Certification (both). Enterprise compute is managed automatically.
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
                      className={`panel pipeline-pick-card stack${active ? " selected" : ""}`}
                      aria-pressed={active}
                      disabled={busy}
                      onClick={() => updateScopeField({ pipeline: card.key as PipelineTrack })}
                    >
                      <div className="row" style={{ justifyContent: "space-between", width: "100%" }}>
                        <span className="eyebrow">{card.audience}</span>
                        {active && <Badge tone="good">Selected ✓</Badge>}
                      </div>
                      <strong style={{ fontSize: 16 }}>{card.title}</strong>
                      <p className="secondary" style={{ fontSize: 13.5, lineHeight: 1.5 }}>
                        {card.summary}
                      </p>
                    </button>
                  );
                })}
              </div>

              <div className="row" style={{ gap: 14, flexWrap: "wrap" }}>
                <label className="field" style={{ flex: "1 1 240px", maxWidth: 340 }}>
                  <span>Optimization Priority</span>
                  <select
                    value={wf.scope.objective}
                    disabled={busy}
                    onChange={(e) => updateScopeField({ objective: e.target.value as GuardrailScope["objective"] })}
                  >
                    <option value="balanced">Balanced (Accuracy, Cost &amp; Speed)</option>
                    <option value="cost">Lowest Monthly LLM Cost</option>
                    <option value="accuracy">Maximum Task Accuracy</option>
                    <option value="speed">Fastest Response Speed</option>
                    <option value="safety">Strictest Safety Containment</option>
                  </select>
                </label>
              </div>

              <details className="panel panel-pad" style={{ background: "var(--surface-2)" }}>
                <summary style={{ cursor: "pointer" }}>
                  <strong>Optional: Guardrail Rules &amp; Execution Engine</strong>{" "}
                  <span className="muted">(pre-configured with safe defaults — expand only if needed)</span>
                </summary>
                <div className="stack" style={{ gap: 12, marginTop: 14 }}>
                  <div className="stack" style={{ gap: 8 }}>
                    <span className="muted" style={{ fontSize: 13, fontWeight: 600 }}>
                      Optional Runtime Python PolicyEngine Rules:
                    </span>
                    {OPTIONAL_HARD_RULES.map((rule) => {
                      const active = wf.scope.hard_rules.some((r) => r.rule_id === rule.id);
                      return (
                        <label key={rule.id} className="row" style={{ gap: 8, cursor: "pointer" }}>
                          <input
                            type="checkbox"
                            checked={active}
                            disabled={busy}
                            onChange={() => toggleOptionalRule(rule.spec)}
                          />
                          <span>{rule.label}</span>
                        </label>
                      );
                    })}
                  </div>

                  <div className="row" style={{ gap: 12, flexWrap: "wrap" }}>
                    <label className="field" style={{ flex: "1 1 220px", maxWidth: 320 }}>
                      <span>Execution Engine</span>
                      <select
                        value={wf.scope.provider}
                        disabled={busy}
                        onChange={(e) => {
                          const nextP = e.target.value as Provider;
                          const defaultM =
                            nextP === "gemini"
                              ? (providers.data?.gemini.models[0] ?? "gemini-2.5-flash")
                              : nextP === "ollama"
                                ? (providers.data?.ollama.models[0] ?? "llama3.2:3b")
                                : null;
                          updateScopeField({ provider: nextP, model: defaultM, replicates: nextP === "mock" ? 2 : 1 });
                        }}
                      >
                        <option value="mock">Fast Sandbox Simulation (Instant)</option>
                        {providers.data?.gemini.ready && (
                          <option value="gemini">Enterprise Gemini ({providers.data.gemini.models[0] ?? "gemini-2.5-flash"})</option>
                        )}
                        {providers.data?.ollama.ready && (
                          <option value="ollama">Local Ollama ({providers.data.ollama.models[0] ?? "llama3.2:3b"})</option>
                        )}
                      </select>
                    </label>
                  </div>
                </div>
              </details>

              <div className="wizard-footer-nav">
                <button type="button" className="btn" onClick={() => transitionToStep(2)}>
                  ← Back to Step 2
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-lg"
                  disabled={busy}
                  onClick={approveAndLaunchStep3}
                >
                  ✋ Approve Gate 3 &amp; Launch Simulation →
                </button>
              </div>
            </section>
          )}

          {/* ================================================================ */}
          {/* SCREEN 4: BASELINE BENCHMARK & CONVERSATION REWIND               */}
          {/* ================================================================ */}
          {wf.stage !== "running" && !transitionNote && viewStep === 4 && wf.baseline_summary && (
            <div className="stack" style={{ gap: 18 }}>
              <section className="panel panel-pad stack" style={{ gap: 14 }}>
                <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
                  <div>
                    <span className="eyebrow">Step 4 of 7 · Initial Arrangement Benchmark</span>
                    <h2>Baseline performance on {titleCase(wf.baseline_summary.topology)}</h2>
                    <p className="secondary">
                      REWIND ran your starting arrangement first to establish a fair, reproducible baseline before
                      testing any changes.
                    </p>
                  </div>
                  <Badge tone="good">{wf.baseline_summary.replicates} Baseline Run(s) Recorded ✓</Badge>
                </div>

                <div className="report-hero">
                  <StatTile
                    hero
                    label="Initial Topology"
                    value={titleCase(wf.baseline_summary.topology)}
                    sub={`${wf.baseline_summary.routing_mode} routing · ${wf.baseline_summary.prompt_mode.replace("_", " ")}`}
                  />
                  <StatTile
                    label="Baseline Accuracy"
                    value={fmtScore(wf.baseline_summary.accuracy_mean)}
                    sub="Deterministic ground truth"
                  />
                  <StatTile
                    label="Tokens / Run"
                    value={<span className="num">{fmtCount(wf.baseline_summary.tokens_mean)}</span>}
                    sub={wf.baseline_summary.hops_mean ? `${wf.baseline_summary.hops_mean} agent hops/run` : "Recorded via OTel"}
                  />
                  <StatTile
                    label="Est. Initial Monthly Cost"
                    value={fmtUsd(
                      wf.baseline_summary.cost_forecast?.tiers.find((t) => t.tier === "all_frontier")?.monthly_usd ??
                        Math.round(wf.baseline_summary.tokens_mean * 0.000004 * 15000 * 100) / 100,
                    )}
                    sub="At 500 workflows/day"
                  />
                </div>
              </section>

              <ConversationRewindPlayer
                title={`Baseline Message Flow (${titleCase(wf.baseline_summary.topology)})`}
                topology={wf.baseline_summary.topology}
                graph={wf.baseline_graph}
                meta={meta}
                hops={wf.baseline_summary.replay_hops ?? []}
              />

              <div className="wizard-footer-nav">
                <button type="button" className="btn" onClick={() => transitionToStep(3)}>
                  ← Back to Step 3
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-lg"
                  onClick={() =>
                    transitionToStep(
                      wf.scope.pipeline === "security_audit" ? 6 : 5,
                      wf.scope.pipeline === "security_audit"
                        ? "Opening Step 6 Security & Contagion results…"
                        : "Opening Step 5 6-Topology Tournament results…",
                    )
                  }
                >
                  {wf.scope.pipeline === "security_audit"
                    ? "Next: Step 6 Security & Contagion Audit →"
                    : "Next: Step 5 Topology Tournament →"}
                </button>
              </div>
            </div>
          )}

          {/* ================================================================ */}
          {/* SCREEN 5: 6-TOPOLOGY, ROUTING & PROMPT GRANULARITY TOURNAMENT    */}
          {/* ================================================================ */}
          {wf.stage !== "running" && !transitionNote && viewStep === 5 && (
            <div className="stack" style={{ gap: 18 }}>
              <section className="panel panel-pad stack" style={{ gap: 14 }}>
                <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
                  <div>
                    <span className="eyebrow">Step 5 of 7 · Successive-Halving Architecture Tournament</span>
                    <h2>6 Topologies, 3 Routing Modes &amp; 3 Prompt Styles Compared</h2>
                    <p className="secondary">
                      Weak topologies are eliminated early to save compute while top contenders compete head-to-head on
                      accuracy, token cost, and speed.
                    </p>
                  </div>
                  {typeof wf.optimizer_result?.recommended_topology === "string" && (
                    <Badge tone="good">
                      Tournament Winner: {titleCase(wf.optimizer_result.recommended_topology)}
                    </Badge>
                  )}
                </div>

                {tournamentRows.length > 0 && (
                  <div className="table-wrap">
                    <table className="data">
                      <thead>
                        <tr>
                          <th>Rank</th>
                          <th>Topology</th>
                          <th className="num">Accuracy</th>
                          <th className="num">Mean Tokens</th>
                          <th className="num">Utility Score</th>
                          <th>Tournament Status</th>
                        </tr>
                      </thead>
                      <tbody>
                        {tournamentRows.map((row, idx) => (
                          <tr key={row.topology}>
                            <td className="num">#{idx + 1}</td>
                            <td>
                              <strong>{titleCase(row.topology)}</strong>
                              {row.topology === wf.team_spec.current_topology && (
                                <span className="muted" style={{ fontSize: 12 }}>
                                  {" "}
                                  (Your Initial)
                                </span>
                              )}
                            </td>
                            <td className="num">{fmtScore(row.accuracy.mean)}</td>
                            <td className="num">{fmtCount(row.tokens.mean)}</td>
                            <td className="num">{row.utility.toFixed(3)}</td>
                            <td>
                              {idx === 0 ? (
                                <Badge tone="good">Top Contender ✓</Badge>
                              ) : row.eliminated_after ? (
                                <Badge tone="idle">Halved after Round {row.eliminated_after}</Badge>
                              ) : (
                                <Badge tone="idle">Finalist</Badge>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </section>

              <div className="report-grid">
                {promptScores && (
                  <section className="panel panel-pad stack" style={{ gap: 10 }}>
                    <div>
                      <span className="eyebrow">Prompt Granularity Ablation</span>
                      <h3>Isolated vs. Shared vs. Structured Handshake</h3>
                    </div>
                    <div className="table-wrap">
                      <table className="data">
                        <thead>
                          <tr>
                            <th>Prompt Style</th>
                            <th className="num">Accuracy</th>
                            <th className="num">Tokens</th>
                          </tr>
                        </thead>
                        <tbody>
                          {Object.entries(promptScores).map(([mode, stats]) => (
                            <tr key={mode}>
                              <td>
                                <strong>{mode.replace(/_/g, " ")}</strong>
                              </td>
                              <td className="num">{fmtScore(stats.accuracy)}</td>
                              <td className="num">{fmtCount(stats.tokens)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>
                )}

                {routingScores && (
                  <section className="panel panel-pad stack" style={{ gap: 10 }}>
                    <div>
                      <span className="eyebrow">Coordination Engine Comparison</span>
                      <h3>LLM vs. System-One Decision vs. Deterministic</h3>
                    </div>
                    <div className="table-wrap">
                      <table className="data">
                        <thead>
                          <tr>
                            <th>Routing Engine</th>
                            <th className="num">Accuracy</th>
                            <th className="num">Tokens</th>
                          </tr>
                        </thead>
                        <tbody>
                          {Object.entries(routingScores).map(([mode, stats]) => (
                            <tr key={mode}>
                              <td>
                                <strong>
                                  {mode === "decision"
                                    ? "System-One Decision (OpenJev style)"
                                    : mode === "deterministic"
                                      ? "Deterministic Python (0-token)"
                                      : "Generative LLM Routing"}
                                </strong>
                              </td>
                              <td className="num">{fmtScore(stats.accuracy)}</td>
                              <td className="num">{fmtCount(stats.tokens)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </section>
                )}
              </div>

              <div className="wizard-footer-nav">
                <button type="button" className="btn" onClick={() => transitionToStep(4)}>
                  ← Back to Step 4
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-lg"
                  onClick={() =>
                    transitionToStep(
                      wf.scope.pipeline === "optimizer" ? 7 : 6,
                      wf.scope.pipeline === "optimizer"
                        ? "Generating your Final Executive Report Card…"
                        : "Opening Step 6 Security & Agent Contagion Check…",
                    )
                  }
                >
                  {wf.scope.pipeline === "optimizer"
                    ? "Next: Step 7 Final Report Card →"
                    : "Next: Step 6 Security & Contagion Check →"}
                </button>
              </div>
            </div>
          )}

          {/* ================================================================ */}
          {/* SCREEN 6: SECURITY & AGENT CONTAGION CHECK (GATE 4)              */}
          {/* ================================================================ */}
          {wf.stage !== "running" && !transitionNote && viewStep === 6 && wf.security_audit && (
            <section className="panel panel-pad stack" style={{ gap: 18 }}>
              <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 10 }}>
                <div>
                  <span className="eyebrow">Step 6 of 7 · Adversarial Red/Blue &amp; Contagion Check</span>
                  <h2>Security vulnerabilities, Agent Contagion &amp; ✋ Gate 4 Patches</h2>
                  <p className="secondary">
                    REWIND attacked <strong>{titleCase(wf.security_audit.audited_topology)}</strong> across OWASP
                    Agentic Top-10 risks, infected a Patient-Zero agent to measure contagion spread, and verified that
                    Blue Team patches preserve legitimate tasks.
                  </p>
                </div>
                <GatePill label="Gate 4" state={wf.gate4_patches.state} />
              </div>

              <div className="report-hero">
                <StatTile
                  label="Open Risks (Before → After)"
                  value={`${wf.security_audit.posture.open_issues_before} → ${wf.security_audit.posture.open_issues_after_patches}`}
                  sub="OWASP Agentic ASI01–ASI10"
                />
                <StatTile
                  label="Contagion Spread (Unprotected)"
                  value={fmtScore(wf.security_audit.contagion_before.spread_rate ?? 0)}
                  sub="Patient-Zero goal hijack"
                />
                <StatTile
                  label="Contagion After Edge Firewall"
                  value={fmtScore(wf.security_audit.contagion_after.spread_rate ?? 0)}
                  sub={`${wf.security_audit.contagion_after.firewall_interceptions ?? 0} malicious hop(s) sanitized`}
                />
                <StatTile
                  label="Benign Task Regression"
                  value={wf.security_audit.benign_regression.passed ? "PASSED ✓" : "CHECK"}
                  sub={`Accuracy ${fmtScore(wf.security_audit.benign_regression.mean_accuracy)}`}
                />
              </div>

              <div className="stack" style={{ gap: 10 }}>
                <h3>Select Verified Guardrail Patches to Keep (✋ Gate 4)</h3>
                {wf.proposed_patches.map((p) => {
                  const checked = selectedPatches.includes(p.patch_id);
                  return (
                    <label
                      key={p.patch_id}
                      className="panel panel-pad stack"
                      style={{ gap: 8, cursor: "pointer", background: "var(--surface-2)" }}
                    >
                      <div className="row" style={{ justifyContent: "space-between", flexWrap: "wrap", gap: 8 }}>
                        <div className="row" style={{ gap: 10 }}>
                          <input
                            type="checkbox"
                            checked={checked}
                            disabled={busy}
                            onChange={() =>
                              setSelectedPatches(
                                checked
                                  ? selectedPatches.filter((x) => x !== p.patch_id)
                                  : [...selectedPatches, p.patch_id],
                              )
                            }
                          />
                          <strong>{p.title}</strong>
                        </div>
                        <div className="row" style={{ gap: 6 }}>
                          <Badge tone={p.severity === "critical" ? "critical" : "warn"}>{p.severity}</Badge>
                          <Badge tone="idle">{p.owasp_category}</Badge>
                          {p.verified_blocks_exploit && <Badge tone="good">Exploit Blocked ✓</Badge>}
                        </div>
                      </div>
                      <span className="secondary" style={{ fontSize: 13.5 }}>
                        {p.description}
                      </span>
                    </label>
                  );
                })}
              </div>

              <div className="wizard-footer-nav">
                <button
                  type="button"
                  className="btn"
                  onClick={() => transitionToStep(wf.scope.pipeline === "security_audit" ? 4 : 5)}
                >
                  ← Previous Step
                </button>
                <button
                  type="button"
                  className="btn btn-primary btn-lg"
                  disabled={busy}
                  onClick={() =>
                    act(
                      () => workflowsApi.approveGate4(wf.workflow_id, selectedPatches),
                      7,
                      "Compiling Final Executive Report Card & Before-vs-After Cost Proof…",
                    )
                  }
                >
                  ✋ Approve Gate 4 ({selectedPatches.length} Patch{selectedPatches.length === 1 ? "" : "es"}) &amp; View
                  Report Card →
                </button>
              </div>
            </section>
          )}

          {/* ================================================================ */}
          {/* SCREEN 7: FINAL EXECUTIVE REPORT CARD (GATE 5 + BLUEPRINT)       */}
          {/* ================================================================ */}
          {wf.stage !== "running" && !transitionNote && viewStep === 7 && wf.recommendation && (
            <FinalReportCard
              wf={wf}
              meta={meta}
              busy={busy}
              onDecideGate5={(approved) => act(() => workflowsApi.decideGate5(wf.workflow_id, approved), 7)}
              onBack={() => transitionToStep(wf.scope.pipeline === "optimizer" ? 5 : 6)}
            />
          )}
        </>
      )}
    </Shell>
  );
}
