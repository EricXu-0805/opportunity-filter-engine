"""FastAPI application — wraps existing Python matching engine as a REST API."""

from __future__ import annotations

import asyncio
import hmac
import ipaddress
import logging
import os
import sys
import threading
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

try:
    from dotenv import load_dotenv
    load_dotenv(PROJECT_ROOT / "backend" / ".env")
    load_dotenv(PROJECT_ROOT / ".env")
except ImportError:
    pass

from backend.lib import llm_budget
from backend.lib.build_info import BUILD_VERSION, environment, health_build_fields
from backend.lib.observability import ReportServerErrors, init_sentry
from backend.lib.release_scope import ReleaseFeature, feature_enabled
from backend.lib.request_body import DEFAULT_MAX_REQUEST_BODY_BYTES
from backend.lib.target_actionability import REFUSED_BEFORE_WORK_HEADER

SENTRY_ENABLED = init_sentry()

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import TypeAdapter, ValidationError
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.base import BaseHTTPMiddleware

from backend.routes import (
    admin,
    ai_usage,
    application_materials,
    cold_email,
    import_text,
    import_url,
    matches,
    opportunities,
    ops,
    orders,
    private_cold_email,
    private_import_targets,
    professors,
    push,
    readiness,
    responsiveness,
    resume,
    roadmap,
    saved_searches,
    tailor,
    target_resume_ai,
    target_resume_export,
)
from backend.routes import email as email_routes

# The declared API contract version, re-exported from backend.lib.build_info
# so the version string and the build-provenance fields have one home. This
# name and value are unchanged for existing consumers; it identifies the API
# shape, NOT the deployed code — that is /api/health's release_sha.
API_VERSION = BUILD_VERSION

_rate_buckets: dict[str, list[float]] = defaultdict(list)

CHAT_RATE_KEY = "/api/opportunities/*/chat"
SIMILAR_RATE_KEY = "/api/opportunities/*/similar"

RATE_LIMITS: dict[str, tuple[int, int]] = {
    # Search, filters, favorites and cursor pages are cheap reads over one
    # cached snapshot. Give this interactive view its own budget; longest-
    # prefix resolution keeps the expensive snapshot-creation route below at
    # its tighter scorer limit.
    # A complete exact export can traverse up to 50 pages (5,000 capped
    # favorites / 100 rows). Keep a small margin for the on-screen page while
    # the scorer itself remains protected by its separate single-worker belt.
    "/api/matches/view": (60, 60),
    "/api/matches": (10, 60),
    "/api/cold-email": (15, 60),
    "/api/cold-email/refine": (20, 60),
    "/api/cold-email/variants": (15, 60),
    # Status probe is a cheap GET the modal fires on every open — its generous
    # budget is preserved by longest-prefix matching below (a more specific key
    # always wins over "/api/tailor").
    "/api/tailor/status": (60, 60),
    "/api/tailor": (10, 60),
    "/api/resume/github": (10, 60),
    # Local font parsing/layout is bounded work, although it is not an AI call.
    "/api/resume/full-target/export": (10, 60),
    # Each mailbox has its own cap of three an hour (routes/email.py). These two
    # are per address, which a whole campus can share. Together they allow 40 an
    # hour, under GLOBAL_EMAIL_PER_HOUR, so one address cannot fill that hour.
    "/api/email/send-matches": (20, 3600),
    "/api/email/send-favorites": (20, 3600),
    "/api/import-url": (5, 60),
    "/api/import-text": (5, 60),
    # SEC-2: detail sub-routes under /api/opportunities/{id} used to inherit the
    # loose 60/60 default. The trailing slash scopes this bucket to them while
    # leaving the bare /api/opportunities list/stats on the default.
    # A signed-in detail page reads its record here twice (the page, then the
    # contact section), so 60 is 30 pages.
    "/api/opportunities/": (60, 60),
    # Scores the whole corpus on every call, unlike the record read, and the
    # page renders without it.
    SIMILAR_RATE_KEY: (20, 60),
    # The first also walks the whole corpus; the second builds up to 200 rows on
    # the event loop.
    "/api/opportunities/upcoming": (20, 60),
    "/api/opportunities/batch": (20, 60),
    # The paid chat endpoint gets its OWN per-IP bucket (synthetic key, resolved
    # in _rate_limit_key — no real path starts with it): sharing the
    # /api/opportunities/ bucket let one chatty user exhaust the quota that
    # detail GETs draw on, and vice versa.
    CHAT_RATE_KEY: (15, 60),
    # W15: the admin surface used to inherit the loose 60/60 default despite
    # being the highest-value target on the API — one shared ADMIN_TOKEN
    # guarding reads of student emails/feedback and writes that mutate ticket
    # state. A tighter bucket bounds an online token-guessing run and any
    # runaway ops script, while staying far above what a human operator (or the
    # admin dashboard's polling) generates. Longest-prefix matching scopes it to
    # every /api/admin/* route, mutations included.
    "/api/admin": (30, 60),
    # Readiness is an INFRA probe: it must not share the per-IP DEFAULT (60,60)
    # bucket with user traffic, in either direction. A monitor polling every few
    # seconds would otherwise burn the quota that ordinary reads from the same
    # egress IP draw on, and a burst of user traffic would throttle the probe
    # into reporting an outage that is really a rate limit. The endpoint is cheap
    # (module globals plus one already-cached corpus stat; no artifact read on
    # the unauthenticated path), so a generous ceiling is still a real ceiling.
    "/api/ready": (120, 60),
}
DEFAULT_RATE = (60, 60)
DEFAULT_RATE_KEY = "__default__"
# Both GitHub routes (skills, pull request) spend the 60 unauthenticated
# requests an hour the whole service shares (backend/routes/resume.py). At ten
# arrivals a minute one visitor used all of them in six minutes, so each
# address also gets a third of them an hour. Counted by the route when a
# request really goes to GitHub: an answer from its cache spends nothing.
GITHUB_REQUEST_RATE = (20, 3600)
MAX_RATE_WINDOW = max(DEFAULT_RATE[1], GITHUB_REQUEST_RATE[1], *(window for _, window in RATE_LIMITS.values()))

