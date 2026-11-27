"""Chat assistant tests (card C21). A scripted fake Anthropic client only — no real API calls."""
from __future__ import annotations

import copy
import json
import re
import sys
import types
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from tle.api.app import create_app
from tle.rider.agent import SOURCE, SYSTEM_PROMPT, TOOLS, RailAssistant
from tle.rider.contract import ChatMessage, ChatRequest, ChatResponse, ConnectionView
from tle.serve.fake import DEFAULT_START, FakeEngine

AT = DEFAULT_START + timedelta(minutes=50)          # 2026-11-20 06:50 UTC = 12:20 IST
IST_RE = re.compile(r"^2026-11-\d\d \d\d:\d\d IST$")
QUESTION = "Will I make my connection from 12712 to 17239 at BZA?"


# ------------------------------------------------------------------ fake client
def text(t):
    return SimpleNamespace(type="text", text=t)


def tool_use(id_, name, inp):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=inp)


def msg(*content, stop="end_turn"):
    return SimpleNamespace(content=list(content), stop_reason=stop, model="fake-model")


class FakeClient:
    """Scripted `client.beta.messages.create`. Each script item is a response or a callable
    taking the request kwargs (to read previous tool results) and returning one."""

    def __init__(self, script):
        self.script = list(script)
        self.requests: list[dict] = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kw):
        self.requests.append(copy.deepcopy(kw))
        if not self.script:
            raise AssertionError("fake client ran out of scripted turns")
        item = self.script.pop(0)
        return item(kw) if callable(item) else item


def last_results(kw) -> list[dict]:
    """tool_result blocks of the last user message, with JSON-decoded content."""
    blocks = kw["messages"][-1]["content"]
    return [dict(b, data=json.loads(b["content"])) for b in blocks if b["type"] == "tool_result"]


def req(q=QUESTION) -> ChatRequest:
    return ChatRequest(messages=[ChatMessage(role="user", content=q)])


@pytest.fixture
def stub_connection(monkeypatch):
    """Stand-in for C19's tle.rider.connection.assess (keeps these tests independent of it)."""
    seen = {}

    def assess(engine, creq, at):
        seen.update(req=creq, at=at)
        rv = engine.run_view(creq.inbound_run_id, at)
        inbound = next(s.forecast for s in rv.stops if s.station == creq.station)
        return ConnectionView(station=creq.station, walk_min=creq.walk_min, inbound=inbound,
                              outbound_dep_lo=None, outbound_dep_hi=None, outbound_sched_dep=None,
                              margin_worst_min=-4.26, margin_best_min=6.04, label="at_risk",
                              basis="margins", paired_success_rate=0.9, paired_n=None,
                              tier=inbound.tier if inbound else "DARK")

    mod = types.ModuleType("tle.rider.connection")
    mod.assess = assess
    monkeypatch.setitem(sys.modules, "tle.rider.connection", mod)
    return seen


# ------------------------------------------------------------------ tests
def test_system_prompt_has_guardrails():
    p = SYSTEM_PROMPT
    for needle in ("80% window", SOURCE, "REPLAY", "DARK or EXCEPTION", "no reliable ETA",
                   "Never invent platforms, probabilities, hold guarantees",
                   "bookability", "paired_history", "short"):
        assert needle in p, needle
    assert {t["name"] for t in TOOLS} == {"find_run", "get_eta", "station_board",
                                          "assess_connection", "subscribe_alert"}
    for t in TOOLS:
        assert t["input_schema"]["type"] == "object" and t["input_schema"]["additionalProperties"] is False


