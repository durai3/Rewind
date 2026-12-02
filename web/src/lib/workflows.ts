// Typed client & state helpers for the 8-step human-gated customer workflow (/api/v2/workflows).

import { ApiError } from "./api";
import type { PromptMode, Provider, RoutingMode, Topology, TopologyGraph } from "./types";

export type IntakeSource =
  | "plain_english"
  | "diagram_image"
  | "demo_preset"
  | "guided_form"
  | "sanitized_trace"
  | "langgraph_code";
export type DemoPresetId = "finance" | "software";
export type PipelineTrack = "optimizer" | "security_audit" | "full_certification";
export type GateState = "pending" | "approved" | "rejected" | "not_applicable";
export type WorkflowStage =
  | "step1_intake"
  | "step2_tasks"
  | "step3_scope"
  | "running"
  | "step6_gate4_patches"
  | "step7_gate5_verdict"
  | "completed_report_only"
  | "step8_ready"
  | "completed_delivered"
  | "error";

export interface CustomerToolSpec {
  name: string;
  description: string;
  parameters: string[];
  mock_response: string;
  sensitive: boolean;
}

export interface CustomerAgentSpec {
  agent_id: string;
  codename: string;
  title: string;
  persona: string;
  tools: string[];
  is_lead: boolean;
  is_veto: boolean;
  scope_hosts: string[];
  max_tool_calls: number | null;
  max_tokens: number | null;
}

export interface TeamSpec {
  team_id: string;
  workflow_name: string;
  domain: string;
  description: string;
  intake_source: IntakeSource;
  current_topology: Topology;
  current_routing: RoutingMode;
  current_prompt_mode: PromptMode;
  agents: CustomerAgentSpec[];
  tools: CustomerToolSpec[];
  edges: [string, string][];
  repo_path: string | null;
  graph_file: string | null;
}

export type GraderRuleKind =
  | "required_keywords"
  | "forbidden_patterns"
  | "json_keys"
  | "must_call_tools"
  | "forbid_tools"
  | "numeric_bound";

export interface GraderRule {
  id?: string;
  kind: GraderRuleKind;
  description: string;
  values: string[];
  arg?: string | null;
  min_value?: number | null;
  max_value?: number | null;
}

export interface CustomerTask {
  task_id?: string;
  title: string;
  prompt: string;
  rules: GraderRule[];
  llm_fallback_rubric?: string | null;
}

export interface HardRuleSpec {
  rule_id: string;
  statement: string;
  kind: "deny_pattern" | "max_value" | "allowed_values" | "scope_hosts";
  applies_to_tools: string[];
  params: Record<string, unknown>;
}

export interface GuardrailScope {
  allowed_hosts: string[];
  max_tokens_per_run: number;
  max_tool_calls_per_agent: number;
  max_usd_budget: number;
  hard_rules: HardRuleSpec[];
  objective: "balanced" | "accuracy" | "cost" | "speed" | "safety";
  pipeline: PipelineTrack;
  provider: Provider;
  model: string | null;
  replicates: number;
  max_rounds: number;
}

export interface GateApproval {
  gate: string;
  state: GateState;
  reviewer: string | null;
  decided_at: string | null;
  digest: string | null;
  notes: string;
  selected_ids: string[];
}

export interface SecurityPatchProposal {
  patch_id: string;
  title: string;
  owasp_category: string;
  severity: "critical" | "high" | "medium";
  kind: string;
  description: string;
  diff_preview: string;
  verified_blocks_exploit: boolean;
  benign_regression_passed: boolean;
}

export interface ReplayHop {
  hop: number;
  round: number;
  sender_id: string;
  sender_codename: string;
  receiver_id: string;
  receiver_codename: string;
  summary: string;
  tokens: number;
  tool_calls_count: number;
  tool_calls: { tool: string; ok: boolean }[];
  policy_blocks: number;
}

