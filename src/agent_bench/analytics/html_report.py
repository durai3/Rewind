"""Single-file executive HTML report: KPIs, embedded figures, comparison table, recommendation.

The output has no external dependencies (figures are base64 ``data:`` URIs, styles
are inline, fonts are the system stack), so it opens offline and prints to PDF
via the browser's print dialog (``@media print`` rules keep cards and figures whole).

Numbers come from ``stats.analyze_db``; figures are the PNGs ``plots.generate_figures``
writes, matched by their ``FIGURES`` file names. Missing figures are skipped.
"""

from __future__ import annotations

import base64
import math
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any

import pandas as pd

from agent_bench.analytics.plots import DOMAIN_COLORS, FIGURES, combo_label
from agent_bench.analytics.report import FIGURE_CAPTIONS, NoDataError
from agent_bench.analytics.stats import (
    DOMAIN_ORDER,
    TOPOLOGY_ORDER,
    AnalysisResult,
    analyze_db,
    domain_balanced,
    overall_hybrid_savings,
)

ROUTING_ORDER = ("llm", "deterministic")

# (key, title, domain-balanced metric, ascending, tie-break metric, tie-break ascending, rationale)
PRIORITIES = (
    ("cost", "Cost-First", "total_tokens_mean", True, "accuracy_score_mean", False,
     "Lowest mean token spend per run"),
    ("speed", "Speed-First", "duration_ms_mean", True, "accuracy_score_mean", False,
     "Lowest mean end-to-end latency"),
    ("accuracy", "Accuracy-First", "accuracy_score_mean", False, "total_tokens_mean", True,
     "Highest mean accuracy score"),
)


def generate_executive_html_report(
    db_path: str | Path,
    figures_dir: str | Path,
    output_html: str | Path,
    *,
    sweep_id: str | None = None,
) -> Path:
    analysis = analyze_db(db_path, sweep_id=sweep_id)
    if analysis.n_runs == 0:
        raise NoDataError(f"no successful benchmark runs in {db_path}")
    out = Path(output_html)
    out.parent.mkdir(parents=True, exist_ok=True)
    figures = embed_figures(figures_dir)
    out.write_text(render_html(analysis, figures, db_path=db_path), encoding="utf-8")
    return out


def embed_figures(figures_dir: str | Path) -> dict[str, str]:
    """``{"fig1": "data:image/png;base64,...", ...}`` for each PNG present in ``figures_dir``."""
    directory = Path(figures_dir)
    embedded = {}
    for key, stem in FIGURES.items():
        png = directory / f"{stem}.png"
        if not png.is_file():
            # tolerate renamed exports such as fig1_custom.png
            png = next(iter(sorted(directory.glob(f"{key}_*.png"))), png)
        if png.is_file():
            embedded[key] = "data:image/png;base64," + base64.b64encode(png.read_bytes()).decode()
    return embedded


def recommendations(analysis: AnalysisResult) -> dict[str, dict[str, Any]]:
    """Domain-balanced pick per workload priority (cost/speed/accuracy).

    The cost pick uses the same ordering as ``stats.cheapest_topology``.
    """
    balanced = domain_balanced(analysis.groups)
    picks: dict[str, dict[str, Any]] = {}
    if balanced.empty:
        return picks
    for key, title, metric, ascending, tie, tie_ascending, rationale in PRIORITIES:
        valid = balanced.dropna(subset=[metric])
        if valid.empty:
            continue
        best = valid.sort_values([metric, tie], ascending=[ascending, tie_ascending]).iloc[0]
        picks[key] = {
            "title": title,
            "rationale": rationale,
            "metric": metric,
            "topology": best["topology"],
            "routing_mode": best["routing_mode"],
            "label": combo_label(best["topology"], best["routing_mode"]),
            "accuracy": _float(best["accuracy_score_mean"]),
            "tokens": _float(best["total_tokens_mean"]),
            "latency": _float(best["duration_ms_mean"]),
            "domains": int(best["domains"]),
            "n": int(best["n"]),
        }
    return picks


# -- rendering ----------------------------------------------------------------- #


