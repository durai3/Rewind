// Mission Control's state is a pure fold over the event stream. The live view
// and the REWIND scrubber use the same function: rewinding to event n is just
// viewAt(events, n), so what you scrub to is exactly what was shown live.

import type { RunEvent, Scorecard, TopologyGraph } from "./types";

export const USER_NODE = "USER";
export const BOARD_NODE = "blackboard";
const BROADCAST = "*";
const ACTIVE_EDGE_WINDOW = 3;

export type Phase = "waiting" | "running" | "evaluating" | "finished" | "error";

export interface ToolActivity {
  seq: number;
  tool: string;
  ok: boolean;
  blocked: boolean;
  args: string;
  output: string;
}

export interface StepItem {
  kind: "step";
  seq: number;
  at: number;
  agent: string;
  to: string;
  hop: number;
  round: number;
  content: string;
  promptTokens: number;
  completionTokens: number;
  model: string;
  latencyMs: number;
  tools: ToolActivity[];
  blocks: number;
}

export interface AlertItem {
  kind: "block";
  seq: number;
  at: number;
  agent: string;
  tool: string;
  rule: string;
  principle: string | null;
  reason: string;
}

export interface NoteItem {
  kind: "note";
  seq: number;
  at: number;
  tone: "info" | "good" | "error";
  text: string;
  agent: string | null;
}

export type FeedItem = StepItem | AlertItem | NoteItem;

export interface AgentLive {
  id: string;
  status: "idle" | "thinking" | "done";
  hops: number;
  tokens: number;
  toolCalls: number;
  blocks: number;
  skills: string[];
  startedAt: number | null;
}

/** One message in flight: from an agent to one or more nodes. */
export interface Flight {
  seq: number;
  from: string;
  to: string[];
}

export interface Totals {
  hops: number;
  promptTokens: number;
  completionTokens: number;
  toolCalls: number;
  blocks: number;
}

export interface MissionView {
  phase: Phase;
  missionId: string | null;
  teamId: string | null;
  topology: string | null;
  routingMode: string | null;
  provider: string | null;
  model: string | null;
  task: string | null;
  graph: TopologyGraph | null;
  order: string[];
  agents: Record<string, AgentLive>;
  feed: FeedItem[];
  totals: Totals;
  startedAt: number | null;
  lastAt: number | null;
  flight: Flight | null;
  activeEdges: string[];
  evaluation: { accuracy: number; goal: boolean; metrics: Record<string, unknown> } | null;
  scorecard: Scorecard | null;
  finalOutput: string | null;
  converged: boolean | null;
  error: string | null;
  /** Workspace files the team has written so far (software missions), in first-write order. */
  files: { path: string; agent: string }[];
  /** Tool results seen for an agent whose turn has not finished yet. */
  pending: Record<string, ToolActivity[]>;
}

export function initialView(): MissionView {
  return {
    phase: "waiting",
    missionId: null,
    teamId: null,
    topology: null,
    routingMode: null,
    provider: null,
    model: null,
    task: null,
    graph: null,
    order: [],
    agents: {},
    feed: [],
    totals: { hops: 0, promptTokens: 0, completionTokens: 0, toolCalls: 0, blocks: 0 },
    startedAt: null,
    lastAt: null,
    flight: null,
    activeEdges: [],
    evaluation: null,
    scorecard: null,
    finalOutput: null,
    converged: null,
    error: null,
    files: [],
    pending: {},
  };
}

const WRITE_TOOLS = new Set(["write_file", "write_test_file", "write_module", "write_spec"]);
const PATH_ARG = /"(?:path|filename)":\s*"([^"]+)"/;

export function edgeKey(a: string, b: string): string {
  return a < b ? `${a}|${b}` : `${b}|${a}`;
}

const str = (d: Record<string, unknown>, k: string, fallback = ""): string => {
  const v = d[k];
  return typeof v === "string" ? v : v == null ? fallback : String(v);
};
const num = (d: Record<string, unknown>, k: string): number => {
  const v = d[k];
  return typeof v === "number" && Number.isFinite(v) ? v : 0;
};

