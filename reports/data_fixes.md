# Data fixes: implausible reported actuals (card C29)

Generated 2026-11-27 from the lake (`pjay_live` 2026-10-08..11-27 partitions, 7.55M actual rows;
`pjay_2025` 2025-02-08..2026-02-07, 17.5M rows). All times IST.

## 1. The case that started it: 67256 at BZA, service date 2026-11-20

67256 is a short MEMU (MTM 17:20, then 16 stops, BZA terminus at 20:05). That evening its
reported delays were 6 (MTM dep), 12, 14, 19-29, 33, 40 (RMV dep 19:25). BZA was then recorded
as **station-reported** arrival **2026-11-21 09:51, delay +826 min**: a jump of +786 min over
a 1 h 20 min segment, at the terminus, with no later report to confirm it. The same train
arrived at BZA 14 min early on 11-18, 23 min early on 11-19 and 1 min early on 11-21. The value
was label-eligible, so it entered the scoreboard as a 13.8 h error (C27 rehearsal).

## 2. Patterns found (pjay_live, station-reported arrivals)

Per reported arrival, `jump_in` = its delay minus the last reported delay at the previous stop
with a usable time, `jump_out` = its delay minus the first reported delay at the next such stop.

| statistic (4.84M reported arrivals) | p50 | p90 | p99 | p99.9 | p99.99 |
|---|---:|---:|---:|---:|---:|
| jump_in (min) | 0 | 8 | 39 | 120 | 459 |
| recovery at the next event (jump_out, min) | 0 | 1 | 3 | 25 | 77 |

* **Terminal jumps.** The last reported stop of a run is 7.9% of all reported arrivals but 17% of
  jumps >= 120 min, 27% of jumps >= 180, **38.5% of jumps >= 360** and 56% of jumps >= 900. A
  genuine hold would show up at intermediate stops as often as at the last stop, so at >= 360 min
  roughly 4 of 5 terminal jumps are excess, i.e. artefacts. 30 of them are almost exactly one day
  late (+1300..+1440 min, e.g. 95324:2026-10-28 CSMT 2026-10-29 16:30 delay 1439: a wrong-date stamp).
* **Spikes.** The delay jumps up by hours and is gone again at the next stop (e.g. 37827:2026-10-21
  delays of ~+1130 at TLO, SLG and DBP 2026-10-22 07:37-08:10 between stops reported ~+10). A
  train cannot recover hours in one segment: p99.99 of one-segment recovery is 77 min.
* **Time inversions.** The arrival time is after the next stop's reported time (the report came
  in after the train had moved on), e.g. 66022:2026-10-23 PLMG arrival 23:23 while the next stop
  was reported at 11:20.
* Sustained large jumps confirmed by later stops (the delay stays) are **kept**: 397 of the 418
  non-terminal jumps >= 360 min persist downstream; these look like real holds.

## 3. Rule (vectorised, `tle/ingest/validate.py::actual_spike_rows`)

Only reported (True) or archive (null) ARR/DEP times are used; NTES-filled times are ignored.

| reason | condition | threshold justification |
|---|---|---|
| `spike` | jump_in >= 120 **and** jump_out >= 120 | 120 > p99.9 of jump_in and 1.5x p99.99 of recovery |
| `terminal_jump` | no later reported stop **and** jump_in >= 360 | terminal share 38.5% vs 7.9% base at >= 360 |
| `time_inversion` | act_arr > next stop's first reported time + 30 min | 30 min tolerance for clock/stamp noise |

Flagged arrivals keep their row; `label_eligible` is set to False and the run gets a
`delay_spike` run flag (`detail` = count and reasons). `validate()` applies this at ingest;
`jobs/relabel.py` applies it (with the current `tle/ingest/labels.py` policy) to the lake.
The rule does **not** change evidence: a live forecaster cannot know a report is a spike until
the next report arrives, so observations are untouched.

## 4. Counts

| source | usable arrivals | flagged | share | runs | terminal_jump | spike | spike+inversion | inversion |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| pjay_live | 4,839,499 | 636 | 0.013% | 586 of 397,375 | 393 | 105 | 49 | 89 |
| pjay_2025 | 16,277,315 | 353 | 0.002% | 353 of 1,093,348 | 337 | 16 | 0 | 0 |

pjay_2025 terminal jumps cluster at ~+700..+720 min (e.g. 65308:2025-11-30 MB 2025-12-01 08:20,
delay 720): a 12-hour AM/PM shift, not a date shift.

## 5. Relabel (`jobs/relabel.py`, run 2026-11-27)

| source | label-eligible before | after | change | partitions rewritten | rerun |
|---|---:|---:|---:|---:|---|
| pjay_live | 4,839,499 | 4,837,275 | -2,224 | 51 | 0 rewritten (idempotent) |
| pjay_2025 | 0 | 16,275,706 | +16,275,706 | 365 | 0 rewritten (idempotent) |

pjay_live: -636 from the spike rule and -1,588 from the default label policy
(station-reported arrivals between -180 and -61 min early are now outside -60..+1440).
pjay_2025: the default policy makes null-flag archive arrivals eligible; minus 353 spikes and
rows without an arrival time or with an implausible delay.
67256:2026-11-20 BZA is now `label_eligible = False` (reason `terminal_jump`).

## 6. Effect on stored feature sets

`features/v=2` (champion training data) was built before the relabel and was not rewritten.
`jobs/features_repro_check.py --day 2026-11-20` was IDENTICAL before the relabel. After it, the
rebuilt day differs only in `label_eligible`: 14 of 254,483 rows (3 targets, all early arrivals
< -60 min) go from True to False. Every key and feature column is still identical, so the code is
reproducible. The check fails only because the lake labels changed on purpose.
