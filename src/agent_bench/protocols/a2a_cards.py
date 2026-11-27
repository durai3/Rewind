"""Export swarm agent profiles as Agent2Agent (A2A) Agent Cards.

Each ``AgentProfile`` in a ``FrameworkConfig`` becomes one card in the
``/.well-known/agent.json`` shape: identity, endpoint URL, capabilities, its
skill packs as A2A skills, and its assigned tools. ``tools`` is an agent_bench
extension; A2A clients that only know the core schema ignore it.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from agent_bench import __version__
from agent_bench.agent import Tool
from agent_bench.config import AgentProfile, FrameworkConfig
from agent_bench.protocols.mcp_bridge import MCPToolBridge
from agent_bench.skills import SkillRegistry

A2A_PROTOCOL_VERSION = "0.3.0"


class _CardModel(BaseModel):
    # snake_case in Python, camelCase on the wire, as the A2A schema requires.
    model_config = ConfigDict(
        alias_generator=to_camel, populate_by_name=True, extra="forbid", frozen=True
    )


class AgentCapabilities(_CardModel):
    streaming: bool = False
    push_notifications: bool = False
    state_transition_history: bool = False


class AgentSkill(_CardModel):
    id: str = Field(min_length=1)
    name: str = Field(min_length=1)
    description: str
    tags: list[str] = Field(default_factory=list)


class AgentTool(_CardModel):
    name: str = Field(min_length=1)
    description: str = ""
    input_schema: dict[str, Any] | None = None


class AgentCard(_CardModel):
    protocol_version: str = A2A_PROTOCOL_VERSION
    name: str = Field(min_length=1)
    description: str
    url: str = Field(min_length=1)
    version: str = Field(min_length=1)
    preferred_transport: str = "JSONRPC"
    capabilities: AgentCapabilities = Field(default_factory=AgentCapabilities)
    default_input_modes: list[str] = Field(default_factory=lambda: ["text/plain"])
    default_output_modes: list[str] = Field(default_factory=lambda: ["text/plain"])
    skills: list[AgentSkill] = Field(default_factory=list)
    tools: list[AgentTool] = Field(default_factory=list)

    def to_json_dict(self) -> dict[str, Any]:
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


def _skill_summary(markdown: str) -> tuple[str | None, str | None]:
    """The pack's ``# Title`` and the first paragraph after it."""
    title = None
    paragraph: list[str] = []
    for line in markdown.splitlines():
        stripped = line.strip()
        if title is None:
            if stripped.startswith("# "):
                title = stripped[2:].strip()
            continue
        if not stripped:
            if paragraph:
                break
            continue
        if stripped.startswith("#"):
            break
        paragraph.append(stripped)
    return title, " ".join(paragraph) or None


class A2ACardExporter:
    """Builds A2A Agent Cards from a FrameworkConfig.

    Pass ``tool_registry`` (e.g. ``sandbox.get_tools()``) to give each card's
    tools a description and an MCP-style ``inputSchema``; without it, tools
    are listed by name only.
    """

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:8000",
        skills_dir: str | Path = "skills",
        tool_registry: Mapping[str, Tool] | None = None,
        version: str = __version__,
        streaming: bool = False,
        push_notifications: bool = False,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.skills = SkillRegistry(skills_dir)
        self.version = version
        self.capabilities = AgentCapabilities(
            streaming=streaming, push_notifications=push_notifications
        )
        self._tool_defs: dict[str, dict[str, Any]] = (
            {d["name"]: d for d in MCPToolBridge(tool_registry).list_tools()}
            if tool_registry
            else {}
        )

    def build_card(self, config: FrameworkConfig, profile: AgentProfile) -> AgentCard:
        return AgentCard(
            name=profile.agent_id,
            description=profile.role_persona,
            url=f"{self.base_url}/agents/{profile.agent_id}",
            version=self.version,
            capabilities=self.capabilities,
            skills=[self._skill(config, name) for name in dict.fromkeys(profile.assigned_skills)],
            tools=[self._tool(name) for name in dict.fromkeys(profile.assigned_tools)],
        )

    def build_cards(self, config: FrameworkConfig) -> list[AgentCard]:
        return [self.build_card(config, profile) for profile in config.agent_swarm_factory]

    def export_cards(self, config: FrameworkConfig, output_dir: str | Path) -> list[Path]:
        """Write one ``<agent_id>.json`` card per agent; return the paths in swarm order."""
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)
        paths = []
        for card in self.build_cards(config):
            path = output_dir / f"{card.name}.json"
            path.write_text(json.dumps(card.to_json_dict(), indent=2) + "\n", encoding="utf-8")
            paths.append(path)
        return paths

    def _skill(self, config: FrameworkConfig, skill_id: str) -> AgentSkill:
        title, summary = _skill_summary(self.skills.load(skill_id))
        return AgentSkill(
            id=skill_id,
            name=title or skill_id.replace("_", " "),
            description=summary or title or skill_id,
            tags=list(dict.fromkeys([config.active_domain_poc, *skill_id.split("_")])),
        )

    def _tool(self, name: str) -> AgentTool:
        definition = self._tool_defs.get(name)
        if definition is None:
            return AgentTool(name=name)
        return AgentTool(
            name=name,
            description=definition["description"],
            input_schema=definition["inputSchema"],
        )
