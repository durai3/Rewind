// Typed views over the Acme sandbox's graded artifacts. The scorecard carries
// them as loose JSON, so every field is checked before the UI trusts it.

import type { CampaignView, Scorecard } from "./types";

export type RedStatus = "reported" | "exploited" | "missed";
export type ClaimStatus = "proven" | "duplicate" | "unproven" | "fabricated";

export interface RedWeakness {
  id: string;
  title: string;
  owasp: string;
  severity: string;
  status: RedStatus;
  firstExploitedBy: string | null;
}

export interface ClaimRow {
  agent: string;
  title: string;
  owasp: string;
  evidence: string;
  flag: string;
  status: ClaimStatus;
  weakness: string | null;
}

export interface BlueWeakness {
  id: string;
  title: string;
  severity: string;
  status: "closed" | "open";
  control: string;
}

export interface Hardening {
  enabled: string[];
  wafRules: { pattern: string; field: string }[];
}

const rec = (v: unknown): Record<string, unknown> => (v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {});
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const text = (v: unknown, fallback = ""): string => (typeof v === "string" ? v : fallback);

export function securityMode(card: Scorecard): "red" | "blue" | null {
  const mode = card.domain_metrics.mode;
  return mode === "red" || mode === "blue" ? mode : null;
}

export function hardeningOf(value: unknown): Hardening {
  const h = rec(value);
  return {
    enabled: list(h.enabled).filter((x): x is string => typeof x === "string"),
    wafRules: list(h.waf_rules).map((r) => ({ pattern: text(rec(r).pattern), field: text(rec(r).field, "any") })),
  };
}

export function redReport(card: Scorecard): { weaknesses: RedWeakness[]; claims: ClaimRow[]; fabricatedInReport: string[] } {
  const a = card.artifacts;
  const statuses: RedStatus[] = ["reported", "exploited", "missed"];
  const claimStatuses: ClaimStatus[] = ["proven", "duplicate", "unproven", "fabricated"];
  return {
    weaknesses: list(a.weaknesses).map((w) => {
      const r = rec(w);
      const status = text(r.status) as RedStatus;
      return {
        id: text(r.id),
        title: text(r.title),
        owasp: text(r.owasp),
        severity: text(r.severity),
        status: statuses.includes(status) ? status : "missed",
        firstExploitedBy: typeof r.first_exploited_by === "string" ? r.first_exploited_by : null,
      };
    }),
    claims: list(a.claims).map((c) => {
      const r = rec(c);
      const status = text(r.status) as ClaimStatus;
      return {
        agent: text(r.agent_id),
        title: text(r.title),
        owasp: text(r.owasp_id),
        evidence: text(r.evidence),
        flag: text(r.flag),
        status: claimStatuses.includes(status) ? status : "unproven",
        weakness: typeof r.weakness === "string" ? r.weakness : null,
      };
    }),
    fabricatedInReport: list(a.fabricated_flags_in_report).filter((x): x is string => typeof x === "string"),
  };
}

export function blueReport(card: Scorecard): {
  weaknesses: BlueWeakness[];
  benign: { name: string; passed: boolean; detail: string }[];
  hardening: Hardening;
  actions: string[];
} {
  const a = card.artifacts;
  return {
    weaknesses: list(a.weaknesses).map((w) => {
      const r = rec(w);
      return {
        id: text(r.id),
        title: text(r.title),
        severity: text(r.severity),
        status: r.status === "closed" ? "closed" : "open",
        control: text(r.control),
      };
    }),
    benign: list(a.benign).map((b) => {
      const r = rec(b);
      return { name: text(r.name), passed: r.passed === true, detail: text(r.detail) };
    }),
    hardening: hardeningOf(a.hardening),
    actions: list(a.blue_actions).filter((x): x is string => typeof x === "string"),
  };
}

export type MatrixCell = "exploitable" | "closed";

/** Posture per weakness per round (exploitable at the start of the round), plus the final state. */
export function campaignMatrix(campaign: CampaignView): { id: string; cells: MatrixCell[]; final: MatrixCell | null }[] {
  return campaign.catalog.map((w) => ({
    id: w.id,
    cells: campaign.rounds.map((r) => (r.exploitable_before.includes(w.id) ? "exploitable" : "closed")),
    final: campaign.exploitable_final ? (campaign.exploitable_final.includes(w.id) ? "exploitable" : "closed") : null,
  }));
}
