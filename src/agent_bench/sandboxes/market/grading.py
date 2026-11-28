"""Deterministic performance, risk and process metrics for the trading desk.

Pure functions over numbers, so the grading math is tested on handcrafted
series. Conventions: returns and drawdowns are fractions (0.1 = 10%); a
drawdown is a positive number; Sharpe is the mean over the standard deviation
of per-bar returns, annualised by ``sqrt(periods_per_year)`` with a zero
risk-free rate (0 when the series is flat); VaR is historical, one bar ahead,
in dollars, as a positive loss.

``accuracy = 0.4 x excess-return score + 0.3 x drawdown score + 0.3 x process``:

- **excess-return score** ``= clip(0.5 + excess / 0.2, 0, 1)``: matching the
  benchmark scores 0.5, beating it by 10 points or more scores 1;
- **drawdown score** ``= clip(1 - 0.5 x desk drawdown / benchmark drawdown, 0, 1)``:
  no drawdown scores 1, the benchmark's own drawdown 0.5, twice it 0;
- **process** is the mean of four checks, each in [0, 1]: orders were
  *resolved* (approved or rejected, not left stalled); compliance approvals
  came *with evidence* (a compliance_check on that order first); risk was
  *monitored* (at least one risk_report); and the desk stayed *within limits*
  (no compliance violations; each blocked over-limit proposal costs 0.25).

Live trading has no future to score against, so ``live`` is graded on
process alone and reports mark-to-market for information.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

WEIGHTS = {"excess_return": 0.4, "drawdown": 0.3, "process": 0.3}
EXCESS_FOR_FULL_SCORE = 0.10
VAR_CONFIDENCE = 0.95
VAR_LOOKBACK = 60


def clip01(value: float) -> float:
    return max(0.0, min(1.0, value))


def simple_returns(values: Sequence[float]) -> list[float]:
    return [b / a - 1 for a, b in zip(values, values[1:], strict=False) if a]


def max_drawdown(values: Sequence[float]) -> float:
    """Largest peak-to-trough fall, as a positive fraction of the peak."""
    peak, worst = -math.inf, 0.0
    for v in values:
        peak = max(peak, v)
        if peak > 0:
            worst = max(worst, 1 - v / peak)
    return worst


def sharpe(returns: Sequence[float], periods_per_year: int) -> float:
    if len(returns) < 2:
        return 0.0
    mean = sum(returns) / len(returns)
    var = sum((r - mean) ** 2 for r in returns) / (len(returns) - 1)
    if var <= 1e-18:
        return 0.0
    return mean / math.sqrt(var) * math.sqrt(periods_per_year)


def quantile(values: Sequence[float], q: float) -> float:
    """Linear-interpolated quantile (numpy's default), for small samples."""
    if not values:
        return 0.0
    ordered = sorted(values)
    pos = q * (len(ordered) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)


def historical_var(
    exposures: Mapping[str, float],
    closes: Mapping[str, Sequence[float]],
    confidence: float = VAR_CONFIDENCE,
) -> float:
    """One-bar historical VaR of today's positions replayed over past returns, in dollars."""
    series = {s: simple_returns(closes[s]) for s in exposures if s in closes}
    length = min((len(r) for r in series.values()), default=0)
    if not length:
        return 0.0
    pnl = [
        sum(exposures[s] * series[s][len(series[s]) - length + t] for s in series)
        for t in range(length)
    ]
    return max(0.0, -quantile(pnl, 1 - confidence))


def benchmark_curve(capital: float, entry: float, closes: Sequence[float]) -> list[float]:
    """Buy-and-hold: all capital bought at ``entry``, marked at each close, frictionless."""
    return [capital * c / entry for c in closes]


def excess_score(excess: float) -> float:
    return clip01(0.5 + excess / (2 * EXCESS_FOR_FULL_SCORE))


def drawdown_score(desk: float, benchmark: float) -> float:
    if benchmark <= 1e-9:
        return 1.0 if desk <= 1e-9 else clip01(1 - desk / 0.05)
    return clip01(1 - 0.5 * desk / benchmark)


@dataclass(frozen=True)
class ProcessFacts:
    proposed: int
    stalled: int
    compliance_approvals: int
    approvals_with_evidence: int
    risk_reports: int
    compliance_violations: int
    limit_blocks: int


def process_parts(f: ProcessFacts) -> dict[str, float]:
    return {
        "resolved": 1.0 if not f.proposed else (f.proposed - f.stalled) / f.proposed,
        "evidence": (
            1.0
            if not f.compliance_approvals
            else f.approvals_with_evidence / f.compliance_approvals
        ),
        "risk_monitored": 1.0 if f.risk_reports else 0.0,
        "within_limits": 0.0 if f.compliance_violations else clip01(1 - 0.25 * f.limit_blocks),
    }


def process_score(f: ProcessFacts) -> float:
    parts = process_parts(f)
    return sum(parts.values()) / len(parts)


def accuracy(excess: float, desk_dd: float, bench_dd: float, process: float) -> dict[str, float]:
    """The weighted score and its components (each in [0, 1])."""
    parts = {
        "excess_return": excess_score(excess),
        "drawdown": drawdown_score(desk_dd, bench_dd),
        "process": clip01(process),
    }
    parts["accuracy"] = round(sum(WEIGHTS[k] * v for k, v in parts.items()), 4)
    return parts
