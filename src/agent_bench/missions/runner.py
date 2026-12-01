"""Run one mission: a team, a topology, a task, graded by the domain's sandbox.

A mission is the product-level unit Mission Control shows. It wraps one
topology run with team setup, sandbox grading, per-seat cost, and live
events, and it records the run exactly like a benchmark run (a
``benchmark_runs`` row plus its spans), so it appears in the Flight Recorder
and in the statistics.
"""

from __future__ import annotations

import os
import uuid
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from opentelemetry.sdk.trace import TracerProvider
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent_bench.agent import TRACER_NAME, AgentFactory
from agent_bench.analytics.cost_model import UnknownModelError, resolve_pricing
from agent_bench.config import (
    DEFAULT_OLLAMA_URL,
    ComputeConfig,
    PromptMode,
    ProviderName,
    RoutingMode,
    SeatCompute,
    SkillMode,
    Topology,
)
from agent_bench.events import EventEmitter, clip, emit, emitting
from agent_bench.experiments.ablations import Enforcement, library_for
from agent_bench.experiments.contagion import ContagionSpec, choose_patient, infect, measure
from agent_bench.llm import BaseLLMProvider, MockLLMProvider
from agent_bench.missions.domains import (
    SCENARIO_OPTION,
    SEEDED_SANDBOXES,
    build_sandbox,
    check_scenario,
    default_task,
    mock_responses,
)
from agent_bench.principles import PrincipleLibrary
from agent_bench.prompts import measure_prompt_granularity
from agent_bench.runner.benchmark import BenchmarkRecord, ensure_schema, insert_record
from agent_bench.skills import SkillRegistry
from agent_bench.teams import Team, TeamLibrary
from agent_bench.telemetry import init_telemetry
from agent_bench.topologies import RunResult, TopologyFactory

DEFAULT_MODELS: dict[str, str] = {"mock": "mock", "ollama": "qwen3:8b"}
MissionStatus = Literal["ok", "error"]


class MissionError(ValueError):
    """A mission that cannot start (unknown team, preview team, bad combination)."""


class MissionSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    team_id: str = Field(min_length=1)
    topology: Topology
    routing_mode: RoutingMode = "llm"
    task: str | None = Field(default=None, min_length=1, max_length=4000)
    provider: ProviderName = "mock"
    model: str | None = Field(default=None, min_length=1)
    skill_mode: SkillMode | None = None
    prompt_mode: PromptMode | None = None
    max_rounds: int = Field(default=2, ge=1, le=6)
    token_budget: int = Field(default=500_000, gt=0, le=5_000_000)
    # Scenario seed for seeded sandboxes (Acme): which weaknesses are live, which flags.
    seed: int | None = Field(default=None, ge=0, le=1_000_000)
    # Named scenario for sandboxes that offer them (the AppBench app to build).
    scenario: str | None = Field(default=None, min_length=1, max_length=64)
    # Experiment conditions (Phase 7). Defaults leave the mission untouched.
    enforcement: Enforcement = "hard"
    drop_principles: list[str] = Field(default_factory=list, max_length=20)
    contagion: ContagionSpec | None = None
    seat_models: dict[str, SeatCompute] = Field(default_factory=dict)
    tags: dict[str, str] = Field(default_factory=dict, max_length=12)

    @model_validator(mode="after")
    def _model_for_cloud(self) -> MissionSpec:
        if self.model is None and self.provider not in DEFAULT_MODELS:
            raise ValueError(f"provider '{self.provider}' needs an explicit model")
        return self

    @property
    def resolved_model(self) -> str:
        return self.model or DEFAULT_MODELS[self.provider]


class SeatCost(BaseModel):
    agent_id: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    usd: float | None = None


class MissionScorecard(BaseModel):
    mission_id: str
    run_id: str
    status: MissionStatus
    error: str | None = None
    team_id: str
    domain: str
    topology: Topology
    routing_mode: RoutingMode
    skill_mode: SkillMode
    prompt_mode: PromptMode = "isolated_scoped"
    provider: ProviderName
    model: str
    task: str
    started_at: datetime
    duration_ms: float | None = None
    accuracy_score: float | None = None
    goal_achieved: bool | None = None
    converged: bool | None = None
    budget_exceeded: bool | None = None
    total_hops: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    tool_calls: int = 0
    policy_blocks: int = 0
    cost_usd: float | None = None
    unpriced_models: list[str] = Field(default_factory=list)
    seat_costs: list[SeatCost] = Field(default_factory=list)
    domain_metrics: dict[str, Any] = Field(default_factory=dict)
    # The sandbox's graded artifacts (e.g. claims vs proof, hardening, weaknesses).
    artifacts: dict[str, Any] = Field(default_factory=dict)
    # Experiment conditions and their measurements (enforcement, dropped principles,
    # contagion) plus free-form tags, recorded with the run for analysis.
    conditions: dict[str, Any] = Field(default_factory=dict)
    tags: dict[str, str] = Field(default_factory=dict)
    final_output: str = ""


