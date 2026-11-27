import { useState } from "react";

import { appBenchReport, humanTestName, prettyBody, type PreviewResponse } from "../lib/appbench";
import type { Scorecard } from "../lib/types";
import { Badge } from "./ui";

export function HiddenTests({ card }: { card: Scorecard }) {
  const { hidden, ownTests, app } = appBenchReport(card);
  const failed = hidden.tests.filter((t) => t.outcome !== "passed");
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Hidden acceptance tests</h2>
        <p>
          Tier {app.tier} · the team never saw these tests
        </p>
      </div>
      <div className="row" style={{ padding: "12px 20px 4px" }}>
        <Badge tone={hidden.total && hidden.passed === hidden.total ? "good" : "warn"}>
          {hidden.passed} / {hidden.total} passed
        </Badge>
        <Badge tone="idle">
          own tests: {ownTests.passed} passed, {ownTests.failed + ownTests.errors} failed
        </Badge>
      </div>
      {hidden.blocked ? (
        <div style={{ padding: "8px 20px 20px" }}>
          <div className="notice notice-error" role="alert">
            Not run: {hidden.blocked}
          </div>
        </div>
      ) : (
        <ul className="stack" style={{ listStyle: "none", margin: 0, padding: "8px 20px 20px", gap: 8 }}>
          {hidden.tests.map((t) => (
            <li key={t.name} style={{ fontSize: 14 }}>
              <Badge tone={t.outcome === "passed" ? "good" : "critical"}>{t.outcome === "passed" ? "✓" : "✗"}</Badge>{" "}
              {humanTestName(t.name)}
              {t.outcome !== "passed" && t.message && (
                <div className="mono muted" style={{ fontSize: 12, marginTop: 4, whiteSpace: "pre-wrap" }}>
                  {t.message}
                </div>
              )}
            </li>
          ))}
          {hidden.tests.length === 0 && <li className="muted">{hidden.output || "No results."}</li>}
        </ul>
      )}
      {failed.length === 0 && hidden.total > 0 && (
        <p className="secondary" style={{ padding: "0 20px 20px" }}>
          ✓ Every behaviour in the spec works, including the ones the team was never shown tests for.
        </p>
      )}
    </section>
  );
}

function PreviewCard({ response }: { response: PreviewResponse }) {
  const html = response.contentType.startsWith("text/html");
  const ok = response.status != null && response.status < 400;
  return (
    <div className="feed-item">
      <div className="who">
        <span className="mono">
          {response.method} {response.path}
        </span>
        <span className="meta">
          <Badge tone={response.status == null ? "critical" : ok ? "good" : "warn"}>
            {response.status ?? "no response"}
          </Badge>
        </span>
      </div>
      {response.error && <div className="content">{response.error}</div>}
      {response.location && <div className="content">→ redirects to {response.location}</div>}
      {html ? (
        // Untrusted page: an empty sandbox blocks scripts, forms, popups and same-origin access.
        <iframe
          title={`Preview of ${response.method} ${response.path}`}
          sandbox=""
          referrerPolicy="no-referrer"
          srcDoc={response.body}
          style={{ width: "100%", height: 240, border: "1px solid var(--border)", borderRadius: 8, background: "#fff" }}
        />
      ) : (
        response.body && <pre className="content mono" style={{ margin: 0, maxHeight: 220, overflow: "auto" }}>{prettyBody(response)}</pre>
      )}
    </div>
  );
}

export function LivePreview({ card }: { card: Scorecard }) {
  const { preview, app } = appBenchReport(card);
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Live preview</h2>
        <p>{app.title}, built by the team, answering real requests</p>
      </div>
      <div className="stack" style={{ padding: "12px 20px 20px", gap: 10 }}>
        {preview.error && <div className="notice notice-error">{preview.error}</div>}
        {preview.responses.map((r, i) => (
          <PreviewCard key={`${r.method}-${r.path}-${i}`} response={r} />
        ))}
      </div>
    </section>
  );
}

export function CodeViewer({ card }: { card: Scorecard }) {
  const { files, issues } = appBenchReport(card);
  const [selected, setSelected] = useState(files.find((f) => f.path === "app.py")?.path ?? files[0]?.path ?? null);
  const file = files.find((f) => f.path === selected);
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Code</h2>
        <p>
          {files.length} file{files.length === 1 ? "" : "s"} · {issues.length} static audit finding{issues.length === 1 ? "" : "s"}
        </p>
      </div>
      {files.length === 0 ? (
        <p className="muted" style={{ padding: "8px 20px 20px" }}>The team wrote no files.</p>
      ) : (
        <div style={{ padding: "12px 20px 20px" }} className="stack">
          <div className="row" role="tablist" aria-label="Files">
            {files.map((f) => (
              <button
                key={f.path}
                type="button"
                role="tab"
                aria-selected={f.path === selected}
                className={`btn${f.path === selected ? " btn-primary" : ""}`}
                style={{ minHeight: 30, padding: "4px 12px", fontSize: 13 }}
                onClick={() => setSelected(f.path)}
              >
                {f.path}
              </button>
            ))}
          </div>
          {issues.length > 0 && (
            <ul style={{ margin: 0, paddingLeft: 18, fontSize: 13 }}>
              {issues.map((i, n) => (
                <li key={n}>
                  <Badge tone={i.severity === "high" ? "critical" : "warn"}>{i.severity}</Badge>{" "}
                  <span className="mono">
                    {i.filename}:{i.line}
                  </span>{" "}
                  {i.message}
                </li>
              ))}
            </ul>
          )}
          {file && (
            <pre
              className="mono"
              style={{
                margin: 0,
                maxHeight: 520,
                overflow: "auto",
                padding: 16,
                borderRadius: 8,
                background: "var(--surface-sunken)",
                border: "1px solid var(--border)",
                fontSize: 12.5,
                lineHeight: 1.55,
              }}
            >
              {file.content}
            </pre>
          )}
        </div>
      )}
    </section>
  );
}
