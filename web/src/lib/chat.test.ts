import { afterEach, describe, expect, it, vi } from "vitest";
import { ApiError, httpApi } from "../api/client";
import { chatProblem, toolChip } from "./chat";

afterEach(() => vi.unstubAllGlobals());

describe("chat 503 handling", () => {
  it("a 503 from POST /chat becomes a calm 'Chat is off' message with the server's reason", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify({ detail: "Chat needs ANTHROPIC_API_KEY on the server." }), { status: 503 })),
    );
    let err: unknown;
    try {
      await httpApi.chat({ messages: [{ role: "user", content: "When does 12712 reach BZA?" }], session: "s1" });
    } catch (e) {
      err = e;
    }
    expect(err).toBeInstanceOf(ApiError);
    expect((err as ApiError).status).toBe(503);
    expect((err as ApiError).detail).toBe("Chat needs ANTHROPIC_API_KEY on the server.");
    expect(chatProblem(err)).toEqual({ off: true, text: "Chat is off: the server needs ANTHROPIC_API_KEY" });
    const fetchMock = vi.mocked(fetch);
    expect(String(fetchMock.mock.calls[0][0])).toBe("/api/v1/chat?session=s1");
  });

  it("keeps other 503 reasons, and falls back when the detail is empty", () => {
    expect(chatProblem(new ApiError(503, "503 x", "Assistant is busy, try later.")).text).toBe("Chat is off: assistant is busy, try later");
    expect(chatProblem(new ApiError(503, "503", "")).text).toBe("Chat is off: the server needs ANTHROPIC_API_KEY");
  });

  it("non-503 failures are not reported as 'off'", () => {
    const p = chatProblem(new ApiError(502, "502 upstream", "upstream error"));
    expect(p.off).toBe(false);
    expect(p.text).toContain("upstream error");
    expect(chatProblem(new Error("network down")).off).toBe(false);
  });

  it("tool chips prefer the server summary", () => {
    expect(toolChip({ name: "get_eta", input: { train_no: "12712", station: "BZA" }, output_summary: "checked ETA for 12712 at BZA" })).toBe(
      "checked ETA for 12712 at BZA",
    );
    expect(toolChip({ name: "get_eta", input: { run_id: "12712:2026-11-20", station: "BZA" }, output_summary: "" })).toBe("get eta 12712 at BZA");
  });
});
