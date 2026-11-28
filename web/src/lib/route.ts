// Hash routes. The old `#/` (corridor), `#/map`, `#/connections` and `#/scoreboard` links keep
// working: `#/` now opens Track (which still opens a `?train=` deep link), the corridor line moved
// to `#/line` (alias `#/corridor`), and the hold simulator to `#/hold` (alias `#/tools`).

export type Route = "track" | "line" | "map" | "connections" | "hold" | "scoreboard";

export function routeOf(hash: string): Route {
  const h = hash.replace(/^#\/?/, "").split(/[/?]/)[0].toLowerCase();
  switch (h) {
    case "scoreboard":
      return "scoreboard";
    case "connections":
      return "connections";
    case "map":
      return "map";
    case "line":
    case "corridor":
      return "line";
    case "hold":
    case "tools":
      return "hold";
    default:
      return "track";
  }
}
