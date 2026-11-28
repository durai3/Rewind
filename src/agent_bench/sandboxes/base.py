"""Shared sandbox contract: every enterprise domain scores runs the same way."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from agent_bench.agent import Tool
from agent_bench.policy import RuleFn
from agent_bench.topologies import RunResult


class SandboxEvaluation(BaseModel):
    domain: str
    run_id: str
    topology: str
    accuracy_score: float = Field(ge=0.0, le=1.0)
    goal_achieved: bool
    domain_metrics: dict[str, Any] = Field(default_factory=dict)
    artifacts: dict[str, Any] = Field(default_factory=dict)


class BaseSandbox(ABC):
    """A self-contained domain environment the swarm acts on through tools.

    Typical benchmark loop: ``reset()``, build agents with ``get_tools()``,
    run a topology, then ``await evaluate(result)``.
    """

    domain: ClassVar[str]

    @abstractmethod
    def get_tools(self) -> dict[str, Tool]:
        """Tools to pass to AgentFactory as its ``tool_registry``."""

    @abstractmethod
    def reset(self) -> None:
        """Restore the pristine environment so runs cannot leak state."""

    @abstractmethod
    async def evaluate(self, run_result: RunResult) -> SandboxEvaluation:
        """Score the run against the sandbox's ground truth."""

    def policy_rules(self) -> dict[str, RuleFn]:
        """Domain policy rules that hard principles can name, bound to live sandbox state.

        The mission runner hands them to ``AgentFactory(policy_rules=...)``, so a
        rule such as a position limit can read the sandbox's current portfolio.
        """
        return {}

    def close(self) -> None:
        """Release held resources (temp dirs, DB connections). Optional."""
