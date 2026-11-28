import { useEffect, useRef, useState, type FormEvent, type KeyboardEvent } from "react";
import type { ChatMessage, ToolCall } from "../types";
import { useApi } from "../hooks";
import { useRider } from "../rider";
import { chatProblem, toolChip, type ChatProblem } from "../lib/chat";
import { formatIST } from "../lib/time";
import { useMode } from "../mode";

interface Turn extends ChatMessage {
  tools?: ToolCall[];
  asOf?: string;
}

/** "Ask about a train": modal side drawer. The assistant only repeats what its tools returned. */
export function ChatDrawer({ onClose, prefill = "" }: { onClose: () => void; prefill?: string }) {
  const api = useApi();
  const { at, sessionId, serviceDate } = useRider();
  const { live } = useMode();
  const ref = useRef<HTMLDialogElement>(null);
  const listRef = useRef<HTMLOListElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const [turns, setTurns] = useState<Turn[]>([]);
  const [text, setText] = useState(prefill);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<ChatProblem | null>(null);

  useEffect(() => {
    const d = ref.current;
    const opener = document.activeElement as HTMLElement | null;
    d?.showModal?.();
    inputRef.current?.focus();
    return () => {
      d?.close?.();
      opener?.focus?.();
    };
  }, []);

  useEffect(() => {
    const el = listRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [turns, busy]);

  const send = async (e?: FormEvent) => {
    e?.preventDefault();
    const q = text.trim();
    if (!q || busy) return;
    const history: Turn[] = [...turns, { role: "user", content: q }];
    setTurns(history);
    setText("");
    setBusy(true);
    setProblem(null);
    try {
      const res = await api.chat({ messages: history.map(({ role, content }) => ({ role, content })), session: sessionId, at });
      setTurns((t) => [...t, { role: "assistant", content: res.reply, tools: res.tool_calls, asOf: res.as_of }]);
    } catch (err) {
      setProblem(chatProblem(err));
    } finally {
      setBusy(false);
      inputRef.current?.focus();
    }
  };

  const onKey = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      send();
    }
  };

  return (
    <dialog
      ref={ref}
      className="drawer chat"
      aria-labelledby="chat-h"
      onClose={() => {
        if (!ref.current?.open) onClose();
      }}
    >
      <header className="panel-head">
        <div>
          <h2 id="chat-h">Ask about a train</h2>
          <p className="muted small">
            {live
              ? `Answers come only from today's ${api.mock ? "sample " : ""}live ETA data, as of ${formatIST(at, serviceDate)} IST.`
              : `Answers come only from the ${api.mock ? "sample" : "replay"} ETA data, as of the replay clock (${formatIST(at, serviceDate)} IST).`}
          </p>
        </div>
        <button type="button" className="btn btn-quiet" onClick={onClose}>
          Close
        </button>
      </header>
      <ol className="chat-log" ref={listRef} aria-live="polite" aria-label="Conversation">
        {turns.length === 0 && (
          <li className="chat-hint muted small">Try “When does 12703 reach BZA?” or “Is 12706 running late?”</li>
        )}
        {turns.map((t, i) => (
          <li key={i} className={`msg msg-${t.role}`}>
            <span className="sr-only">{t.role === "user" ? "You:" : "Assistant:"}</span>
            {t.tools && t.tools.length > 0 && (
              <ul className="tool-chips" aria-label="Data the assistant checked">
                {t.tools.map((c, j) => (
                  <li key={j} className="tool-chip" title={`${c.name}(${JSON.stringify(c.input)})`}>
                    {toolChip(c)}
                  </li>
                ))}
              </ul>
            )}
            <p>{t.content}</p>
          </li>
        ))}
        {busy && <li className="msg msg-assistant muted">Checking the data…</li>}
      </ol>
      {problem && (
        <p className={problem.off ? "chat-off" : "error-note"} role={problem.off ? "status" : "alert"}>
          {problem.text}
        </p>
      )}
      <form className="chat-form" onSubmit={send}>
        <label htmlFor="chat-input" className="sr-only">
          Your question
        </label>
        <textarea
          id="chat-input"
          ref={inputRef}
          rows={2}
          value={text}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={onKey}
          placeholder="Ask about a train or station"
          maxLength={500}
        />
        <button type="submit" className="btn btn-primary" disabled={busy || !text.trim()}>
          Send
        </button>
      </form>
    </dialog>
  );
}