def render_html(analysis: AnalysisResult, figures: dict[str, str], *, db_path: str | Path) -> str:
    generated = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    providers = ", ".join(analysis.providers) or "–"
    models = ", ".join(analysis.models) or "–"
    body = [
        '<header class="masthead">',
        '<p class="eyebrow">agent_bench · Executive Benchmark Report</p>',
        "<h1>Multi-Agent Topology Benchmark</h1>",
        f'<p class="meta">Generated {escape(generated)} from <code>{escape(str(db_path))}</code>'
        f" · providers: {escape(providers)} · models: {escape(models)}</p>",
        "</header>",
    ]
    if analysis.providers == ["mock"]:
        body.append(
            '<div class="notice"><strong>Synthetic data.</strong> Every run used the scripted '
            "mock provider: these results validate the pipeline and topology mechanics, not "
            "model capability.</div>"
        )
    body += _kpis(analysis)
    body += _recommendation(analysis)
    body += _figures(figures)
    body += _comparison_table(analysis)
    body.append(
        '<footer><p>Means are per (domain, topology, routing) over successful runs. '
        "Recommendations rank domain-balanced means, so each domain weighs equally. "
        "Significance tests and confidence intervals are in "
        "<code>statistical_report.md</code>.</p></footer>"
    )
    return (
        "<!doctype html>\n"
        '<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "<title>Executive Benchmark Report</title>\n"
        f"<style>{_CSS}</style>\n</head>\n<body>\n<main>\n"
        + "\n".join(body)
        + "\n</main>\n</body>\n</html>\n"
    )


def _kpis(analysis: AnalysisResult) -> list[str]:
    failed = f"{analysis.failed_runs} failed run(s) excluded" if analysis.failed_runs else (
        "no failed runs"
    )
    best_rows = []
    for row in _sorted(analysis.best_per_domain, ("domain",)).itertuples():
        best_rows.append(
            f'<li><span class="dot" style="background:{_domain_color(row.domain)}"></span>'
            f'<span class="best-domain">{escape(str(row.domain))}</span>'
            f'<span class="best-topology">{escape(combo_label(row.topology, row.routing_mode))}'
            f'</span><span class="best-score">{_num(row.accuracy_score_mean, 3)} acc</span></li>'
        )
    savings = analysis.overall_savings_pct
    if savings is None:
        savings_value, savings_detail = "–", "no llm/deterministic pairs to compare"
    else:
        savings_value = f"{_num(savings, 1)}%"
        savings_detail = "fewer tokens than llm routing · " + ", ".join(
            f"{escape(str(t))} {_num(overall_hybrid_savings(frame), 1)}%"
            for t, frame in analysis.savings.groupby("topology", sort=False)
        )
    return [
        '<section class="kpis" aria-label="Key performance indicators">',
        '<div class="kpi"><p class="kpi-label">Total Runs</p>'
        f'<p class="kpi-value">{analysis.n_runs:,}</p>'
        f'<p class="kpi-detail">{len(analysis.groups)} configurations · {escape(failed)}</p></div>',
        '<div class="kpi kpi-wide"><p class="kpi-label">Best Topology per Domain</p>'
        f'<ul class="best-list">{"".join(best_rows)}</ul>'
        '<p class="kpi-detail">highest mean accuracy; ties go to fewer tokens</p></div>',
        '<div class="kpi"><p class="kpi-label">Hybrid Deterministic Token Savings</p>'
        f'<p class="kpi-value">{savings_value}</p>'
        f'<p class="kpi-detail">{savings_detail}</p></div>',
        "</section>",
    ]


def _recommendation(analysis: AnalysisResult) -> list[str]:
    picks = recommendations(analysis)
    if not picks:
        return []
    cards = []
    for key in ("cost", "speed", "accuracy"):
        pick = picks.get(key)
        if pick is None:
            continue
        stats = (
            ("accuracy_score_mean", "Accuracy", _num(pick["accuracy"], 3)),
            ("total_tokens_mean", "Tokens", _num(pick["tokens"], 0)),
            ("duration_ms_mean", "Latency", f"{_num(pick['latency'], 0)} ms"),
        )
        rows = "".join(
            f'<div class="{"lead" if metric == pick["metric"] else ""}">'
            f"<dt>{label}</dt><dd>{value}</dd></div>"
            for metric, label, value in stats
        )
        cards.append(
            f'<div class="rec rec-{key}"><p class="rec-title">{pick["title"]}</p>'
            f'<p class="rec-pick">{escape(pick["label"])}</p>'
            f'<p class="rec-why">{pick["rationale"]} across {pick["domains"]} domain(s), '
            f'n = {pick["n"]}</p><dl>{rows}</dl></div>'
        )
    summary = "; ".join(
        f"<strong>{escape(picks[k]['label'])}</strong> for {picks[k]['title'].lower()} workloads"
        for k in ("cost", "speed", "accuracy")
        if k in picks
    )
    return [
        '<section class="callout" aria-labelledby="rec-heading">',
        '<h2 id="rec-heading">Architectural Recommendation</h2>',
        f"<p>Deploy {summary}.</p>",
        f'<div class="recs">{"".join(cards)}</div>',
        "</section>",
    ]


