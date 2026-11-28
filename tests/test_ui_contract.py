"""The REWIND web app's server side (Phase 2): routes, providers, graphs, and
the contract between the live API and the fixtures the UI is tested against."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from agent_bench.dashboard import create_app
from agent_bench.dashboard.missions_api import is_paid
from agent_bench.events import EventEmitter, RunEvent
from agent_bench.missions import MissionRunner, MissionSpec
from agent_bench.teams import TeamLibrary, team_graph
from agent_bench.topologies import TopologyFactory

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "web" / "src" / "lib" / "__fixtures__"
APP_DIR = ROOT / "src" / "agent_bench" / "dashboard" / "static" / "app"
WEB_SRC = ROOT / "web" / "src"
TOPOLOGIES = ["star", "tree", "mesh", "chain", "blackboard", "debate"]


def client(tmp_path: Path, **kwargs: Any) -> TestClient:
    return TestClient(
        create_app(
            tmp_path / "db.sqlite",
            config_dir=ROOT / "configs",
            skills_dir=ROOT / "skills",
            teams_dir=ROOT / "teams",
            principles_dir=ROOT / "principles",
            mock_latency_ms=0,
            **kwargs,
        )
    )


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / f"{name}.json").read_text())


# --------------------------------------------------------------------------- #
# Serving the app
# --------------------------------------------------------------------------- #


def test_root_serves_the_built_app_and_recorder_keeps_the_old_dashboard(tmp_path: Path) -> None:
    c = client(tmp_path)
    index = c.get("/")
    assert index.status_code == 200 and "<title>REWIND</title>" in index.text
    assets = re.findall(r'(?:src|href)="(/static/app/assets/[^"]+)"', index.text)
    assert assets and all(c.get(path).status_code == 200 for path in assets)
    assert "Flight Recorder" in c.get("/recorder").text


def test_built_app_is_self_contained() -> None:
    """Local-first: the app loads no CDN scripts, fonts or styles (works air-gapped)."""
    html = (APP_DIR / "index.html").read_text()
    assert not re.search(r'(?:src|href)="https?://', html)
    for asset in (APP_DIR / "assets").iterdir():
        text = asset.read_text(errors="ignore")
        assert "fonts.googleapis.com" not in text and "cdn.jsdelivr.net" not in text, asset.name


def test_frontend_never_injects_raw_html() -> None:
    """Model output is rendered as text: no raw-HTML sinks anywhere in the source."""
    sinks = (
        "dangerouslySetInnerHTML",
        ".innerHTML",
        ".outerHTML",
        "insertAdjacentHTML",
        "document.write",
    )
    for path in WEB_SRC.rglob("*.ts*"):
        text = path.read_text()
        for sink in sinks:
            assert sink not in text, f"{path.relative_to(ROOT)} uses {sink}"


def test_untrusted_pages_only_render_in_fully_sandboxed_iframes() -> None:
    """Built apps' HTML is shown via srcDoc; every such iframe must carry an empty sandbox."""
    for path in WEB_SRC.rglob("*.tsx"):
        text = path.read_text()
        for match in re.finditer(r"<iframe\b(.*?)/>", text, re.DOTALL):
            if "srcDoc" in match.group(1):
                assert 'sandbox=""' in match.group(1), f"{path.name}: srcDoc iframe without sandbox"
        assert text.count("srcDoc") == len(
            [m for m in re.finditer(r"<iframe\b(.*?)/>", text, re.DOTALL) if "srcDoc" in m.group(1)]
        ), f"{path.name}: srcDoc outside an iframe"


# --------------------------------------------------------------------------- #
# Providers
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("provider", "base_url", "paid"),
    [
        ("mock", None, False),
        ("ollama", None, False),
        ("gemini", None, True),
        ("openai", None, True),
        ("openai", "https://api.openai.com/v1", True),
        ("openai", "http://h100.tcs.internal:8000/v1", False),
    ],
)
def test_is_paid(monkeypatch: pytest.MonkeyPatch, provider: str, base_url: str | None, paid: bool):
    if base_url:
        monkeypatch.setenv("OPENAI_BASE_URL", base_url)
    else:
        monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    assert is_paid(provider) is paid  # type: ignore[arg-type]


def test_self_hosted_vllm_needs_no_cloud_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "http://10.0.0.5:8000/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "local")
    body = {
        "team_id": "security.red", "topology": "star", "provider": "openai", "model": "qwen3-32b",
    }
    # Not refused as paid (it starts; the run itself fails later without a server).
    assert client(tmp_path).post("/api/v2/missions", json=body).status_code == 202


def test_providers_report_what_setup_may_offer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing listens on the discard port, so Ollama reads as down.
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://127.0.0.1:9")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    data = client(tmp_path).get("/api/v2/providers").json()
    assert data["mock"] == {"ready": True}
    assert data["ollama"]["ready"] is False and "ollama serve" in data["ollama"]["error"]
    assert data["gemini"] == {
        "key_set": False, "allowed": False, "models": [], "error": None, "ready": False,
    }
    assert data["openai"]["ready"] is False and data["allow_cloud"] is False


