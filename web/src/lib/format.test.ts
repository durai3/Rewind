import { describe, expect, it } from "vitest";

import { fmtClock, fmtCount, fmtDuration, fmtScore, fmtUsd, shortId, withoutToolLines } from "./format";

describe("format", () => {
  it("counts: full below 10k, compact above", () => {
    expect(fmtCount(1284)).toBe("1,284");
    expect(fmtCount(12_900)).toBe("12.9K");
    expect(fmtCount(null)).toBe("–");
  });
  it("money", () => {
    expect(fmtUsd(0)).toBe("$0.00");
    expect(fmtUsd(0.0013)).toBe("$0.0013");
    expect(fmtUsd(2.5)).toBe("$2.50");
    expect(fmtUsd(null)).toBe("unpriced");
  });
  it("durations and clock", () => {
    expect(fmtDuration(412)).toBe("412 ms");
    expect(fmtDuration(8_300)).toBe("8.3 s");
    expect(fmtDuration(83_000)).toBe("1m 23s");
    expect(fmtClock(83_400)).toBe("1:23");
  });
  it("strips tool protocol lines but keeps prose", () => {
    const raw = 'Plan.\nTOOL_CALL {"tool": "x"}\n  TOOL_RESULT {"ok": true}\nDone: TOOL_CALL is a protocol.';
    expect(withoutToolLines(raw)).toEqual({ text: "Plan.\nDone: TOOL_CALL is a protocol.", hidden: 2 });
  });
  it("scores and ids", () => {
    expect(fmtScore(0.6667)).toBe("0.67");
    expect(shortId("AGT-RED-02-SCOUT")).toBe("SCOUT");
  });
});
