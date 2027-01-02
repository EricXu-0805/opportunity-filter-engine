"""One account's AI allowance: hold before the provider is called, settle once after.

Off unless ``OFE_AI_LEDGER`` is set (``trial``: for one account), and then ``begin`` returns ``None`` and
``metered`` only awaits the work. The state lives in Postgres
(20270101120000_ai_usage_ledger.sql); this module decides who may start, what
counts as success, and what the caller is told.

A hold that cannot be taken refuses the request, so an outage is never a free
run. A settlement that cannot be written is logged and its hold left to expire,
so an outage never costs a student a finished draft.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import uuid
from collections.abc import Awaitable, Callable
from typing import TypeVar

import httpx
from fastapi import HTTPException
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from backend.lib import ai_pricing as pricing
from backend.lib.llm import USAGE_LOG
from backend.lib.supabase_auth import IdentityUnavailable, SessionIdentity, authenticated_identity
from backend.lib.target_actionability import prework_refusal

T = TypeVar("T")

logger = logging.getLogger("ofe.ai_ledger")

_TIMEOUT_SECONDS = 5.0
_MAX_REQUEST_COST_USD = 1000

# The operated account ``OFE_AI_LEDGER=trial`` is for: the SHA-256 of its uid, a random UUID.
_TRIAL_UID_SHA256 = "71b982a33074ecbd4dd43a6bd2d179491451dc307df131be946bc5de8e0acf20"

# Chinese, Japanese and Korean are written without spaces: each character counts as a word.
_CJK = "\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af"
_WORD_RE = re.compile(rf"[{_CJK}]|[^\W{_CJK}]+(?:['’][^\W{_CJK}]+)*")


class LedgerUnavailable(Exception):
    """The ledger did not give an answer that can be acted on."""


def is_trial_account(uid: str) -> bool:
    return hmac.compare_digest(hashlib.sha256(uid.encode()).hexdigest(), _TRIAL_UID_SHA256)


def _claims_trial_account(authorization: str | None) -> bool:
    """What the token says, unchecked: enough to ask more of a request, never to allow one."""
    try:
        payload = (authorization or "").split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        return is_trial_account(str(claims["sub"]))
    except (IndexError, KeyError, TypeError, ValueError, RecursionError):
        return False


def enabled(authorization: str | None) -> bool:
    """On for this caller. ``trial`` is on for the trial account alone, to walk it before everyone has it."""
    setting = os.environ.get("OFE_AI_LEDGER", "").strip().lower()
    return setting in {"1", "true"} or (setting == "trial" and _claims_trial_account(authorization))


def _refusal(status_code: int, code: str, message: str, *, retryable: bool = False) -> HTTPException:
    return prework_refusal(status_code, {"code": code, "message": message, "retryable": retryable})


def _unavailable() -> HTTPException:
    return _refusal(503, "AI_LEDGER_UNAVAILABLE", "Your AI allowance could not be checked. Try again shortly.",
                    retryable=True)


def _sign_in_required() -> HTTPException:
    return _refusal(401, "SIGN_IN_REQUIRED", "Sign in with a confirmed email address to use this.")


_HOLD_REFUSALS: dict[str, Callable[[], HTTPException]] = {
    "identity_refused": _sign_in_required,
    "exhausted": lambda: _refusal(402, "AI_ALLOWANCE_USED", "Your AI allowance is used up."),
    "no_parent": lambda: _refusal(
        402, "AI_EDIT_PARENT_REQUIRED", "This edit does not belong to an AI draft made with your account."),
    "steps_limit": lambda: _refusal(
        429, "AI_STEPS_LIMIT", "Too many résumés today without a finished rewrite."),
    "in_progress": lambda: _refusal(
        409, "AI_ACTION_IN_PROGRESS", "This is already being generated.", retryable=True),
    "finished": lambda: _refusal(409, "AI_ACTION_FINISHED", "This draft is finished. Start a new one."),
    "conflict": lambda: _refusal(409, "AI_ACTION_CONFLICT", "This action id was used for something else."),
}


def _request(function: str, arguments: dict) -> dict:
    url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    if not url or not key:
        raise LedgerUnavailable("not configured")
    return {"url": f"{url}/rest/v1/rpc/{function}", "json": arguments,
            "headers": {"apikey": key, "Authorization": f"Bearer {key}"}}


def _answer(response: httpx.Response) -> dict:
    try:
        body = response.json() if response.status_code == 200 else None
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise LedgerUnavailable(f"status {response.status_code}")
    return body


async def _rpc(function: str, arguments: dict) -> dict:
    request = _request(function, arguments)
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT_SECONDS, trust_env=False, follow_redirects=False) as client:
            return _answer(await client.post(**request))
    except httpx.HTTPError as exc:
        raise LedgerUnavailable(type(exc).__name__) from exc


async def signed_in(authorization: str | None) -> SessionIdentity:
    """The account behind the token, with a confirmed address; 401, or 503 when nobody could say."""
    unchecked = _refusal(503, "SIGN_IN_UNCHECKED", "Your sign-in could not be checked. Try again shortly.",
                         retryable=True)
    # Without these the lookup answers None, which would read as signed out.
    if not os.environ.get("SUPABASE_URL") or not os.environ.get("SUPABASE_SERVICE_ROLE_KEY"):
        raise unchecked
    try:
        identity = await authenticated_identity(authorization, strict=True)
    except IdentityUnavailable as exc:
        raise unchecked from exc
    if identity is None or identity.email is None:
        raise _sign_in_required()
    return identity


class _Usage(list):
    """A USAGE_LOG that still reports after its action has settled.

    A timed-out request stops waiting, but its thread keeps calling the
    provider. What that uses is added to the action's recorded cost.
    """

    def __init__(self, late: Callable[[dict], None]) -> None:
        super().__init__()
        self._late = late
        self._lock = threading.Lock()
        self._closed = False

    def append(self, entry: dict) -> None:
        with self._lock:
            if not self._closed:
                super().append(entry)
                return
        self._late(entry)

    def close(self) -> dict:
        with self._lock:
            self._closed = True
            return _cost(self)


def _is_charge(value: object) -> bool:
    """The provider writes this field. NaN, infinity and anything no single request costs are not a charge."""
    return type(value) in (int, float) and 0 <= value <= _MAX_REQUEST_COST_USD


def _cost(entries: list[dict]) -> dict:
    """The stated charges, and how many requests stated none: an unknown cost is not a zero."""
    requests = [entry for entry in entries if "model" in entry]
    stated = [entry["cost"] for entry in requests if _is_charge(entry.get("cost"))]
    return {"p_cost_usd": round(sum(stated), 6) if stated else None, "p_unpriced": len(requests) - len(stated)}


# The loop keeps only a weak reference to a task, and a closed tab drops the other one.
_running: set[asyncio.Task] = set()


def _finished(task: asyncio.Task) -> None:
    _running.discard(task)
    if not task.cancelled():
        # Nobody is left to read it when the client has gone.
        task.exception()


class Action:
    """One admitted request: a hold to settle, or a free run of an action already charged."""

    def __init__(self, uid: str, action_id: str, hold: dict) -> None:
        self.uid = uid
        self.action_id = action_id
        self.usage = _Usage(self._record_late)
        self._hold_id = hold.get("hold_id")
        self._source = hold["source"]
        self._cents = hold["cents"]
        self._outcome = "free" if self._hold_id is None else "unsettled"

    @property
    def receipt(self) -> dict:
        return {"action_id": self.action_id, "outcome": self._outcome, "source": self._source,
                "cents": self._cents if self._outcome == "charged" else 0}

    def start(self, work: Callable[[], Awaitable[T]], earned: Callable[[T], bool]) -> asyncio.Task[T]:
        """Run ``work`` and settle in a task of its own, so neither depends on who is still waiting."""
        task = asyncio.create_task(self._run(work, earned))
        _running.add(task)
        task.add_done_callback(_finished)
        return task

    async def _run(self, work: Callable[[], Awaitable[T]], earned: Callable[[T], bool]) -> T:
        USAGE_LOG.set(self.usage)
        outcome = "released"
        try:
            result = await work()
            if earned(result):
                outcome = "charged"
            return result
        finally:
            await self._settle(outcome)

    def _settlement(self, outcome: str | None, cost: dict) -> dict:
        return {"p_owner": self.uid, "p_action": self.action_id, "p_hold": self._hold_id, "p_outcome": outcome, **cost}

    async def _settle(self, outcome: str) -> None:
        held = self._hold_id is not None
        try:
            answer = await _rpc("ai_ledger_settle", self._settlement(outcome if held else None, self.usage.close()))
        except LedgerUnavailable as exc:
            logger.error("ai ledger: %s not recorded for action %s (%s)", outcome, self.action_id, exc)
            return
        if held and answer.get("applied") is True:
            self._outcome = outcome
        elif held:
            logger.error("ai ledger: %s did not apply to action %s", outcome, self.action_id)

    def _record_late(self, entry: dict) -> None:
        # Called inside llm.chat_completion, on its thread: an error raised
        # here would read as a failed request there and be sent again.
        if "model" not in entry:
            return
        try:
            with httpx.Client(timeout=_TIMEOUT_SECONDS, trust_env=False, follow_redirects=False) as client:
                _answer(client.post(**_request("ai_ledger_settle", self._settlement(None, _cost([entry])))))
        except Exception as exc:  # noqa: BLE001
            logger.error("ai ledger: late cost not recorded for action %s (%s)", self.action_id, type(exc).__name__)


async def begin(
    route: str, authorization: str | None, action_id: uuid.UUID | None, *,
    opportunity_id: str | None = None, parent_action_id: uuid.UUID | None = None,
) -> Action | None:
    """Admit one request of ``route`` (its full path in ai_pricing.ROUTE_CLASSES), or refuse it.

    Call it after the request and its target are validated and before any
    provider work, and hand the result to ``metered``.
    """
    if not enabled(authorization):
        return None
    identity = await signed_in(authorization)
    if action_id is None:
        # The page does not know the ledger is on: it has shown no price, and
        # its retry could not be told from a new action.
        raise _refusal(409, "AI_ACTION_ID_REQUIRED", "Reload to see what this uses, then start it again.")
    kind = pricing.ROUTE_CLASSES[route]
    action = str(action_id)
    arguments = {
        "p_owner": identity.uid, "p_action": action, "p_opportunity_id": opportunity_id,
        "p_price_cents": pricing.PRICE_CENTS[kind], "p_gift_emails": pricing.GIFT_EMAILS_PER_MONTH,
        "p_gift_resumes": pricing.GIFT_RESUMES_PER_MONTH, "p_hold_seconds": pricing.HOLD_SECONDS,
        "p_free_runs": pricing.FREE_RUNS[kind],
    }
    try:
        if kind == "edit":
            hold = await _rpc("ai_ledger_hold_edit", {
                **arguments, "p_parent": str(parent_action_id) if parent_action_id else None,
                "p_parent_kind": pricing.EDIT_PARENTS[route], "p_included": pricing.INCLUDED_EDITS})
        else:
            hold = await _rpc("ai_ledger_hold", {
                **arguments, "p_kind": kind,
                "p_free_hours": pricing.RESUME_FREE_HOURS if kind == "resume" else None,
                "p_max_runs": pricing.RESUME_RUNS if kind == "resume" else None,
                "p_max_uncharged": pricing.UNCHARGED_RESUMES_PER_DAY if kind == "resume" else None})
    except LedgerUnavailable as exc:
        logger.error("ai ledger: hold failed (%s)", exc)
        raise _unavailable() from exc
    if hold.get("result") in ("held", "free"):
        return Action(identity.uid, action, hold)
    refusal = _HOLD_REFUSALS.get(hold.get("result"))
    raise refusal() if refusal else _unavailable()


def require_draft(text: str, authorization: str | None) -> None:
    """Refuse, while the ledger is on, an edit of something that is not a draft yet."""
    if enabled(authorization) and len(_WORD_RE.findall(text)) < pricing.MIN_EDIT_WORDS:
        raise _refusal(422, "AI_EDIT_NEEDS_DRAFT",
                       "This draft is too short for an AI edit.")


async def metered(action: Action | None, work: Callable[[], Awaitable[T]], earned: Callable[[T], bool]) -> T:
    """``work`` under ``action``: charged when ``earned`` says the result is one, released otherwise."""
    if action is None:
        return await work()
    return await asyncio.shield(action.start(work, earned))


def with_receipt(payload, action: Action | None):
    """The route's answer plus ``ai_usage``; untouched when there is no action."""
    if action is None:
        return payload
    return JSONResponse({**jsonable_encoder(payload), "ai_usage": action.receipt})


async def summary(authorization: str | None) -> dict:
    if not enabled(authorization):
        return {"enabled": False}
    identity = await signed_in(authorization)
    try:
        state = await _rpc("ai_ledger_summary", {
            "p_owner": identity.uid, "p_gift_emails": pricing.GIFT_EMAILS_PER_MONTH,
            "p_gift_resumes": pricing.GIFT_RESUMES_PER_MONTH, "p_actions": pricing.RECENT_ACTIONS_SHOWN,
            "p_free_email_runs": pricing.FREE_RUNS["email"], "p_free_edit_runs": pricing.FREE_RUNS["edit"],
            "p_free_hours": pricing.RESUME_FREE_HOURS, "p_max_runs": pricing.RESUME_RUNS})
    except LedgerUnavailable as exc:
        logger.error("ai ledger: summary failed (%s)", exc)
        raise _unavailable() from exc
    result = state.pop("result", None)
    if result != "ok":
        raise _sign_in_required() if result == "identity_refused" else _unavailable()
    return {"enabled": True, **state, "included_edits": pricing.INCLUDED_EDITS, "prices_cents": pricing.PRICE_CENTS,
            "free_repeats": {**pricing.FREE_RUNS, "resume": pricing.RESUME_RUNS - 1}}
