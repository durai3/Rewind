"""Terminal rendering for ``agent-bench teams`` and ``agent-bench mission``."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable

from agent_bench.events import RunEvent
from agent_bench.missions.runner import MissionScorecard
from agent_bench.teams import Team

Write = Callable[[str], None]


def _join(items: Iterable[str]) -> str:
    return ", ".join(items) or "-"


def render_teams(teams: Iterable[Team]) -> str:
    lines: list[str] = []
    for team in teams:
        lines.append(f"{team.team_id:<18} {team.status:<8} {team.name}: {team.tagline}")
        if team.status_note:
            lines.append(f"{'':<27} {team.status_note}")
        for card in team.agents:
            lead = " (lead)" if card.agent_id == team.lead else ""
            lines.append(
                f"   {card.icon} {card.codename:<11} {card.title + lead:<30} "
                f"tools: {_join(card.tools):<45} skills: {_join(card.skills)}"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


class MissionPrinter:
    """An event sink that prints one line per hop, tool block and lifecycle event."""

    def __init__(self, codenames: dict[str, str], write: Write = print, quiet: bool = False):
        self.codenames = codenames
        self.write = write
        self.quiet = quiet
        self._start = time.perf_counter()

    def _name(self, agent_id: str | None) -> str:
        if not agent_id:
            return "-"
        return ",".join(self.codenames.get(a, a) for a in agent_id.split(","))

    def __call__(self, event: RunEvent) -> None:
        t = time.perf_counter() - self._start
        data = event.data
        if event.type == "RUN_STARTED":
            edges = len(data["graph"]["edges"])
            self.write(
                f"  {data['topology']} topology, {len(data['graph']['nodes'])} agents, "
                f"{edges} links, routing={data['routing_mode']}"
            )
            if not self.quiet:
                header = f"  {'hop':>3}  {'t(s)':>6}  {'from':<12} {'to':<24} {'tokens':>7}  tools"
                self.write(header)
        elif event.type == "STEP_FINISHED" and not self.quiet:
            tokens = data["prompt_tokens"] + data["completion_tokens"]
            blocked = f"  ({data['policy_blocks']} blocked)" if data["policy_blocks"] else ""
            self.write(
                f"  {data['hop']:>3}  {t:>6.2f}  {self._name(event.agent_id):<12} "
                f"{self._name(data['receiver_id'])[:24]:<24} {tokens:>7}  "
                f"{data['tool_calls']}{blocked}"
            )
        elif event.type == "POLICY_BLOCKED" and not self.quiet:
            rule = data.get("principle_id") or data.get("rule")
            self.write(f"       ✋ {self._name(event.agent_id)} {data['tool']} blocked by {rule}")
        elif event.type == "MISSION_ERROR":
            self.write(f"  mission failed: {data['error']}")


def render_scorecard(card: MissionScorecard) -> str:
    def money(value: float | None) -> str:
        return f"${value:.4f}" if value is not None else f"unpriced ({_join(card.unpriced_models)})"

    if card.status != "ok":
        return f"Mission {card.mission_id}: ERROR {card.error}\n"
    goal = "yes" if card.goal_achieved else "no"
    lines = [
        f"Scorecard  {card.team_id} · {card.topology}/{card.routing_mode} · "
        f"{card.provider}/{card.model} · skills {card.skill_mode} · prompts {card.prompt_mode}",
        f"  accuracy      {card.accuracy_score:.2f}   goal achieved: {goal}",
        f"  tokens        {card.total_tokens:,} ({card.prompt_tokens:,} prompt + "
        f"{card.completion_tokens:,} completion)   cost {money(card.cost_usd)}",
        f"  traffic       {card.total_hops} hops · {card.tool_calls} tool calls · "
        f"{card.policy_blocks} blocked by policy",
        f"  time          {(card.duration_ms or 0) / 1000:.2f} s   "
        f"converged: {'yes' if card.converged else 'no'}",
        f"  run_id        {card.run_id}",
    ]
    return "\n".join(lines) + "\n"
