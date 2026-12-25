"""Concierge manual-payment order endpoints.

User path: a signed-in account POSTs /orders with a package id and the server
writes the pending row, at the price in payments.PACKAGE_CATALOG. Migration 026
took the orders table away from the browser roles, so every read and write of
it goes through here with the service role: GET /orders/mine lists the caller's
own orders, POST /orders/{id}/cancel withdraws one that is still pending, and
POST /orders/{id}/mark-paid-claimed says the caller has paid. No route lets a
caller move their own row to 'paid'. The caller is authenticated by handing
their Supabase access token to GoTrue (backend/lib/supabase_auth.py), which
returns the uid the order must belong to; a guest session is not an account.

Operator path: /admin/orders list + /admin/orders/{id}/confirm behind the
X-Admin-Token pattern from admin.py; confirm applies the 'manual' channel
adapter (backend/lib/payments.py).
"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta

import httpx
from fastapi import APIRouter, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.lib import payments
from backend.lib.request_body import SMALL_BOUNDS, BoundedJSONRoute, json_body_bounds, known_keys
from backend.lib.supabase_auth import (
    IdentityUnavailable,
    SessionIdentity,
    authenticated_identity,
)
from backend.routes.admin import _authenticate
from backend.routes.push import _required_env

router = APIRouter(route_class=BoundedJSONRoute)

# \Z, not $: `$` also matches before a trailing newline.
_UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z"
)
# Postgres text cannot hold NUL, and the note is read by a person: no control
# characters but the ones a textarea makes.
_NOTE_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

ORDER_STATUSES = ("pending", "awaiting_confirm", "paid", "cancelled", "refunded")
# An order the student has not finished or withdrawn. One at a time: a second
# pending row would be a second amount to pay with nothing to tell them apart.
OPEN_ORDER_STATUSES = ("pending", "awaiting_confirm")
MAX_ORDER_NOTE_CHARACTERS = 1000
# Creating and cancelling is free, so one account could fill the operator's
# inbox with rows. Ten a day is far above any real use.
MAX_ORDERS_PER_DAY = 10
MAX_OWN_ORDERS_LISTED = 20
# What an account may read of its own order. `device_id` is the caller's own
# uid and stays out; nothing else is on the row.
_OWN_ORDER_FIELDS = (
    "id", "package", "amount_cents", "currency", "status", "channel", "note",
    "created_at", "paid_at",
)


class CreateOrderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    _known_keys = model_validator(mode="before")(known_keys)

    # The package id only. The amount and currency are read from
    # payments.PACKAGE_CATALOG, never from the request.
    package: str = Field(..., max_length=64)
    # Which professor or lab the order is for. Nothing else on the row says.
    note: str = Field(..., max_length=MAX_ORDER_NOTE_CHARACTERS)


def _supabase_env() -> tuple[str, dict]:
    env_result = _required_env(["SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"])
    if isinstance(env_result, tuple):
        raise HTTPException(status_code=503, detail="Storage not configured")
    env = env_result
    supabase_url = env["SUPABASE_URL"].rstrip("/")
    headers = {
        "apikey": env["SUPABASE_SERVICE_ROLE_KEY"],
        "Authorization": f"Bearer {env['SUPABASE_SERVICE_ROLE_KEY']}",
        "Content-Type": "application/json",
    }
    return supabase_url, headers


async def _fetch_order(
    client: httpx.AsyncClient, supabase_url: str, headers: dict, order_id: str,
) -> dict | None:
    resp = await client.get(
        f"{supabase_url}/rest/v1/orders",
        params={"id": f"eq.{order_id}", "select": "*", "limit": "1"},
        headers=headers,
    )
    resp.raise_for_status()
    rows = resp.json()
    # An answer that is not rows is not "no such order".
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise HTTPException(status_code=502, detail="Order storage returned an invalid response")
    return rows[0] if rows else None


def _require_transition_row(
    response: httpx.Response,
    *,
    order_id: str,
    expected_status: str,
) -> dict:
    """Prove that a conditional PostgREST PATCH changed exactly one row."""
    rows = response.json()
    if not isinstance(rows, list):
        raise HTTPException(
            status_code=502,
            detail="Order storage returned an invalid transition response",
        )
    # PostgREST returns HTTP 200 plus [] when a concurrent transition makes the
    # old-state predicate match zero rows. Never turn that into a false success.
    if not rows:
        raise HTTPException(
            status_code=409,
            detail="Order status changed concurrently; refresh and try again",
        )
    if (
        len(rows) != 1
        or not isinstance(rows[0], dict)
        or str(rows[0].get("id")).lower() != order_id.lower()
        or rows[0].get("status") != expected_status
    ):
        raise HTTPException(
            status_code=502,
            detail="Order storage returned an invalid transition response",
        )
    return rows[0]


def _refusal(status_code: int, code: str, message: str) -> HTTPException:
    """A refusal the order page words itself; frontend/src/lib/api.ts reads `code`."""
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, "retryable": False},
    )


def _own_order(row: dict) -> dict:
    return {field: row.get(field) for field in _OWN_ORDER_FIELDS}


async def _signed_in(authorization: str | None) -> SessionIdentity:
    """The signed-in account behind the token. A guest session is not one."""
    try:
        identity = await authenticated_identity(authorization, strict=True)
    except IdentityUnavailable as e:
        # Not a 401: the token was never judged, and the page would tell a
        # signed-in student to sign in again.
        raise HTTPException(
            status_code=503,
            detail={
                "code": "SIGN_IN_UNCHECKED",
                "message": "Your sign-in could not be checked",
                "retryable": True,
            },
        ) from e
    if identity is None:
        raise _refusal(401, "SIGN_IN_REQUIRED", "Sign in to manage your orders")
    return identity


async def _own_rows(
    client: httpx.AsyncClient, supabase_url: str, headers: dict, uid: str, **filters: str,
) -> list[dict]:
    try:
        resp = await client.get(
            f"{supabase_url}/rest/v1/orders",
            params={"device_id": f"eq.{uid}", "order": "created_at.desc", **filters},
            headers=headers,
        )
        resp.raise_for_status()
        rows = resp.json()
    except (httpx.HTTPError, ValueError) as e:
        raise HTTPException(status_code=502, detail="Order storage unreachable") from e
    # A row that is not an object is not "no row": the two reads before an
    # insert must not take an answer they cannot read for an empty one.
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise HTTPException(status_code=502, detail="Order storage returned an invalid response")
    return rows


@router.get("/orders/mine")
async def my_orders(authorization: str | None = Header(default=None)):
    """The caller's own orders, newest first."""
    supabase_url, headers = _supabase_env()
    identity = await _signed_in(authorization)
    async with httpx.AsyncClient(
        timeout=15.0, trust_env=False, follow_redirects=False,
    ) as client:
        rows = await _own_rows(
            client, supabase_url, headers, identity.uid,
            select=",".join(_OWN_ORDER_FIELDS), limit=str(MAX_OWN_ORDERS_LISTED),
        )
    return {"orders": [_own_order(row) for row in rows]}


