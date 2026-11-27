# Hugging Face dataset discussions (post as public "Community" threads)
These are public posts — review before posting.

## A. pjay-in/indian-railways-delays → https://huggingface.co/datasets/pjay-in/indian-railways-delays/discussions

**Title:** Collection timing and upstream-rights question

Thanks for publishing this — the `arrival_reported` flag and `run_quality` are very useful.
A few questions for a research ETA model:
1. For the `2026-10-10_` config, roughly when after a run finishes is each run fetched
   from NTES? Is there any per-stop timestamp of when a time first appeared?
2. Does the CC BY 4.0 grant cover NTES-sourced times (i.e. is there permission from
   CRIS), or is it a license on your compilation only?
3. Are there plans to backfill dates before 10 Oct 2026?

## B. yadavsaurabh/indian-railways-runs → https://huggingface.co/datasets/yadavsaurabh/indian-railways-runs/discussions

**Title:** Provenance, date range and GPL scope

Great dataset. Before using it for a forecasting model:
1. What is the upstream source and collection method, and what date range is covered?
2. What do `reported` and `reported_at` mean — station-reported flag, and the time the
   report was observed by your collector?
3. Is GPL-3.0 intended to apply to models trained on the data, or only to redistributed
   copies of the data?
