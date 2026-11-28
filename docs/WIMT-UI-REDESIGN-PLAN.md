# WIMT UI redesign implementation plan

## Owner instruction

**Every feature currently present in WIMT must remain available and functional. This is a UI and user-experience redesign only.** Preserve the existing data, models, policies, API contracts, replay behavior, integration boundaries, and deep links. A feature can move to a clearer location or open on demand, but it must still have a discoverable entry point and work through its current flow. Treat the feature inventory below as a minimum. If baseline inspection reveals another existing behavior, preserve it and add it to the parity review.

The rider should be able to find their train, choose a stop, and immediately see when the train is expected and how recent the last report was. The approved comparison was showing **Stop picker**. Use that as the lead layout reference and borrow the vertical **Route timeline** for **View stops**. The user did not specify a final palette. Use a neutral, high-contrast design with one restrained selection accent and support the existing system, light, and dark themes.

- Repository: `Adeel0-0/WIMT`. Local workspace: `D:\Users\Windows\Desktop\projects\TLE OSH`.
- Review baseline: local `main` at `8a3914d`. The verified WIMT `main` was `7c0aac8`, with only `web/vgfd.txt` differing under `web/`. Check both again before branching or editing.
- Design reference: `C:\Users\Windows\.codex\visualizations\2026\11\28\01a220cc-2a38-7511-848c-9892af471bc4\wimt-minimal-layouts.html`. Read it for the selected-stop layout, typography hierarchy, search placement, and compact disclosures. Its sample values, limited station list, and placeholder tool panels are preview content. Connect the production UI to real application state and current controls.
- Working record: `CHECKPOINT.md`, specifically the most recent implementation handoff entry. Read the repo instructions, inspect status, diff, and worktrees, and claim writer ownership before editing. Use a dedicated branch or worktree if needed to protect concurrent edits. Propose `codex/wimt-ui-refresh` if a new branch is appropriate. Preserve unrelated work.

## Required skills

Load and use these installed skills. Their `SKILL.md` files are under `C:\Users\Windows\.agents\skills\` in this environment. Use the session's skill loader or read the local files if needed.

| Skill | Apply it to |
| --- | --- |
| `frontend-design-direction` (ECC) | Establish the screen hierarchy, responsive targets, data-state behavior, and design evidence before editing. Follow its rendered review and evidence guidance before reporting completion. |
| `frontend-a11y` | Preserve semantics, keyboard navigation, modal focus and return, contrast, touch targets, and reduced motion. Apply it while building. |
| `browser-qa` (ECC) | Exercise the actual redesigned journeys at mobile and desktop widths. Capture UI evidence and verify loading, partial, error, and success states. Use the mock frontend or an authorized local fixture for actions that write data. |
| `verification-loop` (ECC) | Run baseline and final checks, review the diff for unintended behavior changes, and report exact results and gaps. |

## Design and navigation

### Shared shell

- Header with **WIMT**, **Find a train**, and a labeled **Alerts** entry with its unread count. Keep **Ask about a train**, appearance controls, and other destinations discoverable in the primary navigation or a clearly labeled overflow on narrow screens.
- **Track** is the default rider entry. **Explore** opens the existing corridor line view and geographic map. **Connections** remains a direct destination. **Tools** holds the hold simulator and model performance. Stations remain reachable from both Explore views and a labeled station entry when browsing. Keep `#/`, `#/map`, `#/connections`, and `#/scoreboard` compatible. Retain the old demo URLs and their query-state behavior.
- Show **Replay**, the active date, and the IST time throughout replay-driven views. Put play/pause close to that status. Date, speeds, and seek can expand from **Replay controls**. Preserve current default values, supported controls, query overrides, session updates, and connector behavior. Label the connection as the replay stream where relevant. Show **Sample data** or the existing equivalent when mock mode is active.
- Use neutral backgrounds, a readable sans-serif with tabular time numerals, thin separators, restrained radii, and a single selection accent. Keep status colors meaning-specific and redundant with text or shape. Cut decorative copy, oversized playback chrome, duplicated status badges, and illustrations from the primary path. Place compact attribution and contextual source or simulation notes where they apply.

