# agent_bench — Statistical Report

_Generated 2026-12-01 11:13 UTC from `logs/real_ollama_sweep.db`._

## Data

- Successful runs analysed: **72** (failed runs excluded: 0)
- Providers: ollama; models: llama3.2:3b
- Groups (domain × topology × routing): 36; runs per group: 2

## Executive findings

**Best topology per domain** (highest mean accuracy; ties broken by fewer tokens):

| Domain | Topology | Mean accuracy | Mean tokens |
|---|---|---|---|
| finance | star (det) | 1.000 | 10,694 |
| security | tree (det) | 0.667 | 2,991 |
| software | tree | 0.607 | 21,642 |

- **Cheapest topology overall:** star (det) — 6,539 mean tokens per run (domain-balanced across 3 domain(s)), mean accuracy 0.722.
- **Hybrid deterministic token savings:** 71.8% fewer tokens than llm routing (star 76.2%, tree 67.1%).

## Statistical significance

Significance at α = 0.05 uses Holm-adjusted p-values within each test family. Groups with fewer than 2 runs are reported as *insufficient samples*; groups whose values are all identical as *no variance* (no test is defined).

### Kruskal-Wallis H across topologies (llm routing)

| Domain | Metric | H | p | p (Holm) | ε² | Significant |
|---|---|---|---|---|---|---|
| security | accuracy_score | 4.98 | 0.419 | 0.838 | 0.452 | no |
| security | total_tokens | 9.31 | 0.097 | 0.204 | 0.846 | no |
| security | duration_ms | 9.31 | 0.097 | 0.184 | 0.846 | no |
| security | total_hops | 11.00 | 0.051 | 0.154 | 1.000 | no |
| finance | accuracy_score | 7.63 | 0.178 | 0.533 | 0.694 | no |
| finance | total_tokens | 10.27 | 0.068 | 0.204 | 0.933 | no |
| finance | duration_ms | 10.54 | 0.061 | 0.184 | 0.958 | no |
| finance | total_hops | 11.00 | 0.051 | 0.154 | 1.000 | no |
| software | accuracy_score | 4.85 | 0.435 | 0.838 | 0.441 | no |
| software | total_tokens | 9.23 | 0.100 | 0.204 | 0.839 | no |
| software | duration_ms | 10.54 | 0.061 | 0.184 | 0.958 | no |
| software | total_hops | 11.00 | 0.051 | 0.154 | 1.000 | no |

### Mann-Whitney U: llm vs. deterministic routing

Rank-biserial *r* > 0 means llm routing yields higher values.

| Domain | Topology | Metric | n (llm/det) | U | p | p (Holm) | r | Significant |
|---|---|---|---|---|---|---|---|---|
| security | star | total_tokens | 2/2 | 4.0 | 0.333 | 1.000 | 1.000 | no |
| security | star | duration_ms | 2/2 | 4.0 | 0.333 | 1.000 | 1.000 | no |
| security | star | accuracy_score | 2/2 | 0.0 | 0.194 | 0.582 | -1.000 | no |
| security | tree | total_tokens | 2/2 | 4.0 | 0.333 | 1.000 | 1.000 | no |
| security | tree | duration_ms | 2/2 | 4.0 | 0.333 | 1.000 | 1.000 | no |
| security | tree | accuracy_score | 2/2 | 1.0 | 0.617 | 1.000 | -0.500 | no |
| finance | star | total_tokens | 2/2 | 4.0 | 0.333 | 1.000 | 1.000 | no |
| finance | star | duration_ms | 2/2 | 4.0 | 0.333 | 1.000 | 1.000 | no |
| finance | star | accuracy_score | 2/2 | 1.0 | 0.617 | 1.000 | -0.500 | no |
| finance | tree | total_tokens | 2/2 | 4.0 | 0.333 | 1.000 | 1.000 | no |
| finance | tree | duration_ms | 2/2 | 4.0 | 0.333 | 1.000 | 1.000 | no |
| finance | tree | accuracy_score | 2/2 | 2.0 | 1.000 | 1.000 | 0.000 | no |
| software | star | total_tokens | 2/2 | 4.0 | 0.333 | 1.000 | 1.000 | no |
| software | star | duration_ms | 2/2 | 4.0 | 0.333 | 1.000 | 1.000 | no |
| software | star | accuracy_score | 2/2 | 3.0 | 0.617 | 1.000 | 0.500 | no |
| software | tree | total_tokens | 2/2 | 4.0 | 0.333 | 1.000 | 1.000 | no |
| software | tree | duration_ms | 2/2 | 4.0 | 0.333 | 1.000 | 1.000 | no |
| software | tree | accuracy_score | 2/2 | 2.5 | 1.000 | 1.000 | 0.250 | no |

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
