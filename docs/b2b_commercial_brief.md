# REWIND for Enterprise — Product, Architecture & ROI Brief

**One line:** a privacy-first flight simulator, architecture optimizer, and OWASP Agentic security hardening platform that proves *how multi-agent AI teams should be wired, prompted, model-mixed, and guarded* before production—and delivers either a **Reference Blueprint (`.zip`)** or a **regression-gated GitHub Pull Request**.

## 1. Enterprise Buyer Personas & Decoupled Pipelines

In real enterprises (and IT consultancies like TCS), Engineering and Security have distinct mandates. REWIND offers one shared privacy-first front door (**Steps 1–3, Gates 1–3**) followed by **three modular tracks**:

| Track | Buyer | Mandate | What REWIND Runs |
|---|---|---|---|
| **Pipeline A: Topology, Prompt & Cost Optimizer** | Head of AI Platform, Staff ML Engineer | Cut LLM token bills and latency without losing accuracy | Step 4 Baseline → Prompt Granularity (`isolated_scoped` vs `shared_monolithic` vs `structured_handshake`) → 6-Topology Successive-Halving Tournament (`llm` / `decision` / `deterministic`) → Seat-Level Model Mix Forecast |
| **Pipeline B: Security & Contagion Audit** | AppSec, CISO Staff, Model Risk / Compliance | Audit & patch an *existing* workflow without refactoring its wiring | Locks current topology → OWASP Agentic Top 10 (**ASI01–ASI10**) probes + **Patient-Zero Agent Contagion** → Blue Team guardrail synthesis → Benign Regression Replay → **✋ Gate 4** |
| **Pipeline C: Full Pre-Flight Certification** | Production Launch Committee, TCS Delivery Leads | End-to-end architecture proof + security sign-off | Runs **Pipeline A**, pipes the winning topology/prompt/mix into **Pipeline B**, enforces **Gates 4 & 5**, and exports Blueprint / Verified PR |

## 2. Privacy-First Non-Code Intake & Human-Gated Delivery

Enterprises rarely hand over proprietary Git repositories on day one due to IP and infosec controls. REWIND supports four safe intake channels at **Step 1**:

1. **Plain-English Description (Default):** Natural-language description of agents, roles, and tools → normalized `TeamSpec`.
2. **Guided UI Card Builder:** Visual structured cards per seat with zero parsing ambiguity.
3. **Sanitized Telemetry Traces:** Masked OpenTelemetry or LangSmith JSON spans → inferred agents, tools, and baseline topology.
4. **Optional LangGraph Static AST Import:** Parses `StateGraph` nodes, edges, and `@tool` definitions via `ast.parse` (never executing untrusted code).

Every stage is protected by **5 Human Approval Gates** bound by SHA-256 spec digests (**Gate 1** System, **Gate 2** Deterministic Tasks, **Gate 3** Scope & Budget, **Gate 4** Verified Security Patches, **Gate 5** Architecture Verdict with the **Honest Baseline Rule**). At **Step 8**, non-code customers download a ready-to-run **Reference Blueprint `.zip`**, while repo-connected customers get an isolated `git worktree` branch verified by the **Regression Gate** before opening a Pull Request.

## 3. Three-Layer ROI Math (Illustrative; Replace with Customer Workload)

| Lever | Mechanism | Typical Token / Dollar Saving |
|---|---|---|
| **1. Topology + Routing (`decision` / `deterministic`)** | Replaces chatty `O(N²)` Mesh or verbose LLM delegation with Star/Tree + System-One Jev/OpenJev classifier (`≤48` tokens) or zero-token code fan-out | **40–70% fewer tokens** per run |
| **2. Prompt Granularity + Progressive `SKILL.md`** | Replaces monolithic crew prompts with `isolated_scoped` prompts + on-demand `load_skill` | **35–55% lower input prompt overhead**, eliminating 8B role bleeding |
| **3. Seat-Level Model Mix** | Keeps Frontier reasoning (e.g. Gemini 2.5 Pro) on Lead & Veto seats (`CIO`, `RISK`, `COMPLIANCE`) while moving worker seats to local/Flash models within a 5% accuracy tolerance | **75–85% monthly USD bill reduction** |

## 4. Competitive Differentiation

| Capability | LangSmith / Langfuse / Braintrust | AFlow / MASS / G-Designer / MaAS | **REWIND** |
|---|---|---|---|
| Primary purpose | Post-deployment tracing & evals on *already-chosen* wiring | Offline graph search on static Q&A / math benchmarks | **Pre-deployment enterprise flight simulator, optimizer & security auditor** |
| Compares 6 topologies × 3 routing × 3 prompt modes | — | Partial (no routing/prompt-bleed isolation) | **Yes (paired Friedman, Nemenyi CD, Wilcoxon + Holm, Bootstrap 95% CIs)** |
| Hard Python `PolicyEngine` & Principal budgets | — | — | **Yes (host scopes, tool-call caps, per-seat token caps, fail-closed)** |
| **Agent Contagion + Inter-Agent Edge Firewall** | — | — | **Signature capability (OWASP ASI01–ASI10 + MAS AI Risk Guidelines)** |
| Privacy-first non-code intake → Blueprint / Verified PR | — | — | **5 SHA-256-bound human approval gates + Regression bounce-back** |
| OpenTelemetry compatibility | Native | — | **Standard OTel spans → SQLite + Flight Recorder time-travel scrubber** |

## 5. Packaging Tiers

| | **Open-Source Core** | **REWIND Enterprise (Self-Hosted / TCS Delivery Accelerator)** |
|---|---|---|
| Deployment | Local laptop (Ollama / Mock) | Private 2× H100 vLLM + Enterprise Gemini + Air-Gapped Docker |
| Topologies, Routing & Advisors | All 6 topologies · `llm` / `decision` / `deterministic` · k-NN & UCB Advisor | Same + Seat-Level Mix Optimizer + Monthly Cost Forecaster |
| Enterprise Flow | Built-in Security (20 flaws), Finance (Named/Masked Crisis Replay), Software (12 AppBench specs) | **Full 8-Step Gated Customer Intake**, Decoupled Pipelines A/B/C, Reference Blueprint `.zip` & Verified GitHub PR |
| Governance & Compliance | OpenTelemetry SQLite Flight Recorder | **OWASP Agentic Top 10 (ASI01–10)** & **MAS AI Risk Management** compliance packs + CI Regression Gate |
