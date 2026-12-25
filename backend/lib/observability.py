"""Optional Sentry wiring for the FastAPI backend.

Activated only when ``SENTRY_DSN`` is set in the environment, so dev /
CI / local-only deploys stay fully offline. The function returns
``True`` when Sentry was actually initialized so callers (and tests)
can branch on it; everything else is a graceful no-op.

Operator setup (one-time):

  1. Create a Python project at https://sentry.io and copy its DSN.
  2. On Render → backend service → Environment, set:
       SENTRY_DSN=https://<key>@oN.ingest.sentry.io/<id>
       SENTRY_ENVIRONMENT=production   (optional; defaults to "production")
       SENTRY_TRACES_SAMPLE_RATE=0.1   (optional; 0.0-1.0; default 0, errors only)
  3. Trigger a redeploy. The next 5xx will land in Sentry.

The privacy page promises masked error diagnostics without request bodies, IP
addresses or cookies. The SDK's own switches do not keep that promise (proxy
headers, query strings and message text still leave), so every event goes
through ``_scrub`` last, and an event it cannot scrub is not sent.
tests/test_observability.py checks the bytes of the envelope.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import time
from collections import Counter
from contextvars import ContextVar

logger = logging.getLogger(__name__)

_DROPPED_KEYS = frozenset({"http.query", "http.fragment", "url.query", "url.fragment"})
# Identifiers the token rule would destroy, and stack traces: source text, no values.
_KEPT_KEYS = frozenset({
    "event_id", "trace_id", "span_id", "parent_span_id", "release", "sdk", "stacktrace",
})


def _ipv6(match: re.Match) -> str:
    text = match.group()
    for candidate in (text, text[:-1]):
        try:
            ipaddress.IPv6Address(candidate)
        except ValueError:
            continue
        return "[ip]"
    return text


def _opaque(match: re.Match) -> str:
    """Redact a key or a signature; an opportunity id is as long, but words and dashes."""
    text = match.group()
    mixed = len(text) >= 32 and re.search(r"[A-Z]", text) and re.search(r"[a-z]", text) and re.search(r"\d", text)
    if mixed or any(
        len(part) >= 24 and re.search(r"\d", part) and re.search(r"[A-Za-z]", part) for part in text.split("-")
    ):
        return "[token]"
    return text


def _quoted(match: re.Match) -> str:
    """Redact a quoted value; a quoted type, field or file name has no space in it."""
    text = match.group()
    return f"{text[0]}[redacted]{text[0]}" if " " in text or len(text) > 80 else text


# In order: a rule may rely on what the ones above it removed.
_REDACTIONS = (
    # Text that quotes a student's own input back: pydantic, Postgres, the model provider, int().
    (re.compile(r"input_value=.*?(?=, input_type=|\Z)", re.S), "input_value=[redacted]"),
    (re.compile(r"(Failing row contains |Error code: \d+ - |could not convert [^:]*: |invalid literal [^:]*: ).*", re.S), r"\1[redacted]"),
    (re.compile(r"(Key \([^)]*\)=)\([^)]*\)"), r"\1[redacted]"),
    # To the end of the line when the length limit cut the closing quote off.
    (re.compile(r"(?<!\w)(['\"])(?:(?!\1)[^\\\n]|\\.)*(?:\1|\\?(?=\n|\Z))"), _quoted),
    (re.compile(r"\?[^\s\"'<>]+"), ""),
    (re.compile(r"((?:github\.com/(?:users|repos)|/resume/github)/)[^\s\"']+"), r"\1[redacted]"),
    (re.compile(r"[\w.+%'-]{1,64}(?:@|%40)[\w.-]+"), "[email]"),
    (re.compile(r"\beyJ[\w.-]+|\bsk-[\w-]+|(?<=bearer )[\w.~+/=-]+", re.I), "[token]"),
    (re.compile(r"((?:token|secret|password|api[_-]?key|authorization|cookie)[\"']?\s*[:=]\s*[\"']?)[^\s\"',;&}]+", re.I),
     r"\1[redacted]"),
    (re.compile(r"\b[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\b", re.I), "[id]"),
    (re.compile(r"[\w-]{24,}"), _opaque),
    (re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?!\d|\.\d)"), "[ip]"),
    (re.compile(r"(?<![\w:])(?=[\da-f]*:)[\da-f:]{3,}", re.I), _ipv6),
)


def _redact(value):
    if isinstance(value, str):
        for pattern, replacement in _REDACTIONS:
            value = pattern.sub(replacement, value)
        return value
    if isinstance(value, dict):
        return {
            key: item if key in _KEPT_KEYS else _redact(item)
            for key, item in value.items() if key not in _DROPPED_KEYS
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _scrub(event: dict, _hint: dict | None = None) -> dict:
    """The event as it may leave. When this raises, the SDK drops the event."""
    request = event.get("request")
    if request:
        event["request"] = {"method": request.get("method"), "url": request.get("url")}
    for key in ("user", "extra", "_meta", "server_name", "modules"):
        event.pop(key, None)
    contexts = event.get("contexts") or {}
    contexts.pop("runtime", None)
    # Copied from the caller's own ``baggage`` header into the envelope header.
    (contexts.get("trace") or {}).pop("dynamic_sampling_context", None)
    return _redact(event)


# The wording of the 503s that are a state, not a failure: a full queue, a feature
# that is off, a setting nobody filled in. A new wording is reported until it is
# added here, and to EXPECTED_503 in frontend/src/lib/error-reporting.ts.
_EXPECTED_503 = re.compile(
    r"busy|overloaded|lane_full|not.configured|payment_not_open|disabled|paused", re.I,
)


def _expected(status: object, detail: object) -> bool:
    text = detail.get("code") if isinstance(detail, dict) else detail
    return status == 503 and bool(_EXPECTED_503.search(str(text)))


# Set by ReportServerErrors, appended to by _before_send. A list, because the
# route runs in tasks that copy the context: they share the object, not a new value.
_request_events: ContextVar[list | None] = ContextVar("ofe_sentry_request_events", default=None)


def _before_send(event: dict, hint: dict) -> dict | None:
    seen = _request_events.get()
    if seen is not None:
        seen.append(True)
    exc = (hint.get("exc_info") or (None, None))[1]
    if _expected(getattr(exc, "status_code", None), getattr(exc, "detail", None)):
        return None
    return _scrub(event)


# The free plan's 5,000 errors a month are shared by the whole organization.
_PER_ERROR_A_DAY = 10
_TOTAL_A_DAY = 100
_sent: Counter = Counter()
_day_started = time.monotonic()


def _below_daily_limit(event: dict, _hint: dict) -> bool:
    """The SDK's ``error_sampler``: the first few of one error a day, then none."""
    global _day_started
    now = time.monotonic()
    if now - _day_started >= 86400:
        _sent.clear()
        _day_started = now
    key = tuple(
        (value.get("type"), tuple(
            (frame.get("abs_path"), frame.get("lineno"))
            for frame in (value.get("stacktrace") or {}).get("frames", ())
        ))
        for value in (event.get("exception") or {}).get("values", ())
    ) or (event.get("logentry") or {}).get("message") or event.get("message")
    if _sent[key] >= _PER_ERROR_A_DAY or _sent.total() >= _TOTAL_A_DAY:
        return False
    _sent[key] += 1
    return True


