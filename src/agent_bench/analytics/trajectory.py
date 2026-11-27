"""Trajectory analysis: how a swarm reached its outcome, not just whether it did.

For one ``run_id`` the analyzer replays the ordered ``agent.act`` spans (plus
their ``tool.call`` children) and the run's ``benchmark_runs`` row, then:

- flags **redundant hops**: an agent emitting output near-identical to one of
  its earlier outputs (``repetition``), or two agents bouncing near-identical
  messages back and forth over the same edge (``ping_pong``);
- flags **wasted hops**: ``agent.act`` spans that ended in ERROR or produced
  no output;
- scores ``trajectory_efficiency_score = useful_hops / total_hops`` and
  ``redundancy_rate = redundant_hops / total_hops`` (both fractions in [0, 1]);
- attributes failed or low-accuracy runs to ``AgentError``,
  ``CoordinationError`` or ``EnvironmentError`` with the evidence behind it.

Similarity is measured on the stored previews (first 256 characters), so two
outputs sharing that prefix count as near-identical. Hops whose output starts
with the consensus marker are exempt from repetition checks: restating an
agreed answer is how mesh, blackboard and debate signal convergence.

The database is opened read-only and never created.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

ErrorCategory = Literal["AgentError", "CoordinationError", "EnvironmentError"]
LoopKind = Literal["repetition", "ping_pong"]

# Checked in this order; the first category with evidence is the primary one.
_CATEGORY_ORDER: tuple[ErrorCategory, ...] = ("EnvironmentError", "CoordinationError", "AgentError")
_CONSENSUS_MARKER = "consensus"
_PSEUDO_SENDERS = {"USER", "SYSTEM", "blackboard", "*"}
_CONSENSUS_TOPOLOGIES = ("mesh", "blackboard", "debate")
_ENVIRONMENT_PATTERN = re.compile(
    r"timed? ?out|timeout|traceback|exception|connection (refused|reset|error)|"
    r"connecterror|oserror|subprocess|sandbox",
    re.IGNORECASE,
)
_BAD_TOOL_CALL_PATTERN = re.compile(
    r"not available to|unknown tool|invalid (args|arguments|json)|missing required", re.IGNORECASE
)
_WHITESPACE = re.compile(r"\s+")


class DetectedLoop(BaseModel):
    kind: LoopKind
    agents: list[str]
    step_indices: list[int]
    similarity: float = Field(ge=0.0, le=1.0)


class ErrorAttribution(BaseModel):
    category: ErrorCategory
    evidence: list[str]
    secondary_categories: list[ErrorCategory] = Field(default_factory=list)


class TrajectoryReport(BaseModel):
    run_id: str
    trajectory_efficiency_score: float = Field(ge=0.0, le=1.0)
    redundancy_rate: float = Field(ge=0.0, le=1.0)
    detected_loops: list[DetectedLoop] = Field(default_factory=list)
    error_attribution: ErrorAttribution | None = None
    diagnostic_notes: list[str] = Field(default_factory=list)


def _normalise(text: str | None) -> str:
    return _WHITESPACE.sub(" ", (text or "").strip().lower())


def _similarity(a: str, b: str) -> float:
    matcher = SequenceMatcher(None, a, b, autojunk=False)
    return matcher.ratio() if matcher.quick_ratio() >= 0.5 else 0.0


def _attrs(text: str | None) -> dict[str, Any]:
    try:
        value = json.loads(text or "{}")
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


class _Hop(BaseModel):
    step_index: int
    span_id: str
    agent_id: str
    senders: list[str]
    status: str
    output: str
    tokens: int
    tool_calls: list[dict[str, Any]]

    @property
    def edge_sender(self) -> str | None:
        """The single real agent this hop came from, if there is exactly one."""
        real = [s for s in self.senders if s not in _PSEUDO_SENDERS]
        return real[0] if len(self.senders) == 1 and real else None


class TrajectoryAnalyzer:
    def __init__(
        self,
        db_path: str | Path,
        *,
        similarity_threshold: float = 0.9,
        accuracy_threshold: float = 0.8,
        bottleneck_share: float = 0.6,
    ) -> None:
        if not 0.0 < similarity_threshold <= 1.0:
            raise ValueError("similarity_threshold must be in (0, 1]")
        self.db_path = Path(db_path)
        self.similarity_threshold = similarity_threshold
        self.accuracy_threshold = accuracy_threshold
        self.bottleneck_share = bottleneck_share

    # -- data access ---------------------------------------------------------- #

    @contextmanager
    def _session(self) -> Iterator[tuple[sqlite3.Connection, set[str]]]:
        if not self.db_path.is_file():
            raise FileNotFoundError(f"No telemetry database at {self.db_path}")
        uri = f"{self.db_path.resolve().as_uri()}?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            listing = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            yield conn, {row[0] for row in listing}

    def run_ids(self) -> list[str]:
        """Every run in ``benchmark_runs`` (or, without it, every ``topology.run``)."""
        if not self.db_path.is_file():
            return []
        with self._session() as (conn, tables):
            if "benchmark_runs" in tables:
                rows = conn.execute("SELECT run_id FROM benchmark_runs ORDER BY timestamp_utc, rowid")
            elif "spans" in tables:
                rows = conn.execute(
                    "SELECT json_extract(attributes_json, '$.run_id') FROM spans "
                    "WHERE name = 'topology.run' ORDER BY start_time_ns"
                )
            else:
                return []
            return [r[0] for r in rows if r[0]]

    def _load(self, run_id: str) -> tuple[dict[str, Any] | None, list[_Hop]]:
        with self._session() as (conn, tables):
            run = None
            if "benchmark_runs" in tables:
                row = conn.execute(
                    "SELECT * FROM benchmark_runs WHERE run_id = ?", (run_id,)
                ).fetchone()
                run = dict(row) if row else None
            acts: list[sqlite3.Row] = []
            tools: dict[str, list[dict[str, Any]]] = {}
            if "spans" in tables:
                acts = conn.execute(
                    "SELECT * FROM spans WHERE name = 'agent.act' "
                    "AND json_extract(attributes_json, '$.run_id') = ? ORDER BY start_time_ns",
                    (run_id,),
                ).fetchall()
                trace_ids = sorted({a["trace_id"] for a in acts})
                if trace_ids:
                    marks = ",".join("?" * len(trace_ids))
                    for span in conn.execute(
                        f"SELECT * FROM spans WHERE name = 'tool.call' AND trace_id IN ({marks}) "
                        "ORDER BY start_time_ns",
                        trace_ids,
                    ):
                        attrs = _attrs(span["attributes_json"])
                        tools.setdefault(span["parent_span_id"], []).append(
                            {
                                "tool_name": attrs.get("tool_name"),
                                "ok": attrs.get("ok"),
                                "status": span["status_code"],
                                "output_preview": attrs.get("output_preview") or "",
                            }
                        )
        if run is None and not acts:
            raise LookupError(f"Run '{run_id}' not found in {self.db_path}")
        hops = []
        for index, span in enumerate(acts, start=1):
            attrs = _attrs(span["attributes_json"])
            senders = [s.strip() for s in str(attrs.get("sender_id", "")).split(",") if s.strip()]
            hops.append(
                _Hop(
                    step_index=index,
                    span_id=span["span_id"],
                    agent_id=str(attrs.get("agent_id", "?")),
                    senders=senders or ["SYSTEM"],
                    status=span["status_code"],
                    output=_normalise(attrs.get("output_preview")),
                    tokens=int(attrs.get("prompt_tokens") or 0)
                    + int(attrs.get("completion_tokens") or 0),
                    tool_calls=tools.get(span["span_id"], []),
                )
            )
        return run, hops

    # -- analysis ------------------------------------------------------------- #

    def analyze(self, run_id: str) -> TrajectoryReport:
        run, hops = self._load(run_id)
        notes: list[str] = []
        total = len(hops)
        wasted = {h.step_index for h in hops if h.status == "ERROR" or not h.output}
        loops, redundant = self._detect_loops(hops, wasted)

        if total:
            efficiency = (total - len(redundant) - len(wasted)) / total
            redundancy = len(redundant) / total
            notes.append(
                f"{total} hop(s): {len(redundant)} redundant, {len(wasted)} wasted "
                f"(error or empty output)."
            )
        else:
            efficiency, redundancy = 0.0, 0.0
            notes.append("No agent.act spans recorded for this run; trajectory is empty.")
        if run and run.get("total_hops") is not None and run["total_hops"] != total:
            notes.append(
                f"benchmark_runs reports {run['total_hops']} hop(s) but {total} agent.act "
                "span(s) were found; telemetry may be incomplete."
            )
        for loop in loops:
            notes.append(
                f"{loop.kind} loop involving {', '.join(loop.agents)} at steps "
                f"{loop.step_indices} (similarity >= {loop.similarity:.2f})."
            )
        bottleneck = self._bottleneck(hops)
        if bottleneck:
            notes.append(bottleneck)

        attribution = None
        if self._needs_attribution(run, hops):
            attribution = self._attribute(run, hops, loops, wasted, bottleneck)
            notes.append(
                f"Primary failure category: {attribution.category}"
                + (f" (also: {', '.join(attribution.secondary_categories)})"
                   if attribution.secondary_categories else "")
                + "."
            )

        return TrajectoryReport(
            run_id=run_id,
            trajectory_efficiency_score=round(max(0.0, min(1.0, efficiency)), 4),
            redundancy_rate=round(redundancy, 4),
            detected_loops=loops,
            error_attribution=attribution,
            diagnostic_notes=notes,
        )

    def _detect_loops(
        self, hops: list[_Hop], wasted: set[int]
    ) -> tuple[list[DetectedLoop], set[int]]:
        """Mark each hop that repeats an earlier output of the same agent.

        A repeat is a ``ping_pong`` when the hop came from a single peer that,
        since the earlier output, itself received a message from this agent:
        A -> B -> A with A saying the same thing again. Otherwise it is a
        ``repetition``. Ping-pong matches win over plain repetitions.
        """
        groups: dict[tuple[LoopKind, tuple[str, ...]], DetectedLoop] = {}
        redundant: set[int] = set()
        for i, hop in enumerate(hops):
            if hop.step_index in wasted or hop.output.startswith(_CONSENSUS_MARKER):
                continue
            peer = hop.edge_sender
            matches = []  # (earlier index, similarity, reverse-direction hop steps)
            for j in range(i):
                earlier = hops[j]
                if earlier.agent_id != hop.agent_id or earlier.step_index in wasted:
                    continue
                score = _similarity(earlier.output, hop.output)
                if score < self.similarity_threshold:
                    continue
                bounces = {
                    h.step_index for h in hops[j + 1 : i]
                    if peer is not None and h.agent_id == peer and h.edge_sender == hop.agent_id
                }
                matches.append((j, score, bounces))
            if not matches:
                continue
            ping_pongs = [m for m in matches if m[2]]
            j, score, bounces = ping_pongs[-1] if ping_pongs else matches[0]
            kind: LoopKind = "ping_pong" if bounces else "repetition"
            agents = tuple(sorted({hop.agent_id, str(peer)})) if bounces else (hop.agent_id,)
            loop = groups.setdefault(
                (kind, agents),
                DetectedLoop(kind=kind, agents=list(agents), step_indices=[], similarity=1.0),
            )
            steps = {hops[j].step_index, hop.step_index} | bounces
            loop.step_indices = sorted(set(loop.step_indices) | steps)
            loop.similarity = round(min(loop.similarity, score), 4)
            redundant.add(hop.step_index)
        return list(groups.values()), redundant

    def _bottleneck(self, hops: list[_Hop]) -> str | None:
        agents = {h.agent_id for h in hops}
        total_tokens = sum(h.tokens for h in hops)
        if len(agents) < 3 or not total_tokens:
            return None
        for agent in sorted(agents):
            share = sum(h.tokens for h in hops if h.agent_id == agent) / total_tokens
            if share > self.bottleneck_share:
                return (
                    f"Topology bottleneck: {agent} consumed {share:.0%} of the run's tokens "
                    f"across {sum(h.agent_id == agent for h in hops)} of {len(hops)} hops."
                )
        return None

    def _needs_attribution(self, run: dict[str, Any] | None, hops: list[_Hop]) -> bool:
        if run is None:
            return any(h.status == "ERROR" for h in hops)
        if run.get("status") != "ok":
            return True
        accuracy = run.get("accuracy_score")
        if accuracy is None:
            return not run.get("goal_achieved")
        return accuracy < self.accuracy_threshold

    def _attribute(
        self,
        run: dict[str, Any] | None,
        hops: list[_Hop],
        loops: list[DetectedLoop],
        wasted: set[int],
        bottleneck: str | None,
    ) -> ErrorAttribution:
        evidence: dict[ErrorCategory, list[str]] = {c: [] for c in _CATEGORY_ORDER}
        run = run or {}
        error = str(run.get("error") or "")

        # EnvironmentError: the run, sandbox or a tool broke underneath the agents.
        if error and _ENVIRONMENT_PATTERN.search(error):
            evidence["EnvironmentError"].append(f"Run aborted by an environment fault: {error}")
        broken_tools = [
            t for h in hops for t in h.tool_calls
            if not t["ok"] and _ENVIRONMENT_PATTERN.search(t["output_preview"])
        ]
        if broken_tools:
            names = sorted({str(t["tool_name"]) for t in broken_tools})
            evidence["EnvironmentError"].append(
                f"{len(broken_tools)} tool call(s) failed with a timeout or exception: {names}"
            )

        # CoordinationError: the topology, not any one agent, kept the swarm from finishing.
        if run.get("budget_exceeded"):
            evidence["CoordinationError"].append("Session token budget exceeded.")
        if run.get("converged") == 0 and run.get("topology") in _CONSENSUS_TOPOLOGIES:
            evidence["CoordinationError"].append(
                f"{run['topology']} topology ended without consensus."
            )
        ping_pongs = [loop for loop in loops if loop.kind == "ping_pong"]
        if ping_pongs:
            evidence["CoordinationError"].append(
                "Agents bounced near-identical messages back and forth: "
                + "; ".join(" <-> ".join(loop.agents) for loop in ping_pongs)
            )
        if bottleneck:
            evidence["CoordinationError"].append(bottleneck)

        # AgentError: an agent looped, failed, or produced unusable output.
        repetitions = [loop for loop in loops if loop.kind == "repetition"]
        if repetitions:
            evidence["AgentError"].append(
                "Agent(s) repeated near-identical output: "
                + ", ".join(sorted({a for loop in repetitions for a in loop.agents}))
            )
        failed_hops = sorted(wasted)
        if failed_hops:
            evidence["AgentError"].append(
                f"Agent hop(s) {failed_hops} ended in error or produced no output."
            )
        bad_calls = [
            t for h in hops for t in h.tool_calls
            if not t["ok"] and _BAD_TOOL_CALL_PATTERN.search(t["output_preview"])
        ]
        if bad_calls:
            evidence["AgentError"].append(
                f"{len(bad_calls)} tool call(s) rejected as invalid or out of the agent's scope."
            )
        if error and not evidence["EnvironmentError"]:
            evidence["AgentError"].append(f"Run failed: {error}")
        if not any(evidence.values()):
            accuracy = run.get("accuracy_score")
            evidence["AgentError"].append(
                "Low sandbox-graded accuracy"
                + (f" ({accuracy:.2f})" if isinstance(accuracy, int | float) else "")
                + " with no coordination or environment fault: the agents' output was wrong."
            )

        found = [c for c in _CATEGORY_ORDER if evidence[c]]
        return ErrorAttribution(
            category=found[0],
            evidence=[e for c in found for e in evidence[c]],
            secondary_categories=found[1:],
        )


def analyze_all_runs(db_path: str | Path, **options: Any) -> list[TrajectoryReport]:
    """One report per run in the database; empty if the file or tables are missing."""
    analyzer = TrajectoryAnalyzer(db_path, **options)
    return [analyzer.analyze(run_id) for run_id in analyzer.run_ids()]


__all__ = [
    "DetectedLoop",
    "ErrorAttribution",
    "ErrorCategory",
    "TrajectoryAnalyzer",
    "TrajectoryReport",
    "analyze_all_runs",
]