# SEC-4: resolve the rate bucket by LONGEST matching prefix, not insertion order.
# First-match-wins let "/api/cold-email" shadow "/api/cold-email/refine" (and
# /variants), making those dedicated buckets dead config. Longest-prefix is
# order-independent and removes that footgun.
_RATE_LIMIT_PREFIXES_BY_LEN = sorted(RATE_LIMITS, key=len, reverse=True)


def _rate_limit_key(path: str) -> str:
    """The RATE_LIMITS key governing ``path`` by longest matching prefix.

    Unknown paths deliberately share ``DEFAULT_RATE_KEY``. Returning the raw
    path let an attacker mint unlimited independent buckets (each with its own
    fresh default quota) by changing a path segment, bypassing the default
    ceiling while growing the in-memory map without bound.
    """
    if path.startswith("/api/opportunities/") and path.endswith("/chat"):
        return CHAT_RATE_KEY
    if path.startswith("/api/opportunities/") and path.endswith("/similar"):
        return SIMILAR_RATE_KEY
    for prefix in _RATE_LIMIT_PREFIXES_BY_LEN:
        if path.startswith(prefix):
            return prefix
    return DEFAULT_RATE_KEY


_last_purge = 0.0

# Used only when _visitor_address below has no answer.
# Number of trusted reverse-proxy hops in front of the app. On Render exactly one
# trusted edge proxy sits in front and APPENDS the real client IP to the right of
# any client-supplied X-Forwarded-For, so the trustworthy address is the value
# _TRUSTED_PROXY_HOPS from the RIGHT. The old code took the leftmost value, which
# is fully client-controlled — an attacker rotated it to mint a fresh rate-limit
# bucket per request and bypass every per-IP limit (denial-of-wallet on the
# shared LLM key). Tunable via env if the proxy topology ever changes.
_TRUSTED_PROXY_HOPS = max(1, int(os.environ.get("OFE_TRUSTED_PROXY_HOPS", "1")))


# Our frontend reaches this service through Vercel, so on that path the last
# hops are proxies shared by every visitor and the visitor is the FIRST entry,
# which Vercel writes itself. A direct caller can write any first entry, so it
# is believed only beside this secret: frontend/vercel.json adds it to browser
# calls and frontend/src/lib/api-server.ts to server-rendered reads. Set it on
# Vercel first (docs/RELEASE.md §6). Shorter than 32 characters counts as unset.
PROXY_SECRET = os.environ.get("OFE_PROXY_SECRET", "").strip()


def _visitor_address(request: Request) -> str | None:
    """The visitor's address from a source the visitor cannot write, or None."""
    if len(PROXY_SECRET) < 32:
        return None
    proof = request.headers.get("x-ofe-proxy-secret", "")
    if hmac.compare_digest(proof.encode(), PROXY_SECRET.encode()):
        claimed = request.headers.get("x-forwarded-for", "").split(",")[0]
    else:
        # Written by Cloudflare, in front of Render; a caller cannot set it.
        claimed = request.headers.get("cf-connecting-ip", "")
    try:
        address = ipaddress.ip_address(claimed.strip())
    except ValueError:
        return None
    address = getattr(address, "ipv4_mapped", None) or address
    if address.version == 6:
        # One connection usually holds a whole /64.
        return str(ipaddress.ip_network((address, 64), strict=False))
    return str(address)


def _client_ip(request: Request) -> str:
    visitor = _visitor_address(request)
    if visitor:
        return visitor
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        parts = [p.strip() for p in forwarded.split(",") if p.strip()]
        if parts:
            # Count _TRUSTED_PROXY_HOPS from the right (the hop the trusted proxy
            # appended); clamp to the leftmost when the client sent fewer hops.
            return parts[max(0, len(parts) - _TRUSTED_PROXY_HOPS)]
    real = request.headers.get("x-real-ip", "")
    if real:
        return real.strip()
    return request.client.host if request.client else "unknown"


# Second-tier GLOBAL ceilings across ALL clients — the denial-of-wallet backstop
# that still bounds the bill if per-IP attribution is imperfect or an attacker
# spreads load over many real IPs (botnet). Set generously above real
# single-user load, low enough to cap a runaway OpenRouter spend / Resend quota.
# Per-worker (in-memory); on a multi-worker deploy the effective ceiling is N×,
# still a backstop. Tunable via env.
_global_buckets: dict[str, list[float]] = defaultdict(list)
GLOBAL_LLM_PER_MIN = int(os.environ.get("OFE_GLOBAL_LLM_PER_MIN", "240"))
GLOBAL_EMAIL_PER_HOUR = int(os.environ.get("OFE_GLOBAL_EMAIL_PER_HOUR", "60"))

