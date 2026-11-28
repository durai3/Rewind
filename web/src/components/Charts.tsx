import { type ReactNode, useRef, useState } from "react";

import { fmtCount, fmtDuration, fmtUsd } from "../lib/format";
import { niceTicks, type Timeline } from "../lib/timeline";

// Chart conventions (see the dataviz rules): bars <= 24px with a 4px rounded
// data-end, a 2px surface gap between stacked segments, hairline recessive
// grid, text in text tokens (never the series colour), a legend for two or
// more series, a hover tooltip on every mark, and a table view in the page.

interface TipState {
  x: number;
  y: number;
  body: ReactNode;
}

export function useTooltip() {
  const box = useRef<HTMLDivElement>(null);
  const [tip, setTip] = useState<TipState | null>(null);
  const show = (event: React.MouseEvent, body: ReactNode) => {
    const rect = box.current?.getBoundingClientRect();
    if (!rect) return;
    setTip({ x: event.clientX - rect.left, y: event.clientY - rect.top, body });
  };
  const hide = () => setTip(null);
  const node = tip ? (
    <div className="tooltip" style={{ left: tip.x, top: tip.y }} role="tooltip">
      {tip.body}
    </div>
  ) : null;
  return { box, show, hide, node };
}

/** A bar whose right end is rounded (4px) and whose left end is square. */
function endRoundedBar(x: number, y: number, w: number, h: number, r = 4): string {
  const rr = Math.min(r, w, h / 2);
  return `M${x},${y}H${x + w - rr}Q${x + w},${y} ${x + w},${y + rr}V${y + h - rr}Q${x + w},${y + h} ${x + w - rr},${y + h}H${x}Z`;
}

export interface SeatRow {
  id: string;
  label: string;
  color: string;
  prompt: number;
  completion: number;
  model: string;
  usd: number | null;
}

export function SeatBars({ rows }: { rows: SeatRow[] }) {
  const { box, show, hide, node } = useTooltip();
  const width = 640;
  const labelW = 120;
  const valueW = 64;
  const rowH = 36;
  const barH = 18;
  const top = 8;
  const plotW = width - labelW - valueW;
  const max = Math.max(1, ...rows.map((r) => r.prompt + r.completion));
  const ticks = niceTicks(max, 4);
  const scaleMax = ticks.at(-1) ?? max;
  const x = (v: number) => labelW + (v / scaleMax) * plotW;
  const height = top + rows.length * rowH + 24;

  return (
    <div className="chart-box" ref={box}>
      <svg className="chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Tokens per agent, prompt and completion">
        {ticks.map((t) => (
          <g key={t}>
            <line className="grid-line" x1={x(t)} x2={x(t)} y1={top - 4} y2={top + rows.length * rowH} />
            <text className="axis-text num" x={x(t)} y={height - 6} textAnchor="middle">
              {fmtCount(t)}
            </text>
          </g>
        ))}
        <line className="baseline" x1={labelW} x2={labelW} y1={top - 4} y2={top + rows.length * rowH} />
        {rows.map((r, i) => {
          const y = top + i * rowH + (rowH - barH) / 2;
          const promptW = Math.max(0, x(r.prompt) - labelW);
          const completionW = Math.max(0, x(r.prompt + r.completion) - labelW - promptW - 2);
          const body = (
            <>
              <strong>{r.label}</strong>
              {fmtCount(r.prompt)} prompt · {fmtCount(r.completion)} completion
              <br />
              {r.model} · {fmtUsd(r.usd)}
            </>
          );
          return (
            <g key={r.id} onMouseMove={(e) => show(e, body)} onMouseLeave={hide}>
              <circle cx={10} cy={y + barH / 2} r={5} fill={r.color} />
              <text x={22} y={y + barH / 2 + 4}>
                {r.label}
              </text>
              {completionW > 0 ? (
                <>
                  <rect x={labelW} y={y} width={promptW} height={barH} fill="var(--seq-strong)" />
                  <path d={endRoundedBar(labelW + promptW + 2, y, completionW, barH)} fill="var(--seq-light)" />
                </>
              ) : (
                <path d={endRoundedBar(labelW, y, promptW, barH)} fill="var(--seq-strong)" />
              )}
              <text className="num" x={x(r.prompt + r.completion) + 8} y={y + barH / 2 + 4}>
                {fmtCount(r.prompt + r.completion)}
              </text>
              <rect className="hit" x={0} y={top + i * rowH} width={width} height={rowH} />
            </g>
          );
        })}
      </svg>
      <div className="legend" aria-hidden="true">
        <span>
          <i style={{ background: "var(--seq-strong)" }} />
          Prompt tokens
        </span>
        <span>
          <i style={{ background: "var(--seq-light)" }} />
          Completion tokens
        </span>
      </div>
      {node}
    </div>
  );
}

