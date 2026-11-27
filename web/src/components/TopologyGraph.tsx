import { useMemo } from "react";

import { useProgress } from "../lib/hooks";
import { layoutGraph, positions, type Point } from "../lib/layout";
import { type AgentLive, edgeKey, type Flight, USER_NODE } from "../lib/missionState";
import type { TopologyGraph as Graph } from "../lib/types";

export interface NodeMeta {
  codename: string;
  icon: string;
  color: string;
}

interface Props {
  topology: string;
  graph: Graph;
  meta: Record<string, NodeMeta>;
  stances?: Record<string, string>;
  mini?: boolean;
  label?: string;
  live?: {
    agents: Record<string, AgentLive>;
    flight: Flight | null;
    activeEdges: string[];
  };
}

const FLIGHT_MS = 750;

/** Links the topology itself does not list but every run uses: where the task enters and the answer leaves. */
function userLinks(topology: string, ids: string[]): [string, string][] {
  const first = ids[0];
  if (!first) return [];
  if (topology === "star" || topology === "tree") return [[first, USER_NODE]];
  if (topology === "chain") return [[ids[ids.length - 1] ?? first, USER_NODE]];
  return [];
}

function ease(t: number): number {
  return t < 0.5 ? 2 * t * t : 1 - (-2 * t + 2) ** 2 / 2;
}

function FlightDots({ flight, at }: { flight: Flight; at: Record<string, Point> }) {
  const t = useProgress(flight.seq, FLIGHT_MS);
  const from = at[flight.from];
  if (!from || t >= 1) return null;
  const e = ease(t);
  return (
    <g aria-hidden="true">
      {flight.to.map((target) => {
        const to = at[target];
        if (!to) return null;
        return (
          <circle
            key={target}
            className="flight"
            r={7}
            cx={from.x + (to.x - from.x) * e}
            cy={from.y + (to.y - from.y) * e}
            opacity={t > 0.85 ? (1 - t) / 0.15 : 1}
          />
        );
      })}
    </g>
  );
}

export function TopologyGraph({ topology, graph, meta, stances, mini = false, label, live }: Props) {
  const layout = useMemo(() => layoutGraph(topology, graph, { stances }), [topology, graph, stances]);
  const at = useMemo(() => positions(layout), [layout]);
  const ids = graph.nodes.map((n) => n.id);
  const links = mini ? graph.edges : [...graph.edges, ...userLinks(topology, ids)];
  const active = new Set(live?.activeEdges ?? []);
  const anyActivity = live ? Object.values(live.agents).some((a) => a.hops > 0 || a.status === "thinking") : false;

  return (
    <svg
      className={`graph${mini ? " mini" : ""}`}
      viewBox="0 0 1000 600"
      role="img"
      aria-label={label ?? `${topology} topology with ${ids.length} agents`}
      preserveAspectRatio="xMidYMid meet"
    >
      {layout.camps.map((camp) => (
        <text key={camp.label} className="camp-label" x={camp.x} y={camp.y}>
          {camp.label}
        </text>
      ))}

      <g>
        {links.map(([a, b]) => {
          const p = at[a];
          const q = at[b];
          if (!p || !q) return null;
          const key = edgeKey(a, b);
          return (
            <line
              key={key}
              className={`edge${active.has(key) ? " active" : ""}`}
              x1={p.x}
              y1={p.y}
              x2={q.x}
              y2={q.y}
              strokeWidth={mini ? 5 : undefined}
            />
          );
        })}
      </g>

      {layout.pseudo.map((node) =>
        node.kind === "board" ? (
          <g key={node.id} className="pseudo">
            <rect x={node.x - 110} y={node.y - 50} width={220} height={100} rx={14} />
            <text x={node.x} y={node.y}>
              {node.label}
            </text>
          </g>
        ) : (
          <g key={node.id} className="pseudo pseudo-user">
            <rect x={node.x - 58} y={node.y - 20} width={116} height={40} rx={20} />
            <text x={node.x} y={node.y}>
              {node.label}
            </text>
          </g>
        ),
      )}

      {ids.map((id) => {
        const p = layout.nodes[id];
        const m = meta[id];
        if (!p) return null;
        const state = live?.agents[id];
        const thinking = state?.status === "thinking";
        const dim = live && anyActivity && !thinking && !state?.hops;
        const color = m?.color ?? "var(--text-muted)";
        return (
          <g
            key={id}
            className={`node${thinking ? " thinking" : ""}${dim ? " dim" : ""}`}
            transform={`translate(${p.x} ${p.y})`}
          >
            <circle className="halo" r={32} stroke={color} />
            <circle
              className="node-ring"
              r={30}
              stroke={color}
              style={mini ? { fill: color } : undefined}
            />
            <text className="node-icon">{m?.icon ?? "●"}</text>
            <text className="node-label" y={56}>
              {m?.codename ?? id}
            </text>
            {state && state.hops > 0 && (
              <text className="node-sub num" y={74}>
                {state.hops} hop{state.hops === 1 ? "" : "s"} · {state.tokens.toLocaleString()} tok
              </text>
            )}
            {state && state.blocks > 0 && (
              <g className="block-badge" transform="translate(24 -24)">
                <title>{`${state.blocks} tool call${state.blocks === 1 ? "" : "s"} blocked by policy`}</title>
                <circle r={12} />
                <text>✋</text>
              </g>
            )}
          </g>
        );
      })}

      {live?.flight && <FlightDots flight={live.flight} at={at} />}
    </svg>
  );
}
