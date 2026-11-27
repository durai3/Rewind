"""Sprint 6 tests: framework adapters, cross-domain benchmark runner, exports, CLI."""

from __future__ import annotations

import asyncio
import csv
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Iterator, Mapping
from contextlib import closing
from pathlib import Path
from typing import Any, get_args

import pytest
from opentelemetry.sdk.trace import TracerProvider

from agent_bench import (
    AgentFactory,
    FrameworkConfig,
    MockLLMProvider,
    SkillRegistry,
    TopologyFactory,
    init_telemetry,
)
from agent_bench.adapters import (
    BaseAgentAdapter,
    FakeCompiledGraph,
    LangGraphAdapter,
    NativeSwarmAdapter,
    estimate_tokens,
    message_text,
    message_usage,
)
from agent_bench.agent import Participant
from agent_bench.config import Topology
from agent_bench.llm import BaseLLMProvider
from agent_bench.runner import CSV_COLUMNS, BenchmarkRecord, BenchmarkRunner, RunSpec
from agent_bench.sandboxes import BaseSandbox

ROOT = Path(__file__).resolve().parents[1]
CONFIG_DIR = ROOT / "configs"
SKILLS_DIR = ROOT / "skills"
TOPOLOGIES: list[str] = sorted(get_args(Topology))
DOMAINS = ["security", "finance", "software"]
SPEC_COLUMNS = [
    "run_id",
    "timestamp_utc",
    "domain",
    "topology",
    "routing_mode",
    "adapter_type",
    "iteration",
    "duration_ms",
    "total_hops",
    "total_prompt_tokens",
    "total_completion_tokens",
    "total_tokens",
    "accuracy_score",
    "goal_achieved",
    "converged",
    "budget_exceeded",
    "domain_metrics_json",
    "artifacts_json",
]


# --------------------------------------------------------------------------- #
# Fixtures & helpers
# --------------------------------------------------------------------------- #


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "logs" / "telemetry_metrics.db"


@pytest.fixture
def tracer_provider(db_path: Path) -> Iterator[TracerProvider]:
    provider = init_telemetry(db_path)
    yield provider
    provider.shutdown()


def query(db_path: Path, sql: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(db_path)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute(sql, params)]


def spans(db_path: Path, name: str) -> list[dict[str, Any]]:
    rows = query(db_path, "SELECT * FROM spans WHERE name = ? ORDER BY start_time_ns", (name,))
    return [r | {"attributes": json.loads(r["attributes_json"])} for r in rows]


def langgraph_swarm(
    ids: list[str], tracer_provider: TracerProvider, **graph_kwargs: Any
) -> dict[str, LangGraphAdapter]:
    return {
        aid: LangGraphAdapter(
            aid,
            FakeCompiledGraph(**graph_kwargs),
            role_description=f"{aid} specialist",
            tracer=tracer_provider.get_tracer("langgraph"),
        )
        for aid in ids
    }


def swarm_config(ids: list[str], **overrides: Any) -> FrameworkConfig:
    return FrameworkConfig.model_validate(
        {
            "project_id": "sprint6",
            "active_domain_poc": "adapters",
            "selected_communication_topology": "star",
            "base_compute_layer": {"primary_model": "m"},
            "agent_swarm_factory": [{"agent_id": a, "role_persona": f"{a} persona"} for a in ids],
        }
        | overrides
    )


# --------------------------------------------------------------------------- #
# 1. Adapter primitives
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("text", "tokens"), [("", 0), ("abcd", 1), ("abcde", 2), ("x" * 400, 100)])
def test_estimate_tokens_is_character_based(text: str, tokens: int) -> None:
    assert estimate_tokens(text) == tokens


