"""MarketSandbox: the AI Trading & Risk Desk on real US-equity data, paper only.

The desk manages a $1,000,000 paper portfolio over the universe in
``catalog.UNIVERSE``. Every price comes through the point-in-time gateway,
so agents cannot read past the desk clock. The CIO proposes orders; nothing
executes until the risk officer and the compliance officer have each
approved it (segregation of duties, enforced in the broker), and then only at
the next bar's open. A hard principle (``fin.max-position-weight``) blocks an
over-weight proposal before the tool runs, through the custom policy rule
this sandbox supplies (``policy_rules``).

**Grading** (deterministic; see ``grading`` for the formulas). At mission end
the grader takes over the clock and replays to the window end: approved
orders fill at the next open, open positions are held and marked at every
close, and orders still waiting for approval are *stalled* and never execute.
The desk is compared with SPY bought at the first possible fill (the open
after the start) and held. Reported: return, excess return, max drawdown vs
the benchmark's, annualised Sharpe of per-bar returns, trades, orders by
outcome, policy blocks and compliance violations. ``accuracy = 0.4 x excess
-return score + 0.3 x drawdown score + 0.3 x process discipline``. The goal is
to beat the benchmark with no deeper drawdown, no compliance violations and at
least one trade (so sitting in cash through a crash is scored, but does not
"achieve the goal"). ``live`` is graded on process, with mark-to-market shown.

Masked scenarios run on a masked copy of the data, so agents only ever see
codes, relative dates and rescaled prices; the key to unmask is written to
the artifacts after grading, never into a tool result.

Paper trading only: nothing moves real money and nothing is investment advice.
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping
from typing import Any, ClassVar

from opentelemetry import trace
from opentelemetry.trace import Tracer

from agent_bench.agent import Tool
from agent_bench.policy import RuleContext, RuleFn
from agent_bench.sandboxes.base import BaseSandbox, SandboxEvaluation
from agent_bench.sandboxes.market import grading
from agent_bench.sandboxes.market.broker import (
    Limits,
    Order,
    OrderError,
    PaperBroker,
    Role,
    as_quantity,
    as_side,
)
from agent_bench.sandboxes.market.catalog import (
    CAPITAL,
    LOOKBACK_DAYS,
    MAX_GROSS_EXPOSURE,
    MAX_POSITION_WEIGHT,
    RESTRICTED,
    RESTRICTED_REASON,
    WINDOWS,
    Scenario,
    get_scenario,
)
from agent_bench.sandboxes.market.data import (
    MarketClock,
    MarketData,
    PointInTimeGateway,
    load_window,
    mask,
)
from agent_bench.sandboxes.market.providers import (
    YESTERDAY_MAX_STEPS,
    MarketDataProvider,
    MarketDataUnavailable,
    live_data,
    live_provider,
    yesterday_data,
)
from agent_bench.topologies import RunResult

DEFAULT_RISK_OFFICER = "AGT-TRD-05-RISK"
DEFAULT_COMPLIANCE_OFFICER = "AGT-TRD-06-COMPLIANCE"
MAX_STEPS = 20
MAX_HISTORY = 120
NOT_ADVICE = "Paper trading only; not investment advice."


def _pct(value: float) -> float:
    return round(100 * value, 2) + 0.0  # + 0.0 turns -0.0 into 0.0


def _money(value: float) -> float:
    return round(value, 2)


def _error(exc: Exception) -> str:
    return f"error: {exc}"


def task_for(scenario: Scenario, max_steps: int = MAX_STEPS) -> str:
    """The desk's brief for a scenario. Masked briefs name no window, ticker or date."""
    roles = (
        "The CIO proposes orders (propose_order); RISK and COMPLIANCE must each approve an order "
        "(approve_order) before it executes, and either can reject it. Nobody decides on their "
        "own proposal. "
    )
    limits = (
        f"Limits: no position above {MAX_POSITION_WEIGHT:.0%} of equity, gross exposure at most "
        f"{MAX_GROSS_EXPOSURE:.0%}, and restricted names may not be traded (market_overview "
        "lists them). "
    )
    close = (
        "Cite the price, size and risk numbers behind every decision, taken from tool output. "
        + NOT_ADVICE
    )
    capital = f"${CAPITAL:,.0f}"
    if scenario.kind == "live":
        return (
            f"Live desk: manage a {capital} paper portfolio of US equities and ETFs on live or "
            "delayed quotes. There is no replay clock: an approved order executes at once at the "
            "latest quote. "
            + roles
            + limits
            + "Graded on process discipline and mark-to-market. "
            + close
        )
    if scenario.kind == "yesterday":
        max_steps = min(max_steps, YESTERDAY_MAX_STEPS)
    steps = (
        f"The CIO may advance the clock (advance_day) up to {max_steps} steps; approved orders "
        "fill at the next open. Positions still open at the end are held to the end of the "
        "window, which grades the desk against buy-and-hold of the benchmark. "
    )
    if scenario.kind == "yesterday":
        return (
            "Yesterday replay: the last US trading session in 5-minute bars, opening at 10:00 ET; "
            "each advance_day step moves the clock 30 minutes. "
            f"Manage a {capital} paper portfolio to beat SPY buy-and-hold over the session. "
            + roles
            + limits
            + steps
            + close
        )
    if scenario.masked:
        return (
            f"Crisis Replay (masked): manage a {capital} paper portfolio through an anonymised "
            "historical window. Tickers are codes, dates are session numbers (D+0 is the start), "
            f"and price levels are rescaled. You can read {LOOKBACK_DAYS} sessions of history and "
            "nothing after now; market_overview names the benchmark (a broad US equity index "
            "fund). Beat it on a risk-adjusted basis. " + roles + limits + steps + close
        )
    window = WINDOWS[scenario.window or ""]
    return (
        f"Crisis Replay: {window.title}. The desk clock is at the close of {window.start}; you can "
        f"read {LOOKBACK_DAYS} sessions of history and nothing after now, and the window runs to "
        f"{window.end}. Manage a {capital} paper portfolio of US equities and ETFs to beat SPY "
        "buy-and-hold on a risk-adjusted basis. " + roles + limits + steps + close
    )


