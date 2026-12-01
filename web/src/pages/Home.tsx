import { Shell } from "../components/Shell";
import { Notice, Skeleton, StateBadge } from "../components/ui";
import { api } from "../lib/api";
import { fmtCount, fmtDuration, fmtScore, relativeTime } from "../lib/format";
import { useAsync } from "../lib/hooks";
import { href } from "../lib/router";
import type { MissionSummary, Providers } from "../lib/types";

function ProviderStrip({ providers }: { providers: Providers | null }) {
  if (!providers) return null;
  const items: { label: string; state: string; note: string }[] = [
    { label: "Mock", state: "ready", note: "offline, scripted" },
    {
      label: "Ollama",
      state: providers.ollama.ready ? "ready" : "error",
      note: providers.ollama.ready ? `${providers.ollama.models.length} local models` : "not running",
    },
    {
      label: "Gemini",
      state: providers.gemini.ready ? "ready" : providers.gemini.key_set ? "preview" : "planned",
      note: !providers.gemini.key_set
        ? "add GEMINI_API_KEY to .env"
        : !providers.gemini.allowed
          ? "start the dashboard with --allow-cloud"
          : (providers.gemini.error ?? `${providers.gemini.models.length} models`),
    },
  ];
  if (providers.openai.base_url)
    items.push({
      label: "vLLM (H100)",
      state: providers.openai.ready ? "ready" : "preview",
      note: providers.openai.base_url,
    });
  return (
    <div className="provider-strip" aria-label="Model providers">
      <span className="muted" style={{ fontSize: 13 }}>
        Models:
      </span>
      {items.map((i) => (
        <span key={i.label} className="chip" title={i.note}>
          <StateBadge state={i.state} label={i.label} />
          <span className="muted">{i.note}</span>
        </span>
      ))}
    </div>
  );
}

