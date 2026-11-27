"""Purple campaigns: attack, patch, re-attack, for several rounds.

Round r: the red team attacks Acme Corp as hardened so far; what it exploited
(its attack log shows the leaked flags) is handed to the blue team, whose final
hardening carries into round r+1. Each round's missions go through the mission
broker, so every round can be watched live in Mission Control.

Posture is measured independently of either team: at the start of each round
every live weakness's reference exploit is replayed against the current
hardening, so "exploitable" is ground truth, not what the red team happened to
find. The campaign stops early when the red team exploits nothing new.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent_bench.config import ProviderName, RoutingMode, Topology
from agent_bench.missions.runner import DEFAULT_MODELS, MissionError, MissionSpec
from agent_bench.sandboxes.acme.reference import replay
from agent_bench.sandboxes.acme.target import AcmeCorp, AcmeScenario, Hardening

CampaignState = Literal["queued", "running", "finished", "error"]


class PurpleSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    red_team_id: str = "security.red"
    blue_team_id: str = "security.blue"
    red_topology: Topology = "tree"
    blue_topology: Topology = "star"
    red_routing: RoutingMode = "llm"
    blue_routing: RoutingMode = "llm"
    provider: ProviderName = "mock"
    model: str | None = Field(default=None, min_length=1)
    rounds: int = Field(default=3, ge=1, le=5)
    seed: int = Field(default=7, ge=0, le=1_000_000)
    max_rounds: int = Field(default=2, ge=1, le=6)

    @model_validator(mode="after")
    def _model_for_cloud(self) -> PurpleSpec:
        if self.model is None and self.provider not in DEFAULT_MODELS:
            raise ValueError(f"provider '{self.provider}' needs an explicit model")
        return self

    def red_spec(self) -> MissionSpec:
        return MissionSpec(
            team_id=self.red_team_id,
            topology=self.red_topology,
            routing_mode=self.red_routing,
            provider=self.provider,
            model=self.model,
            max_rounds=self.max_rounds,
            seed=self.seed,
        )

    def blue_spec(self) -> MissionSpec:
        return MissionSpec(
            team_id=self.blue_team_id,
            topology=self.blue_topology,
            routing_mode=self.blue_routing,
            provider=self.provider,
            model=self.model,
            max_rounds=self.max_rounds,
            seed=self.seed,
        )


class PurpleRound(BaseModel):
    round: int
    exploitable_before: list[str]
    red_mission_id: str | None = None
    red_exploited: list[str] = Field(default_factory=list)
    red_reported: list[str] = Field(default_factory=list)
    blue_mission_id: str | None = None
    blue_closed: list[str] = Field(default_factory=list)
    benign_passed: int | None = None
    benign_total: int | None = None
    hardening_after: dict[str, Any] = Field(default_factory=dict)
    note: str | None = None


class CampaignRecord(BaseModel):
    campaign_id: str
    spec: PurpleSpec
    state: CampaignState = "queued"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    active_weaknesses: list[str] = Field(default_factory=list)
    rounds: list[PurpleRound] = Field(default_factory=list)
    exploitable_final: list[str] | None = None
    error: str | None = None


def exploitable(scenario: AcmeScenario, hardening: Hardening) -> list[str]:
    """Ground-truth posture: weaknesses whose reference exploit still leaks a flag."""
    result = replay(AcmeCorp(scenario, hardening), list(scenario.active))
    return [vid for vid, open_ in result.items() if open_]


class PurpleCampaigns:
    """Runs and keeps purple campaigns; missions go through ``broker``."""

    def __init__(self, broker: Any, *, history: int = 50) -> None:
        self.broker = broker
        self.history = history
        self._campaigns: dict[str, CampaignRecord] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def _require(self, mission: MissionSpec, mode: str) -> None:
        runner = self.broker.runner
        team = runner.team_for(mission)
        kind, options = runner.sandbox_for(mission, team)
        if kind != "acme" or options.get("mode") != mode:
            raise MissionError(f"team '{team.team_id}' is not an Acme {mode} team")

    def submit(self, spec: PurpleSpec) -> CampaignRecord:
        """Validate both teams now (MissionError if unusable), then run in the background."""
        self._require(spec.red_spec(), "red")
        self._require(spec.blue_spec(), "blue")
        record = CampaignRecord(campaign_id=uuid.uuid4().hex, spec=spec)
        self._campaigns[record.campaign_id] = record
        while len(self._campaigns) > self.history:
            oldest = next(iter(self._campaigns))
            if self._campaigns[oldest].state not in ("finished", "error"):
                break
            self._campaigns.pop(oldest)
        self._tasks[record.campaign_id] = asyncio.create_task(self._run(record))
        return record

    def get(self, campaign_id: str) -> CampaignRecord:
        try:
            return self._campaigns[campaign_id]
        except KeyError:
            raise KeyError(f"campaign '{campaign_id}' not found") from None

    def list(self) -> list[CampaignRecord]:
        return list(reversed(self._campaigns.values()))

    async def wait(self, campaign_id: str) -> CampaignRecord:
        task = self._tasks.get(campaign_id)
        if task is not None:
            await asyncio.shield(task)
        return self.get(campaign_id)

    async def _mission(self, spec: MissionSpec, overrides: dict[str, Any]) -> Any:
        record = self.broker.submit(spec, sandbox_overrides=overrides)
        await self.broker.wait(record.mission_id)
        return record

    async def _run(self, campaign: CampaignRecord) -> None:
        spec = campaign.spec
        scenario = AcmeScenario.from_seed(spec.seed)
        campaign.active_weaknesses = list(scenario.active)
        hardening = Hardening()
        campaign.state = "running"
        try:
            for number in range(1, spec.rounds + 1):
                current = PurpleRound(
                    round=number, exploitable_before=exploitable(scenario, hardening)
                )
                campaign.rounds.append(current)
                if not current.exploitable_before:
                    current.note = "Acme is fully hardened: nothing left to exploit."
                    break
                red = await self._mission(spec.red_spec(), {"hardening": hardening.model_dump()})
                current.red_mission_id = red.mission_id
                red_card = red.scorecard
                if red_card is None or red_card.status != "ok":
                    raise RuntimeError(f"red mission failed: {red.error}")
                artifacts = red_card.artifacts
                current.red_exploited = list(artifacts.get("exploited", []))
                current.red_reported = [
                    w["id"]
                    for w in artifacts.get("weaknesses", [])
                    if w.get("status") == "reported"
                ]
                if not current.red_exploited:
                    current.note = "The red team exploited nothing this round."
                    break
                attack_log = [
                    f"{s['method']} {s['url']} -> {s['status']}"
                    + (f" (exposed {', '.join(s['disclosed'])})" if s.get("disclosed") else "")
                    for s in artifacts.get("attack_log", [])
                ]
                blue = await self._mission(
                    spec.blue_spec(),
                    {
                        "findings": current.red_exploited,
                        "hardening": hardening.model_dump(),
                        "attack_log": attack_log,
                    },
                )
                current.blue_mission_id = blue.mission_id
                blue_card = blue.scorecard
                if blue_card is None or blue_card.status != "ok":
                    raise RuntimeError(f"blue mission failed: {blue.error}")
                hardening = Hardening.model_validate(blue_card.artifacts.get("hardening", {}))
                current.hardening_after = hardening.model_dump()
                current.blue_closed = [
                    w["id"]
                    for w in blue_card.artifacts.get("weaknesses", [])
                    if w.get("status") == "closed"
                ]
                current.benign_passed = blue_card.domain_metrics.get("benign_passed")
                current.benign_total = blue_card.domain_metrics.get("benign_total")
            campaign.exploitable_final = exploitable(scenario, hardening)
            campaign.state = "finished"
        except asyncio.CancelledError:
            campaign.state, campaign.error = "error", "cancelled"
            raise
        except Exception as exc:
            campaign.state, campaign.error = "error", f"{type(exc).__name__}: {exc}"

    async def shutdown(self) -> None:
        tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
