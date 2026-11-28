# Indian data-source inventory (Phase 0)

Checked 2026-11-26. "License" = what the publisher states; it does **not** prove the
publisher had rights to the upstream data. Every source keeps its own folder under
`data/raw/<source>/` and its license + provenance travel with it in `data/manifest.json`.

## A. Stop-level historical delays (training labels)

| # | Source | Coverage | Size | License stated | Provenance | Use |
|---|---|---|---|---|---|---|
| A1 | **pjay-in/indian-railways-delays** — config `2026-10-10_` (folder `data/`) | 10 Oct 2026 → today, **grows daily** | ~73 MB so far (~1.6 MB/day) | CC BY 4.0 | Author collects from NTES after each run ends. `arrival_reported` flags real vs NTES-filled times; `run_quality` = share reported; includes cancelled/diverted/incomplete runs. | **Best labels.** Re-sync daily → our own growing archive. |
| A2 | pjay-in — config `2025-02-08_2026-02-07` | 8 Feb 2025 → 7 Feb 2026, 17.5M rows, 1.09M runs | ~169–242 MB | CC BY 4.0 (derived from MIT Kaggle "Indian Railways Delay Dataset" by rxydenxd) | Upstream unstated. Actuals reconstructed (sched + one delay per stop). Only "completed" runs. 42% of runs dropped by filters (incl. zero-delay and >12h runs). | Year-long seasonality (incl. **winter fog**), priors. Biased — never sole test set. |
| A3 | **yadavsaurabh/indian-railways-runs** | ≥ Sep 2025 (range undocumented) | est. **~190–380M rows, several GB** (one CSV per train) | **GPL-3.0** | Undocumented. Has `platform`, `lat/lng`, `distance_km`, `reported`, `reported_at`. | Largest. `reported_at` may enable availability-time modelling. **Ask author about provenance + GPL meaning for data/models before training.** `jananisrik/indian-railways-runs` looks like a copy — skip. |
| A4 | **IIT Kharagpur RSTGCN archive** | Sep 2024, 3,892 trains, 4,735 stations | 22.9 MB zip | GitHub: none. **datahubkgp.org catalogue: CC BY-SA 4.0** | Paper names RunningStatus.in upstream. Includes network edges (`IRN_edges.csv`) + station→zone map. | Graph/network structure + a 2024 month. Confirm license with authors (ShareAlike affects redistribution). |

Copies to ignore (same as A1/A2): prabh21243343, Mangesh-07, sanchisharma12.

## B. Static network, stations, timetable

| # | Source | License | Use |
|---|---|---|---|
| B1 | **datameet/railways** — `stations.json` (GeoJSON), `trains.json` (route LineStrings), `schedules.json` | **CC0** | Station coordinates + route geometry for the map and graph. ~2016 vintage → reconcile with newer codes. |
| B2 | **OpenStreetMap India** (Geofabrik `india-latest.osm.pbf`, ~1.5 GB) | ODbL (attribution + share-alike on DB) | Actual track geometry, junctions, station coordinates. Large, optional tier. |
| B3 | Railway Board *Trains at a Glance* (PDF) | Govt publication — verify | Official timetable reference / validation. Manual. |
| B4 | data.gov.in punctuality aggregates | GODL-India | Context only (monthly %), not labels. |

## C. Weather (feature 6)

| # | Source | License | Use |
|---|---|---|---|
| C1 | Iowa Environmental Mesonet — Indian airport METAR archive (visibility, fog codes) | Free, attribution | Hourly visibility at ~100 Indian airports — fog proxy. Phase 1. |
| C2 | Open-Meteo historical / forecast | CC BY 4.0 | Gridded weather along route segments. Phase 1. |
| C3 | IMD API | Access process | Official fog codes / nowcasts. Request access. |

## D. Live feeds (needed for live demo; requires permission)

| # | Source | Status |
|---|---|---|
| D1 | RailRadar API | Sandbox ≈100 req/month. Need paid tier + rights to store/train/display. → `outreach/02-railradar.md` |
| D2 | CRIS / NTES / Pravah partner gateway | Only by sanctioned access. → `outreach/03-cris-rail-tech-portal.md` |
| D3 | Our own daily A1 sync | Not live (next-day), but free and growing. |

## Not doing
- Scraping NTES / ixigo / Where-is-my-Train without written permission (ToS + block risk).
- Treating any provider ETA as ground truth.
