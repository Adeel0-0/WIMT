import { forwardRef, useState, type FormEvent } from "react";

const dayFmt = new Intl.DateTimeFormat("en-GB", { timeZone: "UTC", weekday: "short", day: "numeric", month: "short" });

interface Props {
  /** IST service day (YYYY-MM-DD) the lookup runs against: the replay's current day, or today in LIVE mode. */
  day: string;
  /** Resolves to an error message, or null when the run was found and opened. `progress` updates the status line. */
  onFind: (no: string, day: string, progress?: (text: string) => void) => Promise<string | null>;
  /** LIVE mode: the lookup is for today and may fetch live data. */
  live?: boolean;
}

/** Train-number lookup on the replay day, or today in LIVE mode (the existing /runs/find lookup, then a live fetch). */
export const TrainFinder = forwardRef<HTMLInputElement, Props>(function TrainFinder({ day, onFind, live = false }, ref) {
  const [q, setQ] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ text: string; kind: "error" | "info" } | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    const no = q.trim();
    if (!no) {
      setMsg({ text: "Type a train number, for example 12712.", kind: "error" });
      return;
    }
    if (!/^\d{3,8}$/.test(no)) {
      setMsg({ text: "Train numbers are digits only, for example 12712.", kind: "error" });
      return;
    }
    setBusy(true);
    setMsg({ text: `Looking for ${no}…`, kind: "info" });
    try {
      const err = await onFind(no, day, (text) => setMsg({ text, kind: "info" }));
      setMsg(err ? { text: err, kind: "error" } : null);
    } finally {
      setBusy(false);
    }
  };

  const invalid = msg?.kind === "error";
  return (
    <form className="finder" role="search" aria-label="Find a train" onSubmit={submit} noValidate>
      <label htmlFor="train-q" className="finder-label sr-only">
        Train number
      </label>
      <div className="finder-row">
        <input
          ref={ref}
          id="train-q"
          type="search"
          inputMode="numeric"
          autoComplete="off"
          placeholder="Train number, e.g. 12712"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          aria-describedby="train-q-day train-q-msg"
          aria-invalid={invalid || undefined}
          maxLength={8}
        />
        <button type="submit" className="btn btn-primary" aria-disabled={busy || undefined}>
          {busy ? "Finding…" : "Find"}
        </button>
      </div>
      <p id="train-q-day" className="sr-only">
        {live ? `Today's run, ${dayFmt.format(new Date(day + "T00:00:00Z"))}` : `Runs on ${dayFmt.format(new Date(day + "T00:00:00Z"))}, the replay day`}
      </p>
      <p id="train-q-msg" className={`finder-msg${invalid ? " is-error" : ""}`} role="status">
        {msg?.text ?? ""}
      </p>
    </form>
  );
});