### Find a train

1. On a fresh visit, give the existing train search first visual priority. Place **Browse corridor** close by so the user can proceed without knowing a train number. Use the replay's selected day when calling the existing train lookup.
2. Keep the first release honest about what the search supports. Use **Train number** for the current lookup. Display train names from existing data when available. The preview's name search illustrates a possible enhancement, but complete train-name autocomplete, origin/destination lookup, and new search endpoints are outside this UI-only change.
3. Keep input and search button available while showing a stable pending state. Distinguish no run on that date, an invalid/empty input, and a request failure. Keep the query editable. A valid result opens the correct run, including runs found through the existing lookup beyond the visible corridor when the API returns them.
4. Respect a `train` already present in the shared URL. A deep link should open the corresponding train view when the replay session is ready, with its supplied play state and date/time. Keep unrelated query parameters and the existing hash navigation intact.

### Selected train — Stop picker

1. Show the train name if present, number, and service status. Keep replay mode and time visible without repeating them in each card.
2. Add **Check arrival at** with a short list of real nearby/relevant stops and a **View stops** action for the complete route. Default to the next stop when defined, following the existing `RunPanel` behavior. Keep a deliberate stop selection stable as the clock moves. Key selection by run identity and stop sequence, including when a station code occurs more than once. Reset or reconcile only when the selected run or its available stops change.
3. Show an actual event if reported, otherwise the available forecast, otherwise a clear explanation and whatever schedule or last-seen information is available. Lead the forecast state with the selected station and **Expected at …**. Put the range below it as **Between … and …**, with scheduled time and the signed difference in the next line. Render only values supported by the current response. Preserve the existing IST conversion, next-day marker, arrival/departure fallbacks, no-ETA semantics, range and overdue data. Keep actual events distinct from estimates and carry-forward.
4. Show **Last report at [station] · [age]** and optionally the reported time or confirmed event. Show **Estimated between [A] and [B]** only when the existing corridor/map data supports that for the same run and replay instant. Fall back to the last report or no report state. Keep train location and freshness separate. Use names where available and codes as reliable fallbacks.
5. **View stops** opens the vertical route timeline. Show passed, next, and upcoming stops in travel order. Make each stop selectable and show the same selected-stop summary on return. Keep the existing schedule, carry-forward, model time, range bar, reported times, and actual delay available through a **Compare times** or expanded stop view. On a phone use readable rows or separate stop details rather than requiring side scrolling for the core journey.
6. Keep a labeled **Trip tools** disclosure or sheet for **Why this time?**, forecast history, connection check, alerts, passenger reports, pickup, and food. Put **Alert me** or **Check a connection** near the chosen stop when context makes it relevant. Reuse functioning, existing controls and their conditions. A description of a tool does not satisfy parity.

### Screen behavior by width

- **320–390 px:** one column. Search, chosen stop, time, and last report remain readable. Use properly sized targets, wrapping text, a select or wrapping stop choices for longer names, and labeled disclosures. No core control depends on hover or horizontal scrolling. A map or technical table can have its own bounded interaction, with a readable alternative for core data.
- **768 px:** adapt the same hierarchy. Keep navigation and disclosures readable with a narrower split or single column according to content fit.
- **1440 px:** put the train finder or corridor context beside the train details when that support is useful. Keep the selected stop and expected time above the fold. A marker click or search result opens its details without requiring a scroll past the map or line. Retain the selected run across supported views and respect back/forward navigation.
- Use semantic headings, lists and tables, visible focus, named native controls, and keyboard-operable map/line marker alternatives. Move focus to opened details as appropriate and restore it on dismissal. Keep feedback polite and avoid re-announcing the replay clock every tick. Motion can clarify selection or position changes and must respect reduced motion. Keep the layout legible with long names and text zoom.

