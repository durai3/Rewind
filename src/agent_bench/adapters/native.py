"""Adapter for agent_bench's own SwarmAgent."""

from __future__ import annotations

from agent_bench.adapters.base import BaseAgentAdapter
from agent_bench.agent import AgentMessage, SwarmAgent


class NativeSwarmAdapter(BaseAgentAdapter):
    """Presents a SwarmAgent through the adapter interface.

    SwarmAgent already emits ``agent.act`` spans tagged ``adapter_type="native"``,
    so this adapter only delegates; it exists so mixed-framework swarms can be
    handled uniformly as BaseAgentAdapters.
    """

    adapter_type = "native"

    def __init__(self, agent: SwarmAgent) -> None:
        super().__init__(
            agent.agent_id, role_description=agent.role_description, tracer=agent.tracer
        )
        self.agent = agent

    async def act(
        self, message: str, sender_id: str = "SYSTEM", run_id: str = "default"
    ) -> AgentMessage:
        return await self.agent.act(message, sender_id=sender_id, run_id=run_id)
