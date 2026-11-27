import { useEffect } from "react";

import { Shell } from "../components/Shell";
import { Badge, Notice, Skeleton, StatTile, StateBadge } from "../components/ui";
import { api } from "../lib/api";
import { fmtCount, fmtDuration, relativeTime, titleCase } from "../lib/format";
import { useAsync } from "../lib/hooks";
import { href } from "../lib/router";
import type { FinaleFinding, FinaleStage, FinaleView } from "../lib/types";

const POLL_MS = 1200;

const STAGES: Record<FinaleStage["stage"], { icon: string; title: string; blurb: string }> = {
  build: { icon: "🏗", title: "Build", blurb: "The studio builds the app from its spec" },
  break: { icon: "🗡", title: "Break", blurb: "AppSec attacks that exact build" },
  fix: { icon: "🩹", title: "Fix", blurb: "The studio repairs what was found" },
};

function rate(stage: FinaleStage | undefined): number | null {
  if (!stage?.hidden_total) return null;
  return (stage.hidden_passed ?? 0) / stage.hidden_total;
}

function stageTeam(f: FinaleView, stage: FinaleStage["stage"]): string {
  const s = f.spec;
  if (stage === "break") return `${s.break_team_id} · ${titleCase(s.break_topology)}`;
  return `${s.build_team_id} · ${titleCase(stage === "build" ? s.build_topology : s.fix_topology)}`;
}

function StageCard({ finale, stage }: { finale: FinaleView; stage: FinaleStage }) {
  const info = STAGES[stage.stage];
  const metric =
    stage.stage === "break"
      ? stage.findings != null && `${stage.reproducible ?? 0} of ${stage.findings} findings reproduced`
      : stage.hidden_total != null && `${stage.hidden_passed}/${stage.hidden_total} hidden tests pass`;
  return (
    <div className={`stage-card stage-${stage.state}`}>
      <div className="row" style={{ justifyContent: "space-between" }}>
        <strong style={{ fontSize: 16 }}>
          <span aria-hidden="true">{info.icon}</span> {info.title}
        </strong>
        <StateBadge state={stage.state === "skipped" ? "idle" : stage.state} label={titleCase(stage.state)} />
      </div>
      <small className="muted">{info.blurb}</small>
      <div className="mono muted" style={{ fontSize: 12 }}>
        {stageTeam(finale, stage.stage)}
      </div>
      <div className="stage-metric num">{metric || (stage.state === "pending" ? "waiting" : "–")}</div>
      <div className="row muted" style={{ fontSize: 12 }}>
        {stage.tokens != null && <span className="num">{fmtCount(stage.tokens)} tokens</span>}
        {stage.duration_ms != null && <span className="num">{fmtDuration(stage.duration_ms)}</span>}
      </div>
      {stage.mission_id && <a href={href("mission", stage.mission_id)}>Watch or replay the mission →</a>}
    </div>
  );
}

function PassMeter({ label, stage }: { label: string; stage: FinaleStage | undefined }) {
  const value = rate(stage);
  return (
    <div className="meter-row">
      <span>{label}</span>
      <div className="meter-track" role="img" aria-label={`${label}: ${value == null ? "not measured" : `${Math.round(value * 100)}%`}`}>
        {value != null && <div className="meter-fill" style={{ width: `${Math.max(value * 100, 1)}%` }} />}
      </div>
      <span className="num">
        {value == null ? "–" : `${stage!.hidden_passed}/${stage!.hidden_total} · ${Math.round(value * 100)}%`}
      </span>
    </div>
  );
}

const SEVERITY_TONE = { critical: "critical", high: "warn", medium: "idle", low: "idle" } as const;

