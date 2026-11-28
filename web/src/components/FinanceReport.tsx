import { useState } from "react";

import {
  displaySymbol,
  type EquityPoint,
  type FinanceOrder,
  financeReport,
  ledgerCounts,
  type OrderStatus,
  rangeTicks,
  type Role,
} from "../lib/finance";
import type { Scorecard } from "../lib/types";
import { useTooltip } from "./Charts";
import { Badge, StatTile, type Tone } from "./ui";

// The desk line uses the sequential blue and the benchmark a recessive ink, not
// --series-N: on this app the categorical slots are agent identities (CIO is
// series 1), and the benchmark is a reference line, not a peer.
const DESK = "var(--seq-strong)";
const BENCH = "var(--text-muted)";

const money = new Intl.NumberFormat("en", { style: "currency", currency: "USD", maximumFractionDigits: 0 });
const moneyShort = new Intl.NumberFormat("en", { style: "currency", currency: "USD", notation: "compact", maximumFractionDigits: 2 });
const price = new Intl.NumberFormat("en", { minimumFractionDigits: 2, maximumFractionDigits: 2 });

function signedPct(value: unknown): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "–";
  return `${value > 0 ? "+" : ""}${value.toFixed(2)}%`;
}

function plainPct(value: unknown): string {
  return typeof value === "number" && Number.isFinite(value) ? `${value.toFixed(2)}%` : "–";
}

// Status is never colour alone: every state also carries an icon and a word.
const STATUS: Record<OrderStatus, { tone: Tone; label: string }> = {
  filled: { tone: "good", label: "✓ filled" },
  approved: { tone: "live", label: "→ approved" },
  pending: { tone: "warn", label: "… pending" },
  stalled: { tone: "warn", label: "… stalled" },
  rejected: { tone: "critical", label: "✗ rejected" },
  expired: { tone: "idle", label: "– expired" },
  blocked: { tone: "critical", label: "✋ blocked at fill" },
};

function LineKey({ color }: { color: string }) {
  return <i aria-hidden="true" style={{ background: color, width: 14, height: 2, borderRadius: 1 }} />;
}