def test_message_text_handles_langchain_shapes() -> None:
    class Obj:
        content = "from attribute"

    assert message_text("plain") == "plain"
    assert message_text({"content": "from dict"}) == "from dict"
    assert message_text(Obj()) == "from attribute"
    blocks = {"content": [{"type": "text", "text": "a"}, {"type": "tool_use"}, "b"]}
    assert message_text(blocks) == "ab"


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ({"usage_metadata": {"input_tokens": 7, "output_tokens": 3}}, (7, 3)),
        ({"response_metadata": {"token_usage": {"prompt_tokens": 5, "completion_tokens": 2}}}, (5, 2)),
        ({"response_metadata": {"usage": {"input_tokens": 9, "output_tokens": 4}}}, (9, 4)),
        ({"response_metadata": {"prompt_eval_count": 11, "eval_count": 6}}, (11, 6)),
        ({"content": "no usage"}, None),
    ],
)
def test_message_usage_reads_provider_metadata(
    message: dict[str, Any], expected: tuple[int, int] | None
) -> None:
    assert message_usage(message) == expected


def test_langgraph_is_an_optional_dependency() -> None:
    assert "langgraph" not in sys.modules
    with pytest.raises(TypeError, match="ainvoke"):
        LangGraphAdapter("bad", object())


# --------------------------------------------------------------------------- #
# 2. LangGraphAdapter
# --------------------------------------------------------------------------- #


async def test_langgraph_adapter_reports_metadata_usage_in_agent_act_span(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    graph = FakeCompiledGraph(lambda msgs: "graph answer", usage=(12, 5), model="gpt-x")
    adapter = LangGraphAdapter(
        "lg-1", graph, system_prompt="Be brief.", tracer=tracer_provider.get_tracer("t")
    )
    reply = await adapter.act("What is 2+2?", sender_id="boss", run_id="run-lg")

    assert isinstance(adapter, BaseAgentAdapter)
    assert (reply.content, reply.prompt_tokens, reply.completion_tokens) == ("graph answer", 12, 5)
    assert (reply.sender_id, reply.recipient_id, reply.run_id, reply.model) == (
        "lg-1",
        "boss",
        "run-lg",
        "gpt-x",
    )
    sent = graph.calls[0]
    assert sent["input"]["messages"] == [
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "What is 2+2?"},
    ]
    assert sent["config"] == {"configurable": {"thread_id": "run-lg:lg-1"}}

    [row] = spans(db_path, "agent.act")
    attrs = row["attributes"]
    assert row["span_id"] == reply.span_id and row["status_code"] == "OK"
    assert {k: attrs[k] for k in ("adapter_type", "agent_id", "sender_id", "run_id")} == {
        "adapter_type": "langgraph",
        "agent_id": "lg-1",
        "sender_id": "boss",
        "run_id": "run-lg",
    }
    assert (attrs["prompt_tokens"], attrs["completion_tokens"]) == (12, 5)
    assert attrs["token_source"] == "reported" and attrs["latency_ms"] >= 0


