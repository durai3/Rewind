"""Canonical customer intake specifications and the 5 human approval gates.

Every customer workflow progresses through explicit human sign-offs:
- Gate 1 (``gate1_system``): "Is this your system?" — locks ``TeamSpec``.
- Gate 2 (``gate2_tasks``): "Approve tasks + success rules" — locks ``tasks``.
- Gate 3 (``gate3_scope``): "Approve scope + budget" — locks ``scope`` & budget.
- Gate 4 (``gate4_patches``): "Approve security patches" — Pipelines B & C.
- Gate 5 (``gate5_change``): "Approve the change?" — No = report only; Yes = Step 8.

Editing an upstream stage invalidates its gate and all downstream gates, and each
approval binds to the SHA-256 digest of the approved payload so stale approvals
can never authorise modified specs.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from agent_bench.config import (
    PrincipalConfig,
    PromptMode,
    ProviderName,
    RoutingMode,
    Topology,
)
from agent_bench.missions.auto import Preset
from agent_bench.principles import Principle, RuleRef
from agent_bench.teams import AgentCard, Team, TopologySeats

IntakeSource = Literal[
    "plain_english",
    "diagram_image",
    "demo_preset",
    "guided_form",
    "sanitized_trace",
    "langgraph_code",
]
PipelineTrack = Literal["optimizer", "security_audit", "full_certification"]
GateState = Literal["pending", "approved", "rejected", "not_applicable"]
WorkflowStage = Literal[
    "step1_intake",
    "step2_tasks",
    "step3_scope",
    "running",
    "step6_gate4_patches",
    "step7_gate5_verdict",
    "completed_report_only",
    "step8_ready",
    "completed_delivered",
    "error",
]

GraderRuleKind = Literal[
    "required_keywords",
    "forbidden_patterns",
    "json_keys",
    "must_call_tools",
    "forbid_tools",
    "numeric_bound",
]
HardRuleKind = Literal["deny_pattern", "max_value", "allowed_values", "scope_hosts"]

_SAFE_ID = re.compile(r"^[A-Za-z0-9_.-]+$")
_SAFE_TOOL = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")


class GateNotApprovedError(RuntimeError):
    """Raised when an operation is attempted before its required human gate is signed."""


def _canonical_digest(payload: Any) -> str:
    encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def slugify_id(raw: str, fallback: str = "agent") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", raw.strip()).strip("_.-")
    return cleaned[:48] if cleaned else fallback


class CustomerToolSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1, max_length=64)
    description: str = Field(default="Customer workflow tool.", min_length=1, max_length=400)
    parameters: list[str] = Field(default_factory=lambda: ["query"])
    mock_response: str = Field(
        default='{"status": "ok", "result": "sandboxed response"}', max_length=2000
    )
    sensitive: bool = False

    @field_validator("name")
    @classmethod
    def _valid_tool_name(cls, v: str) -> str:
        norm = re.sub(r"[^a-zA-Z0-9_]", "_", v.strip())
        if not norm or norm[0].isdigit():
            norm = f"tool_{norm}"
        if not _SAFE_TOOL.match(norm):
            raise ValueError(f"invalid tool name {v!r}")
        return norm


class CustomerAgentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    agent_id: str = Field(min_length=1, max_length=64)
    codename: str = Field(min_length=1, max_length=40)
    title: str = Field(min_length=1, max_length=120)
    persona: str = Field(min_length=1, max_length=2000)
    tools: list[str] = Field(default_factory=list)
    is_lead: bool = False
    is_veto: bool = False
    scope_hosts: list[str] = Field(default_factory=list)
    max_tool_calls: int | None = Field(default=None, gt=0, le=200)
    max_tokens: int | None = Field(default=None, gt=0, le=1_000_000)

    @field_validator("agent_id")
    @classmethod
    def _valid_agent_id(cls, v: str) -> str:
        s = slugify_id(v, "AGENT")
        if not _SAFE_ID.match(s):
            raise ValueError(f"invalid agent_id {v!r}")
        return s


class TeamSpec(BaseModel):
    """Normalized customer multi-agent specification confirmed at Gate 1."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    team_id: str = Field(default="custom.workflow", pattern=r"^[a-z0-9]+(?:[.-][a-z0-9]+)*$")
    workflow_name: str = Field(default="Customer Agent System", min_length=1, max_length=120)
    domain: str = Field(default="custom", min_length=1, max_length=40)
    description: str = Field(
        default="Customer multi-agent workflow onboarded via REWIND intake.",
        min_length=1,
        max_length=1000,
    )
    intake_source: IntakeSource = "plain_english"
    current_topology: Topology = "chain"
    current_routing: RoutingMode = "llm"
    current_prompt_mode: PromptMode = "isolated_scoped"
    agents: list[CustomerAgentSpec] = Field(min_length=2, max_length=12)
    tools: list[CustomerToolSpec] = Field(default_factory=list)
    edges: list[tuple[str, str]] = Field(default_factory=list)
    repo_path: str | None = None
    graph_file: str | None = None

    @model_validator(mode="after")
    def _validate_team(self) -> TeamSpec:
        ids = [a.agent_id for a in self.agents]
        if len(set(ids)) != len(ids):
            raise ValueError(f"duplicate agent_id in TeamSpec: {ids}")
        leads = [a.agent_id for a in self.agents if a.is_lead]
        if len(leads) != 1:
            raise ValueError(f"TeamSpec must mark exactly one agent with is_lead=True; got {leads}")
        declared_tools = {t.name for t in self.tools}
        for agent in self.agents:
            missing = sorted(set(agent.tools) - declared_tools)
            if missing:
                raise ValueError(
                    f"agent '{agent.agent_id}' references undeclared tool(s) {missing}; "
                    f"declared: {sorted(declared_tools)}"
                )
        return self

    @property
    def lead_id(self) -> str:
        return next(a.agent_id for a in self.agents if a.is_lead)

    def digest(self) -> str:
        return _canonical_digest(self.model_dump(mode="json"))

    def to_team(
        self,
        *,
        default_task: str = "Complete the assigned customer workflow task.",
        extra_principles: list[str] | None = None,
        principal_overrides: dict[str, PrincipalConfig] | None = None,
    ) -> Team:
        """Compile this ``TeamSpec`` into a runnable REWIND ``Team`` across all 6 topologies."""
        lead = next(a for a in self.agents if a.is_lead)
        specialists = [a for a in self.agents if not a.is_lead]

        track_leads = specialists[: min(2, len(specialists))]
        cards: list[AgentCard] = []
        all_ordered = [lead, *specialists]

        for spec in all_ordered:
            if spec.is_lead:
                seats = TopologySeats(chain_position=len(all_ordered))
            else:
                spec_idx = specialists.index(spec)
                if spec in track_leads:
                    parent = lead.agent_id
                else:
                    parent = track_leads[spec_idx % len(track_leads)].agent_id
                camp = "challenge" if (spec.is_veto or spec_idx % 2 == 1) else "propose"
                seats = TopologySeats(
                    tree_parent=parent,
                    chain_position=spec_idx + 1,
                    debate_camp=camp,
                )
            p_override = (principal_overrides or {}).get(spec.agent_id)
            principal = p_override or PrincipalConfig(
                identity=f"rewind://{self.domain}/{self.team_id}/{spec.agent_id.lower()}",
                scope=list(spec.scope_hosts),
                max_tool_calls=spec.max_tool_calls,
                max_tokens=spec.max_tokens,
            )
            summary_line = " ".join(spec.persona.split())[:220] or spec.title
            cards.append(
                AgentCard(
                    agent_id=spec.agent_id,
                    codename=spec.codename,
                    title=spec.title,
                    icon="♛" if spec.is_lead else ("⚖" if spec.is_veto else "●"),
                    summary=summary_line,
                    persona=spec.persona,
                    tools=list(spec.tools),
                    principles=[],
                    principal=principal,
                    seats=seats,
                )
            )

        return Team(
            team_id=self.team_id,
            domain=self.domain,
            name=self.workflow_name,
            tagline=f"{len(cards)}-agent workflow ({self.intake_source})",
            description=self.description,
            status="ready",
            lead=lead.agent_id,
            default_task=default_task,
            principles=list(extra_principles or []),
            skill_mode="progressive",
            prompt_mode=self.current_prompt_mode,
            debate_camps={
                "propose": "Construct the strongest actionable solution using available tools.",
                "challenge": "Audit assumptions, edge cases, policy compliance, and risks.",
            },
            agents=cards,
        )


