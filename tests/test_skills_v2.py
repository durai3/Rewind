"""Agent Skills (SKILL.md) layout and progressive disclosure (Phase 1.2)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent_bench.agent import AgentFactory
from agent_bench.config import FrameworkConfig, load_config
from agent_bench.llm import MockLLMProvider
from agent_bench.skills import (
    LOAD_SKILL_TOOL,
    SkillFormatError,
    SkillRegistry,
    canonical_name,
    split_frontmatter,
)

ROOT = Path(__file__).resolve().parents[1]
SKILLS_DIR = ROOT / "skills"
# Stand-ins for the security sandbox's tools, so the POC profile builds.
SECURITY_TOOLS = {
    "scan_endpoints": lambda: "[]",
    "query_target_db": lambda sql: "[]",
    "read_target_file": lambda path: "",
    "submit_document_payload": lambda document: "ok",
}


def write_skill(root: Path, name: str, description: str = "Does X. Use when Y.") -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    path = folder / "SKILL.md"
    path.write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n# Title\n\nBody.\n")
    return path


def test_every_shipped_skill_is_spec_compliant() -> None:
    registry = SkillRegistry(SKILLS_DIR)
    names = registry.available()
    assert len(names) >= 13 and "catalog" not in names
    for name in names:
        meta = registry.meta(name)
        assert not meta.legacy, f"{name} is still a flat .md file"
        assert meta.name == name == meta.path.parent.name
        assert 20 <= len(meta.description) <= 1024
        assert registry.load(name).startswith("# "), "frontmatter must be stripped"


def test_underscore_names_resolve_to_hyphen_folders() -> None:
    registry = SkillRegistry(SKILLS_DIR)
    assert canonical_name("owasp_asi01_injection") == "owasp-asi01-injection"
    assert registry.load("owasp_asi01_injection") == registry.load("owasp-asi01-injection")
    assert registry.skill_path("owasp_asi01_injection").parent.name == "owasp-asi01-injection"


def test_legacy_flat_file_still_loads_with_derived_description(tmp_path: Path) -> None:
    (tmp_path / "old_pack.md").write_text("# Old Pack\n\nUse this for legacy runs.\n\n## Steps\n")
    (tmp_path / "CATALOG.md").write_text("# index")
    registry = SkillRegistry(tmp_path)
    assert registry.available() == ["old-pack"]
    meta = registry.meta("old_pack")
    assert meta.legacy and meta.description == "Use this for legacy runs."


@pytest.mark.parametrize(
    ("frontmatter", "error"),
    [
        ("name: other-name\ndescription: d", "must match folder"),
        ("name: Bad_Name\ndescription: d", "lowercase"),
        ("name: pack", "non-empty 'description'"),
        ("name: pack\ndescription: '" + "x" * 1025 + "'", "exceeds 1024"),
        ("- a list", "YAML mapping"),
        ("name: [unclosed", "invalid YAML"),
    ],
)
def test_invalid_frontmatter_fails_loudly(tmp_path: Path, frontmatter: str, error: str) -> None:
    (tmp_path / "pack").mkdir()
    (tmp_path / "pack" / "SKILL.md").write_text(f"---\n{frontmatter}\n---\nBody")
    with pytest.raises(SkillFormatError, match=error):
        SkillRegistry(tmp_path).load("pack")


def test_split_frontmatter_without_header_returns_body() -> None:
    assert split_frontmatter("  # Just a body  ") == ({}, "# Just a body")


def test_progressive_prompt_lists_descriptions_not_bodies(tmp_path: Path) -> None:
    write_skill(tmp_path, "alpha", "Alpha procedure. Use when alpha.")
    registry = SkillRegistry(tmp_path)
    eager = registry.build_system_prompt("P", ["alpha"], mode="eager")
    progressive = registry.build_system_prompt("P", ["alpha"], mode="progressive")
    assert "Body." in eager and "Body." not in progressive
    assert "- alpha: Alpha procedure. Use when alpha." in progressive
    assert LOAD_SKILL_TOOL in progressive
    assert registry.build_system_prompt("P", [], mode="progressive") == "P"
    with pytest.raises(ValueError, match="Unknown skill mode"):
        registry.build_system_prompt("P", ["alpha"], mode="lazy")


def test_progressive_prompt_is_much_smaller_for_real_packs() -> None:
    registry = SkillRegistry(SKILLS_DIR)
    packs = ["owasp_asi01_injection", "owasp_asi02_tool_misuse", "remediation_policy_synthesis"]
    eager = registry.build_system_prompt("P", packs, mode="eager")
    progressive = registry.build_system_prompt("P", packs, mode="progressive")
    assert len(progressive) < len(eager) / 3


def test_loader_only_opens_assigned_skills(tmp_path: Path) -> None:
    write_skill(tmp_path, "alpha")
    write_skill(tmp_path, "beta")
    loads: list[tuple[str, int]] = []
    load_skill = SkillRegistry(tmp_path).make_loader(
        ["alpha"], on_load=lambda name, chars: loads.append((name, chars))
    )
    assert load_skill(" Alpha ").startswith("# Title")
    assert loads == [("alpha", len("# Title\n\nBody."))]
    for forbidden in ("beta", "../alpha", ""):
        with pytest.raises(ValueError, match="unknown skill"):
            load_skill(forbidden)


def _progressive_config() -> FrameworkConfig:
    config = load_config(ROOT / "configs" / "security_poc.json")
    return config.model_copy(update={"skill_mode": "progressive"})


async def test_progressive_agent_loads_skill_through_a_tool() -> None:
    config = _progressive_config()
    call = json.dumps({"tool": LOAD_SKILL_TOOL, "args": {"name": "owasp_asi01_injection"}})
    provider = MockLLMProvider("mock", responses=[f"TOOL_CALL {call}"])
    agents = AgentFactory(
        config, SkillRegistry(SKILLS_DIR), SECURITY_TOOLS, llm_provider=provider
    ).build()
    blender = agents["AGT-003-BLENDER"]
    assert LOAD_SKILL_TOOL in blender.tools
    assert "## Skill:" not in blender.system_prompt
    reply = await blender.act("Plan the injection test.")
    (tool_call,) = reply.tool_calls
    assert tool_call.ok and tool_call.output.startswith("# OWASP ASI01")


def test_load_skill_name_is_reserved_in_progressive_mode() -> None:
    config = _progressive_config()
    tools = {**SECURITY_TOOLS, LOAD_SKILL_TOOL: lambda name: "shadow"}
    profile = config.agent_swarm_factory[0].model_copy(
        update={"assigned_tools": ["scan_endpoints", LOAD_SKILL_TOOL]}
    )
    factory = AgentFactory(
        config, SkillRegistry(SKILLS_DIR), tools, llm_provider=MockLLMProvider("m")
    )
    with pytest.raises(ValueError, match="reserved"):
        factory.build_agent(profile)


def test_eager_mode_is_unchanged_default() -> None:
    config = load_config(ROOT / "configs" / "security_poc.json")
    assert config.skill_mode == "eager"
    agents = AgentFactory(
        config, SkillRegistry(SKILLS_DIR), SECURITY_TOOLS, llm_provider=MockLLMProvider("m")
    ).build()
    scout = agents["AGT-001-SCOUT"]
    assert LOAD_SKILL_TOOL not in scout.tools
    assert "## Skill: owasp_asi01_injection" in scout.system_prompt
