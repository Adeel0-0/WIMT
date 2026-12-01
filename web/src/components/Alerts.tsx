import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import type { AlertEvent, Subscription } from "../types";
import { useRider } from "../rider";
import { isLiveSub } from "../lib/alerts";
import { formatIST } from "../lib/time";
import { ErrorNote } from "./bits";

const KIND_TEXT: Record<Subscription["kind"], string> = {
  eta_change: "ETA change",
  connection_risk: "Connection risk",
  leave_by: "Leave-by reminder",
};

function subText(s: Subscription): string {
  const train = s.run_id.split(":")[0];
  if (s.kind === "leave_by") return `${train} at ${s.station}: tell me when to leave (${s.travel_to_station_min ?? "?"} min away)`;
  if (s.kind === "connection_risk") return `${train} at ${s.station} into ${(s.outbound_run_id ?? "").split(":")[0]}`;
  return `${train} at ${s.station}: changes of ${s.threshold_min} min or more`;
}

/** One-tap stop for the subscription behind an alert. */
function UnsubButton({ subId, compact }: { subId: string; compact?: boolean }) {
  const { alerts, unsubscribe } = useRider();
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  if (!isLiveSub(alerts.subs, subId)) return <span className="muted small">Unsubscribed</span>;
  return (
    <>
      <button
        type="button"
        className={`btn btn-small${compact ? " btn-quiet" : ""}`}
        disabled={busy}
        onClick={async () => {
          setBusy(true);
          setErr(null);
          try {
            await unsubscribe(subId);
          } catch (e) {
            setErr(e instanceof Error ? e.message : String(e));
            setBusy(false);
          }
        }}
      >
        {busy ? "Stopping…" : "Unsubscribe"}
      </button>
      {err && <span className="small err-inline">Could not unsubscribe: {err}</span>}
    </>
  );
}

function AlertItem({ a }: { a: AlertEvent }) {
  const { serviceDate } = useRider();
  return (
    <li className="alert-item">
      <p className="alert-title">{a.title}</p>
      <p className="small">{a.body}</p>
      <p className="alert-foot small muted">
        <span>
          {formatIST(a.at, serviceDate)} IST · {a.channel === "telegram" ? "Telegram" : "In app"}
          {!a.delivered && " · not delivered"}
        </span>
        <UnsubButton subId={a.sub_id} compact />
      </p>
    </li>
  );
}