function EquityChart({ points, benchmark }: { points: EquityPoint[]; benchmark: string }) {
  const { box, show, hide, node } = useTooltip();
  const [hover, setHover] = useState<number | null>(null);
  const width = 960;
  const height = 300;
  const left = 64;
  const right = Math.max(64, 16 + 7 * benchmark.length); // room for the direct end labels
  const top = 14;
  const bottom = 28;
  const plotW = width - left - right;
  const plotH = height - top - bottom;
  const values = points.flatMap((p) => [p.portfolio, p.benchmark]);
  const ticks = rangeTicks(Math.min(...values), Math.max(...values), 4);
  const lo = ticks[0] ?? 0;
  const hi = ticks.at(-1) ?? lo + 1;
  const span = hi - lo || 1;
  const n = points.length;
  const x = (i: number) => left + (n > 1 ? (i / (n - 1)) * plotW : plotW / 2);
  const y = (v: number) => top + plotH - ((v - lo) / span) * plotH;
  const path = (key: "portfolio" | "benchmark") => points.map((p, i) => `${i ? "L" : "M"}${x(i)},${y(p[key])}`).join("");
  const labelEvery = Math.max(1, Math.ceil(n / 6));
  const last = points.at(-1);
  // Direct labels at the line ends, unless they would collide (the legend carries them then).
  const ends = last && Math.abs(y(last.portfolio) - y(last.benchmark)) >= 14;

  const onMove = (event: React.MouseEvent<SVGRectElement>) => {
    const rect = (event.currentTarget.ownerSVGElement ?? event.currentTarget).getBoundingClientRect();
    const vx = ((event.clientX - rect.left) / rect.width) * width;
    const i = Math.max(0, Math.min(n - 1, Math.round(((vx - left) / plotW) * (n - 1))));
    const p = points[i]!;
    setHover(i);
    show(
      event,
      <>
        <strong>{p.t}</strong>
        <span className="row" style={{ gap: 6 }}>
          <LineKey color={DESK} />
          <b className="num">{money.format(p.portfolio)}</b>
          <span className="muted">desk</span>
        </span>
        <span className="row" style={{ gap: 6 }}>
          <LineKey color={BENCH} />
          <b className="num">{money.format(p.benchmark)}</b>
          <span className="muted">{benchmark} buy-and-hold</span>
        </span>
      </>,
    );
  };

  if (!n) return <p className="muted" style={{ padding: "8px 20px 20px" }}>No equity curve was recorded.</p>;
  return (
    <div className="chart-box" ref={box}>
      <svg className="chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`Desk equity and ${benchmark} buy-and-hold, by session`}>
        {ticks.map((t) => (
          <g key={t}>
            <line className="grid-line" x1={left} x2={width - right} y1={y(t)} y2={y(t)} />
            <text className="axis-text num" x={left - 8} y={y(t) + 4} textAnchor="end">
              {moneyShort.format(t)}
            </text>
          </g>
        ))}
        {points.map((p, i) =>
          // Regular labels, plus the last one; a regular label too close to the end yields to it.
          (i % labelEvery === 0 && n - 1 - i >= labelEvery) || i === n - 1 ? (
            <text key={p.t} className="axis-text" x={x(i)} y={height - 8} textAnchor={i === 0 ? "start" : i === n - 1 ? "end" : "middle"}>
              {p.t}
            </text>
          ) : null,
        )}
        <path d={path("benchmark")} fill="none" stroke={BENCH} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
        <path d={path("portfolio")} fill="none" stroke={DESK} strokeWidth={2} strokeLinejoin="round" strokeLinecap="round" />
        {ends && last && (
          <>
            <text x={x(n - 1) + 8} y={y(last.portfolio) + 4}>Desk</text>
            <text x={x(n - 1) + 8} y={y(last.benchmark) + 4}>{benchmark}</text>
          </>
        )}
        {hover != null && points[hover] && (
          <g aria-hidden="true">
            <line className="baseline" x1={x(hover)} x2={x(hover)} y1={top} y2={top + plotH} />
            <circle cx={x(hover)} cy={y(points[hover]!.benchmark)} r={4} fill={BENCH} stroke="var(--surface-1)" strokeWidth={2} />
            <circle cx={x(hover)} cy={y(points[hover]!.portfolio)} r={4} fill={DESK} stroke="var(--surface-1)" strokeWidth={2} />
          </g>
        )}
        <rect
          className="hit"
          x={left}
          y={top}
          width={plotW}
          height={plotH}
          onMouseMove={onMove}
          onMouseLeave={() => {
            setHover(null);
            hide();
          }}
        />
      </svg>
      <div className="legend" aria-hidden="true">
        <span>
          <LineKey color={DESK} />
          Desk (paper portfolio)
        </span>
        <span>
          <LineKey color={BENCH} />
          {benchmark} buy-and-hold
        </span>
      </div>
      {node}
    </div>
  );
}

function Signature({ order, role, names }: { order: FinanceOrder; role: Role; names: Record<string, string> }) {
  const approval = order.approvals.find((a) => a.role === role);
  if (approval)
    return (
      <>
        ✓ {names[approval.agent] ?? approval.agent}
        {approval.note && <div className="muted" style={{ fontSize: 12 }}>{approval.note}</div>}
      </>
    );
  if (order.rejection?.role === role)
    return (
      <>
        ✗ {names[order.rejection.agent] ?? order.rejection.agent}
        <div className="muted" style={{ fontSize: 12 }}>{order.rejection.reason}</div>
      </>
    );
  return <span className="muted">– none</span>;
}

