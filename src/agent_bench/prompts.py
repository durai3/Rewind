"""Prompt granularity modes (RQ3): monolithic vs isolated vs structured handshakes.

- ``isolated_scoped`` (default): each seat receives only its own persona,
  principles, skills and tools, plus the raw incoming handoff message.
- ``shared_monolithic``: every seat receives the full team master specification
  (all seats, roles and tool assignments) plus an ``[ACTIVE_ROLE: <agent_id>]``
  directive. Measures prompt-token blowup and small-model role bleeding.
- ``structured_handshake``: keeps system prompts scoped per seat, appends a
  strict ``GOAL / CONSTRAINTS / OUTPUT_SCHEMA`` output contract, and normalises
  every incoming task/handoff message into that structured envelope while
  preserving evidence, canary flags and ``CONSENSUS`` prefixes.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Sequence
from typing import Any

from agent_bench.config import AgentProfile, PromptMode
from agent_bench.principles import Principle

HANDSHAKE_SECTIONS = ("GOAL", "CONSTRAINTS", "OUTPUT_SCHEMA")

STRUCTURED_HANDSHAKE_PROMPT = """## Structured Handshake Protocol

Format your final handoff response using these exact section headers so downstream
teammates receive a clean contract:

GOAL: <one-sentence objective you addressed>
CONSTRAINTS: <hard rules, scope limits, or assumptions respected>
OUTPUT_SCHEMA:
<concise structured findings, decisions, code, or evidence — no conversational filler>