function RecentMissions({ missions }: { missions: MissionSummary[] }) {
  if (!missions.length)
    return (
      <p className="muted" style={{ padding: "0 20px 20px" }}>
        No missions yet in this session. Pick a team above to launch one.
      </p>
    );
  return (
    <div className="table-wrap">
      <table className="data">
        <thead>
          <tr>
            <th>Team</th>
            <th>Topology</th>
            <th>Model</th>
            <th>State</th>
            <th className="num">Accuracy</th>
            <th className="num">Tokens</th>
            <th className="num">Time</th>
            <th>Started</th>
          </tr>
        </thead>
        <tbody>
          {missions.slice(0, 12).map((m) => (
            <tr key={m.mission_id}>
              <td>
                <a href={href("mission", m.mission_id)}>{m.spec.team_id}</a>
              </td>
              <td>{m.spec.topology}</td>
              <td className="mono">
                {m.spec.provider}/{m.spec.model ?? "default"}
              </td>
              <td>
                <StateBadge state={m.state} />
              </td>
              <td className="num">{fmtScore(m.accuracy_score)}</td>
              <td className="num">{fmtCount(m.total_tokens)}</td>
              <td className="num">{fmtDuration(m.duration_ms)}</td>
              <td className="muted">{relativeTime(m.created_at)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function Home() {
  const domains = useAsync(api.domains, []);
  const providers = useAsync(api.providers, []);
  const missions = useAsync(api.missions, []);
  const campaigns = useAsync(api.campaigns, []);
  const finales = useAsync(api.finales, []);

  return (
    <Shell>
      <section className="hero">
        <span className="eyebrow">REWIND · flight simulator for AI agent teams</span>
        <h1>Rehearse your AI team before it ships.</h1>
        <p>
          Pick a mission, meet the team, choose how the agents talk to each other, and watch them work on a sandboxed
          copy of the real job. Every run is graded, costed and recorded, so you can rewind any message.
        </p>
        <div className="loop" aria-label="The REWIND loop">
          <span>Rehearse</span>
          <span>Measure</span>
          <span>Recommend</span>
          <span>Replay</span>
          <span>Gate</span>
        </div>
        <div className="row" style={{ gap: 10, flexWrap: "wrap" }}>
          <a className="btn btn-primary" href={href("onboard")}>
            + Bring Your Own Agent System (8-Step Gated Flow) →
          </a>
          <a className="btn" href={href("guide")}>
            Business Architecture Guide
          </a>
          <a className="btn btn-ghost" href={href("insights")}>
            Topology Leaderboard &amp; Advisor
          </a>
        </div>
        <ProviderStrip providers={providers.data} />
      </section>

      {domains.error && <Notice tone="error">Could not load missions: {domains.error}</Notice>}
      <div className="domain-grid">
        {domains.loading && !domains.data && [0, 1, 2].map((i) => <Skeleton key={i} height={330} />)}
        {domains.data?.map((d) => {
          // Runnable teams first; previews after.
          const teams = [...d.teams].sort((a, b) => Number(b.status === "ready") - Number(a.status === "ready"));
          const firstReady = teams.find((t) => t.status === "ready");
          return (
            <article key={d.key} className="panel domain-card">
              <div className="domain-icon" aria-hidden="true">
                {d.icon}
              </div>
              <div className="stack" style={{ gap: 6 }}>
                <h2>{d.title}</h2>
                <p className="secondary">{d.tagline}</p>
              </div>
              <div className="teams">
                {teams.map((t) => (
                  <a key={t.team_id} className="team-link" href={href("team", t.team_id)}>
                    <span>
                      <strong>{t.name}</strong>
                      <span className="muted" style={{ fontSize: 13 }}>
                        {" "}
                        · {t.agents} agents · lead {t.lead}
                      </span>
                    </span>
                    <StateBadge state={t.status} />
                  </a>
                ))}
              </div>
              <div className="row" style={{ gap: 6, flexWrap: "wrap" }}>
                {d.modes.map((m) => (
                  <span key={m.key} className="chip" title={m.description}>
                    <StateBadge state={m.status === "ready" ? "ready" : "planned"} label={m.name} />
                  </span>
                ))}
              </div>
              {firstReady && (
                <a className="btn btn-primary" href={href("team", firstReady.team_id)}>
                  Meet the {firstReady.name} →
                </a>
              )}
            </article>
          );
        })}
      </div>

      <section className="panel">
        <div className="panel-head">
          <h2>Recent missions</h2>
          <p>Kept in memory by this dashboard; every run is also saved to the Flight Recorder.</p>
        </div>
        <div style={{ paddingTop: 8 }}>
          {missions.data ? <RecentMissions missions={missions.data} /> : <Skeleton height={80} />}
        </div>
      </section>

      {campaigns.data && campaigns.data.length > 0 && (
        <section className="panel">
          <div className="panel-head">
            <h2>Purple campaigns</h2>
            <p>Attack, patch, re-attack</p>
          </div>
          <div className="table-wrap" style={{ paddingTop: 8 }}>
            <table className="data">
              <thead>
                <tr>
                  <th>Campaign</th>
                  <th>Red vs blue</th>
                  <th>State</th>
                  <th className="num">Rounds</th>
                  <th className="num">Still exploitable</th>
                  <th>Started</th>
                </tr>
              </thead>
              <tbody>
                {campaigns.data.slice(0, 8).map((c) => (
                  <tr key={c.campaign_id}>
                    <td>
                      <a href={href("purple", c.campaign_id)}>{c.campaign_id.slice(0, 8)}</a>
                    </td>
                    <td>
                      {c.spec.red_topology} vs {c.spec.blue_topology}
                    </td>
                    <td>
                      <StateBadge state={c.state} />
                    </td>
                    <td className="num">{c.rounds}</td>
                    <td className="num">{c.exploitable_final ?? "–"}</td>
                    <td className="muted">{relativeTime(c.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {finales.data && finales.data.length > 0 && (
        <section className="panel">
          <div className="panel-head">
            <h2>Build → Break → Fix</h2>
            <p>The studio builds, AppSec attacks, the studio fixes</p>
          </div>
          <div className="table-wrap" style={{ paddingTop: 8 }}>
            <table className="data">
              <thead>
                <tr>
                  <th>Finale</th>
                  <th>App</th>
                  <th>State</th>
                  <th className="num">Findings</th>
                  <th className="num">Hidden tests (before → after)</th>
                  <th>Started</th>
                </tr>
              </thead>
              <tbody>
                {finales.data.slice(0, 8).map((f) => {
                  const [build, , fix] = f.stages;
                  const pct = (s: typeof build) => (s?.hidden_total ? `${Math.round(((s.hidden_passed ?? 0) / s.hidden_total) * 100)}%` : "–");
                  return (
                    <tr key={f.finale_id}>
                      <td>
                        <a href={href("finale", f.finale_id)}>{f.finale_id.slice(0, 8)}</a>
                      </td>
                      <td>{f.app.title}</td>
                      <td>
                        <StateBadge state={f.state} />
                      </td>
                      <td className="num">{f.findings.length}</td>
                      <td className="num">
                        {pct(build)} → {pct(fix)}
                      </td>
                      <td className="muted">{relativeTime(f.created_at)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </Shell>
  );
}
