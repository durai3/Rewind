"""System-One decision router (RQ2: Jev / OpenJev-style single-pass routing).

Unlike ``llm`` coordination (which generates multi-paragraph delegation prose for
every specialist or runs full-team broadcast rounds) and ``deterministic``
coordination (zero-token rule fan-out with no task judgement), ``decision``
routing invokes a fast, single-pass classifier call (``temperature=0.0``,
``max_output_tokens <= 48``, no tool schemas, zero reasoning prose) to:

- select which specialist seat(s) to activate in Star, Tree and Blackboard;
- decide whether Blackboard has reached sufficiency (``stop=True``);
- run lightweight intermediate consensus checks in Debate while reserving full
  generative reasoning strictly for the final verdict.

Every decision call is accounted on the run's ``RunContext`` ledger and span tree
so token bills, per-seat USD pricing (including dedicated ``decision_compute``
models such as OpenJev on vLLM or Gemini Flash-Lite), and the Mission Control
scrubber remain exact.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from opentelemetry import trace
from opentelemetry.trace import Status, StatusCode, Tracer

from agent_bench.agent import TRACER_NAME, Participant, TokenBudget
from agent_bench.config import FrameworkConfig
from agent_bench.llm import BaseLLMProvider, ChatMessage, create_llm_provider

if TYPE_CHECKING:
    from agent_bench.topologies.base import RunContext

DECISION_MAX_TOKENS = 48
DECISION_TEMPERATURE = 0.0
ROLE_SNIPPET_CHARS = 140
CONTEXT_SNIPPET_CHARS = 800

_STOP_WORDS = frozenset({"STOP", "CONSENSUS", "DONE", "COMPLETE"})
_JSON_OBJ_RE = re.compile(r"\{[^{}]*\}", re.DOTALL)


@dataclass(frozen=True)
class DecisionChoice:
    selected: list[str]
    stop: bool = False
    confidence: float | None = None
    fallback: bool = False
    raw: str = ""


def _one_line(text: str, limit: int = ROLE_SNIPPET_CHARS) -> str:
    compact = " ".join(text.split())
    return compact if len(compact) <= limit else compact[: limit - 3] + "..."


def _parse_json_object(text: str) -> dict[str, Any] | None:
    stripped = text.strip()
    for candidate in (stripped, *(m.group(0) for m in _JSON_OBJ_RE.finditer(stripped))):
        try:
            parsed = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def parse_route_decision(
    raw: str,
    candidates: Sequence[str],
    *,
    max_picks: int | None = None,
    allow_stop: bool = False,
) -> DecisionChoice:
    """Parse a System-One classifier output into validated candidate IDs."""
    valid = list(candidates)
    valid_map = {cid.lower(): cid for cid in valid}
    obj = _parse_json_object(raw)

    confidence: float | None = None
    if obj is not None:
        raw_conf = obj.get("confidence")
        if isinstance(raw_conf, int | float) and not isinstance(raw_conf, bool):
            confidence = max(0.0, min(1.0, float(raw_conf)))
        if allow_stop and bool(obj.get("stop") or obj.get("consensus")):
            return DecisionChoice(
                selected=[], stop=True, confidence=confidence, fallback=False, raw=raw
            )
        picked_raw = obj.get("selected") or obj.get("routes") or obj.get("next")
        if isinstance(picked_raw, str):
            picked_items = [s.strip() for s in picked_raw.split(",")]
        elif isinstance(picked_raw, list):
            picked_items = [str(s).strip() for s in picked_raw]
        else:
            picked_items = []
        if any(item.upper() == "ALL" for item in picked_items):
            chosen = valid[:max_picks] if max_picks else list(valid)
            return DecisionChoice(selected=chosen, confidence=confidence, raw=raw)
        chosen = []
        for item in picked_items:
            cid = valid_map.get(item.lower())
            if cid and cid not in chosen:
                chosen.append(cid)
        if chosen:
            return DecisionChoice(
                selected=chosen[:max_picks] if max_picks else chosen,
                confidence=confidence,
                raw=raw,
            )

    head_token = (
        raw.strip().lstrip("*_#>`\"' ").split(maxsplit=1)[0].rstrip(".,:;!").upper()
        if raw.strip()
        else ""
    )
    if allow_stop and head_token in _STOP_WORDS:
        return DecisionChoice(selected=[], stop=True, confidence=confidence, raw=raw)
    if head_token == "ALL":
        chosen = valid[:max_picks] if max_picks else list(valid)
        return DecisionChoice(selected=chosen, confidence=confidence, raw=raw)

    matched: list[str] = []
    for cid in valid:
        if re.search(rf"(?<![A-Za-z0-9_.-]){re.escape(cid)}(?![A-Za-z0-9_.-])", raw, re.IGNORECASE):
            matched.append(cid)
    if matched:
        return DecisionChoice(
            selected=matched[:max_picks] if max_picks else matched,
            confidence=confidence,
            raw=raw,
        )

    fallback_picks = valid[:max_picks] if max_picks else list(valid)
    return DecisionChoice(
        selected=fallback_picks, confidence=confidence, fallback=True, raw=raw
    )


class DecisionRouter:
    """Fast one-pass route & consensus classifier shared across a topology run."""

    def __init__(
        self,
        config: FrameworkConfig,
        coordinator: Participant,
        *,
        tracer: Tracer | None = None,
        provider: BaseLLMProvider | None = None,
    ) -> None:
        self.config = config
        self.coordinator = coordinator
        self.tracer = (
            tracer or getattr(coordinator, "tracer", None) or trace.get_tracer(TRACER_NAME)
        )
        self._owned_provider: BaseLLMProvider | None = None

        coord_provider: BaseLLMProvider | None = getattr(coordinator, "llm_provider", None)
        if provider is not None:
            self.provider = provider
        elif config.decision_compute is not None:
            resolved = config.decision_compute.resolve(config.base_compute_layer)
            self._owned_provider = create_llm_provider(resolved)
            self.provider = self._owned_provider
        elif coord_provider is not None:
            self.provider = coord_provider
        else:
            self._owned_provider = create_llm_provider(config.base_compute_layer)
            self.provider = self._owned_provider

    async def aclose(self) -> None:
        if self._owned_provider is not None:
            await self._owned_provider.aclose()
            self._owned_provider = None

    async def _classify(
        self,
        run: RunContext,
        *,
        actor_id: str,
        sender_id: str,
        receiver_id: str,
        round_no: int,
        system: str,
        user: str,
        format_label: Any,
    ) -> tuple[str, Any]:
        run.budget.check()
        coord_budget: TokenBudget | None = getattr(self.coordinator, "token_budget", None)
        if coord_budget is not None and coord_budget is not run.budget:
            coord_budget.check()

        with self.tracer.start_as_current_span("agent.act") as span:
            span.set_attributes(
                {
                    "run_id": run.run_id,
                    "agent_id": actor_id,
                    "sender_id": sender_id,
                    "adapter_type": "decision_router",
                    "model": self.provider.model,
                    "input_preview": _one_line(user, 256),
                }
            )
            response = await self.provider.generate(
                [
                    ChatMessage(role="system", content=system),
                    ChatMessage(role="user", content=user),
                ],
                temperature=DECISION_TEMPERATURE,
                max_output_tokens=DECISION_MAX_TOKENS,
            )
            if coord_budget is not None and coord_budget is not run.budget:
                coord_budget.consume(response.total_tokens)
            parsed, summary_text, actual_receiver = format_label(response.content, receiver_id)
            span.set_attributes(
                {
                    "model": response.model,
                    "prompt_tokens": response.prompt_tokens,
                    "completion_tokens": response.completion_tokens,
                    "latency_ms": response.latency_ms,
                    "output_preview": _one_line(summary_text, 256),
                }
            )
            span.set_status(Status(StatusCode.OK))
            ctx = span.get_span_context()
            span_id = format(ctx.span_id, "016x") if ctx.is_valid else None

        run.record_decision(
            agent_id=actor_id,
            sender_id=sender_id,
            receiver_id=actual_receiver,
            round_no=round_no,
            content=summary_text,
            model=response.model,
            prompt_tokens=response.prompt_tokens,
            completion_tokens=response.completion_tokens,
            latency_ms=response.latency_ms,
            span_id=span_id,
        )
        return response.content, parsed

    async def select_routes(
        self,
        run: RunContext,
        *,
        actor_id: str,
        candidates: Mapping[str, Participant],
        task: str,
        sender_id: str,
        receiver_id: str | None = None,
        round_no: int = 1,
        max_picks: int | None = None,
        allow_stop: bool = False,
        context_summary: str = "",
        prefer_unseen: Sequence[str] = (),
    ) -> DecisionChoice:
        """Pick which candidate agent(s) should act next in one zero-prose pass."""
        candidate_ids = list(candidates)
        pick_rule = (
            f"up to {max_picks} candidate ID(s)" if max_picks else "the relevant candidate ID(s)"
        )
        stop_rule = (
            ' Set "stop": true if the current workspace already answers the task.'
            if allow_stop
            else ""
        )
        system = (
            "You are a System-One decision router. Do NOT write prose or reasoning. "
            f"Select {pick_rule} from the candidate list and reply ONLY with JSON: "
            '{"selected": ["<agent_id>"], "stop": false, "confidence": 0.9}.' + stop_rule
        )
        roster = "\n".join(
            f"- {cid}: {_one_line(agent.role_description or cid)}"
            for cid, agent in candidates.items()
        )
        parts = [f"Task: {_one_line(task, 500)}"]
        if context_summary:
            parts.append(f"Current state:\n{context_summary[-CONTEXT_SNIPPET_CHARS:]}")
        parts.append(f"Candidates:\n{roster}")
        user = "\n\n".join(parts)

        ordered_for_fallback = (
            [*prefer_unseen, *(c for c in candidate_ids if c not in prefer_unseen)]
            if prefer_unseen
            else candidate_ids
        )

        def _label(raw: str, default_rx: str) -> tuple[DecisionChoice, str, str]:
            choice = parse_route_decision(
                raw,
                ordered_for_fallback,
                max_picks=max_picks,
                allow_stop=allow_stop,
            )
            if choice.stop:
                label = "[DECISION] stop=true (consensus)"
                rx = default_rx
            else:
                conf = f" conf={choice.confidence:.2f}" if choice.confidence is not None else ""
                label = f"[DECISION] route -> {', '.join(choice.selected)}{conf}"
                rx = receiver_id or ",".join(choice.selected)
            return choice, label, rx

        _, choice = await self._classify(
            run,
            actor_id=actor_id,
            sender_id=sender_id,
            receiver_id=receiver_id or ",".join(candidate_ids),
            round_no=round_no,
            system=system,
            user=user,
            format_label=_label,
        )
        return choice

    async def check_consensus(
        self,
        run: RunContext,
        *,
        judge_id: str,
        task: str,
        positions: Mapping[str, str],
        sender_id: str,
        receiver_id: str,
        round_no: int,
    ) -> tuple[bool, str]:
        """One-pass Debate check: have debaters converged, or who leads so far?"""
        debaters = list(positions)
        system = (
            "You are a System-One debate gatekeeper. Do NOT write an essay. "
            "Reply ONLY with JSON: "
            '{"consensus": true|false, "strongest": "<debater_id>", "confidence": 0.9}.'
        )
        digest = "\n".join(
            f"- {did}: {_one_line(text, 220)}" for did, text in positions.items()
        )
        user = f"Task: {_one_line(task, 400)}\n\nRound {round_no} positions:\n{digest}"

        def _label(raw: str, default_rx: str) -> tuple[tuple[bool, str], str, str]:
            obj = _parse_json_object(raw)
            agreed = False
            strongest = debaters[0]
            if obj is not None:
                agreed = bool(obj.get("consensus"))
                cand = str(obj.get("strongest") or "").strip()
                for did in debaters:
                    if did.lower() == cand.lower():
                        strongest = did
                        break
            else:
                head = raw.strip().lstrip("*_#>`\"' ").upper()
                agreed = head.startswith("CONSENSUS")
                for did in debaters:
                    if did.lower() in raw.lower():
                        strongest = did
                        break
            verdict = (
                f"[DECISION] consensus=true strongest={strongest}"
                if agreed
                else f"[DECISION] consensus=false strongest_so_far={strongest}"
            )
            return (agreed, strongest), verdict, default_rx

        _, parsed = await self._classify(
            run,
            actor_id=judge_id,
            sender_id=sender_id,
            receiver_id=receiver_id,
            round_no=round_no,
            system=system,
            user=user,
            format_label=_label,
        )
        return parsed
