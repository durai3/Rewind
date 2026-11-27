import { useTooltip } from "./Charts";
import { type Analysis, paretoPoints, topologyName } from "../lib/auto";
import { fmtCount, fmtScore } from "../lib/format";
import { niceTicks } from "../lib/timeline";

// Accuracy (up is better) against mean tokens (left is better), one dot per
// topology. Identity is carried by the direct label, not by colour, so every
// dot shares one hue: Pareto-optimal dots are filled and joined by a dashed
// front, dominated dots are hollow rings.

const WIDTH = 640;
const HEIGHT = 320;
const LEFT = 48;
const RIGHT = 24;
const TOP = 30;
const BOTTOM = 44;
const PLOT_H = HEIGHT - TOP - BOTTOM;

interface Placed {
  text: string;
  x: number;
  y: number;
  anchor: "start" | "end";
  leader: boolean;
  lx: number;
  ly: number;
}

/**
 * Greedy direct-label placement: try slots around each dot (right, left,
 * above, below, then further out with a leader line) and take the first
 * whose box clears every label and dot already placed.
 */
export function placeLabels(dots: { cx: number; cy: number; text: string }[]): Placed[] {
  const charW = 6.6;
  const h = 14;
  const boxes: { x0: number; x1: number; y0: number; y1: number }[] = dots.map((d) => ({
    x0: d.cx - 8,
    x1: d.cx + 8,
    y0: d.cy - 8,
    y1: d.cy + 8,
  }));
  const overlaps = (b: { x0: number; x1: number; y0: number; y1: number }) =>
    b.x0 < LEFT || b.x1 > WIDTH || b.y0 < 0 || b.y1 > TOP + PLOT_H || boxes.some((o) => b.x0 < o.x1 && b.x1 > o.x0 && b.y0 < o.y1 && b.y1 > o.y0);
  const order = dots.map((_, i) => i).sort((a, b) => dots[a]!.cx - dots[b]!.cx);
  const placed: Placed[] = new Array(dots.length);
  for (const i of order) {
    const d = dots[i]!;
    const w = d.text.length * charW;
    const slots: [number, number, "start" | "end", boolean][] = [
      [d.cx + 10, d.cy + 4, "start", false],
      [d.cx - 10, d.cy + 4, "end", false],
      [d.cx - w / 2, d.cy - 12, "start", false],
      [d.cx - w / 2, d.cy + 22, "start", false],
      ...[28, 44, 60, 76].flatMap((dy): [number, number, "start" | "end", boolean][] => [
        [d.cx + 6, d.cy - dy, "start", true],
        [d.cx + 6, d.cy + dy + 8, "start", true],
        [d.cx - 6, d.cy - dy, "end", true],
      ]),
    ];
    const fit =
      slots.find(([sx, sy, anchor]) => !overlaps({ x0: anchor === "end" ? sx - w : sx, x1: anchor === "end" ? sx : sx + w, y0: sy - h + 3, y1: sy + 3 })) ?? slots[0]!;
    const [sx, sy, anchor, leader] = fit;
    boxes.push({ x0: anchor === "end" ? sx - w : sx, x1: anchor === "end" ? sx : sx + w, y0: sy - h + 3, y1: sy + 3 });
    placed[i] = { text: d.text, x: sx, y: sy, anchor, leader, lx: sx, ly: sy - 4 };
  }
  return placed;
}

