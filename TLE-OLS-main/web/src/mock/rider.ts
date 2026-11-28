// Mock fixtures for the Phase 5 rider routes (connections, alerts, chat, crowd, handoff).
// Same shapes as tle/rider/contract.py; deterministic where it matters. Mock mode only.
import type {
  AlertEvent,
  Backup,
  ChatRequest,
  ChatResponse,
  ConnLabel,
  ConnectionRequest,
  ConnectionView,
  CrowdReport,
  CrowdReportRequest,
  HandoffRequest,
  HandoffView,
  StopView,
  Subscription,
  SubscriptionRequest,
  Tier,
} from "../types";
import { BACKUP_NOTE } from "../types";
import { ApiError } from "../api/client";
import { MOCK_CORRIDOR, MOCK_DAY, TRAINS, mockCorridorRuns, mockRunView } from "./engine";
import { formatIST } from "../lib/time";

const MIN = 60_000;
const DWELL_MS = 2 * MIN;
const iso = (ms: number) => new Date(ms).toISOString();

function hash(s: string): number {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i);
    h = Math.imul(h, 16777619);
  }
  return ((h >>> 0) % 100000) / 100000;
}

const TIER_RANK: Record<Tier, number> = { FRESH: 0, AGING: 1, STALE: 2, DARK: 3, EXCEPTION: 4 };
const worstTier = (a: Tier, b: Tier): Tier => (TIER_RANK[a] >= TIER_RANK[b] ? a : b);

function stopAt(runId: string, station: string, at: string): { stop: StopView; tier: Tier; train_no: string } | null {
  const v = mockRunView(runId, at);
  const stop = v.stops.find((s) => s.station === station);
  return stop ? { stop, tier: v.tier, train_no: v.train_no } : null;
}

/** Departure window at a stop: forecast window + dwell, or schedule (+5 min) at the origin. */
function depWindow(stop: StopView): [number, number] | null {
  const f = stop.forecast;
  if (f?.window) return [Date.parse(f.window.lo) + DWELL_MS, Date.parse(f.window.hi) + DWELL_MS];
  if (stop.sched_dep && !stop.actual_dep && !f) {
    const s = Date.parse(stop.sched_dep);
    return [s, s + 5 * MIN];
  }
  return null;
}

/** Mirrors tle/rider/policy.py::classify_connection (placeholder thresholds). */
function classify(worst: number | null, best: number | null): ConnLabel {
  if (worst === null || best === null) return "unknown";
  if (best < 0) return "missed";
  if (worst >= 10) return "comfortable";
  if (worst >= 0) return "tight";
  return "at_risk";
}

// ------------------------------------------------------------------ connections
export function mockCandidates(runId: string, station: string, at: string): Backup[] {
  const now = Date.parse(at);
  const inbound = stopAt(runId, station, at);
  const after = inbound?.stop.forecast?.eta ? Date.parse(inbound.stop.forecast.eta) : now;
  const out: Backup[] = [];
  for (const t of TRAINS) {
    const id = `${t.train_no}:${MOCK_DAY}`;
    if (id === runId) continue;
    const v = mockRunView(id, at);
    if (v.status === "cancelled") continue;
    const k = v.stops.findIndex((s) => s.station === station);
    if (k < 0) continue;
    const s = v.stops[k];
    if (!s.sched_dep || s.actual_dep) continue;
    const dep = Date.parse(s.sched_dep);
    if (dep < after - 20 * MIN || dep > now + 180 * MIN) continue;
    out.push({
      run_id: id,
      train_no: v.train_no,
      sched_dep: s.sched_dep,
      reaches: v.stops.slice(k + 1, k + 4).map((x) => x.station),
      note: BACKUP_NOTE,
    });
  }
  return out.sort((a, b) => Date.parse(a.sched_dep) - Date.parse(b.sched_dep));
}

