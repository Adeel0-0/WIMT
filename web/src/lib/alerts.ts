// Alerts state: subscriptions, fired alerts (bell list), unread count and toasts.
// SSE `alert` events and GET /alerts results both land here, deduplicated by alert_id.
import type { AlertEvent, StreamEvent, Subscription } from "../types";

export interface AlertsState {
  subs: Subscription[];
  /** Newest first, unique by alert_id. */
  items: AlertEvent[];
  unread: number;
  /** Alerts currently shown as toasts (newest first). */
  toasts: AlertEvent[];
}

export type AlertsAction =
  | { kind: "subs"; subs: Subscription[] }
  | { kind: "subscribed"; sub: Subscription }
  | { kind: "unsubscribed"; subId: string }
  /** GET /alerts result: history, merged without toasts. */
  | { kind: "loaded"; items: AlertEvent[] }
  /** Live SSE `alert` event: counts as unread and pops a toast. */
  | { kind: "event"; alert: AlertEvent }
  | { kind: "read" }
  | { kind: "dismiss"; alertId: string }
  | { kind: "reset" };

export const TOAST_CAP = 3;
export const ITEMS_CAP = 50;

export const initialAlerts: AlertsState = { subs: [], items: [], unread: 0, toasts: [] };

const newestFirst = (a: AlertEvent, b: AlertEvent) => Date.parse(b.at) - Date.parse(a.at);

export function alertsReducer(state: AlertsState, action: AlertsAction): AlertsState {
  switch (action.kind) {
    case "subs":
      return { ...state, subs: action.subs };
    case "subscribed":
      return { ...state, subs: [action.sub, ...state.subs.filter((s) => s.sub_id !== action.sub.sub_id)] };
    case "unsubscribed":
      return {
        ...state,
        subs: state.subs.filter((s) => s.sub_id !== action.subId),
        toasts: state.toasts.filter((t) => t.sub_id !== action.subId),
      };
    case "loaded": {
      const known = new Set(state.items.map((i) => i.alert_id));
      const fresh = action.items.filter((i) => !known.has(i.alert_id));
      if (!fresh.length) return state;
      return { ...state, items: [...state.items, ...fresh].sort(newestFirst).slice(0, ITEMS_CAP) };
    }
    case "event": {
      const a = action.alert;
      if (state.items.some((i) => i.alert_id === a.alert_id)) return state;
      return {
        ...state,
        items: [a, ...state.items].sort(newestFirst).slice(0, ITEMS_CAP),
        unread: state.unread + 1,
        toasts: [a, ...state.toasts].slice(0, TOAST_CAP),
      };
    }
    case "read":
      return state.unread === 0 ? state : { ...state, unread: 0 };
    case "dismiss":
      return { ...state, toasts: state.toasts.filter((t) => t.alert_id !== action.alertId) };
    case "reset":
      return initialAlerts;
    default:
      return state;
  }
}

/** Is this subscription still live (not unsubscribed, not expired)? */
export function isLiveSub(subs: Subscription[], subId: string): boolean {
  return subs.some((s) => s.sub_id === subId && s.state !== "expired");
}

/**
 * Pull an AlertEvent out of a StreamEvent of type `alert`. The payload is the AlertEvent itself
 * (or wrapped as `{alert: …}`); returns null when it is not a usable alert.
 */
export function alertFromStream(ev: StreamEvent): AlertEvent | null {
  if (ev.type !== "alert" || !ev.payload) return null;
  const p = (ev.payload.alert ?? ev.payload) as Partial<AlertEvent>;
  if (typeof p.alert_id !== "string" || typeof p.sub_id !== "string" || typeof p.title !== "string") return null;
  return {
    alert_id: p.alert_id,
    sub_id: p.sub_id,
    at: typeof p.at === "string" ? p.at : ev.at,
    kind: p.kind ?? "eta_change",
    title: p.title,
    body: typeof p.body === "string" ? p.body : "",
    run_id: p.run_id ?? ev.run_id ?? "",
    station: p.station ?? "",
    channel: p.channel ?? "in_app",
    delivered: p.delivered ?? true,
    unsubscribe_url: p.unsubscribe_url ?? "",
  };
}
