"""In-process mission broker: queue missions, buffer their events, fan them out.

Each submitted mission runs as an asyncio task (at most ``max_concurrent`` at a
time; sandboxes and local models are heavy). Its events are kept in order,
so a viewer that connects late, or reconnects with ``Last-Event-ID``, receives
everything after the last event it saw and then follows live. Finished
missions are kept up to ``history`` deep for the mission list.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import OrderedDict
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from agent_bench.events import EventEmitter, RunEvent
from agent_bench.missions.runner import MissionRunner, MissionScorecard, MissionSpec

MissionState = Literal["queued", "running", "finished", "error"]
MAX_EVENTS_PER_MISSION = 20_000


@dataclass
class MissionRecord:
    mission_id: str
    spec: MissionSpec
    sandbox_overrides: dict[str, Any] | None = None
    state: MissionState = "queued"
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    events: list[RunEvent] = field(default_factory=list)
    dropped_events: int = 0
    scorecard: MissionScorecard | None = None
    error: str | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None

    @property
    def done(self) -> bool:
        return self.state in ("finished", "error")

    def append(self, event: RunEvent) -> None:
        if len(self.events) < MAX_EVENTS_PER_MISSION:
            self.events.append(event)
        else:
            self.dropped_events += 1
        self.changed.set()

    def summary(self) -> dict[str, object]:
        card = self.scorecard
        return {
            "mission_id": self.mission_id,
            "state": self.state,
            "created_at": self.created_at.isoformat(),
            "spec": self.spec.model_dump(),
            "events": len(self.events),
            "error": self.error,
            "accuracy_score": card.accuracy_score if card else None,
            "total_tokens": card.total_tokens if card else None,
            "duration_ms": card.duration_ms if card else None,
        }


class MissionBroker:
    def __init__(
        self, runner: MissionRunner, *, max_concurrent: int = 1, history: int = 100
    ) -> None:
        if max_concurrent < 1 or history < 1:
            raise ValueError("max_concurrent and history must be >= 1")
        self.runner = runner
        self.history = history
        self._missions: OrderedDict[str, MissionRecord] = OrderedDict()
        self._slots = asyncio.Semaphore(max_concurrent)

    def submit(
        self, spec: MissionSpec, *, sandbox_overrides: dict[str, Any] | None = None
    ) -> MissionRecord:
        """Validate ``spec`` now (MissionError on a bad one) and start it in the background."""
        self.runner.sandbox_for(spec, self.runner.team_for(spec))  # MissionError if unusable
        record = MissionRecord(
            mission_id=uuid.uuid4().hex, spec=spec, sandbox_overrides=sandbox_overrides
        )
        self._missions[record.mission_id] = record
        self._evict()
        record.task = asyncio.create_task(self._run(record), name=f"mission-{record.mission_id}")
        return record

    async def _run(self, record: MissionRecord) -> None:
        async with self._slots:
            record.state = "running"
            record.changed.set()
            try:
                card = await self.runner.run(
                    record.spec,
                    mission_id=record.mission_id,
                    emitter=EventEmitter(record.append),
                    sandbox_overrides=record.sandbox_overrides,
                )
            except asyncio.CancelledError:
                record.error, record.state = "cancelled", "error"
                raise
            except Exception as exc:  # setup failed after submit (e.g. a file changed)
                record.error = f"{type(exc).__name__}: {exc}"
                record.state = "error"
            else:
                record.scorecard = card
                record.error = card.error
                record.state = "finished" if card.status == "ok" else "error"
            finally:
                record.changed.set()

    def _evict(self) -> None:
        finished = [mid for mid, rec in self._missions.items() if rec.done]
        while len(self._missions) > self.history and finished:
            self._missions.pop(finished.pop(0))

    def get(self, mission_id: str) -> MissionRecord:
        try:
            return self._missions[mission_id]
        except KeyError:
            raise KeyError(f"mission '{mission_id}' not found") from None

    def list(self) -> list[MissionRecord]:
        return list(reversed(self._missions.values()))

    async def wait(self, mission_id: str) -> MissionRecord:
        record = self.get(mission_id)
        if record.task is not None:
            await asyncio.shield(record.task)
        return record

    async def events(
        self, mission_id: str, *, after: int = 0, heartbeat_s: float | None = None
    ) -> AsyncIterator[RunEvent | None]:
        """Events with ``seq > after``, then live ones until the mission ends.

        With ``heartbeat_s``, yields ``None`` after that many idle seconds so a
        streaming response can send a keep-alive.
        """
        record = self.get(mission_id)
        index = sum(1 for e in record.events if e.seq <= after)
        while True:
            while index < len(record.events):
                yield record.events[index]
                index += 1
            if record.done:
                return
            record.changed.clear()
            if index < len(record.events) or record.done:
                continue
            try:
                await asyncio.wait_for(record.changed.wait(), timeout=heartbeat_s)
            except TimeoutError:
                yield None

    async def shutdown(self) -> None:
        """Cancel missions still running (app shutdown)."""
        tasks = [r.task for r in self._missions.values() if r.task and not r.task.done()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