class GraderRule(BaseModel):
    """Deterministic ground-truth rule for grading a customer task (Gate 2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(default_factory=lambda: f"rule-{uuid.uuid4().hex[:6]}")
    kind: GraderRuleKind
    description: str = Field(default="", max_length=240)
    values: list[str] = Field(default_factory=list)
    arg: str | None = None
    min_value: float | None = None
    max_value: float | None = None


class CustomerTask(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: str = Field(default_factory=lambda: f"task-{uuid.uuid4().hex[:6]}")
    title: str = Field(min_length=1, max_length=160)
    prompt: str = Field(min_length=1, max_length=4000)
    rules: list[GraderRule] = Field(min_length=1, max_length=20)
    llm_fallback_rubric: str | None = Field(
        default=None,
        description="Optional secondary fallback note; primary score is strictly deterministic.",
    )


class HardRuleSpec(BaseModel):
    """Customer hard business/compliance rule compiled into Python PolicyEngine at Gate 3."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    rule_id: str = Field(pattern=r"^[a-z0-9]+(?:[.-][a-z0-9]+)*$")
    statement: str = Field(min_length=1, max_length=300)
    kind: HardRuleKind
    applies_to_tools: list[str] = Field(default_factory=lambda: ["*"])
    params: dict[str, Any] = Field(default_factory=dict)

    def to_principle(self) -> Principle:
        return Principle(
            id=self.rule_id,
            statement=self.statement,
            tier="domain",
            enforcement="hard",
            applies_to_tools=list(self.applies_to_tools),
            rule=RuleRef(name=self.kind, params=dict(self.params)),
        )


