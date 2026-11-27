// Node positions for each topology on a fixed 1000x600 canvas. Each layout is
// chosen so the shape reads at a glance: the hub in the middle of a star, the
// reporting lines of a tree, the assembly line of a chain, two camps facing a
// judge in a debate. The graph itself (nodes, edges) always comes from the
// backend's topology, so a layout never invents or drops a link.

import { BOARD_NODE, USER_NODE } from "./missionState";
import type { Topology, TopologyGraph } from "./types";

export const VIEW = { width: 1000, height: 600 } as const;
export const NODE_RADIUS = 30;
/** Codename and stats lines sit under each node; layouts keep them on the canvas. */
export const LABEL_SPACE = 80;

export interface Point {
  x: number;
  y: number;
}

export interface PseudoNode extends Point {
  id: string;
  label: string;
  kind: "user" | "board";
}

export interface CampLabel extends Point {
  label: string;
}

export interface Layout {
  nodes: Record<string, Point>;
  pseudo: PseudoNode[];
  camps: CampLabel[];
}

const CENTER = { x: VIEW.width / 2, y: 300 };

function ellipse(ids: string[], rx: number, ry: number, offsetDeg: number, center = CENTER) {
  const out: Record<string, Point> = {};
  ids.forEach((id, i) => {
    const angle = ((offsetDeg + (i * 360) / ids.length) * Math.PI) / 180;
    out[id] = { x: center.x + rx * Math.cos(angle), y: center.y + ry * Math.sin(angle) };
  });
  return out;
}

function star(ids: string[]): Layout {
  const [hub, ...workers] = ids;
  const n = Math.max(workers.length, 1);
  // Half-step offset keeps the top of the ring free for the USER node.
  const ring = ellipse(workers, 320, 185, -90 + 180 / n, { x: CENTER.x, y: 315 });
  return {
    nodes: hub ? { [hub]: { x: CENTER.x, y: 315 }, ...ring } : ring,
    pseudo: [{ id: USER_NODE, label: "Mission", kind: "user", x: CENTER.x, y: 60 }],
    camps: [],
  };
}

function tree(ids: string[], graph: TopologyGraph): Layout {
  const children = new Map<string, string[]>();
  for (const [parent, child] of graph.edges) children.set(parent, [...(children.get(parent) ?? []), child]);
  const root = ids[0];
  const depth = new Map<string, number>();
  const leaves: string[] = [];
  const visit = (id: string, d: number) => {
    depth.set(id, d);
    const kids = children.get(id) ?? [];
    if (!kids.length) leaves.push(id);
    kids.forEach((k) => visit(k, d + 1));
  };
  if (root) visit(root, 0);
  const margin = 110;
  const slot = (VIEW.width - 2 * margin) / Math.max(leaves.length, 1);
  const x = new Map<string, number>();
  leaves.forEach((id, i) => x.set(id, margin + (i + 0.5) * slot));
  const place = (id: string): number => {
    const kids = children.get(id) ?? [];
    if (!kids.length) return x.get(id) ?? CENTER.x;
    const xs = kids.map(place);
    const mid = (Math.min(...xs) + Math.max(...xs)) / 2;
    x.set(id, mid);
    return mid;
  };
  if (root) place(root);
  const levels = Math.max(...[...depth.values(), 0]) + 1;
  const top = 150;
  const step = levels > 1 ? (VIEW.height - LABEL_SPACE - 10 - top) / (levels - 1) : 0;
  const nodes: Record<string, Point> = {};
  // Agents the edges never reach (none for valid trees) still get a slot.
  ids.forEach((id, i) => {
    nodes[id] = {
      x: x.get(id) ?? margin + i * 40,
      y: top + (depth.get(id) ?? levels) * step,
    };
  });
  return {
    nodes,
    pseudo: [{ id: USER_NODE, label: "Mission", kind: "user", x: nodes[root ?? ""]?.x ?? CENTER.x, y: 60 }],
    camps: [],
  };
}

function chain(ids: string[]): Layout {
  const left = 90;
  const right = VIEW.width - 210;
  const step = ids.length > 1 ? (right - left) / (ids.length - 1) : 0;
  const nodes: Record<string, Point> = {};
  ids.forEach((id, i) => {
    nodes[id] = { x: left + i * step, y: 300 + (i % 2 === 0 ? -70 : 70) };
  });
  return {
    nodes,
    pseudo: [{ id: USER_NODE, label: "Mission", kind: "user", x: VIEW.width - 70, y: 300 }],
    camps: [],
  };
}

function mesh(ids: string[]): Layout {
  return { nodes: ellipse(ids, 340, 200, -90), pseudo: [], camps: [] };
}

function blackboard(ids: string[]): Layout {
  return {
    nodes: ellipse(ids, 390, 210, -90),
    pseudo: [{ id: BOARD_NODE, label: "Shared board", kind: "board", x: CENTER.x, y: CENTER.y }],
    camps: [],
  };
}

function debate(ids: string[], stances: Record<string, string> = {}): Layout {
  const [judge, ...debaters] = ids;
  const campOf = (id: string, i: number) => stances[id]?.split(":")[0]?.trim() || (i % 2 ? "side B" : "side A");
  const camps: string[] = [];
  debaters.forEach((id, i) => {
    const camp = campOf(id, i);
    if (!camps.includes(camp)) camps.push(camp);
  });
  const columnX = (k: number) =>
    camps.length === 2 ? (k === 0 ? 250 : VIEW.width - 250) : (VIEW.width * (k + 1)) / (camps.length + 1);
  const nodes: Record<string, Point> = {};
  if (judge) nodes[judge] = { x: CENTER.x, y: 90 };
  const filled = camps.map(() => 0);
  debaters.forEach((id, i) => {
    const k = camps.indexOf(campOf(id, i));
    const row = filled[k] ?? 0;
    filled[k] = row + 1;
    nodes[id] = { x: columnX(k), y: 260 + row * 112 };
  });
  return {
    nodes,
    pseudo: [],
    camps: camps.map((label, k) => ({ label, x: columnX(k), y: 205 })),
  };
}

export function layoutGraph(
  topology: Topology | string,
  graph: TopologyGraph,
  options: { stances?: Record<string, string> } = {},
): Layout {
  const ids = graph.nodes.map((n) => n.id);
  switch (topology) {
    case "star":
      return star(ids);
    case "tree":
      return tree(ids, graph);
    case "chain":
      return chain(ids);
    case "blackboard":
      return blackboard(ids);
    case "debate":
      return debate(ids, options.stances);
    default:
      return mesh(ids);
  }
}

/** Every position a message can travel to, agents and pseudo-nodes alike. */
export function positions(layout: Layout): Record<string, Point> {
  return { ...layout.nodes, ...Object.fromEntries(layout.pseudo.map((p) => [p.id, { x: p.x, y: p.y }])) };
}
