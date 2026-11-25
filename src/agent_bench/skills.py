"""Modular Skill Pack loader.

A skill pack is a Markdown file in the skills directory; its file stem is the
skill name (``"recon_basic"`` -> ``skills/recon_basic.md``). Packs are read on
first use and cached for the lifetime of the registry.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

_SKILL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


class SkillRegistry:
    def __init__(self, skills_dir: str | Path = "skills") -> None:
        self.skills_dir = Path(skills_dir)
        self._cache: dict[str, str] = {}

    def available(self) -> list[str]:
        if not self.skills_dir.is_dir():
            return []
        return sorted(p.stem for p in self.skills_dir.glob("*.md"))

    def skill_path(self, name: str) -> Path:
        # Names map straight onto file paths, so reject anything that could
        # escape the skills directory.
        if not _SKILL_NAME.match(name):
            raise ValueError(
                f"Invalid skill name '{name}': use letters, digits, '_' or '-' only"
            )
        return self.skills_dir / f"{name}.md"

    def load(self, name: str) -> str:
        if name in self._cache:
            return self._cache[name]
        path = self.skill_path(name)
        if not path.is_file():
            raise FileNotFoundError(
                f"Skill pack '{name}' not found at {path.resolve()}. "
                f"Available skills: {self.available() or 'none'}"
            )
        content = path.read_text(encoding="utf-8").strip()
        self._cache[name] = content
        return content

    def clear_cache(self) -> None:
        self._cache.clear()

    def build_system_prompt(self, base_persona: str, skill_names: Iterable[str]) -> str:
        """Append each requested skill pack (deduplicated, in order) to the persona."""
        sections = [base_persona.strip()]
        for name in dict.fromkeys(skill_names):
            sections.append(f"## Skill: {name}\n\n{self.load(name)}")
        return "\n\n".join(sections)