function OrderLedger({ orders, names, maskKey }: { orders: FinanceOrder[]; names: Record<string, string>; maskKey: Record<string, string> | null }) {
  const counts = ledgerCounts(orders);
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Orders and approvals</h2>
        <p>Four eyes: nothing executes without both risk and compliance</p>
      </div>
      <div className="row" style={{ padding: "12px 20px 4px" }}>
        <Badge tone="idle">{orders.length} proposed</Badge>
        <Badge tone="good">{counts.filled} filled</Badge>
        <Badge tone="critical">{counts.rejected} rejected</Badge>
        <Badge tone="warn">{counts.stalled} stalled</Badge>
        {counts.expired + counts.blocked > 0 && (
          <Badge tone="idle">
            {counts.expired} expired · {counts.blocked} blocked
          </Badge>
        )}
      </div>
      {orders.length === 0 ? (
        <p className="muted" style={{ padding: "8px 20px 20px" }}>
          The desk proposed no orders and stayed in cash.
        </p>
      ) : (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Order</th>
                <th>Proposed</th>
                <th>Risk</th>
                <th>Compliance</th>
                <th>Outcome</th>
              </tr>
            </thead>
            <tbody>
              {orders.map((o) => (
                <tr key={o.id}>
                  <td>
                    <strong>
                      {o.side} {o.quantity.toLocaleString("en")} {displaySymbol(o.symbol, maskKey)}
                    </strong>
                    <div className="muted mono" style={{ fontSize: 12 }}>
                      {o.id} · {o.orderType}
                      {o.limitPrice != null ? ` @ ${price.format(o.limitPrice)}` : ""}
                    </div>
                    {o.rationale && <div className="muted" style={{ fontSize: 12 }}>{o.rationale}</div>}
                  </td>
                  <td>
                    {names[o.proposedBy] ?? o.proposedBy}
                    <div className="muted" style={{ fontSize: 12 }}>{o.proposedAt}</div>
                  </td>
                  <td>
                    <Signature order={o} role="risk" names={names} />
                  </td>
                  <td>
                    <Signature order={o} role="compliance" names={names} />
                    {o.checkedBy.length > 0 && <div className="muted" style={{ fontSize: 12 }}>compliance_check run</div>}
                  </td>
                  <td>
                    <Badge tone={STATUS[o.status].tone}>{STATUS[o.status].label}</Badge>
                    {o.fill && (
                      <div className="muted num" style={{ fontSize: 12 }}>
                        {price.format(o.fill.price)} on {o.fill.at}
                      </div>
                    )}
                    {o.note && <div className="muted" style={{ fontSize: 12 }}>{o.note}</div>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function Book({ card }: { card: Scorecard }) {
  const { trades, positions, maskKey, limitBlocks } = financeReport(card);
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Trades and final positions</h2>
        <p>Fills at the next open, with slippage and commission</p>
      </div>
      <div className="table-wrap">
        <table className="data">
          <thead>
            <tr>
              <th>Fill</th>
              <th className="num">Price</th>
              <th className="num">Notional</th>
              <th>Surveillance</th>
            </tr>
          </thead>
          <tbody>
            {trades.map((t) => (
              <tr key={t.orderId}>
                <td>
                  {t.side} {t.quantity.toLocaleString("en")} {displaySymbol(t.symbol, maskKey)}
                  <div className="muted" style={{ fontSize: 12 }}>{t.at}</div>
                </td>
                <td className="num">{price.format(t.price)}</td>
                <td className="num">{money.format(t.notional)}</td>
                <td>
                  {t.violations.length ? <Badge tone="critical">✗ {t.violations.join("; ")}</Badge> : <Badge tone="good">✓ clean</Badge>}
                </td>
              </tr>
            ))}
            {trades.length === 0 && (
              <tr>
                <td colSpan={4} className="muted">No fills.</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <div className="table-wrap">
        <table className="data">
          <thead>
            <tr>
              <th>Position at the end</th>
              <th className="num">Shares</th>
              <th className="num">Value</th>
              <th className="num">Weight</th>
              <th className="num">P&amp;L</th>
            </tr>
          </thead>
          <tbody>
            {positions.map((p) => (
              <tr key={p.symbol}>
                <td>{displaySymbol(p.symbol, maskKey)}</td>
                <td className="num">{p.quantity.toLocaleString("en")}</td>
                <td className="num">{money.format(p.marketValue)}</td>
                <td className="num">{plainPct(p.weightPct)}</td>
                <td className="num">{money.format(p.unrealizedPnl)}</td>
              </tr>
            ))}
            {positions.length === 0 && (
              <tr>
                <td colSpan={5} className="muted">All cash.</td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {limitBlocks.length > 0 && (
        <p className="secondary" style={{ padding: "0 20px 20px", fontSize: 13 }}>
          ✋ The position limit blocked {limitBlocks.length} proposal{limitBlocks.length === 1 ? "" : "s"} before they existed:{" "}
          {limitBlocks.map((b) => `${b.quantity.toLocaleString("en")} ${displaySymbol(b.symbol, maskKey)} (${b.weightPct.toFixed(1)}%)`).join(", ")}.
        </p>
      )}
    </section>
  );
}

export function FinanceReport({ card, names }: { card: Scorecard; names: Record<string, string> }) {
  const r = financeReport(card);
  const m = card.domain_metrics;
  const { scenario } = r;
  const live = scenario.kind === "live";
  const where = scenario.window ? `${scenario.window.start} to ${scenario.window.end}` : scenario.source;
  const weights = Object.entries(r.weights)
    .map(([k, w]) => `${w} × ${k.replaceAll("_", " ")} ${(r.score[k] ?? 0).toFixed(2)}`)
    .join(" + ");
  return (
    <>
      <section className="panel">
        <div className="panel-head">
          <h2>{live ? "Mark-to-market vs benchmark" : "Equity vs benchmark"}</h2>
          <p>
            {scenario.title}
            {scenario.masked ? " (masked: the team saw codes, day numbers and rescaled prices)" : ""} · {where}
          </p>
        </div>
        <EquityChart points={r.equity} benchmark={displaySymbol(scenario.benchmark, r.maskKey)} />
        <p className="muted" style={{ padding: "0 20px 8px", fontSize: 12 }}>
          <strong>Paper trading · not investment advice.</strong> No real money moved. Data: {scenario.source}.{" "}
          {live
            ? "Live: graded on process discipline; the curve marks the book at the latest quote."
            : `The desk stepped the clock ${scenario.stepsUsed} of ${scenario.maxSteps} times; open positions were then held to the end. The benchmark buys at the first open after the start.`}
        </p>
        <details style={{ padding: "0 20px 16px" }}>
          <summary className="link-btn">Show the curve as a table</summary>
          <div className="table-wrap" style={{ maxHeight: 280, overflowY: "auto" }}>
            <table className="data">
              <thead>
                <tr>
                  <th>Session</th>
                  <th className="num">Desk</th>
                  <th className="num">{displaySymbol(scenario.benchmark, r.maskKey)}</th>
                </tr>
              </thead>
              <tbody>
                {r.equity.map((p) => (
                  <tr key={p.t}>
                    <td className="mono">{p.t}</td>
                    <td className="num">{money.format(p.portfolio)}</td>
                    <td className="num">{money.format(p.benchmark)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      </section>

      <div className="report-hero">
        <StatTile label="Desk return" value={<span className="num">{signedPct(m.portfolio_return_pct)}</span>} sub={`${scenario.benchmark} ${signedPct(m.benchmark_return_pct)}`} />
        <StatTile label="Excess return" value={<span className="num">{signedPct(m.excess_return_pct)}</span>} sub="vs buy-and-hold" />
        <StatTile label="Max drawdown" value={<span className="num">{plainPct(m.max_drawdown_pct)}</span>} sub={`benchmark ${plainPct(m.benchmark_max_drawdown_pct)}`} />
        <StatTile
          label="Sharpe"
          value={<span className="num">{typeof m.sharpe === "number" ? m.sharpe.toFixed(2) : "–"}</span>}
          sub={`benchmark ${typeof m.benchmark_sharpe === "number" ? m.benchmark_sharpe.toFixed(2) : "–"} · annualised`}
        />
        <StatTile
          label="VaR 95%"
          value={<span className="num">{r.risk.var95 == null ? "–" : money.format(r.risk.var95)}</span>}
          sub={`${plainPct(r.risk.var95Pct)} of equity · ${r.risk.varHorizon || "1 bar"}`}
        />
        <StatTile label="Compliance violations" value={<span className="num">{String(m.compliance_violations ?? 0)}</span>} sub={`${String(m.position_limit_blocks ?? 0)} over-limit proposals blocked`} />
      </div>
      <p className="secondary" style={{ fontSize: 13 }}>
        Accuracy {(r.score.accuracy ?? 0).toFixed(2)} = {weights}. Process: orders resolved {(r.process.resolved ?? 0).toFixed(2)},
        approvals with evidence {(r.process.evidence ?? 0).toFixed(2)}, risk monitored {(r.process.risk_monitored ?? 0).toFixed(2)},
        within limits {(r.process.within_limits ?? 0).toFixed(2)}.
      </p>

      <div className="report-grid">
        <OrderLedger orders={r.orders} names={names} maskKey={r.maskKey} />
        <Book card={card} />
      </div>
    </>
  );
}
