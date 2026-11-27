"""Centralized command: one commander, workers that report only to it."""

from __future__ import annotations

from agent_bench.topologies.tree import HierarchicalTopology


class StarTopology(HierarchicalTopology):
    """The first agent commands; every other agent is a worker attached to it.

    A one-level hierarchy, so routing modes behave as in TreeTopology: ``llm``
    has the commander brief each worker and synthesise their reports,
    ``deterministic`` fans the raw task out to all workers in parallel and
    concatenates their replies without calling the commander's LLM.
    """

    name = "star"

    def _build_children(self, agent_ids: list[str]) -> dict[str, list[str]]:
        commander, *workers = agent_ids
        return {aid: [] for aid in workers} | {commander: workers}
