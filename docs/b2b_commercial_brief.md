# agent_bench for Enterprise — Product & ROI Brief

**One line:** a topology-aware benchmarking and flight-recorder platform that tells AI platform teams *how their agents should talk to each other* before they ship a LangGraph or ADK swarm to production, and catches regressions in CI after they do.

## 1. Target Customer Profile

| Segment | Who buys | Trigger event | Must-have |
|---|---|---|---|
| **AI platform / ML infra teams** (Series B+ SaaS, enterprise IT) | Head of AI Platform, Staff ML Engineer | Moving a multi-agent prototype to production; first surprise LLM bill | Cost per task, topology comparison, CI gate |
| **Fintech & capital markets** | Model Risk, Quant Engineering, Compliance Tech | Agentic trading or ops assistants under model-risk review (e.g. SR 11-7-style validation) | Reproducible stress tests, audit trail, on-prem |
| **Cybersecurity & regulated enterprises** | AppSec / Product Security, CISO staff | Agents granted tool access to internal systems | OWASP Agentic (ASI) red-teaming, patch verification, data never leaves the network |

**Anti-persona:** single-agent chatbot teams. Without a multi-agent topology decision to make, the core value doesn't apply.

## 2. Value Proposition

1. **Choose the topology with evidence, not intuition.** A single config sweep compares star, tree, chain, mesh, blackboard and debate on latency, tokens and *sandbox-graded* accuracy.
2. **Cut coordination spend with Hybrid Deterministic routing.** Replace the LLM coordinator with zero-token code routing wherever the benchmark shows that accuracy holds.
3. **Debug in minutes.** The OpenTelemetry flight recorder plus Time-Travel Replay shows which message, agent or tool call broke a run.
4. **Ship safely.** Domain sandboxes (OWASP ASI01–03 red-teaming, order-book circuit breakers, AST-gated code execution) grade outcomes deterministically, with no LLM-as-judge drift.

## 3. ROI Math (illustrative; replace with the customer's numbers)

| Input | Value | Source |
|---|---|---|
| Agent tasks per day | 20,000 | customer workload |
| Tokens per task, LLM-routed star swarm | ~4,400 | agent_bench star/llm, 3 agents |
| Blended API price | $5 per 1M tokens | assumption; frontier-model blend |
| **Annual multi-agent token spend** | 20,000 × 4,400 × 365 × $5/1M ≈ **$160k** | |
| Savings from hybrid routing + right-sized skill packs | **40–60 %** of total spend | planning range |
| **Annual saving** | **$64k–$96k** | |

- The planning range is conservative. In lab sweeps, deterministic routing removed **66–70 %** of tokens on hierarchical topologies. Not every workflow is hierarchical, and some cells lose accuracy without an LLM coordinator; the benchmark tells you which ones.
- **Payback on day one:** the first sweep runs on local Ollama models at **$0 API cost**, and it produces the per-workflow routing decision that unlocks the savings. An Enterprise licence priced well below the first-year saving (see §5) pays back on that first sweep.
- **Avoided costs that aren't in the table:** a leaked secret through an ASI02 tool-misuse path, an unjustified market halt, or `eval()` in agent-written code reaching production.

## 4. Competitive Differentiation

| | LangSmith | Braintrust | DeepEval | MASEval | **agent_bench** |
|---|---|---|---|---|---|
| Primary job | Tracing + evals for LangChain/LangGraph apps | Eval + logging platform | OSS LLM-eval metrics (pytest-style) | Multi-agent evaluation harness | **Topology benchmarking + domain sandboxes** |
| Compares interaction **topologies** head-to-head | — | — | — | Partial | **Core feature** (6 topologies × routing modes) |
| **Live domain sandboxes** with deterministic grading | — | — | — | — | **Security, finance, software** |
| Communication-graph replay (who → whom, per hop) | Trace tree | Trace tree | — | — | **Cytoscape time-travel replay** |
| Hybrid deterministic routing built in | — | — | — | — | **Yes** |
| **Local-first** (SQLite + Ollama, air-gapped OK) | Self-host on enterprise plan | Mostly SaaS | Yes (library) | Yes (library) | **Default** |

**Positioning:** we complement tracing platforms rather than replace them. LangSmith and Braintrust tell you *what happened* in the topology you already chose. agent_bench tells you *which topology to choose* and proves it in a sandbox that mirrors your domain. Our spans are standard OpenTelemetry, so they can also be exported to existing observability stacks.

*Competitor cells reflect public positioning at the time of writing; verify them before using this table externally.*

## 5. Packaging Tiers

| | **Open-Source Core** | **Enterprise Self-Hosted** |
|---|---|---|
| Price | Free (permissive OSS licence) | From ~$25k–$60k / year per platform team (hypothesis to validate) |
| Topologies, routing modes, adapters | All 6 · llm + deterministic · native + LangGraph | Same, plus ADK / CrewAI adapters and custom topologies |
| Sandboxes | 3 reference sandboxes | **Custom sandboxes** built on the customer's APIs, data schemas and policies |
| Observability | SQLite flight recorder, local dashboard | Multi-user dashboard, SSO/RBAC, Postgres/OTLP export, retention policies |
| CI/CD | CLI sweeps | **Regression gates**: fail the PR when accuracy drops or tokens/latency rise beyond a threshold vs. the baseline |
| Compliance | — | Signed audit reports (remediation policies, stress-test reports), air-gapped install |
| Support | Community | SLA, onboarding sweep, quarterly topology review |

**Land → expand:** an engineer adopts the OSS core to settle a topology debate. The platform team then buys Enterprise for CI regression gates, and regulated business units add custom sandboxes as a services line item.

**Next validation steps:** 5 design-partner interviews (2 fintech, 2 security, 1 platform), one paid pilot on a real customer workflow, and the ROI table rebuilt from that pilot's actual token logs.
