import { useEffect, useMemo, useState } from "react";

import { Feed } from "../components/Feed";
import { Scrubber } from "../components/Scrubber";
import { Shell } from "../components/Shell";
import { type NodeMeta, TopologyGraph } from "../components/TopologyGraph";
import { Dot, Notice, Skeleton, StatTile, StateBadge } from "../components/ui";
import { api } from "../lib/api";
import { colorMap } from "../lib/colors";
import { fmtClock, fmtCount, fmtDuration, fmtScore, fmtUsd, titleCase } from "../lib/format";
import { useAsync, useMissionStream } from "../lib/hooks";
import { elapsedMs, viewAt } from "../lib/missionState";
import { href } from "../lib/router";

const SPEEDS = [1, 4, 16] as const;
const BASE_STEP_MS = 260;

function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const id = window.setInterval(() => setNow(Date.now()), 500);
    return () => window.clearInterval(id);
  }, [active]);
  return now;
}

export function MissionControl({ missionId }: { missionId: string }) {
  const stream = useMissionStream(missionId);
  const detail = useAsync(() => api.mission(missionId), [missionId, stream.ended]);
  const teamId = detail.data?.spec.team_id ?? null;
  const team = useAsync(() => (teamId ? api.team(teamId) : Promise.resolve(null)), [teamId]);

  const [cursor, setCursor] = useState<number | null>(null); // null: follow live
  const [playing, setPlaying] = useState(false);
  const [speed, setSpeed] = useState<(typeof SPEEDS)[number]>(4);

  const total = stream.events.length;
  const position = cursor ?? total;
  const following = cursor === null;
  const view = useMemo(() => viewAt(stream.events, position), [stream.events, position]);

  useEffect(() => {
    if (!playing) return;
    const id = window.setInterval(() => setCursor((c) => Math.min((c ?? total) + 1, total)), BASE_STEP_MS / speed);
    return () => window.clearInterval(id);
  }, [playing, speed, total]);
  useEffect(() => {
    // Replay caught up: rejoin the live stream, or rest on the last event of a finished one.
    if (playing && cursor !== null && cursor >= total) {
      setPlaying(false);
      setCursor(stream.ended ? total : null);
    }
  }, [playing, cursor, total, stream.ended]);

  const live = following && !stream.ended && view.phase !== "error";
  const now = useNow(live);
  const elapsed = live && view.startedAt ? Math.max(elapsedMs(view), now - view.startedAt) : elapsedMs(view);

  const meta = useMemo<Record<string, NodeMeta>>(() => {
    const t = team.data;
    const ids = t ? t.agents.map((a) => a.agent_id) : view.order;
    const colors = colorMap(ids);
    return Object.fromEntries(
      ids.map((id) => {
        const card = t?.agents.find((a) => a.agent_id === id);
        return [id, { codename: card?.codename ?? id, icon: card?.icon ?? "●", color: colors[id] ?? "" }];
      }),
    );
  }, [team.data, view.order]);
  const names = Object.fromEntries(Object.entries(meta).map(([id, m]) => [id, m.codename]));
  const colors = Object.fromEntries(Object.entries(meta).map(([id, m]) => [id, m.color]));
  const stances = team.data && view.topology ? team.data.seats[view.topology as keyof typeof team.data.seats]?.options.stances : undefined;

  const card = view.scorecard ?? detail.data?.scorecard ?? null;
  const currentSeq = following ? null : (stream.events[position - 1]?.seq ?? null);
  const notFound = detail.error?.includes("not found");

  return (
    <Shell
      crumbs={[
        ...(teamId ? [{ label: team.data?.name ?? teamId, to: href("team", teamId) }] : []),
        { label: `Mission ${missionId.slice(0, 8)}` },
      ]}
    >
      {notFound && (
        <Notice tone="error">
          This dashboard no longer holds mission {missionId.slice(0, 8)} (missions live in memory and a restart clears
          them). Its run is still in the <a href="/recorder">Flight Recorder</a>.
        </Notice>
      )}
      {stream.error && !notFound && <Notice tone="error">{stream.error}</Notice>}

      <section className="mc-head">
        <div className="stack" style={{ gap: 4 }}>
          <span className="eyebrow">Mission Control</span>
          <div className="row">
            <h1 style={{ fontSize: 28 }}>{team.data?.name ?? view.teamId ?? "Mission"}</h1>
            <StateBadge state={view.phase === "finished" ? "finished" : view.phase} label={titleCase(view.phase)} />
          </div>
          <p className="secondary">
            {view.topology ? `${titleCase(view.topology)} topology` : "Connecting…"}
            {view.routingMode ? ` · ${view.routingMode} routing` : ""}
            {view.provider ? ` · ${view.provider}/${view.model}` : ""}
          </p>
        </div>
        <div className="row">
          <span className="chip num" style={{ fontSize: 16, padding: "6px 14px" }} aria-label="Elapsed time">
            ⏱ {card?.duration_ms != null && view.phase === "finished" ? fmtDuration(card.duration_ms) : fmtClock(elapsed)}
          </span>
          {teamId && (
            <a className="btn" href={href("team", teamId, "setup")}>
              New mission
            </a>
          )}
        </div>
      </section>

      {view.task && (
        <p className="notice">
          <strong>Task:</strong> {view.task}
        </p>
      )}

      {view.phase === "finished" && card && (
        <div className="done-banner" role="status">
          <div>
            <strong style={{ fontSize: 18 }}>
              Mission complete · accuracy {fmtScore(card.accuracy_score)}
              {card.goal_achieved ? " · goal achieved" : ""}
            </strong>
            <p className="secondary">
              {card.total_hops} hops · {fmtCount(card.total_tokens)} tokens · {fmtUsd(card.cost_usd)} ·{" "}
              {card.policy_blocks} blocked by policy
            </p>
          </div>
          <a className="btn btn-primary" href={href("mission", missionId, "report")}>
            Open the Report Card →
          </a>
        </div>
      )}

      <div className="mc-metrics">
        <StatTile label="Hops" value={<span className="num">{view.totals.hops}</span>} />
        <StatTile
          label="Tokens"
          value={<span className="num">{fmtCount(view.totals.promptTokens + view.totals.completionTokens)}</span>}
          sub={`${fmtCount(view.totals.promptTokens)} in · ${fmtCount(view.totals.completionTokens)} out`}
        />
        <StatTile label="Tool calls" value={<span className="num">{view.totals.toolCalls}</span>} />
        <StatTile
          label="Blocked by policy"
          value={<span className="num">{view.totals.blocks}</span>}
          sub={view.totals.blocks ? "✋ see the feed" : "none"}
        />
        <StatTile
          label="Accuracy"
          value={<span className="num">{view.evaluation ? fmtScore(view.evaluation.accuracy) : "–"}</span>}
          sub={view.evaluation ? (view.evaluation.goal ? "goal achieved" : "goal not achieved") : "graded at the end"}
        />
      </div>

      <div className="mc-grid">
        <section className="panel mc-stage" aria-label="Live topology">
          <div className="stage-graph">
            {view.graph ? (
              <TopologyGraph
                topology={view.topology ?? "mesh"}
                graph={view.graph}
                meta={meta}
                stances={stances}
                live={{ agents: view.agents, flight: view.flight, activeEdges: view.activeEdges }}
                label={`Live ${view.topology} topology`}
              />
            ) : (
              <Skeleton height={400} />
            )}
          </div>
          <div className="agent-strip">
            {view.order.map((id) => {
              const a = view.agents[id];
              if (!a) return null;
              return (
                <div key={id} className="agent-stat">
                  <strong>
                    <Dot color={colors[id] ?? ""} /> {names[id] ?? id}
                  </strong>
                  <span className="num">
                    {a.status === "thinking" ? "thinking…" : `${a.hops} hop${a.hops === 1 ? "" : "s"}`} ·{" "}
                    {fmtCount(a.tokens)} tok
                  </span>
                  <span className="num">
                    {a.toolCalls} tools{a.blocks ? ` · ✋ ${a.blocks}` : ""}
                    {a.skills.length ? ` · ${a.skills.length} skills` : ""}
                  </span>
                </div>
              );
            })}
          </div>
          {view.files.length > 0 && (
            <div style={{ padding: "0 16px 14px" }}>
              <div className="muted" style={{ fontSize: 12, fontWeight: 600, marginBottom: 6 }}>
                Workspace ({view.files.length} file{view.files.length === 1 ? "" : "s"})
              </div>
              <div className="tool-list">
                {view.files.map((f) => (
                  <span key={f.path} className="tool" title={`written by ${names[f.agent] ?? f.agent}`}>
                    📄 {f.path}
                  </span>
                ))}
              </div>
            </div>
          )}
          <Scrubber
            position={position}
            total={total}
            following={following}
            playing={playing}
            onSeek={(p) => {
              setPlaying(false);
              setCursor(p >= total && !stream.ended ? null : p);
            }}
            onPlay={() => {
              if (position >= total) setCursor(0);
              setPlaying(true);
            }}
            onPause={() => {
              setPlaying(false);
              setCursor(position);
            }}
            onLive={() => {
              setPlaying(false);
              setCursor(null);
            }}
          />
          <div className="row" style={{ padding: "0 16px 14px", justifyContent: "flex-end" }}>
            <span className="muted" style={{ fontSize: 12 }}>
              Replay speed
            </span>
            <div className="segmented">
              {SPEEDS.map((s) => (
                <button key={s} type="button" aria-pressed={speed === s} onClick={() => setSpeed(s)}>
                  {s}×
                </button>
              ))}
            </div>
          </div>
        </section>

        <section className="panel feed" aria-label="Message feed">
          <div className="panel-head">
            <h2>Feed</h2>
            <p>{following ? "following live" : `rewound to event ${position}`}</p>
          </div>
          <Feed items={view.feed} names={names} colors={colors} follow={following} currentSeq={currentSeq} />
        </section>
      </div>
    </Shell>
  );
}