def _figures(figures: dict[str, str]) -> list[str]:
    if not figures:
        return [
            "<section><h2>Figures</h2>",
            '<p class="muted">No figures found. Run the analyzer first to generate '
            "fig1–fig4.</p></section>",
        ]
    parts = ['<section aria-labelledby="fig-heading"><h2 id="fig-heading">Figures</h2>']
    for number, (key, uri) in enumerate(figures.items(), start=1):
        caption = escape(FIGURE_CAPTIONS.get(key, key))
        parts.append(
            f'<figure id="{key}"><img src="{uri}" alt="{caption}">'
            f"<figcaption><strong>Figure {number}.</strong> {caption}</figcaption></figure>"
        )
    missing = [k for k in FIGURES if k not in figures]
    if missing:
        parts.append(f'<p class="muted">Not found: {", ".join(missing)}.</p>')
    parts.append("</section>")
    return parts


def _comparison_table(analysis: AnalysisResult) -> list[str]:
    best = {
        (r.domain, r.topology, r.routing_mode) for r in analysis.best_per_domain.itertuples()
    }
    rows = []
    for row in _sorted(analysis.groups, ("domain", "topology", "routing_mode")).itertuples():
        is_best = (row.domain, row.topology, row.routing_mode) in best
        badge = ' <span class="badge">best</span>' if is_best else ""
        rows.append(
            f'<tr class="{"best" if is_best else ""}">'
            f'<td><span class="dot" style="background:{_domain_color(row.domain)}"></span>'
            f"{escape(str(row.domain))}</td>"
            f"<td>{escape(str(row.topology))}{badge}</td>"
            f"<td>{escape(str(row.routing_mode))}</td>"
            f'<td class="num">{int(row.n)}</td>'
            f'<td class="num">{_num(row.accuracy_score_mean, 3)}</td>'
            f'<td class="num">{_num(row.total_tokens_mean, 0)}</td>'
            f'<td class="num">{_num(row.duration_ms_mean, 0)}</td>'
            f'<td class="num">{_num(row.total_hops_mean, 1)}</td></tr>'
        )
    return [
        '<section aria-labelledby="table-heading">',
        '<h2 id="table-heading">Configuration Comparison</h2>',
        '<p class="muted">Mean per (domain, topology, routing mode). '
        "Highlighted rows are each domain's best configuration.</p>",
        '<div class="table-wrap"><table>',
        "<thead><tr><th>Domain</th><th>Topology</th><th>Routing</th>"
        '<th class="num">n</th><th class="num">Accuracy</th><th class="num">Tokens</th>'
        '<th class="num">Latency (ms)</th><th class="num">Hops</th></tr></thead>',
        f"<tbody>{''.join(rows)}</tbody>",
        "</table></div>",
        "</section>",
    ]


# -- helpers ------------------------------------------------------------------- #


def _sorted(frame: pd.DataFrame, keys: tuple[str, ...]) -> pd.DataFrame:
    """Rows in the canonical domain/topology/routing order; unknown values sort last."""
    if frame.empty:
        return frame
    orders = {"domain": DOMAIN_ORDER, "topology": TOPOLOGY_ORDER, "routing_mode": ROUTING_ORDER}

    def rank(column: pd.Series) -> pd.Series:
        order = orders.get(str(column.name), ())
        extra = sorted(set(column.dropna().astype(str)) - set(order))
        return pd.Series(
            pd.Categorical(column, categories=[*order, *extra], ordered=True), index=column.index
        )

    return frame.sort_values(list(keys), key=rank)


def _domain_color(domain: object) -> str:
    return DOMAIN_COLORS.get(str(domain), "#999999")


def _float(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)


def _num(value: float | None, digits: int = 2) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "–"
    return f"{value:,.{digits}f}"