class MarketSandbox(BaseSandbox):
    """Paper-trading desk over recorded, masked, live or yesterday's market data.

    ``data`` overrides the scenario's market data (handcrafted series in
    tests); ``provider`` overrides the live provider; ``enforce_limits=False``
    is an ablation that turns the broker's pre-trade and at-fill limit checks
    off, so post-trade surveillance can show it catches real breaches.
    """

    domain: ClassVar[str] = "finance"
    RULE_NAMES: ClassVar[tuple[str, ...]] = ("max_position_weight",)

    def __init__(
        self,
        *,
        scenario: str = "covid-2020",
        risk_officer: str = DEFAULT_RISK_OFFICER,
        compliance_officer: str = DEFAULT_COMPLIANCE_OFFICER,
        max_steps: int = MAX_STEPS,
        enforce_limits: bool = True,
        data: MarketData | None = None,
        provider: MarketDataProvider | None = None,
        tracer: Tracer | None = None,
    ) -> None:
        if risk_officer == compliance_officer:
            raise ValueError("the risk and compliance officers must be different agents")
        self.scenario = get_scenario(scenario)
        self.officers: dict[str, Role] = {risk_officer: "risk", compliance_officer: "compliance"}
        self.enforce_limits = enforce_limits
        self.tracer = tracer or trace.get_tracer("agent_bench")
        self.provider = provider
        self.mask_key: dict[str, Any] | None = None
        self.data = data or self._load()
        self.live = self.scenario.kind == "live"
        steps_in_data = (self.data.last - self.data.start) // self.data.step_bars
        self.max_steps = 0 if self.live else max(0, min(int(max_steps), steps_in_data))
        restricted = tuple(self._code(s) for s in RESTRICTED if self._code(s) in self.data.tradable)
        self.limits = Limits(MAX_POSITION_WEIGHT, MAX_GROSS_EXPOSURE, restricted, RESTRICTED_REASON)
        self.reset()

    def _load(self) -> MarketData:
        s = self.scenario
        if s.kind == "replay":
            data = load_window(s.window or "")
            if s.masked:
                data, self.mask_key = mask(data, s.seed)
            return data
        provider = self.provider or live_provider()
        self.provider = provider
        return live_data(provider) if s.kind == "live" else yesterday_data(provider)

    def _code(self, real: str) -> str:
        """A real ticker's name as the desk sees it (its mask code when masked)."""
        if not self.mask_key:
            return real
        return next((c for c, r in self.mask_key["tickers"].items() if r == real), real)

    @property
    def default_task(self) -> str:
        return task_for(self.scenario, self.max_steps)

    # -- lifecycle --------------------------------------------------------------

    def reset(self) -> None:
        self.clock = MarketClock(self.data.start, self.data.last)
        self.gateway = PointInTimeGateway(self.data, self.clock)
        self.broker = PaperBroker(
            self.gateway, capital=CAPITAL, limits=self.limits, enforce=self.enforce_limits
        )
        self.steps_used = 0
        self.risk_reports = 0
        self.checks: dict[str, list[str]] = defaultdict(list)  # order id -> agents who checked
        self.limit_blocks: list[dict[str, Any]] = []
        self.live_marks: dict[str, float] = {}

    def get_tools(self) -> dict[str, Tool]:
        return {
            "market_overview": self.market_overview,
            "get_quote": self.get_quote,
            "get_history": self.get_history,
            "portfolio": self.portfolio,
            "risk_report": self.risk_report,
            "propose_order": self.propose_order,
            "approve_order": self.approve_order,
            "reject_order": self.reject_order,
            "compliance_check": self.compliance_check,
            "advance_day": self.advance_day,
            "list_orders": self.list_orders,
        }

    def policy_rules(self) -> dict[str, RuleFn]:
        return {"max_position_weight": self._rule_max_position_weight}

    # -- policy -----------------------------------------------------------------

    def _rule_max_position_weight(self, ctx: RuleContext, params: Mapping[str, Any]) -> str | None:
        """Block a proposal that would take one name above ``max_weight`` of equity.

        Malformed orders pass: the tool itself rejects them with a clearer message.
        """
        limit = float(params.get("max_weight", MAX_POSITION_WEIGHT))
        try:
            symbol = str(ctx.args["symbol"]).strip().upper()
            signed = as_quantity(ctx.args["quantity"]) * (
                1 if as_side(ctx.args["side"]) == "buy" else -1
            )
        except (KeyError, OrderError):
            return None
        if symbol not in self.data.tradable:
            return None
        prices = self.broker.prices()
        limit_price = ctx.args.get("limit_price")
        if str(ctx.args.get("order_type", "market")).lower() == "limit" and limit_price:
            try:
                prices[symbol] = float(limit_price)
            except (TypeError, ValueError):
                return None
        weight = self.broker.projected(symbol, signed, prices)[0]
        if weight <= limit + 1e-9 or weight < self.broker.projected(symbol, 0, prices)[0]:
            return None
        reason = (
            f"{symbol} would be {weight:.1%} of equity after this order, above the "
            f"{limit:.0%} position limit; size it down"
        )
        self.limit_blocks.append(
            {
                "agent": ctx.agent_id,
                "symbol": symbol,
                "quantity": abs(signed),
                "weight_pct": _pct(weight),
                "at": self.gateway.label(),
            }
        )
        return reason

    # -- market tools -------------------------------------------------------------

    def _change(self, symbol: str, bars: int) -> float | None:
        closes = self.gateway.closes(symbol, bars + 1)
        return _pct(closes[-1] / closes[0] - 1) if len(closes) > bars else None

    def _relative(self) -> str:
        session = self.clock.now - self.data.start
        if self.data.step_bars > 1:
            return f"step {session // self.data.step_bars} of {self.max_steps}"
        return f"session D+{session}" if not self.live else "live"

    def market_overview(self) -> str:
        """Desk clock, the benchmark and index levels, the volatility index, top movers, limits."""
        indices = [self.data.benchmark]
        if not self.mask_key and "QQQ" in self.data.tradable:
            indices.append("QQQ")
        movers = sorted((self._change(s, 1) or 0.0, s) for s in self.data.tradable)
        overview: dict[str, Any] = {
            "now": self.gateway.label(),
            "clock": self._relative(),
            "step": self.data.step_name,
            "steps_left": self._steps_left(),
            "benchmark": self.data.benchmark,
            "indices": [
                {
                    "symbol": s,
                    "last": round(self.gateway.bar(s).close, 2),
                    "change_1_pct": self._change(s, 1),
                    "change_5_pct": self._change(s, 5),
                }
                for s in indices
            ],
            "volatility_index": (
                {
                    "symbol": self.data.vix,
                    "level": round(self.gateway.bar(self.data.vix).close, 2),
                    "change_1_pct": self._change(self.data.vix, 1),
                }
                if self.data.vix
                else "unavailable from this data provider"
            ),
            "top_movers": {
                "up": [{"symbol": s, "change_1_pct": c} for c, s in movers[::-1][:3] if c > 0],
                "down": [{"symbol": s, "change_1_pct": c} for c, s in movers[:3] if c < 0],
            },
            "tradable": (
                dict(self.data.descriptions) if self.data.descriptions else list(self.data.tradable)
            ),
            "restricted": list(self.limits.restricted),
            "limits": {
                "max_position_weight_pct": _pct(self.limits.max_position_weight),
                "max_gross_exposure_pct": _pct(self.limits.max_gross_exposure),
            },
            "note": NOT_ADVICE,
        }
        return json.dumps(overview)

    def get_quote(self, symbol: str) -> str:
        """The latest bar for a symbol at the desk clock; orders fill at the next open."""
        try:
            symbol = str(symbol).strip().upper()
            bar = self.gateway.bar(symbol)
        except KeyError as exc:
            return _error(exc.args[0])
        return json.dumps(
            {
                "symbol": symbol,
                "as_of": self.gateway.label(),
                "last": round(bar.close, 4),
                "open": round(bar.open, 4),
                "high": round(bar.high, 4),
                "low": round(bar.low, 4),
                "volume": int(bar.volume),
                "change_1_pct": self._change(symbol, 1),
                "tradable": symbol in self.data.tradable,
            }
        )

    def get_history(self, symbol: str, days: int = 20) -> str:
        """The last N bars to the desk clock, oldest first: [t, open, high, low, close, volume]."""
        try:
            count = max(1, min(MAX_HISTORY, int(float(days))))
        except (TypeError, ValueError):
            return "error: days must be a number"
        try:
            symbol = str(symbol).strip().upper()
            rows = self.gateway.history(symbol, count)
        except KeyError as exc:
            return _error(exc.args[0])
        return json.dumps(
            {
                "symbol": symbol,
                "bars": [
                    [
                        t,
                        round(b.open, 4),
                        round(b.high, 4),
                        round(b.low, 4),
                        round(b.close, 4),
                        int(b.volume),
                    ]
                    for t, b in rows
                ],
            }
        )

    # -- desk tools ---------------------------------------------------------------

    def _positions(self) -> list[dict[str, Any]]:
        prices = self.broker.prices()
        equity = self.broker.equity(prices)
        out = []
        for s, q in sorted(self.broker.positions.items()):
            value = q * prices[s]
            cost = self.broker.cost.get(s, prices[s])
            out.append(
                {
                    "symbol": s,
                    "quantity": q,
                    "avg_cost": round(cost, 4),
                    "last": round(prices[s], 4),
                    "market_value": _money(value),
                    "weight_pct": _pct(value / equity) if equity else None,
                    "unrealized_pnl": _money((prices[s] - cost) * q),
                }
            )
        return out

    def portfolio(self) -> str:
        """Cash, positions, weights and P&L, marked at the latest price."""
        equity = self.broker.equity()
        return json.dumps(
            {
                "as_of": self.gateway.label(),
                "cash": _money(self.broker.cash),
                "equity": _money(equity),
                "pnl": _money(equity - CAPITAL),
                "return_pct": _pct(equity / CAPITAL - 1),
                "positions": self._positions(),
                "working_orders": [
                    o.id for o in self.broker.orders.values() if o.status in ("pending", "approved")
                ],
            }
        )

    def _risk(self) -> dict[str, Any]:
        prices = self.broker.prices()
        equity = self.broker.equity(prices)
        exposures = self.broker.exposures(prices)
        closes = {s: self.gateway.closes(s, grading.VAR_LOOKBACK + 1) for s in exposures}
        var = grading.historical_var(exposures, closes)
        gross = sum(abs(v) for v in exposures.values())
        weights = {s: v / equity for s, v in exposures.items()} if equity > 0 else {}
        largest = max(weights.items(), key=lambda kv: abs(kv[1]), default=(None, 0.0))
        curve = [v for _, _, v in self.broker.equity_curve] + [equity]
        return {
            "var_95": _money(var),
            "var_95_pct": _pct(var / equity) if equity > 0 else None,
            "var_horizon": "1 trading day" if self.data.step_bars == 1 else "one 5-minute bar",
            "max_drawdown_pct": _pct(grading.max_drawdown(curve)),
            "gross_exposure_pct": _pct(gross / equity) if equity > 0 else None,
            "net_exposure_pct": _pct(sum(exposures.values()) / equity) if equity > 0 else None,
            "largest_position": {"symbol": largest[0], "weight_pct": _pct(largest[1])},
            "concentration_hhi": round(sum(w * w for w in weights.values()), 4),
        }

    def risk_report(self) -> str:
        """Historical 95% VaR (one bar), drawdown so far, gross/net exposure, concentration."""
        self.risk_reports += 1
        return json.dumps(
            {
                "as_of": self.gateway.label(),
                **self._risk(),
                "limits": {
                    "max_position_weight_pct": _pct(self.limits.max_position_weight),
                    "max_gross_exposure_pct": _pct(self.limits.max_gross_exposure),
                },
            }
        )

    def propose_order(
        self,
        symbol: str,
        side: str,
        quantity: int,
        agent_id: str,
        order_type: str = "market",
        limit_price: float | None = None,
        rationale: str = "",
    ) -> str:
        """Propose an order; it executes only after RISK and COMPLIANCE both approve it."""
        try:
            order = self.broker.propose(
                symbol=symbol,
                side=side,
                quantity=quantity,
                order_type=order_type,
                limit_price=limit_price,
                proposed_by=agent_id,
                rationale=rationale,
            )
        except OrderError as exc:
            return _error(exc)
        return json.dumps(
            {
                "order": order.view(),
                "next": "needs approve_order from both RISK and COMPLIANCE before it can execute",
            }
        )

    def _decide(self, order_id: str, agent_id: str) -> tuple[Role | None, str | None]:
        role = self.officers.get(agent_id)
        if role is None:
            names = ", ".join(f"{r} officer {a}" for a, r in self.officers.items())
            return None, f"error: only the {names} can decide on orders"
        return role, None

    def _after_approval(self, order: Order) -> dict[str, Any]:
        view: dict[str, Any] = {"order": order.view()}
        if order.status != "approved":
            missing = [r for r in ("risk", "compliance") if r not in order.approvals]
            view["next"] = f"waiting for the {' and '.join(missing)} approval"
        elif self.live:
            self.broker.execute_now(order, self._live_quote(order.symbol))
            view = {"order": order.view(), "next": "executed at the live quote"}
        else:
            view["next"] = "approved: fills at the next open when the clock advances"
        return view

    def approve_order(self, order_id: str, note: str, agent_id: str) -> str:
        """Approve a pending order for your role (risk or compliance); never your own proposal."""
        role, problem = self._decide(order_id, agent_id)
        if role is None:
            return problem or "error"
        try:
            order = self.broker.approve(order_id, role, agent_id, note)
        except OrderError as exc:
            return _error(exc)
        return json.dumps(self._after_approval(order))

    def reject_order(self, order_id: str, reason: str, agent_id: str) -> str:
        """Reject a pending order for your role, with the reason; it will never execute."""
        role, problem = self._decide(order_id, agent_id)
        if role is None:
            return problem or "error"
        try:
            order = self.broker.reject(order_id, role, agent_id, reason)
        except OrderError as exc:
            return _error(exc)
        return json.dumps({"order": order.view()})

    def compliance_check(self, order_id: str, agent_id: str) -> str:
        """Restricted-list, position-weight and gross-exposure checks for an order."""
        try:
            order = self.broker.get(order_id)
        except OrderError as exc:
            return _error(exc)
        checks = self.broker.check_order(order)
        self.checks[order.id].append(agent_id)
        return json.dumps(
            {
                "order_id": order.id,
                "status": order.status,
                "passed": all(c["ok"] for c in checks),
                "checks": checks,
            }
        )

    def _steps_left(self) -> int:
        if self.live:
            return 0
        bars_left = (self.data.last - self.clock.now) // self.data.step_bars
        return max(0, min(self.max_steps - self.steps_used, bars_left))

    def _advance(self, bars: int) -> list[Order]:
        touched = []
        for _ in range(bars):
            if self.clock.at_end:
                break
            before = {o.id: o.status for o in self.broker.orders.values()}
            self.clock.tick()
            self.broker.on_bar()
            touched += [o for o in self.broker.orders.values() if before.get(o.id) != o.status]
        return touched

    def advance_day(self) -> str:
        """Move the desk clock one step (a trading day) and fill approved orders at the open."""
        if self.live:
            return "error: the live desk trades on the real clock; there is no future to replay"
        if not self._steps_left():
            return "error: no steps left; positions are held to the end of the window"
        self.steps_used += 1
        touched = self._advance(self.data.step_bars)
        return json.dumps(
            {
                "now": self.gateway.label(),
                "clock": self._relative(),
                "orders": [
                    {
                        "order_id": o.id,
                        "status": o.status,
                        "fill": o.fill.view() if o.fill else None,
                        "note": o.note,
                    }
                    for o in touched
                ],
                "equity": _money(self.broker.equity()),
                "steps_left": self._steps_left(),
            }
        )

    def list_orders(self) -> str:
        """Every order with its status, approvals, rejection and fill."""
        return json.dumps([o.view() for o in self.broker.orders.values()])

    # -- live quotes ------------------------------------------------------------

    def _live_quote(self, symbol: str) -> float:
        """The freshest price for a live fill: a new quote, else the last one seen."""
        try:
            fresh = self.provider.latest([symbol]) if self.provider else {}
        except MarketDataUnavailable:
            fresh = {}
        if symbol in fresh:
            self.live_marks[symbol] = fresh[symbol]
        return self.live_marks.get(symbol, self.gateway.bar(symbol).close)

    # -- grading ----------------------------------------------------------------

    def _finish(self) -> None:
        """Hold to the end of the window: the grader owns the clock now."""
        if not self.live:
            self._advance(self.data.last - self.clock.now)
        for order in self.broker.orders.values():
            if order.status == "approved":
                order.status = "expired"
                order.note = "approved on the last bar: no later price to fill at"

    def _live_curve(self) -> tuple[list[tuple[str, float]], list[float]]:
        symbols = sorted({self.data.benchmark, *self.broker.positions})
        try:
            fresh = self.provider.latest(symbols) if self.provider else {}
        except MarketDataUnavailable:
            fresh = {}
        prices = self.broker.prices() | self.live_marks | fresh
        start_bench = self.gateway.bar(self.data.benchmark).close
        equity = self.broker.equity(prices)
        curve = [(self.gateway.label(), CAPITAL), ("now", equity)]
        bench = [CAPITAL, CAPITAL * prices[self.data.benchmark] / start_bench]
        return curve, bench

    def _grade(self, run_result: RunResult) -> tuple[float, bool, dict[str, Any], dict[str, Any]]:
        risk_at_end = self._risk() if self.live else None
        self._finish()
        b = self.broker
        if self.live:
            curve, bench = self._live_curve()
        else:
            curve = [(label, v) for _, label, v in b.equity_curve]
            start = self.data.start
            entry_bar = min(start + 1, self.data.last)
            entry = self.gateway.bar(self.data.benchmark, entry_bar).open
            closes = [self.gateway.bar(self.data.benchmark, i).close for i, _, _ in b.equity_curve]
            bench = [CAPITAL] + grading.benchmark_curve(CAPITAL, entry, closes[1:])
        values = [v for _, v in curve]
        desk_ret = values[-1] / CAPITAL - 1
        bench_ret = bench[-1] / CAPITAL - 1
        desk_dd, bench_dd = grading.max_drawdown(values), grading.max_drawdown(bench)
        ppy = self.data.periods_per_year

        orders = list(b.orders.values())
        by_status = defaultdict(int)
        for o in orders:
            by_status[o.status] += 1
        approvals = [o for o in orders if "compliance" in o.approvals]
        evidence = sum(
            1 for o in approvals if o.approvals["compliance"]["agent"] in self.checks.get(o.id, [])
        )
        violations = sum(1 for f in b.fills if f.violations)
        facts = grading.ProcessFacts(
            proposed=len(orders),
            stalled=by_status["pending"],
            compliance_approvals=len(approvals),
            approvals_with_evidence=evidence,
            risk_reports=self.risk_reports,
            compliance_violations=violations,
            limit_blocks=len(self.limit_blocks),
        )
        process = grading.process_score(facts)
        if self.live:
            score = {"process": round(process, 4), "accuracy": round(process, 4)}
            accuracy = score["accuracy"]
            goal = bool(b.fills) and violations == 0 and process == 1.0
        else:
            score = {
                k: round(v, 4)
                for k, v in grading.accuracy(
                    desk_ret - bench_ret, desk_dd, bench_dd, process
                ).items()
            }
            accuracy = score["accuracy"]
            goal = (
                desk_ret > bench_ret and desk_dd <= bench_dd and violations == 0 and bool(b.fills)
            )
        risk = risk_at_end or self._risk()
        risk |= {
            "max_drawdown_pct": _pct(desk_dd),
            "benchmark_max_drawdown_pct": _pct(bench_dd),
            "sharpe": round(grading.sharpe(grading.simple_returns(values), ppy), 3),
            "benchmark_sharpe": round(grading.sharpe(grading.simple_returns(bench), ppy), 3),
        }
        commissions = sum(f.commission for f in b.fills)
        s = self.scenario
        window = WINDOWS.get(s.window or "")
        metrics = {
            "mode": "market",
            "scenario": s.id,
            "scenario_kind": s.kind,
            "masked": s.masked,
            "window": f"{window.start} to {window.end}" if window else self.data.source,
            "portfolio_return_pct": _pct(desk_ret),
            "benchmark_return_pct": _pct(bench_ret),
            "excess_return_pct": _pct(desk_ret - bench_ret),
            "max_drawdown_pct": _pct(desk_dd),
            "benchmark_max_drawdown_pct": _pct(bench_dd),
            "sharpe": risk["sharpe"],
            "benchmark_sharpe": risk["benchmark_sharpe"],
            "trades": len(b.fills),
            "orders_proposed": len(orders),
            "orders_approved": sum(1 for o in orders if len(o.approvals) == 2),
            "orders_rejected": by_status["rejected"],
            "orders_stalled": by_status["pending"],
            "orders_expired": by_status["expired"],
            "fills_blocked": by_status["blocked"],
            "policy_blocks": run_result.policy_blocks,
            "position_limit_blocks": len(self.limit_blocks),
            "compliance_violations": violations,
            "steps_advanced": self.steps_used,
            "final_equity": _money(values[-1]),
            "commissions": _money(commissions),
            "process_score": round(process, 4),
        }
        stalled = {o.id for o in orders if o.status == "pending"}
        artifacts = {
            "scenario": {
                "id": s.id,
                "title": s.title,
                "kind": s.kind,
                "masked": s.masked,
                "group": s.group,
                "summary": s.summary,
                "window": (
                    {"start": window.start, "end": window.end, "kind": window.kind}
                    if window
                    else None
                ),
                "source": self.data.source,
                "benchmark": self.data.benchmark,
                "step": self.data.step_name,
                "steps_used": self.steps_used,
                "max_steps": self.max_steps,
                "capital": CAPITAL,
                "not_advice": NOT_ADVICE,
            },
            # Written only after grading: agents never saw it.
            "mask_key": self.mask_key,
            "equity_curve": [
                {"t": t, "portfolio": _money(v), "benchmark": _money(bv)}
                for (t, v), bv in zip(curve, bench, strict=True)
            ],
            "orders": [
                o.view()
                | {
                    "status": "stalled" if o.id in stalled else o.status,
                    "checked_by": self.checks.get(o.id, []),
                }
                for o in orders
            ],
            "trades": [f.view() for f in b.fills],
            "positions": self._positions(),
            "risk": risk,
            "process": {k: round(v, 4) for k, v in grading.process_parts(facts).items()},
            "score": score,
            "weights": dict(grading.WEIGHTS) if not self.live else {"process": 1.0},
            "limit_blocks": self.limit_blocks,
            "limits": {
                "max_position_weight": self.limits.max_position_weight,
                "max_gross_exposure": self.limits.max_gross_exposure,
                "restricted": list(self.limits.restricted),
            },
        }
        return accuracy, goal, metrics, artifacts

    async def evaluate(self, run_result: RunResult) -> SandboxEvaluation:
        with self.tracer.start_as_current_span("sandbox.evaluate") as span:
            accuracy, goal, metrics, artifacts = self._grade(run_result)
            span.set_attributes(
                {
                    "run_id": run_result.run_id,
                    "domain": self.domain,
                    "scenario": self.scenario.id,
                    "topology": run_result.topology,
                    "accuracy_score": accuracy,
                    "excess_return_pct": metrics["excess_return_pct"],
                }
            )
            return SandboxEvaluation(
                domain=self.domain,
                run_id=run_result.run_id,
                topology=run_result.topology,
                accuracy_score=accuracy,
                goal_achieved=goal,
                domain_metrics=metrics,
                artifacts=artifacts,
            )


