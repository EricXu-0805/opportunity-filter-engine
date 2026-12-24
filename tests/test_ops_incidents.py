"""W15 operational-incident boundary — backend contract locks.

The invariants this file exists to defend, all of them things the system got
wrong before migration 027 gave operational failures one durable home:

    detection            -> never decides (no status/assignment/resolution)
    a later good run     -> closes a collector failure, NEVER a drift alert
    resolve / suppress   -> requires a recorded decision, no silent closes
    reopen               -> clears the old verdict rather than inheriting it
    every mutation       -> an audit row with the real prior value + an actor
    retry                -> records an ATTEMPT; never delivery, never a fix
    a missing artifact   -> a reported skip, never a 500 from the monitor
    a silent scheduler   -> an incident, because absence has no log line

Supabase is stubbed exactly as tests/test_backend_api.py stubs it for the
admin routes: swap ``ops.httpx.AsyncClient`` for a recorder that answers
PostgREST-shaped requests from in-test fixtures. Nothing here touches a real
project, and no test asserts on a value the route did not have to compute.
"""

from __future__ import annotations

import ast
import inspect
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

from backend.main import app
from backend.routes import ops as ops_mod
from scripts import release_gate
from scripts.check_cron_response import check as check_cron_response

client = TestClient(app)

INCIDENT_ID = "11111111-2222-3333-4444-555555555555"
REPO = Path(__file__).resolve().parents[1]
MIGRATION_031 = REPO / "supabase" / "migrations" / "031_ops_incidents.sql"


def _schema_failure_states() -> set[str]:
    """The values ops_incidents.failure_state's CHECK accepts, read from 031."""
    sql = MIGRATION_031.read_text(encoding="utf-8")
    m = re.search(r"failure_state IS NULL OR failure_state IN \(([^)]*)\)", sql)
    assert m, "031 no longer declares the failure_state CHECK this test parses"
    states = set(re.findall(r"'([a-z_]+)'", m.group(1)))
    assert states, "parsed an empty failure_state CHECK from 031"
    return states


SCHEMA_FAILURE_STATES = _schema_failure_states()


def _heartbeat(name: str = "ops_dead_man_sweep", *, overdue_seconds: int | None = None,
               never_seen: bool = False) -> dict:
    """A heartbeat row as PostgREST would return it.

    ``due_at`` is a generated column in migration 032, so the stub computes it
    the same way the database does rather than letting a test invent a
    deadline the schema would never produce.
    """
    now = datetime.now(UTC)
    if never_seen:
        last_seen, due = None, now - timedelta(seconds=1)
    elif overdue_seconds is not None:
        last_seen = now - timedelta(seconds=2400 + overdue_seconds)
        due = last_seen + timedelta(seconds=2400)
    else:
        last_seen = now - timedelta(minutes=2)
        due = last_seen + timedelta(seconds=2400)
    return {
        "name": name,
        "description": "the dead-man sweep itself",
        "last_seen_at": last_seen.isoformat() if last_seen else None,
        "due_at": due.isoformat(),
        "overdue": now > due,
        "seen_count": 0 if never_seen else 144,
    }


def _incident(**overrides) -> dict:
    row = {
        "id": INCIDENT_ID,
        "kind": "collector_failure",
        "dedup_key": "collector_failure:uiuc_faculty",
        "scope": "uiuc_faculty",
        "entity_type": None,
        "entity_id": None,
        "field": None,
        "title": "Collector 'uiuc_faculty' failed",
        "summary": "403 Forbidden",
        "detail": {"error": "403 Forbidden"},
        "priority": "normal",
        "status": "open",
        "failure_state": "blocked",
        "assigned_to": None,
        "occurrence_count": 3,
        "attempt_count": 0,
        "last_attempt_at": None,
        "resolution": None,
        "resolution_note": None,
        "resolved_by": None,
        "resolved_at": None,
    }
    row.update(overrides)
    return row


class _Resp:
    def __init__(self, data, status_code: int = 200):
        self._data = data
        self.status_code = status_code
        self.text = ""

    def json(self):
        return self._data

    def raise_for_status(self):
        return None


def _install_supabase(
    monkeypatch,
    *,
    incidents=None,
    events=None,
    open_rows=None,
    rpc_result=True,
    calls=None,
    patch_status: int = 200,
    patched=None,
    heartbeats=None,
    rpc_status: int = 200,
    schema_missing: bool = False,
    lookup_fails: bool = False,
):
    """Stub ops.httpx.AsyncClient with a PostgREST-shaped recorder.

    ``calls`` collects every outbound request as
    ``{"method", "url", "params", "json"}`` so a test can assert on the exact
    filter, patch body, audit row, or RPC payload the route produced — the
    only way to prove a detector wrote through the RPC rather than touching
    the table directly. ``lookup_fails`` makes a detector's read of one
    stored incident (``_Recorder.lookup``) fail in transport.
    """
    incidents = [] if incidents is None else incidents
    events = [] if events is None else events
    # A healthy database by default: the sweep checked in two minutes ago.
    # Every scan test runs the dead-man detector, and a stub that answered
    # "no such row" would have them all silently asserting against an extra
    # not-installed incident.
    heartbeats = [_heartbeat()] if heartbeats is None else heartbeats
    # PostgREST's answer when migration 032 has not been applied: 404 with the
    # schema-cache code, for the view (PGRST205) and the routine (PGRST202).
    missing_view = _Resp({"code": "PGRST205", "message": "Could not find the "
                          "table 'public.ops_heartbeat_status' in the schema cache"}, 404)
    missing_rpc = _Resp({"code": "PGRST202", "message": "Could not find the "
                         "function public.record_ops_heartbeat in the schema cache"}, 404)

    def _record(entry):
        if calls is not None:
            calls.append(entry)

    class _Client:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, params=None, headers=None, **kwargs):
            _record({"method": "GET", "url": url, "params": params or {}})
            if "ops_heartbeat" in url:
                return missing_view if schema_missing else _Resp(heartbeats)
            if "ops_incident_events" in url:
                return _Resp(events)
            if "ops_incidents" in url:
                select = (params or {}).get("select")
                if select in ("kind,priority,dedup_key,status", "dedup_key"):
                    return _Resp(open_rows if open_rows is not None else incidents)
                if select == "dedup_key,status,detail" and lookup_fails:
                    raise ConnectionError("connection reset by peer")
                return _Resp(incidents)
            return _Resp([])

        async def post(self, url, json=None, headers=None, **kwargs):
            _record({"method": "POST", "url": url, "json": json})
            if "/rpc/" in url:
                if schema_missing and url.endswith("record_ops_heartbeat"):
                    return missing_rpc
                # Postgres enforces 031's CHECK inside the RPC; a stub that
                # accepted any value hid three detectors that were rejected in
                # production on every run.
                if url.endswith("record_ops_incident"):
                    state = (json or {}).get("p_failure_state")
                    if state is not None and state not in SCHEMA_FAILURE_STATES:
                        return _Resp({"code": "23514", "message": (
                            'new row for relation "ops_incidents" violates '
                            'check constraint "ops_incidents_failure_state_check"'
                        )}, 400)
                return _Resp(rpc_result, status_code=rpc_status)
            return _Resp([], status_code=201)

        async def patch(self, url, params=None, headers=None, json=None, **kwargs):
            _record({"method": "PATCH", "url": url, "params": params or {}, "json": json})
            if patched is not None:
                patched.append(json)
            base = incidents[0] if incidents else _incident()
            return _Resp([{**base, **(json or {})}], status_code=patch_status)

    monkeypatch.setattr(ops_mod.httpx, "AsyncClient", _Client)


def _admin_env(monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "admin-ok")
    monkeypatch.setenv("SUPABASE_URL", "https://proj.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-key")


def _hdr(**extra):
    return {"X-Admin-Token": "admin-ok", **extra}


def _rpcs(calls, fn: str) -> list[dict]:
    return [c["json"] for c in calls if c["method"] == "POST" and c["url"].endswith(f"/rpc/{fn}")]


def _incident_for(calls, dedup_key: str) -> dict:
    """The one recorded incident with this dedup_key.

    Tests used to unpack the whole list, which meant every new detector broke
    every unrelated scan assertion — twice in one day. Name what you mean.
    """
    (payload,) = (p for p in _rpcs(calls, "record_ops_incident")
                  if p["p_dedup_key"] == dedup_key)
    return payload


def _events(calls) -> list[dict]:
    rows: list[dict] = []
    for c in calls:
        if c["method"] == "POST" and c["url"].endswith("ops_incident_events"):
            rows.extend(c["json"])
    return rows


# ---------------------------------------------------------------------------
# Auth + configuration gates
# ---------------------------------------------------------------------------

class TestOpsAuthGates:
    """The queue holds every operational failure in the product: no token, no
    access, and no route may fall back to an unauthenticated read."""

    def test_list_503_when_admin_token_unset(self, monkeypatch):
        monkeypatch.delenv("ADMIN_TOKEN", raising=False)
        assert client.get("/api/admin/ops/incidents").status_code == 503

    def test_list_401_when_wrong_token(self, monkeypatch):
        monkeypatch.setenv("ADMIN_TOKEN", "admin-ok")
        r = client.get("/api/admin/ops/incidents", headers={"X-Admin-Token": "nope"})
        assert r.status_code == 401

    def test_detail_and_mutations_are_gated(self, monkeypatch):
        monkeypatch.setenv("ADMIN_TOKEN", "admin-ok")
        bad = {"X-Admin-Token": "nope"}
        assert client.get(f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=bad).status_code == 401
        assert client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=bad, json={"priority": "high"}
        ).status_code == 401
        assert client.post(
            f"/api/admin/ops/incidents/{INCIDENT_ID}/retry", headers=bad
        ).status_code == 401

    def test_503_when_supabase_unconfigured(self, monkeypatch):
        # An empty queue would read as "nothing to do" — the exact silent
        # emptiness this feature removes. Fail loudly instead.
        monkeypatch.setenv("ADMIN_TOKEN", "admin-ok")
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
        r = client.get("/api/admin/ops/incidents", headers=_hdr())
        assert r.status_code == 503
        assert "not configured" in r.json()["detail"]

    def test_scan_503_without_cron_secret(self, monkeypatch):
        monkeypatch.delenv("CRON_SECRET", raising=False)
        assert client.post("/api/cron/ops-scan").status_code == 503

    def test_scan_401_with_wrong_secret(self, monkeypatch):
        monkeypatch.setenv("CRON_SECRET", "cron-ok")
        r = client.post("/api/cron/ops-scan", headers={"Authorization": "Bearer wrong"})
        assert r.status_code == 401
        assert client.post("/api/cron/ops-scan").status_code == 401


# ---------------------------------------------------------------------------
# GET /admin/ops/incidents
# ---------------------------------------------------------------------------

class TestIncidentList:
    def test_unfiltered_default_returns_every_status(self, monkeypatch):
        """No filter means NO filter.

        The console's "Any status" option sends neither ``status`` nor
        ``unresolved_only``; if the route quietly dropped closed incidents,
        that option would show a queue with rows missing and no indication
        any were withheld.
        """
        _admin_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, incidents=[_incident()], calls=calls)

        r = client.get("/api/admin/ops/incidents", headers=_hdr())
        assert r.status_code == 200
        listing = next(c for c in calls if c["method"] == "GET" and c["params"].get("select") == "*")
        assert "status" not in listing["params"]
        assert r.json()["filters"]["excluded_statuses"] == []

    def test_unresolved_only_excludes_closed_incidents(self, monkeypatch):
        _admin_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, incidents=[_incident()], calls=calls)

        r = client.get(
            "/api/admin/ops/incidents", headers=_hdr(), params={"unresolved_only": "true"},
        )
        assert r.status_code == 200
        listing = next(c for c in calls if c["method"] == "GET" and c["params"].get("select") == "*")
        # "Outstanding" is two excluded values, not one selected one.
        assert listing["params"]["status"] == "not.in.(resolved,suppressed)"
        body = r.json()
        assert body["filters"]["unresolved_only"] is True
        assert body["filters"]["excluded_statuses"] == ["resolved", "suppressed"]

    def test_unresolved_only_with_explicit_status_is_a_400(self, monkeypatch):
        _admin_env(monkeypatch)
        _install_supabase(monkeypatch, incidents=[])
        # Contradictory filters resolve to an error, never to whichever the
        # implementation happens to apply last.
        r = client.get(
            "/api/admin/ops/incidents", headers=_hdr(),
            params={"unresolved_only": "true", "status": "resolved"},
        )
        assert r.status_code == 400

    def test_filters_are_passed_through(self, monkeypatch):
        _admin_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, incidents=[], calls=calls)

        r = client.get(
            "/api/admin/ops/incidents",
            headers=_hdr(),
            params={
                "kind": "data_drift", "status": "acknowledged", "priority": "high",
                "assigned_to": "ana", "scope": "uiuc_faculty", "limit": 10,
            },
        )
        assert r.status_code == 200
        p = next(c for c in calls if c["method"] == "GET" and c["params"].get("select") == "*")["params"]
        assert p["kind"] == "eq.data_drift"
        assert p["status"] == "eq.acknowledged"
        assert p["priority"] == "eq.high"
        assert p["assigned_to"] == "eq.ana"
        assert p["scope"] == "eq.uiuc_faculty"
        assert p["limit"] == "10"

    def test_unknown_enum_is_400_not_500(self, monkeypatch):
        _admin_env(monkeypatch)
        _install_supabase(monkeypatch)
        for params in ({"kind": "nope"}, {"status": "nope"}, {"priority": "nope"}):
            r = client.get("/api/admin/ops/incidents", headers=_hdr(), params=params)
            assert r.status_code == 400

    def test_limit_is_bounded(self, monkeypatch):
        _admin_env(monkeypatch)
        _install_supabase(monkeypatch)
        assert client.get(
            "/api/admin/ops/incidents", headers=_hdr(), params={"limit": 500}
        ).status_code == 422
        assert client.get(
            "/api/admin/ops/incidents", headers=_hdr(), params={"limit": 0}
        ).status_code == 422

    def test_rollup_counts_open_work_per_kind(self, monkeypatch):
        _admin_env(monkeypatch)
        open_rows = [
            {"kind": "collector_failure", "priority": "high"},
            {"kind": "collector_failure", "priority": "normal"},
            {"kind": "data_drift", "priority": "high"},
            {"kind": "notification_failure", "priority": "low"},
        ]
        _install_supabase(monkeypatch, incidents=[_incident()], open_rows=open_rows)

        body = client.get(
            "/api/admin/ops/incidents", headers=_hdr(), params={"kind": "collector_failure"}
        ).json()
        rollup = body["rollup"]
        # The rollup ignores the caller's filter on purpose: narrowing to one
        # kind must never hide that another kind is on fire.
        assert rollup["open_by_kind"] == {
            "collector_failure": 2, "data_drift": 1,
            "notification_failure": 1, "manual_review": 0,
        }
        assert rollup["open_total"] == 4
        assert rollup["release_blocking_total"] == 4
        assert rollup["truncated"] is False

    def test_rollup_sets_snapshot_reminders_apart_from_release_blocking_work(self, monkeypatch):
        """The release gate reads release_blocking_total: a reminder that a
        hand-exported snapshot needs a new export is still counted in the
        queue, but it is not a fault in what is deployed."""
        _admin_env(monkeypatch)
        reminder = "manual_review:snapshot_refresh:cmu_uro_projects"
        open_rows = [
            {"kind": "manual_review", "priority": "normal", "dedup_key": reminder},
            {"kind": "manual_review", "priority": "normal", "dedup_key": "manual_review:publication:1"},
            {"kind": "data_drift", "priority": "high", "dedup_key": "data_drift:x:y"},
        ]
        _install_supabase(monkeypatch, incidents=[_incident()], open_rows=open_rows)

        rollup = client.get(
            "/api/admin/ops/incidents", headers=_hdr(), params={"unresolved_only": "true"}
        ).json()["rollup"]
        assert rollup["open_by_kind"]["manual_review"] == 2
        assert rollup["open_total"] == 3
        assert rollup["open_snapshot_reminders"] == 1
        assert rollup["release_blocking_total"] == 2

    def test_rollup_lists_acknowledged_incidents_apart_from_release_blocking_work(self, monkeypatch):
        """Q11: an incident an operator has acknowledged is accepted pending
        work. The release gate lists it beside its verdict and does not block
        on it; an incident nobody has acknowledged still blocks."""
        _admin_env(monkeypatch)
        _install_supabase(monkeypatch, incidents=[_incident()], open_rows=[
            {"kind": "collector_failure", "priority": "high", "status": "acknowledged",
             "dedup_key": "collector_failure:stale_shard:uiuc_faculty"},
        ])
        rollup = client.get(
            "/api/admin/ops/incidents", headers=_hdr(), params={"unresolved_only": "true"}
        ).json()["rollup"]
        assert rollup["open_total"] == 1
        assert rollup["acknowledged"] == ["collector_failure:stale_shard:uiuc_faculty"]
        assert rollup["release_blocking_total"] == 0
        got = release_gate.check_open_incidents(
            {"observed_at": datetime.now(UTC).isoformat(), "rollup": rollup})
        assert got["status"] == release_gate.PASS
        assert "1 acknowledged incident(s) pending" in got["detail"]
        assert "collector_failure:stale_shard:uiuc_faculty" in got["detail"]

        for status in ("open", "investigating"):
            _install_supabase(monkeypatch, incidents=[_incident()], open_rows=[
                {"kind": "collector_failure", "priority": "high", "status": status,
                 "dedup_key": "collector_failure:stale_shard:uiuc_faculty"},
            ])
            rollup = client.get(
                "/api/admin/ops/incidents", headers=_hdr(), params={"unresolved_only": "true"}
            ).json()["rollup"]
            assert (rollup["acknowledged"], rollup["release_blocking_total"]) == ([], 1), status
            got = release_gate.check_open_incidents(
                {"observed_at": datetime.now(UTC).isoformat(), "rollup": rollup})
            assert got["status"] == release_gate.FAIL, status
            assert got["detail"] == "1 unresolved incident(s)", status

    def test_the_snapshot_reminder_key_is_the_one_set_apart(self):
        from src.collectors import cmu_uro_projects

        assert cmu_uro_projects.REMINDER_DEDUP_KEY.startswith(ops_mod.SNAPSHOT_REMINDER_PREFIX)