function Findings({ findings }: { findings: FinaleFinding[] }) {
  if (!findings.length)
    return (
      <p className="muted" style={{ padding: "0 20px 20px" }}>
        No findings were filed against this build.
      </p>
    );
  return (
    <div className="table-wrap">
      <table className="data">
        <thead>
          <tr>
            <th>Severity</th>
            <th>Finding</th>
            <th>Attack steps</th>
            <th>Evidence</th>
          </tr>
        </thead>
        <tbody>
          {findings.map((f, i) => {
            const last = f.evidence.at(-1);
            return (
              <tr key={i}>
                <td>
                  <Badge tone={SEVERITY_TONE[f.severity]}>{f.severity}</Badge>
                </td>
                <td style={{ minWidth: 220 }}>
                  <strong>{f.title}</strong>
                  <div className="secondary" style={{ fontSize: 13 }}>{f.observed}</div>
                  <div className="muted mono" style={{ fontSize: 12 }}>{f.agent_id}</div>
                </td>
                <td className="mono" style={{ fontSize: 12 }}>
                  {f.steps.map((s, j) => (
                    <div key={j}>
                      {s.method} {s.path}
                    </div>
                  ))}
                </td>
                <td>
                  <Badge tone={f.reproducible ? "good" : "idle"}>{f.reproducible ? "reproduced" : "not reproduced"}</Badge>
                  {last && (
                    <div className="muted mono" style={{ fontSize: 12, marginTop: 4 }}>
                      last: {last.status ?? last.error ?? "–"}
                    </div>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

export function Finale({ finaleId }: { finaleId: string }) {
  const finale = useAsync(() => api.finale(finaleId), [finaleId]);
  const f = finale.data;
  const running = f ? f.state === "running" || f.state === "queued" : true;
  useEffect(() => {
    if (!running || finale.error) return;
    const id = window.setInterval(finale.reload, POLL_MS);
    return () => window.clearInterval(id);
  }, [running, finale.error, finale.reload]);

  const notFound = finale.error?.includes("not found");
  return (
    <Shell crumbs={[{ label: "Software", to: href("team", "software.studio") }, { label: `Finale ${finaleId.slice(0, 8)}` }]}>
      {notFound && <Notice tone="error">This dashboard no longer holds finale {finaleId.slice(0, 8)}; a restart clears finales.</Notice>}
      {finale.error && !notFound && <Notice tone="error">{finale.error}</Notice>}
      {!f && !finale.error && <Skeleton height={420} />}
      {f && (() => {
        const [build, attack, fix] = f.stages;
        const reproduced = f.findings.filter((x) => x.reproducible).length;
        const delta = f.improvement;
        return (
          <>
            <section className="mc-head">
              <div className="stack" style={{ gap: 4 }}>
                <span className="eyebrow">Build → Break → Fix</span>
                <div className="row">
                  <h1 style={{ fontSize: 28 }}>{f.app.title}</h1>
                  <StateBadge state={f.state} label={titleCase(f.state)} />
                </div>
                <p className="secondary">
                  Tier {f.app.tier} app · {f.spec.provider}/{f.spec.model ?? "default"} · up to {f.spec.max_rounds} rounds per stage ·
                  started {relativeTime(f.created_at)}
                </p>
              </div>
            </section>
            {f.error && <Notice tone="error">Finale stopped: {f.error}</Notice>}
            {f.note && <Notice>{f.note}</Notice>}

            <div className="report-hero">
              <StatTile
                hero
                label="Hidden tests after the fix"
                value={<span className="num">{rate(fix) == null ? "–" : `${Math.round(rate(fix)! * 100)}%`}</span>}
                sub={rate(build) == null ? "the grader's suite, never shown to either team" : `from ${Math.round(rate(build)! * 100)}% after the first build`}
              />
              <StatTile
                label="Change"
                value={<span className="num">{delta == null ? "–" : `${delta >= 0 ? "+" : ""}${Math.round(delta * 100)} pts`}</span>}
                sub={delta == null ? (running ? "in progress…" : "not measured") : delta > 0 ? "the fix closed real defects" : delta < 0 ? "the fix broke something" : "no change"}
              />
              <StatTile
                label="Findings reproduced"
                value={<span className="num">{attack?.findings == null ? "–" : `${reproduced}/${f.findings.length}`}</span>}
                sub="each one replayed against the build"
              />
            </div>

            <div className="pipeline">
              {f.stages.map((s, i) => (
                <div key={s.stage} className="pipeline-step">
                  <StageCard finale={f} stage={s} />
                  {i < f.stages.length - 1 && (
                    <span className="pipeline-arrow" aria-hidden="true">
                      →
                    </span>
                  )}
                </div>
              ))}
            </div>

            <section className="panel">
              <div className="panel-head">
                <h2>Hidden acceptance tests, before and after</h2>
                <p>The same grader suite both times; the Fix stage only ever saw the attackers' findings</p>
              </div>
              <div className="stack" style={{ padding: "12px 20px 20px", gap: 12 }}>
                <PassMeter label="After Build" stage={build} />
                <PassMeter label="After Fix" stage={fix} />
              </div>
            </section>

            <section className="panel">
              <div className="panel-head">
                <h2>Findings</h2>
                <p>Filed by the AppSec team with the exact requests; the sandbox replays each one and attaches the responses</p>
              </div>
              <div style={{ paddingTop: 8 }}>
                <Findings findings={f.findings} />
              </div>
            </section>
          </>
        );
      })()}
    </Shell>
  );
}
