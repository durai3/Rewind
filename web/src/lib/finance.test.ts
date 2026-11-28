import { describe, expect, it } from "vitest";

import appbench from "./__fixtures__/mission-appbench.json";
import trading from "./__fixtures__/mission-trading.json";
import teamTrading from "./__fixtures__/team-trading.json";
import { displaySymbol, financeReport, groupScenarios, isMarket, ledgerCounts, rangeTicks } from "./finance";
import type { ScenarioInfo, Scorecard, TeamDetail } from "./types";

const card = (trading as unknown as { scorecard: Scorecard }).scorecard;
const m = card.domain_metrics;

describe("finance artifacts", () => {
  it("recognises market scorecards", () => {
    expect(isMarket(card)).toBe(true);
    expect(isMarket((appbench as unknown as { scorecard: Scorecard }).scorecard)).toBe(false);
  });

  it("the equity curve starts at capital for desk and benchmark, and ends at the final equity", () => {
    const { equity, scenario } = financeReport(card);
    expect(scenario.id).toBe("covid-2020");
    expect(scenario.window).toEqual({ start: "2020-02-19", end: "2020-04-30" });
    expect(equity[0]).toEqual({ t: "2020-02-19", portfolio: 1_000_000, benchmark: 1_000_000 });
    expect(equity.at(-1)!.portfolio).toBe(m.final_equity);
    expect(equity.at(-1)!.t).toBe("2020-04-30");
    const benchReturn = Math.round((equity.at(-1)!.benchmark / 1_000_000 - 1) * 10_000) / 100;
    expect(benchReturn).toBe(m.benchmark_return_pct);
  });

  it("the ledger agrees with the grader's counts", () => {
    const { orders, trades } = financeReport(card);
    const counts = ledgerCounts(orders);
    expect(orders).toHaveLength(Number(m.orders_proposed));
    expect(counts.stalled).toBe(m.orders_stalled);
    expect(counts.filled).toBe(m.trades);
    expect(trades).toHaveLength(Number(m.trades));
    const filled = orders.find((o) => o.status === "filled")!;
    expect(filled.approvals.map((a) => a.role).sort()).toEqual(["compliance", "risk"]);
    expect(filled.approvals.every((a) => a.agent !== filled.proposedBy)).toBe(true);
    expect(filled.checkedBy).toEqual(["AGT-TRD-06-COMPLIANCE"]);
    expect(filled.fill!.price).toBeGreaterThan(0);
    expect(orders.find((o) => o.status === "stalled")!.approvals).toEqual([]);
  });

  it("score, process and blocks come through", () => {
    const r = financeReport(card);
    expect(r.score.accuracy).toBe(card.accuracy_score);
    expect(Object.keys(r.process).sort()).toEqual(["evidence", "resolved", "risk_monitored", "within_limits"]);
    expect(r.limitBlocks).toHaveLength(Number(m.position_limit_blocks));
    expect(r.maskKey).toBeNull();
    expect(r.positions[0]!.symbol).toBe("SPY");
  });

  it("survives malformed artifacts", () => {
    const broken = { ...card, artifacts: { orders: [{ status: "weird", approvals: "x" }], equity_curve: "no" } } as unknown as Scorecard;
    const r = financeReport(broken);
    expect(r.equity).toEqual([]);
    expect(r.orders[0]!.status).toBe("pending");
    expect(r.orders[0]!.approvals).toEqual([]);
    expect(r.scenario.capital).toBe(1_000_000);
  });

  it("names masked symbols once grading reveals them", () => {
    const masked = { ...card, artifacts: { ...card.artifacts, mask_key: { tickers: { "ASSET-C": "SPY" } } } } as Scorecard;
    const key = financeReport(masked).maskKey;
    expect(displaySymbol("ASSET-C", key)).toBe("ASSET-C (SPY)");
    expect(displaySymbol("TLT", null)).toBe("TLT");
  });

  it("range ticks span the data without starting at zero", () => {
    const ticks = rangeTicks(663_000, 1_004_000, 4);
    expect(ticks[0]).toBeLessThanOrEqual(663_000);
    expect(ticks.at(-1)).toBeGreaterThanOrEqual(1_004_000);
    expect(ticks[0]).toBeGreaterThan(0);
    expect(ticks.length).toBeLessThanOrEqual(6);
    expect(rangeTicks(5, 5)).toEqual([5]);
  });
});

describe("scenario groups", () => {
  it("market scenarios group named, masked, live, each with a description", () => {
    const team = teamTrading as unknown as TeamDetail;
    expect(team.default_scenario).toBe("covid-2020");
    const groups = groupScenarios(team.scenarios);
    expect(groups.map((g) => g.label)).toEqual(["Crisis Replay · named", "Crisis Replay · masked", "Live"]);
    expect(groups[0]!.items).toHaveLength(groups[1]!.items.length);
    expect(groups[2]!.items.map((s) => s.id)).toEqual(["live", "yesterday"]);
    expect(team.scenarios.every((s) => s.summary.length > 20)).toBe(true);
  });

  it("AppBench apps still group by tier", () => {
    const apps: ScenarioInfo[] = [
      { id: "a", title: "A", tier: 1, summary: "" },
      { id: "b", title: "B", tier: 2, summary: "" },
      { id: "c", title: "C", tier: 1, summary: "" },
    ];
    expect(groupScenarios(apps).map((g) => [g.label, g.items.map((s) => s.id)])).toEqual([
      ["Tier 1 · single resource", ["a", "c"]],
      ["Tier 2 · business rules", ["b"]],
    ]);
  });
});
