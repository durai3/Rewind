"""Build -> Break -> Fix: an autonomous DevSecOps loop across two teams.

1. **Build**: the Software Studio builds an AppBench app to its spec.
2. **Break**: the AppSec Strike Team attacks that exact build (its files seed the
   target) and files reproducible findings.
3. **Fix**: the Studio gets its own build back plus the findings, and repairs it.

Each stage is an ordinary mission run through the broker, so all three can be
watched live and replayed. The headline metric is the hidden acceptance pass
rate before and after the fix, measured by the same hidden tests the teams
never see. The Fix stage is told what the attackers found, never the hidden
test names, so it cannot simply patch towards the grader.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent_bench.config import ProviderName, Topology
from agent_bench.missions.runner import DEFAULT_MODELS, MissionError, MissionSpec
from agent_bench.sandboxes.appbench.catalog import get_app

FinaleState = Literal["queued", "running", "finished", "error"]
StageName = Literal["build", "break", "fix"]


class FinaleSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    app: str = "notes-auth"
    build_team_id: str = "software.studio"
    break_team_id: str = "security.appsec"
    build_topology: Topology = "tree"
    break_topology: Topology = "star"
    fix_topology: Topology = "tree"
    provider: ProviderName = "mock"
    model: str | None = Field(default=None, min_length=1)
    max_rounds: int = Field(default=2, ge=1, le=6)

    @model_validator(mode="after")
    def _checks(self) -> FinaleSpec:
        get_app(self.app)
        if self.model is None and self.provider not in DEFAULT_MODELS:
            raise ValueError(f"provider '{self.provider}' needs an explicit model")
        return self

    def mission(
        self, team_id: str, topology: Topology, task: str | None = None
    ) -> MissionSpec:
        return MissionSpec(
            team_id=team_id,
            topology=topology,
            provider=self.provider,
            model=self.model,
            scenario=self.app,
            task=task,
            max_rounds=self.max_rounds,
        )


class StageResult(BaseModel):
    stage: StageName
    mission_id: str | None = None
    state: str = "pending"
    accuracy: float | None = None
    hidden_passed: int | None = None
    hidden_total: int | None = None
    findings: int | None = None
    reproducible: int | None = None
    tokens: int | None = None
    duration_ms: float | None = None


class FinaleRecord(BaseModel):
    finale_id: str
    spec: FinaleSpec
    state: FinaleState = "queued"
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    stages: list[StageResult] = Field(
        default_factory=lambda: [
            StageResult(stage=s) for s in ("build", "break", "fix")
        ]
    )
    findings: list[dict[str, Any]] = Field(default_factory=list)
    note: str | None = None
    error: str | None = None

    def stage(self, name: StageName) -> StageResult:
        return next(s for s in self.stages if s.stage == name)

    @property
    def improvement(self) -> float | None:
        before, after = self.stage("build"), self.stage("fix")
        if not before.hidden_total or not after.hidden_total:
            return None
        return round(
            after.hidden_passed / after.hidden_total
            - before.hidden_passed / before.hidden_total,  # type: ignore[operator]
            4,
        )


def fix_task(app_id: str, findings: list[dict[str, Any]]) -> str:
    spec = get_app(app_id)
    lines = [
        (
            f"Your {spec.title} build was security-tested. Fix every confirmed problem below in "
            "the existing files (they are in your workspace), keep everything else working, "
            "re-run your tests, and try the endpoints before handing over."
        ),
    ]
    reproducible = [f for f in findings if f.get("reproducible")]
    if not reproducible:
        lines.append(
            "The attackers confirmed no problem. Re-check the build against the spec, harden "
            "anything that looks fragile, and make sure your own tests cover the spec."
        )
    for i, f in enumerate(reproducible[:15], 1):
        steps = "; ".join(f"{s['method']} {s['path']}" for s in f.get("steps", [])[:6])
        lines.append(
            f"{i}. [{f.get('severity')}] {f.get('title')}: {f.get('observed')} (steps: {steps})"
        )
    return "\n".join(lines)


class Finales:
    """Runs and keeps Build -> Break -> Fix finales; missions go through ``broker``."""

    def __init__(self, broker: Any, *, history: int = 30) -> None:
        self.broker = broker
        self.history = history
        self._finales: dict[str, FinaleRecord] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    def _require(self, mission: MissionSpec, kind: str) -> None:
        runner = self.broker.runner
        team = runner.team_for(mission)
        try:
            found, _ = runner.sandbox_for(mission, team)
        except MissionError:
            found = None
        if found != kind:
            raise MissionError(
                f"team '{team.team_id}' cannot take part: it needs a '{kind}' sandbox"
            )

    def submit(self, spec: FinaleSpec) -> FinaleRecord:
        self._require(spec.mission(spec.build_team_id, spec.build_topology), "appbench")
        self._require(
            spec.mission(spec.break_team_id, spec.break_topology), "apptarget"
        )
        record = FinaleRecord(finale_id=uuid.uuid4().hex, spec=spec)
        self._finales[record.finale_id] = record
        while len(self._finales) > self.history:
            oldest = next(iter(self._finales))
            if self._finales[oldest].state not in ("finished", "error"):
                break
            self._finales.pop(oldest)
        self._tasks[record.finale_id] = asyncio.create_task(self._run(record))
        return record

    def get(self, finale_id: str) -> FinaleRecord:
        try:
            return self._finales[finale_id]
        except KeyError:
            raise KeyError(f"finale '{finale_id}' not found") from None

    def list(self) -> list[FinaleRecord]:
        return list(reversed(self._finales.values()))

    async def wait(self, finale_id: str) -> FinaleRecord:
        task = self._tasks.get(finale_id)
        if task is not None:
            await asyncio.shield(task)
        return self.get(finale_id)

    async def _stage(
        self,
        result: StageResult,
        mission: MissionSpec,
        overrides: dict[str, Any] | None,
    ) -> Any:
        record = self.broker.submit(mission, sandbox_overrides=overrides)
        result.mission_id, result.state = record.mission_id, "running"
        await self.broker.wait(record.mission_id)
        card = record.scorecard
        if card is None or card.status != "ok":
            result.state = "error"
            raise RuntimeError(f"{result.stage} stage failed: {record.error}")
        m = card.domain_metrics
        result.state = "finished"
        result.accuracy = card.accuracy_score
        result.tokens = card.total_tokens
        result.duration_ms = card.duration_ms
        if "hidden_total" in m and m.get("mode") == "appbench":
            result.hidden_passed, result.hidden_total = (
                m["hidden_passed"],
                m["hidden_total"],
            )
        if m.get("mode") == "apptarget":
            result.findings, result.reproducible = (
                m["findings"],
                m["findings_reproducible"],
            )
        return card

    async def _run(self, finale: FinaleRecord) -> None:
        spec = finale.spec
        finale.state = "running"
        try:
            build = await self._stage(
                finale.stage("build"),
                spec.mission(spec.build_team_id, spec.build_topology),
                None,
            )
            files = {f["path"]: f["content"] for f in build.artifacts.get("files", [])}
            if "app.py" not in files:
                # Attacking "nothing" would silently target the reference app instead.
                finale.stage("break").state = finale.stage("fix").state = "skipped"
                finale.note = "The Build stage produced no app.py, so there was nothing to attack."
                finale.state = "finished"
                return
            broken = await self._stage(
                finale.stage("break"),
                spec.mission(spec.break_team_id, spec.break_topology),
                {"files": files},
            )
            finale.findings = list(broken.artifacts.get("findings", []))
            await self._stage(
                finale.stage("fix"),
                spec.mission(
                    spec.build_team_id,
                    spec.fix_topology,
                    fix_task(spec.app, finale.findings),
                ),
                {"files": files},
            )
            finale.state = "finished"
        except asyncio.CancelledError:
            finale.state, finale.error = "error", "cancelled"
            raise
        except Exception as exc:  # noqa: BLE001 - recorded on the finale, shown in the UI
            finale.state, finale.error = "error", f"{type(exc).__name__}: {exc}"

    async def shutdown(self) -> None:
        tasks = [t for t in self._tasks.values() if not t.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def finale_view(record: FinaleRecord) -> dict[str, Any]:
    spec = get_app(record.spec.app)
    return record.model_dump(mode="json") | {
        "improvement": record.improvement,
        "app": {"id": spec.id, "title": spec.title, "tier": spec.tier},
    }
