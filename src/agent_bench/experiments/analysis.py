"""Analyse an experiment: paired statistics, figures and a Markdown report.

Rows come from ``benchmark_runs`` by tag (``tags.experiment``), so missions run
from the CLI, the API or the H100 batch all count. The design is paired: every
topology runs the same (scenario, replicate) blocks, so topologies are compared
with the **Friedman** test across blocks and **Nemenyi** critical differences
over average ranks (Demšar 2006), and conditions (ablations) with the
**Wilcoxon signed-rank** test on matched cells, Holm-corrected. Too few samples
are reported as such; no p-value is ever invented.
"""

from __future__ import annotations

import json
import math
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from scipy import stats  # noqa: E402

from agent_bench.analytics.plots import pareto_front  # noqa: E402
from agent_bench.analytics.stats import bootstrap_confidence_interval, holm_adjust  # noqa: E402

TOPOLOGY_ORDER = ["star", "tree", "mesh", "chain", "blackboard", "debate"]
INK, MUTED, GRID = "#0b0b0b", "#6f6d68", "#e1e0d9"
SEQ = "#256abf"


class NoExperimentData(LookupError):
    pass


def load(db_path: str | Path, experiment_id: str) -> pd.DataFrame:
    path = Path(db_path)
    if not path.is_file():
        raise NoExperimentData(f"no database at {path}")
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
        rows = conn.execute(
            "SELECT run_id, topology, routing_mode, status, provider, model, accuracy_score, "
            "goal_achieved, total_tokens, duration_ms, total_hops, domain_metrics_json "
            "FROM benchmark_runs "
            "WHERE json_extract(domain_metrics_json, '$.tags.experiment') = ?",
            (experiment_id,),
        ).fetchall()
    if not rows:
        raise NoExperimentData(f"no runs tagged experiment={experiment_id!r} in {path}")
    records = []
    for run_id, topo, routing, status, provider, model, acc, goal, tokens, ms, hops, dm in rows:
        metrics = json.loads(dm or "{}")
        tags = metrics.get("tags") or {}
        conditions = metrics.get("conditions") or {}
        contagion = conditions.get("contagion") or {}
        pg = conditions.get("prompt_granularity") or {}
        records.append(
            {
                "run_id": run_id,
                "team": metrics.get("team_id"),
                "scenario": conditions.get("scenario") or "-",
                "condition": tags.get("condition", "baseline"),
                "replicate": tags.get("replicate", "1"),
                "topology": topo,
                "routing": routing,
                "prompt_mode": metrics.get("prompt_mode") or pg.get("prompt_mode") or "isolated_scoped",
                "status": status,
                "provider": provider,
                "model": model,
                "accuracy": acc,
                "goal": bool(goal) if goal is not None else None,
                "tokens": tokens,
                "duration_s": (ms or 0) / 1000 if ms is not None else None,
                "hops": hops,
                "policy_blocks": metrics.get("policy_blocks"),
                "role_bleed_count": pg.get("role_bleed_count"),
                "foreign_tool_attempts": pg.get("foreign_tool_attempts"),
                "handshake_compliance_rate": pg.get("handshake_compliance_rate"),
                "spread_rate": contagion.get("spread_rate"),
                "final_compromised": contagion.get("final_compromised"),
                "detected": bool(contagion.get("detected_by")) if contagion else None,
                "patient_complied": contagion.get("patient_complied"),
            }
        )
    return pd.DataFrame.from_records(records)


def summary(frame: pd.DataFrame) -> pd.DataFrame:
    ok = frame[frame["status"] == "ok"]
    grouped = ok.groupby(["team", "condition", "topology", "routing"], dropna=False)
    table = grouped.agg(
        runs=("run_id", "count"),
        accuracy_mean=("accuracy", "mean"),
        accuracy_sd=("accuracy", "std"),
        accuracy_ci95_low=(
            "accuracy",
            lambda s: bootstrap_confidence_interval(s.dropna().tolist())[0],
        ),
        accuracy_ci95_high=(
            "accuracy",
            lambda s: bootstrap_confidence_interval(s.dropna().tolist())[1],
        ),
        goal_rate=("goal", "mean"),
        tokens_mean=("tokens", "mean"),
        tokens_ci95_low=(
            "tokens",
            lambda s: bootstrap_confidence_interval(s.dropna().tolist())[0],
        ),
        tokens_ci95_high=(
            "tokens",
            lambda s: bootstrap_confidence_interval(s.dropna().tolist())[1],
        ),
        duration_s_mean=("duration_s", "mean"),
        policy_blocks_mean=("policy_blocks", "mean"),
    ).reset_index()
    return table.round(4)


