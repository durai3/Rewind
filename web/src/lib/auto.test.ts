import { describe, expect, it } from "vitest";

import { placeLabels } from "../components/ParetoChart";
import fixture from "./__fixtures__/tournament.json";
import {
  advisorHint,
  paretoPoints,
  parseAdvice,
  parseInsights,
  parseTournament,
  parseTournamentSummary,
  halvingSchedule,
  progressFraction,
  significanceStatements,
} from "./auto";

const t = parseTournament(fixture);

describe("tournament parsing (recorded mock tournament: 3 topologies, 2 replicates)", () => {
  it("reads the spec, schedule and progress", () => {
    expect(t.state).toBe("finished");
    expect(t.teamId).toBe("finance.desk");
    expect(t.candidates).toEqual(["star", "tree", "chain"]);
    expect(t.replicates).toBe(2);
    expect(t.schedule).toEqual([3, 2]);
    expect(t.missionsDone).toBe(t.missionsPlanned);
    expect(t.missionsPlanned).toBe(5);
    expect(t.missionsFullGrid).toBe(6);
    expect(progressFraction(t)).toBe(1);
  });

  it("every topology's missions are linked, one per replicate it ran", () => {
    for (const topology of t.candidates) {
      const runs = t.runs[topology] ?? [];
      expect(runs.length).toBe(t.progress[topology]?.missions);
      expect(runs.map((r) => r.replicate)).toEqual(runs.map((_, i) => i));
      for (const r of runs) expect(r.missionId).toMatch(/^[0-9a-f]{32}$/);
    }
    const eliminated = t.candidates.filter((c) => t.progress[c]?.status === "eliminated");
    expect(eliminated).toHaveLength(1);
    expect(t.runs[eliminated[0]!]).toHaveLength(1);
  });

  it("results are ranked, with utility within [0, 1] and the recommendation from the facts", () => {
    const a = t.analysis!;
    expect(a.results.map((r) => r.rank)).toEqual([1, 2, 3]);
    for (const r of a.results) expect(r.utility).toBeGreaterThanOrEqual(0);
    for (const r of a.results) expect(r.utility).toBeLessThanOrEqual(1);
    const rec = a.recommendation!;
    expect(rec.winnerByUtility).toBe(a.results[0]!.topology);
    expect(rec.facts.recommended).toBe(rec.topology);
    expect(rec.text).toContain(`${rec.topology.charAt(0).toUpperCase()}${rec.topology.slice(1)}`);
    expect((rec.facts.winner as { utility: number }).utility).toBe(a.results[0]!.utility);
  });

  it("the Pareto points are the flagged results and the front is sorted by tokens", () => {
    const { points, front } = paretoPoints(t.analysis!);
    expect(points).toHaveLength(3);
    expect(front.map((p) => p.topology)).toEqual(t.analysis!.pareto.slice().sort((x, y) => {
      const tok = (k: string) => points.find((p) => p.topology === k)!.tokens;
      return tok(x) - tok(y);
    }));
    for (let i = 1; i < front.length; i++) expect(front[i]!.tokens).toBeGreaterThanOrEqual(front[i - 1]!.tokens);
  });

  it("significance statements quote the backend's tests", () => {
    const statements = significanceStatements(t.analysis!);
    expect(statements).toHaveLength(2);
    expect(statements[0]).toContain("Wilcoxon signed-rank, 2 paired replicates");
    expect(statements[0]).toContain(`p = ${t.analysis!.topTwo!.pValue}`);
    expect(statements[1]).toMatch(/^Friedman across/);
  });

  it("the Advisor's prior pick and regret are carried through", () => {
    expect(t.regret?.advisorPick).toBe("chain");
    expect(t.regret?.regret).toBe(0);
  });

  it("is defensive about malformed responses", () => {
    const broken = parseTournament({ state: "weird", runs: { star: [null], nope: [] }, analysis: { results: [{ topology: "x" }, null] } });
    expect(broken.state).toBe("queued");
    expect(broken.runs.star).toHaveLength(1);
    expect(Object.keys(broken.runs)).toEqual(["star"]);
    expect(broken.analysis?.results).toEqual([]);
    expect(broken.analysis?.recommendation).toBeNull();
    expect(parseTournament(null).analysis).toBeNull();
  });
});

describe("Pareto chart labels", () => {
  it("clustered dots get labels that do not overlap", () => {
    const dots = [
      { cx: 300, cy: 40, text: "Star" },
      { cx: 312, cy: 40, text: "Tree" },
      { cx: 520, cy: 40, text: "Debate" },
      { cx: 528, cy: 40, text: "Mesh" },
      { cx: 536, cy: 40, text: "Blackboard" },
    ];
    const placed = placeLabels(dots);
    const box = (p: (typeof placed)[number]) => {
      const w = p.text.length * 6.6;
      return { x0: p.anchor === "end" ? p.x - w : p.x, x1: p.anchor === "end" ? p.x : p.x + w, y0: p.y - 11, y1: p.y + 3 };
    };
    for (let i = 0; i < placed.length; i++)
      for (let j = i + 1; j < placed.length; j++) {
        const a = box(placed[i]!);
        const b = box(placed[j]!);
        expect(a.x0 < b.x1 && a.x1 > b.x0 && a.y0 < b.y1 && a.y1 > b.y0, `${placed[i]!.text} / ${placed[j]!.text}`).toBe(false);
      }
  });
});

