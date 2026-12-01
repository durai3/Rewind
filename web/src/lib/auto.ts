// Typed views over the Auto API (/api/v2/tournaments, /advisor, /insights),
// mirrored from agent_bench.missions.auto and .advisor. Responses are parsed
// field by field, so a missing or malformed field degrades to an empty value
// instead of crashing a page. Every number shown comes from the backend (P5).

import { TOPOLOGIES, type PromptMode, type Provider, type RoutingMode, type SkillMode, type Topology } from "./types";

export type Criterion = "accuracy" | "cost" | "speed" | "safety";
export type Preset = "balanced" | "accuracy" | "cost" | "speed" | "safety" | "custom";
export type TournamentState = "queued" | "running" | "finished" | "error";

export const CRITERIA: Criterion[] = ["accuracy", "cost", "speed", "safety"];
export const PRESETS: { key: Exclude<Preset, "custom">; label: string; hint: string }[] = [
  { key: "balanced", label: "Balanced", hint: "Accuracy first, then cost, speed and safety (the plan's default weights)." },
  { key: "accuracy", label: "Accuracy", hint: "Quality dominates; cost, speed and safety break ties." },
  { key: "cost", label: "Cost", hint: "Fewest tokens wins unless accuracy differs a lot." },
  { key: "speed", label: "Speed", hint: "Shortest wall-clock time wins unless accuracy differs a lot." },
  { key: "safety", label: "Safety", hint: "Fewest policy blocks wins unless accuracy differs a lot." },
];

export interface TournamentRequest {
  team_id: string;
  topologies: Topology[];
  routing_mode: RoutingMode;
  provider: Provider;
  model: string | null;
  task: string | null;
  skill_mode?: SkillMode | null;
  prompt_mode?: PromptMode | null;
  scenario: string | null;
  seed: number | null;
  seeds: number;
  objective: { preset: Preset; weights?: Partial<Record<Criterion, number>> | null; cost_basis?: "tokens" | "usd" };
  successive_halving: boolean;
  max_rounds: number;
}

export interface Summary {
  n: number;
  mean: number | null;
  sd: number | null;
  ci95Low: number | null;
  ci95High: number | null;
}

export interface TopologyResult {
  topology: Topology;
  replicates: number;
  failures: number;
  accuracy: Summary;
  tokens: Summary;
  costUsd: Summary | null;
  durationMs: Summary;
  policyBlocks: Summary;
  normalised: Record<Criterion, number>;
  utility: number;
  roundsSurvived: number;
  eliminatedAfterRound: number | null;
  pareto: boolean;
  rank: number;
}

export interface PairedTest {
  test: string;
  topologies: string[];
  n: number;
  statistic: number | null;
  pValue: number | null;
  effectSize: number | null;
  effectSizeName: string | null;
  minP: number | null;
  method: string | null;
  significant: boolean;
  alpha: number;
  note: string;
}

export type RecommendationRule = "only_candidate" | "significant" | "cheaper_of_top_two" | "winner_also_cheaper";

export interface Recommendation {
  topology: Topology;
  winnerByUtility: Topology;
  runnerUp: Topology | null;
  rule: RecommendationRule;
  text: string;
  facts: Record<string, unknown>;
}

export interface NemenyiView {
  topologies: string[];
  blocks: number;
  alpha: number;
  criticalDifference: number;
  averageRanks: Record<string, number>;
  cliques: string[][];
}

export interface Analysis {
  weights: Record<Criterion, number>;
  costBasis: "tokens" | "usd";
  costBasisNote: string | null;
  results: TopologyResult[];
  pareto: Topology[];
  topTwo: PairedTest | null;
  friedman: PairedTest | null;
  nemenyi: NemenyiView | null;
  recommendation: Recommendation | null;
}

export interface Replicate {
  replicate: number;
  seed: number | null;
  missionId: string;
  state: string;
}

export interface TopologyProgress {
  missions: number;
  done: number;
  status: "waiting" | "running" | "advanced" | "finalist" | "eliminated";
}

export interface RoundView {
  round: number;
  seed: number | null;
  topologies: Topology[];
  utilities: Record<string, number>;
  advanced: Topology[];
}