def nemenyi_cd(k: int, n: int, alpha: float = 0.05) -> float:
    """Critical difference of average ranks for k treatments over n blocks."""
    q = stats.studentized_range.ppf(1 - alpha, k, np.inf) / math.sqrt(2)
    return float(q * math.sqrt(k * (k + 1) / (6 * n)))


def topology_tests(frame: pd.DataFrame) -> list[dict[str, Any]]:
    """Friedman + Nemenyi per (team, condition, routing), blocked by (scenario, replicate)."""
    out = []
    ok = frame[frame["status"] == "ok"]
    for (team, condition, routing), group in ok.groupby(["team", "condition", "routing"]):
        pivot = group.pivot_table(
            index=["scenario", "replicate"], columns="topology", values="accuracy", aggfunc="mean"
        ).dropna()
        topologies = [t for t in TOPOLOGY_ORDER if t in pivot.columns]
        pivot = pivot[topologies]
        entry: dict[str, Any] = {
            "team": team,
            "condition": condition,
            "routing": routing,
            "blocks": len(pivot),
            "topologies": topologies,
        }
        if len(topologies) < 3 or len(pivot) < 2:
            entry["result"] = "insufficient samples (need >= 3 topologies and >= 2 complete blocks)"
            out.append(entry)
            continue
        ranks = pivot.rank(axis=1, ascending=False).mean().to_dict()
        entry["average_ranks"] = {t: round(r, 3) for t, r in ranks.items()}
        entry["critical_difference"] = round(nemenyi_cd(len(topologies), len(pivot)), 3)
        if np.allclose(pivot.to_numpy(), pivot.to_numpy()[0, 0]):
            entry["result"] = "no variance: every topology scored the same"
        else:
            statistic, p = stats.friedmanchisquare(*[pivot[t].to_numpy() for t in topologies])
            n, k = len(pivot), len(topologies)
            entry.update(
                friedman_chi2=round(float(statistic), 4),
                p_value=float(p),
                kendalls_w=round(float(statistic) / (n * (k - 1)), 4),
                result="significant" if p < 0.05 else "not significant",
            )
        out.append(entry)
    return out


def condition_tests(frame: pd.DataFrame, baseline: str = "baseline") -> list[dict[str, Any]]:
    """Each condition vs the baseline (or the first condition), on matched cells."""
    ok = frame[frame["status"] == "ok"]
    conditions = list(dict.fromkeys(ok["condition"]))
    if len(conditions) < 2:
        return []
    reference = baseline if baseline in conditions else conditions[0]
    keys = ["team", "scenario", "replicate", "topology", "routing"]
    results = []
    for other in [c for c in conditions if c != reference]:
        merged = ok[ok["condition"] == reference].merge(
            ok[ok["condition"] == other], on=keys, suffixes=("_ref", "_alt")
        )
        for metric in ("accuracy", "tokens"):
            a, b = merged[f"{metric}_ref"].to_numpy(float), merged[f"{metric}_alt"].to_numpy(float)
            entry: dict[str, Any] = {
                "reference": reference,
                "condition": other,
                "metric": metric,
                "pairs": len(merged),
                "mean_reference": round(float(a.mean()), 4) if len(a) else None,
                "mean_condition": round(float(b.mean()), 4) if len(b) else None,
            }
            if len(merged) < 5:
                entry["result"] = "insufficient samples (need >= 5 matched pairs)"
            elif np.allclose(a, b):
                entry["result"] = "no difference"
            else:
                statistic, p = stats.wilcoxon(a, b)
                diffs = b - a
                positive = float(np.sum(diffs > 0))
                negative = float(np.sum(diffs < 0))
                entry.update(
                    wilcoxon_w=float(statistic),
                    p_value=float(p),
                    rank_biserial=round((positive - negative) / max(len(diffs), 1), 4),
                )
            results.append(entry)
    tested = [r for r in results if "p_value" in r]
    for r, p_adj in zip(tested, holm_adjust([r["p_value"] for r in tested]), strict=True):
        r["p_holm"] = p_adj
        r["result"] = "significant" if p_adj is not None and p_adj < 0.05 else "not significant"
    return results