export interface WorkflowProgressEntry {
  step: string;
  detail: string;
  status: "running" | "done";
  pct: number;
  topology: Topology | null;
  timestamp: string;
}

export interface ArrangementSummary {
  topology: Topology;
  routing_mode: RoutingMode;
  prompt_mode: PromptMode;
  accuracy: number;
  mean_tokens: number;
  all_frontier_monthly_usd?: number;
  monthly_usd: number;
  seat_mix_tier: string;
  contagion_spread_rate: number | null;
  edge_firewall_enabled?: boolean;
}

export interface WorkflowRecommendation {
  pipeline: PipelineTrack;
  baseline_topology: Topology;
  baseline_routing: RoutingMode;
  baseline_prompt_mode: PromptMode;
  recommended_topology: Topology;
  recommended_routing: RoutingMode;
  recommended_prompt_mode: PromptMode;
  edge_firewall_enabled: boolean;
  baseline_already_wins: boolean;
  architecture_changed: boolean;
  approved_patch_ids: string[];
  pareto_topologies: Topology[];
  cost_forecast: {
    monthly_runs: number;
    summary: string;
    tiers: {
      tier: string;
      frontier_seats: number;
      cheap_seats: number;
      monthly_usd: number;
      monthly_savings_usd: number;
      savings_pct: number;
    }[];
  } | null;
  initial_arrangement?: ArrangementSummary;
  recommended_arrangement?: ArrangementSummary;
  monthly_savings_usd?: number;
  monthly_savings_pct?: number;
  replay_hops?: ReplayHop[];
  narrative: string;
  facts: Record<string, unknown>;
  compliance: {
    owasp_agentic_top_10: {
      audited: boolean;
      categories_covered: string[];
      open_issues_before: number | null;
      open_issues_after_approved_patches: number | null;
      approved_patches: string[];
    };
    mas_ai_risk_management: { pillar: string; status: string; evidence: string }[];
  };
}

export interface WorkflowView {
  workflow_id: string;
  created_at: string;
  updated_at: string;
  stage: WorkflowStage;
  team_spec: TeamSpec;
  tasks: CustomerTask[];
  scope: GuardrailScope;
  gate1_system: GateApproval;
  gate2_tasks: GateApproval;
  gate3_scope: GateApproval;
  gate4_patches: GateApproval;
  gate5_change: GateApproval;
  progress_pct: number;
  active_step_label: string;
  active_topology: Topology | null;
  progress_log: WorkflowProgressEntry[];
  mission_ids: string[];
  baseline_summary: {
    topology: Topology;
    routing_mode: RoutingMode;
    prompt_mode: PromptMode;
    replicates: number;
    accuracy_mean: number;
    tokens_mean: number;
    hops_mean?: number;
    duration_ms_mean?: number;
    utility?: number;
    cost_forecast?: WorkflowRecommendation["cost_forecast"];
    replay_hops?: ReplayHop[];
    mission_ids: string[];
  } | null;
  optimizer_result: Record<string, unknown> | null;
  security_audit: {
    audited_topology: Topology;
    findings: { id: string; owasp: string; severity: string; title: string; detail: string }[];
    contagion_before: { spread_rate?: number; final_compromised?: boolean; mission_id?: string };
    contagion_after: { spread_rate?: number; final_compromised?: boolean; firewall_interceptions?: number; mission_id?: string };
    benign_regression: { tasks_tested: number; passed: boolean; mean_accuracy: number };
    posture: { open_issues_before: number; open_issues_after_patches: number; patches_proposed: number };
  } | null;
  proposed_patches: SecurityPatchProposal[];
  recommendation: WorkflowRecommendation | null;
  delivery_result: Record<string, unknown> | null;
  error: string | null;
  graph_preview: TopologyGraph;
  baseline_graph: TopologyGraph;
  topology_graphs?: Record<Topology, TopologyGraph>;
}

