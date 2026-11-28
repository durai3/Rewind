#!/usr/bin/env python3
"""Download the Crisis Replay windows from Yahoo Finance into committed CSVs.

    pip install -e '.[market]'
    python3 scripts/fetch_market_data.py            # every window
    python3 scripts/fetch_market_data.py svb-2023   # one window

Daily OHLCV with auto-adjusted prices (splits and dividends folded into the
price), for the desk's universe plus ^VIX (information only). Each window keeps
``LOOKBACK_DAYS`` sessions before its start so agents can read history.
Output: ``src/agent_bench/sandboxes/market/data/<window>.csv`` and
``manifest.json``. A symbol or window that fails to download is dropped and
recorded in the manifest, never padded. Adjusted prices drift as later
dividends are paid, so the committed files are a snapshot: re-fetching
changes levels slightly (returns barely).
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_bench.sandboxes.market.catalog import (  # noqa: E402
    LOOKBACK_DAYS,
    TRADABLE,
    VIX,
    WINDOWS,
)
from agent_bench.sandboxes.market.data import write_csv  # noqa: E402
from agent_bench.sandboxes.market.providers import YahooProvider  # noqa: E402

OUT = ROOT / "src" / "agent_bench" / "sandboxes" / "market" / "data"
# Calendar days to request before a start so LOOKBACK_DAYS sessions survive holidays.
LOOKBACK_CALENDAR_DAYS = 100


def fetch_window(provider: YahooProvider, window_id: str) -> dict[str, object]:
    window = WINDOWS[window_id]
    start = date.fromisoformat(window.start) - timedelta(days=LOOKBACK_CALENDAR_DAYS)
    end = date.fromisoformat(window.end) + timedelta(days=1)  # Yahoo's end is exclusive
    symbols = [*TRADABLE, VIX]
    series = provider.daily(symbols, start.isoformat(), end.isoformat())
    dropped = sorted(s for s in symbols if not series.get(s))
    present = [s for s in symbols if series.get(s)]
    if not present:
        raise RuntimeError("no data")
    dates = sorted(set.intersection(*(set(series[s]) for s in present)))
    in_window = [d for d in dates if window.start <= d <= window.end]
    if not in_window:
        raise RuntimeError("no sessions inside the window")
    first = dates.index(in_window[0])
    keep = dates[max(0, first - LOOKBACK_DAYS) : dates.index(in_window[-1]) + 1]
    rows = [
        (d, s, b.open, b.high, b.low, b.close, b.volume)
        for d in keep
        for s in present
        for b in (series[s][d],)
    ]
    (OUT / f"{window_id}.csv").write_text(write_csv(rows), encoding="utf-8")
    print(f"{window_id}: {len(present)} symbols x {len(keep)} sessions, dropped {dropped}")
    return {
        "start": window.start,
        "end": window.end,
        "first_session": keep[0],
        "first_in_window": in_window[0],
        "last_session": keep[-1],
        "lookback_sessions": first - max(0, first - LOOKBACK_DAYS),
        "sessions": len(keep),
        "symbols": present,
        "dropped": dropped,
    }


def main(argv: list[str]) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    manifest_path = OUT / "manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    windows = manifest.setdefault("windows", {})
    failed = manifest.setdefault("failed", {})
    provider = YahooProvider()
    for window_id in argv or list(WINDOWS):
        try:
            windows[window_id] = fetch_window(provider, window_id)
            failed.pop(window_id, None)
        except Exception as exc:  # a window that cannot be fetched is dropped, and said so
            failed[window_id] = f"{type(exc).__name__}: {exc}"
            windows.pop(window_id, None)
            print(f"{window_id}: FAILED ({failed[window_id]})")
    manifest.update(
        {
            "source": "Yahoo Finance via yfinance, daily bars, auto_adjust=True",
            "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "lookback_sessions": LOOKBACK_DAYS,
            "note": "Paper-trading research data. Not investment advice.",
        }
    )
    manifest_path.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