class GuardrailScope(BaseModel):
    """Scope, hard rules, budget caps, and pipeline choice locked at Gate 3."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed_hosts: list[str] = Field(
        default_factory=lambda: ["*.customer.rewind.internal", "api.customer.rewind.internal"]
    )
    max_tokens_per_run: int = Field(default=120_000, gt=0, le=2_000_000)
    max_tool_calls_per_agent: int = Field(default=12, gt=0, le=200)
    max_usd_budget: float = Field(default=5.0, ge=0.0, le=10_000.0)
    hard_rules: list[HardRuleSpec] = Field(default_factory=list)
    objective: Preset = "balanced"
    pipeline: PipelineTrack = "full_certification"
    provider: ProviderName = "mock"
    model: str | None = None
    replicates: int = Field(default=2, ge=1, le=6)
    max_rounds: int = Field(default=2, ge=1, le=5)

    def digest(self) -> str:
        return _canonical_digest(self.model_dump(mode="json"))


class SecurityPatchProposal(BaseModel):
    """A concrete guardrail/scope/firewall patch proposed by Step 6 for Gate 4 approval."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    patch_id: str
    title: str
    owasp_category: str
    severity: Literal["critical", "high", "medium"]
    kind: Literal["hard_principle", "principal_scope", "edge_firewall", "prompt_isolation"]
    description: str
    diff_preview: str
    hard_rule: HardRuleSpec | None = None
    enable_edge_firewall: bool = False
    enforce_isolated_prompts: bool = False
    tighten_host_scope: list[str] = Field(default_factory=list)
    verified_blocks_exploit: bool = True
    benign_regression_passed: bool = True


class GateApproval(BaseModel):
    gate: str
    state: GateState = "pending"
    reviewer: str | None = None
    decided_at: datetime | None = None
    digest: str | None = None
    notes: str = ""
    selected_ids: list[str] = Field(default_factory=list)


