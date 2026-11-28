#!/bin/sh
# Container entrypoint (card C26). Optional lake restore, then the API on :7860.
# With TLE_ENGINE=lake (or live+lake) and HF_LAKE_REPO (+ HF_TOKEN secret) set and no lake mounted, the lake is
# pulled from the private HF dataset first (HF Space path). A failed restore is not fatal: the
# API falls back to the fake engine and /readyz reports engine=fake.
set -e
LAKE="${TLE_LAKE:-/data/lake}"
case "${TLE_ENGINE:-fake}" in lake|live+lake) NEED_LAKE=1 ;; *) NEED_LAKE= ;; esac
if [ -n "$NEED_LAKE" ] && [ -n "${HF_LAKE_REPO:-}" ] && [ ! -f "$LAKE/manifest.json" ]; then
  echo "start.sh: restoring lake from HF dataset $HF_LAKE_REPO -> $LAKE"
  python deploy/hf_sync.py pull --lake "$LAKE" || echo "start.sh: lake restore failed; continuing"
fi
exec python -m tle.api --host 0.0.0.0 --port "${PORT:-7860}" --engine "${TLE_ENGINE:-fake}"
