"""Operational memory tests: lesson storage, retrieval ranking, prompt block, uplift."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from agent_bench.memory import (
    MEMORY_BLOCK_HEADING,
    OperationalMemoryStore,
    compute_uplift,
    format_memory_prompt_block,
)


@pytest.fixture
def store(tmp_path: Path) -> OperationalMemoryStore:
    return OperationalMemoryStore(tmp_path / "nested" / "memory.db")


# --------------------------------------------------------------------------- #
# Storage
# --------------------------------------------------------------------------- #


def test_record_lesson_persists_row(store: OperationalMemoryStore) -> None:
    lesson_id = store.record_lesson(
        "finance", "hierarchical", "stale_quote", "Re-fetch prices before sizing.", 0.12
    )

    with closing(sqlite3.connect(store.db_path)) as conn:
        row = conn.execute(
            "SELECT id, domain, topology, failure_pattern, lesson_text, accuracy_delta, created_at "
            "FROM operational_lessons"
        ).fetchone()

    assert row[:6] == (
        lesson_id,
        "finance",
        "hierarchical",
        "stale_quote",
        "Re-fetch prices before sizing.",
        pytest.approx(0.12),
    )
    assert row[6]  # ISO timestamp


def test_record_lesson_defaults_and_normalises_whitespace(
    store: OperationalMemoryStore,
) -> None:
    store.record_lesson("security", "swarm", "  prompt\ninjection ", "Strip   tool output.")

    (lesson,) = store.retrieve_lessons("security")
    assert lesson["failure_pattern"] == "prompt injection"
    assert lesson["lesson_text"] == "Strip tool output."
    assert lesson["accuracy_delta"] == 0.0


@pytest.mark.parametrize(
    ("args", "delta"),
    [
        (("", "swarm", "p", "l"), 0.0),
        (("finance", "   ", "p", "l"), 0.0),
        (("finance", "swarm", "p", ""), 0.0),
        (("finance", "swarm", "p", "l"), float("nan")),
    ],
)
def test_record_lesson_rejects_invalid_input(
    store: OperationalMemoryStore, args: tuple[str, str, str, str], delta: float
) -> None:
    with pytest.raises(ValueError):
        store.record_lesson(*args, accuracy_delta=delta)


def test_store_reopens_existing_db(tmp_path: Path) -> None:
    db = tmp_path / "memory.db"
    OperationalMemoryStore(db).record_lesson("software", "single", "flaky_test", "Pin seeds.")

    assert len(OperationalMemoryStore(db).retrieve_lessons("software")) == 1


# --------------------------------------------------------------------------- #
# Retrieval
# --------------------------------------------------------------------------- #


def test_retrieve_is_domain_filtered(store: OperationalMemoryStore) -> None:
    store.record_lesson("finance", "swarm", "a", "finance lesson")
    store.record_lesson("security", "swarm", "b", "security lesson")
    store.record_lesson("software", "swarm", "c", "software lesson")

    lessons = store.retrieve_lessons("security")

    assert [lesson["lesson_text"] for lesson in lessons] == ["security lesson"]
    assert store.retrieve_lessons("unknown") == []


def test_retrieve_prefers_matching_topology_then_falls_back(
    store: OperationalMemoryStore,
) -> None:
    store.record_lesson("finance", "swarm", "p1", "swarm big", 0.9)
    store.record_lesson("finance", "hierarchical", "p2", "hier small", 0.05)
    store.record_lesson("finance", "hierarchical", "p3", "hier big", -0.3)

    lessons = store.retrieve_lessons("finance", topology="hierarchical", limit=3)

    assert [lesson["lesson_text"] for lesson in lessons] == ["hier big", "hier small", "swarm big"]


def test_retrieve_ranks_by_impact_then_recency(store: OperationalMemoryStore) -> None:
    store.record_lesson("finance", "swarm", "p", "old small", 0.01)
    store.record_lesson("finance", "swarm", "p", "negative big", -0.4)
    store.record_lesson("finance", "swarm", "p", "older tie", 0.2)
    store.record_lesson("finance", "swarm", "p", "newer tie", 0.2)

    lessons = store.retrieve_lessons("finance")

    assert [lesson["lesson_text"] for lesson in lessons] == [
        "negative big",
        "newer tie",
        "older tie",
        "old small",
    ]


def test_retrieve_respects_limit(store: OperationalMemoryStore) -> None:
    for i in range(8):
        store.record_lesson("software", "single", f"p{i}", f"lesson {i}")

    assert len(store.retrieve_lessons("software")) == 5
    assert len(store.retrieve_lessons("software", limit=2)) == 2
    assert store.retrieve_lessons("software", limit=0) == []


def test_retrieved_lesson_has_all_fields(store: OperationalMemoryStore) -> None:
    store.record_lesson("finance", "swarm", "p", "l", 0.1)

    (lesson,) = store.retrieve_lessons("finance", "swarm")

    assert set(lesson) == {
        "id",
        "domain",
        "topology",
        "failure_pattern",
        "lesson_text",
        "accuracy_delta",
        "created_at",
    }


# --------------------------------------------------------------------------- #
# Prompt block
# --------------------------------------------------------------------------- #


def test_format_memory_prompt_block(store: OperationalMemoryStore) -> None:
    store.record_lesson("finance", "hierarchical", "stale_quote", "Re-fetch prices.", 0.12)
    store.record_lesson("finance", "hierarchical", "rounding", "Use Decimal.", -0.05)
    store.record_lesson("finance", "hierarchical", "format", "Return JSON only.")

    block = format_memory_prompt_block(store.retrieve_lessons("finance", "hierarchical"))

    assert block.splitlines() == [
        MEMORY_BLOCK_HEADING,
        "- [hierarchical] stale_quote: Re-fetch prices. (acc +0.12)",
        "- [hierarchical] rounding: Use Decimal. (acc -0.05)",
        "- [hierarchical] format: Return JSON only.",
    ]
    assert MEMORY_BLOCK_HEADING == "## Operational Memory (Lessons from Prior Runs)"


def test_format_memory_prompt_block_empty() -> None:
    assert format_memory_prompt_block([]) == ""


# --------------------------------------------------------------------------- #
# Uplift
# --------------------------------------------------------------------------- #


def test_compute_uplift() -> None:
    result = compute_uplift([0.5, 0.7, 0.6], [0.8, 0.7])

    assert result["baseline_mean"] == pytest.approx(0.6)
    assert result["memory_mean"] == pytest.approx(0.75)
    assert result["absolute_uplift"] == pytest.approx(0.15)
    assert result["percent_uplift"] == pytest.approx(25.0)
    assert result["baseline_n"] == 3
    assert result["memory_n"] == 2


def test_compute_uplift_negative() -> None:
    result = compute_uplift([0.8], [0.6])

    assert result["absolute_uplift"] == pytest.approx(-0.2)
    assert result["percent_uplift"] == pytest.approx(-25.0)


def test_compute_uplift_zero_baseline() -> None:
    result = compute_uplift([0.0, 0.0], [0.4])

    assert result["absolute_uplift"] == pytest.approx(0.4)
    assert result["percent_uplift"] is None


@pytest.mark.parametrize(("baseline", "memory"), [([], [0.5]), ([0.5], []), ([], [])])
def test_compute_uplift_rejects_empty(baseline: list[float], memory: list[float]) -> None:
    with pytest.raises(ValueError):
        compute_uplift(baseline, memory)
