"""The blind-comparison settings reach one account and change nothing for anyone else."""
import hashlib
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.lib import llm, writing_trial
from backend.routes import cold_email as ce
from tests.test_cold_email_writing_quality import OPP, payload

UID = "00000000-0000-4000-8000-000000000001"
EVIDENCE = "Built a Python parser for research tools."
BODY = ("Dear Pat Lee,\n\nYour research on Python parser tools and Linux setup is why I am writing. "
        f"{EVIDENCE}\n\n"
        "Would you have time for a conversation?\n\nBest regards,\nAudit Student")
REVIEW, WRITER, LIGHT = "anthropic/claude-opus-5.6", "anthropic/claude-sonnet-5.6", "anthropic/claude-haiku-5.5"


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
                 "OFE_COLD_EMAIL_NDRAFT", "OFE_COLD_EMAIL_CRITIQUE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    monkeypatch.setattr(ce, "load_opportunities_by_id", lambda: {OPP["id"]: OPP})
    monkeypatch.setattr(ce, "corpus_version", lambda: "writing-trial-fixture")
    monkeypatch.setattr(writing_trial, "_TRIAL_UID_SHA256", hashlib.sha256(UID.encode()).hexdigest())

    async def uid(authorization):
        return {"Bearer trial": UID, "Bearer other": "someone-else"}.get(authorization)

    monkeypatch.setattr(ce, "authenticated_uid", uid)
    app = FastAPI()
    app.include_router(ce.router, prefix="/api")
    return TestClient(app)


def ask(client, arm=None, token="Bearer trial", engine="ai"):
    headers = {k: v for k, v in (("Authorization", token), ("X-Writing-Trial", arm)) if v}
    response = client.post("/api/cold-email", json={**payload("Python", evidence=[EVIDENCE]), "engine": engine},
                           headers=headers)
    assert response.status_code == 200, response.text
    return response


ORDINARY = [("critique", REVIEW), ("draft", WRITER), ("draft", WRITER), ("judge", REVIEW)]


@pytest.mark.parametrize("arm,expected", [
    ("current", ORDINARY),
    ("one_draft", [("critique", REVIEW), ("draft", WRITER)]),
    ("light_review", [("critique", LIGHT), ("draft", WRITER), ("draft", WRITER), ("judge", LIGHT)]),
])
def test_each_arm_changes_only_its_own_setting_and_reports_every_call(client, calls, arm, expected):
    response = ask(client, arm)
    assert response.json()["method"] == "ai"
    assert sorted(calls) == expected
    usage = json.loads(response.headers["x-writing-trial-usage"])
    assert usage["arm"] == arm
    billed = [c for c in usage["calls"] if "model" in c]
    assert sorted(c["model"] for c in billed) == sorted(model for _stage, model in expected)
    assert all(c["cost"] == 0.01 and c["prompt_tokens"] == 10 for c in billed)
    reviews = [c for c in usage["calls"] if "stage" in c]
    assert reviews == [{"stage": stage, "usable": True} for stage in ("judge", "critique")
                       if stage in {s for s, _model in expected}]


@pytest.mark.parametrize("stage", ["judge", "critique"])
@pytest.mark.parametrize("answer,errors", [(TimeoutError(), 2), ("Sure! here", 0)])
def test_a_review_that_failed_or_cannot_be_read_is_named(client, answers, stage, answer, errors):
    # The email still comes back as AI-written, so without this an unreviewed
    # draft would be compared as a reviewed one.
    answers[stage] = answer
    response = ask(client, "light_review")
    assert response.json()["method"] == "ai"
    entries = json.loads(response.headers["x-writing-trial-usage"])["calls"]
    assert {c["stage"]: c["usable"] for c in entries if "stage" in c} == {
        "judge": stage != "judge", "critique": stage != "critique"}
    assert [c for c in entries if "error" in c] == [{"model": LIGHT, "error": "TimeoutError"}] * errors


def test_the_light_reviewer_never_rewrites_the_email(client, calls, answers):
    answers["critique"] = '{"verdict":"revise","revision_notes":"Tighten."}'
    ask(client, "light_review")
    assert ("revise", WRITER) in calls and ("critique", LIGHT) in calls


@pytest.mark.parametrize("arm,token", [
    ("one_draft", None), ("one_draft", "Bearer other"), ("light_review", "Bearer other"),
    ("unknown", "Bearer trial"), ("", "Bearer trial"), (None, "Bearer trial"),
])
def test_anyone_else_and_any_other_name_get_the_ordinary_answer(client, calls, arm, token):
    response = ask(client, arm, token)
    assert sorted(calls) == ORDINARY
    assert "x-writing-trial-usage" not in response.headers


def test_an_arm_does_not_outlive_its_request(client, calls):
    ask(client, "one_draft")
    calls.clear()
    ask(client)
    assert sorted(calls) == ORDINARY
    assert llm.USAGE_LOG.get() is None and writing_trial.ACTIVE_ARM.get() is None


def test_the_template_path_ignores_the_header(client, calls):
    assert "x-writing-trial-usage" not in ask(client, "one_draft", engine="template").headers
    assert calls == []


def test_concurrent_arms_do_not_leak_into_each_other(monkeypatch):
    barrier = Barrier(2)

    def engine(*_args):
        barrier.wait(5)
        seen = ce._ndraft_count(), llm.USAGE_LOG.get()
        barrier.wait(5)
        return seen

    monkeypatch.delenv("OFE_COLD_EMAIL_NDRAFT", raising=False)
    monkeypatch.setattr(ce, "_run_engine", engine)
    logs = [], []
    with ThreadPoolExecutor(2) as pool:
        one = pool.submit(ce._run_trial_arm, writing_trial.WRITING_ARMS["one_draft"], logs[0])
        two = pool.submit(ce._run_trial_arm, writing_trial.WRITING_ARMS["current"], logs[1])
        (n1, log1), (n2, log2) = one.result(10), two.result(10)
    assert (n1, n2) == (1, 2)
    assert log1 is logs[0] and log2 is logs[1]


def test_the_shipped_fingerprint_matches_no_empty_or_guest_caller():
    assert writing_trial.trial_arm("one_draft", None) is None
    assert writing_trial.trial_arm("one_draft", "") is None
    assert writing_trial.trial_arm("one_draft", UID) is None