# The per-minute ceiling above bounds a burst, not a drip: 240/min sustained is
# 345,600 requests a day against a shared provider key. The day ceiling lives in
# backend.lib.llm_budget, counted at the provider boundary rather than here,
# because most requests on the paid paths never reach a provider — the match
# snapshot and the rerank score cache absorb a session's paging and filtering.
# Counting requests here would degrade a working feature while the real bill sat
# near zero. Email needs no day figure: its hourly cap already implies one.


def _llm_degradable(path: str) -> bool:
    """Whether this endpoint has a free answer to fall back on.

    The LLM pass on the matching routes is an ENHANCEMENT: the rule ranking and
    its reasons are computed either way, so when a global ceiling is reached
    these serve that instead of 429. Refusing them would deny a student results
    that cost nothing to produce. Endpoints where the completion IS the product
    — cold email, tailor, chat — still fail closed, because there is nothing
    honest to serve in their place.

    /explain is included with the list for the same reason its docstring gives
    for mirroring the ``llm`` flag: the modal must reach the conclusion the list
    reached. A degraded list beside a 429 modal is the split-brain that contract
    exists to prevent.
    """
    return path in ("/api/matches", "/api/matches/view") or (
        path.startswith("/api/matches/") and path.endswith("/explain")
    )

_LLM_COST_PREFIXES = ("/api/cold-email", "/api/import-url", "/api/import-text")
# Under the cold-email prefix but provider-free: the manual-draft check and the
# deterministic template variants. They keep their per-IP bucket; billing them
# would 429 a student's own draft whenever the AI budget is spent.
_PROVIDER_FREE_PATHS = frozenset({"/api/cold-email/validate", "/api/cold-email/variants"})
_EMAIL_SEND_PATHS = frozenset(
    {
        "/api/email/send-matches",
        "/api/email/send-favorites",
    }
)


# The same adapter FastAPI uses for a ``bool`` query parameter.
_BOOL_QUERY = TypeAdapter(bool)


def _query_flag_true(request: Request, name: str) -> bool:
    """Whether the route's own ``bool`` parameter will read this value as true.

    The match routes declare ``llm: bool``, so FastAPI accepts every spelling
    pydantic does — ``yes``, ``on``, ``y`` and ``t`` as well as ``1`` and
    ``true``. This function decides which requests draw on the paid ceilings,
    and a spelling it fails to recognise is not merely mis-counted: an
    unclassified request skips the whole ceiling block below, so it reaches the
    provider with neither the per-minute bucket nor the day-budget degrade
    applied, while llm_budget still spends. ``?llm=yes`` was an unmetered paid
    path.

    Parsed with the adapter itself rather than a second list of spellings,
    because a second list is a thing that drifts away from the first.
    """
    raw = request.query_params.get(name)
    if raw is None:
        return False
    try:
        return _BOOL_QUERY.validate_python(raw)
    except ValidationError:
        return False


def _billable_class(request: Request, path: str) -> str | None:
    """Which global ceiling this request draws on — "llm", "email", or None for
    the cheap reads (list/stat/detail GETs, status probes) that must never be
    throttled by a global cap."""
    if request.method != "POST":
        return None
    release_feature = _release_feature_for_path(path)
    if release_feature is not None and not feature_enabled(release_feature):
        return None
    if path in _EMAIL_SEND_PATHS:
        return "email"
    if path.startswith("/api/tailor") and not path.startswith("/api/tailor/status"):
        return "llm"
    if path in _PROVIDER_FREE_PATHS:
        return None
    if path.startswith(_LLM_COST_PREFIXES):
        return "llm"
    if path.startswith("/api/opportunities/") and path.endswith("/chat"):
        return "llm"
    # Per-card explain is a paid LLM completion (the compare page fires one per
    # card); the exact "/api/matches" check below misses it. Gap analysis and
    # the plain matches list stay non-billable.
    if path.startswith("/api/matches/") and path.endswith("/explain"):
        if (
            feature_enabled("match_ai_refine")
            and _query_flag_true(request, "llm")
        ):
            return "llm"
        return None
    # /matches/view is the route the results page actually calls, so an AI-on
    # session bills here, not on /matches. Counted per REQUEST, which
    # overcounts: the match snapshot and the rerank score cache absorb most of
    # a session's paging and filtering without a provider call. Overcounting
    # only makes the day backstop conservative — it degrades to the rule
    # ranking sooner than strictly necessary, never later.
    if (
        path in ("/api/matches", "/api/matches/view")
        and feature_enabled("match_ai_refine")
        and _query_flag_true(request, "llm")
    ):
        return "llm"
    return None


def _rate_limited(window: int) -> Response:
    return Response(
        content='{"detail":"Rate limit exceeded. Try again later."}',
        status_code=429,
        media_type="application/json",
        headers={"Retry-After": str(window)},
    )


class _RateSlot:
    """One reservation in a rate bucket, identified by object identity.

    A bare timestamp cannot be refunded safely: two requests arriving in the
    same clock tick produce equal floats, so removing "the" float can retire
    the slot belonging to the request that *succeeded* and leave the refused
    one counted. The slot object is its own token — it defines no ``__eq__``,
    so ``list.remove`` falls back to identity and can only ever drop the entry
    this request appended. Do not add equality to this class.
    """

    __slots__ = ("timestamp",)

    def __init__(self, timestamp: float) -> None:
        self.timestamp = timestamp


