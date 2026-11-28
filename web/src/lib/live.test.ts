import { describe, expect, it } from "vitest";
import { BUDGET_EXHAUSTED_TEXT, budgetPauseText, budgetText, clockAnnouncement, goLiveHref, liveFetchMessage, liveHomeHref, nextAnnouncement, normaliseMode, replayHref, replayMode, resolveMode, sourceLabel } from "./live";
import type { LiveFetchReason } from "../types";

describe("liveFetchMessage", () => {
  const msg = (reason: LiveFetchReason, run_id: string | null = null) => liveFetchMessage({ reason, run_id }, "12712");
  it("opens silently for cached and ok runs", () => {
    expect(msg("cached", "12712:2026-11-28")).toBeNull();
    expect(msg("ok", "12712:2026-11-28")).toBeNull();
  });
  it("maps every other reason to a plain message", () => {
    expect(msg("budget")).toBe("Live lookups are used up for today.");
    expect(msg("not_running")).toBe("Train 12712 doesn't run today.");
    expect(msg("not_found")).toBe("No train 12712.");
    expect(msg("no_key")).toContain("Add a RailRadar API key on the server.");
    expect(msg("error")).toMatch(/^Could not get live data for 12712/);
  });
  it("treats ok/cached without a run id as not found", () => {
    expect(msg("ok")).toBe("No train 12712.");
    expect(msg("cached")).toBe("No train 12712.");
  });
  it("never says replay", () => {
    for (const r of ["budget", "not_running", "not_found", "no_key", "error"] as LiveFetchReason[]) expect(msg(r)).not.toMatch(/replay/i);
  });
});

describe("mode fallback", () => {
  it("assumes replay when /mode is missing (older server) or fails", async () => {
    const m = await resolveMode(() => Promise.reject(new Error("404 Not Found")));
    expect(m.mode).toBe("replay");
    expect(m.budget).toBeNull();
  });
  it("assumes replay for unknown or malformed answers", async () => {
    expect((await resolveMode(() => Promise.resolve({ detail: "Not Found" }))).mode).toBe("replay");
    expect((await resolveMode(() => Promise.resolve(null))).mode).toBe("replay");
    expect((await resolveMode(() => Promise.resolve({ mode: "LIVE!" }))).mode).toBe("replay");
  });
  it("keeps a live answer and its fields", async () => {
    const m = await resolveMode(() =>
      Promise.resolve({
        mode: "live",
        source: "railradar_live",
        now: "2026-11-28T08:00:00Z",
        key_configured: true,
        budget: { used_today: 10, daily_budget: 900, detail_used_today: 2, remaining_month: 100, exhausted: false, next_board_at: null },
        replay_url: "/replay",
        calibration_note: "note",
      }),
    );
    expect(m.mode).toBe("live");
    expect(m.key_configured).toBe(true);
    expect(m.replay_url).toBe("/replay");
    expect(m.budget?.daily_budget).toBe(900);
  });
  it("key_configured defaults to false", () => {
    expect(normaliseMode({ mode: "live" }).key_configured).toBe(false);
  });

  it("keeps the configured Live URL in replay mode", () => {
    expect(normaliseMode({ mode: "replay", live_url: "/live/" }).live_url).toBe("/live/");
    expect(normaliseMode({ mode: "replay" }).live_url).toBeNull();
  });
});

describe("Go live link", () => {
  const replay = new URL("http://localhost:8000/?day=2026-11-21&t=04%3A21&paused=1&speed=300&train=12712#/line");

  it("takes only the selected train to the local Live server", () => {
    expect(goLiveHref(null, replay, "12712", false)).toBe("http://localhost:8011/?train=12712");
    expect(goLiveHref(null, replay, undefined, false)).toBe("http://localhost:8011/");
  });

  it("prefers the configured URL and keeps its unrelated parameters", () => {
    const hosted = new URL("https://wimt.example/replay/");
    expect(goLiveHref("/live/?board=BZA&t=18%3A30", hosted, "12712", false)).toBe(
      "https://wimt.example/live/?board=BZA&train=12712",
    );
  });

  it("keeps sample mode within the sample app", () => {
    expect(goLiveHref("https://live.example", replay, "12712", true)).toBe("http://localhost:8000/?mock=live&train=12712");
  });

  it("omits the link if no supported destination is available", () => {
    const hosted = new URL("https://wimt.example/replay/");
    expect(goLiveHref(null, hosted, "12712", false)).toBeUndefined();
    expect(goLiveHref("javascript:void(0)", hosted, "12712", false)).toBeUndefined();
    expect(goLiveHref(null, new URL("http://127.0.0.1:8011/"), undefined, false)).toBeUndefined();
  });
});

describe("Live home", () => {
  const home = "http://localhost:8000/";

  it("opens Live for the ordinary home and train-only links", () => {
    expect(liveHomeHref(replayMode(), new URL(home), false)).toBe("http://localhost:8011/");
    expect(liveHomeHref(replayMode(), new URL(home + "?train=12712"), false)).toBe("http://localhost:8011/?train=12712");
  });

  it("leaves explicit replay, saved clocks, other pages and samples in place", () => {
    for (const suffix of ["?replay=1", "?day=2026-11-21&t=04%3A21&paused=1&train=12712", "#/scoreboard"]) {
      expect(liveHomeHref(replayMode(), new URL(home + suffix), false)).toBeUndefined();
    }
    expect(liveHomeHref(replayMode(), new URL(home), true)).toBeUndefined();
    expect(liveHomeHref(normaliseMode({ mode: "live" }), new URL(home), false)).toBeUndefined();
  });

  it("marks the replay destination without dropping its query or route", () => {
    expect(replayHref(home)).toBe(home + "?replay=1");
    expect(replayHref("?mock=1#/line")).toBe("?mock=1&replay=1#/line");
  });
});

describe("live clock announcement", () => {
  it("is HH:MM IST, without seconds", () => {
    expect(clockAnnouncement("2026-11-28T08:35:42Z")).toBe("14:05 IST");
  });
  it("changes only when the minute changes", () => {
    const start = Date.parse("2026-11-28T08:34:30Z");
    let prev: string | null = null;
    let changes = 0;
    for (let s = 0; s < 150; s++) {
      const next = nextAnnouncement(prev, new Date(start + s * 1000).toISOString());
      if (next !== prev) changes++;
      prev = next;
    }
    // first value at 14:04:30, then 14:05:00 and 14:06:00 -> three distinct texts in 150 s
    expect(changes).toBe(3);
  });
});

describe("budget + source text", () => {
  it("shows calls used and the paused state", () => {
    const b = { used_today: 412, daily_budget: 900, detail_used_today: 57, remaining_month: null, exhausted: false, next_board_at: null };
    expect(budgetText(b)).toBe("412 of 900 WIMT calls used today.");
    expect(budgetText({ ...b, remaining_month: 95 })).toContain("95 calls left this billing period");
    expect(budgetPauseText({ ...b, used_today: 900, exhausted: true })).toContain(BUDGET_EXHAUSTED_TEXT);
    expect(budgetPauseText({ ...b, exhausted: true, remaining_month: 0 })).toContain("billing-period allowance");
  });
  it("names RailRadar", () => {
    expect(sourceLabel("railradar_live")).toBe("RailRadar");
  });
});
