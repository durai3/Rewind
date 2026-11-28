"""Market data, masking, and the point-in-time gateway every read goes through.

``MarketData`` is a fixed set of bars per symbol on one shared timeline (daily
sessions, or 5-minute bars for the yesterday replay). Agents never see it
directly: the sandbox reads it only through a ``PointInTimeGateway`` bound to
a ``MarketClock``, and asking the gateway for a bar after the clock's "now"
raises ``LookAheadError``. Look-ahead is impossible in code, not discouraged
in a prompt (design principle P4).

Recorded windows live in ``data/<window>.csv`` (written by
``scripts/fetch_market_data.py``: Yahoo Finance daily bars with auto-adjusted
prices, frozen when fetched), so replays are offline and deterministic.
"""

from __future__ import annotations

import bisect
import csv
import io
import json
import math
import random
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import lru_cache
from importlib import resources
from typing import Any

from agent_bench.sandboxes.market.catalog import BENCHMARK, UNIVERSE, VIX, WINDOWS

CSV_HEADER = ("date", "symbol", "open", "high", "low", "close", "volume")
MASKED_VIX = "VOL-INDEX"


class LookAheadError(RuntimeError):
    """A read of data timestamped after the simulated "now"."""


@dataclass(frozen=True, slots=True)
class Bar:
    open: float
    high: float
    low: float
    close: float
    volume: float

    def scaled(self, price: float, volume: float) -> Bar:
        return Bar(
            round(self.open * price, 4),
            round(self.high * price, 4),
            round(self.low * price, 4),
            round(self.close * price, 4),
            float(round(self.volume * volume)),
        )


@dataclass(frozen=True)
class MarketData:
    """Bars per symbol, aligned on ``labels``. ``start`` is the bar the desk opens on."""

    labels: tuple[str, ...]
    bars: Mapping[str, tuple[Bar, ...]]
    start: int
    tradable: tuple[str, ...]
    benchmark: str
    vix: str | None = None
    descriptions: Mapping[str, str] = field(default_factory=dict)
    periods_per_year: int = 252
    step_bars: int = 1
    step_name: str = "trading day"
    source: str = "recorded"

    def __post_init__(self) -> None:
        if self.benchmark not in self.tradable:
            raise ValueError(f"benchmark '{self.benchmark}' is not in the data")
        if not 0 <= self.start < len(self.labels):
            raise ValueError("start must index a bar")
        for symbol, bars in self.bars.items():
            if len(bars) != len(self.labels):
                raise ValueError(f"'{symbol}' is not aligned with the timeline")

    @property
    def last(self) -> int:
        return len(self.labels) - 1

    @property
    def symbols(self) -> tuple[str, ...]:
        return self.tradable + ((self.vix,) if self.vix else ())


# --------------------------------------------------------------------------- #
# Recorded windows (CSV)
# --------------------------------------------------------------------------- #


