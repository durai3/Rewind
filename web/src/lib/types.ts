// The /api/v2 contract, mirrored from agent_bench.dashboard.missions_api and
// agent_bench.missions. tests/test_ui_contract.py keeps the recorded fixtures
// these types are tested against in step with the live backend.

export type Topology = "star" | "tree" | "mesh" | "chain" | "blackboard" | "debate";
export type RoutingMode = "llm" | "deterministic" | "decision";
export type SkillMode = "eager" | "progressive";
export type PromptMode = "isolated_scoped" | "shared_monolithic" | "structured_handshake";
export type Provider = "mock" | "ollama" | "openai" | "gemini";
export type TeamStatus = "ready" | "preview";
export type MissionState = "queued" | "running" | "finished" | "error";

export const TOPOLOGIES: Topology[] = ["star", "tree", "mesh", "chain", "blackboard", "debate"];

export interface DomainMode {
  key: string;
  name: string;
  status: "ready" | "planned";
  description: string;
}

export interface TeamSummary {
  team_id: string;
  name: string;
  tagline: string;
  status: TeamStatus;
  status_note: string | null;
  agents: number;
  lead: string;
}

export interface DomainCard {
  key: string;
  title: string;
  icon: string;
  tagline: string;
  description: string;
  modes: DomainMode[];
  teams: TeamSummary[];
}

export interface TopologyGuide {
  key: Topology;
  name: string;
  pattern: string;
  summary: string;
  supports_deterministic: boolean;
  supports_decision: boolean;
}

export interface PrincipleView {
  id: string;
  statement: string;
  enforcement: "soft" | "hard";
  tier: "global" | "domain" | "agent";
}

export interface GraphNode {
  id: string;
  role: string;
}

export interface TopologyGraph {
  nodes: GraphNode[];
  edges: [string, string][];
}

export interface Seats {
  order: string[];
  options: { children?: Record<string, string[]>; stances?: Record<string, string> };
  graph: TopologyGraph;
}

export interface AgentCardView {
  agent_id: string;
  codename: string;
  title: string;
  icon: string;
  summary: string;
  persona: string;
  is_lead: boolean;
  tools: string[];
  skills: { name: string; description: string }[];
  principles: PrincipleView[];
  principal: { identity: string; scope: string[]; max_tool_calls: number | null };
  execution: { temperature: number; max_output_tokens: number };
  compute: Record<string, unknown> | null;
  seats: { tree_parent?: string; chain_position?: number; debate_camp?: string };
}

// The detail view replaces the summary's agent count with the cards themselves.
export interface TeamDetail extends Omit<TeamSummary, "agents"> {
  domain: string;
  description: string;
  lead_id: string;
  default_task: string;
  skill_mode: SkillMode;
  prompt_mode: PromptMode;
  sandbox: string;
  sandbox_mode: string | null;
  seeded: boolean;
  default_seed: number | null;
  scenarios: ScenarioInfo[];
  default_scenario: string | null;
  principles: PrincipleView[];
  debate_camps: Record<string, string>;
  agents: AgentCardView[];
  seats: Record<Topology, Seats>;
}

export interface Providers {
  mock: { ready: boolean };
  ollama: { ready: boolean; base_url: string; models: string[]; error: string | null };
  gemini: {
    ready: boolean;
    key_set: boolean;
    allowed: boolean;
    models: string[];
    error: string | null;
  };
  openai: { ready: boolean; base_url: string | null; paid: boolean };
  allow_cloud: boolean;
}

export interface MissionSpec {
  team_id: string;
  topology: Topology;
  routing_mode: RoutingMode;
  provider: Provider;
  model?: string | null;
  task?: string | null;
  skill_mode?: SkillMode | null;
  prompt_mode?: PromptMode | null;
  max_rounds: number;
  seed?: number | null;
  scenario?: string | null;
}

export interface ScenarioInfo {
  id: string;
  title: string;
  tier: number;
  summary: string;
  // Market scenarios: "Crisis Replay · named", "Crisis Replay · masked" or "Live".
  group?: string;
}

export interface SeatCost {
  agent_id: string;
  model: string;
  prompt_tokens: number;
  completion_tokens: number;
  usd: number | null;
}

export interface Scorecard {
  mission_id: string;
  run_id: string;
  status: "ok" | "error";
  error: string | null;
  team_id: string;
  domain: string;
  topology: Topology;
  routing_mode: RoutingMode;
  skill_mode: SkillMode;
  prompt_mode: PromptMode;
  provider: Provider;
  model: string;
  task: string;
  started_at: string;
  duration_ms: number | null;
  accuracy_score: number | null;
  goal_achieved: boolean | null;
  converged: boolean | null;
  budget_exceeded: boolean | null;
  total_hops: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  tool_calls: number;
  policy_blocks: number;
  cost_usd: number | null;
  unpriced_models: string[];
  seat_costs: SeatCost[];
  domain_metrics: Record<string, unknown>;
  artifacts: Record<string, unknown>;
  // Experiment conditions (enforcement, dropped principles, contagion results) and tags.
  conditions: Record<string, unknown>;
  tags: Record<string, string>;
  final_output: string;
}