export function mockAssess(req: ConnectionRequest, at: string): ConnectionView {
  const inb = stopAt(req.inbound_run_id, req.station, at);
  const outb = stopAt(req.outbound_run_id, req.station, at);
  if (!inb || !outb) throw new ApiError(422, "422 both trains must call at the station", "Both trains must call at the station.");
  const f = inb.stop.forecast ?? null;
  const inLo = f?.window ? Date.parse(f.window.lo) : f?.eta ? Date.parse(f.eta) : null;
  const inHi = f?.window ? Date.parse(f.window.hi) : f?.eta ? Date.parse(f.eta) : null;
  const dep = depWindow(outb.stop);
  const w = req.walk_min * MIN;
  const worst = inHi !== null && dep ? (dep[0] - inHi - w) / MIN : null;
  const best = inLo !== null && dep ? (dep[1] - inLo - w) / MIN : null;
  const label = classify(worst, best);
  const tier = worstTier(inb.tier, outb.tier);
  const key = `${req.inbound_run_id}|${req.outbound_run_id}|${req.station}`;
  const paired = label !== "unknown" && hash(key) < 0.45;
  const n = 6 + Math.floor(hash(key + "n") * 18);
  const rate = paired
    ? Math.max(0.05, Math.min(0.98, label === "comfortable" ? 0.92 : label === "tight" ? 0.74 : label === "at_risk" ? 0.41 : 0.1))
    : null;
  const backups = mockCandidates(req.inbound_run_id, req.station, at)
    .filter((b) => b.run_id !== req.outbound_run_id && inHi !== null && Date.parse(b.sched_dep) > inHi + w)
    .slice(0, 3);
  const explanation =
    label === "unknown"
      ? `No usable estimate for ${f ? outb.train_no : inb.train_no} at ${req.station} right now (data ${tier.toLowerCase()}), so only the timetable is shown.`
      : `${inb.train_no} reaches ${req.station} ${formatIST(iso(inLo!), MOCK_DAY)}–${formatIST(iso(inHi!), MOCK_DAY)}; ` +
        `with ${req.walk_min} min to change, ${outb.train_no} leaves ${formatIST(iso(dep![0]), MOCK_DAY)}–${formatIST(iso(dep![1]), MOCK_DAY)}. ` +
        `Worst case ${Math.round(worst!)} min to spare, best case ${Math.round(best!)} min.`;
  return {
    station: req.station,
    walk_min: req.walk_min,
    inbound: f,
    outbound_dep_lo: dep ? iso(dep[0]) : null,
    outbound_dep_hi: dep ? iso(dep[1]) : null,
    outbound_sched_dep: outb.stop.sched_dep,
    margin_worst_min: worst === null ? null : Math.round(worst * 10) / 10,
    margin_best_min: best === null ? null : Math.round(best * 10) / 10,
    label,
    basis: paired ? "paired_history" : "margins",
    paired_success_rate: rate,
    paired_n: paired ? n : null,
    tier,
    backups,
    explanation,
  };
}

// ------------------------------------------------------------------ alerts
interface SubState extends Subscription {
  fired: number;
}
const subs = new Map<string, SubState>();
const alertLog: AlertEvent[] = [];
let subN = 0;
let alertN = 0;

export function mockSubscribe(req: SubscriptionRequest, at: string): Subscription {
  if (req.channel === "telegram") {
    throw new ApiError(503, "503 Telegram is not configured", "Telegram needs a bot token on the server (TELEGRAM_BOT_TOKEN).");
  }
  const v = mockRunView(req.run_id, at);
  const last = v.stops[v.stops.length - 1];
  const end = Date.parse(last.forecast?.window?.hi ?? last.sched_arr ?? at) + 60 * MIN;
  const stop = v.stops.find((s) => s.station === req.station);
  const sub: SubState = {
    ...req,
    walk_min: req.walk_min ?? 10,
    sub_id: `sub-${++subN}`,
    created_at: at,
    expires_at: iso(end),
    state: "idle",
    last_sent_eta: stop?.forecast?.eta ?? null,
    fired: 0,
  };
  subs.set(sub.sub_id, sub);
  return publicSub(sub);
}