## Feature parity inventory

For each row, capture how to reach it before and after the redesign. Exercise it with mock/fixture data or the existing local lake when available. Record equivalent behavior and any environment-dependent limitation in the final checklist.

| Existing capability | Placement and behavior to preserve | Current source |
| --- | --- | --- |
| Replay and shareable state | Date selector, play/pause, `1× / 10× / 60× / 300×`, minute scrubber, IST, session errors/retry and stream state. Preserve URL `day`, `t`, `paused`, `speed`, and `train`, plus extra params such as `mock`. Preserve synchronization, clock semantics, event handling, throttling and deduplication. | `App.tsx`, `hooks.ts`, `components/ReplayBar.tsx`, `lib/urlState.ts`, `lib/stream.ts` |
| Train lookup and run selection | Search by train number on replay date. Support selection through search, corridor marker, geographic map, station board, and deep link. Preserve clear, close and back paths. | `App.tsx`, `ReplayBar.tsx`, `api/client.ts`, `views/` |
| Corridor line | Both directions, junctions, running/train count, interactive train and station markers, selection, delay and report freshness encoding, inferred-position treatment, legend, crowd markers, recent stream updates. Put legend help beside its view. | `views/CorridorView.tsx`, `components/CorridorTwin.tsx`, `lib/tier.ts` |
| Geographic map | MapLibre, fit-corridor control, zoom, station and train markers, selection, approximate position and straight-line-track disclosures, attribution, when applicable missing-coordinates note and SVG path for unavailable WebGL. Keep lazy loading and useful partial/error feedback. | `views/MapView.tsx`, `lib/geo.ts`, `api/client.ts` |
| Station arrivals | Station selection from both Explore views, next two hours in IST, clickable train rows, scheduled, expected/actual, window, data quality, overdue, empty/error state. | `components/StationBoard.tsx` |
| Train details and comparison | Train identity/category/status, last report and current delay, next/passed/upcoming states, selected-stop actions, all real stop rows, schedule, carry-forward, forecast with range, actual with delay, and next-day times. Preserve missing data, cancelled/diverted and completed handling. | `components/RunPanel.tsx`, `lib/time.ts`, `lib/tier.ts` |
| Forecast history and explanation | Existing revision chart, unavailable and loading states, explanation dialog, contributions, prior forecast changes, reasons and explanatory caveat. Continue using current API values. | `components/RunPanel.tsx`, `components/ExplainDialog.tsx` |
| Transfer check | Standalone form and run-context form, eligible trains and stops, onward choices, transfer buffers of 5/10/15/20 minutes, current assessment/as-of time, result label, time bands, best/worst margins, paired historical basis/count or margins-only wording, and backup departures when returned. | `views/ConnectionsView.tsx`, `components/Connection.tsx`, `lib/connection.ts` |
| Alerts and reminders | ETA-change choices of 5/10/15/20 minutes, leave-by with the existing travel-time validation, active/expired subscriptions, unsubscribe, unread history, dismissible notification toasts, and current in-app/Telegram availability. Telegram is disabled in the existing UI. Preserve the availability boundary and explain it in plain words. | `components/Alerts.tsx`, `lib/alerts.ts`, `App.tsx`, `rider.tsx` |
| Ask about a train | Header entry, current prompt context and replay time, conversational sending and keyboard behavior, data-tool indicators, loading/error/unavailable behavior and modal dismissal/focus. Match copy to replay and sample modes. Use mock data for verification without paid credentials. | `components/ChatDrawer.tsx`, `lib/chat.ts`, `App.tsx` |
| Passenger reports | Existing running-train eligibility, report types, nearby stations, optional note and validation, rate-limit/error feedback, reported/unverified/corroborated/rejected handling and map-line overlays where currently implemented. Keep reports labeled as passenger-provided and independent of the forecast. | `components/RiderTools.tsx`, `components/CorridorTwin.tsx`, `views/CorridorView.tsx`, `rider.tsx` |
| Pickup and food handoffs | Eligible stop controls, returned suggested time and range, cab app external link with user-completed booking, clearly simulated food webhook with payload and existing notes. Preserve error/busy states. | `components/RiderTools.tsx`, `components/RunPanel.tsx` |
| Hold simulation | Existing form and durations, train/station eligibility, contextual default, explicit hypothetical label, before/after time, signed delta, constraint and affected-train rows, result timestamp, no-effect and error results. | `components/HoldPanel.tsx`, `views/CorridorView.tsx` |
| Model performance | Direct `#/scoreboard` access plus Tools entry. Preserve model and baseline metrics, errors by horizon, paired comparison, interval coverage/width and evidence-age stress test, definitions and attribution. Use the returned dataset. | `views/ScoreboardView.tsx`, `api/client.ts` |
| App shell and provenance | System/light/dark preference and persistence, accessibility affordances, API versus mock detection, explicit sample/replay indicators, original source credits, and qualifications about estimated position, interpretation of model explanations, and the role of passenger observations. | `App.tsx`, `styles.css`, `api/client.ts`, `types.ts` |