export function TimelineChart({
  timeline,
  names,
  colors,
}: {
  timeline: Timeline;
  names: Record<string, string>;
  colors: Record<string, string>;
}) {
  const { box, show, hide, node } = useTooltip();
  const width = 640;
  const labelW = 120;
  const rowH = 34;
  const barH = 14;
  const top = 8;
  const plotW = width - labelW - 16;
  const ticks = niceTicks(timeline.durationMs, 5);
  const scaleMax = Math.max(timeline.durationMs, ticks.at(-1) ?? 1);
  const x = (ms: number) => labelW + (ms / scaleMax) * plotW;
  const lanes = timeline.agents;
  const height = top + lanes.length * rowH + 26;

  return (
    <div className="chart-box" ref={box}>
      <svg className="chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="When each agent was working, turn by turn">
        {ticks.map((t) => (
          <g key={t}>
            <line className="grid-line" x1={x(t)} x2={x(t)} y1={top - 4} y2={top + lanes.length * rowH} />
            <text className="axis-text num" x={x(t)} y={height - 8} textAnchor="middle">
              {fmtDuration(t)}
            </text>
          </g>
        ))}
        {lanes.map((agent, i) => (
          <g key={agent}>
            <circle cx={10} cy={top + i * rowH + rowH / 2} r={5} fill={colors[agent] ?? "var(--text-muted)"} />
            <text x={22} y={top + i * rowH + rowH / 2 + 4}>
              {names[agent] ?? agent}
            </text>
          </g>
        ))}
        {timeline.segments.map((s) => {
          const lane = lanes.indexOf(s.agent);
          const y = top + lane * rowH + (rowH - barH) / 2;
          const x0 = x(s.start);
          const w = Math.max(4, x(s.end) - x0);
          const body = (
            <>
              <strong>
                Hop {s.hop}: {names[s.agent] ?? s.agent} → {names[s.to] ?? (s.to === "*" ? "everyone" : s.to === "USER" ? "mission" : s.to)}
              </strong>
              {fmtDuration(s.end - s.start)} · {fmtCount(s.tokens)} tokens · {s.tools} tool call{s.tools === 1 ? "" : "s"}
              {s.blocks ? ` · ✋ ${s.blocks} blocked` : ""}
            </>
          );
          return (
            <g key={s.hop} onMouseMove={(e) => show(e, body)} onMouseLeave={hide}>
              <rect x={x0} y={y} width={w} height={barH} rx={4} fill={colors[s.agent] ?? "var(--text-muted)"} />
              {s.blocks > 0 && (
                <g transform={`translate(${x0 + w} ${y - 2})`}>
                  <circle r={8} fill="var(--critical)" />
                  <text textAnchor="middle" dominantBaseline="central" style={{ fill: "#fff", fontSize: 9 }}>
                    ✋
                  </text>
                </g>
              )}
              <rect className="hit" x={x0 - 4} y={top + lane * rowH} width={w + 8} height={rowH} />
            </g>
          );
        })}
      </svg>
      {node}
    </div>
  );
}

export interface PostureColumn {
  label: string;
  value: number;
  detail: string;
}

/** Exploitable weaknesses per round: one series, so no legend; the title names it. */
export function PostureBars({ columns, max }: { columns: PostureColumn[]; max: number }) {
  const { box, show, hide, node } = useTooltip();
  const width = 640;
  const height = 240;
  const left = 36;
  const bottom = 28;
  const top = 18;
  const plotH = height - top - bottom;
  const ticks = niceTicks(Math.max(max, 1), 4);
  const scaleMax = ticks.at(-1) ?? max;
  const y = (v: number) => top + plotH - (v / scaleMax) * plotH;
  const band = (width - left - 10) / Math.max(columns.length, 1);
  const barW = Math.min(24, band * 0.5);
  return (
    <div className="chart-box" ref={box}>
      <svg className="chart" viewBox={`0 0 ${width} ${height}`} role="img" aria-label="Exploitable weaknesses at the start of each round">
        {ticks.map((t) => (
          <g key={t}>
            <line className="grid-line" x1={left} x2={width - 10} y1={y(t)} y2={y(t)} />
            <text className="axis-text num" x={left - 8} y={y(t) + 4} textAnchor="end">
              {t}
            </text>
          </g>
        ))}
        <line className="baseline" x1={left} x2={width - 10} y1={y(0)} y2={y(0)} />
        {columns.map((c, i) => {
          const cx = left + band * (i + 0.5);
          const h = y(0) - y(c.value);
          const r = Math.min(4, h);
          const x0 = cx - barW / 2;
          const path = h > 0
            ? `M${x0},${y(0)}V${y(c.value) + r}Q${x0},${y(c.value)} ${x0 + r},${y(c.value)}H${x0 + barW - r}Q${x0 + barW},${y(c.value)} ${x0 + barW},${y(c.value) + r}V${y(0)}Z`
            : "";
          return (
            <g key={c.label} onMouseMove={(e) => show(e, <><strong>{c.label}</strong>{c.detail}</>)} onMouseLeave={hide}>
              {path && <path d={path} fill="var(--seq-strong)" />}
              <text className="num" x={cx} y={y(c.value) - 6} textAnchor="middle">
                {c.value}
              </text>
              <text className="axis-text" x={cx} y={height - 8} textAnchor="middle">
                {c.label}
              </text>
              <rect className="hit" x={cx - band / 2} y={top} width={band} height={plotH} />
            </g>
          );
        })}
      </svg>
      {node}
    </div>
  );
}