function publicSub(s: SubState): Subscription {
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const { fired: _fired, ...rest } = s;
  return rest;
}

export function mockSubscriptions(session: string | null): Subscription[] {
  return [...subs.values()].filter((s) => !session || s.session === session).map(publicSub);
}

export function mockUnsubscribe(subId: string): void {
  if (!subs.delete(subId)) throw new ApiError(404, "404 no such subscription", "No such subscription.");
}

export function mockAlerts(session: string | null): AlertEvent[] {
  return alertLog.filter((a) => !session || subs.get(a.sub_id)?.session === session || !subs.has(a.sub_id)).slice().reverse();
}

/** Called by the mock stream each tick; returns alerts that fire now for this session. */
export function mockAlertTick(session: string, at: string): AlertEvent[] {
  const now = Date.parse(at);
  const fired: AlertEvent[] = [];
  for (const s of subs.values()) {
    if (s.session !== session) continue;
    if (now > Date.parse(s.expires_at)) {
      s.state = "expired";
      continue;
    }
    const hit = stopAt(s.run_id, s.station, at);
    if (!hit) continue;
    const f = hit.stop.forecast;
    const trainNo = hit.train_no;
    const mk = (title: string, body: string): AlertEvent => {
      const a: AlertEvent = {
        alert_id: `al-${++alertN}`,
        sub_id: s.sub_id,
        at,
        kind: s.kind,
        title,
        body,
        run_id: s.run_id,
        station: s.station,
        channel: "in_app",
        delivered: true,
        unsubscribe_url: `/api/v1/alerts/unsubscribe/mock-${s.sub_id}`,
      };
      alertLog.push(a);
      s.fired++;
      s.state = "cooldown";
      return a;
    };
    if (s.kind === "eta_change" && f?.eta) {
      const prev = s.last_sent_eta ? Date.parse(s.last_sent_eta) : null;
      const cur = Date.parse(f.eta);
      if (prev !== null && Math.abs(cur - prev) >= s.threshold_min * MIN) {
        const later = cur > prev;
        fired.push(
          mk(
            `${trainNo} at ${s.station}: now ${formatIST(f.eta, MOCK_DAY)}`,
            `The ETA moved ${Math.round(Math.abs(cur - prev) / MIN)} min ${later ? "later" : "earlier"} (was ${formatIST(s.last_sent_eta, MOCK_DAY)} IST). ` +
              `80% window ${formatIST(f.window?.lo, MOCK_DAY)}–${formatIST(f.window?.hi, MOCK_DAY)} IST, data ${f.tier.toLowerCase()}.`,
          ),
        );
        s.last_sent_eta = f.eta;
      }
    }
    if (s.kind === "leave_by" && s.fired === 0 && f?.window && (f.tier === "FRESH" || f.tier === "AGING")) {
      // Leave-by uses the EARLY bound of the window, minus travel time, minus 5 min margin.
      const leave = Date.parse(f.window.lo) - (s.travel_to_station_min ?? 30) * MIN - 5 * MIN;
      if (now >= leave - 10 * MIN) {
        fired.push(
          mk(
            now > leave
              ? `Leave now for ${trainNo} at ${s.station}`
              : `Leave by ${formatIST(iso(leave), MOCK_DAY)} for ${trainNo} at ${s.station}`,
            `It could arrive as early as ${formatIST(f.window.lo, MOCK_DAY)} IST (80% window to ${formatIST(f.window.hi, MOCK_DAY)}). ` +
              `That allows your ${s.travel_to_station_min ?? 30} min to the station plus 5 min.`,
          ),
        );
      }
    }
  }
  return fired;
}

