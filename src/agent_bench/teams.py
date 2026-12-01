"""Teams: a domain's persona cards, and where each card sits in every topology.

A team file (``teams/<domain>/<team>.yaml``) is the product-facing form of a
swarm. Each agent is an *Agent Card*: what the Team Room shows (codename,
title, icon, summary) plus everything the factory needs (persona, tools,
skills, principles, principal, optional seat model). The same six cards are
used under every topology, which is what keeps a topology comparison fair:
only the wiring changes.

Seats map a card onto each topology:

- **star, mesh, blackboard**: the lead first, then the cards in file order.
- **tree**: ``seats.tree_parent`` gives the reporting lines (a tree rooted at
  the lead). Without any, the k-ary breadth-first default applies.
- **chain**: ``seats.chain_position`` (1..n, all or none) gives the pipeline
  order. Without it, file order with the lead last, so the lead synthesises.
- **debate**: the lead judges; ``seats.debate_camp`` gives each debater a side
  whose instruction comes from the team's ``debate_camps``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from agent_bench.config import (
    AgentExecutionParams,
    AgentProfile,
    ComputeConfig,
    FrameworkConfig,
    PrincipalConfig,
    PromptMode,
    RoutingMode,
    SeatCompute,
    SkillMode,
    TelemetryConfig,
    Topology,
)
from agent_bench.topologies import TopologyFactory
from agent_bench.topologies.tree import validated_tree

DEFAULT_TEAMS_DIR = "teams"
TeamStatus = Literal["ready", "preview"]


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TopologySeats(_Model):
    tree_parent: str | None = None
    chain_position: int | None = Field(default=None, ge=1)
    debate_camp: str | None = None


class AgentCard(_Model):
    agent_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_.-]+$")
    codename: str = Field(min_length=1)
    title: str = Field(min_length=1)
    icon: str = "●"
    summary: str = Field(min_length=1, max_length=240)
    persona: str = Field(min_length=1)
    execution: AgentExecutionParams = Field(default_factory=AgentExecutionParams)
    tools: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    principles: list[str] = Field(default_factory=list)
    principal: PrincipalConfig = Field(default_factory=PrincipalConfig)
    compute: SeatCompute | None = None
    seats: TopologySeats = Field(default_factory=TopologySeats)

    def to_profile(self) -> AgentProfile:
        return AgentProfile(
            agent_id=self.agent_id,
            role_persona=self.persona,
            execution_parameters=self.execution,
            assigned_tools=self.tools,
            assigned_skills=self.skills,
            principles=self.principles,
            principal=self.principal,
            compute=self.compute,
        )


class Arrangement(_Model):
    """Agent order and constructor options for one topology."""

    order: list[str]
    options: dict[str, Any] = Field(default_factory=dict)


class Team(_Model):
    team_id: str = Field(pattern=r"^[a-z0-9]+(?:[.-][a-z0-9]+)*$")
    domain: str = Field(min_length=1)
    name: str = Field(min_length=1)
    tagline: str = Field(min_length=1)
    description: str = Field(min_length=1)
    status: TeamStatus = "ready"
    status_note: str | None = None
    lead: str
    default_task: str = Field(min_length=1)
    principles: list[str] = Field(default_factory=list)
    skill_mode: SkillMode = "eager"
    prompt_mode: PromptMode = "isolated_scoped"
    # Sandbox kind (agent_bench.missions.domains.SANDBOXES); None means the domain's own.
    sandbox: str | None = None
    sandbox_options: dict[str, Any] = Field(default_factory=dict)
    debate_camps: dict[str, str] = Field(default_factory=dict)
    agents: list[AgentCard] = Field(min_length=2)

    @model_validator(mode="after")
    def _check_roster(self) -> Team:
        ids = [card.agent_id for card in self.agents]
        if len(set(ids)) != len(ids):
            raise ValueError(f"team '{self.team_id}' has duplicate agent ids")
        if self.lead not in ids:
            raise ValueError(f"team '{self.team_id}': lead '{self.lead}' is not one of its agents")
        lead = self.card(self.lead)
        if lead.seats.tree_parent or lead.seats.debate_camp:
            raise ValueError(f"team '{self.team_id}': the lead has no tree parent or debate camp")

        parents = {c.agent_id: c.seats.tree_parent for c in self.agents if c.seats.tree_parent}
        if parents:
            validated_tree(self._tree_order(), self._tree_children())

        positions = [c.seats.chain_position for c in self.agents]
        given = [p for p in positions if p is not None]
        if given and sorted(given) != list(range(1, len(ids) + 1)):
            raise ValueError(
                f"team '{self.team_id}': chain positions must be 1..{len(ids)}, each once"
            )

        camps = {c.seats.debate_camp for c in self.agents if c.seats.debate_camp}
        undefined = sorted(camps - set(self.debate_camps))
        if undefined:
            raise ValueError(f"team '{self.team_id}': undefined debate camps {undefined}")
        return self

    def card(self, agent_id: str) -> AgentCard:
        for card in self.agents:
            if card.agent_id == agent_id:
                return card
        raise KeyError(f"team '{self.team_id}' has no agent '{agent_id}'")

    @property
    def ready(self) -> bool:
        return self.status == "ready"

    def _tree_children(self) -> dict[str, list[str]]:
        children: dict[str, list[str]] = {}
        for card in self.agents:
            if card.seats.tree_parent:
                children.setdefault(card.seats.tree_parent, []).append(card.agent_id)
        return children

    def _tree_order(self) -> list[str]:
        """Breadth-first from the lead along tree_parent links; unreached cards go last
        so validated_tree can name them."""
        children = self._tree_children()
        order, frontier = [self.lead], [self.lead]
        while frontier:
            frontier = [c for node in frontier for c in children.get(node, []) if c not in order]
            order += frontier
        return order + [c.agent_id for c in self.agents if c.agent_id not in order]

    def _lead_first(self) -> list[str]:
        return [self.lead] + [c.agent_id for c in self.agents if c.agent_id != self.lead]

    def arrange(self, topology: Topology) -> Arrangement:
        if topology == "tree" and any(c.seats.tree_parent for c in self.agents):
            children = self._tree_children()
            return Arrangement(order=self._tree_order(), options={"children": children})
        if topology == "chain":
            if all(c.seats.chain_position for c in self.agents):
                ranked = sorted(self.agents, key=lambda c: c.seats.chain_position or 0)
                return Arrangement(order=[c.agent_id for c in ranked])
            return Arrangement(order=self._lead_first()[1:] + [self.lead])
        if topology == "debate" and self.debate_camps:
            stances = {
                c.agent_id: f"{c.seats.debate_camp}: {self.debate_camps[c.seats.debate_camp]}"
                for c in self.agents
                if c.seats.debate_camp
            }
            return Arrangement(order=self._lead_first(), options={"stances": stances})
        return Arrangement(order=self._lead_first())

    def to_config(
        self,
        topology: Topology,
        compute: ComputeConfig,
        *,
        routing_mode: RoutingMode = "llm",
        skill_mode: SkillMode | None = None,
        prompt_mode: PromptMode | None = None,
        telemetry: TelemetryConfig | None = None,
    ) -> FrameworkConfig:
        """A run profile with the cards in ``topology``'s seat order."""
        order = self.arrange(topology).order
        return FrameworkConfig(
            project_id=f"rewind-{self.team_id}",
            active_domain_poc=self.domain,
            selected_communication_topology=topology,
            routing_mode=routing_mode,
            skill_mode=skill_mode or self.skill_mode,
            prompt_mode=prompt_mode or self.prompt_mode,
            principles=self.principles,
            base_compute_layer=compute,
            agent_swarm_factory=[self.card(aid).to_profile() for aid in order],
            telemetry=telemetry or TelemetryConfig(enabled=False),
        )


