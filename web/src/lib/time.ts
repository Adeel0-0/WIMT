// Time helpers. The API speaks UTC; the UI always renders IST (Asia/Kolkata, UTC+05:30).

export const IST = "Asia/Kolkata";
const MIN = 60_000;

const hmFmt = new Intl.DateTimeFormat("en-GB", {
  timeZone: IST,
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
const hmsFmt = new Intl.DateTimeFormat("en-GB", {
  timeZone: IST,
  hour: "2-digit",
  minute: "2-digit",
  second: "2-digit",
  hourCycle: "h23",
});
const dateFmt = new Intl.DateTimeFormat("en-CA", {
  timeZone: IST,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});
const longDateFmt = new Intl.DateTimeFormat("en-GB", {
  timeZone: IST,
  weekday: "short",
  day: "numeric",
  month: "short",
  year: "numeric",
});

export function toMs(iso: string | null | undefined): number | null {
  if (!iso) return null;
  const t = Date.parse(iso);
  return Number.isNaN(t) ? null : t;
}

/** IST calendar date (YYYY-MM-DD) of an instant. */
export function istDate(iso: string): string {
  return dateFmt.format(new Date(iso));
}

/** Whole-day difference between the IST date of `iso` and `serviceDate` (YYYY-MM-DD). */
export function dayOffset(iso: string, serviceDate: string): number {
  const a = Date.parse(istDate(iso) + "T00:00:00Z");
  const b = Date.parse(serviceDate + "T00:00:00Z");
  return Math.round((a - b) / 86_400_000);
}

/** "14:05", or "00:20 +1" when the instant falls on a later IST day than the service date. */
export function formatIST(iso: string | null | undefined, serviceDate?: string): string {
  if (!iso) return "—";
  const t = toMs(iso);
  if (t === null) return "—";
  const hm = hmFmt.format(new Date(t));
  if (!serviceDate) return hm;
  const d = dayOffset(iso, serviceDate);
  if (d === 0) return hm;
  return `${hm} ${d > 0 ? "+" : "−"}${Math.abs(d)}`;
}

export function formatClock(iso: string): string {
  return hmsFmt.format(new Date(iso));
}

export function formatLongDate(iso: string): string {
  return longDateFmt.format(new Date(iso));
}

/** Signed minutes a - b. */
export function diffMin(a: string, b: string): number {
  return ((toMs(a) ?? 0) - (toMs(b) ?? 0)) / MIN;
}

export function addMin(iso: string, minutes: number): string {
  return new Date((toMs(iso) ?? 0) + minutes * MIN).toISOString();
}

/** "just now", "23 min ago", "1 h 05 min ago". */
export function formatAgo(minutes: number): string {
  const m = Math.max(0, Math.round(minutes));
  if (m < 1) return "just now";
  if (m < 60) return `${m} min ago`;
  const h = Math.floor(m / 60);
  return `${h} h ${String(m % 60).padStart(2, "0")} min ago`;
}

/** "12 min late", "3 min early", "on time". */
export function formatDelay(delay: number | null | undefined): string {
  if (delay === null || delay === undefined || Number.isNaN(delay)) return "delay unknown";
  const m = Math.round(delay);
  if (m === 0) return "on time";
  return m > 0 ? `${m} min late` : `${-m} min early`;
}

export type DelayTone = "ok" | "late" | "very-late" | "unknown";

/**
 * Text colour class for a delay: green when on time or early, amber when late, red when very late.
 * The cut-offs are a rider judgement (what feels "fine" on Indian Railways), not a model output.
 */
export function delayTone(delay: number | null | undefined): DelayTone {
  if (delay === null || delay === undefined || Number.isNaN(delay)) return "unknown";
  if (delay <= 5) return "ok";
  if (delay <= 30) return "late";
  return "very-late";
}

/** "+12", "−3", "0" for compact delay columns. */
export function signedMin(v: number): string {
  const m = Math.round(v);
  if (m === 0) return "0";
  return m > 0 ? `+${m}` : `−${-m}`;
}

/** Midnight IST (as UTC ISO) of the IST day containing `iso`. */
export function istDayStart(iso: string): string {
  return new Date(Date.parse(istDate(iso) + "T00:00:00+05:30")).toISOString();
}
