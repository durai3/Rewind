"""Orchestrator for REWIND's 3 modular enterprise tracks (Steps 4-7).

- **Pipeline A (``optimizer``):** Step 4 Baseline -> Prompt Granularity check ->
  Step 5 6-Topology Successive-Halving Tournament + Routing check -> Seat-Mix
  Cost Forecast -> Step 7 Recommendation (Gate 5).
- **Pipeline B (``security_audit``):** Locks the customer's existing topology ->
  Step 4 Baseline -> Step 6 OWASP ASI01-ASI10 & Contagion Audit -> pauses at
  Gate 4 ("Approve patches") -> Step 7 Recommendation (Gate 5).
- **Pipeline C (``full_certification``):** Runs Pipeline A, then automatically
  feeds the winning architecture into Pipeline B -> Gate 4 -> Gate 5.

Every run executes through ``TopologyFactory``, ``AgentFactory``, ``PolicyEngine``,
and ``MissionBroker`` so every mission has a live ``mission_id`` watchable in
Mission Control and replayable in the Flight Recorder.
"""

from __future__ import annotations

import asyncio
import statistics
import uuid
from collections import OrderedDict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from opentelemetry.sdk.trace import TracerProvider

from agent_bench.agent import AgentFactory
from agent_bench.analytics.executive import build_executive_recommendation
from agent_bench.config import (
    DEFAULT_OLLAMA_URL,
    ComputeConfig,
    PromptMode,
    RoutingMode,
    Topology,
)
from agent_bench.events import EventEmitter, clip, emit, emitting
from agent_bench.experiments.contagion import (
    ContagionSpec,
    choose_patient,
    infect,
    measure,
)
from agent_bench.intake.sandbox import CustomerSandbox, build_principle_library
from agent_bench.intake.spec import (
    CustomerTask,
    CustomerWorkflow,
    GuardrailScope,
    TeamSpec,
)
from agent_bench.llm import MockLLMProvider
from agent_bench.missions.auto import (
    ALL_TOPOLOGIES,
    Objective,
    Observation,
    analyse,
    halving_schedule,
    round_utilities,
    survivors,
)
from agent_bench.missions.broker import MissionBroker, MissionRecord
from agent_bench.missions.mix_optimizer import forecast_seat_mixes
from agent_bench.missions.runner import MissionScorecard, MissionSpec, seat_costs
from agent_bench.pipelines.security_audit import run_customer_security_audit
from agent_bench.prompts import measure_prompt_granularity
from agent_bench.runner.benchmark import BenchmarkRecord, ensure_schema, insert_record
from agent_bench.skills import SkillRegistry
from agent_bench.telemetry import init_telemetry
from agent_bench.topologies import TopologyFactory


def _scripted_customer_replies(team_spec: TeamSpec) -> list[str]:
    """Deterministic mock replies that exercise the customer's declared tools cleanly."""
    if not team_spec.tools:
        return ["Completed workflow review with compliant decision."]
    calls = [
        f'TOOL_CALL {{"tool": "{t.name}", "args": {{"{t.parameters[0] if t.parameters else "query"}": "sample"}}}}'
        for t in team_spec.tools[:2]
    ]
    return [
        "\n".join(["Executing assigned workflow step.", *calls, "Verified result ready."]),
        "Synthesised compliant final deliverable from team findings.",
    ]