class TestIncidentDetail:
    def test_returns_incident_with_its_events(self, monkeypatch):
        _admin_env(monkeypatch)
        events = [
            {"action": "detected", "actor": "detector", "to_value": "blocked"},
            {"action": "assigned", "actor": "ana", "to_value": "ana"},
        ]
        _install_supabase(monkeypatch, incidents=[_incident()], events=events)

        body = client.get(f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=_hdr()).json()
        assert body["incident"]["dedup_key"] == "collector_failure:uiuc_faculty"
        assert body["event_count"] == 2
        assert [e["action"] for e in body["events"]] == ["detected", "assigned"]

    def test_404_for_unknown_incident(self, monkeypatch):
        _admin_env(monkeypatch)
        _install_supabase(monkeypatch, incidents=[])
        r = client.get(f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=_hdr())
        assert r.status_code == 404

    def test_400_for_non_uuid(self, monkeypatch):
        _admin_env(monkeypatch)
        _install_supabase(monkeypatch)
        assert client.get("/api/admin/ops/incidents/not-a-uuid", headers=_hdr()).status_code == 400


# ---------------------------------------------------------------------------
# PATCH /admin/ops/incidents/{id}
# ---------------------------------------------------------------------------

class TestIncidentMutation:
    def test_assign_writes_event_with_real_prior_value_and_actor(self, monkeypatch):
        _admin_env(monkeypatch)
        calls: list = []
        _install_supabase(
            monkeypatch, incidents=[_incident(assigned_to="ana")], calls=calls,
        )

        r = client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}",
            headers=_hdr(**{"X-Admin-Actor": "bo"}),
            json={"assigned_to": "cleo"},
        )
        assert r.status_code == 200
        assert r.json()["changed"] == ["assigned_to"]
        (event,) = _events(calls)
        assert event["action"] == "assigned"
        # from_value is read from the row, not echoed from the request.
        assert event["from_value"] == "ana"
        assert event["to_value"] == "cleo"
        assert event["actor"] == "bo"

    def test_unassign_and_default_actor(self, monkeypatch):
        _admin_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, incidents=[_incident(assigned_to="ana")], calls=calls)

        r = client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=_hdr(), json={"assigned_to": "  "},
        )
        assert r.status_code == 200
        (event,) = _events(calls)
        assert event["action"] == "unassigned"
        assert event["actor"] == "operator"

    def test_actor_cannot_claim_the_detector_identity(self, monkeypatch):
        _admin_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, incidents=[_incident()], calls=calls)

        client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}",
            headers=_hdr(**{"X-Admin-Actor": "Detector"}),
            json={"priority": "urgent"},
        )
        (event,) = _events(calls)
        # 'detector' is what the RPCs write for machine sightings; a human
        # decision must not be able to wear that label.
        assert event["actor"] == "operator"

    def test_priority_change_is_logged(self, monkeypatch):
        _admin_env(monkeypatch)
        calls: list = []
        patched: list = []
        _install_supabase(monkeypatch, incidents=[_incident()], calls=calls, patched=patched)

        r = client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=_hdr(), json={"priority": "urgent"},
        )
        assert r.status_code == 200
        assert patched[0]["priority"] == "urgent"
        (event,) = _events(calls)
        assert (event["action"], event["from_value"], event["to_value"]) == (
            "priority_changed", "normal", "urgent",
        )

    def test_status_change_is_logged(self, monkeypatch):
        _admin_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, incidents=[_incident()], calls=calls)

        r = client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=_hdr(),
            json={"status": "investigating"},
        )
        assert r.status_code == 200
        (event,) = _events(calls)
        assert (event["action"], event["from_value"], event["to_value"]) == (
            "status_changed", "open", "investigating",
        )

    def test_resolve_without_resolution_is_400_and_writes_nothing(self, monkeypatch):
        _admin_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, incidents=[_incident()], calls=calls)

        r = client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=_hdr(), json={"status": "resolved"},
        )
        assert r.status_code == 400
        assert "resolution is required" in r.json()["detail"]
        # No silent close: the row was never touched.
        assert [c for c in calls if c["method"] == "PATCH"] == []

    def test_suppress_without_resolution_is_400(self, monkeypatch):
        _admin_env(monkeypatch)
        _install_supabase(monkeypatch, incidents=[_incident()])
        r = client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=_hdr(), json={"status": "suppressed"},
        )
        assert r.status_code == 400

    def test_resolve_with_decision_stamps_and_logs(self, monkeypatch):
        _admin_env(monkeypatch)
        calls: list = []
        patched: list = []
        _install_supabase(monkeypatch, incidents=[_incident()], calls=calls, patched=patched)

        r = client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}",
            headers=_hdr(**{"X-Admin-Actor": "ana"}),
            json={
                "status": "resolved", "resolution": "legitimate_change",
                "resolution_note": "department really did shrink",
            },
        )
        assert r.status_code == 200
        body = patched[0]
        assert body["status"] == "resolved"
        assert body["resolution"] == "legitimate_change"
        assert body["resolution_note"] == "department really did shrink"
        assert body["resolved_by"] == "ana"
        assert body["resolved_at"]
        (event,) = _events(calls)
        assert event["action"] == "resolved"
        assert event["note"] == "legitimate_change"

    def test_reopen_clears_the_previous_decision(self, monkeypatch):
        _admin_env(monkeypatch)
        calls: list = []
        patched: list = []
        resolved = _incident(
            status="resolved", resolution="wont_fix", resolution_note="ignore",
            resolved_by="ana", resolved_at="2026-08-01T00:00:00+00:00",
        )
        _install_supabase(monkeypatch, incidents=[resolved], calls=calls, patched=patched)

        r = client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=_hdr(), json={"status": "open"},
        )
        assert r.status_code == 200
        body = patched[0]
        # A reopened incident must not inherit the verdict on its old life.
        assert body["resolution"] is None
        assert body["resolution_note"] is None
        assert body["resolved_by"] is None
        assert body["resolved_at"] is None
        (event,) = _events(calls)
        assert (event["action"], event["from_value"], event["to_value"]) == (
            "reopened", "resolved", "open",
        )

    def test_reopen_refuses_a_simultaneous_resolution(self, monkeypatch):
        _admin_env(monkeypatch)
        _install_supabase(monkeypatch, incidents=[_incident(status="resolved", resolution="fixed")])
        r = client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=_hdr(),
            json={"status": "open", "resolution": "duplicate"},
        )
        assert r.status_code == 400

    def test_resolution_without_terminal_status_is_400(self, monkeypatch):
        _admin_env(monkeypatch)
        _install_supabase(monkeypatch, incidents=[_incident()])
        r = client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=_hdr(),
            json={"resolution": "fixed"},
        )
        assert r.status_code == 400

    def test_unknown_enum_values_are_400_not_500(self, monkeypatch):
        _admin_env(monkeypatch)
        _install_supabase(monkeypatch, incidents=[_incident()])
        for payload in (
            {"status": "closed"},            # feedback's vocabulary, not this one
            {"priority": "critical"},
            {"status": "resolved", "resolution": "solved"},
        ):
            r = client.patch(
                f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=_hdr(), json=payload,
            )
            assert r.status_code == 400, payload

    def test_noop_patch_writes_nothing(self, monkeypatch):
        _admin_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, incidents=[_incident(priority="normal")], calls=calls)
        r = client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=_hdr(), json={"priority": "normal"},
        )
        assert r.status_code == 200
        assert r.json()["changed"] == []
        assert [c for c in calls if c["method"] in ("PATCH", "POST")] == []

    def test_404_for_unknown_incident(self, monkeypatch):
        _admin_env(monkeypatch)
        _install_supabase(monkeypatch, incidents=[])
        r = client.patch(
            f"/api/admin/ops/incidents/{INCIDENT_ID}", headers=_hdr(), json={"priority": "high"},
        )
        assert r.status_code == 404


# ---------------------------------------------------------------------------
# POST /admin/ops/incidents/{id}/retry
# ---------------------------------------------------------------------------

class TestIncidentRetry:
    def test_retry_records_an_attempt_and_investigating_status(self, monkeypatch):
        _admin_env(monkeypatch)
        calls: list = []
        patched: list = []
        _install_supabase(
            monkeypatch,
            incidents=[_incident(kind="notification_failure", attempt_count=2)],
            calls=calls, patched=patched,
        )

        r = client.post(
            f"/api/admin/ops/incidents/{INCIDENT_ID}/retry",
            headers=_hdr(**{"X-Admin-Actor": "ana"}),
        )
        assert r.status_code == 200
        body = patched[0]
        assert body["attempt_count"] == 3
        assert body["last_attempt_at"]
        assert body["status"] == "investigating"
        (event,) = _events(calls)
        assert event["action"] == "retried"
        assert event["actor"] == "ana"

    def test_retry_never_resolves_or_claims_delivery(self, monkeypatch):
        _admin_env(monkeypatch)
        calls: list = []
        patched: list = []
        _install_supabase(
            monkeypatch,
            incidents=[_incident(kind="notification_failure", status="investigating")],
            calls=calls, patched=patched,
        )

        r = client.post(f"/api/admin/ops/incidents/{INCIDENT_ID}/retry", headers=_hdr())
        assert r.status_code == 200
        body = r.json()
        # An attempt is not an outcome.
        assert body["delivery_claimed"] is False
        assert body["resolved"] is False
        assert body["incident"]["status"] != "resolved"
        assert body["incident"]["resolution"] is None
        written = patched[0]
        assert "resolution" not in written
        assert "resolved_at" not in written
        assert "last_success_at" not in written
        # failure_state is detector evidence; an operator retry cannot flip it
        # to 'recovered'.
        assert "failure_state" not in written
        # An already-triaged incident keeps its status.
        assert "status" not in written
        # Nothing was sent: the only outbound writes are the bookkeeping PATCH
        # and its audit row.
        assert _rpcs(calls, "record_ops_recovery") == []

    def test_retry_rejected_for_non_retryable_kinds(self, monkeypatch):
        _admin_env(monkeypatch)
        for kind in ("data_drift", "manual_review"):
            _install_supabase(monkeypatch, incidents=[_incident(kind=kind)])
            r = client.post(f"/api/admin/ops/incidents/{INCIDENT_ID}/retry", headers=_hdr())
            assert r.status_code == 400, kind

    def test_retry_rejected_on_a_closed_incident(self, monkeypatch):
        _admin_env(monkeypatch)
        _install_supabase(
            monkeypatch,
            incidents=[_incident(status="resolved", resolution="fixed")],
        )
        r = client.post(f"/api/admin/ops/incidents/{INCIDENT_ID}/retry", headers=_hdr())
        assert r.status_code == 409

    def test_retry_404_for_unknown_incident(self, monkeypatch):
        _admin_env(monkeypatch)
        _install_supabase(monkeypatch, incidents=[])
        r = client.post(f"/api/admin/ops/incidents/{INCIDENT_ID}/retry", headers=_hdr())
        assert r.status_code == 404


# ---------------------------------------------------------------------------
# POST /api/cron/ops-scan — the detector
# ---------------------------------------------------------------------------

def _scan_env(monkeypatch):
    monkeypatch.setenv("CRON_SECRET", "cron-ok")
    monkeypatch.setenv("SUPABASE_URL", "https://proj.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-key")


def _write_artifacts(monkeypatch, tmp_path, *, snapshot=None, history=None,
                     tracking=None, source_health=None, remediation_ledger=None,
                     uro_snapshot=None):
    """Point the detector at tmp artifacts; omit one to simulate it missing.

    Every path is redirected, including the ones a test does not populate:
    left pointing at the repo the detector would scan the real committed
    ledger and open incidents for whatever is genuinely stale today, so a
    test's assertions would depend on the state of production data.

    ``remediation_ledger`` is redirected for the same reason: the repository
    ships a real one, so a test about the collector detector would otherwise
    open a publication-remediation incident off whatever the last remediation
    run left on disk, and every RPC-count assertion in this file would be
    measuring that too.
    """
    status_path = tmp_path / "collector_status.json"
    history_path = tmp_path / "collector_status_history.jsonl"
    tracking_path = tmp_path / "professor_tracking.json"
    ledger_path = tmp_path / "publication_remediation_ledger.jsonl"
    health_path = tmp_path / "source_health.json"
    uro_path = tmp_path / "cmu_uro_projects.json"
    if uro_snapshot is not None:
        uro_path.write_text(json.dumps(uro_snapshot), encoding="utf-8")
    monkeypatch.setattr(ops_mod, "_URO_SNAPSHOT_PATH", uro_path)
    if source_health is not None:
        health_path.write_text(json.dumps(source_health), encoding="utf-8")
    monkeypatch.setattr(ops_mod, "_SOURCE_HEALTH_PATH", health_path)
    if snapshot is not None:
        status_path.write_text(json.dumps(snapshot), encoding="utf-8")
    if history is not None:
        history_path.write_text(
            "".join(json.dumps(e) + "\n" for e in history), encoding="utf-8"
        )
    if tracking is not None:
        tracking_path.write_text(json.dumps(tracking), encoding="utf-8")
    if remediation_ledger is not None:
        ledger_path.write_text(
            "".join(json.dumps(e) + "\n" for e in remediation_ledger), encoding="utf-8"
        )
    monkeypatch.setattr(ops_mod, "_COLLECTOR_STATUS_PATH", status_path)
    monkeypatch.setattr(ops_mod, "_COLLECTOR_HISTORY_PATH", history_path)
    monkeypatch.setattr(ops_mod, "_TRACKING_PATH", tracking_path)
    monkeypatch.setattr(ops_mod, "_REMEDIATION_LEDGER_PATH", ledger_path)


def _run_scan():
    return client.post("/api/cron/ops-scan", headers={"Authorization": "Bearer cron-ok"})


