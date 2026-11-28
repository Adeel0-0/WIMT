"""Rail enquiry assistant: Claude with a fixed set of tools over the ServeEngine (card C21).

    RailAssistant(engine, client=None, model=None, max_turns=6).answer(req, at) -> ChatResponse

Design §11 "Agent": the model may only state what tools returned. Tools are implemented here
against `ServeEngine` and return compact JSON with IST strings; the system prompt carries the
guardrails (80% window, freshness, source, no invented platforms/probabilities/bookability).

The Anthropic client is injected (tests pass a scripted fake; no real calls are made in
development). With `client=None` a real `anthropic.Anthropic()` is built lazily on first use,
which needs ANTHROPIC_API_KEY. Model: env TLE_CHAT_MODEL, default `claude-sonnet-5-5`.
"""
from __future__ import annotations

import hashlib
import json
import os
import datetime as _dt
from datetime import UTC, datetime, timedelta, timezone
from typing import Any, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from tle.rider.contract import (
    ChatRequest, ChatResponse, ConnectionRequest, SubscriptionRequest, ToolCall,
)
from tle.serve.contract import ServeEngine, StopForecast

DEFAULT_MODEL = "claude-sonnet-5-5"
SOURCE = "NTES via pjay-in"
IST = timezone(timedelta(hours=5, minutes=30), "IST")
MAX_TOKENS = 4096
MAX_HISTORY = 20
SUMMARY_CHARS = 240
# Models that accept the server-side refusal fallback (`fallbacks="default"`, beta header).
_FALLBACK_MODELS = {"claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5", "claude-fable-5-2",
                    "claude-fable-5-1", "claude-mythos-5-2", "claude-mythos-5-1"}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"

SYSTEM_PROMPT = f"""You are a railway enquiry assistant for the Vijayawada (BZA) corridor of Indian Railways.

The current time is the replay clock given to you in a system note; this is a REPLAY of past \
data, not live. Say it is a replay when you quote times. All times are IST.

Ground rules (binding):
- State only what your tools returned. If you have not called a tool for something, call it or \
say you do not know. Never guess a time, delay or train number.
- Every ETA you quote must come with its 80% window (e.g. "ETA 12:40 IST, 80% window \
12:35-12:52"), its freshness tier, the last report (station, time, age) and the source "{SOURCE}".
- If the tier is DARK or EXCEPTION, or the tool gave no ETA, say there is no reliable ETA; you \
may give the schedule and the last verified report, nothing more.
- Never invent platforms, probabilities, hold guarantees, seat availability or bookability. \
A platform may be mentioned only if a tool returned one with its source. For tickets and \
seats, point the rider to IRCTC/NTES.
- Connections: report the worst-case and best-case margins and the label. Give a success \
rate ONLY when the tool returned basis "paired_history" with its count (e.g. "made it 14 of \
17 past days"). Two 80% windows do NOT make an 80% connection chance; never compute one.
- Alerts: subscribe_alert only prepares a subscription. Tell the rider to confirm it in the \
app; never say they are subscribed.
- If a tool returns an error, say plainly what could not be looked up.
- Keep answers short: two to four sentences, plain language."""


