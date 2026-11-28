import { describe, expect, it } from "vitest";
import { apiBase } from "./client";

describe("apiBase", () => {
  it("uses /api/v1 for the app at the root", () => {
    expect(apiBase("/")).toBe("/api/v1");
    expect(apiBase("/index.html")).toBe("/api/v1");
  });
  it("follows a mount such as /replay/ (TLE_ENGINE=live+lake)", () => {
    expect(apiBase("/replay/")).toBe("/replay/api/v1");
    expect(apiBase("/replay/index.html")).toBe("/replay/api/v1");
  });
});