@router.post("/orders")
@json_body_bounds(SMALL_BOUNDS)
async def create_order(
    req: CreateOrderRequest,
    authorization: str | None = Header(default=None),
):
    """A signed-in account opens one pending order at the catalog price."""
    offer = payments.PACKAGE_CATALOG.get(req.package)
    if offer is None:
        raise HTTPException(status_code=400, detail="Unknown package")
    note = req.note.strip()
    # A note with no letter or digit names nobody. The usual notes that look
    # blank go the same way: a zero-width space survives strip() and would
    # reach the person who prepares the order as an empty line.
    if not any(character.isalnum() for character in note):
        raise _refusal(400, "NOTE_REQUIRED", "Say which professor or lab the order is for")
    if _NOTE_CONTROL_RE.search(note):
        raise HTTPException(status_code=400, detail="The note holds a control character")

    supabase_url, headers = _supabase_env()
    identity = await _signed_in(authorization)
    # The work is delivered by email, and the confirmation of payment is too.
    if identity.email is None:
        raise _refusal(
            409, "EMAIL_NOT_CONFIRMED",
            "Confirm your account's email address before ordering",
        )

    try:
        row = payments.create_order(
            "manual",
            device_id=identity.uid,
            package=req.package,
            amount_cents=offer["amount_cents"],
            currency=offer["currency"],
            note=note,
        )
    except NotImplementedError as e:
        # `payments` is open and the channel that takes the money is not.
        raise _refusal(503, "PAYMENT_NOT_OPEN", "Payment is not open yet") from e

    async with httpx.AsyncClient(
        timeout=15.0, trust_env=False, follow_redirects=False,
    ) as client:
        # Two requests at once can both pass these reads. The second row is one
        # more pending order the student can cancel; no money moves on a read.
        open_rows = await _own_rows(
            client, supabase_url, headers, identity.uid,
            select="id", status=f"in.({','.join(OPEN_ORDER_STATUSES)})", limit="1",
        )
        if open_rows:
            raise _refusal(409, "OPEN_ORDER_EXISTS", "You already have an open order")
        cutoff = (datetime.now(UTC) - timedelta(hours=24)).isoformat()
        recent = await _own_rows(
            client, supabase_url, headers, identity.uid,
            select="id", created_at=f"gte.{cutoff}", limit=str(MAX_ORDERS_PER_DAY),
        )
        if len(recent) >= MAX_ORDERS_PER_DAY:
            raise _refusal(429, "ORDER_LIMIT_REACHED", "Too many orders today")

        try:
            resp = await client.post(
                f"{supabase_url}/rest/v1/orders",
                headers={**headers, "Prefer": "return=representation"},
                json=row,
            )
            resp.raise_for_status()
            created = resp.json()
        except (httpx.HTTPError, ValueError) as e:
            raise HTTPException(status_code=502, detail="Order storage unreachable") from e

    if (
        not isinstance(created, list)
        or len(created) != 1
        or not isinstance(created[0], dict)
        or created[0].get("device_id") != identity.uid
        or created[0].get("status") != "pending"
        or not payments.order_matches_catalog(created[0])
    ):
        raise HTTPException(
            status_code=502, detail="Order storage returned an invalid response",
        )
    return _own_order(created[0])


