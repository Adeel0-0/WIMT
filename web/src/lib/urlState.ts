// Shareable replay state in the query string (card C30):
//   ?day=2026-11-20&t=20:30&paused=1&speed=60&train=12712
// `day` + `t` are IST. Unknown or malformed values are ignored, never fatal. Other query
// parameters (e.g. `mock`) are preserved when we write.

export interface UrlState {
  day?: string; // YYYY-MM-DD (IST service day)
  t?: string; // HH:MM (IST)
  paused?: boolean;
  speed?: number;
  train?: string;
}

const DAY_RE = /^\d{4}-\d{2}-\d{2}$/;
const T_RE = /^([01]\d|2[0-3]):([0-5]\d)$/;
const TRAIN_RE = /^[0-9A-Za-z]{1,8}$/;
const KEYS = ["day", "t", "paused", "speed", "train"] as const;

function validDay(d: string): boolean {
  if (!DAY_RE.test(d)) return false;
  const ms = Date.parse(d + "T00:00:00Z");
  return !Number.isNaN(ms) && new Date(ms).toISOString().slice(0, 10) === d;
}

export function parseUrlState(search: string): UrlState {
  const q = new URLSearchParams(search);
  const out: UrlState = {};
  const day = q.get("day");
  if (day && validDay(day)) out.day = day;
  const t = q.get("t");
  if (t) {
    const m = T_RE.exec(t.length === 4 ? "0" + t : t);
    if (m) out.t = `${m[1]}:${m[2]}`;
  }
  const p = q.get("paused");
  if (p === "1" || p === "true") out.paused = true;
  else if (p === "0" || p === "false") out.paused = false;
  const s = Number(q.get("speed"));
  if (q.has("speed") && Number.isFinite(s) && s > 0 && s <= 3600) out.speed = s;
  const train = q.get("train");
  if (train && TRAIN_RE.test(train.trim())) out.train = train.trim();
  return out;
}

/** Query string (with leading "?", or "" when empty) for `state`, keeping unrelated params of `base`. */
export function serialiseUrlState(state: UrlState, base = ""): string {
  const q = new URLSearchParams(base);
  KEYS.forEach((k) => q.delete(k));
  if (state.day) q.set("day", state.day);
  if (state.t) q.set("t", state.t);
  if (state.paused !== undefined) q.set("paused", state.paused ? "1" : "0");
  if (state.speed !== undefined) q.set("speed", String(state.speed));
  if (state.train) q.set("train", state.train);
  const s = q.toString();
  return s ? `?${s}` : "";
}

const IST_OFFSET_MS = (5 * 60 + 30) * 60_000;

/** UTC ISO instant for an IST day + "HH:MM". */
export function istInstant(day: string, hhmm = "00:00"): string {
  const [h, m] = hhmm.split(":").map(Number);
  const ms = Date.parse(day + "T00:00:00Z") + (h * 60 + m) * 60_000 - IST_OFFSET_MS;
  return new Date(ms).toISOString();
}

/** IST day and HH:MM of an instant. */
export function istParts(iso: string): { day: string; t: string } {
  const d = new Date(Date.parse(iso) + IST_OFFSET_MS).toISOString();
  return { day: d.slice(0, 10), t: d.slice(11, 16) };
}

/** Every IST day from first..last inclusive (capped at 400). */
export function dayRange(first: string, last: string): string[] {
  if (!validDay(first) || !validDay(last)) return [];
  const out: string[] = [];
  for (let ms = Date.parse(first + "T00:00:00Z"); ms <= Date.parse(last + "T00:00:00Z") && out.length < 400; ms += 86_400_000) {
    out.push(new Date(ms).toISOString().slice(0, 10));
  }
  return out;
}

/** Replay start from the URL: day/t when both are inside the replay range, else the default. */
export function startFromUrl(state: UrlState, first: string, last: string, fallback: string): string {
  const fb = istParts(fallback);
  const day = state.day && state.day >= first && state.day <= last ? state.day : null;
  if (!day && !state.t) return fallback;
  return istInstant(day ?? fb.day, state.t ?? fb.t);
}