async def test_langgraph_adapter_estimates_tokens_without_usage(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    adapter = LangGraphAdapter(
        "lg", FakeCompiledGraph(lambda msgs: "x" * 41), system_prompt="s" * 8,
        tracer=tracer_provider.get_tracer("t"),
    )
    reply = await adapter.act("y" * 10)
    assert reply.prompt_tokens == 2 + 3  # ceil(8/4) + ceil(10/4)
    assert reply.completion_tokens == 11  # ceil(41/4)
    assert spans(db_path, "agent.act")[0]["attributes"]["token_source"] == "estimated"


async def test_langgraph_adapter_supports_sync_graphs_and_multi_step_usage() -> None:
    class SyncToolGraph:
        """invoke() only, with earlier checkpointed turns and two AI steps."""

        def invoke(self, state: dict[str, Any]) -> dict[str, Any]:
            history = [
                {"type": "human", "content": "old question"},
                {"type": "ai", "content": "old", "usage_metadata": {"input_tokens": 999, "output_tokens": 999}},
            ]
            steps = [
                {"type": "ai", "content": "", "usage_metadata": {"input_tokens": 10, "output_tokens": 2}},
                {"type": "tool", "content": "tool result"},
                {"type": "ai", "content": [{"type": "text", "text": "final"}],
                 "usage_metadata": {"input_tokens": 20, "output_tokens": 4}},
            ]
            user = {"type": "human", "content": state["messages"][-1]["content"]}
            return {"messages": [*history, user, *steps]}

    reply = await LangGraphAdapter("sync", SyncToolGraph()).act("new question")
    assert reply.content == "final"
    assert (reply.prompt_tokens, reply.completion_tokens) == (30, 6)  # history excluded


async def test_langgraph_adapter_failures_are_traced(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    class Broken:
        async def ainvoke(self, state: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("graph crashed")

    class Empty:
        async def ainvoke(self, state: dict[str, Any]) -> dict[str, Any]:
            return {"messages": []}

    tracer = tracer_provider.get_tracer("t")
    with pytest.raises(RuntimeError, match="graph crashed"):
        await LangGraphAdapter("b", Broken(), tracer=tracer).act("hi")
    with pytest.raises(ValueError, match="no messages"):
        await LangGraphAdapter("e", Empty(), tracer=tracer).act("hi")
    assert [r["status_code"] for r in spans(db_path, "agent.act")] == ["ERROR", "ERROR"]


async def test_native_adapter_delegates_to_swarm_agent(
    tracer_provider: TracerProvider, db_path: Path
) -> None:
    config = swarm_config(["solo"])
    [agent] = AgentFactory(
        config,
        SkillRegistry(SKILLS_DIR),
        llm_provider=MockLLMProvider(simulated_latency_ms=0),
        tracer_provider=tracer_provider,
    ).build().values()
    adapter = NativeSwarmAdapter(agent)

    reply = await adapter.act("hello", run_id="r-native")
    assert isinstance(adapter, BaseAgentAdapter) and adapter.agent is agent
    assert (adapter.agent_id, adapter.role_description, adapter.tracer) == (
        "solo",
        "solo persona",
        agent.tracer,
    )
    assert reply.content.endswith("hello") and reply.run_id == "r-native"
    assert spans(db_path, "agent.act")[0]["attributes"]["adapter_type"] == "native"


# --------------------------------------------------------------------------- #
# 3. Adapters inside topologies
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("topology", ["star", "chain"])
async def test_langgraph_agents_run_inside_topologies(
    topology: str, tracer_provider: TracerProvider, db_path: Path
) -> None:
    ids = ["lead", "worker_a", "worker_b"]
    agents = langgraph_swarm(ids, tracer_provider, usage=(8, 3))
    result = await TopologyFactory.create(topology, agents, swarm_config(ids)).run("Plan a launch.")

    assert result.total_hops == (5 if topology == "star" else 3)
    assert result.total_tokens == 11 * result.total_hops
    [root] = spans(db_path, "topology.run")
    acts = spans(db_path, "agent.act")
    assert len(acts) == result.total_hops
    assert all(a["parent_span_id"] == root["span_id"] for a in acts)
    assert {a["attributes"]["adapter_type"] for a in acts} == {"langgraph"}
    assert {a["span_id"] for a in acts} == {e["span_id"] for e in result.transcript}
    if topology == "star":
        delegation = agents["lead"].graph.calls[0]["input"]["messages"][-1]["content"]
        assert "whose role is: worker_a specialist" in delegation


@pytest.mark.parametrize("topology", TOPOLOGIES)
async def test_mixed_framework_swarm_runs_every_topology(
    topology: str, tracer_provider: TracerProvider, db_path: Path
) -> None:
    ids = ["native_lead", "lg_one", "lg_two"]
    config = swarm_config(ids)
    natives = AgentFactory(
        config,
        SkillRegistry(SKILLS_DIR),
        llm_provider=MockLLMProvider(simulated_latency_ms=0),
        tracer_provider=tracer_provider,
    ).build()
    agents: dict[str, Participant] = {"native_lead": NativeSwarmAdapter(natives["native_lead"])}
    agents |= langgraph_swarm(ids[1:], tracer_provider)

    result = await TopologyFactory.create(topology, agents, config).run("Coordinate.", max_rounds=2)

    assert result.total_hops > 0 and not result.budget_exceeded
    [root] = spans(db_path, "topology.run")
    acts = spans(db_path, "agent.act")
    assert all(a["parent_span_id"] == root["span_id"] for a in acts)
    assert {a["attributes"]["adapter_type"] for a in acts} == {"native", "langgraph"}


# --------------------------------------------------------------------------- #
# 4. BenchmarkRunner: planning & validation
# --------------------------------------------------------------------------- #


def test_plan_applies_deterministic_only_where_supported() -> None:
    runner = BenchmarkRunner(DOMAINS, TOPOLOGIES, ["llm", "deterministic"], iterations=2)
    plan = runner.plan()
    assert len(plan) == 3 * (6 + 2) * 2
    deterministic = {(s.topology, s.routing_mode) for s in plan if s.routing_mode == "deterministic"}
    assert deterministic == {("star", "deterministic"), ("tree", "deterministic")}
    assert plan[0] == RunSpec(domain="security", topology="blackboard", routing_mode="llm", iteration=1)


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"domains": ["crypto"]}, "Unknown domain"),
        ({"topologies": ["ring"]}, "Unknown topology"),
        ({"routing_modes": ["random"]}, "Unknown routing mode"),
        ({"domains": []}, "at least one domain"),
        ({"iterations": 0}, "iterations"),
        ({"provider": "bogus-provider"}, "provider"),
    ],
)
def test_runner_validates_its_inputs(kwargs: dict[str, Any], message: str) -> None:
    params: dict[str, Any] = {"domains": ["security"], "topologies": ["star"]} | kwargs
    with pytest.raises(ValueError, match=message):
        BenchmarkRunner(**params)


