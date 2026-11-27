import { useEffect, useRef } from "react";

import type { AgentCardView, PrincipleView, TeamDetail } from "../lib/types";
import { PrincipleChip } from "./ui";

interface Props {
  team: TeamDetail;
  card: AgentCardView;
  color: string;
  onClose: () => void;
}

function codenameOf(team: TeamDetail, id: string | undefined): string {
  return team.agents.find((a) => a.agent_id === id)?.codename ?? id ?? "–";
}

export function AgentDrawer({ team, card, color, onClose }: Props) {
  const closeRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    closeRef.current?.focus();
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const principles: PrincipleView[] = [...team.principles, ...card.principles];
  const enforced = principles.filter((p) => p.enforcement === "hard");
  const stated = principles.filter((p) => p.enforcement === "soft");

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <aside
        className="drawer"
        role="dialog"
        aria-modal="true"
        aria-label={`${card.codename} persona card`}
        onClick={(e) => e.stopPropagation()}
        style={{ ["--agent-color" as string]: color }}
      >
        <div className="row" style={{ justifyContent: "space-between" }}>
          <div className="row">
            <span style={{ fontSize: 34 }} aria-hidden="true">
              {card.icon}
            </span>
            <div>
              <h2>{card.codename}</h2>
              <p className="secondary">
                {card.title}
                {card.is_lead ? " · team lead" : ""}
              </p>
            </div>
          </div>
          <button ref={closeRef} type="button" className="btn btn-icon" onClick={onClose} aria-label="Close">
            ✕
          </button>
        </div>

        <section>
          <h4>Persona</h4>
          <p className="persona">{card.persona}</p>
        </section>

        <section>
          <h4>Tools ({card.tools.length})</h4>
          {card.tools.length ? (
            <div className="tool-list">
              {card.tools.map((t) => (
                <span key={t} className="tool">
                  {t}
                </span>
              ))}
            </div>
          ) : (
            <p className="muted">No tools: this agent plans, delegates and synthesises.</p>
          )}
        </section>

        <section>
          <h4>Skills ({card.skills.length})</h4>
          {card.skills.length ? (
            card.skills.map((s) => (
              <div key={s.name}>
                <strong className="mono">{s.name}</strong>
                <p className="secondary" style={{ fontSize: 14 }}>
                  {s.description}
                </p>
              </div>
            ))
          ) : (
            <p className="muted">No skill packs.</p>
          )}
        </section>

        <section>
          <h4>Principles</h4>
          <p className="muted" style={{ fontSize: 13 }}>
            🔒 enforced in code on every tool call ({enforced.length}) · stated in the prompt ({stated.length})
          </p>
          <ul className="stack" style={{ margin: 0, paddingLeft: 18, gap: 6 }}>
            {[...enforced, ...stated].map((p) => (
              <li key={p.id} style={{ fontSize: 14 }}>
                <PrincipleChip principle={p} /> <span className="secondary">{p.statement}</span>
              </li>
            ))}
          </ul>
        </section>

        <section>
          <h4>Principal</h4>
          <dl className="kv">
            <dt>Identity</dt>
            <dd className="mono">{card.principal.identity}</dd>
            <dt>Network scope</dt>
            <dd>{card.principal.scope.length ? card.principal.scope.join(", ") : "no network tools"}</dd>
            <dt>Tool-call budget</dt>
            <dd>{card.principal.max_tool_calls ?? "unlimited"} per run</dd>
          </dl>
        </section>

        <section>
          <h4>Model and seats</h4>
          <dl className="kv">
            <dt>Model</dt>
            <dd>{card.compute ? JSON.stringify(card.compute) : "the mission's model"}</dd>
            <dt>Temperature</dt>
            <dd className="num">{card.execution.temperature}</dd>
            <dt>Max output</dt>
            <dd className="num">{card.execution.max_output_tokens} tokens</dd>
            <dt>Reports to (tree)</dt>
            <dd>{card.is_lead ? "the mission" : codenameOf(team, card.seats.tree_parent)}</dd>
            <dt>Chain position</dt>
            <dd>{card.seats.chain_position ?? "–"}</dd>
            <dt>Debate</dt>
            <dd>{card.is_lead ? "judge" : (card.seats.debate_camp ?? "–")}</dd>
          </dl>
        </section>
      </aside>
    </div>
  );
}
