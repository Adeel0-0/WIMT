import { describe, expect, it } from "vitest";
import { createDedupe } from "./dedupe";

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const p = new Promise<T>((res, rej) => ((resolve = res), (reject = rej)));
  return { p, resolve, reject };
}

describe("createDedupe", () => {
  it("coalesces identical in-flight requests", async () => {
    const d = createDedupe(0);
    const gate = deferred<number>();
    let calls = 0;
    const fn = () => (calls++, gate.p);
    const a = d("/corridor/runs?at=1", fn);
    const b = d("/corridor/runs?at=1", fn);
    const c = d("/corridor/runs?at=2", () => (calls++, Promise.resolve(2)));
    gate.resolve(1);
    expect(await Promise.all([a, b, c])).toEqual([1, 1, 2]);
    expect(calls).toBe(2);
    expect(d.started).toBe(2);
  });

  it("reuses a resolved value within the TTL, then refetches", async () => {
    let now = 0;
    const d = createDedupe(1000, 10, () => now);
    let calls = 0;
    const fn = () => Promise.resolve(++calls);
    expect(await d("k", fn)).toBe(1);
    now = 900;
    expect(await d("k", fn)).toBe(1);
    now = 2000;
    expect(await d("k", fn)).toBe(2);
  });

  it("aborts the shared request only when every caller aborted", async () => {
    const d = createDedupe(0);
    const gate = deferred<string>();
    let underlying: AbortSignal | null = null;
    const fn = (s: AbortSignal) => ((underlying = s), gate.p);
    const c1 = new AbortController();
    const c2 = new AbortController();
    const a = d("k", fn, c1.signal);
    const b = d("k", fn, c2.signal);
    c1.abort();
    await expect(a).rejects.toMatchObject({ name: "AbortError" });
    expect(underlying!.aborted).toBe(false);
    gate.resolve("ok");
    expect(await b).toBe("ok");

    const gate2 = deferred<string>();
    const c3 = new AbortController();
    const e = d("k2", (s) => ((underlying = s), gate2.p), c3.signal);
    c3.abort();
    await expect(e).rejects.toMatchObject({ name: "AbortError" });
    await new Promise((r) => setTimeout(r, 5));
    expect(underlying!.aborted).toBe(true);
  });

  it("an effect re-run (abort, then the same request) joins the request in flight", async () => {
    const d = createDedupe(0);
    const gate = deferred<string>();
    let calls = 0;
    const c1 = new AbortController();
    const a = d("k", () => (calls++, gate.p), c1.signal);
    c1.abort();
    const b = d("k", () => (calls++, gate.p), new AbortController().signal);
    await expect(a).rejects.toMatchObject({ name: "AbortError" });
    gate.resolve("x");
    expect(await b).toBe("x");
    expect(calls).toBe(1);
  });

  it("does not cache failures", async () => {
    const d = createDedupe(10_000);
    let calls = 0;
    await expect(d("k", () => (calls++, Promise.reject(new Error("500"))))).rejects.toThrow("500");
    expect(await d("k", () => (calls++, Promise.resolve(7)))).toBe(7);
    expect(calls).toBe(2);
  });

  it("rejects at once for an already-aborted signal", async () => {
    const d = createDedupe();
    const c = new AbortController();
    c.abort();
    let calls = 0;
    await expect(d("k", () => (calls++, Promise.resolve(1)), c.signal)).rejects.toMatchObject({ name: "AbortError" });
    expect(calls).toBe(0);
  });
});
