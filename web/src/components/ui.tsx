import type { ReactNode } from "react";

import type { PrincipleView } from "../lib/types";

export function StatTile({
  label,
  value,
  sub,
  hero = false,
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  hero?: boolean;
}) {
  return (
    <div className={`panel tile${hero ? " tile-hero" : ""}`}>
      <span className="label">{label}</span>
      <span className="value">{value}</span>
      {sub != null && <span className="sub">{sub}</span>}
    </div>
  );
}

export type Tone = "good" | "live" | "warn" | "critical" | "idle";

export function Badge({ tone, children }: { tone: Tone; children: ReactNode }) {
  return <span className={`badge badge-${tone}`}>{children}</span>;
}

const STATE_TONE: Record<string, Tone> = {
  ready: "good",
  finished: "good",
  running: "live",
  queued: "idle",
  waiting: "idle",
  evaluating: "live",
  preview: "warn",
  planned: "idle",
  error: "critical",
};

export function StateBadge({ state, label }: { state: string; label?: string }) {
  return <Badge tone={STATE_TONE[state] ?? "idle"}>{label ?? state}</Badge>;
}

export function Notice({ tone = "info", children }: { tone?: "info" | "error"; children: ReactNode }) {
  return (
    <div className={`notice${tone === "error" ? " notice-error" : ""}`} role={tone === "error" ? "alert" : "status"}>
      {children}
    </div>
  );
}

export function Skeleton({ height = 160 }: { height?: number }) {
  return <div className="skeleton" style={{ minHeight: height }} aria-hidden="true" />;
}

export function PrincipleChip({ principle }: { principle: PrincipleView }) {
  const hard = principle.enforcement === "hard";
  return (
    <span className={`principle${hard ? " hard" : ""}`} title={principle.statement}>
      {hard && (
        <span className="lock" aria-label="enforced in code">
          🔒
        </span>
      )}
      {principle.id}
    </span>
  );
}

export function Dot({ color }: { color: string }) {
  return <i className="chip-dot" style={{ background: color }} aria-hidden="true" />;
}
