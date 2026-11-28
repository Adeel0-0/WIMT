"""Daily status notification (card C25).

Always writes reports/prospective/last_status.json and logs the summary text. Sends it to
Telegram ONLY when tle.rider.channels.telegram_from_env() is enabled (TELEGRAM_BOT_TOKEN and
TLE_TELEGRAM_SEND=1) AND an ops chat id is set in TLE_TELEGRAM_OPS_CHAT. Never in --dry-run.
"""
from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path


def summary_text(status: dict) -> str:
    d = status.get("drift", {})
    lines = [f"Rail ETA daily: {d.get('status', '?')}"]
    s = status.get("sync") or {}
    if s:
        lines.append(f"sync: {len(s.get('ingested', []))} new file(s), last file {s.get('last_file_date')}")
    p = status.get("prospective") or {}
    if p:
        lines.append(f"prospective: scored {p.get('scored') or 'none'} (champion {p.get('champion')})")
    m = status.get("metrics") or {}
    if m.get("mae_champion") is not None:
        imp = 1 - m["mae_champion"] / m["mae_cf"] if m.get("mae_cf") else float("nan")
        lines.append(f"day {m.get('day')}: MAE {m['mae_champion']:.2f} vs carry-forward "
                     f"{m.get('mae_cf', float('nan')):.2f} ({-imp:+.0%})")
    cov = m.get("coverage") or {}
    if cov:
        lines.append("coverage: " + ", ".join(f"{k} {v['coverage']:.0%}" for k, v in sorted(cov.items())))
    for r in d.get("reasons", [])[:6]:
        lines.append(f"- {r}")
    return "\n".join(lines)


def notify(status: dict, out_dir: Path = Path("reports/prospective"), *, dry_run: bool = False,
           channel=None, env: dict | None = None, log=print) -> dict:
    out_dir = Path(out_dir)
    env = os.environ if env is None else env
    text = summary_text(status)
    sent, why = False, None
    if dry_run:
        why = "dry-run"
    else:
        if channel is None:
            from tle.rider.channels import telegram_from_env

            channel = telegram_from_env(env)
        chat = env.get("TLE_TELEGRAM_OPS_CHAT")
        if not getattr(channel, "enabled", False):
            why = "telegram not configured (TELEGRAM_BOT_TOKEN + TLE_TELEGRAM_SEND=1)"
        elif not chat:
            why = "TLE_TELEGRAM_OPS_CHAT not set"
        else:
            from tle.rider.channels import md_escape

            try:
                channel.transport.send(chat, md_escape(text))
                sent = True
            except Exception as e:  # noqa: BLE001 — a failed notification never fails the job
                why = f"telegram send failed: {type(e).__name__}"
    if log:
        log("[notify] " + text.replace("\n", "\n[notify] "))
        log(f"[notify] telegram sent={sent}" + (f" ({why})" if why else ""))
    record = {**status, "text": text, "telegram": {"sent": sent, "reason": why},
              "written_at": datetime.now(UTC).isoformat(timespec="seconds")}
    if not dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        p = out_dir / "last_status.json"
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(json.dumps(record, indent=1, default=str), encoding="utf-8")
        tmp.replace(p)
    return record
