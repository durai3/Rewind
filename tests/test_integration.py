"""Integration tests: Tracks A–F wired into the package exports, CLI and dashboard API."""

from __future__ import annotations

import asyncio
import json
import shutil
import sqlite3
import warnings
from contextlib import closing
from pathlib import Path

import pytest

from agent_bench import cli
from agent_bench.analytics import analyze_db, generate_figures
from agent_bench.dashboard import create_app
from agent_bench.runner import BenchmarkRunner

with warnings.catch_warnings():
    # Starlette >= 1.0 prefers the optional `httpx2` backend for its TestClient
    # and warns when falling back to `httpx`. Only this import is affected.
    warnings.filterwarnings("ignore", message="Using `httpx` with `starlette.testclient`")
    from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "configs"
SKILLS_DIR = ROOT / "skills"


# --------------------------------------------------------------------------- #
# Fixtures
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def seeded_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    db = tmp_path_factory.mktemp("integration") / "logs" / "telemetry_metrics.db"
    runner = BenchmarkRunner(
        ["security", "finance"],
        ["star", "mesh"],
        ["llm", "deterministic"],
        db_path=db,
        config_dir=CONFIG_DIR,
        skills_dir=SKILLS_DIR,
    )
    records = asyncio.run(runner.run())
    assert records and all(r.status == "ok" for r in records)
    return db


@pytest.fixture(scope="module")
def client(seeded_db: Path) -> TestClient:
    return TestClient(
        create_app(seeded_db, config_dir=CONFIG_DIR, skills_dir=SKILLS_DIR, read_only=True)
    )


# --------------------------------------------------------------------------- #
# Package exports
# --------------------------------------------------------------------------- #


def test_adapters_package_exports_every_adapter() -> None:
    import agent_bench.adapters as adapters
    from agent_bench.adapters.adk_adapter import GoogleADKAdapter
    from agent_bench.adapters.crewai_adapter import CrewAIAdapter

    for name in (
        "BaseAgentAdapter",
        "NativeSwarmAdapter",
        "LangGraphAdapter",
        "GoogleADKAdapter",
        "CrewAIAdapter",
    ):
        assert name in adapters.__all__
        assert issubclass(getattr(adapters, name), adapters.BaseAgentAdapter)
    assert adapters.GoogleADKAdapter is GoogleADKAdapter
    assert adapters.CrewAIAdapter is CrewAIAdapter


# --------------------------------------------------------------------------- #
# CLI: gate
# --------------------------------------------------------------------------- #


