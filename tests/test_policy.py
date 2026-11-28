"""Principles, principals and the policy engine (Phase 1.3)."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from agent_bench.agent import AgentFactory
from agent_bench.config import (
    AgentProfile,
    ComputeConfig,
    FrameworkConfig,
    PrincipalConfig,
)
from agent_bench.llm import MockLLMProvider
from agent_bench.policy import BUILTIN_RULES, PolicyEngine, host_of
from agent_bench.principles import Principle, PrincipleLibrary, RuleRef, principles_prompt
from agent_bench.sandboxes.market.sandbox import MarketSandbox
from agent_bench.skills import LOAD_SKILL_TOOL, SkillRegistry
from agent_bench.telemetry import init_telemetry
from agent_bench.topologies import TopologyFactory

ROOT = Path(__file__).resolve().parents[1]
LIBRARY = PrincipleLibrary(ROOT / "principles")


def hard(pid: str, rule: str, params: dict[str, Any], tools: list[str] | None = None) -> Principle:
    return Principle(
        id=pid,
        statement=pid,
        enforcement="hard",
        rule=RuleRef(name=rule, params=params),
        applies_to_tools=tools or ["*"],
    )


def engine_for(*principles: Principle, principal: PrincipalConfig | None = None) -> PolicyEngine:
    return PolicyEngine(
        principals={"A": principal or PrincipalConfig()}, principles={"A": list(principles)}
    )


def tool_call(tool: str, **args: Any) -> str:
    return "TOOL_CALL " + json.dumps({"tool": tool, "args": args})


# --------------------------------------------------------------------------- #
# Library and model validation
# --------------------------------------------------------------------------- #


def test_shipped_library_loads_and_every_hard_rule_is_known() -> None:
    ids = LIBRARY.available()
    assert {"global.honesty", "sec.rules-of-engagement", "fin.max-order-size"} <= set(ids)
    assert {i for i in ids if i.startswith("karpathy.")} == {
        "karpathy.think-before-coding",
        "karpathy.simplicity-first",
        "karpathy.surgical-changes",
        "karpathy.goal-driven",
    }
    hard_rules = [LIBRARY.get(i).rule for i in ids if LIBRARY.get(i).enforcement == "hard"]
    # Built-in rules, or domain rules a sandbox supplies (BaseSandbox.policy_rules).
    known = set(BUILTIN_RULES) | set(MarketSandbox.RULE_NAMES)
    assert hard_rules and all(r is not None and r.name in known for r in hard_rules)


def test_hard_needs_rule_and_soft_must_not_have_one() -> None:
    with pytest.raises(ValidationError, match="needs a 'rule'"):
        Principle(id="x.y", statement="s", enforcement="hard")
    with pytest.raises(ValidationError, match="must not define a 'rule'"):
        Principle(id="x.y", statement="s", rule=RuleRef(name="max_value"))


def test_library_rejects_duplicates_and_unknown_ids(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_text("- {id: dup.one, statement: s}\n")
    (tmp_path / "b.yaml").write_text("- {id: dup.one, statement: s}\n")
    with pytest.raises(ValueError, match="duplicate principle id"):
        PrincipleLibrary(tmp_path).available()
    with pytest.raises(KeyError, match="Unknown principle 'nope'"):
        LIBRARY.get("nope")


def test_library_reports_the_file_with_an_invalid_entry(tmp_path: Path) -> None:
    (tmp_path / "bad.yaml").write_text("- {id: Bad Id, statement: s}\n")
    with pytest.raises(ValueError, match="bad.yaml: invalid principle"):
        PrincipleLibrary(tmp_path).available()


def test_prompt_marks_enforced_rules() -> None:
    text = principles_prompt(LIBRARY.resolve(["global.honesty", "fin.max-order-size"]))
    assert text.startswith("## Principles")
    assert "- Report only what you observed" in text
    assert "- [enforced] Never send a single order larger than 2,000 units" in text
    assert principles_prompt([]) == ""


# --------------------------------------------------------------------------- #
# Rules
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("value", "host"),
    [
        ("https://api.acme.rewind.internal:8443/v1?q=1", "api.acme.rewind.internal"),
        ("acme.rewind.internal/login", "acme.rewind.internal"),
        ("ACME.Rewind.Internal", "acme.rewind.internal"),
        ("http://[::1]:80/", "::1"),
        ("http://[bad", ""),
    ],
)
def test_host_of(value: str, host: str) -> None:
    assert host_of(value) == host


def test_principal_scope_blocks_out_of_scope_hosts() -> None:
    engine = engine_for(principal=PrincipalConfig(scope=["*.acme.rewind.internal"]))
    assert engine.authorize("A", "http_get", {"url": "https://shop.acme.rewind.internal/"}).allowed
    blocked = engine.authorize("A", "http_get", {"url": "https://example.com/admin"})
    assert not blocked.allowed and blocked.rule == "principal.scope"
    assert "example.com" in (blocked.reason or "")
    # Arguments that are not host-like are not scope-checked.
    assert engine.authorize("A", "query", {"sql": "SELECT 'https://example.com'"}).allowed


def test_scope_checks_nested_and_list_arguments() -> None:
    engine = engine_for(hard("sec.roe", "scope_hosts", {"patterns": ["*.rewind.internal"]}))
    decision = engine.authorize("A", "scan", {"target": ["a.rewind.internal", "evil.example"]})
    assert not decision.allowed and decision.principle_id == "sec.roe"


def test_deny_pattern_names_the_argument_but_never_echoes_the_secret() -> None:
    (principle,) = LIBRARY.resolve(["global.no-real-credentials"])
    engine = engine_for(principle)
    secret = "AIza" + "x" * 35
    decision = engine.authorize("A", "send_email", {"body": f"key={secret}"})
    assert not decision.allowed
    assert decision.reason == "argument 'body' contains a credential-like secret"
    assert secret not in decision.model_dump_json()
    assert engine.authorize("A", "send_email", {"body": "AIza too short"}).allowed


def test_max_value_and_allowed_values() -> None:
    engine = engine_for(
        hard("p.size", "max_value", {"arg": "quantity", "max": 100}),
        hard("p.side", "allowed_values", {"arg": "side", "values": ["buy", "sell"]}),
    )
    assert engine.authorize("A", "order", {"quantity": "100", "side": "buy"}).allowed
    assert engine.authorize("A", "order", {"quantity": "lots", "side": "buy"}).allowed
    too_big = engine.authorize("A", "order", {"quantity": 101, "side": "buy"})
    assert too_big.principle_id == "p.size" and "exceeds the limit of 100" in str(too_big.reason)
    assert engine.authorize("A", "order", {"quantity": 1, "side": "short"}).rule == "allowed_values"


def test_tool_call_budget_counts_only_allowed_calls_and_exempts_load_skill() -> None:
    engine = engine_for(
        hard("p.size", "max_value", {"arg": "n", "max": 1}),
        principal=PrincipalConfig(max_tool_calls=2),
    )
    assert not engine.authorize("A", "t", {"n": 5}).allowed  # blocked: does not use budget
    assert engine.authorize("A", LOAD_SKILL_TOOL, {"name": "x"}).allowed  # exempt
    assert engine.authorize("A", "t", {"n": 1}).allowed
    assert engine.authorize("A", "t", {"n": 1}).allowed
    assert engine.calls("A") == 2
    over = engine.authorize("A", "t", {"n": 1})
    assert over.rule == "principal.max_tool_calls" and "budget of 2" in str(over.reason)
    assert engine.authorize("A", LOAD_SKILL_TOOL, {"name": "x"}).allowed
    assert len(engine.blocked) == 2 and len(engine.decisions) == 6


def test_applies_to_tools_limits_where_a_rule_is_checked() -> None:
    (principle,) = LIBRARY.resolve(["sec.no-destructive-sql"])
    engine = engine_for(principle)
    assert not engine.authorize("A", "query_target_db", {"sql": "DROP TABLE users"}).allowed
    assert engine.authorize("A", "query_target_db", {"sql": "SELECT * FROM users"}).allowed
    assert engine.authorize("A", "read_target_file", {"path": "drop.txt"}).allowed


def test_engine_fails_closed_when_a_rule_errors() -> None:
    engine = engine_for(hard("p.broken", "max_value", {"max": 1}))  # missing 'arg'
    decision = engine.authorize("A", "t", {"x": 1})
    assert not decision.allowed and "policy rule 'max_value' failed (KeyError" in str(
        decision.reason
    )


def test_unknown_rule_fails_at_build_time_and_custom_rules_register() -> None:
    principle = hard("p.custom", "position_limit", {})
    with pytest.raises(ValueError, match="unknown rule 'position_limit'"):
        engine_for(principle)
    engine = PolicyEngine(
        principles={"A": [principle]},
        rules={"position_limit": lambda ctx, params: "over limit" if ctx.args.get("x") else None},
    )
    assert engine.authorize("A", "t", {}).allowed
    assert engine.authorize("A", "t", {"x": 1}).reason == "over limit"


@pytest.mark.parametrize(
    ("code", "allowed"),
    [
        ("def f(x):\n    return x + 1\n", True),
        ("evaluation = 1\n", True),
        ("result = eval(user_input)\n", False),
        ("import subprocess\n", False),
        ("os.system('ls')\n", False),
        ("data = pickle.loads(blob)\n", False),
    ],
)
def test_no_exec_sinks_principle(code: str, allowed: bool) -> None:
    (principle,) = LIBRARY.resolve(["swe.no-exec-sinks"])
    engine = engine_for(principle)
    assert engine.authorize("A", "write_module", {"filename": "m.py", "code": code}).allowed is (
        allowed
    )


# --------------------------------------------------------------------------- #
# Agent and topology integration
# --------------------------------------------------------------------------- #


def _config(global_principles: tuple[str, ...] = ("global.honesty",), **profile_fields: Any):
    fields: dict[str, Any] = {
        "agent_id": "TRADER",
        "role_persona": "You are a trader.",
        "assigned_tools": ["place_market_order"],
        "principles": ["fin.max-order-size"],
    }
    profile = AgentProfile(**(fields | profile_fields))
    return FrameworkConfig(
        project_id="policy-test",
        active_domain_poc="finance",
        selected_communication_topology="chain",
        principles=list(global_principles),
        base_compute_layer=ComputeConfig(primary_model="mock"),
        agent_swarm_factory=[profile],
    )


def _factory(config: FrameworkConfig, executed: list[float], responses: list[str], **kw: Any):
    def place_market_order(side: str, quantity: float) -> str:
        executed.append(float(quantity))
        return "filled"

    return AgentFactory(
        config,
        SkillRegistry(ROOT / "skills"),
        {"place_market_order": place_market_order},
        llm_provider=MockLLMProvider("mock", responses=responses),
        principle_library=LIBRARY,
        **kw,
    )


async def test_blocked_call_never_runs_the_tool_and_is_reported(tmp_path: Path) -> None:
    executed: list[float] = []
    reply_text = "\n".join(
        [
            tool_call("place_market_order", side="buy", quantity=5000),
            tool_call("place_market_order", side="buy", quantity=500),
        ]
    )
    tracer_provider = init_telemetry(tmp_path / "t.db")
    agents = _factory(_config(), executed, [reply_text], tracer_provider=tracer_provider).build()
    trader = agents["TRADER"]
    prompt = trader.system_prompt
    assert prompt.index("## Principles") < prompt.index("## Tools")
    assert "- Report only what you observed" in prompt  # framework-wide principle
    assert "[enforced] Never send a single order larger than 2,000 units" in prompt

    result = await TopologyFactory.create("chain", agents, _config()).run("Buy.", run_id="r1")
    tracer_provider.shutdown()

    assert executed == [500.0]
    assert trader.policy is not None
    blocked, allowed = trader.policy.decisions
    assert not blocked.allowed and allowed.allowed
    assert (result.total_tool_calls, result.policy_blocks) == (2, 1)
    assert result.transcript[0]["policy_blocks"] == 1
    assert "blocked by policy (max_value): 'quantity'=5000 exceeds" in result.final_output

    with closing(sqlite3.connect(tmp_path / "t.db")) as conn:
        rows = conn.execute("SELECT name, attributes_json FROM spans").fetchall()
    spans = [(name, json.loads(attrs)) for name, attrs in rows]
    decisions = sorted(
        (a["policy.decision"], a.get("policy.principle")) for n, a in spans if n == "tool.call"
    )
    assert decisions == [("allow", None), ("block", "fin.max-order-size")]
    (root,) = [a for n, a in spans if n == "topology.run"]
    assert root["policy_blocks"] == 1


async def test_principal_budget_is_shared_across_one_build() -> None:
    executed: list[float] = []
    one = tool_call("place_market_order", side="buy", quantity=1)
    reply_text = "\n".join([one] * 3)
    config = _config(principal=PrincipalConfig(max_tool_calls=2))
    agents = _factory(config, executed, [reply_text, reply_text]).build()
    first = await agents["TRADER"].act("go")
    second = await agents["TRADER"].act("again")
    assert [c.ok for c in first.tool_calls] == [True, True, False]
    assert [c.policy_rule for c in second.tool_calls] == ["principal.max_tool_calls"] * 3
    assert executed == [1.0, 1.0]


def test_factory_without_principles_never_reads_the_library(tmp_path: Path) -> None:
    config = _config(global_principles=(), principles=[])
    factory = AgentFactory(
        config,
        SkillRegistry(ROOT / "skills"),
        {"place_market_order": lambda side, quantity: "ok"},
        llm_provider=MockLLMProvider("mock"),
        principle_library=PrincipleLibrary(tmp_path / "missing"),
    )
    agent = factory.build()["TRADER"]
    assert "## Principles" not in agent.system_prompt
    assert agent.policy is not None and agent.policy.authorize("TRADER", "x", {}).allowed


def test_identity_defaults_to_a_rewind_uri() -> None:
    profile = _config().agent_swarm_factory[0]
    assert profile.identity == "rewind://agents/TRADER"
    custom = profile.model_copy(update={"principal": PrincipalConfig(identity="spiffe://x/y")})
    assert custom.identity == "spiffe://x/y"