def test_connection_conversation(stub_connection):
    def turn3(kw):
        runs = [r["data"]["run_id"] for r in last_results(kw)]
        assert runs == ["12712:2026-11-20", "17239:2026-11-20"]
        return msg(tool_use("t3", "get_eta", {"run_id": runs[0], "station": "BZA"}),
                   tool_use("t4", "assess_connection",
                            {"inbound_run_id": runs[0], "outbound_run_id": runs[1],
                             "station": "BZA", "walk_min": 8}), stop="tool_use")

    def turn_final(kw):
        eta, conn = (r["data"] for r in last_results(kw))
        assert eta["source"] == SOURCE and eta["replay"] is True
        assert IST_RE.match(eta["eta"]) and IST_RE.match(eta["window_80"]["lo"])
        assert conn["label"] == "at_risk" and conn["margin_worst_min"] == -4.3
        assert "paired_success_rate" not in conn          # no paired history -> no rate
        return msg(text(f"Replay: 12712 reaches BZA {eta['eta']} (80% window "
                        f"{eta['window_80']['lo']}-{eta['window_80']['hi']}). Connection at risk."))

    fake = FakeClient([
        msg(text("Looking up both trains."),
            tool_use("t1", "find_run", {"train_no": "12712"}),
            tool_use("t2", "find_run", {"train_no": "17239", "date": "2026-11-20"}), stop="tool_use"),
        turn3,
        turn_final,
    ])
    out = RailAssistant(FakeEngine(), client=fake, model="claude-sonnet-5-5").answer(req(), AT)
    assert isinstance(out, ChatResponse)
    assert [c.name for c in out.tool_calls] == ["find_run", "find_run", "get_eta", "assess_connection"]
    assert out.tool_calls[0].input == {"train_no": "12712"}
    assert out.tool_calls[3].input["walk_min"] == 8
    assert "12712 -> 12712:2026-11-20" in out.tool_calls[0].output_summary
    assert "at_risk" in out.tool_calls[3].output_summary
    assert out.reply.startswith("Replay: 12712 reaches BZA") and out.model == "fake-model"
    assert out.as_of == AT
    assert stub_connection["req"].walk_min == 8 and stub_connection["at"] == AT

    # Request shape: guardrailed system prompt, tools, replay clock note, history replayed.
    first, last = fake.requests[0], fake.requests[-1]
    assert first["system"] == SYSTEM_PROMPT and first["tools"] == TOOLS
    assert first["model"] == "claude-sonnet-5-5" and "tool_choice" not in first
    assert first["fallbacks"] == "default" and first["betas"] == ["server-side-fallback-2026-07-01"]
    assert first["messages"][0] == {"role": "user", "content": QUESTION}
    assert first["messages"][1]["role"] == "system" and "2026-11-20 12:20 IST" in first["messages"][1]["content"]
    assert [m["role"] for m in last["messages"]] == ["user", "system", "assistant", "user", "assistant", "user"]
    ids = [b["tool_use_id"] for b in last["messages"][-1]["content"]]
    assert ids == ["t3", "t4"]


def test_tools_return_ist_values_from_fake_engine():
    a = RailAssistant(FakeEngine(), client=FakeClient([]))
    payload, err, summary = a._run_tool("get_eta", {"run_id": "12712:2026-11-20", "station": "bza"}, AT)
    d = json.loads(payload)
    assert not err and d["station"] == "BZA" and d["tier"] in ("FRESH", "AGING", "STALE")
    for k in ("eta", "sched_arr", "as_of", "issued_at"):
        assert IST_RE.match(d[k]), (k, d[k])
    assert IST_RE.match(d["window_80"]["lo"]) and IST_RE.match(d["window_80"]["hi"])
    assert IST_RE.match(d["last_report"]["at"]) and isinstance(d["last_report"]["age_min"], int)
    assert "IST" in summary and "ETA" in summary

    # Cancelled run -> no ETA, explicit note.
    d = json.loads(a._run_tool("get_eta", {"run_id": "12077:2026-11-20", "station": "BZA"}, AT)[0])
    assert d["eta"] is None and d["window_80"] is None and "no" in d["note"].lower()

    # Quiet train goes DARK -> no reliable ETA.
    late = DEFAULT_START + timedelta(minutes=200)
    d = json.loads(a._run_tool("get_eta", {"run_id": "12841:2026-11-20", "station": "OGL"}, late)[0])
    assert d["tier"] == "DARK" and d["eta"] is None and "No reliable ETA" in d["note"]

    payload, err, _ = a._run_tool("station_board", {"station": "BZA", "window_min": 90}, AT)
    b = json.loads(payload)
    assert not err and b["arrivals"] and b["source"] == SOURCE
    for row in b["arrivals"]:
        assert IST_RE.match(row["sched_arr"])
        if row.get("eta"):
            assert IST_RE.match(row["eta"]) and IST_RE.match(row["window_80"]["lo"])

    payload, err, summary = a._run_tool("subscribe_alert", {"run_id": "12712:2026-11-20",
                                                            "station": "BZA", "threshold_min": 15}, AT)
    s = json.loads(payload)
    assert not err and s["subscribed"] is False and s["requires_user_confirmation"] is True
    assert s["confirmation_token"].startswith("confirm-") and s["confirmation_token"] in summary
    assert s["would_subscribe"]["threshold_min"] == 15


