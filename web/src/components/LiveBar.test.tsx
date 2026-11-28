import { describe, expect, it } from "vitest";
import { renderToStaticMarkup } from "react-dom/server";
import type { ModeInfo } from "../types";
import { replayMode } from "../lib/live";
import { ModeContext, modeCtx } from "../mode";
import { Footer } from "../App";
import { LiveClock } from "./LiveBar";
import { SessionBar } from "./SessionBar";

const NOW = Date.parse("2026-11-28T08:35:12Z"); // 14:05:12 IST

const live: ModeInfo = {
  mode: "live",
  source: "railradar_live",
  now: new Date(NOW).toISOString(),
  key_configured: true,
  budget: { used_today: 412, daily_budget: 900, detail_used_today: 57, remaining_month: 20000, exhausted: false, next_board_at: null },
  replay_url: "/replay",
  calibration_note: "Live calibration in progress.",
};

const bar = (mode: ModeInfo) =>
  renderToStaticMarkup(
    <SessionBar
      mode={mode}
      skewMs={0}
      nowMs={NOW}
      at={new Date(NOW).toISOString()}
      paused={false}
      speed={60}
      conn="open"
      mock={false}
      onPaused={() => undefined}
      onSpeed={() => undefined}
      onSeek={() => undefined}
      days={["2026-11-27", "2026-11-28"]}
    />,
  );

describe("live header", () => {
  it("shows LIVE, today's date and the IST clock, and nothing else when all is well", () => {
    const html = bar(live);
    expect(html).toContain("Live</span>");
    expect(html).toContain("Sat 28 Nov");
    expect(html).toContain("14:05:12");
    expect(html).toContain('href="/replay"');
    expect(html).toContain("Past days");
    expect(html).not.toContain("live calls used");
    expect(html).not.toContain("Reconnecting");
  });
  it("hides speed, pause, day picker and the time slider", () => {
    const html = bar(live);
    expect(html).not.toContain('type="range"');
    expect(html).not.toContain("Speed");
    expect(html).not.toMatch(/Pause|Play replay/);
    expect(html).not.toContain("Replay day");
    expect(html).not.toContain("Replay</span>");
  });
  it("replay mode shows its controls in one row", () => {
    const html = bar(replayMode());
    expect(html).toContain('aria-label="Day"');
    expect(html).toContain('type="range"');
    expect(html).toContain("Speed");
    expect(html).toContain("Pause");
    expect(html).not.toContain("Past days");
    expect(html).not.toContain('href="/"');
  });
  it("replay mounted next to a live app links back to it", () => {
    const html = bar({ ...replayMode(), live_url: "/" });
    expect(html).toContain('href="/"');
    expect(html).toContain(">Live</a>");
  });
  it("explains a missing key plainly", () => {
    const html = bar({ ...live, key_configured: false, budget: null });
    expect(html).toContain("Live data is not connected yet. Add a RailRadar API key on the server.");
  });
  it("says when the daily limit is reached", () => {
    const html = bar({ ...live, budget: { ...live.budget!, used_today: 900, exhausted: true } });
    expect(html).toContain("Live data paused: daily limit reached");
  });
  it("omits the replay link when /mode gives no replay_url", () => {
    expect(bar({ ...live, replay_url: null })).not.toContain("Past days");
  });
});

describe("live clock accessibility", () => {
  const announce = (ms: number) => {
    const html = renderToStaticMarkup(<LiveClock skewMs={0} nowMs={ms} />);
    const m = /aria-live="polite"[^>]*>([^<]*)</.exec(html);
    return { html, text: m?.[1] ?? null };
  };
  it("the polite region holds HH:MM only; seconds are hidden from screen readers", () => {
    const { html, text } = announce(NOW);
    expect(text).toBe("14:05 IST");
    expect(html).toMatch(/<time[^>]*aria-hidden="true"[^>]*>14:05:12<\/time>/);
  });
  it("announces on minute change only", () => {
    expect(announce(NOW).text).toBe(announce(NOW + 40_000).text); // 14:05:52
    expect(announce(NOW + 48_000).text).toBe("14:06 IST"); // 14:06:00
  });
});

describe("footer credit", () => {
  const foot = (m: ModeInfo) =>
    renderToStaticMarkup(
      <ModeContext.Provider value={modeCtx(m)}>
        <Footer />
      </ModeContext.Provider>,
    );
  it("names RailRadar for live data and keeps pjay-in / NTES for history", () => {
    const html = foot(live);
    expect(html).toContain("RailRadar");
    expect(html).toContain("pjay-in/indian-railways-delays (NTES)");
    expect(html).not.toMatch(/replay/i);
  });
  it("replay footer credits pjay-in / NTES", () => {
    const html = foot(replayMode());
    expect(html).toContain("Data: pjay-in/indian-railways-delays (NTES), CC BY 4.0.");
    expect(html).not.toContain("RailRadar");
  });
});
