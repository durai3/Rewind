"""Experiment grids: a YAML file expands into tagged missions, run resumably.

An experiment is teams × scenarios × topologies × routing modes × replicates ×
conditions. Every mission carries tags (``experiment``, ``condition``,
``replicate``, and a ``key`` naming its cell), so results are found again by tag
and a re-run skips cells that already finished: a long sweep on the H100s can
stop and continue.

Replicates use the listed seeds. Seeded sandboxes (Acme) draw a new scenario
per seed; others simply repeat the run, which measures run-to-run variance.
All topologies share the same replicates, which is what makes the analysis
paired (Friedman across topologies, blocked by scenario and replicate).
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import get_args

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent_bench.config import PromptMode, ProviderName, RoutingMode, SkillMode, Topology
from agent_bench.experiments.ablations import Enforcement
from agent_bench.experiments.contagion import ContagionSpec
from agent_bench.missions.runner import (
    DEFAULT_MODELS,
    MissionRunner,
    MissionScorecard,
    MissionSpec,
)
from agent_bench.topologies import TopologyFactory

ALL_TOPOLOGIES: list[Topology] = list(get_args(Topology))


class Condition(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{0,40}$")
    skill_mode: SkillMode | None = None
    prompt_mode: PromptMode | None = None
    enforcement: Enforcement = "hard"
    drop_principles: list[str] = Field(default_factory=list)
    contagion: ContagionSpec | None = None


class TeamPlan(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    team_id: str
    scenarios: list[str | None] = Field(default_factory=lambda: [None], min_length=1)


class ExperimentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,60}$")
    title: str
    question: str = ""
    provider: ProviderName = "mock"
    model: str | None = None
    teams: list[TeamPlan] = Field(min_length=1)
    topologies: list[Topology] = Field(default_factory=lambda: list(ALL_TOPOLOGIES))
    routing_modes: list[RoutingMode] = Field(default_factory=lambda: ["llm"])
    seeds: list[int] = Field(default_factory=lambda: [7], min_length=1)
    conditions: list[Condition] = Field(default_factory=lambda: [Condition(name="baseline")])
    max_rounds: int = Field(default=2, ge=1, le=6)
    token_budget: int = Field(default=500_000, gt=0)

    @model_validator(mode="after")
    def _checks(self) -> ExperimentSpec:
        if self.model is None and self.provider not in DEFAULT_MODELS:
            raise ValueError(f"provider '{self.provider}' needs a model")
        names = [c.name for c in self.conditions]
        if len(set(names)) != len(names):
            raise ValueError("condition names must be unique")
        return self

    def with_model(self, provider: ProviderName | None, model: str | None) -> ExperimentSpec:
        updates: dict[str, object] = {}
        if provider:
            updates["provider"] = provider
            updates["model"] = model
        elif model:
            updates["model"] = model
        return self.model_copy(update=updates) if updates else self

    def cells(self) -> Iterator[tuple[str, MissionSpec]]:
        """``(key, spec)`` for every mission in the grid, in a stable order."""
        for plan in self.teams:
            for scenario in plan.scenarios:
                for condition in self.conditions:
                    for replicate, seed in enumerate(self.seeds, 1):
                        for topology in self.topologies:
                            for routing in self.routing_modes:
                                if not TopologyFactory.supports_routing(topology, routing):
                                    continue
                                key = "|".join(
                                    [
                                        plan.team_id,
                                        scenario or "-",
                                        condition.name,
                                        str(replicate),
                                        topology,
                                        routing,
                                    ]
                                )
                                yield (
                                    key,
                                    MissionSpec(
                                        team_id=plan.team_id,
                                        topology=topology,
                                        routing_mode=routing,
                                        provider=self.provider,
                                        model=self.model,
                                        scenario=scenario,
                                        seed=seed,
                                        skill_mode=condition.skill_mode,
                                        prompt_mode=condition.prompt_mode,
                                        enforcement=condition.enforcement,
                                        drop_principles=list(condition.drop_principles),
                                        contagion=condition.contagion,
                                        max_rounds=self.max_rounds,
                                        token_budget=self.token_budget,
                                        tags={
                                            "experiment": self.id,
                                            "condition": condition.name,
                                            "replicate": str(replicate),
                                            "key": key,
                                        },
                                    ),
                                )


def load_experiment(path: str | Path) -> ExperimentSpec:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return ExperimentSpec.model_validate(data)


def finished_keys(db_path: str | Path, experiment_id: str) -> set[str]:
    """Cells of ``experiment_id`` already recorded with status ok."""
    path = Path(db_path)
    if not path.is_file():
        return set()
    with closing(sqlite3.connect(path)) as conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "benchmark_runs" not in tables:
            return set()
        rows = conn.execute(
            "SELECT json_extract(domain_metrics_json, '$.tags.key') FROM benchmark_runs "
            "WHERE status = 'ok' AND json_extract(domain_metrics_json, '$.tags.experiment') = ?",
            (experiment_id,),
        ).fetchall()
    return {r[0] for r in rows if r[0]}


class ExperimentRunner:
    """Runs an experiment's cells one by one through a MissionRunner that records to ``db_path``."""

    def __init__(self, runner: MissionRunner) -> None:
        if runner.db_path is None:
            raise ValueError("an experiment needs a MissionRunner with db_path, to record results")
        self.runner = runner

    def plan(self, spec: ExperimentSpec, *, resume: bool = True) -> list[tuple[str, MissionSpec]]:
        done = finished_keys(self.runner.db_path, spec.id) if resume else set()  # type: ignore[arg-type]
        return [(key, mission) for key, mission in spec.cells() if key not in done]

    async def run(
        self,
        spec: ExperimentSpec,
        *,
        resume: bool = True,
        limit: int | None = None,
        on_card: Callable[[str, MissionScorecard], None] | None = None,
    ) -> list[MissionScorecard]:
        cards = []
        for key, mission in self.plan(spec, resume=resume)[:limit]:
            card = await self.runner.run(mission)
            cards.append(card)
            if on_card is not None:
                on_card(key, card)
        return cards


def describe(spec: ExperimentSpec) -> str:
    cells = list(spec.cells())
    return json.dumps(
        {
            "id": spec.id,
            "title": spec.title,
            "missions": len(cells),
            "provider": spec.provider,
            "model": spec.model or DEFAULT_MODELS.get(spec.provider),
            "teams": [t.team_id for t in spec.teams],
            "topologies": spec.topologies,
            "conditions": [c.name for c in spec.conditions],
            "replicates": len(spec.seeds),
        },
        indent=2,
    )
