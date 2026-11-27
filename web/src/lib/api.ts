// Typed client for /api/v2, plus the live mission event stream.

import type {
  CampaignSummary,
  CampaignView,
  DomainCard,
  FinaleSpec,
  FinaleView,
  MissionDetail,
  MissionSpec,
  MissionSummary,
  Providers,
  PurpleSpec,
  RunEvent,
  TeamDetail,
  TopologyGuide,
} from "./types";
import { EVENT_TYPES } from "./types";
import {
  parseAdvice,
  parseInsights,
  parseTournament,
  parseTournamentSummary,
  type Preset,
  type TournamentRequest,
} from "./auto";

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    ...init,
    headers: { Accept: "application/json", ...(init?.body ? { "Content-Type": "application/json" } : {}) },
  });
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") detail = body.detail;
      else if (Array.isArray(body.detail))
        detail = body.detail.map((d: { msg?: string }) => d.msg ?? JSON.stringify(d)).join("; ");
    } catch {
      // keep the status text
    }
    throw new ApiError(detail, response.status);
  }
  return (await response.json()) as T;
}

export const api = {
  domains: () => request<DomainCard[]>("/api/v2/domains"),
  topologies: () => request<TopologyGuide[]>("/api/v2/topologies"),
  providers: () => request<Providers>("/api/v2/providers"),
  team: (teamId: string) => request<TeamDetail>(`/api/v2/teams/${encodeURIComponent(teamId)}`),
  missions: () => request<MissionSummary[]>("/api/v2/missions"),
  mission: (id: string) => request<MissionDetail>(`/api/v2/missions/${encodeURIComponent(id)}`),
  campaigns: () => request<CampaignSummary[]>("/api/v2/campaigns"),
  campaign: (id: string) => request<CampaignView>(`/api/v2/campaigns/${encodeURIComponent(id)}`),
  startCampaign: (spec: PurpleSpec) =>
    request<{ campaign_id: string; state: string }>("/api/v2/campaigns", {
      method: "POST",
      body: JSON.stringify(spec),
    }),
  finales: () => request<FinaleView[]>("/api/v2/finales"),
  finale: (id: string) => request<FinaleView>(`/api/v2/finales/${encodeURIComponent(id)}`),
  startFinale: (spec: FinaleSpec) =>
    request<{ finale_id: string; state: string }>("/api/v2/finales", {
      method: "POST",
      body: JSON.stringify(spec),
    }),
  tournaments: async () => (await request<unknown[]>("/api/v2/tournaments")).map(parseTournamentSummary),
  tournament: async (id: string) => parseTournament(await request<unknown>(`/api/v2/tournaments/${encodeURIComponent(id)}`)),
  startTournament: (spec: TournamentRequest) =>
    request<{ tournament_id: string; state: string }>("/api/v2/tournaments", {
      method: "POST",
      body: JSON.stringify(spec),
    }),
  advisor: async (query: { team_id: string; scenario?: string | null; objective?: Preset; provider?: string; model?: string | null }) => {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) if (value) params.set(key, String(value));
    return parseAdvice(await request<unknown>(`/api/v2/advisor?${params}`));
  },
  insights: async () => parseInsights(await request<unknown>("/api/v2/insights")),
  startMission: (spec: MissionSpec) =>
    request<{ mission_id: string; state: string; events_url: string }>("/api/v2/missions", {
      method: "POST",
      body: JSON.stringify(spec),
    }),
};

export interface StreamHandlers {
  onEvents: (events: RunEvent[]) => void;
  onEnd: (state: string, error: string | null) => void;
  onError: (message: string) => void;
}

/**
 * Follow a mission's event stream. Events are delivered in batches (one per
 * animation frame) so a burst of a few hundred events renders once, not
 * hundreds of times. The stream closes itself on END; EventSource would
 * otherwise reconnect when the server closes a finished stream.
 */
export function followMission(missionId: string, handlers: StreamHandlers): () => void {
  const source = new EventSource(`/api/v2/missions/${encodeURIComponent(missionId)}/events`);
  let buffer: RunEvent[] = [];
  let frame = 0;
  let closed = false;
  const flush = () => {
    frame = 0;
    if (buffer.length) {
      const batch = buffer;
      buffer = [];
      handlers.onEvents(batch);
    }
  };
  const schedule = () => {
    if (!frame) frame = requestAnimationFrame(flush);
  };
  for (const type of EVENT_TYPES) {
    source.addEventListener(type, (message) => {
      buffer.push(JSON.parse((message as MessageEvent<string>).data) as RunEvent);
      schedule();
    });
  }
  source.addEventListener("END", (message) => {
    const end = JSON.parse((message as MessageEvent<string>).data) as { state: string; error: string | null };
    flush();
    close();
    handlers.onEnd(end.state, end.error);
  });
  source.onerror = () => {
    // EventSource retries on its own while the mission runs; report only if it gave up.
    if (source.readyState === EventSource.CLOSED && !closed) handlers.onError("Lost the event stream.");
  };
  function close() {
    closed = true;
    if (frame) cancelAnimationFrame(frame);
    source.close();
  }
  return close;
}
