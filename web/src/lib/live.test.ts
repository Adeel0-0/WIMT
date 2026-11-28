import { describe, expect, it } from "vitest";
import { BUDGET_EXHAUSTED_TEXT, budgetText, clockAnnouncement, liveFetchMessage, nextAnnouncement, normaliseMode, resolveMode, sourceLabel } from "./live";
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
  it("keeps live_url for a replay app mounted next to live", () => {
    expect(normaliseMode({ mode: "replay", live_url: "/" }).live_url).toBe("/");
    expect(normaliseMode({ mode: "replay" }).live_url).toBeUndefined();
  });
  it("key_configured defaults to false", () => {
    expect(normaliseMode({ mode: "live" }).key_configured).toBe(false);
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
    expect(budgetText(b)).toBe("412 of 900 live calls used today.");
    expect(budgetText({ ...b, used_today: 900, exhausted: true })).toContain(BUDGET_EXHAUSTED_TEXT);
  });
  it("names RailRadar", () => {
    expect(sourceLabel("railradar_live")).toBe("RailRadar");
  });
});