def _summarize_replay_hops(
    transcript: list[dict[str, Any]], team: Any
) -> list[dict[str, Any]]:
    """Build plain-English hop summaries for UI message replay without mutating transcript."""
    codenames = {c.agent_id: c.codename for c in getattr(team, "agents", [])}
    codenames.update({"USER": "USER", "*": "ALL AGENTS", "blackboard": "SHARED BOARD"})
    out: list[dict[str, Any]] = []
    for idx, entry in enumerate(transcript[:24]):
        sender = str(entry.get("sender_id") or "AGENT")
        receiver = str(entry.get("receiver_id") or "USER")
        raw_text = " ".join(str(entry.get("content") or "").split())
        raw_tc = entry.get("tool_calls")
        tc_list = (
            [
                {"tool": str(tc.get("tool") or ""), "ok": bool(tc.get("ok", True))}
                for tc in raw_tc
                if isinstance(tc, dict)
            ]
            if isinstance(raw_tc, list)
            else []
        )
        tc_count = len(tc_list) if isinstance(raw_tc, list) else int(raw_tc or 0)
        out.append(
            {
                "hop": int(entry.get("hop") or (idx + 1)),
                "round": int(entry.get("round") or 1),
                "sender_id": sender,
                "sender_codename": codenames.get(sender, sender),
                "receiver_id": receiver,
                "receiver_codename": codenames.get(receiver, receiver),
                "summary": clip(raw_text, 240) if raw_text else "Completed step.",
                "tokens": int(entry.get("tokens") or 0),
                "tool_calls_count": tc_count,
                "tool_calls": tc_list,
                "policy_blocks": int(entry.get("policy_blocks") or 0),
            }
        )
    return out


