"""End-to-end analysis: stats -> figures -> LaTeX tables -> ``statistical_report.md``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from agent_bench.analytics.latex_export import export_tables
from agent_bench.analytics.plots import FIGURES, combo_label, generate_figures
from agent_bench.analytics.stats import (
    AnalysisResult,
    TestResult,
    analyze_db,
    overall_hybrid_savings,
)

ALPHA = 0.05
FIGURE_CAPTIONS = {
    "fig1": "Accuracy score by topology and domain (llm routing, mean ± SD)",
    "fig2": "Token cost vs. latency with the Pareto frontier per domain",
    "fig3": "Hybrid routing: llm vs. deterministic token use and latency on star and tree",
    "fig4": "Distribution of communication hops per run by topology",
}


class NoDataError(RuntimeError):
    pass


@dataclass
class AnalysisArtifacts:
    analysis: AnalysisResult
    report: Path
    figures: dict[str, Path]
    tables: dict[str, Path]
    group_stats_csv: Path


def run_analysis(
    db_path: str | Path, out_dir: str | Path, *, sweep_id: str | None = None
) -> AnalysisArtifacts:
    analysis = analyze_db(db_path, sweep_id=sweep_id)
    if analysis.n_runs == 0:
        raise NoDataError(f"no successful benchmark runs in {db_path}")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    figures = generate_figures(analysis, out)
    tables = export_tables(analysis, out)
    csv_path = out / "group_statistics.csv"
    analysis.groups.to_csv(csv_path, index=False)
    report = out / "statistical_report.md"
    report.write_text(render_report(analysis, figures, tables, db_path=db_path), encoding="utf-8")
    return AnalysisArtifacts(analysis, report, figures, tables, csv_path)


# -- Markdown rendering ---------------------------------------------------------- #


def _num(value: float | None, digits: int = 2) -> str:
    return "–" if value is None else f"{value:,.{digits}f}"


def _p(value: float | None) -> str:
    if value is None:
        return "–"
    return "< 0.001" if value < 0.001 else f"{value:.3f}"


def _verdict(result: TestResult) -> str:
    if result.p_value is None:
        return result.note.replace("_", " ") or "–"
    p = result.p_adjusted if result.p_adjusted is not None else result.p_value
    return "**yes**" if p < ALPHA else "no"


def _table(headers: list[str], rows: list[list[str]]) -> list[str]:
    return [
        "| " + " | ".join(headers) + " |",
        "|" + "|".join("---" for _ in headers) + "|",
        *("| " + " | ".join(row) + " |" for row in rows),
    ]


def render_report(
    analysis: AnalysisResult,
    figures: dict[str, Path],
    tables: dict[str, Path],
    *,
    db_path: str | Path,
) -> str:
    lines = [
        "# agent_bench — Statistical Report",
        "",
        f"_Generated {datetime.now(UTC).strftime('%Y-%m-%d %H:%M UTC')} from `{db_path}`._",
        "",
        "## Data",
        "",
        f"- Successful runs analysed: **{analysis.n_runs}** "
        f"(failed runs excluded: {analysis.failed_runs})",
        f"- Providers: {', '.join(analysis.providers) or '–'}; "
        f"models: {', '.join(analysis.models) or '–'}",
        f"- Groups (domain × topology × routing): {len(analysis.groups)}; "
        f"runs per group: {_n_range(analysis)}",
    ]
    if analysis.providers == ["mock"]:
        lines += [
            "",
            "> **Note:** every run used the scripted mock provider. These figures validate the "
            "benchmark pipeline and topology mechanics (hops, token flow, routing cost); they say "
            "nothing about model capability. Re-run with `--provider ollama` for thesis results.",
        ]

    lines += ["", "## Executive findings", ""]
    best_rows = [
        [
            r.domain,
            combo_label(r.topology, r.routing_mode),
            _num(r.accuracy_score_mean, 3),
            _num(r.total_tokens_mean, 0),
        ]
        for r in analysis.best_per_domain.itertuples()
    ]
    lines += [
        "**Best topology per domain** (highest mean accuracy; ties broken by fewer tokens):",
        "",
    ]
    lines += _table(["Domain", "Topology", "Mean accuracy", "Mean tokens"], best_rows)
    cheapest = analysis.cheapest
    if cheapest:
        lines += [
            "",
            "- **Cheapest topology overall:** "
            f"{combo_label(cheapest['topology'], cheapest['routing_mode'])} "
            f"— {_num(cheapest['mean_tokens'], 0)} mean tokens per run (domain-balanced across "
            f"{cheapest['domains']} domain(s)), "
            f"mean accuracy {_num(cheapest['mean_accuracy'], 3)}.",
        ]
    if analysis.overall_savings_pct is not None:
        per_topology = ", ".join(
            f"{t} {_num(overall_hybrid_savings(frame), 1)}%"
            for t, frame in analysis.savings.groupby("topology", sort=False)
        )
        lines.append(
            f"- **Hybrid deterministic token savings:** {_num(analysis.overall_savings_pct, 1)}% "
            f"fewer tokens than llm routing ({per_topology})."
        )
    else:
        lines.append(
            "- **Hybrid deterministic token savings:** not available "
            "(no llm/deterministic pairs)."
        )

    lines += [
        "",
        "## Statistical significance",
        "",
        f"Significance at α = {ALPHA} uses Holm-adjusted p-values within each test family. "
        "Groups with fewer than 2 runs are reported as *insufficient samples*; groups whose values "
        "are all identical as *no variance* (no test is defined).",
        "",
        "### Kruskal-Wallis H across topologies (llm routing)",
        "",
    ]
    lines += _table(
        ["Domain", "Metric", "H", "p", "p (Holm)", "ε²", "Significant"],
        [
            [r.domain, r.metric, _num(r.statistic), _p(r.p_value), _p(r.p_adjusted),
             _num(r.effect_size, 3), _verdict(r)]
            for r in analysis.kruskal
        ],
    )
    lines += [
        "",
        "### Mann-Whitney U: llm vs. deterministic routing",
        "",
        "Rank-biserial *r* > 0 means llm routing yields higher values.",
        "",
    ]
    lines += _table(
        ["Domain", "Topology", "Metric", "n (llm/det)", "U", "p", "p (Holm)", "r", "Significant"],
        [
            [
                r.domain, r.family.split(":", 1)[1], r.metric, "/".join(map(str, r.n_per_group)),
                _num(r.statistic, 1), _p(r.p_value), _p(r.p_adjusted), _num(r.effect_size, 3),
                _verdict(r),
            ]
            for r in analysis.mannwhitney
        ],
    )

    lines += ["", "## Figures", ""]
    for key, path in figures.items():
        lines += [f"![{FIGURE_CAPTIONS[key]}]({path.name})", "", f"*{FIGURE_CAPTIONS[key]}* — "
                  f"[PNG]({path.name}) · [PDF]({path.with_suffix('.pdf').name})", ""]
    lines += [
        "## LaTeX tables",
        "",
        *(f"- [`{p.name}`]({p.name})" for p in tables.values()),
        "- Raw per-group statistics (mean, SD, median, 95% CI): "
        "[`group_statistics.csv`](group_statistics.csv)",
        "",
        "## Method notes",
        "",
        "- 95% confidence intervals: Student's t, `mean ± t(0.975, n−1) · SD / √n`.",
        "- Kruskal-Wallis effect size: ε² = H / (n − 1). "
        "Mann-Whitney effect size: rank-biserial r = 2U / (n₁n₂) − 1.",
        "- Cross-domain rankings average per-domain means, so each domain weighs equally.",
        "",
    ]
    return "\n".join(lines)


def _n_range(analysis: AnalysisResult) -> str:
    if analysis.groups.empty:
        return "–"
    low, high = int(analysis.groups["n"].min()), int(analysis.groups["n"].max())
    return str(low) if low == high else f"{low}–{high}"


__all__ = ["FIGURES", "AnalysisArtifacts", "NoDataError", "render_report", "run_analysis"]
