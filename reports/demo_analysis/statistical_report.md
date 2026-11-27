# agent_bench — Statistical Report

_Generated 2026-11-26 04:40 UTC from `logs/demo_telemetry.db`._

## Data

- Successful runs analysed: **24** (failed runs excluded: 0)
- Providers: mock; models: llama3:8b
- Groups (domain × topology × routing): 24; runs per group: 1

> **Note:** every run used the scripted mock provider. These figures validate the benchmark pipeline and topology mechanics (hops, token flow, routing cost); they say nothing about model capability. Re-run with `--provider ollama` for thesis results.

## Executive findings

**Best topology per domain** (highest mean accuracy; ties broken by fewer tokens):

| Domain | Topology | Mean accuracy | Mean tokens |
|---|---|---|---|
| finance | chain | 1.000 | 2,521 |
| security | star (det) | 1.000 | 1,455 |
| software | chain | 1.000 | 2,664 |

- **Cheapest topology overall:** star (det) — 1,451 mean tokens per run (domain-balanced across 3 domain(s)), mean accuracy 0.792.
- **Hybrid deterministic token savings:** 66.5% fewer tokens than llm routing (star 67.2%, tree 65.7%).

## Statistical significance

Significance at α = 0.05 uses Holm-adjusted p-values within each test family. Groups with fewer than 2 runs are reported as *insufficient samples*; groups whose values are all identical as *no variance* (no test is defined).

### Kruskal-Wallis H across topologies (llm routing)

| Domain | Metric | H | p | p (Holm) | ε² | Significant |
|---|---|---|---|---|---|---|
| security | accuracy_score | – | – | – | – | insufficient samples |
| security | total_tokens | – | – | – | – | insufficient samples |
| security | duration_ms | – | – | – | – | insufficient samples |
| security | total_hops | – | – | – | – | insufficient samples |
| finance | accuracy_score | – | – | – | – | insufficient samples |
| finance | total_tokens | – | – | – | – | insufficient samples |
| finance | duration_ms | – | – | – | – | insufficient samples |
| finance | total_hops | – | – | – | – | insufficient samples |
| software | accuracy_score | – | – | – | – | insufficient samples |
| software | total_tokens | – | – | – | – | insufficient samples |
| software | duration_ms | – | – | – | – | insufficient samples |
| software | total_hops | – | – | – | – | insufficient samples |

### Mann-Whitney U: llm vs. deterministic routing

Rank-biserial *r* > 0 means llm routing yields higher values.

| Domain | Topology | Metric | n (llm/det) | U | p | p (Holm) | r | Significant |
|---|---|---|---|---|---|---|---|---|
| security | star | total_tokens | 1/1 | – | – | – | – | insufficient samples |
| security | star | duration_ms | 1/1 | – | – | – | – | insufficient samples |
| security | star | accuracy_score | 1/1 | – | – | – | – | insufficient samples |
| security | tree | total_tokens | 1/1 | – | – | – | – | insufficient samples |
| security | tree | duration_ms | 1/1 | – | – | – | – | insufficient samples |
| security | tree | accuracy_score | 1/1 | – | – | – | – | insufficient samples |
| finance | star | total_tokens | 1/1 | – | – | – | – | insufficient samples |
| finance | star | duration_ms | 1/1 | – | – | – | – | insufficient samples |
| finance | star | accuracy_score | 1/1 | – | – | – | – | insufficient samples |
| finance | tree | total_tokens | 1/1 | – | – | – | – | insufficient samples |
| finance | tree | duration_ms | 1/1 | – | – | – | – | insufficient samples |
| finance | tree | accuracy_score | 1/1 | – | – | – | – | insufficient samples |
| software | star | total_tokens | 1/1 | – | – | – | – | insufficient samples |
| software | star | duration_ms | 1/1 | – | – | – | – | insufficient samples |
| software | star | accuracy_score | 1/1 | – | – | – | – | insufficient samples |
| software | tree | total_tokens | 1/1 | – | – | – | – | insufficient samples |
| software | tree | duration_ms | 1/1 | – | – | – | – | insufficient samples |
| software | tree | accuracy_score | 1/1 | – | – | – | – | insufficient samples |

## Figures

![Accuracy score by topology and domain (llm routing, mean ± SD)](fig1_accuracy_by_topology.png)

*Accuracy score by topology and domain (llm routing, mean ± SD)* — [PNG](fig1_accuracy_by_topology.png) · [PDF](fig1_accuracy_by_topology.pdf)

![Token cost vs. latency with the Pareto frontier per domain](fig2_cost_vs_latency_pareto.png)

*Token cost vs. latency with the Pareto frontier per domain* — [PNG](fig2_cost_vs_latency_pareto.png) · [PDF](fig2_cost_vs_latency_pareto.pdf)

![Hybrid routing: llm vs. deterministic token use and latency on star and tree](fig3_hybrid_routing_savings.png)

*Hybrid routing: llm vs. deterministic token use and latency on star and tree* — [PNG](fig3_hybrid_routing_savings.png) · [PDF](fig3_hybrid_routing_savings.pdf)

![Distribution of communication hops per run by topology](fig4_hops_distribution.png)

*Distribution of communication hops per run by topology* — [PNG](fig4_hops_distribution.png) · [PDF](fig4_hops_distribution.pdf)

## LaTeX tables

- [`table_overall_benchmark.tex`](table_overall_benchmark.tex)
- [`table_hybrid_routing.tex`](table_hybrid_routing.tex)
- Raw per-group statistics (mean, SD, median, 95% CI): [`group_statistics.csv`](group_statistics.csv)

## Method notes

- 95% confidence intervals: Student's t, `mean ± t(0.975, n−1) · SD / √n`.
- Kruskal-Wallis effect size: ε² = H / (n − 1). Mann-Whitney effect size: rank-biserial r = 2U / (n₁n₂) − 1.
- Cross-domain rankings average per-domain means, so each domain weighs equally.