# ------------------------------------------------------------------ formatting helpers
def ist(dt: datetime | None) -> str | None:
    """'2026-11-20 12:40 IST' (None stays None)."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(IST).strftime("%Y-%m-%d %H:%M IST")


def _hm(dt: datetime | None) -> str:
    return "-" if dt is None else dt.astimezone(IST).strftime("%H:%M")


def _forecast_dict(fc: StopForecast | None) -> dict:
    if fc is None:
        return {"tier": None, "eta": None, "window_80": None}
    reliable = fc.eta is not None and fc.tier not in ("DARK", "EXCEPTION")
    out: dict[str, Any] = {
        "tier": fc.tier,
        "eta": ist(fc.eta) if reliable else None,
        "window_80": ({"lo": ist(fc.window.lo), "hi": ist(fc.window.hi)}
                      if reliable and fc.window else None),
        "issued_at": ist(fc.issued_at),
        "overdue": fc.overdue,
        "reasons": fc.reasons,
    }
    if fc.carry_forward is not None:
        out["schedule_plus_last_delay"] = ist(fc.carry_forward)
    if not reliable:
        out["note"] = "No reliable ETA (tier %s)." % fc.tier
    return out


# ------------------------------------------------------------------ tool inputs
class _In(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class FindRunIn(_In):
    train_no: str = Field(min_length=1, max_length=8, pattern=r"^\d{4,6}$")
    date: _dt.date | None = None


class GetEtaIn(_In):
    run_id: str = Field(min_length=1)
    station: str = Field(min_length=1, max_length=8)


class StationBoardIn(_In):
    station: str = Field(min_length=1, max_length=8)
    window_min: int = Field(default=120, ge=1, le=24 * 60)


class AssessConnectionIn(_In):
    inbound_run_id: str = Field(min_length=1)
    outbound_run_id: str = Field(min_length=1)
    station: str = Field(min_length=1, max_length=8)
    walk_min: float = Field(default=10.0, ge=0, le=180)


class SubscribeAlertIn(_In):
    run_id: str = Field(min_length=1)
    station: str = Field(min_length=1, max_length=8)
    threshold_min: float = Field(default=10.0, ge=1, le=240)


class ToolError(Exception):
    """Raised by a tool; returned to the model as a tool_result with is_error=True."""


TOOLS: list[dict] = [
    {
        "name": "find_run",
        "description": "Find the run_id of a train for a service date. Use before get_eta or "
                       "assess_connection when you only know the train number. The date defaults "
                       "to the replay day.",
        "input_schema": {
            "type": "object",
            "properties": {
                "train_no": {"type": "string", "description": "Train number, e.g. '12712'."},
                "date": {"type": "string", "description": "Service date YYYY-MM-DD (optional)."},
            },
            "required": ["train_no"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_eta",
        "description": "Arrival forecast for one station of a run: ETA, 80% window, freshness tier, "
                       "schedule, last report (station/time/age) and source. eta is null when there "
                       "is no reliable ETA.",
        "input_schema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string", "description": "From find_run, e.g. '12712:2026-11-20'."},
                "station": {"type": "string", "description": "Station code, e.g. 'BZA'."},
            },
            "required": ["run_id", "station"],
            "additionalProperties": False,
        },
    },
    {
        "name": "station_board",
        "description": "Trains arriving at a station in the next window_min minutes (and the last "
                       "30 min), each with schedule, actual arrival or ETA + 80% window and tier.",
        "input_schema": {
            "type": "object",
            "properties": {
                "station": {"type": "string", "description": "Station code, e.g. 'BZA'."},
                "window_min": {"type": "integer", "description": "Look-ahead minutes (default 120)."},
            },
            "required": ["station"],
            "additionalProperties": False,
        },
    },
    {
        "name": "assess_connection",
        "description": "Assess a transfer from an inbound run to an outbound run at a station: "
                       "worst/best margins after walking, a label, the basis, and a paired-history "
                       "success rate only when such history exists.",
        "input_schema": {
            "type": "object",
            "properties": {
                "inbound_run_id": {"type": "string"},
                "outbound_run_id": {"type": "string"},
                "station": {"type": "string", "description": "Transfer station code."},
                "walk_min": {"type": "number", "description": "Walk + boarding buffer, minutes (default 10)."},
            },
            "required": ["inbound_run_id", "outbound_run_id", "station"],
            "additionalProperties": False,
        },
    },
    {
        "name": "subscribe_alert",
        "description": "Prepare (NOT create) an ETA-change alert for a run at a station. Returns what "
                       "would be subscribed and a confirmation token; the rider must confirm in the app.",
        "input_schema": {
            "type": "object",
            "properties": {
                "run_id": {"type": "string"},
                "station": {"type": "string"},
                "threshold_min": {"type": "number", "description": "ETA shift that triggers an alert (default 10)."},
            },
            "required": ["run_id", "station"],
            "additionalProperties": False,
        },
    },
]


# ------------------------------------------------------------------ assistant
class RailAssistant:
    def __init__(self, engine: ServeEngine, client: Any = None, model: str | None = None,
                 max_turns: int = 6, effort: str | None = None):
        self.engine = engine
        self._client = client
        self.model = model or os.environ.get("TLE_CHAT_MODEL") or DEFAULT_MODEL
        self.max_turns = max_turns
        self.effort = effort or os.environ.get("TLE_CHAT_EFFORT") or "low"
        self._tools: dict[str, tuple[type[_In], Callable[[Any, datetime], dict]]] = {
            "find_run": (FindRunIn, self._find_run),
            "get_eta": (GetEtaIn, self._get_eta),
            "station_board": (StationBoardIn, self._station_board),
            "assess_connection": (AssessConnectionIn, self._assess_connection),
            "subscribe_alert": (SubscribeAlertIn, self._subscribe_alert),
        }

    @property
    def client(self):
        if self._client is None:
            import anthropic  # noqa: PLC0415 — only when real use is configured
            self._client = anthropic.Anthropic()
        return self._client

    # -- request ------------------------------------------------------------------------
    def _request_kwargs(self, messages: list) -> dict:
        kw: dict[str, Any] = dict(
            model=self.model, max_tokens=MAX_TOKENS, system=SYSTEM_PROMPT, tools=TOOLS,
            messages=messages, cache_control={"type": "ephemeral"},
            output_config={"effort": self.effort},
        )
        if self.model in _FALLBACK_MODELS and os.environ.get("TLE_CHAT_FALLBACKS", "1") != "0":
            kw["betas"] = [_FALLBACK_BETA]
            kw["fallbacks"] = "default"
        return kw

    def answer(self, req: ChatRequest, at: datetime) -> ChatResponse:
        at = at.replace(tzinfo=UTC) if at.tzinfo is None else at.astimezone(UTC)
        history = req.messages[-MAX_HISTORY:]
        while history and history[0].role != "user":
            history = history[1:]
        if not history or history[-1].role != "user":
            raise ValueError("chat needs at least one message and must end with a user message")
        messages: list[dict] = [{"role": m.role, "content": m.content} for m in history]
        # Volatile replay clock goes in a mid-conversation system note so the cached prefix
        # (tools + system prompt) stays byte-stable.
        messages.append({"role": "system",
                         "content": f"Replay clock (current time for this answer): {ist(at)}. "
                                    "This is a replay of past data."})
        calls: list[ToolCall] = []
        model_used = self.model
        for _turn in range(self.max_turns):
            resp = self.client.beta.messages.create(**self._request_kwargs(messages))
            model_used = getattr(resp, "model", None) or model_used
            stop = getattr(resp, "stop_reason", None)
            content = list(resp.content)
            if stop == "refusal":
                return ChatResponse(reply="Sorry, I can't help with that request. I can answer "
                                          "questions about trains, ETAs and connections.",
                                    tool_calls=calls, model=model_used, as_of=at)
            uses = [b for b in content if getattr(b, "type", None) == "tool_use"]
            if stop != "tool_use" or not uses:
                return ChatResponse(reply=_text(content) or "(no answer)", tool_calls=calls,
                                    model=model_used, as_of=at)
            # Append the full assistant content (thinking blocks included) unchanged.
            messages.append({"role": "assistant", "content": content})
            results = []
            for b in uses:
                payload, is_error, summary = self._run_tool(b.name, b.input, at)
                calls.append(ToolCall(name=b.name, input=dict(b.input or {}), output_summary=summary))
                block = {"type": "tool_result", "tool_use_id": b.id, "content": payload}
                if is_error:
                    block["is_error"] = True
                results.append(block)
            messages.append({"role": "user", "content": results})
        return ChatResponse(reply="Sorry, I couldn't finish looking that up (too many steps). "
                                  "Please ask a narrower question, e.g. one train and one station.",
                            tool_calls=calls, model=model_used, as_of=at)

    def _run_tool(self, name: str, raw: Any, at: datetime) -> tuple[str, bool, str]:
        """-> (tool_result content, is_error, short summary)."""
        spec = self._tools.get(name)
        if spec is None:
            msg = f"unknown tool {name!r}"
            return json.dumps({"error": msg}), True, "error: " + msg
        model, fn = spec
        try:
            args = model.model_validate(raw if isinstance(raw, dict) else {})
            out = fn(args, at)
        except ValidationError as e:
            msg = "invalid input: " + "; ".join(
                f"{'.'.join(map(str, er['loc'])) or 'input'}: {er['msg']}" for er in e.errors())
            return json.dumps({"error": msg}), True, _clip("error: " + msg)
        except ToolError as e:
            return json.dumps({"error": str(e)}), True, _clip(f"error: {e}")
        except KeyError as e:
            msg = str(e.args[0]) if e.args else "not found"
            return json.dumps({"error": msg}), True, _clip(f"error: {msg}")
        except ValueError as e:
            return json.dumps({"error": str(e)}), True, _clip(f"error: {e}")
        summary = out.pop("_summary", None) or name
        return json.dumps(out, separators=(",", ":"), ensure_ascii=False), False, _clip(summary)

    # -- tools --------------------------------------------------------------------------
    def _find_run(self, a: FindRunIn, at: datetime) -> dict:
        day = a.date or at.astimezone(IST).date()
        run_id = self.engine.find_run(a.train_no, day)
        if run_id is None and a.date is None:            # overnight runs: try the day before
            day = day - timedelta(days=1)
            run_id = self.engine.find_run(a.train_no, day)
        if run_id is None:
            raise ToolError(f"no run found for train {a.train_no} on {a.date or day}")
        return {"run_id": run_id, "train_no": a.train_no, "service_date": day.isoformat(),
                "_summary": f"{a.train_no} -> {run_id}"}

    def _get_eta(self, a: GetEtaIn, at: datetime) -> dict:
        st = a.station.upper()
        rv = self.engine.run_view(a.run_id, at)
        stop = next((s for s in rv.stops if s.station == st), None)
        if stop is None:
            raise ToolError(f"train {rv.train_no} does not call at {st} in this data")
        ev = rv.evidence
        out: dict[str, Any] = {
            "run_id": rv.run_id, "train_no": rv.train_no, "train_name": rv.train_name,
            "station": st, "run_status": rv.status, "run_tier": rv.tier,
            "as_of": ist(rv.as_of), "replay": True, "source": SOURCE,
            "sched_arr": ist(stop.sched_arr), "sched_dep": ist(stop.sched_dep),
            "stop_status": stop.status,
            "last_report": ({"event": ev.event, "station": ev.station, "at": ist(ev.at),
                             "age_min": round(ev.age_min), "delay_min": ev.delay_min}
                            if ev else None),
        }
        if stop.status == "passed":
            out.update(actual_arr=ist(stop.actual_arr), actual_dep=ist(stop.actual_dep),
                       tier=rv.tier, eta=None, window_80=None,
                       note="Already reported at this station.")
            summary = f"{rv.train_no} {st}: arrived {_hm(stop.actual_arr)} (reported)"
        else:
            out.update(_forecast_dict(stop.forecast))
            fc = stop.forecast
            if out.get("eta"):
                summary = (f"{rv.train_no} {st}: ETA {_hm(fc.eta)} IST "
                           f"[{_hm(fc.window.lo if fc.window else None)}-"
                           f"{_hm(fc.window.hi if fc.window else None)}] {fc.tier}")
            else:
                summary = f"{rv.train_no} {st}: no reliable ETA ({out.get('tier') or rv.tier})"
        if rv.status in ("cancelled", "diverted"):
            out["note"] = f"Run {rv.status}: no ETA."
        out["_summary"] = summary
        return out

    def _station_board(self, a: StationBoardIn, at: datetime) -> dict:
        st = a.station.upper()
        rows = self.engine.station_board(st, at, a.window_min)
        items = []
        for r in rows:
            item: dict[str, Any] = {"train_no": r.train_no, "run_id": r.run_id,
                                    "category": r.category, "sched_arr": ist(r.sched_arr)}
            if r.actual_arr:
                item["actual_arr"] = ist(r.actual_arr)
            else:
                f = _forecast_dict(r.forecast)
                item.update(tier=f["tier"], eta=f["eta"], window_80=f["window_80"])
                if f.get("note"):
                    item["note"] = f["note"]
            items.append(item)
        return {"station": st, "as_of": ist(at), "replay": True, "source": SOURCE,
                "window_min": a.window_min, "arrivals": items,
                "_summary": f"{st} board: {len(items)} trains in next {a.window_min} min"}

    def _assess_connection(self, a: AssessConnectionIn, at: datetime) -> dict:
        try:
            from tle.rider.connection import assess  # noqa: PLC0415 — C19 may not exist yet
        except ImportError as e:
            raise ToolError("connection service unavailable") from e
        req = ConnectionRequest(inbound_run_id=a.inbound_run_id, outbound_run_id=a.outbound_run_id,
                                station=a.station.upper(), walk_min=a.walk_min, at=at)
        view = assess(self.engine, req, at)   # C19 signature: assess(engine, req, at, paired=...)
        inb = view.inbound
        out: dict[str, Any] = {
            "station": view.station, "walk_min": view.walk_min, "replay": True, "source": SOURCE,
            "as_of": ist(at),
            "inbound_arrival": _forecast_dict(inb),
            "outbound_sched_dep": ist(view.outbound_sched_dep),
            "outbound_dep_window": ({"lo": ist(view.outbound_dep_lo), "hi": ist(view.outbound_dep_hi)}
                                    if view.outbound_dep_lo and view.outbound_dep_hi else None),
            "margin_worst_min": _r(view.margin_worst_min),
            "margin_best_min": _r(view.margin_best_min),
            "label": view.label, "basis": view.basis, "tier": view.tier,
            "explanation": view.explanation,
            "backups": [{"train_no": b.train_no, "run_id": b.run_id, "sched_dep": ist(b.sched_dep),
                         "reaches": b.reaches, "note": b.note} for b in view.backups],
        }
        # Guardrail: a success rate only travels with paired history and its count.
        if view.basis == "paired_history" and view.paired_success_rate is not None and view.paired_n:
            out["paired_success_rate"] = view.paired_success_rate
            out["paired_n"] = view.paired_n
        out["_summary"] = (f"{view.station}: {view.label}, margins {_r(view.margin_worst_min)}.."
                           f"{_r(view.margin_best_min)} min ({view.basis})")
        return out

    def _subscribe_alert(self, a: SubscribeAlertIn, at: datetime) -> dict:
        st = a.station.upper()
        rv = self.engine.run_view(a.run_id, at)       # validates the run (KeyError -> error)
        if not any(s.station == st for s in rv.stops):
            raise ToolError(f"train {rv.train_no} does not call at {st} in this data")
        sub = SubscriptionRequest(run_id=rv.run_id, station=st, kind="eta_change",
                                  threshold_min=a.threshold_min)
        body = sub.model_dump(mode="json", exclude_none=True)
        token = "confirm-" + hashlib.sha256(
            json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]
        return {"subscribed": False, "requires_user_confirmation": True,
                "confirmation_token": token, "would_subscribe": body,
                "note": "Not subscribed yet. The rider must confirm in the app.",
                "_summary": (f"prepared alert {rv.train_no} {st} >= {a.threshold_min:g} min; "
                             f"confirmation_token={token}")}


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 1)


def _clip(s: str) -> str:
    return s if len(s) <= SUMMARY_CHARS else s[: SUMMARY_CHARS - 1] + "…"


def _text(content: list) -> str:
    return "\n".join(b.text for b in content if getattr(b, "type", None) == "text"
                     and getattr(b, "text", "")).strip()
