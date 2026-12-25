"""What leaves the process for Sentry, read from the serialized envelopes.

The real SDK runs with an in-memory transport. The canaries below stand for what
a student's request carries; none may appear in the bytes.
"""
import asyncio
import json
import logging
import os
import subprocess
import sys

import httpx
import pytest
import sentry_sdk
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient
from pydantic import BaseModel
from sentry_sdk.transport import Transport

from backend.lib import observability, supabase_auth

RELEASE = "0123456789abcdef0123456789abcdef01234567"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJjYW5hcnkifQ.c2lnbmF0dXJlLWNhbmFyeQ"
OPAQUE = "Zk3canaryQ8f7a6s5d4f3g2h1jJKLMNOP"
CLIENT_HEADERS = {
    "cf-connecting-ip": "203.0.113.11",
    "true-client-ip": "203.0.113.12",
    "x-forwarded-for": "203.0.113.13",
    "x-real-ip": "203.0.113.14",
    "x-vercel-forwarded-for": "203.0.113.15",
    "x-vercel-ip-city": "Canaryville",
    "x-vercel-ip-latitude": "40.110611",
    "cookie": "sb=cookie-canary",
    "authorization": "Bearer authorization-canary",
    "x-ofe-proxy-secret": "proxy-canary",
    "x-admin-token": "admin-canary",
    "x-admin-actor": "actor-canary",
    "user-agent": "agent-canary/9",
    "referer": "https://joinalab.com/referer-canary",
    "x-not-invented-yet": "header-canary",
    # "-1" asks the SDK to trace this request whatever the sample rate says.
    "sentry-trace": "771a43a4192642f0b136d5159a501700-1234567890abcdef-1",
    "baggage": "sentry-trace_id=771a43a4192642f0b136d5159a501700,sentry-user_segment=baggage-canary",
}
# The stack trace quotes the source lines around the failing one, so the routes
# below name these values instead of spelling them.
EXC, PARAM, CRUMB = "exc.canary@illinois.edu", "param.canary@illinois.edu", "crumb.canary@illinois.edu"
IP, IPV6, ACCESS_PATH, INPUT = "203.0.113.21", "2001:db8:77::abcd", "/boom?token=token-query-canary", "InputCanary"
ROWS = {"email": "eq.outgoing.canary@illinois.edu", "name": "eq.name-canary"}
USER = {"id": "user-canary", "ip_address": IP}
CANARIES = [
    *(value for name, value in CLIENT_HEADERS.items() if name not in ("sentry-trace", "baggage")),
    "authorization-canary", "cookie-canary", "baggage-canary",
    "body.canary", "query.canary", "exc.canary", "param.canary", "outgoing.canary", "name-canary", "crumb.canary",
    "token-query-canary", "InputCanary", "user-canary", "203.0.113", "2001:db8",
    JWT, JWT.split(".")[2], OPAQUE,
]


class _Memory(Transport):
    def __init__(self):
        super().__init__()
        self.sent: list[bytes] = []

    def capture_envelope(self, envelope):
        self.sent.append(envelope.serialize())

    @property
    def raw(self) -> str:
        return b"\n".join(self.sent).decode()

    def items(self, kind: str) -> list[dict]:
        found = []
        for envelope in self.sent:
            lines = envelope.decode().split("\n")
            found += [json.loads(body) for head, body in zip(lines[1::2], lines[2::2], strict=False)
                      if json.loads(head)["type"] == kind]
        return found


@pytest.fixture
def start(monkeypatch):
    """Initialize as production does, and leave the SDK off again afterwards."""
    previous = sentry_sdk.get_global_scope().client
    real_init = sentry_sdk.init
    monkeypatch.setenv("SENTRY_DSN", "https://key@o0.ingest.sentry.io/1")
    monkeypatch.setenv("SENTRY_RELEASE", RELEASE)
    monkeypatch.delenv("SENTRY_TRACES_SAMPLE_RATE", raising=False)
    observability._sent.clear()

    def begin(**env) -> _Memory:
        for name, value in env.items():
            monkeypatch.setenv(name, value)
        transport = _Memory()
        monkeypatch.setattr(sentry_sdk, "init", lambda **options: real_init(transport=transport, **options))
        assert observability.init_sentry() is True
        return transport

    yield begin
    sentry_sdk.get_client().close()
    sentry_sdk.get_global_scope().set_client(previous)
    # TestClient is httpx: its own requests leave breadcrumbs here.
    sentry_sdk.get_isolation_scope().clear()
    sentry_sdk.get_current_scope().clear()
    observability._sent.clear()


