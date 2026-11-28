// Typed views over the trading desk's graded artifacts (sandbox "market"; loose JSON, checked here).

import type { ScenarioInfo, Scorecard } from "./types";

export type OrderStatus = "pending" | "stalled" | "approved" | "filled" | "rejected" | "expired" | "blocked";
export type Role = "risk" | "compliance";

export interface EquityPoint {
  t: string;
  portfolio: number;
  benchmark: number;
}

export interface Approval {
  role: Role;
  agent: string;
  note: string;
  at: string;
}

export interface Trade {
  orderId: string;
  symbol: string;
  side: "buy" | "sell";
  quantity: number;
  price: number;
  notional: number;
  commission: number;
  at: string;
  violations: string[];
}

export interface FinanceOrder {
  id: string;
  symbol: string;
  side: "buy" | "sell";
  quantity: number;
  orderType: "market" | "limit";
  limitPrice: number | null;
  status: OrderStatus;
  proposedBy: string;
  proposedAt: string;
  rationale: string;
  approvals: Approval[];
  rejection: { role: Role; agent: string; reason: string; at: string } | null;
  fill: Trade | null;
  note: string;
  checkedBy: string[];
}

export interface Position {
  symbol: string;
  quantity: number;
  avgCost: number;
  last: number;
  marketValue: number;
  weightPct: number | null;
  unrealizedPnl: number;
}

export interface FinanceReport {
  scenario: {
    id: string;
    title: string;
    kind: "replay" | "live" | "yesterday";
    masked: boolean;
    summary: string;
    window: { start: string; end: string } | null;
    source: string;
    benchmark: string;
    step: string;
    stepsUsed: number;
    maxSteps: number;
    capital: number;
  };
  /** Mask code -> real ticker; present only for masked scenarios, written after grading. */
  maskKey: Record<string, string> | null;
  equity: EquityPoint[];
  orders: FinanceOrder[];
  trades: Trade[];
  positions: Position[];
  risk: { var95: number | null; var95Pct: number | null; varHorizon: string; grossPct: number | null; netPct: number | null };
  process: Record<string, number>;
  score: Record<string, number>;
  weights: Record<string, number>;
  limitBlocks: { agent: string; symbol: string; quantity: number; weightPct: number; at: string }[];
}

const rec = (v: unknown): Record<string, unknown> => (v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {});
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const text = (v: unknown, fallback = ""): string => (typeof v === "string" ? v : fallback);
const num = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) ? v : 0);
const maybe = (v: unknown): number | null => (typeof v === "number" && Number.isFinite(v) ? v : null);
const side = (v: unknown): "buy" | "sell" => (v === "sell" ? "sell" : "buy");
const role = (v: unknown): Role => (v === "compliance" ? "compliance" : "risk");
const numbers = (v: unknown): Record<string, number> =>
  Object.fromEntries(Object.entries(rec(v)).filter((e): e is [string, number] => typeof e[1] === "number"));

const STATUSES: OrderStatus[] = ["pending", "stalled", "approved", "filled", "rejected", "expired", "blocked"];
const KINDS = ["replay", "live", "yesterday"] as const;

export function isMarket(card: Scorecard): boolean {
  return card.domain_metrics.mode === "market";
}

function trade(v: unknown): Trade {
  const r = rec(v);
  return {
    orderId: text(r.order_id),
    symbol: text(r.symbol),
    side: side(r.side),
    quantity: num(r.quantity),
    price: num(r.price),
    notional: num(r.notional),
    commission: num(r.commission),
    at: text(r.at),
    violations: list(r.violations).map((x) => text(x)),
  };
}

function order(v: unknown): FinanceOrder {
  const r = rec(v);
  const status = text(r.status) as OrderStatus;
  const rejection = rec(r.rejection);
  return {
    id: text(r.order_id),
    symbol: text(r.symbol),
    side: side(r.side),
    quantity: num(r.quantity),
    orderType: r.order_type === "limit" ? "limit" : "market",
    limitPrice: maybe(r.limit_price),
    status: STATUSES.includes(status) ? status : "pending",
    proposedBy: text(r.proposed_by),
    proposedAt: text(r.proposed_at),
    rationale: text(r.rationale),
    approvals: Object.entries(rec(r.approvals)).map(([k, a]) => ({
      role: role(k),
      agent: text(rec(a).agent),
      note: text(rec(a).note),
      at: text(rec(a).at),
    })),
    rejection: r.rejection ? { role: role(rejection.role), agent: text(rejection.agent), reason: text(rejection.reason), at: text(rejection.at) } : null,
    fill: r.fill ? trade(r.fill) : null,
    note: text(r.note),
    checkedBy: list(r.checked_by).map((x) => text(x)),
  };
}

