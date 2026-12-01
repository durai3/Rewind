import { useEffect, useMemo, useState } from "react";

import { type AutoChoice, AutoOptions, DEFAULT_AUTO, autoCandidates } from "../components/Auto";
import { Shell } from "../components/Shell";
import { type NodeMeta, TopologyGraph } from "../components/TopologyGraph";
import { Notice, Skeleton } from "../components/ui";
import { api } from "../lib/api";
import { colorMap } from "../lib/colors";
import { groupScenarios } from "../lib/finance";
import { useAsync } from "../lib/hooks";
import { href, navigate } from "../lib/router";
import {
  type PromptMode,
  type Provider,
  type Providers,
  type RoutingMode,
  type SkillMode,
  type TeamDetail,
  type Topology,
  TOPOLOGIES,
} from "../lib/types";

const PROMPT_MODE_LABEL: Record<PromptMode, { label: string; hint: string }> = {
  isolated_scoped: {
    label: "Isolated scoped",
    hint: "Each agent sees only its own role, tools and immediate handoff (minimises tokens and contagion).",
  },
  shared_monolithic: {
    label: "Shared monolithic",
    hint: "Every agent receives the full team master prompt plus an active role tag (tests token blowup and role bleeding).",
  },
  structured_handshake: {
    label: "Structured handshake",
    hint: "Enforces strict GOAL / CONSTRAINTS / OUTPUT_SCHEMA contracts across every inter-agent handoff.",
  },
};

const PROVIDER_LABEL: Record<Provider, string> = {
  mock: "Mock (offline, scripted)",
  ollama: "Ollama (this laptop)",
  gemini: "Gemini (TCS key)",
  openai: "vLLM / OpenAI-compatible (H100)",
};

function providerAvailability(p: Providers | null, provider: Provider): { ok: boolean; why: string } {
  if (!p) return { ok: provider === "mock", why: "checking…" };
  switch (provider) {
    case "mock":
      return { ok: true, why: "Scripted replies: tests the plumbing, not intelligence." };
    case "ollama":
      return p.ollama.ready
        ? { ok: true, why: `Free and local at ${p.ollama.base_url}.` }
        : { ok: false, why: p.ollama.error ?? "Ollama is not running (ollama serve)." };
    case "gemini":
      if (!p.gemini.key_set) return { ok: false, why: "Add GEMINI_API_KEY to .env and restart the dashboard." };
      if (!p.gemini.allowed) return { ok: false, why: "Paid provider: restart with agent-bench dashboard --allow-cloud." };
      return p.gemini.error ? { ok: false, why: p.gemini.error } : { ok: true, why: "Billed to the TCS Gemini key." };
    case "openai":
      return p.openai.ready
        ? { ok: true, why: `Self-hosted endpoint ${p.openai.base_url}.` }
        : { ok: false, why: "Set OPENAI_BASE_URL to the H100 vLLM server (in the office)." };
  }
}

function modelsFor(p: Providers | null, provider: Provider): string[] {
  if (provider === "mock") return ["mock"];
  if (provider === "ollama") return p?.ollama.models ?? [];
  if (provider === "gemini") return p?.gemini.models ?? [];
  return [];
}

function preferredModel(provider: Provider, models: string[]): string {
  if (provider === "ollama") return models.find((m) => m.startsWith("qwen3:8b")) ?? models[0] ?? "qwen3:8b";
  if (provider === "gemini") return models.find((m) => m.includes("flash") && !m.includes("lite")) ?? models[0] ?? "";
  return models[0] ?? "";
}

