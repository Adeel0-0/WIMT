// Request coalescing for idempotent GETs (card C30). Identical keys share one in-flight request;
// a resolved value is reused for `ttlMs` (responses at a fixed `at` are deterministic, so a
// clock tick and an SSE change event asking for the same instant cost one request, not two).
// Each caller keeps its own AbortSignal: the shared request is aborted only when every caller
// that is still waiting has aborted, and only after a macrotask, so the abort-then-reissue of a
// React effect re-run (same URL) joins the request already in flight instead of restarting it.

interface Entry {
  p: Promise<unknown>;
  ctrl: AbortController;
  users: number;
}

export interface Dedupe {
  <T>(key: string, fn: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal): Promise<T>;
  /** Number of underlying requests started (for tests / diagnostics). */
  readonly started: number;
  clear(): void;
}

function abortError(): Error {
  try {
    return new DOMException("The operation was aborted.", "AbortError");
  } catch {
    const e = new Error("The operation was aborted.");
    e.name = "AbortError";
    return e;
  }
}

export function createDedupe(ttlMs = 1500, max = 200, now: () => number = Date.now): Dedupe {
  const inflight = new Map<string, Entry>();
  const done = new Map<string, { at: number; v: unknown }>();
  let started = 0;

  const get = (<T>(key: string, fn: (signal: AbortSignal) => Promise<T>, signal?: AbortSignal): Promise<T> => {
    if (signal?.aborted) return Promise.reject(abortError());
    const hit = done.get(key);
    if (hit && now() - hit.at < ttlMs) return Promise.resolve(hit.v as T);
    if (hit) done.delete(key);
    let e = inflight.get(key);
    if (!e) {
      const ctrl = new AbortController();
      started++;
      const entry: Entry = { p: Promise.resolve(), ctrl, users: 0 };
      entry.p = fn(ctrl.signal).then(
        (v) => {
          if (!ctrl.signal.aborted) {
            done.set(key, { at: now(), v });
            if (done.size > max) done.delete(done.keys().next().value as string);
          }
          return v;
        },
      );
      entry.p.then(
        () => inflight.get(key) === entry && inflight.delete(key),
        () => inflight.get(key) === entry && inflight.delete(key),
      );
      inflight.set(key, entry);
      e = entry;
    }
    const entry = e;
    entry.users++;
    return new Promise<T>((resolve, reject) => {
      let settled = false;
      const onAbort = () => {
        if (settled) return;
        settled = true;
        entry.users--;
        if (entry.users === 0) {
          setTimeout(() => {
            if (entry.users > 0) return;
            entry.ctrl.abort();
            if (inflight.get(key) === entry) inflight.delete(key);
          }, 0);
        }
        reject(abortError());
      };
      signal?.addEventListener("abort", onAbort, { once: true });
      entry.p.then(
        (v) => {
          if (settled) return;
          settled = true;
          entry.users--;
          signal?.removeEventListener("abort", onAbort);
          resolve(v as T);
        },
        (err: unknown) => {
          if (settled) return;
          settled = true;
          entry.users--;
          signal?.removeEventListener("abort", onAbort);
          reject(err);
        },
      );
    });
  }) as Dedupe;
  Object.defineProperty(get, "started", { get: () => started });
  get.clear = () => {
    done.clear();
    inflight.clear();
  };
  return get;
}