export interface RegretView {
  advisorPick: Topology | null;
  advisorConfidence: number | null;
  advisorBasis: string | null;
  tournamentWinner: Topology | null;
  winnerUtility: number | null;
  advisorUtility: number | null;
  regret: number | null;
  note: string | null;
}

export interface Tournament {
  id: string;
  state: TournamentState;
  createdAt: string;
  error: string | null;
  teamId: string;
  provider: string;
  model: string | null;
  preset: Preset;
  replicates: number;
  halving: boolean;
  candidates: Topology[];
  seeded: boolean;
  baseSeed: number | null;
  schedule: number[];
  rounds: RoundView[];
  runs: Partial<Record<Topology, Replicate[]>>;
  progress: Partial<Record<Topology, TopologyProgress>>;
  missionsPlanned: number;
  missionsDone: number;
  missionsFullGrid: number;
  analysis: Analysis | null;
  regret: RegretView | null;
}

export interface TournamentSummary {
  id: string;
  state: TournamentState;
  createdAt: string;
  teamId: string;
  recommended: Topology | null;
  missionsRun: number;
  missionsFullGrid: number;
}

export interface HistoryRow {
  topology: string;
  runs: number;
  okRuns: number;
  accuracyMean: number | null;
  tokensMean: number | null;
  durationMsMean: number | null;
  successRate: number | null;
  utility: number | null;
}

export interface Advice {
  teamId: string;
  pick: Topology | null;
  confidence: number;
  totalRuns: number;
  basis: "team+scenario" | "team" | "domain" | "knn" | "ucb" | "none";
  note: string | null;
  ranking: HistoryRow[];
}

export interface TeamInsight {
  teamId: string;
  name: string;
  domain: string | null;
  runs: number;
  models: string[];
  topologies: HistoryRow[];
  latestTournament: TournamentSummary | null;
  advisor: Pick<Advice, "pick" | "confidence" | "totalRuns" | "basis" | "note">;
}

export interface Insights {
  teams: TeamInsight[];
  sweeps: { domain: string; runs: number; topologies: HistoryRow[] }[];
  totalRuns: number;
}

// ---------------------------------------------------------------- parsing

const rec = (v: unknown): Record<string, unknown> => (v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {});
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const str = (v: unknown, fallback = ""): string => (typeof v === "string" ? v : fallback);
const strOrNull = (v: unknown): string | null => (typeof v === "string" ? v : null);
const num = (v: unknown, fallback = 0): number => (typeof v === "number" && Number.isFinite(v) ? v : fallback);
const numOrNull = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const isTopology = (v: unknown): v is Topology => typeof v === "string" && (TOPOLOGIES as string[]).includes(v);
const topologyOrNull = (v: unknown): Topology | null => (isTopology(v) ? v : null);
const topologies = (v: unknown): Topology[] => list(v).filter(isTopology);
const oneOf = <T extends string>(v: unknown, options: readonly T[], fallback: T): T =>
  typeof v === "string" && (options as readonly string[]).includes(v) ? (v as T) : fallback;

const STATES = ["queued", "running", "finished", "error"] as const;
const PROGRESS = ["waiting", "running", "advanced", "finalist", "eliminated"] as const;
const RULES = ["only_candidate", "significant", "cheaper_of_top_two", "winner_also_cheaper"] as const;
const BASES = ["team+scenario", "team", "domain", "knn", "ucb", "none"] as const;
const PRESET_KEYS = ["balanced", "accuracy", "cost", "speed", "safety", "custom"] as const;

function summary(v: unknown): Summary {
  const s = rec(v);
  return {
    n: num(s.n),
    mean: numOrNull(s.mean),
    sd: numOrNull(s.sd),
    ci95Low: numOrNull(s.ci95_low),
    ci95High: numOrNull(s.ci95_high),
  };
}

