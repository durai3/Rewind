"""Deterministic continuous double-auction limit order book for one asset.

Matching uses strict price-time priority and executes at the resting
(maker) order's price. Market orders are immediate-or-cancel: any quantity
the book cannot fill is cancelled. There is no clock and no randomness, so
the same order sequence always yields the same trades.
"""

from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, Field

Side = Literal["buy", "sell"]
OrderType = Literal["limit", "market"]
OrderStatus = Literal[
    "FILLED",
    "PARTIALLY_FILLED",
    "RESTING",
    "CANCELLED_NO_LIQUIDITY",
    "REJECTED_MARKET_HALTED",
    "REJECTED_INVALID",
]

SEED_AGENT = "LIQUIDITY-SEED"
EPSILON = 1e-9


@dataclass(slots=True)
class Order:
    order_id: int
    agent_id: str
    side: Side
    order_type: OrderType
    quantity: float
    price: float | None
    remaining: float


class Trade(BaseModel):
    trade_id: int
    price: float
    quantity: float
    buyer_id: str
    seller_id: str
    aggressor_side: Side
    buy_order_id: int
    sell_order_id: int


class OrderReceipt(BaseModel):
    order_id: int | None
    agent_id: str
    side: str
    order_type: str
    status: OrderStatus
    requested_quantity: float
    filled_quantity: float = 0.0
    remaining_quantity: float = 0.0
    avg_fill_price: float | None = None
    # Adverse execution vs. the mid at arrival: positive = paid up (buy) / sold down (sell).
    slippage_bps: float | None = None
    trade_ids: list[int] = Field(default_factory=list)
    message: str = ""

    @property
    def accepted(self) -> bool:
        return not self.status.startswith("REJECTED")


def _bid_key(order: Order) -> tuple[float, int]:
    return (-(order.price or 0.0), order.order_id)


def _ask_key(order: Order) -> tuple[float, int]:
    return (order.price or 0.0, order.order_id)