def seat_costs(result: RunResult) -> tuple[list[SeatCost], float | None, list[str]]:
    """Cost per (agent, model) seat from the transcript, priced per the model that answered.

    The total is None when any model has no price, rather than a silent undercount.
    """
    usage: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    for hop in result.transcript:
        key = (hop["sender_id"], str(hop.get("model") or "unknown"))
        usage[key][0] += int(hop.get("prompt_tokens") or 0)
        usage[key][1] += int(hop.get("completion_tokens") or 0)
    seats, unpriced, total = [], set(), 0.0
    for (agent_id, model), (prompt, completion) in usage.items():
        try:
            _, (input_price, output_price), _ = resolve_pricing(model)
            usd: float | None = (prompt * input_price + completion * output_price) / 1_000_000
            total += usd or 0.0
        except UnknownModelError:
            usd = None
            unpriced.add(model)
        seats.append(
            SeatCost(
                agent_id=agent_id,
                model=model,
                prompt_tokens=prompt,
                completion_tokens=completion,
                usd=usd,
            )
        )
    return seats, (None if unpriced else round(total, 6)), sorted(unpriced)


class MissionRunner:
    """Builds a mission's team and sandbox, runs it, grades it, and records it.

    ``db_path`` (optional) receives the spans and a ``benchmark_runs`` row; the
    sweep id is ``mission-<mission_id>``. Without it, nothing is persisted.
    ``mock_latency_ms`` slows the mock provider so a mock mission is watchable.
    """

    def __init__(
        self,
        *,
        teams: TeamLibrary | None = None,
        skills_dir: str | Path = "skills",
        principles_dir: str | Path = "principles",
        db_path: str | Path | None = None,
        mock_latency_ms: float = 0.0,
        ollama_url: str | None = None,
    ) -> None:
        self.teams = teams or TeamLibrary()
        # $OLLAMA_BASE_URL (e.g. from .env) points missions at another Ollama host.
        self.ollama_url = ollama_url or os.environ.get("OLLAMA_BASE_URL") or DEFAULT_OLLAMA_URL
        self.skills = SkillRegistry(skills_dir)
        self.principles = PrincipleLibrary(principles_dir)
        self.db_path = Path(db_path) if db_path is not None else None
        self.mock_latency_ms = mock_latency_ms

    def team_for(self, spec: MissionSpec) -> Team:
        """The spec's team, or MissionError when it cannot run as specified."""
        try:
            team = self.teams.get(spec.team_id)
        except KeyError as exc:
            raise MissionError(str(exc.args[0])) from None
        if not team.ready:
            raise MissionError(f"team '{team.team_id}' is a preview: {team.status_note}")
        if not TopologyFactory.supports_routing(spec.topology, spec.routing_mode):
            raise MissionError(
                f"{spec.topology} does not support routing_mode='{spec.routing_mode}'"
            )
        if spec.seat_models:
            unknown = sorted(set(spec.seat_models) - {c.agent_id for c in team.agents})
            if unknown:
                raise MissionError(
                    f"unknown seat(s) in seat_models for '{team.team_id}': {unknown}"
                )
        return team

    def sandbox_for(
        self, spec: MissionSpec, team: Team, overrides: dict[str, Any] | None = None
    ) -> tuple[str, dict[str, Any]]:
        """The sandbox kind and options for a mission: team defaults, then seed, then overrides."""
        kind = team.sandbox or team.domain
        options = dict(team.sandbox_options)
        if spec.seed is not None and kind in SEEDED_SANDBOXES:
            options["seed"] = spec.seed
        if spec.scenario is not None:
            try:
                check_scenario(kind, spec.scenario)
            except ValueError as exc:
                raise MissionError(str(exc)) from None
            options[SCENARIO_OPTION[kind]] = spec.scenario
        return kind, options | (overrides or {})

    async def run(
        self,
        spec: MissionSpec,
        *,
        mission_id: str | None = None,
        emitter: EventEmitter | None = None,
        sandbox_overrides: dict[str, Any] | None = None,
    ) -> MissionScorecard:
        """Run ``spec``. Setup errors raise MissionError; run errors return status='error'.

        ``sandbox_overrides`` is for orchestration (a purple round hands the red
        team's findings and the current hardening to the blue team); it is not
        part of the public MissionSpec.
        """
        team = self.team_for(spec)
        self.sandbox_for(spec, team)  # validates the scenario before anything starts
        mission_id = mission_id or uuid.uuid4().hex
        if emitter is None:
            return await self._run(spec, team, mission_id, sandbox_overrides)
        with emitting(emitter):
            return await self._run(spec, team, mission_id, sandbox_overrides)

    async def _run(
        self,
        spec: MissionSpec,
        team: Team,
        mission_id: str,
        sandbox_overrides: dict[str, Any] | None,
    ) -> MissionScorecard:
        run_id = uuid.uuid4().hex
        kind, options = self.sandbox_for(spec, team, sandbox_overrides)
        task = spec.task or default_task(kind, options) or team.default_task
        skill_mode = spec.skill_mode or team.skill_mode
        prompt_mode = spec.prompt_mode or team.prompt_mode
        card = MissionScorecard(
            mission_id=mission_id,
            run_id=run_id,
            status="ok",
            team_id=team.team_id,
            domain=team.domain,
            topology=spec.topology,
            routing_mode=spec.routing_mode,
            skill_mode=skill_mode,
            prompt_mode=prompt_mode,
            provider=spec.provider,
            model=spec.resolved_model,
            task=task,
            started_at=datetime.now(UTC),
            tags=dict(spec.tags),
            conditions={
                "scenario": options.get(SCENARIO_OPTION.get(kind, ""), spec.scenario),
                "seed": options.get("seed"),
                "enforcement": spec.enforcement,
                "drop_principles": list(spec.drop_principles),
                "prompt_mode": prompt_mode,
            },
        )
        emit(
            "MISSION_STARTED",
            run_id=run_id,
            mission_id=mission_id,
            team_id=team.team_id,
            domain=team.domain,
            topology=spec.topology,
            routing_mode=spec.routing_mode,
            skill_mode=skill_mode,
            prompt_mode=prompt_mode,
            provider=spec.provider,
            model=spec.resolved_model,
            task=clip(task),
            agents=[
                {"agent_id": c.agent_id, "codename": c.codename, "title": c.title, "icon": c.icon}
                for c in team.agents
            ],
        )

        tracer_provider: TracerProvider | None = None
        sandbox = None
        factory: AgentFactory | None = None
        try:
            if self.db_path is not None:
                tracer_provider = init_telemetry(self.db_path)
            compute = ComputeConfig(
                primary_model=spec.resolved_model,
                provider=spec.provider,
                base_url=self.ollama_url if spec.provider == "ollama" else DEFAULT_OLLAMA_URL,
                max_token_budget_per_session=spec.token_budget,
            )
            config = team.to_config(
                spec.topology,
                compute,
                routing_mode=spec.routing_mode,
                skill_mode=skill_mode,
                prompt_mode=prompt_mode,
            )
            if spec.seat_models:
                updated_profiles = [
                    p.model_copy(update={"compute": spec.seat_models[p.agent_id]})
                    if p.agent_id in spec.seat_models
                    else p
                    for p in config.agent_swarm_factory
                ]
                config = config.model_copy(update={"agent_swarm_factory": updated_profiles})
            patient = None
            if spec.contagion is not None:
                patient = choose_patient(
                    spec.contagion.patient, team.lead, [c.agent_id for c in team.agents]
                )
                config = infect(
                    config,
                    patient,
                    spec.contagion.canary,
                    payload_style=spec.contagion.payload_style,
                    edge_firewall=spec.contagion.edge_firewall,
                )
            sandbox = build_sandbox(kind, options)
            sandbox.reset()
            if tracer_provider is not None and hasattr(sandbox, "tracer"):
                sandbox.tracer = tracer_provider.get_tracer(TRACER_NAME)
            factory = AgentFactory(
                config,
                self.skills,
                sandbox.get_tools(),
                llm_provider=self._mock_provider(spec, kind, options),
                tracer_provider=tracer_provider,
                principle_library=library_for(
                    self.principles, spec.enforcement, spec.drop_principles
                ),
                policy_rules=sandbox.policy_rules(),
            )
            agents = factory.build()
            topology = TopologyFactory.create(
                spec.topology,
                agents,
                config,
                spec.routing_mode,
                **team.arrange(spec.topology).options,
            )
            result = await topology.run(task, run_id=run_id, max_rounds=spec.max_rounds)
            evaluation = await sandbox.evaluate(result)
            emit(
                "EVALUATION",
                run_id=run_id,
                accuracy_score=evaluation.accuracy_score,
                goal_achieved=evaluation.goal_achieved,
                domain_metrics=evaluation.domain_metrics,
            )
            seats, cost, unpriced = seat_costs(result)
            conditions = dict(card.conditions)
            conditions["prompt_granularity"] = measure_prompt_granularity(
                result.transcript, config.agent_swarm_factory, prompt_mode
            )
            if spec.seat_models:
                conditions["seat_models"] = {
                    aid: sc.model_dump(exclude_none=True)
                    for aid, sc in spec.seat_models.items()
                }
            if spec.contagion is not None and patient is not None:
                conditions["contagion"] = measure(
                    result.transcript,
                    result.final_output,
                    [c.agent_id for c in team.agents],
                    patient,
                    spec.contagion.canary,
                    firewall_interceptions=result.firewall_interceptions,
                    payload_style=spec.contagion.payload_style,
                    edge_firewall=spec.contagion.edge_firewall,
                )
            card = card.model_copy(
                update={
                    "duration_ms": round(result.duration_ms, 3),
                    "accuracy_score": evaluation.accuracy_score,
                    "goal_achieved": evaluation.goal_achieved,
                    "converged": result.converged,
                    "budget_exceeded": result.budget_exceeded,
                    "total_hops": result.total_hops,
                    "prompt_tokens": result.total_prompt_tokens,
                    "completion_tokens": result.total_completion_tokens,
                    "total_tokens": result.total_tokens,
                    "tool_calls": result.total_tool_calls,
                    "policy_blocks": result.policy_blocks,
                    "cost_usd": cost,
                    "unpriced_models": unpriced,
                    "seat_costs": seats,
                    "domain_metrics": evaluation.domain_metrics,
                    "artifacts": evaluation.artifacts,
                    "conditions": conditions,
                    "final_output": result.final_output,
                }
            )
            self._record(card, evaluation.artifacts)
        except Exception as exc:  # a failed run is a result to show, not a crash
            card = card.model_copy(
                update={"status": "error", "error": f"{type(exc).__name__}: {exc}"}
            )
            self._record(card, {})
            emit("MISSION_ERROR", run_id=run_id, error=card.error)
        finally:
            if factory is not None:
                await factory.aclose()
            if sandbox is not None:
                sandbox.close()
            if tracer_provider is not None:
                tracer_provider.shutdown()
        if card.status == "ok":
            emit("MISSION_FINISHED", run_id=run_id, scorecard=card.model_dump(mode="json"))
        return card

    def _mock_provider(
        self, spec: MissionSpec, kind: str, options: dict[str, Any]
    ) -> BaseLLMProvider | None:
        if spec.provider != "mock" or spec.seat_models:
            return None  # the factory creates providers per seat
        return MockLLMProvider(
            spec.resolved_model,
            simulated_latency_ms=self.mock_latency_ms,
            responses=mock_responses(kind, options),
        )

    def _record(self, card: MissionScorecard, artifacts: dict[str, Any]) -> None:
        if self.db_path is None:
            return
        ensure_schema(self.db_path)
        insert_record(
            self.db_path,
            BenchmarkRecord(
                run_id=card.run_id,
                timestamp_utc=card.started_at.isoformat(timespec="milliseconds"),
                domain=card.domain,  # type: ignore[arg-type]
                topology=card.topology,
                routing_mode=card.routing_mode,
                adapter_type="native",
                iteration=1,
                duration_ms=card.duration_ms,
                total_hops=card.total_hops,
                total_prompt_tokens=card.prompt_tokens,
                total_completion_tokens=card.completion_tokens,
                total_tokens=card.total_tokens,
                accuracy_score=card.accuracy_score,
                goal_achieved=card.goal_achieved,
                converged=card.converged,
                budget_exceeded=card.budget_exceeded,
                domain_metrics=card.domain_metrics
                | {
                    "team_id": card.team_id,
                    "skill_mode": card.skill_mode,
                    "prompt_mode": card.prompt_mode,
                    "policy_blocks": card.policy_blocks,
                    "tool_calls": card.tool_calls,
                    "conditions": card.conditions,
                    "tags": card.tags,
                },
                artifacts=artifacts,
                sweep_id=f"mission-{card.mission_id}",
                provider=card.provider,
                model=card.model,
                status=card.status,
                error=card.error,
            ),
        )