Source file paths in the table are relative to `web/src/`.

## Copy and data-state rules

| Situation | Rider-facing treatment |
| --- | --- |
| Forecast available | **Expected at 9:40 pm**, **Between 9:30 and 9:55 pm**. If helpful, define the model interval under explanation. Present the numeric interval from the response. |
| Report age | **Last report 20 min ago** or the actual last report time. State the reason when a forecast is unavailable. Keep the existing freshness rules in the data layer and the full meaning in view help. |
| Last report vs interpolation | **Last reported at Bapatla** is an observation. **Estimated between Bapatla and Tenali** is an inferred position. Keep both interpretable without color or a hover tooltip. |
| Comparison with schedule | **Scheduled 9:35 pm · 5 min later**. Label the technical alternative **If the current delay continues** and retain its numeric value in the comparison. |
| Reported actual | **Arrived 9:33 pm** or **Left 8:14 pm** according to the actual event. Preserve the point-in-time rule. Actuals appear only after their reports become available to replay. |
| Stale evidence, overdue, or no forecast | Preserve server-provided flags and range behavior. Use treatments such as **Last report 49 min ago**, **Past the expected time**, and **Arrival time unavailable**. Show a schedule and last report when present. Keep cancelled and diverted distinct when the run status distinguishes them. |
| Loading, empty, failure, partial | Keep the screen structure stable. Use short pending text, specific empty copy and recovery actions. Keep available data visible and label missing parts. A response for the previous train, date or stop must never appear as current. |
| Missing external service or simulation | Preserve disabled/unavailable states and give a brief explanation. Label sample, replay, simulated and hypothetical output at the point of use. Keep secrets out of UI, logs, screenshots and docs. |

The Pinakini example is reference data from the replay notes. Source all product values from the live application state for the chosen mode and replay moment. Translate internal terminology in rider-facing copy while retaining metric names and details where an advanced reader needs them.

## Implementation sequence

