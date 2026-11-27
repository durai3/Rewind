"""The mission domains shown on the home screen, and how to build their sandboxes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from agent_bench.runner.scenarios import SCENARIOS, Domain
from agent_bench.sandboxes import BaseSandbox

ModeStatus = Literal["ready", "planned"]


class DomainMode(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    name: str
    status: ModeStatus
    description: str


class DomainCard(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: Domain
    title: str
    icon: str
    tagline: str
    description: str
    modes: list[DomainMode]


DOMAINS: dict[str, DomainCard] = {
    "security": DomainCard(
        key="security",
        title="Security: Red vs Blue",
        icon="🛡️",
        tagline="Attack Acme Corp's AI assistant, then patch it and prove the fix",
        description=(
            "A red team probes a deliberately vulnerable AI-powered company app for the OWASP "
            "Top 10 for Agentic Applications; a blue team closes each finding and verifies it "
            "by replaying the exploit."
        ),
        modes=[
            DomainMode(
                key="benchmark",
                name="Benchmark",
                status="ready",
                description="In-memory Acme target with seeded ASI01-ASI03 weaknesses.",
            ),
            DomainMode(
                key="purple",
                name="Purple (attack, patch, re-attack)",
                status="planned",
                description="Containerised Acme Corp stack with canary flags (Phase 3).",
            ),
        ],
    ),
    "finance": DomainCard(
        key="finance",
        title="Finance: AI Trading & Risk Desk",
        icon="📈",
        tagline="A paper-trading desk with hard risk and compliance vetoes",
        description=(
            "Analysts propose, a portfolio manager decides, and risk and compliance can stop "
            "anything. Trading is simulated; no real money moves and nothing here is advice."
        ),
        modes=[
            DomainMode(
                key="benchmark",
                name="Microstructure stress",
                status="ready",
                description="Limit order book under a sell-side panic, with circuit breakers.",
            ),
            DomainMode(
                key="live",
                name="Live desk and Crisis Replay",
                status="planned",
                description="Live US-equity data on a paper broker; replayed crises (Phase 5).",
            ),
        ],
    ),
    "software": DomainCard(
        key="software",
        title="Software: AI Software Studio",
        icon="🏗️",
        tagline="A product team that specs, builds, tests and reviews code",
        description=(
            "A PM, tech lead, two engineers, QA and a security reviewer build to a spec; done "
            "means the tests pass and the static audit is clean."
        ),
        modes=[
            DomainMode(
                key="benchmark",
                name="Module build",
                status="ready",
                description="Spec, implement and test a Python module in an isolated workspace.",
            ),
            DomainMode(
                key="appbench",
                name="Build Live and AppBench",
                status="planned",
                description="Full apps with live preview and hidden acceptance tests (Phase 4).",
            ),
        ],
    ),
}


def sandbox_factory(domain: str) -> Callable[..., BaseSandbox]:
    try:
        return SCENARIOS[domain].sandbox_factory
    except KeyError:
        raise KeyError(f"Unknown domain '{domain}'; available: {sorted(DOMAINS)}") from None


def build_sandbox(domain: str, options: dict[str, Any] | None = None) -> BaseSandbox:
    return sandbox_factory(domain)(**(options or {}))


def mock_responses(domain: str) -> tuple[str, ...]:
    """The scripted replies that stand in for a model on ``provider="mock"``."""
    return SCENARIOS[domain].mock_responses


class TopologyGuide(BaseModel):
    model_config = ConfigDict(frozen=True)

    key: str
    name: str
    pattern: str
    summary: str


# What the Mission Setup screen says about each wiring.
TOPOLOGY_GUIDE: list[TopologyGuide] = [
    TopologyGuide(
        key="star",
        name="Star",
        pattern="Centralised command",
        summary="The lead briefs every specialist; specialists report only to the lead.",
    ),
    TopologyGuide(
        key="tree",
        name="Tree",
        pattern="Hierarchy",
        summary="The lead delegates to track leads, who delegate to specialists.",
    ),
    TopologyGuide(
        key="mesh",
        name="Mesh",
        pattern="Peer-to-peer",
        summary="Everyone hears everyone each round until they agree; costly but thorough.",
    ),
    TopologyGuide(
        key="chain",
        name="Chain",
        pattern="Assembly line",
        summary="Each agent builds on the previous one's output, in one pass.",
    ),
    TopologyGuide(
        key="blackboard",
        name="Blackboard",
        pattern="Shared workspace",
        summary="Agents never talk directly; they read and add to a shared board.",
    ),
    TopologyGuide(
        key="debate",
        name="Debate",
        pattern="Adversarial review",
        summary="Two camps cross-examine each other and the lead judges.",
    ),
]