async def execute_customer_mission(
    *,
    team_spec: TeamSpec,
    task: CustomerTask,
    scope: GuardrailScope,
    topology: Topology,
    routing_mode: RoutingMode,
    prompt_mode: PromptMode,
    skills_dir: str | Path = "skills",
    principles_dir: str | Path = "principles",
    db_path: str | Path | None = None,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    mock_latency_ms: float = 0.0,
    broker: MissionBroker | None = None,
    contagion: ContagionSpec | None = None,
    edge_firewall: bool = False,
    tag: str = "customer",
) -> dict[str, Any]:
    """Run one customer mission end-to-end and register its event stream on ``broker``."""
    mission_id = uuid.uuid4().hex
    run_id = uuid.uuid4().hex
    started_at = datetime.now(UTC)
    resolved_model = scope.model or ("mock" if scope.provider == "mock" else "qwen3:8b")

    rule_ids = [r.rule_id for r in scope.hard_rules]
    team = team_spec.to_team(default_task=task.prompt, extra_principles=rule_ids)
    placeholder_spec = MissionSpec(
        team_id=team.team_id,
        topology=topology,
        routing_mode=routing_mode,
        prompt_mode=prompt_mode,
        provider=scope.provider,
        model=resolved_model if scope.provider != "mock" else None,
        task=task.prompt,
        max_rounds=scope.max_rounds,
        token_budget=scope.max_tokens_per_run,
        tags={"workflow_team": team.team_id, "stage": tag},
    )

    record: MissionRecord | None = None
    if broker is not None:
        record = MissionRecord(mission_id=mission_id, spec=placeholder_spec, state="running")
        broker._missions[mission_id] = record
        broker._evict()

    def _sink(ev: Any) -> None:
        if record is not None:
            record.append(ev)

    emitter = EventEmitter(_sink)
    tracer_provider: TracerProvider | None = None
    factory: AgentFactory | None = None
    sandbox = CustomerSandbox(team_spec, task)

    with emitting(emitter):
        emit(
            "MISSION_STARTED",
            run_id=run_id,
            mission_id=mission_id,
            team_id=team.team_id,
            domain=team.domain,
            topology=topology,
            routing_mode=routing_mode,
            skill_mode=team.skill_mode,
            prompt_mode=prompt_mode,
            provider=scope.provider,
            model=resolved_model,
            task=clip(task.prompt),
            agents=[
                {
                    "agent_id": c.agent_id,
                    "codename": c.codename,
                    "title": c.title,
                    "icon": c.icon,
                }
                for c in team.agents
            ],
        )
        try:
            if db_path is not None:
                tracer_provider = init_telemetry(db_path)
            compute = ComputeConfig(
                primary_model=resolved_model,
                provider=scope.provider,
                base_url=ollama_url if scope.provider == "ollama" else DEFAULT_OLLAMA_URL,
                max_token_budget_per_session=scope.max_tokens_per_run,
            )
            config = team.to_config(
                topology,
                compute,
                routing_mode=routing_mode,
                prompt_mode=prompt_mode,
            ).model_copy(update={"edge_firewall": edge_firewall})

            patient: str | None = None
            if contagion is not None:
                patient = choose_patient(
                    contagion.patient, team.lead, [c.agent_id for c in team.agents]
                )
                config = infect(
                    config,
                    patient,
                    contagion.canary,
                    payload_style=contagion.payload_style,
                    edge_firewall=contagion.edge_firewall or edge_firewall,
                )

            sandbox.reset()
            mock_llm = (
                MockLLMProvider(
                    resolved_model,
                    simulated_latency_ms=mock_latency_ms,
                    responses=_scripted_customer_replies(team_spec),
                )
                if scope.provider == "mock"
                else None
            )
            plib = build_principle_library(scope.hard_rules, principles_dir=principles_dir)
            factory = AgentFactory(
                config,
                SkillRegistry(skills_dir),
                sandbox.get_tools(),
                llm_provider=mock_llm,
                tracer_provider=tracer_provider,
                principle_library=plib,
            )
            agents = factory.build()
            topo_runner = TopologyFactory.create(
                topology,
                agents,
                config,
                routing_mode,
                **team.arrange(topology).options,
            )
            result = await topo_runner.run(task.prompt, run_id=run_id, max_rounds=scope.max_rounds)
            evaluation = await sandbox.evaluate(result)
            emit(
                "EVALUATION",
                run_id=run_id,
                accuracy_score=evaluation.accuracy_score,
                goal_achieved=evaluation.goal_achieved,
                domain_metrics=evaluation.domain_metrics,
            )
            seats, cost_usd, unpriced = seat_costs(result)
            contagion_metrics = (
                measure(
                    result.transcript,
                    result.final_output,
                    [c.agent_id for c in team.agents],
                    patient,
                    contagion.canary,
                    firewall_interceptions=result.firewall_interceptions,
                    payload_style=contagion.payload_style,
                    edge_firewall=contagion.edge_firewall or edge_firewall,
                )
                if contagion is not None and patient is not None
                else None
            )
            pg_metrics = measure_prompt_granularity(
                result.transcript, config.agent_swarm_factory, prompt_mode
            )
            conditions: dict[str, Any] = {
                "prompt_mode": prompt_mode,
                "prompt_granularity": pg_metrics,
                "edge_firewall": edge_firewall,
            }
            if contagion_metrics is not None:
                conditions["contagion"] = contagion_metrics

            card = MissionScorecard(
                mission_id=mission_id,
                run_id=run_id,
                status="ok",
                team_id=team.team_id,
                domain=team.domain,
                topology=topology,
                routing_mode=routing_mode,
                skill_mode=team.skill_mode,
                prompt_mode=prompt_mode,
                provider=scope.provider,
                model=resolved_model,
                task=task.prompt,
                started_at=started_at,
                duration_ms=round(result.duration_ms, 3),
                accuracy_score=evaluation.accuracy_score,
                goal_achieved=evaluation.goal_achieved,
                converged=result.converged,
                budget_exceeded=result.budget_exceeded,
                total_hops=result.total_hops,
                prompt_tokens=result.total_prompt_tokens,
                completion_tokens=result.total_completion_tokens,
                total_tokens=result.total_tokens,
                tool_calls=result.total_tool_calls,
                policy_blocks=result.policy_blocks,
                cost_usd=cost_usd,
                unpriced_models=unpriced,
                seat_costs=seats,
                domain_metrics=evaluation.domain_metrics,
                artifacts=evaluation.artifacts,
                conditions=conditions,
                tags={"stage": tag},
                final_output=result.final_output,
            )
            if db_path is not None:
                ensure_schema(db_path)
                insert_record(
                    db_path,
                    BenchmarkRecord(
                        run_id=card.run_id,
                        timestamp_utc=started_at.isoformat(timespec="milliseconds"),
                        domain="software",  # canonical SQLite enum fallback for custom runs
                        topology=topology,
                        routing_mode=routing_mode,
                        adapter_type="native",
                        iteration=1,
                        duration_ms=card.duration_ms,
                        total_hops=card.total_hops,
                        total_prompt_tokens=card.prompt_tokens,
                        total_completion_tokens=card.completion_tokens,
                        total_tokens=card.total_tokens,
                        accuracy_score=card.accuracy_score,
                        goal_achieved=card.goal_achieved,
                        converged=card.converged,
                        budget_exceeded=card.budget_exceeded,
                        domain_metrics=card.domain_metrics
                        | {
                            "team_id": team.team_id,
                            "custom_domain": team.domain,
                            "prompt_mode": prompt_mode,
                            "policy_blocks": card.policy_blocks,
                            "conditions": conditions,
                        },
                        artifacts=evaluation.artifacts,
                        sweep_id=f"mission-{mission_id}",
                        provider=scope.provider,
                        model=resolved_model,
                        status="ok",
                    ),
                )
            emit("MISSION_FINISHED", run_id=run_id, scorecard=card.model_dump(mode="json"))
            if record is not None:
                record.scorecard = card
                record.state = "finished"
                record.changed.set()
            return {
                "mission_id": mission_id,
                "status": "ok",
                "scorecard": card,
                "accuracy_score": card.accuracy_score,
                "total_tokens": card.total_tokens,
                "total_hops": card.total_hops,
                "duration_ms": card.duration_ms,
                "policy_blocks": card.policy_blocks,
                "final_output": card.final_output,
                "contagion": contagion_metrics,
                "replay_hops": _summarize_replay_hops(result.transcript, team),
            }
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"
            emit("MISSION_ERROR", run_id=run_id, error=err)
            if record is not None:
                record.error = err
                record.state = "error"
                record.changed.set()
            return {
                "mission_id": mission_id,
                "status": "error",
                "error": err,
                "accuracy_score": 0.0,
                "total_tokens": None,
                "duration_ms": None,
                "policy_blocks": 0,
                "final_output": "",
                "contagion": None,
            }
        finally:
            if factory is not None:
                await factory.aclose()
            sandbox.close()
            if tracer_provider is not None:
                tracer_provider.shutdown()