1. **Baseline and parity map.** Confirm the base commit and ownership. Open the existing frontend at a phone and desktop width. Record the current entry points, routes, capabilities, and test baseline. Check read access to the approved preview. Capture a durable checkpoint before modifying the shell.
2. **Tokens and shell.** Introduce shared spacing, typography, border, focus, and status tokens inside existing styling. Refresh the navigation and create the compact replay layout. Preserve `LiveRoot` as the shared owner of API/replay/session state. Prioritize route and query compatibility. Verify selection, replay, mock marker, themes and deep links immediately.
3. **Primary rider flow.** Relocate the current train lookup to Track. Build the selected-stop summary, Stop picker and scrollable-in-the-page route timeline using `RunView`. Keep existing advanced comparisons, history and dialogs connected. Add source-appropriate empty, loading, missing-data, terminal and error states. Verify both directions of the lookup/selection/back flow before continuing.
4. **Retain and restyle every secondary surface.** Move or restyle existing controls following the inventory. Reuse the map, station board, connection, alerts, chat, report, handoff, hold and scoreboard logic. Verify each feature through its new entry point before removing the old presentation. Preserve original side effects, availability and state lifetimes.
5. **Polish and verify.** Check narrow/wide layouts, keyboard and focus behavior, themes, reduced motion, and actual supported content states. Run the suites and capture feature-by-feature parity evidence. Update scoped UI navigation instructions in `docs/DEMO.md` or `README.md` if labels and access paths changed. Preserve operational data and backend claims. Record evidence, limitations and release ownership in `CHECKPOINT.md`.

Implementation should mainly touch `web/src/App.tsx`, `web/src/styles.css`, the existing views, and the affected components. Add small presentational components where useful. Reuse the existing type definitions, API client, mocks, formatting helpers, and replay hooks. Keep schema, server, model, policy, credential, and deployment changes outside scope. If preserving an existing feature exposes an apparent backend bug, document it and keep the redesign independent where possible. Use the narrowest UI change that preserves behavior.

## Verification and completion criteria

Run from `web/`, using the dependency lockfile. Run `npm ci` when dependencies need to be installed.

```powershell
npm.cmd test
npm.cmd run build
npm.cmd run dev:mock
```

The Windows planning baseline was `npm.cmd test` with **67/67 tests passed in 10 files**. Use `npm` on other hosts. Avoid incidental tracked build metadata churn if the TypeScript build updates a generated file. If an authorized local lake is available, use the launch command in `docs/DEMO.md` and run `uv run python jobs/demo_check.py --base http://127.0.0.1:8000`. Otherwise record the lake path as unverified and complete the local mock/fixture checks. No real sends, orders, chat API calls or deployment are needed for this UI handoff.

Verify the following using an actual browser at **320×720, 390×844, 768×1024, and 1440×900**, with light and dark modes as applicable.

- Open Track, look up an existing and a missing train, select a different stop, open the whole route, and return. Open trains through Line, Map, station arrivals, and a deep link. Confirm the date controls which run is shown.
- Change replay day, seek, speed, and play/pause. Open the documented `?day=2026-11-20&t=20:30&paused=1&speed=60&train=12712` example against the lake where available. In mock mode use `12747` for number lookup and a currently running mock train for arrival forecasts. Verify late/missing/reported/exception states from fixtures for the chosen mode. Reload and verify shareable state and old hash routes. Confirm accent, shape, and text cues agree for fresh/stale/unavailable markers.
- Walk every inventory row through its new entry point. Use mock/fixture data for writes, including alert subscription/unsubscribe, reports and simulated handoff. Check connection with and without paired history if those fixtures are available. Check empty, error, partial, permission/configuration and success states where applicable. Record the exact blocker for any untested state.
- Check touch targets, visible focus, keyboard-only selection, Escape/back, modal focus return, labels and status announcements, contrast, text zoom, and reduced motion. Confirm the chosen stop, arrival and last report fit at narrow widths without horizontal scrolling. Check long station/train names and at least one next-day time.
- Confirm no regressions in request behavior, throttling, URL state, mock fallback, replay-driven actuals, or existing integration boundaries. Run `git diff --check`. Review the diff for backend, policy, dependency, or model changes and resolve unrelated edits without overwriting anyone else's work.

Done means the owner can see and use the new rider flow, the design is render-verified, **every existing feature has a working entry point**, and the final handoff includes screenshots, test results, parity notes, and outstanding gaps. Keep the checkpoint current after each milestone and before longer work. Use the owner's checkpoint/recovery rules if interrupted.