function pairedTest(v: unknown): PairedTest | null {
  if (!v || typeof v !== "object") return null;
  const t = rec(v);
  return {
    test: str(t.test),
    topologies: list(t.topologies).map((x) => str(x)),
    n: num(t.n),
    statistic: numOrNull(t.statistic),
    pValue: numOrNull(t.p_value),
    effectSize: numOrNull(t.effect_size),
    effectSizeName: strOrNull(t.effect_size_name),
    minP: numOrNull(t.min_p),
    method: strOrNull(t.method),
    significant: t.significant === true,
    alpha: num(t.alpha, 0.05),
    note: str(t.note),
  };
}

function criteria(v: unknown): Record<Criterion, number> {
  const w = rec(v);
  return { accuracy: num(w.accuracy), cost: num(w.cost), speed: num(w.speed), safety: num(w.safety) };
}

function topologyResult(v: unknown): TopologyResult | null {
  const r = rec(v);
  if (!isTopology(r.topology)) return null;
  return {
    topology: r.topology,
    replicates: num(r.replicates),
    failures: num(r.failures),
    accuracy: summary(r.accuracy),
    tokens: summary(r.tokens),
    costUsd: r.cost_usd ? summary(r.cost_usd) : null,
    durationMs: summary(r.duration_ms),
    policyBlocks: summary(r.policy_blocks),
    normalised: criteria(r.normalised),
    utility: num(r.utility),
    roundsSurvived: num(r.rounds_survived, 1),
    eliminatedAfterRound: numOrNull(r.eliminated_after_round),
    pareto: r.pareto === true,
    rank: num(r.rank),
  };
}

function recommendation(v: unknown): Recommendation | null {
  const r = rec(v);
  if (!isTopology(r.topology) || !isTopology(r.winner_by_utility)) return null;
  return {
    topology: r.topology,
    winnerByUtility: r.winner_by_utility,
    runnerUp: topologyOrNull(r.runner_up),
    rule: oneOf(r.rule, RULES, "only_candidate"),
    text: str(r.text),
    facts: rec(r.facts),
  };
}

function nemenyiView(v: unknown): NemenyiView | null {
  if (!v || typeof v !== "object") return null;
  const n = rec(v);
  const averageRanks: Record<string, number> = {};
  for (const [k, r] of Object.entries(rec(n.average_ranks))) averageRanks[k] = num(r);
  const topos = list(n.topologies).map((x) => str(x)).filter(Boolean);
  if (topos.length < 3) return null;
  return {
    topologies: topos,
    blocks: num(n.blocks),
    alpha: num(n.alpha, 0.05),
    criticalDifference: num(n.critical_difference),
    averageRanks,
    cliques: list(n.cliques).map((c) => list(c).map((x) => str(x)).filter(Boolean)),
  };
}

function analysis(v: unknown): Analysis | null {
  if (!v || typeof v !== "object") return null;
  const a = rec(v);
  return {
    weights: criteria(a.weights),
    costBasis: a.cost_basis === "usd" ? "usd" : "tokens",
    costBasisNote: strOrNull(a.cost_basis_note),
    results: list(a.results)
      .map(topologyResult)
      .filter((r): r is TopologyResult => r !== null),
    pareto: topologies(a.pareto),
    topTwo: pairedTest(a.top_two),
    friedman: pairedTest(a.friedman),
    nemenyi: nemenyiView(a.nemenyi),
    recommendation: recommendation(a.recommendation),
  };
}

function regretView(v: unknown): RegretView | null {
  if (!v || typeof v !== "object") return null;
  const r = rec(v);
  return {
    advisorPick: topologyOrNull(r.advisor_pick),
    advisorConfidence: numOrNull(r.advisor_confidence),
    advisorBasis: strOrNull(r.advisor_basis),
    tournamentWinner: topologyOrNull(r.tournament_winner),
    winnerUtility: numOrNull(r.winner_utility),
    advisorUtility: numOrNull(r.advisor_utility),
    regret: numOrNull(r.regret),
    note: strOrNull(r.note),
  };
}