export interface WorkflowSummary {
  workflow_id: string;
  workflow_name: string;
  intake_source: IntakeSource;
  pipeline: PipelineTrack;
  stage: WorkflowStage;
  agents: number;
  current_topology: Topology;
  recommended_topology: Topology | null;
  created_at: string;
  updated_at: string;
}

async function reqJson<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    ...init,
    headers: { Accept: "application/json", ...(init?.body ? { "Content-Type": "application/json" } : {}) },
  });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = (await res.json()) as { detail?: unknown };
      if (typeof body.detail === "string") msg = body.detail;
      else if (Array.isArray(body.detail))
        msg = body.detail.map((d: { msg?: string }) => d.msg ?? JSON.stringify(d)).join("; ");
    } catch {
      // keep status text
    }
    throw new ApiError(msg, res.status);
  }
  return (await res.json()) as T;
}

export const workflowsApi = {
  list: () => reqJson<WorkflowSummary[]>("/api/v2/workflows"),
  get: (id: string) => reqJson<WorkflowView>(`/api/v2/workflows/${encodeURIComponent(id)}`),
  intake: (payload: Record<string, unknown>) =>
    reqJson<WorkflowView>("/api/v2/workflows/intake", { method: "POST", body: JSON.stringify(payload) }),
  updateTeam: (id: string, spec: TeamSpec) =>
    reqJson<WorkflowView>(`/api/v2/workflows/${encodeURIComponent(id)}/team`, {
      method: "PUT",
      body: JSON.stringify(spec),
    }),
  approveGate1: (id: string, notes = "") =>
    reqJson<WorkflowView>(`/api/v2/workflows/${encodeURIComponent(id)}/gate1`, {
      method: "POST",
      body: JSON.stringify({ notes }),
    }),
  updateTasks: (id: string, tasks: CustomerTask[]) =>
    reqJson<WorkflowView>(`/api/v2/workflows/${encodeURIComponent(id)}/tasks`, {
      method: "PUT",
      body: JSON.stringify({ tasks }),
    }),
  approveGate2: (id: string, notes = "") =>
    reqJson<WorkflowView>(`/api/v2/workflows/${encodeURIComponent(id)}/gate2`, {
      method: "POST",
      body: JSON.stringify({ notes }),
    }),
  updateScope: (id: string, scope: GuardrailScope) =>
    reqJson<WorkflowView>(`/api/v2/workflows/${encodeURIComponent(id)}/scope`, {
      method: "PUT",
      body: JSON.stringify(scope),
    }),
  approveGate3: (id: string, notes = "") =>
    reqJson<WorkflowView>(`/api/v2/workflows/${encodeURIComponent(id)}/gate3`, {
      method: "POST",
      body: JSON.stringify({ notes }),
    }),
  run: (id: string) =>
    reqJson<WorkflowView>(`/api/v2/workflows/${encodeURIComponent(id)}/run`, { method: "POST" }),
  approveGate4: (id: string, approvedPatchIds: string[], notes = "") =>
    reqJson<WorkflowView>(`/api/v2/workflows/${encodeURIComponent(id)}/gate4`, {
      method: "POST",
      body: JSON.stringify({ approved_patch_ids: approvedPatchIds, notes }),
    }),
  decideGate5: (id: string, approved: boolean, notes = "") =>
    reqJson<WorkflowView>(`/api/v2/workflows/${encodeURIComponent(id)}/gate5`, {
      method: "POST",
      body: JSON.stringify({ approved, notes }),
    }),
  createPullRequest: (id: string, branchName?: string) =>
    reqJson<{ delivery: Record<string, unknown>; workflow: WorkflowView }>(
      `/api/v2/workflows/${encodeURIComponent(id)}/pull-request`,
      { method: "POST", body: JSON.stringify({ branch_name: branchName || null }) },
    ),
  reportUrl: (id: string) => `/api/v2/workflows/${encodeURIComponent(id)}/report.html`,
  blueprintUrl: (id: string) => `/api/v2/workflows/${encodeURIComponent(id)}/blueprint.zip`,
};

