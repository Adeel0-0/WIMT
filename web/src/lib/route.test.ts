import { describe, expect, it } from "vitest";
import { routeOf } from "./route";

describe("routeOf", () => {
  it("keeps the old links working", () => {
    expect(routeOf("")).toBe("track");
    expect(routeOf("#/")).toBe("track");
    expect(routeOf("#/map")).toBe("map");
    expect(routeOf("#/connections")).toBe("connections");
    expect(routeOf("#/scoreboard")).toBe("scoreboard");
  });
  it("maps the new destinations and aliases", () => {
    expect(routeOf("#/line")).toBe("line");
    expect(routeOf("#/corridor")).toBe("line");
    expect(routeOf("#/hold")).toBe("hold");
    expect(routeOf("#/tools")).toBe("hold");
  });
  it("falls back to Track for anything unknown", () => {
    expect(routeOf("#/nope")).toBe("track");
    expect(routeOf("#main")).toBe("track");
  });
});
