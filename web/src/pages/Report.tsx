import { useMemo, useState } from "react";

import { type SeatRow, SeatBars, TimelineChart } from "../components/Charts";
import { CodeViewer, HiddenTests, LivePreview } from "../components/AppBench";
import { FinanceReport } from "../components/FinanceReport";
import { ClaimsLedger, Remediation, WeaknessMap } from "../components/Security";
import { Shell } from "../components/Shell";
import { Notice, Skeleton, StatTile, StateBadge } from "../components/ui";
import { api } from "../lib/api";
import { colorMap } from "../lib/colors";
import { fmtCount, fmtDuration, fmtScore, fmtUsd, titleCase, withoutToolLines } from "../lib/format";
import { useAsync, useMissionStream } from "../lib/hooks";
import { href } from "../lib/router";
import { isAppBench } from "../lib/appbench";
import { isMarket } from "../lib/finance";
import { securityMode } from "../lib/security";
import { buildTimeline } from "../lib/timeline";
import { type MissionSummary, type Scorecard, TOPOLOGIES } from "../lib/types";

function metricValue(value: unknown): string {
  if (typeof value === "boolean") return value ? "yes" : "no";
  if (typeof value === "number") return Number.isInteger(value) ? fmtCount(value) : value.toFixed(4);
  if (Array.isArray(value)) return value.length ? value.join(", ") : "none";
  if (value == null) return "–";
  return typeof value === "object" ? JSON.stringify(value) : String(value);
}

function download(card: Scorecard) {
  const blob = new Blob([JSON.stringify(card, null, 2)], { type: "application/json" });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `rewind-${card.team_id}-${card.topology}-${card.mission_id.slice(0, 8)}.json`;
  a.click();
  URL.revokeObjectURL(url);
}

function FinalOutput({ text }: { text: string }) {
  const [raw, setRaw] = useState(false);
  const clean = withoutToolLines(text);
  return (
    <>
      <div className="output">{(raw ? text : clean.text) || "(no prose: the reply was tool calls only)"}</div>
      {clean.hidden > 0 && (
        <div style={{ padding: "0 20px 16px" }}>
          <button type="button" className="link-btn" onClick={() => setRaw((v) => !v)}>
            {raw ? "Hide tool protocol lines" : `Show ${clean.hidden} tool protocol lines`}
          </button>
        </div>
      )}
    </>
  );
}

