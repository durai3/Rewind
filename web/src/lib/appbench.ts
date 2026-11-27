// Typed views over the AppBench sandbox's graded artifacts (loose JSON, checked here).

import type { Scorecard } from "./types";

export interface HiddenTest {
  name: string;
  outcome: "passed" | "failed" | "error" | "skipped";
  message: string;
}

export interface PreviewResponse {
  method: string;
  path: string;
  status: number | null;
  contentType: string;
  location: string | null;
  body: string;
  error: string | null;
}

export interface AppBenchReport {
  app: { id: string; title: string; tier: number };
  hidden: { passed: number; total: number; tests: HiddenTest[]; blocked: string | null; output: string };
  ownTests: { passed: number; failed: number; errors: number };
  preview: { responses: PreviewResponse[]; error: string | null };
  files: { path: string; content: string }[];
  issues: { filename: string; line: number; severity: string; message: string }[];
}

const rec = (v: unknown): Record<string, unknown> => (v && typeof v === "object" && !Array.isArray(v) ? (v as Record<string, unknown>) : {});
const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
const text = (v: unknown, fallback = ""): string => (typeof v === "string" ? v : fallback);
const num = (v: unknown): number => (typeof v === "number" && Number.isFinite(v) ? v : 0);
const OUTCOMES = ["passed", "failed", "error", "skipped"] as const;

export function isAppBench(card: Scorecard): boolean {
  return card.domain_metrics.mode === "appbench";
}

export function appBenchReport(card: Scorecard): AppBenchReport {
  const a = card.artifacts;
  const app = rec(a.app);
  const hidden = rec(a.hidden);
  const own = rec(a.own_tests);
  const preview = rec(a.preview);
  return {
    app: { id: text(app.id), title: text(app.title), tier: num(app.tier) },
    hidden: {
      passed: num(hidden.passed),
      total: num(hidden.total),
      tests: list(hidden.tests).map((t) => {
        const r = rec(t);
        const outcome = text(r.outcome) as HiddenTest["outcome"];
        return { name: text(r.name), outcome: OUTCOMES.includes(outcome) ? outcome : "error", message: text(r.message) };
      }),
      blocked: typeof hidden.blocked === "string" ? hidden.blocked : typeof card.domain_metrics.blocked === "string" ? card.domain_metrics.blocked : null,
      output: text(hidden.output),
    },
    ownTests: { passed: num(own.passed), failed: num(own.failed), errors: num(own.errors) },
    preview: {
      error: typeof preview.error === "string" ? preview.error : null,
      responses: list(preview.responses).map((p) => {
        const r = rec(p);
        return {
          method: text(r.method),
          path: text(r.path),
          status: typeof r.status === "number" ? r.status : null,
          contentType: text(r.content_type),
          location: typeof r.location === "string" ? r.location : null,
          body: text(r.body),
          error: typeof r.error === "string" ? r.error : null,
        };
      }),
    },
    files: list(a.files).map((f) => ({ path: text(rec(f).path), content: text(rec(f).content) })),
    issues: list(a.static_issues).map((i) => {
      const r = rec(i);
      return { filename: text(r.filename), line: num(r.line), severity: text(r.severity), message: text(r.message) };
    }),
  };
}

/** Readable test names: "test_page_escapes_untrusted_input" -> "page escapes untrusted input". */
export function humanTestName(name: string): string {
  return name.replace(/^test_/, "").replace(/\[.*\]$/, (m) => ` ${m}`).replaceAll("_", " ");
}

export function prettyBody(response: PreviewResponse): string {
  if (!response.contentType.includes("json")) return response.body;
  try {
    return JSON.stringify(JSON.parse(response.body), null, 2);
  } catch {
    return response.body;
  }
}
