// Number and time formatting shared by every screen.

const compact = new Intl.NumberFormat("en", { notation: "compact", maximumFractionDigits: 1 });
const full = new Intl.NumberFormat("en");

/** 1,284 below ten thousand, 12.9K above: the stat-tile rule. */
export function fmtCount(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "–";
  return Math.abs(value) < 10_000 ? full.format(Math.round(value)) : compact.format(value);
}

export function fmtTokens(value: number | null | undefined): string {
  return fmtCount(value);
}

export function fmtUsd(value: number | null | undefined): string {
  if (value == null || !Number.isFinite(value)) return "unpriced";
  if (value === 0) return "$0.00";
  if (value < 0.01) return `$${value.toFixed(4)}`;
  return `$${value.toFixed(2)}`;
}

export function fmtDuration(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms)) return "–";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  const s = ms / 1000;
  if (s < 60) return `${s.toFixed(s < 10 ? 1 : 0)} s`;
  const m = Math.floor(s / 60);
  return `${m}m ${Math.round(s % 60)
    .toString()
    .padStart(2, "0")}s`;
}

/** Clock-style elapsed time for the Mission Control header: 0:07, 1:23. */
export function fmtClock(ms: number): string {
  const total = Math.max(0, Math.floor(ms / 1000));
  return `${Math.floor(total / 60)}:${(total % 60).toString().padStart(2, "0")}`;
}

export function fmtScore(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? "–" : value.toFixed(2);
}

export function fmtPct(value: number | null | undefined): string {
  return value == null || !Number.isFinite(value) ? "–" : `${Math.round(value * 100)}%`;
}

export function relativeTime(iso: string, now = Date.now()): string {
  const diff = Math.round((now - Date.parse(iso)) / 1000);
  if (!Number.isFinite(diff)) return "";
  if (diff < 45) return "just now";
  if (diff < 3600) return `${Math.round(diff / 60)} min ago`;
  if (diff < 86_400) return `${Math.round(diff / 3600)} h ago`;
  return new Date(iso).toLocaleDateString();
}

export function titleCase(text: string): string {
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/**
 * Model text without the TOOL_CALL / TOOL_RESULT protocol lines, which the UI
 * already shows as tool chips. ``hidden`` counts what was removed.
 */
export function withoutToolLines(text: string): { text: string; hidden: number } {
  const lines = text.split("\n");
  const kept = lines.filter((line) => !/^\s*TOOL_(CALL|RESULT)\s/.test(line));
  return { text: kept.join("\n").trim(), hidden: lines.length - kept.length };
}

/** "AGT-RED-02-SCOUT" -> the card's codename when known, else the id's last part. */
export function shortId(id: string): string {
  return id.split("-").at(-1) ?? id;
}