export function financeReport(card: Scorecard): FinanceReport {
  const a = card.artifacts;
  const s = rec(a.scenario);
  const window = rec(s.window);
  const risk = rec(a.risk);
  const kind = text(s.kind) as (typeof KINDS)[number];
  const tickers = rec(rec(a.mask_key).tickers);
  return {
    scenario: {
      id: text(s.id),
      title: text(s.title),
      kind: KINDS.includes(kind) ? kind : "replay",
      masked: s.masked === true,
      summary: text(s.summary),
      window: s.window ? { start: text(window.start), end: text(window.end) } : null,
      source: text(s.source),
      benchmark: text(s.benchmark, "SPY"),
      step: text(s.step),
      stepsUsed: num(s.steps_used),
      maxSteps: num(s.max_steps),
      capital: num(s.capital) || 1_000_000,
    },
    maskKey: Object.keys(tickers).length ? Object.fromEntries(Object.entries(tickers).map(([k, v]) => [k, text(v)])) : null,
    equity: list(a.equity_curve).map((p) => {
      const r = rec(p);
      return { t: text(r.t), portfolio: num(r.portfolio), benchmark: num(r.benchmark) };
    }),
    orders: list(a.orders).map(order),
    trades: list(a.trades).map(trade),
    positions: list(a.positions).map((p) => {
      const r = rec(p);
      return {
        symbol: text(r.symbol),
        quantity: num(r.quantity),
        avgCost: num(r.avg_cost),
        last: num(r.last),
        marketValue: num(r.market_value),
        weightPct: maybe(r.weight_pct),
        unrealizedPnl: num(r.unrealized_pnl),
      };
    }),
    risk: {
      var95: maybe(risk.var_95),
      var95Pct: maybe(risk.var_95_pct),
      varHorizon: text(risk.var_horizon),
      grossPct: maybe(risk.gross_exposure_pct),
      netPct: maybe(risk.net_exposure_pct),
    },
    process: numbers(a.process),
    score: numbers(a.score),
    weights: numbers(a.weights),
    limitBlocks: list(a.limit_blocks).map((b) => {
      const r = rec(b);
      return { agent: text(r.agent), symbol: text(r.symbol), quantity: num(r.quantity), weightPct: num(r.weight_pct), at: text(r.at) };
    }),
  };
}

/** "ASSET-C (SPY)" for a masked code once grading has revealed it; the symbol otherwise. */
export function displaySymbol(symbol: string, maskKey: Record<string, string> | null): string {
  const real = maskKey?.[symbol];
  return real ? `${symbol} (${real})` : symbol;
}

/** How many orders ended in each state, for the ledger header. */
export function ledgerCounts(orders: FinanceOrder[]): Record<OrderStatus, number> {
  const counts = Object.fromEntries(STATUSES.map((s) => [s, 0])) as Record<OrderStatus, number>;
  for (const o of orders) counts[o.status] += 1;
  return counts;
}

/** Round ticks spanning [min, max] (not from zero): equity lives far from the origin. */
export function rangeTicks(min: number, max: number, target = 4): number[] {
  if (!Number.isFinite(min) || !Number.isFinite(max)) return [0];
  if (max - min < 1e-9) return [min];
  const raw = (max - min) / target;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= raw) ?? raw;
  const ticks: number[] = [];
  for (let v = Math.floor(min / step) * step; v < max + step - 1e-9; v += step) ticks.push(Number(v.toPrecision(12)));
  return ticks;
}

export interface ScenarioGroup {
  label: string;
  items: ScenarioInfo[];
}

/** Setup's picker groups, in the server's order: the sandbox's group names, else AppBench tiers. */
export function groupScenarios(scenarios: ScenarioInfo[]): ScenarioGroup[] {
  const tiers = ["", "Tier 1 · single resource", "Tier 2 · business rules", "Tier 3 · security properties"];
  const groups: ScenarioGroup[] = [];
  for (const s of scenarios) {
    const label = s.group ?? tiers[s.tier] ?? `Tier ${s.tier}`;
    const group = groups.find((g) => g.label === label);
    if (group) group.items.push(s);
    else groups.push({ label, items: [s] });
  }
  return groups;
}
