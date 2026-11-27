// Chat helpers: turn API failures into calm rider-facing text, and tool calls into chips.
import { ApiError } from "../api/client";
import type { ToolCall } from "../types";

export const CHAT_OFF_DEFAULT = "the server needs ANTHROPIC_API_KEY";

export interface ChatProblem {
  /** true when the assistant is switched off on the server (503), not a transient failure. */
  off: boolean;
  text: string;
}

export function chatProblem(e: unknown): ChatProblem {
  if (e instanceof ApiError && e.status === 503) {
    const d = (e.detail ?? "").trim().replace(/\.$/, "");
    // The server names the missing key; say it the same calm way whatever the exact wording.
    const text = !d || /ANTHROPIC_API_KEY/.test(d) ? CHAT_OFF_DEFAULT : d.charAt(0).toLowerCase() + d.slice(1);
    return { off: true, text: `Chat is off: ${text}` };
  }
  const msg = e instanceof ApiError ? e.detail || e.message : e instanceof Error ? e.message : String(e);
  return { off: false, text: `The assistant did not answer (${msg}). Try again.` };
}

const str = (v: unknown) => (typeof v === "string" || typeof v === "number" ? String(v) : "");

/** Short label for a tool call chip. Prefers the server's summary. */
export function toolChip(t: ToolCall): string {
  if (t.output_summary) return t.output_summary;
  const train = str(t.input.train_no ?? t.input.run_id).split(":")[0];
  const st = str(t.input.station ?? t.input.code);
  return [t.name.replace(/_/g, " "), train, st && `at ${st}`].filter(Boolean).join(" ");
}
