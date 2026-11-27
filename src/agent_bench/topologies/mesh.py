"""Decentralized peer-to-peer: every agent broadcasts to every peer each round."""

from __future__ import annotations

import asyncio
from typing import NamedTuple

from agent_bench.agent import Participant
from agent_bench.topologies.base import (
    BROADCAST,
    CONSENSUS_INSTRUCTION,
    USER,
    BaseTopology,
    RunContext,
    format_reports,
    signals_consensus,
)


class BusMessage(NamedTuple):
    round_no: int
    sender_id: str
    content: str


class MessageBus:
    """In-memory pub/sub with one inbox queue per agent."""

    def __init__(self, agent_ids: list[str]) -> None:
        self._order = {aid: i for i, aid in enumerate(agent_ids)}
        self._inboxes: dict[str, asyncio.Queue[BusMessage]] = {
            aid: asyncio.Queue() for aid in agent_ids
        }

    async def broadcast(self, message: BusMessage) -> None:
        for agent_id, inbox in self._inboxes.items():
            if agent_id != message.sender_id:
                await inbox.put(message)

    def drain(self, agent_id: str) -> list[BusMessage]:
        inbox = self._inboxes[agent_id]
        messages = [inbox.get_nowait() for _ in range(inbox.qsize())]
        # Arrival order depends on LLM latency; sort so prompts are reproducible.
        return sorted(messages, key=lambda m: (m.round_no, self._order[m.sender_id]))


class MeshTopology(BaseTopology):
    """Round 1: every agent answers the task independently. Later rounds: each
    agent revises its answer given the peers' messages from the previous
    round. Stops after ``max_rounds`` or when every agent signals consensus
    in the same round (round 2 at the earliest)."""

    name = "mesh"
    min_agents = 2

    def edges(self) -> list[tuple[str, str]]:
        ids = list(self.agents)
        return [(a, b) for i, a in enumerate(ids) for b in ids[i + 1 :]]

    async def _execute(self, task: str, run: RunContext, max_rounds: int) -> tuple[str, bool]:
        agents = list(self.agents.values())
        bus = MessageBus(list(self.agents))
        latest: dict[str, str] = {}

        async def turn(agent: Participant, inbox: list[BusMessage], round_no: int) -> str:
            if round_no == 1:
                prompt, source = task, USER
            else:
                peers = format_reports((m.sender_id, m.content) for m in inbox)
                prompt = (
                    f"Task: {task}\n\nYour previous answer:\n{latest[agent.agent_id]}"
                    f"\n\nMessages from peers:\n\n{peers}\n\n{CONSENSUS_INSTRUCTION}"
                )
                source = ",".join(m.sender_id for m in inbox)
            reply = await run.act(
                agent, prompt, sender_id=source, receiver_id=BROADCAST, round_no=round_no
            )
            await bus.broadcast(BusMessage(round_no, agent.agent_id, reply.content))
            return reply.content

        converged = False
        for round_no in range(1, max_rounds + 1):
            # Drain every inbox before anyone speaks: a round sees only the previous round.
            inboxes = {aid: bus.drain(aid) for aid in self.agents}
            outputs = await run.gather(*(turn(a, inboxes[a.agent_id], round_no) for a in agents))
            latest = dict(zip(self.agents, outputs, strict=True))
            if round_no > 1 and all(signals_consensus(o) for o in outputs):
                converged = True
                break
        return format_reports(latest.items()), converged
