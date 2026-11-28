"""Live market-data providers: Yahoo Finance (default) and Alpaca (when keys are set).

Recorded windows need neither (see ``data.load_window``). The ``live`` and
``yesterday`` scenarios use ``live_provider()``: Alpaca's market-data API
when ``ALPACA_API_KEY_ID`` and ``ALPACA_API_SECRET_KEY`` are both set,
otherwise Yahoo Finance through ``yfinance`` (no key; quotes may be delayed).
``yfinance`` is an optional extra (``pip install 'agent-bench[market]'``) and
is imported only when a live scenario runs; without it, or offline, the
provider raises ``MarketDataUnavailable`` with a clear message and the
mission fails cleanly instead of trading on nothing.

Alpaca serves no index data, so ``^VIX`` is absent in Alpaca mode and the
desk sees "VIX unavailable". Every provider returns
``{symbol: {label: Bar}}`` with daily labels ``YYYY-MM-DD`` and intraday
labels ``YYYY-MM-DD HH:MM`` in US Eastern time.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import httpx

from agent_bench.sandboxes.market.catalog import BENCHMARK, TRADABLE, VIX
from agent_bench.sandboxes.market.data import Bar, MarketData, align, describe

EASTERN = ZoneInfo("America/New_York")
ALPACA_DATA_URL = "https://data.alpaca.markets"
ALPACA_KEY_ENV = ("ALPACA_API_KEY_ID", "ALPACA_API_SECRET_KEY")
BARS_PER_SESSION = 78  # 6.5 hours of 5-minute bars
YESTERDAY_STEP_BARS = 6  # one advance_day step = 30 minutes
# The session opens to the desk at 10:00 ET (bar 6), so 11 steps reach the close.
YESTERDAY_MAX_STEPS = (BARS_PER_SESSION - 1 - YESTERDAY_STEP_BARS) // YESTERDAY_STEP_BARS
LIVE_HISTORY_DAYS = 130

Series = dict[str, dict[str, Bar]]


class MarketDataUnavailable(RuntimeError):
    """Live data could not be fetched (no network, no yfinance, bad keys)."""


class MarketDataProvider(Protocol):
    name: str

    def daily(self, symbols: Sequence[str], start: str, end: str) -> Series: ...

    def intraday(self, symbols: Sequence[str], days: int) -> Series: ...

    def latest(self, symbols: Sequence[str]) -> dict[str, float]: ...


# --------------------------------------------------------------------------- #
# Yahoo Finance
# --------------------------------------------------------------------------- #


def _yfinance() -> Any:
    try:
        import yfinance
    except ImportError:
        raise MarketDataUnavailable(
            "live market data needs yfinance: pip install 'agent-bench[market]'"
        ) from None
    return yfinance


def _frame_to_series(frame: Any, symbols: Sequence[str], *, intraday: bool) -> Series:
    """Parse a ``yfinance.download(..., group_by="ticker")`` frame; NaN rows are skipped."""
    series: Series = {}
    if frame is None or getattr(frame, "empty", True):
        return series
    multi = getattr(frame.columns, "nlevels", 1) > 1
    for symbol in symbols:
        if multi:
            if symbol not in frame.columns.get_level_values(0):
                continue
            sub = frame[symbol]
        elif len(symbols) == 1:
            sub = frame
        else:
            continue
        rows: dict[str, Bar] = {}
        for stamp, row in sub.iterrows():
            values = [row.get(k) for k in ("Open", "High", "Low", "Close", "Volume")]
            if any(v is None or v != v for v in values[:4]):  # NaN != NaN
                continue
            if intraday:
                moment = stamp.to_pydatetime()
                if moment.tzinfo is not None:
                    moment = moment.astimezone(EASTERN)
                label = moment.strftime("%Y-%m-%d %H:%M")
            else:
                label = stamp.strftime("%Y-%m-%d")
            volume = values[4] if values[4] == values[4] and values[4] is not None else 0.0
            rows[label] = Bar(*(float(v) for v in values[:4]), float(volume))
        if rows:
            series[symbol] = rows
    return series


class YahooProvider:
    name = "Yahoo Finance (yfinance; quotes may be delayed)"

    def _download(self, symbols: Sequence[str], **kwargs: Any) -> Any:
        yf = _yfinance()
        try:
            return yf.download(
                list(symbols),
                auto_adjust=True,
                progress=False,
                group_by="ticker",
                threads=False,
                **kwargs,
            )
        except Exception as exc:
            raise MarketDataUnavailable(f"Yahoo Finance download failed: {exc}") from exc

    def daily(self, symbols: Sequence[str], start: str, end: str) -> Series:
        frame = self._download(symbols, start=start, end=end, interval="1d")
        return _frame_to_series(frame, symbols, intraday=False)

    def intraday(self, symbols: Sequence[str], days: int) -> Series:
        frame = self._download(symbols, period=f"{days}d", interval="5m", prepost=False)
        return _frame_to_series(frame, symbols, intraday=True)

    def latest(self, symbols: Sequence[str]) -> dict[str, float]:
        frame = self._download(symbols, period="1d", interval="1m", prepost=False)
        series = _frame_to_series(frame, symbols, intraday=True)
        return {s: bars[max(bars)].close for s, bars in series.items() if bars}


# --------------------------------------------------------------------------- #
# Alpaca
# --------------------------------------------------------------------------- #


def alpaca_keys() -> tuple[str, str] | None:
    key, secret = (os.environ.get(name, "").strip() for name in ALPACA_KEY_ENV)
    return (key, secret) if key and secret else None


class AlpacaProvider:
    """Alpaca market data (REST, IEX feed). Stocks and ETFs only: no index data such as ^VIX."""

    name = "Alpaca market data (IEX feed)"

    def __init__(
        self,
        key_id: str,
        secret: str,
        *,
        base_url: str = ALPACA_DATA_URL,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._client = httpx.Client(
            base_url=base_url,
            headers={"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret},
            timeout=20.0,
            transport=transport,
        )

    def _get(self, path: str, params: Mapping[str, str]) -> dict[str, Any]:
        try:
            response = self._client.get(path, params=params)
        except httpx.HTTPError as exc:
            raise MarketDataUnavailable(f"Alpaca request failed: {exc}") from exc
        if response.status_code != 200:
            raise MarketDataUnavailable(
                f"Alpaca HTTP {response.status_code}: {response.text[:200]}"
            )
        return response.json()

    def _bars(
        self, symbols: Sequence[str], timeframe: str, start: str, end: str | None, intraday: bool
    ) -> Series:
        stocks = [s for s in symbols if not s.startswith("^")]
        series: Series = {}
        params = {
            "symbols": ",".join(stocks),
            "timeframe": timeframe,
            "start": start,
            "adjustment": "all",
            "feed": "iex",
            "limit": "10000",
        }
        if end:
            params["end"] = end
        while True:
            body = self._get("/v2/stocks/bars", params)
            for symbol, bars in (body.get("bars") or {}).items():
                for b in bars:
                    moment = datetime.fromisoformat(b["t"].replace("Z", "+00:00"))
                    eastern = moment.astimezone(EASTERN)
                    label = eastern.strftime("%Y-%m-%d %H:%M" if intraday else "%Y-%m-%d")
                    series.setdefault(symbol, {})[label] = Bar(
                        float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"]), float(b["v"])
                    )
            token = body.get("next_page_token")
            if not token:
                return series
            params = {**params, "page_token": token}

    def daily(self, symbols: Sequence[str], start: str, end: str) -> Series:
        return self._bars(symbols, "1Day", start, end, intraday=False)

    def intraday(self, symbols: Sequence[str], days: int) -> Series:
        start = (datetime.now(UTC) - timedelta(days=days + 2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return self._bars(symbols, "5Min", start, None, intraday=True)

    def latest(self, symbols: Sequence[str]) -> dict[str, float]:
        stocks = [s for s in symbols if not s.startswith("^")]
        body = self._get("/v2/stocks/snapshots", {"symbols": ",".join(stocks), "feed": "iex"})
        out = {}
        for symbol, snap in body.items():
            trade = (snap or {}).get("latestTrade") or {}
            if trade.get("p"):
                out[symbol] = float(trade["p"])
        return out


def live_provider() -> MarketDataProvider:
    keys = alpaca_keys()
    return AlpacaProvider(*keys) if keys else YahooProvider()


# --------------------------------------------------------------------------- #
# Live and yesterday market data
# --------------------------------------------------------------------------- #


def _need(series: Series) -> None:
    if not series.get(BENCHMARK):
        raise MarketDataUnavailable(
            f"no {BENCHMARK} data from the live provider (offline, or the market feed is down)"
        )


def live_data(provider: MarketDataProvider, today: date | None = None) -> MarketData:
    """Daily history to today, with the last bar's close set to the latest quote."""
    today = today or datetime.now(EASTERN).date()
    start = (today - timedelta(days=LIVE_HISTORY_DAYS)).isoformat()
    series = provider.daily([*TRADABLE, VIX], start, (today + timedelta(days=1)).isoformat())
    _need(series)
    labels, bars, tradable, vix = align(series, tradable=TRADABLE, vix=VIX)
    try:
        quotes = provider.latest(tradable)
    except MarketDataUnavailable:
        quotes = {}
    for symbol, price in quotes.items():
        if symbol in bars:
            last = bars[symbol][-1]
            bars[symbol] = bars[symbol][:-1] + (
                Bar(last.open, max(last.high, price), min(last.low, price), price, last.volume),
            )
    return MarketData(
        labels=labels,
        bars=bars,
        start=len(labels) - 1,
        tradable=tradable,
        benchmark=BENCHMARK,
        vix=vix,
        descriptions={s: describe(s) for s in tradable},
        step_name="live",
        source=f"live: {provider.name}",
    )


