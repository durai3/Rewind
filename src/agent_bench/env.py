"""Load ``KEY=VALUE`` lines from a ``.env`` file into ``os.environ``.

Secrets such as ``GEMINI_API_KEY`` live in ``.env`` (git-ignored; see
``.env.example``), never in a run profile. Supported syntax is the common
subset: blank lines and ``#`` comments, an optional ``export`` prefix, single-
or double-quoted values (double quotes understand ``\\n``, ``\\t``, ``\\"`` and
``\\\\``), and ``#`` comments after an unquoted value when preceded by a space.
Variables already set in the environment win unless ``override=True``, so a
shell ``export`` always beats the file.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")
_ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}


def _unquote(raw: str) -> str:
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1]
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m.group(1), m.group(0)), raw[1:-1])
    comment = re.search(r"\s#", raw)
    return (raw[: comment.start()] if comment else raw).strip()


def parse_env(text: str) -> dict[str, str]:
    """The variables defined in ``text``; malformed lines are skipped."""
    values: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _LINE.match(line)
        if match:
            values[match.group(1)] = _unquote(match.group(2))
    return values


def load_env_file(path: str | Path = ".env", *, override: bool = False) -> dict[str, str]:
    """Apply ``path`` to ``os.environ`` and return the variables it set.

    A missing file is not an error (it returns ``{}``), so callers can load
    ``.env`` unconditionally. Empty values are skipped, so a placeholder line
    such as ``GEMINI_API_KEY=`` in a fresh copy of ``.env.example`` never
    masks a key exported in the shell.
    """
    path = Path(path)
    if not path.is_file():
        return {}
    applied: dict[str, str] = {}
    for key, value in parse_env(path.read_text(encoding="utf-8")).items():
        if value == "" or (key in os.environ and not override):
            continue
        os.environ[key] = value
        applied[key] = value
    return applied
