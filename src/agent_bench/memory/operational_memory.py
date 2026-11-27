"""SQLite-backed operational memory: lessons distilled from prior benchmark runs.

    store = OperationalMemoryStore("logs/memory.db")
    store.record_lesson("finance", "star", "stale_quote", "Re-fetch prices before sizing.", 0.12)
    block = format_memory_prompt_block(store.retrieve_lessons("finance", "star"))

Lessons live in a single ``operational_lessons`` table. Retrieval is always
scoped to one domain; when a topology is given, lessons recorded for that
topology rank first and the remaining slots fall back to the domain's other
lessons. Within each tier, lessons with the largest absolute accuracy impact
win, then the most recent. ``compute_uplift`` compares stateless runs against
memory-augmented runs so the effect of injecting the block can be measured.
"""

from __future__ import annotations

import math
import sqlite3
import statistics
from collections.abc import Sequence
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MEMORY_BLOCK_HEADING = "## Operational Memory (Lessons from Prior Runs)"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS operational_lessons (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    domain TEXT NOT NULL,
    topology TEXT NOT NULL,
    failure_pattern TEXT NOT NULL,
    lesson_text TEXT NOT NULL,
    accuracy_delta REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_operational_lessons_domain_topology
    ON operational_lessons (domain, topology);
"""

_COLUMNS = (
    "id",
    "domain",
    "topology",
    "failure_pattern",
    "lesson_text",
    "accuracy_delta",
    "created_at",
)


def utc_now() -> str:
    """The timestamp format of ``created_at``; comparable as a string."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _require_text(name: str, value: str) -> str:
    text = " ".join(value.split())
    if not text:
        raise ValueError(f"{name} must be a non-empty string")
    return text


class OperationalMemoryStore:
    """Structured lesson store over one SQLite file; each call opens its own connection."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.executescript(_SCHEMA)

    def record_lesson(
        self,
        domain: str,
        topology: str,
        failure_pattern: str,
        lesson_text: str,
        accuracy_delta: float = 0.0,
    ) -> int:
        """Store one lesson and return its row id."""
        delta = float(accuracy_delta)
        if not math.isfinite(delta):
            raise ValueError("accuracy_delta must be a finite number")
        row = (
            _require_text("domain", domain),
            _require_text("topology", topology),
            _require_text("failure_pattern", failure_pattern),
            _require_text("lesson_text", lesson_text),
            delta,
            utc_now(),
        )
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            cursor = conn.execute(
                "INSERT INTO operational_lessons "
                "(domain, topology, failure_pattern, lesson_text, accuracy_delta, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                row,
            )
            return int(cursor.lastrowid)

    def retrieve_lessons(
        self,
        domain: str,
        topology: str | None = None,
        limit: int = 5,
        *,
        since: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return up to ``limit`` lessons for ``domain``, most relevant first.

        ``since`` (an ISO-8601 UTC timestamp, as ``utc_now()`` returns) keeps
        only lessons recorded at or after it, e.g. by one experiment.
        """
        if limit <= 0:
            return []
        domain = _require_text("domain", domain)
        where = ["domain = ?"]
        params: list[Any] = [domain]
        if since:
            where.append("created_at >= ?")
            params.append(since)
        order = ["ABS(accuracy_delta) DESC", "created_at DESC", "id DESC"]
        if topology:
            # Exact-topology matches first, then the domain's other lessons.
            order.insert(0, "CASE WHEN topology = ? THEN 0 ELSE 1 END")
            params.append(_require_text("topology", topology))
        params.append(limit)
        query = (
            f"SELECT {', '.join(_COLUMNS)} FROM operational_lessons "
            f"WHERE {' AND '.join(where)} ORDER BY {', '.join(order)} LIMIT ?"
        )
        with closing(sqlite3.connect(self.db_path)) as conn:
            rows = conn.execute(query, params).fetchall()
        return [dict(zip(_COLUMNS, row)) for row in rows]


def format_memory_prompt_block(lessons: Sequence[dict[str, Any]]) -> str:
    """Render lessons as a compact Markdown block; empty input yields an empty string."""
    if not lessons:
        return ""
    lines = [MEMORY_BLOCK_HEADING]
    for lesson in lessons:
        line = f"- [{lesson['topology']}] {lesson['failure_pattern']}: {lesson['lesson_text']}"
        delta = float(lesson.get("accuracy_delta") or 0.0)
        if delta:
            line += f" (acc {delta:+.2f})"
        lines.append(line)
    return "\n".join(lines)


def compute_uplift(
    baseline_scores: Sequence[float], memory_scores: Sequence[float]
) -> dict[str, Any]:
    """Mean accuracy uplift of memory-augmented runs over stateless baseline runs.

    ``percent_uplift`` is relative to the baseline mean and is ``None`` when
    that mean is zero.
    """
    if not baseline_scores or not memory_scores:
        raise ValueError("baseline_scores and memory_scores must both be non-empty")
    baseline_mean = statistics.fmean(baseline_scores)
    memory_mean = statistics.fmean(memory_scores)
    absolute = memory_mean - baseline_mean
    percent = None if baseline_mean == 0 else absolute / abs(baseline_mean) * 100.0
    return {
        "baseline_mean": baseline_mean,
        "memory_mean": memory_mean,
        "absolute_uplift": absolute,
        "percent_uplift": percent,
        "baseline_n": len(baseline_scores),
        "memory_n": len(memory_scores),
    }