/** Header bell with unread count; opens a panel with subscriptions and fired alerts. */
export function AlertBell() {
  const { alerts, markRead } = useRider();
  const [open, setOpen] = useState(false);
  const btn = useRef<HTMLButtonElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const uid = useId();

  useEffect(() => {
    if (!open) return;
    markRead();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setOpen(false);
        btn.current?.focus();
      }
    };
    const onDown = (e: PointerEvent) => {
      const t = e.target as Node;
      if (!panel.current?.contains(t) && !btn.current?.contains(t)) setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onDown);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onDown);
    };
  }, [open, markRead, alerts.unread]);

  const n = alerts.unread;
  return (
    <div className="bell-wrap">
      <button
        ref={btn}
        type="button"
        className="btn btn-quiet bell"
        aria-expanded={open}
        aria-controls={`${uid}-panel`}
        aria-label={n ? `Alerts, ${n} unread` : "Alerts"}
        onClick={() => setOpen((o) => !o)}
      >
        <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true">
          <path
            d="M12 3a6 6 0 0 0-6 6v4l-2 3h16l-2-3V9a6 6 0 0 0-6-6zm-2 15a2 2 0 0 0 4 0"
            fill="none"
            stroke="currentColor"
            strokeWidth="2.25"
            strokeLinejoin="round"
          />
        </svg>
        <span className="bell-text">Alerts</span>
        {n > 0 && (
          <span className="bell-count num" aria-hidden="true">
            {n > 9 ? "9+" : n}
          </span>
        )}
      </button>
      {open && (
        <div ref={panel} id={`${uid}-panel`} className="bell-panel" role="region" aria-label="Alerts">
          <h2 className="bell-h">Alerts</h2>
          {alerts.items.length === 0 ? (
            <p className="muted small">
              No alerts yet. Open a train, pick a stop and choose “Alert me”. Alerts stop by themselves when the run ends.
            </p>
          ) : (
            <ul className="alert-list">
              {alerts.items.map((a) => (
                <AlertItem key={a.alert_id} a={a} />
              ))}
            </ul>
          )}
          <h3 className="bell-h3">Your subscriptions</h3>
          {alerts.subs.length === 0 ? (
            <p className="muted small">None</p>
          ) : (
            <ul className="sub-list">
              {alerts.subs.map((s) => (
                <li key={s.sub_id}>
                  <span>
                    <b>{KIND_TEXT[s.kind]}</b> {subText(s)}
                    {s.state === "expired" && <span className="muted"> (expired)</span>}
                  </span>
                  <UnsubButton subId={s.sub_id} />
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

/** Live alerts from the stream, as dismissable toasts. Polite live region. */
export function Toasts() {
  const { alerts, dismissToast, serviceDate } = useRider();
  return (
    <div className="toasts" aria-live="polite" aria-relevant="additions">
      {alerts.toasts.map((a) => (
        <div key={a.alert_id} className="toast" role="status">
          <p className="alert-title">{a.title}</p>
          <p className="small">{a.body}</p>
          <p className="alert-foot small">
            <span className="muted">{formatIST(a.at, serviceDate)} IST</span>
            <span className="toast-actions">
              <UnsubButton subId={a.sub_id} compact />
              <button type="button" className="btn btn-small btn-quiet" onClick={() => dismissToast(a.alert_id)}>
                Dismiss
              </button>
            </span>
          </p>
        </div>
      ))}
    </div>
  );
}

const THRESHOLDS = [5, 10, 15, 20];

/** "Alert me if this changes by ≥ N min" for one stop of one run. */
export function StopAlertForm({ runId, station, hasEta }: { runId: string; station: string; hasEta: boolean }) {
  const { subscribe, alerts } = useRider();
  const uid = useId();
  const [threshold, setThreshold] = useState(10);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [travel, setTravel] = useState("30");
  const existing = alerts.subs.filter((s) => s.run_id === runId && s.station === station);
  const has = (k: Subscription["kind"]) => existing.find((s) => s.kind === k);

  const run = async (fn: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  };

  const onEta = (e: FormEvent) => {
    e.preventDefault();
    run(() => subscribe({ run_id: runId, station, kind: "eta_change", threshold_min: threshold, channel: "in_app" }));
  };
  const travelMin = Number(travel);
  const travelOk = Number.isFinite(travelMin) && travelMin >= 0 && travelMin <= 600;
  const onLeave = (e: FormEvent) => {
    e.preventDefault();
    if (!travelOk) return;
    run(() =>
      subscribe({ run_id: runId, station, kind: "leave_by", threshold_min: threshold, channel: "in_app", travel_to_station_min: travelMin }),
    );
  };

  return (
    <div className="tool-block">
      <h4>Alerts for {station}</h4>
      <form className="alert-form" onSubmit={onEta}>
        <label className="inline-field">
          <span>Change of at least</span>
          <select value={threshold} onChange={(e) => setThreshold(Number(e.target.value))}>
            {THRESHOLDS.map((t) => (
              <option key={t} value={t}>
                {t} min
              </option>
            ))}
          </select>
        </label>
        <fieldset className="channels">
          <legend className="sr-only">Send alerts by</legend>
          <label>
            <input type="radio" name={`${uid}-ch`} checked readOnly /> In app
          </label>
          <label className="is-disabled">
            <input type="radio" name={`${uid}-ch`} disabled aria-describedby={`${uid}-tg`} /> Telegram
          </label>
          <span id={`${uid}-tg`} className="muted small">
            needs a Telegram bot token on the server
          </span>
        </fieldset>
        {has("eta_change") ? (
          <p className="small ok-inline">
            Alerting on changes of {has("eta_change")!.threshold_min} min or more. <UnsubButton subId={has("eta_change")!.sub_id} compact />
          </p>
        ) : (
          <button type="submit" className="btn" disabled={busy || !hasEta}>
            Alert me if this changes by ≥ {threshold} min
          </button>
        )}
        {!hasEta && <p className="muted small">No ETA for this stop right now, so there is nothing to watch.</p>}
      </form>
      <form className="alert-form" onSubmit={onLeave}>
        <label className="inline-field">
          <span>I am this many minutes from {station}</span>
          <input
            type="number"
            inputMode="numeric"
            min={0}
            max={600}
            step={5}
            value={travel}
            onChange={(e) => setTravel(e.target.value)}
            aria-invalid={!travelOk}
          />
        </label>
        {has("leave_by") ? (
          <p className="small ok-inline">
            Leave-by reminder set. <UnsubButton subId={has("leave_by")!.sub_id} compact />
          </p>
        ) : (
          <button type="submit" className="btn" disabled={busy || !travelOk || !hasEta}>
            Tell me when to leave
          </button>
        )}
        <p className="muted small">
          Uses the early end of the arrival window, so you are there even if the train makes up time. Paused while the data is stale or
          dark.
        </p>
      </form>
      {error && <ErrorNote error={`Could not set the alert: ${error}`} />}
    </div>
  );
}