class _Strict(BaseModel):
    gpa: int


def _app() -> FastAPI:
    app = FastAPI()
    app.add_middleware(observability.ReportServerErrors)
    log = logging.getLogger("ofe.observability-test")

    def upstream(request: httpx.Request) -> httpx.Response:
        app.state.outgoing = dict(request.headers)
        return httpx.Response(500)

    @app.post("/boom")
    async def boom(request: Request):
        await request.json()
        sentry_sdk.get_isolation_scope().set_user(USER)
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            await client.get("https://db.test/rest/v1/rows", params=ROWS)
        log.warning("reminder for %s from %s", CRUMB, IPV6)
        logging.getLogger("uvicorn.access").warning('%s - "POST %s" 500', IP, ACCESS_PATH)
        raise RuntimeError(f"boom {EXC} {JWT} {OPAQUE} at {IP}")

    @app.post("/logged")
    async def logged():
        try:
            _Strict(gpa=INPUT)
        except ValueError:
            log.exception("failed for %s with %s", PARAM, JWT)
        log.error("no traceback for %s", PARAM)

    @app.post("/stream")
    async def stream():
        async def body():
            yield b"first"
            raise RuntimeError(f"stream {EXC} {JWT}")
        return StreamingResponse(body())

    @app.post("/raises/{status}")
    async def raises(status: int, request: Request):
        raise HTTPException(status, (await request.json())["detail"])

    @app.post("/answers/{status}")
    async def answers(status: int, request: Request):
        return JSONResponse(await request.json(), status_code=status)

    return app


def _post(path: str, body: dict | None = None, app: FastAPI | None = None):
    client = TestClient(app or _app(), raise_server_exceptions=False)
    return client.post(
        path, json=body or {"email": "body.canary@illinois.edu"}, headers=CLIENT_HEADERS,
        params={"email": "query.canary@illinois.edu", "token": "token-query-canary"},
    )


@pytest.mark.parametrize("rate", ["0", "1"])
@pytest.mark.parametrize("path,events", [("/boom", 1), ("/logged", 2), ("/stream", 1)])
def test_no_canary_leaves(start, path, events, rate):
    transport = start(SENTRY_TRACES_SAMPLE_RATE=rate)
    _post(path)
    assert len(transport.items("event")) == events
    assert len(transport.items("transaction")) == int(rate)
    assert [canary for canary in CANARIES if canary in transport.raw] == []


def test_an_unhandled_error_keeps_what_debugging_needs(start):
    transport = start()
    assert _post("/boom").status_code == 500
    [event] = transport.items("event")
    error = event["exception"]["values"][-1]
    assert (error["type"], error["value"]) == ("RuntimeError", "boom [email] [token] [token] at [ip]")
    assert error["stacktrace"]["frames"][-1]["function"] == "boom"
    assert event["release"] == RELEASE
    assert event["transaction"] == "/boom"
    assert event["request"] == {"method": "POST", "url": "http://testserver/boom"}


def test_an_event_holds_nothing_the_privacy_page_does_not_name(start):
    """The route logs a line and calls another site first; neither is the error."""
    transport = start()
    _post("/boom")
    [event] = transport.items("event")
    assert event["breadcrumbs"] == {"values": []}
    assert event["contexts"].keys() == {"trace"}
    assert not {"user", "extra", "server_name", "modules"} & event.keys()


def test_a_successful_request_sends_nothing(start):
    transport = start()
    _post("/answers/200")
    sentry_sdk.flush()
    assert transport.sent == []


def test_a_request_to_another_site_carries_no_trace_headers(start):
    start()
    app = _app()
    _post("/boom", app=app)
    assert not {"baggage", "sentry-trace"} & app.state.outgoing.keys()


