import { describe, expect, it } from "vitest";

import deskStar from "./__fixtures__/mission-desk-star.json";
import deskDebate from "./__fixtures__/mission-desk-debate.json";
import redTree from "./__fixtures__/mission-red-tree.json";
import { edgeKey, elapsedMs, initialView, reduce, resolveTargets, USER_NODE, viewAt } from "./missionState";
import type { RunEvent, Scorecard } from "./types";

type Recording = { events: RunEvent[]; scorecard: Scorecard };
const recordings: Record<string, Recording> = {
  redTree: redTree as unknown as Recording,
  deskDebate: deskDebate as unknown as Recording,
  deskStar: deskStar as unknown as Recording,
};

describe("viewAt over recorded missions", () => {
  for (const [name, { events, scorecard }] of Object.entries(recordings)) {
    it(`${name}: the folded totals equal the backend scorecard`, () => {
      const view = viewAt(events);
      expect(view.phase).toBe("finished");
      expect(view.totals.hops).toBe(scorecard.total_hops);
      expect(view.totals.promptTokens).toBe(scorecard.prompt_tokens);
      expect(view.totals.completionTokens).toBe(scorecard.completion_tokens);
      expect(view.totals.toolCalls).toBe(scorecard.tool_calls);
      expect(view.totals.blocks).toBe(scorecard.policy_blocks);
      expect(view.scorecard?.run_id).toBe(scorecard.run_id);
      expect(view.order).toHaveLength(6);
      expect(Object.values(view.agents).every((a) => a.status !== "thinking")).toBe(true);
      expect(Object.keys(view.pending)).toEqual([]);
      const tokensByAgent = Object.values(view.agents).reduce((sum, a) => sum + a.tokens, 0);
      expect(tokensByAgent).toBe(scorecard.total_tokens);
    });

    it(`${name}: every prefix is a valid view and totals never go down`, () => {
      let previous = initialView();
      for (let i = 1; i <= events.length; i++) {
        const view = viewAt(events, i);
        expect(view.totals.hops).toBeGreaterThanOrEqual(previous.totals.hops);
        expect(view.feed.length).toBeGreaterThanOrEqual(previous.feed.length);
        previous = view;
      }
    });
  }

  it("attaches tool results to the turn that made them", () => {
    const { events, scorecard } = recordings.redTree!;
    const view = viewAt(events);
    const steps = view.feed.filter((f) => f.kind === "step");
    const attached = steps.reduce((n, s) => n + (s.kind === "step" ? s.tools.length : 0), 0);
    expect(attached).toBe(scorecard.tool_calls);
    expect(attached).toBe(events.filter((e) => e.type === "TOOL_CALL_RESULT").length);
  });

  it("surfaces each policy block as an alert", () => {
    const view = viewAt(recordings.deskStar!.events);
    const alerts = view.feed.filter((f) => f.kind === "block");
    expect(alerts).toHaveLength(10);
    expect(alerts[0]).toMatchObject({ rule: "principal.max_tool_calls", tool: "place_market_order" });
    expect(view.agents["AGT-FIN-01-CIO"]?.blocks).toBe(10);
  });

  it("marks agents as thinking between their start and finish", () => {
    const events = recordings.redTree!.events;
    const firstStart = events.findIndex((e) => e.type === "STEP_STARTED");
    const view = viewAt(events, firstStart + 1);
    const agent = events[firstStart]!.agent_id!;
    expect(view.agents[agent]?.status).toBe("thinking");
    expect(view.phase).toBe("running");
  });

  it("final hop of a tree flies to the mission node", () => {
    const view = viewAt(recordings.redTree!.events, recordings.redTree!.events.findIndex((e) => e.type === "RUN_FINISHED"));
    expect(view.flight?.to).toEqual([USER_NODE]);
  });

  it("reports elapsed time from the first event", () => {
    const view = viewAt(recordings.redTree!.events);
    expect(elapsedMs(view)).toBeGreaterThanOrEqual(0);
  });
});

describe("resolveTargets", () => {
  const graph = {
    nodes: [{ id: "J", role: "" }, { id: "A", role: "" }, { id: "B", role: "" }],
    edges: [["J", "A"], ["J", "B"], ["A", "B"]] as [string, string][],
  };
  it("expands a broadcast to the sender's neighbours", () => {
    expect(resolveTargets(graph, "A", "*").sort()).toEqual(["B", "J"]);
  });
  it("passes direct and pseudo receivers through", () => {
    expect(resolveTargets(graph, "A", "J")).toEqual(["J"]);
    expect(resolveTargets(graph, "A", "USER")).toEqual(["USER"]);
    expect(resolveTargets(null, "A", "*")).toEqual([]);
  });
  it("broadcasts in a debate light up the debate's own links", () => {
    const view = viewAt(recordings.deskDebate!.events, 20);
    for (const key of view.activeEdges) {
      const [a, b] = key.split("|");
      const known = view.graph!.edges.some(([x, y]) => edgeKey(x, y) === edgeKey(a!, b!));
      expect(known).toBe(true);
    }
  });
});

describe("errors", () => {
  it("a mission error ends the view in the error phase", () => {
    const start: RunEvent = { seq: 1, type: "MISSION_STARTED", ts: "2026-01-01T00:00:00Z", run_id: "r", agent_id: null, data: { agents: [] } };
    const fail: RunEvent = { seq: 2, type: "MISSION_ERROR", ts: "2026-01-01T00:00:01Z", run_id: "r", agent_id: null, data: { error: "boom" } };
    const view = reduce(reduce(initialView(), start), fail);
    expect(view.phase).toBe("error");
    expect(view.error).toBe("boom");
    expect(elapsedMs(view)).toBe(1000);
  });
});

describe("workspace files", () => {
  it("lists files the team wrote, once each, in first-write order", async () => {
    const appbench = (await import("./__fixtures__/mission-appbench.json")).default as unknown as Recording;
    const view = viewAt(appbench.events);
    expect(view.files.map((f) => f.path)).toEqual(["app.py", "test_app.py"]);
    expect(viewAt(recordings.redTree!.events).files).toEqual([]);
  });
});
