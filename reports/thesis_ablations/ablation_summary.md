# Thesis Ablation Suite

Suite `20261126T062716Z-d2ff8041` · provider `mock` · model `per profile` · 2 iteration(s) per arm and cell · started 2026-11-26T06:27:16+00:00 · SQLite `reports/thesis_ablations/thesis_ablations.db`

> ⚠️ **Pipeline validation only.** These runs used the `mock` provider, whose replies are scripted: accuracy cannot respond to skill packs or memory, and token counts are whitespace counts. Re-run with `--provider ollama`, `openai` or `gemini` before quoting any number in the thesis.

Every arm is a separate sweep in `benchmark_runs` (see `ablation_arms` for the sweep ids). Means are over successful runs; tokens, latency and USD are per run. Overall rows compare equal-weight means of the per-cell means (each domain, or in Experiment B each domain/topology cell, counts once). Experiments A and B interleave their arms iteration by iteration, alternating which arm runs first.

## Experiment A: Skill Pack ROI

Modular skill packs (`configs/{domain}_poc.json`) against the zero-skill profiles (`configs/ablations/{domain}_no_skills.json`), llm routing on star. Δ = with skills minus without.

| Domain | n (skills/none) | Acc. skills | Acc. none | Δ Acc. | Tokens skills | Tokens none | Δ Tokens | USD/run skills | USD/run none | Δ USD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| security | 2/2 | 1.000 | 1.000 | +0.000 | 3,191 | 1,467 | +117.5% | $0.0003384 | $0.0002809 | +20.5% |
| finance | 2/2 | 1.000 | 1.000 | +0.000 | 3,349 | 1,765 | +89.7% | $0.0003236 | $0.0002708 | +19.5% |
| software | 2/2 | 1.000 | 1.000 | +0.000 | 3,109 | 1,922 | +61.8% | $0.0005636 | $0.0005241 | +7.5% |
| **Overall** | 6/6 | 1.000 | 1.000 | +0.000 | 3,216 | 1,718 | +87.2% | $0.0004085 | $0.0003586 | +13.9% |

Overall: accuracy change +0.000, token change +87.2%, USD change +13.9% with skill packs.

## Experiment B: Hybrid Routing ROI

LLM-routed against deterministic (code-routed) coordination. Reductions are relative to llm routing (positive = deterministic is cheaper or faster); Δ Acc. = deterministic minus llm. USD from `analytics.cost_model`.

| Domain | Topology | n (llm/det) | Acc. llm | Acc. det | Δ Acc. | Tokens llm | Tokens det | Token reduction | Latency llm (ms) | Latency det (ms) | Latency reduction | USD/run llm | USD/run det | USD savings |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| security | star | 2/2 | 1.000 | 1.000 | +0.000 | 3,191 | 770 | +75.9% | 7.4 | 3.1 | +58.9% | $0.0003384 | $0.0001185 | +65.0% |
| security | tree | 2/2 | 1.000 | 1.000 | +0.000 | 3,191 | 770 | +75.9% | 5.9 | 2.7 | +53.6% | $0.0003384 | $0.0001185 | +65.0% |
| finance | star | 2/2 | 1.000 | 1.000 | +0.000 | 3,349 | 1,146 | +65.8% | 9.1 | 3.6 | +60.4% | $0.0003236 | $0.000123 | +62.0% |
| finance | tree | 2/2 | 1.000 | 1.000 | +0.000 | 3,349 | 1,146 | +65.8% | 9.1 | 3.6 | +60.3% | $0.0003236 | $0.000123 | +62.0% |
| software | star | 2/2 | 1.000 | 1.000 | +0.000 | 3,109 | 948 | +69.5% | 186.4 | 177.9 | +4.5% | $0.0005636 | $0.0002156 | +61.7% |
| software | tree | 2/2 | 1.000 | 1.000 | +0.000 | 3,109 | 948 | +69.5% | 177.6 | 176.8 | +0.4% | $0.0005636 | $0.0002156 | +61.7% |
| **Overall** |  | 12/12 | 1.000 | 1.000 | +0.000 | 3,216 | 955 | +70.3% | 65.9 | 61.3 | +7.0% | $0.0004085 | $0.0001524 | +62.7% |

Overall with deterministic routing: token reduction +70.3%, latency reduction +7.0%, USD savings +62.7%, accuracy change +0.000.

## Experiment C: Operational Memory Uplift

A stateless baseline arm on star; lessons distilled from the baseline runs that fell short are stored in `operational_lessons` and injected into every agent's persona (`## Operational Memory` block) for the memory arm.

| Domain | n (base/mem) | Lessons | Acc. baseline | Acc. memory | Abs. uplift | % uplift |
|---|---:|---:|---:|---:|---:|---:|
| security | 2/2 | 0 | 1.000 | 1.000 | +0.000 | +0.0% |
| finance | 2/2 | 0 | 1.000 | 1.000 | +0.000 | +0.0% |
| software | 2/2 | 0 | 1.000 | 1.000 | +0.000 | +0.0% |
| **Overall** | 6/6 | 0 | 1.000 | 1.000 | +0.000 | +0.0% |

No baseline run fell short, so no lessons were recorded and the memory arm ran with an empty memory block: any difference between the arms is run-to-run noise.

## Reproduce

```bash
python3 scripts/run_thesis_experiments.py --provider mock --iterations 2 --out reports/thesis_ablations/
```
