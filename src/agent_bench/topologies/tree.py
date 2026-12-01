"""Hierarchical cascade: Director -> Leads -> Workers, strictly parent-child."""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Mapping, Sequence

from opentelemetry.trace import Tracer

from agent_bench.agent import Participant
from agent_bench.config import FrameworkConfig, RoutingMode
from agent_bench.topologies.base import USER, BaseTopology, RunContext, format_reports


class HierarchicalTopology(BaseTopology):
    """Shared engine for star and tree: instructions flow down parent->child
    edges and reports flow back up; siblings never talk to each other.

    ``llm`` routing: every internal node writes instructions for each child,
    then synthesises its children's reports. ``deterministic`` routing: internal
    nodes spend zero tokens. They forward the task unchanged, fan out with
    asyncio.gather, and concatenate the reports, so only leaves call the LLM.
    """

    min_agents = 2
    supports_deterministic = True
    supports_decision = True

    def __init__(
        self,
        agents: Mapping[str, Participant],
        config: FrameworkConfig,
        routing_mode: RoutingMode = "llm",
        *,
        tracer: Tracer | None = None,
    ) -> None:
        super().__init__(agents, config, routing_mode, tracer=tracer)
        self.root_id = next(iter(self.agents))
        self.children = self._build_children(list(self.agents))

    @abstractmethod
    def _build_children(self, agent_ids: list[str]) -> dict[str, list[str]]:
        """Map every agent id to its ordered child ids (``[]`` for leaves)."""

    def edges(self) -> list[tuple[str, str]]:
        return [(parent, child) for parent, kids in self.children.items() for child in kids]

    async def _execute(self, task: str, run: RunContext, max_rounds: int) -> tuple[str, bool]:
        return await self._solve(run, self.agents[self.root_id], task, None, USER), True

    async def _solve(
        self, run: RunContext, node: Participant, task: str, brief: str | None, upstream: str
    ) -> str:
        context = f"Task: {task}"
        if brief is not None:
            context += f"\n\nInstructions from {upstream}:\n{brief}"
        child_ids = self.children[node.agent_id]

        if not child_ids:
            reply = await run.act(node, context, sender_id=upstream, receiver_id=upstream)
            return reply.content

        if self.routing_mode == "deterministic":
            reports = await run.gather(
                *(self._solve(run, self.agents[c], task, None, node.agent_id) for c in child_ids)
            )
            return format_reports(zip(child_ids, reports, strict=True))

        if self.routing_mode == "decision":
            choice = await self.decision_router().select_routes(
                run,
                actor_id=node.agent_id,
                candidates={cid: self.agents[cid] for cid in child_ids},
                task=context,
                sender_id=upstream,
            )
            picked = choice.selected or list(child_ids)
            reports = await run.gather(
                *(self._solve(run, self.agents[c], task, None, node.agent_id) for c in picked)
            )
            team_reports = format_reports(zip(picked, reports, strict=True))
            prompt = (
                f"{context}\n\nReports from your team:\n\n{team_reports}"
                "\n\nCombine these reports into one answer."
            )
            reply = await run.act(node, prompt, sender_id=",".join(picked), receiver_id=upstream)
            return reply.content

        async def delegate(child_id: str) -> str:
            child = self.agents[child_id]
            prompt = (
                f"{context}\n\nDelegate part of this work to {child_id}, whose role is: "
                f"{child.role_description or child_id}\n"
                f"Write the instructions {child_id} should follow."
            )
            instructions = await run.act(node, prompt, sender_id=upstream, receiver_id=child_id)
            return await self._solve(run, child, task, instructions.content, node.agent_id)

        reports = await run.gather(*(delegate(c) for c in child_ids))
        team_reports = format_reports(zip(child_ids, reports, strict=True))
        prompt = (
            f"{context}\n\nReports from your team:\n\n{team_reports}"
            "\n\nCombine these reports into one answer."
        )
        reply = await run.act(node, prompt, sender_id=",".join(child_ids), receiver_id=upstream)
        return reply.content


class TreeTopology(HierarchicalTopology):
    """Agents fill a complete k-ary tree in breadth-first (dict) order, unless
    ``children`` gives the hierarchy explicitly (a team's reporting lines).

    With ``branching_factor=2`` and seven agents: 1 director -> 2 leads -> 4 workers.
    An explicit ``children`` map must form one tree rooted at the first agent
    that reaches every agent; agents it does not list as parents are leaves.
    """

    name = "tree"

    def __init__(
        self,
        agents: Mapping[str, Participant],
        config: FrameworkConfig,
        routing_mode: RoutingMode = "llm",
        *,
        branching_factor: int = 2,
        children: Mapping[str, Sequence[str]] | None = None,
        tracer: Tracer | None = None,
    ) -> None:
        if branching_factor < 1:
            raise ValueError("branching_factor must be >= 1")
        self.branching_factor = branching_factor
        self._explicit = {p: list(c) for p, c in children.items()} if children else None
        super().__init__(agents, config, routing_mode, tracer=tracer)

    def _build_children(self, agent_ids: list[str]) -> dict[str, list[str]]:
        if self._explicit is not None:
            return validated_tree(agent_ids, self._explicit)
        k = self.branching_factor
        return {aid: agent_ids[k * i + 1 : k * i + k + 1] for i, aid in enumerate(agent_ids)}


def validated_tree(agent_ids: list[str], children: Mapping[str, list[str]]) -> dict[str, list[str]]:
    """``children`` completed with leaves, after checking it is one tree rooted at agent 0."""
    known = set(agent_ids)
    unknown = sorted(({*children} | {c for kids in children.values() for c in kids}) - known)
    if unknown:
        raise ValueError(f"tree children name unknown agents: {unknown}")
    root = agent_ids[0]
    parents: dict[str, str] = {}
    for parent, kids in children.items():
        for child in kids:
            if child == root or child in parents:
                raise ValueError(f"tree agent '{child}' has more than one parent or is the root")
            parents[child] = parent
    tree = {aid: list(children.get(aid, [])) for aid in agent_ids}
    reached, frontier = {root}, [root]
    while frontier:
        nxt = [c for node in frontier for c in tree[node] if c not in reached]
        reached.update(nxt)
        frontier = nxt
    if reached != known:
        raise ValueError(f"tree does not reach agents {sorted(known - reached)} from '{root}'")
    return tree
