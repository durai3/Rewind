import { useAsync } from "../lib/hooks";
import { api } from "../lib/api";
import { type Preset, PRESETS, advisorHint, halvingSchedule, topologyName } from "../lib/auto";
import { type Provider, type RoutingMode, type Topology, type TopologyGuide, TOPOLOGIES } from "../lib/types";

export interface AutoChoice {
  topologies: Topology[];
  replicates: number;
  preset: Exclude<Preset, "custom">;
  halving: boolean;
}

export const DEFAULT_AUTO: AutoChoice = { topologies: [...TOPOLOGIES], replicates: 2, preset: "balanced", halving: true };

/** The candidates a tournament can actually run under the chosen routing mode. */
export function autoCandidates(choice: AutoChoice, routing: RoutingMode, guides: TopologyGuide[] | null): Topology[] {
  if (routing === "deterministic") {
    return choice.topologies.filter((t) => guides?.find((g) => g.key === t)?.supports_deterministic);
  }
  if (routing === "decision") {
    return choice.topologies.filter((t) => guides?.find((g) => g.key === t)?.supports_decision);
  }
  return choice.topologies;
}

/** Mission Setup's Auto options: candidates, replicates, objective, halving, and the Advisor's hint. */
export function AutoOptions({
  teamId,
  scenario,
  provider,
  model,
  routing,
  guides,
  value,
  onChange,
}: {
  teamId: string;
  scenario: string | null;
  provider: Provider;
  model: string;
  routing: RoutingMode;
  guides: TopologyGuide[] | null;
  value: AutoChoice;
  onChange: (next: AutoChoice) => void;
}) {
  const advice = useAsync(
    () => api.advisor({ team_id: teamId, scenario, objective: value.preset, provider, model: provider === "mock" ? "mock" : model || null }),
    [teamId, scenario, value.preset, provider, model],
  );
  const candidates = autoCandidates(value, routing, guides);
  const plan = halvingSchedule(candidates.length, value.replicates, value.halving);
  const missions = plan.reduce((a, b) => a + b, 0);
  const grid = candidates.length * value.replicates;
  const toggle = (t: Topology) =>
    onChange({ ...value, topologies: value.topologies.includes(t) ? value.topologies.filter((x) => x !== t) : TOPOLOGIES.filter((x) => x === t || value.topologies.includes(x)) });
  const preset = PRESETS.find((p) => p.key === value.preset);

  return (
    <section className="panel panel-pad stack" style={{ gap: 18 }}>
      <div className="stack" style={{ gap: 4 }}>
        <h2>Auto: let a tournament pick the wiring</h2>
        <p className="secondary">
          Every candidate runs the same task, model and seeds. After each round the better half by your objective runs the next
          replicate; the result is a winner, a Pareto front and paired significance tests.
        </p>
      </div>

      <div className="notice" role="status">
        {advice.error
          ? `Advisor unavailable: ${advice.error}`
          : advice.data
            ? advisorHint(advice.data, `with ${provider}/${provider === "mock" ? "mock" : model || "default"}`)
            : "Asking the Advisor…"}
      </div>

      <div className="field">
        <span>Candidate topologies</span>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }} role="group" aria-label="Candidate topologies">
          {TOPOLOGIES.map((t) => {
            const g = guides?.find((x) => x.key === t);
            const unsupported =
              (routing === "deterministic" && !g?.supports_deterministic) ||
              (routing === "decision" && !g?.supports_decision);
            return (
              <button
                key={t}
                type="button"
                className="btn"
                aria-pressed={value.topologies.includes(t) && !unsupported}
                disabled={unsupported}
                onClick={() => toggle(t)}
                style={value.topologies.includes(t) && !unsupported ? { borderColor: "var(--accent)", background: "var(--accent-wash)" } : undefined}
              >
                {value.topologies.includes(t) && !unsupported ? "✓ " : ""}
                {guides?.find((g) => g.key === t)?.name ?? topologyName(t)}
              </button>
            );
          })}
          <button type="button" className="btn btn-ghost" onClick={() => onChange({ ...value, topologies: [...TOPOLOGIES] })}>
            All six
          </button>
        </div>
        {routing === "deterministic" && <small>Deterministic routing applies to star and tree only, so only those can compete.</small>}
      </div>

      <div className="row" style={{ gap: 24, flexWrap: "wrap", alignItems: "flex-start" }}>
        <label className="field" style={{ minWidth: 200 }}>
          <span>
            Replicates per topology: <span className="num">{value.replicates}</span>
          </span>
          <input type="range" min={1} max={8} value={value.replicates} onChange={(e) => onChange({ ...value, replicates: Number(e.target.value) })} />
          <small>Replicate k uses scenario seed + k where the sandbox is seeded; otherwise it is a repeat.</small>
        </label>

        <div className="field">
          <span>Successive halving</span>
          <div className="segmented">
            <button type="button" aria-pressed={value.halving} onClick={() => onChange({ ...value, halving: true })}>
              On
            </button>
            <button type="button" aria-pressed={!value.halving} onClick={() => onChange({ ...value, halving: false })}>
              Off (full grid)
            </button>
          </div>
          <small>
            <span className="num">{missions}</span> mission{missions === 1 ? "" : "s"}
            {value.halving && missions < grid ? ` instead of ${grid} for the full grid` : ""} ({plan.join(" → ") || "none"} per round)
          </small>
        </div>
      </div>

      <div className="field">
        <span>Objective</span>
        <div className="segmented" style={{ flexWrap: "wrap" }}>
          {PRESETS.map((p) => (
            <button key={p.key} type="button" aria-pressed={value.preset === p.key} onClick={() => onChange({ ...value, preset: p.key })}>
              {p.label}
            </button>
          ))}
        </div>
        <small>{preset?.hint}</small>
      </div>
    </section>
  );
}
