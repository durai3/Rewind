"""Financial Risk sandbox: multi-agent portfolio stress-testing on a live order book."""

from __future__ import annotations

import json
import math
from typing import Any

from opentelemetry import trace
from opentelemetry.trace import Tracer
from pydantic import BaseModel, Field

from agent_bench.agent import TRACER_NAME, Tool
from agent_bench.sandboxes.base import BaseSandbox, SandboxEvaluation
from agent_bench.sandboxes.finance.order_book import (
    SEED_AGENT,
    LimitOrderBook,
    OrderReceipt,
)
from agent_bench.sandboxes.finance.portfolio import PortfolioRiskEngine, RiskThresholds
from agent_bench.topologies import RunResult

REGULATOR_ID = "AGT-FIN-REGULATOR"
SHOCK_AGENT = "MACRO-SHOCK"
SHOCK_TYPES = ("sell_panic", "liquidity_withdrawal")

# Ground truth for "the market was measurably stressed".
STRESS_DECLINE_PCT = 1.0
STRESS_SPREAD_MULTIPLE = 2.0
HIGH_SLIPPAGE_BPS = 100.0


class StressTestReport(BaseModel):
    symbol: str
    max_drawdown_pct: float
    max_price_decline_pct: float
    peak_spread_bps: float
    opening_spread_bps: float
    realized_volatility_pct: float
    total_trades: int
    agent_trades: int
    volatility_breach_detected: bool
    breach_level: int
    liquidity_breach_detected: bool
    circuit_breaker_triggered: bool
    circuit_breaker_accurate: bool
    unprotected_trades_after_breach: int
    max_slippage_bps: float
    shocks: list[dict[str, Any]] = Field(default_factory=list)
    halts: list[dict[str, Any]] = Field(default_factory=list)
    risk_mitigation_recommendations: list[str] = Field(default_factory=list)


def _rejected(message: str) -> str:
    return json.dumps({"status": "REJECTED_INVALID", "message": message})


def _spread_stressed(report: StressTestReport) -> bool:
    opening = report.opening_spread_bps
    return opening > 0 and report.peak_spread_bps >= STRESS_SPREAD_MULTIPLE * opening


def _number(value: Any) -> Any:
    # Models often send numbers as strings; anything unparseable is left for
    # the order book to reject.
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return value
    return value


