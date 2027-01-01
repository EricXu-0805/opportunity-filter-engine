"""The AI usage ledger's backend half: who may start, what is charged, and what off means.

Supabase is a fake that records each call. What the database functions do with
them is tested in supabase/tests/ai_usage_ledger_test.sql.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import threading
import uuid
from contextvars import ContextVar
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from pydantic import ValidationError

from backend import main
from backend.lib import ai_ledger, ai_pricing, blocking, llm
from backend.lib.target_resume_ai_schema import FullTargetRequest
from backend.lib.target_resume_plan_schema import FullTargetPlanRequest
from backend.routes import ai_usage, tailor, target_resume_ai
from backend.routes import cold_email as ce
from backend.schemas import (
    BulletOptimizeResponse,
    RenovatedBullet,
    RenovatedSection,
    RenovatedVariant,
    RenovateResponse,
    ResumeProcessingCoverage,
    TailoredBullet,
    TailorResponse,
)
from tests.test_cold_email_calls import BODY, EVIDENCE, answers, calls  # noqa: F401 — the fake provider
from tests.test_cold_email_writing_quality import OPP, payload

ROOT = Path(__file__).resolve().parents[1]
UID = "00000000-0000-4000-8000-000000000001"
ACTION = "11111111-1111-4111-8111-111111111111"
PARENT = "22222222-2222-4222-8222-222222222222"
HOLD = "33333333-3333-4333-8333-333333333333"
SIGNED_IN = {"Authorization": "Bearer student"}


class Supabase:
    """GoTrue and the ledger functions, answering what the test sets."""

    def __init__(self):
        self.user = {"id": UID, "email": "student@example.edu", "email_confirmed_at": "2026-01-01T00:00:00Z"}
        self.auth_status = 200
        self.hold = {"result": "held", "hold_id": HOLD, "source": "gift", "cents": 0}
        self.settle_status = 200
        self.auth_calls = 0
        self.rpc: list[tuple[str, dict]] = []
        self.late = threading.Event()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/v1/user":
            self.auth_calls += 1
            return httpx.Response(self.auth_status, json=self.user)
        name = request.url.path.removeprefix("/rest/v1/rpc/")
        body = json.loads(request.content)
        self.rpc.append((name, body))
        if name == "ai_ledger_settle":
            if body["p_outcome"] is None:
                self.late.set()
            return httpx.Response(self.settle_status, json={"applied": body["p_outcome"] is not None, "state": "x"})
        if isinstance(self.hold, Exception):
            raise self.hold
        return httpx.Response(200, json=self.hold)

    def named(self, name: str) -> list[dict]:
        return [body for called, body in self.rpc if called == name]

    @property
    def outcomes(self) -> list[str | None]:
        return [body["p_outcome"] for body in self.named("ai_ledger_settle")]


@pytest.fixture
def supabase(monkeypatch):
    fake = Supabase()
    for name in ("Client", "AsyncClient"):
        real = getattr(httpx, name)
        # TestClient is an httpx.Client too, and brings its own transport.
        monkeypatch.setattr(httpx, name, type(name, (real,), {
            "__init__": lambda self, *a, _real=real, **k: _real.__init__(
                self, *a, **{"transport": httpx.MockTransport(fake), **k})}))
    monkeypatch.setenv("SUPABASE_URL", "https://ledger.invalid")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service")
    return fake


@pytest.fixture
def client(monkeypatch, supabase, calls):  # noqa: F811
    for name in ("OPENAI_API_KEY", "GEMINI_API_KEY", "OFE_COLD_EMAIL_NDRAFT", "OFE_COLD_EMAIL_CRITIQUE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    monkeypatch.setenv("OFE_AI_LEDGER", "1")
    for module in (ce, tailor):
        monkeypatch.setattr(module, "load_opportunities_by_id", lambda: {OPP["id"]: OPP})
    monkeypatch.setattr(ce, "corpus_version", lambda: "ledger-fixture")
    app = FastAPI()
    for module in (ce, tailor, target_resume_ai, ai_usage):
        app.include_router(module.router, prefix="/api")
    return TestClient(app)


@pytest.fixture
def target(monkeypatch):
    """The full-target routes without a whole draft: a prepared request and the answer of its work."""
    answer = {"receipts": [{"suggestion": {"proposed_text": "Rewritten."}}]}

    def prepared(model):
        def prepare(body, _content_type):
            sent = json.loads(body)
            request = model.model_construct(action_id=sent.get("action_id"))
            return request, {"opportunity_id": OPP["id"]}
        return prepare

    async def work(*_args):
        return answer

    monkeypatch.setattr(target_resume_ai, "_prepare_suggestions", prepared(FullTargetRequest))
    monkeypatch.setattr(target_resume_ai, "_prepare_plan", prepared(FullTargetPlanRequest))
    monkeypatch.setattr(target_resume_ai, "_suggest", work)
    monkeypatch.setattr(target_resume_ai, "_plan", work)
    return answer


PROFILE = payload("Python", evidence=[EVIDENCE])["profile"]
RESUME = "Experience\n- Built a Python parser for research tools."
EMAIL = {**payload("Python", evidence=[EVIDENCE]), "engine": "ai", "action_id": ACTION}
REQUESTS = {
    "/api/cold-email": EMAIL,
    "/api/cold-email/stream": EMAIL,
    "/api/cold-email/refine": {"current_body": BODY, "instruction": "Shorter", "opportunity_id": OPP["id"],
                               "profile": PROFILE},
    "/api/tailor": {"profile": PROFILE, "opportunity_id": OPP["id"], "original_bullets": [EVIDENCE]},
    "/api/tailor/extract-bullets": {"resume_text": RESUME},
    "/api/tailor/structure": {"resume_text": RESUME},
    "/api/tailor/renovate": {"profile": PROFILE, "opportunity_id": OPP["id"], "sections": [
        {"id": "s1", "heading": "Experience", "kind": "experience", "bullets": [{"id": "b1", "text": EVIDENCE}]}]},
    "/api/tailor/bullet": {"profile": PROFILE, "opportunity_id": OPP["id"], "current_text": EVIDENCE},
    "/api/tailor/full-target/suggestions": {},
    "/api/tailor/full-target/selection-plan": {},
}
REQUESTS = {path: {**body, "action_id": ACTION} for path, body in REQUESTS.items()}
def without_id(path: str) -> dict:
    return {key: value for key, value in REQUESTS[path].items() if key != "action_id"}


COUNTED = sorted(path for path, kind in ai_pricing.ROUTE_CLASSES.items() if not kind.startswith("free"))


def frames(response) -> list[dict]:
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


# --- classes ---------------------------------------------------------------


def test_every_model_task_has_a_class():
    source = "\n".join(path.read_text() for folder in ("backend", "src") for path in (ROOT / folder).rglob("*.py"))
    named = set(re.findall(r'model_for\("(\w+)"\)', source)) | set(llm._TASK_MODEL_DEFAULTS)
    assert named >= {"cold_email", "tailor", "extract"}
    assert named <= set(ai_pricing.TASK_CLASSES)


def test_every_route_the_limiter_bills_to_a_model_has_a_class():
    paths = {(path, method) for path, item in main.app.openapi()["paths"].items() for method in item}
    missing, billed = [], set()
    for path, method in paths:
        request = httpx.Request(method.upper(), f"https://x.invalid{path.replace('{opportunity_id}', 'o')}?llm=1")
        request.query_params = request.url.params
        if main._billable_class(request, request.url.path) == "llm":
            billed.add(path)
            if path not in ai_pricing.ROUTE_CLASSES:
                missing.append(path)
    assert not missing
    # The small model behind the lists has day ceilings of its own (match_ai).
    billed |= {"/api/matches", "/api/matches/view"}
    assert set(ai_pricing.ROUTE_CLASSES) == billed, "a class for a route that is gone or calls no model"


def test_every_module_that_calls_a_model_is_known():
    """A new caller outside these has a route or a task to classify first."""
    callers = {str(path.relative_to(ROOT)) for folder in ("backend", "src") for path in (ROOT / folder).rglob("*.py")
               if re.search(r"^[^#\n]*(?<!def )\bchat_completion(?:_stream)?\(", path.read_text(), re.M)}
    assert callers == {
        "backend/lib/llm.py", "backend/lib/evidence_map.py", "backend/lib/match_ai.py", "backend/lib/target_resume_ai.py",
        "backend/routes/cold_email.py", "backend/routes/tailor.py", "backend/routes/matches.py",
        "backend/routes/opportunities.py", "src/collectors/url_parser.py", "src/collectors/uiuc_faculty.py"}


def test_the_backend_sends_exactly_the_arguments_each_function_takes(client, supabase):
    client.post("/api/cold-email", json=EMAIL, headers=SIGNED_IN)
    client.post("/api/cold-email/refine", json=REQUESTS["/api/cold-email/refine"], headers=SIGNED_IN)
    supabase.hold = {"result": "ok"}
    client.get("/api/ai-usage", headers=SIGNED_IN)
    sql = (ROOT / "supabase/migrations/20270101120000_ai_usage_ledger.sql").read_text()
    sent = {name: set(body) for name, body in supabase.rpc}
    assert set(sent) == {"ai_ledger_hold", "ai_ledger_hold_edit", "ai_ledger_settle", "ai_ledger_summary"}
    for name, arguments in sent.items():
        signature = re.search(rf"CREATE FUNCTION public\.{name}\((.*?)\)\s*RETURNS", sql, re.S).group(1)
        assert arguments == set(re.findall(r"\bp_\w+", signature)), name


# --- off -------------------------------------------------------------------


@pytest.mark.parametrize("value", [None, "", "0", "false", "off"])
def test_off_reads_no_ledger_and_answers_as_before(client, supabase, target, monkeypatch, value):
    monkeypatch.delenv("OFE_AI_LEDGER") if value is None else monkeypatch.setenv("OFE_AI_LEDGER", value)
    for path in COUNTED:
        for headers in ({}, SIGNED_IN):
            plain = client.post(path, json=without_id(path), headers=headers)
            named = client.post(path, json=REQUESTS[path], headers=headers)
            assert plain.status_code == named.status_code == 200, plain.text
            assert "ai_usage" not in plain.text + named.text
    assert supabase.rpc == []
    # The two email routes already asked who the caller is, once each, and nothing else does.
    assert supabase.auth_calls == 4
    assert client.get("/api/ai-usage").json() == {"enabled": False}
    assert supabase.auth_calls == 4


def _token(uid) -> dict:
    claims = base64.urlsafe_b64encode(json.dumps({"sub": uid}).encode()).decode().rstrip("=")
    return {"Authorization": f"Bearer header.{claims}.signature"}


def test_trial_is_on_for_the_trial_account_alone(client, supabase, target, monkeypatch):
    monkeypatch.setenv("OFE_AI_LEDGER", "trial")
    monkeypatch.setattr(ai_ledger, "_TRIAL_UID_SHA256", hashlib.sha256(UID.encode()).hexdigest())
    others = [{}, SIGNED_IN, _token("00000000-0000-4000-8000-000000000002"), _token(None), _token([]), _token("\ud800"),
              {"Authorization": "Bearer a." + base64.urlsafe_b64encode(b"[" * 60_000).decode() + ".c"},
              {"Authorization": "Bearer a.bm90IGpzb24.c"}, {"Authorization": "Bearer a.é.c".encode()}, {"Authorization": "Bearer a.W10.c"}]
    for headers in others:
        assert client.get("/api/ai-usage", headers=headers).json() == {"enabled": False}
    for path in COUNTED:
        for headers in others[:3]:
            answer = client.post(path, json=REQUESTS[path], headers=headers)
            assert answer.status_code == 200 and "ai_usage" not in answer.text
    assert supabase.rpc == []
    for path in COUNTED:
        assert "ai_usage" in client.post(path, json=REQUESTS[path], headers=_token(UID)).text, path
    # The name in the token only turns the ledger on; GoTrue still says who it is.
    supabase.hold = {"result": "ok"}
    assert client.get("/api/ai-usage", headers=_token(UID)).json()["enabled"] is True
    supabase.auth_status = 401
    assert client.get("/api/ai-usage", headers=_token(UID)).status_code == 401


def test_the_shipped_fingerprint_matches_no_empty_or_guest_caller():
    assert not any(ai_ledger.is_trial_account(uid) for uid in ("", "None", UID))


def test_off_gives_worker_threads_no_context(client, monkeypatch):
    monkeypatch.delenv("OFE_AI_LEDGER")
    seen = []
    real = ce._run_engine
    monkeypatch.setattr(ce, "_run_engine", lambda *a, **k: (seen.append(llm.USAGE_LOG.get()), real(*a, **k))[1])
    client.post("/api/cold-email", json=EMAIL)
    assert seen == [None]


# --- who may start ---------------------------------------------------------


@pytest.mark.parametrize("path", COUNTED)
def test_on_every_counted_route_refuses_before_any_model_call(client, supabase, target, calls, path):  # noqa: F811
    def refused(headers=SIGNED_IN):
        response = client.post(path, json=REQUESTS[path], headers=headers)
        detail = response.json()["detail"]
        assert set(detail) == {"code", "message", "retryable"}
        return response.status_code, detail["code"], detail["retryable"]

    assert refused({}) == (401, "SIGN_IN_REQUIRED", False)
    supabase.user = {**supabase.user, "is_anonymous": True}
    assert refused() == (401, "SIGN_IN_REQUIRED", False)
    supabase.user = {"id": UID, "email": "student@example.edu"}
    assert refused() == (401, "SIGN_IN_REQUIRED", False)
    supabase.auth_status = 500
    assert refused() == (503, "SIGN_IN_UNCHECKED", True)
    assert supabase.rpc == []

    supabase.auth_status, supabase.user = 200, {**supabase.user, "email_confirmed_at": "2026-01-01T00:00:00Z"}
    for hold, expected in (
        ({"result": "exhausted"}, (402, "AI_ALLOWANCE_USED", False)),
        ({"result": "no_parent"}, (402, "AI_EDIT_PARENT_REQUIRED", False)),
        ({"result": "steps_limit"}, (429, "AI_STEPS_LIMIT", False)),
        ({"result": "in_progress"}, (409, "AI_ACTION_IN_PROGRESS", True)),
        ({"result": "finished"}, (409, "AI_ACTION_FINISHED", False)),
        ({"result": "conflict"}, (409, "AI_ACTION_CONFLICT", False)),
        ({"result": "identity_refused"}, (401, "SIGN_IN_REQUIRED", False)),
        ({"result": "something new"}, (503, "AI_LEDGER_UNAVAILABLE", True)),
        ([], (503, "AI_LEDGER_UNAVAILABLE", True)),
        (httpx.ConnectTimeout("down"), (503, "AI_LEDGER_UNAVAILABLE", True)),
    ):
        supabase.hold = hold
        assert refused() == expected
    assert calls == [] and supabase.outcomes == []


@pytest.mark.parametrize("path", COUNTED)
def test_on_a_request_that_names_no_action_is_refused_before_any_hold(client, supabase, target, calls, path):  # noqa: F811
    """A page that does not know the ledger is on has shown no price, and could not repeat the action."""
    assert client.post(path, json=without_id(path)).json()["detail"]["code"] == "SIGN_IN_REQUIRED"
    response = client.post(path, json=without_id(path), headers=SIGNED_IN)
    assert response.status_code == 409
    detail = response.json()["detail"]
    assert (detail["code"], detail["retryable"]) == ("AI_ACTION_ID_REQUIRED", False)
    assert supabase.rpc == [] and calls == []


def test_missing_supabase_settings_are_an_outage_not_a_sign_out(client, monkeypatch):
    monkeypatch.delenv("SUPABASE_SERVICE_ROLE_KEY")
    assert client.post("/api/cold-email", json=EMAIL, headers=SIGNED_IN).status_code == 503


def test_target_and_validation_refusals_come_before_the_sign_in(client, supabase):
    assert client.post("/api/cold-email", json={**EMAIL, "opportunity_id": "gone"}).status_code == 404
    assert client.post("/api/tailor", json={**REQUESTS["/api/tailor"], "original_bullets": ["x" * 501]}).status_code == 422
    assert client.post("/api/cold-email", json={**EMAIL, "action_id": "not-a-uuid"}).status_code == 422
    assert supabase.auth_calls == 0 and supabase.rpc == []


def test_the_template_engine_stays_open(client, supabase):
    response = client.post("/api/cold-email", json={**EMAIL, "engine": "template"})
    assert response.status_code == 200 and "ai_usage" not in response.json()
    assert supabase.rpc == []


# --- email -----------------------------------------------------------------


@pytest.mark.parametrize("path", ["/api/cold-email", "/api/cold-email/stream"])
def test_an_ai_email_is_held_once_charged_once_and_costed(client, supabase, calls, path):  # noqa: F811
    response = client.post(path, json={**EMAIL, "action_id": ACTION}, headers=SIGNED_IN)
    body = response.json() if path.endswith("email") else frames(response)[-1]
    assert body["method"] == "ai"
    assert body["ai_usage"] == {"action_id": ACTION, "outcome": "charged", "source": "gift", "cents": 0}
    assert supabase.auth_calls == 1
    assert [name for name, _ in supabase.rpc] == ["ai_ledger_hold", "ai_ledger_settle"]
    assert supabase.named("ai_ledger_hold") == [{
        "p_owner": UID, "p_action": ACTION, "p_kind": "email", "p_opportunity_id": OPP["id"], "p_price_cents": 80,
        "p_gift_emails": 3, "p_gift_resumes": 1, "p_hold_seconds": 600, "p_free_runs": 2, "p_free_hours": None,
        "p_max_runs": None, "p_max_uncharged": None}]
    assert supabase.named("ai_ledger_settle") == [{
        "p_owner": UID, "p_action": ACTION, "p_hold": HOLD, "p_outcome": "charged",
        "p_cost_usd": round(0.01 * len(calls), 6), "p_unpriced": 0}]


def test_the_answer_differs_from_the_open_one_only_by_the_receipt(client, monkeypatch):
    on = client.post("/api/cold-email", json=EMAIL, headers=SIGNED_IN).json()
    monkeypatch.delenv("OFE_AI_LEDGER")
    off = client.post("/api/cold-email", json=EMAIL, headers=SIGNED_IN).json()
    assert on.pop("ai_usage")["outcome"] == "charged"
    on.pop("generated_at"), off.pop("generated_at")
    assert on == off


def test_money_shows_in_the_receipt_only_when_it_was_taken(client, supabase, answers):  # noqa: F811
    supabase.hold = {**supabase.hold, "source": "balance", "cents": 80}
    assert client.post("/api/cold-email", json=EMAIL, headers=SIGNED_IN).json()["ai_usage"]["cents"] == 80
    answers["draft"] = TimeoutError()
    usage = client.post("/api/cold-email", json=EMAIL, headers=SIGNED_IN).json()["ai_usage"]
    assert usage["outcome"] == "released" and usage["cents"] == 0


@pytest.mark.parametrize("path,case", [
    *((path, case) for path in ("/api/cold-email", "/api/cold-email/stream")
      for case in ("provider_error", "not_configured", "too_large")),
    ("/api/cold-email/stream", "crash"),  # the blocking route has no recovery from one
])
def test_no_ai_draft_is_released(client, supabase, answers, monkeypatch, path, case):  # noqa: F811
    if case == "provider_error":
        answers["draft"] = TimeoutError()
    elif case == "not_configured":
        monkeypatch.delenv("OPENROUTER_API_KEY")
    elif case == "too_large":
        monkeypatch.setattr(ce, "EMAIL_PROMPT_MAX_CHARACTERS", 10)
    else:
        real = ce._run_engine
        monkeypatch.setattr(ce, "_run_engine", lambda request, *a, **k: real(request, *a, **k)
                            if request.engine == "template" else 1 / 0)
    response = client.post(path, json=EMAIL, headers=SIGNED_IN)
    if case == "too_large":
        assert response.status_code == 413 if path.endswith("email") else frames(response)[-1]["status"] == 413
    else:
        body = response.json() if path.endswith("email") else frames(response)[-1]
        assert body["method"] == "template" and body["ai_usage"]["outcome"] == "released"
    assert supabase.outcomes == ["released"]
    if case == "provider_error":
        # One draft, two attempts, and no stated cost for either: unknown, not zero.
        assert supabase.named("ai_ledger_settle")[0]["p_cost_usd"] is None
        assert supabase.named("ai_ledger_settle")[0]["p_unpriced"] == 2


@pytest.mark.parametrize("path", ["/api/cold-email", "/api/cold-email/stream"])
def test_a_thread_that_finishes_after_the_timeout_adds_only_its_cost(client, supabase, monkeypatch, path):
    release = threading.Event()
    real = ce._pipeline_generate

    def slow(*args, **kwargs):
        release.wait(5)
        return real(*args, **kwargs)

    monkeypatch.setattr(ce, "_pipeline_generate", slow)
    monkeypatch.setattr(ce, "MULTI_LLM_TIMEOUT_SECONDS", 0.05)
    with client:  # one event loop that outlives the request, as the server's does
        response = client.post(path, json=EMAIL, headers=SIGNED_IN)
        body = response.json() if path.endswith("email") else frames(response)[-1]
        assert body["method"] == "template" and body["ai_usage"]["outcome"] == "released"
        assert supabase.outcomes == ["released"]
        release.set()
        assert supabase.late.wait(5)
    late = supabase.named("ai_ledger_settle")[1]
    assert late["p_outcome"] is None and late["p_cost_usd"] == 0.01 and late["p_action"] == body["ai_usage"]["action_id"]


@pytest.mark.parametrize("status", [500, 404])
def test_a_draft_survives_a_settlement_that_fails(client, supabase, status):
    supabase.settle_status = status
    body = client.post("/api/cold-email", json=EMAIL, headers=SIGNED_IN).json()
    assert body["method"] == "ai" and body["ai_usage"]["outcome"] == "unsettled"
    assert supabase.outcomes == ["charged"]


def test_a_free_run_records_its_cost_and_settles_nothing(client, supabase):
    supabase.hold = {"result": "free", "source": "gift", "cents": 0}
    body = client.post("/api/cold-email", json=EMAIL, headers=SIGNED_IN).json()
    assert body["method"] == "ai" and body["ai_usage"]["outcome"] == "free"
    settled = supabase.named("ai_ledger_settle")[0]
    assert settled["p_outcome"] is None and settled["p_hold"] is None and settled["p_cost_usd"] > 0


@pytest.mark.parametrize("read_first_frame", [False, True])
def test_a_closed_tab_neither_leaks_the_hold_nor_loses_the_charge(client, supabase, read_first_frame):
    request = ce.ColdEmailRequest.model_validate({**EMAIL, "action_id": ACTION})

    async def scenario():
        response = await ce.generate_email_stream(request, authorization="Bearer student")
        frames_ = response.body_iterator
        if read_first_frame:
            await anext(frames_)
        await frames_.aclose()
        for _ in range(200):
            if supabase.outcomes:
                return
            await asyncio.sleep(0.02)

    asyncio.run(scenario())
    assert supabase.outcomes == ["charged"]
    assert not ai_ledger._running


def test_a_blocking_request_that_is_dropped_still_settles(supabase, monkeypatch):
    monkeypatch.setenv("OFE_AI_LEDGER", "true")

    async def scenario():
        action = await ai_ledger.begin("/api/tailor", "Bearer student", uuid.UUID(ACTION), opportunity_id="o")
        started = asyncio.Event()

        async def work():
            started.set()
            await asyncio.sleep(0.05)
            return "done"

        waiting = asyncio.create_task(ai_ledger.metered(action, work, lambda _r: True))
        await started.wait()
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        await asyncio.sleep(0.2)

    asyncio.run(scenario())
    assert supabase.outcomes == ["charged"]


def test_a_worker_thread_reports_to_the_log_its_caller_set():
    async def scenario(log):
        token = llm.USAGE_LOG.set(log)
        try:
            return await blocking.run_blocking(llm.USAGE_LOG.get)
        finally:
            llm.USAGE_LOG.reset(token)

    log: list = []
    assert asyncio.run(scenario(log)) is log
    assert asyncio.run(scenario(None)) is None


def test_two_requests_at_once_report_to_their_own_logs():
    both = threading.Barrier(2)

    def work():
        both.wait(5)
        return llm.USAGE_LOG.get()

    async def request(log):
        llm.USAGE_LOG.set(log)
        return await blocking.run_blocking(work)

    async def scenario():
        return await asyncio.gather(request(logs[0]), request(logs[1]))

    logs: tuple[list, list] = [], []
    one, two = asyncio.run(scenario())
    assert one is logs[0] and two is logs[1]


def test_a_worker_thread_gets_the_callers_context_only_with_a_log():
    other: ContextVar[str] = ContextVar("other", default="empty")

    async def scenario(log):
        other.set("the caller's")
        llm.USAGE_LOG.set(log)
        return await blocking.run_blocking(other.get)

    assert asyncio.run(scenario(None)) == "empty"
    assert asyncio.run(scenario([])) == "the caller's"


@pytest.mark.parametrize("cost", [
    "0.01", float("nan"), float("inf"), -0.01, True, [1], {"usd": 1}, 10**400, 1e308])
def test_a_cost_that_is_not_one_counts_as_unpriced(client, supabase, monkeypatch, cost):
    def log(model, _resp, _error=None):
        llm.USAGE_LOG.get().extend([{"model": model, "cost": cost}, {"model": model, "cost": 0.25}, {"stage": "judge"}])

    monkeypatch.setattr(ce, "_pipeline_generate", lambda *_a, **_k: log("m", None) or f"Subject: Research inquiry\n\n{BODY}")
    body = client.post("/api/cold-email", json=EMAIL, headers=SIGNED_IN).json()
    assert body["ai_usage"]["outcome"] == "charged"
    settled = supabase.named("ai_ledger_settle")[0]
    assert (settled["p_cost_usd"], settled["p_unpriced"]) == (0.25, 1)


# --- résumé ----------------------------------------------------------------


def test_reading_a_resume_is_a_released_step_of_the_action(client, supabase, monkeypatch):
    async def read(*_args, **_kwargs):
        return [None], ResumeProcessingCoverage(input_characters=1, ai_chunks=0, heuristic_chunks=1, chunks=[])

    monkeypatch.setattr(tailor, "_process_resume_chunks", read)
    for path in ("/api/tailor/structure", "/api/tailor/extract-bullets"):
        body = client.post(path, json={**REQUESTS[path], "action_id": ACTION}, headers=SIGNED_IN).json()
        assert body["ai_usage"] == {"action_id": ACTION, "outcome": "released", "source": "gift", "cents": 0}
    assert supabase.outcomes == ["released", "released"]
    hold = supabase.named("ai_ledger_hold")[0]
    assert (hold["p_kind"], hold["p_opportunity_id"], hold["p_free_runs"], hold["p_free_hours"]) == ("resume", None, None, 24)
    assert (hold["p_max_runs"], hold["p_max_uncharged"]) == (40, 10)


def _tailored(rewritten):
    return TailorResponse(method="ai", warnings=[], tailored_bullets=[TailoredBullet(
        text="x", source_evidence="x", status="rewritten" if rewritten else "kept")])


def _renovated(rewritten):
    variants = [RenovatedVariant(source="macro", text="y")] if rewritten else []
    return RenovateResponse(method="ai", sections=[RenovatedSection(id="s", heading="H", kind="other", bullets=[
        RenovatedBullet(id="b", base_text="x", variants=variants, current=len(variants) - 1, action="foreground")])])


@pytest.mark.parametrize("path,function,answer", [
    ("/api/tailor", "_generate_tailor_response", _tailored),
    ("/api/tailor/renovate", "_renovate_resume_snapshot", _renovated),
])
@pytest.mark.parametrize("rewritten", [True, False])
def test_a_resume_is_charged_for_a_rewritten_line_not_for_method_ai(
        client, supabase, monkeypatch, path, function, answer, rewritten):
    async def work(*_args, **_kwargs):
        return answer(rewritten)

    monkeypatch.setattr(tailor, function, work)
    body = client.post(path, json=REQUESTS[path], headers=SIGNED_IN).json()
    assert body["method"] == "ai"
    assert body["ai_usage"]["outcome"] == ("charged" if rewritten else "released")
    assert supabase.named("ai_ledger_hold")[0]["p_opportunity_id"] == OPP["id"]


def test_full_target_steps_share_the_action_and_only_a_rewrite_is_charged(client, supabase, target):
    suggestions, plan = "/api/tailor/full-target/suggestions", "/api/tailor/full-target/selection-plan"
    for path, proposed, outcome in ((plan, "Rewritten.", "released"), (suggestions, None, "released"),
                                    (suggestions, "Rewritten.", "charged")):
        target["receipts"] = [{"suggestion": None}, {"suggestion": {"proposed_text": proposed}}]
        body = client.post(path, json={"action_id": ACTION}, headers=SIGNED_IN).json()
        assert body["ai_usage"] == {"action_id": ACTION, "outcome": outcome, "source": "gift", "cents": 0}


@pytest.mark.parametrize("model", [FullTargetRequest, FullTargetPlanRequest])
def test_the_strict_bodies_take_the_id_as_json_sends_it(model):
    for sent, refused in ((ACTION, False), (None, False), ("not-a-uuid", True)):
        with pytest.raises(ValidationError) as error:
            model.model_validate({"action_id": sent})
        assert ("action_id" in {e["loc"][0] for e in error.value.errors()}) is refused


# --- edits -----------------------------------------------------------------


def test_an_email_edit_names_its_parent_and_counts_only_when_it_changed_something(client, supabase, answers):  # noqa: F811
    path = "/api/cold-email/refine"
    sent = {**REQUESTS[path], "action_id": ACTION, "parent_action_id": PARENT}
    supabase.hold = {**supabase.hold, "source": "included"}
    answers["draft"] = BODY.replace("Would you have time", "Do you have time")
    body = client.post(path, json=sent, headers=SIGNED_IN).json()
    assert body["method"] == "llm", body
    assert body["ai_usage"] == {"action_id": ACTION, "outcome": "charged", "source": "included", "cents": 0}
    hold = supabase.named("ai_ledger_hold_edit")[0]
    assert (hold["p_parent"], hold["p_parent_kind"], hold["p_included"], hold["p_price_cents"]) == (PARENT, "email", 3, 10)
    answers["draft"] = BODY
    assert client.post(path, json=sent, headers=SIGNED_IN).json()["ai_usage"]["outcome"] == "released"
    answers["draft"] = TimeoutError()
    assert client.post(path, json=sent, headers=SIGNED_IN).json()["ai_usage"]["outcome"] == "released"


@pytest.mark.parametrize("current", ["", "Dear Pat Lee,", "- " * 60, " ".join(["word"] * 14)])
@pytest.mark.parametrize("selected", [False, True])
def test_an_edit_of_something_that_is_not_a_draft_is_refused_only_when_on(client, supabase, calls, monkeypatch,  # noqa: F811
                                                                          current, selected):
    path = "/api/cold-email/refine"
    if selected and not current:
        current = "Write"
    sent = {**REQUESTS[path], "current_body": current, "parent_action_id": PARENT,
            **({"selection": {"start_utf16": 0, "end_utf16": 1, "text": current[0]}} if selected else {})}
    response = client.post(path, json=sent, headers=SIGNED_IN)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["code"] == "AI_EDIT_NEEDS_DRAFT" and detail["retryable"] is False
    assert supabase.rpc == [] and supabase.auth_calls == 0 and calls == []
    monkeypatch.delenv("OFE_AI_LEDGER")
    assert client.post(path, json=sent, headers=SIGNED_IN).status_code == 200


@pytest.mark.parametrize("draft", [" ".join(["word"] * 15), "我" * 15, "don't " * 15])
def test_fifteen_words_are_a_draft_in_any_script(monkeypatch, draft):
    monkeypatch.setenv("OFE_AI_LEDGER", "1")
    ai_ledger.require_draft(draft, None)
    with pytest.raises(HTTPException):
        ai_ledger.require_draft(draft[:-7], None)


def test_a_selection_in_a_draft_is_still_an_edit(client, supabase, answers):  # noqa: F811
    path = "/api/cold-email/refine"
    start = BODY.index("Would you have")
    answers["draft"] = '{"replacement": "Do you have"}'
    sent = {**REQUESTS[path], "parent_action_id": PARENT, "selection": {
        "start_utf16": start, "end_utf16": start + 14, "text": "Would you have"}}
    body = client.post(path, json=sent, headers=SIGNED_IN).json()
    assert body["outcome"] == "proposal", body
    assert body["ai_usage"]["outcome"] == "charged" and supabase.outcomes == ["charged"]


@pytest.mark.parametrize("status,changed,outcome", [
    ("rewritten", True, "charged"), ("rewritten", False, "released"), ("kept", False, "released")])
def test_a_bullet_edit_counts_when_the_line_changed(client, supabase, monkeypatch, status, changed, outcome):
    async def work(*_args, **_kwargs):
        return BulletOptimizeResponse(text="x", status=status, changed=changed)

    monkeypatch.setattr(tailor, "_optimize_bullet_snapshot", work)
    body = client.post("/api/tailor/bullet", json={**REQUESTS["/api/tailor/bullet"], "parent_action_id": PARENT},
                       headers=SIGNED_IN).json()
    assert body["ai_usage"]["outcome"] == outcome
    assert supabase.named("ai_ledger_hold_edit")[0]["p_parent_kind"] == "resume"


# --- what is left ----------------------------------------------------------


def test_the_summary_is_the_ledgers_with_the_prices(client, supabase):
    state = {"gift": {"emails": 2, "resumes": 1, "resets_at": "2027-02-01T00:00:00+00:00"},
             "package": {"emails": 0, "resumes": 0, "next_expires_at": None}, "balance_cents": 0, "actions": []}
    supabase.hold = {"result": "ok", **state}
    response = client.get("/api/ai-usage", headers=SIGNED_IN)
    assert response.json() == {"enabled": True, **state, "included_edits": 3,
                               "prices_cents": {"email": 80, "resume": 80, "edit": 10},
                               "free_repeats": {"email": 2, "resume": 39, "edit": 2}}
    assert response.headers["cache-control"] == "private, no-store"
    assert supabase.named("ai_ledger_summary") == [{
        "p_owner": UID, "p_gift_emails": 3, "p_gift_resumes": 1, "p_actions": 50,
        "p_free_email_runs": 2, "p_free_edit_runs": 2, "p_free_hours": 24, "p_max_runs": 40}]
    assert client.get("/api/ai-usage").status_code == 401
    supabase.hold = {"result": "identity_refused"}
    assert client.get("/api/ai-usage", headers=SIGNED_IN).status_code == 401
    supabase.hold = httpx.ConnectError("down")
    assert client.get("/api/ai-usage", headers=SIGNED_IN).status_code == 503