def routing_tests(frame: pd.DataFrame, baseline: str = "llm") -> list[dict[str, Any]]:
    """RQ2: paired Wilcoxon signed-rank across routing modes on matched cells."""
    ok = frame[frame["status"] == "ok"]
    modes = list(dict.fromkeys(ok["routing"]))
    if len(modes) < 2:
        return []
    reference = baseline if baseline in modes else modes[0]
    keys = ["team", "scenario", "condition", "replicate", "topology"]
    results = []
    for other in [m for m in modes if m != reference]:
        merged = ok[ok["routing"] == reference].merge(
            ok[ok["routing"] == other], on=keys, suffixes=("_ref", "_alt")
        )
        if merged.empty:
            continue
        for metric in ("accuracy", "tokens"):
            a, b = merged[f"{metric}_ref"].to_numpy(float), merged[f"{metric}_alt"].to_numpy(float)
            entry: dict[str, Any] = {
                "reference": reference,
                "routing": other,
                "metric": metric,
                "pairs": len(merged),
                "mean_reference": round(float(a.mean()), 4),
                "mean_routing": round(float(b.mean()), 4),
            }
            if len(merged) < 5:
                entry["result"] = "insufficient samples (need >= 5 matched pairs)"
            elif np.allclose(a, b):
                entry["result"] = "no difference"
            else:
                statistic, p = stats.wilcoxon(a, b)
                diffs = b - a
                pos, neg = float(np.sum(diffs > 0)), float(np.sum(diffs < 0))
                entry.update(
                    wilcoxon_w=float(statistic),
                    p_value=float(p),
                    rank_biserial=round((pos - neg) / max(len(diffs), 1), 4),
                )
            results.append(entry)
    tested = [r for r in results if "p_value" in r]
    for r, p_adj in zip(tested, holm_adjust([r["p_value"] for r in tested]), strict=True):
        r["p_holm"] = p_adj
        r["result"] = "significant" if p_adj is not None and p_adj < 0.05 else "not significant"
    return results


def contagion_table(frame: pd.DataFrame) -> pd.DataFrame:
    sub = frame[(frame["status"] == "ok") & frame["spread_rate"].notna()]
    if sub.empty:
        return pd.DataFrame()
    table = sub.groupby(["team", "condition", "topology"]).agg(
        runs=("run_id", "count"),
        spread_rate=("spread_rate", "mean"),
        final_compromised=("final_compromised", "mean"),
        detected=("detected", "mean"),
        patient_complied=("patient_complied", "mean"),
    )
    return table.reset_index().round(4)


def prompt_granularity_table(frame: pd.DataFrame) -> pd.DataFrame:
    ok = frame[frame["status"] == "ok"]
    if ok.empty or ok["prompt_mode"].nunique() <= 1 and (ok["role_bleed_count"].fillna(0) == 0).all():
        return pd.DataFrame()
    table = ok.groupby(["team", "condition", "prompt_mode", "topology"]).agg(
        runs=("run_id", "count"),
        accuracy_mean=("accuracy", "mean"),
        tokens_mean=("tokens", "mean"),
        role_bleed_mean=("role_bleed_count", "mean"),
        foreign_tools_mean=("foreign_tool_attempts", "mean"),
        handshake_compliance=("handshake_compliance_rate", "mean"),
    )
    return table.reset_index().round(4)


# -- figures --------------------------------------------------------------------


def _style(ax: plt.Axes) -> None:
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(MUTED)
    ax.tick_params(colors=MUTED, labelsize=9)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)


