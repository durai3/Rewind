"""Resilient tool-call extraction from free-form LLM replies.

Real models, small local ones especially, rarely emit a clean
``TOOL_CALL {...}`` line. They wrap the JSON in Markdown fences, surround it
with conversational filler, return several calls as a JSON array, or produce
Python-style dicts with single quotes and trailing commas. ``extract_tool_calls``
accepts all of these:

    {"tool": "scan_endpoints", "args": {}}
    ```json\\n[{"tool": "a", "args": {}}, {"tool": "b", "args": {"x": 1}}]\\n```
    Sure! Let me check: {"tool": "get_market_snapshot", "args": {}} Hope this helps.
    {"name": "place_limit_order", "parameters": {"side": "buy"}}   # Llama 3.1 style

An object counts as a tool call only when its keys are exactly a name key
(``tool``, or ``name`` together with an arguments key) plus an optional
arguments key (``args``, ``arguments`` or ``parameters``; a JSON-encoded string
is decoded) and an optional ``"type": "function"``. Anything else, such as a
``TOOL_RESULT`` payload with ``ok``/``output`` keys echoed back by the model, is
ignored. Lists and ``{"tool_calls": [...]}`` wrappers are searched one level deep.

Extraction never raises: malformed input yields ``[]``.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from typing import Any

from pydantic import BaseModel, Field

MAX_SCAN_CHARS = 200_000
MAX_CANDIDATE_CHARS = 20_000
# Total characters the bracket matcher may visit per reply. Ordinary replies use
# a tiny fraction; it stops pathological input (thousands of unmatched
# brackets) from turning the scan quadratic.
SCAN_STEP_BUDGET = 1_000_000
MAX_LITERAL_CHARS = 5_000
_PYTHON_MARKERS = ("'", "True", "False", "None")

_NAME_KEYS = ("tool", "name")
_ARGS_KEYS = ("args", "arguments", "parameters")
_WRAPPER_KEYS = ("tool_calls", "calls")
_TRAILING_COMMA = re.compile(r",\s*([}\]])")


class ToolCall(BaseModel):
    tool: str = Field(min_length=1)
    args: dict[str, Any] = Field(default_factory=dict)


def extract_tool_calls(text: str) -> list[ToolCall]:
    """Every tool call in ``text``, in order of appearance; ``[]`` if there are none."""
    return [call for _, call in locate_tool_calls(text)]


def locate_tool_calls(text: str) -> list[tuple[int, ToolCall]]:
    """Like ``extract_tool_calls``, paired with each call's character offset in ``text``."""
    try:
        if not isinstance(text, str):
            return []
        found = []
        for offset, value in _json_values(text[:MAX_SCAN_CHARS]):
            found += [(offset, call) for call in _calls_in(value)]
        return found
    except Exception:  # noqa: BLE001 - a parser bug must never crash the agent loop
        return []


def parse_tool_call(value: Any) -> ToolCall | None:
    """``value`` as a ToolCall if it has exactly the tool-call shape, else None."""
    if not isinstance(value, dict):
        return None
    keys = set(value)
    if value.get("type", "function") != "function":
        return None
    keys.discard("type")
    names = [k for k in _NAME_KEYS if k in keys]
    arg_keys = [k for k in _ARGS_KEYS if k in keys]
    if len(names) != 1 or len(arg_keys) > 1 or keys - {*names, *arg_keys}:
        return None
    if names == ["name"] and not arg_keys:
        return None  # a bare {"name": ...} is far more often data than a call
    tool = value[names[0]]
    args = value[arg_keys[0]] if arg_keys else {}
    if isinstance(args, str):  # OpenAI-style JSON-encoded arguments
        args = _loads(args) if args.strip() else {}  # undecodable -> None -> rejected below
    elif args is None:
        args = {}
    if not isinstance(tool, str) or not tool.strip() or not isinstance(args, dict):
        return None
    return ToolCall(tool=tool.strip(), args=args)


def _calls_in(value: Any) -> list[ToolCall]:
    call = parse_tool_call(value)
    if call is not None:
        return [call]
    items: Any = None
    if isinstance(value, list):
        items = value
    elif isinstance(value, dict) and len(value) == 1:
        items = next((value[k] for k in _WRAPPER_KEYS if k in value), None)
    if not isinstance(items, list):
        return []
    return [c for c in map(parse_tool_call, items) if c is not None]


def _json_values(text: str) -> Iterator[tuple[int, Any]]:
    """Non-overlapping JSON (or Python-literal) objects and arrays found in ``text``."""
    budget = [SCAN_STEP_BUDGET]
    i = 0
    while budget[0] > 0:
        start = _next_opening(text, i)
        if start < 0:
            return
        end = _matching_close(text, start, budget)
        value = _loads(text[start : end + 1]) if end > start else None
        if value is None:
            i = start + 1
            continue
        yield start, value
        i = end + 1


def _next_opening(text: str, start: int) -> int:
    braces = [p for p in (text.find("{", start), text.find("[", start)) if p >= 0]
    return min(braces, default=-1)


def _matching_close(text: str, start: int, budget: list[int]) -> int:
    """Index of the bracket closing ``text[start]``, skipping quoted strings; -1 if none.

    ``budget[0]`` is decremented by the number of characters visited.
    """
    stack = []
    quote = None
    escaped = False
    limit = min(len(text), start + MAX_CANDIDATE_CHARS, start + max(budget[0], 0))
    i = start
    try:
        for i in range(start, limit):
            ch = text[i]
            if quote:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == quote:
                    quote = None
            elif ch in "\"'":
                quote = ch
            elif ch in "{[":
                stack.append("}" if ch == "{" else "]")
            elif ch in "}]":
                if not stack or stack.pop() != ch:
                    return -1
                if not stack:
                    return i
        return -1
    finally:
        budget[0] -= i - start + 1


def object_at(text: str, start: int) -> tuple[int, Any] | None:
    """The JSON object or array opening at ``text[start]`` and the index of its closing
    bracket, even when it spans several lines; None if there is none there."""
    if start >= len(text) or text[start] not in "{[":
        return None
    end = _matching_close(text, start, [SCAN_STEP_BUDGET])
    if end <= start:
        return None
    value = _loads(text[start : end + 1])
    return None if value is None else (end, value)


def _loads(candidate: str) -> Any:
    """Strict JSON, then JSON without trailing commas, then JSON allowing raw control
    characters inside strings (models writing code often put real newlines in a
    string), then a (small) Python literal; None on failure."""
    for attempt in (candidate, _TRAILING_COMMA.sub(r"\1", candidate)):
        for strict in (True, False):
            try:
                return json.loads(attempt, strict=strict)
            except (ValueError, RecursionError):
                pass
    if len(candidate) > MAX_LITERAL_CHARS or not any(m in candidate for m in _PYTHON_MARKERS):
        return None
    try:
        value = ast.literal_eval(candidate)
    except (ValueError, SyntaxError, TypeError, MemoryError, RecursionError):
        return None
    return value if isinstance(value, (dict, list)) else None


__all__ = ["ToolCall", "extract_tool_calls", "locate_tool_calls", "object_at", "parse_tool_call"]
