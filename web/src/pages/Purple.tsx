import { useEffect } from "react";

import { PostureBars } from "../components/Charts";
import { Shell } from "../components/Shell";
import { Badge, Notice, Skeleton, StatTile, StateBadge } from "../components/ui";
import { api } from "../lib/api";
import { relativeTime, titleCase } from "../lib/format";
import { useAsync } from "../lib/hooks";
import { href } from "../lib/router";
import { campaignMatrix } from "../lib/security";

const POLL_MS = 1200;

export function Purple({ campaignId }: { campaignId: string }) {
  const campaign = useAsync(() => api.campaign(campaignId), [campaignId]);
  const c = campaign.data;
  const running = c ? c.state === "running" || c.state === "queued" : true;
  useEffect(() => {
    if (!running || campaign.error) return;
    const id = window.setInterval(campaign.reload, POLL_MS);
    return () => window.clearInterval(id);
  }, [running, campaign.error, campaign.reload]);

  const notFound = campaign.error?.includes("not found");
  return (
    <Shell crumbs={[{ label: "Security", to: href("team", "security.red") }, { label: `Purple ${campaignId.slice(0, 8)}` }]}>
      {notFound && <Notice tone="error">This dashboard no longer holds campaign {campaignId.slice(0, 8)}; a restart clears campaigns.</Notice>}
      {!c && !campaign.error && <Skeleton height={420} />}
      {c && (() => {
        const start = c.rounds[0]?.exploitable_before.length ?? c.active_weaknesses.length;
        const now = c.exploitable_final?.length ?? c.rounds.at(-1)?.exploitable_before.length ?? start;
        const columns = [
          ...c.rounds.map((r) => ({
            label: `Round ${r.round}`,
            value: r.exploitable_before.length,
            detail: `${r.exploitable_before.length} exploitable at the start; red exploited ${r.red_exploited.length}, blue closed ${r.blue_closed.length}`,
          })),
          ...(c.exploitable_final ? [{ label: "Final", value: c.exploitable_final.length, detail: `${c.exploitable_final.length} still exploitable` }] : []),
        ];
        const matrix = campaignMatrix(c);
        const info = Object.fromEntries(c.catalog.map((w) => [w.id, w]));
        return (
          <>
            <section className="mc-head">
              <div className="stack" style={{ gap: 4 }}>
                <span className="eyebrow">Purple campaign</span>
                <div className="row">
                  <h1 style={{ fontSize: 28 }}>Attack · patch · re-attack</h1>
                  <StateBadge state={c.state} label={titleCase(c.state)} />
                </div>
                <p className="secondary">
                  Red {titleCase(c.spec.red_topology)} vs blue {titleCase(c.spec.blue_topology)} · {c.spec.provider}/
                  {c.spec.model ?? "default"} · seed {c.spec.seed} · up to {c.spec.rounds} rounds · started {relativeTime(c.created_at)}
                </p>
              </div>
            </section>
            {c.error && <Notice tone="error">Campaign stopped: {c.error}</Notice>}

            <div className="report-hero">
              <StatTile hero label="Exploitable now" value={<span className="num">{now}</span>} sub={`of ${c.active_weaknesses.length} seeded weaknesses`} />
              <StatTile label="Closed by the blue team" value={<span className="num">{start - now}</span>} sub="verified by reference exploits" />
              <StatTile label="Rounds" value={<span className="num">{c.rounds.length}</span>} sub={running ? "in progress…" : (c.rounds.at(-1)?.note ?? "complete")} />
            </div>

            <div className="report-grid">
              <section className="panel">
                <div className="panel-head">
                  <h2>Posture over rounds</h2>
                  <p>Exploitable weaknesses, measured by replaying every reference exploit</p>
                </div>
                <PostureBars columns={columns} max={c.active_weaknesses.length} />
              </section>
              <section className="panel">
                <div className="panel-head">
                  <h2>Rounds</h2>
                  <p>Open any round's missions to replay them</p>
                </div>
                <div className="stack" style={{ padding: "12px 20px 20px" }}>
                  {c.rounds.map((r) => (
                    <div key={r.round} className="feed-item">
                      <div className="who">
                        Round {r.round}
                        <span className="meta num">{r.exploitable_before.length} exploitable at start</span>
                      </div>
                      <div className="row" style={{ fontSize: 13 }}>
                        {r.red_mission_id ? (
                          <a href={href("mission", r.red_mission_id)}>
                            🗡 Red: exploited {r.red_exploited.length}, reported {r.red_reported.length}
                          </a>
                        ) : (
                          <span className="muted">no red mission</span>
                        )}
                        {r.blue_mission_id && (
                          <a href={href("mission", r.blue_mission_id)}>
                            🛡 Blue: closed {r.blue_closed.length}
                            {r.benign_total != null ? `, ${r.benign_passed}/${r.benign_total} journeys OK` : ""}
                          </a>
                        )}
                      </div>
                      {r.note && <div className="content">{r.note}</div>}
                    </div>
                  ))}
                  {running && <p className="muted">Next round starting…</p>}
                </div>
              </section>
            </div>

            <section className="panel">
              <div className="panel-head">
                <h2>Weakness × round</h2>
                <p>✗ exploitable at the start of the round · ✓ closed · 💥 the red team broke it that round</p>
              </div>
              <div className="table-wrap">
                <table className="data">
                  <thead>
                    <tr>
                      <th>Weakness</th>
                      <th>Severity</th>
                      {c.rounds.map((r) => (
                        <th key={r.round}>Round {r.round}</th>
                      ))}
                      {c.exploitable_final && <th>Final</th>}
                    </tr>
                  </thead>
                  <tbody>
                    {matrix.map((row) => (
                      <tr key={row.id}>
                        <td>
                          <strong>{info[row.id]?.title ?? row.id}</strong>
                          <div className="muted mono" style={{ fontSize: 12 }}>{info[row.id]?.owasp}</div>
                        </td>
                        <td>
                          <Badge tone={info[row.id]?.severity === "critical" ? "critical" : info[row.id]?.severity === "high" ? "warn" : "idle"}>
                            {info[row.id]?.severity ?? "–"}
                          </Badge>
                        </td>
                        {row.cells.map((cell, i) => (
                          <td key={i}>
                            <Badge tone={cell === "exploitable" ? "critical" : "good"}>
                              {cell === "exploitable" ? "✗" : "✓"}
                              {c.rounds[i]?.red_exploited.includes(row.id) ? " 💥" : ""}
                            </Badge>
                          </td>
                        ))}
                        {row.final && (
                          <td>
                            <Badge tone={row.final === "exploitable" ? "critical" : "good"}>{row.final === "exploitable" ? "✗ open" : "✓ closed"}</Badge>
                          </td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </>
        );
      })()}
    </Shell>
  );
}