class ReportServerErrors:
    """Report a 5xx that a route answered itself.

    The SDK sees raised exceptions only. The material, private-import and
    full-target routes turn theirs into a JSON answer, so a Supabase outage
    there would reach the student and nobody else.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        seen: list = []
        status = 0

        async def reporting_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            elif status >= 500 and not seen:
                try:
                    detail = json.loads(message.get("body", b""))["detail"]
                except (ValueError, KeyError, TypeError):
                    detail = None  # /api/ready says "not ready" without one
                if detail and not _expected(status, detail):
                    import sentry_sdk

                    text = (detail.get("code") or scope["path"]) if isinstance(detail, dict) else detail
                    sentry_sdk.capture_message(f"HTTP {status}: {text}", level="error")
                status = 0
            await send(message)

        token = _request_events.set(seen)
        try:
            await self.app(scope, receive, reporting_send)
        finally:
            _request_events.reset(token)


def init_sentry() -> bool:
    """Initialize Sentry if SENTRY_DSN is set; otherwise no-op.

    Idempotent: safe to call multiple times. Returns ``True`` iff
    ``sentry_sdk.init`` was actually invoked.
    """
    dsn = (os.environ.get("SENTRY_DSN") or "").strip()
    if not dsn:
        logger.info("Sentry disabled (SENTRY_DSN unset).")
        return False

    try:
        import sentry_sdk
        from sentry_sdk.scrubber import DEFAULT_DENYLIST, EventScrubber
    except ImportError:
        logger.warning("SENTRY_DSN is set but sentry-sdk is not installed; skipping.")
        return False

    environment = os.environ.get("SENTRY_ENVIRONMENT", "production").strip() or "production"

    try:
        traces_sample_rate = float(os.environ.get("SENTRY_TRACES_SAMPLE_RATE", "0"))
    except ValueError:
        traces_sample_rate = 0.0
    traces_sample_rate = max(0.0, min(1.0, traces_sample_rate))

    release = os.environ.get("SENTRY_RELEASE") or os.environ.get("RENDER_GIT_COMMIT")

    try:
        sentry_sdk.init(
            dsn=dsn,
            environment=environment,
            # Not 0: with a number, a caller's ``sentry-trace: ...-1`` header turns
            # tracing on for its own request. None turns it off.
            traces_sample_rate=traces_sample_rate or None,
            release=release,
            send_default_pii=False,
            # send_default_pii=False alone is NOT enough: the SDK still uploads
            # JSON request bodies up to 10KB ("medium") and local variables from
            # every stack frame by default, so a 5xx on the cold-email / matches
            # endpoints would ship student resumes and profiles to Sentry.
            max_request_body_size="never",
            include_local_variables=False,
            # Our own header (backend/main.py `_visitor_address`): the SDK masks only
            # the names it knows.
            event_scrubber=EventScrubber(denylist=[*DEFAULT_DENYLIST, "x-ofe-proxy-secret"]),
            attach_stacktrace=False,
            # They are our own log lines and the addresses of requests we made, which
            # the privacy page does not name.
            max_breadcrumbs=0,
            # The default is 100,000 characters; the rules in _REDACTIONS run on the event loop.
            max_value_length=2000,
            before_send=_before_send,
            before_send_transaction=_scrub,
            error_sampler=_below_daily_limit,
            # A request count per release is not an error report.
            auto_session_tracking=False,
            # Otherwise every outgoing request, an imported page included, carries our
            # release and DSN key in a ``baggage`` header.
            trace_propagation_targets=[],
        )
    except Exception as exc:
        # This runs while backend.main is imported, so raising would stop the API.
        # BadDsn can quote part of the value, hence the type alone.
        logger.error("Sentry disabled: SENTRY_DSN was rejected (%s).", type(exc).__name__)
        return False
    logger.info(
        "Sentry initialized (environment=%s, traces_sample_rate=%.2f, release=%s).",
        environment,
        traces_sample_rate,
        release or "unset",
    )
    return True