@pytest.mark.parametrize("text,clean", [
    ("[type=int_parsing, input_value='Jane', input_type=str]", "[type=int_parsing, input_value=[redacted], input_type=str]"),
    ("input_value='cut off by the length lim", "input_value=[redacted]"),
    ("Failing row contains (1, Jane Doe).", "Failing row contains [redacted]"),
    ("Error code: 400 - {'message': 'my resume'}", "Error code: 400 - [redacted]"),
    ("Key (name)=(Jane Doe) already exists", "Key (name)=[redacted] already exists"),
    ("could not convert string to float: 'Zhang'", "could not convert string to float: [redacted]"),
    ("invalid literal for int() with base 10: 'Zhang'", "invalid literal for int() with base 10: [redacted]"),
    ('{"name": "Jane Doe", "gpa": 3}', '{"name": "[redacted]", "gpa": 3}'),
    ("rejected: 'cut off by the length lim", "rejected: '[redacted]'"),
    (r"bad line 'it\'s \"mine\" now' here", "bad line '[redacted]' here"),
    ("'NoneType' object has no attribute 'get'", None),
    ("GET https://x.test/a?q=neuro&b=1 failed", "GET https://x.test/a failed"),
    ("https://api.github.com/users/jane-doe/repos", "https://api.github.com/users/[redacted]"),
    ("http://h/api/resume/github/jane-doe", "http://h/api/resume/github/[redacted]"),
    ("to jane%2Bx%40illinois.edu now", "to [email] now"),
    ("with bearer abc.def", "with bearer [token]"),
    ("key sk-proj-abc", "key [token]"),
    ("password: hunter2", "password: [redacted]"),
    ("owner 5f0c1d2e-aaaa-4bbb-8ccc-ddddeeeeffff", "owner [id]"),
    (f"sig {'a1' * 20}", "sig [token]"),
    ("sig Ab3dEf6h-Jk9mNp2r-Tu5wXy8z-Bc4eFg", "sig [token]"),
    ("from 2001:db8::1: refused at 10:20:30", "from [ip] refused at 10:20:30"),
    ("opportunity uiuc-faculty-electrical-engineering-jane-doe-2026", None),
    ("max_tokens=500, sentry 2.60.0", None),
])
def test_redaction_rules(text, clean):
    assert observability._redact({"message": [text]}) == {"message": [clean or text]}


def test_an_event_the_scrubber_cannot_clean_is_dropped(start, monkeypatch):
    def broken(_value):
        raise RuntimeError("scrubber bug")

    transport = start(SENTRY_TRACES_SAMPLE_RATE="1")
    monkeypatch.setattr(observability, "_redact", broken)
    assert _post("/boom").status_code == 500
    assert transport.sent == []


@pytest.mark.parametrize("detail", [
    {"code": "MATCH_BUSY"}, {"code": "export_overloaded"}, {"code": "request_lane_full"},
    {"code": "material_busy"}, {"code": "material_not_configured"}, {"code": "PAYMENT_NOT_OPEN"},
    "URL import is busy. Try again shortly.", "Roadmap service is busy. Try again shortly.",
    "Email service not configured (RESEND_API_KEY / RESEND_FROM_EMAIL unset)",
    "Admin endpoints disabled (ADMIN_TOKEN unset)", "Unsubscribe disabled", "Storage not configured",
    "Data refresh publication is paused pending explicit authorization of the target-only publisher.",
])
@pytest.mark.parametrize("route", ["raises", "answers"])
def test_expected_503s_are_not_reported(start, route, detail):
    transport = start()
    assert _post(f"/{route}/503", {"detail": detail}).status_code == 503
    assert transport.sent == []


@pytest.mark.parametrize("status,detail", [
    (502, "Supabase unreachable: connection refused"), (502, "Email delivery failed"),
    (503, {"code": "material_unavailable"}), (503, {"code": "private_target_unavailable"}),
    (503, {"code": "MATCH_DATA_UNAVAILABLE"}), (503, "URL import timed out. Try again shortly."),
    (504, {"code": "MATCH_TIMEOUT"}), (500, {"code": "export_failed"}),
])
@pytest.mark.parametrize("route", ["raises", "answers"])
def test_an_outage_is_reported_once(start, route, status, detail):
    transport = start()
    assert _post(f"/{route}/{status}", {"detail": detail}).status_code == status
    [event] = transport.items("event")
    text = detail["code"] if isinstance(detail, dict) else detail
    assert text in json.dumps(event)


