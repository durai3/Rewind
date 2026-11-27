"""Read-side query layer over ``benchmark_runs`` and ``spans`` for the dashboard.

Every query opens its own short-lived connection, never creates the
database, and returns empty results when the file or a table is missing.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

HYBRID_TOPOLOGIES = ("star", "tree")
SYSTEM_NODE = "SYSTEM"
# Pseudo-senders recorded on agent.act spans, mapped to dashboard nodes.
_SENDER_ALIASES = {"USER": SYSTEM_NODE, "SYSTEM": SYSTEM_NODE}
_SHARED_MEMORY_NODES = {"blackboard"}
_BOOL_COLUMNS = ("goal_achieved", "converged", "budget_exceeded")


def _mean(values: list[float]) -> float | None:
    return round(statistics.fmean(values), 4) if values else None


def _column(rows: list[dict[str, Any]], column: str) -> list[float]:
    return [float(r[column]) for r in rows if r[column] is not None]


def _parse_json(text: str | None) -> Any:
    if not text:
        return {}
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return {}


def _run_from_row(row: sqlite3.Row, *, with_artifacts: bool) -> dict[str, Any]:
    run = dict(row)
    for key in _BOOL_COLUMNS:
        if run.get(key) is not None:
            run[key] = bool(run[key])
    run["domain_metrics"] = _parse_json(run.pop("domain_metrics_json", None))
    artifacts = run.pop("artifacts_json", None)
    if with_artifacts:
        run["artifacts"] = _parse_json(artifacts)
    return run


def _senders(raw: str) -> list[str]:
    names = [s.strip() for s in raw.split(",") if s.strip()] or [SYSTEM_NODE]
    return list(dict.fromkeys(_SENDER_ALIASES.get(name, name) for name in names))


class DashboardStore:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)

    @contextmanager
    def _session(self) -> Iterator[tuple[sqlite3.Connection | None, set[str]]]:
        if not self.db_path.is_file():
            yield None, set()
            return
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            listing = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            tables = {row[0] for row in listing}
            yield conn, tables
        finally:
            conn.close()

    # -- runs ----------------------------------------------------------------- #

    def list_runs(
        self,
        *,
        domain: str | None = None,
        topology: str | None = None,
        routing_mode: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Runs (without artifacts), newest first."""
        filters = {"domain": domain, "topology": topology, "routing_mode": routing_mode}
        clauses = [f"{column} = :{column}" for column, value in filters.items() if value]
        sql = "SELECT * FROM benchmark_runs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY timestamp_utc DESC, rowid DESC LIMIT :limit"
        with self._session() as (conn, tables):
            if conn is None or "benchmark_runs" not in tables:
                return []
            rows = conn.execute(sql, {**filters, "limit": limit}).fetchall()
        return [_run_from_row(r, with_artifacts=False) for r in rows]

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._session() as (conn, tables):
            if conn is None or "benchmark_runs" not in tables:
                return None
            row = conn.execute(
                "SELECT * FROM benchmark_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        return _run_from_row(row, with_artifacts=True) if row else None

    # -- summary -------------------------------------------------------------- #

    def summary(self) -> dict[str, Any]:
        """Chart-ready aggregates over successful runs (failed runs are only counted)."""
        with self._session() as (conn, tables):
            rows = []
            if conn is not None and "benchmark_runs" in tables:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT domain, topology, routing_mode, status, duration_ms, "
                        "total_tokens, total_hops, accuracy_score, goal_achieved "
                        "FROM benchmark_runs"
                    )
                ]
        ok = [r for r in rows if r["status"] == "ok"]
        groups = self._group(ok, ("domain", "topology", "routing_mode"))
        by_topology = self._group(ok, ("topology", "routing_mode"))
        by_accuracy = sorted(
            (g for g in by_topology if g["avg_accuracy_score"] is not None),
            key=lambda g: (-g["avg_accuracy_score"], g["avg_tokens"] or 0),
        )
        by_cost = sorted(
            (g for g in by_topology if g["avg_tokens"] is not None), key=lambda g: g["avg_tokens"]
        )
        return {
            "total_runs": len(rows),
            "failed_runs": len(rows) - len(ok),
            "overall_avg_accuracy": _mean(
                [r["accuracy_score"] for r in ok if r["accuracy_score"] is not None]
            ),
            "groups": groups,
            "by_topology": by_topology,
            "hybrid_savings": self._hybrid_savings(ok),
            "best_topology_by_accuracy": _pick(by_accuracy[0]) if by_accuracy else None,
            "cheapest_topology": _pick(by_cost[0]) if by_cost else None,
        }

    @staticmethod
    def _group(rows: list[dict[str, Any]], keys: tuple[str, ...]) -> list[dict[str, Any]]:
        buckets: dict[tuple[Any, ...], list[dict[str, Any]]] = {}
        for row in rows:
            buckets.setdefault(tuple(row[k] for k in keys), []).append(row)
        return [
            dict(zip(keys, key))
            | {
                "runs": len(members),
                "avg_duration_ms": _mean(_column(members, "duration_ms")),
                "avg_tokens": _mean(_column(members, "total_tokens")),
                "avg_hops": _mean(_column(members, "total_hops")),
                "avg_accuracy_score": _mean(_column(members, "accuracy_score")),
                "goal_achieved_rate": _mean(_column(members, "goal_achieved")),
            }
            for key, members in sorted(buckets.items())
        ]

    @staticmethod
    def _hybrid_savings(rows: list[dict[str, Any]]) -> dict[str, Any]:
        """Token reduction of deterministic vs. llm routing for star and tree.

        Compared per domain, and only for domains that ran both modes, so a
        sweep that skipped one mode somewhere cannot skew the figure.
        ``savings_pct = (llm_tokens - deterministic_tokens) / llm_tokens * 100``.
        """
        tokens: dict[tuple[str, str, str], list[float]] = {}
        for r in rows:
            if r["topology"] in HYBRID_TOPOLOGIES and r["total_tokens"] is not None:
                key = (r["topology"], r["domain"], r["routing_mode"])
                tokens.setdefault(key, []).append(r["total_tokens"])

        def savings(llm: float, deterministic: float) -> float | None:
            return round((llm - deterministic) / llm * 100, 2) if llm else None

        per_topology: dict[str, Any] = {}
        all_llm: list[float] = []
        all_det: list[float] = []
        for topology in HYBRID_TOPOLOGIES:
            domains = sorted({d for t, d, _ in tokens if t == topology})
            pairs = [
                (statistics.fmean(tokens[(topology, d, "llm")]),
                 statistics.fmean(tokens[(topology, d, "deterministic")]))
                for d in domains
                if (topology, d, "llm") in tokens and (topology, d, "deterministic") in tokens
            ]
            if not pairs:
                per_topology[topology] = None
                continue
            llm_avg = statistics.fmean(p[0] for p in pairs)
            det_avg = statistics.fmean(p[1] for p in pairs)
            all_llm += [p[0] for p in pairs]
            all_det += [p[1] for p in pairs]
            per_topology[topology] = {
                "domains_compared": len(pairs),
                "llm_avg_tokens": round(llm_avg, 2),
                "deterministic_avg_tokens": round(det_avg, 2),
                "savings_pct": savings(llm_avg, det_avg),
            }
        overall = None
        if all_llm:
            overall = savings(statistics.fmean(all_llm), statistics.fmean(all_det))
        return {"overall_pct": overall, "by_topology": per_topology}

    # -- replay --------------------------------------------------------------- #

    def replay(self, run_id: str) -> dict[str, Any] | None:
        """Run metadata plus its agent.act spans as an ordered hop timeline."""
        run = self.get_run(run_id)
        if run is None:
            return None
        with self._session() as (conn, tables):
            spans: list[dict[str, Any]] = []
            tool_spans: list[dict[str, Any]] = []
            if conn is not None and "spans" in tables:
                spans = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM spans WHERE json_extract(attributes_json, '$.run_id') = ? "
                        "AND name IN ('topology.run', 'agent.act') ORDER BY start_time_ns",
                        (run_id,),
                    )
                ]
                trace_ids = sorted({s["trace_id"] for s in spans})
                if trace_ids:
                    marks = ",".join("?" * len(trace_ids))
                    tool_spans = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT * FROM spans WHERE name = 'tool.call' "
                            f"AND trace_id IN ({marks}) ORDER BY start_time_ns",
                            trace_ids,
                        )
                    ]

        root = next((s for s in spans if s["name"] == "topology.run"), None)
        acts = [s for s in spans if s["name"] == "agent.act"]
        origin = root["start_time_ns"] if root else (acts[0]["start_time_ns"] if acts else 0)
        tools_by_parent: dict[str, list[dict[str, Any]]] = {}
        for span in tool_spans:
            attrs = _parse_json(span["attributes_json"])
            tools_by_parent.setdefault(span["parent_span_id"], []).append(
                {
                    "tool_name": attrs.get("tool_name"),
                    "ok": attrs.get("ok"),
                    "args_preview": attrs.get("args_preview"),
                    "output_preview": attrs.get("output_preview"),
                    "duration_ms": span["duration_ms"],
                }
            )

        timeline = []
        nodes: dict[str, str] = {SYSTEM_NODE: "system"}
        edges: dict[tuple[str, str], int] = {}
        for index, span in enumerate(acts, start=1):
            attrs = _parse_json(span["attributes_json"])
            receiver = attrs.get("agent_id", "?")
            senders = _senders(str(attrs.get("sender_id", "")))
            for name in [*senders, receiver]:
                nodes.setdefault(name, "shared_memory" if name in _SHARED_MEMORY_NODES else "agent")
            for sender in senders:
                edges[(sender, receiver)] = edges.get((sender, receiver), 0) + 1
            prompt, completion = attrs.get("prompt_tokens"), attrs.get("completion_tokens")
            timeline.append(
                {
                    "step_index": index,
                    "span_id": span["span_id"],
                    "sender_id": ",".join(senders),
                    "senders": senders,
                    "receiver_id": receiver,
                    "status": span["status_code"],
                    "adapter_type": attrs.get("adapter_type"),
                    "model": attrs.get("model"),
                    "duration_ms": span["duration_ms"],
                    "prompt_tokens": prompt,
                    "completion_tokens": completion,
                    "tokens": (prompt or 0) + (completion or 0),
                    "input_preview": attrs.get("input_preview", ""),
                    "output_preview": attrs.get("output_preview", ""),
                    "timestamp_offset_ms": round((span["start_time_ns"] - origin) / 1e6, 3),
                    "tool_calls": tools_by_parent.get(span["span_id"], []),
                }
            )
        return {
            "run": run,
            "nodes": [{"id": node, "kind": kind} for node, kind in nodes.items()],
            "edges": [
                {"source": s, "target": t, "count": n} for (s, t), n in edges.items()
            ],
            "timeline": timeline,
            "total_hops": len(timeline),
        }


def _pick(group: dict[str, Any]) -> dict[str, Any]:
    return {
        k: group[k]
        for k in ("topology", "routing_mode", "avg_accuracy_score", "avg_tokens", "runs")
    }
