import { useState } from "react";

import { AgentDrawer } from "../components/AgentDrawer";
import { Shell } from "../components/Shell";
import { Notice, PrincipleChip, Skeleton, StateBadge } from "../components/ui";
import { api } from "../lib/api";
import { colorMap } from "../lib/colors";
import { useAsync } from "../lib/hooks";
import { href } from "../lib/router";

const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

export function TeamRoom({ teamId }: { teamId: string }) {
  const team = useAsync(() => api.team(teamId), [teamId]);
  const domains = useAsync(api.domains, []);
  const [open, setOpen] = useState<string | null>(null);

  const t = team.data;
  const colors = t ? colorMap(t.agents.map((a) => a.agent_id)) : {};
  const siblings = domains.data?.find((d) => d.key === t?.domain)?.teams ?? [];
  const domainTitle = domains.data?.find((d) => d.key === t?.domain)?.title ?? t?.domain ?? "";
  const openCard = t?.agents.find((a) => a.agent_id === open);
  const hard = t?.principles.filter((p) => p.enforcement === "hard") ?? [];

  return (
    <Shell crumbs={[{ label: domainTitle || "Team", to: href() }, { label: t?.name ?? teamId }]}>
      {team.error && <Notice tone="error">{team.error}</Notice>}
      {!t && !team.error && <Skeleton height={420} />}
      {t && (
        <>
          <section className="team-head">
            <span className="eyebrow">Team Room</span>
            <div className="row" style={{ justifyContent: "space-between" }}>
              <div className="row">
                <h1>{t.name}</h1>
                <StateBadge state={t.status} />
              </div>
              {siblings.length > 1 && (
                <div className="team-tabs" role="tablist" aria-label="Teams in this domain">
                  {siblings.map((s) => (
                    <a
                      key={s.team_id}
                      role="tab"
                      aria-selected={s.team_id === t.team_id}
                      className={`btn${s.team_id === t.team_id ? " btn-primary" : ""}`}
                      href={href("team", s.team_id)}
                    >
                      {s.name}
                    </a>
                  ))}
                </div>
              )}
            </div>
            <p className="secondary" style={{ maxWidth: 820, fontSize: 16 }}>
              {t.description}
            </p>
            {t.status_note && <Notice>{t.status_note}</Notice>}
          </section>

          <section className="stack">
            <div className="row" style={{ justifyContent: "space-between" }}>
              <h3>Principles every agent follows</h3>
              <span className="muted" style={{ fontSize: 13 }}>
                🔒 {hard.length} enforced in code on every tool call · {t.principles.length - hard.length} stated in the prompt
              </span>
            </div>
            <div className="principles">
              {[...hard, ...t.principles.filter((p) => p.enforcement === "soft")].map((p) => (
                <PrincipleChip key={p.id} principle={p} />
              ))}
            </div>
          </section>

          <section className="card-grid" aria-label="Persona cards">
            {t.agents.map((card) => (
              <button
                key={card.agent_id}
                type="button"
                className="panel agent-card"
                style={{ ["--agent-color" as string]: colors[card.agent_id] }}
                onClick={() => setOpen(card.agent_id)}
                aria-label={`${card.codename}, ${card.title}. Open persona card`}
              >
                {card.is_lead && (
                  <span className="lead-flag">
                    <StateBadge state="ready" label="Lead" />
                  </span>
                )}
                <span className="avatar" aria-hidden="true">
                  {card.icon}
                </span>
                <span>
                  <span className="codename">{card.codename}</span>
                  <br />
                  <span className="title">{card.title}</span>
                </span>
                <span className="summary">{card.summary}</span>
                <span className="row" style={{ gap: 6 }}>
                  <span className="chip">{plural(card.tools.length, "tool")}</span>
                  <span className="chip">{plural(card.skills.length, "skill")}</span>
                  {card.principal.max_tool_calls != null && (
                    <span className="chip">≤ {card.principal.max_tool_calls} calls</span>
                  )}
                  {card.principal.scope.length > 0 && <span className="chip">scoped</span>}
                </span>
              </button>
            ))}
          </section>

          <div className="row" style={{ justifyContent: "flex-end" }}>
            {t.status === "ready" ? (
              <a className="btn btn-primary" href={href("team", t.team_id, "setup")}>
                Choose how they work together →
              </a>
            ) : (
              <span className="muted">Missions for this team open in a later phase.</span>
            )}
          </div>

          {openCard && (
            <AgentDrawer
              team={t}
              card={openCard}
              color={colors[openCard.agent_id] ?? "var(--accent)"}
              onClose={() => setOpen(null)}
            />
          )}
        </>
      )}
    </Shell>
  );
}
