"""Modular Skill Pack loader, following the Agent Skills open standard.

A skill is a folder ``skills/<name>/SKILL.md`` (https://agentskills.io): YAML
frontmatter with a ``name`` and a ``description`` saying what the skill does
and when to use it, then the Markdown instructions. Names are lowercase
letters, digits and single hyphens, and must match the folder. Profiles may
refer to a skill with underscores (``owasp_asi01_injection`` resolves to
``owasp-asi01-injection/``), so profiles written before the migration keep
working. A legacy flat file ``skills/<name>.md`` is still read when no folder
exists.

Two ways to give an agent its skills (``FrameworkConfig.skill_mode``):

- ``eager``: every assigned skill's full body goes into the system prompt,
  paid on every call.
- ``progressive``: the prompt lists only each skill's name and description;
  the agent calls the ``load_skill`` tool to read a body when it needs one.
  This is the standard's progressive disclosure, and the ablation that
  measures what it saves.

Bodies are read on first use and cached for the lifetime of the registry.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict

SKILL_FILE = "SKILL.md"
LOAD_SKILL_TOOL = "load_skill"
MAX_DESCRIPTION_CHARS = 1024

_SKILL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]*$")
_SPEC_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_FRONTMATTER = re.compile(r"\A---[ \t]*\r?\n(.*?)\r?\n---[ \t]*(?:\r?\n|\Z)", re.DOTALL)


class SkillFormatError(ValueError):
    """A SKILL.md whose frontmatter is missing or breaks the specification."""


class SkillMeta(BaseModel):
    """What progressive disclosure shows before a skill is loaded."""

    model_config = ConfigDict(frozen=True)

    name: str
    description: str
    path: Path
    legacy: bool = False


def canonical_name(name: str) -> str:
    """The spec-form name for ``name``: lowercase, underscores become hyphens.

    Raises ValueError for anything that could escape the skills directory.
    """
    if not _SKILL_NAME.match(name):
        raise ValueError(f"Invalid skill name '{name}': use letters, digits, '_' or '-' only")
    return name.lower().replace("_", "-")


def split_frontmatter(text: str) -> tuple[dict[str, object], str]:
    """``(frontmatter, body)``; a file without frontmatter returns ``({}, text)``."""
    match = _FRONTMATTER.match(text)
    if not match:
        return {}, text.strip()
    try:
        data = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        raise SkillFormatError(f"invalid YAML frontmatter: {exc}") from exc
    if not isinstance(data, dict):
        raise SkillFormatError("frontmatter must be a YAML mapping")
    return data, text[match.end() :].strip()


def _first_paragraph(body: str) -> str:
    """The first prose paragraph after the ``# Title`` (legacy packs have no description)."""
    paragraph: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or not stripped:
            if paragraph:
                break
            continue
        paragraph.append(stripped)
    return " ".join(paragraph)