def test_an_answer_without_a_code_is_named_by_its_path(start):
    transport = start()
    _post("/answers/500", {"detail": {"message": "no code here"}})
    [event] = transport.items("event")
    assert event["message"] == "HTTP 500: /answers/500"


def test_the_readiness_answer_is_not_an_error_report(start):
    transport = start()
    _post("/answers/503", {"ready": False, "reasons": ["corpus_stale"]})
    assert transport.sent == []


def test_a_repeated_error_is_reported_ten_times_a_day(start, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(observability.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(observability, "_day_started", now[0])
    transport = start()

    def repeat():
        for _ in range(15):
            sentry_sdk.capture_message("the same")
        return len(transport.items("event"))

    assert repeat() == 10
    sentry_sdk.capture_message("another")
    assert repeat() == 11
    now[0] += 86400
    assert repeat() == 21


def test_different_errors_share_one_daily_total(start):
    transport = start()
    for number in range(130):
        sentry_sdk.capture_message(f"error {number}")
    assert len(transport.items("event")) == 100


def test_the_limit_is_per_place_not_per_error_type(start):
    transport = start()
    for place in [1] * 12 + [2]:
        try:
            if place == 1:
                raise ValueError("first place")
            raise ValueError("second place")
        except ValueError as exc:
            sentry_sdk.capture_exception(exc)
    values = [event["exception"]["values"][0]["value"] for event in transport.items("event")]
    assert values == ["first place"] * 10 + ["second place"]


@pytest.mark.parametrize("answer,events", [(None, 1), (503, 1), (401, 0)])
def test_an_auth_outage_is_reported_and_a_stale_token_is_not(start, monkeypatch, answer, events):
    """Every signed-in student looks signed out during one, and no route fails."""
    def gotrue(request: httpx.Request) -> httpx.Response:
        if answer is None:
            raise httpx.ConnectError(f"refused for {EXC}")
        return httpx.Response(answer)

    transport = start(SUPABASE_URL="https://db.test", SUPABASE_SERVICE_ROLE_KEY="service-key-canary")
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: client(transport=httpx.MockTransport(gotrue), **kw))
    assert asyncio.run(supabase_auth.authenticated_uid(f"Bearer {JWT}")) is None
    assert len(transport.items("event")) == events
    assert not [canary for canary in (EXC, JWT, "service-key-canary") if canary in transport.raw]


def test_long_text_is_cut_before_the_rules_run(start):
    transport = start()
    sentry_sdk.capture_message("word " * 20_000)
    [event] = transport.items("event")
    assert len(event["message"]) <= 2000


@pytest.mark.parametrize("dsn", [
    "key-canary@o1.ingest.sentry.io/1", '"https://key-canary@o1.ingest.sentry.io/1"',
    "https://o1.ingest.sentry.io/1", "https://key-canary@o1.ingest.sentry.io/project",
])
def test_a_malformed_dsn_turns_reporting_off_and_nothing_else(monkeypatch, caplog, dsn):
    """init_sentry runs while backend.main is imported: raising would stop the API."""
    monkeypatch.setenv("SENTRY_DSN", dsn)
    assert observability.init_sentry() is False
    [record] = caplog.records
    assert (record.levelname, record.getMessage()) == ("ERROR", "Sentry disabled: SENTRY_DSN was rejected (BadDsn).")
    assert "key-canary" not in caplog.text


def test_the_app_adds_the_middleware_only_with_a_dsn():
    code = (
        "from backend import main\n"
        "print([m.cls.__name__ for m in main.app.user_middleware].count('ReportServerErrors'))"
    )
    counts = [
        subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=120,
            env={**os.environ, "SENTRY_DSN": dsn},
        ).stdout.split()[-1]
        for dsn in ("", "key@o1.ingest.sentry.io/1", "http://key@127.0.0.1:9/1")
    ]
    assert counts == ["0", "0", "1"]
