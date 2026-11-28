import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import { LiveScoreCard, modelText, testRange } from "./ScoreboardView";
import { normaliseScoreboard } from "../api/client";
import type { LiveScore } from "../types";

const META = {
  champion: "lgbm_q_r20261127",
  models: { lgbm_q: "lgbm_q_r20261127" },
  split_dates: { train: ["2026-10-08", "2026-11-08"], test: ["2026-11-18", "2026-11-24"] },
};

describe("scoreboard labels from meta", () => {
  it("names the champion model", () => {
    expect(modelText(META).lgbm_q).toBe("Model (LightGBM, lgbm_q_r20261127)");
    expect(modelText({}).lgbm_q).toBe("Model (LightGBM)");
    expect(modelText({ models: { lgbm_q: "lgbm_q_v2" } }).lgbm_q).toBe("Model (LightGBM, lgbm_q_v2)");
  });
  it("shows the test date range", () => {
    expect(testRange(META)).toBe("18–24 Nov 2026");
    expect(testRange({ split_dates: { test: ["2026-10-28", "2026-11-03"] } })).toBe("28 Oct – 3 Nov 2026");
    expect(testRange({})).toBeNull();
  });
});

describe("live days card", () => {
  it("says no live days yet when live is null or empty", () => {
    expect(renderToStaticMarkup(<LiveScoreCard live={null} />)).toContain("No live days graded yet");
    const empty: LiveScore = { days_scored: 0, first_day: null, last_day: null, pooled: null, days: [] };
    expect(renderToStaticMarkup(<LiveScoreCard live={empty} />)).toContain("No live days graded yet");
  });
  it("shows pooled model vs carry-forward and per-day rows", () => {
    const live: LiveScore = {
      days_scored: 2,
      first_day: "2026-11-28",
      last_day: "2026-11-29",
      pooled: { n: 1200, mae_model: 6.2, mae_cf: 8.4, vs_cf_pct: -26.2, coverage: 0.79 },
      days: [
        { service_date: "2026-11-28", status: "scored", n: 600, mae_model: 6.0, mae_cf: 8.1, vs_cf_pct: -25.9, coverage: 0.8 },
        { service_date: "2026-11-29", status: "scored", n: 600, mae_model: 6.4, mae_cf: 8.7, vs_cf_pct: -26.4, coverage: 0.78 },
      ],
    };
    const html = renderToStaticMarkup(<LiveScoreCard live={live} />);
    expect(html).toContain("Live days (graded next day against NTES)");
    expect(html).toContain("6.2 min");
    expect(html).toContain("8.4 min");
    expect(html).toContain("-26.2%");
    expect(html).toContain("79.0%");
    expect(html).toContain("2026-11-29");
    expect(html).not.toContain("No live days graded yet");
  });
  it("normaliseScoreboard keeps live and source_file", () => {
    const sb = normaliseScoreboard({ meta: META, tables: {}, source_file: "reports/scoreboard_current.json", live: null });
    expect(sb.source_file).toBe("reports/scoreboard_current.json");
    expect(sb.live).toBeNull();
    expect(normaliseScoreboard({ tables: {}, live: { days_scored: 1, days: [] } }).live?.days_scored).toBe(1);
  });
});