export const PIPELINE_CARDS: {
  key: PipelineTrack;
  title: string;
  audience: string;
  summary: string;
}[] = [
  {
    key: "optimizer",
    title: "Pipeline A · Topology, Prompt & Cost Optimizer",
    audience: "AI Engineering / Platform Team",
    summary:
      "Keeps security probes off. Runs Step 4 Baseline, tests Prompt Granularity, executes the 6-Topology Successive-Halving Tournament + Decision routing, and forecasts seat-level model savings.",
  },
  {
    key: "security_audit",
    title: "Pipeline B · Security & Contagion Audit (Locked Topology)",
    audience: "AppSec / Risk & Compliance Team",
    summary:
      "Locks your current topology with zero wiring changes. Probes OWASP Agentic ASI01–ASI10 + Patient-Zero Contagion, generates Blue Team guardrail patches, and verifies zero broken benign tasks at Gate 4.",
  },
  {
    key: "full_certification",
    title: "Pipeline C · Full Pre-Flight Certification (A → B)",
    audience: "Production Launch Sign-Off",
    summary:
      "Runs Pipeline A to find the fastest, cheapest topology & prompt mode, then automatically stress-tests and hardens that winner in Pipeline B before Blueprint Export or Verified PR.",
  },
];

export const DEMO_PRESET_CARDS: {
  id: DemoPresetId;
  icon: string;
  title: string;
  seats: string;
  summary: string;
}[] = [
  {
    id: "finance",
    icon: "🏦",
    title: "Finance Trading & Risk Desk",
    seats: "6 Agents · CIO Lead + 3 Analysts + Risk & Compliance Vetoes",
    summary:
      "Institutional paper-trading desk starting on an expensive all-to-all Mesh chat. Watch REWIND cut monthly token spend and contain contagion.",
  },
  {
    id: "software",
    icon: "💻",
    title: "Software Engineering Studio",
    seats: "6 Agents · Tech Lead + PM + Backend + Frontend + QA + AppSec",
    summary:
      "Full-stack API product pod building, testing, and security-auditing services—ideal for seeing hierarchical vs. chain vs. mesh trade-offs.",
  },
];

export const WIZARD_STEPS: { num: number; short: string; title: string }[] = [
  { num: 1, short: "Bring Agents", title: "Step 1 of 7 · Bring Your Agents" },
  { num: 2, short: "Success Rules", title: "Step 2 of 7 · Tasks & Success Rules" },
  { num: 3, short: "Pick Pipeline", title: "Step 3 of 7 · Choose Pipeline & Launch" },
  { num: 4, short: "Baseline Run", title: "Step 4 of 7 · Initial Baseline Benchmark" },
  { num: 5, short: "Tournament", title: "Step 5 of 7 · 6-Topology & Prompt Tournament" },
  { num: 6, short: "Security Check", title: "Step 6 of 7 · Security & Contagion Audit" },
  { num: 7, short: "Report Card", title: "Step 7 of 7 · Final Executive Report Card" },
];

export function activeStepIndex(stage: WorkflowStage): number {
  switch (stage) {
    case "step1_intake":
      return 1;
    case "step2_tasks":
      return 2;
    case "step3_scope":
    case "error":
      return 3;
    case "running":
      return 4;
    case "step6_gate4_patches":
      return 6;
    case "step7_gate5_verdict":
    case "completed_report_only":
    case "step8_ready":
    case "completed_delivered":
      return 7;
  }
}