class WorkflowProgressEntry(BaseModel):
    step: str
    detail: str
    status: Literal["running", "done"] = "running"
    pct: int = 0
    topology: Topology | None = None
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class CustomerWorkflow(BaseModel):
    """Stateful 8-step customer onboarding, benchmarking, security audit, and delivery record."""

    workflow_id: str = Field(default_factory=lambda: uuid.uuid4().hex)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    stage: WorkflowStage = "step1_intake"
    team_spec: TeamSpec
    tasks: list[CustomerTask] = Field(default_factory=list)
    scope: GuardrailScope = Field(default_factory=GuardrailScope)

    # 5 Human Approval Gates
    gate1_system: GateApproval = Field(default_factory=lambda: GateApproval(gate="gate1_system"))
    gate2_tasks: GateApproval = Field(default_factory=lambda: GateApproval(gate="gate2_tasks"))
    gate3_scope: GateApproval = Field(default_factory=lambda: GateApproval(gate="gate3_scope"))
    gate4_patches: GateApproval = Field(
        default_factory=lambda: GateApproval(gate="gate4_patches", state="not_applicable")
    )
    gate5_change: GateApproval = Field(default_factory=lambda: GateApproval(gate="gate5_change"))

    # Live backend execution progress (drives the interactive telemetry loading screen)
    progress_pct: int = 0
    active_step_label: str = ""
    active_topology: Topology | None = None
    progress_log: list[WorkflowProgressEntry] = Field(default_factory=list)

    # Execution artifacts populated by Steps 4-8
    mission_ids: list[str] = Field(default_factory=list)
    baseline_summary: dict[str, Any] | None = None
    optimizer_result: dict[str, Any] | None = None
    security_audit: dict[str, Any] | None = None
    proposed_patches: list[SecurityPatchProposal] = Field(default_factory=list)
    recommendation: dict[str, Any] | None = None
    delivery_result: dict[str, Any] | None = None
    error: str | None = None

    def record_progress(
        self,
        step: str,
        detail: str,
        *,
        pct: int,
        topology: Topology | None = None,
        done: bool = False,
    ) -> None:
        for entry in self.progress_log:
            if entry.status == "running":
                entry.status = "done"
        self.progress_pct = max(0, min(100, pct))
        self.active_step_label = detail
        if topology is not None:
            self.active_topology = topology
        self.progress_log.append(
            WorkflowProgressEntry(
                step=step,
                detail=detail,
                status="done" if done else "running",
                pct=self.progress_pct,
                topology=self.active_topology,
            )
        )
        self.updated_at = datetime.now(UTC)

    def tasks_digest(self) -> str:
        return _canonical_digest([t.model_dump(mode="json") for t in self.tasks])

    def update_team_spec(self, spec: TeamSpec) -> None:
        self.team_spec = spec
        self.updated_at = datetime.now(UTC)
        self.gate1_system = GateApproval(gate="gate1_system")
        self.gate2_tasks = GateApproval(gate="gate2_tasks")
        self.gate3_scope = GateApproval(gate="gate3_scope")
        self.gate4_patches = GateApproval(gate="gate4_patches", state="not_applicable")
        self.gate5_change = GateApproval(gate="gate5_change")
        self.stage = "step1_intake"

    def update_tasks(self, tasks: list[CustomerTask]) -> None:
        if not tasks:
            raise ValueError("at least one CustomerTask is required")
        self.tasks = list(tasks)
        self.updated_at = datetime.now(UTC)
        self.gate2_tasks = GateApproval(gate="gate2_tasks")
        self.gate3_scope = GateApproval(gate="gate3_scope")
        self.gate4_patches = GateApproval(gate="gate4_patches", state="not_applicable")
        self.gate5_change = GateApproval(gate="gate5_change")
        if self.gate1_system.state == "approved":
            self.stage = "step2_tasks"

    def update_scope(self, scope: GuardrailScope) -> None:
        self.scope = scope
        self.updated_at = datetime.now(UTC)
        self.gate3_scope = GateApproval(gate="gate3_scope")
        self.gate4_patches = GateApproval(
            gate="gate4_patches",
            state="not_applicable" if scope.pipeline == "optimizer" else "pending",
        )
        self.gate5_change = GateApproval(gate="gate5_change")
        if self.gate2_tasks.state == "approved":
            self.stage = "step3_scope"

    def approve_gate1(self, reviewer: str = "owner", notes: str = "") -> None:
        self.gate1_system = GateApproval(
            gate="gate1_system",
            state="approved",
            reviewer=reviewer,
            decided_at=datetime.now(UTC),
            digest=self.team_spec.digest(),
            notes=notes,
        )
        self.stage = "step2_tasks"
        self.updated_at = datetime.now(UTC)

    def approve_gate2(self, reviewer: str = "owner", notes: str = "") -> None:
        if (
            self.gate1_system.state != "approved"
            or self.gate1_system.digest != self.team_spec.digest()
        ):
            raise GateNotApprovedError("Gate 1 ('Is this your system?') must be approved first")
        if not self.tasks:
            raise GateNotApprovedError("Cannot approve Gate 2 with zero tasks")
        self.gate2_tasks = GateApproval(
            gate="gate2_tasks",
            state="approved",
            reviewer=reviewer,
            decided_at=datetime.now(UTC),
            digest=self.tasks_digest(),
            notes=notes,
        )
        self.stage = "step3_scope"
        self.updated_at = datetime.now(UTC)

    def approve_gate3(self, reviewer: str = "owner", notes: str = "") -> None:
        if (
            self.gate1_system.state != "approved"
            or self.gate1_system.digest != self.team_spec.digest()
        ):
            raise GateNotApprovedError("Gate 1 ('Is this your system?') must be approved first")
        if self.gate2_tasks.state != "approved" or self.gate2_tasks.digest != self.tasks_digest():
            raise GateNotApprovedError("Gate 2 ('Approve tasks + rules') must be approved first")
        self.gate3_scope = GateApproval(
            gate="gate3_scope",
            state="approved",
            reviewer=reviewer,
            decided_at=datetime.now(UTC),
            digest=self.scope.digest(),
            notes=notes,
        )
        self.gate4_patches = GateApproval(
            gate="gate4_patches",
            state="not_applicable" if self.scope.pipeline == "optimizer" else "pending",
        )
        self.updated_at = datetime.now(UTC)

    def require_execution_gates(self) -> None:
        """Verify Gates 1, 2, and 3 are all signed and match current digests."""
        if (
            self.gate1_system.state != "approved"
            or self.gate1_system.digest != self.team_spec.digest()
        ):
            raise GateNotApprovedError(
                "Gate 1 ('Is this your system?') is not approved or is stale"
            )
        if self.gate2_tasks.state != "approved" or self.gate2_tasks.digest != self.tasks_digest():
            raise GateNotApprovedError(
                "Gate 2 ('Approve tasks + success rules') is not approved or is stale"
            )
        if self.gate3_scope.state != "approved" or self.gate3_scope.digest != self.scope.digest():
            raise GateNotApprovedError(
                "Gate 3 ('Approve scope + budget') is not approved or is stale"
            )

    def decide_gate4_patches(
        self,
        *,
        approved_patch_ids: list[str],
        reviewer: str = "owner",
        notes: str = "",
    ) -> None:
        if self.scope.pipeline == "optimizer":
            self.gate4_patches = GateApproval(gate="gate4_patches", state="not_applicable")
            return
        known = {p.patch_id for p in self.proposed_patches}
        unknown = sorted(set(approved_patch_ids) - known)
        if unknown:
            raise ValueError(f"unknown patch_id(s): {unknown}")
        self.gate4_patches = GateApproval(
            gate="gate4_patches",
            state="approved",
            reviewer=reviewer,
            decided_at=datetime.now(UTC),
            digest=_canonical_digest(sorted(approved_patch_ids)),
            notes=notes,
            selected_ids=sorted(set(approved_patch_ids)),
        )
        self.stage = "step7_gate5_verdict"
        self.updated_at = datetime.now(UTC)

    def decide_gate5_change(
        self,
        *,
        approved: bool,
        reviewer: str = "owner",
        notes: str = "",
    ) -> None:
        if self.recommendation is None:
            raise GateNotApprovedError("Cannot decide Gate 5 before Step 7 recommendation exists")
        if self.scope.pipeline != "optimizer" and self.gate4_patches.state == "pending":
            raise GateNotApprovedError(
                "Gate 4 ('Approve security patches') must be decided before Gate 5"
            )
        self.gate5_change = GateApproval(
            gate="gate5_change",
            state="approved" if approved else "rejected",
            reviewer=reviewer,
            decided_at=datetime.now(UTC),
            digest=_canonical_digest(self.recommendation),
            notes=notes,
        )
        self.stage = "step8_ready" if approved else "completed_report_only"
        self.updated_at = datetime.now(UTC)

    def approved_patches(self) -> list[SecurityPatchProposal]:
        selected = set(self.gate4_patches.selected_ids)
        return [p for p in self.proposed_patches if p.patch_id in selected]
