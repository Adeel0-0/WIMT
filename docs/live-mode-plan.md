# Live mode plan — today's ETA, not a past day's

Status: PLAN, awaiting user approval (2026-11-28). Nothing implemented.

## The gap
The model is ready, but it can only predict from "where is the train now". The only data we
have (pjay-in / NTES) arrives the **next day**, so the app can only replay past days.
Live ETAs need a source that reports train positions **today, within minutes**.

## Data source: RailRadar API (checked 2026-11-28 from railradar.in docs)
| Endpoint | Gives | Use |
|---|---|---|
| `GET /v1/stations/{code}/live?hours=4` | every train due at a station in [now−2h, now+4h]: `live.type` (at-station / upcoming / departed / not-started / cancelled / scheduled), `delayMinutes`, expected arr/dep, platform | **cheap coverage**: one call covers ~20–40 trains |
| `GET /v1/trains/{number}/live` | per-stop `actualDeparture` + `provenance` ("observed"), `delayMinutes`, `currentLocation`, `lastUpdatedAt`, `exceptions`, full schedule | **detail** for a train a rider opens |
| `GET /v1/trains/exceptions` | cancellations, diversions | status |

Auth: `X-Api-Key` header. No batch endpoint. Every call counts, errors included.
Their positions come partly from **crowd GPS of riders on board** ("hybrid"), not only NTES.

| Plan | Calls / month | Per min | Price |
|---|---|---|---|
| Sandbox | 100 | 10 | free, non-commercial — enough to build and test the adapter |
| Developer | 30,000 | 30 | ₹999 + GST — enough for one corridor |
| Growth | 1,00,000 | 60 | ₹2,999 + GST |

Terms: data may be shown in our own app; no resale or bulk redistribution. Storage and model
training are not addressed → keep raw responses private, never republish them.

## Call budget (Developer plan, 1,000 calls/day)
- Station boards: 4 hubs (BZA, EE, TEL, OGL) every 10 min, 05:00–24:00 → ~460/day
- On-demand train detail when a rider opens a train, cached 3 min → cap 400/day
- Reserve ~140/day for retries and exceptions
A token-bucket budget reads `X-RateLimit-Remaining-*` and degrades to longer intervals instead of ever hitting 429.

## Architecture (reuses everything already built)
```
RailRadar ──▶ collector (quota-aware, 24/7) ──▶ lake events, source=railradar_live
                                                   │  (same canonical tables, 3 timestamps)
                                   LiveEngine (WallClock, today + yesterday's runs)
                                                   │  new observation → issue forecast
                                          ledger (write-once) ──▶ API + SSE ──▶ web "LIVE"
Next day: pjay-in NTES actuals ──▶ score yesterday's LIVE forecasts (honest live scoreboard)
```

## Build steps
1. **Adapter** `tle/ingest/railradar.py` — station board + train live → schedule_rev,
   observation (occurred_at = actual time, available_at = lastUpdatedAt, ingested_at = fetch time,
   reported = provenance == "observed"), exception. Raw JSON saved privately for audit.
   Tests from recorded fixtures (docs samples + first sandbox responses).
2. **Collector** `jobs/collector.py` — schedule + budget + retries/backoff + idempotent writes;
   runs on the laptop for now, systemd unit already exists for a VM later.
3. **LiveEngine** — `LakeEngine` with `WallClock`, rolling window (yesterday + today origin
   dates), incremental refresh from the lake tail instead of a one-time load; issue on new evidence.
4. **API** — `/api/v1/mode` (live | replay); live sessions use wall time; replay stays for demos.
5. **Web** — LIVE badge, real clock, no slider in live mode; "Replay a past day" switch kept;
   search any train → on-demand fetch (budget permitting) with a clear "live data unavailable" state.
6. **Live scoreboard** — each morning, join pjay-in NTES actuals to yesterday's live ledger.
7. **Domain-shift guard** — the model learned from NTES station reports; RailRadar may differ.
   For the first live days show the ETA with a "live calibration in progress" note, compare
   coverage daily, and recalibrate the window on live data once 3+ days are scored.

## Risks
- RailRadar crowd positions may be wrong or sparse on some trains → freshness ladder handles gaps;
  only `provenance == "observed"` counts as evidence.
- Quota exhaustion → budget degrades polling, never errors to riders.
- Laptop must stay on for the collector → move to a VM before any public demo.

## Needs from the user
- Create a RailRadar account and a **free sandbox key** (build + test), later **Developer plan** for a live demo.
- Put the key in `.env` as `RAILRADAR_API_KEY` (never committed).