# Guards the read-modify-write on both bucket dicts. Only ever held across
# synchronous statements — never across an await.
_rate_lock = threading.Lock()


def _slot_time(entry: object) -> float:
    """Window position of a bucket entry, slot or bare float.

    Tests seed buckets with plain timestamps to simulate a full window, and
    that is a legitimate way to describe "n requests already happened".
    """
    return entry.timestamp if isinstance(entry, _RateSlot) else float(entry)  # type: ignore[arg-type]


def _refused_before_work(response: Response) -> bool:
    """Whether the handler rejected the request without spending anything.

    Consumes the marker as it reads it: the header is an internal channel from
    the refusal site to this middleware, and a client that could see it would
    be reading an undocumented field we never promised to keep.

    Two shapes qualify. 422 is request validation — a malformed email or a
    duplicated id never reaches a provider, a mailbox or the database. And any
    status carrying ``REFUSED_BEFORE_WORK_HEADER``, which refusal sites set
    when they return before the first irreversible step.

    Deliberately not "any 4xx": a 409 raised *after* a provider call has
    already cost real money, and refunding it would uncap spend for a caller
    who simply retries into the same conflict.
    """
    marked = response.headers.get(REFUSED_BEFORE_WORK_HEADER) is not None
    if marked:
        del response.headers[REFUSED_BEFORE_WORK_HEADER]
    return marked or response.status_code == 422


def _release_reservation(bucket: list, slot: _RateSlot) -> None:
    """Return this request's own slot, never someone else's.

    Missing is normal rather than exceptional: a handler slower than the window
    lets a later request's prune retire our slot first, and there is nothing to
    refund once the window has already moved past it.
    """
    try:
        bucket.remove(slot)
    except ValueError:
        pass


def _llm_dispatch_reserver(bucket_key: str, max_requests: int, window: int):
    """A handler's way to pay for each further provider dispatch it fans out.

    Admission reserves one per-IP slot and one global LLM slot per request. A
    route that splits one request into several provider calls (the chunked
    résumé extraction) would otherwise reach the provider eight times on one
    reservation, so each call after the first takes one more slot in BOTH
    buckets, or is not made. Taken just before the dispatch and never refunded:
    by then the call is being paid for.
    """
    def reserve() -> bool:
        now = time.time()
        with _rate_lock:
            own = [t for t in _rate_buckets[bucket_key] if _slot_time(t) > now - window]
            shared = [t for t in _global_buckets["llm"] if _slot_time(t) > now - 60]
            _rate_buckets[bucket_key] = own
            _global_buckets["llm"] = shared
            if len(own) >= max_requests or len(shared) >= GLOBAL_LLM_PER_MIN:
                return False
            own.append(now)
            shared.append(_RateSlot(now))
            return True

    return reserve


def _github_request_reserver(client_ip: str):
    """A GitHub route's way to pay for the request it is about to send."""
    bucket_key = f"{client_ip}:github-requests"
    max_requests, window = GITHUB_REQUEST_RATE

    def reserve() -> bool:
        now = time.time()
        with _rate_lock:
            own = [t for t in _rate_buckets[bucket_key] if _slot_time(t) > now - window]
            _rate_buckets[bucket_key] = own
            if len(own) >= max_requests:
                return False
            own.append(now)
            return True

    return reserve


def _refuse_llm_dispatch() -> bool:
    return False


def _allow_llm_dispatch() -> bool:
    return True


