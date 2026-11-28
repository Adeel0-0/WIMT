import type { ComponentProps } from "react";
import type { ModeInfo } from "../types";
import { LiveBar } from "./LiveBar";
import { ReplayBar } from "./ReplayBar";

type ReplayProps = ComponentProps<typeof ReplayBar>;

/** LIVE status strip when the server is live, otherwise the unchanged replay bar. */
export function SessionBar(props: ReplayProps & { mode: ModeInfo; skewMs: number; nowMs?: number }) {
  const { mode, skewMs, nowMs, ...replay } = props;
  if (mode.mode === "live") return <LiveBar mode={mode} skewMs={skewMs} conn={replay.conn} mock={replay.mock} nowMs={nowMs} />;
  return <ReplayBar {...replay} liveUrl={mode.live_url ?? null} />;
}
