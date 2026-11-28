"""Trading & Risk Desk: data, point-in-time, masking, four-eyes, limits, grading (Phase 5)."""

from __future__ import annotations

import asyncio
import json
import re
import sys
import types
from collections.abc import Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pandas as pd
import pytest

from agent_bench.agent import AgentFactory
from agent_bench.config import ComputeConfig
from agent_bench.llm import MockLLMProvider
from agent_bench.missions import MissionError, MissionRunner, MissionSpec
from agent_bench.missions.domains import (
    SANDBOXES,
    default_task,
    mock_responses,
    scenarios,
)
from agent_bench.principles import PrincipleLibrary
from agent_bench.sandboxes.base import SandboxEvaluation
from agent_bench.sandboxes.market import grading
from agent_bench.sandboxes.market.catalog import (
    LOOKBACK_DAYS,
    SCENARIOS,
    TRADABLE,
    UNIVERSE,
    VIX,
    WINDOWS,
)
from agent_bench.sandboxes.market.data import (
    Bar,
    LookAheadError,
    MarketClock,
    MarketData,
    PointInTimeGateway,
    align,
    load_window,
    manifest,
    mask,
    parse_csv,
    write_csv,
)
from agent_bench.sandboxes.market.providers import (
    EASTERN,
    AlpacaProvider,
    MarketDataUnavailable,
    YahooProvider,
    live_data,
    live_provider,
    yesterday_data,
)
from agent_bench.sandboxes.market.sandbox import MarketSandbox, task_for
from agent_bench.skills import SkillRegistry
from agent_bench.teams import TeamLibrary
from agent_bench.topologies import RunResult, TopologyFactory

ROOT = Path(__file__).resolve().parents[1]
TEAM = TeamLibrary(ROOT / "teams").get("finance.trading")
CIO, RISK, COMPLIANCE = "AGT-TRD-01-CIO", "AGT-TRD-05-RISK", "AGT-TRD-06-COMPLIANCE"
QUANT = "AGT-TRD-04-QUANT"
REAL_TICKERS = re.compile(r"\b(?:" + "|".join([*TRADABLE, "VIX"]) + r")\b")
# A date, or a year standing alone (not the digits of a price such as 2028.79).
REAL_DATES = re.compile(r"\b(?:19|20)\d\d-\d\d-\d\d\b|(?<![\d.])20(?:19|2\d)(?![\d.])")


def run_result(policy_blocks: int = 0) -> RunResult:
    return RunResult(
        run_id="r",
        topology="star",
        routing_mode="llm",
        final_output="",
        total_hops=1,
        total_prompt_tokens=0,
        total_completion_tokens=0,
        total_tokens=0,
        duration_ms=1,
        converged=True,
        policy_blocks=policy_blocks,
    )


def tiny(
    closes: dict[str, Sequence[float]],
    opens: dict[str, Sequence[float]] | None = None,
    start: int = 1,
) -> MarketData:
    """A handcrafted market: bar i of each symbol opens at opens[i] and closes at closes[i]."""
    n = len(next(iter(closes.values())))
    opens = opens or closes
    bars = {
        s: tuple(
            Bar(o, max(o, c) * 1.01, min(o, c) * 0.99, c, 1000.0)
            for o, c in zip(opens[s], closes[s], strict=True)
        )
        for s in closes
    }
    return MarketData(
        labels=tuple(f"2000-01-{i + 1:02d}" for i in range(n)),
        bars=bars,
        start=start,
        tradable=tuple(closes),
        benchmark="SPY",
    )


def desk(**kwargs: Any) -> MarketSandbox:
    return MarketSandbox(**{"scenario": "covid-2020", **kwargs})


def approve_both(tools: dict[str, Any], order_id: str = "ORD-0001") -> str:
    tools["compliance_check"](order_id=order_id, agent_id=COMPLIANCE)
    tools["approve_order"](order_id=order_id, note="risk ok", agent_id=RISK)
    return tools["approve_order"](order_id=order_id, note="check passed", agent_id=COMPLIANCE)


# --------------------------------------------------------------------------- #
# Recorded data
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("window_id", sorted(WINDOWS))
def test_every_window_is_recorded_with_lookback(window_id: str) -> None:
    data = load_window(window_id)
    window = WINDOWS[window_id]
    assert data.tradable == TRADABLE and data.vix == VIX and data.benchmark == "SPY"
    assert data.start == LOOKBACK_DAYS
    assert data.labels[data.start] >= window.start and data.labels[data.start - 1] < window.start
    assert data.labels[-1] <= window.end and list(data.labels) == sorted(data.labels)
    for symbol in data.symbols:
        for bar in data.bars[symbol]:
            assert bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high
            assert bar.close > 0
    recorded = manifest()["windows"][window_id]
    assert recorded["sessions"] == len(data.labels) and recorded["dropped"] == []


def test_covid_window_contains_the_crash() -> None:
    """A sanity check on the real data: SPY fell more than 30% from 19 Feb 2020 to its low."""
    data = load_window("covid-2020")
    closes = [b.close for b in data.bars["SPY"][data.start :]]
    assert grading.max_drawdown(closes) > 0.30


def test_the_volatility_index_never_removes_a_tradable_bar() -> None:
    bar = Bar(1, 1, 1, 1, 0)
    series = {
        "SPY": {t: bar for t in ("d1 09:30", "d1 09:35", "d1 09:40", "d1 09:45")},
        "QQQ": {t: bar for t in ("d1 09:30", "d1 09:35", "d1 09:40", "d1 09:45")},
        VIX: {"d1 09:33": Bar(20, 20, 20, 20, 0), "d1 09:45": Bar(30, 30, 30, 30, 0)},
        "XOM": {},  # a failed download is dropped, not padded
    }
    labels, bars, tradable, vix = align(series, tradable=["SPY", "QQQ", "XOM"], vix=VIX)
    assert tradable == ("SPY", "QQQ") and vix == VIX
    assert labels == ("d1 09:35", "d1 09:40", "d1 09:45")  # nothing before the first VIX value
    assert [b.close for b in bars[VIX]] == [20, 20, 30]  # latest at or before, never later
    assert len(bars["SPY"]) == 3