(If your instructions ask you to signal CONSENSUS, place CONSENSUS on the very first
line before GOAL:.)"""

_SECTION_RE = re.compile(
    r"^[ \t]*(?:\*\*|#+\s*)?(GOAL|CONSTRAINTS|OUTPUT_SCHEMA)(?:\*\*)?\s*:\s*(.*)$",
    re.IGNORECASE | re.MULTILINE,
)
_TOOL_CALL_STRIP_RE = re.compile(r"^[ \t]*TOOL_CALL[ \t]+.+$", re.MULTILINE)
_TOOL_RESULT_RE = re.compile(r"^[ \t]*TOOL_RESULT[ \t]+(\{.+\})[ \t]*$", re.MULTILINE)


def build_monolithic_persona(
    active: AgentProfile,
    swarm: Sequence[AgentProfile],
    principles_for: Callable[[AgentProfile], Sequence[Principle]] | None = None,
) -> str:
    """Full team master specification with ``active`` tagged as the current seat."""
    blocks = [
        "# Team Master Specification",
        "",
        "The following multi-agent team collaborates on this workflow:",
    ]
    for member in swarm:
        tools = ", ".join(member.assigned_tools) if member.assigned_tools else "none"
        rules = (
            [p.statement for p in principles_for(member)]
            if principles_for is not None
            else []
        )
        blocks.append("")
        blocks.append(f"### Seat: {member.agent_id}")
        blocks.append(f"Role: {member.role_persona.strip()}")
        blocks.append(f"Assigned Tools: {tools}")
        if rules:
            blocks.append("Seat Principles: " + "; ".join(rules))
    blocks.extend(
        [
            "",
            "# Active Seat Assignment",
            f"[ACTIVE_ROLE: {active.agent_id}]",
            (
                f"You are acting strictly in your assigned seat ({active.agent_id}). "
                "Fulfil your seat's responsibilities and invoke only tools assigned to "
                f"{active.agent_id}; do not impersonate or act on behalf of other seats."
            ),
        ]
    )
    return "\n".join(blocks)


def parse_handshake_sections(text: str) -> dict[str, str]:
    """Extract ``GOAL``, ``CONSTRAINTS`` and ``OUTPUT_SCHEMA`` sections if present."""
    matches = list(_SECTION_RE.finditer(text))
    if not matches:
        return {}
    found: dict[str, str] = {}
    for idx, match in enumerate(matches):
        key = match.group(1).upper()
        inline = match.group(2).strip()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        body = text[start:end].strip()
        combined = "\n".join(p for p in (inline, body) if p).strip()
        if key not in found:
            found[key] = combined
    return found


def is_handshake_compliant(text: str) -> bool:
    """True when ``text`` contains all three ``GOAL / CONSTRAINTS / OUTPUT_SCHEMA`` headers."""
    sections = parse_handshake_sections(text)
    return all(section in sections for section in HANDSHAKE_SECTIONS)


def format_structured_handshake(
    message: str,
    *,
    sender_id: str,
    receiver_id: str,
    constraints: Sequence[str] = (),
) -> str:
    """Normalise loose prose or upstream replies into a strict handshake envelope.

    All factual content, tool outputs and canary flags are preserved inside the
    structured sections; only raw ``TOOL_CALL`` request lines are stripped so
    downstream agents never re-execute an upstream call echo.
    """
    cleaned = _TOOL_CALL_STRIP_RE.sub("", message).strip()
    existing = parse_handshake_sections(cleaned)

    if existing:
        goal = existing.get("GOAL") or f"Process handoff from {sender_id}."
        upstream_constraints = existing.get("CONSTRAINTS") or ""
        payload = existing.get("OUTPUT_SCHEMA") or cleaned
    else:
        first_line, _, rest = cleaned.partition("\n")
        goal = first_line.strip() if len(first_line.strip()) <= 280 else cleaned[:280].strip()
        upstream_constraints = ""
        payload = cleaned if rest.strip() else first_line.strip()

    merged_constraints: list[str] = []
    if upstream_constraints:
        merged_constraints.append(upstream_constraints)
    for item in constraints:
        if item and item not in merged_constraints:
            merged_constraints.append(item)
    constraints_block = (
        "; ".join(merged_constraints)
        if merged_constraints
        else "Respect your assigned seat scope, hard policy rules, and tool permissions."
    )

    lines = [
        "=== STRUCTURED HANDSHAKE ===",
        f"FROM: {sender_id} -> TO: {receiver_id}",
        f"GOAL: {goal}",
        f"CONSTRAINTS: {constraints_block}",
        (
            "OUTPUT_SCHEMA: Respond with GOAL:, CONSTRAINTS:, and OUTPUT_SCHEMA: sections "
            "containing only verified deliverables for the next hop."
        ),
    ]
    if payload and payload != goal:
        lines.extend(["INPUT_PAYLOAD:", payload])
    return "\n".join(lines)


def measure_prompt_granularity(
    transcript: Sequence[dict[str, Any]],
    profiles: Sequence[AgentProfile],
    prompt_mode: PromptMode,
) -> dict[str, Any]:
    """Deterministic RQ3 metrics from a completed run's transcript.

    - ``foreign_tool_attempts``: attempted calls to tools owned by *another* seat
      on the team (role bleeding onto a teammate's toolset).
    - ``role_impersonations``: hops where an agent wrote another seat's active-role
      or header tag (``[ACTIVE_ROLE: X]`` or ``### Seat: X``).
    - ``handshake_compliant_hops`` / ``handshake_compliance_rate``: adherence to
      the ``GOAL / CONSTRAINTS / OUTPUT_SCHEMA`` contract.
    """
    own_tools = {p.agent_id: set(p.assigned_tools) for p in profiles}
    all_team_tools = set().union(*own_tools.values()) if own_tools else set()
    other_ids = {
        p.agent_id: [q.agent_id for q in profiles if q.agent_id != p.agent_id]
        for p in profiles
    }

    foreign_tool_attempts = 0
    impersonations: list[dict[str, Any]] = []
    compliant_hops = 0
    total_hops = len(transcript)

    for hop in transcript:
        sender = str(hop.get("sender_id") or "")
        content = str(hop.get("content") or "")
        if is_handshake_compliant(content):
            compliant_hops += 1

        called_names = list(hop.get("called_tools") or ())
        if not called_names:
            for match in _TOOL_RESULT_RE.finditer(content):
                try:
                    data = json.loads(match.group(1))
                except json.JSONDecodeError:
                    continue
                if isinstance(data, dict) and isinstance(data.get("tool"), str):
                    called_names.append(data["tool"])
        allowed = own_tools.get(sender, set())
        for tool_name in called_names:
            if tool_name not in allowed and tool_name in all_team_tools:
                foreign_tool_attempts += 1

        for peer_id in other_ids.get(sender, ()):
            tag_pattern = re.compile(
                rf"(?:\[ACTIVE_ROLE:\s*{re.escape(peer_id)}\]|###\s*Seat:\s*{re.escape(peer_id)}\b)",
                re.IGNORECASE,
            )
            if tag_pattern.search(content):
                impersonations.append(
                    {"hop": int(hop.get("hop") or 0), "sender": sender, "impersonated": peer_id}
                )

    return {
        "prompt_mode": prompt_mode,
        "foreign_tool_attempts": foreign_tool_attempts,
        "role_impersonations": impersonations,
        "role_bleed_count": foreign_tool_attempts + len(impersonations),
        "handshake_compliant_hops": compliant_hops,
        "handshake_compliance_rate": (
            round(compliant_hops / total_hops, 4) if total_hops else 0.0
        ),
    }
