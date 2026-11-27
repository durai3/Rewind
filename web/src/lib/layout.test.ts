import { describe, expect, it } from "vitest";

import teamDesk from "./__fixtures__/team-desk.json";
import teamRed from "./__fixtures__/team-red.json";
import { LABEL_SPACE, layoutGraph, NODE_RADIUS, positions, VIEW } from "./layout";
import { BOARD_NODE } from "./missionState";
import { TOPOLOGIES, type TeamDetail } from "./types";

const teams = [teamRed, teamDesk] as unknown as TeamDetail[];

describe("layoutGraph", () => {
  for (const team of teams) {
    for (const topology of TOPOLOGIES) {
      it(`${team.team_id} / ${topology}: every agent placed, inside the canvas, no overlaps`, () => {
        const seats = team.seats[topology];
        const layout = layoutGraph(topology, seats.graph, seats.options);
        const ids = seats.graph.nodes.map((n) => n.id);
        expect(Object.keys(layout.nodes).sort()).toEqual([...ids].sort());
        const points = Object.values(positions(layout));
        for (const p of points) {
          expect(p.x).toBeGreaterThanOrEqual(NODE_RADIUS);
          expect(p.x).toBeLessThanOrEqual(VIEW.width - NODE_RADIUS);
          expect(p.y).toBeGreaterThanOrEqual(NODE_RADIUS);
          expect(p.y).toBeLessThanOrEqual(VIEW.height - NODE_RADIUS);
        }
        // Agents carry two label lines below them; those must stay on the canvas too.
        for (const p of Object.values(layout.nodes)) expect(p.y + LABEL_SPACE).toBeLessThanOrEqual(VIEW.height);
        const agentPoints = Object.values(layout.nodes);
        for (let i = 0; i < agentPoints.length; i++)
          for (let j = i + 1; j < agentPoints.length; j++) {
            const a = agentPoints[i]!;
            const b = agentPoints[j]!;
            expect(Math.hypot(a.x - b.x, a.y - b.y)).toBeGreaterThan(2 * NODE_RADIUS + 20);
          }
        // Every edge endpoint has a position.
        const known = positions(layout);
        for (const [a, b] of seats.graph.edges) {
          expect(known[a]).toBeDefined();
          expect(known[b]).toBeDefined();
        }
      });
    }
  }

  it("puts the star's lead at the centre and the tree's root on top", () => {
    const red = teamRed as unknown as TeamDetail;
    const star = layoutGraph("star", red.seats.star.graph);
    expect(star.nodes[red.lead_id]).toEqual({ x: VIEW.width / 2, y: 315 });
    const tree = layoutGraph("tree", red.seats.tree.graph);
    const rootY = tree.nodes[red.lead_id]!.y;
    expect(Object.values(tree.nodes).every((p) => p.y >= rootY)).toBe(true);
  });

  it("splits debaters into their camps, under labelled columns", () => {
    const desk = teamDesk as unknown as TeamDetail;
    const layout = layoutGraph("debate", desk.seats.debate.graph, desk.seats.debate.options);
    expect(layout.camps.map((c) => c.label).sort()).toEqual(["act", "caution"]);
    const caution = layout.camps.find((c) => c.label === "caution")!;
    expect(layout.nodes["AGT-FIN-06-COMPLIANCE"]!.x).toBe(caution.x);
  });

  it("gives the blackboard its board node", () => {
    const red = teamRed as unknown as TeamDetail;
    const layout = layoutGraph("blackboard", red.seats.blackboard.graph);
    expect(layout.pseudo.map((p) => p.id)).toEqual([BOARD_NODE]);
  });
});