def test_tool_error_paths(monkeypatch):
    monkeypatch.setitem(sys.modules, "tle.rider.connection", None)   # import fails -> unavailable

    def check(kw):
        res = last_results(kw)
        assert all(r["is_error"] is True for r in res)
        errs = [r["data"]["error"] for r in res]
        assert "invalid input" in errs[0] and "train_no" in errs[0]
        assert "unknown run" in errs[1]
        assert errs[2] == "connection service unavailable"
        assert "unknown tool" in errs[3]
        return msg(text("I couldn't look that up."))

    fake = FakeClient([
        msg(tool_use("a", "find_run", {"train_no": "abc", "extra": 1}),
            tool_use("b", "get_eta", {"run_id": "99999:2026-11-20", "station": "BZA"}),
            tool_use("c", "assess_connection", {"inbound_run_id": "12712:2026-11-20",
                                                "outbound_run_id": "17239:2026-11-20", "station": "BZA"}),
            tool_use("d", "book_ticket", {}), stop="tool_use"),
        check,
    ])
    out = RailAssistant(FakeEngine(), client=fake).answer(req(), AT)
    assert out.reply == "I couldn't look that up."
    assert [c.output_summary.startswith("error:") for c in out.tool_calls] == [True] * 4


def test_max_turns_stop():
    loop = [msg(tool_use(f"x{i}", "find_run", {"train_no": "12712"}), stop="tool_use") for i in range(10)]
    fake = FakeClient(loop)
    out = RailAssistant(FakeEngine(), client=fake, max_turns=3).answer(req(), AT)
    assert len(fake.requests) == 3 and len(out.tool_calls) == 3
    assert "couldn't finish" in out.reply


def test_paired_history_rate_passes_through(monkeypatch):
    def assess(engine, creq, at):
        return ConnectionView(station="BZA", walk_min=10, inbound=None, outbound_dep_lo=None,
                              outbound_dep_hi=None, outbound_sched_dep=None, margin_worst_min=3,
                              margin_best_min=15, label="tight", basis="paired_history",
                              paired_success_rate=0.82, paired_n=17, tier="FRESH")

    mod = types.ModuleType("tle.rider.connection")
    mod.assess = assess
    monkeypatch.setitem(sys.modules, "tle.rider.connection", mod)
    a = RailAssistant(FakeEngine(), client=FakeClient([]))
    d = json.loads(a._run_tool("assess_connection", {"inbound_run_id": "12712:2026-11-20",
                                                     "outbound_run_id": "17239:2026-11-20",
                                                     "station": "BZA"}, AT)[0])
    assert d["paired_success_rate"] == 0.82 and d["paired_n"] == 17 and d["basis"] == "paired_history"


def test_refusal_and_bad_history():
    fake = FakeClient([msg(stop="refusal")])
    out = RailAssistant(FakeEngine(), client=fake).answer(req("something"), AT)
    assert "can't help" in out.reply
    with pytest.raises(ValueError):
        RailAssistant(FakeEngine(), client=FakeClient([])).answer(
            ChatRequest(messages=[ChatMessage(role="assistant", content="hi")]), AT)


# ------------------------------------------------------------------ route
def test_route_503_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with TestClient(create_app(FakeEngine())) as c:
        r = c.post("/api/v1/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 503
    assert r.json() == {"detail": "Chat needs ANTHROPIC_API_KEY on the server."}


def test_route_with_injected_client(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    fake = FakeClient([
        msg(tool_use("t1", "station_board", {"station": "BZA"}), stop="tool_use"),
        msg(text("Replay board for BZA.")),
    ])
    app = create_app(FakeEngine())
    app.state.chat_client = fake
    with TestClient(app) as c:
        sid = c.post("/api/v1/replay/sessions", json={"start": AT.isoformat(), "paused": True}).json()["session_id"]
        r = c.post("/api/v1/chat", json={"messages": [{"role": "user", "content": "What's due at BZA?"}],
                                         "session": sid})
        assert r.status_code == 200, r.text
        body = ChatResponse.model_validate(r.json())
        assert body.reply == "Replay board for BZA." and body.tool_calls[0].name == "station_board"
        assert body.as_of == AT
        r = c.post("/api/v1/chat", json={"messages": [{"role": "user", "content": "x"}], "session": "nope"})
        assert r.status_code == 404
        r = c.post("/api/v1/chat", json={"messages": [{"role": "assistant", "content": "x"}],
                                         "at": AT.isoformat()})
        assert r.status_code == 422