export function ParetoChart({ analysis }: { analysis: Analysis }) {
  const { box, show, hide, node } = useTooltip();
  const { points, front } = paretoPoints(analysis);
  const byTopology = Object.fromEntries(analysis.results.map((r) => [r.topology, r]));
  const xTicks = niceTicks(Math.max(1, ...points.map((p) => p.tokens)), 4);
  const xMax = xTicks.at(-1) ?? 1;
  const yTicks = [0, 0.25, 0.5, 0.75, 1];
  const plotW = WIDTH - LEFT - RIGHT;
  const plotH = PLOT_H;
  const x =(tokens: number) => LEFT + (tokens / xMax) * plotW;
  const y = (accuracy: number) => TOP + plotH - Math.max(0, Math.min(1, accuracy)) * plotH;

  // Topologies at the same spot share one label instead of overprinting.
  const spots = new Map<string, typeof points>();
  for (const p of points) {
    const key = `${Math.round(x(p.tokens))}:${Math.round(y(p.accuracy))}`;
    spots.set(key, [...(spots.get(key) ?? []), p]);
  }
  const labels = placeLabels(
    [...spots.values()].map((group) => ({
      cx: x(group[0]!.tokens),
      cy: y(group[0]!.accuracy),
      text: group.map((g) => topologyName(g.topology)).join(", "),
    })),
  );

  return (
    <div className="chart-box" ref={box}>
      <svg className="chart" viewBox={`0 0 ${WIDTH} ${HEIGHT}`} role="img" aria-label="Mean accuracy against mean tokens per topology, with the Pareto front">
        {yTicks.map((t) => (
          <g key={`y${t}`}>
            <line className="grid-line" x1={LEFT} x2={WIDTH - RIGHT} y1={y(t)} y2={y(t)} />
            <text className="axis-text num" x={LEFT - 8} y={y(t) + 4} textAnchor="end">
              {t.toFixed(2)}
            </text>
          </g>
        ))}
        {xTicks.map((t) => (
          <text key={`x${t}`} className="axis-text num" x={x(t)} y={TOP + plotH + 16} textAnchor="middle">
            {fmtCount(t)}
          </text>
        ))}
        <line className="baseline" x1={LEFT} x2={WIDTH - RIGHT} y1={y(0)} y2={y(0)} />
        <text className="axis-text" x={LEFT + plotW / 2} y={HEIGHT - 6} textAnchor="middle">
          Mean tokens per mission (fewer is better)
        </text>
        <text className="axis-text" transform={`translate(12 ${TOP + plotH / 2}) rotate(-90)`} textAnchor="middle">
          Mean accuracy
        </text>
        {front.length > 1 && (
          <polyline
            points={front.map((p) => `${x(p.tokens)},${y(p.accuracy)}`).join(" ")}
            fill="none"
            stroke="var(--seq-strong)"
            strokeWidth={2}
            strokeDasharray="5 4"
          />
        )}
        {[...spots.values()].map((group, i) => {
          const p = group[0]!;
          const cx = x(p.tokens);
          const cy = y(p.accuracy);
          const label = labels[i]!;
          const body = (
            <>
              {group.map((g) => {
                const r = byTopology[g.topology];
                return (
                  <span key={g.topology} style={{ display: "block" }}>
                    <strong>
                      {topologyName(g.topology)} {g.pareto ? "· Pareto-optimal" : "· dominated"}
                    </strong>
                    accuracy {fmtScore(r?.accuracy.mean)} ± {fmtScore(r?.accuracy.sd)} · {fmtCount(r?.tokens.mean)} tokens ± {fmtCount(r?.tokens.sd)}
                    <br />
                    utility {fmtScore(r?.utility)} · {r?.replicates} replicate{r?.replicates === 1 ? "" : "s"}
                  </span>
                );
              })}
            </>
          );
          return (
            <g key={p.topology} onMouseMove={(e) => show(e, body)} onMouseLeave={hide}>
              <circle
                cx={cx}
                cy={cy}
                r={6}
                fill={p.pareto ? "var(--seq-strong)" : "var(--surface-1)"}
                stroke={p.pareto ? "var(--surface-1)" : "var(--seq-strong)"}
                strokeWidth={2}
              />
              {label.leader && <line x1={cx} y1={cy} x2={label.lx} y2={label.ly} stroke="var(--axis)" strokeWidth={1} />}
              <text x={label.x} y={label.y} textAnchor={label.anchor}>
                {label.text}
              </text>
              <circle className="hit" cx={cx} cy={cy} r={16} />
            </g>
          );
        })}
      </svg>
      <div className="legend" aria-hidden="true">
        <span>
          <i style={{ background: "var(--seq-strong)", borderRadius: "50%" }} />
          Pareto-optimal
        </span>
        <span>
          <i style={{ background: "transparent", border: "2px solid var(--seq-strong)", borderRadius: "50%", width: 6, height: 6 }} />
          Dominated (another topology is at least as accurate for fewer tokens)
        </span>
      </div>
      {node}
    </div>
  );
}