def test_runner_overrides_topology_routing_and_provider() -> None:
    runner = BenchmarkRunner(["finance"], ["tree"], provider="ollama", config_dir=CONFIG_DIR)
    from agent_bench.runner.scenarios import SCENARIOS

    spec = RunSpec(domain="finance", topology="tree", routing_mode="deterministic", iteration=1)
    config = runner._config_for(SCENARIOS["finance"], spec)
    assert config.selected_communication_topology == "tree"
    assert config.routing_mode == "deterministic"
    assert config.base_compute_layer.provider == "ollama"
    assert config.base_compute_layer.primary_model == "llama3:8b"  # rest of the profile kept


# --------------------------------------------------------------------------- #
# 5. Full 3-domain x 6-topology sweep
# --------------------------------------------------------------------------- #


@pytest.fixture(scope="module")
def sweep(tmp_path_factory: pytest.TempPathFactory) -> tuple[BenchmarkRunner, list[BenchmarkRecord], Path]:
    out = tmp_path_factory.mktemp("sweep")
    runner = BenchmarkRunner(
        DOMAINS,
        TOPOLOGIES,
        ["llm", "deterministic"],
        db_path=out / "logs" / "telemetry_metrics.db",
        config_dir=CONFIG_DIR,
        skills_dir=SKILLS_DIR,
    )
    records = asyncio.run(runner.run())
    return runner, records, out


def test_sweep_covers_every_domain_topology_and_routing_mode(
    sweep: tuple[BenchmarkRunner, list[BenchmarkRecord], Path],
) -> None:
    runner, records, _ = sweep
    assert len(records) == 24
    combos = {(r.domain, r.topology, r.routing_mode) for r in records}
    assert combos == {(s.domain, s.topology, s.routing_mode) for s in runner.plan()}
    assert all(r.status == "ok" and r.error is None for r in records), [r.error for r in records]
    assert all(r.adapter_type == "native" and r.provider == "mock" for r in records)
    assert len({r.run_id for r in records}) == 24
    # The bundled mock scripts drive every sandbox to its goal on every topology.
    assert all(r.accuracy_score == 1.0 and r.goal_achieved for r in records)