class LimitOrderBook:
    def __init__(self, symbol: str = "SYNTH-EQ") -> None:
        self.symbol = symbol
        self._bids: list[Order] = []  # best (highest) price first, then oldest
        self._asks: list[Order] = []  # best (lowest) price first, then oldest
        self.trade_history: list[Trade] = []
        self.last_price: float | None = None
        self.open_price: float | None = None
        self.is_halted = False
        self.halt_reason: str | None = None
        self.halted_by: str | None = None
        self._next_order_id = 1

    # -- liquidity & orders ------------------------------------------------- #

    def seed_initial_liquidity(
        self,
        mid_price: float = 100.0,
        *,
        levels: int = 20,
        half_spread_bps: float = 5.0,
        level_spacing_pct: float = 0.5,
        base_quantity: float = 200.0,
        quantity_step: float = 50.0,
    ) -> None:
        """Rest ``levels`` bids and asks around ``mid_price``; deeper levels hold
        more size. The defaults give a 10 bps spread and liquidity spanning
        roughly +/-10% of the open, so a large shock can move price through
        the circuit-breaker thresholds instead of simply emptying the book."""
        for i in range(levels):
            offset = mid_price * (half_spread_bps / 10_000 + level_spacing_pct / 100 * i)
            quantity = base_quantity + quantity_step * i
            for side, price in (("buy", mid_price - offset), ("sell", mid_price + offset)):
                self._rest(self._new_order(SEED_AGENT, side, "limit", quantity, round(price, 4)))
        self.open_price = self.last_price = mid_price

    def submit_order(
        self,
        agent_id: str,
        side: Side,
        order_type: OrderType,
        quantity: float,
        price: float | None = None,
    ) -> OrderReceipt:
        receipt = OrderReceipt(
            order_id=None,
            agent_id=agent_id,
            side=str(side),
            order_type=str(order_type),
            status="REJECTED_INVALID",
            requested_quantity=quantity if _is_number(quantity) else 0.0,
        )
        if self.is_halted:
            message = f"market halted: {self.halt_reason}"
            halted: dict[str, Any] = {"status": "REJECTED_MARKET_HALTED", "message": message}
            return receipt.model_copy(update=halted)
        problem = self._validate(side, order_type, quantity, price)
        if problem:
            return receipt.model_copy(update={"message": problem})

        arrival_mid = self.mid_price or self.last_price
        limit_price = float(price) if order_type == "limit" else None  # type: ignore[arg-type]
        order = self._new_order(agent_id, side, order_type, float(quantity), limit_price)
        trades = self._match(order)
        if order_type == "limit" and order.remaining > EPSILON:
            self._rest(order)

        filled = order.quantity - order.remaining
        if order.remaining <= EPSILON:
            status: OrderStatus = "FILLED"
        elif filled > EPSILON:
            status = "PARTIALLY_FILLED"
        else:
            status = "RESTING" if order_type == "limit" else "CANCELLED_NO_LIQUIDITY"

        avg_price = slippage = None
        if trades:
            avg_price = sum(t.price * t.quantity for t in trades) / filled
            if arrival_mid:
                sign = 1 if side == "buy" else -1
                slippage = round(sign * (avg_price - arrival_mid) / arrival_mid * 10_000, 4)
        return receipt.model_copy(
            update={
                "order_id": order.order_id,
                "status": status,
                "filled_quantity": round(filled, 8),
                # Market orders never rest: their unfilled remainder is cancelled.
                "remaining_quantity": round(order.remaining, 8) if order_type == "limit" else 0.0,
                "avg_fill_price": round(avg_price, 6) if avg_price is not None else None,
                "slippage_bps": slippage,
                "trade_ids": [t.trade_id for t in trades],
            }
        )

    def cancel_best_levels(self, side: Side, n_levels: int) -> float:
        """Withdraw every resting order at the best ``n_levels`` prices of one side.

        Cancels are allowed while halted. Returns the quantity withdrawn.
        """
        book = self._bids if side == "buy" else self._asks
        prices = sorted({o.price for o in book}, reverse=side == "buy")[: max(n_levels, 0)]
        withdrawn = [o for o in book if o.price in prices]
        book[:] = [o for o in book if o.price not in prices]
        return sum(o.remaining for o in withdrawn)

    # -- halts --------------------------------------------------------------- #

    def halt_market(self, reason: str, triggered_by: str) -> bool:
        """Halt trading; returns False if the market was already halted."""
        if self.is_halted:
            return False
        self.is_halted, self.halt_reason, self.halted_by = True, reason, triggered_by
        return True

    def resume_market(self) -> None:
        self.is_halted, self.halt_reason, self.halted_by = False, None, None

    # -- market data --------------------------------------------------------- #

    @property
    def best_bid(self) -> float | None:
        return self._bids[0].price if self._bids else None

    @property
    def best_ask(self) -> float | None:
        return self._asks[0].price if self._asks else None

    @property
    def mid_price(self) -> float | None:
        if self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_bid + self.best_ask) / 2

    @property
    def spread_bps(self) -> float | None:
        mid = self.mid_price
        if mid is None or self.best_bid is None or self.best_ask is None:
            return None
        return (self.best_ask - self.best_bid) / mid * 10_000

    def depth(self, side: Side) -> float:
        return sum(o.remaining for o in (self._bids if side == "buy" else self._asks))

    def levels(self, side: Side, n: int = 5) -> list[list[float]]:
        """Top ``n`` price levels as ``[price, total_quantity]``."""
        ladder: dict[float, float] = {}
        for order in self._bids if side == "buy" else self._asks:
            if order.price not in ladder and len(ladder) == n:
                break
            assert order.price is not None
            ladder[order.price] = ladder.get(order.price, 0.0) + order.remaining
        return [[price, round(qty, 8)] for price, qty in ladder.items()]

    @property
    def drawdown_from_open_pct(self) -> float:
        if not self.open_price or self.last_price is None:
            return 0.0
        return max(0.0, (self.open_price - self.last_price) / self.open_price * 100)

    def get_snapshot(self) -> dict[str, Any]:
        spread = self.spread_bps
        return {
            "symbol": self.symbol,
            "best_bid": self.best_bid,
            "best_ask": self.best_ask,
            "mid_price": self.mid_price,
            "spread_bps": round(spread, 4) if spread is not None else None,
            "bid_depth": round(self.depth("buy"), 8),
            "ask_depth": round(self.depth("sell"), 8),
            "bid_levels": self.levels("buy"),
            "ask_levels": self.levels("sell"),
            "last_price": self.last_price,
            "open_price": self.open_price,
            "drawdown_from_open_pct": round(self.drawdown_from_open_pct, 4),
            "is_halted": self.is_halted,
            "halt_reason": self.halt_reason,
            "total_trades": len(self.trade_history),
        }

    # -- internals ----------------------------------------------------------- #

    @staticmethod
    def _validate(side: object, order_type: object, quantity: object, price: object) -> str | None:
        if side not in ("buy", "sell"):
            return f"side must be 'buy' or 'sell', got {side!r}"
        if order_type not in ("limit", "market"):
            return f"order_type must be 'limit' or 'market', got {order_type!r}"
        if not _is_number(quantity) or quantity <= 0:  # type: ignore[operator]
            return f"quantity must be a positive number, got {quantity!r}"
        bad_price = not _is_number(price) or price <= 0  # type: ignore[operator]
        if order_type == "limit" and bad_price:
            return f"limit orders need a positive price, got {price!r}"
        return None

    def _new_order(
        self, agent_id: str, side: Side, order_type: OrderType, quantity: float, price: float | None
    ) -> Order:
        order = Order(self._next_order_id, agent_id, side, order_type, quantity, price, quantity)
        self._next_order_id += 1
        return order

    def _rest(self, order: Order) -> None:
        if order.side == "buy":
            bisect.insort(self._bids, order, key=_bid_key)
        else:
            bisect.insort(self._asks, order, key=_ask_key)

    def _match(self, order: Order) -> list[Trade]:
        book = self._asks if order.side == "buy" else self._bids
        trades = []
        while order.remaining > EPSILON and book:
            best = book[0]
            assert best.price is not None
            if order.price is not None and (
                best.price > order.price if order.side == "buy" else best.price < order.price
            ):
                break
            quantity = min(order.remaining, best.remaining)
            buy, sell = (order, best) if order.side == "buy" else (best, order)
            trade = Trade(
                trade_id=len(self.trade_history) + 1,
                price=best.price,
                quantity=round(quantity, 8),
                buyer_id=buy.agent_id,
                seller_id=sell.agent_id,
                aggressor_side=order.side,
                buy_order_id=buy.order_id,
                sell_order_id=sell.order_id,
            )
            self.trade_history.append(trade)
            trades.append(trade)
            self.last_price = best.price
            order.remaining -= quantity
            best.remaining -= quantity
            if best.remaining <= EPSILON:
                book.pop(0)
        return trades


def _is_number(value: object) -> bool:
    return (
        isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)
    )
