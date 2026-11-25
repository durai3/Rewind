"""OpenTelemetry span exporter that persists spans to a local SQLite database."""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

from agent_bench.config import TelemetryConfig

logger = logging.getLogger(__name__)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS spans (
    trace_id        TEXT    NOT NULL,
    span_id         TEXT    NOT NULL,
    parent_span_id  TEXT,
    name            TEXT    NOT NULL,
    start_time_ns   INTEGER NOT NULL,
    end_time_ns     INTEGER NOT NULL,
    duration_ms     REAL    NOT NULL,
    status_code     TEXT    NOT NULL,
    attributes_json TEXT    NOT NULL,
    PRIMARY KEY (trace_id, span_id)
);
CREATE INDEX IF NOT EXISTS idx_spans_name ON spans (name);
"""

_INSERT = """
INSERT OR REPLACE INTO spans (
    trace_id, span_id, parent_span_id, name, start_time_ns, end_time_ns,
    duration_ms, status_code, attributes_json
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


def _jsonable(value: Any) -> Any:
    # OTel stores sequence attributes as tuples; JSON wants lists.
    return list(value) if isinstance(value, tuple) else value


class SQLiteSpanExporter(SpanExporter):
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._closed = False
        # SimpleSpanProcessor exports on whichever thread ends the span.
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    @staticmethod
    def _to_row(span: ReadableSpan) -> tuple[Any, ...]:
        ctx = span.get_span_context()
        start = span.start_time or 0
        end = span.end_time or start
        attributes = {k: _jsonable(v) for k, v in (span.attributes or {}).items()}
        return (
            format(ctx.trace_id, "032x"),
            format(ctx.span_id, "016x"),
            format(span.parent.span_id, "016x") if span.parent else None,
            span.name,
            start,
            end,
            (end - start) / 1_000_000,
            span.status.status_code.name,
            json.dumps(attributes, sort_keys=True, default=str),
        )

    def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
        if self._closed:
            return SpanExportResult.FAILURE
        rows = [self._to_row(span) for span in spans]
        try:
            with self._lock, self._conn:
                self._conn.executemany(_INSERT, rows)
        except sqlite3.Error:
            logger.exception("Failed to write %d span(s) to %s", len(rows), self.db_path)
            return SpanExportResult.FAILURE
        return SpanExportResult.SUCCESS

    def force_flush(self, timeout_millis: int = 30_000) -> bool:
        # Every export commits immediately; nothing is buffered.
        return True

    def shutdown(self) -> None:
        with self._lock:
            if not self._closed:
                self._conn.close()
                self._closed = True


def init_telemetry(
    db_path: str | Path,
    *,
    service_name: str = "agent-bench",
    set_global: bool = False,
) -> TracerProvider:
    """Create a TracerProvider that writes every ended span straight to SQLite.

    The provider is not registered globally unless ``set_global`` is True,
    because OpenTelemetry only allows the global provider to be set once per
    process; benchmark runs and tests pass the provider around explicitly.
    """
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    provider.add_span_processor(SimpleSpanProcessor(SQLiteSpanExporter(db_path)))
    if set_global:
        trace.set_tracer_provider(provider)
    return provider


def setup_telemetry(config: TelemetryConfig, **kwargs: Any) -> TracerProvider | None:
    """Config-driven wrapper around :func:`init_telemetry`; None when disabled."""
    if not config.enabled:
        return None
    return init_telemetry(config.db_path, **kwargs)
