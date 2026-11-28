// Hand-written from docs/api-schemas.json (tle/serve/contract.py). All instants are ISO-8601 UTC.

export type Tier = "FRESH" | "AGING" | "STALE" | "DARK" | "EXCEPTION";
export type ISO = string;

export interface Evidence {
  event: "ARR" | "DEP";
  station: string;
  seq: number;
  at: ISO;
  age_min: number;
  delay_min: number;
  source?: string;
  reported?: boolean;
}

export interface Window {
  lo: ISO;
  hi: ISO;
  nominal?: number;
}

export interface StopForecast {
  fc_id: string;
  issued_at: ISO;
  tier: Tier;
  eta: ISO | null;
  window: Window | null;
  carry_forward: ISO | null;
  model?: string;
  overdue?: boolean;
  reasons?: string[];
}

export interface StopView {
  seq: number;
  station: string;
  sched_arr: ISO | null;
  sched_dep: ISO | null;
  actual_arr?: ISO | null;
  actual_dep?: ISO | null;
  status: "passed" | "next" | "upcoming";
  forecast?: StopForecast | null;
}

export type RunStatus = "not_started" | "running" | "completed" | "cancelled" | "diverted";

export interface RunView {
  run_id: string;
  train_no: string;
  train_name?: string | null;
  category?: string | null;
  service_date: string;
  as_of: ISO;
  status: RunStatus;
  tier: Tier;
  evidence: Evidence | null;
  stops: StopView[];
}

export interface RunSummary {
  run_id: string;
  train_no: string;
  category?: string | null;
  direction: "up" | "down";
  from_station: string;
  to_station: string | null;
  position: number;
  position_inferred?: boolean;
  delay_min: number | null;
  tier: Tier;
  next_eta?: ISO | null;
}

export interface CorridorStation {
  station: string;
  offset_min: number;
  is_junction?: boolean;
}

export interface BoardRow {
  run_id: string;
  train_no: string;
  category?: string | null;
  sched_arr: ISO | null;
  actual_arr?: ISO | null;
  forecast?: StopForecast | null;
}

export interface Contribution {
  feature: string;
  value: number | string | null;
  minutes: number;
}

export interface ExplainView {
  fc_id: string;
  run_id: string;
  seq: number;
  changed: string[];
  contributions: Contribution[];
  note?: string;
}

export interface HoldRow {
  run_id: string;
  station: string;
  event: "ARR" | "DEP";
  eta_base: ISO;
  eta: ISO;
  delta_min: number;
  binding_constraint: string;
  binding_run_id: string | null;
  hypothetical?: boolean;
}

export interface ReplayInfo {
  first_day: string;
  last_day: string;
  default_start: ISO;
  corridor: CorridorStation[];
}

export type StreamEventType =
  | "clock"
  | "forecast.revised"
  | "observation.received"
  | "freshness.changed"
  | "run.status"
  | "alert"
  | "crowd.report";

export const STREAM_EVENT_TYPES: StreamEventType[] = [
  "clock",
  "forecast.revised",
  "observation.received",
  "freshness.changed",
  "run.status",
  "alert",
  "crowd.report",
];

export interface StreamEvent {
  type: StreamEventType;
  at: ISO;
  run_id?: string | null;
  payload?: Record<string, unknown>;
}

export interface ReplaySession {
  session_id: string;
  at: ISO;
  speed: number;
  paused: boolean;
}

export interface HoldRequest {
  stations: string[];
  at: ISO;
  run_id: string;
  station: string;
  minutes: number;
}

// Scoreboard: reports/scoreboard_v2.json (+ lag_stress_v2.csv rows). Shape of the lag key is
// not pinned by the board, so the client normalises it (see api/client.ts).
export type Cell = string | number | null;
export interface ScoreTable {
  columns: string[];
  rows: Record<string, Cell>[];
}
export interface Scoreboard {
  meta: Record<string, unknown>;
  tables: Record<string, ScoreTable>;
  lag_stress: Record<string, Cell>[];
  /** Report file the server read (reports/scoreboard_current.json), when it says. */
  source_file?: string | null;
  /** Live days graded next morning against NTES (C38); null until any exist. */
  live?: LiveScore | null;
}

export interface LivePooled {
  n: number;
  mae_model: number | null;
  mae_cf: number | null;
  /** Model vs carry-forward MAE, percent; negative = model better. */
  vs_cf_pct: number | null;
  bias_model?: number | null;
  within5_model?: number | null;
  within5_cf?: number | null;
  /** Share of actual arrivals inside the 80% window (0..1). */
  coverage: number | null;
  n_window?: number | null;
}

export interface LiveScoreDay {
  service_date: string;
  status: string;
  n: number;
  mae_model: number | null;
  mae_cf: number | null;
  vs_cf_pct: number | null;
  coverage: number | null;
}

export interface LiveScore {
  days_scored: number;
  first_day: string | null;
  last_day: string | null;
  pooled: LivePooled | null;
  pooled_by_tier?: Record<string, Cell>[];
  pooled_by_horizon?: Record<string, Cell>[];
  days: LiveScoreDay[];
  note?: string | null;
  live_rule?: string | null;
}

export const BZA_CORRIDOR = ["NDD", "TDD", "EE", "BZA", "TEL", "BPP", "CLX", "OGL"];
export const ATTRIBUTION = "pjay-in/indian-railways-delays (NTES), CC BY 4.0";
export const EXPLAIN_NOTE =
  "Contributions explain the model's estimate; they are not confirmed causes. " +
  "A cause attributed to a named train needs an operations record.";