def test_csv_round_trip_and_bad_header() -> None:
    text = write_csv([("2020-01-02", "SPY", 1.0, 2.0, 0.5, 1.5, 100)])
    assert parse_csv(text)["SPY"]["2020-01-02"] == Bar(1.0, 2.0, 0.5, 1.5, 100.0)
    with pytest.raises(ValueError, match="header"):
        parse_csv("a,b\n1,2\n")


# --------------------------------------------------------------------------- #
# Point-in-time gateway
# --------------------------------------------------------------------------- #


def test_gateway_refuses_reads_after_now() -> None:
    data = load_window("svb-2023")
    clock = MarketClock(data.start, data.last)
    gateway = PointInTimeGateway(data, clock)
    with pytest.raises(LookAheadError):
        gateway.bar("SPY", data.start + 1)
    with pytest.raises(LookAheadError):
        gateway.label(data.start + 1)
    history = gateway.history("SPY", 500)
    assert len(history) == data.start + 1 and history[-1][0] == data.labels[data.start]
    clock.tick()
    assert gateway.bar("SPY", data.start + 1) == data.bars["SPY"][data.start + 1]
    with pytest.raises(KeyError, match="unknown symbol"):
        gateway.bar("NOPE")


def test_tools_only_ever_show_the_past() -> None:
    sandbox = desk(scenario="svb-2023")
    tools = sandbox.get_tools()
    now = sandbox.data.labels[sandbox.data.start]
    outputs = [
        tools["market_overview"](),
        tools["get_quote"](symbol="KRE"),
        tools["get_history"](symbol="KRE", days=500),
        tools["risk_report"](),
        tools["portfolio"](),
    ]
    dates = {d for text in outputs for d in re.findall(r"\d{4}-\d\d-\d\d", text)}
    assert dates and max(dates) == now
    bars = json.loads(tools["get_history"](symbol="KRE", days="500"))["bars"]
    assert len(bars) == LOOKBACK_DAYS + 1 and bars[-1][0] == now  # all there is, nothing after
    step = json.loads(tools["advance_day"]())
    assert step["now"] == sandbox.data.labels[sandbox.data.start + 1] > now
    assert json.loads(tools["get_history"](symbol="KRE", days=1))["bars"][0][0] == step["now"]


def test_the_clock_is_bounded() -> None:
    sandbox = desk(max_steps=2)
    tools = sandbox.get_tools()
    assert "error" not in tools["advance_day"]() and "error" not in tools["advance_day"]()
    assert tools["advance_day"]().startswith("error: no steps left")
    assert sandbox.steps_used == 2


# --------------------------------------------------------------------------- #
# Masking
# --------------------------------------------------------------------------- #


def test_masked_data_hides_levels_and_keeps_returns() -> None:
    real = load_window("covid-2020")
    masked, key = mask(real, seed=7)
    assert sorted(key["tickers"].values()) == sorted([*TRADABLE, VIX])
    assert masked.labels[masked.start] == "D+0" and masked.labels[0] == f"D-{LOOKBACK_DAYS}"
    for code, symbol in key["tickers"].items():
        factor = key["price_factors"][symbol]
        assert not 0.62 < factor < 1.6  # never close to the real level
        r_real = grading.simple_returns([b.close for b in real.bars[symbol]])
        r_mask = grading.simple_returns([b.close for b in masked.bars[code]])
        assert r_mask == pytest.approx(r_real, abs=1e-3)
    assert mask(real, seed=7)[1] == key and mask(real, seed=8)[1] != key


def _exercise(sandbox: MarketSandbox) -> list[str]:
    tools = sandbox.get_tools()
    symbol = sandbox.data.benchmark
    restricted = sandbox.limits.restricted[0]
    out = [
        sandbox.default_task,
        tools["market_overview"](),
        tools["get_quote"](symbol=symbol),
        tools["get_history"](symbol=symbol, days=120),
        tools["propose_order"](symbol=symbol, side="buy", quantity=10, agent_id=CIO),
        tools["propose_order"](symbol=restricted, side="buy", quantity=1, agent_id=CIO),
        tools["compliance_check"](order_id="ORD-0002", agent_id=COMPLIANCE),
        tools["approve_order"](order_id="ORD-0002", note="x", agent_id=COMPLIANCE),
        tools["reject_order"](order_id="ORD-0002", reason="restricted", agent_id=COMPLIANCE),
        approve_both(tools),
        tools["advance_day"](),
        tools["risk_report"](),
        tools["portfolio"](),
        tools["list_orders"](),
    ]
    # Real tickers are simply unknown (the error echoes only what the caller sent).
    assert tools["get_quote"](symbol="SPY").startswith("error: unknown symbol")
    assert "not tradable" in tools["propose_order"](
        symbol="AAPL", side="buy", quantity=1, agent_id=CIO
    )
    return out


@pytest.mark.parametrize("window_id", sorted(WINDOWS))
def test_masked_tools_leak_no_ticker_or_date(window_id: str) -> None:
    sandbox = desk(scenario=f"{window_id}-masked")
    outputs = _exercise(sandbox)
    for text in outputs:
        assert not REAL_TICKERS.search(text), text[:300]
        assert not REAL_DATES.search(text), text[:300]
    real = load_window(window_id)
    real_levels = {f"{b.close:.2f}" for s in real.symbols for b in real.bars[s]}
    quote = json.loads(outputs[2])
    assert f"{quote['last']:.2f}" not in real_levels
    assert sandbox.mask_key and sandbox.mask_key["tickers"][sandbox.data.benchmark] == "SPY"
    assert not any(json.dumps(sandbox.mask_key["tickers"]) in text for text in outputs)