RATE_LIMIT_DISABLED = os.environ.get("OFE_DISABLE_RATE_LIMIT") == "1"


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if RATE_LIMIT_DISABLED:
            request.state.reserve_llm_dispatch = _allow_llm_dispatch
            # Still consume the marker. It is an internal signal between the
            # truth guard and this middleware; leaking it to clients when rate
            # limiting happens to be off would publish an undocumented field
            # that a client could start branching on.
            response = await call_next(request)
            _refused_before_work(response)
            return response

        global _last_purge
        client_ip = _client_ip(request)
        path = request.url.path
        now = time.time()

        if now - _last_purge > 300:
            # Preserve buckets for the longest configured window. The old fixed
            # 120-second cutoff silently reset one-hour quotas (e.g. the 3/3600
            # email sends) on the five-minute cleanup cadence.
            with _rate_lock:
                stale = [
                    k for k, ts in _rate_buckets.items()
                    if not ts or _slot_time(ts[-1]) < now - MAX_RATE_WINDOW
                ]
                for k in stale:
                    del _rate_buckets[k]
                _last_purge = now

        limit_key = _rate_limit_key(path)
        max_requests, window = RATE_LIMITS.get(limit_key, DEFAULT_RATE)
        bucket_key = f"{client_ip}:{limit_key}"
        klass = _billable_class(request, path)
        global_slot = _RateSlot(now)
        global_reserved = False

        # One short critical section covering prune, count and reserve. Split
        # across separate sections, two requests could each pass the count and
        # then both append, admitting max_requests + 1. Nothing here awaits:
        # holding a threading lock across an await would park the event loop
        # while the lock is held. `call_next` is deliberately outside.
        with _rate_lock:
            _rate_buckets[bucket_key] = [
                t for t in _rate_buckets[bucket_key] if _slot_time(t) > now - window
            ]

            if len(_rate_buckets[bucket_key]) >= max_requests:
                return _rate_limited(window)

            # Counted here, before the global decision, because the per-IP
            # bucket counts *arrivals*. Appending after the global check would
            # mean a client hammering a saturated global ceiling accrues
            # nothing per-IP and never reaches its own cap — unmetered abuse
            # for exactly as long as the ceiling stays full.
            _rate_buckets[bucket_key].append(now)

            # Second-tier GLOBAL ceiling on the billable (paid-LLM / email) endpoints:
            # bounds total spend even when the per-IP key is evaded or spread across
            # many real IPs, which the per-IP cap alone cannot.
            if klass is not None:
                gwindow, gmax = (
                    (60, GLOBAL_LLM_PER_MIN) if klass == "llm" else (3600, GLOBAL_EMAIL_PER_HOUR)
                )
                _global_buckets[klass] = [
                    t for t in _global_buckets[klass] if _slot_time(t) > now - gwindow
                ]
                over_window = len(_global_buckets[klass]) >= gmax
                over_day = klass == "llm" and llm_budget.exhausted()
                if over_window or over_day:
                    logger.warning(
                        "Global %s ceiling reached (%s) — %s; possible abuse or viral spike",
                        klass,
                        f"{gmax}/{gwindow}s" if over_window
                        else f"{llm_budget.spent()}/{llm_budget.limit()} completions today",
                        "degrading" if _llm_degradable(path) else "throttling",
                    )
                    if klass == "llm" and _llm_degradable(path):
                        # Through, but told to skip the paid pass. The rule ranking
                        # is a real answer; a 429 is not.
                        request.state.llm_budget_exhausted = True
                    else:
                        return _rate_limited(gwindow)
                else:
                    _global_buckets[klass].append(global_slot)
                    global_reserved = True

        request.state.reserve_llm_dispatch = (
            _llm_dispatch_reserver(bucket_key, max_requests, window)
            if klass == "llm" and global_reserved else _refuse_llm_dispatch
        )
        if limit_key == "/api/resume/github":
            request.state.reserve_github_request = _github_request_reserver(client_ip)
        response = await call_next(request)
        # Refund the GLOBAL ceiling only, and only when nothing was spent. The
        # two buckets measure different things and must not be refunded alike:
        #
        #   per-IP is abuse control. A client hammering closed ids is still
        #   hammering us, and every arriving request costs a lookup. Refunding
        #   it would hand an attacker an unmetered endpoint, so a stream of bad
        #   requests should reach 429 — that is the limiter working.
        #
        #   global is a spend ceiling on paid LLM calls and outbound mail. No
        #   provider was reached, so there is nothing to bill, and holding the
        #   slot would let one client's stale ids exhaust every other user's
        #   budget.
        #
        # Released only where it was actually taken: the degraded-LLM path
        # reserves no global slot, and popping one there would refund a request
        # that a *different* caller is still holding.
        if _refused_before_work(response) and global_reserved:
            with _rate_lock:
                _release_reservation(_global_buckets[klass], global_slot)
        return response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        # Force HTTPS for one year, including subdomains. The backend is only
        # ever served over HTTPS in production (Render), so this prevents a
        # MitM downgrade attack from an attacker on the user's network.
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        # Minimal CSP for an API server: refuse to be embedded in any frame
        # and disallow loading anything cross-origin from API responses
        # themselves. The frontend has its own (looser) CSP via next.config.js.
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; frame-ancestors 'none'; base-uri 'none'"
        )
        path = request.url.path
        if (
            path == "/api/admin"
            or path.startswith("/api/admin/")
            # /api/ready for a different reason than PII: a cached readiness
            # answer is actively dangerous. An intermediary replaying a stored
            # "ready" would keep an instance with a dead corpus in rotation, and
            # replaying a stored 503 would keep a recovered one out. Its
            # authenticated tier is also token-varied, which no shared cache
            # keys on.
            or path == "/api/ready"
            # An order row: what the student bought and their note about a lab.
            or path.rstrip("/") == "/api/orders"
            or path.startswith("/api/orders/")
            or path.rstrip("/") == "/api/private-import-targets"
            or path.startswith("/api/private-import-targets/")
            or path.rstrip("/") in {"/api/tailor/full-target/suggestions", "/api/tailor/full-target/selection-plan", "/api/resume/full-target/export"}
        ):
            # Admin responses can contain student email addresses, feedback
            # text, order rows, and internal notes. The X-Admin-Token custom
            # header is not a cache boundary any shared HTTP cache understands,
            # so make every admin response explicitly non-storable.
            response.headers["Cache-Control"] = "private, no-store, max-age=0"
            response.headers["Pragma"] = "no-cache"
        return response


def _release_feature_for_path(path: str) -> ReleaseFeature | None:
    """Map direct API entry points for dormant features to their release gate."""
    path = path.rstrip("/") or "/"
    if path == "/api/roadmap":
        return "roadmap"
    if path.startswith("/api/matches/") and path.endswith("/gaps"):
        return "roadmap"
    if path.startswith("/api/matches/") and path.endswith("/explain"):
        return "compare"
    if path in {
        "/api/tailor/structure",
        "/api/tailor/renovate",
        "/api/tailor/bullet",
        "/api/tailor/full-target/suggestions",
        "/api/tailor/full-target/selection-plan",
        "/api/resume/full-target/export",
    }:
        return "resume_renovate"
    if path.startswith("/api/private-import-targets/") and path.endswith("/resume-context"):
        return "resume_renovate"
    if path == "/api/chat/models":
        return "ask_ai"
    if path.startswith("/api/opportunities/") and path.endswith("/chat"):
        return "ask_ai"
    if path == "/api/opportunities/responsiveness":
        return "professor_signals"
    if path == "/api/professors/updates":
        return "professor_signals"
    if path == "/api/orders" or path.startswith("/api/orders/"):
        return "payments"
    if path == "/api/admin/orders" or path.startswith("/api/admin/orders/"):
        return "payments"
    return None


class ReleaseScopeMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.method == "OPTIONS":
            return await call_next(request)
        feature = _release_feature_for_path(request.url.path)
        if feature is not None and not feature_enabled(feature):
            return Response(
                content='{"detail":"Not found"}',
                status_code=404,
                media_type="application/json",
            )
        return await call_next(request)


logger = logging.getLogger("ofe.main")


MAX_CONFIGURABLE_REQUEST_BODY_BYTES = 16 * 1024 * 1024
_MIN_CONFIGURABLE_REQUEST_BODY_BYTES = 1024


def _request_body_limit_from_env() -> int:
    """Read a bounded positive body limit, falling back safely on bad config."""
    raw = os.environ.get("OFE_MAX_REQUEST_BODY_BYTES")
    if raw is None:
        return DEFAULT_MAX_REQUEST_BODY_BYTES
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = 0
    if not _MIN_CONFIGURABLE_REQUEST_BODY_BYTES <= value <= MAX_CONFIGURABLE_REQUEST_BODY_BYTES:
        logger.warning(
            "Ignoring invalid OFE_MAX_REQUEST_BODY_BYTES=%r; using %d",
            raw,
            DEFAULT_MAX_REQUEST_BODY_BYTES,
        )
        return DEFAULT_MAX_REQUEST_BODY_BYTES
    return value


def _full_target_body_limit_from_env() -> int:
    """The full-document suggestion route gets its own bounded envelope room."""
    from backend.lib.target_resume_ai_schema import MAX_BODY_BYTES
    return min(_request_body_limit_from_env(), MAX_BODY_BYTES) if os.environ.get("OFE_MAX_REQUEST_BODY_BYTES") else MAX_BODY_BYTES


def _export_body_limit_from_env() -> int:
    """Use the export contract independently of the AI request envelope."""
    from backend.lib.target_resume_export_schema import MAX_BODY_BYTES
    return min(_request_body_limit_from_env(), MAX_BODY_BYTES) if os.environ.get("OFE_MAX_REQUEST_BODY_BYTES") else MAX_BODY_BYTES


def _material_body_limit_from_env() -> int:
    from backend.lib.material_archive_schema import MAX_BODY_BYTES
    return min(_request_body_limit_from_env(), MAX_BODY_BYTES) if os.environ.get("OFE_MAX_REQUEST_BODY_BYTES") else MAX_BODY_BYTES


def _private_target_body_limit_from_env() -> int:
    from backend.lib.private_import_targets_schema import MAX_BODY_BYTES
    return min(_request_body_limit_from_env(), MAX_BODY_BYTES) if os.environ.get("OFE_MAX_REQUEST_BODY_BYTES") else MAX_BODY_BYTES


class _BodyTooLarge(StarletteHTTPException):
    """The cumulative chunked body crossed the limit.

    An HTTPException subclass on purpose: FastAPI's body-reading path
    re-raises HTTPException unchanged (any other exception type is flattened
    into a generic 400 before this middleware could see it), so Starlette's
    exception handler renders the 413. The middleware's own catch below is the
    fallback for body reads outside that machinery.
    """

    def __init__(self):
        super().__init__(status_code=413, detail="Request body too large")