// ------------------------------------------------------------------ Phase 5: rider services
// From tle/rider/contract.py (docs/api-schemas.json).

export type ConnLabel = "comfortable" | "tight" | "at_risk" | "missed" | "unknown";

export interface ConnectionRequest {
  inbound_run_id: string;
  outbound_run_id: string;
  station: string;
  walk_min: number;
  at?: ISO | null;
}

export interface Backup {
  run_id: string;
  train_no: string;
  sched_dep: ISO;
  reaches: string[];
  note: string;
}

export interface ConnectionView {
  station: string;
  walk_min: number;
  inbound: StopForecast | null;
  outbound_dep_lo: ISO | null;
  outbound_dep_hi: ISO | null;
  outbound_sched_dep: ISO | null;
  margin_worst_min: number | null;
  margin_best_min: number | null;
  label: ConnLabel;
  basis: "margins" | "paired_history";
  paired_success_rate?: number | null;
  paired_n?: number | null;
  tier: Tier;
  backups: Backup[];
  explanation: string;
}

export type AlertKind = "eta_change" | "connection_risk" | "leave_by";

export interface SubscriptionRequest {
  run_id: string;
  station: string;
  kind: AlertKind;
  threshold_min: number;
  channel: "in_app" | "telegram";
  telegram_chat_id?: string | null;
  travel_to_station_min?: number | null;
  outbound_run_id?: string | null;
  walk_min?: number;
  session?: string | null;
}

export interface Subscription extends SubscriptionRequest {
  sub_id: string;
  created_at: ISO;
  expires_at: ISO;
  state: "idle" | "pending" | "cooldown" | "expired";
  last_sent_eta?: ISO | null;
}

export interface AlertEvent {
  alert_id: string;
  sub_id: string;
  at: ISO;
  kind: AlertKind;
  title: string;
  body: string;
  run_id: string;
  station: string;
  channel: string;
  delivered: boolean;
  unsubscribe_url: string;
}

export interface ChatMessage {
  role: "user" | "assistant";
  content: string;
}

export interface ChatRequest {
  messages: ChatMessage[];
  session?: string | null;
  at?: ISO | null;
}

export interface ToolCall {
  name: string;
  input: Record<string, unknown>;
  output_summary: string;
}

export interface ChatResponse {
  reply: string;
  tool_calls: ToolCall[];
  model: string;
  as_of: ISO;
}

export type CrowdKind = "stopped" | "moving_slowly" | "crowded" | "other";

export interface CrowdReportRequest {
  run_id: string;
  kind: CrowdKind;
  near_station: string;
  note?: string | null;
  reporter: string;
  at?: ISO | null;
}

export interface CrowdReport {
  report_id: string;
  run_id: string;
  kind: string;
  near_station: string;
  reported_at: ISO;
  status: "unverified" | "corroborated" | "rejected";
  reason?: string | null;
  n_reporters: number;
}

export interface HandoffRequest {
  run_id: string;
  station: string;
  kind: "cab" | "food";
  at?: ISO | null;
}

export interface HandoffView {
  kind: "cab" | "food";
  station: string;
  suggested_time: ISO;
  window: [ISO, ISO] | null;
  deep_link: string | null;
  simulated_webhook: Record<string, unknown> | null;
  simulated: boolean;
  note: string;
}

export const BACKUP_NOTE = "From the timetable; check seat availability with IRCTC/NTES.";
export const CROWD_TOOLTIP = "Passenger report, not official";

// ---------------------------------------------------------------- Phase 7: geo (card C30 / C31)
/** A station with coordinates (datameet stations.json, CC0, ~2016 vintage). */
export interface GeoStation {
  station: string;
  name?: string | null;
  lat: number;
  lon: number;
  source?: string;
}

/** A corridor run placed on the map (interpolated between its from/to stations). */
export interface GeoRun extends RunSummary {
  lat: number;
  lon: number;
  bearing_deg?: number | null;
}

export interface GeoTrack {
  type: "LineString";
  coordinates: [number, number][];
}

// ------------------------------------------------------------------ Phase 8: live mode
// From tle/live/contract.py (GET /api/v1/mode, POST /api/v1/live/fetch).

export type Mode = "live" | "replay";

export interface BudgetStatus {
  used_today: number;
  daily_budget: number;
  detail_used_today: number;
  remaining_month: number | null;
  exhausted: boolean;
  next_board_at: ISO | null;
}

export interface ModeInfo {
  mode: Mode;
  source: string;
  now: ISO;
  key_configured: boolean;
  budget: BudgetStatus | null;
  replay_url: string | null;
  calibration_note: string | null;
  /** Only on the replay app mounted at /replay/ next to a live app (TLE_ENGINE=live+lake): "/". */
  live_url?: string | null;
}

export type LiveFetchReason = "ok" | "cached" | "budget" | "no_key" | "not_found" | "not_running" | "error";

export interface LiveFetchResult {
  run_id: string | null;
  fetched: boolean;
  reason: LiveFetchReason;
}

/** Credit line for live data (RailRadar); history and scoring keep ATTRIBUTION (pjay-in / NTES). */
export const LIVE_ATTRIBUTION = "RailRadar (railradar.in)";
