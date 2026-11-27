"""The AppBench catalogue: app specs, hidden acceptance tests, reference solutions.

Each app lives in ``apps/<id>/``:

- ``app.json``: title, tier (1 = single resource, 2 = business rules,
  3 = security properties), a one-line summary, the request a product owner
  would make, and the preview requests shown on the Report Card;
- ``spec.md``: the public contract the agents build to;
- ``test_hidden.py``: the acceptance tests the agents never see;
- ``reference_app.py``: a solution proving the hidden tests are fair
  (``tests/test_appbench.py`` runs every suite against its reference).
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

APPS_DIR = Path(__file__).parent / "apps"

GROUND_RULES = """## Ground rules (every AppBench app)

- Python and FastAPI. Put the app in `app.py`, exposing `create_app()` that returns a **new**
  FastAPI app with **empty** in-memory state on every call; the graders call it once per test.
- Keep all data in memory: no database, files, network calls or environment variables.
- JSON in and out unless the spec says otherwise. Request validation errors return 422
  (FastAPI's default) unless the spec says otherwise.
- Never use eval/exec, pickle/marshal or shell calls: a build containing them is not run at all.
"""


class PreviewStep(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    method: str
    path: str
    body: Any = None
    headers: dict[str, str] = Field(default_factory=dict)


class AppSpec(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    title: str
    tier: int = Field(ge=1, le=3)
    summary: str
    request: str
    preview: list[PreviewStep]

    @property
    def folder(self) -> Path:
        return APPS_DIR / self.id

    def spec_markdown(self) -> str:
        return (self.folder / "spec.md").read_text(encoding="utf-8").strip() + "\n\n" + GROUND_RULES

    def hidden_tests(self) -> str:
        return (self.folder / "test_hidden.py").read_text(encoding="utf-8")

    def reference_solution(self) -> str:
        return (self.folder / "reference_app.py").read_text(encoding="utf-8")

    def task(self) -> str:
        return (
            f"{self.request} Build it to the written spec (read it with read_spec): FastAPI, "
            "with app.py exposing create_app(). Write your own tests, run them, try the endpoints, "
            "and hand over working code. Hidden acceptance tests will grade the result."
        )


@cache
def apps() -> dict[str, AppSpec]:
    found = {}
    for meta in sorted(APPS_DIR.glob("*/app.json")):
        data = json.loads(meta.read_text(encoding="utf-8"))
        found[meta.parent.name] = AppSpec(id=meta.parent.name, **data)
    return found


def get_app(app_id: str) -> AppSpec:
    try:
        return apps()[app_id]
    except KeyError:
        raise ValueError(f"unknown AppBench app '{app_id}'; available: {sorted(apps())}") from None