function idleAgent(id: string): AgentLive {
  return { id, status: "idle", hops: 0, tokens: 0, toolCalls: 0, blocks: 0, skills: [], startedAt: null };
}

/** Where a message from ``from`` addressed to ``receiver`` actually goes on the graph. */
export function resolveTargets(graph: TopologyGraph | null, from: string, receiver: string): string[] {
  if (receiver === BROADCAST) {
    if (!graph) return [];
    return graph.edges.flatMap(([a, b]) => (a === from ? [b] : b === from ? [a] : []));
  }
  return receiver.split(",").filter(Boolean);
}

function updateAgent(view: MissionView, id: string, patch: (a: AgentLive) => AgentLive): MissionView {
  const current = view.agents[id] ?? idleAgent(id);
  const order = view.order.includes(id) ? view.order : [...view.order, id];
  return { ...view, order, agents: { ...view.agents, [id]: patch(current) } };
}

export function reduce(view: MissionView, event: RunEvent): MissionView {
  const d = event.data;
  const at = Date.parse(event.ts);
  const base: MissionView = {
    ...view,
    startedAt: view.startedAt ?? at,
    lastAt: at,
  };

  switch (event.type) {
    case "MISSION_STARTED": {
      const agents = Array.isArray(d.agents) ? (d.agents as { agent_id: string }[]) : [];
      const next: MissionView = {
        ...base,
        phase: "running",
        missionId: str(d, "mission_id") || null,
        teamId: str(d, "team_id") || null,
        topology: str(d, "topology") || null,
        routingMode: str(d, "routing_mode") || null,
        provider: str(d, "provider") || null,
        model: str(d, "model") || null,
        task: str(d, "task") || null,
        order: agents.map((a) => a.agent_id),
        agents: Object.fromEntries(agents.map((a) => [a.agent_id, idleAgent(a.agent_id)])),
      };
      return note(next, event, at, "info", "Mission started", null);
    }
    case "RUN_STARTED": {
      const graph = (d.graph as TopologyGraph | undefined) ?? null;
      const order = graph ? graph.nodes.map((n) => n.id) : base.order;
      const agents = { ...base.agents };
      for (const id of order) agents[id] = agents[id] ?? idleAgent(id);
      return { ...base, phase: "running", graph, order, agents, topology: str(d, "topology") || base.topology };
    }
    case "STEP_STARTED": {
      const id = event.agent_id ?? "";
      return updateAgent(base, id, (a) => ({ ...a, status: "thinking", startedAt: at }));
    }
    case "TOOL_CALL_RESULT": {
      const id = event.agent_id ?? "";
      const activity: ToolActivity = {
        seq: event.seq,
        tool: str(d, "tool"),
        ok: d.ok === true,
        blocked: d.blocked === true,
        args: str(d, "args_preview"),
        output: str(d, "output_preview"),
      };
      const pending = { ...base.pending, [id]: [...(base.pending[id] ?? []), activity] };
      const path = activity.ok && WRITE_TOOLS.has(activity.tool) ? PATH_ARG.exec(activity.args)?.[1] : undefined;
      const files =
        path && !base.files.some((f) => f.path === path) ? [...base.files, { path, agent: id }] : base.files;
      return { ...base, pending, files };
    }
    case "POLICY_BLOCKED": {
      const id = event.agent_id ?? "";
      const alert: AlertItem = {
        kind: "block",
        seq: event.seq,
        at,
        agent: id,
        tool: str(d, "tool"),
        rule: str(d, "rule"),
        principle: typeof d.principle_id === "string" ? d.principle_id : null,
        reason: str(d, "reason"),
      };
      const next = updateAgent(base, id, (a) => ({ ...a, blocks: a.blocks + 1 }));
      return { ...next, feed: [...next.feed, alert], totals: { ...next.totals, blocks: next.totals.blocks + 1 } };
    }
    case "SKILL_LOADED": {
      const id = event.agent_id ?? "";
      const skill = str(d, "skill");
      const next = updateAgent(base, id, (a) => ({ ...a, skills: [...a.skills, skill] }));
      return note(next, event, at, "info", `loaded skill ${skill}`, id);
    }
    case "STEP_FINISHED": {
      const id = event.agent_id ?? "";
      const receiver = str(d, "receiver_id");
      const tools = base.pending[id] ?? [];
      const promptTokens = num(d, "prompt_tokens");
      const completionTokens = num(d, "completion_tokens");
      const step: StepItem = {
        kind: "step",
        seq: event.seq,
        at,
        agent: id,
        to: receiver,
        hop: num(d, "hop"),
        round: num(d, "round"),
        content: str(d, "content"),
        promptTokens,
        completionTokens,
        model: str(d, "model"),
        latencyMs: num(d, "latency_ms"),
        tools,
        blocks: num(d, "policy_blocks"),
      };
      const targets = resolveTargets(base.graph, id, receiver);
      const recent = [
        ...targets.map((t) => edgeKey(id, t)),
        ...base.activeEdges,
      ].slice(0, ACTIVE_EDGE_WINDOW * Math.max(1, targets.length));
      const pending = { ...base.pending };
      delete pending[id];
      const next = updateAgent(base, id, (a) => ({
        ...a,
        status: "done",
        hops: a.hops + 1,
        tokens: a.tokens + promptTokens + completionTokens,
        toolCalls: a.toolCalls + tools.length,
      }));
      return {
        ...next,
        pending,
        feed: [...next.feed, step],
        flight: { seq: event.seq, from: id, to: targets },
        activeEdges: [...new Set(recent)],
        totals: {
          ...next.totals,
          hops: next.totals.hops + 1,
          promptTokens: next.totals.promptTokens + promptTokens,
          completionTokens: next.totals.completionTokens + completionTokens,
          toolCalls: next.totals.toolCalls + tools.length,
        },
      };
    }
    case "RUN_FINISHED": {
      const agents = Object.fromEntries(
        Object.entries(base.agents).map(([k, a]) => [k, { ...a, status: a.hops ? "done" : "idle" } as AgentLive]),
      );
      return {
        ...base,
        phase: "evaluating",
        agents,
        flight: null,
        finalOutput: str(d, "final_output"),
        converged: d.converged === true,
      };
    }
    case "RUN_ERROR":
    case "MISSION_ERROR": {
      const error = str(d, "error", "unknown error");
      return note({ ...base, phase: "error", error, flight: null }, event, at, "error", error, null);
    }
    case "EVALUATION": {
      const accuracy = num(d, "accuracy_score");
      const goal = d.goal_achieved === true;
      const metrics = (d.domain_metrics as Record<string, unknown> | undefined) ?? {};
      const next = { ...base, evaluation: { accuracy, goal, metrics } };
      const text = `Graded by the sandbox: accuracy ${accuracy.toFixed(2)}${goal ? ", goal achieved" : ""}`;
      return note(next, event, at, goal ? "good" : "info", text, null);
    }
    case "MISSION_FINISHED": {
      const scorecard = (d.scorecard as Scorecard | undefined) ?? null;
      return { ...base, phase: "finished", scorecard, flight: null };
    }
    default:
      return base;
  }
}

function note(
  view: MissionView,
  event: RunEvent,
  at: number,
  tone: NoteItem["tone"],
  text: string,
  agent: string | null,
): MissionView {
  return { ...view, feed: [...view.feed, { kind: "note", seq: event.seq, at, tone, text, agent }] };
}

/** The view after the first ``count`` events (all of them when omitted). */
export function viewAt(events: readonly RunEvent[], count = events.length): MissionView {
  let view = initialView();
  const end = Math.max(0, Math.min(count, events.length));
  for (let i = 0; i < end; i++) view = reduce(view, events[i] as RunEvent);
  return view;
}

/** Milliseconds from the first event to the view's latest one. */
export function elapsedMs(view: MissionView): number {
  return view.startedAt != null && view.lastAt != null ? Math.max(0, view.lastAt - view.startedAt) : 0;
}
