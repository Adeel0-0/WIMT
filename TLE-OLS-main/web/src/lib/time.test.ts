import { describe, expect, it } from "vitest";
import { addMin, dayOffset, diffMin, formatAgo, formatDelay, formatIST, istDate, istDayStart, signedMin } from "./time";

describe("formatIST", () => {
  it("renders UTC instants in IST (UTC+05:30)", () => {
    expect(formatIST("2026-11-20T02:30:00Z")).toBe("08:00");
    expect(formatIST("2026-11-20T18:29:00Z")).toBe("23:59");
  });
  it("adds a day marker when the IST date differs from the service date", () => {
    expect(formatIST("2026-11-20T18:50:00Z", "2026-11-20")).toBe("00:20 +1");
    expect(formatIST("2026-11-20T10:00:00Z", "2026-11-20")).toBe("15:30");
    expect(formatIST("2026-11-19T18:00:00Z", "2026-11-20")).toBe("23:30 −1");
  });
  it("handles missing and bad values", () => {
    expect(formatIST(null)).toBe("—");
    expect(formatIST("not a date")).toBe("—");
  });
});

describe("IST day helpers", () => {
  it("istDate rolls over at 18:30 UTC", () => {
    expect(istDate("2026-11-20T18:29:59Z")).toBe("2026-11-20");
    expect(istDate("2026-11-20T18:30:00Z")).toBe("2026-11-21");
  });
  it("dayOffset counts whole IST days", () => {
    expect(dayOffset("2026-11-22T00:00:00Z", "2026-11-20")).toBe(2);
  });
  it("istDayStart is midnight IST", () => {
    expect(istDayStart("2026-11-20T02:30:00Z")).toBe("2026-11-19T18:30:00.000Z");
  });
});

describe("durations and delays", () => {
  it("diffMin / addMin", () => {
    expect(diffMin("2026-11-20T02:30:00Z", "2026-11-20T02:00:00Z")).toBe(30);
    expect(addMin("2026-11-20T02:30:00Z", 15)).toBe("2026-11-20T02:45:00.000Z");
  });
  it("formatAgo", () => {
    expect(formatAgo(0.3)).toBe("just now");
    expect(formatAgo(23)).toBe("23 min ago");
    expect(formatAgo(65)).toBe("1 h 05 min ago");
  });
  it("formatDelay", () => {
    expect(formatDelay(12.4)).toBe("12 min late");
    expect(formatDelay(-3)).toBe("3 min early");
    expect(formatDelay(0.2)).toBe("on time");
    expect(formatDelay(null)).toBe("delay unknown");
  });
  it("signedMin", () => {
    expect(signedMin(5)).toBe("+5");
    expect(signedMin(-2)).toBe("−2");
    expect(signedMin(0)).toBe("0");
  });
});