// ------------------------------------------------------------------ chat
export function mockChat(req: ChatRequest, at: string): ChatResponse {
  if (new URLSearchParams(globalThis.location?.search ?? "").has("chatoff")) {
    throw new ApiError(503, "503 ANTHROPIC_API_KEY is not set", "the server needs ANTHROPIC_API_KEY");
  }
  const last = [...req.messages].reverse().find((m) => m.role === "user")?.content ?? "";
  const no = last.match(/\b\d{5}\b/)?.[0];
  const st = MOCK_CORRIDOR.map((c) => c.station).find((c) => new RegExp(`\\b${c}\\b`, "i").test(last));
  const base = { model: "mock-scripted", as_of: at };
  if (!no) {
    const running = mockCorridorRuns(at).slice(0, 3).map((r) => r.train_no);
    return {
      ...base,
      reply: `Tell me a train number and a station, for example "When does ${running[0] ?? "12703"} reach BZA?". Trains on the corridor now: ${running.join(", ")}.`,
      tool_calls: [{ name: "list_corridor_runs", input: {}, output_summary: `listed ${mockCorridorRuns(at).length} trains on the corridor` }],
    };
  }
  const t = TRAINS.find((x) => x.train_no === no);
  if (!t) {
    return {
      ...base,
      reply: `I could not find train ${no} on the replay day. I can only answer about trains the system tracks.`,
      tool_calls: [{ name: "find_run", input: { train_no: no }, output_summary: `found no run for ${no}` }],
    };
  }
  const v = mockRunView(`${no}:${MOCK_DAY}`, at);
  const stop = (st && v.stops.find((s) => s.station === st.toUpperCase())) || v.stops.find((s) => s.status === "next") || v.stops[v.stops.length - 1];
  const f = stop.forecast;
  const calls = [
    { name: "find_run", input: { train_no: no }, output_summary: `found ${no} on ${MOCK_DAY}` },
    { name: "get_eta", input: { train_no: no, station: stop.station }, output_summary: `checked ETA for ${no} at ${stop.station}` },
  ];
  let reply: string;
  if (stop.actual_arr) {
    reply = `${no} already arrived at ${stop.station} at ${formatIST(stop.actual_arr, MOCK_DAY)} IST (reported).`;
  } else if (f?.eta && f.window) {
    reply =
      `${no} is expected at ${stop.station} around ${formatIST(f.eta, MOCK_DAY)} IST, most likely between ${formatIST(f.window.lo, MOCK_DAY)} and ` +
      `${formatIST(f.window.hi, MOCK_DAY)} (80% window). The data is ${f.tier.toLowerCase()}` +
      (v.evidence ? `: last seen at ${v.evidence.station} ${Math.round(v.evidence.age_min)} min ago.` : ".") +
      " Source: NTES replay, model estimate.";
  } else {
    reply = `There is no ETA for ${no} at ${stop.station} right now: the data is ${v.tier.toLowerCase()}. Scheduled ${formatIST(stop.sched_arr, MOCK_DAY)} IST.`;
  }
  return { ...base, reply, tool_calls: calls };
}

// ------------------------------------------------------------------ crowd
const reports: CrowdReport[] = [];
const reporterOf = new Map<string, string>();
let repN = 0;

export function mockCrowdReport(req: CrowdReportRequest, at: string): CrowdReport {
  const v = mockRunView(req.run_id, at);
  const idx = v.stops.findIndex((s) => s.station === req.near_station);
  const nextIdx = v.stops.findIndex((s) => s.status === "next");
  const lastPassed = nextIdx > 0 ? nextIdx - 1 : nextIdx === -1 ? v.stops.length - 1 : 0;
  const plausible = v.status === "running" && idx >= 0 && idx >= lastPassed && idx <= lastPassed + 3;
  const now = Date.parse(at);
  const prior = reports.filter(
    (r) =>
      r.run_id === req.run_id &&
      r.near_station === req.near_station &&
      r.kind === req.kind &&
      r.status !== "rejected" &&
      now - Date.parse(r.reported_at) < 30 * MIN,
  );
  const others = new Set(prior.map((r) => reporterOf.get(r.report_id)).filter((x) => x && x !== req.reporter));
  const rep: CrowdReport = {
    report_id: `cr-${++repN}`,
    run_id: req.run_id,
    kind: req.kind,
    near_station: req.near_station,
    reported_at: at,
    status: !plausible ? "rejected" : others.size > 0 ? "corroborated" : "unverified",
    reason: !plausible
      ? `${v.train_no} is not near ${req.near_station} at this time according to the latest reports.`
      : others.size > 0
        ? `Matches ${others.size} other passenger report${others.size > 1 ? "s" : ""} in the last 30 min.`
        : "Shown as unverified until another passenger reports the same.",
    n_reporters: 1 + others.size,
  };
  reporterOf.set(rep.report_id, req.reporter);
  if (rep.status === "corroborated") prior.forEach((r) => ((r.status = "corroborated"), (r.n_reporters = rep.n_reporters)));
  reports.push(rep);
  return rep;
}