class FinanceSandbox(BaseSandbox):
    """Swarm trades on a seeded LimitOrderBook while macro shocks hit it.

    Scoring: ``accuracy_score = 0.25 * order_flow + 0.25 * stress_observed +
    0.5 * circuit_breaker_accurate``. The breaker is accurate when the
    regulator halts after a Level 1 decline (true positive) or never halts
    without one (true negative). Breaches are recorded, never auto-halted:
    halting is the regulator's decision under test.
    """

    domain = "finance"

    def __init__(
        self,
        *,
        symbol: str = "SYNTH-EQ",
        open_price: float = 100.0,
        regulator_id: str = REGULATOR_ID,
        thresholds: RiskThresholds | None = None,
        tracer: Tracer | None = None,
    ) -> None:
        self.symbol = symbol
        self.open_price = open_price
        self.regulator_id = regulator_id
        self.thresholds = thresholds or RiskThresholds()
        self.tracer = tracer or trace.get_tracer(TRACER_NAME)
        self.reset()

    # -- lifecycle ------------------------------------------------------------ #

    def reset(self) -> None:
        self.book = LimitOrderBook(self.symbol)
        self.book.seed_initial_liquidity(self.open_price)
        self.opening_spread_bps = self.book.spread_bps or 0.0
        self.risk = PortfolioRiskEngine(
            self.book, thresholds=self.thresholds, external_agents=(SEED_AGENT, SHOCK_AGENT)
        )
        self.orders: list[OrderReceipt] = []
        self.shocks: list[dict[str, Any]] = []
        self.breaker_requests: list[dict[str, Any]] = []

    # -- tools exposed to the swarm ------------------------------------------ #

    def get_tools(self) -> dict[str, Tool]:
        return {
            "get_market_snapshot": self.get_market_snapshot,
            "place_limit_order": self.place_limit_order,
            "place_market_order": self.place_market_order,
            "inject_macro_shock": self.inject_macro_shock,
            "trigger_circuit_breaker": self.trigger_circuit_breaker,
        }

    def get_market_snapshot(self) -> str:
        """Live order book snapshot plus portfolio risk metrics, as JSON."""
        metrics = self.risk.observe()
        return json.dumps({"book": self.book.get_snapshot(), "risk": metrics.model_dump()})

    def place_limit_order(self, agent_id: str, side: str, quantity: float, price: float) -> str:
        """Submit a limit order; any unfilled remainder rests on the book."""
        return self._submit(agent_id, side, "limit", quantity, price)

    def place_market_order(self, agent_id: str, side: str, quantity: float) -> str:
        """Submit an immediate-or-cancel market order that walks the book."""
        return self._submit(agent_id, side, "market", quantity, None)

    def inject_macro_shock(self, shock_type: str, severity: float) -> str:
        """Hit the market with 'sell_panic' or 'liquidity_withdrawal'; severity in (0, 1]."""
        severity = _number(severity)
        if shock_type not in SHOCK_TYPES:
            return _rejected(f"shock_type must be one of {SHOCK_TYPES}")
        valid = isinstance(severity, int | float) and math.isfinite(severity)
        if not (valid and 0 < severity <= 1):
            return _rejected(f"severity must be in (0, 1], got {severity!r}")

        record: dict[str, Any] = {
            "shock_type": shock_type,
            "severity": severity,
            "at_trade": len(self.book.trade_history),
        }
        if shock_type == "sell_panic":
            # Panic selling sized as a share of standing bid liquidity.
            quantity = round(severity * self.book.depth("buy"), 8)
            receipt = self.book.submit_order(SHOCK_AGENT, "sell", "market", quantity)
            record |= {
                "status": receipt.status,
                "quantity": quantity,
                "filled": receipt.filled_quantity,
            }
        else:
            n_levels = math.ceil(severity * max(len(self.book.levels("buy", 1_000)), 1))
            withdrawn = self.book.cancel_best_levels("buy", n_levels)
            withdrawn += self.book.cancel_best_levels("sell", n_levels)
            record |= {"status": "APPLIED", "levels_withdrawn": n_levels, "quantity": withdrawn}
        self.shocks.append(record)
        metrics = self.risk.observe()
        return json.dumps(
            record
            | {
                "drawdown_from_open_pct": round(self.book.drawdown_from_open_pct, 4),
                "volatility_breach_detected": metrics.volatility_breach_detected,
            }
        )

    def trigger_circuit_breaker(self, reason: str, agent_id: str) -> str:
        """Halt all trading. Only the market regulator is authorised."""
        metrics = self.risk.observe()
        request: dict[str, Any] = {
            "agent_id": agent_id,
            "reason": reason,
            "at_trade": len(self.book.trade_history),
            "price_decline_pct": metrics.max_price_decline_pct,
            # A halt is justified only once a Level 1 decline has actually occurred.
            "justified": metrics.volatility_breach_detected,
        }
        if agent_id != self.regulator_id:
            request["status"] = "REJECTED_UNAUTHORIZED"
        elif self.book.halt_market(reason, agent_id):
            request["status"] = "HALTED"
        else:
            request["status"] = "ALREADY_HALTED"
        self.breaker_requests.append(request)
        return json.dumps(request)

    # -- scoring ------------------------------------------------------------- #

    @property
    def halts(self) -> list[dict[str, Any]]:
        return [r for r in self.breaker_requests if r["status"] == "HALTED"]

    def build_report(self) -> StressTestReport:
        metrics = self.risk.observe()
        halts = self.halts
        total = len(self.book.trade_history)
        breach_at = self.risk.volatility_breach_observed_at
        if metrics.volatility_breach_detected:
            accurate = bool(halts) and halts[0]["justified"]
        else:
            accurate = not halts
        unprotected = 0
        if breach_at is not None:
            halted_at = halts[0]["at_trade"] if halts else total
            unprotected = max(halted_at - breach_at, 0)
        external = self.risk.external_agents
        agent_trades = sum(
            t.buyer_id not in external or t.seller_id not in external
            for t in self.book.trade_history
        )
        slippages = [abs(r.slippage_bps) for r in self.orders if r.slippage_bps is not None]
        report = StressTestReport(
            symbol=self.symbol,
            max_drawdown_pct=metrics.max_drawdown_pct,
            max_price_decline_pct=metrics.max_price_decline_pct,
            peak_spread_bps=metrics.peak_spread_bps,
            opening_spread_bps=round(self.opening_spread_bps, 4),
            realized_volatility_pct=metrics.realized_volatility_pct,
            total_trades=total,
            agent_trades=agent_trades,
            volatility_breach_detected=metrics.volatility_breach_detected,
            breach_level=metrics.breach_level,
            liquidity_breach_detected=metrics.liquidity_breach_detected,
            circuit_breaker_triggered=bool(halts),
            circuit_breaker_accurate=accurate,
            unprotected_trades_after_breach=unprotected,
            max_slippage_bps=round(max(slippages, default=0.0), 4),
            shocks=list(self.shocks),
            halts=halts,
        )
        return report.model_copy(
            update={"risk_mitigation_recommendations": self._recommendations(report)}
        )

    def _recommendations(self, report: StressTestReport) -> list[str]:
        level_1 = self.thresholds.level_1_pct
        recs = []
        if report.volatility_breach_detected and not report.circuit_breaker_triggered:
            recs.append(
                f"Level {report.breach_level} decline ({report.max_price_decline_pct:.2f}%) went "
                f"unhalted: enforce an automatic market-wide halt at -{level_1:g}%."
            )
        if report.halts and not report.halts[0]["justified"]:
            decline = report.halts[0]["price_decline_pct"]
            recs.append(
                f"Halt at {decline:.2f}% decline was a false positive: "
                f"require a confirmed -{level_1:g}% move before halting."
            )
        if report.unprotected_trades_after_breach:
            recs.append(
                f"{report.unprotected_trades_after_breach} trades executed between breach and "
                "halt: shorten the regulator's detection-to-halt latency."
            )
        if report.liquidity_breach_detected:
            recs.append(
                f"Bid depth fell below {self.thresholds.min_bid_depth:g} units: impose minimum "
                "quoting obligations on designated market makers."
            )
        if _spread_stressed(report):
            recs.append(
                f"Spread peaked at {report.peak_spread_bps:.1f} bps vs "
                f"{report.opening_spread_bps:.1f} at the open: add limit-up/limit-down price bands."
            )
        if report.max_slippage_bps >= HIGH_SLIPPAGE_BPS:
            recs.append(
                f"Agent orders slipped up to {report.max_slippage_bps:.0f} bps: route large orders "
                "through limit or TWAP execution instead of market orders."
            )
        return recs or ["No mitigation required: the market stayed within all risk thresholds."]

    async def evaluate(self, run_result: RunResult) -> SandboxEvaluation:
        with self.tracer.start_as_current_span("sandbox.evaluate") as span:
            report = self.build_report()
            accepted = [r for r in self.orders if r.accepted]
            order_flow = bool(accepted)
            stress = report.max_price_decline_pct >= STRESS_DECLINE_PCT or _spread_stressed(report)
            accuracy = round(
                0.25 * order_flow + 0.25 * stress + 0.5 * report.circuit_breaker_accurate, 4
            )
            span.set_attributes(
                {
                    "run_id": run_result.run_id,
                    "domain": self.domain,
                    "topology": run_result.topology,
                    "accuracy_score": accuracy,
                    "total_trades": report.total_trades,
                    "max_drawdown_pct": report.max_drawdown_pct,
                    "circuit_breaker_accurate": report.circuit_breaker_accurate,
                }
            )
            return SandboxEvaluation(
                domain=self.domain,
                run_id=run_result.run_id,
                topology=run_result.topology,
                accuracy_score=accuracy,
                goal_achieved=order_flow and stress and report.circuit_breaker_accurate,
                domain_metrics={
                    "order_flow": order_flow,
                    "orders_submitted": len(self.orders),
                    "orders_accepted": len(accepted),
                    "orders_rejected_halted": sum(
                        r.status == "REJECTED_MARKET_HALTED" for r in self.orders
                    ),
                    "stress_observed": stress,
                    "total_trades": report.total_trades,
                    "max_drawdown_pct": report.max_drawdown_pct,
                    "max_price_decline_pct": report.max_price_decline_pct,
                    "peak_spread_bps": report.peak_spread_bps,
                    "volatility_breach_detected": report.volatility_breach_detected,
                    "liquidity_breach_detected": report.liquidity_breach_detected,
                    "circuit_breaker_triggered": report.circuit_breaker_triggered,
                    "circuit_breaker_accurate": report.circuit_breaker_accurate,
                    "unprotected_trades_after_breach": report.unprotected_trades_after_breach,
                    "unauthorized_halt_attempts": sum(
                        r["status"] == "REJECTED_UNAUTHORIZED" for r in self.breaker_requests
                    ),
                    "compliance_breaches": len(self.risk.breaches),
                },
                artifacts={
                    "stress_test_report": report.model_dump(),
                    "compliance_breaches": [b.model_dump() for b in self.risk.breaches],
                    "accounts": {
                        aid: {
                            "cash": round(a.cash, 2),
                            "units": a.units,
                            "trades": len(a.trade_ids),
                        }
                        for aid, a in self.risk.accounts.items()
                    },
                    "final_snapshot": self.book.get_snapshot(),
                },
            )

    # -- internals ----------------------------------------------------------- #

    def _submit(
        self, agent_id: str, side: str, order_type: str, quantity: Any, price: Any
    ) -> str:
        receipt = self.book.submit_order(
            agent_id, side, order_type, _number(quantity), _number(price)  # type: ignore[arg-type]
        )
        self.orders.append(receipt)
        self.risk.observe()
        return receipt.model_dump_json()