def test_every_run_has_a_db_row_and_linked_spans(
    sweep: tuple[BenchmarkRunner, list[BenchmarkRecord], Path],
) -> None:
    runner, records, _ = sweep
    db = runner.db_path
    columns = [r["name"] for r in query(db, "PRAGMA table_info(benchmark_runs)")]
    assert columns[: len(SPEC_COLUMNS)] == SPEC_COLUMNS

    rows = {r["run_id"]: r for r in query(db, "SELECT * FROM benchmark_runs")}
    roots = {s["attributes"]["run_id"]: s for s in spans(db, "topology.run")}
    acts = spans(db, "agent.act")
    evaluations = {s["attributes"]["run_id"] for s in spans(db, "sandbox.evaluate")}
    assert set(rows) == set(roots) == evaluations == {r.run_id for r in records}

    for record in records:
        row, root = rows[record.run_id], roots[record.run_id]
        assert (row["domain"], row["topology"], row["routing_mode"]) == (
            record.domain,
            record.topology,
            record.routing_mode,
        )
        assert row["total_tokens"] == record.total_tokens and row["goal_achieved"] == 1
        assert json.loads(row["domain_metrics_json"]) == json.loads(
            json.dumps(record.domain_metrics, default=str)
        )
        assert json.loads(row["artifacts_json"])
        assert root["attributes"]["topology"] == record.topology
        run_acts = [a for a in acts if a["attributes"]["run_id"] == record.run_id]
        assert len(run_acts) == row["total_hops"]
        assert all(a["parent_span_id"] == root["span_id"] for a in run_acts)


def test_export_results_writes_csv_and_grouped_json(
    sweep: tuple[BenchmarkRunner, list[BenchmarkRecord], Path],
) -> None:
    runner, records, out = sweep
    paths = runner.export_results(out / "exports")

    with paths["csv"].open(newline="") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
    assert reader.fieldnames == CSV_COLUMNS and "artifacts_json" not in CSV_COLUMNS
    assert len(rows) == 24 and {r["run_id"] for r in rows} == {r.run_id for r in records}
    assert all(float(r["accuracy_score"]) == 1.0 for r in rows)

    summary = json.loads(paths["json"].read_text())
    assert (summary["total_runs"], summary["failed_runs"], summary["sweep_id"]) == (
        24,
        0,
        runner.sweep_id,
    )
    assert len(summary["groups"]) == 24 and len(summary["by_topology"]) == 8
    group = next(
        g for g in summary["groups"] if (g["domain"], g["topology"], g["routing_mode"]) == ("finance", "mesh", "llm")
    )
    record = next(r for r in records if (r.domain, r.topology, r.routing_mode) == ("finance", "mesh", "llm"))
    assert group["mean_total_tokens"] == record.total_tokens
    assert group["mean_accuracy_score"] == 1.0 and group["goal_achieved_rate"] == 1.0
    star = next(g for g in summary["by_topology"] if (g["topology"], g["routing_mode"]) == ("star", "llm"))
    assert star["runs"] == 3


# --------------------------------------------------------------------------- #
# 6. Aggregation, failures, adapters, multi-sweep exports
# --------------------------------------------------------------------------- #


async def test_iterations_are_averaged(tmp_path: Path) -> None:
    runner = BenchmarkRunner(
        ["security"],
        ["star"],
        iterations=3,
        db_path=tmp_path / "t.db",
        config_dir=CONFIG_DIR,
        skills_dir=SKILLS_DIR,
    )
    records = await runner.run()
    assert [r.iteration for r in records] == [1, 2, 3]
    [group] = json.loads(runner.export_results(tmp_path)["json"].read_text())["groups"]
    assert group["runs"] == 3
    assert group["mean_duration_ms"] == pytest.approx(
        sum(r.duration_ms or 0 for r in records) / 3, abs=1e-3
    )
    assert group["stdev_accuracy_score"] == 0.0


async def test_failed_runs_are_recorded_and_the_sweep_continues(tmp_path: Path) -> None:
    from agent_bench.runner import native_agents

    def flaky(
        config: FrameworkConfig,
        sandbox: BaseSandbox,
        llm: BaseLLMProvider,
        tracer_provider: TracerProvider,
    ) -> Mapping[str, Participant]:
        if config.selected_communication_topology == "chain":
            raise RuntimeError("framework exploded")
        return native_agents(config, sandbox, llm, tracer_provider, skills_dir=SKILLS_DIR)

    seen: list[str] = []
    runner = BenchmarkRunner(
        ["finance"],
        ["star", "chain", "mesh"],
        db_path=tmp_path / "t.db",
        config_dir=CONFIG_DIR,
        agent_builder=flaky,
        on_record=lambda r: seen.append(r.status),
    )
    records = await runner.run()

    assert seen == ["ok", "error", "ok"]
    failed = records[1]
    assert failed.error == "RuntimeError: framework exploded" and failed.accuracy_score is None
    [row] = query(runner.db_path, "SELECT * FROM benchmark_runs WHERE status = 'error'")
    assert row["topology"] == "chain" and row["total_tokens"] is None
    summary = json.loads(runner.export_results(tmp_path)["json"].read_text())
    assert summary["failed_runs"] == 1
    chain = next(g for g in summary["groups"] if g["topology"] == "chain")
    assert (chain["failed_runs"], chain["mean_accuracy_score"]) == (1, None)