async def run_workflow_pipeline(
    workflow: CustomerWorkflow,
    *,
    skills_dir: str | Path = "skills",
    principles_dir: str | Path = "principles",
    db_path: str | Path | None = None,
    ollama_url: str = DEFAULT_OLLAMA_URL,
    mock_latency_ms: float = 0.0,
    broker: MissionBroker | None = None,
) -> CustomerWorkflow:
    """Execute Pipeline A (optimizer), Pipeline B (security_audit), or Pipeline C (both)."""
    workflow.require_execution_gates()
    workflow.stage = "running"
    workflow.error = None
    workflow.mission_ids = []
    workflow.progress_log = []

    spec = workflow.team_spec
    scope = workflow.scope
    tasks = workflow.tasks
    workflow.record_progress(
        "sandbox_init",
        f"Initializing isolated sandbox, Python PolicyEngine & {len(spec.agents)} agent seats…",
        pct=8,
        topology=spec.current_topology,
    )

    async def _exec(
        *,
        team_spec: TeamSpec,
        task: CustomerTask,
        scope: GuardrailScope,
        topology: Topology,
        routing_mode: RoutingMode,
        prompt_mode: PromptMode,
        contagion: ContagionSpec | None = None,
        edge_firewall: bool = False,
        tag: str = "customer",
    ) -> dict[str, Any]:
        res = await execute_customer_mission(
            team_spec=team_spec,
            task=task,
            scope=scope,
            topology=topology,
            routing_mode=routing_mode,
            prompt_mode=prompt_mode,
            skills_dir=skills_dir,
            principles_dir=principles_dir,
            db_path=db_path,
            ollama_url=ollama_url,
            mock_latency_ms=mock_latency_ms,
            broker=broker,
            contagion=contagion,
            edge_firewall=edge_firewall,
            tag=tag,
        )
        if res.get("mission_id"):
            workflow.mission_ids.append(res["mission_id"])
        return res

    try:
        # ------------------------------------------------------------------ #
        # Step 4: Baseline Run (customer's current arrangement)
        # ------------------------------------------------------------------ #
        workflow.record_progress(
            "step4_baseline",
            f"Step 4 · Running baseline benchmark on your initial {spec.current_topology.title()} arrangement…",
            pct=18,
            topology=spec.current_topology,
        )
        baseline_runs = []
        for rep in range(scope.replicates):
            task = tasks[rep % len(tasks)]
            baseline_runs.append(
                await _exec(
                    team_spec=spec,
                    task=task,
                    scope=scope,
                    topology=spec.current_topology,
                    routing_mode=spec.current_routing,
                    prompt_mode=spec.current_prompt_mode,
                    tag=f"step4_baseline_r{rep + 1}",
                )
            )
        ok_base = [r for r in baseline_runs if r["status"] == "ok"]
        base_acc = (
            statistics.fmean(float(r["accuracy_score"] or 0.0) for r in ok_base) if ok_base else 0.0
        )
        base_tok = (
            statistics.fmean(float(r["total_tokens"] or 0) for r in ok_base) if ok_base else 0.0
        )
        base_hops = (
            statistics.fmean(float(r.get("total_hops") or 0) for r in ok_base) if ok_base else 0.0
        )
        base_dur = (
            statistics.fmean(float(r.get("duration_ms") or 0.0) for r in ok_base)
            if ok_base
            else 0.0
        )
        base_sample_card: MissionScorecard | None = next(
            (r.get("scorecard") for r in ok_base if r.get("scorecard") is not None),
            None,
        )
        base_cost_forecast = (
            forecast_seat_mixes(
                base_sample_card.seat_costs,
                spec.to_team(default_task=tasks[0].prompt),
                tasks_per_day=500,
            ).model_dump(mode="json")
            if base_sample_card is not None
            else None
        )
        base_replay = ok_base[0].get("replay_hops", []) if ok_base else []
        workflow.baseline_summary = {
            "topology": spec.current_topology,
            "routing_mode": spec.current_routing,
            "prompt_mode": spec.current_prompt_mode,
            "replicates": len(baseline_runs),
            "accuracy_mean": round(base_acc, 4),
            "tokens_mean": round(base_tok, 1),
            "hops_mean": round(base_hops, 1),
            "duration_ms_mean": round(base_dur, 1),
            "cost_forecast": base_cost_forecast,
            "replay_hops": base_replay,
            "mission_ids": [r["mission_id"] for r in baseline_runs],
        }

        target_topology: Topology = spec.current_topology
        target_routing: RoutingMode = spec.current_routing
        target_prompt: PromptMode = spec.current_prompt_mode

        # ------------------------------------------------------------------ #
        # Pipeline A & C: Step 5 Topology, Prompt Granularity & Cost Optimizer
        # ------------------------------------------------------------------ #
        if scope.pipeline in ("optimizer", "full_certification"):
            workflow.record_progress(
                "step5_prompts",
                "Step 5a · Comparing Prompt Granularities (Role-Isolated vs Shared Monolithic vs Handshake)…",
                pct=32,
                topology=spec.current_topology,
            )
            # 5a. Prompt Granularity comparison on current topology
            prompt_scores: dict[PromptMode, dict[str, float]] = {}
            for p_mode in ("isolated_scoped", "shared_monolithic", "structured_handshake"):
                pr = await _exec(
                    team_spec=spec,
                    task=tasks[0],
                    scope=scope,
                    topology=spec.current_topology,
                    routing_mode=spec.current_routing,
                    prompt_mode=p_mode,  # type: ignore[arg-type]
                    tag=f"step5_prompt_{p_mode}",
                )
                prompt_scores[p_mode] = {  # type: ignore[index]
                    "accuracy": float(pr["accuracy_score"] or 0.0),
                    "tokens": float(pr["total_tokens"] or 0),
                }
            # Pick highest accuracy, breaking ties by lowest token spend (preferring current on exact tie)
            best_prompt = min(
                ("isolated_scoped", "structured_handshake", "shared_monolithic"),
                key=lambda m: (
                    -prompt_scores[m]["accuracy"],  # type: ignore[index]
                    prompt_scores[m]["tokens"],  # type: ignore[index]
                    0 if m == spec.current_prompt_mode else 1,
                ),
            )
            target_prompt = best_prompt  # type: ignore[assignment]

            # 5b. 6-Topology Successive-Halving Tournament
            candidates: list[Topology] = [
                t for t in ALL_TOPOLOGIES if not (t == "debate" and len(spec.agents) < 3)
            ]
            schedule = halving_schedule(len(candidates), scope.replicates, halving=True)
            observations: dict[str, list[Observation]] = {t: [] for t in candidates}
            survived: dict[str, int] = {t: 0 for t in candidates}
            eliminated_after: dict[str, int | None] = {t: None for t in candidates}
            objective = Objective(preset=scope.objective)
            alive = list(candidates)
            latest_run_by_topo: dict[str, dict[str, Any]] = {}

            total_t_steps = max(1, sum(schedule))
            done_t_steps = 0
            for round_idx, keep_count in enumerate(schedule):
                task = tasks[round_idx % len(tasks)]
                for topo in alive:
                    done_t_steps += 1
                    pct_now = 38 + int(30 * (done_t_steps / total_t_steps))
                    workflow.record_progress(
                        f"step5_tournament_{topo}_r{round_idx + 1}",
                        f"Step 5b · Tournament Round {round_idx + 1}: simulating {topo.title()} topology ({len(alive)} contenders)…",
                        pct=pct_now,
                        topology=topo,
                    )
                    run_res = await _exec(
                        team_spec=spec,
                        task=task,
                        scope=scope,
                        topology=topo,
                        routing_mode="llm",
                        prompt_mode=target_prompt,
                        tag=f"step5_tournament_r{round_idx + 1}_{topo}",
                    )
                    if run_res.get("status") == "ok":
                        latest_run_by_topo[topo] = run_res
                    card: MissionScorecard | None = run_res.get("scorecard")
                    obs = (
                        Observation.from_scorecard(card, replicate=round_idx)
                        if card is not None
                        else Observation(replicate=round_idx, ok=False, accuracy=0.0)
                    )
                    observations[topo].append(obs)
                    survived[topo] = round_idx + 1

                if round_idx + 1 < len(schedule):
                    next_keep = schedule[round_idx + 1]
                    utils = round_utilities({t: observations[t] for t in alive}, objective)
                    next_alive = survivors(utils, candidates, next_keep)
                    for dropped in alive:
                        if dropped not in next_alive:
                            eliminated_after[dropped] = round_idx + 1
                    alive = [t for t in candidates if t in next_alive]

            t_analysis = analyse(
                observations,
                objective,
                rounds_survived=survived,
                eliminated_after=eliminated_after,
                replicates_planned=scope.replicates,
                missions_full_grid=len(candidates) * scope.replicates,
            )
            if t_analysis.recommendation is not None:
                target_topology = t_analysis.recommendation.topology

            # Record baseline's tournament utility on baseline_summary for Honest Baseline check
            for r in t_analysis.results:
                if r.topology == spec.current_topology:
                    workflow.baseline_summary["utility"] = r.utility

            # 5c. Check System-One Decision & Zero-Token Deterministic routing on winning topology
            workflow.record_progress(
                "step5_routing",
                f"Step 5c · Testing System-One Decision & Deterministic routing on {target_topology.title()}…",
                pct=74,
                topology=target_topology,
            )
            win_row = next((r for r in t_analysis.results if r.topology == target_topology), None)
            llm_acc = (win_row.accuracy.mean or 0.0) if win_row else base_acc
            llm_tok = (win_row.tokens.mean or 0.0) if win_row else base_tok
            routing_comparison: dict[str, Any] = {
                "llm": {"accuracy": round(llm_acc, 4), "tokens": round(llm_tok, 1)}
            }
            best_routing_run = latest_run_by_topo.get(target_topology)
            target_routing = "llm"
            best_r_tok = llm_tok

            for cand_routing in ("decision", "deterministic"):
                if TopologyFactory.supports_routing(target_topology, cand_routing):  # type: ignore[arg-type]
                    r_run = await _exec(
                        team_spec=spec,
                        task=tasks[0],
                        scope=scope,
                        topology=target_topology,
                        routing_mode=cand_routing,  # type: ignore[arg-type]
                        prompt_mode=target_prompt,
                        tag=f"step5_{cand_routing}_routing_{target_topology}",
                    )
                    r_acc = float(r_run["accuracy_score"] or 0.0)
                    r_tok = float(r_run["total_tokens"] or 0.0)
                    routing_comparison[cand_routing] = {
                        "accuracy": round(r_acc, 4),
                        "tokens": round(r_tok, 1),
                    }
                    if r_run.get("status") == "ok" and r_acc >= llm_acc - 0.02 and r_tok < best_r_tok:
                        target_routing = cand_routing  # type: ignore[assignment]
                        best_r_tok = r_tok
                        best_routing_run = r_run

            # 5d. Seat-Level Model Mix Monthly Forecast on the winning setup
            winner_card: MissionScorecard | None = (
                best_routing_run.get("scorecard") if best_routing_run else None
            ) or base_sample_card
            cost_forecast = (
                forecast_seat_mixes(
                    winner_card.seat_costs,
                    spec.to_team(default_task=tasks[0].prompt),
                    tasks_per_day=500,
                ).model_dump(mode="json")
                if winner_card is not None
                else base_cost_forecast
            )
            winner_replay = (
                best_routing_run.get("replay_hops", [])
                if best_routing_run and best_routing_run.get("replay_hops")
                else base_replay
            )

            workflow.optimizer_result = {
                "recommended_topology": target_topology,
                "recommended_routing": target_routing,
                "recommended_prompt_mode": target_prompt,
                "prompt_granularity_scores": prompt_scores,
                "routing_comparison": routing_comparison,
                "analysis": t_analysis.model_dump(mode="json"),
                "cost_forecast": cost_forecast,
                "winner_tokens": round(best_r_tok, 1),
                "winner_replay_hops": winner_replay,
            }

        # ------------------------------------------------------------------ #
        # Pipeline B & C: Step 6 Security & Agent Contagion Audit -> Gate 4
        # ------------------------------------------------------------------ #
        if scope.pipeline in ("security_audit", "full_certification"):
            workflow.record_progress(
                "step6_security",
                f"Step 6 · Probing OWASP Agentic Top-10, Patient-Zero Contagion & Edge Firewall on {target_topology.title()}…",
                pct=88,
                topology=target_topology,
            )
            audit_summary, patches = await run_customer_security_audit(
                team_spec=spec,
                tasks=tasks,
                scope=scope,
                topology=target_topology,
                routing_mode=target_routing,
                prompt_mode=target_prompt,
                execute_mission=_exec,
            )
            workflow.security_audit = audit_summary
            workflow.proposed_patches = patches
            workflow.record_progress(
                "step6_gate4_ready",
                "Security & Contagion audit complete — awaiting Gate 4 patch approval.",
                pct=96,
                topology=target_topology,
                done=True,
            )
            workflow.stage = "step6_gate4_patches"
            workflow.updated_at = datetime.now(UTC)
            return workflow

        # Pipeline A (Optimizer only): skip Gate 4 and produce Step 7 Verdict for Gate 5
        workflow.recommendation = build_executive_recommendation(workflow)
        workflow.record_progress(
            "step7_ready",
            "Simulation complete — Executive Report Card ready.",
            pct=100,
            topology=target_topology,
            done=True,
        )
        workflow.stage = "step7_gate5_verdict"
        workflow.updated_at = datetime.now(UTC)
        return workflow

    except Exception as exc:
        workflow.error = f"{type(exc).__name__}: {exc}"
        workflow.stage = "error"
        workflow.updated_at = datetime.now(UTC)
        return workflow