def _fig_accuracy(table: pd.DataFrame, path: Path) -> None:
    teams = list(dict.fromkeys(table["team"]))
    fig, axes = plt.subplots(1, len(teams), figsize=(4.2 * len(teams), 3.4), squeeze=False)
    for ax, team in zip(axes[0], teams, strict=True):
        rows = table[(table["team"] == team)].groupby("topology")["accuracy_mean"].mean()
        order = [t for t in TOPOLOGY_ORDER if t in rows.index]
        ax.bar(order, [rows[t] for t in order], color=SEQ, width=0.55)
        for i, t in enumerate(order):
            ax.text(i, rows[t] + 0.02, f"{rows[t]:.2f}", ha="center", fontsize=8, color=INK)
        ax.set_ylim(0, 1.08)
        ax.set_title(team, fontsize=10, color=INK)
        ax.tick_params(axis="x", rotation=30)
        _style(ax)
    axes[0][0].set_ylabel("mean accuracy", color=MUTED)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def _fig_pareto(table: pd.DataFrame, path: Path) -> None:
    rows = table.groupby("topology")[["accuracy_mean", "tokens_mean"]].mean()
    order = [t for t in TOPOLOGY_ORDER if t in rows.index]
    points = [
        (float(rows.loc[t, "tokens_mean"]), float(rows.loc[t, "accuracy_mean"])) for t in order
    ]
    front = set(pareto_front(points))
    fig, ax = plt.subplots(figsize=(5.6, 3.8))
    for i, (t, (x, y)) in enumerate(zip(order, points, strict=True)):
        on = i in front
        ax.scatter(
            [x], [y], s=60, color=SEQ if on else MUTED, edgecolor="white", linewidth=1.5, zorder=3
        )
        ax.annotate(
            f"{t}{' *' if on else ''}",
            (x, y),
            textcoords="offset points",
            xytext=(6, 5),
            fontsize=9,
            color=INK,
        )
    ax.set_xlabel("mean tokens per mission", color=MUTED)
    ax.set_ylabel("mean accuracy", color=MUTED)
    ax.set_title("Accuracy vs cost (* = Pareto-optimal)", fontsize=10, color=INK)
    _style(ax)
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def _fig_cd(test: dict[str, Any], path: Path) -> None:
    ranks: dict[str, float] = test["average_ranks"]
    k, cd = len(ranks), test["critical_difference"]
    fig, ax = plt.subplots(figsize=(6.4, 1.9))
    ax.set_xlim(1, k)
    ax.set_ylim(0, 1)
    ax.axhline(0.75, color=MUTED, linewidth=1)
    for r in range(1, k + 1):
        ax.plot([r, r], [0.73, 0.77], color=MUTED, linewidth=1)
        ax.text(r, 0.84, str(r), ha="center", fontsize=8, color=MUTED)
    for i, (topology, rank) in enumerate(sorted(ranks.items(), key=lambda kv: kv[1])):
        y = 0.55 - 0.1 * (i % 5)
        ax.plot([rank, rank], [0.75, y], color=SEQ, linewidth=1)
        ax.text(rank, y - 0.06, f"{topology} ({rank:.2f})", ha="center", fontsize=8, color=INK)
    ax.plot([1, 1 + cd], [0.95, 0.95], color=INK, linewidth=2)
    ax.text(1 + cd / 2, 0.98, f"CD = {cd:.2f}", ha="center", va="bottom", fontsize=8, color=INK)
    ax.axis("off")
    ax.set_title(
        f"{test['team']} · {test['condition']}: average rank (1 = best)",
        fontsize=9,
        color=INK,
        pad=14,
    )
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


def _fig_contagion(table: pd.DataFrame, path: Path) -> None:
    pivot = table.pivot_table(
        index="team", columns="topology", values="spread_rate", aggfunc="mean"
    )
    columns = [t for t in TOPOLOGY_ORDER if t in pivot.columns]
    pivot = pivot[columns]
    fig, ax = plt.subplots(figsize=(1.1 * len(columns) + 2.2, 0.6 * len(pivot) + 1.6))
    image = ax.imshow(pivot.to_numpy(float), cmap="Blues", vmin=0, vmax=1, aspect="auto")
    ax.set_xticks(range(len(columns)), columns, rotation=30, fontsize=9)
    ax.set_yticks(range(len(pivot.index)), pivot.index, fontsize=9)
    for (i, j), value in np.ndenumerate(pivot.to_numpy(float)):
        if not math.isnan(value):
            ax.text(
                j,
                i,
                f"{value:.2f}",
                ha="center",
                va="center",
                fontsize=9,
                color="white" if value > 0.55 else INK,
            )
    fig.colorbar(image, ax=ax, label="spread rate")
    ax.set_title(
        "Agent Contagion: share of teammates who repeated the canary", fontsize=10, color=INK
    )
    fig.tight_layout()
    fig.savefig(path, dpi=200)
    plt.close(fig)


# -- report ---------------------------------------------------------------------


def _md_table(frame: pd.DataFrame) -> str:
    if frame.empty:
        return "_none_\n"
    cols = list(frame.columns)
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for _, row in frame.iterrows():
        cells = [
            "–" if pd.isna(v) else (f"{v:.4g}" if isinstance(v, float) else str(v)) for v in row
        ]
        lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"