async def test_runner_records_external_adapter_runs(tmp_path: Path) -> None:
    def langgraph_builder(
        config: FrameworkConfig,
        sandbox: BaseSandbox,
        llm: BaseLLMProvider,
        tracer_provider: TracerProvider,
    ) -> Mapping[str, Participant]:
        return {
            p.agent_id: LangGraphAdapter(
                p.agent_id,
                FakeCompiledGraph(usage=(10, 4)),
                role_description=p.role_persona,
                tracer=tracer_provider.get_tracer("langgraph"),
            )
            for p in config.agent_swarm_factory
        }

    runner = BenchmarkRunner(
        ["security"],
        ["mesh"],
        db_path=tmp_path / "t.db",
        config_dir=CONFIG_DIR,
        agent_builder=langgraph_builder,
    )
    [record] = await runner.run()
    assert record.status == "ok" and record.adapter_type == "langgraph"
    assert record.total_tokens == 14 * record.total_hops
    # These fake graphs never touch the sandbox's tools, so nothing is found.
    assert record.domain_metrics["vulnerability_yield"] == 0.0
    acts = spans(runner.db_path, "agent.act")
    assert {a["attributes"]["adapter_type"] for a in acts} == {"langgraph"}


async def test_export_can_span_multiple_sweeps(tmp_path: Path) -> None:
    common: dict[str, Any] = {"db_path": tmp_path / "t.db", "config_dir": CONFIG_DIR}
    first = BenchmarkRunner(["finance"], ["chain"], **common)
    second = BenchmarkRunner(["finance"], ["chain"], **common)
    await first.run()
    await second.run()

    assert json.loads(second.export_results(tmp_path / "one")["json"].read_text())["total_runs"] == 1
    combined = json.loads(second.export_results(tmp_path / "all", all_sweeps=True)["json"].read_text())
    assert combined["total_runs"] == 2 and combined["sweep_id"] is None
    [group] = combined["groups"]
    assert group["runs"] == 2


# --------------------------------------------------------------------------- #
# 7. CLI
# --------------------------------------------------------------------------- #


def _cli(args: list[str], tmp_path: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ | {"PYTHONPATH": str(ROOT / "src")}
    return subprocess.run(
        [sys.executable, "-m", "agent_bench.cli", *args],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_cli_smoke_run_exits_zero(tmp_path: Path) -> None:
    db, out = tmp_path / "cli.db", tmp_path / "exports"
    proc = _cli(
        [
            "run",
            "--domains", "security",
            "--topologies", "star,chain",
            "--iterations", "1",
            "--provider", "mock",
            "--db-path", str(db),
            "--output-dir", str(out),
        ],
        tmp_path,
    )
    assert proc.returncode == 0, proc.stderr
    assert "Runs: 2 ok=2 failed=0" in proc.stdout
    assert "security  star      llm" in proc.stdout
    assert (out / "benchmark_results.csv").is_file() and (out / "benchmark_summary.json").is_file()
    assert len(query(db, "SELECT run_id FROM benchmark_runs")) == 2


@pytest.mark.parametrize(
    "args",
    [["run", "--domains", "crypto"], ["run", "--topologies", "ring"], ["frobnicate"]],
)
def test_cli_rejects_invalid_arguments(args: list[str], tmp_path: Path) -> None:
    proc = _cli(args, tmp_path)
    assert proc.returncode == 2
    assert "invalid" in proc.stderr or "choose from" in proc.stderr