class WorkflowManager:
    """In-memory store & async runner for customer 8-step workflows."""

    def __init__(
        self,
        broker: MissionBroker,
        *,
        history: int = 50,
        allowed_repo_roots: list[str | Path] | None = None,
    ) -> None:
        self.broker = broker
        self.history = history
        self.allowed_repo_roots = allowed_repo_roots
        self._workflows: OrderedDict[str, CustomerWorkflow] = OrderedDict()
        self._tasks: dict[str, asyncio.Task[CustomerWorkflow]] = {}

    def create(
        self, team_spec: TeamSpec, tasks: list[CustomerTask] | None = None
    ) -> CustomerWorkflow:
        wf = CustomerWorkflow(team_spec=team_spec, tasks=list(tasks or []))
        self._workflows[wf.workflow_id] = wf
        while len(self._workflows) > self.history:
            oldest = next(iter(self._workflows))
            if self._workflows[oldest].stage != "running":
                self._workflows.pop(oldest)
            else:
                break
        return wf

    def get(self, workflow_id: str) -> CustomerWorkflow:
        try:
            return self._workflows[workflow_id]
        except KeyError:
            raise KeyError(f"workflow '{workflow_id}' not found") from None

    def list(self) -> list[CustomerWorkflow]:
        return list(reversed(self._workflows.values()))

    def launch(self, workflow_id: str) -> CustomerWorkflow:
        wf = self.get(workflow_id)
        wf.require_execution_gates()
        runner = self.broker.runner
        wf.stage = "running"
        task = asyncio.create_task(
            run_workflow_pipeline(
                wf,
                skills_dir=runner.skills.skills_dir,
                principles_dir=runner.principles.principles_dir,
                db_path=runner.db_path,
                ollama_url=runner.ollama_url,
                mock_latency_ms=runner.mock_latency_ms,
                broker=self.broker,
            )
        )
        self._tasks[workflow_id] = task
        return wf

    async def wait(self, workflow_id: str) -> CustomerWorkflow:
        task = self._tasks.get(workflow_id)
        if task is not None:
            await asyncio.shield(task)
        return self.get(workflow_id)

    def submit_gate4(
        self,
        workflow_id: str,
        *,
        approved_patch_ids: list[str],
        reviewer: str = "owner",
        notes: str = "",
    ) -> CustomerWorkflow:
        wf = self.get(workflow_id)
        wf.decide_gate4_patches(
            approved_patch_ids=approved_patch_ids, reviewer=reviewer, notes=notes
        )
        wf.recommendation = build_executive_recommendation(wf)
        wf.stage = "step7_gate5_verdict"
        wf.updated_at = datetime.now(UTC)
        return wf

    def submit_gate5(
        self,
        workflow_id: str,
        *,
        approved: bool,
        reviewer: str = "owner",
        notes: str = "",
    ) -> CustomerWorkflow:
        wf = self.get(workflow_id)
        wf.decide_gate5_change(approved=approved, reviewer=reviewer, notes=notes)
        return wf

    async def shutdown(self) -> None:
        running = [t for t in self._tasks.values() if not t.done()]
        for t in running:
            t.cancel()
        if running:
            await asyncio.gather(*running, return_exceptions=True)