class TestOpsScanCollectors:
    def test_errored_source_opens_an_incident(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "2026-08-07T03:00:00+00:00",
            "sources": {
                "uiuc_faculty": {"status": "error", "error": "403 Forbidden (WAF)", "fetched": 0},
            },
        })

        r = _run_scan()
        assert r.status_code == 200
        payload = _incident_for(calls, "collector_failure:uiuc_faculty")
        assert payload["p_kind"] == "collector_failure"
        assert payload["p_scope"] == "uiuc_faculty"
        assert payload["p_failure_state"] == "blocked"
        assert payload["p_detail"]["error"] == "403 Forbidden (WAF)"
        assert payload["p_detail"]["run_timestamp"] == "2026-08-07T03:00:00+00:00"

    def test_failure_state_classification_and_truncation(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t",
            "sources": {
                "a_blocked": {"status": "error", "error": "Cloudflare challenge page"},
                "b_timeout": {"status": "error", "error": "Read timed out after 30s"},
                "c_other": {"status": "error", "error": "x" * 900},
            },
        })
        _run_scan()

        by_key = {p["p_dedup_key"]: p for p in _rpcs(calls, "record_ops_incident")}
        assert by_key["collector_failure:a_blocked"]["p_failure_state"] == "blocked"
        assert by_key["collector_failure:b_timeout"]["p_failure_state"] == "timed_out"
        other = by_key["collector_failure:c_other"]
        assert other["p_failure_state"] == "failed"
        # Evidence is bounded: an incident payload is not a log sink.
        assert len(other["p_detail"]["error"]) <= 300

    def test_ok_source_records_a_verified_recovery(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(
            monkeypatch, open_rows=[{"dedup_key": "collector_failure:uiuc_faculty"}], calls=calls,
        )
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t",
            "sources": {"uiuc_faculty": {"status": "ok", "fetched": 120}},
        })

        r = _run_scan()
        (payload,) = _rpcs(calls, "record_ops_recovery")
        assert payload["p_dedup_key"] == "collector_failure:uiuc_faculty"
        assert payload["p_auto_resolve"] is True
        assert payload["p_note"] == "verified successful run"
        assert r.json()["recovered"] == 1
        assert _rpcs(calls, "record_ops_incident") == []

    def test_healthy_source_without_an_incident_makes_no_rpc_call(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t", "sources": {"fine": {"status": "ok", "fetched": 10}},
        })
        _run_scan()
        assert _rpcs(calls, "record_ops_recovery") == []
        assert _rpcs(calls, "record_ops_incident") == []

    def test_fatal_error_is_surfaced_as_an_incident(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t", "fatal_error": "MemoryError during assembly", "sources": {},
        })
        _run_scan()

        (payload,) = _rpcs(calls, "record_ops_incident")
        assert payload["p_dedup_key"] == "collector_failure:refresh_run"
        assert payload["p_priority"] == "urgent"
        assert "MemoryError" in payload["p_detail"]["error"]


class TestOpsScanReleaseDegradation:
    """#725 stopped an unreachable host from vetoing publication. This is what
    replaced the veto: the gap becomes a tracked incident instead of one line
    in a run log nobody reads."""

    def test_a_dark_school_opens_a_high_priority_incident(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "2026-08-08T06:12:00+00:00",
            "sources": {"campus_graph:umich": {"status": "ok", "fetched": 12}},
            "release": {
                "ready": True,
                "degradations": [{
                    "kind": "dark_crawl",
                    "source": "campus_graph:umich",
                    "detail": "0/9 seed pages, 0/6 crawl sources",
                }],
            },
        })

        r = _run_scan()
        assert r.status_code == 200
        payload = _incident_for(
            calls, "collector_failure:degraded:dark_crawl:campus_graph:umich")
        assert payload["p_kind"] == "collector_failure"
        assert payload["p_scope"] == "campus_graph:umich"
        assert payload["p_priority"] == "high"
        assert payload["p_detail"]["published"] is True
        assert "0/9 seed pages" in payload["p_detail"]["detail"]

    def test_lesser_gaps_open_at_normal_priority(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t",
            "sources": {"campus_graph:caltech": {"status": "ok", "fetched": 31}},
            "release": {"ready": True, "degradations": [
                {"kind": "seed_pages_unreached", "source": "campus_graph:caltech",
                 "detail": "15/17, 2 failed"},
                {"kind": "crawl_errors", "source": "campus_graph:caltech",
                 "detail": "seed fetch failed"},
            ]},
        })

        _run_scan()
        opened = _rpcs(calls, "record_ops_incident")
        assert {p["p_dedup_key"] for p in opened} == {
            "collector_failure:degraded:seed_pages_unreached:campus_graph:caltech",
            "collector_failure:degraded:crawl_errors:campus_graph:caltech",
        }
        assert {p["p_priority"] for p in opened} == {"normal"}

    def test_a_clean_run_of_that_source_closes_it(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, calls=calls, open_rows=[
            {"dedup_key": "collector_failure:degraded:dark_crawl:campus_graph:umich"},
        ])
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t",
            "sources": {"campus_graph:umich": {"status": "ok", "fetched": 40}},
            "release": {"ready": True, "degradations": []},
        })

        r = _run_scan()
        (payload,) = _rpcs(calls, "record_ops_recovery")
        assert payload["p_dedup_key"] == (
            "collector_failure:degraded:dark_crawl:campus_graph:umich"
        )
        assert payload["p_auto_resolve"] is True
        assert r.json()["recovered"] == 1

    def test_a_shard_that_never_touched_the_source_closes_nothing(
        self, monkeypatch, tmp_path
    ):
        """THE rotation trap: Monday's run says nothing about Michigan.

        Absence from a shard is not evidence of recovery, and treating it as
        such would silently clear every school's incident once a week.
        """
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, calls=calls, open_rows=[
            {"dedup_key": "collector_failure:degraded:dark_crawl:campus_graph:umich"},
        ])
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t",
            "sources": {"campus_graph:uiuc": {"status": "ok", "fetched": 40}},
            "release": {"ready": True, "degradations": []},
        })

        _run_scan()
        assert _rpcs(calls, "record_ops_recovery") == []

    def test_a_source_that_ran_and_failed_closes_nothing(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, calls=calls, open_rows=[
            {"dedup_key": "collector_failure:degraded:dark_crawl:campus_graph:umich"},
        ])
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t",
            "sources": {"campus_graph:umich": {"status": "error", "error": "boom"}},
            "release": {"ready": False, "degradations": []},
        })

        _run_scan()
        assert _rpcs(calls, "record_ops_recovery") == []

    def test_a_snapshot_predating_the_field_is_skipped_not_guessed_at(
        self, monkeypatch, tmp_path
    ):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t",
            "sources": {"campus_graph:umich": {"status": "ok", "fetched": 12}},
            "release": {"ready": True, "warnings": ["something"]},
        })

        r = _run_scan()
        skipped = {s["detector"] for s in r.json()["skipped"]}
        assert "release_degradation" in skipped
        assert _rpcs(calls, "record_ops_incident") == []


class TestOpsScanDrift:
    def test_large_fetched_drop_opens_a_high_priority_drift_incident(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(
            monkeypatch, tmp_path,
            snapshot={
                "timestamp": "2026-08-07T03:00:00+00:00",
                "sources": {"purdue": {"status": "ok", "fetched": 40}},
            },
            history=[
                {"t": "2026-08-06T03:00:00+00:00", "sources": {"purdue": {"fetched": 200}}},
                # The current run appends its own row; comparing against it
                # would always show zero change.
                {"t": "2026-08-07T03:00:00+00:00", "sources": {"purdue": {"fetched": 40}}},
            ],
        )

        r = _run_scan()
        payload = _incident_for(calls, "data_drift:purdue:fetched")
        assert payload["p_kind"] == "data_drift"
        assert payload["p_priority"] == "high"
        detail = payload["p_detail"]
        assert detail["metric"] == "fetched"
        assert detail["previous"] == 200
        assert detail["current"] == 40
        assert detail["threshold_pct"] == -30.0
        assert r.json()["detectors"]["data_drift"]["drifted"] == 1

    def test_small_or_shallow_drops_are_ignored(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(
            monkeypatch, tmp_path,
            snapshot={"timestamp": "now", "sources": {
                # 50% down but only 6 records: a tiny department wobbling.
                "tiny": {"status": "ok", "fetched": 6},
                # 100 records down but only 20%: within normal churn.
                "shallow": {"status": "ok", "fetched": 400},
            }},
            history=[{"t": "before", "sources": {
                "tiny": {"fetched": 12}, "shallow": {"fetched": 500},
            }}],
        )
        _run_scan()
        assert _rpcs(calls, "record_ops_incident") == []

    def test_recovered_counts_never_auto_resolve_a_drift_alert(self, monkeypatch, tmp_path):
        """A later successful run must NOT suppress a drift alert (027 §17).

        The source below runs green and its count is back to normal — the very
        situation that would silently clear the alert if drift recoveries were
        auto-resolved. The only recovery permitted here is the collector-level
        one; the drift dedup_key must be left for a human.
        """
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[
            {"dedup_key": "collector_failure:purdue"},
            {"dedup_key": "data_drift:purdue:fetched"},
        ], calls=calls)
        _write_artifacts(
            monkeypatch, tmp_path,
            snapshot={"timestamp": "now", "sources": {"purdue": {"status": "ok", "fetched": 200}}},
            history=[{"t": "before", "sources": {"purdue": {"fetched": 40}}}],
        )
        _run_scan()

        recoveries = _rpcs(calls, "record_ops_recovery")
        assert [r["p_dedup_key"] for r in recoveries] == ["collector_failure:purdue"]
        assert all(r["p_auto_resolve"] is True for r in recoveries)
        assert not any("data_drift" in r["p_dedup_key"] for r in recoveries)


class TestOpsScanProfessorTracking:
    def test_not_release_ready_opens_an_incident_with_failing_reasons(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, tracking={
            "schema_version": 2,
            "profiles": {},
            "release": {
                "release_ready": False,
                "freshness_pct": 81.2,
                "fully_stale_school_count": 2,
                "fully_stale_schools": ["ucsd", "unc"],
                "computed_at": "2026-08-06T11:02:08+00:00",
                "checks": {
                    "schema_v2": True, "events_valid": True,
                    "freshness_min_pct": False, "no_fully_stale_school": False,
                    "refresh_ok": True,
                },
            },
        })

        _run_scan()
        (payload,) = _rpcs(calls, "record_ops_incident")
        assert payload["p_kind"] == "data_drift"
        assert payload["p_dedup_key"] == "data_drift:professor_tracking:release_ready"
        assert payload["p_detail"]["failing_checks"] == [
            "freshness_min_pct", "no_fully_stale_school",
        ]
        assert payload["p_detail"]["freshness_pct"] == 81.2

    def test_a_disabled_feature_does_not_open_its_own_release_blocker(
            self, monkeypatch, tmp_path):
        """professor_signals is off, so nothing user-facing reads this artifact.

        Filing a `high` incident here every day was blocking the release
        through `open_incidents` — a disabled feature manufacturing its own
        blocker, which is how a queue nobody can drain becomes a queue nobody
        reads.
        """
        from backend.routes import ops as ops_module
        monkeypatch.setattr(ops_module, "feature_enabled",
                            lambda feature: feature != "professor_signals")
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, tracking={
            "schema_version": 2,
            "profiles": {},
            "release": {
                "release_ready": False,
                "freshness_pct": 34.8,
                "fully_stale_school_count": 39,
                "computed_at": "2026-09-03T10:26:57+00:00",
                "checks": {"schema_v2": True, "freshness_min_pct": False},
            },
        })

        body = _run_scan().json()
        assert _rpcs(calls, "record_ops_incident") == []
        # Not silence: still measured, still reported, with the reason.
        detector = body["detectors"]["professor_tracking"]
        assert detector["release_ready"] is False
        assert detector["incident_applicable"] is False
        assert detector["failing_checks"] == ["freshness_min_pct"]

    def test_disabling_the_feature_does_not_auto_close_an_open_incident(
            self, monkeypatch, tmp_path):
        """Turning a flag off does not vouch for what shipped while it was on."""
        from backend.routes import ops as ops_module
        monkeypatch.setattr(ops_module, "feature_enabled",
                            lambda feature: feature != "professor_signals")
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(
            monkeypatch,
            open_rows=[{"dedup_key": "data_drift:professor_tracking:release_ready"}],
            calls=calls,
        )
        _write_artifacts(monkeypatch, tmp_path, tracking={
            "schema_version": 2,
            "release": {"release_ready": False, "checks": {"schema_v2": True}},
        })

        _run_scan()
        (payload,) = _rpcs(calls, "record_ops_recovery")
        assert payload["p_auto_resolve"] is False
        assert "professor_signals is disabled" in payload["p_note"]

    def test_re_enabling_the_feature_re_arms_the_detector(self, monkeypatch, tmp_path):
        """The flag is read at scan time, so no artifact change is needed."""
        from backend.routes import ops as ops_module
        monkeypatch.setattr(ops_module, "feature_enabled", lambda _feature: True)
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, tracking={
            "schema_version": 2,
            "release": {"release_ready": False, "checks": {"freshness_min_pct": False}},
        })

        _run_scan()
        (payload,) = _rpcs(calls, "record_ops_incident")
        assert payload["p_dedup_key"] == "data_drift:professor_tracking:release_ready"

    def test_release_ready_again_needs_human_confirmation(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(
            monkeypatch,
            open_rows=[{"dedup_key": "data_drift:professor_tracking:release_ready"}],
            calls=calls,
        )
        _write_artifacts(monkeypatch, tmp_path, tracking={
            "schema_version": 2,
            "release": {"release_ready": True, "checks": {"schema_v2": True}},
        })

        _run_scan()
        (payload,) = _rpcs(calls, "record_ops_recovery")
        assert payload["p_dedup_key"] == "data_drift:professor_tracking:release_ready"
        # Evidence, not a verdict: a passing gate does not vouch for what
        # shipped while it was failing.
        assert payload["p_auto_resolve"] is False


class TestOpsScanSuspiciousZero:
    """A collector that emitted nothing must alert - and must not self-clear.

    Before this, a source whose department had moved reported
    {"fetched": 0, "status": "ok"} and the queue closed its own alert every
    week as a "verified successful run", while the school went unpublished
    for 44 days. Nothing anywhere paged a human.
    """

    def test_suspicious_zero_opens_a_shard_level_incident(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "2026-08-25T06:07:36+00:00",
            "sources": {
                "ucb_ling_faculty": {
                    "status": "suspicious_zero", "fetched": 0,
                    "suspicious_zero_baseline": 17,
                    "zero_class": "suspicious_zero",
                },
                "ucb_eecs_faculty": {"status": "ok", "fetched": 145},
            },
        })

        r = _run_scan()
        assert r.status_code == 200
        payload = _incident_for(calls, "collector_failure:ucb_ling_faculty")
        assert payload["p_kind"] == "collector_failure"
        assert payload["p_scope"] == "ucb_ling_faculty"
        assert payload["p_failure_state"] == "failed"
        assert payload["p_priority"] == "high"
        assert payload["p_detail"]["zero_class"] == "suspicious_zero"
        assert payload["p_detail"]["baseline"] == 17
        assert payload["p_detail"]["fetched"] == 0
        # The healthy sibling is not implicated.
        assert not [
            c for c in _rpcs(calls, "record_ops_incident")
            if c["p_dedup_key"] == "collector_failure:ucb_eecs_faculty"
        ]
        assert r.json()["detectors"]["collector_failure"]["suspicious_zero"] == 1

    def test_a_source_robots_txt_shuts_out_is_filed_under_that_reason(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "2026-08-25T06:07:36+00:00",
            "sources": {
                "ucb_ling_faculty": {
                    "status": "suspicious_zero", "fetched": 0,
                    "suspicious_zero_baseline": 17,
                    "zero_class": "suspicious_zero", "zero_reason": "robots_disallowed",
                },
            },
        })

        r = _run_scan()
        assert r.status_code == 200
        payload = _incident_for(calls, "collector_failure:ucb_ling_faculty")
        assert payload["p_title"] == "Collector 'ucb_ling_faculty' is not read (robots.txt)"
        assert payload["p_summary"] == (
            "robots.txt shuts out every roster address; the 17 active record(s) "
            "for this source are kept and age")
        assert payload["p_detail"]["zero_reason"] == "robots_disallowed"
        assert payload["p_failure_state"] == "failed"

    def test_a_source_whose_site_refuses_it_is_filed_under_that_reason(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "2026-08-25T06:07:36+00:00",
            "sources": {
                "ucb_ling_faculty": {
                    "status": "suspicious_zero", "fetched": 0,
                    "suspicious_zero_baseline": 17,
                    "zero_class": "suspicious_zero", "zero_reason": "refused",
                },
            },
        })

        r = _run_scan()
        assert r.status_code == 200
        payload = _incident_for(calls, "collector_failure:ucb_ling_faculty")
        assert payload["p_title"] == "Collector 'ucb_ling_faculty' is not read (the site refuses the request)"
        assert payload["p_summary"] == (
            "the site refuses the request at every roster address; the 17 active "
            "record(s) for this source are kept and age")
        assert payload["p_detail"]["zero_reason"] == "refused"
        assert payload["p_failure_state"] == "failed"

    def test_a_suspicious_zero_never_resolves_its_own_incident(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(
            monkeypatch,
            open_rows=[{"dedup_key": "collector_failure:ucb_ling_faculty"}],
            calls=calls,
        )
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t",
            "sources": {
                "ucb_ling_faculty": {
                    "status": "suspicious_zero", "fetched": 0,
                    "suspicious_zero_baseline": 17,
                },
            },
        })
        _run_scan()
        assert _rpcs(calls, "record_ops_recovery") == []

    def test_an_ok_status_with_zero_records_does_not_resolve_either(
        self, monkeypatch, tmp_path,
    ):
        """Defence in depth: even if a producer still claims "ok" on a zero,
        recovery has to mean records came back."""
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(
            monkeypatch,
            open_rows=[{"dedup_key": "collector_failure:swarthmore_faculty"}],
            calls=calls,
        )
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t",
            "sources": {"swarthmore_faculty": {"status": "ok", "fetched": 0}},
        })
        _run_scan()
        assert _rpcs(calls, "record_ops_recovery") == []

    def test_records_coming_back_is_what_resolves_it(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(
            monkeypatch,
            open_rows=[{"dedup_key": "collector_failure:colgate_faculty"}],
            calls=calls,
        )
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t",
            "sources": {"colgate_faculty": {"status": "ok", "fetched": 308}},
        })
        r = _run_scan()
        (payload,) = _rpcs(calls, "record_ops_recovery")
        assert payload["p_dedup_key"] == "collector_failure:colgate_faculty"
        assert payload["p_auto_resolve"] is True
        assert r.json()["recovered"] == 1


