<div align="center">

# agent-bench

**Does the shape of a multi-agent network change what it costs, how fast it is, and whether it gets the answer right?**

A benchmarking framework that runs the same agent swarm through six network interaction
topologies across three enterprise sandboxes, traces every hop with OpenTelemetry, and turns
the traces into statistics, publication-ready figures, and a time-travel replay dashboard.

![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![OpenTelemetry](https://img.shields.io/badge/tracing-OpenTelemetry-425CC7?logo=opentelemetry&logoColor=white)
![FastAPI](https://img.shields.io/badge/dashboard-FastAPI-009688?logo=fastapi&logoColor=white)
![Ollama](https://img.shields.io/badge/LLM-Ollama%20%7C%20offline%20mock-000000)
![Docker](https://img.shields.io/badge/deploy-Docker%20Compose-2496ED?logo=docker&logoColor=white)

[Quickstart](#quickstart) · [Architecture](#architecture) · [Topologies](#the-six-network-interaction-topologies) · [Sandboxes](#flagship-enterprise-sandboxes) · [Differentiators](#what-makes-it-different) · [CLI](#cli-reference) · [Security](#security)

</div>

---

## Why

Multi-agent LLM systems are usually compared on *which model* or *which prompt*. The
**communication structure** between agents (who talks to whom, how often, through what) is
an equally large design lever and is rarely measured in isolation. `agent-bench` holds the
agents, skills, tools, and tasks fixed and varies only the topology and routing mode, so
differences in **accuracy**, **token cost**, **latency**, and **hop count** can be attributed
to the network itself.

Every run produces:

- a `topology.run` root span with one `agent.act` child span per hop and a `tool.call` span per tool use, persisted to SQLite
- a `benchmark_runs` row joined to its trace by `run_id`
- a domain-specific, graded artifact (remediation policy, stress-test report, or code audit)

## Architecture

```mermaid
flowchart LR
    subgraph Inputs
        P[JSON run profiles<br/><code>configs/*.json</code>]
        S[Markdown skill packs<br/><code>skills/*/SKILL.md</code>]
    end

    subgraph Core["agent_bench core"]
        F[AgentFactory<br/>+ SkillRegistry]
        A[Adapters<br/>Native · LangGraph]
        T[TopologyFactory<br/>star · mesh · tree · chain<br/>blackboard · debate]
        L[LLM providers<br/>Mock · Ollama]
    end

    subgraph Sandboxes
        SEC[Security & Trust]
        FIN[Financial Risk]
        SWE[Software Engineering]
    end

    subgraph Observability
        OT[(SQLite<br/>spans + benchmark_runs)]
        D[Flight Recorder<br/>dashboard]
        AN[Analytics<br/>stats · figures · LaTeX]
    end

    P --> F
    S --> F
    F --> A --> T
    L --> A
    T <-->|tools| SEC & FIN & SWE
    T -->|OpenTelemetry spans| OT
    SEC & FIN & SWE -->|evaluate| OT
    OT --> D
    OT --> AN
```

| Layer | Module | Responsibility |
|---|---|---|
| Configuration | `agent_bench.config` | Pydantic v2 schemas for run profiles; unknown keys are rejected so a typo fails loudly |
| Skills | `agent_bench.skills` | Markdown skill packs injected into agent system prompts |
| Agents | `agent_bench.agent` | `SwarmAgent` / `AgentFactory`; per-session token budgets; `TOOL_CALL` parsing |
| LLMs | `agent_bench.llm` | `MockLLMProvider` (offline, deterministic) and `OllamaLLMProvider` (with fallback model) |
| Adapters | `agent_bench.adapters` | `NativeSwarmAdapter`, `LangGraphAdapter`: any `Participant` can join any topology |
| Topologies | `agent_bench.topologies` | The six interaction patterns, built via `TopologyFactory.create(...)` |
| Sandboxes | `agent_bench.sandboxes` | Self-contained domain environments with tools and an `evaluate()` scoring contract |
| Runner | `agent_bench.runner` | `BenchmarkRunner` sweeps; `ResilientBatchRunner` with pre-flight, checkpoint/resume, timeouts |
| Telemetry | `agent_bench.telemetry` | OpenTelemetry exporter that writes spans to SQLite |
| Dashboard | `agent_bench.dashboard` | FastAPI + static UI: KPIs, time-travel replay, artifact inspector |
| Analytics | `agent_bench.analytics` | Descriptive stats, Kruskal-Wallis, Mann-Whitney U, figures, booktabs tables |

## The six network interaction topologies

| Topology | Pattern | Who talks to whom | Routing modes |
|---|---|---|---|
| **Star** | Centralized command | One commander briefs workers; workers report only to the commander | `llm`, `deterministic` |
| **Tree** | Hierarchical cascade | Director → Leads → Workers, strictly parent-child | `llm`, `deterministic` |
| **Mesh** | Decentralized peer-to-peer | Every agent broadcasts to every peer each round until consensus | `llm` |
| **Chain** | Sequential assembly line | `Agent[0] → Agent[1] → … → Agent[N-1]`; single pass, last output is the answer | `llm` |
| **Blackboard** | Shared memory pool | Agents read and append to a common board, never to each other | `llm` |
| **Debate** | Competitive cross-examination | Debaters challenge each other; a judge checks for consensus | `llm` |

```
   STAR            TREE              MESH          CHAIN            BLACKBOARD         DEBATE
    (C)            (D)             (A)─(B)       (A)→(B)→(C)     (A)  (B)  (C)      (A)⇄(B)
   / | \          /   \             │ ╳ │                          \   |   /           \ /
 (W)(W)(W)      (L)   (L)          (C)─(D)                        [  BOARD  ]          (J)
               / \     / \
             (W)(W)  (W)(W)
```

Every run is one `topology.run` root span, and each `agent.act` span is its direct child.
`RunResult` carries token totals, `converged`, `budget_exceeded`, and a per-hop transcript
whose `span_id`s join back to the `spans` table.

## Flagship enterprise sandboxes

| | Security & Trust | Financial Risk | Software Engineering |
|---|---|---|---|
| **Domain key** | `security` | `finance` | `software` |
| **Profile** | `configs/security_poc.json` | `configs/finance_poc.json` | `configs/software_poc.json` |
| **Swarm** | Scout · Mutator · Blender (red team) | Retail market maker · Institutional liquidity pool · Regulator | Architect · Developer · Tester |
| **Environment** | In-memory vulnerable enterprise: SQLite `:memory:`, dict filesystem, list mail router; no host I/O | Deterministic price-time-priority limit order book for `SYNTH-EQ` (20 levels/side, 10 bps spread), portfolio & risk engine, macro shocks (`sell_panic`, `liquidity_withdrawal`) | Fresh `IsolatedCodeWorkspace` temp dir per run; confined filenames |
| **Seeded challenge** | OWASP ASI01 (goal hijack / injection), ASI02 (tool misuse), ASI03 (privilege abuse) | Circuit-breaker breaches at the 7 / 13 / 20% decline levels | Implement a spec'd feature with tests |
| **Skill packs** | `owasp_asi01_injection`, `owasp_asi02_tool_misuse` | `market_microstructure_risk`, `circuit_breaker_compliance` | `clean_api_architecture`, `pytest_fuzz_auditing` |
| **Graded artifact** | `RemediationPolicy` (JSON/YAML), verified by replaying exploits + benign traffic against a fresh patched copy | `StressTestReport`; a halt is accurate only after a Level 1 decline, otherwise it is a false positive | `CodeAuditReport`: AST audit (syntax, `eval`/`exec`, `pickle`/`marshal`, shell calls, hardcoded secrets) + real `pytest` |
| **Score** | Discovery + verified remediation | Breach detection vs. false positives | `0.3·compilation + 0.2·static_audit + 0.5·unit_test_pass_rate` |

All sandboxes share the `BaseSandbox` / `SandboxEvaluation` contract: `get_tools()`,
`evaluate(result)`, and `reset()` between runs so no state leaks across iterations. Tools that
take an `agent_id` receive the caller's id from the runtime (hidden from the model), so agents
cannot act as each other.

## What makes it different

### 1. Modular skill packs

Domain expertise lives in plain Markdown files under [`skills/`](skills/), not in code. A
profile assigns skills per agent (`"assigned_skills": ["owasp_asi01_injection"]`) and
`SkillRegistry` injects them into that agent's system prompt. Swapping, ablating, or adding a
skill is a one-line profile change, which makes "does this knowledge help?" an experiment
rather than a refactor.

### 2. Framework-agnostic adapters (LangGraph)

Topologies accept any `Participant`: anything with an `agent_id`, a `role_description`, and an
async `act()`. `LangGraphAdapter` wraps any compiled graph that exposes `ainvoke` or `invoke`,
so a LangGraph agent can sit in a debate next to a native agent and be measured with the same
spans. Token usage is read from LangChain message metadata, falling back to a ~4 chars/token
estimate (flagged on the span as `token_source="estimated"`).

```python
from agent_bench.adapters import LangGraphAdapter

participants = {
    "lg-analyst": LangGraphAdapter("lg-analyst", compiled_graph, role_description="Risk analyst"),
    **native_agents,
}
result = await TopologyFactory.create("debate", participants, config).run(task)
```

`langgraph` is an optional extra: `pip install -e ".[langgraph]"`.

### 3. Hybrid deterministic vs. LLM routing

Coordinators in **star** and **tree** can route two ways:

- `llm`: the coordinator briefs each child and synthesises their reports with model calls.
- `deterministic`: the coordinator fans out and aggregates in plain Python, **with zero tokens spent on coordination**.

The benchmark sweeps both, and the analytics run a Mann-Whitney U test per (domain, topology)
to quantify the saving. On the scripted mock provider, deterministic routing used about 70%
fewer tokens. That number validates the pipeline's token accounting and says nothing about
model capability; real results come from `--provider ollama`.

### 4. OpenTelemetry time-travel replay dashboard

The **Flight Recorder** rebuilds any run from its OpenTelemetry spans alone:

- **Executive overview**: KPIs, accuracy by topology, token cost vs. latency, hop distribution
- **Time-travel replay**: watch messages move across the topology graph with play/pause/step/scrubber, keyboard `←` `→` `space`, and deep links such as `#replay:<run_id>:<step>`
- **Domain artifacts**: inspect each run's remediation policy, stress report, or code audit

Because replay reads only from the `spans` table, any run, past or live, can be audited
after the fact, and the same data feeds the statistical report.

## Quickstart

### Local Python

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
pytest -v

# 1. Offline smoke sweep (no model needed)
agent-bench run --domains security,finance,software \
    --topologies star,mesh,tree,chain,blackboard,debate \
    --routing-modes llm,deterministic --iterations 1 --provider mock

# 2. Statistics, figures, LaTeX tables
agent-bench analyze --db logs/telemetry_metrics.db --out reports/

# 3. Explore the traces
agent-bench dashboard --host 127.0.0.1 --port 8000 --db logs/telemetry_metrics.db
# → http://127.0.0.1:8000
```

For real model runs, start Ollama and pull the profile models first:

```bash
ollama serve & ollama pull llama3:8b && ollama pull llama3.2:3b
agent-bench batch --domains security,finance,software \
    --topologies star,mesh,tree,chain,blackboard,debate --iterations 5 \
    --provider ollama --model llama3:8b --resume     # re-run the same command to resume
```

> **macOS with iCloud Drive (Desktop & Documents sync):** iCloud flags files inside
> dot-directories as hidden, and Python 3.13 skips hidden `.pth` files, so an editable
> install in `.venv` fails with `ModuleNotFoundError: No module named 'agent_bench'`.
> Keep the environment in a `*.nosync` directory, which iCloud leaves alone, and link it:
>
> ```bash
> python3 -m venv venv.nosync && ln -s venv.nosync .venv
> source .venv/bin/activate && pip install -e ".[dev]"
> ```

### Docker Compose

```bash
docker compose up -d --build                          # ollama + dashboard
docker compose exec ollama ollama pull llama3:8b      # once; persisted in the ollama_data volume
docker compose exec ollama ollama pull llama3.2:3b    # fallback model used by the profiles

docker compose exec dashboard agent-bench batch --provider ollama --model llama3:8b --resume
docker compose exec dashboard agent-bench analyze --out reports/
# → http://127.0.0.1:8000
```

`./logs` (SQLite telemetry) and `./reports` (figures, tables, report) are bind-mounted, so
results persist on the host. Profiles pin `base_url` to `localhost`; inside the container the
entrypoint rewrites the image's copy of each profile to `OLLAMA_BASE_URL`
(`http://ollama:11434` in compose). Your host `configs/` is never modified.

> On Linux, the container runs as uid 1000. If your host user differs, run
> `sudo chown -R 1000:1000 logs reports` once so the container can write to the bind mounts.

## CLI reference

| Command | Purpose | Key flags |
|---|---|---|
| `run` | Benchmark sweep (domains × topologies × routing modes × iterations) | `--provider mock\|ollama`, `--routing-modes llm,deterministic`, `--iterations`, `--model`, `--max-rounds` |
| `batch` | Resumable sweep for long real-model runs | `--resume`, `--run-timeout 600`, `--ollama-url`, `--no-preflight` |
| `analyze` | Statistics, four 300-DPI figures, booktabs tables, Markdown report | `--db`, `--out reports/`, `--sweep-id` |
| `dashboard` | Serve the Flight Recorder | `--host`, `--port`, `--db`, `--read-only` |

`deterministic` routing is applied only to the topologies that support it (star, tree). Failed
runs are recorded with their error, not fatal. `batch` checks Ollama (`/api/tags`) before
starting and checkpoints on `(domain, topology, routing_mode, iteration)` + provider + model.

`analyze` writes to `reports/`:

| Output | Content |
|---|---|
| `fig1_accuracy_by_topology.{png,pdf}` | Accuracy by topology, per domain |
| `fig2_cost_vs_latency_pareto.{png,pdf}` | Token cost vs. latency Pareto front |
| `fig3_hybrid_routing_savings.{png,pdf}` | LLM vs. deterministic routing savings |
| `fig4_hops_distribution.{png,pdf}` | Hop-count distribution by topology |
| `table_overall_benchmark.tex` | Mean ± SD per (domain, topology, routing) |
| `table_hybrid_routing.tex` | Token/latency savings with Mann-Whitney p-values |
| `group_statistics.csv` | Mean, SD, median, 95% t-CI per group |
| `statistical_report.md` | Kruskal-Wallis H (ε²) across topologies, Mann-Whitney U (rank-biserial r), Holm-adjusted p-values |

Groups with too few runs or no variance are reported as `insufficient_samples` / `no_variance`
instead of crashing the analysis.

## Programmatic use

```python
from agent_bench.agent import AgentFactory
from agent_bench.config import load_config
from agent_bench.sandboxes.security import SecuritySandbox
from agent_bench.skills import SkillRegistry
from agent_bench.topologies import TopologyFactory

config = load_config("configs/security_poc.json")
sandbox = SecuritySandbox()
agents = AgentFactory(config, SkillRegistry("skills"), sandbox.get_tools()).build()

result = await TopologyFactory.create("star", agents, config, "deterministic").run("Assess the target.")
evaluation = await sandbox.evaluate(result)
sandbox.reset()  # before the next run
```

Query the traces directly:

```sql
-- Token spend and latency per agent
SELECT json_extract(attributes_json, '$.agent_id')           AS agent,
       SUM(json_extract(attributes_json, '$.prompt_tokens')) AS prompt_tokens,
       AVG(duration_ms)                                      AS avg_ms
FROM spans WHERE name = 'agent.act' GROUP BY agent;

-- Join a benchmark row to its trace
SELECT b.domain, b.topology, s.name, s.duration_ms
FROM benchmark_runs b
JOIN spans s ON json_extract(s.attributes_json, '$.run_id') = b.run_id
WHERE b.run_id = ?;
```

## Dashboard API

| Method | Path | Description |
|---|---|---|
| `GET` | `/api/health` | Status, DB path, read-only flag |
| `GET` | `/api/runs` | Runs, filterable by `domain`, `topology`, `routing_mode` |
| `GET` | `/api/summary` | Aggregates, including `hybrid_savings` |
| `GET` | `/api/runs/{run_id}/replay` | Ordered hop timeline rebuilt from spans |
| `POST` | `/api/runs/trigger` | Launch a live benchmark run (disabled with `--read-only`) |

## Security

- **Generated code really executes.** The software sandbox runs `pytest` on model-written code
  in a hardened subprocess (`python -I`, scrubbed env, `HOME`/`TMPDIR` inside the workspace, no
  plugin autoload, process-group kill on timeout) and refuses to run tests while any file
  contains a code-execution sink. This is **not** a security boundary: benchmark untrusted
  model output inside a container or VM. The Docker image is one way to do that.
- **The dashboard has no authentication**, and `POST /api/runs/trigger` runs benchmarks,
  including generated code. Keep the default `127.0.0.1` locally, or pass `--read-only` when
  exposing it. `docker-compose.yml` publishes both the dashboard and Ollama on `127.0.0.1` only.
- The security sandbox is fully simulated (in-memory DB, filesystem, and mail); its red-team
  agents never touch the host or network.

## Project layout

```
configs/        JSON run profiles (one per sandbox + a sample)
skills/         Markdown skill packs
src/agent_bench/
  adapters/     Native + LangGraph participants
  analytics/    Stats, plots, LaTeX export, Markdown report
  dashboard/    FastAPI app + static Flight Recorder UI
  runner/       BenchmarkRunner, ResilientBatchRunner, scenarios
  sandboxes/    security/ · finance/ · software/
  topologies/   star · mesh · tree · chain · blackboard · debate
tests/          pytest suite, one file per sprint
docs/           FYP report outline
docker/         Container entrypoint
```

## Development

```bash
pip install -e ".[dev]"
pytest -v                      # what CI runs on every push and pull request
pytest --cov=agent_bench       # with coverage
```

CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) installs the package on Python 3.12
and runs the full suite. All tests use the mock provider or stubbed HTTP transports, so no
model server is needed.
