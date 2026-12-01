"""Competitive debate: debaters cross-examine each other, a judge checks for consensus."""

from __future__ import annotations

from collections.abc import Mapping

from opentelemetry.trace import Tracer

from agent_bench.agent import Participant
from agent_bench.config import FrameworkConfig, RoutingMode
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
    supports_decision = True

    def __init__(
        self,
        agents: Mapping[str, Participant],
        config: FrameworkConfig,
        routing_mode: RoutingMode = "llm",
        *,
        stances: Mapping[str, str] | None = None,
        tracer: Tracer | None = None,
    ) -> None:
        """``stances`` optionally gives debaters a side (e.g. propose vs challenge)."""
        super().__init__(agents, config, routing_mode, tracer=tracer)
        self.stances = dict(stances or {})
        judge = next(iter(self.agents))
        invalid = sorted(set(self.stances) - (set(self.agents) - {judge}))
        if invalid:
            raise ValueError(f"debate stances must name debaters, not {invalid}")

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
            stance = self.stances.get(debater.agent_id)
            side = f"\n\nYour side in this debate: {stance}" if stance else ""
            if round_no == 1:
                prompt = f"Task: {task}{side}\n\nState your answer and your reasoning."
                source = USER
            else:
                others = [d.agent_id for d in debaters if d is not debater]
                opposing = format_reports((oid, positions[oid]) for oid in others)
                prompt = (
                    f"Task: {task}{side}\n\nYour previous position:\n{positions[debater.agent_id]}"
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
            if self.routing_mode == "decision" and round_no < max_rounds:
                agreed, strongest = await self.decision_router().check_consensus(
                    run,
                    judge_id=judge.agent_id,
                    task=task,
                    positions=positions,
                    sender_id=",".join(positions),
                    receiver_id=BROADCAST,
                    round_no=round_no,
                )
                if not agreed:
                    verdict = (
                        f"Strongest position so far: {strongest}. "
                        "Address the remaining disagreements directly."
                    )
                    continue
                synth_prompt = (
                    f"Task: {task}\n\nRound {round_no} positions:\n\n"
                    f"{format_reports(positions.items())}\n\n"
                    f"Consensus reached. Begin your reply with {CONSENSUS_MARKER} followed by "
                    "the final synthesised verdict."
                )
                reply = await run.act(
                    judge,
                    synth_prompt,
                    sender_id=",".join(positions),
                    receiver_id=BROADCAST,
                    round_no=round_no,
                )
                verdict = reply.content
                return verdict, True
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
