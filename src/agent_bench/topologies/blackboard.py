"""Shared memory pool: agents read and append to a common board, never to each other."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict

from agent_bench.agent import Participant
from agent_bench.topologies.base import (
    CONSENSUS_MARKER,
    BaseTopology,
    RunContext,
    signals_consensus,
)

BLACKBOARD = "blackboard"


class BoardEntry(BaseModel):
    model_config = ConfigDict(frozen=True)

    round: int
    agent_id: str
    content: str


class BlackboardState:
    """Append-only workspace shared by concurrent agents."""

    def __init__(self) -> None:
        self._entries: list[BoardEntry] = []
        self._lock = asyncio.Lock()

    async def append(self, round_no: int, agent_id: str, content: str) -> BoardEntry:
        entry = BoardEntry(round=round_no, agent_id=agent_id, content=content)
        async with self._lock:
            self._entries.append(entry)
        return entry

    async def snapshot(self) -> tuple[BoardEntry, ...]:
        async with self._lock:
            return tuple(self._entries)

    @staticmethod
    def render(entries: Iterable[BoardEntry]) -> str:
        return "\n\n".join(f"[round {e.round}] {e.agent_id}:\n{e.content}" for e in entries)


class BlackboardTopology(BaseTopology):
    """Each round, all agents concurrently read a board snapshot and append one
    contribution. Stops after ``max_rounds`` or when every agent signals
    consensus in the same round (round 2 at the earliest). The final output is
    the rendered board."""

    name = "blackboard"

    def edges(self) -> list[tuple[str, str]]:
        return [(aid, BLACKBOARD) for aid in self.agents]

    async def _execute(self, task: str, run: RunContext, max_rounds: int) -> tuple[str, bool]:
        board = BlackboardState()

        async def contribute(agent: Participant, round_no: int) -> str:
            snapshot = BlackboardState.render(await board.snapshot()) or "(empty)"
            prompt = (
                f"Task: {task}\n\nShared blackboard:\n{snapshot}\n\n"
                "Add one new insight that moves the task forward. If the board already "
                f"holds a complete answer, reply with {CONSENSUS_MARKER} followed by that answer."
            )
            reply = await run.act(
                agent, prompt, sender_id=BLACKBOARD, receiver_id=BLACKBOARD, round_no=round_no
            )
            await board.append(round_no, agent.agent_id, reply.content)
            return reply.content

        converged = False
        for round_no in range(1, max_rounds + 1):
            outputs = await run.gather(*(contribute(a, round_no) for a in self.agents.values()))
            if round_no > 1 and all(signals_consensus(o) for o in outputs):
                converged = True
                break
        return BlackboardState.render(await board.snapshot()), converged