async def _move_own_pending_order(
    order_id: str, authorization: str | None, to_status: str,
) -> dict:
    """Move the caller's OWN pending order to `to_status`, or refuse.

    404 for both missing and not-yours: other accounts' order ids do not leak.
    The PATCH repeats the id, the owner and the old status, so a row that
    moved between the read and the write is a 409 and not a second transition.
    """
    if not _UUID_RE.match(order_id):
        raise HTTPException(status_code=400, detail="Invalid order id")

    supabase_url, headers = _supabase_env()
    identity = await _signed_in(authorization)

    async with httpx.AsyncClient(
        timeout=15.0, trust_env=False, follow_redirects=False,
    ) as client:
        try:
            order = await _fetch_order(client, supabase_url, headers, order_id)
        except (httpx.HTTPError, ValueError) as e:
            raise HTTPException(status_code=502, detail="Order storage unreachable") from e
        if not isinstance(order, dict) or order.get("device_id") != identity.uid:
            raise HTTPException(status_code=404, detail="Order not found")
        if order.get("status") != "pending":
            raise HTTPException(
                status_code=409, detail=f"Order is {order.get('status')}, not pending"
            )

        try:
            patch_resp = await client.patch(
                f"{supabase_url}/rest/v1/orders",
                params={
                    "id": f"eq.{order_id}",
                    "device_id": f"eq.{identity.uid}",
                    "status": "eq.pending",
                },
                headers={**headers, "Prefer": "return=representation"},
                json={"status": to_status},
            )
            patch_resp.raise_for_status()
            transitioned = _require_transition_row(
                patch_resp, order_id=order_id, expected_status=to_status,
            )
        except (httpx.HTTPError, ValueError) as e:
            raise HTTPException(status_code=502, detail="Order storage unreachable") from e

    return {"id": str(transitioned["id"]), "status": transitioned["status"]}


@router.post("/orders/{order_id}/cancel")
async def cancel_order(
    order_id: str,
    authorization: str | None = Header(default=None),
):
    """The caller withdraws their OWN order before saying they paid.

    An order awaiting confirmation is not theirs to cancel: they have said
    money was sent, so the operator settles it.
    """
    return await _move_own_pending_order(order_id, authorization, "cancelled")


@router.post("/orders/{order_id}/mark-paid-claimed")
async def mark_paid_claimed(
    order_id: str,
    authorization: str | None = Header(default=None),
):
    """The caller says their OWN pending order is paid; the operator confirms."""
    return await _move_own_pending_order(order_id, authorization, "awaiting_confirm")