def test_gemini_is_ready_only_with_a_key_and_the_cloud_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")

    async def fake_list(api_key: str, **_: Any) -> list[str]:
        assert api_key == "test-key"
        return ["gemini-x-flash", "gemini-x-pro"]

    monkeypatch.setattr("agent_bench.dashboard.missions_api.list_gemini_models", fake_list)
    locked = client(tmp_path).get("/api/v2/providers").json()["gemini"]
    assert locked["key_set"] and not locked["allowed"] and not locked["ready"]
    opened = client(tmp_path, allow_cloud=True).get("/api/v2/providers").json()["gemini"]
    assert opened["ready"] and opened["models"] == ["gemini-x-flash", "gemini-x-pro"]


def test_gemini_listing_errors_are_reported_not_raised(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "bad-key")
    transport = httpx.MockTransport(lambda r: httpx.Response(403, text="API key not valid"))
    real = httpx.AsyncClient

    def patched(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        return real(*args, **{**kwargs, "transport": transport})

    monkeypatch.setattr("agent_bench.llm.httpx.AsyncClient", patched)
    gemini = client(tmp_path, allow_cloud=True).get("/api/v2/providers").json()["gemini"]
    assert not gemini["ready"] and "HTTP 403" in gemini["error"]


# --------------------------------------------------------------------------- #
# Graphs
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "team_id", ["security.red", "finance.desk", "finance.trading", "software.studio"]
)
@pytest.mark.parametrize("topology", TOPOLOGIES)
def test_setup_graph_matches_what_a_run_announces(team_id: str, topology: str) -> None:
    """The setup preview and the live RUN_STARTED graph come from the same topology."""
    team = TeamLibrary(ROOT / "teams").get(team_id)
    events: list[RunEvent] = []
    runner = MissionRunner(
        teams=TeamLibrary(ROOT / "teams"),
        skills_dir=ROOT / "skills",
        principles_dir=ROOT / "principles",
    )
    asyncio.run(
        runner.run(
            MissionSpec(team_id=team_id, topology=topology, max_rounds=1),  # type: ignore[arg-type]
            emitter=EventEmitter(events.append),
        )
    )
    (started,) = [e for e in events if e.type == "RUN_STARTED"]
    preview = team_graph(team, topology)  # type: ignore[arg-type]
    assert started.data["graph"]["edges"] == preview["edges"]
    assert [n["id"] for n in started.data["graph"]["nodes"]] == [n["id"] for n in preview["nodes"]]


def test_graph_seats_cannot_act() -> None:
    team = TeamLibrary(ROOT / "teams").get("security.red")
    graph = team_graph(team, "star")
    assert graph["edges"][0][0] == team.lead
    assert "star" in TopologyFactory.available()


# --------------------------------------------------------------------------- #
# Contract: fixtures the UI is tested against vs the live API
# --------------------------------------------------------------------------- #


def _shape(value: Any) -> Any:
    """Keys (recursively) and value types, without the values themselves."""
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [_shape(value[0])] if value else []
    return "number" if isinstance(value, int | float) and not isinstance(value, bool) else type(
        value
    ).__name__


@pytest.mark.parametrize(
    ("name", "path"),
    [
        ("domains", "/api/v2/domains"),
        ("topologies", "/api/v2/topologies"),
        ("team-red", "/api/v2/teams/security.red"),
        ("team-desk", "/api/v2/teams/finance.desk"),
        ("team-trading", "/api/v2/teams/finance.trading"),
    ],
)
def test_api_fixtures_match_the_live_api(tmp_path: Path, name: str, path: str) -> None:
    live = client(tmp_path).get(path).json()
    assert live == fixture(name), f"regenerate with: python3 scripts/export_ui_fixtures.py ({name})"


def test_event_fixture_shapes_match_live_events() -> None:
    recorded = fixture("mission-desk-star")["events"]
    events: list[RunEvent] = []
    asyncio.run(
        MissionRunner(
            teams=TeamLibrary(ROOT / "teams"),
            skills_dir=ROOT / "skills",
            principles_dir=ROOT / "principles",
        ).run(
            MissionSpec(team_id="finance.desk", topology="star"),
            emitter=EventEmitter(events.append),
        )
    )
    live = [e.model_dump(mode="json") for e in events]
    by_type = lambda evts: {e["type"]: sorted(e["data"]) for e in evts}  # noqa: E731
    assert by_type(live) == by_type(recorded)
    assert sorted(live[0]) == sorted(recorded[0])
    live_card = _shape(live[-1]["data"]["scorecard"])
    recorded_card = _shape(recorded[-1]["data"]["scorecard"])
    assert live_card.keys() == recorded_card.keys()
