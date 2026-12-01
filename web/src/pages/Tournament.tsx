import { useEffect } from "react";

import { ParetoChart } from "../components/ParetoChart";
import { Shell } from "../components/Shell";
import { Badge, Notice, Skeleton, StatTile, StateBadge, type Tone } from "../components/ui";
import { api } from "../lib/api";
import {
  type Analysis,
  CRITERIA,
  type NemenyiView,
  RULE_LABEL,
  type Summary,
  type Tournament as TournamentView,
  type TopologyProgress,
  progressFraction,
  significanceStatements,
  topologyName,
} from "../lib/auto";
import { fmtCount, fmtDuration, fmtScore, fmtUsd, relativeTime, titleCase } from "../lib/format";
import { useAsync } from "../lib/hooks";
import { href } from "../lib/router";

const POLL_MS = 1200;

const STATUS_TONE: Record<TopologyProgress["status"], Tone> = {
  waiting: "idle",
  running: "live",
  advanced: "good",
  finalist: "good",
  eliminated: "idle",
};

const MISSION_MARK: Record<string, string> = { finished: "✓", error: "✗", running: "●", queued: "…" };

function ciHint(s: Summary, fmt: (v: number | null) => string): string | undefined {
  if (s.ci95Low == null || s.ci95High == null) return undefined;
  return `95% bootstrap CI: [${fmt(s.ci95Low)}, ${fmt(s.ci95High)}] (n=${s.n})`;
}

function meanSd(s: Summary, fmt: (v: number | null) => string): string {
  if (s.mean == null) return "–";
  return s.sd == null ? fmt(s.mean) : `${fmt(s.mean)} ± ${fmt(s.sd)}`;
}

function CriticalDifferenceChart({ cd }: { cd: NemenyiView }) {
  const k = cd.topologies.length;
  const W = 620;
  const padX = 56;
  const axisW = W - padX * 2;
  const xOf = (rank: number) => padX + ((rank - 1) / Math.max(k - 1, 1)) * axisW;
  const sorted = [...cd.topologies].sort((a, b) => (cd.averageRanks[a] ?? k) - (cd.averageRanks[b] ?? k));
  const cliqueRows = cd.cliques.length;
  const axisY = 46;
  const basePinY = axisY + 22 + cliqueRows * 12;
  const H = basePinY + sorted.length * 20 + 18;
  const cdEnd = Math.min(k, 1 + cd.criticalDifference);

  return (
    <figure style={{ margin: "6px 0 2px" }}>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        style={{ width: "100%", maxWidth: W, height: "auto", display: "block" }}
        role="img"
        aria-label={`Nemenyi critical-difference diagram across ${k} topologies, CD = ${cd.criticalDifference.toFixed(2)}`}
      >
        {/* CD caliper bar */}
        <line x1={xOf(1)} y1={16} x2={xOf(cdEnd)} y2={16} stroke="var(--text)" strokeWidth={2.2} />
        <line x1={xOf(1)} y1={12} x2={xOf(1)} y2={20} stroke="var(--text)" strokeWidth={1.6} />
        <line x1={xOf(cdEnd)} y1={12} x2={xOf(cdEnd)} y2={20} stroke="var(--text)" strokeWidth={1.6} />
        <text x={(xOf(1) + xOf(cdEnd)) / 2} y={11} textAnchor="middle" fontSize={11} fill="var(--text)">
          CD = {cd.criticalDifference.toFixed(2)} (α = {cd.alpha})
        </text>

        {/* Rank axis 1 .. k (1 = best) */}
        <line x1={padX} y1={axisY} x2={W - padX} y2={axisY} stroke="var(--border-strong, var(--text-muted))" strokeWidth={1.2} />
        {Array.from({ length: k }, (_, i) => i + 1).map((r) => (
          <g key={r}>
            <line x1={xOf(r)} y1={axisY - 4} x2={xOf(r)} y2={axisY + 4} stroke="var(--text-muted)" strokeWidth={1.2} />
            <text x={xOf(r)} y={axisY - 8} textAnchor="middle" fontSize={11} fill="var(--text-muted)">
              {r}{r === 1 ? " (best)" : ""}
            </text>
          </g>
        ))}

        {/* Indistinguishable cliques */}
        {cd.cliques.map((clique, idx) => {
          const rStart = cd.averageRanks[clique[0]!] ?? 1;
          const rEnd = cd.averageRanks[clique[clique.length - 1]!] ?? rStart;
          const y = axisY + 12 + idx * 12;
          return (
            <line
              key={clique.join("-")}
              x1={xOf(rStart)}
              y1={y}
              x2={xOf(rEnd)}
              y2={y}
              stroke="var(--text)"
              strokeWidth={3.2}
              strokeLinecap="round"
            />
          );
        })}

        {/* Topology rank pins */}
        {sorted.map((t, idx) => {
          const rank = cd.averageRanks[t] ?? k;
          const x = xOf(rank);
          const y = basePinY + idx * 20;
          const leftSide = rank <= (k + 1) / 2;
          return (
            <g key={t}>
              <line x1={x} y1={axisY} x2={x} y2={y} stroke="var(--accent)" strokeWidth={1.2} strokeDasharray="2 2" />
              <circle cx={x} cy={axisY} r={3.5} fill="var(--accent)" />
              <text
                x={leftSide ? x + 7 : x - 7}
                y={y + 3}
                textAnchor={leftSide ? "start" : "end"}
                fontSize={12}
                fill="var(--text)"
              >
                {topologyName(t)} ({rank.toFixed(2)})
              </text>
            </g>
          );
        })}
      </svg>
      <figcaption className="muted" style={{ fontSize: 12, marginTop: 4 }}>
        Demšar (2006) critical-difference diagram over {cd.blocks} shared seed block(s): thick horizontal bars join topologies whose average ranks differ by less than CD.
      </figcaption>
    </figure>
  );
}