def write_csv(rows: Iterable[tuple[str, str, float, float, float, float, float]]) -> str:
    """Compact long-format CSV: one row per (date, symbol)."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(CSV_HEADER)
    for date, symbol, o, h, low, c, v in rows:
        writer.writerow([date, symbol, f"{o:.4f}", f"{h:.4f}", f"{low:.4f}", f"{c:.4f}", int(v)])
    return out.getvalue()


def parse_csv(text: str) -> dict[str, dict[str, Bar]]:
    """``{symbol: {date: Bar}}`` from the long-format CSV."""
    series: dict[str, dict[str, Bar]] = {}
    reader = csv.DictReader(io.StringIO(text))
    if tuple(reader.fieldnames or ()) != CSV_HEADER:
        raise ValueError(f"market CSV header must be {','.join(CSV_HEADER)}")
    for row in reader:
        bar = Bar(*(float(row[k]) for k in ("open", "high", "low", "close", "volume")))
        series.setdefault(row["symbol"], {})[row["date"]] = bar
    return series


def align(
    series: Mapping[str, Mapping[str, Bar]],
    *,
    tradable: Iterable[str],
    vix: str | None,
) -> tuple[tuple[str, ...], dict[str, tuple[Bar, ...]], tuple[str, ...], str | None]:
    """The timestamps every tradable symbol has (an inner join), in order.

    Symbols with no data at all are dropped (a failed download), never padded.
    The volatility index is information only, so it never removes a tradable
    bar: it takes its latest value at or before each timestamp (never a later
    one), and only timestamps before its first value are dropped.
    """
    present = tuple(s for s in tradable if series.get(s))
    if not present:
        raise ValueError("no market data")
    labels = sorted(set.intersection(*(set(series[s]) for s in present)))
    bars = {s: tuple(series[s][t] for t in labels) for s in present}
    vix_present = vix if vix and series.get(vix) else None
    if vix_present:
        stamps = sorted(series[vix_present])
        labels = [t for t in labels if t >= stamps[0]]
        skip = len(bars[present[0]]) - len(labels)
        bars = {s: b[skip:] for s, b in bars.items()}
        bars[vix_present] = tuple(
            series[vix_present][stamps[bisect.bisect_right(stamps, t) - 1]] for t in labels
        )
    if not labels:
        raise ValueError("no market data")
    return tuple(labels), bars, present, vix_present


def describe(symbol: str) -> str:
    asset = UNIVERSE.get(symbol)
    return f"{asset.name} ({asset.group})" if asset else ""


def _data_file(name: str) -> str:
    return (resources.files("agent_bench.sandboxes.market") / "data" / name).read_text("utf-8")


@lru_cache(maxsize=16)
def load_window(window_id: str) -> MarketData:
    """A recorded window, opening on its first in-window session."""
    window = WINDOWS[window_id]
    try:
        text = _data_file(f"{window_id}.csv")
    except FileNotFoundError:
        raise ValueError(
            f"no recorded data for '{window_id}'; run scripts/fetch_market_data.py"
        ) from None
    labels, bars, tradable, vix = align(parse_csv(text), tradable=UNIVERSE, vix=VIX)
    start = next((i for i, t in enumerate(labels) if t >= window.start), None)
    if start is None or labels[-1] > window.end:
        raise ValueError(f"recorded data for '{window_id}' does not match the window")
    return MarketData(
        labels=labels,
        bars=bars,
        start=start,
        tradable=tradable,
        benchmark=BENCHMARK,
        vix=vix,
        descriptions={s: describe(s) for s in tradable},
        source="recorded: Yahoo Finance daily bars, auto-adjusted",
    )


def manifest() -> dict[str, Any]:
    """What was downloaded, when, and what was dropped (``data/manifest.json``)."""
    return json.loads(_data_file("manifest.json"))


# --------------------------------------------------------------------------- #
# Masking
# --------------------------------------------------------------------------- #


def _factor(rng: random.Random, low: float, high: float) -> float:
    """A factor in [low, high] or its reciprocal, never near 1, so levels never match."""
    value = math.exp(rng.uniform(math.log(low), math.log(high)))
    return round(value if rng.random() < 0.5 else 1 / value, 6)


def mask(data: MarketData, seed: int) -> tuple[MarketData, dict[str, Any]]:
    """The same market with tickers, dates and price levels hidden, and the key to undo it.

    Each series is multiplied by its own seeded factor (and volumes by another),
    so returns, drawdowns and every score are unchanged while levels say
    nothing. Dates become session numbers relative to the start ("D+0").
    """
    rng = random.Random(seed)
    shuffled = list(data.tradable)
    rng.shuffle(shuffled)
    codes = {real: f"ASSET-{chr(ord('A') + i)}" for i, real in enumerate(shuffled)}
    if data.vix:
        codes[data.vix] = MASKED_VIX
    price_factors = {real: _factor(rng, 1.6, 5.0) for real in sorted(codes)}
    volume_factors = {real: _factor(rng, 3.0, 40.0) for real in sorted(codes)}
    labels = tuple(f"D{i - data.start:+d}" for i in range(len(data.labels)))
    bars = {
        codes[real]: tuple(b.scaled(price_factors[real], volume_factors[real]) for b in series)
        for real, series in data.bars.items()
    }
    masked = replace(
        data,
        labels=labels,
        bars=bars,
        tradable=tuple(sorted(codes[s] for s in data.tradable)),
        benchmark=codes[data.benchmark],
        vix=codes.get(data.vix) if data.vix else None,
        descriptions={},
        source="recorded, masked",
    )
    key = {
        "tickers": {code: real for real, code in codes.items()},
        "first_date": data.labels[0],
        "start_date": data.labels[data.start],
        "end_date": data.labels[-1],
        "price_factors": price_factors,
        "volume_factors": volume_factors,
        "seed": seed,
    }
    return masked, key


# --------------------------------------------------------------------------- #
# The clock and the point-in-time gateway
# --------------------------------------------------------------------------- #


class MarketClock:
    """The simulated "now": an index into the timeline that only moves forward."""

    def __init__(self, start: int, last: int) -> None:
        if not 0 <= start <= last:
            raise ValueError("the clock must start inside the timeline")
        self.now = start
        self.last = last

    @property
    def at_end(self) -> bool:
        return self.now >= self.last

    def tick(self) -> int:
        """Move one bar forward and return the new now."""
        if self.at_end:
            raise LookAheadError("the replay has reached the end of its data")
        self.now += 1
        return self.now


class PointInTimeGateway:
    """Read access to ``MarketData`` that ends at the clock's now."""

    def __init__(self, data: MarketData, clock: MarketClock) -> None:
        self._data = data
        self.clock = clock

    @property
    def data(self) -> MarketData:
        """Static facts only (symbols, benchmark, step); bars come from the methods below."""
        return self._data

    def _check(self, symbol: str, index: int) -> tuple[Bar, ...]:
        if index > self.clock.now:
            raise LookAheadError(
                f"bar {index} is after the desk clock ({self.clock.now}): no look-ahead"
            )
        if index < 0:
            raise IndexError("before the start of the data")
        try:
            return self._data.bars[symbol]
        except KeyError:
            raise KeyError(
                f"unknown symbol '{symbol}'; available: {', '.join(self._data.symbols)}"
            ) from None

    def bar(self, symbol: str, index: int | None = None) -> Bar:
        index = self.clock.now if index is None else index
        return self._check(symbol, index)[index]

    def label(self, index: int | None = None) -> str:
        index = self.clock.now if index is None else index
        if index > self.clock.now:
            raise LookAheadError("no look-ahead")
        return self._data.labels[index]

    def history(self, symbol: str, bars: int) -> list[tuple[str, Bar]]:
        """The last ``bars`` bars up to and including now, oldest first."""
        now = self.clock.now
        series = self._check(symbol, now)
        first = max(0, now - max(1, bars) + 1)
        return [(self._data.labels[i], series[i]) for i in range(first, now + 1)]

    def closes(self, symbol: str, bars: int) -> list[float]:
        return [b.close for _, b in self.history(symbol, bars)]
