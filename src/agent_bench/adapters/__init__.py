"""Framework adapters: run external agents inside agent_bench topologies."""

from agent_bench.adapters.adk_adapter import FakeADKRunner, GoogleADKAdapter
from agent_bench.adapters.base import BaseAgentAdapter, estimate_tokens
from agent_bench.adapters.crewai_adapter import CrewAIAdapter, FakeCrew
from agent_bench.adapters.langgraph_adapter import (
    FakeCompiledGraph,
    LangGraphAdapter,
    message_text,
    message_usage,
)
from agent_bench.adapters.native import NativeSwarmAdapter

__all__ = [
    "BaseAgentAdapter",
    "CrewAIAdapter",
    "FakeADKRunner",
    "FakeCompiledGraph",
    "FakeCrew",
    "GoogleADKAdapter",
    "LangGraphAdapter",
    "NativeSwarmAdapter",
    "estimate_tokens",
    "message_text",
    "message_usage",
]