class _Seat:
    """A participant that only occupies a seat, so a topology can report its graph."""

    def __init__(self, agent_id: str, role: str) -> None:
        self.agent_id = agent_id
        self._role = role

    @property
    def role_description(self) -> str:
        return self._role

    async def act(self, message: str, sender_id: str = "SYSTEM", run_id: str = "default"):
        raise RuntimeError("graph-only seat: it cannot act")


def team_graph(team: Team, topology: Topology) -> dict[str, Any]:
    """The communication graph ``topology`` gives ``team``, as the topology itself builds it.

    This is the same ``graph()`` a live run announces in ``RUN_STARTED``, so the
    setup preview can never drift from what will actually run.
    """
    arrangement = team.arrange(topology)
    config = team.to_config(topology, ComputeConfig(primary_model="mock"))
    seats = {aid: _Seat(aid, team.card(aid).title) for aid in arrangement.order}
    return TopologyFactory.create(topology, seats, config, **arrangement.options).graph()


class TeamLibrary:
    """Every team under ``teams/<domain>/*.yaml``, by ``team_id``."""

    def __init__(self, teams_dir: str | Path = DEFAULT_TEAMS_DIR) -> None:
        self.teams_dir = Path(teams_dir)
        self._teams: dict[str, Team] | None = None

    def _load(self) -> dict[str, Team]:
        if self._teams is not None:
            return self._teams
        teams: dict[str, Team] = {}
        for path in sorted(self.teams_dir.glob("*/*.yaml")):
            try:
                team = Team.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
            except (ValidationError, yaml.YAMLError) as exc:
                raise ValueError(f"{path}: invalid team: {exc}") from exc
            if team.domain != path.parent.name:
                raise ValueError(f"{path}: domain '{team.domain}' must match its folder")
            if team.team_id in teams:
                raise ValueError(f"{path}: duplicate team_id '{team.team_id}'")
            teams[team.team_id] = team
        self._teams = teams
        return teams

    def __iter__(self) -> Iterator[Team]:
        return iter(self._load().values())

    def get(self, team_id: str) -> Team:
        try:
            return self._load()[team_id]
        except KeyError:
            raise KeyError(
                f"Unknown team '{team_id}'; available: {sorted(self._load()) or 'none'}"
            ) from None

    def for_domain(self, domain: str) -> list[Team]:
        return [team for team in self if team.domain == domain]
