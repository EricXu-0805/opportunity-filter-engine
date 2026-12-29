"""Contract tests for the concierge order endpoints (backend/routes/orders.py).

All Supabase traffic (GoTrue token check + PostgREST reads/writes) is stubbed
at the httpx.AsyncClient boundary — tests never touch the network. Pinned:

  * create: signed-in account with a confirmed address only, a note that
    names the lab, the amount comes from the catalog, one open order at a
    time, ten a day (both reads fail closed), and nothing is written while
    the QR channel is closed
  * mine: the caller's own rows only, without device_id
  * cancel: own pending order only, PATCH scoped to id+uid+pending
  * mark-paid-claimed: bearer-token boundary (missing/invalid/guest → 401),
    wrong owner → 404 (no existence leak), non-pending → 409,
    happy path PATCHes status=awaiting_confirm scoped to id+uid+pending
  * all four: a sign-in service that does not answer is a 503, not a 401,
    and a storage failure is a 502, not an unhandled 500
  * admin list/confirm: X-Admin-Token gate (503 unset / 401 wrong),
    list forwards status + since_hours filters, confirm sets paid+paid_at
    via the manual channel adapter and is idempotent for already-paid
"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from backend.lib import observability, payments
from backend.lib.supabase_auth import IdentityUnavailable, SessionIdentity
from backend.main import app
from backend.routes import orders as orders_mod

client = TestClient(app)

ORDER_ID = "11111111-2222-4333-8444-555555555555"
UID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
OTHER_UID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
USER_AUTH = {"Authorization": "Bearer user-jwt"}
ADMIN_AUTH = {"X-Admin-Token": "admin-ok"}
BODY = {"package": "single_email", "note": "the Okafor lab"}


def _order(**overrides):
    row = {
        "id": ORDER_ID,
        "device_id": UID,
        "package": "single_email",
        "amount_cents": 990,
        "currency": "usd",
        "status": "pending",
        "channel": "manual",
        "note": None,
        "created_at": "2026-07-05T00:00:00+00:00",
        "paid_at": None,
    }
    row.update(overrides)
    return row


def _set_env(monkeypatch):
    monkeypatch.setenv("SUPABASE_URL", "https://proj.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-key")
    monkeypatch.setenv("ADMIN_TOKEN", "admin-ok")


class _Resp:
    def __init__(self, data=None, status_code=200):
        self._data = data
        self.status_code = status_code
        self.text = ""

    def json(self):
        if isinstance(self._data, Exception):
            raise self._data  # a body that is not JSON
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise httpx.HTTPStatusError("boom", request=None, response=None)


def _install_client(monkeypatch, *, auth_status=200, auth_uid=UID, auth_extra=None,
                    orders=None, gets=None, patches=None, patch_rows=None, posts=None,
                    post_rows=None, post_status=200, get_rows=None,
                    get_down=None, patch_down=False, patch_status=200):
    """`get_down(params)` and `patch_down` make that storage call fail in transit."""
    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, **kwargs):
            if gets is not None:
                gets.append({"url": url, **kwargs})
            if "/auth/v1/user" in url:
                user = {"id": auth_uid, **(auth_extra or {})} if auth_uid else {}
                return _Resp(user, auth_status)
            if get_down is not None and get_down(kwargs.get("params") or {}):
                raise httpx.ConnectError("storage down")
            if get_rows is not None:
                return _Resp(get_rows(kwargs.get("params") or {}))
            return _Resp(orders if orders is not None else [])

        async def post(self, url, **kwargs):
            if posts is not None:
                posts.append({"url": url, **kwargs})
            if post_rows is not None:
                return _Resp(post_rows, post_status)
            # Default: PostgREST's return=representation for one inserted row.
            return _Resp([{
                "id": ORDER_ID, "created_at": "2026-12-25T00:00:00+00:00",
                "paid_at": None, **(kwargs.get("json") or {}),
            }], post_status)

        async def patch(self, url, **kwargs):
            if patches is not None:
                patches.append({"url": url, **kwargs})
            if patch_down:
                raise httpx.ConnectError("storage down")
            if patch_rows is not None:
                return _Resp(patch_rows, patch_status)
            # Default: echo the conditional PATCH back as PostgREST's
            # return=representation would for a one-row match.
            if orders and isinstance(orders[0], dict):
                updated = dict(orders[0])
                updated.update(kwargs.get("json") or {})
                return _Resp([updated])
            return _Resp([])

    monkeypatch.setattr(httpx, "AsyncClient", _Client)


def _sign_in(monkeypatch, *, uid=UID, email="student@example.edu", unavailable=False):
    async def identity(_authorization, *, strict=False):
        assert strict, "order routes must not read an unanswered sign-in check as signed out"
        if unavailable:
            raise IdentityUnavailable
        return SessionIdentity(uid=uid, email=email) if uid else None

    monkeypatch.setattr(orders_mod, "authenticated_identity", identity)


def _open_statuses(params) -> list[str]:
    """The statuses a PostgREST `status=in.(a,b)` filter asks for."""
    return params.get("status", "").removeprefix("in.(").removesuffix(")").split(",")


class TestCreateOrder:
    def test_401_for_a_guest_or_missing_session(self, monkeypatch):
        _set_env(monkeypatch)
        posts = []
        _install_client(monkeypatch, posts=posts)
        _sign_in(monkeypatch, uid=None)
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 401
        assert r.json()["detail"]["code"] == "SIGN_IN_REQUIRED"
        assert posts == []

    def test_503_when_supabase_env_missing(self, monkeypatch):
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
        _sign_in(monkeypatch)
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 503

    def test_409_when_the_account_has_no_confirmed_address(self, monkeypatch):
        _set_env(monkeypatch)
        posts = []
        _install_client(monkeypatch, posts=posts)
        _sign_in(monkeypatch, email=None)
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "EMAIL_NOT_CONFIRMED"
        assert posts == []

    def test_400_for_a_package_outside_the_catalog(self, monkeypatch):
        _set_env(monkeypatch)
        posts = []
        _install_client(monkeypatch, posts=posts)
        _sign_in(monkeypatch)
        r = client.post(
            "/api/orders", json={**BODY, "package": "free_lunch"}, headers=USER_AUTH,
        )
        assert r.status_code == 400
        assert posts == []

    @pytest.mark.parametrize("extra", [
        {"amount_cents": 1}, {"currency": "cny"}, {"status": "paid"},
        {"channel": "stripe"}, {"device_id": OTHER_UID},
    ])
    def test_422_when_the_request_names_anything_but_package_and_note(self, monkeypatch, extra):
        _set_env(monkeypatch)
        posts = []
        _install_client(monkeypatch, posts=posts)
        _sign_in(monkeypatch)
        r = client.post(
            "/api/orders", json={**BODY, **extra}, headers=USER_AUTH,
        )
        assert r.status_code == 422
        assert posts == []

    def test_422_for_a_note_past_the_limit(self, monkeypatch):
        _set_env(monkeypatch)
        posts = []
        _install_client(monkeypatch, posts=posts)
        _sign_in(monkeypatch)
        r = client.post(
            "/api/orders",
            json={"package": "single_email", "note": "x" * (orders_mod.MAX_ORDER_NOTE_CHARACTERS + 1)},
            headers=USER_AUTH,
        )
        assert r.status_code == 422
        assert posts == []

    @pytest.mark.parametrize("package", sorted(payments.PACKAGE_CATALOG))
    def test_the_row_is_written_at_the_catalog_price_for_the_caller(self, monkeypatch, package):
        _set_env(monkeypatch)
        posts, gets = [], []
        _install_client(monkeypatch, posts=posts, gets=gets, get_rows=lambda _params: [])
        _sign_in(monkeypatch)
        r = client.post(
            "/api/orders", json={"package": package, "note": "  the Okafor lab  "},
            headers=USER_AUTH,
        )
        assert r.status_code == 200, r.text
        offer = payments.PACKAGE_CATALOG[package]
        assert len(posts) == 1
        assert posts[0]["url"].endswith("/rest/v1/orders")
        assert posts[0]["json"] == {
            "device_id": UID,
            "package": package,
            "amount_cents": offer["amount_cents"],
            "currency": offer["currency"],
            "channel": "manual",
            "status": "pending",
            "note": "the Okafor lab",
        }
        assert posts[0]["headers"]["Prefer"] == "return=representation"
        body = r.json()
        assert body == {
            "id": ORDER_ID,
            "package": package,
            "amount_cents": offer["amount_cents"],
            "currency": offer["currency"],
            "status": "pending",
            "channel": "manual",
            "note": "the Okafor lab",
            "created_at": "2026-12-25T00:00:00+00:00",
            "paid_at": None,
        }
        # Both reads before the write are the caller's own rows.
        assert [g["params"]["device_id"] for g in gets] == [f"eq.{UID}", f"eq.{UID}"]
        assert gets[0]["params"]["status"] == "in.(pending,awaiting_confirm)"
        # The day's count: every row of the last 24 hours up to the cap. A
        # smaller limit, or a cutoff anywhere else, and the cap never fires.
        assert gets[1]["params"]["limit"] == str(orders_mod.MAX_ORDERS_PER_DAY) == "10"
        assert "status" not in gets[1]["params"]
        cutoff = datetime.fromisoformat(gets[1]["params"]["created_at"].removeprefix("gte."))
        age = datetime.now(UTC) - cutoff
        assert timedelta(hours=24) <= age < timedelta(hours=24, minutes=1)

    @pytest.mark.parametrize("note", [
        "", "   ", "\n\t ",
        # Not whitespace to strip(), and nothing a person can see.
        "\u200b", "\u2060\ufeff", "\u00ad \u200b",
        "...", "?!",
    ])
    def test_400_when_the_note_names_no_lab(self, monkeypatch, note):
        _set_env(monkeypatch)
        posts, gets = [], []
        _install_client(monkeypatch, posts=posts, gets=gets)
        _sign_in(monkeypatch)
        r = client.post(
            "/api/orders", json={"package": "single_email", "note": note}, headers=USER_AUTH,
        )
        assert r.status_code == 400
        assert r.json()["detail"]["code"] == "NOTE_REQUIRED"
        assert posts == [] and gets == []

    @pytest.mark.parametrize("note", [
        "实验室", "Lab 7", "é", "https://example.edu/lab",
        # A digit is enough: a room, a lab's number on a list.
        "7", "\u0663", "\u2460",
    ])
    def test_a_note_in_any_script_names_a_lab(self, monkeypatch, note):
        _set_env(monkeypatch)
        posts = []
        _install_client(monkeypatch, posts=posts)
        _sign_in(monkeypatch)
        r = client.post(
            "/api/orders", json={"package": "single_email", "note": note}, headers=USER_AUTH,
        )
        assert r.status_code == 200
        assert posts[0]["json"]["note"] == note

    def test_422_when_the_note_is_left_out(self, monkeypatch):
        _set_env(monkeypatch)
        posts = []
        _install_client(monkeypatch, posts=posts)
        _sign_in(monkeypatch)
        r = client.post("/api/orders", json={"package": "single_email"}, headers=USER_AUTH)
        assert r.status_code == 422
        assert posts == []

    @pytest.mark.parametrize("note", ["a\u0000b", "lab\u0007", "lab\u007f", "\u001b[31mlab"])
    def test_400_for_a_control_character_in_the_note(self, monkeypatch, note):
        # Postgres text cannot hold NUL: unchecked, this is a 502 for a bad request.
        _set_env(monkeypatch)
        posts, gets = [], []
        _install_client(monkeypatch, posts=posts, gets=gets)
        _sign_in(monkeypatch)
        r = client.post(
            "/api/orders", json={"package": "single_email", "note": note}, headers=USER_AUTH,
        )
        assert r.status_code == 400
        assert posts == [] and gets == []

    def test_a_note_keeps_its_lines(self, monkeypatch):
        _set_env(monkeypatch)
        posts = []
        _install_client(monkeypatch, posts=posts, get_rows=lambda _params: [])
        _sign_in(monkeypatch)
        note = "Lab one\nLab two\r\n\tLab three"
        r = client.post(
            "/api/orders", json={"package": "full_package", "note": f"  {note}\n"},
            headers=USER_AUTH,
        )
        assert r.status_code == 200
        assert posts[0]["json"]["note"] == note

    @pytest.mark.parametrize("status", ["pending", "awaiting_confirm"])
    def test_409_while_another_order_is_open(self, monkeypatch, status):
        _set_env(monkeypatch)
        posts = []
        _install_client(
            monkeypatch, posts=posts,
            get_rows=lambda params: (
                [{"id": ORDER_ID}] if status in _open_statuses(params) else []
            ),
        )
        _sign_in(monkeypatch)
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "OPEN_ORDER_EXISTS"
        assert posts == []

    @pytest.mark.parametrize("status", ["paid", "cancelled", "refunded"])
    def test_a_finished_order_does_not_block_the_next(self, monkeypatch, status):
        _set_env(monkeypatch)
        posts = []
        _install_client(
            monkeypatch, posts=posts,
            get_rows=lambda params: (
                [{"id": ORDER_ID}] if status in _open_statuses(params) else []
            ),
        )
        _sign_in(monkeypatch)
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 200
        assert len(posts) == 1

    @pytest.mark.parametrize("rows", [[None], ["x"], [[1]], [1], [{"id": ORDER_ID}, None]])
    def test_502_and_no_row_when_a_read_answers_rows_it_cannot_read(self, monkeypatch, rows):
        # Dropped, such rows would read as "none open" and "none today".
        _set_env(monkeypatch)
        posts = []
        _install_client(monkeypatch, posts=posts, get_rows=lambda _params: rows)
        _sign_in(monkeypatch)
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 502
        assert posts == []

    @pytest.mark.parametrize("failing", ["status", "created_at"])
    def test_502_and_no_row_when_a_read_before_the_write_fails(self, monkeypatch, failing):
        # Fail closed: an unread "is one open?" or "how many today?" is not a no.
        _set_env(monkeypatch)
        posts = []
        _install_client(
            monkeypatch, posts=posts, get_rows=lambda _params: [],
            get_down=lambda params: failing in params,
        )
        _sign_in(monkeypatch)
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 502
        assert posts == []

    def test_503_when_the_sign_in_check_gets_no_answer(self, monkeypatch):
        _set_env(monkeypatch)
        posts, gets = [], []
        _install_client(monkeypatch, posts=posts, gets=gets)
        _sign_in(monkeypatch, unavailable=True)
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 503
        assert r.json()["detail"] == {
            "code": "SIGN_IN_UNCHECKED",
            "message": "Your sign-in could not be checked",
            "retryable": True,
        }
        assert posts == [] and gets == []

    def test_a_201_from_storage_is_the_row_written(self, monkeypatch):
        # PostgREST answers 201 Created to an insert.
        _set_env(monkeypatch)
        _install_client(monkeypatch, post_status=201, get_rows=lambda _params: [])
        _sign_in(monkeypatch)
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 200
        assert r.json()["status"] == "pending"

    def test_429_after_ten_orders_in_a_day(self, monkeypatch):
        _set_env(monkeypatch)
        posts = []
        ten = [{"id": f"{n:08d}-2222-4333-8444-555555555555"} for n in range(10)]
        _install_client(
            monkeypatch, posts=posts,
            get_rows=lambda params: ten if "created_at" in params else [],
        )
        _sign_in(monkeypatch)
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 429
        assert r.json()["detail"]["code"] == "ORDER_LIMIT_REACHED"
        assert posts == []

    def test_nine_orders_in_a_day_still_leaves_room(self, monkeypatch):
        _set_env(monkeypatch)
        posts = []
        nine = [{"id": f"{n:08d}-2222-4333-8444-555555555555"} for n in range(9)]
        _install_client(
            monkeypatch, posts=posts,
            get_rows=lambda params: nine if "created_at" in params else [],
        )
        _sign_in(monkeypatch)
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 200
        assert len(posts) == 1

    def test_503_and_no_row_while_the_qr_channel_is_closed(self, monkeypatch):
        _set_env(monkeypatch)
        posts, gets = [], []
        _install_client(monkeypatch, posts=posts, gets=gets)
        _sign_in(monkeypatch)
        monkeypatch.setattr(
            payments, "feature_enabled", lambda feature: feature != "concierge_pay_qr",
        )
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 503
        assert r.json()["detail"]["code"] == "PAYMENT_NOT_OPEN"
        # A channel that is closed is a state: it is not reported as a fault.
        assert observability._expected(503, r.json()["detail"])
        assert posts == []
        assert gets == []

    @pytest.mark.parametrize("rows", [
        [],
        [{"id": ORDER_ID, "device_id": OTHER_UID, "status": "pending", "package": "single_email",
          "amount_cents": 990, "currency": "usd", "channel": "manual"}],
        [{"id": ORDER_ID, "device_id": UID, "status": "paid", "package": "single_email",
          "amount_cents": 990, "currency": "usd", "channel": "manual"}],
        [{"id": ORDER_ID, "device_id": UID, "status": "pending", "package": "single_email",
          "amount_cents": 1, "currency": "usd", "channel": "manual"}],
        {"id": ORDER_ID},
    ])
    def test_502_when_storage_answers_with_anything_but_the_row_asked_for(self, monkeypatch, rows):
        _set_env(monkeypatch)
        _install_client(monkeypatch, post_rows=rows, get_rows=lambda _params: [])
        _sign_in(monkeypatch)
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 502

    def test_502_when_storage_refuses_the_write(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, post_status=500, get_rows=lambda _params: [])
        _sign_in(monkeypatch)
        r = client.post("/api/orders", json=BODY, headers=USER_AUTH)
        assert r.status_code == 502


class TestMyOrders:
    def test_401_for_a_guest_or_missing_session(self, monkeypatch):
        _set_env(monkeypatch)
        gets = []
        _install_client(monkeypatch, gets=gets)
        _sign_in(monkeypatch, uid=None)
        r = client.get("/api/orders/mine", headers=USER_AUTH)
        assert r.status_code == 401
        assert gets == []

    def test_lists_only_the_callers_rows_without_device_id(self, monkeypatch):
        _set_env(monkeypatch)
        gets = []
        _install_client(
            monkeypatch, gets=gets,
            orders=[_order(status="paid", paid_at="2026-12-25T01:00:00+00:00"), _order()],
        )
        _sign_in(monkeypatch)
        r = client.get("/api/orders/mine", headers=USER_AUTH)
        assert r.status_code == 200
        assert len(gets) == 1
        assert gets[0]["params"]["device_id"] == f"eq.{UID}"
        assert gets[0]["params"]["order"] == "created_at.desc"
        assert gets[0]["params"]["limit"] == str(orders_mod.MAX_OWN_ORDERS_LISTED)
        assert "device_id" not in gets[0]["params"]["select"].split(",")
        rows = r.json()["orders"]
        assert [row["status"] for row in rows] == ["paid", "pending"]
        assert all("device_id" not in row for row in rows)
        assert set(rows[0]) == set(orders_mod._OWN_ORDER_FIELDS)

    def test_502_when_storage_answers_with_something_that_is_not_rows(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, orders={"message": "nope"})
        _sign_in(monkeypatch)
        r = client.get("/api/orders/mine", headers=USER_AUTH)
        assert r.status_code == 502

    def test_502_when_storage_is_down(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, get_down=lambda _params: True)
        _sign_in(monkeypatch)
        r = client.get("/api/orders/mine", headers=USER_AUTH)
        assert r.status_code == 502

    def test_503_when_the_sign_in_check_gets_no_answer(self, monkeypatch):
        _set_env(monkeypatch)
        gets = []
        _install_client(monkeypatch, gets=gets)
        _sign_in(monkeypatch, unavailable=True)
        r = client.get("/api/orders/mine", headers=USER_AUTH)
        assert r.status_code == 503
        assert r.json()["detail"]["code"] == "SIGN_IN_UNCHECKED"
        assert gets == []


class TestCancelOrder:
    def test_400_on_malformed_order_id(self, monkeypatch):
        _set_env(monkeypatch)
        _sign_in(monkeypatch)
        r = client.post("/api/orders/not-a-uuid/cancel", headers=USER_AUTH)
        assert r.status_code == 400

    def test_401_for_a_guest_or_missing_session(self, monkeypatch):
        _set_env(monkeypatch)
        patches = []
        _install_client(monkeypatch, orders=[_order()], patches=patches)
        _sign_in(monkeypatch, uid=None)
        r = client.post(f"/api/orders/{ORDER_ID}/cancel", headers=USER_AUTH)
        assert r.status_code == 401
        assert patches == []

    def test_404_when_order_belongs_to_someone_else(self, monkeypatch):
        _set_env(monkeypatch)
        patches = []
        _install_client(monkeypatch, orders=[_order(device_id=OTHER_UID)], patches=patches)
        _sign_in(monkeypatch)
        r = client.post(f"/api/orders/{ORDER_ID}/cancel", headers=USER_AUTH)
        assert r.status_code == 404
        assert patches == []

    @pytest.mark.parametrize("status", ["awaiting_confirm", "paid", "cancelled", "refunded"])
    def test_409_when_not_pending(self, monkeypatch, status):
        _set_env(monkeypatch)
        patches = []
        _install_client(monkeypatch, orders=[_order(status=status)], patches=patches)
        _sign_in(monkeypatch)
        r = client.post(f"/api/orders/{ORDER_ID}/cancel", headers=USER_AUTH)
        assert r.status_code == 409
        assert patches == []

    def test_happy_path_patches_cancelled(self, monkeypatch):
        _set_env(monkeypatch)
        patches = []
        _install_client(monkeypatch, orders=[_order()], patches=patches)
        _sign_in(monkeypatch)
        r = client.post(f"/api/orders/{ORDER_ID}/cancel", headers=USER_AUTH)
        assert r.status_code == 200
        assert r.json() == {"id": ORDER_ID, "status": "cancelled"}
        assert len(patches) == 1
        assert patches[0]["json"] == {"status": "cancelled"}
        assert patches[0]["params"] == {
            "id": f"eq.{ORDER_ID}", "device_id": f"eq.{UID}", "status": "eq.pending",
        }
        assert patches[0]["headers"]["Prefer"] == "return=representation"

    def test_409_when_the_transition_loses_a_race(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, orders=[_order()], patch_rows=[])
        _sign_in(monkeypatch)
        r = client.post(f"/api/orders/{ORDER_ID}/cancel", headers=USER_AUTH)
        assert r.status_code == 409
        assert "concurrently" in r.json()["detail"]

    def test_400_and_no_read_for_an_id_with_a_trailing_newline(self, monkeypatch):
        _set_env(monkeypatch)
        gets = []
        _install_client(monkeypatch, orders=[_order()], gets=gets)
        _sign_in(monkeypatch)
        r = client.post(f"/api/orders/{ORDER_ID}%0A/cancel", headers=USER_AUTH)
        assert r.status_code == 400
        assert gets == []

    def test_an_upper_case_id_cancels_the_same_order(self, monkeypatch):
        # Postgres compares uuids by value and prints them in lower case.
        _set_env(monkeypatch)
        row_id = "aaaaaaaa-2222-4333-8444-555555555555"
        _install_client(monkeypatch, orders=[_order(id=row_id)])
        _sign_in(monkeypatch)
        r = client.post(f"/api/orders/{row_id.upper()}/cancel", headers=USER_AUTH)
        assert r.status_code == 200
        assert r.json() == {"id": row_id, "status": "cancelled"}

    def test_502_when_storage_is_down_for_the_read(self, monkeypatch):
        _set_env(monkeypatch)
        patches = []
        _install_client(
            monkeypatch, orders=[_order()], patches=patches, get_down=lambda _params: True,
        )
        _sign_in(monkeypatch)
        r = TestClient(app, raise_server_exceptions=False).post(
            f"/api/orders/{ORDER_ID}/cancel", headers=USER_AUTH,
        )
        assert r.status_code == 502
        assert patches == []

    @pytest.mark.parametrize("action", ["cancel", "mark-paid-claimed"])
    @pytest.mark.parametrize(
        "answer", [{"id": ORDER_ID}, {}, "none", "", 7, 0, None, [None], ["x"], [[1]], [_order(), None]],
    )
    def test_502_and_no_write_when_the_read_answers_something_that_is_not_rows(
        self, monkeypatch, action, answer,
    ):
        # Taken for "no such order", it would be a 404 for an order that may exist.
        _set_env(monkeypatch)
        patches = []
        _install_client(monkeypatch, patches=patches, get_rows=lambda _params: answer)
        _sign_in(monkeypatch)
        r = TestClient(app, raise_server_exceptions=False).post(
            f"/api/orders/{ORDER_ID}/{action}", headers=USER_AUTH,
        )
        assert r.status_code == 502
        assert patches == []

    def test_502_when_storage_is_down_for_the_write(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, orders=[_order()], patch_down=True)
        _sign_in(monkeypatch)
        r = TestClient(app, raise_server_exceptions=False).post(
            f"/api/orders/{ORDER_ID}/cancel", headers=USER_AUTH,
        )
        assert r.status_code == 502

    def test_503_when_the_sign_in_check_gets_no_answer(self, monkeypatch):
        _set_env(monkeypatch)
        gets = []
        _install_client(monkeypatch, orders=[_order()], gets=gets)
        _sign_in(monkeypatch, unavailable=True)
        r = client.post(f"/api/orders/{ORDER_ID}/cancel", headers=USER_AUTH)
        assert r.status_code == 503
        assert gets == []


class TestMarkPaidClaimed:
    def test_400_on_malformed_order_id(self, monkeypatch):
        _set_env(monkeypatch)
        r = client.post("/api/orders/not-a-uuid/mark-paid-claimed", headers=USER_AUTH)
        assert r.status_code == 400

    def test_503_when_supabase_env_missing(self, monkeypatch):
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
        r = client.post(f"/api/orders/{ORDER_ID}/mark-paid-claimed", headers=USER_AUTH)
        assert r.status_code == 503

    def test_401_without_bearer_token(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch)
        r = client.post(f"/api/orders/{ORDER_ID}/mark-paid-claimed")
        assert r.status_code == 401

    def test_401_when_gotrue_rejects_token(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, auth_status=401, auth_uid=None)
        r = client.post(f"/api/orders/{ORDER_ID}/mark-paid-claimed", headers=USER_AUTH)
        assert r.status_code == 401

    def test_401_for_a_guest_session(self, monkeypatch):
        # A guest holds a real token; the same rule as opening the order.
        _set_env(monkeypatch)
        patches = []
        _install_client(
            monkeypatch, orders=[_order()], patches=patches, auth_extra={"is_anonymous": True},
        )
        r = client.post(f"/api/orders/{ORDER_ID}/mark-paid-claimed", headers=USER_AUTH)
        assert r.status_code == 401
        assert r.json()["detail"]["code"] == "SIGN_IN_REQUIRED"
        assert patches == []

    @pytest.mark.parametrize("auth_status", [500, 503])
    def test_503_when_gotrue_does_not_answer(self, monkeypatch, auth_status):
        _set_env(monkeypatch)
        patches = []
        _install_client(monkeypatch, orders=[_order()], patches=patches, auth_status=auth_status)
        r = client.post(f"/api/orders/{ORDER_ID}/mark-paid-claimed", headers=USER_AUTH)
        assert r.status_code == 503
        assert r.json()["detail"]["code"] == "SIGN_IN_UNCHECKED"
        assert patches == []

    def test_502_when_storage_is_down_for_the_write(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, orders=[_order()], patch_down=True)
        r = TestClient(app, raise_server_exceptions=False).post(
            f"/api/orders/{ORDER_ID}/mark-paid-claimed", headers=USER_AUTH,
        )
        assert r.status_code == 502

    def test_400_and_no_read_for_an_id_with_a_trailing_newline(self, monkeypatch):
        _set_env(monkeypatch)
        gets = []
        _install_client(monkeypatch, orders=[_order()], gets=gets)
        r = client.post(f"/api/orders/{ORDER_ID}%0A/mark-paid-claimed", headers=USER_AUTH)
        assert r.status_code == 400
        assert gets == []

    def test_404_when_order_missing(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, orders=[])
        r = client.post(f"/api/orders/{ORDER_ID}/mark-paid-claimed", headers=USER_AUTH)
        assert r.status_code == 404

    def test_404_when_order_belongs_to_someone_else(self, monkeypatch):
        _set_env(monkeypatch)
        patches = []
        _install_client(monkeypatch, orders=[_order(device_id=OTHER_UID)], patches=patches)
        r = client.post(f"/api/orders/{ORDER_ID}/mark-paid-claimed", headers=USER_AUTH)
        assert r.status_code == 404
        assert patches == []

    def test_409_when_not_pending(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, orders=[_order(status="paid")])
        r = client.post(f"/api/orders/{ORDER_ID}/mark-paid-claimed", headers=USER_AUTH)
        assert r.status_code == 409

    def test_happy_path_patches_awaiting_confirm(self, monkeypatch):
        _set_env(monkeypatch)
        patches = []
        _install_client(monkeypatch, orders=[_order()], patches=patches)
        r = client.post(f"/api/orders/{ORDER_ID}/mark-paid-claimed", headers=USER_AUTH)
        assert r.status_code == 200
        assert r.json() == {"id": ORDER_ID, "status": "awaiting_confirm"}
        assert len(patches) == 1
        assert patches[0]["json"] == {"status": "awaiting_confirm"}
        # The write is scoped to id + owner + still-pending, not just id.
        assert patches[0]["params"] == {
            "id": f"eq.{ORDER_ID}", "device_id": f"eq.{UID}", "status": "eq.pending",
        }
        # return=representation is what lets the route PROVE the conditional
        # PATCH matched a row (PostgREST answers 200 + [] on zero matches).
        assert patches[0]["headers"]["Prefer"] == "return=representation"

    def test_409_when_pending_transition_loses_a_race(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, orders=[_order()], patch_rows=[])
        r = client.post(f"/api/orders/{ORDER_ID}/mark-paid-claimed", headers=USER_AUTH)
        assert r.status_code == 409
        assert "concurrently" in r.json()["detail"]


class TestNotStored:
    """An order names what the student bought and their note about a lab."""

    @pytest.mark.parametrize("method, path, signed_in", [
        ("get", "/api/orders/mine", True),
        ("get", "/api/orders/mine", False),
        ("post", "/api/orders", True),
        ("post", f"/api/orders/{ORDER_ID}/cancel", True),
        ("post", f"/api/orders/{ORDER_ID}/mark-paid-claimed", True),
        ("post", "/api/orders/not-an-id/cancel", True),
    ])
    def test_no_answer_about_an_order_may_be_stored(self, monkeypatch, method, path, signed_in):
        _set_env(monkeypatch)
        _sign_in(monkeypatch, uid=UID if signed_in else None)
        _install_client(monkeypatch, orders=[_order()])
        body = {"json": BODY} if path == "/api/orders" else {}
        r = getattr(client, method)(path, headers=USER_AUTH, **body)
        assert r.headers["Cache-Control"] == "private, no-store, max-age=0"
        assert r.headers["Pragma"] == "no-cache"


class TestAdminOrders:
    def test_503_when_admin_token_unset(self, monkeypatch):
        monkeypatch.delenv("ADMIN_TOKEN", raising=False)
        r = client.get("/api/admin/orders")
        assert r.status_code == 503

    def test_401_on_wrong_admin_token(self, monkeypatch):
        _set_env(monkeypatch)
        r = client.get("/api/admin/orders", headers={"X-Admin-Token": "nope"})
        assert r.status_code == 401

    def test_skipped_when_supabase_env_missing(self, monkeypatch):
        monkeypatch.setenv("ADMIN_TOKEN", "admin-ok")
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
        r = client.get("/api/admin/orders", headers=ADMIN_AUTH)
        assert r.status_code == 200
        assert r.json()["status"] == "skipped"

    def test_400_on_unknown_status_filter(self, monkeypatch):
        _set_env(monkeypatch)
        r = client.get("/api/admin/orders?status=weird", headers=ADMIN_AUTH)
        assert r.status_code == 400

    def test_list_forwards_filters_newest_first(self, monkeypatch):
        _set_env(monkeypatch)
        gets = []
        _install_client(monkeypatch, orders=[_order(status="awaiting_confirm")], gets=gets)
        r = client.get(
            "/api/admin/orders?status=awaiting_confirm&since_hours=25", headers=ADMIN_AUTH,
        )
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert body["count"] == 1
        assert body["orders"][0]["id"] == ORDER_ID
        params = gets[0]["params"]
        assert params["order"] == "created_at.desc"
        assert params["status"] == "eq.awaiting_confirm"
        assert params["created_at"].startswith("gte.")


    @pytest.mark.parametrize("answer", [
        None, {"message": "upstream"}, "rows", [None], ["row"], ValueError("Expecting value"),
    ], ids=repr)
    def test_502_when_the_list_is_not_rows(self, monkeypatch, answer):
        _set_env(monkeypatch)
        _install_client(monkeypatch, orders=answer, get_rows=lambda params: answer)
        r = client.get("/api/admin/orders", headers=ADMIN_AUTH)
        assert (r.status_code, r.json()["detail"]) == (502, "Order storage returned an invalid response")


class TestAdminConfirm:
    def test_401_on_wrong_admin_token(self, monkeypatch):
        _set_env(monkeypatch)
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers={"X-Admin-Token": "nope"})
        assert r.status_code == 401

    def test_404_when_order_missing(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, orders=[])
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert r.status_code == 404

    def test_409_when_cancelled(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, orders=[_order(status="cancelled")])
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert r.status_code == 409

    def test_idempotent_when_already_paid(self, monkeypatch):
        _set_env(monkeypatch)
        patches = []
        _install_client(
            monkeypatch,
            orders=[_order(status="paid", paid_at="2026-07-04T00:00:00+00:00")],
            patches=patches,
        )
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert r.status_code == 200
        assert r.json() == {"id": ORDER_ID, "status": "paid", "paid_at": "2026-07-04T00:00:00+00:00"}
        assert patches == []

    def test_happy_path_sets_paid_and_paid_at(self, monkeypatch):
        _set_env(monkeypatch)
        patches = []
        _install_client(monkeypatch, orders=[_order(status="awaiting_confirm")], patches=patches)
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "paid"
        assert body["paid_at"]
        assert len(patches) == 1
        assert patches[0]["json"]["status"] == "paid"
        assert patches[0]["json"]["paid_at"]
        # Conditional on the pre-paid states + representation, so a concurrent
        # cancel/refund can never be silently overwritten to paid.
        assert patches[0]["params"] == {
            "id": f"eq.{ORDER_ID}", "status": "in.(pending,awaiting_confirm)",
        }
        assert patches[0]["headers"]["Prefer"] == "return=representation"

    def test_400_and_no_read_for_an_id_with_a_trailing_newline(self, monkeypatch):
        _set_env(monkeypatch)
        gets = []
        _install_client(monkeypatch, orders=[_order(status="awaiting_confirm")], gets=gets)
        r = client.post(f"/api/admin/orders/{ORDER_ID}%0A/confirm", headers=ADMIN_AUTH)
        assert r.status_code == 400
        assert gets == []

    def test_refuses_to_confirm_a_tampered_price(self, monkeypatch):
        # A row from before migration 026 was INSERTed by the browser, at any
        # amount_cents. Confirm must reject anything off-catalog.
        _set_env(monkeypatch)
        patches = []
        _install_client(
            monkeypatch,
            orders=[_order(status="awaiting_confirm", amount_cents=1)],
            patches=patches,
        )
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert r.status_code == 409
        assert patches == []

    def test_refuses_to_confirm_an_unknown_package(self, monkeypatch):
        _set_env(monkeypatch)
        patches = []
        _install_client(
            monkeypatch,
            orders=[_order(status="awaiting_confirm", package="free_everything")],
            patches=patches,
        )
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert r.status_code == 409
        assert patches == []

    def test_409_when_confirm_transition_loses_a_race(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(
            monkeypatch, orders=[_order(status="awaiting_confirm")], patch_rows=[],
        )
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert r.status_code == 409
        assert "concurrently" in r.json()["detail"]


    def test_503_and_no_write_while_the_qr_channel_is_closed(self, monkeypatch):
        # The same closed channel the create route answers PAYMENT_NOT_OPEN for.
        _set_env(monkeypatch)
        patches = []
        _install_client(monkeypatch, orders=[_order(status="awaiting_confirm")], patches=patches)
        monkeypatch.setattr(
            payments, "feature_enabled", lambda feature: feature != "concierge_pay_qr",
        )
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert r.status_code == 503
        assert r.json()["detail"]["code"] == "PAYMENT_NOT_OPEN"
        assert observability._expected(503, r.json()["detail"])
        assert patches == []

    @pytest.mark.parametrize("answer", [{"id": ORDER_ID}, "rows", [None], [_order(), None]])
    def test_502_and_no_write_when_the_read_is_not_rows(self, monkeypatch, answer):
        _set_env(monkeypatch)
        patches = []
        _install_client(monkeypatch, patches=patches, get_rows=lambda _params: answer)
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert (r.status_code, r.json()["detail"]) == (502, "Order storage returned an invalid response")
        assert patches == []

    # Storage that does not answer is the operator's "try again", not a crash:
    # a confirm that fell over mid-write leaves them not knowing which it was.
    def test_502_when_the_order_cannot_be_read(self, monkeypatch):
        _set_env(monkeypatch)
        patches = []
        _install_client(monkeypatch, orders=[_order(status="awaiting_confirm")],
                        get_down=lambda params: True, patches=patches)
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert (r.status_code, r.json()["detail"]) == (502, "Order storage unreachable")
        assert patches == []

    def test_502_and_no_write_when_the_read_is_not_json(self, monkeypatch):
        _set_env(monkeypatch)
        patches = []
        _install_client(monkeypatch, patches=patches, get_rows=lambda _params: ValueError("Expecting value"))
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert (r.status_code, r.json()["detail"]) == (502, "Order storage unreachable")
        assert patches == []

    def test_502_when_the_answer_to_the_write_is_not_json(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, orders=[_order(status="awaiting_confirm")],
                        patch_rows=ValueError("Expecting value"))
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert (r.status_code, r.json()["detail"]) == (502, "Order storage unreachable")

    def test_502_when_the_write_fails_in_transit(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, orders=[_order(status="awaiting_confirm")], patch_down=True)
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert (r.status_code, r.json()["detail"]) == (502, "Order storage unreachable")

    def test_502_when_storage_refuses_the_write(self, monkeypatch):
        _set_env(monkeypatch)
        _install_client(monkeypatch, orders=[_order(status="awaiting_confirm")],
                        patch_rows={"message": "upstream"}, patch_status=503)
        r = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert (r.status_code, r.json()["detail"]) == (502, "Order storage unreachable")

    def test_a_confirm_repeated_after_a_lost_answer_reads_as_paid(self, monkeypatch):
        _set_env(monkeypatch)
        stored = [_order(status="awaiting_confirm")]
        writes, gets = [], []
        _install_client(monkeypatch, orders=stored, gets=gets)

        class _AnswerLost(httpx.AsyncClient):
            async def patch(self, url, **kwargs):
                # The write lands; its answer does not come back.
                writes.append(kwargs.get("json"))
                stored[0].update(kwargs.get("json") or {})
                raise httpx.ReadError("answer lost")

        monkeypatch.setattr(httpx, "AsyncClient", _AnswerLost)
        first = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert (first.status_code, first.json()["detail"]) == (502, "Order storage unreachable")
        paid_at = stored[0]["paid_at"]
        assert paid_at
        second = client.post(f"/api/admin/orders/{ORDER_ID}/confirm", headers=ADMIN_AUTH)
        assert second.status_code == 200
        assert second.json() == {"id": ORDER_ID, "status": "paid", "paid_at": paid_at}
        assert len(writes) == 1
        # Each confirm read the row for itself: the second is not answered from memory.
        assert len(gets) == 2


class TestPaymentsAdapter:
    def test_manual_create_order_shape(self):
        row = payments.create_order(
            "manual", device_id=UID, package="full_package", amount_cents=4900,
        )
        assert row["status"] == "pending"
        assert row["channel"] == "manual"
        assert row["amount_cents"] == 4900

    def test_nonpositive_amount_rejected(self):
        with pytest.raises(ValueError):
            payments.create_order("manual", device_id=UID, package="x", amount_cents=0)

    @pytest.mark.parametrize("channel", ["wechat", "alipay", "stripe"])
    def test_real_channels_unimplemented(self, channel):
        with pytest.raises(NotImplementedError):
            payments.create_order(channel, device_id=UID, package="x", amount_cents=1)
        with pytest.raises(NotImplementedError):
            payments.confirm_order(channel, {})
        with pytest.raises(NotImplementedError):
            payments.handle_webhook(channel, {})

    def test_manual_has_no_webhook(self):
        with pytest.raises(NotImplementedError):
            payments.handle_webhook("manual", {})

    def test_unknown_channel_rejected(self):
        with pytest.raises(ValueError):
            payments.confirm_order("paypal", {})

    def test_catalog_accepts_canonical_orders(self):
        for package, offer in payments.PACKAGE_CATALOG.items():
            assert payments.order_matches_catalog(_order(
                package=package,
                amount_cents=offer["amount_cents"],
                currency=offer["currency"],
            ))

    @pytest.mark.parametrize("overrides", [
        {"amount_cents": 1},
        {"currency": "eur"},
        {"package": "free_everything"},
        {"package": None},
        {"channel": "stripe"},
    ])
    def test_catalog_rejects_tampered_orders(self, overrides):
        assert not payments.order_matches_catalog(_order(**overrides))

    def test_confirm_order_rejects_off_catalog_row(self):
        with pytest.raises(ValueError):
            payments.confirm_order("manual", _order(amount_cents=1))
