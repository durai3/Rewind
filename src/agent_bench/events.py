"""Live run events: what Mission Control animates while a run is in flight.

Spans in SQLite are the durable record (replay, analytics). Events are the
live stream of the same run: small JSON objects pushed to whoever is watching,
in order, as they happen. Names follow the AG-UI convention where one fits
(``RUN_STARTED``, ``STEP_STARTED``, ``TOOL_CALL_RESULT``, ...); domain events
that AG-UI would carry as ``CUSTOM`` (``POLICY_BLOCKED``, ``SKILL_LOADED``,
``EVALUATION``) get their own names.

Emission is ambient: a caller installs an :class:`EventEmitter` with
:func:`emitting`, and every topology, agent and tool inside it reports through
:func:`emit` without any signature change. That keeps the ``Participant``
protocol, and so every adapter, untouched. Outside an ``emitting`` block,
``emit`` does nothing, so benchmarks pay no cost for events.
"""

from __future__ import annotations

import itertools
import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

EventType = Literal[
    # One topology run
    "RUN_STARTED",
    "RUN_FINISHED",
    "RUN_ERROR",
    # One agent turn (a hop)
    "STEP_STARTED",
    "STEP_FINISHED",
    # Inside a turn
    "TOOL_CALL_RESULT",
    "POLICY_BLOCKED",
    "SKILL_LOADED",
    # A mission wraps runs with setup and grading
    "MISSION_STARTED",
    "EVALUATION",
    "MISSION_FINISHED",
    "MISSION_ERROR",
]

# Live messages are capped; the full text is always in the run's spans and transcript.
MAX_EVENT_TEXT = 8000


class RunEvent(BaseModel):
    seq: int
    type: EventType
    ts: datetime = Field(default_factory=lambda: datetime.now(UTC))
    run_id: str | None = None
    agent_id: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)


def clip(text: str, limit: int = MAX_EVENT_TEXT) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


class EventEmitter:
    """Numbers events (``seq`` from 1) and hands them to ``sink`` synchronously.

    The sink must not block; a sink that raises is logged and ignored, so a
    broken viewer can never fail a run.
    """

    def __init__(self, sink: Callable[[RunEvent], None]) -> None:
        self._sink = sink
        self._seq = itertools.count(1)

    def emit(
        self,
        type: EventType,
        *,
        run_id: str | None = None,
        agent_id: str | None = None,
        **data: Any,
    ) -> RunEvent:
        event = RunEvent(
            seq=next(self._seq), type=type, run_id=run_id, agent_id=agent_id, data=data
        )
        try:
            self._sink(event)
        except Exception:
            logger.exception("event sink failed on %s #%d", type, event.seq)
        return event


_current: ContextVar[EventEmitter | None] = ContextVar("agent_bench_event_emitter", default=None)


@contextmanager
def emitting(emitter: EventEmitter) -> Iterator[EventEmitter]:
    """Route :func:`emit` calls in this context (and tasks started in it) to ``emitter``."""
    token = _current.set(emitter)
    try:
        yield emitter
    finally:
        _current.reset(token)


def emit(
    type: EventType, *, run_id: str | None = None, agent_id: str | None = None, **data: Any
) -> RunEvent | None:
    """Emit to the current emitter; a no-op (returning None) when nobody is listening."""
    emitter = _current.get()
    if emitter is None:
        return None
    return emitter.emit(type, run_id=run_id, agent_id=agent_id, **data)


def listening() -> bool:
    return _current.get() is not None
