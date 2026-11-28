import { useApi, useLoad } from "../hooks";
import type { Cell, LiveScore, Scoreboard, ScoreTable } from "../types";
import { ATTRIBUTION } from "../types";
import { useMode } from "../mode";
import { ErrorNote } from "../components/bits";

const BASE_TEXT: Record<string, string> = {
  schedule: "Timetable only",
  carry_forward: "Carry the current delay forward",
  hist_recovery: "Usual recovery on this stretch",
};

/** Method labels; the model's name comes from the scoreboard's meta.champion (fallback: meta.models.lgbm_q). */
export function modelText(meta: Record<string, unknown>): Record<string, string> {
  const models = (meta.models ?? {}) as Record<string, unknown>;
  const champ = typeof meta.champion === "string" ? meta.champion : typeof models.lgbm_q === "string" ? models.lgbm_q : null;
  return { ...BASE_TEXT, lgbm_q: champ ? `Model (LightGBM, ${champ})` : "Model (LightGBM)" };
}

const rangeFmt = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", day: "numeric", month: "short" });
const rangeFmtY = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", day: "numeric", month: "short", year: "numeric" });
const okDay = (d: unknown): d is string => typeof d === "string" && /^\d{4}-\d{2}-\d{2}$/.test(d);

/** "18–24 Nov 2026" from meta.split_dates.test, or null when the report does not say. */
export function testRange(meta: Record<string, unknown>): string | null {
  const split = (meta.split_dates ?? {}) as Record<string, unknown>;
  const t = split.test;
  if (!Array.isArray(t) || !okDay(t[0]) || !okDay(t[t.length - 1])) return null;
  const a = new Date(t[0] + "T00:00:00Z");
  const b = new Date(t[t.length - 1] + "T00:00:00Z");
  if (t[0] === t[t.length - 1]) return rangeFmtY.format(a);
  const sameMonth = a.getUTCMonth() === b.getUTCMonth() && a.getUTCFullYear() === b.getUTCFullYear();
  return sameMonth ? `${a.getUTCDate()}\u2013${rangeFmtY.format(b)}` : `${rangeFmt.format(a)} \u2013 ${rangeFmtY.format(b)}`;
}

const signedPct = (v: number | null | undefined) => (typeof v === "number" ? `${v > 0 ? "+" : ""}${v.toFixed(1)}%` : "—");