class SkillRegistry:
    def __init__(self, skills_dir: str | Path = "skills") -> None:
        self.skills_dir = Path(skills_dir)
        self._cache: dict[str, str] = {}
        self._meta: dict[str, SkillMeta] = {}

    def available(self) -> list[str]:
        """Canonical names of every skill folder and legacy pack.

        Index files such as ``CATALOG.md`` are not skills: legacy names must
        start with a lowercase letter or digit.
        """
        if not self.skills_dir.is_dir():
            return []
        names = {p.parent.name for p in self.skills_dir.glob(f"*/{SKILL_FILE}")}
        names |= {
            canonical_name(p.stem)
            for p in self.skills_dir.glob("*.md")
            if _SKILL_NAME.match(p.stem) and (p.stem[0].islower() or p.stem[0].isdigit())
        }
        return sorted(names)

    def skill_path(self, name: str) -> Path:
        """The file holding ``name``: its folder's SKILL.md, else the legacy ``<name>.md``."""
        folder = self.skills_dir / canonical_name(name) / SKILL_FILE
        if folder.is_file():
            return folder
        legacy = self.skills_dir / f"{name}.md"
        return legacy if legacy.is_file() else folder

    def _read(self, name: str) -> tuple[SkillMeta, str]:
        path = self.skill_path(name)
        if not path.is_file():
            raise FileNotFoundError(
                f"Skill pack '{name}' not found at {path.resolve()}. "
                f"Available skills: {self.available() or 'none'}"
            )
        frontmatter, body = split_frontmatter(path.read_text(encoding="utf-8"))
        legacy = path.name != SKILL_FILE
        if legacy:
            meta = SkillMeta(
                name=canonical_name(name),
                description=_first_paragraph(body) or name,
                path=path,
                legacy=True,
            )
            return meta, body
        return _validated_meta(frontmatter, path), body

    def load(self, name: str) -> str:
        """The skill's Markdown instructions, without frontmatter."""
        key = canonical_name(name)
        if key not in self._cache:
            self._meta[key], self._cache[key] = self._read(name)
        return self._cache[key]

    def meta(self, name: str) -> SkillMeta:
        self.load(name)
        return self._meta[canonical_name(name)]

    def clear_cache(self) -> None:
        self._cache.clear()
        self._meta.clear()

    def build_system_prompt(
        self, base_persona: str, skill_names: Iterable[str], *, mode: str = "eager"
    ) -> str:
        """The persona plus the requested skills (deduplicated, in order).

        ``eager`` appends each full body; ``progressive`` appends a catalogue
        of names and descriptions and the instruction to call ``load_skill``.
        """
        names = list(dict.fromkeys(skill_names))
        sections = [base_persona.strip()]
        if mode == "eager":
            sections += [f"## Skill: {name}\n\n{self.load(name)}" for name in names]
        elif mode == "progressive":
            if names:
                catalogue = "\n".join(
                    f"- {self.meta(n).name}: {self.meta(n).description}" for n in names
                )
                sections.append(
                    "## Skills\n\n"
                    f"Skills are step-by-step procedures. Call the {LOAD_SKILL_TOOL} tool with a "
                    "skill's name to read it before doing work it covers.\n\n" + catalogue
                )
        else:
            raise ValueError(f"Unknown skill mode '{mode}'; use 'eager' or 'progressive'")
        return "\n\n".join(sections)

    def make_loader(
        self,
        allowed: Iterable[str],
        *,
        on_load: Callable[[str, int], None] | None = None,
    ) -> Callable[[str], str]:
        """A ``load_skill(name)`` tool limited to the ``allowed`` skills.

        An agent can only open the skills it was assigned (least privilege),
        so a progressive run reads no more knowledge than the eager one.
        ``on_load(name, chars)`` is called after each successful load.
        """
        permitted = {canonical_name(n): n for n in allowed}

        def load_skill(name: str) -> str:
            """Read the full instructions of one of your skills by name."""
            try:
                key = canonical_name(name.strip())
            except ValueError:
                key = ""
            if key not in permitted:
                raise ValueError(f"unknown skill '{name}'; yours are {sorted(permitted)}")
            body = self.load(permitted[key])
            if on_load is not None:
                on_load(key, len(body))
            return body

        return load_skill


def _validated_meta(frontmatter: dict[str, object], path: Path) -> SkillMeta:
    name, description = frontmatter.get("name"), frontmatter.get("description")
    folder = path.parent.name
    if not isinstance(name, str) or not _SPEC_NAME.match(name) or len(name) > 64:
        raise SkillFormatError(
            f"{path}: frontmatter 'name' must be 1-64 lowercase letters, digits and "
            "single hyphens"
        )
    if name != folder:
        raise SkillFormatError(f"{path}: frontmatter name '{name}' must match folder '{folder}'")
    if not isinstance(description, str) or not description.strip():
        raise SkillFormatError(f"{path}: frontmatter needs a non-empty 'description'")
    if len(description) > MAX_DESCRIPTION_CHARS:
        raise SkillFormatError(f"{path}: description exceeds {MAX_DESCRIPTION_CHARS} characters")
    return SkillMeta(name=name, description=" ".join(description.split()), path=path)