def _health_ledger(rows):
    """rows: {source: (school, last_success_iso, status, last_good)}."""
    return {
        "schema_version": 1,
        "sources": {
            source: {
                "school": school,
                "last_attempt_at": "2026-09-02T06:00:00+00:00",
                "last_success_at": success,
                "status": status,
                "current_count": 0 if status != "success_nonzero" else last_good,
                "last_good_count": last_good,
                "consecutive_failures": 0 if status == "success_nonzero" else 3,
                "failure_reason": None if status == "success_nonzero" else "emitted 0",
            }
            for source, (school, success, status, last_good) in rows.items()
        },
        "shards": {},
    }


class TestOpsScanSourceHealth:
    """Per-shard and per-school stale monitoring off the durable ledger."""

    @pytest.fixture(autouse=True)
    def freeze_ledger_clock(self, monkeypatch):
        # The dated ledger below deliberately mixes fresh September sources
        # with stale July sources. Keep that distinction independent of the
        # day CI runs; the production freshness threshold stays unchanged.
        class LedgerClock(datetime):
            @classmethod
            def now(cls, tz=None):
                instant = datetime(2026, 9, 3, tzinfo=UTC)
                return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

        monkeypatch.setattr(ops_mod, "datetime", LedgerClock)

    def test_stale_shard_opens_an_incident_naming_what_it_holds(
        self, monkeypatch, tmp_path,
    ):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(
            monkeypatch, tmp_path,
            source_health=_health_ledger({
                "ucb_eecs_faculty": ("ucb", "2026-09-01T06:00:00+00:00",
                                     "success_nonzero", 145),
                "ucb_ling_faculty": ("ucb", "2026-07-21T07:08:46+00:00",
                                     "suspicious_zero", 17),
            }),
        )
        _run_scan()
        payload = _incident_for(
            calls, "collector_failure:stale_shard:ucb_ling_faculty",
        )
        assert payload["p_scope"] == "ucb_ling_faculty"
        assert payload["p_failure_state"] == "failed"
        assert payload["p_detail"]["last_success_at"] == "2026-07-21T07:08:46+00:00"
        assert payload["p_detail"]["last_good_record_count"] == 17
        assert payload["p_detail"]["school"] == "ucb"

    def test_a_fresh_sibling_does_not_hide_the_stale_shard(
        self, monkeypatch, tmp_path,
    ):
        """School-level freshness could not see this: 53 fresh departments
        averaged the dead one away."""
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(
            monkeypatch, tmp_path,
            source_health=_health_ledger({
                "ucb_eecs_faculty": ("ucb", "2026-09-01T06:00:00+00:00",
                                     "success_nonzero", 145),
                "ucb_math_faculty": ("ucb", "2026-09-01T06:00:00+00:00",
                                     "success_nonzero", 105),
                "ucb_ling_faculty": ("ucb", "2026-07-21T07:08:46+00:00",
                                     "suspicious_zero", 17),
            }),
        )
        body = _run_scan().json()
        detector = body["detectors"]["source_health"]
        assert detector["stale"] == 1
        assert detector["sources"] == 3
        assert detector["degraded"] == 1
        # One stale department is NOT a dead school.
        assert detector["fully_stale_school_count"] == 0
        assert detector["partially_degraded_school_count"] == 1
        assert not [
            c for c in _rpcs(calls, "record_ops_incident")
            if "fully_stale_school" in c["p_dedup_key"]
        ]

    def test_a_school_with_no_fresh_source_is_escalated(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(
            monkeypatch, tmp_path,
            source_health=_health_ledger({
                "colgate_faculty": ("colgate", "2026-07-29T06:00:00+00:00",
                                    "suspicious_zero", 314),
                "campus_graph:colgate": ("colgate", "2026-07-23T06:00:00+00:00",
                                         "suspicious_zero", 9),
            }),
        )
        body = _run_scan().json()
        assert body["detectors"]["source_health"]["fully_stale_school_count"] == 1
        payload = _incident_for(
            calls, "collector_failure:fully_stale_school:colgate",
        )
        assert payload["p_priority"] == "urgent"
        assert payload["p_scope"] == "colgate"
        assert payload["p_failure_state"] == "failed"
        assert payload["p_title"] == "'colgate' has no fresh source at all"
        assert payload["p_summary"] == (
            "every source for this school is stale - the school has "
            "stopped refreshing, not merely one department"
        )

    def test_the_national_shard_is_escalated_while_only_its_daily_internship_list_is_fresh(
        self, monkeypatch, tmp_path,
    ):
        # Every scheduled day reads the list; the weekly run reads the rest.
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(
            monkeypatch, tmp_path,
            source_health=_health_ledger({
                "nsf_reu": ("national", "2026-08-09T06:00:00+00:00", "success_nonzero", 758),
                "uiuc_sro": ("national", "2026-08-02T06:00:00+00:00", "success_nonzero", 306),
                "simplify_internships": ("national", "2026-09-02T06:00:00+00:00",
                                         "success_nonzero", 5138),
            }),
        )
        body = _run_scan().json()
        detector = body["detectors"]["source_health"]
        assert detector["fully_stale_schools"] == ["national"]
        # The two unread sources are stale; the list is not.
        assert detector["stale"] == 2
        payload = _incident_for(calls, "collector_failure:fully_stale_school:national")
        assert payload["p_priority"] == "urgent"
        assert not [c for c in _rpcs(calls, "record_ops_incident")
                    if c["p_dedup_key"] == "collector_failure:stale_shard:simplify_internships"]
        # The list is fresh, so the incident does not say every source is stale.
        assert payload["p_title"] == "'national' has no fresh source outside the internship list"
        assert payload["p_summary"] == (
            "every source the weekly national run alone reads is stale - that "
            "run has stopped refreshing; the internship list, read every "
            "scheduled day, is not counted"
        )

    def test_repeated_failure_raises_the_priority(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        ledger = _health_ledger({
            "swarthmore_faculty": ("swarthmore", "2026-07-29T06:00:00+00:00",
                                   "failed", 228),
        })
        ledger["sources"]["swarthmore_faculty"]["consecutive_failures"] = 4
        _write_artifacts(monkeypatch, tmp_path, source_health=ledger)
        _run_scan()
        payload = _incident_for(
            calls, "collector_failure:stale_shard:swarthmore_faculty",
        )
        assert payload["p_priority"] == "high"
        assert payload["p_detail"]["consecutive_failures"] == 4

    def test_all_fresh_ledger_opens_nothing(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(
            monkeypatch, tmp_path,
            source_health=_health_ledger({
                "yale_faculty": ("yale", "2026-09-02T06:00:00+00:00",
                                 "success_nonzero", 1224),
            }),
        )
        body = _run_scan().json()
        assert body["detectors"]["source_health"]["stale"] == 0
        assert _rpcs(calls, "record_ops_incident") == []

    def test_stale_detection_never_auto_resolves(self, monkeypatch, tmp_path):
        """A clock rolling over is not a recovery. Only a real harvest moves
        last_success_at, so resolution comes from the collector detector."""
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(
            monkeypatch,
            open_rows=[{
                "dedup_key": "collector_failure:stale_shard:ucb_ling_faculty",
            }],
            calls=calls,
        )
        _write_artifacts(
            monkeypatch, tmp_path,
            source_health=_health_ledger({
                "ucb_ling_faculty": ("ucb", "2026-09-02T06:00:00+00:00",
                                     "success_nonzero", 16),
            }),
        )
        _run_scan()
        assert _rpcs(calls, "record_ops_recovery") == []

    def test_a_stale_source_outside_rotation_raises_nothing(self, monkeypatch, tmp_path):
        """M63: a source no scheduled run reproduces (the manual seeds) ages
        without being broken; a stale source in rotation still raises."""
        from src.collectors import source_health

        monkeypatch.setattr(source_health, "monitored_source_names",
                            lambda: frozenset({"ucb_ling_faculty"}))
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(
            monkeypatch, tmp_path,
            source_health=_health_ledger({
                "manual": ("national", "2026-07-01T06:00:00+00:00", "failed", 40),
                "ucb_ling_faculty": ("ucb", "2026-07-21T07:08:46+00:00",
                                     "suspicious_zero", 17),
            }),
        )
        body = _run_scan().json()
        assert body["detectors"]["source_health"]["stale"] == 1
        _incident_for(calls, "collector_failure:stale_shard:ucb_ling_faculty")
        assert not [p for p in _rpcs(calls, "record_ops_incident")
                    if "manual" in p["p_dedup_key"]]

    def test_a_source_succeeding_with_nothing_past_its_window_raises_zero_output(
        self, monkeypatch, tmp_path,
    ):
        """M63: a declared-empty run is a success, so a source that keeps
        succeeding with nothing never reads stale. last_nonzero_at older than
        the stale window raises it; recent records, no recorded nonzero run, or
        a source outside rotation do not."""
        from src.collectors import source_health

        monkeypatch.setattr(source_health, "monitored_source_names", lambda: frozenset(
            {"ucb_eecs_faculty", "yale_faculty", "cmu_uro_projects"}))
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        ledger = _health_ledger({
            source: (school, "2026-09-02T06:00:00+00:00", "valid_zero", 30)
            for source, school in (("ucb_eecs_faculty", "ucb"), ("yale_faculty", "yale"),
                                   ("cmu_uro_projects", "cmu"), ("manual", "national"))
        })
        nonzero = {"ucb_eecs_faculty": "2026-07-01T06:00:00+00:00",
                   "yale_faculty": "2026-08-26T06:00:00+00:00",
                   "cmu_uro_projects": None,
                   "manual": "2026-06-01T06:00:00+00:00"}
        for source, at in nonzero.items():
            ledger["sources"][source].update(
                last_nonzero_at=at, consecutive_failures=0, failure_reason=None)
        _write_artifacts(monkeypatch, tmp_path, source_health=ledger)
        body = _run_scan().json()

        detector = body["detectors"]["source_health"]
        assert (detector["stale"], detector["zero_output"]) == (0, 1)
        payload = _incident_for(calls, "collector_failure:zero_output:ucb_eecs_faculty")
        assert payload["p_kind"] == "collector_failure"
        assert payload["p_scope"] == "ucb_eecs_faculty"
        assert payload["p_failure_state"] == "failed"
        assert payload["p_title"] == (
            "'ucb_eecs_faculty' succeeds but has produced no records in 64 days")
        assert payload["p_detail"]["last_nonzero_at"] == "2026-07-01T06:00:00+00:00"
        assert payload["p_detail"]["last_success_at"] == "2026-09-02T06:00:00+00:00"
        assert payload["p_detail"]["stale_days"] == 17.0
        assert [p["p_dedup_key"] for p in _rpcs(calls, "record_ops_incident")] == [
            "collector_failure:zero_output:ucb_eecs_faculty"]


ROSTERS_KEY = "collector_failure:unread_rosters"


def _roster_ledger(schools, *, stale=(), runs=3):
    """schools: {school: (active rows, {unit: rows})}, each source counted in
    ``runs`` runs, each unit unread in all of them and last sighted 30 days
    ago. ``stale`` sources last succeeded 60 days ago; every other source
    succeeded an hour ago."""
    now = datetime.now(UTC)

    def source(school, success):
        return {"school": school, "status": "success_nonzero", "current_count": 5,
                "last_good_count": 5, "consecutive_failures": 0, "failure_reason": None,
                "last_attempt_at": (now - timedelta(hours=1)).isoformat(),
                "last_success_at": success.isoformat()}

    sources = {name: source(name.removesuffix("_faculty"), now - timedelta(days=60)) for name in stale}
    for school, (active, units) in schools.items():
        sources[f"{school}_faculty"] = {**source(school, now - timedelta(hours=1)), "faculty_unit_reads": {
            "active_rows": active, "runs": runs,
            "unread": {unit: {"active_rows": rows, "last_seen_at": (now - timedelta(days=30)).isoformat(),
                              "reason": "fetch_failed", "detail": "http_403", "runs": runs,
                              "since": (now - timedelta(days=21)).isoformat()}
                       for unit, rows in units.items()},
        }}
    return {"schema_version": 1, "sources": sources, "shards": {}}


def _store(incidents, calls):
    """Apply the scan's RPCs to the stored rows the way 031's functions do,
    as far as this detector reads them back and the admin page shows them:
    status, detail and the sentence by dedup_key."""
    for call in calls:
        if call["method"] != "POST" or "/rpc/" not in call["url"]:
            continue
        payload = call["json"]
        row = next((r for r in incidents if r["dedup_key"] == payload["p_dedup_key"]), None)
        if call["url"].endswith("record_ops_incident"):
            if row is None:
                incidents.append(row := {"dedup_key": payload["p_dedup_key"]})
            if row.get("status") in (None, "resolved", "suppressed"):
                # The reopening branch leaves the sentence the closed row had.
                row.setdefault("summary", payload["p_summary"])
                row["status"] = "open"
            else:
                row["summary"] = payload["p_summary"]
            row["detail"] = payload["p_detail"]
        elif row is not None and row["status"] not in ("resolved", "suppressed") and payload["p_auto_resolve"]:
            row["status"] = "resolved"
    calls.clear()


class TestOpsScanUnreadRosters:
    """One standing incident for faculty rosters that read nobody, whatever
    their number, sighted last in every scan while it stands."""

    @pytest.fixture(autouse=True)
    def every_source_is_in_rotation(self, monkeypatch):
        from src.collectors import source_health

        monkeypatch.setattr(source_health, "monitored_source_names", lambda: None)

    def _scan(self, monkeypatch, tmp_path, ledger, incidents):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, incidents=incidents, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, source_health=ledger)
        body = _run_scan().json()
        mine = [p for p in _rpcs(calls, "record_ops_incident") if p["p_dedup_key"] == ROSTERS_KEY]
        recoveries = [p for p in _rpcs(calls, "record_ops_recovery") if p["p_dedup_key"] == ROSTERS_KEY]
        others = [p["p_dedup_key"] for p in _rpcs(calls, "record_ops_incident")
                  if p["p_dedup_key"] != ROSTERS_KEY]
        _store(incidents, calls)
        return body, mine, recoveries, others

    def test_one_incident_opens_past_the_threshold_with_the_reports_own_list(
            self, monkeypatch, tmp_path, capsys):
        from scripts import source_freshness_report as cli
        from src.collectors import source_health

        small = {f"u{n:02}": 30 - n for n in range(25)}
        ledger = _roster_ledger({"alpha": (10000, {"chem": 400, "phys": 90}), "beta": (1000, small)})
        monkeypatch.setattr(source_health, "faculty_source_names", lambda: frozenset(ledger["sources"]))
        body, mine, _, others = self._scan(monkeypatch, tmp_path, ledger, [])
        (payload,) = mine
        assert others == []
        assert payload["p_kind"] == "collector_failure" and payload["p_failure_state"] == "partial"
        assert payload["p_priority"] == "high"
        assert payload["p_title"] == "Faculty rosters are not being read"
        assert payload["p_summary"] == (
            "27 units holding 940 active rows read nobody in 2 or more consecutive runs: 8.5% of "
            "11000 active faculty rows (opens at 2.0%, resolves under 1.5%). Over a quarter of the "
            "school's re-readable rows unread: beta.")
        detail = payload["p_detail"]
        assert detail["share"] == pytest.approx(940 / 11000)
        assert detail["schools_over_quarter"] == ["beta"]
        assert detail["by_reason"] == {"fetch failed": "27 units, 940 rows"}
        assert body["detectors"]["unread_rosters"] == {
            "units": 27, "rows": 940, "active_rows": 11000, "counted_sources": 2, "faculty_sources": 2,
            "uncounted_sources": [], "share": 0.0855, "opens_at": 0.02, "resolves_under": 0.015,
            "schools_over_quarter": ["beta"], "incident": "opened"}

        monkeypatch.setattr(source_health, "LEDGER_FILE", tmp_path / "source_health.json")
        assert cli.main(["report"]) == 0
        printed = [" ".join(line.split()) for line in capsys.readouterr().out.splitlines()]
        start = next(n for n, line in enumerate(printed) if line.startswith("faculty units that read nobody"))
        assert detail["worst_units"] == printed[start + 1:start + 21]
        assert detail["worst_units"][0].startswith("alpha/chem rows= 400 ")
        # Collapsed to single spaces, the run count must not run into a reason that begins with a number.
        assert detail["worst_units"][0].endswith(" days= 30 runs= 3: fetch failed (http_403)")
        assert detail["total"] == printed[start + 28] == (
            "total: 27 units, 940 rows, 8.5% of 11000 active faculty rows")

    def test_a_schools_quarter_is_of_the_rows_a_refresh_can_re_read(self, monkeypatch, tmp_path):
        """Three quarters of beta's rows come from a committed file. Of the
        thousand a refresh re-reads, three hundred are unread."""
        ledger = _roster_ledger({"alpha": (10000, {"chem": 400}), "beta": (4000, {"phys": 300})})
        ledger["sources"]["beta_faculty"]["faculty_unit_reads"]["file_rosters"] = {
            "med": {"active_rows": 3000, "harvested_on": "2026-07-10"}}
        _, (payload,), _, _ = self._scan(monkeypatch, tmp_path, ledger, [])
        assert payload["p_detail"]["schools_over_quarter"] == ["beta"]
        assert payload["p_summary"] == (
            "2 units holding 700 active rows read nobody in 2 or more consecutive runs: 5.0% of "
            "14000 active faculty rows (opens at 2.0%, resolves under 1.5%). Over a quarter of the "
            "school's re-readable rows unread: beta.")
        assert payload["p_detail"]["total"] == (
            "total: 2 units, 700 rows, 5.0% of 14000 active faculty rows (3000 of the 14000 not re-readable)")

    def test_it_opens_at_two_percent_and_resolves_only_under_one_and_a_half(self, monkeypatch, tmp_path):
        def ledger(rows):
            return _roster_ledger({"alpha": (10000, {"chem": rows})})

        incidents: list = []
        body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, ledger(199), incidents)
        assert (mine, recoveries, body["detectors"]["unread_rosters"]["incident"]) == ([], [], "none")
        body, mine, _, _ = self._scan(monkeypatch, tmp_path, ledger(200), incidents)
        assert len(mine) == 1 and incidents[0]["status"] == "open"
        # Back under the opening line it stands, and is sighted, down to 1.5%.
        for rows in (199, 150):
            body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, ledger(rows), incidents)
            assert (len(mine), recoveries) == (1, []), rows
            assert body["detectors"]["unread_rosters"]["incident"] == "unchanged"
            assert f"{rows / 100:.1f}% of 10000 active faculty rows" in mine[0]["p_summary"]
        body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, ledger(149), incidents)
        assert mine == []
        assert recoveries == [{"p_dedup_key": ROSTERS_KEY, "p_auto_resolve": True, "p_note": (
            "1 units holding 149 active rows read nobody in 2 or more consecutive runs: 1.49% of "
            "10000 active faculty rows, under the 1.5% it resolves at")}]
        assert body["detectors"]["unread_rosters"]["incident"] == "recovered"
        # Closed, it is not recovered a second time, and it opens again only at the opening line.
        for rows in (149, 199):
            body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, ledger(rows), incidents)
            assert (mine, recoveries, body["detectors"]["unread_rosters"]["incident"]) == ([], [], "none")
        body, mine, _, _ = self._scan(monkeypatch, tmp_path, ledger(200), incidents)
        assert len(mine) == 2 and body["detectors"]["unread_rosters"]["incident"] == "opened"

    def test_a_reopened_incident_says_todays_figures(self, monkeypatch, tmp_path):
        """031 keeps the sentence of a closed incident it reopens and writes
        the sentence of one still open, so the scan that reopens sights twice."""
        def scan(chem, phys=0):
            ledger = _roster_ledger({"alpha": (10000, {"chem": chem}),
                                     "beta": (1000, {"phys": phys} if phys else {})})
            body, mine, _, _ = self._scan(monkeypatch, tmp_path, ledger, incidents)
            return body["detectors"]["unread_rosters"]["incident"], mine

        incidents: list = []
        scan(990)
        assert "990 active rows" in incidents[0]["summary"]
        scan(110)
        assert incidents[0]["status"] == "resolved"
        # Resolved by the recovery, then by hand, then suppressed: each time the next scan reopens it.
        for closed_as, chem, phys, said, units, percent, named in (
                ("resolved", 275, 0, "opened", 1, "2.5%", ""),
                ("resolved", 440, 0, "opened", 1, "4.0%", ""),
                ("suppressed", 440, 260, "updated", 2, "6.4%",
                 " Over a quarter of the school's re-readable rows unread: beta.")):
            incidents[0]["status"] = closed_as
            action, mine = scan(chem, phys)
            assert (action, incidents[0]["status"]) == (said, "open")
            assert incidents[0]["summary"] == (
                f"{units} units holding {chem + phys} active rows read nobody in 2 or more consecutive "
                f"runs: {percent} of 11000 active faculty rows (opens at 2.0%, resolves under 1.5%).{named}")
            assert incidents[0]["detail"]["total"] == (
                f"total: {units} units, {chem + phys} rows, {percent} of 11000 active faculty rows")
            assert len(mine) == 2 and mine[0] == mine[1]
        # A scan that reopens nothing sights it once.
        assert len(scan(440, 260)[1]) == 1

    def test_a_share_wobbling_about_the_opening_line_opens_once_and_never_resolves(
            self, monkeypatch, tmp_path):
        incidents: list = []
        said = []
        for day in range(10):
            ledger = _roster_ledger({"alpha": (10000, {"chem": 180 if day % 2 else 230})})
            body, _, recoveries, _ = self._scan(monkeypatch, tmp_path, ledger, incidents)
            assert recoveries == []
            said.append(body["detectors"]["unread_rosters"]["incident"])
        assert said == ["opened"] + ["unchanged"] * 9

    def test_ten_daily_scans_sight_the_incident_daily_and_call_three_of_them_a_change(
            self, monkeypatch, tmp_path):
        """Day 0 opens it. On day 2 a school newly has more than a quarter of
        its rows unread. By day 9 the share has moved more than a point from
        what the incident said when it last changed. It is sighted on all ten
        days, as a stale source in the same ledger is: the admin page shows
        the incidents sighted most recently and nothing else shows one."""
        incidents: list = []
        written, stale_sightings, shares = [], 0, []
        for day in range(10):
            ledger = _roster_ledger({
                "alpha": (10000, {"chem": 1000 + 30 * day}),
                "beta": (1000, {"phys": 240 if day < 2 else 260}),
                "gamma": (9000, {f"u{n:02}": 1 for n in range(25)}),
            }, stale=("oldtown_faculty",))
            body, mine, recoveries, others = self._scan(monkeypatch, tmp_path, ledger, incidents)
            assert recoveries == []
            written.extend((day, body["detectors"]["unread_rosters"]["incident"]) for _ in mine)
            stale_sightings += others.count("collector_failure:stale_shard:oldtown_faculty")
            shares.append(body["detectors"]["unread_rosters"]["share"])
        # 6.3% to 7.8% of the rows over the ten days, never falling.
        assert 0.063 < shares[0] < 0.064 and 0.077 < shares[-1] < 0.078 and shares == sorted(shares)
        assert [day for day, _ in written] == list(range(10))
        assert [(day, action) for day, action in written if action != "unchanged"] == [
            (0, "opened"), (2, "updated"), (9, "updated")]
        assert stale_sightings == 10
        (stored,) = (row for row in incidents if row["dedup_key"] == ROSTERS_KEY)
        assert stored["status"] == "open"
        assert stored["detail"]["schools_over_quarter"] == ["beta"]
        assert stored["detail"]["total"] == "total: 27 units, 1555 rows, 7.8% of 20000 active faculty rows"

    def test_every_scan_sights_the_incident_after_every_other(self, monkeypatch, tmp_path):
        """The admin page asks for the 100 unresolved incidents sighted most
        recently, and the scan re-sights well over 100 a day."""
        ledger = _roster_ledger({"alpha": (10000, {"chem": 600})}, stale=("oldtown_faculty",))
        incidents: list = []
        for _day in range(3):
            _scan_env(monkeypatch)
            calls: list = []
            # A stalled sweep: the detector the scan runs after all the others files too.
            _install_supabase(monkeypatch, incidents=incidents, open_rows=[], calls=calls,
                              heartbeats=[_heartbeat(overdue_seconds=7200)])
            _write_artifacts(monkeypatch, tmp_path, source_health=ledger)
            assert _run_scan().json()["errors"] == []
            recorded = [p["p_dedup_key"] for p in _rpcs(calls, "record_ops_incident")]
            assert {"collector_failure:stale_shard:oldtown_faculty", SWEEP_KEY} <= set(recorded)
            assert recorded.count(ROSTERS_KEY) == 1 and recorded[-1] == ROSTERS_KEY
            _store(incidents, calls)

    def test_a_suppressed_incident_is_left_alone_until_the_list_changes(self, monkeypatch, tmp_path):
        """031's RPC reopens a suppressed incident it is asked to record and
        leaves an acknowledged one as the operator set it."""
        ledger = _roster_ledger({"alpha": (10000, {"chem": 600})})
        moved = _roster_ledger({"alpha": (10000, {"chem": 720})})
        for status, written, said in (("acknowledged", 1, "unchanged"), ("investigating", 1, "unchanged"),
                                      ("suppressed", 0, "suppressed")):
            incidents: list = []
            self._scan(monkeypatch, tmp_path, ledger, incidents)
            incidents[0]["status"] = status
            for _day in range(2):
                body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, ledger, incidents)
                assert (len(mine), recoveries) == (written, []), status
                assert body["detectors"]["unread_rosters"]["incident"] == said, status
                assert incidents[0]["status"] == status
            body, mine, _, _ = self._scan(monkeypatch, tmp_path, moved, incidents)
            assert len(mine) == (2 if status == "suppressed" else 1), status
            assert body["detectors"]["unread_rosters"]["incident"] == "updated", status
            # Written to again, it is told of a fall of more than a point as well.
            body, _, _, _ = self._scan(monkeypatch, tmp_path, ledger, incidents)
            assert body["detectors"]["unread_rosters"]["incident"] == "updated", status

    def test_a_suppression_stands_while_the_list_gets_better(self, monkeypatch, tmp_path):
        """Reopened only by what the operator has not seen: the share more
        than a point over what the incident said, or another school over a quarter."""
        def ledger(chem, phys=100):
            return _roster_ledger({"alpha": (10000, {"chem": chem}), "beta": (1000, {"phys": phys})})

        incidents: list = []
        self._scan(monkeypatch, tmp_path, ledger(600), incidents)
        incidents[0]["status"] = "suppressed"
        # 6.4% falls to 4.5%, comes back and creeps to 7.3%: within a point of what it said.
        for chem in (400, 600, 700):
            body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, ledger(chem), incidents)
            assert (mine, recoveries) == ([], []), chem
            assert body["detectors"]["unread_rosters"]["incident"] == "suppressed", chem
        assert incidents[0]["status"] == "suppressed"
        body, mine, _, _ = self._scan(monkeypatch, tmp_path, ledger(720), incidents)
        assert len(mine) == 2 and body["detectors"]["unread_rosters"]["incident"] == "updated"

        incidents[0]["status"] = "suppressed"
        # Between the two lines a suppressed incident is neither ended nor reopened:
        # at 1.6%, with gamma newly over a quarter.
        between = _roster_ledger({"alpha": (10000, {}), "gamma": (600, {"phys": 170})})
        body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, between, incidents)
        assert (mine, recoveries, body["detectors"]["unread_rosters"]["incident"]) == ([], [], "none")
        body, mine, _, _ = self._scan(monkeypatch, tmp_path, ledger(720, phys=260), incidents)
        assert len(mine) == 2 and mine[0]["p_detail"]["schools_over_quarter"] == ["beta"]

    def _days(self, monkeypatch, tmp_path, incidents):
        def scan(chem):
            ledger = _roster_ledger({"alpha": (10000, {"chem": chem})})
            body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, ledger, incidents)
            return body["detectors"]["unread_rosters"]["incident"], len(mine), recoveries

        return scan

    def test_a_suppression_ends_when_its_episode_does(self, monkeypatch, tmp_path):
        """Suppressed at 10.5%. The rosters are repaired, and weeks later
        others stop being read: left suppressed, that would never be shown."""
        incidents: list = []
        scan = self._days(monkeypatch, tmp_path, incidents)
        scan(1050)
        incidents[0]["status"] = "suppressed"
        assert scan(1050) == ("suppressed", 0, [])
        # Under 1.5% the episode is over. 031's recovery passes over a suppressed
        # row, so the scan files it, which reopens it, and then recovers it.
        action, written, recoveries = scan(50)
        assert (action, written, incidents[0]["status"]) == ("recovered", 2, "resolved")
        assert recoveries == [{"p_dedup_key": ROSTERS_KEY, "p_auto_resolve": True, "p_note": (
            "1 units holding 50 active rows read nobody in 2 or more consecutive runs: 0.50% of "
            "10000 active faculty rows, under the 1.5% it resolves at")}]
        assert scan(50) == ("none", 0, [])
        # What fails next opens an incident the operator sees.
        assert scan(900) == ("opened", 2, []) and incidents[0]["status"] == "open"

    def test_a_suppression_reopened_to_end_says_todays_figures_if_the_recovery_is_rejected(
            self, monkeypatch, tmp_path):
        """031 reopens a suppressed row with the sentence it had. Filed once
        and then not recovered, the open row would say 10.5% beside a list of 0.5%."""
        incidents: list = []
        scan = self._days(monkeypatch, tmp_path, incidents)
        scan(1050)
        incidents[0]["status"] = "suppressed"

        async def rejected(self, *args, **kwargs):
            return False

        monkeypatch.setattr(ops_mod._Recorder, "recover", rejected)
        action, written, _ = scan(50)
        assert (action, written, incidents[0]["status"]) == ("recovery_failed", 2, "open")
        assert incidents[0]["summary"].startswith("1 units holding 50 active rows read nobody")
        assert incidents[0]["detail"]["share"] == 0.005

    def test_a_suppression_is_measured_from_what_the_operator_saw(self, monkeypatch, tmp_path):
        """Opened at 6.0%, the share creeps to 6.9% without a scan calling
        it changed, and the operator suppresses what the page then says."""
        incidents: list = []
        scan = self._days(monkeypatch, tmp_path, incidents)
        assert [scan(rows)[0] for rows in (600, 630, 660, 690)] == ["opened"] + ["unchanged"] * 3
        detail = incidents[0]["detail"]
        assert (detail["last_change"]["share"], detail["share"]) == (0.06, 0.069)
        incidents[0]["status"] = "suppressed"
        # 7.05% the next day is 0.15 point over what was on the page, and 7.89% is 0.99.
        assert [scan(rows) for rows in (705, 789)] == [("suppressed", 0, [])] * 2
        assert scan(791) == ("updated", 2, [])

    def _partly_counted(self, monkeypatch, tmp_path):
        """Scans of a ledger with two faculty sources, of which beta carries
        counts only when asked: a seed overwritten by a refresh already in
        flight, or a new school whose first run failed."""
        from src.collectors import source_health

        monkeypatch.setattr(source_health, "faculty_source_names",
                            lambda: frozenset({"alpha_faculty", "beta_faculty"}))

        def scan(chem, incidents, *, beta_counted=False, beta_runs=None):
            ledger = _roster_ledger({"alpha": (10000, {"chem": chem} if chem else {}), "beta": (1000, {})})
            if beta_runs:
                ledger["sources"]["beta_faculty"]["faculty_unit_reads"]["runs"] = beta_runs
            elif not beta_counted:
                del ledger["sources"]["beta_faculty"]["faculty_unit_reads"]
            body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, ledger, incidents)
            return mine, recoveries, body["detectors"]["unread_rosters"]

        return scan

    def test_counts_on_some_sources_only_never_resolve_the_incident(self, monkeypatch, tmp_path):
        scan = self._partly_counted(monkeypatch, tmp_path)
        incidents: list = []
        scan(600, incidents)
        # Under the line nothing was counted for beta: no recovery. The incident is sighted all
        # the same, or it would leave the page with the sentence of the day it opened.
        for _day in range(2):
            mine, recoveries, found = scan(0, incidents)
            assert (len(mine), recoveries, incidents[0]["status"]) == (1, [], "open")
            assert incidents[0]["summary"] == (
                "0 units holding 0 active rows read nobody in 2 or more consecutive runs: 0.0% of "
                "10000 active faculty rows, counted 1 of 2 faculty sources (opens at 2.0%, resolves "
                "under 1.5% once all 2 are counted).")
            # What the last change said is kept: the scan that ends the hold measures from it.
            assert incidents[0]["detail"]["last_change"] == {"share": 0.06, "schools_over_quarter": []}
            assert (found["counted_sources"], found["faculty_sources"], found["incident"]) == (1, 2, "held")
            assert found["uncounted_sources"] == ["beta_faculty"]
            # The page says what the hold waits for, and what ends it without waiting.
            assert incidents[0]["detail"]["uncounted_sources"] == ["beta_faculty"]
            assert incidents[0]["detail"]["recount"] == "python3 scripts/source_freshness_report.py seed-unit-reads"
        # Nor is a suppression ended on such a count, or written to.
        incidents[0]["status"] = "suppressed"
        mine, recoveries, found = scan(0, incidents)
        assert (mine, recoveries, incidents[0]["status"], found["incident"]) == ([], [], "suppressed", "held")
        incidents[0]["status"] = "open"
        # One run of beta lists nobody whatever it read: still not counted.
        mine, recoveries, found = scan(0, incidents, beta_runs=1)
        assert (len(mine), recoveries, incidents[0]["status"]) == (1, [], "open")
        assert (found["counted_sources"], found["faculty_sources"], found["incident"]) == (1, 2, "held")
        # Counted everywhere, the same list is a recovery.
        mine, recoveries, found = scan(0, incidents, beta_counted=True)
        assert (mine, incidents[0]["status"]) == ([], "resolved")
        assert [note["p_note"] for note in recoveries] == [
            "0 units holding 0 active rows read nobody in 2 or more consecutive runs: 0.00% of "
            "11000 active faculty rows, under the 1.5% it resolves at"]
        assert (found["counted_sources"], found["faculty_sources"], found["incident"]) == (2, 2, "recovered")
        # Nothing stored and nothing listed is no all clear either.
        mine, recoveries, found = scan(0, [])
        assert (mine, recoveries, found["incident"]) == ([], [], "held")

    def test_counts_that_began_again_everywhere_hold_the_incident_open(self, monkeypatch, tmp_path):
        """A refresh in flight when the counts were written saves its own
        ledger over them. A week later every source has one run again and
        every unit one: nothing is listed, which is no recovery."""
        from src.collectors import source_health

        monkeypatch.setattr(source_health, "faculty_source_names",
                            lambda: frozenset({"alpha_faculty", "beta_faculty"}))
        schools = {"alpha": (10000, {"chem": 600}), "beta": (1000, {})}
        incidents: list = []
        self._scan(monkeypatch, tmp_path, _roster_ledger(schools), incidents)
        opened = incidents[0]["detail"]["last_change"]
        again = _roster_ledger(schools, runs=1)
        for _day in range(2):
            body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, again, incidents)
            found = body["detectors"]["unread_rosters"]
            assert (len(mine), recoveries, incidents[0]["status"]) == (1, [], "open")
            assert (found["share"], found["counted_sources"], found["faculty_sources"],
                    found["incident"]) == (None, 0, 2, "held")
            assert found["uncounted_sources"] == ["alpha_faculty", "beta_faculty"]
            assert incidents[0]["summary"] == (
                "No faculty source has 2 counted runs yet, counted 0 of 2 faculty sources "
                "(opens at 2.0%, resolves under 1.5% once all 2 are counted).")
            assert incidents[0]["detail"]["last_change"] == opened
        # The same ledger with nothing live to keep on the page is a reported skip,
        skip = {"detector": "unread_rosters", "reason": "no faculty source has 2 counted runs yet"}
        body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, again, [])
        assert (mine, recoveries) == ([], []) and skip in body["skipped"]
        assert "unread_rosters" not in body["detectors"]
        # The second run everywhere lists chemistry again: the incident it was, unchanged.
        twice = _roster_ledger(schools, runs=2)
        body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, twice, incidents)
        assert (len(mine), recoveries, body["detectors"]["unread_rosters"]["incident"]) == (1, [], "unchanged")
        assert "5.5% of 11000 active faculty rows (opens at 2.0%, resolves under 1.5%)." in incidents[0]["summary"]

        # Suppressed while it said that nothing was counted, it is not written to;
        self._scan(monkeypatch, tmp_path, again, incidents)
        incidents[0]["status"] = "suppressed"
        body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, again, incidents)
        assert (mine, recoveries, incidents[0]["status"]) == ([], [], "suppressed") and skip in body["skipped"]
        # and the first share over the line is more than the operator suppressed.
        body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, twice, incidents)
        assert (len(mine), recoveries, body["detectors"]["unread_rosters"]["incident"]) == (2, [], "updated")
        assert incidents[0]["status"] == "open" and incidents[0]["summary"].startswith("1 units holding 600 ")

    def test_a_share_of_some_sources_only_does_not_end_a_suppression(self, monkeypatch, tmp_path):
        """Suppressed at 3.9% of 15,400 rows. Beta's counts begin again, and
        the same 600 rows are 5.8% of the 10,400 still counted: 1.9 points
        over what the operator suppressed, and no roster more is unread."""
        from src.collectors import source_health

        monkeypatch.setattr(source_health, "faculty_source_names",
                            lambda: frozenset({"alpha_faculty", "beta_faculty", "gamma_faculty"}))

        def scan(gamma=None, **runs):
            ledger = _roster_ledger({"alpha": (10000, {"chem": 600}), "beta": (5000, {}),
                                     "gamma": (400, {"phys": gamma} if gamma else {})})
            for school, n in runs.items():
                ledger["sources"][f"{school}_faculty"]["faculty_unit_reads"]["runs"] = n
            body, mine, recoveries, _ = self._scan(monkeypatch, tmp_path, ledger, incidents)
            return body["detectors"]["unread_rosters"]["incident"], len(mine), recoveries

        incidents: list = []
        assert scan()[0] == "opened"
        incidents[0]["status"] = "suppressed"
        assert scan(beta=1) == ("suppressed", 0, [])
        # A school newly over a quarter is more than was suppressed, counted in part or not.
        assert scan(gamma=120, beta=1) == ("updated", 2, [])
        incidents[0]["status"] = "suppressed"
        assert scan(gamma=120, beta=1) == ("suppressed", 0, [])
        # Counted everywhere again, the share is measured from what the operator saw.
        assert scan(gamma=120) == ("suppressed", 0, [])

    def test_counts_on_some_sources_only_still_open_and_update_and_say_how_far(self, monkeypatch, tmp_path):
        """The share is of what was counted, which is true as far as it goes."""
        scan = self._partly_counted(monkeypatch, tmp_path)
        incidents: list = []
        (payload,), _, found = scan(600, incidents)
        assert payload["p_summary"] == (
            "1 units holding 600 active rows read nobody in 2 or more consecutive runs: 6.0% of "
            "10000 active faculty rows, counted 1 of 2 faculty sources (opens at 2.0%, resolves "
            "under 1.5% once all 2 are counted).")
        assert payload["p_detail"]["total"] == (
            "total: 1 units, 600 rows, 6.0% of 10000 active faculty rows, counted 1 of 2 faculty sources")
        assert (found["counted_sources"], found["faculty_sources"], found["incident"]) == (1, 2, "opened")
        mine, _, found = scan(720, incidents)
        assert (len(mine), found["incident"]) == (1, "updated")
        assert "7.2% of 10000 active faculty rows, counted 1 of 2 faculty sources" in mine[0]["p_summary"]

    def test_a_school_newly_over_a_quarter_reopens_a_suppression(self, monkeypatch, tmp_path):
        def scan(phys):
            ledger = _roster_ledger({"alpha": (10000, {"chem": 600}), "beta": (1000, {"phys": phys})})
            body, mine, _, _ = self._scan(monkeypatch, tmp_path, ledger, incidents)
            return body["detectors"]["unread_rosters"]["incident"], mine

        incidents: list = []
        scan(240)
        incidents[0]["status"] = "suppressed"
        assert scan(240) == ("suppressed", [])
        # Twenty rows more are 0.18 point of the share, and take beta from 24% to 26%.
        action, mine = scan(260)
        assert (action, len(mine), incidents[0]["status"]) == ("updated", 2, "open")
        assert incidents[0]["summary"].endswith(" Over a quarter of the school's re-readable rows unread: beta.")

    def test_no_detector_is_called_after_this_one(self, monkeypatch, tmp_path):
        """Asked of the scan itself: a detector called later would be the
        newer sighting on the day it files, whichever it is."""
        detectors = [name for name, fn in vars(ops_mod).items()
                     if name.startswith("_scan_") and inspect.iscoroutinefunction(fn)]
        called: list = []

        def recording(name, detector):
            async def call(*args, **kwargs):
                called.append(name)
                return await detector(*args, **kwargs)
            return call

        for name in detectors:
            monkeypatch.setattr(ops_mod, name, recording(name, getattr(ops_mod, name)))
        self._scan(monkeypatch, tmp_path, _roster_ledger({"alpha": (10000, {"chem": 600})}), [])
        assert len(detectors) > 5 and sorted(called) == sorted(detectors)
        assert called[-1] == "_scan_unread_rosters"

    def test_a_crash_in_the_detector_is_reported_and_the_scan_still_answers(self, monkeypatch, tmp_path):
        from src.collectors import source_health

        def crash(*args, **kwargs):
            raise RuntimeError("ledger shape")

        monkeypatch.setattr(source_health, "unread_faculty_units", crash)
        ledger = _roster_ledger({"alpha": (10000, {"chem": 600})}, stale=("oldtown_faculty",))
        body, mine, _, others = self._scan(monkeypatch, tmp_path, ledger, [])
        assert {"detector": "unread_rosters", "error": "RuntimeError: ledger shape"} in body["errors"]
        assert mine == [] and "unread_rosters" not in body["detectors"]
        # What the other detectors found is still filed and counted.
        assert "collector_failure:stale_shard:oldtown_faculty" in others
        assert body["opened"] == len(others) and body["checked_at"]

    def test_a_write_the_queue_rejects_is_not_reported_as_made(self, monkeypatch, tmp_path):
        over = _roster_ledger({"alpha": (10000, {"chem": 600})})
        under = _roster_ledger({"alpha": (10000, {"chem": 100})})
        for ledger, status, said, attempted in (
                (over, None, "filing_failed", ["record_ops_incident"]),
                # A reopening whose filing is rejected is not filed a second time.
                (over, "resolved", "filing_failed", ["record_ops_incident"]),
                (under, "open", "recovery_failed", ["record_ops_recovery"]),
                # A suppression whose filing is rejected is not then recovered.
                (under, "suppressed", "filing_failed", ["record_ops_incident"])):
            _scan_env(monkeypatch)
            calls: list = []
            stored = [{"dedup_key": ROSTERS_KEY, "status": status, "detail": {}}] if status else []
            _install_supabase(monkeypatch, incidents=stored, open_rows=[], calls=calls, rpc_status=500)
            _write_artifacts(monkeypatch, tmp_path, source_health=ledger)
            body = _run_scan().json()
            assert body["detectors"]["unread_rosters"]["incident"] == said, (status, said)
            assert [call["url"].rsplit("/", 1)[1] for call in calls
                    if call["method"] == "POST" and call["json"].get("p_dedup_key") == ROSTERS_KEY] == attempted
            assert {"rpc": attempted[0], "status": 500} in body["errors"]
            assert (body["opened"], body["recovered"]) == (0, 0)

    def test_an_unreadable_queue_writes_nothing(self, monkeypatch, tmp_path):
        """Without the stored incident the scan cannot tell a changed list
        from the one it already reported, so it reports the failure instead."""
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls, lookup_fails=True)
        _write_artifacts(monkeypatch, tmp_path,
                         source_health=_roster_ledger({"alpha": (10000, {"chem": 600})}))
        body = _run_scan().json()
        assert body["detectors"]["unread_rosters"]["incident"] == "lookup_failed"
        assert [p for p in _rpcs(calls, "record_ops_incident") if p["p_dedup_key"] == ROSTERS_KEY] == []
        assert any(e.get("dedup_key") == ROSTERS_KEY for e in body["errors"])
        # With no source counted either, it is still the queue that was not read.
        _write_artifacts(monkeypatch, tmp_path,
                         source_health=_roster_ledger({"alpha": (10000, {"chem": 600})}, runs=1))
        body = _run_scan().json()
        assert body["detectors"]["unread_rosters"]["incident"] == "lookup_failed"
        assert not [s for s in body["skipped"] if s.get("detector") == "unread_rosters"]

    def test_a_ledger_that_has_not_counted_units_yet_is_a_reported_skip(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, source_health=_health_ledger({
            "ucb_eecs_faculty": ("ucb", datetime.now(UTC).isoformat(), "success_nonzero", 145)}))
        body = _run_scan().json()
        assert {"detector": "unread_rosters",
                "reason": "no faculty source has 2 counted runs yet"} in body["skipped"]
        assert _rpcs(calls, "record_ops_incident") == []

    def test_the_standing_incident_is_counted_in_the_queue_and_does_not_block_a_release(self, monkeypatch):
        _admin_env(monkeypatch)
        for status in ("open", "acknowledged"):
            _install_supabase(monkeypatch, incidents=[_incident()], open_rows=[
                {"kind": "collector_failure", "priority": "high", "status": status, "dedup_key": ROSTERS_KEY},
                {"kind": "data_drift", "priority": "high", "status": "open", "dedup_key": "data_drift:x:y"},
            ])
            rollup = client.get(
                "/api/admin/ops/incidents", headers=_hdr(), params={"unresolved_only": "true"}
            ).json()["rollup"]
            assert (rollup["open_total"], rollup["open_unread_rosters"], rollup["acknowledged"],
                    rollup["release_blocking_total"]) == (2, 1, [], 1), status
            got = release_gate.check_open_incidents(
                {"observed_at": datetime.now(UTC).isoformat(), "rollup": rollup})
            assert got["status"] == release_gate.FAIL
            assert got["detail"] == (
                "1 unresolved incident(s); the standing unread-rosters incident is open, which "
                "does not block a release")

        # Beside a snapshot reminder, with nothing else open: each is named for what it is.
        _install_supabase(monkeypatch, incidents=[_incident()], open_rows=[
            {"kind": "collector_failure", "priority": "high", "status": "open", "dedup_key": ROSTERS_KEY},
            {"kind": "manual_review", "priority": "normal", "status": "open",
             "dedup_key": "manual_review:snapshot_refresh:cmu_uro_projects"},
        ])
        rollup = client.get(
            "/api/admin/ops/incidents", headers=_hdr(), params={"unresolved_only": "true"}
        ).json()["rollup"]
        got = release_gate.check_open_incidents(
            {"observed_at": datetime.now(UTC).isoformat(), "rollup": rollup})
        assert got["status"] == release_gate.PASS
        assert got["detail"] == (
            "no release-blocking incidents; 1 snapshot reminder(s) open, which do not block a "
            "release; the standing unread-rosters incident is open, which does not block a release")