let seeded = false;
/** One seeded report from "another passenger" so the overlay and corroboration can be seen. */
function seed(at: string) {
  if (seeded) return;
  const r = mockCorridorRuns(at).find((x) => x.tier === "FRESH" || x.tier === "AGING");
  if (!r) return;
  seeded = true;
  const rep: CrowdReport = {
    report_id: `cr-${++repN}`,
    run_id: r.run_id,
    kind: "stopped",
    near_station: r.from_station,
    reported_at: at,
    status: "unverified",
    reason: "Shown as unverified until another passenger reports the same.",
    n_reporters: 1,
  };
  reporterOf.set(rep.report_id, "seed-passenger");
  reports.push(rep);
}

export function mockCrowdReports(stations: string[], at: string): CrowdReport[] {
  seed(at);
  const now = Date.parse(at);
  return reports
    .filter((r) => stations.includes(r.near_station) && Math.abs(now - Date.parse(r.reported_at)) < 90 * MIN)
    .slice()
    .reverse();
}

// ------------------------------------------------------------------ handoff
export function mockHandoff(req: HandoffRequest, at: string): HandoffView {
  const hit = stopAt(req.run_id, req.station, at);
  if (!hit) throw new ApiError(404, "404 stop not found", "This train does not call at that station.");
  const f = hit.stop.forecast;
  const base = Date.parse(f?.eta ?? hit.stop.sched_arr ?? hit.stop.sched_dep ?? at);
  const win: [number, number] | null = f?.window ? [Date.parse(f.window.lo), Date.parse(f.window.hi)] : null;
  if (req.kind === "cab") {
    const exit = 10 * MIN; // platform to the pickup point, counted from the late end of the window
    const pickup = Math.max(base, win ? win[1] : base) + exit;
    return {
      kind: "cab",
      station: req.station,
      suggested_time: iso(pickup),
      window: win ? [iso(win[0] + exit), iso(win[1] + exit)] : null,
      deep_link: `https://m.uber.com/ul/?action=setPickup&pickup[nickname]=${encodeURIComponent(req.station + " railway station")}`,
      simulated_webhook: null,
      simulated: false,
      note: "Prefilled link only: you book and pay in the cab app yourself. Pickup time = model ETA + 10 min to walk out.",
    };
  }
  const deliver = base; // planned for the ETA; the note gives the early bound
  return {
    kind: "food",
    station: req.station,
    suggested_time: iso(deliver),
    window: win ? [iso(win[0]), iso(win[1])] : null,
    deep_link: null,
    simulated_webhook: {
      headers: { "X-TLE-Signature": "sha256=mock", "X-TLE-Simulated": "true", "Content-Type": "application/json" },
      body: {
        event: "food.delivery_window",
        simulated: true,
        run_id: req.run_id,
        train_no: hit.train_no,
        station: req.station,
        suggested_time: iso(deliver),
        eta: f?.eta ?? null,
        window: win ? { lo: iso(win[0]), hi: iso(win[1]) } : null,
        tier: f?.tier ?? "DARK",
        scheduled_dwell_min: 2,
        as_of: at,
      },
    },
    simulated: true,
    note: `Be on the platform by ${formatIST(iso(win ? win[0] : base), MOCK_DAY)} IST (early end of the window); short halt of 2 min. Order through IRCTC eCatering yourself. SIMULATION: no order is placed.`,
  };
}