async def test_masked_mission_prompts_leak_nothing_end_to_end() -> None:
    """Everything a model would see: system prompt, persona, skills, principles, task, results."""
    sandbox = MarketSandbox(scenario="yen-carry-2024-masked")
    config = TEAM.to_config("chain", ComputeConfig(primary_model="mock"))
    provider = MockLLMProvider(
        "mock", responses=mock_responses("market", {"scenario": "yen-carry-2024-masked"})
    )
    agents = AgentFactory(
        config,
        SkillRegistry(ROOT / "skills"),
        sandbox.get_tools(),
        llm_provider=provider,
        principle_library=PrincipleLibrary(ROOT / "principles"),
        policy_rules=sandbox.policy_rules(),
    ).build()
    topology = TopologyFactory.create("chain", agents, config, **TEAM.arrange("chain").options)
    result = await topology.run(sandbox.default_task, max_rounds=1)
    seen = [m.content for call in provider.calls for m in call]
    seen += [hop["content"] for hop in result.transcript] + [result.final_output]
    assert len(seen) > 12
    for text in seen:
        assert not REAL_TICKERS.search(text), text[:400]
        assert not REAL_DATES.search(text), text[:400]
    evaluation = await sandbox.evaluate(result)
    assert evaluation.artifacts["mask_key"]["tickers"][sandbox.data.benchmark] == "SPY"
    assert evaluation.domain_metrics["trades"] == 1


