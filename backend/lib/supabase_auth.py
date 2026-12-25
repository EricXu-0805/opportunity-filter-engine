"""Supabase identity resolution: who the caller is, as GoTrue states it.

One GoTrue round-trip: the token is validated by Supabase itself, never
decoded locally. By default every failure degrades to
``None`` instead of a 401: reveal paths must serve the anonymous response
shape on a stale token, not break the page. A route that gates a WRITE passes
``strict=True`` so that "GoTrue did not answer" is not read as "signed out".
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass

import httpx

from backend.lib.release_scope import session_provider_accepted

logger = logging.getLogger(__name__)


class IdentityUnavailable(Exception):
    """GoTrue could not be asked, so the caller is neither signed in nor out."""


@dataclass(frozen=True)
class SessionIdentity:
    """Who the caller is, as GoTrue states it — never as the client claims it.

    ``email`` is populated only for an address GoTrue reports as CONFIRMED.
    An account can hold an unconfirmed address (a typo at sign-up, or someone
    else's address entered deliberately), and mailing that is the same
    unsolicited send this type exists to prevent. Unconfirmed reads as ``None``
    so a caller cannot mistake "we know of an address" for "the account proved
    it owns one".
    """

    uid: str
    email: str | None


async def _session_user(authorization: str | None, *, strict: bool = False) -> dict | None:
    """The GoTrue user behind a bearer token, or ``None``.

    ``None`` covers: missing/malformed header, expired or invalid token,
    Supabase env unconfigured, GoTrue unreachable, a session minted through a
    sign-in provider this release has not accepted, and — critically —
    ANONYMOUS sessions: every guest holds a real token from
    ``signInAnonymously``, so ``is_anonymous`` is what separates a guest from
    a signed-in account.

    One round trip, shared by every caller: the uid and the confirmed address
    come out of the same answer, so no route can end up trusting a uid from one
    validation and an address from another.

    With ``strict``, an answer that does not judge the token raises
    ``IdentityUnavailable`` instead: GoTrue unreachable, a 5xx, a 408 or a 429
    from it or from what stands in front of it, or a 200 whose body is not a
    JSON object.
    """
    if not authorization or not authorization.startswith("Bearer "):
        return None
    token = authorization[len("Bearer "):].strip()
    url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY", "")
    # A token is ASCII. One that is not cannot be sent as a header at all:
    # httpx raises on it, which was a plain-text 500 for every caller.
    if not token or not token.isascii() or not url or not key:
        return None
    try:
        async with httpx.AsyncClient(
            timeout=5.0, trust_env=False, follow_redirects=False,
        ) as client:
            resp = await client.get(
                f"{url}/auth/v1/user",
                headers={"apikey": key, "Authorization": f"Bearer {token}"},
            )
    except httpx.HTTPError as exc:
        # Every signed-in caller now looks signed out, and no route says why.
        logger.error("Supabase auth unreachable: %s", type(exc).__name__)
        if strict:
            raise IdentityUnavailable from exc
        return None
    if resp.status_code >= 500:
        logger.error("Supabase auth answered %s", resp.status_code)
    if resp.status_code != 200:
        if strict and (resp.status_code >= 500 or resp.status_code in (408, 429)):
            raise IdentityUnavailable
        return None
    try:
        user = resp.json()
    except ValueError:
        user = None
    if not isinstance(user, dict):
        if strict:
            raise IdentityUnavailable
        return None
    if user.get("is_anonymous"):
        return None
    if not session_provider_accepted(user):
        return None
    return user if user.get("id") else None


async def authenticated_uid(authorization: str | None) -> str | None:
    """The caller's Supabase uid, or ``None`` for anything but a signed-in account."""
    user = await _session_user(authorization)
    return str(user["id"]) if user else None


async def authenticated_identity(
    authorization: str | None, *, strict: bool = False,
) -> SessionIdentity | None:
    """The caller's uid plus their confirmed address, or ``None``.

    Confirmation is read from GoTrue's own ``email_confirmed_at`` (falling back
    to the legacy ``confirmed_at`` older projects still emit). A present but
    unconfirmed address yields ``SessionIdentity(uid, None)`` rather than a
    refusal, so a route can tell "not signed in" apart from "signed in, no
    address we may write to" and say the right thing to each.
    """
    user = await _session_user(authorization, strict=strict)
    if user is None:
        return None
    email = user.get("email")
    confirmed = user.get("email_confirmed_at") or user.get("confirmed_at")
    usable = (
        email.strip().lower()
        if isinstance(email, str) and email.strip() and confirmed
        else None
    )
    return SessionIdentity(uid=str(user["id"]), email=usable)
