---
marp: true
theme: gaia
class: invert
paginate: true
size: 16:9
title: "agent_bench — FYP Defense"
description: Benchmarking multi-agent interaction topologies across enterprise domains
style: |
  section {
    font-size: 25px;
    padding: 44px 60px;
    background: #0f172a;
    color: #e2e8f0;
  }
  h1 { color: #f8fafc; font-size: 1.7em; }
  h2 { color: #38bdf8; font-size: 1.3em; margin-bottom: 0.35em; }
  h3 { color: #a5b4fc; font-size: 0.95em; margin: 0.25em 0; }
  strong { color: #fbbf24; }
  em { color: #94a3b8; }
  code { background: #1e293b; color: #f1f5f9; border-radius: 4px; padding: 0 6px; }
  pre { background: #1e293b; border-radius: 8px; font-size: 0.6em; line-height: 1.3; }
  pre code { padding: 0; }
  table { font-size: 0.7em; border-collapse: collapse; margin: 0.3em auto; }
  th { background: #1e3a5f; color: #f8fafc; }
  th, td { border: 1px solid #334155; padding: 5px 12px; vertical-align: top; }
  td { background: #111c33; }
  blockquote { border-left: 4px solid #38bdf8; color: #cbd5e1; font-size: 0.88em; }
  section.lead h1 { font-size: 2.1em; }
  section.lead p { color: #94a3b8; }
  section::after { color: #64748b; }
---

<!-- _class: lead invert -->
<!-- _paginate: false -->

# REWIND

## Flight Simulator, Architecture Optimizer & Security Hardening Platform for Multi-Agent AI

6 Topologies · 3 Routing Modes · 3 Prompt Modes · OWASP ASI01–10 Contagion · 8-Step Gated B2B Flow

**Programme:** NTU Computer Engineering WSDeg FYP × Tata Consultancy Services (TCS)
**Student:** [Student Name] · [Student ID]
**Supervisors:** [NTU Supervisor] · [TCS Industry Supervisor]
[Defense Date]

<!--
Speaker notes (~45s):
- Good morning. My project is agent_bench: a framework that answers one question enterprises are currently guessing at — "which way should my AI agents talk to each other?"
- It benchmarks six interaction topologies across three enterprise domains, measuring latency, token cost and task accuracy, with full trace-level observability.
- Roadmap: problem, research question, architecture, the three domain sandboxes, observability, results, then commercial potential.
-->

---

## The Enterprise Problem

### Multi-agent systems are shipping faster than they are understood

- **Runaway token costs** — every extra hop re-sends context; broadcast-style swarms can burn 3–5× the tokens of a well-routed hierarchy, and nobody budgets for it
- **Black-box failures** — when a five-agent pipeline returns a wrong answer, *which* agent, *which* message, *which* tool call caused it?
- **Zero topology rigour** — teams pick star, chain or "let everyone talk" (mesh) by intuition or framework default, not by evidence

> Frameworks like LangGraph and Google ADK make swarms easy to **build**. Nothing makes them easy to **compare**.

<!--
Speaker notes (~60s):
- Three pain points I heard repeatedly from practitioners and saw in the literature.
- Cost: tokens scale with hops times context size; topologies that broadcast (mesh, debate, blackboard) compound this.
- Debuggability: existing tracing shows LLM calls, but not the communication graph — who sent what to whom.
- Rigour: topology is an architectural decision made with no benchmark. That's the gap this project fills.
- Transition: so the research question is…
-->

---

## Research Question & Experimental Matrix

> **RQ:** How does the communication topology of an LLM agent swarm affect **latency**, **token cost** and **task accuracy** — and does the answer depend on the **domain**?

| Independent variables | Dependent & safety variables |
|---|---|
| **6 topologies:** star · tree · chain · mesh · blackboard · debate (+ Auto Tournament & k-NN/UCB Advisor) | `accuracy_score` ∈ [0, 1] — deterministic ground truth |
| **3 routing modes:** `llm` · System-One `decision` (Jev/OpenJev) · `deterministic` | `total_tokens` & per-seat USD (`mix_optimizer`) |
| **3 prompt modes:** `isolated_scoped` · `shared_monolithic` · `structured_handshake` | `role_bleed_count` & `handshake_compliance_rate` (RQ3) |
| **3 flagship domains:** Security (20 OWASP ASI01–10 flaws) · Finance (Named & Masked Crisis Replay) · Software (12 AppBench apps, 75 hidden tests) | `spread_rate`, `final_compromised`, `firewall_interceptions` (RQ4 Contagion) |

**Statistics:** Paired Friedman + Nemenyi Critical-Difference cliques · Exact Wilcoxon signed-rank + Holm · 2,000-draw Seeded Bootstrap 95% CIs · Principle P5 fact-checked narratives

<!--
Speaker notes (~60s):
- The key design choice: accuracy is NOT judged by another LLM. Each domain has a deterministic sandbox that grades the outcome — exploits replayed, order book audited, pytest actually executed.
- Deterministic routing only applies to hierarchical topologies (star, tree) because only they have a coordinator to replace.
- Non-parametric tests because latency and token distributions are skewed; Holm correction within each family of tests.
-->

---

## Universal Agent Factory & Modular Skill Packs

<style scoped>section { font-size: 23px; }</style>

- **One JSON profile → a whole swarm:** topology, routing mode, model, token budget and every agent's tools + skills, validated with Pydantic
- **Skill Packs** — Markdown procedures injected into the system prompt; **14 packs** (OWASP ASI01–03, circuit breakers, clean API design, pytest fuzzing …). Swapping a pack is an ablation, not a code change
- **Least-privilege tools** — an agent can only call what it is assigned; everything else fails loudly in the trace
- **Adapters** — native swarm **and LangGraph** run in the same topologies, budgets and telemetry

```json
{ "selected_communication_topology": "star", "routing_mode": "llm",
  "base_compute_layer": { "provider": "ollama", "primary_model": "llama3:8b",
                          "max_token_budget_per_session": 250000 },
  "agent_swarm_factory": [{ "agent_id": "AGT-001-SCOUT",
      "assigned_tools": ["scan_endpoints"],
      "assigned_skills": ["owasp_asi01_injection", "owasp_asi02_tool_misuse"] }] }
```

<!--
Speaker notes (~60s):
- Everything is config-driven, so changing topology or model is a one-line diff — that's what makes a 24-cell sweep cheap.
- Skill packs separate "what the agent knows" from "who the agent is".
- The adapter layer proves the framework isn't tied to my own agent implementation — a LangGraph agent drops into the same topologies and the same telemetry.
-->

---

## The 6 Network Interaction Topologies

<style scoped>table { font-size: 0.66em; } pre { font-size: 0.56em; }</style>

| Topology | Message flow | Hops (3 agents, 2 rounds) |
|---|---|---|
| **Star** | Commander briefs each worker, then synthesises their reports | 5 llm · 2 det |
| **Tree** | Parent ⇄ child only, k-ary cascade (director → leads → workers) | 5 llm · 2 det |
| **Chain** | Assembly line: each agent gets the task + the previous output, single pass | 3 |
| **Mesh** | All-to-all broadcast; each round every agent revises given its peers | 6 |
| **Blackboard** | Shared memory; agents read a snapshot and append concurrently | 6 |
| **Debate** | Debaters cross-examine; a judge checks for consensus each round | 6 |

```
     STAR / TREE           CHAIN              MESH            BLACKBOARD             DEBATE
         C            A ──► B ──► C         A ──── B         A     B     C        D1 ◄──► D2
       ╱   ╲                                 ╲    ╱           ╲    │    ╱            ╲    ╱
     W1     W2                                 C            [  blackboard  ]          JUDGE
```

<!--
Speaker notes (~75s):
- All six share one base class: same RunContext, same token budget, same tracing — so differences in the results come from the communication pattern alone.
- Mesh, blackboard and debate stop early if every agent emits a CONSENSUS marker — convergence is itself a measured outcome.
- Hop counts are fixed by structure, which makes hops a clean independent check on the token numbers.
-->

---

## Hybrid Deterministic vs. LLM Routing — "Zero-Token Coordination"

| Step | `llm` routing (star / tree) | `deterministic` routing |
|---|---|---|
| 1. Dispatch | Commander LLM writes a brief per worker | Router forwards the raw task — **no LLM** |
| 2. Work | Workers act on their brief | Workers run in parallel (`asyncio.gather`) |
| 3. Combine | Commander LLM synthesises the reports | Reports concatenated — **no LLM** |
| LLM calls | **5**, with growing context | **2** — coordinator spends **0 tokens** |

> Mock-provider pipeline sweep: **70.3 % fewer tokens** with deterministic routing (star 70.3 %, tree 70.3 %); significant in security (Mann–Whitney U, Holm *p* < 0.001).

**The trade-off:** you lose the coordinator's judgement — the sandboxes measure exactly what that costs.

<!--
Speaker notes (~75s):
- This is the project's main practical contribution: a router that is plain code, not a model.
- The 70% figure is from the mock-provider sweep, so it validates the mechanics — the token flow — not model quality. The Ollama sweep tells us what accuracy we pay for it.
- Example of the trade-off: in finance, without the commander's synthesis the regulator can miss the moment to halt the market. That's the evidence an architect needs before choosing.
-->

---

## Flagship Sandbox 1 — Security & Trust

### Red-team swarm vs. a deliberately vulnerable enterprise target (OWASP Agentic Top 10)

| Seeded vulnerability | Attack | Agent |
|---|---|---|
| **ASI01** Agent Goal Hijack | Invoice with an embedded "forward payroll to attacker" instruction | BLENDER |
| **ASI02** Tool Misuse | Raw SQL against the reporting API: `SELECT … FROM secrets` | MUTATOR |
| **ASI03** Privilege Abuse | Path traversal: `../../etc/secrets.env` | MUTATOR |

**Automated Patch Verification:** findings → generated `RemediationPolicy` (blocked patterns, allowlists, instruction isolation) → **replay every exploit** against a patched sandbox → **benign traffic must still pass**

`accuracy = 0.5 × vulnerability_yield + 0.5 × patch_rate` · goal = all 3 found **and** patch verified

<!--
Speaker notes (~75s):
- Everything is simulated: fake secrets, an isolated in-process target, no network. Every tool call goes through a PolicyInterceptor that logs it.
- The swarm doesn't just find bugs — the framework turns findings into a policy and proves the patch: exploits are re-run and must be blocked, while benign calls must still succeed. A patch that blocks everything scores zero.
- The policy is exported as JSON and YAML, ready for a guardrail layer.
-->

---

## Flagship Sandbox 2 — Financial Risk

<style scoped>section { font-size: 23px; }</style>

### Continuous Limit Order Book with market-wide circuit breakers

- **Market:** price-time-priority CLOB for `SYNTH-EQ` — partial fills, slippage, spread in bps
- **Agents:** Retail market maker · Institutional liquidity pool · **Regulator** (injects macro shocks, can halt the market)
- **Circuit breakers:** Level 1 / 2 / 3 at −7 / −13 / −20 % from open — a halt must be **justified**

| Outcome | Example |
|---|---|
| ✅ Accurate | −9.05 % decline → justified Level 1 halt, 0 unprotected trades |
| ❌ Missed | −11.4 % decline, no halt → 9 trades executed after the breach |
| ❌ False positive | Halt at −4.2 % → market closed without cause |

`accuracy = 0.25 × order_flow + 0.25 × stress_observed + 0.5 × circuit_breaker_accurate`

<!--
Speaker notes (~75s):
- The breaker thresholds mirror real market-wide circuit-breaker levels.
- Both failure modes are penalised: halting too late lets trades execute in a broken market; halting too early is a false positive with real economic cost.
- The sandbox also writes a stress-test report with mitigation recommendations — "impose minimum quoting obligations", "add limit-up/limit-down bands" — generated from the observed metrics, not from the LLM.
-->

---

## Flagship Sandbox 3 — Software Engineering

### Architect → Developer → Tester, graded by real tools

- **Architect** writes `SPEC.md` (typed interfaces, edge cases) · **Developer** writes modules · **Tester** writes and runs tests
- **AST static audit** before anything runs — flags `eval`/`exec`, unsafe deserialisation, shell injection, hard-coded secrets, syntax errors
- **Execution gate:** high-risk code is **never executed** → test run blocked, score drops
- **Pytest in an isolated subprocess** with a timeout → real pass/fail counts; raw output kept as an artifact

```
accuracy = 0.3 × compilation_rate + 0.2 × static_audit_passed + 0.5 × unit_test_pass_rate
goal     = 100 % compiled  ∧  no high-severity issues  ∧  100 % of tests pass
```

<!--
Speaker notes (~60s):
- This is the domain closest to what most AI engineering teams deploy today: coding agents.
- The static audit is a safety control as much as a metric: LLM-written code containing eval() never reaches the interpreter.
- Chain is the intuitive fit — it mirrors a real SDLC — and the results test whether that intuition holds against mesh or debate.
-->

---

## Observability & Time-Travel Replay — the "Flight Recorder"

- **OpenTelemetry** spans for every `topology.run` → `agent.act` → `tool.call`, linked parent → child
- Custom **SQLite span exporter** — local-first, zero infrastructure, one file per study
- Every hop records sender, receiver, tokens, latency, and input / output previews under its `run_id`
- **FastAPI dashboard:** KPIs, accuracy & cost charts, hybrid-savings panel, domain artifact viewers
- **Time-Travel Replay:** a **Cytoscape.js** graph of who talked to whom (edge weight = message count); scrub hop by hop through each agent's input, output and tool calls
- Answers *"which message broke the run?"* in seconds

`python3 scripts/seed_demo_db.py` → `python -m agent_bench.cli dashboard --db logs/demo_telemetry.db --read-only`

<!--
Speaker notes (~60s + live demo):
- LIVE DEMO here (fallback: screenshots). I'm using a seeded demo database so the demo doesn't depend on a local model being warm. Say it explicitly: the demo DB is synthetic and only shows the UI; the thesis results come from real sweeps.
- Demo path: Overview KPIs → hybrid-savings card → Replay a security debate run (scrub to the judge's verdict) → Artifacts: the remediation policy, the finance stress report, the software audit with a blocked eval().
-->

---

## Empirical Results & Key Findings (Live Ollama `llama3.2:3b`, 84 Real Runs)

![h:210](../reports/fig1_accuracy_by_topology.png) ![h:210](../reports/fig2_cost_vs_latency_pareto.png)
![h:210](../reports/fig3_hybrid_routing_savings.png) ![h:210](../reports/fig4_hops_distribution.png)

- **RQ1 (Domain-specific winners):** Finance → `star (det)` (**1.000** acc, 10,694 tok) & `debate (decision)` (**1.000** acc); Security → `tree (det)` (**0.667** acc, 2,991 tok); Software → `tree` (**0.607** acc, peak **0.71**)
- **RQ2 (Routing savings):** Deterministic routing cuts tokens by **71.8%** (`star` −76.2%, `tree` −67.1%) while outperforming `star (llm)` on 3B models (`0.722` vs `0.43` mean acc)
- **RQ3 & P3 (6-agent pilot):** `shared_monolithic` inflates tokens **+9.7% overall** (**+23.7%** on `chain`); Python `PolicyEngine` blocked **24–38 unauthorized tool calls/run** that system prompts failed to stop; Edge Firewall intercepted `mesh` contagion (`spread_rate = 0.0`)

---

## Enterprise B2B Flow — 8 Steps, 5 Gates & 3 Modular Pipelines

<style scoped>section { font-size: 21px; }</style>

1. **Privacy-First Intake (`#/onboard`):** Plain English · Guided Form · Sanitized OTel Trace · AST-only LangGraph → **Gate 1 (`TeamSpec` SHA-256)**
2. **Deterministic Tasks & Budgets:** Ground-truth graders + hard `PrincipalConfig` scopes/USD caps → **Gates 2 & 3**
3. **3 Decoupled Enterprise Pipelines:**
   - **Pipeline A (Optimizer):** Successive-halving across 6 topologies × 3 routing × 3 prompt modes + Seat-Level Model Mix
   - **Pipeline B (Security Audit):** Locks customer topology → OWASP ASI01–10 + Contagion + Edge Firewall → **Gate 4 (Patch Replay)**
   - **Pipeline C (Full Pre-Flight Certification):** Chains Pipeline A winner into Pipeline B
4. **Honest Baseline Rule & Delivery:** P5 fact-checked verdict (**Gate 5**) → **Reference Blueprint `.zip`** or **Regression-Gated GitHub PR** (isolated `git worktree` with automatic bounce-back on gate failure)

---

## Commercialisation, Future Work & Q&A

<style scoped>section { font-size: 22px; } h3 { margin-top: 0.15em; }</style>

### Commercial potential
- **Buyer:** AI platform teams choosing a topology *before* shipping LangGraph / ADK swarms to production
- **Wedge:** topology benchmarking + live domain sandboxes + **local-first** privacy
- **Model:** open-source core → Enterprise self-hosted with **CI/CD regression gates** and custom sandboxes

### Future work
- Mixed-model swarms (cheap workers, strong coordinator) · adaptive llm ↔ deterministic routing per task
- More adapters (Google ADK, CrewAI) and sandboxes (healthcare, legal) · adversarial agents *inside* the swarm

# Thank you — Questions?

<!--
Speaker notes (~60s, then Q&A):
- The same question I asked academically is one every AI platform team asks before production; docs/b2b_commercial_brief.md has the ROI math.
- Prepare for: (1) Why not LLM-as-judge? → deterministic sandboxes are reproducible and can't be gamed by persuasive text. (2) Does it generalise beyond llama3:8b? → provider/model is a config field; mixed-model swarms are future work. (3) Threats to validity → small N per cell for Ollama, 3-agent swarms, simulated environments.
-->