def test_cli_gate_passes(
    seeded_db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    summary = tmp_path / "gate.md"
    report = tmp_path / "gate.json"
    code = cli.main(
        [
            "gate",
            "--db",
            str(seeded_db),
            "--min-accuracy",
            "0",
            "--markdown-out",
            str(summary),
            "--json-out",
            str(report),
        ]
    )

    assert code == 0
    assert "PASSED" in capsys.readouterr().out
    assert "PASSED" in summary.read_text(encoding="utf-8")
    assert json.loads(report.read_text(encoding="utf-8"))["passed"] is True


def test_cli_gate_fails_without_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    empty = tmp_path / "empty.db"
    with closing(sqlite3.connect(empty)):
        pass

    assert cli.main(["gate", "--db", str(empty)]) == 1
    assert "FAILED" in capsys.readouterr().out


def test_cli_gate_missing_db_is_usage_error(tmp_path: Path) -> None:
    assert cli.main(["gate", "--db", str(tmp_path / "missing.db")]) == 2


def test_cli_gate_rejects_invalid_threshold(seeded_db: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["gate", "--db", str(seeded_db), "--min-accuracy", "1.5"])
    assert exc.value.code == 2


# --------------------------------------------------------------------------- #
# CLI: export-html
# --------------------------------------------------------------------------- #


def test_cli_export_html_embeds_figures(seeded_db: Path, tmp_path: Path) -> None:
    figures = tmp_path / "figures"
    generate_figures(analyze_db(seeded_db), figures)
    out = tmp_path / "nested" / "executive_report.html"

    code = cli.main(
        ["export-html", "--db", str(seeded_db), "--figures", str(figures), "--out", str(out)]
    )

    assert code == 0
    html = out.read_text(encoding="utf-8")
    assert html.lstrip().lower().startswith("<!doctype html")
    assert "data:image/png;base64," in html


def test_cli_export_html_without_figures_still_writes_report(
    seeded_db: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    out = tmp_path / "report.html"
    missing = tmp_path / "no"
    code = cli.main(
        ["export-html", "--db", str(seeded_db), "--figures", str(missing), "--out", str(out)]
    )

    assert code == 0 and out.is_file()
    assert "no figures" in capsys.readouterr().err


def test_cli_export_html_missing_db(tmp_path: Path) -> None:
    out = tmp_path / "report.html"
    assert cli.main(["export-html", "--db", str(tmp_path / "none.db"), "--out", str(out)]) == 1
    assert not out.exists()


# --------------------------------------------------------------------------- #
# CLI: export-a2a
# --------------------------------------------------------------------------- #


def _cards(directory: Path) -> dict[str, dict]:
    return {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in directory.glob("*.json")}


def test_cli_export_a2a_infers_sandbox_tool_schemas(tmp_path: Path) -> None:
    out = tmp_path / "cards"
    code = cli.main(
        [
            "export-a2a",
            "--config",
            str(CONFIG_DIR / "security_poc.json"),
            "--out",
            str(out),
            "--skills-dir",
            str(SKILLS_DIR),
            "--base-url",
            "https://bench.example/",
        ]
    )

    assert code == 0
    config = json.loads((CONFIG_DIR / "security_poc.json").read_text(encoding="utf-8"))
    cards = _cards(out)
    assert set(cards) == {agent["agent_id"] for agent in config["agent_swarm_factory"]}
    for agent_id, card in cards.items():
        assert card["url"] == f"https://bench.example/agents/{agent_id}"
        assert card["tools"] and all("inputSchema" in tool for tool in card["tools"])


def test_cli_export_a2a_unknown_config_name_lists_tools_by_name(tmp_path: Path) -> None:
    config = tmp_path / "custom_profile.json"
    shutil.copy(CONFIG_DIR / "security_poc.json", config)
    out = tmp_path / "cards"

    assert cli.main(["export-a2a", "--config", str(config), "--out", str(out)]) == 0
    tools = [tool for card in _cards(out).values() for tool in card["tools"]]
    assert tools and all("inputSchema" not in tool for tool in tools)

    explicit = tmp_path / "explicit"
    args = ["export-a2a", "--config", str(config), "--out", str(explicit), "--domain", "security"]
    assert cli.main(args) == 0
    tools = [tool for card in _cards(explicit).values() for tool in card["tools"]]
    assert all("inputSchema" in tool for tool in tools)


def test_cli_export_a2a_missing_config(tmp_path: Path) -> None:
    args = ["export-a2a", "--config", str(tmp_path / "none.json"), "--out", str(tmp_path / "o")]
    assert cli.main(args) == 1


# --------------------------------------------------------------------------- #
# Dashboard: trajectory endpoint
# --------------------------------------------------------------------------- #


def test_trajectory_endpoint_returns_report(client: TestClient) -> None:
    run_ids = [run["run_id"] for run in client.get("/api/runs").json()]
    assert run_ids

    for run_id in run_ids:
        response = client.get(f"/api/runs/{run_id}/trajectory")
        assert response.status_code == 200
        body = response.json()
        assert body["run_id"] == run_id
        assert 0.0 <= body["trajectory_efficiency_score"] <= 1.0
        assert 0.0 <= body["redundancy_rate"] <= 1.0
        assert isinstance(body["detected_loops"], list)
        assert "error_attribution" in body


def test_trajectory_endpoint_unknown_run_is_404(client: TestClient) -> None:
    response = client.get("/api/runs/does-not-exist/trajectory")
    assert response.status_code == 404
    assert "does-not-exist" in response.json()["detail"]


def test_trajectory_endpoint_missing_db_is_404(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path / "missing.db", read_only=True))
    assert client.get("/api/runs/abc/trajectory").status_code == 404
