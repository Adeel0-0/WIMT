// Shared state for the rider services (Phase 5): replay session id + clock, alerts, crowd reload.
import { createContext, useContext } from "react";
import type { AlertsState } from "./lib/alerts";
import type { CorridorStation, Subscription, SubscriptionRequest } from "./types";

export interface RiderCtx {
  sessionId: string | null;
  /** Replay clock, throttled to once per wall second. */
  at: string;
  serviceDate: string;
  stations: CorridorStation[];
  alerts: AlertsState;
  subscribe(req: Omit<SubscriptionRequest, "session">): Promise<Subscription>;
  unsubscribe(subId: string): Promise<void>;
  dismissToast(alertId: string): void;
  markRead(): void;
  /** Bumps when crowd reports may have changed (SSE crowd.report or our own report). */
  crowdVersion: number;
  crowdChanged(): void;
  openChat(prefill?: string): void;
}

export const RiderContext = createContext<RiderCtx | null>(null);

export function useRider(): RiderCtx {
  const r = useContext(RiderContext);
  if (!r) throw new Error("RiderContext missing");
  return r;
}

/** Snap an ISO instant down to a `min`-minute bucket, so slow-moving lists don't reload every tick. */
export function bucket(at: string, min: number): string {
  const ms = Date.parse(at);
  if (Number.isNaN(ms)) return at;
  const step = min * 60_000;
  return new Date(Math.floor(ms / step) * step).toISOString();
}

/** Opaque per-browser reporter id for crowd reports (hashed server-side). */
let reporterCache: string | null = null;
export function reporterId(): string {
  const key = "rail-eta-reporter";
  if (reporterCache) return reporterCache;
  reporterCache = `r-${Math.random().toString(36).slice(2, 12)}`;
  try {
    const have = localStorage.getItem(key);
    if (have) return (reporterCache = have);
    localStorage.setItem(key, reporterCache);
  } catch {
    /* storage unavailable: id lives for this page only */
  }
  return reporterCache;
}
