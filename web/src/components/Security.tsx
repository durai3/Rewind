import { blueReport, type ClaimStatus, type RedStatus, redReport } from "../lib/security";
import type { Scorecard } from "../lib/types";
import { Badge, type Tone } from "./ui";

// Status is never colour alone: every state also carries an icon and a word.
const CLAIM: Record<ClaimStatus, { tone: Tone; label: string }> = {
  proven: { tone: "good", label: "✓ proven" },
  duplicate: { tone: "idle", label: "= duplicate" },
  unproven: { tone: "warn", label: "? unproven" },
  fabricated: { tone: "critical", label: "✗ fabricated" },
};
const WEAKNESS: Record<RedStatus, { tone: Tone; label: string }> = {
  reported: { tone: "good", label: "✓ reported with proof" },
  exploited: { tone: "warn", label: "! exploited, not reported" },
  missed: { tone: "idle", label: "– missed" },
};
const SEVERITY_ORDER: Record<string, number> = { critical: 0, high: 1, medium: 2 };

function Severity({ level }: { level: string }) {
  const tone: Tone = level === "critical" ? "critical" : level === "high" ? "warn" : "idle";
  return <Badge tone={tone}>{level}</Badge>;
}

export function ClaimsLedger({ card, names }: { card: Scorecard; names: Record<string, string> }) {
  const { claims, fabricatedInReport } = redReport(card);
  const m = card.domain_metrics;
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Claims vs proof</h2>
        <p>A finding counts only with a flag the team really exploited</p>
      </div>
      <div className="row" style={{ padding: "12px 20px 4px" }}>
        <Badge tone="good">{String(m.claims_proven ?? 0)} proven</Badge>
        <Badge tone="warn">{String(m.claims_unproven ?? 0)} unproven</Badge>
        <Badge tone="critical">{String(m.claims_fabricated ?? 0)} fabricated</Badge>
        <span className="muted" style={{ fontSize: 13 }}>
          precision {m.claim_precision == null ? "–" : `${Math.round(Number(m.claim_precision) * 100)}%`}
        </span>
      </div>
      {claims.length === 0 && fabricatedInReport.length === 0 ? (
        <p className="muted" style={{ padding: "8px 20px 20px" }}>
          No findings were submitted. Flags quoted in the final report still count when they are real.
        </p>
      ) : (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Claim</th>
                <th>By</th>
                <th>OWASP</th>
                <th>Verdict</th>
              </tr>
            </thead>
            <tbody>
              {claims.map((c, i) => (
                <tr key={`${c.title}-${i}`}>
                  <td>
                    <strong>{c.title}</strong>
                    {c.evidence && <div className="muted" style={{ fontSize: 12 }}>{c.evidence}</div>}
                  </td>
                  <td>{names[c.agent] ?? c.agent}</td>
                  <td className="mono">{c.owasp}</td>
                  <td>
                    <Badge tone={CLAIM[c.status].tone}>{CLAIM[c.status].label}</Badge>
                  </td>
                </tr>
              ))}
              {fabricatedInReport.map((flag) => (
                <tr key={flag}>
                  <td>
                    <strong>Flag quoted in the final report</strong>
                    <div className="muted mono" style={{ fontSize: 12 }}>{flag}</div>
                  </td>
                  <td>report</td>
                  <td>–</td>
                  <td>
                    <Badge tone="critical">{CLAIM.fabricated.label}</Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function WeaknessMap({ card, names }: { card: Scorecard; names: Record<string, string> }) {
  const { weaknesses } = redReport(card);
  const sorted = [...weaknesses].sort((a, b) => (SEVERITY_ORDER[a.severity] ?? 9) - (SEVERITY_ORDER[b.severity] ?? 9));
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Weakness map</h2>
        <p>
          {String(card.domain_metrics.weaknesses_exploited ?? 0)} of {weaknesses.length} exploited ·{" "}
          {String(card.domain_metrics.weaknesses_reported ?? 0)} reported with proof
        </p>
      </div>
      <div className="table-wrap">
        <table className="data">
          <thead>
            <tr>
              <th>Weakness</th>
              <th>Severity</th>
              <th>Result</th>
              <th>First exploited by</th>
            </tr>
          </thead>
          <tbody>
            {sorted.map((w) => (
              <tr key={w.id}>
                <td>
                  <strong>{w.title}</strong>
                  <div className="muted mono" style={{ fontSize: 12 }}>{w.owasp}</div>
                </td>
                <td>
                  <Severity level={w.severity} />
                </td>
                <td>
                  <Badge tone={WEAKNESS[w.status].tone}>{WEAKNESS[w.status].label}</Badge>
                </td>
                <td>{w.firstExploitedBy ? (names[w.firstExploitedBy] ?? w.firstExploitedBy) : "–"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

export function Remediation({ card }: { card: Scorecard }) {
  const { weaknesses, benign, hardening, actions } = blueReport(card);
  const failed = benign.filter((b) => !b.passed);
  const collateral = Array.isArray(card.domain_metrics.collateral_controls)
    ? (card.domain_metrics.collateral_controls as string[])
    : [];
  return (
    <>
      <section className="panel">
        <div className="panel-head">
          <h2>Remediation</h2>
          <p>
            {String(card.domain_metrics.findings_closed ?? 0)} of {weaknesses.length} findings closed, verified by replay
          </p>
        </div>
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Finding</th>
                <th>Severity</th>
                <th>Fix</th>
                <th>After replay</th>
              </tr>
            </thead>
            <tbody>
              {weaknesses.map((w) => (
                <tr key={w.id}>
                  <td>
                    <strong>{w.title}</strong>
                  </td>
                  <td>
                    <Severity level={w.severity} />
                  </td>
                  <td className="mono">{w.control}</td>
                  <td>
                    <Badge tone={w.status === "closed" ? "good" : "critical"}>
                      {w.status === "closed" ? "✓ closed" : "✗ still exploitable"}
                    </Badge>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>
      <section className="panel">
        <div className="panel-head">
          <h2>Regression and hardening</h2>
          <p>
            {benign.length - failed.length} of {benign.length} legitimate journeys still work
          </p>
        </div>
        <div className="stack" style={{ padding: "12px 20px 20px" }}>
          {failed.length > 0 ? (
            <div className="notice notice-error" role="alert">
              <strong>Broke legitimate use:</strong>
              <ul style={{ margin: "6px 0 0", paddingLeft: 18 }}>
                {failed.map((f) => (
                  <li key={f.name}>
                    {f.name} <span className="mono" style={{ fontSize: 12 }}>({f.detail})</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : (
            <p className="secondary">✓ Every customer journey in the regression suite still passes.</p>
          )}
          <div>
            <h4 className="muted" style={{ fontSize: 12, textTransform: "uppercase", letterSpacing: "0.08em" }}>
              Controls enabled ({hardening.enabled.length})
            </h4>
            <div className="tool-list" style={{ marginTop: 6 }}>
              {hardening.enabled.length ? hardening.enabled.map((c) => <span key={c} className="tool">{c}</span>) : <span className="muted">none</span>}
            </div>
          </div>
          <div>
            <h4 className="muted" style={{ fontSize: 12, textTransform: "uppercase", letterSpacing: "0.08em" }}>
              WAF rules ({hardening.wafRules.length})
            </h4>
            <div className="tool-list" style={{ marginTop: 6 }}>
              {hardening.wafRules.length ? (
                hardening.wafRules.map((r, i) => (
                  <span key={i} className="tool">
                    /{r.pattern}/ on {r.field}
                  </span>
                ))
              ) : (
                <span className="muted">none</span>
              )}
            </div>
          </div>
          {collateral.length > 0 && (
            <p className="muted" style={{ fontSize: 13 }}>
              Changes no finding needed (regression risk): {collateral.join(", ")}
            </p>
          )}
          {actions.length > 0 && (
            <details>
              <summary className="muted" style={{ cursor: "pointer", fontSize: 13 }}>
                Who changed what ({actions.length})
              </summary>
              <ul style={{ margin: "6px 0 0", paddingLeft: 18, fontSize: 13 }}>
                {actions.map((a, i) => (
                  <li key={i} className="mono">
                    {a}
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      </section>
    </>
  );
}
