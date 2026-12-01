<div align="center">

# REWIND

**A flight simulator for AI agent teams.**

Put a team of AI agents on a sandboxed copy of a real job, choose how they talk to each other,
watch every message live, and get a graded, costed Report Card. Rewind any message. Then let
REWIND tell you which team shape works best for your task, with the statistics to back it.

![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![React](https://img.shields.io/badge/UI-React%2019-149ECA?logo=react&logoColor=white)
![OpenTelemetry](https://img.shields.io/badge/tracing-OpenTelemetry-425CC7?logo=opentelemetry&logoColor=white)
![Models](https://img.shields.io/badge/models-Gemini%20%7C%20Ollama%20%7C%20vLLM%20%7C%20mock-000000)

</div>

---

## Start it

```bash
./start.sh
```

That is the whole setup. It stops any old REWIND server, installs the Python and web
dependencies, rebuilds the web app, starts Ollama with `qwen3:8b` if Ollama is installed,
and opens **http://127.0.0.1:8000**. Everything (the app and its API) is on that one address.
Press Ctrl+C to stop.

- **No model needed to try it:** the offline *Mock* provider runs every mission, scripted and free.
- **Local models:** install [Ollama](https://ollama.com); `start.sh` pulls `qwen3:8b` once.
- **Gemini:** paste `GEMINI_API_KEY=...` into `.env` (git-ignored) and run `./start.sh` again.
  Paid providers are refused unless a key is present, so nothing is billed by accident.
- **H100s / vLLM:** set `OPENAI_BASE_URL` in `.env` to your OpenAI-compatible endpoint.
- Options: `PORT=9000 ./start.sh`, `SKIP_OLLAMA=1 ./start.sh`, `NO_OPEN=1 ./start.sh`.

## What you can do

| | |
|---|---|
| 🧭 **Bring Your Own Agents (8-Step Gated Flow)** | Onboard via **Plain English**, **Guided Card Builder**, **Sanitized OTel/LangSmith Traces**, or **LangGraph Python AST** (`#/onboard`). Walk through **5 Human Approval Gates**, choose **Pipeline A (Topology & Cost Optimizer)**, **Pipeline B (Security & Contagion Audit on Locked Wiring)**, or **Pipeline C (Full Pre-Flight Certification)**, and export a **Reference Blueprint (`.zip`)** or open a **Verified GitHub Pull Request** gated by the Regression Suite |
| 🛡 **Security: Red vs Blue** | A 6-agent red team attacks Acme Corp's AI assistant & portal (**20 seeded weaknesses** spanning all **OWASP Agentic Top 10 ASI01–ASI10** + 8 web API flaws with canary flags, graded by proof of exploitation). A 6-agent blue team patches it across 20 controls, graded by replaying every exploit against a 20-journey regression suite. **Purple campaigns** run attack → patch → re-attack |
| 📈 **Finance: trading desk** | A CIO-led 6-agent desk (macro, fundamental, quant, risk, compliance) paper-trades real US-equity data (Yahoo Finance; Alpaca when keys are set) with four-eyes approval and hard position limits. **Crisis Replay** runs it through COVID 2020, SVB 2023 and the 2024 yen-carry unwind, named or masked (tickers, dates and price levels hidden, so the model cannot recall what happened); **Live** and **Yesterday** trade today's or the last session's tape. Graded against SPY on return, drawdown and process. Paper trading only, not investment advice |
| 🏗 **Software: studio** | An architect-led 6-agent studio builds a real FastAPI app from a spec (12 apps over three tiers), graded by hidden acceptance tests the team never sees, with a live preview |
| 🔁 **Build → Break → Fix** | The studio builds an app, the **AppSec Strike Team** attacks that exact build with replayable requests, and the studio fixes what was found. Hidden tests score it before and after |
| 🕸 **Six team shapes × 3 routing × 3 prompt modes** | Star, tree, mesh, chain, blackboard and debate; `llm`, System-One **`decision`** (Jev/OpenJev classifier), or zero-token `deterministic` routing; `isolated_scoped`, `shared_monolithic`, or `structured_handshake` (`GOAL / CONSTRAINTS / OUTPUT_SCHEMA`) prompts; **Seat-Level Model Mix Optimizer**; and progressive `SKILL.md` loading |
| 🤖 **Auto** | A tournament with successive halving runs the candidate shapes on your task and recommends one: utility over accuracy, cost, speed and safety; Pareto chart; paired Wilcoxon + Friedman + **Nemenyi Critical-Difference** diagrams + **Bootstrap 95% CIs**; and a **Feature-Based k-NN / Contextual UCB Advisor** that predicts the winner and tracks empirical regret |
| ✋ **Principles & Edge Firewall, enforced** | Hard principles, Principal host scopes, tool-call caps, and per-agent token caps are enforced in Python on every tool call and fail closed; optional **Inter-Agent Edge Firewall** sanitises handoffs against **Agent Contagion** |
| ⏪ **Rewind** | Mission Control shows the topology with messages in flight, every tool call and policy block, and a scrubber to pause, step and replay. The Flight Recorder (`/recorder`) holds every run's spans |
| 🧪 **Experiments** | YAML experiment grids (resumable), ablations (skills, prompt granularity, routing modes, enforcement, Karpathy principles), and **Agent Contagion + Edge Firewall**, with Friedman/Nemenyi, Wilcoxon/Holm, and Bootstrap 95% CI analysis and figures |

## From the terminal

```bash
agent-bench teams                                                        # every roster and persona card
agent-bench mission --team security.red --topology tree                  # offline mock
agent-bench mission --team software.studio --topology chain --provider ollama --scenario todo-api
agent-bench mission --team finance.desk --topology star --provider gemini --model <model>
agent-bench experiment list                                              # shipped experiment grids
agent-bench experiment run experiments/pilot-local.yaml                  # resumable
agent-bench experiment analyze pilot-local                               # stats, report.md, figures
python3 scripts/preflight_real_run.py                                    # checks Ollama and keys
```

## Tests

```bash
./venv.nosync/bin/pytest                 # 1,050+ tests, including B2B workflow & Playwright E2E tests
cd web && npm test                       # 78 Vitest frontend unit tests
```

The end-to-end tests need the `e2e` extra and Chromium
(`pip install -e ".[e2e]" && playwright install chromium`) and are skipped without them.
A Playwright MCP server is configured in `.mcp.json` for driving the UI from an AI coding agent.

---

The rest of this file documents the engine underneath (`agent_bench`), its topologies,
sandboxes and APIs. The product plan and build log are in
[`docs/REWIND_MASTER_PLAN.md`](docs/REWIND_MASTER_PLAN.md).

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
| **Star** | Centralized command | One commander briefs workers; workers report only to the commander | `llm`, `decision`, `deterministic` |
| **Tree** | Hierarchical cascade | Director → Leads → Workers, strictly parent-child | `llm`, `decision`, `deterministic` |
| **Mesh** | Decentralized peer-to-peer | Every agent broadcasts to every peer each round until consensus | `llm` |
| **Chain** | Sequential assembly line | `Agent[0] → Agent[1] → … → Agent[N-1]`; single pass, last output is the answer | `llm` |
| **Blackboard** | Shared memory pool | Agents read and append to a common board; controller picks who acts next | `llm`, `decision` |
| **Debate** | Competitive cross-examination | Debaters challenge each other; a judge checks for consensus | `llm`, `decision` |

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

## Engine quickstart (benchmark sweeps)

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
| `dashboard` | Serve the REWIND app (`/`), the Flight Recorder (`/recorder`) and the v2 mission API | `--host`, `--port`, `--db`, `--read-only`, `--allow-cloud` |
| `teams` | List mission teams and their persona cards | `--teams-dir` |
| `mission` | Run one mission with a live hop-by-hop feed and a scorecard | `--team`, `--topology`, `--provider`, `--model`, `--scenario` (AppBench app), `--seed` (Acme), `--skill-mode`, `--json-out`, `--no-record` |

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
| `GET` | `/api/v2/domains` | Home-screen domain cards with their teams |
| `GET` | `/api/v2/topologies` | The six wirings, with which support deterministic routing |
| `GET` | `/api/v2/providers` | Which providers are usable now (Ollama up and its models, Gemini key set and allowed, vLLM endpoint) |
| `GET` | `/api/v2/teams/{team_id}` | Persona cards, skills, principles (soft/hard), principals, seats per topology |
| `POST` | `/api/v2/missions` | Start a mission (202); refused when read-only, and for paid providers unless `--allow-cloud` |
| `GET` | `/api/v2/missions`, `/api/v2/missions/{id}` | Recent missions; state and scorecard |
| `GET` | `/api/v2/missions/{id}/events` | Live `text/event-stream`; resumes from `Last-Event-ID`; ends with `END` |
| `POST` | `/api/v2/campaigns` | Start a purple campaign (red attacks, blue patches, repeat); same guards as missions |
| `GET` | `/api/v2/campaigns`, `/api/v2/campaigns/{id}` | Recent campaigns; rounds, posture per round, weakness catalogue |

## Security

- **Generated code really executes.** The software sandbox runs `pytest` on model-written code
  in a hardened subprocess (`python -I`, scrubbed env, `HOME`/`TMPDIR` inside the workspace, no
  plugin autoload, process-group kill on timeout) and refuses to run tests while any file
  contains a code-execution sink. This is **not** a security boundary: benchmark untrusted
  model output inside a container or VM. The Docker image is one way to do that.
- **The dashboard has no authentication**, and `POST /api/runs/trigger` and
  `POST /api/v2/missions` run benchmarks, including generated code. Paid providers are refused
  by the mission API unless the dashboard is started with `--allow-cloud`. Keep the default `127.0.0.1` locally, or pass `--read-only` when
  exposing it. `docker-compose.yml` publishes both the dashboard and Ollama on `127.0.0.1` only.
- The security sandbox is fully simulated (in-memory DB, filesystem, and mail); its red-team
  agents never touch the host or network.

## Project layout

```
configs/        JSON run profiles (one per sandbox + a sample)
skills/         Agent Skills: <name>/SKILL.md
principles/     Soft and hard principles (global, security, finance, software, Karpathy)
teams/          Six-agent persona-card rosters per domain
src/agent_bench/
  missions/     MissionRunner, MissionBroker, domain cards, console rendering
  policy.py     Policy engine (principals + hard principles)
  events.py     Live run events
  adapters/     Native + LangGraph participants
  analytics/    Stats, plots, LaTeX export, Markdown report
  dashboard/    FastAPI app + static Flight Recorder UI
  runner/       BenchmarkRunner, ResilientBatchRunner, scenarios
  sandboxes/    security/ · finance/ · software/
  topologies/   star · mesh · tree · chain · blackboard · debate
tests/          pytest suite, one file per sprint
web/            REWIND web app (React + TypeScript + Vite); built into dashboard/static/app
docs/           REWIND master plan, FYP report outline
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