/** Live days graded the next morning against NTES (C38). */
export function LiveScoreCard({ live }: { live: LiveScore | null | undefined }) {
  const none = !live || !live.days_scored;
  const p = live?.pooled ?? null;
  return (
    <section className="sb-section sb-live" aria-labelledby="sb-live-h">
      <h2 id="sb-live-h">Live days (graded next day against NTES)</h2>
      {none ? (
        <p className="sb-caption">No live days graded yet. Each morning, yesterday&apos;s live ETAs are checked against the NTES times.</p>
      ) : (
        <>
          <p className="sb-caption">
            {live!.days_scored} {live!.days_scored === 1 ? "day" : "days"} graded
            {live!.first_day && live!.last_day ? `, ${live!.first_day} to ${live!.last_day}` : ""}. Change is model minus carry-forward;
            negative means the model is better.{live!.note ? ` ${live!.note}` : ""}
          </p>
          {p && (
            <dl className="sb-live-pooled">
              <div>
                <dt>Model mean error</dt>
                <dd className="num">{num(p.mae_model)} min</dd>
              </div>
              <div>
                <dt>Carry-forward mean error</dt>
                <dd className="num">{num(p.mae_cf)} min</dd>
              </div>
              <div>
                <dt>Change</dt>
                <dd className="num">{signedPct(p.vs_cf_pct)}</dd>
              </div>
              <div>
                <dt>Window contains actual</dt>
                <dd className="num">{pct(p.coverage)}</dd>
              </div>
              <div>
                <dt>Arrivals graded</dt>
                <dd className="num">{int(p.n)}</dd>
              </div>
            </dl>
          )}
          {live!.days.length > 0 && (
            <div className="table-wrap">
              <table className="board sb-table">
                <thead>
                  <tr>
                    <th scope="col">Day</th>
                    <th scope="col">Status</th>
                    <th scope="col">Arrivals</th>
                    <th scope="col">Model error</th>
                    <th scope="col">Carry-forward</th>
                    <th scope="col">Change</th>
                    <th scope="col">Inside window</th>
                  </tr>
                </thead>
                <tbody>
                  {live!.days.map((d) => (
                    <tr key={d.service_date}>
                      <th scope="row">{d.service_date}</th>
                      <td>{d.status}</td>
                      <td className="num">{int(d.n)}</td>
                      <td className="num">{num(d.mae_model)}</td>
                      <td className="num">{num(d.mae_cf)}</td>
                      <td className="num">{signedPct(d.vs_cf_pct)}</td>
                      <td className="num">{pct(d.coverage)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {live!.live_rule && <p className="muted small">{live!.live_rule}</p>}
        </>
      )}
    </section>
  );
}

const num = (v: Cell, d = 1) => (typeof v === "number" ? v.toFixed(d) : v ?? "—");
const pct = (v: Cell) => (typeof v === "number" ? `${(v * 100).toFixed(1)}%` : v ?? "—");
const int = (v: Cell) => (typeof v === "number" ? Math.round(v).toLocaleString("en-IN") : v ?? "—");

function findTable(sb: Scoreboard, prefix: string): ScoreTable | null {
  const key = Object.keys(sb.tables).find((k) => k.toLowerCase().startsWith(prefix.toLowerCase()));
  return key ? sb.tables[key] : null;
}

function MaeBar({ value, max }: { value: number; max: number }) {
  return (
    <span className="maebar" aria-hidden="true">
      <span style={{ width: `${Math.min(100, (value / max) * 100)}%` }} />
    </span>
  );
}

function Section({ title, caption, children }: { title: string; caption: string; children: React.ReactNode }) {
  return (
    <section className="sb-section">
      <h2>{title}</h2>
      <p className="sb-caption">{caption}</p>
      <div className="table-wrap">{children}</div>
    </section>
  );
}

export function ScoreboardView() {
  const api = useApi();
  const { live } = useMode();
  const sb = useLoad(() => api.scoreboard(), [api]);
  if (sb.error) return <ErrorNote error={`Could not load the scoreboard: ${sb.error}`} />;
  if (!sb.data) return <p className="muted">Loading scoreboard…</p>;
  const data = sb.data;
  const MODEL_TEXT = modelText(data.meta);
  const range = testRange(data.meta);
  const overall = findTable(data, "Overall");
  const horizon = findTable(data, "By horizon (test)");
  const paired = findTable(data, "LightGBM vs carry-forward");
  const fresh = findTable(data, "By evidence freshness");
  const cov = findTable(data, "Window coverage by freshness");
  const lag = data.lag_stress;

  const maxMae = overall ? Math.max(...overall.rows.map((r) => Number(r.mae) || 0)) : 1;
  const buckets = horizon ? [...new Set(horizon.rows.map((r) => String(r.horizon_bucket)))] : [];
  const models = horizon ? [...new Set(horizon.rows.map((r) => String(r.model)))] : [];
  const hcell = (m: string, b: string, k: string) => horizon?.rows.find((r) => r.model === m && r.horizon_bucket === b)?.[k] ?? null;

  return (
    <div className="scoreboard">
      <header className="sb-head">
        <h1>How good are the ETAs?</h1>
        <p>
          Scored on held-out test days {range ? `(${range}) ` : ""}the model never saw. Errors are minutes between the predicted and the reported arrival delay. Lower
          is better. Data: {ATTRIBUTION}.
          {live && " These scores are from past days; today's live ETAs are scored the next morning against NTES times."}
        </p>
      </header>

      <LiveScoreCard live={data.live} />

      {overall && (
        <Section
          title="Model vs carrying the current delay forward"
          caption="Every method predicts the same arrivals. Carry-forward assumes a train keeps its current delay; the model learns how delays usually grow or recover. The 80% window should contain the actual arrival about 80% of the time."
        >
          <table className="board sb-table">
            <thead>
              <tr>
                <th scope="col">Method</th>
                <th scope="col">Mean error, min</th>
                <th scope="col">Median</th>
                <th scope="col">90th pct</th>
                <th scope="col">Within 5 min</th>
                <th scope="col">Window contains actual</th>
                <th scope="col">Window width</th>
              </tr>
            </thead>
            <tbody>
              {overall.rows.map((r) => (
                <tr key={String(r.model)} className={r.model === "lgbm_q" ? "is-model" : ""}>
                  <th scope="row">{MODEL_TEXT[String(r.model)] ?? r.model}</th>
                  <td className="num">
                    <MaeBar value={Number(r.mae)} max={maxMae} />
                    {num(r.mae)}
                  </td>
                  <td className="num">{num(r.median_ae)}</td>
                  <td className="num">{num(r.p90_ae)}</td>
                  <td className="num">{pct(r.within5)}</td>
                  <td className="num">{r.width_median === 0 ? "no window" : pct(r.coverage)}</td>
                  <td className="num">{r.width_median === 0 ? "—" : `${num(r.width_median)} min`}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}

      {horizon && (
        <Section
          title="By how far ahead the stop is"
          caption="Mean error in minutes, by minutes until the scheduled arrival. Forecasting further ahead is harder for every method."
        >
          <table className="board sb-table">
            <thead>
              <tr>
                <th scope="col">Method</th>
                {buckets.map((b) => (
                  <th key={b} scope="col">
                    {b} min
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {models.map((m) => (
                <tr key={m} className={m === "lgbm_q" ? "is-model" : ""}>
                  <th scope="row">{MODEL_TEXT[m] ?? m}</th>
                  {buckets.map((b) => (
                    <td key={b} className="num">
                      {num(hcell(m, b, "mae"))}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}

      {paired && (
        <Section
          title="Is the improvement real?"
          caption="Same rows, model minus carry-forward. Negative means the model is better. The 95% range comes from resampling whole days."
        >
          <table className="board sb-table">
            <thead>
              <tr>
                <th scope="col">Minutes ahead</th>
                <th scope="col">Carry-forward</th>
                <th scope="col">Model</th>
                <th scope="col">Change</th>
                <th scope="col">95% range</th>
              </tr>
            </thead>
            <tbody>
              {paired.rows.map((r) => (
                <tr key={String(r.horizon_bucket)}>
                  <th scope="row">{r.horizon_bucket}</th>
                  <td className="num">{num(r.mae_base)}</td>
                  <td className="num">{num(r.mae_model)}</td>
                  <td className="num">{typeof r.pct === "number" ? `${r.pct.toFixed(1)}%` : "—"}</td>
                  <td className="num">
                    {num(r.ci_lo, 2)} to {num(r.ci_hi, 2)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}

      {(cov || fresh) && (
        <Section
          title="Coverage by how fresh the last report is"
          caption="Share of actual arrivals inside the 80% window, split by the age of the last report. The window widens as reports get older so the share stays near 80%."
        >
          <table className="board sb-table">
            <thead>
              <tr>
                <th scope="col">Freshness</th>
                <th scope="col">Minutes ahead</th>
                <th scope="col">Forecasts</th>
                <th scope="col">Inside window</th>
                <th scope="col">Window width</th>
              </tr>
            </thead>
            <tbody>
              {(cov?.rows ?? []).map((r, i) => (
                <tr key={i}>
                  <th scope="row">{r.freshness}</th>
                  <td>{r.horizon_bucket}</td>
                  <td className="num">{int(r.n)}</td>
                  <td className="num">{pct(r.empirical)}</td>
                  <td className="num">{num(r.width_median)} min</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}

      {lag.length > 0 && (
        <Section
          title="Evidence-age stress test"
          caption="We pretended the latest reports were older than they were. Even with 30-minute-old evidence the model stays about a third better than carry-forward and the window still holds near 80%."
        >
          <table className="board sb-table">
            <thead>
              <tr>
                <th scope="col">Evidence age</th>
                <th scope="col">Carry-forward error</th>
                <th scope="col">Model error</th>
                <th scope="col">Improvement</th>
                <th scope="col">Inside window</th>
                <th scope="col">Window width</th>
              </tr>
            </thead>
            <tbody>
              {lag.map((r) => (
                <tr key={String(r.evidence_age_min)}>
                  <th scope="row">{num(r.evidence_age_min, 0)} min</th>
                  <td className="num">{num(r.mae_carry_forward)}</td>
                  <td className="num">{num(r.mae_lgbm_q)}</td>
                  <td className="num">{typeof r.improvement_pct === "number" ? `${(-r.improvement_pct).toFixed(1)}% better` : "—"}</td>
                  <td className="num">{pct(r.coverage_lgbm_q)}</td>
                  <td className="num">{num(r.width_median)} min</td>
                </tr>
              ))}
            </tbody>
          </table>
        </Section>
      )}
    </div>
  );
}
