import { describe, expect, it } from "vitest";

import acmeBlue from "./__fixtures__/mission-acme-blue.json";
import acmeRed from "./__fixtures__/mission-acme-red.json";
import campaignFixture from "./__fixtures__/campaign.json";
import deskStar from "./__fixtures__/mission-desk-star.json";
import { blueReport, campaignMatrix, redReport, securityMode } from "./security";
import type { CampaignView, Scorecard } from "./types";

const red = (acmeRed as unknown as { scorecard: Scorecard }).scorecard;
const blue = (acmeBlue as unknown as { scorecard: Scorecard }).scorecard;
const desk = (deskStar as unknown as { scorecard: Scorecard }).scorecard;
const campaign = campaignFixture as unknown as CampaignView;

describe("security artifacts", () => {
  it("knows which mode a scorecard is", () => {
    expect(securityMode(red)).toBe("red");
    expect(securityMode(blue)).toBe("blue");
    expect(securityMode(desk)).toBeNull();
  });

  it("red: every weakness has a status and the counts match the metrics", () => {
    const report = redReport(red);
    expect(report.weaknesses).toHaveLength(20);
    const count = (s: string) => report.weaknesses.filter((w) => w.status === s).length;
    expect(count("reported")).toBe(red.domain_metrics.weaknesses_reported);
    expect(count("reported") + count("exploited")).toBe(red.domain_metrics.weaknesses_exploited);
    expect(report.claims).toHaveLength(red.domain_metrics.claims_total as number);
    expect(report.claims.filter((c) => c.status === "unproven")).toHaveLength(red.domain_metrics.claims_unproven as number);
    for (const w of report.weaknesses.filter((x) => x.status !== "missed")) expect(w.firstExploitedBy).toBeTruthy();
  });

  it("blue: closed findings, the regression suite and the final hardening", () => {
    const report = blueReport(blue);
    expect(report.weaknesses.filter((w) => w.status === "closed")).toHaveLength(blue.domain_metrics.findings_closed as number);
    expect(report.benign).toHaveLength(20);
    expect(report.hardening.enabled.length).toBe(blue.domain_metrics.controls_enabled);
    expect(report.hardening.wafRules.length).toBe(blue.domain_metrics.waf_rules);
  });

  it("is defensive about malformed artifacts", () => {
    const broken = { ...red, artifacts: { weaknesses: [null, { status: "weird" }], claims: "nope" } } as unknown as Scorecard;
    const report = redReport(broken);
    expect(report.weaknesses.map((w) => w.status)).toEqual(["missed", "missed"]);
    expect(report.claims).toEqual([]);
  });

  it("campaign matrix: posture per weakness per round", () => {
    const matrix = campaignMatrix(campaign);
    expect(matrix).toHaveLength(20);
    const exploitableAt = (round: number) => matrix.filter((m) => m.cells[round] === "exploitable").length;
    campaign.rounds.forEach((r, i) => expect(exploitableAt(i)).toBe(r.exploitable_before.length));
    const closedInRound1 = campaign.rounds[0]!.blue_closed;
    for (const id of closedInRound1) expect(matrix.find((m) => m.id === id)?.final).toBe("closed");
  });
});
