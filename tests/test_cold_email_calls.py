"""What one AI email asks of the models, and what the usage log says of each call."""
import hashlib
import sys
from contextvars import copy_context
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.lib import ai_ledger, llm
from backend.routes import cold_email as ce
from tests.test_cold_email_writing_quality import OPP, payload

UID = "00000000-0000-4000-8000-000000000001"
EVIDENCE = "Built a Python parser for research tools."
BODY = ("Dear Pat Lee,\n\nYour research on Python parser tools and Linux setup is why I am writing. "
        f"{EVIDENCE}\n\n"
        "Would you have time for a conversation?\n\nBest regards,\nAudit Student")
REVIEW, WRITER = "anthropic/claude-opus-5.6", "anthropic/claude-sonnet-5.6"
ORDINARY = [("critique", REVIEW), ("draft", WRITER)]
TWO_DRAFTS = [("critique", REVIEW), ("draft", WRITER), ("draft", WRITER), ("judge", REVIEW)]
REQUEST = {**payload("Python", evidence=[EVIDENCE]), "engine": "ai"}


@pytest.fixture
def answers():
    """What a stage answers instead of its usual reply; an exception is raised."""
    return {}


@pytest.fixture
def calls(monkeypatch, answers):
    made = []

    class Completions:
        def create(self, **kwargs):
            system = kwargs["messages"][0]["content"]
            if "You are judging candidate" in system:
                stage, text = "judge", '{"winner":1}'
            elif "You are a strict reviewer" in system:
                stage, text = "critique", '{"verdict":"pass"}'
            else:
                stage = "revise" if "You are revising" in system else "draft"
                text = f"Subject: Research inquiry\n\n{BODY}"
            made.append((stage, kwargs["model"]))
            text = answers.get(stage, text)
            if isinstance(text, Exception):
                raise text
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content=text), finish_reason="stop")],
                usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, cost=0.01))

    fake = SimpleNamespace(OpenAI=lambda **_k: SimpleNamespace(chat=SimpleNamespace(completions=Completions())))
    monkeypatch.setitem(sys.modules, "openai", fake)
    monkeypatch.setattr(llm.time, "sleep", lambda _s: None)
    return made


@pytest.fixture
def client(monkeypatch, calls):
    for name in ("OPENAI_API_KEY", "GEMINI_API_KEY", "OFE_MODEL_COLD_EMAIL", "OFE_MODEL_COLD_EMAIL_REVIEW",
                 "OFE_COLD_EMAIL_NDRAFT", "OFE_COLD_EMAIL_CRITIQUE", "OFE_AI_LEDGER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    monkeypatch.setattr(ce, "load_opportunities_by_id", lambda: {OPP["id"]: OPP})
    monkeypatch.setattr(ce, "corpus_version", lambda: "email-calls-fixture")
    app = FastAPI()
    app.include_router(ce.router, prefix="/api")
    return TestClient(app)


@pytest.fixture
def logged(client):
    """Write one AI email with a usage log set, and return the log."""
    def write():
        log: list[dict] = []
        request = ce.ColdEmailRequest.model_validate(REQUEST)

        def run():
            llm.USAGE_LOG.set(log)
            return ce._run_engine(request, OPP, request.profile.model_dump(), False)

        # The email comes back as AI-written whatever became of its reviews.
        assert copy_context().run(run).method == "ai"
        return log
    return write


@pytest.mark.parametrize("drafts,made,reviews", [(None, ORDINARY, ["critique"]), ("2", TWO_DRAFTS, ["judge", "critique"])])
def test_every_call_is_logged_with_its_model_tokens_and_charge(logged, calls, monkeypatch, drafts, made, reviews):
    if drafts:
        monkeypatch.setenv("OFE_COLD_EMAIL_NDRAFT", drafts)
    log = logged()
    assert sorted(calls) == made
    billed = [entry for entry in log if "model" in entry]
    assert sorted(entry["model"] for entry in billed) == sorted(model for _stage, model in made)
    assert all(entry["cost"] == 0.01 and entry["prompt_tokens"] == 10 for entry in billed)
    assert [entry for entry in log if "stage" in entry] == [{"stage": stage, "usable": True} for stage in reviews]


@pytest.mark.parametrize("stage", ["judge", "critique"])
@pytest.mark.parametrize("answer,errors", [(TimeoutError(), 2), ("Sure! here", 0)])
def test_a_review_that_failed_or_cannot_be_read_is_named(logged, answers, monkeypatch, stage, answer, errors):
    monkeypatch.setenv("OFE_COLD_EMAIL_NDRAFT", "2")
    answers[stage] = answer
    log = logged()
    assert {entry["stage"]: entry["usable"] for entry in log if "stage" in entry} == {
        "judge": stage != "judge", "critique": stage != "critique"}
    assert [entry for entry in log if "error" in entry] == [{"model": REVIEW, "error": "TimeoutError"}] * errors


def test_the_reviewer_never_rewrites_the_email(logged, calls, answers):
    answers["critique"] = '{"verdict":"revise","revision_notes":"Tighten."}'
    logged()
    assert ("revise", WRITER) in calls and ("critique", REVIEW) in calls


def test_the_template_engine_calls_no_model(client, calls):
    assert client.post("/api/cold-email", json={**REQUEST, "engine": "template"}).json()["method"] == "template"
    assert calls == []


@pytest.mark.parametrize("arm", ["current", "one_draft", "light_review"])
def test_the_retired_trial_header_changes_nothing(client, calls, monkeypatch, arm):
    monkeypatch.setattr(ai_ledger, "_TRIAL_UID_SHA256", hashlib.sha256(UID.encode()).hexdigest())

    async def uid(_authorization):
        return UID

    monkeypatch.setattr(ce, "authenticated_uid", uid)
    seen = []
    for headers in ({}, {"X-Writing-Trial": arm}):
        calls.clear()
        response = client.post("/api/cold-email", json=REQUEST, headers=headers)
        assert sorted(calls) == ORDINARY
        seen.append(({**response.json(), "generated_at": None}, dict(response.headers)))
    assert seen[0] == seen[1]