@router.get("/admin/orders")
async def admin_list_orders(
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    status: str | None = Query(default=None),
    since_hours: int | None = Query(default=None, ge=1, le=720),
    limit: int = Query(default=50, ge=1, le=200),
):
    """Operator order inbox, newest first. `since_hours` scopes the daily
    new-orders digest; `status` filters (e.g. awaiting_confirm)."""
    _authenticate(x_admin_token)

    if status is not None and status not in ORDER_STATUSES:
        raise HTTPException(status_code=400, detail="Unknown status filter")

    env_result = _required_env(["SUPABASE_URL", "SUPABASE_SERVICE_ROLE_KEY"])
    if isinstance(env_result, tuple):
        _, missing = env_result
        return {"status": "skipped", "reason": "supabase env not configured", "missing": missing}

    supabase_url, headers = _supabase_env()
    params: dict[str, str] = {
        "select": "*",
        "order": "created_at.desc",
        "limit": str(limit),
    }
    if status is not None:
        params["status"] = f"eq.{status}"
    if since_hours is not None:
        cutoff = (datetime.now(UTC) - timedelta(hours=since_hours)).isoformat()
        params["created_at"] = f"gte.{cutoff}"

    try:
        async with httpx.AsyncClient(
            timeout=15.0, trust_env=False, follow_redirects=False,
        ) as client:
            resp = await client.get(
                f"{supabase_url}/rest/v1/orders", params=params, headers=headers
            )
            resp.raise_for_status()
            orders = resp.json()
    except httpx.HTTPError as e:
        raise HTTPException(status_code=502, detail=f"Supabase unreachable: {e}") from e
    except ValueError as e:
        raise HTTPException(status_code=502, detail="Order storage returned an invalid response") from e
    if not isinstance(orders, list) or not all(isinstance(row, dict) for row in orders):
        raise HTTPException(status_code=502, detail="Order storage returned an invalid response")

    return {"status": "ok", "orders": orders, "count": len(orders)}


@router.post("/admin/orders/{order_id}/confirm")
async def admin_confirm_order(
    order_id: str,
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
):
    """Operator confirms the money actually arrived → paid + paid_at."""
    _authenticate(x_admin_token)

    if not _UUID_RE.match(order_id):
        raise HTTPException(status_code=400, detail="Invalid order id")

    supabase_url, headers = _supabase_env()

    async with httpx.AsyncClient(
        timeout=15.0, trust_env=False, follow_redirects=False,
    ) as client:
        try:
            order = await _fetch_order(client, supabase_url, headers, order_id)
        except (httpx.HTTPError, ValueError) as e:
            raise HTTPException(status_code=502, detail="Order storage unreachable") from e
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found")
        if order.get("status") == "paid":
            return {"id": order_id, "status": "paid", "paid_at": order.get("paid_at")}
        if order.get("status") not in ("pending", "awaiting_confirm"):
            raise HTTPException(
                status_code=409, detail=f"Order is {order.get('status')} — cannot confirm"
            )
        # Rows from before migration 026 were INSERTed by the client; refuse to
        # confirm a tampered package/price rather than blessing it as paid.
        if not payments.order_matches_catalog(order):
            raise HTTPException(status_code=409, detail="Order package or price is invalid")

        try:
            fields = payments.confirm_order("manual", order)
        except NotImplementedError as e:
            # The channel is closed: the answer the create route gives for it.
            raise _refusal(503, "PAYMENT_NOT_OPEN", "Payment is not open yet") from e
        # A write that failed in transit may still have landed: confirming
        # again reads the row first and answers "paid" without a second write.
        try:
            patch_resp = await client.patch(
                f"{supabase_url}/rest/v1/orders",
                params={"id": f"eq.{order_id}", "status": "in.(pending,awaiting_confirm)"},
                headers={**headers, "Prefer": "return=representation"},
                json=fields,
            )
            patch_resp.raise_for_status()
            transitioned = _require_transition_row(
                patch_resp, order_id=order_id, expected_status="paid",
            )
        except (httpx.HTTPError, ValueError) as e:
            raise HTTPException(status_code=502, detail="Order storage unreachable") from e

    return {
        "id": str(transitioned["id"]),
        "status": transitioned["status"],
        "paid_at": transitioned.get("paid_at"),
    }
