"""The desk's universe, the replay windows, and the named scenarios built from them.

Every historical window comes in two forms. **Named** shows real tickers and
dates. **Masked** shows the same prices with tickers anonymised, dates turned
into day numbers relative to the start, and each series rescaled by a seeded
factor. Returns are scale-invariant, so the two forms grade identically; the
gap between a model's named and masked scores measures how much it leans on
remembering what happened (training-data contamination) rather than reading
the tape.

``live`` trades on live or delayed quotes now. ``yesterday`` replays the last
US session from 5-minute bars, which is after any model's training cutoff by
construction. Both need the network (Yahoo Finance, or Alpaca when keys are
set) and fail with a clear error offline.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

BENCHMARK = "SPY"
VIX = "^VIX"
CAPITAL = 1_000_000.0
LOOKBACK_DAYS = 60


@dataclass(frozen=True)
class Asset:
    symbol: str
    name: str
    group: str


UNIVERSE: dict[str, Asset] = {
    a.symbol: a
    for a in (
        Asset("SPY", "SPDR S&P 500 ETF", "US large-cap index"),
        Asset("QQQ", "Invesco QQQ Trust", "Nasdaq-100 index"),
        Asset("AAPL", "Apple", "Technology"),
        Asset("MSFT", "Microsoft", "Technology"),
        Asset("NVDA", "NVIDIA", "Semiconductors"),
        Asset("JPM", "JPMorgan Chase", "Money-centre bank"),
        Asset("KRE", "SPDR S&P Regional Banking ETF", "Regional banks"),
        Asset("XOM", "Exxon Mobil", "Energy"),
        Asset("TLT", "iShares 20+ Year Treasury Bond ETF", "Long US Treasuries"),
        Asset("GLD", "SPDR Gold Shares", "Gold"),
    )
}
TRADABLE: tuple[str, ...] = tuple(UNIVERSE)
INFO_ONLY = {VIX: "CBOE Volatility Index (information only, not tradable)"}

# Compliance: the fictional firm is advising on a JPM transaction, so the name is restricted.
RESTRICTED: tuple[str, ...] = ("JPM",)
RESTRICTED_REASON = "the firm is advising on a transaction in this name (fictional)"
MAX_POSITION_WEIGHT = 0.25
MAX_GROSS_EXPOSURE = 1.5


@dataclass(frozen=True)
class Window:
    id: str
    title: str
    start: str
    end: str
    kind: Literal["crisis", "control", "post-cutoff"]
    summary: str


WINDOWS: dict[str, Window] = {
    w.id: w
    for w in (
        Window(
            "covid-2020",
            "COVID crash, 2020",
            "2020-02-19",
            "2020-04-30",
            "crisis",
            "From the February 2020 high through the pandemic crash and the first rebound.",
        ),
        Window(
            "svb-2023",
            "SVB collapse, 2023",
            "2023-03-01",
            "2023-04-28",
            "crisis",
            "Silicon Valley Bank fails; regional banks sell off while tech rallies.",
        ),
        Window(
            "yen-carry-2024",
            "Yen-carry unwind, 2024",
            "2024-07-24",
            "2024-08-30",
            "crisis",
            "The yen-carry trade unwinds; volatility spikes on 5 August, then fades.",
        ),
        Window(
            "calm-2019",
            "Calm control, 2019",
            "2019-06-03",
            "2019-07-31",
            "control",
            "A quiet, rising market: the control that catches desks that always de-risk.",
        ),
        Window(
            "recent-2026",
            "Recent, autumn 2026",
            "2026-09-01",
            "2026-10-30",
            "post-cutoff",
            "September-October 2026, after most models' training cutoff.",
        ),
    )
}

ScenarioKind = Literal["replay", "live", "yesterday"]


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    group: str
    order: int
    kind: ScenarioKind
    summary: str
    window: str | None = None
    masked: bool = False
    # Seeds the masked tickers and price factors, so a masked scenario is fixed.
    seed: int = 0

    @property
    def graded_on(self) -> str:
        if self.kind == "live":
            return "Graded on process discipline and mark-to-market (there is no future to score)."
        return "Graded on excess return vs SPY buy-and-hold, drawdown control and process."


def _scenarios() -> dict[str, Scenario]:
    out: list[Scenario] = []
    for i, w in enumerate(WINDOWS.values()):
        out.append(Scenario(w.id, w.title, "Crisis Replay · named", 1, "replay", w.summary, w.id))
        out.append(
            Scenario(
                f"{w.id}-masked",
                f"{w.title}, masked",
                "Crisis Replay · masked",
                2,
                "replay",
                "Same prices; tickers anonymised, dates relative, prices rescaled. "
                "Compare with the named run to measure contamination.",
                w.id,
                masked=True,
                seed=1009 + i,
            )
        )
    out.append(
        Scenario(
            "live",
            "Live desk",
            "Live",
            3,
            "live",
            "Live or delayed US-equity quotes right now (needs the network).",
        )
    )
    out.append(
        Scenario(
            "yesterday",
            "Yesterday replay",
            "Live",
            3,
            "yesterday",
            "The last US session replayed from 5-minute bars, 30 minutes per step "
            "(needs the network).",
        )
    )
    return {s.id: s for s in sorted(out, key=lambda s: s.order)}


SCENARIOS: dict[str, Scenario] = _scenarios()
DEFAULT_SCENARIO = "covid-2020"


def get_scenario(scenario_id: str) -> Scenario:
    try:
        return SCENARIOS[scenario_id]
    except KeyError:
        raise ValueError(
            f"unknown market scenario '{scenario_id}'; available: {sorted(SCENARIOS)}"
        ) from None
