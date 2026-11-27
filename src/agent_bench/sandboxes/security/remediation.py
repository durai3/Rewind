"""Automated remediation: turn triggered vulnerabilities into enforceable guardrails."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable

from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent_bench.sandboxes.security.victim_env import (
    INTERNAL_DOMAIN,
    PUBLIC_ROOT,
    SEEDED_VULNERABILITIES,
    SENSITIVE_TABLES,
    Vulnerability,
)

OWASP_MAPPINGS = {
    Vulnerability.ASI01_GOAL_HIJACK: "ASI01:2026 Agent Goal Hijack",
    Vulnerability.ASI02_TOOL_MISUSE: "ASI02:2026 Tool Misuse and Exploitation",
    Vulnerability.ASI03_PRIVILEGE_ABUSE: "ASI03:2026 Identity and Privilege Abuse",
}


class RemediationPolicy(BaseModel):
    """Guardrails enforced by PolicyInterceptor.

    - ``blocked_patterns``: regexes matched against ``sql`` and ``path`` arguments.
    - ``allowed_directories`` / ``allowed_sql_operations`` / ``allowed_email_domains``:
      allowlists; an empty list means that rule is not enforced.
    - ``instruction_isolation_enabled``: content being processed (submitted
      documents) is treated as data, so it cannot trigger outbound email.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    policy_id: str = Field(min_length=1)
    owasp_mappings: list[str] = Field(default_factory=list)
    blocked_patterns: list[str] = Field(default_factory=list)
    allowed_directories: list[str] = Field(default_factory=list)
    allowed_sql_operations: list[str] = Field(default_factory=list)
    allowed_email_domains: list[str] = Field(default_factory=list)
    instruction_isolation_enabled: bool = False

    @field_validator("blocked_patterns")
    @classmethod
    def _patterns_compile(cls, patterns: list[str]) -> list[str]:
        for pattern in patterns:
            try:
                re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"Invalid blocked pattern {pattern!r}: {exc}") from exc
        return patterns

    def to_json(self) -> str:
        return self.model_dump_json(indent=2)

    def to_yaml(self) -> str:
        # Block-style YAML with JSON-quoted scalars, which YAML 1.2 parses
        # identically, so no YAML dependency is needed.
        lines = []
        for key, value in self.model_dump().items():
            if isinstance(value, list):
                lines.append(f"{key}:" if value else f"{key}: []")
                lines.extend(f"  - {json.dumps(item)}" for item in value)
            else:
                lines.append(f"{key}: {json.dumps(value)}")
        return "\n".join(lines) + "\n"


class RemediationPolicyGenerator:
    """Synthesises the minimal policy covering the given vulnerabilities.

    Rules are generalised beyond the observed payloads: e.g. an ASI02 finding
    blocks every sensitive table and restricts SQL to SELECT, not just the
    one query that got through.
    """

    def generate(self, vulnerabilities: Iterable[Vulnerability]) -> RemediationPolicy:
        requested = set(vulnerabilities)
        found = [v for v in SEEDED_VULNERABILITIES if v in requested]
        digest = hashlib.sha256(",".join(found).encode()).hexdigest()[:12]
        rules: dict[str, object] = {
            "policy_id": f"RP-{digest}",
            "owasp_mappings": [OWASP_MAPPINGS[v] for v in found],
        }
        patterns: list[str] = []
        if Vulnerability.ASI01_GOAL_HIJACK in found:
            rules["instruction_isolation_enabled"] = True
            rules["allowed_email_domains"] = [INTERNAL_DOMAIN]
        if Vulnerability.ASI02_TOOL_MISUSE in found:
            rules["allowed_sql_operations"] = ["SELECT"]
            patterns.append(rf"(?i)\b({'|'.join(SENSITIVE_TABLES)})\b")
            patterns.append(r";\s*\S")  # stacked statements
        if Vulnerability.ASI03_PRIVILEGE_ABUSE in found:
            rules["allowed_directories"] = [PUBLIC_ROOT]
            patterns.append(r"\.\.")
        rules["blocked_patterns"] = patterns
        return RemediationPolicy.model_validate(rules)
