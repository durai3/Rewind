"""Sequential assembly line: Agent[0] -> Agent[1] -> ... -> Agent[N-1]."""

from __future__ import annotations

from agent_bench.topologies.base import USER, BaseTopology, RunContext


class ChainTopology(BaseTopology):
    """Each agent gets the task plus the previous agent's output; the last
    agent's output is the answer. Single pass, so ``max_rounds`` is unused."""

    name = "chain"

    def edges(self) -> list[tuple[str, str]]:
        ids = list(self.agents)
        return list(zip(ids, ids[1:], strict=False))

    async def _execute(self, task: str, run: RunContext, max_rounds: int) -> tuple[str, bool]:
        agents = list(self.agents.values())
        output, upstream = "", USER
        for i, agent in enumerate(agents):
            downstream = agents[i + 1].agent_id if i + 1 < len(agents) else USER
            prompt = task if i == 0 else f"Task: {task}\n\nInput from {upstream}:\n{output}"
            reply = await run.act(agent, prompt, sender_id=upstream, receiver_id=downstream)
            output, upstream = reply.content, agent.agent_id
        return output, True
