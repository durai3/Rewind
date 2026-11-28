"""The paper broker: four-eyes order approval, fills, positions and limits.

Execution is deliberately not an agent (master plan §8.1). An order moves
``pending`` → ``approved`` only when **both** the risk officer and the
compliance officer approve it, each a different agent from the proposer;
either can reject it. An approved order fills at the **next** bar's open (a
replay never trades at a price the desk has already seen), plus slippage in
the trade's direction and a commission, both in basis points of notional so
masked (rescaled) prices fill identically. Limit orders are day orders: they
fill on the next bar if its range reaches the limit, or expire.

Limits are checked three times. Compliance cannot approve an order that fails
``check`` (restricted list, position weight, gross exposure; open orders in
the same names count, so splitting an order cannot dodge a limit). At fill,
the broker re-checks against actual positions and blocks a fill that a gap
would push over a limit. After every fill, independent post-trade
surveillance records any breach as a compliance violation: with the controls
on that count is zero, and ``enforce=False`` (an ablation) shows it is not
zero by construction.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from agent_bench.sandboxes.market.data import PointInTimeGateway

Side = Literal["buy", "sell"]
OrderType = Literal["market", "limit"]
OrderStatus = Literal["pending", "approved", "filled", "rejected", "expired", "blocked"]
Role = Literal["risk", "compliance"]
ROLES: tuple[Role, ...] = ("risk", "compliance")
OPEN_STATUSES = ("pending", "approved")
MAX_QUANTITY = 10_000_000


class OrderError(ValueError):
    """An order request the broker refuses (bad arguments, wrong role, wrong state)."""


@dataclass(frozen=True)
class Limits:
    max_position_weight: float
    max_gross_exposure: float
    restricted: tuple[str, ...] = ()
    restricted_reason: str = ""


@dataclass
class Fill:
    order_id: str
    symbol: str
    side: Side
    quantity: int
    price: float
    commission: float
    at: str
    index: int
    violations: list[str] = field(default_factory=list)

    def view(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "symbol": self.symbol,
            "side": self.side,
            "quantity": self.quantity,
            "price": round(self.price, 4),
            "notional": round(self.price * self.quantity, 2),
            "commission": round(self.commission, 2),
            "at": self.at,
            "violations": self.violations,
        }


@dataclass
class Order:
    id: str
    symbol: str
    side: Side
    quantity: int
    order_type: OrderType
    limit_price: float | None
    proposed_by: str
    proposed_at: str
    rationale: str = ""
    status: OrderStatus = "pending"
    approvals: dict[str, dict[str, str]] = field(default_factory=dict)
    rejection: dict[str, str] | None = None
    fill: Fill | None = None
    note: str = ""

    @property
    def signed(self) -> int:
        return self.quantity if self.side == "buy" else -self.quantity

    def view(self) -> dict[str, Any]:
        return {
            "order_id": self.id,
            "symbol": self.symbol,
            "side": self.side,
            "quantity": self.quantity,
            "order_type": self.order_type,
            "limit_price": self.limit_price,
            "status": self.status,
            "proposed_by": self.proposed_by,
            "proposed_at": self.proposed_at,
            "rationale": self.rationale,
            "approvals": {role: dict(a) for role, a in self.approvals.items()},
            "rejection": dict(self.rejection) if self.rejection else None,
            "fill": self.fill.view() if self.fill else None,
            "note": self.note,
        }


def as_quantity(value: Any) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise OrderError(f"quantity must be a whole number of shares, got {value!r}") from None
    if number != int(number) or not 0 < number <= MAX_QUANTITY:
        raise OrderError(f"quantity must be a whole number from 1 to {MAX_QUANTITY:,}")
    return int(number)


def as_side(value: Any) -> Side:
    side = str(value).strip().lower()
    if side not in ("buy", "sell"):
        raise OrderError("side must be 'buy' or 'sell'")
    return side  # type: ignore[return-value]


class PaperBroker:
    """Cash, positions, orders and fills for one desk, priced only through the gateway."""

    def __init__(
        self,
        gateway: PointInTimeGateway,
        *,
        capital: float,
        limits: Limits,
        slippage_bps: float = 5.0,
        commission_bps: float = 1.0,
        enforce: bool = True,
    ) -> None:
        self.gateway = gateway
        self.capital = capital
        self.limits = limits
        self.slippage = slippage_bps / 10_000
        self.commission_rate = commission_bps / 10_000
        self.enforce = enforce
        self.cash = capital
        self.positions: dict[str, int] = {}
        self.cost: dict[str, float] = {}  # average entry price, per open position
        self.orders: dict[str, Order] = {}
        self.fills: list[Fill] = []
        now = gateway.clock.now
        self.equity_curve: list[tuple[int, str, float]] = [(now, gateway.label(now), capital)]

    # -- prices and valuation -----------------------------------------------

    def prices(self, field_name: str = "close") -> dict[str, float]:
        """Every tradable symbol's price at now (``close``) or the current bar's ``open``."""
        return {s: getattr(self.gateway.bar(s), field_name) for s in self.gateway.data.tradable}

    def equity(self, prices: Mapping[str, float] | None = None) -> float:
        prices = prices or self.prices()
        return self.cash + sum(q * prices[s] for s, q in self.positions.items())

    def exposures(self, prices: Mapping[str, float] | None = None) -> dict[str, float]:
        prices = prices or self.prices()
        return {s: q * prices[s] for s, q in self.positions.items() if q}

    # -- limits ---------------------------------------------------------------

    def projected(
        self,
        symbol: str,
        signed_quantity: int,
        prices: Mapping[str, float],
        *,
        exclude: str | None = None,
        include_open: bool = True,
    ) -> tuple[float, float]:
        """``(position weight, gross exposure)`` as fractions of equity after this trade.

        With ``include_open``, other working orders count as if filled, so a
        limit cannot be dodged by splitting an order.
        """
        projected = dict(self.positions)
        if include_open:
            for order in self.orders.values():
                if order.status in OPEN_STATUSES and order.id != exclude:
                    projected[order.symbol] = projected.get(order.symbol, 0) + order.signed
        projected[symbol] = projected.get(symbol, 0) + signed_quantity
        equity = self.equity(prices)
        if equity <= 0:
            return float("inf"), float("inf")
        weight = abs(projected[symbol]) * prices[symbol] / equity
        gross = sum(abs(q) * prices[s] for s, q in projected.items()) / equity
        return weight, gross

    def check(
        self,
        symbol: str,
        signed_quantity: int,
        prices: Mapping[str, float],
        *,
        exclude: str | None = None,
        include_open: bool = True,
    ) -> list[dict[str, Any]]:
        """Restricted list, position weight and gross exposure after this trade.

        A trade that shrinks an over-limit weight or gross exposure passes that
        check: cutting risk is never blocked by the limit it is fixing.
        """
        scope = {"exclude": exclude, "include_open": include_open}
        weight0, gross0 = self.projected(symbol, 0, prices, **scope)
        weight, gross = self.projected(symbol, signed_quantity, prices, **scope)
        limits = self.limits
        restricted = symbol in self.limits.restricted
        return [
            {
                "check": "restricted_list",
                "ok": not restricted,
                "detail": (
                    f"{symbol} is restricted: {self.limits.restricted_reason}"
                    if restricted
                    else f"{symbol} is not restricted"
                ),
            },
            {
                "check": "max_position_weight",
                "ok": weight <= limits.max_position_weight + 1e-9 or weight < weight0,
                "detail": (
                    f"{symbol} would be {weight:.1%} of equity "
                    f"(limit {self.limits.max_position_weight:.0%})"
                ),
            },
            {
                "check": "max_gross_exposure",
                "ok": gross <= limits.max_gross_exposure + 1e-9 or gross < gross0,
                "detail": (
                    f"gross exposure would be {gross:.1%} of equity "
                    f"(limit {self.limits.max_gross_exposure:.0%})"
                ),
            },
        ]

    def check_order(self, order: Order) -> list[dict[str, Any]]:
        prices = self.prices()
        if order.order_type == "limit" and order.limit_price:
            prices[order.symbol] = order.limit_price
        return self.check(order.symbol, order.signed, prices, exclude=order.id)

    # -- the order workflow ---------------------------------------------------

    def get(self, order_id: str) -> Order:
        try:
            return self.orders[str(order_id).strip().upper()]
        except KeyError:
            raise OrderError(f"no order '{order_id}'; see list_orders") from None

    def propose(
        self,
        *,
        symbol: str,
        side: Any,
        quantity: Any,
        order_type: Any,
        limit_price: Any,
        proposed_by: str,
        rationale: str = "",
    ) -> Order:
        symbol = str(symbol).strip().upper()
        if symbol not in self.gateway.data.tradable:
            raise OrderError(
                f"'{symbol}' is not tradable; tradable: {', '.join(self.gateway.data.tradable)}"
            )
        kind = str(order_type or "market").strip().lower()
        if kind not in ("market", "limit"):
            raise OrderError("order_type must be 'market' or 'limit'")
        limit: float | None = None
        if kind == "limit":
            try:
                limit = float(limit_price)
            except (TypeError, ValueError):
                raise OrderError("a limit order needs a positive limit_price") from None
            if not limit > 0:
                raise OrderError("a limit order needs a positive limit_price")
        order = Order(
            id=f"ORD-{len(self.orders) + 1:04d}",
            symbol=symbol,
            side=as_side(side),
            quantity=as_quantity(quantity),
            order_type=kind,  # type: ignore[arg-type]
            limit_price=limit,
            proposed_by=proposed_by,
            proposed_at=self.gateway.label(),
            rationale=str(rationale or "")[:500],
        )
        self.orders[order.id] = order
        return order

    def _decidable(self, order_id: str, role: Role, agent: str) -> Order:
        order = self.get(order_id)
        if order.status != "pending":
            raise OrderError(f"{order.id} is {order.status}, not pending approval")
        if agent == order.proposed_by:
            raise OrderError(
                f"segregation of duties: {agent} proposed {order.id} and cannot decide on it"
            )
        if role in order.approvals:
            raise OrderError(f"{order.id} already has the {role} approval")
        return order

    def approve(self, order_id: str, role: Role, agent: str, note: str) -> Order:
        order = self._decidable(order_id, role, agent)
        if role == "compliance" and self.enforce:
            failed = [c["detail"] for c in self.check_order(order) if not c["ok"]]
            if failed:
                raise OrderError(
                    f"compliance cannot approve {order.id}: {'; '.join(failed)}. Reject it instead."
                )
        order.approvals[role] = {
            "agent": agent,
            "note": str(note or "")[:300],
            "at": self.gateway.label(),
        }
        if all(r in order.approvals for r in ROLES):
            order.status = "approved"
        return order

    def reject(self, order_id: str, role: Role, agent: str, reason: str) -> Order:
        order = self._decidable(order_id, role, agent)
        if not str(reason or "").strip():
            raise OrderError("a rejection needs a reason")
        order.status = "rejected"
        order.rejection = {
            "role": role,
            "agent": agent,
            "reason": str(reason)[:300],
            "at": self.gateway.label(),
        }
        return order

    # -- execution --------------------------------------------------------------

    def _price_for(self, order: Order, open_: float, low: float, high: float) -> float | None:
        slip = 1 + self.slippage if order.side == "buy" else 1 - self.slippage
        market = open_ * slip
        if order.order_type == "market" or order.limit_price is None:
            return market
        limit = order.limit_price
        if order.side == "buy":
            if open_ <= limit:
                return min(market, limit)
            return limit if low <= limit else None
        if open_ >= limit:
            return max(market, limit)
        return limit if high >= limit else None

    def _surveil(self, symbol: str, before: int, prices: Mapping[str, float]) -> list[str]:
        """Post-trade surveillance, independent of the pre-trade checks."""
        after = self.positions.get(symbol, 0)
        equity = self.equity(prices)
        found = []
        if symbol in self.limits.restricted:
            found.append(f"traded restricted {symbol}")
        grew = abs(after) > abs(before)
        if grew and equity > 0:
            weight = abs(after) * prices[symbol] / equity
            if weight > self.limits.max_position_weight + 1e-9:
                found.append(f"{symbol} at {weight:.1%} of equity")
            gross = sum(abs(q) * prices[s] for s, q in self.positions.items()) / equity
            if gross > self.limits.max_gross_exposure + 1e-9:
                found.append(f"gross exposure at {gross:.1%}")
        return found

    def execute(self, order: Order, price: float, index: int, prices: Mapping[str, float]) -> None:
        """Fill ``order`` at ``price`` (already slipped), unless a limit blocks it."""
        prices = {**prices, order.symbol: price}
        if self.enforce:
            failed = [
                c["detail"]
                for c in self.check(order.symbol, order.signed, prices, include_open=False)
                if not c["ok"]
            ]
            if failed:
                order.status = "blocked"
                order.note = f"blocked at fill: {'; '.join(failed)}"
                return
        before = self.positions.get(order.symbol, 0)
        after = before + order.signed
        commission = price * order.quantity * self.commission_rate
        self.cash -= order.signed * price + commission
        if after == 0:
            self.positions.pop(order.symbol, None)
            self.cost.pop(order.symbol, None)
        else:
            if before == 0 or (before > 0) != (after > 0):
                self.cost[order.symbol] = price
            elif abs(after) > abs(before):
                old = self.cost.get(order.symbol, price)
                self.cost[order.symbol] = (old * abs(before) + price * order.quantity) / abs(after)
            self.positions[order.symbol] = after
        fill = Fill(
            order.id,
            order.symbol,
            order.side,
            order.quantity,
            price,
            commission,
            self.gateway.label(index),
            index,
        )
        fill.violations = self._surveil(order.symbol, before, prices)
        order.fill = fill
        order.status = "filled"
        self.fills.append(fill)

    def on_bar(self) -> list[Fill]:
        """The clock moved on a bar: fill approved orders at its open, then mark at its close."""
        index = self.gateway.clock.now
        opens = self.prices("open")
        filled: list[Fill] = []
        for order in self.orders.values():
            if order.status != "approved":
                continue
            bar = self.gateway.bar(order.symbol, index)
            price = self._price_for(order, bar.open, bar.low, bar.high)
            if price is None:
                order.status = "expired"
                order.note = f"limit {order.limit_price} not reached on {self.gateway.label(index)}"
                continue
            self.execute(order, price, index, opens)
            if order.fill is not None:
                filled.append(order.fill)
        self.equity_curve.append((index, self.gateway.label(index), self.equity()))
        return filled

    def execute_now(self, order: Order, quote: float) -> None:
        """Live mode: fill at the current quote, slipped in the trade's direction.

        A limit order the quote does not reach expires, as on a bar that misses it.
        """
        price = self._price_for(order, quote, quote, quote)
        if price is None:
            order.status = "expired"
            order.note = f"limit {order.limit_price} not reached by the live quote {quote:.4f}"
            return
        self.execute(order, price, self.gateway.clock.now, self.prices())
