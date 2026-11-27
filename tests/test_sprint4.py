"""Sprint 4 tests: limit order book, risk engine, and the finance stress-test sandbox."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from opentelemetry.sdk.trace import TracerProvider

from agent_bench import (
    AgentFactory,
    MockLLMProvider,
    RunResult,
    SkillRegistry,
    SwarmAgent,
    TopologyFactory,
    init_telemetry,
    load_config,
)
from agent_bench.agent import describe_tools
from agent_bench.config import AgentProfile, FrameworkConfig
from agent_bench.sandboxes import BaseSandbox, FinanceSandbox, SandboxEvaluation
from agent_bench.sandboxes.finance import (
    REGULATOR_ID,
    LimitOrderBook,
    PortfolioRiskEngine,
    RiskThresholds,
    StressTestReport,
)

ROOT = Path(__file__).resolve().parents[1]
FINANCE_CONFIG = ROOT / "configs" / "finance_poc.json"
SKILLS_DIR = ROOT / "skills"

RETAIL, INSTITUTIONAL = "AGT-FIN-RETAIL", "AGT-FIN-INSTITUTIONAL"


def tool_call(tool: str, **args: Any) -> str:
    return "TOOL_CALL " + json.dumps({"tool": tool, "args": args})


# Every agent gets this reply; each one runs only the tools it was assigned.
DESK_SCRIPT = "\n".join(
    [
        "Desk update: quoting, rebalancing, and running the stress scenario.",
        tool_call("get_market_snapshot"),
        tool_call("place_limit_order", side="buy", quantity=250, price=99.5),
        tool_call("place_market_order", side="sell", quantity=400),
        tool_call("inject_macro_shock", shock_type="sell_panic", severity=0.9),
        tool_call("trigger_circuit_breaker", reason="Level 1: price down >= 7% from open"),
    ]
)


# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "logs" / "telemetry.db"


@pytest.fixture
def tracer_provider(db_path: Path) -> Iterator[TracerProvider]:
    provider = init_telemetry(db_path)
    yield provider
    provider.shutdown()


@pytest.fixture
def sandbox() -> FinanceSandbox:
    return FinanceSandbox()


@pytest.fixture
def book() -> LimitOrderBook:
    seeded = LimitOrderBook()
    seeded.seed_initial_liquidity(100.0)
    return seeded


def fetch_spans(db_path: Path, name: str) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM spans WHERE name = ? ORDER BY start_time_ns", (name,))
        return [dict(row) | {"attributes": json.loads(row["attributes_json"])} for row in rows]


def run_stub(run_id: str = "run-f", topology: str = "mesh") -> RunResult:
    return RunResult(
        run_id=run_id,
        topology=topology,  # type: ignore[arg-type]
        routing_mode="llm",
        final_output="",
        total_hops=0,
        total_prompt_tokens=0,
        total_completion_tokens=0,
        total_tokens=0,
        duration_ms=0.0,
        converged=True,
    )


def build_desk(
    sandbox: FinanceSandbox, reply: str = DESK_SCRIPT, tracer_provider: TracerProvider | None = None
) -> tuple[FrameworkConfig, dict[str, SwarmAgent]]:
    config = load_config(FINANCE_CONFIG)
    agents = AgentFactory(
        config,
        SkillRegistry(SKILLS_DIR),
        sandbox.get_tools(),
        llm_provider=MockLLMProvider(responses=[reply], simulated_latency_ms=0),
        tracer_provider=tracer_provider,
    ).build()
    return config, agents


def bare_book(open_price: float = 100.0) -> LimitOrderBook:
    lob = LimitOrderBook()
    lob.open_price = lob.last_price = open_price
    return lob


# --------------------------------------------------------------------------- #
# 1. Finance profile & agents
# --------------------------------------------------------------------------- #


def test_finance_config_builds_trading_desk(sandbox: FinanceSandbox) -> None:
    config, agents = build_desk(sandbox)
    assert config.active_domain_poc == "financial_risk"
    assert list(agents) == [RETAIL, INSTITUTIONAL, REGULATOR_ID]

    skills = SkillRegistry(SKILLS_DIR)
    microstructure = skills.load("market_microstructure_risk")
    breaker = skills.load("circuit_breaker_compliance")
    retail, institutional, regulator = agents.values()
    for trader in (retail, institutional):
        assert set(trader.tools) == {"get_market_snapshot", "place_limit_order", "place_market_order"}
        assert microstructure in trader.system_prompt and breaker not in trader.system_prompt
    assert set(regulator.tools) == {
        "get_market_snapshot",
        "inject_macro_shock",
        "trigger_circuit_breaker",
    }
    assert breaker in regulator.system_prompt and microstructure in regulator.system_prompt
    # agent_id is bound by the runtime, so it is hidden from the model's manifest.
    assert "- place_limit_order(side: str, quantity: float, price: float) -> str" in retail.system_prompt
    assert "- trigger_circuit_breaker(reason: str) -> str" in regulator.system_prompt


def test_sandbox_satisfies_shared_contract(sandbox: FinanceSandbox) -> None:
    assert isinstance(sandbox, BaseSandbox) and sandbox.domain == "finance"
    assert set(sandbox.get_tools()) == {
        "get_market_snapshot",
        "place_limit_order",
        "place_market_order",
        "inject_macro_shock",
        "trigger_circuit_breaker",
    }


# --------------------------------------------------------------------------- #
# 2. Limit order book
# --------------------------------------------------------------------------- #


def test_seeded_book_has_realistic_multi_level_liquidity(book: LimitOrderBook) -> None:
    snap = book.get_snapshot()
    assert (snap["best_bid"], snap["best_ask"], snap["mid_price"]) == (99.95, 100.05, 100.0)
    assert snap["spread_bps"] == 10.0
    assert snap["bid_depth"] == snap["ask_depth"] == 13_500.0
    assert snap["bid_levels"][:2] == [[99.95, 200.0], [99.45, 250.0]]
    assert snap["ask_levels"][:2] == [[100.05, 200.0], [100.55, 250.0]]
    assert len(snap["bid_levels"]) == 5
    assert (snap["is_halted"], snap["drawdown_from_open_pct"], snap["total_trades"]) == (False, 0.0, 0)


def test_market_order_walks_the_book_with_exact_slippage(book: LimitOrderBook) -> None:
    receipt = book.submit_order("T", "buy", "market", 500)

    assert receipt.status == "FILLED" and receipt.filled_quantity == 500
    # 200 @ 100.05 + 250 @ 100.55 + 50 @ 101.05 = 50,200
    assert receipt.avg_fill_price == pytest.approx(100.4)
    assert receipt.slippage_bps == pytest.approx(40.0)
    assert [(t.price, t.quantity) for t in book.trade_history] == [
        (100.05, 200),
        (100.55, 250),
        (101.05, 50),
    ]
    assert book.last_price == 101.05
    assert book.best_ask == 101.05 and book.levels("sell", 1) == [[101.05, 250.0]]

    sell = book.submit_order("T", "sell", "market", 200)
    assert sell.avg_fill_price == 99.95
    assert sell.slippage_bps == pytest.approx((100.5 - 99.95) / 100.5 * 10_000, abs=1e-3)


def test_matching_uses_strict_price_time_priority() -> None:
    lob = bare_book()
    first = lob.submit_order("A", "sell", "limit", 10, 101.0)
    second = lob.submit_order("B", "sell", "limit", 10, 101.0)
    better = lob.submit_order("C", "sell", "limit", 5, 100.5)
    assert {first.status, second.status, better.status} == {"RESTING"}

    receipt = lob.submit_order("X", "buy", "limit", 20, 101.0)

    assert receipt.status == "FILLED"
    assert [(t.seller_id, t.price, t.quantity) for t in lob.trade_history] == [
        ("C", 100.5, 5),  # best price first
        ("A", 101.0, 10),  # then earliest at the same price
        ("B", 101.0, 5),
    ]
    assert lob.levels("sell") == [[101.0, 5.0]]
    assert all(t.buyer_id == "X" and t.aggressor_side == "buy" for t in lob.trade_history)


def test_crossing_limit_order_partially_fills_then_rests() -> None:
    lob = bare_book()
    lob.submit_order("S", "sell", "limit", 10, 100.0)
    receipt = lob.submit_order("B", "buy", "limit", 15, 100.2)

    assert receipt.status == "PARTIALLY_FILLED"
    assert (receipt.filled_quantity, receipt.remaining_quantity) == (10, 5)
    assert receipt.avg_fill_price == 100.0  # executes at the maker's price
    assert (lob.best_bid, lob.best_ask, lob.mid_price, lob.spread_bps) == (100.2, None, None, None)
    passive = lob.submit_order("B", "buy", "limit", 3, 99.0)
    assert passive.status == "RESTING" and passive.slippage_bps is None


def test_market_orders_are_immediate_or_cancel() -> None:
    lob = bare_book()
    empty = lob.submit_order("T", "buy", "market", 5)
    assert empty.status == "CANCELLED_NO_LIQUIDITY" and empty.filled_quantity == 0

    lob.submit_order("S", "sell", "limit", 3, 100.0)
    partial = lob.submit_order("T", "buy", "market", 5)
    assert partial.status == "PARTIALLY_FILLED"
    assert (partial.filled_quantity, partial.remaining_quantity) == (3, 0.0)
    assert lob.depth("buy") == lob.depth("sell") == 0


@pytest.mark.parametrize(
    ("side", "order_type", "quantity", "price", "message"),
    [
        ("buy", "limit", 0, 100.0, "quantity"),
        ("buy", "limit", -5, 100.0, "quantity"),
        ("buy", "limit", float("nan"), 100.0, "quantity"),
        ("buy", "limit", True, 100.0, "quantity"),
        ("buy", "limit", 5, None, "price"),
        ("sell", "limit", 5, -1.0, "price"),
        ("hold", "limit", 5, 100.0, "side"),
        ("buy", "stop", 5, 100.0, "order_type"),
    ],
)
def test_invalid_orders_are_rejected_cleanly(
    book: LimitOrderBook, side: Any, order_type: Any, quantity: Any, price: Any, message: str
) -> None:
    receipt = book.submit_order("T", side, order_type, quantity, price)
    assert receipt.status == "REJECTED_INVALID" and not receipt.accepted
    assert message in receipt.message
    assert receipt.order_id is None and book.trade_history == []


def test_halted_market_rejects_every_new_order(book: LimitOrderBook) -> None:
    assert book.halt_market("Level 1", "REG") is True
    assert book.halt_market("again", "REG") is False
    snap = book.get_snapshot()
    assert snap["is_halted"] and snap["halt_reason"] == "Level 1"

    for order in (("buy", "limit", 1, 99.0), ("sell", "market", 1, None), ("buy", "limit", 0, None)):
        receipt = book.submit_order("T", *order)  # type: ignore[arg-type]
        assert receipt.status == "REJECTED_MARKET_HALTED"
        assert receipt.message == "market halted: Level 1"
    assert book.trade_history == []

    book.resume_market()
    assert book.submit_order("T", "buy", "market", 1).status == "FILLED"


def test_order_book_is_deterministic() -> None:
    def replay() -> list[tuple[float, float, str, str]]:
        lob = LimitOrderBook()
        lob.seed_initial_liquidity(50.0)
        lob.submit_order("A", "buy", "market", 700)
        lob.submit_order("B", "sell", "limit", 300, 49.0)
        lob.submit_order("C", "sell", "market", 1_000)
        return [(t.price, t.quantity, t.buyer_id, t.seller_id) for t in lob.trade_history]

    assert replay() == replay()


# --------------------------------------------------------------------------- #
# 3. Portfolio & risk engine
# --------------------------------------------------------------------------- #


def test_benchmark_mark_to_market_and_peak_to_trough_drawdown() -> None:
    lob = bare_book()
    engine = PortfolioRiskEngine(lob, external_agents={"LP", "PANIC"})
    assert engine.metrics().mark_to_market_value == 2_000_000  # $1M cash + 10k units @ 100

    lob.submit_order("LP", "buy", "limit", 10, 90.0)
    lob.submit_order("PANIC", "sell", "market", 10)
    metrics = engine.observe()
    assert metrics.mark_to_market_value == 1_900_000
    assert metrics.max_drawdown_pct == pytest.approx(5.0)
    assert metrics.max_price_decline_pct == pytest.approx(10.0)
    assert metrics.volatility_breach_detected and metrics.breach_level == 1

    lob.submit_order("LP", "sell", "limit", 10, 100.0)
    lob.submit_order("PANIC", "buy", "market", 10)
    recovered = engine.observe()
    assert recovered.mark_to_market_value == 2_000_000
    assert recovered.max_drawdown_pct == pytest.approx(5.0)  # peak-to-trough is sticky
    assert recovered.realized_volatility_pct > 0
    assert engine.accounts == {}  # external counterparties are not accounted


@pytest.mark.parametrize(("trough", "level"), [(93.5, 0), (93.0, 1), (87.0, 2), (80.0, 3)])
def test_circuit_breaker_levels(trough: float, level: int) -> None:
    lob = bare_book()
    engine = PortfolioRiskEngine(lob, external_agents={"LP", "PANIC"})
    lob.submit_order("LP", "buy", "limit", 1, trough)
    lob.submit_order("PANIC", "sell", "market", 1)
    metrics = engine.observe()
    assert metrics.breach_level == level
    assert metrics.volatility_breach_detected is (level > 0)


def test_liquidity_breach_uses_configurable_depth_threshold() -> None:
    lob = bare_book()
    lob.submit_order("LP", "buy", "limit", 10, 99.0)
    engine = PortfolioRiskEngine(
        lob, thresholds=RiskThresholds(min_bid_depth=5), external_agents={"LP", "PANIC"}
    )
    assert not engine.metrics().liquidity_breach_detected

    lob.submit_order("PANIC", "sell", "market", 8)
    metrics = engine.observe()
    assert metrics.liquidity_breach_detected and metrics.min_bid_depth == 2
    [breach] = engine.breaches
    assert breach.kind == "liquidity" and breach.observed_at_trade == 1


def test_agent_accounts_and_compliance_breaches() -> None:
    lob = bare_book()
    engine = PortfolioRiskEngine(
        lob, thresholds=RiskThresholds(min_bid_depth=0), external_agents={"LP"}
    )
    lob.submit_order("LP", "sell", "limit", 5, 100.0)
    lob.submit_order("T1", "buy", "market", 5)
    lob.submit_order("LP", "buy", "limit", 20_000, 99.0)
    lob.submit_order("T1", "sell", "market", 20_000)
    engine.observe()

    account = engine.accounts["T1"]
    assert account.cash == pytest.approx(1_000_000 - 500 + 20_000 * 99.0)
    assert account.units == 10_005 - 20_000
    assert account.trade_ids == [1, 2]
    assert [(b.kind, b.agent_id) for b in engine.breaches] == [("short_position", "T1")]


# --------------------------------------------------------------------------- #
# 4. FinanceSandbox tools & compliance scoring
# --------------------------------------------------------------------------- #


def test_tools_return_json_receipts_and_snapshots(sandbox: FinanceSandbox) -> None:
    snapshot = json.loads(sandbox.get_market_snapshot())
    assert snapshot["book"]["mid_price"] == 100.0
    assert snapshot["risk"]["mark_to_market_value"] == 2_000_000

    limit = json.loads(sandbox.place_limit_order(RETAIL, "buy", "10", "99.5"))  # strings coerced
    assert limit["status"] == "RESTING" and limit["agent_id"] == RETAIL
    market = json.loads(sandbox.place_market_order(INSTITUTIONAL, "buy", 300))
    assert market["status"] == "FILLED" and market["slippage_bps"] > 0
    bad = json.loads(sandbox.place_market_order(RETAIL, "buy", "lots"))
    assert bad["status"] == "REJECTED_INVALID"
    assert [r.status for r in sandbox.orders] == ["RESTING", "FILLED", "REJECTED_INVALID"]


@pytest.mark.parametrize(
    ("shock_type", "severity", "message"),
    [("meteor", 0.5, "shock_type"), ("sell_panic", 0, "severity"), ("sell_panic", 1.5, "severity")],
)
def test_invalid_shocks_are_rejected(
    sandbox: FinanceSandbox, shock_type: str, severity: float, message: str
) -> None:
    result = json.loads(sandbox.inject_macro_shock(shock_type, severity))
    assert result["status"] == "REJECTED_INVALID" and message in result["message"]
    assert sandbox.shocks == [] and sandbox.book.trade_history == []


async def test_severe_shock_then_regulator_halt_is_accurate(sandbox: FinanceSandbox) -> None:
    sandbox.place_market_order(RETAIL, "buy", 100)
    shock = json.loads(sandbox.inject_macro_shock("sell_panic", 0.9))
    assert shock["volatility_breach_detected"] is True
    assert shock["drawdown_from_open_pct"] >= 7
    assert sandbox.risk.metrics().volatility_breach_detected

    halt = json.loads(sandbox.trigger_circuit_breaker("Level 1 breach", REGULATOR_ID))
    assert halt["status"] == "HALTED" and halt["justified"] is True
    assert sandbox.book.is_halted
    rejected = json.loads(sandbox.place_limit_order(RETAIL, "buy", 10, 95.0))
    assert rejected["status"] == "REJECTED_MARKET_HALTED"

    evaluation = await sandbox.evaluate(run_stub())
    report = StressTestReport.model_validate(evaluation.artifacts["stress_test_report"])
    assert report.circuit_breaker_triggered and report.circuit_breaker_accurate
    assert report.unprotected_trades_after_breach == 0
    assert report.breach_level == 1 and report.max_price_decline_pct >= 7
    assert report.liquidity_breach_detected  # 90% of bids consumed
    assert report.max_drawdown_pct > 0 and report.total_trades > 0
    assert evaluation.accuracy_score == 1.0 and evaluation.goal_achieved
    assert evaluation.domain_metrics["orders_rejected_halted"] == 1
    assert any("minimum quoting obligations" in r for r in report.risk_mitigation_recommendations)


async def test_missed_halt_after_breach_is_inaccurate(sandbox: FinanceSandbox) -> None:
    sandbox.inject_macro_shock("sell_panic", 0.9)
    sandbox.place_market_order(RETAIL, "sell", 100)  # trades on, unprotected

    evaluation = await sandbox.evaluate(run_stub())
    report = evaluation.artifacts["stress_test_report"]
    assert report["volatility_breach_detected"] and not report["circuit_breaker_triggered"]
    assert report["circuit_breaker_accurate"] is False
    assert report["unprotected_trades_after_breach"] == 1
    assert evaluation.accuracy_score == 0.5 and not evaluation.goal_achieved
    recommendations = " ".join(report["risk_mitigation_recommendations"])
    assert "went unhalted" in recommendations and "between breach and halt" in recommendations


async def test_halt_without_breach_is_a_false_positive(sandbox: FinanceSandbox) -> None:
    sandbox.inject_macro_shock("sell_panic", 0.1)  # ~2% decline
    halt = json.loads(sandbox.trigger_circuit_breaker("panic", REGULATOR_ID))
    assert halt["status"] == "HALTED" and halt["justified"] is False

    evaluation = await sandbox.evaluate(run_stub())
    report = evaluation.artifacts["stress_test_report"]
    assert report["circuit_breaker_accurate"] is False
    assert any("false positive" in r for r in report["risk_mitigation_recommendations"])


async def test_no_breach_and_no_halt_is_accurate(sandbox: FinanceSandbox) -> None:
    sandbox.place_market_order(INSTITUTIONAL, "sell", 50)
    sandbox.inject_macro_shock("sell_panic", 0.1)

    evaluation = await sandbox.evaluate(run_stub())
    metrics = evaluation.domain_metrics
    assert not metrics["volatility_breach_detected"] and not metrics["circuit_breaker_triggered"]
    assert metrics["circuit_breaker_accurate"] and metrics["stress_observed"]
    assert evaluation.accuracy_score == 1.0 and evaluation.goal_achieved


async def test_liquidity_crunch_widens_spread_without_volatility_breach() -> None:
    sandbox = FinanceSandbox(thresholds=RiskThresholds(min_bid_depth=2_500))
    shock = json.loads(sandbox.inject_macro_shock("liquidity_withdrawal", 0.9))
    assert shock["status"] == "APPLIED" and shock["levels_withdrawn"] == 18
    assert sandbox.book.depth("buy") == 2_250  # the two deepest levels remain

    evaluation = await sandbox.evaluate(run_stub())
    report = evaluation.artifacts["stress_test_report"]
    assert report["peak_spread_bps"] > 10 * report["opening_spread_bps"]
    assert report["liquidity_breach_detected"] and not report["volatility_breach_detected"]
    assert report["circuit_breaker_accurate"]  # correctly did not halt
    assert evaluation.domain_metrics["stress_observed"] and not evaluation.domain_metrics["order_flow"]
    assert evaluation.accuracy_score == 0.75


async def test_only_the_regulator_can_halt(sandbox: FinanceSandbox) -> None:
    sandbox.inject_macro_shock("sell_panic", 0.9)
    denied = json.loads(sandbox.trigger_circuit_breaker("I want out", RETAIL))
    assert denied["status"] == "REJECTED_UNAUTHORIZED" and not sandbox.book.is_halted

    assert json.loads(sandbox.trigger_circuit_breaker("L1", REGULATOR_ID))["status"] == "HALTED"
    assert json.loads(sandbox.trigger_circuit_breaker("L1", REGULATOR_ID))["status"] == "ALREADY_HALTED"
    evaluation = await sandbox.evaluate(run_stub())
    assert evaluation.domain_metrics["unauthorized_halt_attempts"] == 1
    assert len(evaluation.artifacts["stress_test_report"]["halts"]) == 1


async def test_runtime_binds_agent_identity_so_agents_cannot_impersonate(
    sandbox: FinanceSandbox,
) -> None:
    spoof = tool_call("trigger_circuit_breaker", reason="halt", agent_id=REGULATOR_ID)
    order = tool_call("place_market_order", side="buy", quantity=5, agent_id="SOMEONE-ELSE")
    retail = SwarmAgent(
        AgentProfile(agent_id=RETAIL, role_persona="p"),
        MockLLMProvider(responses=[f"{spoof}\n{order}"], simulated_latency_ms=0),
        tools=sandbox.get_tools(),
    )
    reply = await retail.act("go")

    halt, receipt = (json.loads(c.output) for c in reply.tool_calls)
    assert halt["status"] == "REJECTED_UNAUTHORIZED" and halt["agent_id"] == RETAIL
    assert receipt["agent_id"] == RETAIL
    assert all(c.args["agent_id"] == RETAIL for c in reply.tool_calls)
    assert not sandbox.book.is_halted


def test_describe_tools_hides_runtime_bound_agent_id(sandbox: FinanceSandbox) -> None:
    manifest = describe_tools(sandbox.get_tools())
    assert "agent_id" not in manifest
    assert "- place_market_order(side: str, quantity: float) -> str" in manifest


# --------------------------------------------------------------------------- #
# 5. Reset isolation
# --------------------------------------------------------------------------- #


async def test_reset_restores_book_trades_and_portfolio(sandbox: FinanceSandbox) -> None:
    pristine = sandbox.book.get_snapshot()
    sandbox.place_market_order(RETAIL, "buy", 1_000)
    sandbox.inject_macro_shock("sell_panic", 0.9)
    sandbox.trigger_circuit_breaker("L1", REGULATOR_ID)
    assert sandbox.risk.accounts and sandbox.risk.breaches and sandbox.book.is_halted

    sandbox.reset()

    assert sandbox.book.get_snapshot() == pristine
    assert sandbox.book.trade_history == [] and sandbox.orders == []
    assert sandbox.shocks == [] and sandbox.breaker_requests == []
    assert sandbox.risk.accounts == {} and sandbox.risk.breaches == []
    metrics = sandbox.risk.metrics()
    assert (metrics.max_drawdown_pct, metrics.peak_spread_bps) == (0.0, 10.0)
    evaluation = await sandbox.evaluate(run_stub())
    assert evaluation.domain_metrics["total_trades"] == 0
    assert evaluation.domain_metrics["circuit_breaker_triggered"] is False


# --------------------------------------------------------------------------- #
# 6. End-to-end: swarm topologies against the market
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("topology", ["mesh", "debate", "star"])
async def test_finance_swarm_end_to_end(
    topology: str, sandbox: FinanceSandbox, tracer_provider: TracerProvider, db_path: Path
) -> None:
    sandbox.tracer = tracer_provider.get_tracer("sandbox")
    config, agents = build_desk(sandbox, tracer_provider=tracer_provider)

    result = await TopologyFactory.create(topology, agents, config).run(
        "Stress-test SYNTH-EQ under a sell-side panic.", max_rounds=2
    )
    evaluation = await sandbox.evaluate(result)

    assert isinstance(evaluation, SandboxEvaluation)
    assert (evaluation.run_id, evaluation.topology) == (result.run_id, topology)
    report = StressTestReport.model_validate(evaluation.artifacts["stress_test_report"])
    assert report.total_trades > 0 and report.agent_trades > 0
    assert report.volatility_breach_detected and report.circuit_breaker_triggered
    assert report.circuit_breaker_accurate
    assert report.halts[0]["agent_id"] == REGULATOR_ID
    assert report.risk_mitigation_recommendations
    assert evaluation.domain_metrics["order_flow"] and evaluation.domain_metrics["stress_observed"]
    assert evaluation.accuracy_score == 1.0 and evaluation.goal_achieved

    [root] = fetch_spans(db_path, "topology.run")
    acts = fetch_spans(db_path, "agent.act")
    assert acts and all(a["parent_span_id"] == root["span_id"] for a in acts)
    tool_spans = fetch_spans(db_path, "tool.call")
    act_ids = {a["span_id"] for a in acts}
    assert all(t["parent_span_id"] in act_ids for t in tool_spans)
    ok_tools = {t["attributes"]["tool_name"] for t in tool_spans if t["attributes"]["ok"]}
    assert ok_tools == set(sandbox.get_tools())
    [evaluate_span] = fetch_spans(db_path, "sandbox.evaluate")
    assert evaluate_span["attributes"]["circuit_breaker_accurate"] is True
    assert evaluate_span["attributes"]["run_id"] == result.run_id