def yesterday_data(provider: MarketDataProvider, now: datetime | None = None) -> MarketData:
    """The last complete US session in 5-minute bars, opening at 10:00 ET.

    Earlier sessions in the download stay as look-back. A session still in
    progress (today, before the close) is not "yesterday" and is left out.
    """
    now = (now or datetime.now(EASTERN)).astimezone(EASTERN)
    series = provider.intraday([*TRADABLE, VIX], days=5)
    _need(series)
    labels, bars, tradable, vix = align(series, tradable=TRADABLE, vix=VIX)
    sessions = sorted({t[:10] for t in labels})
    complete = [
        d
        for d in sessions
        if d < now.date().isoformat() or max(t for t in labels if t.startswith(d)) >= f"{d} 15:55"
    ]
    if not complete:
        raise MarketDataUnavailable("no complete US session in the intraday data")
    session = complete[-1]
    keep = [i for i, t in enumerate(labels) if t[:10] <= session]
    labels = tuple(labels[i] for i in keep)
    bars = {s: tuple(b[i] for i in keep) for s, b in bars.items()}
    first = next(i for i, t in enumerate(labels) if t.startswith(session))
    return MarketData(
        labels=labels,
        bars=bars,
        start=min(first + YESTERDAY_STEP_BARS, len(labels) - 1),
        tradable=tradable,
        benchmark=BENCHMARK,
        vix=vix,
        descriptions={s: describe(s) for s in tradable},
        periods_per_year=252 * BARS_PER_SESSION,
        step_bars=YESTERDAY_STEP_BARS,
        step_name="30 minutes",
        source=f"yesterday: {provider.name}, 5-minute bars of {session}",
    )
