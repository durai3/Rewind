#!/usr/bin/env python3
"""Run the three thesis ablations and write ready-to-paste Markdown and LaTeX tables.

    python3 scripts/run_thesis_experiments.py --provider mock --iterations 2 \\
        --out reports/thesis_ablations/
    python3 scripts/run_thesis_experiments.py --provider ollama --model llama3.1:8b \\
        --iterations 5 --out reports/thesis_ablations/
    python3 scripts/run_thesis_experiments.py --experiments routing --domains finance

Experiments (``--experiments``, default all): ``skills`` (A, Skill Pack ROI),
``routing`` (B, Hybrid Routing ROI), ``memory`` (C, Operational Memory Uplift);
``A``, ``B`` and ``C`` are accepted too. Runs, arms, lessons and the suite's
results go to ``--db`` (default ``<out>/thesis_ablations.db``); the reports go to
``--out``: ``ablation_summary.md``, ``table_ablations.tex``, ``ablation_results.json``.

Mock runs validate the pipeline only; the reports flag them as such. Run
``scripts/preflight_real_run.py`` before a real-provider suite.
"""

from __future__ import annotations

import argparse
import asyncio
import shlex
import sys
from pathlib import Path
from typing import get_args

ROOT = Path(__file__).resolve().parents[1]

try:
    import agent_bench  # noqa: F401
except ModuleNotFoundError:  # running from a checkout without `pip install -e .`
    sys.path.insert(0, str(ROOT / "src"))

from agent_bench.config import ProviderName  # noqa: E402
from agent_bench.runner.ablation_suite import (  # noqa: E402
    CLOUD_PROVIDERS,
    EXPERIMENTS,
    OVERALL,
    ThesisAblationRunner,
    write_reports,
)
from agent_bench.runner.benchmark import DOMAINS, TOPOLOGIES, BenchmarkRecord  # noqa: E402

ALIASES = {"a": "skills", "b": "routing", "c": "memory"}


def _csv(choices: tuple[str, ...], aliases: dict[str, str] | None = None):
    def parse(value: str) -> list[str]:
        items = [item.strip() for item in value.split(",") if item.strip()]
        items = [(aliases or {}).get(item.lower(), item) for item in items]
        unknown = [item for item in items if item not in choices]
        if not items or unknown:
            raise argparse.ArgumentTypeError(
                f"invalid value(s) {unknown or [value]}; choose from {','.join(choices)}"
            )
        return list(dict.fromkeys(items))

    return parse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--provider", choices=get_args(ProviderName), default="mock")
    parser.add_argument("--model", default=None, help="override every profile's primary model")
    parser.add_argument("--iterations", type=int, default=2, help="runs per arm and cell")
    parser.add_argument("--out", default="reports/thesis_ablations")
    parser.add_argument(
        "--db", default=None, help="SQLite path (default <out>/thesis_ablations.db)"
    )
    parser.add_argument(
        "--experiments", type=_csv(EXPERIMENTS, ALIASES), default=list(EXPERIMENTS)
    )
    parser.add_argument("--domains", type=_csv(DOMAINS), default=list(DOMAINS))
    parser.add_argument(
        "--topologies",
        type=_csv(TOPOLOGIES),
        default=["star"],
        help="topologies for the skill and memory experiments",
    )
    parser.add_argument(
        "--routing-topologies",
        type=_csv(("star", "tree")),
        default=["star", "tree"],
        help="topologies for the hybrid routing experiment",
    )
    parser.add_argument("--config-dir", default="configs")
    parser.add_argument("--skills-dir", default="skills")
    parser.add_argument("--max-rounds", type=int, default=2)
    parser.add_argument("--memory-limit", type=int, default=5, help="lessons injected per agent")
    parser.add_argument("--mock-latency-ms", type=float, default=0.0)
    parser.add_argument("--quiet", action="store_true", help="do not print every run")
    return parser


def _print_record(quiet: bool, failures: list[BenchmarkRecord]):
    def show(experiment: str, arm: str, r: BenchmarkRecord) -> None:
        if r.status != "ok":
            failures.append(r)
        if quiet and r.status == "ok":
            return
        accuracy = "-" if r.accuracy_score is None else f"{r.accuracy_score:.2f}"
        detail = f" error={r.error}" if r.error else ""
        print(
            f"[{experiment}/{arm}] {r.domain}/{r.topology}/{r.routing_mode} #{r.iteration} "
            f"{r.status} accuracy={accuracy} tokens={r.total_tokens}{detail}",
            flush=True,
        )

    return show


def _fmt(value: float | None, spec: str) -> str:
    return "n/a" if value is None else format(value, spec)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.iterations < 1 or args.max_rounds < 1:
        parser.error("--iterations and --max-rounds must be >= 1")
    if args.provider in CLOUD_PROVIDERS and not args.model:
        parser.error(f"--provider {args.provider} needs --model (the profiles name Ollama models)")
    failures: list[BenchmarkRecord] = []
    out = Path(args.out)
    db = Path(args.db) if args.db else out / "thesis_ablations.db"
    try:
        runner = ThesisAblationRunner(
            domains=args.domains,
            topologies=args.topologies,
            routing_topologies=args.routing_topologies,
            iterations=args.iterations,
            provider=args.provider,
            model=args.model,
            db_path=db,
            config_dir=args.config_dir,
            skills_dir=args.skills_dir,
            max_rounds=args.max_rounds,
            mock_latency_ms=args.mock_latency_ms,
            memory_limit=args.memory_limit,
            on_record=_print_record(args.quiet, failures),
        )
    except (FileNotFoundError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    print(
        f"Suite {runner.suite_id}: experiments={','.join(args.experiments)} "
        f"provider={args.provider} iterations={args.iterations} db={db}",
        flush=True,
    )
    try:
        results = asyncio.run(runner.run(args.experiments))
    except KeyboardInterrupt:
        print("\nInterrupted; finished runs are saved in the database.", file=sys.stderr)
        return 130
    command = "python3 scripts/run_thesis_experiments.py " + shlex.join(
        argv if argv is not None else sys.argv[1:]
    )
    paths = write_reports(results, out, command=command)

    print()
    if results.skills:
        row = next(r for r in results.skills if r.domain == OVERALL)
        print(
            f"A. Skill packs:    accuracy {_fmt(row.accuracy_delta, '+.3f')}, "
            f"tokens {_fmt(row.token_change_pct, '+.1f')}%"
        )
    if results.routing:
        row = next(r for r in results.routing if r.domain == OVERALL)
        print(
            f"B. Hybrid routing: reductions tokens {_fmt(row.token_reduction_pct, '+.1f')}%, "
            f"latency {_fmt(row.latency_reduction_pct, '+.1f')}%, "
            f"USD {_fmt(row.usd_savings_pct, '+.1f')}%"
        )
    if results.memory:
        row = next(r for r in results.memory if r.domain == OVERALL)
        print(
            f"C. Memory:         {row.lessons} lesson(s), accuracy uplift "
            f"{_fmt(row.absolute_uplift, '+.3f')}"
        )
    if results.is_mock:
        print("Note: mock provider -- these numbers validate the pipeline only.")
    print(f"\nMarkdown: {paths['markdown']}")
    print(f"LaTeX:    {paths['latex']}")
    print(f"JSON:     {paths['json']}")
    print(f"SQLite:   {db} (benchmark_runs, ablation_suites, ablation_arms, operational_lessons)")
    if failures:
        print(f"{len(failures)} run(s) failed; they are excluded from the means.", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