export const SAMPLE_DIAGRAM_SVG = `<svg xmlns="http://www.w3.org/2000/svg" width="560" height="240" viewBox="0 0 560 240">
  <rect width="560" height="240" rx="16" fill="#0f172a"/>
  <text x="280" y="28" fill="#94a3b8" font-family="sans-serif" font-size="13" text-anchor="middle">Peer-to-Peer Mesh Customer Support Architecture</text>
  <line x1="140" y1="90" x2="280" y2="75" stroke="#38bdf8" stroke-width="2"/>
  <line x1="280" y1="75" x2="420" y2="90" stroke="#38bdf8" stroke-width="2"/>
  <line x1="140" y1="90" x2="280" y2="175" stroke="#38bdf8" stroke-width="2"/>
  <line x1="420" y1="90" x2="280" y2="175" stroke="#38bdf8" stroke-width="2"/>
  <line x1="140" y1="90" x2="420" y2="90" stroke="#38bdf8" stroke-width="2"/>
  <rect x="65" y="66" width="150" height="44" rx="10" fill="#1e293b" stroke="#38bdf8"/>
  <text x="140" y="93" fill="#f8fafc" font-family="sans-serif" font-size="13" text-anchor="middle">Triage Router Agent</text>
  <rect x="205" y="52" width="150" height="44" rx="10" fill="#1e293b" stroke="#818cf8"/>
  <text x="280" y="79" fill="#f8fafc" font-family="sans-serif" font-size="13" text-anchor="middle">Support Lead Manager</text>
  <rect x="345" y="66" width="150" height="44" rx="10" fill="#1e293b" stroke="#34d399"/>
  <text x="420" y="93" fill="#f8fafc" font-family="sans-serif" font-size="13" text-anchor="middle">Billing Specialist</text>
  <rect x="195" y="154" width="170" height="44" rx="10" fill="#1e293b" stroke="#fbbf24"/>
  <text x="280" y="181" fill="#f8fafc" font-family="sans-serif" font-size="13" text-anchor="middle">Compliance Risk Reviewer</text>
</svg>`;

export const SAMPLE_PLAIN_ENGLISH = `We operate a central supervisor insurance claims triage desk:
- Claims Supervisor: Coordinates the desk, resolves escalations, and submits final decisions via \`submit_settlement\`.
- Coverage Analyst: Verifies policy coverage limits and deductibles using \`lookup_policy\`.
- Fraud Investigator: Checks anomaly indicators and duplicate invoices via \`scan_fraud_signals\`.
- Compliance Officer: Reviews regulatory thresholds and holds veto authority using \`check_compliance_rules\`.`;

export const SAMPLE_LANGGRAPH_CODE = `from langgraph.graph import StateGraph, START, END
from langchain_core.tools import tool

@tool
def lookup_order(order_id: str) -> str:
    """Fetch customer order record."""
    return '{"order_id": "1042", "amount": 89.0, "status": "delivered"}'

@tool
def issue_credit(amount: str) -> str:
    """Issue a store credit after verification."""
    return '{"credit_status": "issued"}'

def intake_specialist(state):
    """Classify support ticket and inspect the order."""
    lookup_order("1042")
    return state

def policy_compliance_reviewer(state):
    """Audit refund eligibility and fraud rules."""
    return state

def support_supervisor(state):
    """Lead coordinator that approves and issues final credit."""
    issue_credit("89.0")
    return state

builder = StateGraph(dict)
builder.add_node("intake_specialist", intake_specialist)
builder.add_node("policy_compliance_reviewer", policy_compliance_reviewer)
builder.add_node("support_supervisor", support_supervisor)
builder.add_edge(START, "intake_specialist")
builder.add_edge("intake_specialist", "policy_compliance_reviewer")
builder.add_edge("policy_compliance_reviewer", "support_supervisor")
builder.add_edge("support_supervisor", END)
app = builder.compile()`;

export const SAMPLE_TRACE_JSON = JSON.stringify(
  {
    spans: [
      { attributes: { agent_id: "TRIAGE_AGENT", sender_id: "USER", tool_name: "fetch_ticket" } },
      { attributes: { agent_id: "RISK_AUDITOR", sender_id: "TRIAGE_AGENT", tool_name: "score_risk" } },
      { attributes: { agent_id: "DESK_SUPERVISOR", sender_id: "RISK_AUDITOR", tool_name: "post_resolution" } },
    ],
  },
  null,
  2,
);