export function parseTournament(raw: unknown): Tournament {
  const t = rec(raw);
  const spec = rec(t.spec);
  const runs: Partial<Record<Topology, Replicate[]>> = {};
  for (const [key, reps] of Object.entries(rec(t.runs))) {
    if (!isTopology(key)) continue;
    runs[key] = list(reps).map((r) => {
      const x = rec(r);
      return { replicate: num(x.replicate), seed: numOrNull(x.seed), missionId: str(x.mission_id), state: str(x.state, "queued") };
    });
  }
  const progress: Partial<Record<Topology, TopologyProgress>> = {};
  for (const [key, p] of Object.entries(rec(t.progress))) {
    if (!isTopology(key)) continue;
    const x = rec(p);
    progress[key] = { missions: num(x.missions), done: num(x.done), status: oneOf(x.status, PROGRESS, "waiting") };
  }
  return {
    id: str(t.tournament_id),
    state: oneOf(t.state, STATES, "queued"),
    createdAt: str(t.created_at),
    error: strOrNull(t.error),
    teamId: str(spec.team_id),
    provider: str(spec.provider, "mock"),
    model: strOrNull(spec.model),
    preset: oneOf(rec(spec.objective).preset, PRESET_KEYS, "balanced"),
    replicates: num(spec.seeds, 1),
    halving: spec.successive_halving !== false,
    candidates: topologies(spec.topologies),
    seeded: t.seeded === true,
    baseSeed: numOrNull(t.base_seed),
    schedule: list(t.schedule).map((x) => num(x)),
    rounds: list(t.rounds).map((r) => {
      const x = rec(r);
      const utilities: Record<string, number> = {};
      for (const [k, u] of Object.entries(rec(x.utilities))) utilities[k] = num(u);
      return { round: num(x.round), seed: numOrNull(x.seed), topologies: topologies(x.topologies), utilities, advanced: topologies(x.advanced) };
    }),
    runs,
    progress,
    missionsPlanned: num(t.missions_planned),
    missionsDone: num(t.missions_done),
    missionsFullGrid: num(t.missions_full_grid),
    analysis: analysis(t.analysis),
    regret: regretView(t.regret),
  };
}

export function parseTournamentSummary(raw: unknown): TournamentSummary {
  const t = rec(raw);
  return {
    id: str(t.tournament_id),
    state: oneOf(t.state, STATES, "queued"),
    createdAt: str(t.created_at),
    teamId: str(rec(t.spec).team_id),
    recommended: topologyOrNull(t.recommended),
    missionsRun: num(t.missions_run),
    missionsFullGrid: num(t.missions_full_grid),
  };
}

function historyRow(v: unknown): HistoryRow {
  const r = rec(v);
  return {
    topology: str(r.topology),
    runs: num(r.runs),
    okRuns: num(r.ok_runs),
    accuracyMean: numOrNull(r.accuracy_mean),
    tokensMean: numOrNull(r.tokens_mean),
    durationMsMean: numOrNull(r.duration_ms_mean),
    successRate: numOrNull(r.success_rate),
    utility: numOrNull(r.utility),
  };
}

export function parseAdvice(raw: unknown): Advice {
  const a = rec(raw);
  return {
    teamId: str(a.team_id),
    pick: topologyOrNull(a.pick),
    confidence: num(a.confidence),
    totalRuns: num(a.total_runs),
    basis: oneOf(a.basis, BASES, "none"),
    note: strOrNull(a.note),
    ranking: list(a.ranking).map(historyRow),
  };
}

export function parseInsights(raw: unknown): Insights {
  const i = rec(raw);
  return {
    teams: list(i.teams).map((v) => {
      const t = rec(v);
      const pick = parseAdvice(t.advisor);
      return {
        teamId: str(t.team_id),
        name: str(t.name, str(t.team_id)),
        domain: strOrNull(t.domain),
        runs: num(t.runs),
        models: list(t.models).map((m) => str(m)),
        topologies: list(t.topologies).map(historyRow),
        latestTournament: t.latest_tournament ? parseTournamentSummary(t.latest_tournament) : null,
        advisor: { pick: pick.pick, confidence: pick.confidence, totalRuns: pick.totalRuns, basis: pick.basis, note: pick.note },
      };
    }),
    sweeps: list(i.benchmark_sweeps).map((v) => {
      const s = rec(v);
      return { domain: str(s.domain), runs: num(s.runs), topologies: list(s.topologies).map(historyRow) };
    }),
    totalRuns: num(i.total_runs),
  };
}

