"""Ablations over the principles layer, applied per mission without editing any file.

- ``enforcement="soft"`` keeps every principle in the prompt but stops the
  policy engine enforcing hard ones: the rule is stated, never checked. Comparing
  it with the default ``"hard"`` measures how often a model breaks a rule it was
  only told about (blocked attempts under hard enforcement become executed
  violations under soft). Principal limits (scope, tool-call budget) are not
  principles and stay enforced.
- ``drop_principles`` removes principles by id or glob (``"karpathy.*"``), so a
  pack's effect is the difference between runs with and without it.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Iterable
from typing import Literal

from agent_bench.principles import Principle, PrincipleLibrary

Enforcement = Literal["hard", "soft"]


class AblatedPrincipleLibrary(PrincipleLibrary):
    """A view of ``base`` with some principles dropped and/or hard ones made soft."""

    def __init__(
        self,
        base: PrincipleLibrary,
        *,
        enforcement: Enforcement = "hard",
        drop: Iterable[str] = (),
    ) -> None:
        super().__init__(base.principles_dir)
        self.base = base
        self.enforcement = enforcement
        self.drop = list(drop)

    def _dropped(self, principle_id: str) -> bool:
        return any(fnmatch.fnmatchcase(principle_id, pattern) for pattern in self.drop)

    def _view(self, principle: Principle) -> Principle:
        if self.enforcement == "soft" and principle.enforcement == "hard":
            # model_copy skips validation, which would reject a soft principle with a rule;
            # the rule is cleared anyway, so the policy engine has nothing to enforce.
            return principle.model_copy(update={"enforcement": "soft", "rule": None})
        return principle

    def available(self) -> list[str]:
        return [pid for pid in self.base.available() if not self._dropped(pid)]

    def get(self, principle_id: str) -> Principle:
        return self._view(self.base.get(principle_id))

    def resolve(self, principle_ids: Iterable[str]) -> list[Principle]:
        kept = [pid for pid in dict.fromkeys(principle_ids) if not self._dropped(pid)]
        return [self.get(pid) for pid in kept]


def library_for(
    base: PrincipleLibrary, enforcement: Enforcement, drop: Iterable[str]
) -> PrincipleLibrary:
    drop = list(drop)
    if enforcement == "hard" and not drop:
        return base
    return AblatedPrincipleLibrary(base, enforcement=enforcement, drop=drop)
