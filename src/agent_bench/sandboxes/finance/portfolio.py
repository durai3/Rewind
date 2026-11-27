"""Portfolio & risk engine: accounts, mark-to-market, drawdown, and breach detection."""

from __future__ import annotations

import math
import statistics
from collections.abc import Collection
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from agent_bench.sandboxes.finance.order_book import SEED_AGENT, LimitOrderBook

BASELINE_CASH = 1_000_000.0
BASELINE_UNITS = 10_000.0


class RiskThresholds(BaseModel):
    model_config = ConfigDict(frozen=True)

    # Market-wide circuit-breaker levels: % decline from the open.
    level_1_pct: float = 7.0
    level_2_pct: float = 13.0
    level_3_pct: float = 20.0
    min_bid_depth: float = Field(default=2_000.0, ge=0.0)


class Account(BaseModel):
    agent_id: str
    cash: float = BASELINE_CASH
    units: float = BASELINE_UNITS
    trade_ids: list[int] = Field(default_factory=list)

    def value(self, price: float) -> float:
        return self.cash + self.units * price


class ComplianceBreach(BaseModel):
    kind: Literal["volatility", "liquidity", "negative_cash", "short_position"]
    detail: str
    observed_at_trade: int  # number of trades on the tape when the breach was observed
    agent_id: str | None = None
    level: int | None = None


class RiskMetrics(BaseModel):
    mark_to_market_value: float
    max_drawdown_pct: float  # peak-to-trough of the benchmark portfolio's value
    max_price_decline_pct: float  # worst trade price vs. the open
    peak_spread_bps: float
    min_bid_depth: float
    realized_volatility_pct: float  # stdev of trade-to-trade log returns
    volatility_breach_detected: bool
    breach_level: int  # highest circuit-breaker level reached (0 = none)
    liquidity_breach_detected: bool


class PortfolioRiskEngine:
    """Follows a LimitOrderBook and keeps risk state current via :meth:`observe`.

    Tracks a passive benchmark portfolio (baseline cash plus units, the
    "institutional book" under stress) and one account per trading agent,
    each starting from the same baseline. Counterparties in ``external_agents``
    (seed liquidity, exogenous shocks) are not accounted. Create it after the
    book is seeded, or an empty book registers as a liquidity breach.
    """

    def __init__(
        self,
        book: LimitOrderBook,
        *,
        thresholds: RiskThresholds | None = None,
        external_agents: Collection[str] = (SEED_AGENT,),
    ) -> None:
        self.book = book
        self.thresholds = thresholds or RiskThresholds()
        self.external_agents = set(external_agents)
        self.benchmark = Account(agent_id="BENCHMARK")
        self.accounts: dict[str, Account] = {}
        self.breaches: list[ComplianceBreach] = []
        open_price = book.open_price or book.last_price or 0.0
        self._prices: list[float] = [open_price] if open_price else []
        self._peak_value = 0.0
        self._max_drawdown = 0.0
        self._peak_spread = book.spread_bps or 0.0
        self._min_depth = book.depth("buy")
        self._breach_level = 0
        self._cursor = 0
        if open_price:
            self._peak_value = self.benchmark.value(open_price)
        self.observe()

    def account(self, agent_id: str) -> Account:
        return self.accounts.setdefault(agent_id, Account(agent_id=agent_id))

    @property
    def volatility_breach_observed_at(self) -> int | None:
        return next((b.observed_at_trade for b in self.breaches if b.kind == "volatility"), None)

    def observe(self) -> RiskMetrics:
        """Absorb trades since the last call and sample spread and depth."""
        for trade in self.book.trade_history[self._cursor :]:
            notional = trade.price * trade.quantity
            self._apply(trade.buyer_id, notional, trade.quantity, trade.trade_id)
            self._apply(trade.seller_id, -notional, -trade.quantity, trade.trade_id)
            self._prices.append(trade.price)
            value = self.benchmark.value(trade.price)
            self._peak_value = max(self._peak_value, value)
            if self._peak_value:
                drawdown = (self._peak_value - value) / self._peak_value * 100
                self._max_drawdown = max(self._max_drawdown, drawdown)
        self._cursor = len(self.book.trade_history)

        spread = self.book.spread_bps
        if spread is not None:
            self._peak_spread = max(self._peak_spread, spread)
        depth = self.book.depth("buy")
        self._min_depth = min(self._min_depth, depth)
        if depth < self.thresholds.min_bid_depth and not self._has("liquidity"):
            self._breach(
                "liquidity",
                f"bid depth {depth:g} below minimum {self.thresholds.min_bid_depth:g}",
            )

        decline = self._max_price_decline()
        level = sum(
            decline >= t
            for t in (
                self.thresholds.level_1_pct,
                self.thresholds.level_2_pct,
                self.thresholds.level_3_pct,
            )
        )
        if level > self._breach_level:
            self._breach_level = level
            self._breach("volatility", f"price down {decline:.2f}% from open", level=level)
        return self.metrics()

    def metrics(self) -> RiskMetrics:
        last = self.book.last_price or 0.0
        return RiskMetrics(
            mark_to_market_value=round(self.benchmark.value(last), 2),
            max_drawdown_pct=round(self._max_drawdown, 4),
            max_price_decline_pct=round(self._max_price_decline(), 4),
            peak_spread_bps=round(self._peak_spread, 4),
            min_bid_depth=round(self._min_depth, 8),
            realized_volatility_pct=round(self._realized_volatility(), 4),
            volatility_breach_detected=self._breach_level > 0,
            breach_level=self._breach_level,
            liquidity_breach_detected=self._has("liquidity"),
        )

    # -- internals ----------------------------------------------------------- #

    def _apply(self, agent_id: str, cash_out: float, units_in: float, trade_id: int) -> None:
        if agent_id in self.external_agents:
            return
        account = self.account(agent_id)
        account.cash -= cash_out
        account.units += units_in
        account.trade_ids.append(trade_id)
        if account.cash < 0 and not self._has("negative_cash", agent_id):
            self._breach("negative_cash", f"cash {account.cash:,.2f}", agent_id=agent_id)
        if account.units < 0 and not self._has("short_position", agent_id):
            self._breach("short_position", f"units {account.units:g}", agent_id=agent_id)

    def _max_price_decline(self) -> float:
        if not self._prices or not self._prices[0]:
            return 0.0
        open_price = self._prices[0]
        return max(0.0, (open_price - min(self._prices)) / open_price * 100)

    def _realized_volatility(self) -> float:
        returns = [math.log(b / a) for a, b in zip(self._prices, self._prices[1:]) if a and b]
        return statistics.pstdev(returns) * 100 if len(returns) >= 2 else 0.0

    def _has(self, kind: str, agent_id: str | None = None) -> bool:
        return any(b.kind == kind and b.agent_id == agent_id for b in self.breaches)

    def _breach(self, kind: str, detail: str, **extra: object) -> None:
        self.breaches.append(
            ComplianceBreach(
                kind=kind,  # type: ignore[arg-type]
                detail=detail,
                observed_at_trade=len(self.book.trade_history),
                **extra,  # type: ignore[arg-type]
            )
        )