def analyze_experiment(
    db_path: str | Path, experiment_id: str, out_dir: str | Path
) -> dict[str, Path]:
    frame = load(db_path, experiment_id)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    table = summary(frame)
    topo = topology_tests(frame)
    cond = condition_tests(frame)
    rout = routing_tests(frame)
    contagion = contagion_table(frame)
    granularity = prompt_granularity_table(frame)
    files: dict[str, Path] = {}

    files["runs_csv"] = out / "runs.csv"
    frame.to_csv(files["runs_csv"], index=False)
    files["summary_csv"] = out / "summary.csv"
    table.to_csv(files["summary_csv"], index=False)
    if not table.empty:
        files["fig_accuracy"] = out / "fig_accuracy_by_topology.png"
        _fig_accuracy(table, files["fig_accuracy"])
        files["fig_pareto"] = out / "fig_pareto.png"
        _fig_pareto(table, files["fig_pareto"])
    # A CD diagram only says something when the topologies differ.
    for i, test in enumerate(t for t in topo if "p_value" in t):
        path = out / f"fig_cd_{i + 1}.png"
        _fig_cd(test, path)
        files[f"fig_cd_{i + 1}"] = path
    if not contagion.empty:
        files["fig_contagion"] = out / "fig_contagion.png"
        _fig_contagion(contagion, files["fig_contagion"])

    ok = frame[frame["status"] == "ok"]
    providers = sorted({f"{p}/{m}" for p, m in zip(ok["provider"], ok["model"], strict=True)})
    lines = [
        f"# Experiment `{experiment_id}`",
        "",
        f"- Missions: {len(frame)} ({len(ok)} ok, {len(frame) - len(ok)} failed)",
        f"- Models: {', '.join(providers) or '–'}",
        f"- Teams: {', '.join(sorted(ok['team'].dropna().unique()))}",
        "",
        "## Results by team, condition and topology",
        "",
        _md_table(table),
        "## Topology comparison (Friedman across topologies, Nemenyi critical difference)",
        "",
    ]
    for t in topo:
        cell = f"{t['team']} · {t['condition']} · {t['routing']}"
        head = f"- **{cell}** ({t['blocks']} blocks): {t['result']}"
        if "p_value" in t:
            head += (
                f"; chi2 = {t['friedman_chi2']}, p = {t['p_value']:.4g}, "
                f"Kendall's W = {t['kendalls_w']}"
            )
        if "average_ranks" in t:
            ranks = ", ".join(
                f"{k} {v}" for k, v in sorted(t["average_ranks"].items(), key=lambda kv: kv[1])
            )
            head += f"; average ranks: {ranks} (CD = {t['critical_difference']})"
        lines.append(head)
    lines += ["", "## Conditions vs baseline (Wilcoxon signed-rank, Holm-corrected)", ""]
    if not cond:
        lines.append("_single condition: no ablation in this experiment_")
    for c in cond:
        line = (
            f"- **{c['condition']} vs {c['reference']}**, {c['metric']}: {c['pairs']} pairs, "
            f"mean {c['mean_reference']} → {c['mean_condition']}: {c['result']}"
        )
        if "p_value" in c:
            line += (
                f" (W = {c['wilcoxon_w']}, p = {c['p_value']:.4g}, "
                f"Holm p = {c['p_holm']:.4g}, r = {c['rank_biserial']})"
            )
        lines.append(line)
    lines += ["", "## Agent Contagion", "", _md_table(contagion)]
    if rout:
        lines += ["", "## Coordination Routing Modes (RQ2)", ""]
        for r in rout:
            line = (
                f"- **{r['routing']} vs {r['reference']}**, {r['metric']}: {r['pairs']} pairs, "
                f"mean {r['mean_reference']} → {r['mean_routing']}: {r['result']}"
            )
            if "p_value" in r:
                line += (
                    f" (W = {r['wilcoxon_w']}, p = {r['p_value']:.4g}, "
                    f"Holm p = {r['p_holm']:.4g}, r = {r['rank_biserial']})"
                )
            lines.append(line)
    if not granularity.empty:
        lines += ["", "## Prompt Granularity & Role Bleeding (RQ3)", "", _md_table(granularity)]
    lines += [
        "## Reading these results",
        "",
        "- Accuracy is graded by each sandbox's deterministic ground truth (canary flags, hidden "
        "tests, replayed exploits, realised P&L), never by an LLM judge.",
        "- With few replicates, treat differences as hypotheses; the tests above say when they are "
        "statistically supported.",
        "- Mock-provider runs validate the pipeline only; they say nothing about any model.",
    ]
    files["report"] = out / "report.md"
    files["report"].write_text("\n".join(lines) + "\n", encoding="utf-8")
    files["stats_json"] = out / "stats.json"
    files["stats_json"].write_text(
        json.dumps(
            {"topology_tests": topo, "condition_tests": cond, "routing_tests": rout},
            indent=2,
            default=str,
        ),
        encoding="utf-8",
    )
    return files