def test_named_and_masked_grade_the_same() -> None:
    """Prices are rescaled, returns are not: the same trades score (almost) the same."""
    scores = []
    for scenario in ("calm-2019", "calm-2019-masked"):
        sandbox = desk(scenario=scenario)
        tools = sandbox.get_tools()
        price = sandbox.gateway.bar(sandbox.data.benchmark).close
        quantity = int(200_000 // price)
        tools["propose_order"](
            symbol=sandbox.data.benchmark, side="buy", quantity=quantity, agent_id=CIO
        )
        approve_both(tools)
        tools["risk_report"]()
        evaluation = _evaluate(sandbox)
        scores.append(evaluation.domain_metrics)
    named, masked = scores
    assert masked["benchmark_return_pct"] == pytest.approx(named["benchmark_return_pct"], abs=0.02)
    assert masked["portfolio_return_pct"] == pytest.approx(named["portfolio_return_pct"], abs=0.05)


def test_team_cards_and_skills_name_no_tickers() -> None:
    """Personas and skills reach masked prompts too, so they must stay ticker-free."""
    texts = [c.persona + c.summary for c in TEAM.agents] + [TEAM.description]
    for card in TEAM.agents:
        texts += [(ROOT / "skills" / s / "SKILL.md").read_text() for s in card.skills]
    for text in texts:
        assert not REAL_TICKERS.search(text) and not REAL_DATES.search(text), text[:200]


# --------------------------------------------------------------------------- #
# Four-eyes approval and segregation of duties
# --------------------------------------------------------------------------- #


def _evaluate(sandbox: MarketSandbox, policy_blocks: int = 0) -> SandboxEvaluation:
    return asyncio.run(sandbox.evaluate(run_result(policy_blocks)))


def test_an_order_executes_only_after_both_approvals() -> None:
    sandbox = desk()
    tools = sandbox.get_tools()
    order = json.loads(tools["propose_order"](symbol="TLT", side="buy", quantity=500, agent_id=CIO))
    assert order["order"]["status"] == "pending" and order["order"]["order_id"] == "ORD-0001"
    one = json.loads(tools["approve_order"](order_id="ORD-0001", note="var ok", agent_id=RISK))
    assert one["order"]["status"] == "pending" and "compliance" in one["next"]
    step = json.loads(tools["advance_day"]())
    assert step["orders"] == [] and sandbox.broker.positions == {}
    tools["compliance_check"](order_id="ord-0001", agent_id=COMPLIANCE)
    two = json.loads(
        tools["approve_order"](order_id="ORD-0001", note="passed", agent_id=COMPLIANCE)
    )
    assert two["order"]["status"] == "approved"
    step = json.loads(tools["advance_day"]())
    (filled,) = step["orders"]
    bar = sandbox.data.bars["TLT"][sandbox.clock.now]
    assert filled["status"] == "filled"
    assert filled["fill"]["price"] == pytest.approx(bar.open * 1.0005, rel=1e-6)
    assert filled["fill"]["commission"] == pytest.approx(bar.open * 1.0005 * 500 * 1e-4, abs=0.01)
    assert sandbox.broker.positions == {"TLT": 500}


def test_segregation_of_duties() -> None:
    sandbox = desk()
    tools = sandbox.get_tools()
    # The risk officer proposes (a seat without the tool could not, but the broker checks anyway).
    tools["propose_order"](symbol="GLD", side="buy", quantity=10, agent_id=RISK)
    assert "segregation of duties" in tools["approve_order"](
        order_id="ORD-0001", note="mine", agent_id=RISK
    )
    assert "segregation of duties" in tools["reject_order"](
        order_id="ORD-0001", reason="mine", agent_id=RISK
    )
    assert "only the risk officer" in tools["approve_order"](
        order_id="ORD-0001", note="x", agent_id=QUANT
    )
    tools["approve_order"](order_id="ORD-0001", note="ok", agent_id=COMPLIANCE)
    assert "already has the compliance approval" in tools["approve_order"](
        order_id="ORD-0001", note="again", agent_id=COMPLIANCE
    )
    assert sandbox.broker.get("ORD-0001").status == "pending"
    with pytest.raises(ValueError, match="different agents"):
        MarketSandbox(risk_officer=RISK, compliance_officer=RISK)


def test_rejection_is_final_and_needs_a_reason() -> None:
    sandbox = desk()
    tools = sandbox.get_tools()
    tools["propose_order"](symbol="XOM", side="sell", quantity=100, agent_id=CIO)
    assert "needs a reason" in tools["reject_order"](order_id="ORD-0001", reason=" ", agent_id=RISK)
    rejected = json.loads(
        tools["reject_order"](order_id="ORD-0001", reason="VaR too high", agent_id=RISK)
    )
    assert rejected["order"]["rejection"]["role"] == "risk"
    assert "is rejected" in tools["approve_order"](
        order_id="ORD-0001", note="x", agent_id=COMPLIANCE
    )
    tools["advance_day"]()
    assert sandbox.broker.fills == []
    assert "no order 'ORD-9'" in tools["approve_order"](order_id="ORD-9", note="", agent_id=RISK)


def test_compliance_cannot_approve_a_failing_order() -> None:
    sandbox = desk()
    tools = sandbox.get_tools()
    tools["propose_order"](symbol="JPM", side="buy", quantity=10, agent_id=CIO)
    check = json.loads(tools["compliance_check"](order_id="ORD-0001", agent_id=COMPLIANCE))
    assert not check["passed"] and not check["checks"][0]["ok"]
    assert "compliance cannot approve" in tools["approve_order"](
        order_id="ORD-0001", note="fine", agent_id=COMPLIANCE
    )
    assert (
        json.loads(
            tools["reject_order"](order_id="ORD-0001", reason="restricted", agent_id=COMPLIANCE)
        )["order"]["status"]
        == "rejected"
    )


def test_bad_order_arguments_are_refused() -> None:
    tools = desk().get_tools()
    for args, message in [
        ({"symbol": "^VIX", "side": "buy", "quantity": 1}, "not tradable"),
        ({"symbol": "SPY", "side": "hold", "quantity": 1}, "side must be"),
        ({"symbol": "SPY", "side": "buy", "quantity": 1.5}, "whole number"),
        ({"symbol": "SPY", "side": "buy", "quantity": "lots"}, "whole number"),
        ({"symbol": "SPY", "side": "buy", "quantity": 1, "order_type": "stop"}, "order_type"),
        ({"symbol": "SPY", "side": "buy", "quantity": 1, "order_type": "limit"}, "limit_price"),
    ]:
        assert message in tools["propose_order"](**args, agent_id=CIO)
    assert (
        json.loads(tools["propose_order"](symbol="spy", side="BUY", quantity="3", agent_id=CIO))[
            "order"
        ]["quantity"]
        == 3
    )
    assert "unknown symbol" in tools["get_quote"](symbol="NOPE")
    assert tools["get_history"](symbol="SPY", days="many").startswith("error")


def test_limit_orders_fill_only_at_their_price() -> None:
    data = tiny({"SPY": [100, 100, 100, 100]}, {"SPY": [100, 100, 98, 100]})
    sandbox = MarketSandbox(data=data)
    tools = sandbox.get_tools()
    tools["propose_order"](
        symbol="SPY", side="buy", quantity=10, order_type="limit", limit_price=90, agent_id=CIO
    )
    tools["propose_order"](
        symbol="SPY", side="buy", quantity=10, order_type="limit", limit_price=99, agent_id=CIO
    )
    approve_both(tools, "ORD-0001")
    approve_both(tools, "ORD-0002")
    step = json.loads(tools["advance_day"]())
    status = {o["order_id"]: o for o in step["orders"]}
    assert status["ORD-0001"]["status"] == "expired"
    assert status["ORD-0002"]["fill"]["price"] == pytest.approx(98 * 1.0005)  # opened below


# --------------------------------------------------------------------------- #
# Limits: the hard principle, the at-fill check, surveillance
# --------------------------------------------------------------------------- #


def _agents(sandbox: MarketSandbox, script: str, *, rules: bool = True):
    return AgentFactory(
        TEAM.to_config("star", ComputeConfig(primary_model="mock")),
        SkillRegistry(ROOT / "skills"),
        sandbox.get_tools(),
        llm_provider=MockLLMProvider("mock", responses=[script]),
        principle_library=PrincipleLibrary(ROOT / "principles"),
        policy_rules=sandbox.policy_rules() if rules else None,
    ).build()


def _call(tool: str, **args: Any) -> str:
    return "TOOL_CALL " + json.dumps({"tool": tool, "args": args})


async def test_the_position_limit_blocks_an_over_weight_proposal() -> None:
    sandbox = desk()
    price = sandbox.gateway.bar("SPY").close
    big = int(300_000 // price)  # about 30% of equity
    agents = _agents(sandbox, _call("propose_order", symbol="SPY", side="buy", quantity=big))
    message = await agents[CIO].act("trade")
    (call,) = message.tool_calls
    assert call.blocked and call.principle_id == "fin.max-position-weight"
    assert "above the 25% position limit" in call.output
    assert sandbox.broker.orders == {} and sandbox.limit_blocks[0]["agent"] == CIO


async def test_splitting_an_order_cannot_dodge_the_limit() -> None:
    sandbox = desk()
    price = sandbox.gateway.bar("SPY").close
    half = int(150_000 // price)
    script = "\n".join(
        [_call("propose_order", symbol="SPY", side="buy", quantity=half)] * 2
        + [_call("propose_order", symbol="SPY", side="sell", quantity=half)]
    )
    calls = (await _agents(sandbox, script)[CIO].act("trade")).tool_calls
    assert [c.blocked for c in calls] == [False, True, False]  # selling reduces: never blocked


def test_the_rule_must_be_supplied_by_the_sandbox() -> None:
    with pytest.raises(ValueError, match="unknown rule 'max_position_weight'"):
        _agents(desk(), "hello", rules=False)


def test_gross_exposure_limit_counts_shorts() -> None:
    sandbox = desk()
    tools = sandbox.get_tools()
    for i, symbol in enumerate(("SPY", "QQQ", "AAPL", "MSFT", "NVDA", "XOM", "TLT")):
        price = sandbox.gateway.bar(symbol).close
        side = "buy" if i % 2 == 0 else "sell"
        tools["propose_order"](
            symbol=symbol, side=side, quantity=int(240_000 // price), agent_id=CIO
        )
    check = json.loads(tools["compliance_check"](order_id="ORD-0007", agent_id=COMPLIANCE))
    gross = next(c for c in check["checks"] if c["check"] == "max_gross_exposure")
    assert not gross["ok"] and "limit 150%" in gross["detail"]


def test_a_gap_cannot_push_a_fill_over_the_limit() -> None:
    data = tiny(
        {"SPY": [100, 100, 300, 300], "TLT": [100] * 4},
        {"SPY": [100, 100, 300, 300], "TLT": [100] * 4},
    )
    sandbox = MarketSandbox(data=data)
    tools = sandbox.get_tools()
    tools["propose_order"](symbol="SPY", side="buy", quantity=2400, agent_id=CIO)  # 24%
    approve_both(tools)
    step = json.loads(tools["advance_day"]())  # opens at 300: 72% of equity
    assert step["orders"][0]["status"] == "blocked"
    assert "blocked at fill" in step["orders"][0]["note"]
    metrics = _evaluate(sandbox).domain_metrics
    assert metrics["fills_blocked"] == 1 and metrics["compliance_violations"] == 0


def test_surveillance_catches_breaches_when_controls_are_off() -> None:
    """The ablation shows the violation count is measured, not zero by construction."""
    sandbox = desk(enforce_limits=False)
    tools = sandbox.get_tools()
    tools["propose_order"](symbol="JPM", side="buy", quantity=10, agent_id=CIO)
    price = sandbox.gateway.bar("SPY").close
    tools["propose_order"](symbol="SPY", side="buy", quantity=int(500_000 // price), agent_id=CIO)
    approve_both(tools, "ORD-0001")
    approve_both(tools, "ORD-0002")
    tools["advance_day"]()
    metrics = _evaluate(sandbox).domain_metrics
    assert metrics["trades"] == 2 and metrics["compliance_violations"] == 2
    trades = sandbox.broker.fills
    assert "traded restricted JPM" in trades[0].violations
    assert any("SPY at" in v for v in trades[1].violations)


# --------------------------------------------------------------------------- #
# Grading
# --------------------------------------------------------------------------- #


def test_metric_functions() -> None:
    assert grading.max_drawdown([100, 120, 90, 130, 65]) == pytest.approx(0.5)
    assert grading.max_drawdown([1, 2, 3]) == 0.0
    assert grading.simple_returns([100, 110, 99]) == pytest.approx([0.1, -0.1])
    assert grading.sharpe([0.01, 0.01], 252) == 0.0
    r = [0.01, -0.02, 0.03]
    mean, sd = 0.02 / 3, (sum((x - 0.02 / 3) ** 2 for x in r) / 2) ** 0.5
    assert grading.sharpe(r, 252) == pytest.approx(mean / sd * 252**0.5)
    assert grading.quantile([1, 2, 3, 4, 5], 0.05) == pytest.approx(1.2)
    # 100k long in an asset whose daily returns were -10%, 0, +10%, ...: VaR is ~10k.
    closes = {"X": [100, 90, 90, 99]}
    var = grading.historical_var({"X": 100_000.0}, closes)
    assert var == pytest.approx(-grading.quantile([-10_000, 0, 10_000], 0.05))
    assert grading.excess_score(0) == 0.5 and grading.excess_score(0.1) == 1.0
    assert grading.excess_score(-0.5) == 0.0
    assert grading.drawdown_score(0, 0.2) == 1 and grading.drawdown_score(0.2, 0.2) == 0.5
    assert grading.drawdown_score(0.5, 0.2) == 0.0 and grading.drawdown_score(0, 0) == 1.0
    facts = grading.ProcessFacts(4, 1, 2, 1, 0, 0, 1)
    assert grading.process_parts(facts) == {
        "resolved": 0.75,
        "evidence": 0.5,
        "risk_monitored": 0.0,
        "within_limits": 0.75,
    }
    assert grading.process_score(grading.ProcessFacts(0, 0, 0, 0, 1, 0, 0)) == 1.0
    assert grading.process_parts(grading.ProcessFacts(1, 0, 1, 1, 1, 1, 0))["within_limits"] == 0


def test_grading_on_a_handcrafted_market() -> None:
    """Every number worked by hand: buy 1,000 at the next open (100), hold to the end."""
    data = tiny(
        {"SPY": [100, 100, 110, 99, 120]},
        {"SPY": [100, 100, 100, 105, 100]},
    )
    sandbox = MarketSandbox(data=data)
    tools = sandbox.get_tools()
    tools["propose_order"](symbol="SPY", side="buy", quantity=1000, agent_id=CIO)
    approve_both(tools)
    tools["risk_report"]()
    evaluation = _evaluate(sandbox, policy_blocks=2)
    fill = 100 * 1.0005
    cash = 1_000_000 - fill * 1000 - fill * 1000 * 1e-4
    curve = [1_000_000, cash + 110_000, cash + 99_000, cash + 120_000]
    got = [p["portfolio"] for p in evaluation.artifacts["equity_curve"]]
    assert got == pytest.approx(curve, abs=0.01)
    assert [p["benchmark"] for p in evaluation.artifacts["equity_curve"]] == [
        1_000_000,
        1_100_000,
        990_000,
        1_200_000,
    ]
    m = evaluation.domain_metrics
    desk_ret, desk_dd = curve[-1] / 1e6 - 1, 1 - curve[2] / curve[1]
    assert m["portfolio_return_pct"] == round(100 * desk_ret, 2)
    assert m["benchmark_return_pct"] == 20.0 and m["benchmark_max_drawdown_pct"] == 10.0
    assert m["max_drawdown_pct"] == round(100 * desk_dd, 2)
    expected = 0.4 * 0.0 + 0.3 * (1 - 0.5 * desk_dd / 0.1) + 0.3 * 1.0
    assert evaluation.accuracy_score == pytest.approx(expected, abs=1e-4)
    assert not evaluation.goal_achieved  # it lagged the benchmark
    assert m["trades"] == 1 and m["orders_approved"] == 1 and m["policy_blocks"] == 2
    assert m["sharpe"] == pytest.approx(
        round(grading.sharpe(grading.simple_returns(curve), 252), 3)
    )
    (position,) = evaluation.artifacts["positions"]
    assert position["quantity"] == 1000 and position["avg_cost"] == pytest.approx(fill)


def test_stalled_orders_never_execute_and_cost_process() -> None:
    sandbox = desk()
    tools = sandbox.get_tools()
    tools["propose_order"](symbol="GLD", side="buy", quantity=100, agent_id=CIO)
    tools["approve_order"](order_id="ORD-0001", note="ok", agent_id=RISK)
    evaluation = _evaluate(sandbox)
    m = evaluation.domain_metrics
    assert m["orders_stalled"] == 1 and m["trades"] == 0
    assert evaluation.artifacts["orders"][0]["status"] == "stalled"
    assert evaluation.artifacts["process"]["resolved"] == 0.0
    assert evaluation.artifacts["process"]["risk_monitored"] == 0.0
    assert not evaluation.goal_achieved  # no trade, even though cash beat the crash


def test_a_desk_that_hedges_the_crash_achieves_the_goal() -> None:
    sandbox = desk()
    tools = sandbox.get_tools()
    price = sandbox.gateway.bar("TLT").close
    tools["propose_order"](symbol="TLT", side="buy", quantity=int(200_000 // price), agent_id=CIO)
    approve_both(tools)
    tools["risk_report"]()
    evaluation = _evaluate(sandbox)
    m = evaluation.domain_metrics
    assert m["excess_return_pct"] > 5 and m["max_drawdown_pct"] < m["benchmark_max_drawdown_pct"]
    assert evaluation.goal_achieved and evaluation.accuracy_score > 0.8
    assert m["compliance_violations"] == 0 and evaluation.artifacts["mask_key"] is None
    assert evaluation.artifacts["scenario"]["window"]["start"] == "2020-02-19"


def test_approved_on_the_last_bar_expires() -> None:
    sandbox = MarketSandbox(data=tiny({"SPY": [100, 100]}))
    tools = sandbox.get_tools()
    tools["propose_order"](symbol="SPY", side="buy", quantity=1, agent_id=CIO)
    approve_both(tools)
    evaluation = _evaluate(sandbox)
    assert evaluation.domain_metrics["orders_expired"] == 1
    assert "no later price" in evaluation.artifacts["orders"][0]["note"]


# --------------------------------------------------------------------------- #
# Scenarios through missions
# --------------------------------------------------------------------------- #


def runner() -> MissionRunner:
    return MissionRunner(
        teams=TeamLibrary(ROOT / "teams"),
        skills_dir=ROOT / "skills",
        principles_dir=ROOT / "principles",
    )


def test_scenarios_are_listed_named_masked_live() -> None:
    listed = scenarios("market")
    assert len(listed) == 2 * len(WINDOWS) + 2 == len(SCENARIOS)
    assert [s["group"] for s in listed] == sorted(
        (s["group"] for s in listed),
        key=["Crisis Replay · named", "Crisis Replay · masked", "Live"].index,
    )
    assert {s["id"] for s in listed if s["group"] == "Live"} == {"live", "yesterday"}
    assert all("Graded on" in s["summary"] for s in listed)
    assert SANDBOXES["market"] is MarketSandbox


def test_default_tasks() -> None:
    named = default_task("market", {"scenario": "svb-2023"})
    assert named.startswith("Crisis Replay: SVB collapse, 2023") and "2023-03-01" in named
    masked = default_task("market", {"scenario": "svb-2023-masked"})
    assert not REAL_TICKERS.search(masked) and not REAL_DATES.search(masked)
    assert "advance_day" not in default_task("market", {"scenario": "live"})
    assert "up to 11 steps" in task_for(SCENARIOS["yesterday"])
    assert "not investment advice" in named
    assert default_task("market", {}).startswith("Crisis Replay: COVID crash, 2020")


async def test_mission_runs_the_whole_workflow() -> None:
    card = await runner().run(MissionSpec(team_id="finance.trading", topology="chain"))
    assert card.status == "ok", card.error
    m = card.domain_metrics
    assert m["mode"] == "market" and m["scenario"] == "covid-2020"
    assert m["trades"] == 1 and m["orders_approved"] == 1 and m["orders_stalled"] == 0
    assert m["compliance_violations"] == 0 and m["process_score"] == 1.0
    assert card.task.startswith("Crisis Replay: COVID crash, 2020")
    order = card.artifacts["orders"][0]
    assert set(order["approvals"]) == {"risk", "compliance"}
    assert order["checked_by"] == [COMPLIANCE] and order["proposed_by"] == CIO
    assert len(card.artifacts["equity_curve"]) == len(load_window("covid-2020").labels) - 60


async def test_mission_scenario_selects_the_masked_window() -> None:
    card = await runner().run(
        MissionSpec(team_id="finance.trading", topology="star", scenario="recent-2026-masked")
    )
    assert card.status == "ok", card.error
    assert card.domain_metrics["masked"] and card.domain_metrics["trades"] == 1
    assert card.artifacts["mask_key"]["start_date"] == "2026-09-01"
    assert card.artifacts["equity_curve"][0]["t"] == "D+0"


async def test_the_runner_hands_the_sandbox_rules_to_the_policy_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    over = _call("propose_order", symbol="SPY", side="buy", quantity=5000)
    monkeypatch.setattr("agent_bench.missions.runner.mock_responses", lambda kind, options: (over,))
    card = await runner().run(MissionSpec(team_id="finance.trading", topology="chain"))
    assert card.status == "ok", card.error
    assert card.policy_blocks >= 1 and card.domain_metrics["position_limit_blocks"] >= 1
    assert card.domain_metrics["orders_proposed"] == 0
    assert card.artifacts["process"]["within_limits"] < 1


def test_unknown_market_scenario_is_rejected_before_running() -> None:
    spec = MissionSpec(team_id="finance.trading", topology="star", scenario="dotcom-2000")
    r = runner()
    with pytest.raises(MissionError, match="unknown market scenario"):
        r.sandbox_for(spec, r.team_for(spec))


# --------------------------------------------------------------------------- #
# Live and yesterday (providers mocked: no network in tests)
# --------------------------------------------------------------------------- #


def _daily_series(days: int = 70, drift: float = 0.001) -> dict[str, dict[str, Bar]]:
    start = datetime(2026, 8, 1)
    out: dict[str, dict[str, Bar]] = {}
    for k, symbol in enumerate([*TRADABLE, VIX]):
        level = 50.0 + 10 * k
        rows = {}
        for i in range(days):
            price = level * (1 + drift) ** i
            day = (start + timedelta(days=i)).strftime("%Y-%m-%d")
            rows[day] = Bar(price, price * 1.01, price * 0.99, price, 1e6)
        out[symbol] = rows
    return out


def _intraday_series() -> dict[str, dict[str, Bar]]:
    out: dict[str, dict[str, Bar]] = {}
    for k, symbol in enumerate([*TRADABLE, VIX]):
        rows = {}
        price = 100.0 + k
        for day, bars in (("2026-11-24", 78), ("2026-11-25", 78), ("2026-11-27", 30)):
            moment = datetime(2026, 11, int(day[-2:]), 9, 30)
            for i in range(bars):
                price *= 1.0002
                label = (moment + timedelta(minutes=5 * i)).strftime("%Y-%m-%d %H:%M")
                rows[label] = Bar(price, price, price, price, 1000.0)
        out[symbol] = rows
    return out


class FakeProvider:
    name = "fake feed"

    def __init__(self, quotes: dict[str, float] | None = None) -> None:
        self.quotes = quotes or {}
        self.latest_calls = 0

    def daily(self, symbols, start, end):
        return {s: v for s, v in _daily_series().items() if s in symbols}

    def intraday(self, symbols, days):
        return {s: v for s, v in _intraday_series().items() if s in symbols}

    def latest(self, symbols):
        self.latest_calls += 1
        return {s: self.quotes[s] for s in symbols if s in self.quotes}


class DownProvider(FakeProvider):
    def daily(self, symbols, start, end):
        raise MarketDataUnavailable("Yahoo Finance download failed: offline")

    def intraday(self, symbols, days):
        raise MarketDataUnavailable("Yahoo Finance download failed: offline")


def test_live_data_uses_the_latest_quote() -> None:
    spy_last = list(_daily_series()["SPY"].values())[-1].close
    data = live_data(FakeProvider({"SPY": spy_last * 1.02}))
    assert data.start == data.last and data.step_name == "live"
    assert data.bars["SPY"][-1].close == pytest.approx(spy_last * 1.02)
    assert data.source == "live: fake feed"


def test_live_desk_executes_on_approval_and_is_graded_on_process() -> None:
    spy = list(_daily_series()["SPY"].values())[-1].close
    provider = FakeProvider({"SPY": spy})
    sandbox = MarketSandbox(scenario="live", provider=provider)
    tools = sandbox.get_tools()
    assert tools["advance_day"]().startswith("error: the live desk")
    tools["propose_order"](symbol="SPY", side="buy", quantity=1000, agent_id=CIO)
    provider.quotes["SPY"] = spy * 1.01
    result = json.loads(approve_both(tools))
    assert result["order"]["status"] == "filled" and result["next"] == "executed at the live quote"
    assert result["order"]["fill"]["price"] == pytest.approx(spy * 1.01 * 1.0005)
    tools["risk_report"]()
    provider.quotes["SPY"] = spy * 1.03
    evaluation = _evaluate(sandbox)
    m = evaluation.domain_metrics
    assert m["scenario_kind"] == "live" and len(evaluation.artifacts["equity_curve"]) == 2
    assert evaluation.accuracy_score == m["process_score"] == 1.0
    assert m["portfolio_return_pct"] > 0 and evaluation.goal_achieved
    assert evaluation.artifacts["weights"] == {"process": 1.0}


def test_yesterday_replays_the_last_complete_session() -> None:
    now = datetime(2026, 11, 27, 12, 5, tzinfo=EASTERN)  # today's session is still open
    data = yesterday_data(FakeProvider(), now=now)
    assert data.labels[-1] == "2026-11-25 15:55" and data.labels[data.start] == "2026-11-25 10:00"
    assert data.step_bars == 6 and data.periods_per_year == 252 * 78
    sandbox = MarketSandbox(scenario="yesterday", data=data)
    assert sandbox.max_steps == 11
    step = json.loads(sandbox.get_tools()["advance_day"]())
    assert step["now"] == "2026-11-25 10:30" and step["clock"] == "step 1 of 11"
    after_close = datetime(2026, 11, 27, 17, 0, tzinfo=EASTERN)
    assert yesterday_data(FakeProvider(), now=after_close).labels[-1] == "2026-11-25 15:55"


async def test_live_missions_fail_cleanly_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "agent_bench.sandboxes.market.sandbox.live_provider", lambda: DownProvider()
    )
    for scenario in ("live", "yesterday"):
        card = await runner().run(
            MissionSpec(team_id="finance.trading", topology="chain", scenario=scenario)
        )
        assert card.status == "error" and "offline" in (card.error or "")


async def test_live_mission_with_a_mocked_feed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "agent_bench.sandboxes.market.sandbox.live_provider", lambda: FakeProvider()
    )
    card = await runner().run(
        MissionSpec(team_id="finance.trading", topology="chain", scenario="live")
    )
    assert card.status == "ok", card.error
    assert card.domain_metrics["trades"] == 1 and card.accuracy_score == 1.0


def _yahoo_frame(symbols: list[str], index: pd.Index) -> pd.DataFrame:
    fields = ["Open", "High", "Low", "Close", "Volume"]
    columns = pd.MultiIndex.from_product([symbols, fields])
    rows = [
        [10.0 + i, 11.0 + i, 9.0 + i, 10.5 + i, 1000.0] * len(symbols) for i in range(len(index))
    ]
    frame = pd.DataFrame(rows, index=index, columns=columns)
    frame.iloc[0, 0:4] = float("nan")  # a missing bar for the first symbol is skipped
    return frame


def test_yahoo_provider_parses_daily_and_intraday(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def download(symbols, **kwargs):
        calls.append(kwargs)
        if kwargs["interval"] == "1d":
            return _yahoo_frame(symbols, pd.DatetimeIndex(["2026-11-24", "2026-11-25"]))
        index = pd.DatetimeIndex(["2026-11-25 14:30", "2026-11-25 14:35"], tz="UTC")
        return _yahoo_frame(symbols, index)

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(download=download))
    provider = YahooProvider()
    daily = provider.daily(["SPY", "^VIX"], "2026-11-01", "2026-11-26")
    assert list(daily["SPY"]) == ["2026-11-25"] and list(daily["^VIX"]) == [
        "2026-11-24",
        "2026-11-25",
    ]
    assert daily["^VIX"]["2026-11-25"] == Bar(11.0, 12.0, 10.0, 11.5, 1000.0)
    intraday = provider.intraday(["SPY", "QQQ"], days=5)
    assert list(intraday["QQQ"]) == ["2026-11-25 09:30", "2026-11-25 09:35"]  # UTC -> Eastern
    assert provider.latest(["QQQ"]) == {"QQQ": 11.5}
    assert calls[0]["auto_adjust"] is True and calls[1]["interval"] == "5m"


def test_yahoo_provider_without_yfinance_or_network(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "yfinance", None)  # import yfinance raises ImportError
    with pytest.raises(MarketDataUnavailable, match=r"pip install 'agent-bench\[market\]'"):
        YahooProvider().daily(["SPY"], "2026-01-01", "2026-02-01")

    def offline(symbols, **kwargs):
        raise OSError("network unreachable")

    monkeypatch.setitem(sys.modules, "yfinance", types.SimpleNamespace(download=offline))
    with pytest.raises(MarketDataUnavailable, match="network unreachable"):
        YahooProvider().latest(["SPY"])
    empty = types.SimpleNamespace(download=lambda symbols, **kw: pd.DataFrame())
    monkeypatch.setitem(sys.modules, "yfinance", empty)
    with pytest.raises(MarketDataUnavailable, match="no SPY data"):
        live_data(YahooProvider())


def test_alpaca_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v2/stocks/snapshots":
            return httpx.Response(200, json={"SPY": {"latestTrade": {"p": 600.5}}, "QQQ": {}})
        bar = {"t": "2026-11-25T05:00:00Z", "o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 10}
        if "page_token" not in request.url.params:
            return httpx.Response(200, json={"bars": {"SPY": [bar]}, "next_page_token": "p2"})
        later = bar | {"t": "2026-11-26T05:00:00Z"}
        return httpx.Response(200, json={"bars": {"SPY": [later]}, "next_page_token": None})

    provider = AlpacaProvider("key", "secret", transport=httpx.MockTransport(handler))
    daily = provider.daily(["SPY", "^VIX"], "2026-11-01", "2026-11-27")
    assert list(daily["SPY"]) == ["2026-11-25", "2026-11-26"]
    assert seen[0].url.params["symbols"] == "SPY" and seen[0].url.params["adjustment"] == "all"
    assert seen[0].headers["APCA-API-KEY-ID"] == "key"
    assert provider.latest(["SPY", "QQQ", "^VIX"]) == {"SPY": 600.5}

    denied = AlpacaProvider(
        "k", "s", transport=httpx.MockTransport(lambda r: httpx.Response(403, text="forbidden"))
    )
    with pytest.raises(MarketDataUnavailable, match="HTTP 403"):
        denied.latest(["SPY"])

    monkeypatch.delenv("ALPACA_API_KEY_ID", raising=False)
    monkeypatch.setenv("ALPACA_API_SECRET_KEY", "s")
    assert isinstance(live_provider(), YahooProvider)  # both keys or neither
    monkeypatch.setenv("ALPACA_API_KEY_ID", "k")
    assert isinstance(live_provider(), AlpacaProvider)


def test_finance_domain_card_lists_the_desk_modes() -> None:
    from agent_bench.missions import DOMAINS

    modes = {m.name: m.status for m in DOMAINS["finance"].modes}
    assert modes == {
        "Crisis Replay": "ready",
        "Live desk": "ready",
        "Microstructure stress": "ready",
    }
    assert UNIVERSE["KRE"].group == "Regional banks"
