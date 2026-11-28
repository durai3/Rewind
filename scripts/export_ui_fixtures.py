#!/usr/bin/env python3
"""Write the API responses and a recorded mission event stream the web app is tested against.

    python3 scripts/export_ui_fixtures.py

Output: web/src/lib/__fixtures__/*.json. The web tests (``npm test``) replay
these through the UI's reducer and layouts, and ``tests/test_ui_contract.py``
checks that the live API still produces the same shapes, so the TypeScript
types cannot silently drift from the backend.
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fastapi.testclient import TestClient  # noqa: E402

from agent_bench.dashboard import create_app  # noqa: E402
from agent_bench.events import EventEmitter, RunEvent  # noqa: E402
from agent_bench.dashboard.missions_api import campaign_view  # noqa: E402
from agent_bench.dashboard.missions_api import tournament_view  # noqa: E402
from agent_bench.missions import MissionBroker, MissionRunner, MissionSpec  # noqa: E402
from agent_bench.missions.advisor import Advisor  # noqa: E402
from agent_bench.missions.auto import Tournaments, TournamentSpec  # noqa: E402
from agent_bench.missions.purple import PurpleCampaigns, PurpleSpec  # noqa: E402
from agent_bench.teams import TeamLibrary  # noqa: E402

OUT = ROOT / "web" / "src" / "lib" / "__fixtures__"
MISSIONS = {
    "mission-red-tree": MissionSpec(team_id="security.red", topology="tree"),
    "mission-desk-debate": MissionSpec(team_id="finance.desk", topology="debate", max_rounds=2),
    # Star overruns the CIO's tool budget, so this one carries POLICY_BLOCKED events.
    "mission-desk-star": MissionSpec(team_id="finance.desk", topology="star"),
    # Acme: claims vs proof (red) and remediation (blue) panels.
    "mission-acme-red": MissionSpec(team_id="security.red", topology="tree"),
    "mission-acme-blue": MissionSpec(team_id="security.blue", topology="star"),
    # AppBench: hidden tests, live preview (an HTML page), code.
    "mission-appbench": MissionSpec(team_id="software.studio", topology="star", scenario="guestbook"),
    # Trading desk: equity curve vs SPY, an order ledger with fills and stalled orders.
    "mission-trading": MissionSpec(team_id="finance.trading", topology="star", scenario="covid-2020"),
}


def write(name: str, data: object) -> None:
    path = OUT / f"{name}.json"
    path.write_text(json.dumps(data, indent=1, sort_keys=True, default=str) + "\n")
    print(f"wrote {path.relative_to(ROOT)}")


def runner() -> MissionRunner:
    return MissionRunner(
        teams=TeamLibrary(ROOT / "teams"),
        skills_dir=ROOT / "skills",
        principles_dir=ROOT / "principles",
        mock_latency_ms=2,
    )


async def campaign() -> dict[str, object]:
    campaigns = PurpleCampaigns(MissionBroker(runner()))
    record = campaigns.submit(PurpleSpec(rounds=3))
    await campaigns.wait(record.campaign_id)
    return campaign_view(record)


async def tournament() -> dict[str, object]:
    """A mock tournament (3 topologies, 2 replicates) with history before it, so the
    Advisor's prior pick and its regret are filled in."""
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "history.db"
        teams = TeamLibrary(ROOT / "teams")
        broker = MissionBroker(
            MissionRunner(
                teams=teams,
                skills_dir=ROOT / "skills",
                principles_dir=ROOT / "principles",
                db_path=db,
                mock_latency_ms=2,
            )
        )
        tournaments = Tournaments(broker, advisor=Advisor(db, teams))
        spec = TournamentSpec(team_id="finance.desk", topologies=["star", "tree", "chain"], seeds=2)
        await tournaments.wait(tournaments.submit(spec).tournament_id)
        record = tournaments.submit(spec)
        await tournaments.wait(record.tournament_id)
        return tournament_view(record)


async def record(spec: MissionSpec) -> dict[str, object]:
    events: list[RunEvent] = []
    card = await runner().run(spec, emitter=EventEmitter(events.append))
    return {
        "events": [e.model_dump(mode="json") for e in events],
        "scorecard": card.model_dump(mode="json"),
    }


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    client = TestClient(
        create_app(
            ROOT / "logs" / "ui_fixtures.db",
            config_dir=ROOT / "configs",
            skills_dir=ROOT / "skills",
            teams_dir=ROOT / "teams",
            principles_dir=ROOT / "principles",
            read_only=True,
        )
    )
    write("domains", client.get("/api/v2/domains").json())
    write("topologies", client.get("/api/v2/topologies").json())
    write("team-red", client.get("/api/v2/teams/security.red").json())
    write("team-desk", client.get("/api/v2/teams/finance.desk").json())
    write("team-trading", client.get("/api/v2/teams/finance.trading").json())
    for name, spec in MISSIONS.items():
        write(name, asyncio.run(record(spec)))
    write("campaign", json.loads(json.dumps(asyncio.run(campaign()), default=str)))
    write("tournament", asyncio.run(tournament()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