class RequestBodyLimitMiddleware:
    """Reject oversized HTTP bodies before FastAPI/Pydantic buffer them.

    Without a cap, a chunked (or dishonestly-declared) request body buffers
    unbounded inside Starlette's ``Request.body()`` on a 2 GB instance. A
    trustworthy Content-Length is rejected up front without reading a byte;
    multiple or malformed Content-Length headers are rejected as
    request-smuggling ambiguity. Everything else flows straight through to the
    app behind a counting ``receive`` wrapper — no upfront buffering — which
    trips 413 the moment the cumulative chunk size crosses the limit.
    """

    def __init__(self, app, max_bytes: int = DEFAULT_MAX_REQUEST_BODY_BYTES, full_target_max_bytes: int | None = None, export_max_bytes: int | None = None, material_max_bytes: int | None = None, private_target_max_bytes: int | None = None):
        if max_bytes < 1:
            raise ValueError("max_bytes must be positive")
        self.app = app
        self.max_bytes = max_bytes
        self.full_target_max_bytes = full_target_max_bytes or max_bytes
        self.export_max_bytes = export_max_bytes or max_bytes
        self.material_max_bytes = material_max_bytes or max_bytes
        self.private_target_max_bytes = private_target_max_bytes or max_bytes

    @staticmethod
    async def _send_error(send, status: int, *, private_target: bool = False) -> None:
        if private_target:
            body = (b'{"detail":{"code":"private_target_too_large"}}' if status == 413
                    else b'{"detail":{"code":"private_target_invalid_request"}}')
        elif status == 413:
            body = b'{"detail":"Request body too large"}'
        else:
            body = b'{"detail":"Invalid Content-Length"}'
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    # The body may be unread or only partially consumed. Do not
                    # reuse the HTTP/1.x connection with bytes still pending.
                    (b"connection", b"close"),
                ],
            }
        )
        await send(
            {
                "type": "http.response.body",
                "body": body,
                "more_body": False,
            }
        )

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "").rstrip("/")
        private_target = path == "/api/private-import-targets" or path.startswith("/api/private-import-targets/")
        if private_target:
            max_bytes = self.private_target_max_bytes
        elif path in {"/api/tailor/full-target/suggestions", "/api/tailor/full-target/selection-plan"}:
            max_bytes = self.full_target_max_bytes
        elif path == "/api/resume/full-target/export":
            max_bytes = self.export_max_bytes
        elif path in ("/api/application-materials", "/api/contact-materials") and scope.get("method") == "POST":
            max_bytes = self.material_max_bytes
        else:
            max_bytes = self.max_bytes
        content_lengths = [
            value.strip() for name, value in scope.get("headers", []) if name.lower() == b"content-length"
        ]
        if content_lengths:
            # Multiple Content-Length fields are ambiguous even when their
            # values happen to match, and have a history of request-smuggling
            # discrepancies between proxies and application servers.
            if len(content_lengths) != 1:
                await self._send_error(send, 400, private_target=private_target)
                return
            raw_length = content_lengths[0]
            if not raw_length or not raw_length.isdigit() or len(raw_length) > 20:
                await self._send_error(send, 400, private_target=private_target)
                return
            if int(raw_length) > max_bytes:
                await self._send_error(send, 413, private_target=private_target)
                return

        received_bytes = 0
        response_started = False

        async def counting_receive():
            nonlocal received_bytes
            message = await receive()
            if message.get("type") == "http.request":
                received_bytes += len(message.get("body", b"") or b"")
                if received_bytes > max_bytes:
                    raise _BodyTooLarge()
            return message

        async def tracking_send(message):
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _BodyTooLarge:
            if response_started:
                # Too late for a clean 413 — surface the abort instead of
                # corrupting an in-flight response.
                raise
            await self._send_error(send, 413, private_target=private_target)


def _warmup() -> None:
    """Load the opportunity corpus + fit the TF-IDF vectorizer. Without this the
    first user request after a cold start pays the ~1-2s data-load + fit cost."""
    import gc

    from backend.data_loader import load_opportunities, load_opportunities_by_id
    from backend.routes.matches import prepare_match_views
    load_opportunities_by_id()
    # Results-page view rows, so the first ranking does not build them; they
    # join the corpus in the frozen generation below.
    prepare_match_views(load_opportunities())
    # The corpus (~1GB of objects at 126k records) is immutable after load.
    # Freezing moves it to a permanent generation the GC never scans again —
    # cuts every later gen-2 collection from ~1M-object scans to the small
    # per-request population, and keeps the collector from dirtying pages.
    gc.collect()
    gc.freeze()


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    try:
        await asyncio.to_thread(_warmup)
    except Exception as exc:  # never let a warmup hiccup block boot
        logger.warning("Startup warmup failed (will load lazily): %s", exc)
    from backend.lib import material_cleanup
    stop_material_cleanup = asyncio.Event()
    cleanup_task = asyncio.create_task(material_cleanup.run_forever(stop_material_cleanup)) if material_cleanup.configured() else None
    try:
        yield
    finally:
        stop_material_cleanup.set()
        if cleanup_task is not None:
            cleanup_task.cancel()
            try:
                await cleanup_task
            except asyncio.CancelledError:
                pass


app = FastAPI(
    title="JoinALab API",
    description="Personalized research & internship matching for UIUC undergrads",
    version=API_VERSION,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    lifespan=_lifespan,
)

@app.exception_handler(RequestValidationError)
async def safe_profile_validation_error(request: Request, exc: RequestValidationError):
    from backend.lib.profile_validation import (
        safe_profile_validation_detail,
        safe_validation_errors,
        validation_errors_without_values,
    )

    path = request.url.path
    profile_root = path == "/api/matches" or (
        path.startswith("/api/matches/") and path.endswith(("/gaps", "/explain"))
    )
    detail = safe_profile_validation_detail(exc, profile_root=profile_root)
    if detail is not None:
        return JSONResponse(status_code=422, content={"detail": detail})
    profile_consumer = profile_root or path in {
        "/api/matches/view", "/api/tailor", "/api/tailor/renovate", "/api/tailor/bullet", "/api/roadmap",
    } or path.startswith("/api/cold-email") or (
        path.startswith("/api/opportunities/") and path.endswith("/chat")
    )
    if profile_consumer:
        # A parent model validator (e.g. duplicate renovation section IDs)
        # can attach the entire request to an error at body root. Keep the
        # standard error-list shape without reflecting its profile or text.
        return JSONResponse(status_code=422, content={"detail": safe_validation_errors(exc)})
    return JSONResponse(status_code=422, content={"detail": validation_errors_without_values(exc)})


app.add_middleware(
    RequestBodyLimitMiddleware,
    max_bytes=_request_body_limit_from_env(),
    full_target_max_bytes=_full_target_body_limit_from_env(),
    export_max_bytes=_export_body_limit_from_env(),
    material_max_bytes=_material_body_limit_from_env(),
    private_target_max_bytes=_private_target_body_limit_from_env(),
)
app.add_middleware(RateLimitMiddleware)
app.add_middleware(ReleaseScopeMiddleware)
app.add_middleware(SecurityHeadersMiddleware)
if SENTRY_ENABLED:
    app.add_middleware(ReportServerErrors)