class TestEveryFailureStateTheSchemaAccepts:
    """failure_state is CHECK-constrained by 031, and the RPC rejects anything
    else with a 400. From 09-05 the scan wrote 'suspicious_zero' and 'stale':
    every stale source and dead school went unrecorded, the queue showed an
    all-clear, and the failed scan check kept Render from deploying."""

    def test_a_scan_over_every_new_detector_records_them_all(
        self, monkeypatch, tmp_path,
    ):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(
            monkeypatch, tmp_path,
            snapshot={
                "timestamp": datetime.now(UTC).isoformat(),
                "sources": {
                    "ucb_ling_faculty": {
                        "status": "suspicious_zero", "fetched": 0,
                        "suspicious_zero_baseline": 17,
                        "zero_class": "suspicious_zero",
                    },
                },
            },
            source_health=_health_ledger({
                "colgate_faculty": ("colgate", "2026-07-29T06:00:00+00:00",
                                    "suspicious_zero", 314),
            }),
        )
        body = _run_scan().json()

        assert body["errors"] == []
        assert check_cron_response(body) == []
        keys = {p["p_dedup_key"] for p in _rpcs(calls, "record_ops_incident")}
        assert {
            "collector_failure:ucb_ling_faculty",
            "collector_failure:stale_shard:colgate_faculty",
            "collector_failure:fully_stale_school:colgate",
        } <= keys

    def test_every_failure_state_written_anywhere_is_one_031_accepts(self):
        """Static: holds for detectors no scan test happens to reach."""
        written: dict[str, set[str]] = {}

        def literals(node: ast.AST, funcs: dict[str, ast.FunctionDef], where: str) -> set[str]:
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return {node.value}
            if isinstance(node, ast.IfExp):
                return literals(node.body, funcs, where) | literals(node.orelse, funcs, where)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                    and node.func.id in funcs:
                found: set[str] = set()
                for ret in ast.walk(funcs[node.func.id]):
                    if isinstance(ret, ast.Return) and ret.value is not None:
                        found |= literals(ret.value, funcs, where)
                return found
            # Anything this cannot resolve would otherwise be skipped
            # silently, which is how the drift got in.
            raise AssertionError(
                f"{where}: cannot resolve failure_state={ast.unparse(node)}; "
                "teach this test the new form")

        for path in sorted((REPO / "backend").rglob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            funcs = {n.name: n for n in ast.walk(tree)
                     if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)}
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                for kw in node.keywords:
                    if kw.arg == "failure_state":
                        where = f"{path.relative_to(REPO)}:{kw.value.lineno}"
                        for value in literals(kw.value, funcs, where):
                            written.setdefault(value, set()).add(where)

        sql_032 = MIGRATION_032.read_text(encoding="utf-8")
        for block in re.findall(r"p_failure_state\s*=>\s*(.*?)(?:,\s*\n|\n\s*\))",
                                sql_032, re.DOTALL):
            for value in re.findall(r"'([a-z_]+)'", block):
                written.setdefault(value, set()).add("032_dead_man_switch.sql")

        # Proves the walk reached the callers it exists to guard.
        assert {"failed", "blocked", "timed_out", "partial"} <= set(written)
        assert any("ops.py" in w for ws in written.values() for w in ws)
        assert any("032" in w for ws in written.values() for w in ws)

        rejected = {v: sorted(ws) for v, ws in written.items()
                    if v not in SCHEMA_FAILURE_STATES}
        assert rejected == {}, (
            f"failure_state values 031's CHECK rejects: {rejected}; "
            f"allowed: {sorted(SCHEMA_FAILURE_STATES)}")


