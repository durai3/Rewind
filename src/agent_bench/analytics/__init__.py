"""Thesis analytics: statistics, figures, LaTeX tables, and the Markdown report."""

from agent_bench.analytics.cost_model import (
    MODEL_PRICING_PER_1M_TOKENS,
    CostEstimate,
    UnknownModelError,
    estimate_run_cost,
    summarize_db_costs,
)
from agent_bench.analytics.latex_export import export_tables, hybrid_table, overall_table
from agent_bench.analytics.plots import FIGURES, generate_figures, pareto_front
from agent_bench.analytics.report import AnalysisArtifacts, NoDataError, run_analysis
from agent_bench.analytics.stats import (
    AnalysisResult,
    TestResult,
    analyze,
    analyze_db,
    confidence_interval,
    group_stats,
    holm_adjust,
    hybrid_savings,
    kruskal_by_domain,
    load_runs,
    mannwhitney_routing,
)

__all__ = [
    "FIGURES",
    "MODEL_PRICING_PER_1M_TOKENS",
    "AnalysisArtifacts",
    "AnalysisResult",
    "CostEstimate",
    "NoDataError",
    "TestResult",
    "UnknownModelError",
    "analyze",
    "analyze_db",
    "confidence_interval",
    "estimate_run_cost",
    "export_tables",
    "generate_figures",
    "group_stats",
    "holm_adjust",
    "hybrid_savings",
    "hybrid_table",
    "kruskal_by_domain",
    "load_runs",
    "mannwhitney_routing",
    "overall_table",
    "pareto_front",
    "run_analysis",
    "summarize_db_costs",
]
