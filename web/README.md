# REWIND web app

The product UI: Mission Select, Team Room, Mission Setup, Mission Control and Report Card,
built on the `/api/v2` mission API. React 19 + TypeScript + Vite, no UI library and no CDN
(it works offline and air-gapped). Charts and the live topology graph are hand-built SVG.

```bash
cd web
npm ci
npm run dev        # http://localhost:5173, proxies /api to `agent-bench dashboard` on :8000
npm test           # reducer, layout, timeline and format tests against recorded missions
npm run build      # writes ../src/agent_bench/dashboard/static/app (committed; served at "/")
```

The build output is committed so `pip install` users get the UI without Node; CI fails if it is
stale. After changing anything under `src/`, run `npm run build` and commit the result.

## How it fits together

| Piece | File | Notes |
|---|---|---|
| API contract | `src/lib/types.ts` | Mirrors `/api/v2`; `tests/test_ui_contract.py` checks the fixtures against the live API |
| Live state | `src/lib/missionState.ts` | A pure fold over the event stream. Live view and REWIND scrubber are the same function: `viewAt(events, n)` |
| Event stream | `src/lib/api.ts` | `EventSource` on `/api/v2/missions/{id}/events`, batched per animation frame, closed on `END` |
| Layouts | `src/lib/layout.ts` | One layout per topology; the graph itself always comes from the backend |
| Charts | `src/components/Charts.tsx` | Validated categorical palette (agent colour follows the agent), legends, hover tooltips, table views |

## Fixtures

`src/lib/__fixtures__/` holds real API responses and recorded mission event streams.
Regenerate them after changing teams or the API:

```bash
python3 scripts/export_ui_fixtures.py
```

## Safety

Model output is untrusted. The UI renders it as text only: no `dangerouslySetInnerHTML` or
other raw-HTML sinks (enforced by `tests/test_ui_contract.py`).
