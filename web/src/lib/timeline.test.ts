import { describe, expect, it } from "vitest";

import deskDebate from "./__fixtures__/mission-desk-debate.json";
import redTree from "./__fixtures__/mission-red-tree.json";
import { buildTimeline, niceTicks } from "./timeline";
import type { RunEvent } from "./types";

describe("buildTimeline", () => {
  for (const [name, fixture] of Object.entries({ redTree, deskDebate })) {
    it(`${name}: one segment per hop, each inside the run`, () => {
      const events = (fixture as unknown as { events: RunEvent[] }).events;
      const timeline = buildTimeline(events);
      expect(timeline.segments).toHaveLength(events.filter((e) => e.type === "STEP_FINISHED").length);
      expect(timeline.agents).toHaveLength(6);
      for (const s of timeline.segments) {
        expect(s.start).toBeGreaterThanOrEqual(0);
        expect(s.end).toBeGreaterThanOrEqual(s.start);
        expect(s.end).toBeLessThanOrEqual(timeline.durationMs);
      }
    });
  }
});

describe("niceTicks", () => {
  it.each([
    [10, [0, 2, 4, 6, 8, 10]],
    [1200, [0, 500, 1000, 1500]],
    [0.9, [0, 0.2, 0.4, 0.6, 0.8, 1]],
    [5548, [0, 2000, 4000, 6000]],
    [0, [0]],
  ])("niceTicks(%s)", (max, expected) => {
    expect(niceTicks(max, max === 5548 ? 4 : 5)).toEqual(expected);
  });

  it("the last tick never falls short of the maximum", () => {
    for (const max of [1, 7, 99, 101, 488, 5548, 123_456, 0.37]) {
      expect(niceTicks(max).at(-1)!).toBeGreaterThanOrEqual(max);
    }
  });
});
