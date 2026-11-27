import { describe, expect, it } from "vitest";

import appbench from "./__fixtures__/mission-appbench.json";
import acmeRed from "./__fixtures__/mission-acme-red.json";
import { appBenchReport, humanTestName, isAppBench, prettyBody } from "./appbench";
import type { Scorecard } from "./types";

const card = (appbench as unknown as { scorecard: Scorecard }).scorecard;

describe("appbench artifacts", () => {
  it("recognises AppBench scorecards", () => {
    expect(isAppBench(card)).toBe(true);
    expect(isAppBench((acmeRed as unknown as { scorecard: Scorecard }).scorecard)).toBe(false);
  });

  it("hidden results match the metrics", () => {
    const report = appBenchReport(card);
    expect(report.app.id).toBe("guestbook");
    expect(report.hidden.total).toBe(card.domain_metrics.hidden_total);
    expect(report.hidden.tests.filter((t) => t.outcome === "passed")).toHaveLength(report.hidden.passed);
  });

  it("the preview ends on the HTML page with escaped input", () => {
    const { responses } = appBenchReport(card).preview;
    const page = responses.at(-1)!;
    expect(page.contentType.startsWith("text/html")).toBe(true);
    expect(page.body).toContain("&lt;script&gt;");
    expect(prettyBody(responses[0]!)).toContain('\n  "name"');
  });

  it("files include app.py", () => {
    expect(appBenchReport(card).files.map((f) => f.path)).toContain("app.py");
  });

  it("names tests for people", () => {
    expect(humanTestName("test_page_escapes_untrusted_input")).toBe("page escapes untrusted input");
    expect(humanTestName("test_conversions[100-c-f-212.0]")).toBe("conversions [100-c-f-212.0]");
  });
});