describe("halving schedule preview", () => {
  it("matches the backend's schedule", () => {
    expect(halvingSchedule(t.candidates.length, t.replicates, t.halving)).toEqual(t.schedule);
    expect(halvingSchedule(6, 3, true)).toEqual([6, 3, 2]);
    expect(halvingSchedule(6, 5, true)).toEqual([6, 3, 2, 2, 2]);
    expect(halvingSchedule(1, 3, true)).toEqual([1, 1, 1]);
    expect(halvingSchedule(6, 2, false)).toEqual([6, 6]);
    expect(halvingSchedule(0, 2, true)).toEqual([]);
  });
});

describe("advisor and insights", () => {
  it("phrases the hint with pick, confidence and runs", () => {
    expect(advisorHint({ pick: "tree", confidence: 0.62, totalRuns: 14, basis: "team" })).toBe(
      "Advisor suggests Tree · confidence 0.62 from 14 past runs",
    );
    expect(advisorHint({ pick: "chain", confidence: 0.1, totalRuns: 1, basis: "domain" })).toBe(
      "Advisor suggests Chain · confidence 0.10 from 1 past run (this domain)",
    );
    expect(advisorHint(parseAdvice({ pick: "tree", confidence: 0.75, total_runs: 12, basis: "knn" }))).toBe(
      "Advisor suggests Tree · confidence 0.75 from 12 past runs (feature k-NN)",
    );
    expect(advisorHint(parseAdvice({ pick: null, note: "not enough history" }))).toMatch(/no history yet/);
    expect(advisorHint(null)).toMatch(/no history yet/);
  });

  it("parses bootstrap 95% CIs and Nemenyi critical-difference diagrams", () => {
    const parsed = parseTournament({
      tournament_id: "t1",
      state: "finished",
      spec: { team_id: "finance.desk", topologies: ["tree", "star", "chain"], seeds: 4 },
      analysis: {
        weights: { accuracy: 0.4, cost: 0.25, speed: 0.2, safety: 0.15 },
        results: [
          {
            topology: "tree",
            replicates: 4,
            accuracy: { n: 4, mean: 0.9, sd: 0.04, ci95_low: 0.86, ci95_high: 0.94 },
            tokens: { n: 4, mean: 3000, sd: 100, ci95_low: 2900, ci95_high: 3100 },
            duration_ms: { n: 4, mean: 500, sd: 20 },
            policy_blocks: { n: 4, mean: 0, sd: 0 },
            normalised: { accuracy: 1, cost: 1, speed: 1, safety: 1 },
            utility: 1,
            rank: 1,
          },
        ],
        nemenyi: {
          topologies: ["tree", "star", "chain"],
          blocks: 4,
          alpha: 0.05,
          critical_difference: 1.657,
          average_ranks: { tree: 1.25, star: 1.75, chain: 3.0 },
          cliques: [["tree", "star"]],
        },
      },
    });
    expect(parsed.analysis?.results[0]?.accuracy.ci95Low).toBe(0.86);
    expect(parsed.analysis?.results[0]?.accuracy.ci95High).toBe(0.94);
    expect(parsed.analysis?.nemenyi?.criticalDifference).toBe(1.657);
    expect(parsed.analysis?.nemenyi?.cliques).toEqual([["tree", "star"]]);
  });

  it("parses insights per team", () => {
    const insights = parseInsights({
      teams: [
        {
          team_id: "finance.desk",
          name: "Trading desk",
          domain: "finance",
          runs: 5,
          models: ["mock/mock"],
          topologies: [{ topology: "chain", runs: 2, ok_runs: 2, accuracy_mean: 1, tokens_mean: 5523, duration_ms_mean: 3, success_rate: 1 }],
          latest_tournament: { tournament_id: "abc", state: "finished", spec: { team_id: "finance.desk" }, recommended: "chain" },
          advisor: { pick: "chain", confidence: 0.33, total_runs: 5, basis: "team", note: null },
        },
      ],
      benchmark_sweeps: [{ domain: "security", runs: 3, topologies: [] }],
      total_runs: 8,
    });
    const desk = insights.teams[0]!;
    expect(desk.topologies[0]).toMatchObject({ topology: "chain", okRuns: 2, tokensMean: 5523 });
    expect(desk.latestTournament).toMatchObject({ id: "abc", recommended: "chain", teamId: "finance.desk" });
    expect(desk.advisor.pick).toBe("chain");
    expect(insights.sweeps[0]?.domain).toBe("security");
    expect(insights.totalRuns).toBe(8);
    expect(parseTournamentSummary({}).recommended).toBeNull();
  });
});
