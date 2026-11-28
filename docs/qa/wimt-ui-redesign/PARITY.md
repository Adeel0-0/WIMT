# WIMT UI redesign: feature parity checklist (2026-11-28)

Branch `codex/wimt-ui-refresh` (from `main` 8a3914d), uncommitted. "Mock" = Vite `dev:mock` on 5217; "Lake" = `tle.api --engine lake` on 8000 serving the rebuilt `web/dist`. Screenshots and `evidence.json` sit next to this file.

| Capability | Before | After (entry point) | Exercised | Result |
|---|---|---|---|---|
| Replay + shareable state | Big dark replay panel on Corridor/Map/Connections | Replay status line on every replay page: REPLAY tag, date, IST clock, Play/Pause, stream status; **Replay controls** opens day, 1×/10×/60×/300×, scrubber, data note | Mock + lake: play/pause, 10× speed, scrub to 10:00, day change to 21 Nov, URL `day/t/paused/speed/train` kept in sync, demo URL opens paused at 20:30 | Pass |
| Train lookup + run selection | Search inside replay bar | **Find a train** (header button → Track, cursor in field); Track list "On the Vijayawada corridor now"; line/map markers; station board rows; `?train=` deep link | Invalid "abc", missing 99999, 12712 found (focus → train), day change re-scopes lookup, deep links on `#/`, `#/line`, `#/map` | Pass (network-failure path not forced) |
| Corridor line | `#/` Corridor | **Explore → Line** `#/line` (alias `#/corridor`) | Marker click opens details beside the line (1440) or scrolls to them (390); legend and crowd pins present | Pass |
| Geographic map | `#/map` | **Explore → Map** `#/map` | Station marker → arrivals board; train details beside map | Pass (OSM tiles blank in the test browser; WebGL→SVG fallback not forced) |
| Station arrivals | Station click on line/map | Same, plus **Station arrivals** picker in the Explore bar | BZA board rows, click row → train | Pass |
| Train details + comparison | Run panel with stop table | Track/Explore train panel: **Check arrival at** stop picker, selected-stop summary, last report / estimated position, **View stops** timeline, **Compare times** (original table, column renamed "If the delay continues") | Lake 12712 BZA 21:40 (21:29–21:55), actual "Arrived 09:42" (mock), cancelled 12715, overdue chip, `+1` next-day times | Pass |
| Forecast history + explanation | Stop detail: sparkline, "Why this ETA" | **Trip tools → Why this time?** (history sparkline + "What moved this estimate" dialog) | Sparkline drawn; dialog opens, Esc closes, focus returns | Pass |
| Transfer check | `#/connections` + run panel card | **Connections** (unchanged route) + **Trip tools → Check a connection** / summary button | Lake 17215→12704 BZA Tight, 25 past days 92%; mock Missed, margins-only wording, backups | Pass |
| Alerts and reminders | Bell + per-stop forms | Header **Alerts** (label shown on phones too) + **Trip tools → Alert me about …** / summary **Alert me** | Subscribe ETA ±5/10, leave-by, unsubscribe, toast + "1 unread", dismiss, Telegram disabled note | Pass |
| Ask about a train | Header button | Same | Mock answer with tool chips; lake "Chat is off: needs ANTHROPIC_API_KEY"; copy now says replay/sample | Pass |
| Passenger reports | Run panel button | **Trip tools → Passenger reports** | Mock send → Unverified; crowd pin on line | Pass |
| Pickup and food | Stop detail | **Trip tools → Pickup and food** | Pickup time + range + external link; SIMULATION webhook JSON | Pass |
| Hold simulation | Below the corridor | **Tools → Hold simulator** `#/hold` (alias `#/tools`); defaults to the selected train | Mock HYPOTHETICAL result | Pass |
| Model performance | `#/scoreboard` | **Tools → Model performance** `#/scoreboard` | Renders tables; lake checks 53–55 pass | Pass |
| App shell + provenance | Theme button, mock flag, footer | Theme (System/Light/Dark, persisted), **Sample data** flag, footer credits and caveats, attribution under Replay controls | Theme cycle persisted; mock flag; footer | Pass |

Known limits: network-failure search path, replay-session error banner, MapLibre WebGL fallback and OS-level reduced-motion emulation were not exercised in a browser (code paths unchanged or CSS-only). Screen-reader pass not run (automated/semantic checks only). Times stay in 24-hour IST (existing `formatIST`), not the 12-hour samples in the plan.
