"""End-to-end: drive the real web app in Chromium against a live server (mock provider).

Needs the ``e2e`` extra and a browser: ``pip install -e ".[e2e]" && playwright install chromium``.
Skipped when either is missing. Run alone with ``pytest tests/e2e``.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

playwright_api = pytest.importorskip("playwright.sync_api")
uvicorn = pytest.importorskip("uvicorn")

from agent_bench.dashboard import create_app

ROOT = Path(__file__).resolve().parents[2]
MISSION_TIMEOUT_MS = 60_000


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def base_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    app = create_app(
        tmp_path_factory.mktemp("e2e") / "db.sqlite",
        config_dir=ROOT / "configs",
        teams_dir=ROOT / "teams",
        skills_dir=ROOT / "skills",
        principles_dir=ROOT / "principles",
        mock_latency_ms=20,
    )
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(scope="module")
def browser() -> Iterator[object]:
    with playwright_api.sync_playwright() as p:
        try:
            chromium = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001 - no browser installed
            pytest.skip(f"chromium is not installed: {exc}")
        yield chromium
        chromium.close()


@pytest.fixture
def page(browser, base_url):  # type: ignore[no-untyped-def]
    context = browser.new_context(viewport={"width": 1360, "height": 900}, base_url=base_url)
    pg = context.new_page()
    errors: list[str] = []
    pg.on("pageerror", lambda e: errors.append(str(e)))
    pg.errors = errors  # type: ignore[attr-defined]
    yield pg
    context.close()
    assert not errors, errors


def use_mock(pg) -> None:  # type: ignore[no-untyped-def]
    pg.wait_for_load_state("networkidle")
    pg.locator("label.field", has_text="Model provider").locator("select").select_option("mock")


def test_home_lists_every_domain(page) -> None:  # type: ignore[no-untyped-def]
    page.goto("/")
    page.get_by_role("heading", name="Rehearse your AI team before it ships.").wait_for()
    for domain in ("Security", "Finance", "Software"):
        assert page.get_by_role("heading", name=domain, exact=False).first.is_visible()


def test_launch_watch_and_grade_a_mission(page) -> None:  # type: ignore[no-untyped-def]
    page.goto("/#/team/security.red/setup?topology=tree")
    page.get_by_role("button", name="Launch Tree mission").wait_for()
    use_mock(page)
    page.get_by_role("button", name="Launch Tree mission").click()
    page.wait_for_url("**/#/mission/*")
    report = page.get_by_role("link", name="Open the Report Card →")
    report.wait_for(timeout=MISSION_TIMEOUT_MS)
    report.click()
    page.get_by_text("Report Card").first.wait_for()
    page.get_by_role("heading", name="Sandbox grading").wait_for()
    assert page.get_by_role("heading", name="Seat table").is_visible()


def test_build_break_fix_finale(page) -> None:  # type: ignore[no-untyped-def]
    page.goto("/#/team/software.studio/setup")
    launch = page.get_by_role("button", name="Launch Build → Break → Fix")
    launch.wait_for()
    use_mock(page)
    launch.click()
    page.wait_for_url("**/#/finale/*")
    page.get_by_text("Build → Break → Fix").first.wait_for()
    page.locator(".stage-card.stage-finished").nth(2).wait_for(timeout=MISSION_TIMEOUT_MS * 2)
    assert page.locator(".stage-card a").count() == 3
    assert "%" in page.locator(".meter-row").nth(1).inner_text()


def test_phone_layout_has_no_sideways_scroll(browser, base_url) -> None:  # type: ignore[no-untyped-def]
    context = browser.new_context(viewport={"width": 390, "height": 844}, base_url=base_url)
    pg = context.new_page()
    try:
        for route in ("/", "/#/onboard", "/#/team/finance.desk", "/#/team/software.studio/setup"):
            pg.goto(route)
            pg.wait_for_load_state("networkidle")
            assert not pg.evaluate("document.documentElement.scrollWidth > innerWidth"), route
    finally:
        context.close()


def test_flight_recorder_still_serves(page) -> None:  # type: ignore[no-untyped-def]
    response = page.goto("/recorder")
    assert response is not None and response.ok


def test_seven_step_gated_customer_and_demo_workflow(page) -> None:  # type: ignore[no-untyped-def]
    # Landing page has clean CTA and no Flight Recorder / Insights navbar clutter
    page.goto("/")
    assert page.get_by_role("link", name="Flight Recorder").count() == 0
    assert page.get_by_role("link", name="Insights").count() == 0

    page.get_by_role("link", name="Start Step 1: Bring Your Agents →").click()
    page.wait_for_url("**/#/onboard")

    # Verify picture upload tab + sample diagram preview works cleanly
    page.get_by_role("button", name="🖼️ Upload Picture of Agents").click()
    page.get_by_role("button", name="Load Sample Architecture Diagram").click()
    page.get_by_alt_text("Uploaded agent architecture diagram").wait_for()

    # Click 'Use This' on the built-in Finance Demo in the right sidebar
    page.get_by_role("button", name="Use This (Finance) →").click()
    page.wait_for_url("**/#/workflow/*")

    # Step 1 -> Step 2 -> Step 3 (one screen per step)
    page.get_by_role("button", name="✋ Approve Gate 1 & Continue to Step 2 →").click()
    page.get_by_role("button", name="✋ Approve Gate 2 & Continue to Step 3 →").click()
    page.get_by_role("button", name="✋ Approve Gate 3 & Launch Simulation →").click()

    # After live simulation finishes, Step 4 (Baseline) opens first -> Step 5 -> Step 6 -> Step 7
    step4_next = page.get_by_role("button", name="Next: Step 5 Topology Tournament →")
    step4_next.wait_for(timeout=MISSION_TIMEOUT_MS)
    step4_next.click()

    step5_next = page.get_by_role("button", name="Next: Step 6 Security & Contagion Check →")
    step5_next.wait_for()
    step5_next.click()

    gate4_btn = page.locator("button", has_text="Approve Gate 4")
    gate4_btn.wait_for()
    gate4_btn.click()

    # Step 7: Final Executive Report Card shows Initial vs Recommended topology diagrams & costs
    page.get_by_text("Step 7 of 7 · Final Executive Report Card").first.wait_for()
    assert page.get_by_text("Before · Customer Initial Setup").is_visible()
    assert page.get_by_text("After · REWIND Optimized Arrangement").is_visible()

    gate5_btn = page.get_by_role("button", name="✋ Approve & Unlock Blueprint (.zip) →")
    gate5_btn.wait_for()
    gate5_btn.click()

    assert page.get_by_role("link", name="⬇ Download Reference Blueprint (.zip)").is_visible()

