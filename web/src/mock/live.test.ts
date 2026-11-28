import { describe, expect, it } from "vitest";
import { mockLiveFetch, mockMode, mockNotYetInLake, resetMockLive } from "./live";
import { TRAINS } from "./engine";
import { resolveMode } from "../lib/live";

describe("mock /mode", () => {
  it("replay variant behaves like an older server (no /mode) -> replay", async () => {
    resetMockLive("replay");
    expect(() => mockMode()).toThrow();
    expect((await resolveMode(async () => mockMode())).mode).toBe("replay");
  });
  it("live variants", () => {
    resetMockLive("live");
    expect(mockMode()).toMatchObject({ mode: "live", key_configured: true });
    resetMockLive("live-nokey");
    expect(mockMode()).toMatchObject({ mode: "live", key_configured: false, budget: null });
    resetMockLive("live-exhausted");
    expect(mockMode().budget?.exhausted).toBe(true);
  });
});

describe("mock /live/fetch", () => {
  it("brings a not-yet-known train into the lake once", () => {
    resetMockLive("live");
    const hidden = TRAINS[3].train_no;
    expect(mockNotYetInLake(hidden)).toBe(true);
    expect(mockLiveFetch(hidden)).toMatchObject({ reason: "ok", fetched: true });
    expect(mockNotYetInLake(hidden)).toBe(false);
    expect(mockLiveFetch(hidden)).toMatchObject({ reason: "cached", fetched: false });
  });
  it("covers the other reasons", () => {
    resetMockLive("live");
    expect(mockLiveFetch("11111").reason).toBe("not_running");
    expect(mockLiveFetch("22222").reason).toBe("budget");
    expect(mockLiveFetch("33333").reason).toBe("error");
    expect(mockLiveFetch("99999").reason).toBe("not_found");
    resetMockLive("live-nokey");
    expect(mockLiveFetch(TRAINS[3].train_no).reason).toBe("no_key");
    resetMockLive("live-exhausted");
    expect(mockLiveFetch(TRAINS[3].train_no).reason).toBe("budget");
  });
});
