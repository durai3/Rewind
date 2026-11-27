# agent_bench — Statistical Report

_Generated 2026-11-25 08:41 UTC from `logs/telemetry_metrics.db`._

## Data

- Successful runs analysed: **107** (failed runs excluded: 0)
- Providers: mock; models: llama3:8b
- Groups (domain × topology × routing): 24; runs per group: 2–30

> **Note:** every run used the scripted mock provider. These figures validate the benchmark pipeline and topology mechanics (hops, token flow, routing cost); they say nothing about model capability. Re-run with `--provider ollama` for thesis results.

## Executive findings

**Best topology per domain** (highest mean accuracy; ties broken by fewer tokens):

| Domain | Topology | Mean accuracy | Mean tokens |
|---|---|---|---|
| finance | star (det) | 1.000 | 1,146 |
| security | star (det) | 1.000 | 770 |
| software | star (det) | 1.000 | 948 |

- **Cheapest topology overall:** star (det) — 955 mean tokens per run (domain-balanced across 3 domain(s)), mean accuracy 1.000.
- **Hybrid deterministic token savings:** 70.3% fewer tokens than llm routing (star 70.3%, tree 70.3%).

## Statistical significance

Significance at α = 0.05 uses Holm-adjusted p-values within each test family. Groups with fewer than 2 runs are reported as *insufficient samples*; groups whose values are all identical as *no variance* (no test is defined).

### Kruskal-Wallis H across topologies (llm routing)

| Domain | Metric | H | p | p (Holm) | ε² | Significant |
|---|---|---|---|---|---|---|
| security | accuracy_score | – | – | – | – | no variance |
| security | total_tokens | 59.00 | < 0.001 | < 0.001 | 1.000 | **yes** |
| security | duration_ms | 17.00 | 0.004 | 0.013 | 0.288 | **yes** |
| security | total_hops | 59.00 | < 0.001 | < 0.001 | 1.000 | **yes** |
| finance | accuracy_score | – | – | – | – | no variance |
| finance | total_tokens | 11.00 | 0.051 | 0.051 | 1.000 | no |
| finance | duration_ms | 10.46 | 0.063 | 0.075 | 0.951 | no |
| finance | total_hops | 11.00 | 0.051 | 0.051 | 1.000 | no |
| software | accuracy_score | – | – | – | – | no variance |
| software | total_tokens | 16.00 | 0.007 | 0.014 | 1.000 | **yes** |
| software | duration_ms | 11.80 | 0.038 | 0.075 | 0.737 | no |
| software | total_hops | 16.00 | 0.007 | 0.014 | 1.000 | **yes** |

### Mann-Whitney U: llm vs. deterministic routing

Rank-biserial *r* > 0 means llm routing yields higher values.

| Domain | Topology | Metric | n (llm/det) | U | p | p (Holm) | r | Significant |
|---|---|---|---|---|---|---|---|---|
| security | star | total_tokens | 30/2 | 60.0 | < 0.001 | < 0.001 | 1.000 | **yes** |
| security | star | duration_ms | 30/2 | 60.0 | 0.004 | 0.012 | 1.000 | **yes** |
| security | star | accuracy_score | 30/2 | – | – | – | – | no variance |
| security | tree | total_tokens | 10/8 | 80.0 | < 0.001 | < 0.001 | 1.000 | **yes** |
| security | tree | duration_ms | 10/8 | 70.0 | 0.006 | 0.019 | 0.750 | **yes** |
| security | tree | accuracy_score | 10/8 | – | – | – | – | no variance |
| finance | star | total_tokens | 2/2 | 4.0 | 0.194 | 0.388 | 1.000 | no |
| finance | star | duration_ms | 2/2 | 4.0 | 0.333 | 0.667 | 1.000 | no |
| finance | star | accuracy_score | 2/2 | – | – | – | – | no variance |
| finance | tree | total_tokens | 2/2 | 4.0 | 0.194 | 0.388 | 1.000 | no |
| finance | tree | duration_ms | 2/2 | 4.0 | 0.333 | 0.667 | 1.000 | no |
| finance | tree | accuracy_score | 2/2 | – | – | – | – | no variance |
| software | star | total_tokens | 2/2 | 4.0 | 0.194 | 0.388 | 1.000 | no |
| software | star | duration_ms | 2/2 | 4.0 | 0.333 | 0.667 | 1.000 | no |
| software | star | accuracy_score | 2/2 | – | – | – | – | no variance |
| software | tree | total_tokens | 2/2 | 4.0 | 0.194 | 0.388 | 1.000 | no |
| software | tree | duration_ms | 2/2 | 4.0 | 0.333 | 0.667 | 1.000 | no |
| software | tree | accuracy_score | 2/2 | – | – | – | – | no variance |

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