_CSS = """
:root {
  color-scheme: light;
  --ink: #1b1f24; --ink-2: #4a5360; --ink-3: #6b7480;
  --paper: #ffffff; --panel: #f5f7fa; --rule: #dde2e8;
  --accent: #0072B2; --accent-soft: #e6f1f8;
  --cost: #009E73; --speed: #E69F00; --accuracy: #0072B2;
  --warn-bg: #fff6e0; --warn-rule: #e6b84a;
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; background: var(--paper); color: var(--ink);
  font: 15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue",
    Arial, sans-serif;
}
main { max-width: 1080px; margin: 0 auto; padding: 32px 16px 48px; }
h1 { font-size: 28px; line-height: 1.2; margin: 4px 0 8px; letter-spacing: -0.01em; }
h2 { font-size: 19px; margin: 40px 0 12px; }
code { font: 13px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
.eyebrow { margin: 0; font-size: 12px; font-weight: 600; letter-spacing: 0.08em;
  text-transform: uppercase; color: var(--accent); }
.meta, .muted { color: var(--ink-3); font-size: 13px; margin: 0; }
.masthead { border-bottom: 2px solid var(--ink); padding-bottom: 16px; margin-bottom: 24px; }
.notice { background: var(--warn-bg); border-left: 4px solid var(--warn-rule);
  padding: 10px 14px; margin: 0 0 24px; font-size: 14px; }

.kpis { display: grid; grid-template-columns: 1fr 1.6fr 1fr; gap: 16px; }
.kpi { background: var(--panel); border: 1px solid var(--rule); border-radius: 8px;
  padding: 16px 18px; }
.kpi-label { margin: 0 0 6px; font-size: 12px; font-weight: 600; letter-spacing: 0.04em;
  text-transform: uppercase; color: var(--ink-2); }
.kpi-value { margin: 0; font-size: 36px; font-weight: 700; line-height: 1.1;
  font-variant-numeric: tabular-nums; }
.kpi-detail { margin: 8px 0 0; font-size: 12px; color: var(--ink-3); }
.best-list { list-style: none; margin: 0; padding: 0; }
.best-list li { display: grid; grid-template-columns: 14px 1fr auto auto; gap: 8px;
  align-items: center; padding: 4px 0; border-bottom: 1px solid var(--rule); }
.best-list li:last-child { border-bottom: 0; }
.best-domain { color: var(--ink-2); text-transform: capitalize; }
.best-topology { font-weight: 700; }
.best-score { color: var(--ink-3); font-size: 12px; font-variant-numeric: tabular-nums;
  min-width: 64px; text-align: right; }
.dot { display: inline-block; width: 10px; height: 10px; border-radius: 50%;
  margin-right: 6px; vertical-align: baseline; }
.best-list .dot { margin: 0; }

.callout { margin-top: 32px; border: 1px solid var(--accent); border-left-width: 6px;
  border-radius: 8px; background: var(--accent-soft); padding: 4px 20px 20px; }
.callout h2 { margin-top: 16px; }
.recs { display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; margin-top: 12px; }
.rec { background: var(--paper); border-radius: 6px; border-top: 4px solid var(--ink-3);
  padding: 12px 14px; }
.rec-cost { border-top-color: var(--cost); }
.rec-speed { border-top-color: var(--speed); }
.rec-accuracy { border-top-color: var(--accuracy); }
.rec-title { margin: 0; font-size: 12px; font-weight: 700; letter-spacing: 0.06em;
  text-transform: uppercase; color: var(--ink-2); }
.rec-pick { margin: 4px 0 2px; font-size: 22px; font-weight: 700; }
.rec-why { margin: 0 0 10px; font-size: 12px; color: var(--ink-3); }
.rec dl { margin: 0; display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
.rec dl div { padding: 4px 6px; border-radius: 4px; }
.rec dl div.lead { background: var(--panel); outline: 1px solid var(--rule); }
.rec dt { font-size: 11px; color: var(--ink-3); }
.rec dd { margin: 0; font-weight: 600; font-variant-numeric: tabular-nums; }

figure { margin: 0 0 24px; border: 1px solid var(--rule); border-radius: 8px;
  padding: 12px; background: #fff; }
figure img { display: block; width: 100%; height: auto; }
figcaption { margin-top: 8px; font-size: 13px; color: var(--ink-2); }

.table-wrap { overflow-x: auto; border: 1px solid var(--rule); border-radius: 8px; }
table { width: 100%; border-collapse: collapse; font-size: 13px; }
th, td { padding: 7px 10px; text-align: left; border-bottom: 1px solid var(--rule);
  white-space: nowrap; }
thead th { background: var(--panel); font-size: 12px; font-weight: 600; color: var(--ink-2); }
tbody tr:nth-child(even) { background: #fafbfc; }
tbody tr.best { background: var(--accent-soft); font-weight: 600; }
.num { text-align: right; font-variant-numeric: tabular-nums; }
.badge { display: inline-block; margin-left: 6px; padding: 0 6px; border-radius: 9px;
  background: var(--accent); color: #fff; font-size: 10px; font-weight: 700;
  letter-spacing: 0.04em; text-transform: uppercase; vertical-align: 1px; }
footer { margin-top: 40px; padding-top: 12px; border-top: 1px solid var(--rule);
  font-size: 12px; color: var(--ink-3); }

@media (max-width: 760px) {
  .kpis, .recs { grid-template-columns: 1fr; }
  h1 { font-size: 23px; }
  .kpi-value { font-size: 30px; }
}

@media print {
  @page { size: A4; margin: 14mm; }
  * { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  body { font-size: 10.5pt; }
  main { max-width: none; padding: 0; }
  .kpis { grid-template-columns: 1fr 1.6fr 1fr; }
  .recs { grid-template-columns: repeat(3, 1fr); }
  .kpi, .callout, .rec, figure, tr { break-inside: avoid; page-break-inside: avoid; }
  h2 { break-after: avoid; page-break-after: avoid; }
  figure img { max-height: 120mm; object-fit: contain; }
  .table-wrap { overflow: visible; border: 0; }
  thead { display: table-header-group; }
  th, td { white-space: normal; }
}
"""


__all__ = ["embed_figures", "generate_executive_html_report", "recommendations", "render_html"]
