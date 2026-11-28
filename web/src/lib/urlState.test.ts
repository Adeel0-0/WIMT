import { describe, expect, it } from "vitest";
import { dayRange, istInstant, istParts, parseUrlState, serialiseUrlState, startFromUrl } from "./urlState";

describe("parseUrlState", () => {
  it("reads the demo cue", () => {
    expect(parseUrlState("?day=2026-11-20&t=20:30&paused=1&speed=60&train=12712")).toEqual({
      day: "2026-11-20",
      t: "20:30",
      paused: true,
      speed: 60,
      train: "12712",
    });
  });
  it("ignores malformed values", () => {
    expect(parseUrlState("?day=2026-02-30&t=25:00&paused=maybe&speed=-3&train=12%3B71")).toEqual({});
    expect(parseUrlState("?speed=abc&t=9:05")).toEqual({ t: "09:05" });
    expect(parseUrlState("?paused=0")).toEqual({ paused: false });
    expect(parseUrlState("")).toEqual({});
  });
});

describe("serialiseUrlState", () => {
  it("round-trips and keeps unrelated params", () => {
    const s = { day: "2026-11-20", t: "20:30", paused: true, speed: 60, train: "12712" };
    const q = serialiseUrlState(s, "?mock&day=2026-11-14");
    expect(q).toBe("?mock=&day=2026-11-20&t=20%3A30&paused=1&speed=60&train=12712");
    expect(parseUrlState(q)).toEqual(s);
    expect(new URLSearchParams(q).has("mock")).toBe(true);
  });
  it("drops our keys when unset", () => {
    expect(serialiseUrlState({}, "?train=1&day=2026-11-20")).toBe("");
    expect(serialiseUrlState({ paused: false })).toBe("?paused=0");
  });
});

describe("IST helpers", () => {
  it("converts IST day + time to UTC and back", () => {
    expect(istInstant("2026-11-20", "20:30")).toBe("2026-11-20T15:00:00.000Z");
    expect(istInstant("2026-11-20", "02:00")).toBe("2026-11-19T20:30:00.000Z");
    expect(istParts("2026-11-19T20:30:00Z")).toEqual({ day: "2026-11-20", t: "02:00" });
  });
  it("lists replay days inclusive", () => {
    expect(dayRange("2026-11-14", "2026-11-16")).toEqual(["2026-11-14", "2026-11-15", "2026-11-16"]);
    expect(dayRange("bad", "2026-11-16")).toEqual([]);
  });
  it("picks the replay start from the URL inside the range only", () => {
    const fb = "2026-11-20T15:00:00Z";
    expect(startFromUrl({ day: "2026-11-18", t: "07:15" }, "2026-11-14", "2026-11-23", fb)).toBe("2026-11-18T01:45:00.000Z");
    expect(startFromUrl({ t: "21:00" }, "2026-11-14", "2026-11-23", fb)).toBe("2026-11-20T15:30:00.000Z");
    expect(startFromUrl({ day: "2026-12-01" }, "2026-11-14", "2026-11-23", fb)).toBe(fb);
    expect(startFromUrl({}, "2026-11-14", "2026-11-23", fb)).toBe(fb);
  });
});
