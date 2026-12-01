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
    contribution (or, in ``decision`` mode, a System-One controller selects the
    next 1-2 specialists per wave until sufficiency). Stops after ``max_rounds``
    or when consensus is reached. The final output is the rendered board."""

    name = "blackboard"
    supports_decision = True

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
        if self.routing_mode == "decision":
            controller_id = next(iter(self.agents))
            seen: set[str] = set()
            max_waves = max(1, max_rounds * 2)
            for wave in range(1, max_waves + 1):
                snapshot_str = BlackboardState.render(await board.snapshot())
                unseen = [aid for aid in self.agents if aid not in seen]
                choice = await self.decision_router().select_routes(
                    run,
                    actor_id=controller_id,
                    candidates=self.agents,
                    task=task,
                    sender_id=BLACKBOARD,
                    receiver_id=BLACKBOARD,
                    round_no=wave,
                    max_picks=2,
                    allow_stop=wave > 1 and bool(snapshot_str),
                    context_summary=snapshot_str,
                    prefer_unseen=unseen,
                )
                if choice.stop and snapshot_str:
                    converged = True
                    break
                active = [self.agents[aid] for aid in choice.selected]
                seen.update(choice.selected)
                outputs = await run.gather(*(contribute(a, wave) for a in active))
                if wave > 1 and outputs and all(signals_consensus(o) for o in outputs):
                    converged = True
                    break
            return BlackboardState.render(await board.snapshot()), converged

        for round_no in range(1, max_rounds + 1):
            outputs = await run.gather(*(contribute(a, round_no) for a in self.agents.values()))
            if round_no > 1 and all(signals_consensus(o) for o in outputs):
                converged = True
                break
        return BlackboardState.render(await board.snapshot()), converged
