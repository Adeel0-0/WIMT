// Which flavour of the mock server we are imitating (card C37). Read once at load:
//   VITE_MOCK_MODE=live | live-nokey | live-exhausted   (or ?mock=live etc. in the URL)
// Anything else (or nothing) = the classic replay mock.
export type MockVariant = "replay" | "live" | "live-nokey" | "live-exhausted";

function read(): MockVariant {
  let v = "";
  try {
    v = String(import.meta.env?.VITE_MOCK_MODE ?? "");
  } catch {
    /* no import.meta.env */
  }
  if (typeof location !== "undefined") {
    const q = new URLSearchParams(location.search).get("mock");
    // ?mock=live… picks a live variant; any other ?mock value means the replay mock (the "Replay a past day" link)
    if (q !== null) v = q.startsWith("live") ? q : "replay";
  }
  return v === "live" || v === "live-nokey" || v === "live-exhausted" ? v : "replay";
}

export const MOCK_VARIANT: MockVariant = read();
export const MOCK_LIVE = MOCK_VARIANT !== "replay";