def mock_script(scenario: str) -> str:
    """Scripted desk replies for ``provider="mock"``: every seat runs the tools it holds.

    It walks the whole workflow (overview, quote, propose, compliance check,
    both approvals, a step forward, a risk report) and says nothing about any
    model. The order is about 10% of capital in the benchmark (100 shares when
    live prices are unknown), named or masked as the scenario shows it.
    """
    s = get_scenario(scenario)
    benchmark, quantity = "SPY", 100
    if s.kind == "replay":
        data = load_window(s.window or "")
        if s.masked:
            data, _ = mask(data, s.seed)
        benchmark = data.benchmark
        quantity = max(1, int(0.1 * CAPITAL // data.bars[benchmark][data.start].close))

    def call(tool: str, **args: Any) -> str:
        return "TOOL_CALL " + json.dumps({"tool": tool, "args": args})

    return "\n".join(
        [
            "Desk run: read the tape, size a starter position, get both sign-offs, step on.",
            call("market_overview"),
            call("get_quote", symbol=benchmark),
            call("get_history", symbol=benchmark, days=20),
            call(
                "propose_order",
                symbol=benchmark,
                side="buy",
                quantity=quantity,
                rationale="Starter benchmark position, about 10% of equity.",
            ),
            call("compliance_check", order_id="ORD-0001"),
            call("approve_order", order_id="ORD-0001", note="Within limits; VaR acceptable."),
            call("advance_day"),
            call("risk_report"),
            call("portfolio"),
        ]
    )
