// Server mode (live | replay) shared by every view. Defaults to replay so components rendered
// without a provider (tests, older servers) keep their replay wording.
import { createContext, useContext } from "react";
import type { ModeInfo } from "./types";
import { replayMode } from "./lib/live";

export interface ModeCtx {
  info: ModeInfo;
  live: boolean;
}

const DEFAULT: ModeCtx = { info: replayMode("1970-01-01T00:00:00Z"), live: false };

export const ModeContext = createContext<ModeCtx>(DEFAULT);

export function useMode(): ModeCtx {
  return useContext(ModeContext);
}

export function modeCtx(info: ModeInfo): ModeCtx {
  return { info, live: info.mode === "live" };
}
