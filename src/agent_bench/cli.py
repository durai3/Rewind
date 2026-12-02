"""Command-line entrypoint for benchmark sweeps and the dashboard.

    python -m agent_bench.cli run --domains security,finance,software \\
        --topologies star,mesh,tree,chain,blackboard,debate \\
        --routing-modes llm,deterministic --iterations 1 --provider mock

    python -m agent_bench.cli dashboard --host 127.0.0.1 --port 8000 \\
        --db logs/telemetry_metrics.db

    python -m agent_bench.cli analyze --db logs/telemetry_metrics.db --out reports/

    python -m agent_bench.cli batch --domains security,finance,software \\
        --topologies star,mesh,tree,chain,blackboard,debate --iterations 5 \\
        --provider ollama --model llama3:8b --resume

    python -m agent_bench.cli run --provider openai --model gpt-4o-mini --iterations 1

    python -m agent_bench.cli gate --db logs/telemetry_metrics.db --min-accuracy 0.7

    python -m agent_bench.cli export-html --db logs/telemetry_metrics.db \\
        --figures reports/ --out reports/executive_report.html

    python -m agent_bench.cli export-a2a --config configs/security_poc.json \\
        --out reports/a2a_cards/

    python -m agent_bench.cli teams

    python -m agent_bench.cli mission --team security.red --topology tree --provider mock

    python -m agent_bench.cli experiment list
    python -m agent_bench.cli experiment run experiments/contagion.yaml --provider ollama
    python -m agent_bench.cli experiment analyze contagion --out reports/experiments/contagion
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, get_args

from agent_bench.config import PromptMode, ProviderName, SkillMode
from agent_bench.env import load_env_file
from agent_bench.runner.benchmark import (
    DOMAINS,
    ROUTING_MODES,
    TOPOLOGIES,
    BenchmarkRecord,
    BenchmarkRunner,
)
from agent_bench.runner.regression_gate import add_gate_arguments, run_gate

PROVIDERS = get_args(ProviderName)
SKILL_MODES = get_args(SkillMode)
PROMPT_MODES = get_args(PromptMode)
CLOUD_PROVIDERS = ("openai", "gemini")


def _csv_choices(choices: Sequence[str]) -> Callable[[str], list[str]]:
    def parse(value: str) -> list[str]:
        items = [item.strip() for item in value.split(",") if item.strip()]
        unknown = [item for item in items if item not in choices]
        if not items or unknown:
            raise argparse.ArgumentTypeError(
                f"invalid value(s) {unknown or [value]}; choose from {','.join(choices)}"
            )
        return list(dict.fromkeys(items))

    return parse


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agent_bench", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    run = commands.add_parser("run", help="run a benchmark sweep")
    run.add_argument("--domains", type=_csv_choices(DOMAINS), default=list(DOMAINS))
    run.add_argument("--topologies", type=_csv_choices(TOPOLOGIES), default=list(TOPOLOGIES))
    run.add_argument(
        "--routing-modes",
        type=_csv_choices(ROUTING_MODES),
        default=["llm"],
        help="deterministic is applied only to topologies that support it (star, tree)",
    )
    run.add_argument("--iterations", type=int, default=1)
    run.add_argument("--provider", choices=PROVIDERS, default="mock")
    run.add_argument("--db-path", default="logs/telemetry_metrics.db")
    run.add_argument("--output-dir", default="logs/benchmark_exports")
    run.add_argument("--config-dir", default="configs")
    run.add_argument("--skills-dir", default="skills")
    run.add_argument("--max-rounds", type=int, default=2)
    run.add_argument("--mock-latency-ms", type=float, default=0.0)
    run.add_argument("--model", default=None, help="override every profile's primary model")

    dashboard = commands.add_parser("dashboard", help="serve the Flight Recorder dashboard")
    dashboard.add_argument("--host", default="127.0.0.1")
    dashboard.add_argument("--port", type=int, default=8000)
    dashboard.add_argument("--db", default="logs/telemetry_metrics.db")
    dashboard.add_argument("--config-dir", default="configs")
    dashboard.add_argument("--skills-dir", default="skills")
    dashboard.add_argument("--teams-dir", default="teams")
    dashboard.add_argument("--principles-dir", default="principles")
    dashboard.add_argument(
        "--read-only",
        action="store_true",
        help="disable the live benchmark trigger and mission endpoints",
    )
    dashboard.add_argument(
        "--allow-cloud",
        action="store_true",
        help="let the (unauthenticated) mission API run paid providers such as gemini",
    )

    analyze = commands.add_parser(
        "analyze", help="statistics, figures, LaTeX tables, and a Markdown report"
    )
    analyze.add_argument("--db", default="logs/telemetry_metrics.db")
    analyze.add_argument("--out", default="reports")
    analyze.add_argument("--sweep-id", default=None, help="analyse one sweep only")

    batch = commands.add_parser(
        "batch", help="resumable sweep with Ollama pre-flight checks and per-run timeouts"
    )
    batch.add_argument("--domains", type=_csv_choices(DOMAINS), default=list(DOMAINS))
    batch.add_argument("--topologies", type=_csv_choices(TOPOLOGIES), default=list(TOPOLOGIES))
    batch.add_argument(
        "--routing-modes", type=_csv_choices(ROUTING_MODES), default=list(ROUTING_MODES)
    )
    batch.add_argument("--iterations", type=int, default=5)
    batch.add_argument("--provider", choices=PROVIDERS, default="ollama")
    batch.add_argument("--model", default=None, help="override every profile's primary model")
    batch.add_argument(
        "--resume", action="store_true", help="skip runs already completed in --db-path"
    )
    batch.add_argument("--run-timeout", type=float, default=600.0, help="seconds per run")
    batch.add_argument("--ollama-url", default=None)
    batch.add_argument("--no-preflight", action="store_true")
    batch.add_argument("--db-path", default="logs/telemetry_metrics.db")
    batch.add_argument("--output-dir", default="logs/benchmark_exports")
    batch.add_argument("--config-dir", default="configs")
    batch.add_argument("--skills-dir", default="skills")
    batch.add_argument("--max-rounds", type=int, default=2)
    batch.add_argument("--mock-latency-ms", type=float, default=0.0)

    gate = commands.add_parser(
        "gate", help="CI regression gate over benchmark_runs; exit 0 = pass, 1 = fail"
    )
    add_gate_arguments(gate)
    gate.set_defaults(gate_parser=gate)

    export_html = commands.add_parser(
        "export-html", help="standalone offline executive HTML report"
    )
    export_html.add_argument("--db", default="logs/telemetry_metrics.db")
    export_html.add_argument(
        "--figures", default="reports", help="directory holding the analyze command's PNGs"
    )
    export_html.add_argument("--out", default="reports/executive_report.html")
    export_html.add_argument("--sweep-id", default=None, help="report on one sweep only")

    teams = commands.add_parser("teams", help="list the mission teams and their persona cards")
    teams.add_argument("--teams-dir", default="teams")

    mission = commands.add_parser(
        "mission", help="run one mission (team + topology) with a live hop-by-hop feed"
    )
    mission.add_argument("--team", required=True, help="team id, e.g. security.red")
    mission.add_argument("--topology", choices=TOPOLOGIES, required=True)
    mission.add_argument("--routing-mode", choices=ROUTING_MODES, default="llm")
    mission.add_argument("--provider", choices=PROVIDERS, default="mock")
    mission.add_argument("--model", default=None, help="required for openai and gemini")
    mission.add_argument("--task", default=None, help="override the team's default task")
    mission.add_argument("--skill-mode", choices=SKILL_MODES, default=None)
    mission.add_argument("--prompt-mode", choices=PROMPT_MODES, default=None)
    mission.add_argument("--max-rounds", type=int, default=2)
    mission.add_argument("--scenario", default=None, help="named scenario, e.g. an AppBench app")
    mission.add_argument("--seed", type=int, default=None, help="scenario seed (Acme)")
    mission.add_argument("--db-path", default="logs/telemetry_metrics.db")
    mission.add_argument("--no-record", action="store_true", help="do not write telemetry")
    mission.add_argument("--teams-dir", default="teams")
    mission.add_argument("--skills-dir", default="skills")
    mission.add_argument("--principles-dir", default="principles")
    mission.add_argument("--mock-latency-ms", type=float, default=0.0)
    mission.add_argument("--quiet", action="store_true", help="print only the scorecard")
    mission.add_argument("--json-out", default=None, help="also write the scorecard as JSON")

    experiment = commands.add_parser(
        "experiment", help="run and analyse experiment grids (topologies, ablations, contagion)"
    )
    exp = experiment.add_subparsers(dest="experiment_command", required=True)
    exp_list = exp.add_parser("list", help="list experiment definitions")
    exp_list.add_argument("--dir", default="experiments")
    exp_run = exp.add_parser("run", help="run an experiment grid (resumes unfinished cells)")
    exp_run.add_argument("path", help="experiment YAML, e.g. experiments/topology-grid.yaml")
    exp_run.add_argument("--provider", choices=PROVIDERS, default=None)
    exp_run.add_argument("--model", default=None)
    exp_run.add_argument("--db-path", default="logs/telemetry_metrics.db")
    exp_run.add_argument("--limit", type=int, default=None, help="run at most N missions")
    exp_run.add_argument("--no-resume", action="store_true", help="re-run finished cells")
    exp_run.add_argument("--dry-run", action="store_true", help="print the plan only")
    exp_run.add_argument("--teams-dir", default="teams")
    exp_run.add_argument("--skills-dir", default="skills")
    exp_run.add_argument("--principles-dir", default="principles")
    exp_an = exp.add_parser("analyze", help="statistics, figures and a report for an experiment")
    exp_an.add_argument("experiment_id")
    exp_an.add_argument("--db-path", default="logs/telemetry_metrics.db")
    exp_an.add_argument("--out", default=None, help="default: reports/experiments/<id>")

    export_a2a = commands.add_parser(
        "export-a2a", help="export each agent profile as an A2A Agent Card (agent.json)"
    )
    export_a2a.add_argument("--config", required=True, help="framework config JSON")
    export_a2a.add_argument("--out", default="reports/a2a_cards")
    export_a2a.add_argument("--skills-dir", default="skills")
    export_a2a.add_argument("--base-url", default="http://localhost:8000")
    export_a2a.add_argument(
        "--domain",
        choices=DOMAINS,
        default=None,
        help="sandbox whose tool schemas enrich the cards (default: inferred from --config)",
    )
    return parser


def format_table(records: Sequence[BenchmarkRecord]) -> str:
    headers = [
        "domain",
        "topology",
        "routing",
        "hops",
        "tokens",
        "duration_ms",
        "accuracy",
        "goal",
        "status",
    ]
    rows = [
        [
            r.domain,
            r.topology,
            r.routing_mode,
            _cell(r.total_hops),
            _cell(r.total_tokens),
            _cell(r.duration_ms, "{:.1f}"),
            _cell(r.accuracy_score, "{:.2f}"),
            {True: "yes", False: "no", None: "-"}[r.goal_achieved],
            r.status if r.status == "ok" else f"error: {r.error}",
        ]
        for r in records
    ]
    widths = [max(len(str(c)) for c in column) for column in zip(headers, *rows)]
    lines = ["  ".join(h.ljust(w) for h, w in zip(headers, widths))]
    lines.append("  ".join("-" * w for w in widths))
    lines += ["  ".join(str(c).ljust(w) for c, w in zip(row, widths)) for row in rows]
    return "\n".join(line.rstrip() for line in lines)


def _cell(value: float | int | None, fmt: str = "{}") -> str:
    return "-" if value is None else fmt.format(value)


def _cloud_model_missing(args: argparse.Namespace) -> bool:
    """The bundled profiles name Ollama models, so cloud runs must pick a model."""
    if args.provider in CLOUD_PROVIDERS and not args.model:
        print(
            f"error: --provider {args.provider} needs --model (e.g. gpt-4o-mini or "
            "gemini-2.5-flash); the profiles in --config-dir name Ollama models",
            file=sys.stderr,
        )
        return True
    return False


def run_command(args: argparse.Namespace) -> int:
    if args.iterations < 1 or args.max_rounds < 1:
        print("error: --iterations and --max-rounds must be >= 1", file=sys.stderr)
        return 2
    if _cloud_model_missing(args):
        return 2
    runner = BenchmarkRunner(
        domains=args.domains,
        topologies=args.topologies,
        routing_modes=args.routing_modes,
        iterations=args.iterations,
        provider=args.provider,
        db_path=args.db_path,
        config_dir=args.config_dir,
        skills_dir=args.skills_dir,
        max_rounds=args.max_rounds,
        mock_latency_ms=args.mock_latency_ms,
        model=args.model,
        on_record=lambda r: print(
            f"[{r.status}] {r.domain}/{r.topology}/{r.routing_mode} #{r.iteration} "
            f"accuracy={_cell(r.accuracy_score, '{:.2f}')} run_id={r.run_id}",
            flush=True,
        ),
    )
    planned = len(runner.plan())
    print(f"Sweep {runner.sweep_id}: {planned} runs (provider={args.provider})", flush=True)
    records = asyncio.run(runner.run())
    paths = runner.export_results(args.output_dir)

    failed = sum(r.status != "ok" for r in records)
    print()
    print(format_table(records))
    print()
    print(f"Runs: {len(records)} ok={len(records) - failed} failed={failed}")
    print(f"SQLite: {args.db_path} (tables: benchmark_runs, spans)")
    print(f"CSV:    {paths['csv']}")
    print(f"JSON:   {paths['json']}")
    return 1 if failed else 0


def dashboard_command(args: argparse.Namespace) -> int:
    import uvicorn

    from agent_bench.dashboard import create_app

    if args.host not in ("127.0.0.1", "localhost", "::1") and not args.read_only:
        print(
            f"warning: serving on {args.host} exposes the unauthenticated benchmark trigger "
            "endpoint (which executes generated code); consider --read-only",
            file=sys.stderr,
        )
    effective_allow_cloud = args.allow_cloud or (
        args.host in ("127.0.0.1", "localhost", "::1")
        and not args.read_only
        and bool(os.environ.get("GEMINI_API_KEY"))
    )
    app = create_app(
        args.db,
        config_dir=args.config_dir,
        skills_dir=args.skills_dir,
        teams_dir=args.teams_dir,
        principles_dir=args.principles_dir,
        read_only=args.read_only,
        allow_cloud=effective_allow_cloud,
    )
    print(f"Flight Recorder: http://{args.host}:{args.port}  (db: {args.db})", flush=True)
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def analyze_command(args: argparse.Namespace) -> int:
    from agent_bench.analytics import NoDataError, run_analysis

    try:
        artifacts = run_analysis(args.db, args.out, sweep_id=args.sweep_id)
    except NoDataError as exc:
        print(f"error: {exc}. Run a sweep first (`run` or `batch`).", file=sys.stderr)
        return 1
    analysis = artifacts.analysis
    print(f"Analysed {analysis.n_runs} runs ({analysis.failed_runs} failed runs excluded)")
    if analysis.overall_savings_pct is not None:
        print(f"Hybrid deterministic token savings: {analysis.overall_savings_pct:.1f}%")
    outputs = [*artifacts.figures.values(), *artifacts.tables.values(), artifacts.group_stats_csv]
    for path in outputs:
        print(f"  {path}")
    print(f"Report: {artifacts.report}")
    return 0


def batch_command(args: argparse.Namespace) -> int:
    from agent_bench.runner.resilient_batch import OllamaUnavailableError, ResilientBatchRunner

    if args.iterations < 1 or args.max_rounds < 1 or args.run_timeout <= 0:
        print(
            "error: --iterations, --max-rounds and --run-timeout must be positive", file=sys.stderr
        )
        return 2
    if _cloud_model_missing(args):
        return 2
    runner = ResilientBatchRunner(
        domains=args.domains,
        topologies=args.topologies,
        routing_modes=args.routing_modes,
        iterations=args.iterations,
        provider=args.provider,
        db_path=args.db_path,
        config_dir=args.config_dir,
        skills_dir=args.skills_dir,
        max_rounds=args.max_rounds,
        mock_latency_ms=args.mock_latency_ms,
        model=args.model,
        resume=args.resume,
        run_timeout_s=args.run_timeout,
        preflight=not args.no_preflight,
        ollama_url=args.ollama_url,
        on_record=lambda r: print(
            f"[{r.status}] {r.domain}/{r.topology}/{r.routing_mode} #{r.iteration} "
            f"accuracy={_cell(r.accuracy_score, '{:.2f}')}"
            + (f" error={r.error}" if r.error else ""),
            flush=True,
        ),
    )
    planned = len(runner.plan())
    pending = len(runner.pending())
    print(
        f"Batch {runner.sweep_id}: {planned} planned, {planned - pending} already completed, "
        f"{pending} to execute (provider={args.provider}, resume={args.resume})",
        flush=True,
    )
    try:
        records = asyncio.run(runner.run())
    except OllamaUnavailableError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(
            "\nInterrupted. Finished runs are saved; re-run the same command with --resume.",
            file=sys.stderr,
        )
        return 130
    failed = sum(r.status != "ok" for r in records)
    if records:
        paths = runner.export_results(args.output_dir)
        print()
        print(format_table(records))
        print(f"CSV:  {paths['csv']}\nJSON: {paths['json']}")
    print(
        f"Executed: {len(records)} ok={len(records) - failed} failed={failed} "
        f"skipped={len(runner.skipped)}"
    )
    return 1 if failed else 0


def gate_command(args: argparse.Namespace) -> int:
    if not Path(args.db).is_file():
        print(f"error: {args.db} does not exist", file=sys.stderr)
        return 2
    return run_gate(args, args.gate_parser)


def export_html_command(args: argparse.Namespace) -> int:
    from agent_bench.analytics import NoDataError
    from agent_bench.analytics.html_report import generate_executive_html_report

    if not Path(args.db).is_file():
        print(f"error: {args.db} does not exist", file=sys.stderr)
        return 1
    if not Path(args.figures).is_dir():
        print(
            f"warning: {args.figures} is not a directory; the report will have no figures",
            file=sys.stderr,
        )
    try:
        out = generate_executive_html_report(
            args.db, args.figures, args.out, sweep_id=args.sweep_id
        )
    except NoDataError as exc:
        print(f"error: {exc}. Run a sweep first (`run` or `batch`).", file=sys.stderr)
        return 1
    print(f"Executive report: {out} ({out.stat().st_size / 1024:,.0f} KB, self-contained)")
    return 0


def export_a2a_command(args: argparse.Namespace) -> int:
    from pydantic import ValidationError

    from agent_bench.config import load_config
    from agent_bench.protocols import A2ACardExporter
    from agent_bench.runner.scenarios import SCENARIOS

    try:
        config = load_config(args.config)
    except (FileNotFoundError, ValidationError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    domain = args.domain or next(
        (d for d, s in SCENARIOS.items() if s.config_file == Path(args.config).name), None
    )
    sandbox = SCENARIOS[domain].sandbox_factory() if domain else None
    try:
        exporter = A2ACardExporter(
            base_url=args.base_url,
            skills_dir=args.skills_dir,
            tool_registry=sandbox.get_tools() if sandbox is not None else None,
        )
        paths = exporter.export_cards(config, args.out)
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if sandbox is not None:
            sandbox.close()
    tools = f"tool schemas from the {domain} sandbox" if domain else "tools listed by name only"
    print(f"Exported {len(paths)} A2A Agent Card(s) for {config.project_id} ({tools}):")
    for path in paths:
        well_known = f"{exporter.base_url}/agents/{path.stem}/.well-known/agent.json"
        print(f"  {path}  (publish at {well_known})")
    return 0


def teams_command(args: argparse.Namespace) -> int:
    from agent_bench.missions.console import render_teams
    from agent_bench.teams import TeamLibrary

    try:
        print(render_teams(TeamLibrary(args.teams_dir)), end="")
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def mission_command(args: argparse.Namespace) -> int:
    from pydantic import ValidationError

    from agent_bench.events import EventEmitter
    from agent_bench.missions import MissionError, MissionRunner, MissionSpec
    from agent_bench.missions.console import MissionPrinter, render_scorecard
    from agent_bench.teams import TeamLibrary

    try:
        spec = MissionSpec(
            team_id=args.team,
            topology=args.topology,
            routing_mode=args.routing_mode,
            provider=args.provider,
            model=args.model,
            task=args.task,
            skill_mode=args.skill_mode,
            prompt_mode=args.prompt_mode,
            max_rounds=args.max_rounds,
            scenario=args.scenario,
            seed=args.seed,
        )
    except ValidationError as exc:
        print(f"error: {exc.errors()[0]['msg']}", file=sys.stderr)
        return 2
    teams = TeamLibrary(args.teams_dir)
    runner = MissionRunner(
        teams=teams,
        skills_dir=args.skills_dir,
        principles_dir=args.principles_dir,
        db_path=None if args.no_record else args.db_path,
        mock_latency_ms=args.mock_latency_ms,
    )
    try:
        team = runner.team_for(spec)
        runner.sandbox_for(spec, team)
    except MissionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"REWIND mission: {team.name} ({team.team_id})")
    if spec.task:
        print(f"  task: {spec.task}")
    printer = MissionPrinter({c.agent_id: c.codename for c in team.agents}, quiet=args.quiet)
    card = asyncio.run(runner.run(spec, emitter=EventEmitter(printer)))
    print()
    print(render_scorecard(card), end="")
    if args.json_out:
        out = Path(args.json_out)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(card.model_dump_json(indent=2) + "\n", encoding="utf-8")
        print(f"  scorecard written to {out}")
    return 0 if card.status == "ok" else 1


def experiment_command(args: argparse.Namespace) -> int:
    from pydantic import ValidationError

    from agent_bench.experiments.analysis import NoExperimentData, analyze_experiment
    from agent_bench.experiments.grid import ExperimentRunner, describe, load_experiment
    from agent_bench.missions import MissionRunner
    from agent_bench.teams import TeamLibrary

    if args.experiment_command == "list":
        for path in sorted(Path(args.dir).glob("*.yaml")):
            try:
                spec = load_experiment(path)
            except (ValidationError, ValueError) as exc:
                print(f"{path}: invalid ({exc})")
                continue
            print(f"{spec.id:<24} {len(list(spec.cells())):>5} missions  {spec.title}  [{path}]")
        return 0
    if args.experiment_command == "analyze":
        out = args.out or f"reports/experiments/{args.experiment_id}"
        try:
            files = analyze_experiment(args.db_path, args.experiment_id, out)
        except NoExperimentData as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"Wrote {len(files)} file(s) to {out}:")
        for name, path in files.items():
            print(f"  {name:<16} {path}")
        return 0

    try:
        spec = load_experiment(args.path).with_model(args.provider, args.model)
    except (ValidationError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    runner = MissionRunner(
        teams=TeamLibrary(args.teams_dir),
        skills_dir=args.skills_dir,
        principles_dir=args.principles_dir,
        db_path=args.db_path,
    )
    experiment_runner = ExperimentRunner(runner)
    plan = experiment_runner.plan(spec, resume=not args.no_resume)[: args.limit]
    print(describe(spec))
    print(f"{len(plan)} mission(s) to run now (finished cells are skipped).")
    if args.dry_run or not plan:
        return 0

    def report(key: str, card: Any) -> None:
        score = "error" if card.status != "ok" else f"{card.accuracy_score:.2f}"
        print(f"  {key:<70} {score:>6}  {card.total_tokens:>7} tok  {(card.duration_ms or 0) / 1000:6.1f}s")

    cards = asyncio.run(
        experiment_runner.run(spec, resume=not args.no_resume, limit=args.limit, on_card=report)
    )
    failed = sum(c.status != "ok" for c in cards)
    print(f"Done: {len(cards)} mission(s), {failed} failed. Analyse with:")
    print(f"  agent-bench experiment analyze {spec.id} --db-path {args.db_path}")
    return 0 if not failed else 1


def main(argv: Sequence[str] | None = None) -> int:
    # Secrets (GEMINI_API_KEY, ...) come from ./.env; exported variables win.
    load_env_file(Path.cwd() / ".env")
    args = build_parser().parse_args(argv)
    if args.command == "run":
        return run_command(args)
    if args.command == "dashboard":
        return dashboard_command(args)
    if args.command == "analyze":
        return analyze_command(args)
    if args.command == "batch":
        return batch_command(args)
    if args.command == "gate":
        return gate_command(args)
    if args.command == "export-html":
        return export_html_command(args)
    if args.command == "export-a2a":
        return export_a2a_command(args)
    if args.command == "teams":
        return teams_command(args)
    if args.command == "mission":
        return mission_command(args)
    if args.command == "experiment":
        return experiment_command(args)
    return 2  # pragma: no cover - argparse enforces the subcommand


if __name__ == "__main__":
    sys.exit(main())