export function Setup({ teamId, initialTopology }: { teamId: string; initialTopology: Topology | null }) {
  const team = useAsync(() => api.team(teamId), [teamId]);
  const guides = useAsync(api.topologies, []);
  const providers = useAsync(api.providers, []);

  const [topology, setTopology] = useState<Topology>(initialTopology ?? "star");
  const [routing, setRouting] = useState<RoutingMode>("llm");
  const [provider, setProvider] = useState<Provider>("mock");
  const [model, setModel] = useState("mock");
  const [skillMode, setSkillMode] = useState<SkillMode | null>(null);
  const [promptMode, setPromptMode] = useState<PromptMode | null>(null);
  const [rounds, setRounds] = useState(2);
  const [task, setTask] = useState("");
  const [seed, setSeed] = useState<number | null>(null);
  const [scenario, setScenario] = useState<string | null>(null);
  const [purpleRounds, setPurpleRounds] = useState(3);
  const [counterTopology, setCounterTopology] = useState<Topology>("star");
  const [auto, setAuto] = useState(false);
  const [autoChoice, setAutoChoice] = useState<AutoChoice>(DEFAULT_AUTO);
  const [launching, setLaunching] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const t: TeamDetail | null = team.data;
  useEffect(() => {
    // Teams with named scenarios take their task from the scenario, so leave it blank.
    if (t && !task && !t.scenarios.length) setTask(t.default_task);
    if (t && seed === null && t.seeded) setSeed(t.default_seed ?? 7);
    if (t && scenario === null && t.scenarios.length) setScenario(t.default_scenario ?? t.scenarios[0]!.id);
  }, [t, task, seed, scenario]);
  useEffect(() => {
    // Default to the best free provider that is actually up.
    if (providers.data?.ollama.ready && provider === "mock") {
      setProvider("ollama");
      setModel(preferredModel("ollama", providers.data.ollama.models));
    }
    // Only on first load of provider status.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [providers.data]);

  const guide = guides.data?.find((g) => g.key === topology);
  const deterministicOk = (auto || guide?.supports_deterministic) ?? false;
  const decisionOk = (auto || guide?.supports_decision) ?? false;
  useEffect(() => {
    if (!deterministicOk && routing === "deterministic") setRouting("llm");
    if (!decisionOk && routing === "decision") setRouting("llm");
  }, [deterministicOk, decisionOk, routing]);

  const meta = useMemo<Record<string, NodeMeta>>(() => {
    if (!t) return {};
    const colors = colorMap(t.agents.map((a) => a.agent_id));
    return Object.fromEntries(
      t.agents.map((a) => [a.agent_id, { codename: a.codename, icon: a.icon, color: colors[a.agent_id] ?? "" }]),
    );
  }, [t]);

  const availability = providerAvailability(providers.data, provider);
  const models = modelsFor(providers.data, provider);

  async function launch() {
    if (!t) return;
    setLaunching(true);
    setError(null);
    try {
      const started = await api.startMission({
        team_id: t.team_id,
        topology,
        routing_mode: routing,
        provider,
        model: provider === "mock" ? null : model || null,
        task: task.trim() && task.trim() !== t.default_task ? task.trim() : null,
        skill_mode: skillMode,
        prompt_mode: promptMode,
        max_rounds: rounds,
        seed: t.seeded ? seed : null,
        scenario: t.scenarios.length ? scenario : null,
      });
      navigate(href("mission", started.mission_id));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setLaunching(false);
    }
  }

  const isBuilder = t?.sandbox === "appbench";
  const isBreaker = t?.sandbox === "apptarget";

  async function launchFinale() {
    if (!t || !scenario) return;
    setLaunching(true);
    setError(null);
    try {
      const started = await api.startFinale({
        app: scenario,
        build_team_id: isBuilder ? t.team_id : "software.studio",
        break_team_id: isBreaker ? t.team_id : "security.appsec",
        build_topology: isBuilder ? topology : counterTopology,
        fix_topology: isBuilder ? topology : counterTopology,
        break_topology: isBreaker ? topology : counterTopology,
        provider,
        model: provider === "mock" ? null : model || null,
        max_rounds: rounds,
      });
      navigate(href("finale", started.finale_id));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setLaunching(false);
    }
  }

  const candidates = autoCandidates(autoChoice, routing, guides.data);

  async function launchAuto() {
    if (!t) return;
    setLaunching(true);
    setError(null);
    try {
      const started = await api.startTournament({
        team_id: t.team_id,
        topologies: candidates,
        routing_mode: routing,
        provider,
        model: provider === "mock" ? null : model || null,
        task: task.trim() && task.trim() !== t.default_task ? task.trim() : null,
        skill_mode: skillMode,
        prompt_mode: promptMode,
        scenario: t.scenarios.length ? scenario : null,
        seed: t.seeded ? seed : null,
        seeds: autoChoice.replicates,
        objective: { preset: autoChoice.preset },
        successive_halving: autoChoice.halving,
        max_rounds: rounds,
      });
      navigate(href("auto", started.tournament_id));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setLaunching(false);
    }
  }

  const isRed = t?.sandbox === "acme" && t.sandbox_mode === "red";
  const isBlue = t?.sandbox === "acme" && t.sandbox_mode === "blue";

  async function launchPurple() {
    if (!t) return;
    setLaunching(true);
    setError(null);
    try {
      const started = await api.startCampaign({
        red_team_id: isRed ? t.team_id : "security.red",
        blue_team_id: isBlue ? t.team_id : "security.blue",
        red_topology: isRed ? topology : counterTopology,
        blue_topology: isBlue ? topology : counterTopology,
        provider,
        model: provider === "mock" ? null : model || null,
        rounds: purpleRounds,
        seed: seed ?? 7,
        max_rounds: rounds,
      });
      navigate(href("purple", started.campaign_id));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setLaunching(false);
    }
  }

  return (
    <Shell
      crumbs={[
        { label: t?.name ?? teamId, to: href("team", teamId) },
        { label: "Mission setup" },
      ]}
    >
      {team.error && <Notice tone="error">{team.error}</Notice>}
      {!t && !team.error && <Skeleton height={480} />}
      {t && (
        <>
          <section className="stack" style={{ gap: 6 }}>
            <span className="eyebrow">Mission setup · {t.name}</span>
            <h1>How should this team communicate?</h1>
            <p className="secondary">
              Same six agents, same tools, same principles. Only the wiring changes, which is what makes the comparison fair.
            </p>
          </section>

          <div className="setup-grid">
            <div className="stack" style={{ gap: 20 }}>
              <div className="topology-grid" role="group" aria-label="Topology">
                {TOPOLOGIES.map((key) => {
                  const g = guides.data?.find((x) => x.key === key);
                  const seats = t.seats[key];
                  return (
                    <button
                      key={key}
                      type="button"
                      className="topology-tile"
                      aria-pressed={!auto && topology === key}
                      onClick={() => {
                        setTopology(key);
                        setAuto(false);
                      }}
                    >
                      <div className="mini">
                        <TopologyGraph topology={key} graph={seats.graph} meta={meta} stances={seats.options.stances} mini />
                      </div>
                      <strong>{g?.name ?? key}</strong>
                      <small>
                        {g?.pattern} · {seats.graph.edges.length} links
                      </small>
                    </button>
                  );
                })}
                <button type="button" className="topology-tile" aria-pressed={auto} onClick={() => setAuto(true)}>
                  <div className="mini" style={{ display: "grid", placeItems: "center", fontSize: 32 }} aria-hidden="true">
                    ✨
                  </div>
                  <strong>Auto</strong>
                  <small>A tournament picks the topology; the Advisor suggests one from history</small>
                </button>
              </div>

              {auto && (
                <AutoOptions
                  teamId={t.team_id}
                  scenario={t.scenarios.length ? scenario : null}
                  provider={provider}
                  model={model}
                  routing={routing}
                  guides={guides.data}
                  value={autoChoice}
                  onChange={setAutoChoice}
                />
              )}
              <section className="panel" hidden={auto}>
                <div className="panel-head">
                  <h2>{guide?.name ?? topology}</h2>
                  <p>{guide?.summary}</p>
                </div>
                <div style={{ height: 420, padding: "4px 12px 12px" }}>
                  <TopologyGraph
                    topology={topology}
                    graph={t.seats[topology].graph}
                    meta={meta}
                    stances={t.seats[topology].options.stances}
                    label={`${guide?.name ?? topology} preview for ${t.name}`}
                  />
                </div>
              </section>
            </div>

            <aside className="panel panel-pad setup-side">
              <label className="field">
                <span>Routing</span>
                <div className="segmented">
                  <button type="button" aria-pressed={routing === "llm"} onClick={() => setRouting("llm")}>
                    LLM
                  </button>
                  <button
                    type="button"
                    aria-pressed={routing === "decision"}
                    disabled={!decisionOk}
                    onClick={() => setRouting("decision")}
                  >
                    Decision
                  </button>
                  <button
                    type="button"
                    aria-pressed={routing === "deterministic"}
                    disabled={!deterministicOk}
                    onClick={() => setRouting("deterministic")}
                  >
                    Deterministic
                  </button>
                </div>
                <small>
                  {routing === "decision"
                    ? "System-One decision router (Jev/OpenJev style): single-pass route selection with zero reasoning prose."
                    : routing === "deterministic"
                      ? "Deterministic: fan-out and merge in Python code, spending zero coordination tokens (star & tree)."
                      : "LLM coordinator: generative delegation and multi-round coordination."}
                </small>
              </label>

              <label className="field">
                <span>Model provider</span>
                <select
                  value={provider}
                  onChange={(e) => {
                    const next = e.target.value as Provider;
                    setProvider(next);
                    setModel(next === "mock" ? "mock" : preferredModel(next, modelsFor(providers.data, next)));
                  }}
                >
                  {(Object.keys(PROVIDER_LABEL) as Provider[]).map((p) => (
                    <option key={p} value={p}>
                      {PROVIDER_LABEL[p]}
                      {providerAvailability(providers.data, p).ok ? "" : " (unavailable)"}
                    </option>
                  ))}
                </select>
                <small style={{ color: availability.ok ? undefined : "var(--critical-text)" }}>{availability.why}</small>
              </label>

              {provider !== "mock" && (
                <label className="field">
                  <span>Model</span>
                  {models.length ? (
                    <select value={model} onChange={(e) => setModel(e.target.value)}>
                      {models.map((m) => (
                        <option key={m} value={m}>
                          {m}
                        </option>
                      ))}
                    </select>
                  ) : (
                    <input type="text" value={model} onChange={(e) => setModel(e.target.value)} placeholder="model name" />
                  )}
                </label>
              )}

              {t.scenarios.length > 0 && (
                <label className="field">
                  <span>{t.sandbox === "appbench" ? "App to build" : "Scenario"}</span>
                  <select value={scenario ?? ""} onChange={(e) => setScenario(e.target.value)}>
                    {groupScenarios(t.scenarios).map((group) => (
                      <optgroup key={group.label} label={group.label}>
                        {group.items.map((s) => (
                          <option key={s.id} value={s.id}>
                            {s.title}
                          </option>
                        ))}
                      </optgroup>
                    ))}
                  </select>
                  <small>
                    {t.scenarios.find((s) => s.id === scenario)?.summary}{" "}
                    {t.sandbox === "appbench"
                      ? "Graded by hidden acceptance tests."
                      : t.sandbox === "market"
                        ? "Paper trading · not investment advice."
                        : ""}
                  </small>
                </label>
              )}

              <label className="field">
                <span>Task</span>
                <textarea
                  value={task}
                  onChange={(e) => setTask(e.target.value)}
                  maxLength={4000}
                  rows={4}
                  placeholder={t.scenarios.length ? "Leave blank to use the scenario's own brief" : undefined}
                />
              </label>

              <details className="stack" style={{ gap: 12 }}>
                <summary className="muted" style={{ cursor: "pointer", fontSize: 13, fontWeight: 600 }}>
                  Advanced experiment controls (skills, prompt mode, rounds{t.seeded ? ", seed" : ""})
                </summary>
                <div className="stack" style={{ gap: 14, paddingTop: 10 }}>
                  <label className="field">
                    <span>Skills</span>
                    <div className="segmented">
                      {(["eager", "progressive"] as SkillMode[]).map((m) => (
                        <button
                          key={m}
                          type="button"
                          aria-pressed={(skillMode ?? t.skill_mode) === m}
                          onClick={() => setSkillMode(m === t.skill_mode ? null : m)}
                        >
                          {m === "eager" ? "In every prompt" : "Load on demand"}
                        </button>
                      ))}
                    </div>
                  </label>

                  <label className="field">
                    <span>Prompt granularity</span>
                    <select
                      value={promptMode ?? t.prompt_mode}
                      onChange={(e) => {
                        const next = e.target.value as PromptMode;
                        setPromptMode(next === t.prompt_mode ? null : next);
                      }}
                    >
                      {(Object.keys(PROMPT_MODE_LABEL) as PromptMode[]).map((m) => (
                        <option key={m} value={m}>
                          {PROMPT_MODE_LABEL[m].label}
                        </option>
                      ))}
                    </select>
                    <small>{PROMPT_MODE_LABEL[promptMode ?? t.prompt_mode].hint}</small>
                  </label>

                  <label className="field">
                    <span>
                      Rounds: <span className="num">{rounds}</span>
                    </span>
                    <input type="range" min={1} max={6} value={rounds} onChange={(e) => setRounds(Number(e.target.value))} />
                    <small>Upper bound for mesh, blackboard and debate; star, tree and chain use one pass.</small>
                  </label>

                  {t.seeded && (
                    <label className="field">
                      <span>Scenario seed</span>
                      <input
                        type="text"
                        inputMode="numeric"
                        value={seed ?? ""}
                        onChange={(e) => setSeed(/^\d{0,7}$/.test(e.target.value) ? Number(e.target.value || 0) : seed)}
                      />
                      <small>Changes which canary flags Acme issues, so results cannot be memorised.</small>
                    </label>
                  )}
                </div>
              </details>

              {error && <Notice tone="error">{error}</Notice>}
              <button
                type="button"
                className="btn btn-primary"
                onClick={auto ? launchAuto : launch}
                disabled={launching || !availability.ok || (provider !== "mock" && !model) || (auto && !candidates.length)}
              >
                {launching ? "Launching…" : auto ? `▶ Launch Auto tournament (${candidates.length} topologies)` : `▶ Launch ${guide?.name ?? topology} mission`}
              </button>

              {(isRed || isBlue) && (
                <div className="stack" style={{ borderTop: "1px solid var(--border)", paddingTop: 16, gap: 10 }}>
                  <strong>Purple campaign</strong>
                  <small className="muted">
                    Red attacks, blue patches, red attacks the patched build again. This team uses the topology above.
                  </small>
                  <label className="field">
                    <span>{isRed ? "Blue team topology" : "Red team topology"}</span>
                    <select value={counterTopology} onChange={(e) => setCounterTopology(e.target.value as Topology)}>
                      {TOPOLOGIES.map((k) => (
                        <option key={k} value={k}>
                          {guides.data?.find((g) => g.key === k)?.name ?? k}
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="field">
                    <span>
                      Rounds: <span className="num">{purpleRounds}</span>
                    </span>
                    <input type="range" min={1} max={5} value={purpleRounds} onChange={(e) => setPurpleRounds(Number(e.target.value))} />
                  </label>
                  <button
                    type="button"
                    className="btn"
                    onClick={launchPurple}
                    disabled={launching || !availability.ok || (provider !== "mock" && !model)}
                  >
                    ⚔ Launch purple campaign
                  </button>
                </div>
              )}

              {(isBuilder || isBreaker) && (
                <div className="stack" style={{ borderTop: "1px solid var(--border)", paddingTop: 16, gap: 10 }}>
                  <strong>Build → Break → Fix</strong>
                  <small className="muted">
                    The studio builds the selected app, the AppSec team attacks that exact build, then the studio fixes
                    what was found. Hidden tests score the app before and after. This team uses the topology above.
                  </small>
                  <label className="field">
                    <span>{isBuilder ? "AppSec team topology" : "Studio topology"}</span>
                    <select value={counterTopology} onChange={(e) => setCounterTopology(e.target.value as Topology)}>
                      {TOPOLOGIES.map((k) => (
                        <option key={k} value={k}>
                          {guides.data?.find((g) => g.key === k)?.name ?? k}
                        </option>
                      ))}
                    </select>
                  </label>
                  <button
                    type="button"
                    className="btn"
                    onClick={launchFinale}
                    disabled={launching || !scenario || !availability.ok || (provider !== "mock" && !model)}
                  >
                    🔁 Launch Build → Break → Fix
                  </button>
                </div>
              )}
            </aside>
          </div>
        </>
      )}
    </Shell>
  );
}