_FIRST_PARTY_ORIGINS = ["https://joinalab.com", "https://www.joinalab.com"]
# The Next.js dev server. Granted only outside production: on Render
# (RENDER=true, which build_info.environment() reports as "render") or where
# OFE_ENVIRONMENT says "production", the frontend is served from the
# first-party domains above, and no page on a localhost port is part of it.
_LOCAL_DEV_ORIGINS = ["http://localhost:3000", "http://127.0.0.1:3000"]


def _cors_allow_origins() -> list[str]:
    """The origins granted credentialed CORS in this process's environment."""
    if environment().strip().lower() in {"render", "production"}:
        return list(_FIRST_PARTY_ORIGINS)
    return [*_LOCAL_DEV_ORIGINS, *_FIRST_PARTY_ORIGINS]


app.add_middleware(
    CORSMiddleware,
    # Whitelist first-party origins only — NO .vercel.app regex. Every real
    # deploy (production on joinalab.com, and *.vercel.app previews) reaches
    # the API same-origin through the Next.js `/api` rewrite proxy, so the
    # browser never makes a cross-origin call to this backend and no
    # .vercel.app origin needs a CORS grant. A regex on .vercel.app would be
    # squattable anyway: Vercel project names are free-form, so an attacker
    # can register a project whose auto-assigned production domain matches
    # any pattern we could write (incl. one carrying our team slug).
    allow_origins=_cors_allow_origins(),
    allow_credentials=True,
    # PATCH is here for the admin ticket-lifecycle route (W15). Without it a
    # cross-origin admin call from a first-party origin fails preflight, so the
    # route would look broken in exactly the NEXT_PUBLIC_API_URL → Render
    # configuration the X-Admin-Token grant below already anticipates.
    # PUT is the private-import save (savePrivateImportTarget); without it that
    # save fails preflight in the same cross-origin configuration.
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    # X-Admin-Actor is the self-declared operator label (see admin.require_admin).
    allow_headers=["Content-Type", "Authorization", "X-Admin-Token", "X-Admin-Actor"],
    expose_headers=["x-ofe-export-request", "x-ofe-document-signature", "x-ofe-export-signature", "x-ofe-export-template", "Content-Disposition", "x-ofe-material-id", "x-ofe-material-record", "x-ofe-material-sha256"],
)

app.include_router(matches.router, prefix="/api", tags=["matches"])
app.include_router(roadmap.router, prefix="/api", tags=["roadmap"])
# Before opportunities: its static /opportunities/responsiveness path would
# otherwise be swallowed by the dynamic /opportunities/{opportunity_id} route.
app.include_router(responsiveness.router, prefix="/api", tags=["responsiveness"])
app.include_router(opportunities.router, prefix="/api", tags=["opportunities"])
app.include_router(cold_email.router, prefix="/api", tags=["cold-email"])
app.include_router(tailor.router, prefix="/api", tags=["tailor"])
app.include_router(target_resume_ai.router, prefix="/api", tags=["tailor"])
app.include_router(target_resume_export.router, prefix="/api", tags=["resume"])
app.include_router(application_materials.router, prefix="/api", tags=["materials"])
app.include_router(private_import_targets.router, prefix="/api", tags=["private-imports"])
app.include_router(private_cold_email.router, prefix="/api", tags=["private-email"])
app.include_router(resume.router, prefix="/api", tags=["resume"])
app.include_router(push.router, prefix="/api", tags=["push"])
app.include_router(admin.router, prefix="/api", tags=["admin"])
app.include_router(email_routes.router, prefix="/api", tags=["email"])
app.include_router(import_url.router, prefix="/api", tags=["import-url"])
app.include_router(import_text.router, prefix="/api", tags=["import-text"])
app.include_router(saved_searches.router, prefix="/api", tags=["saved-searches"])
app.include_router(orders.router, prefix="/api", tags=["orders"])
app.include_router(ai_usage.router, prefix="/api", tags=["ai-usage"])
app.include_router(professors.router, prefix="/api", tags=["professors"])
app.include_router(ops.router, prefix="/api", tags=["ops"])
app.include_router(readiness.router, prefix="/api", tags=["readiness"])


# LIVENESS, unchanged and deliberately unconditional: "this process is answering
# HTTP". Three consumers depend on exactly this shape and on it never failing for
# a data reason — the frontend's wakeBackend, playwright.config's webServer gate,
# and test_async_route_isolation (which asserts it answers while a blocking call
# holds the bounded executor). READINESS — corpus loaded, matcher artifacts bound
# to the current generation, refresh not stale — is /api/ready, which returns 503
# when any of that is false. Do not merge the two.
@app.get("/api/health")
async def health_check():
    # "status" and "version" are load-bearing for three existing consumers
    # (frontend wakeBackend, the Playwright webServer readiness gate, and
    # tests/test_async_route_isolation) — their shape stays exactly as it was.
    # The added keys answer "what SHA is actually serving this?", which
    # API_VERSION never could: it is a hand-maintained string. Build metadata
    # only (commit, host label, process start) — no secrets, no env inventory.
    return {"status": "ok", "version": API_VERSION, **health_build_fields()}