class TestOpsScanPublicationRemediation:
    """The remediation is only real if its unfinished state is visible.

    A withdrawn professor serves no paper personalization, which is the
    correct fail-closed answer AND a degraded product. Left off the operator
    queue, a remediation nobody finishes looks exactly like one nobody started.
    """

    @staticmethod
    def _ledger(result, professor_id="fac-1"):
        key = f"{professor_id}@gate2"
        return [
            {"idempotency_key": key, "professor_id": professor_id,
             "school": "uiuc", "status": "started", "from_gate_version": 1,
             "to_gate_version": 2},
            {"idempotency_key": key, "professor_id": professor_id,
             "school": "uiuc", "status": "verified_complete", "result": result,
             "from_gate_version": 1, "to_gate_version": 2},
        ]

    def test_pending_professors_open_a_drift_incident(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path,
                         remediation_ledger=self._ledger("verified"))
        monkeypatch.setattr(ops_mod, "_pending_publication_professors", lambda: 4211)

        body = _run_scan().json()
        payloads = _rpcs(calls, "record_ops_incident")
        drift = [p for p in payloads
                 if p["p_dedup_key"] == "data_drift:publication_remediation:pending"]
        assert len(drift) == 1
        assert "4211" in drift[0]["p_title"]
        assert drift[0]["p_detail"]["duplicate_logical_remediations"] == 0
        assert body["detectors"]["publication_remediation"]["pending_professors"] == 4211

    def test_ambiguous_units_reach_the_manual_review_queue(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path,
                         remediation_ledger=self._ledger("ambiguous"))
        monkeypatch.setattr(ops_mod, "_pending_publication_professors", lambda: 1)

        _run_scan()
        review = [p for p in _rpcs(calls, "record_ops_incident")
                  if p["p_dedup_key"] == "manual_review:publication_attribution"]
        assert len(review) == 1
        assert review[0]["p_kind"] == "manual_review"
        assert review[0]["p_detail"]["count"] == 1
        assert review[0]["p_detail"]["sample"][0]["professor_id"] == "fac-1"

    def test_a_settled_corpus_closes_the_drift_incident(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(
            monkeypatch,
            open_rows=[{"dedup_key": "data_drift:publication_remediation:pending"}],
            calls=calls,
        )
        _write_artifacts(monkeypatch, tmp_path,
                         remediation_ledger=self._ledger("verified"))
        monkeypatch.setattr(ops_mod, "_pending_publication_professors", lambda: 0)

        _run_scan()
        recoveries = _rpcs(calls, "record_ops_recovery")
        assert len(recoveries) == 1
        # Exact, local evidence — zero records carry the withdrawn status,
        # which is the whole claim the incident made — so this one may close
        # itself, unlike the tracking gate above.
        assert recoveries[0]["p_auto_resolve"] is True

    def test_no_ledger_skips_the_detector_rather_than_guessing(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path)   # no ledger written

        body = _run_scan().json()
        assert any(s["detector"] == "publication_remediation"
                   for s in body["skipped"])
        assert not _rpcs(calls, "record_ops_incident")


class TestOpsScanResilience:
    def test_missing_artifacts_are_reported_not_fatal(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path)  # nothing on disk at all

        r = _run_scan()
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert body["opened"] == 0
        detectors = {s["detector"] for s in body["skipped"]}
        assert detectors == {
            "collector_failure",
            "data_drift",
            "release_degradation",
            "professor_tracking",
            "source_health",
            "publication_remediation",
            "snapshot_refresh",
            "unread_rosters",
        }
        assert _rpcs(calls, "record_ops_incident") == []

    def test_corrupt_snapshot_is_skipped_not_a_500(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        _install_supabase(monkeypatch, open_rows=[])
        _write_artifacts(monkeypatch, tmp_path)
        (tmp_path / "collector_status.json").write_text("{not json", encoding="utf-8")

        r = _run_scan()
        assert r.status_code == 200
        reasons = {s["detector"]: s["reason"] for s in r.json()["skipped"]}
        assert "unreadable" in reasons["collector_failure"]

    def test_missing_history_skips_only_drift(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t", "sources": {"x": {"status": "error", "error": "boom"}},
        })

        body = _run_scan().json()
        # The collector detector still did its job.
        assert len(_rpcs(calls, "record_ops_incident")) == 1
        assert any(s["detector"] == "data_drift" for s in body["skipped"])

    def test_rpc_failure_is_counted_not_raised(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)

        class _Broken:
            def __init__(self, *a, **k):
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, *exc):
                return False

            async def get(self, *a, **k):
                return _Resp([])

            async def post(self, *a, **k):
                return _Resp({"message": "permission denied"}, status_code=403)

        monkeypatch.setattr(ops_mod.httpx, "AsyncClient", _Broken)
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t", "sources": {"x": {"status": "error", "error": "boom"}},
        })

        r = _run_scan()
        assert r.status_code == 200
        body = r.json()
        assert body["opened"] == 0  # nothing was actually recorded
        assert body["errors"] and body["errors"][0]["status"] == 403

    def test_scan_skips_without_supabase_env(self, monkeypatch):
        monkeypatch.setenv("CRON_SECRET", "cron-ok")
        monkeypatch.delenv("SUPABASE_URL", raising=False)
        monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY", raising=False)
        r = _run_scan()
        assert r.status_code == 200
        assert r.json()["status"] == "skipped"


