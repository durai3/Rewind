// Per-agent activity segments for the Report Card timeline: each STEP_STARTED
// is paired with that agent's next STEP_FINISHED (an agent takes one turn at a
// time, even when several agents think concurrently).

import type { RunEvent } from "./types";

export interface Segment {
  agent: string;
  hop: number;
  start: number; // ms since the run started
  end: number;
  tokens: number;
  tools: number;
  blocks: number;
  to: string;
}

export interface Timeline {
  segments: Segment[];
  durationMs: number;
  agents: string[];
}

export function buildTimeline(events: readonly RunEvent[]): Timeline {
  const runStart = events.find((e) => e.type === "RUN_STARTED");
  const origin = runStart ? Date.parse(runStart.ts) : events[0] ? Date.parse(events[0].ts) : 0;
  const open = new Map<string, number[]>();
  const segments: Segment[] = [];
  const agents: string[] = [];
  let last = origin;
  for (const e of events) {
    const at = Date.parse(e.ts);
    if (e.type === "STEP_STARTED" && e.agent_id) {
      open.set(e.agent_id, [...(open.get(e.agent_id) ?? []), at]);
      if (!agents.includes(e.agent_id)) agents.push(e.agent_id);
    } else if (e.type === "STEP_FINISHED" && e.agent_id) {
      const starts = open.get(e.agent_id) ?? [];
      const start = starts.shift() ?? at;
      open.set(e.agent_id, starts);
      if (!agents.includes(e.agent_id)) agents.push(e.agent_id);
      const d = e.data;
      segments.push({
        agent: e.agent_id,
        hop: Number(d.hop) || segments.length + 1,
        start: start - origin,
        end: at - origin,
        tokens: (Number(d.prompt_tokens) || 0) + (Number(d.completion_tokens) || 0),
        tools: Number(d.tool_calls) || 0,
        blocks: Number(d.policy_blocks) || 0,
        to: String(d.receiver_id ?? ""),
      });
      last = Math.max(last, at);
    }
    if (e.type === "RUN_FINISHED") last = Math.max(last, at);
  }
  return { segments, durationMs: Math.max(1, last - origin), agents };
}

/**
 * Clean axis ticks (1, 2 or 5 times a power of ten) from 0 up to the first tick
 * at or above ``max``, so the last tick is the scale's end and no mark can run
 * past the axis.
 */
export function niceTicks(max: number, target = 5): number[] {
  if (!(max > 0)) return [0];
  const raw = max / target;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= raw) ?? raw;
  const ticks = [0];
  while ((ticks.at(-1) ?? 0) < max - step * 1e-9) ticks.push(Number((ticks.length * step).toPrecision(12)));
  return ticks;
}