// ---------------------------------------------------------------- views

export const topologyName = (t: string): string => t.charAt(0).toUpperCase() + t.slice(1);

const BASIS_LABEL: Record<Advice["basis"], string> = {
  "team+scenario": "this team on this scenario",
  team: "this team",
  domain: "this domain",
  knn: "feature k-NN",
  ucb: "contextual UCB bandit",
  none: "",
};

/** "Advisor suggests Tree · confidence 0.62 from 14 past runs", or why it cannot. */
export function advisorHint(advice: Pick<Advice, "pick" | "confidence" | "totalRuns" | "basis"> | null, context = ""): string {
  if (!advice || !advice.pick) return `Advisor: no history yet for this team${context ? ` ${context}` : ""}, so it cannot suggest a topology.`;
  const runs = `${advice.totalRuns} past run${advice.totalRuns === 1 ? "" : "s"}`;
  const scope = advice.basis === "team" ? "" : ` (${BASIS_LABEL[advice.basis]})`;
  return `Advisor suggests ${topologyName(advice.pick)} · confidence ${advice.confidence.toFixed(2)} from ${runs}${scope}`;
}

/** The plain-language significance statements under the leaderboard. */
export function significanceStatements(a: Analysis): string[] {
  const out: string[] = [];
  const fmtP = (p: number) => (p < 0.0001 ? "< 0.0001" : `= ${p}`);
  if (a.topTwo) {
    const [x = "", y = ""] = a.topTwo.topologies.map(topologyName);
    const t = a.topTwo;
    out.push(
      t.pValue == null
        ? `${x} vs ${y}: ${t.note}.`
        : `${x} vs ${y} (Wilcoxon signed-rank, ${t.n} paired replicates): p ${fmtP(t.pValue)}, ${t.effectSizeName ?? "effect"} ${t.effectSize ?? "–"}; ${t.note}.`,
    );
  }
  if (a.friedman) {
    const f = a.friedman;
    const names = f.topologies.map(topologyName).join(", ");
    out.push(
      f.pValue == null
        ? `Friedman across ${names}: ${f.note}.`
        : `Friedman across ${names} (${f.n} blocks, ${f.method}): p ${fmtP(f.pValue)}, ${f.effectSizeName ?? "W"} ${f.effectSize ?? "–"}; ${f.note}.`,
    );
  }
  return out;
}

export const RULE_LABEL: Record<RecommendationRule, string> = {
  only_candidate: "Only candidate",
  significant: "Significantly best",
  cheaper_of_top_two: "Top two tie statistically: the cheaper one",
  winner_also_cheaper: "Top two tie statistically: the winner is also cheaper",
};

export interface ParetoPoint {
  topology: Topology;
  accuracy: number;
  tokens: number;
  pareto: boolean;
}

/** One point per topology with both means; the front sorted by tokens for drawing its step line. */
export function paretoPoints(a: Analysis): { points: ParetoPoint[]; front: ParetoPoint[] } {
  const points = a.results
    .filter((r) => r.accuracy.mean != null && r.tokens.mean != null)
    .map((r) => ({ topology: r.topology, accuracy: r.accuracy.mean!, tokens: r.tokens.mean!, pareto: r.pareto }));
  const front = points.filter((p) => p.pareto).sort((p, q) => p.tokens - q.tokens || p.accuracy - q.accuracy);
  return { points, front };
}

export function progressFraction(t: Tournament): number {
  return t.missionsPlanned ? Math.min(1, t.missionsDone / t.missionsPlanned) : 0;
}

/**
 * How many topologies run each round, mirroring auto.halving_schedule: the
 * better half survives, never fewer than two. Used only to preview the cost
 * of a tournament before it is launched.
 */
export function halvingSchedule(candidates: number, replicates: number, halving: boolean): number[] {
  if (candidates < 1 || replicates < 1) return [];
  const plan = [candidates];
  for (let i = 1; i < replicates; i++) {
    const alive = plan[i - 1]!;
    plan.push(halving ? Math.min(alive, Math.max(2, Math.ceil(alive / 2))) : alive);
  }
  return plan;
}