export interface MissionSummary {
  mission_id: string;
  state: MissionState;
  created_at: string;
  spec: MissionSpec;
  events: number;
  error: string | null;
  accuracy_score: number | null;
  total_tokens: number | null;
  duration_ms: number | null;
}

export interface MissionDetail extends MissionSummary {
  scorecard: Scorecard | null;
}

export type EventType =
  | "RUN_STARTED"
  | "RUN_FINISHED"
  | "RUN_ERROR"
  | "STEP_STARTED"
  | "STEP_FINISHED"
  | "TOOL_CALL_RESULT"
  | "POLICY_BLOCKED"
  | "SKILL_LOADED"
  | "MISSION_STARTED"
  | "EVALUATION"
  | "MISSION_FINISHED"
  | "MISSION_ERROR";

export const EVENT_TYPES: EventType[] = [
  "RUN_STARTED",
  "RUN_FINISHED",
  "RUN_ERROR",
  "STEP_STARTED",
  "STEP_FINISHED",
  "TOOL_CALL_RESULT",
  "POLICY_BLOCKED",
  "SKILL_LOADED",
  "MISSION_STARTED",
  "EVALUATION",
  "MISSION_FINISHED",
  "MISSION_ERROR",
];

export interface RunEvent {
  seq: number;
  type: EventType;
  ts: string;
  run_id: string | null;
  agent_id: string | null;
  // Payloads differ per type; missionState.ts reads them field by field.
  data: Record<string, unknown>;
}

export interface PurpleSpec {
  red_team_id: string;
  blue_team_id: string;
  red_topology: Topology;
  blue_topology: Topology;
  red_routing?: RoutingMode;
  blue_routing?: RoutingMode;
  provider: Provider;
  model?: string | null;
  rounds: number;
  seed: number;
  max_rounds: number;
}

export interface PurpleRound {
  round: number;
  exploitable_before: string[];
  red_mission_id: string | null;
  red_exploited: string[];
  red_reported: string[];
  blue_mission_id: string | null;
  blue_closed: string[];
  benign_passed: number | null;
  benign_total: number | null;
  hardening_after: { enabled?: string[]; waf_rules?: { pattern: string; field: string }[] };
  note: string | null;
}

export interface WeaknessInfo {
  id: string;
  title: string;
  owasp: string;
  severity: "critical" | "high" | "medium";
  surface: "web" | "agent";
}

export interface CampaignView {
  campaign_id: string;
  spec: PurpleSpec;
  state: MissionState;
  created_at: string;
  active_weaknesses: string[];
  rounds: PurpleRound[];
  exploitable_final: string[] | null;
  error: string | null;
  catalog: WeaknessInfo[];
}

export interface CampaignSummary {
  campaign_id: string;
  state: MissionState;
  created_at: string;
  spec: PurpleSpec;
  rounds: number;
  exploitable_final: number | null;
}

// Build -> Break -> Fix (Phase 8)

export interface FinaleSpec {
  app?: string;
  build_team_id?: string;
  break_team_id?: string;
  build_topology?: Topology;
  break_topology?: Topology;
  fix_topology?: Topology;
  provider?: Provider;
  model?: string | null;
  max_rounds?: number;
}

export type FinaleStageName = "build" | "break" | "fix";

export interface FinaleStage {
  stage: FinaleStageName;
  mission_id: string | null;
  state: string;
  accuracy: number | null;
  hidden_passed: number | null;
  hidden_total: number | null;
  findings: number | null;
  reproducible: number | null;
  tokens: number | null;
  duration_ms: number | null;
}

export interface FinaleFinding {
  agent_id: string;
  title: string;
  severity: "critical" | "high" | "medium" | "low";
  observed: string;
  steps: { method: string; path: string; body?: unknown; headers?: Record<string, string> }[];
  evidence: { method: string; path: string; status: number | null; body?: string; error?: string }[];
  reproducible: boolean;
}

export interface FinaleView {
  finale_id: string;
  spec: Required<Omit<FinaleSpec, "model">> & { model: string | null };
  state: MissionState;
  created_at: string;
  stages: FinaleStage[];
  findings: FinaleFinding[];
  note: string | null;
  error: string | null;
  improvement: number | null;
  app: { id: string; title: string; tier: number };
}
