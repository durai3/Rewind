import { Shell } from "../components/Shell";
import { Badge, Notice, Skeleton, StateBadge } from "../components/ui";
import { api } from "../lib/api";
import { type HistoryRow, advisorHint, topologyName } from "../lib/auto";
import { fmtCount, fmtDuration, fmtPct, fmtScore, titleCase } from "../lib/format";
import { useAsync } from "../lib/hooks";
import { href } from "../lib/router";

function HistoryTable({ rows, best }: { rows: HistoryRow[]; best?: string | null }) {
  // Sorted by mean accuracy, then fewer tokens: a plain leaderboard; the Advisor's
  // utility ranking is the pick shown above the table.
  const sorted = [...rows].sort(
    (a, b) => (b.accuracyMean ?? -1) - (a.accuracyMean ?? -1) || (a.tokensMean ?? Infinity) - (b.tokensMean ?? Infinity),
  );
  return (
    <div className="table-wrap">
      <table className="data">
        <thead>
          <tr>
            <th>Topology</th>
            <th className="num">Runs</th>
            <th className="num">Mean accuracy</th>
            <th className="num">Mean tokens</th>
            <th className="num">Mean time</th>
            <th className="num">Goal achieved</th>
          </tr>
        </thead>
        <tbody>
          {sorted.map((r) => (
            <tr key={r.topology}>
              <td>
                <strong>{topologyName(r.topology)}</strong>
                {best === r.topology && (
                  <span className="muted" style={{ fontSize: 12 }}>
                    {" "}
                    · Advisor's pick
                  </span>
                )}
              </td>
              <td className="num">
                {r.runs}
                {r.runs !== r.okRuns ? <span style={{ color: "var(--critical-text)" }}> ({r.runs - r.okRuns} failed)</span> : null}
              </td>
              <td className="num">{fmtScore(r.accuracyMean)}</td>
              <td className="num">{fmtCount(r.tokensMean)}</td>
              <td className="num">{fmtDuration(r.durationMsMean)}</td>
              <td className="num">{fmtPct(r.successRate)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Insights() {
  const insights = useAsync(api.insights, []);
  const data = insights.data;
  return (
    <Shell crumbs={[{ label: "Insights" }]}>
      <section className="stack" style={{ gap: 6 }}>
        <span className="eyebrow">Insights</span>
        <h1>What history says about each team's wiring</h1>
        <p className="secondary">
          Every mission and benchmark run recorded in this dashboard's database, per team and topology. Runs mix models and
          scenarios; a tournament is the controlled comparison.
        </p>
      </section>
      {insights.error && <Notice tone="error">{insights.error}</Notice>}
      {!data && !insights.error && <Skeleton height={360} />}
      {data && data.totalRuns === 0 && (
        <Notice>
          No runs recorded yet. Launch a mission or an <strong>Auto</strong> tournament from any team's setup screen and come back.
        </Notice>
      )}
      {data &&
        data.teams.map((team) => (
          <section key={team.teamId} className="panel">
            <div className="panel-head">
              <h2>
                <a href={href("team", team.teamId)}>{team.name}</a>
              </h2>
              <p>
                {team.runs} run{team.runs === 1 ? "" : "s"}
                {team.models.length ? ` · ${team.models.join(", ")}` : ""}
              </p>
            </div>
            <div className="stack" style={{ padding: "8px 20px 12px", gap: 8 }}>
              <div className="row" style={{ gap: 10 }}>
                <Badge tone={team.advisor.pick ? "good" : "idle"}>Advisor</Badge>
                <span>{advisorHint(team.advisor)}</span>
              </div>
              {team.latestTournament && (
                <div className="row" style={{ gap: 10, fontSize: 13 }}>
                  <StateBadge state={team.latestTournament.state} label={titleCase(team.latestTournament.state)} />
                  <a href={href("auto", team.latestTournament.id)}>
                    Latest tournament
                    {team.latestTournament.recommended ? `: recommends ${topologyName(team.latestTournament.recommended)}` : ""}
                  </a>
                  <span className="muted">
                    {team.latestTournament.missionsRun} of {team.latestTournament.missionsFullGrid} grid missions
                  </span>
                </div>
              )}
            </div>
            {team.topologies.length ? (
              <HistoryTable rows={team.topologies} best={team.advisor.basis === "team" || team.advisor.basis === "team+scenario" ? team.advisor.pick : null} />
            ) : (
              <p className="muted" style={{ padding: "0 20px 20px" }}>
                No missions yet for this team.
              </p>
            )}
          </section>
        ))}
      {data && data.sweeps.length > 0 && (
        <>
          <h2>Benchmark sweeps</h2>
          {data.sweeps.map((s) => (
            <section key={s.domain} className="panel">
              <div className="panel-head">
                <h2>{titleCase(s.domain)}</h2>
                <p>
                  {s.runs} run{s.runs === 1 ? "" : "s"} from <span className="mono">agent-bench</span> sweeps (no team recorded)
                </p>
              </div>
              <HistoryTable rows={s.topologies} />
            </section>
          ))}
        </>
      )}
    </Shell>
  );
}
