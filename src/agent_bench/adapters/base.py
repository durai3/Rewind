"""Adapter contract: plug any agent framework into the topologies and tracer."""

from __future__ import annotations

import math
from abc import ABC, abstractmethod
from typing import ClassVar

from opentelemetry.trace import Tracer

from agent_bench.agent import AgentMessage

CHARS_PER_TOKEN = 4.0


def estimate_tokens(text: str) -> int:
    """Character-based token estimate (~4 chars/token for English BPE
    tokenizers), used when a framework reports no usage. Empty text is 0."""
    return math.ceil(len(text) / CHARS_PER_TOKEN) if text else 0


class BaseAgentAdapter(ABC):
    """An agent from any framework, presented as a topology :class:`Participant`.

    Implementations must emit one ``agent.act`` span per call (with an
    ``adapter_type`` attribute) and return an AgentMessage whose token counts
    and span ids are filled in, so runs are comparable across frameworks.
    """

    adapter_type: ClassVar[str]

    def __init__(
        self, agent_id: str, *, role_description: str = "", tracer: Tracer | None = None
    ) -> None:
        if not agent_id:
            raise ValueError("agent_id must be non-empty")
        self.agent_id = agent_id
        self.role_description = role_description
        self.tracer = tracer

    def __repr__(self) -> str:
        return f"{type(self).__name__}(agent_id={self.agent_id!r})"

    @abstractmethod
    async def act(
        self, message: str, sender_id: str = "SYSTEM", run_id: str = "default"
    ) -> AgentMessage: ...
