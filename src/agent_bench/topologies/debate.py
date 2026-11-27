"""Competitive debate: debaters cross-examine each other, a judge checks for consensus."""

from __future__ import annotations

from agent_bench.agent import Participant
from agent_bench.topologies.base import (
    BROADCAST,
    CONSENSUS_MARKER,
    USER,
    BaseTopology,
    RunContext,
    format_reports,
    signals_consensus,
)


class DebateTopology(BaseTopology):
    """The first agent judges; the rest debate.

    Round 1: debaters state positions independently. Later rounds: each
    debater critiques the opposing positions and the judge's feedback from the
    previous round, then defends or revises its own. After every round the
    judge either declares consensus (``converged=True``, stop) or names the
    strongest answer so far. The judge's last verdict is the final output.
    """

    name = "debate"
    min_agents = 3

    def edges(self) -> list[tuple[str, str]]:
        judge, *debaters = self.agents
        return [(judge, d) for d in debaters] + [
            (a, b) for i, a in enumerate(debaters) for b in debaters[i + 1 :]
        ]

    async def _execute(self, task: str, run: RunContext, max_rounds: int) -> tuple[str, bool]:
        judge, *debaters = self.agents.values()
        positions: dict[str, str] = {}
        verdict = ""

        async def argue(debater: Participant, round_no: int) -> str:
            if round_no == 1:
                prompt, source = f"Task: {task}\n\nState your answer and your reasoning.", USER
            else:
                others = [d.agent_id for d in debaters if d is not debater]
                opposing = format_reports((oid, positions[oid]) for oid in others)
                prompt = (
                    f"Task: {task}\n\nYour previous position:\n{positions[debater.agent_id]}"
                    f"\n\nOpposing positions:\n\n{opposing}\n\nJudge's feedback:\n{verdict}"
                    "\n\nCross-examine the opposing positions, then defend or revise your answer."
                )
                source = ",".join([*others, judge.agent_id])
            reply = await run.act(
                debater, prompt, sender_id=source, receiver_id=BROADCAST, round_no=round_no
            )
            return reply.content

        for round_no in range(1, max_rounds + 1):
            outputs = await run.gather(*(argue(d, round_no) for d in debaters))
            positions = {d.agent_id: out for d, out in zip(debaters, outputs, strict=True)}
            closing = (
                "This is the final round: declare the winning answer and why."
                if round_no == max_rounds
                else "Otherwise, name the strongest answer so far and the open disagreement."
            )
            prompt = (
                f"Task: {task}\n\nRound {round_no} positions:\n\n"
                f"{format_reports(positions.items())}\n\nIf the debaters agree, begin your reply "
                f"with {CONSENSUS_MARKER} followed by the agreed answer. {closing}"
            )
            reply = await run.act(
                judge,
                prompt,
                sender_id=",".join(positions),
                receiver_id=BROADCAST,
                round_no=round_no,
            )
            verdict = reply.content
            if signals_consensus(verdict):
                return verdict, True
        return verdict, False