function Compare({ current, missions }: { current: Scorecard; missions: MissionSummary[] }) {
  const peers = missions.filter((m) => m.spec.team_id === current.team_id && m.state === "finished");
  const maxTokens = Math.max(1, ...peers.map((m) => m.total_tokens ?? 0));
  if (peers.length < 2)
    return (
      <p className="muted" style={{ padding: "8px 20px 20px" }}>
        Run this team under another topology to compare them here. In Phase 6, Auto runs the comparison for you and
        reports which differences are statistically real.
      </p>
    );
  return (
    <div className="table-wrap">
      <table className="data">
        <thead>
          <tr>
            <th>Topology</th>
            <th>Model</th>
            <th className="num">Accuracy</th>
            <th>Accuracy</th>
            <th className="num">Tokens</th>
            <th>Tokens</th>
            <th className="num">Time</th>
          </tr>
        </thead>
        <tbody>
          {peers.map((m) => (
            <tr key={m.mission_id} style={m.mission_id === current.mission_id ? { fontWeight: 650 } : undefined}>
              <td>
                <a href={href("mission", m.mission_id, "report")}>{titleCase(m.spec.topology)}</a>
                {m.mission_id === current.mission_id ? " (this run)" : ""}
              </td>
              <td className="mono">
                {m.spec.provider}/{m.spec.model ?? "default"}
              </td>
              <td className="num">{fmtScore(m.accuracy_score)}</td>
              <td>
                <div className="meter" aria-hidden="true">
                  <i style={{ width: `${(m.accuracy_score ?? 0) * 100}%` }} />
                </div>
              </td>
              <td className="num">{fmtCount(m.total_tokens)}</td>
              <td>
                <div className="meter" aria-hidden="true">
                  <i style={{ width: `${((m.total_tokens ?? 0) / maxTokens) * 100}%` }} />
                </div>
              </td>
              <td className="num">{fmtDuration(m.duration_ms)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Report({ missionId }: { missionId: string }) {
  const detail = useAsync(() => api.mission(missionId), [missionId]);
  const stream = useMissionStream(missionId);
  const missions = useAsync(api.missions, [missionId]);
  const card = detail.data?.scorecard ?? null;
  const team = useAsync(() => (card ? api.team(card.team_id) : Promise.resolve(null)), [card?.team_id]);

  const ids = team.data?.agents.map((a) => a.agent_id) ?? card?.seat_costs.map((s) => s.agent_id) ?? [];
  const colors = colorMap(ids);
  const names = Object.fromEntries(
    ids.map((id) => [id, team.data?.agents.find((a) => a.agent_id === id)?.codename ?? id]),
  );
  const timeline = useMemo(() => buildTimeline(stream.events), [stream.events]);

  const seatRows: SeatRow[] = useMemo(() => {
    if (!card) return [];
    const order = (id: string) => (ids.indexOf(id) === -1 ? 99 : ids.indexOf(id));
    return [...card.seat_costs]
      .sort((a, b) => order(a.agent_id) - order(b.agent_id))
      .map((s) => ({
        id: `${s.agent_id}-${s.model}`,
        label: names[s.agent_id] ?? s.agent_id,
        color: colors[s.agent_id] ?? "var(--text-muted)",
        prompt: s.prompt_tokens,
        completion: s.completion_tokens,
        model: s.model,
        usd: s.usd,
      }));
    // ids/names/colors derive from team.data and card
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [card, team.data]);

  return (
    <Shell
      crumbs={[
        ...(card ? [{ label: team.data?.name ?? card.team_id, to: href("team", card.team_id) }] : []),
        { label: `Mission ${missionId.slice(0, 8)}`, to: href("mission", missionId) },
        { label: "Report Card" },
      ]}
    >
      {detail.error && <Notice tone="error">{detail.error}</Notice>}
      {!detail.data && !detail.error && <Skeleton height={400} />}
      {detail.data && !card && (
        <Notice>
          This mission is {detail.data.state}. The Report Card appears when it finishes:{" "}
          <a href={href("mission", missionId)}>watch it in Mission Control</a>.
        </Notice>
      )}
      {card && card.status === "error" && <Notice tone="error">The mission failed: {card.error}</Notice>}
      {card && card.status === "ok" && (
        <>
          <section className="mc-head">
            <div className="stack" style={{ gap: 4 }}>
              <span className="eyebrow">Report Card</span>
              <div className="row">
                <h1 style={{ fontSize: 28 }}>
                  {team.data?.name ?? card.team_id} · {titleCase(card.topology)}
                </h1>
                <StateBadge state={card.goal_achieved ? "finished" : "preview"} label={card.goal_achieved ? "Goal achieved" : "Goal not achieved"} />
              </div>
              <p className="secondary">
                {card.routing_mode} routing · {card.provider}/{card.model} · skills {card.skill_mode} · prompts{" "}
                {card.prompt_mode ?? "isolated_scoped"} · {new Date(card.started_at).toLocaleString()}
              </p>
            </div>
            <div className="row">
              <button type="button" className="btn" onClick={() => download(card)}>
                Download JSON
              </button>
              <a className="btn" href={href("mission", missionId)}>
                Replay in Mission Control
              </a>
            </div>
          </section>

          <div className="report-hero">
            <StatTile hero label="Accuracy" value={<span className="num">{fmtScore(card.accuracy_score)}</span>} sub="graded by the sandbox" />
            <StatTile label="Tokens" value={<span className="num">{fmtCount(card.total_tokens)}</span>} sub={`${fmtCount(card.prompt_tokens)} in · ${fmtCount(card.completion_tokens)} out`} />
            <StatTile
              label="Cost"
              value={fmtUsd(card.cost_usd)}
              sub={card.unpriced_models.length ? `no price for ${card.unpriced_models.join(", ")}` : "priced per seat model"}
            />
            <StatTile label="Time" value={<span className="num">{fmtDuration(card.duration_ms)}</span>} sub={card.converged ? "converged" : "did not converge"} />
            <StatTile label="Hops" value={<span className="num">{card.total_hops}</span>} sub={`${card.tool_calls} tool calls`} />
            <StatTile label="Blocked by policy" value={<span className="num">{card.policy_blocks}</span>} sub="hard principles and budgets" />
          </div>

          <div className="report-grid">
            <section className="panel">
              <div className="panel-head">
                <h2>Tokens per seat</h2>
                <p>Where the budget went</p>
              </div>
              <SeatBars rows={seatRows} />
            </section>
            <section className="panel">
              <div className="panel-head">
                <h2>Flight timeline</h2>
                <p>Each bar is one turn; ✋ marks blocked calls</p>
              </div>
              {stream.events.length ? (
                <TimelineChart timeline={timeline} names={names} colors={colors} />
              ) : (
                <Skeleton height={220} />
              )}
            </section>
          </div>

          {isMarket(card) && <FinanceReport card={card} names={names} />}
          {isAppBench(card) && (
            <>
              <div className="report-grid">
                <HiddenTests card={card} />
                <LivePreview card={card} />
              </div>
              <CodeViewer card={card} />
            </>
          )}
          {securityMode(card) === "red" && (
            <div className="report-grid">
              <ClaimsLedger card={card} names={names} />
              <WeaknessMap card={card} names={names} />
            </div>
          )}
          {securityMode(card) === "blue" && (
            <div className="report-grid">
              <Remediation card={card} />
            </div>
          )}

          <div className="report-grid">
            <section className="panel">
              <div className="panel-head">
                <h2>Sandbox grading</h2>
                <p>Deterministic ground truth, not an LLM judge</p>
              </div>
              <dl className="metrics-list">
                {Object.entries(card.domain_metrics).map(([k, v]) => (
                  <div key={k} style={{ display: "contents" }}>
                    <dt>{k.replaceAll("_", " ")}</dt>
                    <dd className="num">{metricValue(v)}</dd>
                  </div>
                ))}
              </dl>
            </section>
            <section className="panel">
              <div className="panel-head">
                <h2>Seat table</h2>
                <p>The numbers behind the chart</p>
              </div>
              <div className="table-wrap">
                <table className="data">
                  <thead>
                    <tr>
                      <th>Agent</th>
                      <th>Model</th>
                      <th className="num">Prompt</th>
                      <th className="num">Completion</th>
                      <th className="num">Cost</th>
                    </tr>
                  </thead>
                  <tbody>
                    {seatRows.map((r) => (
                      <tr key={r.id}>
                        <td>{r.label}</td>
                        <td className="mono">{r.model}</td>
                        <td className="num">{fmtCount(r.prompt)}</td>
                        <td className="num">{fmtCount(r.completion)}</td>
                        <td className="num">{fmtUsd(r.usd)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </div>

          <section className="panel">
            <div className="panel-head">
              <h2>Final output</h2>
              <p>What the team handed back</p>
            </div>
            <FinalOutput text={card.final_output} />
          </section>

          <section className="panel">
            <div className="panel-head">
              <h2>Compare topologies</h2>
              <p>This team's finished missions in this session</p>
            </div>
            <div style={{ paddingTop: 8 }}>{missions.data && <Compare current={card} missions={missions.data} />}</div>
            <div className="row" style={{ padding: "0 20px 20px" }}>
              <span className="muted" style={{ fontSize: 13 }}>
                Try the same team as:
              </span>
              {TOPOLOGIES.filter((t) => t !== card.topology).map((t) => (
                <a key={t} className="btn" href={`${href("team", card.team_id, "setup")}?topology=${t}`}>
                  {titleCase(t)}
                </a>
              ))}
            </div>
          </section>
        </>
      )}
    </Shell>
  );
}
