"""Publication figures (300-DPI PNG + vector PDF) from an AnalysisResult.

Colors follow the Okabe-Ito colorblind-safe palette; deterministic routing is
also hatched so figures stay readable in greyscale print.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")  # headless: never look for a display server

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402

from agent_bench.analytics.stats import (  # noqa: E402
    DOMAIN_ORDER,
    TOPOLOGY_ORDER,
    AnalysisResult,
)

DPI = 300
OKABE_ITO = ["#0072B2", "#E69F00", "#009E73", "#D55E00", "#CC79A7", "#56B4E9", "#F0E442", "#000000"]
DOMAIN_COLORS = {"security": "#0072B2", "finance": "#009E73", "software": "#D55E00"}
ROUTING_COLORS = {"llm": "#56B4E9", "deterministic": "#E69F00", "decision": "#009E73"}
ROUTING_HATCH = {"llm": "", "deterministic": "//", "decision": ".."}
TOPOLOGY_COLORS = dict(zip(TOPOLOGY_ORDER, OKABE_ITO))

STYLE = {
    "font.family": "DejaVu Sans",
    "font.size": 9,
    "axes.titlesize": 10,
    "axes.labelsize": 9,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.grid": True,
    "axes.grid.axis": "y",
    "grid.alpha": 0.3,
    "grid.linewidth": 0.6,
    "legend.frameon": False,
    "legend.fontsize": 8,
    "xtick.labelsize": 8,
    "ytick.labelsize": 8,
    "savefig.dpi": DPI,
    "savefig.bbox": "tight",
    "pdf.fonttype": 42,  # embed TrueType so text stays editable in the PDF
}

FIGURES = {
    "fig1": "fig1_accuracy_by_topology",
    "fig2": "fig2_cost_vs_latency_pareto",
    "fig3": "fig3_hybrid_routing_savings",
    "fig4": "fig4_hops_distribution",
}


def combo_label(topology: str, routing_mode: str) -> str:
    if routing_mode == "deterministic":
        return f"{topology} (det)"
    if routing_mode == "decision":
        return f"{topology} (dec)"
    return topology


def generate_figures(analysis: AnalysisResult, out_dir: str | Path) -> dict[str, Path]:
    """Write all four figures; returns ``{"fig1": <png path>, ...}``."""
    if analysis.runs.empty:
        raise ValueError("no successful runs to plot")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    painters = {
        "fig1": _accuracy_by_topology,
        "fig2": _cost_vs_latency_pareto,
        "fig3": _hybrid_routing_savings,
        "fig4": _hops_distribution,
    }
    paths = {}
    with plt.rc_context(STYLE):
        for key, painter in painters.items():
            fig = painter(analysis)
            try:
                png = out / f"{FIGURES[key]}.png"
                fig.savefig(png)
                fig.savefig(png.with_suffix(".pdf"))
            finally:
                plt.close(fig)
            paths[key] = png
    return paths


# -- figures ------------------------------------------------------------------- #


def _accuracy_by_topology(analysis: AnalysisResult) -> plt.Figure:
    llm = analysis.groups[analysis.groups["routing_mode"] == "llm"]
    topologies = [t for t in TOPOLOGY_ORDER if t in set(llm["topology"])]
    domains = [d for d in DOMAIN_ORDER if d in set(llm["domain"])]
    fig, ax = plt.subplots(figsize=(7.0, 3.4), layout="constrained")
    width = 0.8 / max(len(domains), 1)
    x = np.arange(len(topologies))
    for i, domain in enumerate(domains):
        rows = llm[llm["domain"] == domain].set_index("topology").reindex(topologies)
        ax.bar(
            x + (i - (len(domains) - 1) / 2) * width,
            rows["accuracy_score_mean"].to_numpy(float),
            width * 0.92,
            yerr=rows["accuracy_score_std"].fillna(0).to_numpy(float),
            capsize=2.5,
            error_kw={"elinewidth": 0.8},
            color=DOMAIN_COLORS.get(domain, "#999999"),
            label=domain,
        )
    ax.set_xticks(x, topologies)
    ax.set_ylim(0, 1.12)
    ax.set_ylabel("Accuracy score (mean ± SD)")
    ax.set_title("Accuracy by topology (llm routing)")
    ax.legend(ncols=len(domains), loc="upper center", bbox_to_anchor=(0.5, 1.0))
    return fig


def pareto_front(points: Sequence[tuple[float, float]]) -> list[int]:
    """Indices of points not dominated on (x, y), both minimised; sorted by x."""
    order = sorted(range(len(points)), key=lambda i: (points[i][0], points[i][1]))
    front, best_y = [], float("inf")
    for i in order:
        if points[i][1] < best_y:
            front.append(i)
            best_y = points[i][1]
    return front


def label_clusters(
    points: Sequence[tuple[float, float]], *, x_tol: float = 0.06, y_tol: float = 0.06
) -> list[list[int]]:
    """Group points close enough (as a fraction of the axis span) for labels to collide."""
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    x_span = (max(xs) - min(xs)) or 1.0
    y_span = (max(ys) - min(ys)) or 1.0
    clusters: list[list[int]] = []
    for i, (x, y) in enumerate(points):
        for cluster in clusters:
            cx, cy = points[cluster[0]]
            if abs(x - cx) <= x_tol * x_span and abs(y - cy) <= y_tol * y_span:
                cluster.append(i)
                break
        else:
            clusters.append([i])
    return clusters


# Candidate label offsets (points, horizontal alignment), in order of preference.
_LABEL_SLOTS = (
    (5, 4, "left"),
    (5, -11, "left"),
    (-5, 4, "right"),
    (-5, -11, "right"),
    (0, 9, "center"),
    (0, -15, "center"),
)
_MARKER_RADIUS_PX = 9


def _place_labels(
    ax: plt.Axes,
    items: list[tuple[tuple[float, float], str, str]],
    points: Sequence[tuple[float, float]],
) -> None:
    """Annotate each point in the candidate slot with the fewest collisions
    (other labels, other markers, leaving the axes); ties keep slot order."""
    fig = ax.figure
    fig.canvas.draw()  # text extents need a renderer
    renderer = fig.canvas.get_renderer()  # type: ignore[attr-defined]
    frame = ax.get_window_extent(renderer)
    markers = [ax.transData.transform(p) for p in points]
    placed: list[Any] = []
    for (x, y), text, color in sorted(items, key=lambda item: item[0]):
        own = ax.transData.transform((x, y))
        best: tuple[int, Any, Any] | None = None
        for dx, dy, align in _LABEL_SLOTS:
            note = ax.annotate(
                text,
                (x, y),
                xytext=(dx, dy),
                textcoords="offset points",
                fontsize=7,
                ha=align,
                color=color,
            )
            box = note.get_window_extent(renderer).expanded(1.04, 1.1)
            collisions = sum(box.overlaps(other) for other in placed)
            collisions += sum(
                _near_box(box, mx, my)
                for mx, my in markers
                if abs(mx - own[0]) + abs(my - own[1]) > 1  # skip the label's own marker
            )
            inside = frame.x0 <= box.x0 and box.x1 <= frame.x1 and frame.y0 <= box.y0
            inside = inside and box.y1 <= frame.y1
            score = collisions + (0 if inside else 2)
            if best is None or score < best[0]:
                if best is not None:
                    best[1].remove()
                best = (score, note, box)
            else:
                note.remove()
            if score == 0:
                break
        assert best is not None
        placed.append(best[2])


def _near_box(box: Any, mx: float, my: float) -> bool:
    r = _MARKER_RADIUS_PX
    return box.x0 - r <= mx <= box.x1 + r and box.y0 - r <= my <= box.y1 + r


def _cost_vs_latency_pareto(analysis: AnalysisResult) -> plt.Figure:
    groups = analysis.groups
    domains = [d for d in DOMAIN_ORDER if d in set(groups["domain"])]
    fig, axes = plt.subplots(
        1, len(domains), figsize=(3.6 * len(domains), 3.4), layout="constrained", squeeze=False
    )
    for ax, domain in zip(axes[0], domains):
        rows = groups[groups["domain"] == domain].reset_index(drop=True)
        points = list(
            zip(rows["total_tokens_mean"].astype(float), rows["duration_ms_mean"].astype(float))
        )
        front = pareto_front(points)
        for i, row in rows.iterrows():
            on_front = i in front
            ax.errorbar(
                row["total_tokens_mean"],
                row["duration_ms_mean"],
                xerr=_std(row["total_tokens_std"]),
                yerr=_std(row["duration_ms_std"]),
                fmt="o" if row["routing_mode"] == "llm" else "s",
                ms=6,
                color=TOPOLOGY_COLORS.get(row["topology"], "#999999"),
                mec="black" if on_front else "white",
                mew=1.0,
                elinewidth=0.7,
                capsize=2,
                zorder=3,
            )
        frontier = [points[i] for i in front]
        ax.plot(*zip(*frontier), color="black", lw=1, ls="--", drawstyle="steps-post", zorder=2)
        ax.set_title(domain)
        ax.set_xlabel("Mean total tokens")
        ax.grid(True, axis="both", alpha=0.3)
        ax.margins(x=0.15, y=0.15)
        labels = [combo_label(r.topology, r.routing_mode) for r in rows.itertuples()]
        topologies = rows["topology"].tolist()
        # Labels take their point's topology color, so each is matched to its marker;
        # clusters mixing topologies stay black.
        _place_labels(
            ax,
            [
                (
                    points[c[0]],
                    " / ".join(labels[i] for i in c),
                    TOPOLOGY_COLORS.get(topologies[c[0]], "black")
                    if len({topologies[i] for i in c}) == 1
                    else "black",
                )
                for c in label_clusters(points)
            ],
            points,
        )
    axes[0][0].set_ylabel("Mean latency (ms)")
    handles = [
        Line2D([], [], marker="o", ls="", color="grey", label="llm routing"),
        Line2D([], [], marker="s", ls="", color="grey", label="deterministic routing"),
        Line2D([], [], color="black", ls="--", label="Pareto frontier"),
    ]
    fig.legend(handles=handles, loc="outside lower center", ncols=3)
    fig.suptitle("Token cost vs. latency (Pareto frontier per domain)", fontsize=10)
    return fig


def _hybrid_routing_savings(analysis: AnalysisResult) -> plt.Figure:
    savings = analysis.savings
    fig, axes = plt.subplots(1, 2, figsize=(9.0, 3.6), layout="constrained")
    if savings.empty:
        for ax in axes:
            ax.text(
                0.5, 0.5, "no llm/deterministic pairs on star or tree",
                ha="center", transform=ax.transAxes,
            )
        return fig
    groups = analysis.groups.set_index(["domain", "topology", "routing_mode"])
    labels = [f"{r.domain}\n{r.topology}" for r in savings.itertuples()]
    x = np.arange(len(savings))
    width = 0.38
    # (metric, llm column, deterministic column, savings column, y label)
    panels = (
        ("total_tokens", "llm_tokens_mean", "deterministic_tokens_mean", "token_savings_pct",
         "Mean total tokens"),
        ("duration_ms", "llm_latency_mean", "deterministic_latency_mean", "latency_savings_pct",
         "Mean latency (ms)"),
    )
    for ax, (metric, llm_col, det_col, pct_col, ylabel) in zip(axes, panels):
        bars = ((-width / 2, "llm", llm_col), (width / 2, "deterministic", det_col))
        for offset, mode, column in bars:
            errors = [
                _std(groups.loc[(r.domain, r.topology, mode), f"{metric}_std"]) or 0.0
                for r in savings.itertuples()
            ]
            ax.bar(
                x + offset,
                savings[column].to_numpy(float),
                width,
                yerr=errors,
                capsize=2,
                error_kw={"elinewidth": 0.7},
                color=ROUTING_COLORS[mode],
                hatch=ROUTING_HATCH[mode],
                edgecolor="black",
                linewidth=0.4,
                label=mode,
            )
        tops = np.maximum(savings[llm_col].to_numpy(float), savings[det_col].to_numpy(float))
        for xi, top, pct in zip(x, tops, savings[pct_col]):
            if pct is not None and not pd.isna(pct):
                ax.annotate(
                    f"−{pct:.0f}%" if pct >= 0 else f"+{-pct:.0f}%",
                    (xi, top),
                    xytext=(0, 6),
                    textcoords="offset points",
                    ha="center",
                    fontsize=8,
                    fontweight="bold",
                )
        ax.set_xticks(x, labels)
        ax.set_ylabel(ylabel)
        ax.margins(y=0.15)
    axes[0].set_title("Token consumption")
    axes[1].set_title("Latency")
    handles, labels = axes[0].get_legend_handles_labels()
    fig.legend(handles, labels, loc="outside lower center", ncols=2)
    fig.suptitle(
        "Hybrid routing: llm vs. deterministic (labels: deterministic saving)", fontsize=10
    )
    return fig


def _hops_distribution(analysis: AnalysisResult) -> plt.Figure:
    runs = analysis.runs
    combos = [
        (t, m)
        for t in TOPOLOGY_ORDER
        for m in ("llm", "deterministic")
        if not runs[(runs["topology"] == t) & (runs["routing_mode"] == m)].empty
    ]
    data = [
        runs[(runs["topology"] == t) & (runs["routing_mode"] == m)]["total_hops"].to_numpy(float)
        for t, m in combos
    ]
    fig, ax = plt.subplots(figsize=(7.0, 3.4), layout="constrained")
    boxes = ax.boxplot(
        data,
        tick_labels=[combo_label(t, m) for t, m in combos],
        patch_artist=True,
        widths=0.55,
        medianprops={"color": "black", "linewidth": 1.2},
        flierprops={"marker": ""},
    )
    for patch, (_, mode) in zip(boxes["boxes"], combos):
        patch.set_facecolor(ROUTING_COLORS[mode])
        patch.set_hatch(ROUTING_HATCH[mode])
        patch.set_alpha(0.75)
    rng = np.random.default_rng(0)  # fixed seed: identical figures on every run
    for position, (topology, mode) in enumerate(combos, start=1):
        cell = runs[(runs["topology"] == topology) & (runs["routing_mode"] == mode)]
        for domain, members in cell.groupby("domain"):
            jitter = rng.uniform(-0.18, 0.18, len(members))
            ax.scatter(
                position + jitter,
                members["total_hops"].to_numpy(float),
                s=10,
                color=DOMAIN_COLORS.get(str(domain), "#999999"),
                edgecolor="white",
                linewidth=0.3,
                zorder=3,
            )
    ax.set_ylabel("Communication hops per run")
    ax.set_title("Communication hops by topology")
    ax.tick_params(axis="x", rotation=20)
    handles = [
        Line2D([], [], marker="o", ls="", color=c, label=d) for d, c in DOMAIN_COLORS.items()
    ]
    ax.legend(handles=handles, title="domain", loc="upper left", bbox_to_anchor=(1.01, 1.0))
    ax.margins(y=0.08)
    return fig


def _std(value: object) -> float | None:
    if value is None or pd.isna(value):
        return None
    return float(value)