function Recommendation({ t, analysis }: { t: TournamentView; analysis: Analysis }) {
  const rec = analysis.recommendation;
  if (!rec) return null;
  const done = t.state === "finished";
  const runs = t.runs[rec.topology] ?? [];
  const lastRun = runs.at(-1);
  return (
    <section className="done-banner" aria-live="polite">
      <div className="stack" style={{ gap: 8, flex: "1 1 260px", minWidth: 0 }}>
        <span className="eyebrow">{done ? "Recommendation" : "Provisional leader (still running)"}</span>
        <div className="row" style={{ gap: 12 }}>
          <h2 style={{ fontSize: 30 }}>{topologyName(rec.topology)}</h2>
          <Badge tone={rec.rule === "significant" ? "good" : "warn"}>{RULE_LABEL[rec.rule]}</Badge>
        </div>
        <p style={{ maxWidth: 820, lineHeight: 1.55 }}>{rec.text}</p>
      </div>
      {lastRun && (
        <a className="btn" href={href("mission", lastRun.missionId, "report")}>
          Open {topologyName(rec.topology)}'s report
        </a>
      )}
    </section>
  );
}

function Progress({ t }: { t: TournamentView }) {
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Progress</h2>
        <p>
          Round {Math.max(1, t.rounds.length)} of {t.schedule.length}: {t.schedule.join(" → ")} topologies per round
        </p>
      </div>
      <div className="stack" style={{ padding: "12px 20px 20px", gap: 10 }}>
        <div className="meter" role="progressbar" aria-valuemin={0} aria-valuemax={t.missionsPlanned} aria-valuenow={t.missionsDone}>
          <i style={{ width: `${Math.round(progressFraction(t) * 100)}%` }} />
        </div>
        {t.candidates.map((topology) => {
          const p = t.progress[topology];
          const runs = t.runs[topology] ?? [];
          return (
            <div key={topology} className="row" style={{ justifyContent: "space-between", gap: 12 }}>
              <div className="row" style={{ gap: 10 }}>
                <strong style={{ minWidth: 96 }}>{topologyName(topology)}</strong>
                <Badge tone={STATUS_TONE[p?.status ?? "waiting"]}>{p?.status ?? "waiting"}</Badge>
              </div>
              <div className="row" style={{ gap: 8, fontSize: 13 }}>
                {runs.map((r) => (
                  <a key={r.missionId} href={href("mission", r.missionId)} title={`Replicate ${r.replicate + 1}${r.seed != null ? ` · seed ${r.seed}` : ""} · ${r.state}`}>
                    #{r.replicate + 1} {MISSION_MARK[r.state] ?? "…"}
                  </a>
                ))}
                {!runs.length && <span className="muted">not started</span>}
              </div>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function Leaderboard({ analysis, t }: { analysis: Analysis; t: TournamentView }) {
  const usd = analysis.results.some((r) => r.costUsd != null);
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Leaderboard</h2>
        <p>
          Utility = {CRITERIA.map((c) => `${analysis.weights[c]} × ${c}`).join(" + ")}, each min-max normalised across topologies
          {analysis.costBasisNote ? ` (${analysis.costBasisNote})` : ""}
        </p>
      </div>
      <div className="table-wrap">
        <table className="data" style={{ whiteSpace: "nowrap" }}>
          <thead>
            <tr>
              <th>#</th>
              <th>Topology</th>
              <th className="num">Utility</th>
              <th className="num">Accuracy</th>
              <th className="num">Tokens</th>
              {usd && <th className="num">Cost</th>}
              <th className="num">Time</th>
              <th className="num">Blocks</th>
              <th className="num">Runs</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {analysis.results.map((r) => (
              <tr key={r.topology}>
                <td className="num">{r.rank}</td>
                <td>
                  <strong>{topologyName(r.topology)}</strong>
                  {r.pareto && (
                    <span className="muted" style={{ fontSize: 12 }}>
                      {" "}
                      · Pareto
                    </span>
                  )}
                </td>
                <td className="num">
                  <div className="row" style={{ justifyContent: "flex-end", gap: 8 }}>
                    <div className="meter" style={{ minWidth: 60 }} aria-hidden="true">
                      <i style={{ width: `${Math.round(r.utility * 100)}%` }} />
                    </div>
                    {r.utility.toFixed(3)}
                  </div>
                </td>
                <td className="num" title={ciHint(r.accuracy, fmtScore)}>{meanSd(r.accuracy, fmtScore)}</td>
                <td className="num" title={ciHint(r.tokens, fmtCount)}>{meanSd(r.tokens, fmtCount)}</td>
                {usd && (
                  <td className="num" title={r.costUsd ? ciHint(r.costUsd, fmtUsd) : undefined}>
                    {r.costUsd ? meanSd(r.costUsd, fmtUsd) : "unpriced"}
                  </td>
                )}
                <td className="num" title={ciHint(r.durationMs, fmtDuration)}>{meanSd(r.durationMs, fmtDuration)}</td>
                <td className="num">{meanSd(r.policyBlocks, (v) => (v == null ? "–" : String(v)))}</td>
                <td className="num">
                  {r.replicates}
                  {r.failures ? <span style={{ color: "var(--critical-text)" }}> ({r.failures} failed)</span> : null}
                </td>
                <td>
                  <Badge tone={STATUS_TONE[t.progress[r.topology]?.status ?? "waiting"]}>
                    {r.eliminatedAfterRound != null ? `out after round ${r.eliminatedAfterRound}` : (t.progress[r.topology]?.status ?? "–")}
                  </Badge>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function Significance({ analysis }: { analysis: Analysis }) {
  const statements = significanceStatements(analysis);
  return (
    <section className="panel">
      <div className="panel-head">
        <h2>Is the difference real?</h2>
        <p>Paired tests on per-replicate utility; every topology in a round ran the same seed</p>
      </div>
      <div className="stack" style={{ padding: "12px 20px 20px", gap: 10 }}>
        {statements.length ? statements.map((s) => <p key={s}>{s}</p>) : <p className="muted">Only one topology: nothing to compare.</p>}
        {analysis.nemenyi && <CriticalDifferenceChart cd={analysis.nemenyi} />}
        <small className="muted">
          Wilcoxon signed-rank by exact sign-flip enumeration; Friedman with a permutation p-value; Nemenyi post-hoc critical difference; 95% CIs on Leaderboard cells via 2,000-draw seeded bootstrap. Too few samples are reported as such, never as an invented p-value.
        </small>
      </div>
    </section>
  );
}

function AdvisorCheck({ t }: { t: TournamentView }) {
  const r = t.regret;
  if (!r) return null;
  return (
    <section className="panel panel-pad stack" style={{ gap: 6 }}>
      <strong>Advisor vs tournament</strong>
      {r.advisorPick ? (
        <p className="secondary">
          Before this tournament the Advisor suggested <strong>{topologyName(r.advisorPick)}</strong> (confidence {fmtScore(r.advisorConfidence)}). The
          tournament's utility winner is <strong>{r.tournamentWinner ? topologyName(r.tournamentWinner) : "–"}</strong>; regret{" "}
          <span className="num">{r.regret == null ? "–" : r.regret.toFixed(4)}</span> utility.
        </p>
      ) : (
        <p className="secondary">The Advisor had no history before this tournament; its runs now give it some.</p>
      )}
      {r.advisorPick && r.note && <small className="muted">{r.note}</small>}
    </section>
  );
}

export function Tournament({ tournamentId }: { tournamentId: string }) {
  const tournament = useAsync(() => api.tournament(tournamentId), [tournamentId]);
  const t = tournament.data;
  const running = t ? t.state === "running" || t.state === "queued" : true;
  useEffect(() => {
    if (!running || tournament.error) return;
    const id = window.setInterval(tournament.reload, POLL_MS);
    return () => window.clearInterval(id);
  }, [running, tournament.error, tournament.reload]);

  const notFound = tournament.error?.includes("not found");
  const analysis = t?.analysis ?? null;
  return (
    <Shell
      crumbs={[
        ...(t ? [{ label: t.teamId, to: href("team", t.teamId) }] : []),
        { label: `Auto ${tournamentId.slice(0, 8)}` },
      ]}
    >
      {notFound && <Notice tone="error">This dashboard no longer holds tournament {tournamentId.slice(0, 8)}; a restart clears tournaments.</Notice>}
      {tournament.error && !notFound && <Notice tone="error">{tournament.error}</Notice>}
      {!t && !tournament.error && <Skeleton height={420} />}
      {t && (
        <>
          <section className="mc-head">
            <div className="stack" style={{ gap: 4 }}>
              <span className="eyebrow">Auto tournament</span>
              <div className="row">
                <h1 style={{ fontSize: 28 }}>Which wiring wins?</h1>
                <StateBadge state={t.state} label={titleCase(t.state)} />
              </div>
              <p className="secondary">
                {t.teamId} · {t.provider}/{t.model ?? "default"} · {t.candidates.length} topologies × up to {t.replicates} replicate
                {t.replicates === 1 ? "" : "s"} · {titleCase(t.preset)} objective · successive halving {t.halving ? "on" : "off"}
                {t.seeded && t.baseSeed != null ? ` · seeds ${t.baseSeed}–${t.baseSeed + t.replicates - 1}` : ""} · started {relativeTime(t.createdAt)}
              </p>
            </div>
          </section>
          {t.error && <Notice tone="error">Tournament stopped: {t.error}</Notice>}

          {analysis && <Recommendation t={t} analysis={analysis} />}

          <div className="report-hero">
            <StatTile hero label="Missions run" value={<span className="num">{t.missionsDone}</span>} sub={`of ${t.missionsPlanned} planned`} />
            <StatTile
              label="Full grid would run"
              value={<span className="num">{t.missionsFullGrid}</span>}
              sub={t.halving ? `halving saves ${t.missionsFullGrid - t.missionsPlanned}` : "halving is off"}
            />
            <StatTile
              label="Pareto-optimal"
              value={<span className="num">{analysis?.pareto.length ?? 0}</span>}
              sub={analysis?.pareto.map(topologyName).join(", ") || "–"}
            />
          </div>

          <div className="report-grid">
            <Progress t={t} />
            <section className="panel">
              <div className="panel-head">
                <h2>Accuracy vs tokens</h2>
                <p>Up and to the left is better; hover a dot for its spread</p>
              </div>
              {analysis?.results.length ? <ParetoChart analysis={analysis} /> : <p className="muted" style={{ padding: 20 }}>Waiting for the first round…</p>}
            </section>
          </div>

          {analysis && analysis.results.length > 0 && <Leaderboard analysis={analysis} t={t} />}
          {analysis && <Significance analysis={analysis} />}
          <AdvisorCheck t={t} />

          {analysis?.recommendation && (
            <details className="panel panel-pad">
              <summary>
                <strong>Facts behind the recommendation</strong> <span className="muted">(every number in the text above comes from here)</span>
              </summary>
              <pre className="mono" style={{ whiteSpace: "pre-wrap", fontSize: 12, marginTop: 12 }}>
                {JSON.stringify(analysis.recommendation.facts, null, 2)}
              </pre>
            </details>
          )}
        </>
      )}
    </Shell>
  );
}