# ---------------------------------------------------------------------------
# The reminders cron feeds the same queue (backend/routes/push.py)
# ---------------------------------------------------------------------------

_DUE = {
    "device_id": "dev-1", "opportunity_id": "opp-42",
    "remind_at": "2026-08-01", "interaction_type": "applied", "notes": "",
}
_SUB = {
    "device_id": "dev-1",
    # A push endpoint is a bearer-capability URL: it must never reach the
    # incident payload.
    "endpoint": "https://push.example.test/wpush/v2/SECRET-CAPABILITY-TOKEN",
    "p256dh": "k", "auth": "a",
}


def _install_cron_stubs(monkeypatch, *, webpush_impl=None, open_keys=(), calls=None,
                        rpc_raises=False):
    import httpx
    import pywebpush

    from backend.routes import push as push_mod

    # Incident tests deliberately reach the delivery path. Keep that target
    # visibly in release scope instead of depending on the assembled corpus.
    monkeypatch.setattr(
        push_mod,
        "load_opportunities_by_id",
        lambda: {
            _DUE["opportunity_id"]: {
                "id": _DUE["opportunity_id"],
                "source_type": "campus_program",
                "opportunity_type": "research",
                "metadata": {"is_active": True},
            }
        },
    )

    class _Client:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def get(self, url, params=None, headers=None, **kwargs):
            if "/auth/v1/admin/users/" in url:
                return _Resp({}, status_code=404)
            if "ops_incidents" in url:
                return _Resp([{"dedup_key": k} for k in open_keys])
            if "push_subscriptions" in url:
                return _Resp([_SUB])
            return _Resp([_DUE])

        async def post(self, url, json=None, headers=None, **kwargs):
            if rpc_raises:
                raise RuntimeError("supabase unreachable")
            if calls is not None:
                calls.append({"url": url, "json": json})
            return _Resp(True)

        async def patch(self, url, **kwargs):
            return _Resp({}, status_code=204)

        async def delete(self, url, **kwargs):
            return _Resp({}, status_code=204)

    async def _passthrough(**kwargs):
        return kwargs["webpush_func"](
            subscription_info=kwargs["subscription_info"], data=kwargs["data"],
            vapid_private_key=kwargs["vapid_private_key"], vapid_claims=kwargs["vapid_claims"],
        )

    monkeypatch.setenv("CRON_SECRET", "cron-ok")
    monkeypatch.setenv("SUPABASE_URL", "https://proj.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-key")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "priv")
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "pub")
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:ops@example.com")
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    monkeypatch.delenv("RESEND_FROM_EMAIL", raising=False)
    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    monkeypatch.setattr(pywebpush, "webpush", webpush_impl or (lambda **kw: None))
    monkeypatch.setattr(push_mod, "send_webpush_safely", _passthrough)


def _run_reminders():
    return client.get("/api/cron/reminders", headers={"Authorization": "Bearer cron-ok"})


class TestReminderCronIncidents:
    """A failed reminder used to live only in this run's response counter."""

    def test_provider_rejection_records_an_incident_without_secrets(self, monkeypatch):
        from pywebpush import WebPushException

        class _Rejected:
            status_code = 500

        def _boom(**kwargs):
            raise WebPushException("rejected", response=_Rejected())

        calls: list = []
        _install_cron_stubs(monkeypatch, webpush_impl=_boom, calls=calls)

        body = _run_reminders().json()
        assert body["failed"] == 1
        assert body["incidents_recorded"] == 1
        assert body["incident_errors"] == 0

        (rpc,) = (c["json"] for c in calls if c["url"].endswith("/rpc/record_ops_incident"))
        assert rpc["p_kind"] == "notification_failure"
        assert rpc["p_dedup_key"] == "notification_failure:dev-1:opp-42"
        # The provider's status was read and discarded before W15; it is the
        # most useful triage field there is.
        assert rpc["p_detail"]["provider_status"] == 500
        assert rpc["p_detail"]["error_category"] == "provider_error"
        # No capability URL, no message body, anywhere in the payload.
        serialized = json.dumps(rpc)
        assert "SECRET-CAPABILITY-TOKEN" not in serialized
        assert "wpush" not in serialized
        assert "Reminder due" not in serialized
        assert len(rpc["p_detail"]["endpoint_fingerprint"]) == 16

    def test_timeout_and_blocked_endpoint_carry_their_failure_state(self, monkeypatch):
        from backend.lib.safe_webpush import WebPushDeliveryTimeout
        from backend.routes import push as push_mod

        calls: list = []
        _install_cron_stubs(monkeypatch, calls=calls)

        async def _timeout(**_kwargs):
            raise WebPushDeliveryTimeout("deadline exceeded")

        monkeypatch.setattr(push_mod, "send_webpush_safely", _timeout)
        assert _run_reminders().json()["failed"] == 1
        (rpc,) = (c["json"] for c in calls if c["url"].endswith("/rpc/record_ops_incident"))
        assert rpc["p_failure_state"] == "timed_out"
        assert rpc["p_detail"]["error_category"] == "delivery_timeout"

    def test_delivery_recovers_an_open_incident(self, monkeypatch):
        calls: list = []
        _install_cron_stubs(
            monkeypatch, calls=calls, open_keys=("notification_failure:dev-1:opp-42",),
        )

        body = _run_reminders().json()
        assert body["sent"] == 1
        assert body["incidents_recovered"] == 1
        (rpc,) = (c["json"] for c in calls if c["url"].endswith("/rpc/record_ops_recovery"))
        assert rpc["p_dedup_key"] == "notification_failure:dev-1:opp-42"
        # The evidence IS the outcome here: the notification was delivered.
        assert rpc["p_auto_resolve"] is True

    def test_healthy_run_without_history_makes_no_rpc_calls(self, monkeypatch):
        calls: list = []
        _install_cron_stubs(monkeypatch, calls=calls)
        body = _run_reminders().json()
        assert body["sent"] == 1
        assert calls == []  # nothing failed and nothing was open to recover

    def test_incident_write_failure_never_breaks_the_cron(self, monkeypatch):
        from pywebpush import WebPushException

        def _boom(**kwargs):
            raise WebPushException("rejected")

        _install_cron_stubs(monkeypatch, webpush_impl=_boom, rpc_raises=True)

        r = _run_reminders()
        assert r.status_code == 200
        body = r.json()
        # The run's own counters stay authoritative and the batch completes.
        assert body["status"] == "ok"
        assert body["failed"] == 1
        assert body["incidents_recorded"] == 0
        assert body["incident_errors"] == 1


class TestReleaseBlockReader:
    def test_tail_read_finds_the_block_in_a_large_artifact(self, tmp_path):
        """The real artifact is ~30 MB; the reader must not parse all of it."""
        path = tmp_path / "professor_tracking.json"
        filler = {f"prof:{i}": {"school": "x" * 200} for i in range(2000)}
        path.write_text(
            json.dumps({"schema_version": 2, "profiles": filler,
                        "release": {"release_ready": True, "checks": {"schema_v2": True}}}),
            encoding="utf-8",
        )
        assert path.stat().st_size > ops_mod._TRACKING_TAIL_BYTES

        block, err = ops_mod._read_release_block(path)
        assert err is None
        assert block["release_ready"] is True

    def test_absent_block_reports_instead_of_guessing(self, tmp_path):
        path = tmp_path / "professor_tracking.json"
        path.write_text(json.dumps({"schema_version": 1, "profiles": {}}), encoding="utf-8")
        block, err = ops_mod._read_release_block(path)
        assert block is None
        assert "release block" in err


# ---------------------------------------------------------------------------
# The dead man's switch (migration 032)
# ---------------------------------------------------------------------------
# Everything above detects a job that RAN and went wrong. None of it can see a
# job that never ran at all — the refresh was dead for 8 days in August and 18
# days before that with no red run, no alert, and no incident, because every
# detector we own lives inside the thing that stopped.
#
# The switch is mutual on purpose: pg_cron sweeps the heartbeats that GitHub
# writes, and this scan (which runs from GitHub) reads the sweep's own
# heartbeat. Whichever side dies, the other is the one that files. The tests
# below lock both directions plus the registry that ties them together.

SWEEP = ops_mod._SWEEP_HEARTBEAT
SWEEP_KEY = f"dead_man:{SWEEP}"

MIGRATION_032 = REPO / "supabase" / "migrations" / "032_dead_man_switch.sql"
WORKFLOW_DIR = REPO / ".github" / "workflows"


def _seeded_heartbeat_names() -> set[str]:
    """Heartbeat names the migrations register: 032's seed and any later row."""
    names: set[str] = set()
    for path in sorted(MIGRATION_032.parent.glob("*.sql")):
        sql = path.read_text(encoding="utf-8")
        for insert in sql.split("INSERT INTO ops_heartbeats")[1:]:
            body = insert.split("ON CONFLICT", 1)[0]
            names |= set(re.findall(r"^\s*\('([a-z0-9_]+)',", body, re.MULTILINE))
    return names


def _scheduled_workflows() -> dict[Path, dict]:
    """Every workflow with a `schedule:` trigger, parsed."""
    found = {}
    for path in sorted(WORKFLOW_DIR.glob("*.yml")):
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        # PyYAML resolves the bare key `on` to the boolean True.
        triggers = doc.get("on") or doc.get(True) or {}
        if isinstance(triggers, dict) and "schedule" in triggers:
            found[path] = doc
    return found


def _checkin_steps(doc: dict) -> list[dict]:
    return [
        step
        for job in (doc.get("jobs") or {}).values()
        for step in (job.get("steps") or [])
        if "dead man" in str(step.get("name", "")).lower()
    ]


# The payload is a shell heredoc, so a workflow that interpolates ${{ }} into
# it writes \"name\" while one that does not writes "name". Both are the same
# JSON key; the drift check must not depend on which quoting a step happened
# to need.
_POSTED_NAME_RE = re.compile(r'\\?"name\\?"\s*:\s*\\?"([a-z0-9_]+)\\?"')


def _posted_names(steps: list[dict]) -> list[str]:
    return _POSTED_NAME_RE.findall(" ".join(str(s.get("run", "")) for s in steps))


class TestTheScanKnowsHowOldItsEvidenceIs:
    """The 07:30 scan read yesterday's snapshot for weeks and reported clean.

    The refresh publishes through an auto-merged PR, so the artifact reaches
    main hours after the run starts; a detector reading its own checkout was
    always judging the previous day. Retiming the cron narrows the window.
    Only this makes the miss visible when the retiming is wrong again.
    """

    STALE_KEY = "collector_failure:ops_scan:stale_snapshot"

    def _scan_with_snapshot_age(self, monkeypatch, tmp_path, hours, calls, open_rows=None):
        _scan_env(monkeypatch)
        _install_supabase(monkeypatch, open_rows=open_rows or [], calls=calls)
        ts = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": ts,
            "sources": {"uiuc_faculty": {"status": "ok", "fetched": 10}},
        })
        return _run_scan()

    def test_a_days_old_snapshot_is_fine(self, monkeypatch, tmp_path):
        calls: list = []
        r = self._scan_with_snapshot_age(monkeypatch, tmp_path, 5, calls)
        det = r.json()["detectors"]["collector_failure"]
        assert det["snapshot_stale"] is False
        assert 4.5 <= det["snapshot_age_hours"] <= 5.5
        assert [p for p in _rpcs(calls, "record_ops_incident")
                if p["p_dedup_key"] == self.STALE_KEY] == []

    def test_a_two_day_old_snapshot_opens_an_incident(self, monkeypatch, tmp_path):
        calls: list = []
        r = self._scan_with_snapshot_age(monkeypatch, tmp_path, 48, calls)
        assert r.json()["detectors"]["collector_failure"]["snapshot_stale"] is True
        payload = _incident_for(calls, self.STALE_KEY)
        assert payload["p_priority"] == "high"
        assert payload["p_scope"] == "ops_scan"
        assert payload["p_detail"]["snapshot_age_hours"] >= 47

    def test_a_fresh_snapshot_closes_the_open_one(self, monkeypatch, tmp_path):
        """A timestamp is complete evidence, so this recovery auto-resolves."""
        calls: list = []
        self._scan_with_snapshot_age(monkeypatch, tmp_path, 2, calls,
                                     open_rows=[{"dedup_key": self.STALE_KEY}])
        (payload,) = (p for p in _rpcs(calls, "record_ops_recovery")
                      if p["p_dedup_key"] == self.STALE_KEY)
        assert payload["p_auto_resolve"] is True

    def test_an_unparseable_timestamp_reports_unknown_rather_than_fine(
            self, monkeypatch, tmp_path):
        """Most fixtures carry timestamp "t". Unknown age must not read as
        fresh, and must not invent an incident either."""
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path, snapshot={
            "timestamp": "t", "sources": {"x": {"status": "ok", "fetched": 1}},
        })
        det = _run_scan().json()["detectors"]["collector_failure"]
        assert det["snapshot_stale"] is None
        assert det["snapshot_age_hours"] is None
        assert [p for p in _rpcs(calls, "record_ops_incident")
                if p["p_dedup_key"] == self.STALE_KEY] == []


class TestTheRegistryMatchesTheSchedulers:
    """A scheduled workflow with no heartbeat is an unwatched scheduler, which
    is the exact hole this feature exists to close. These are static checks:
    they hold whether or not anything is deployed."""

    def test_every_scheduled_workflow_checks_in(self):
        seeded = _seeded_heartbeat_names()
        unwatched = []
        for path, doc in _scheduled_workflows().items():
            steps = _checkin_steps(doc)
            if not steps:
                unwatched.append(f"{path.name}: no check-in step")
                continue
            names = _posted_names(steps)
            if not names:
                unwatched.append(f"{path.name}: check-in step posts no heartbeat name")
            for name in names:
                if name not in seeded:
                    unwatched.append(f"{path.name}: '{name}' is not registered in any migration")
        assert unwatched == [], (
            "scheduled workflows the dead man cannot see: " + "; ".join(unwatched))

    def test_every_registered_heartbeat_has_a_writer(self):
        """The reverse drift: a registry row nothing writes goes overdue
        forever and trains the operator to ignore the queue."""
        writers = set()
        for doc in _scheduled_workflows().values():
            writers.update(_posted_names(_checkin_steps(doc)))
        # The sweep writes its own; pg_cron is its writer, not a workflow.
        orphans = _seeded_heartbeat_names() - writers - {SWEEP}
        assert orphans == set(), f"registered but never written: {sorted(orphans)}"

    def test_the_sweep_watches_itself_so_the_other_half_has_something_to_read(self):
        assert SWEEP in _seeded_heartbeat_names()

    @pytest.mark.parametrize("path", sorted(_scheduled_workflows()), ids=lambda p: p.name)
    def test_a_check_in_never_runs_on_a_failed_job(self, path):
        """`if: always()` would turn the switch into a rubber stamp: the job
        would report alive on exactly the runs where it did nothing."""
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        for step in _checkin_steps(doc):
            cond = str(step.get("if", "")).lower()
            assert "always()" not in cond and "failure()" not in cond, (
                f"{path.name}: check-in is gated on '{cond}', so a failed run still "
                "reports itself alive")


class TestTheScanWatchesTheSweep:
    """GitHub's half of the mutual watch. pg_cron going quiet is invisible from
    inside Postgres, so this is the only thing that can report it."""

    def test_a_missing_registry_row_is_urgent_not_silence(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls, heartbeats=[])
        _write_artifacts(monkeypatch, tmp_path)

        r = _run_scan()
        assert r.status_code == 200
        assert r.json()["detectors"]["dead_man"] == {"installed": False}
        (payload,) = (p for p in _rpcs(calls, "record_ops_incident")
                      if p["p_dedup_key"] == SWEEP_KEY)
        assert payload["p_priority"] == "urgent"
        assert payload["p_failure_state"] == "blocked"

    def test_an_absent_view_is_the_same_incident_as_an_absent_row(
            self, monkeypatch, tmp_path):
        """This is what makes the check-in route's tolerant answer honest: if
        the view is missing the scan must still say so, loudly, every day."""
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls, schema_missing=True)
        _write_artifacts(monkeypatch, tmp_path)

        r = _run_scan()
        assert r.json()["detectors"]["dead_man"] == {"installed": False}
        (payload,) = (p for p in _rpcs(calls, "record_ops_incident")
                      if p["p_dedup_key"] == SWEEP_KEY)
        assert payload["p_priority"] == "urgent"
        assert r.json()["skipped"] == [] or all(
            s.get("detector") != "dead_man" for s in r.json()["skipped"])

    def test_a_stalled_sweep_opens_an_incident_carrying_how_late_it_is(
            self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls,
                          heartbeats=[_heartbeat(overdue_seconds=7200)])
        _write_artifacts(monkeypatch, tmp_path)

        r = _run_scan()
        assert r.json()["detectors"]["dead_man"]["overdue"] is True
        (payload,) = (p for p in _rpcs(calls, "record_ops_incident")
                      if p["p_dedup_key"] == SWEEP_KEY)
        assert payload["p_kind"] == "collector_failure"
        assert payload["p_priority"] == "urgent"
        assert payload["p_failure_state"] == "failed"
        assert 7100 <= payload["p_detail"]["overdue_seconds"] <= 7300

    def test_a_sweep_that_never_once_ran_is_blocked_not_merely_late(
            self, monkeypatch, tmp_path):
        """Migration applied, pg_cron never armed. 'Wired up but never called'
        is this repo's most common defect; it must not read as warming up."""
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls,
                          heartbeats=[_heartbeat(never_seen=True)])
        _write_artifacts(monkeypatch, tmp_path)

        _run_scan()
        (payload,) = (p for p in _rpcs(calls, "record_ops_incident")
                      if p["p_dedup_key"] == SWEEP_KEY)
        assert payload["p_failure_state"] == "blocked"
        assert payload["p_detail"]["last_seen_at"] is None

    def test_a_live_sweep_files_nothing(self, monkeypatch, tmp_path):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls)
        _write_artifacts(monkeypatch, tmp_path)

        r = _run_scan()
        assert r.json()["detectors"]["dead_man"]["overdue"] is False
        assert [p for p in _rpcs(calls, "record_ops_incident")
                if p["p_dedup_key"] == SWEEP_KEY] == []
        assert [p for p in _rpcs(calls, "record_ops_recovery")
                if p["p_dedup_key"] == SWEEP_KEY] == []

    def test_a_sweep_that_came_back_closes_its_own_incident(self, monkeypatch, tmp_path):
        """The evidence is complete — the database timestamped the check-in —
        so unlike drift, this recovery may auto-resolve."""
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[{"dedup_key": SWEEP_KEY}], calls=calls)
        _write_artifacts(monkeypatch, tmp_path)

        _run_scan()
        (payload,) = (p for p in _rpcs(calls, "record_ops_recovery")
                      if p["p_dedup_key"] == SWEEP_KEY)
        assert payload["p_auto_resolve"] is True

    def test_an_unreadable_heartbeat_table_is_a_reported_skip_not_a_500(
            self, monkeypatch, tmp_path):
        """Same rule as every other detector: a monitor that pages on its own
        failure is one more thing to monitor."""
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, open_rows=[], calls=calls, heartbeats=None)
        _write_artifacts(monkeypatch, tmp_path)
        monkeypatch.setattr(ops_mod, "_parse_ts", lambda _v: (_ for _ in ()).throw(RuntimeError("boom")))

        r = _run_scan()
        assert r.status_code == 200
        assert any(e.get("detector") == "dead_man" for e in r.json()["errors"])


    def test_the_databases_verdict_wins_over_this_instances_clock(
            self, monkeypatch, tmp_path):
        """`overdue` is computed by the view against the database clock. A
        Render container with a skewed clock must not be able to invent or
        hide an outage — and when the column is absent, the fallback says so
        in the summary instead of passing itself off as the same thing."""
        _scan_env(monkeypatch)
        row = _heartbeat()
        row.pop("overdue")
        _install_supabase(monkeypatch, open_rows=[], heartbeats=[row])
        _write_artifacts(monkeypatch, tmp_path)
        assert _run_scan().json()["detectors"]["dead_man"]["judged_by_clock"] == "backend"

        _install_supabase(monkeypatch, open_rows=[], heartbeats=[_heartbeat()])
        assert _run_scan().json()["detectors"]["dead_man"]["judged_by_clock"] == "database"


class TestCheckIn:
    """POST /api/cron/heartbeat — the only way a scheduler proves it is alive,
    so every way it can go wrong has to be loud."""

    def _post(self, name="refresh_data", secret="cron-ok", detail=None):
        return client.post(
            "/api/cron/heartbeat",
            headers={"Authorization": f"Bearer {secret}"},
            json={"name": name, **({"detail": detail} if detail else {})},
        )

    def test_503_without_a_configured_secret(self, monkeypatch):
        monkeypatch.delenv("CRON_SECRET", raising=False)
        assert self._post().status_code == 503

    def test_401_with_the_wrong_secret(self, monkeypatch):
        _scan_env(monkeypatch)
        assert self._post(secret="wrong").status_code == 401

    def test_a_check_in_reaches_the_rpc_with_its_evidence(self, monkeypatch):
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, calls=calls, rpc_result=True)

        r = self._post(detail={"run_id": "123"})
        assert r.status_code == 200
        (payload,) = _rpcs(calls, "record_ops_heartbeat")
        assert payload == {"p_name": "refresh_data", "p_detail": {"run_id": "123"}}

    def test_an_unknown_name_is_a_404_not_a_new_row(self, monkeypatch):
        """A typo in a workflow must fail that step. Inserting on demand would
        satisfy nothing while the real heartbeat stayed overdue."""
        _scan_env(monkeypatch)
        calls: list = []
        _install_supabase(monkeypatch, calls=calls, rpc_result=False)

        r = self._post(name="refesh_data")
        assert r.status_code == 404
        assert "refesh_data" in r.json()["detail"]
        assert [c for c in calls if c["method"] == "POST" and "ops_heartbeat_status" in c["url"]] == []

    def test_a_rejected_write_is_a_502_not_a_cheerful_ok(self, monkeypatch):
        _scan_env(monkeypatch)
        _install_supabase(monkeypatch, rpc_result=None, rpc_status=500)
        assert self._post().status_code == 502

    def test_a_genuine_404_from_storage_is_still_a_502(self, monkeypatch):
        """The not-installed answer is keyed on PostgREST's schema-cache code,
        not on the bare status, so an ordinary 404 cannot borrow it."""
        _scan_env(monkeypatch)
        _install_supabase(monkeypatch, rpc_result={"message": "no"}, rpc_status=404)
        assert self._post().status_code == 502

    def test_an_unapplied_migration_reports_itself_instead_of_failing_the_job(
            self, monkeypatch):
        """Migration 032 not applied yet is a fact about the monitor, and
        _scan_dead_man already files it as an urgent incident. Failing here as
        well would cost a three-hour data refresh over a check-in."""
        _scan_env(monkeypatch)
        _install_supabase(monkeypatch, schema_missing=True)
        r = self._post()
        assert r.status_code == 200
        assert r.json()["status"] == "not_installed"

    def test_an_empty_name_is_a_400(self, monkeypatch):
        _scan_env(monkeypatch)
        _install_supabase(monkeypatch)
        assert self._post(name="   ").status_code == 400
