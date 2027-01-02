"""Match / Results consistency contract tests (2026-07 close-out).

One canonical conclusion per (profile, opportunity, corpus generation,
matcher version, llm flag):

  * /matches and /matches/{id}/explain serve the SAME snapshot — identical
    score, bucket (a list the small model ordered included), reasons, and
    unknowns.
  * Excluded opportunities are reported as excluded (in_results=false +
    reason code), never re-scored into a contradictory "normal" verdict.
  * Unknown inputs follow the documented neutral policy — null, missing key,
    empty string, and unknown enum can never produce different outcomes.
  * Pagination slices one snapshot: deterministic total order with a unique
    id tie-break, page-disjointness, and union == total.
  * The corpus is deduplicated by id at load, so counts can never be inflated
    by a shard-level duplicate.
"""

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import backend.main as main_module
import backend.routes.matches as m_module
from backend import data_loader
from backend.lib import contact_visibility, match_ai
from backend.main import app
from backend.routes import responsiveness as resp_mod
from backend.schemas import ProfileRequest
from src import evidence as evidence_module
from src.collectors.simplify_internships import normalize_listing as simplify_listing
from src.matcher import ranker
from src.matcher.config import MATCHER_VERSION
from tests.test_matcher_core_contract import pin_scores
from tests.test_responsiveness import (
    _WINDOW_START,
    _Clock,
    _install_status_log,
    _window_rows,
)

client = TestClient(app)
# The summary prompt builder itself; snapshot_env replaces it with a stub.
_LLM_EXPLANATION = m_module._llm_explanation


def _profile(**overrides):
    base = {
        "name": "Test",
        "school": "UIUC",
        "home_school": "uiuc",
        "year": "sophomore",
        "major": "CS",
        "college": "Grainger College of Engineering",
        "secondary_interests": [],
        "international_student": False,
        "seeking_type": ["research"],
        "desired_fields": ["machine learning"],
        "hard_skills": [{"name": "Python", "level": "experienced"}],
        "coursework": ["CS 124"],
        "experience_level": "beginner",
        "resume_ready": True,
        "can_cold_email": True,
        "research_interests_text": "machine learning",
        "search_weight": 50,
    }
    base.update(overrides)
    return base


def _opp(ident, **overrides):
    """A strong-fit uiuc research record; overrides shape the variants."""
    base = {
        "id": ident,
        "title": f"ML Research {ident}",
        "organization": "Test University",
        "on_campus": True,
        "opportunity_type": "research",
        # A reviewed source type, because every served record has one and an
        # unreviewed one is no longer actionable. Without it these fixtures
        # describe the 26-row exception rather than the corpus.
        "source_type": "campus_program",
        "paid": "yes",
        "is_rolling": True,
        "school": "uiuc",
        "audience": "campus",
        "url": f"https://example.edu/{ident}",
        "contact_email": f"{ident}@example.edu",
        "description_raw": "Machine learning research with mentorship and training. Python required.",
        "description_clean": "Machine learning research.",
        "keywords": ["machine learning"],
        "eligibility": {
            "preferred_year": ["freshman", "sophomore", "junior", "senior"],
            "majors": ["CS"],
            "skills_required": ["Python"],
            "international_friendly": "yes",
        },
        "application": {"application_url": f"https://example.edu/{ident}/apply"},
        "metadata": {"is_active": True},
    }
    base.update(overrides)
    return base


def _varied_corpus(n=14):
    """n records whose fit varies enough to spread scores across buckets."""
    corpus = []
    for i in range(n):
        overrides = {}
        if i % 4 == 1:
            overrides["paid"] = "unknown"
        if i % 4 == 2:
            # Intl-unknown but otherwise well-fitting, so it stays visible
            # (verify-don't-rule-out) for an F-1 profile; the off-topic
            # keywords still spread the scores.
            overrides["keywords"] = ["materials science"]
            overrides["eligibility"] = {
                "preferred_year": ["freshman", "sophomore", "junior", "senior"],
                "majors": ["CS"],
                "skills_required": ["Python"],
                "international_friendly": "unknown",
            }
        if i % 4 == 3:
            overrides["opportunity_type"] = "internship"
            overrides["paid"] = "no"
        corpus.append(_opp(f"opp-{i:02d}", **overrides))
    return corpus


@pytest.fixture
def snapshot_env(monkeypatch):
    """Synthetic corpus + snapshot reuse ON + a stand-in for the small model.

    Returns a dict with the corpus and how often each of its jobs was asked.
    """
    corpus = _varied_corpus()
    by_id = {o["id"]: o for o in corpus}
    ranker_state = (
        ranker._corpus_ref,
        ranker._corpus_rows,
        ranker._static_cache,
        ranker._sim_matrix,
        dict(ranker._kw_word_res),
    )
    monkeypatch.setattr(
        m_module,
        "load_opportunities_generation",
        lambda: (corpus, "snapshot-fixture"),
    )
    monkeypatch.setattr(m_module, "load_opportunities_by_id", lambda: by_id)
    ranker.register_corpus(corpus)

    calls = {"topics": 0, "order": 0}

    def topics(profile, visitor=""):
        calls["topics"] += 1
        return ("statistical learning",)

    def order(profile, records, visitor=""):
        calls["order"] += 1
        return tuple(sorted((record["id"] for record in records), reverse=True)[:5])

    monkeypatch.setattr(match_ai, "interest_topics", topics)
    monkeypatch.setattr(match_ai, "order_professors", order)
    monkeypatch.setattr(m_module, "_llm_explanation", lambda *a, **k: None)
    monkeypatch.setattr(m_module, "_SNAPSHOT_TTL_SECONDS", 300)
    m_module._match_snapshots.clear()
    m_module._explain_cache.clear()
    yield {"corpus": corpus, "by_id": by_id, "calls": calls}
    m_module._match_snapshots.clear()
    m_module._explain_cache.clear()
    with ranker.corpus_generation_lock:
        (
            ranker._corpus_ref,
            ranker._corpus_rows,
            ranker._static_cache,
            ranker._sim_matrix,
            old_keyword_res,
        ) = ranker_state
        ranker._kw_word_res.clear()
        ranker._kw_word_res.update(old_keyword_res)


def _serve_from(monkeypatch, worker: dict) -> None:
    """Send the next request to one simulated API worker process.

    Production answers /api from two uvicorn workers (two /api/health
    started_at values on 2026-09-30), each with its own snapshot store, and
    consecutive requests from one browser land on either. An empty store is
    also what a TTL expiry or a capacity eviction leaves behind.
    """
    monkeypatch.setattr(m_module, "_match_snapshots", worker)


def _signals_worker() -> dict:
    """One simulated API worker that also keeps its own professor-signals cache."""
    return {
        "snapshots": {},
        "signals": {"_cache": None, "_cache_time": 0.0, "_retry_at": 0.0},
    }


def _view_as(monkeypatch, worker: dict, body: dict):
    """Serve one /matches/view request from ``worker``'s own caches."""
    _serve_from(monkeypatch, worker["snapshots"])
    for name, value in worker["signals"].items():
        monkeypatch.setattr(resp_mod, name, value, raising=False)
    response = client.post("/api/matches/view", json=body)
    worker["signals"] = {name: getattr(resp_mod, name) for name in worker["signals"]}
    return response


# One API worker in its own interpreter: the fixture corpus from argv[1], the
# /matches/view body from argv[2], then argv[3] pages following next_cursor.
_VIEW_WORKER_PROCESS = """
import json
import sys

from fastapi.testclient import TestClient

import backend.routes.matches as matches
from backend.main import app
from src.matcher import ranker

with open(sys.argv[1]) as handle:
    corpus = json.load(handle)
with open(sys.argv[2]) as handle:
    request = json.load(handle)
ranker.register_corpus(corpus)
matches.load_opportunities_generation = lambda: (corpus, "two-process-fixture")
matches.load_opportunities_by_id = lambda: {item["id"]: item for item in corpus}
client = TestClient(app)
pages = []
for _ in range(int(sys.argv[3])):
    response = client.post("/api/matches/view", json=request)
    pages.append({"status": response.status_code, "body": response.json()})
    if response.status_code != 200 or not response.json()["has_more"]:
        break
    request["cursor"] = response.json()["next_cursor"]
print(json.dumps(pages))
"""

# The same worker, with its corpus coming through the real loader from the
# data directory in argv[1], published argv[4] times. Between publishes the
# file is rewritten with the same bytes (a newer mtime), the way a reload
# during a shard rewrite looks to the loader.
_LOADER_WORKER_PROCESS = """
import json
import os
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from backend import data_loader
from backend.main import app

data_loader.DATA_DIR = Path(sys.argv[1])
corpus_file = data_loader.DATA_DIR / "opportunities.json"
for publish in range(int(sys.argv[4])):
    if publish:
        stat = corpus_file.stat()
        os.utime(corpus_file, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
    data_loader.load_opportunities()
with open(sys.argv[2]) as handle:
    request = json.load(handle)
client = TestClient(app)
pages = []
for _ in range(int(sys.argv[3])):
    response = client.post("/api/matches/view", json=request)
    pages.append({"status": response.status_code, "body": response.json()})
    if response.status_code != 200 or not response.json()["has_more"]:
        break
    request["cursor"] = response.json()["next_cursor"]
print(json.dumps({"publishes": data_loader._opp_cache_generation, "pages": pages}))
"""


def _promote_last_result(monkeypatch) -> None:
    """Make every later materialization rank the current last result first.

    Stands in for what the snapshot key cannot see: a calendar day turning
    or an accepted responsiveness signal arriving reorders an otherwise
    identical profile + corpus + matcher key.
    """
    rank = m_module.rank_visible_universe

    def reordered(*args, **kwargs):
        universe = rank(*args, **kwargs)
        universe.visible[-1].final_score = universe.visible[0].final_score + 1.0
        universe.visible.sort(key=ranker.canonical_sort_key)
        return universe

    monkeypatch.setattr(m_module, "rank_visible_universe", reordered)


class TestExplainServesTheListConclusion:
    """Same profile + same opportunity ⇒ same eligibility, score, bucket,
    reasons, and unknowns on the list and the detail/compare endpoint —
    INCLUDING when the small model reordered the list (the old bug: explain
    returned the pure rule score + flat-floor bucket)."""

    def _assert_identical(self, listing, profile, llm_qs=""):
        assert listing["results"]
        for r in listing["results"]:
            resp = client.post(
                f"/api/matches/{r['opportunity_id']}/explain{llm_qs}", json=profile
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["final_score"] == r["final_score"]
            assert body["bucket"] == r["bucket"]
            assert body["reasons_fit"] == r["reasons_fit"]
            assert body["reasons_gap"] == r["reasons_gap"]
            assert body["eligibility_score"] == r["eligibility_score"]
            assert body["readiness_score"] == r["readiness_score"]
            assert body["upside_score"] == r["upside_score"]
            assert body["unknowns"] == r["unknowns"]
            assert body["in_results"] is True
            assert body["excluded_reason"] is None
            assert body["matcher_version"] == listing["matcher_version"]

    def test_a_list_the_model_ordered_matches(self, snapshot_env):
        profile = _profile()
        listing = client.post("/api/matches?llm=true", json=profile).json()
        # The stand-in must actually have moved someone, or this test would
        # silently degrade into the rule-only comparison.
        assert listing["ai_refined"] is True
        assert listing["interest_topics"] == ["statistical learning"]
        rules = client.post("/api/matches?llm=false", json=profile).json()
        assert [r["opportunity_id"] for r in listing["results"]] != [r["opportunity_id"] for r in rules["results"]]
        self._assert_identical(listing, profile, "?llm=true")

    def test_llm_false_path_matches(self, snapshot_env):
        profile = _profile()
        listing = client.post("/api/matches?llm=false", json=profile).json()
        assert listing["ai_refined"] is False and listing["interest_topics"] == []
        self._assert_identical(listing, profile, llm_qs="?llm=false")

    def test_percentile_bucket_served_not_flat_floor(self, snapshot_env):
        """With >=10 results the bucket comes from percentile banding. Any
        result whose score clears the 70.0 flat floor but is NOT labeled
        high_priority proves the list used banding — explain must agree
        (the flat-floor path would have said high_priority)."""
        profile = _profile()
        listing = client.post("/api/matches", json=profile).json()
        demoted = [
            r for r in listing["results"]
            if r["final_score"] >= 70.0 and r["bucket"] != "high_priority"
        ]
        for r in demoted:
            body = client.post(
                f"/api/matches/{r['opportunity_id']}/explain", json=_profile()
            ).json()
            assert body["bucket"] == r["bucket"]

    def test_excluded_opportunity_reports_exclusion(self, snapshot_env, monkeypatch):
        corpus = snapshot_env["corpus"] + [
            _opp("other-campus", school="ucb", audience="campus")
        ]
        by_id = {o["id"]: o for o in corpus}
        ranker.register_corpus(corpus)
        monkeypatch.setattr(
            m_module,
            "load_opportunities_generation",
            lambda: (corpus, "excluded-fixture"),
        )
        monkeypatch.setattr(m_module, "load_opportunities_by_id", lambda: by_id)
        m_module._match_snapshots.clear()

        profile = _profile()
        listing = client.post("/api/matches", json=profile).json()
        ids = {r["opportunity_id"] for r in listing["results"]}
        assert "other-campus" not in ids

        body = client.post("/api/matches/other-campus/explain", json=profile).json()
        assert body["in_results"] is False
        assert body["excluded_reason"] == "other_school_campus"
        # The canonical conclusion is stated, not contradicted by omission.
        assert "not in your results" in body["reasons_gap"][0].lower()

    @pytest.mark.parametrize(("stamps", "expected"), [
        ({"eligibility.citizenship_required": "rule:title_scan",
          "eligibility.international_friendly": "rule:title_scan"},
         "Excluded from your results: may require US citizenship or permanent residency,"
         " by our reading of the page — not confirmed on the program page"),
        ({"eligibility.citizenship_required": evidence_module.CONFIGURED_PROGRAM_METHOD,
          "eligibility.international_friendly": evidence_module.CONFIGURED_PROGRAM_METHOD},
         "Excluded from your results: our listing says this requires US citizenship or permanent residency"
         " — not confirmed on the program page"),
        ({"eligibility.citizenship_required": evidence_module.CONFIGURED_PROGRAM_METHOD,
          "eligibility.international_friendly": "rule:title_scan"},
         "Excluded from your results: may require US citizenship or permanent residency,"
         " per our listing and our reading of the page — not confirmed on the program page"),
        ({}, "Requires US citizenship or permanent residency — excluded from your results"),
    ])
    def test_a_citizenship_exclusion_says_whose_restriction_it_is(
        self, snapshot_env, monkeypatch, stamps, expected,
    ):
        """An international student's list drops a citizenship-restricted
        record, and explain says why first. A restriction we read off the page
        or our config supplied was said as the program's ("Requires US
        citizenship…") above the ranker's own hedged line, and the summary
        prompt quoted it so."""
        restricted = _opp(
            "us-only", eligibility={**_opp("x")["eligibility"], "international_friendly": "no",
                                    "citizenship_required": True},
            metadata={"is_active": True, "inferred_fields": stamps},
        )
        corpus = snapshot_env["corpus"] + [restricted]
        by_id = {o["id"]: o for o in corpus}
        ranker.register_corpus(corpus)
        monkeypatch.setattr(m_module, "load_opportunities_generation", lambda: (corpus, f"us-only-{len(stamps)}"))
        monkeypatch.setattr(m_module, "load_opportunities_by_id", lambda: by_id)
        m_module._match_snapshots.clear()

        profile = _profile(international_student=True)
        body = client.post("/api/matches/us-only/explain", json=profile).json()
        assert body["excluded_reason"] == "citizenship_restricted"
        assert body["reasons_gap"][0] == expected
        if stamps:
            assert not any(gap.startswith("Requires US citizenship") for gap in body["reasons_gap"])

        prompts = []
        monkeypatch.setattr(m_module, "chat_completion", lambda messages, **_kw: prompts.append(messages))
        _LLM_EXPLANATION(profile, restricted, body["reasons_fit"], body["reasons_gap"])
        assert expected in prompts[0][1]["content"]
        assert "our reading of the page" in prompts[0][0]["content"]

    def test_a_no_sponsorship_listing_is_listed_and_explained_with_its_label(self, snapshot_env, monkeypatch):
        """M121: a Simplify internship whose one restriction is its label "Does
        Not Offer Sponsorship" stays in an international student's list, and
        explain serves the list's line quoting that label (M110 excluded it and
        explained why)."""
        listing = simplify_listing({
            "id": "no-sponsor", "company_name": "Example", "title": "Software Intern",
            "url": "https://example.com/jobs/1", "locations": ["Remote"], "terms": ["Summer 2026"],
            "category": "Software", "sponsorship": "Does Not Offer Sponsorship",
        })
        corpus = snapshot_env["corpus"] + [listing]
        by_id = {o["id"]: o for o in corpus}
        ranker.register_corpus(corpus)
        monkeypatch.setattr(m_module, "load_opportunities_generation", lambda: (corpus, "no-sponsor"))
        monkeypatch.setattr(m_module, "load_opportunities_by_id", lambda: by_id)
        m_module._match_snapshots.clear()

        line = ('Listing says: "Does Not Offer Sponsorship" '
                "(our note: CPT/OPT may still apply for internships; check with the employer)")
        profile = _profile(international_student=True, seeking_type=["research", "internship"])
        listed = {r["opportunity_id"]: r for r in client.post("/api/matches", json=profile).json()["results"]}
        assert line in listed[listing["id"]]["reasons_gap"]
        body = client.post(f"/api/matches/{listing['id']}/explain", json=profile).json()
        assert body["in_results"] is True
        assert body["reasons_gap"] == listed[listing["id"]]["reasons_gap"]
        assert not any("citizenship" in gap.lower() for gap in body["reasons_gap"])

    @pytest.mark.parametrize(
        ("source_text", "reason", "gap_text"),
        [
            (
                "Not accepting undergraduate researchers at this time.",
                "faculty_not_accepting",
                "not currently accepting undergraduate students",
            ),
        ],
    )
    def test_source_negative_faculty_explain_preserves_precise_exclusion(
        self,
        snapshot_env,
        monkeypatch,
        source_text,
        reason,
        gap_text,
    ):
        faculty = _opp(
            "faculty-source-negative",
            source_type="faculty_research",
            description_raw=source_text,
            description_clean=source_text,
            metadata={"is_active": True, "research_areas_raw": source_text},
        )
        corpus = snapshot_env["corpus"] + [faculty]
        by_id = {o["id"]: o for o in corpus}
        ranker.register_corpus(corpus)
        monkeypatch.setattr(
            m_module,
            "load_opportunities_generation",
            lambda: (corpus, f"faculty-exclusion-{reason}"),
        )
        monkeypatch.setattr(m_module, "load_opportunities_by_id", lambda: by_id)
        m_module._match_snapshots.clear()

        response = client.post(
            "/api/matches/faculty-source-negative/explain",
            json=_profile(),
        )

        # CONTRACT CHANGE, deliberate: this used to answer 200 with
        # `in_results: false` and an explanation. The target-truth guard now
        # refuses the endpoint outright, the same way it already refused it for
        # a closed listing — explain accepts `?llm=true` and is a paid call, so
        # the refusal has to come before the work, and one endpoint answering
        # "here is why not" for one dead reason while refusing the other three
        # is the inconsistency this contract exists to remove.
        #
        # What must NOT change is the precision: the student is told the source
        # says this person is not accepting undergraduates, never a blurred
        # "closed" or "unavailable".
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert detail["code"] == "TARGET_NOT_ACTIONABLE"
        assert detail["reason"] == reason
        assert detail["retryable"] is False
        assert gap_text in detail["message"].lower()

    @pytest.mark.parametrize("estimate", [False, True], ids=["stated", "estimated"])
    def test_a_listing_whose_stated_deadline_passed_leaves_the_universe(
        self, snapshot_env, monkeypatch, estimate,
    ):
        """M05. The ranker used to multiply this record by 0.7 and keep it in
        the list with "verify if still accepting"; the source dated the window
        shut, so it leaves the Match universe and explain refuses it with the
        closure. An estimated deadline is our guess, and changes nothing."""
        dated = _opp("dated-2024", deadline="2024-01-15", deadline_is_estimate=estimate)
        corpus = snapshot_env["corpus"] + [dated]
        by_id = {o["id"]: o for o in corpus}
        ranker.register_corpus(corpus)
        monkeypatch.setattr(
            m_module,
            "load_opportunities_generation",
            lambda: (corpus, f"dated-fixture-{estimate}"),
        )
        monkeypatch.setattr(m_module, "load_opportunities_by_id", lambda: by_id)
        m_module._match_snapshots.clear()

        listing = client.post("/api/matches", json=_profile()).json()
        response = client.post("/api/matches/dated-2024/explain", json=_profile())

        listed = "dated-2024" in {r["opportunity_id"] for r in listing["results"]}
        if estimate:
            assert listed
            assert response.status_code == 200, response.text
            return
        assert not listed
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert (detail["code"], detail["reason"]) == ("TARGET_NOT_ACTIONABLE", "listing_closed")

    def test_matcher_version_served_and_stable(self, snapshot_env):
        listing = client.post("/api/matches", json=_profile()).json()
        assert listing["matcher_version"] == MATCHER_VERSION
        assert MATCHER_VERSION  # non-empty


class TestSnapshotPagination:
    def test_repeated_requests_identical_order(self, snapshot_env):
        profile = _profile()
        first = client.post("/api/matches?llm=true", json=profile).json()
        second = client.post("/api/matches?llm=true", json=profile).json()
        assert [r["opportunity_id"] for r in first["results"]] == [
            r["opportunity_id"] for r in second["results"]
        ]
        # Snapshot reuse: the model was asked for the first request only.
        assert snapshot_env["calls"] == {"topics": 1, "order": 1}

    def test_pages_are_disjoint_and_union_is_complete(self, snapshot_env):
        profile = _profile()
        full = client.post("/api/matches", json=profile).json()
        expected = [r["opportunity_id"] for r in full["results"]]
        assert full["total"] == len(expected)

        seen: list = []
        offset = 0
        while True:
            page = client.post(
                f"/api/matches?limit=4&offset={offset}", json=profile
            ).json()
            ids = [r["opportunity_id"] for r in page["results"]]
            if not ids:
                break
            assert not set(ids) & set(seen), "pages must not overlap"
            seen.extend(ids)
            offset += 4
        assert seen == expected, "traversal must return every result exactly once, in order"

    def test_cursor_traversal_is_complete_and_generation_bound(self, snapshot_env):
        profile = _profile()
        expected = [
            result["opportunity_id"]
            for result in client.post("/api/matches", json=profile).json()["results"]
        ]
        seen: list[str] = []
        cursor = None
        result_set_id = None
        while True:
            suffix = "?limit=4" if cursor is None else f"?limit=4&cursor={cursor}"
            response = client.post(f"/api/matches{suffix}", json=profile)
            assert response.status_code == 200
            page = response.json()
            if result_set_id is None:
                result_set_id = page["result_set_id"]
            assert page["result_set_id"] == result_set_id
            assert page["returned_count"] == len(page["results"])
            seen.extend(result["opportunity_id"] for result in page["results"])
            if not page["has_more"]:
                assert page["next_cursor"] is None
                break
            assert page["next_cursor"]
            cursor = page["next_cursor"]
        assert seen == expected
        assert len(seen) == len(set(seen))

    def test_tampered_cursor_fails_closed(self, snapshot_env):
        first = client.post("/api/matches?limit=3", json=_profile()).json()
        cursor = first["next_cursor"]
        assert cursor
        replacement = "A" if cursor[-1] != "A" else "B"
        response = client.post(
            f"/api/matches?limit=3&cursor={cursor[:-1]}{replacement}",
            json=_profile(),
        )
        assert response.status_code == 400
        assert response.json()["detail"]["code"] == "MATCH_CURSOR_INVALID"

    def test_cursor_rejects_new_corpus_generation(
        self, snapshot_env, monkeypatch
    ):
        versions = {"value": "generation-a"}
        monkeypatch.setattr(
            m_module,
            "load_opportunities_generation",
            lambda: (snapshot_env["corpus"], versions["value"]),
        )
        first = client.post("/api/matches?limit=3", json=_profile()).json()
        assert first["next_cursor"]
        versions["value"] = "generation-b"
        response = client.post(
            f"/api/matches?limit=3&cursor={first['next_cursor']}",
            json=_profile(),
        )
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "MATCH_CURSOR_EXPIRED"

    def test_cursor_pages_across_workers_that_never_saw_its_snapshot(
        self,
        snapshot_env,
        monkeypatch,
    ):
        profile = _profile()
        expected = [
            result["opportunity_id"]
            for result in client.post("/api/matches", json=profile).json()["results"]
        ]
        workers = ({}, {})
        pages = []
        seen: list[str] = []
        cursor = None
        for turn in range(len(expected)):
            _serve_from(monkeypatch, workers[turn % 2])
            params = {"limit": 3} if cursor is None else {"limit": 3, "cursor": cursor}
            response = client.post("/api/matches", params=params, json=profile)
            assert response.status_code == 200, response.text
            page = response.json()
            pages.append(page)
            seen.extend(result["opportunity_id"] for result in page["results"])
            if not page["has_more"]:
                break
            cursor = page["next_cursor"]

        assert len(pages) >= 3, "both workers must serve a cursor page"
        assert seen == expected
        assert len(seen) == len(set(seen))
        assert {page["result_set_id"] for page in pages} == {pages[0]["result_set_id"]}
        assert all(len(worker) == 1 for worker in workers)

    def test_cursor_rejects_a_recomputed_snapshot_whose_order_moved(
        self,
        snapshot_env,
        monkeypatch,
    ):
        first = client.post(
            "/api/matches?limit=3",
            json=_profile(),
        ).json()
        assert first["next_cursor"]

        # Same profile/corpus/matcher key, but the worker that recomputes it
        # (another process, or this one after TTL or capacity eviction) now
        # ranks a different list. The old offset would skip or repeat rows.
        _promote_last_result(monkeypatch)
        _serve_from(monkeypatch, {})
        response = client.post(
            f"/api/matches?limit=3&cursor={first['next_cursor']}",
            json=_profile(),
        )

        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "MATCH_CURSOR_EXPIRED"

    def test_total_equals_visible_bucket_sum(self, snapshot_env):
        body = client.post("/api/matches", json=_profile()).json()
        assert body["total"] == body["high_priority"] + body["good_match"] + body["reach"]
        assert body["total"] == len(body["results"])
        paged = client.post("/api/matches?limit=3", json=_profile()).json()
        assert paged["total"] == body["total"], "total is the universe, not the page"

    def test_equal_blended_scores_tie_break_deterministically(self, snapshot_env):
        body = client.post("/api/matches", json=_profile()).json()
        rows = body["results"]
        for a, b in zip(rows, rows[1:], strict=False):
            if a["final_score"] == b["final_score"]:
                assert a["opportunity_id"] < b["opportunity_id"], (
                    "equal scores must order by unique id"
                )

    def test_profile_change_is_a_different_snapshot(self, snapshot_env):
        # Every profile field the matcher consumes must key the snapshot —
        # coursework only differs here.
        client.post("/api/matches", json=_profile())
        client.post("/api/matches", json=_profile(coursework=["CS 225"]))
        assert len(m_module._match_snapshots) == 2
        from backend.schemas import ProfileRequest
        key_a = m_module._snapshot_key(
            m_module._normalized_profile(ProfileRequest(**_profile())), True
        )
        key_b = m_module._snapshot_key(
            m_module._normalized_profile(ProfileRequest(**_profile(coursework=["CS 225"]))), True
        )
        assert key_a != key_b

    def test_non_scoring_identity_fields_do_not_fragment_snapshot_key(
        self,
        snapshot_env,
    ):
        from backend.schemas import ProfileRequest

        first = m_module._normalized_profile(ProfileRequest(**{
            **_profile(),
            "name": "Alex",
            "linkedin_url": "https://example.com/alex",
        }))
        second = m_module._normalized_profile(ProfileRequest(**{
            **_profile(),
            "name": "Different display name",
            "linkedin_url": "https://example.com/different",
            "github_url": "https://github.com/different",
        }))

        assert m_module._snapshot_key(first, False) == m_module._snapshot_key(
            second,
            False,
        )

    def test_corpus_swap_invalidates_snapshot(self, snapshot_env, monkeypatch):
        import asyncio

        from backend.schemas import ProfileRequest
        profile_dict = m_module._normalized_profile(ProfileRequest(**_profile()))
        snap1 = asyncio.run(m_module._get_or_compute_snapshot(profile_dict, False))
        # Same corpus object + fresh TTL → the same snapshot is reused.
        assert asyncio.run(m_module._get_or_compute_snapshot(profile_dict, False)) is snap1
        # A NEW corpus list object (a reload) must recompute even when the
        # mtime-based corpus_version did not move (the identity belt).
        swapped = [dict(o) for o in snapshot_env["corpus"]]
        ranker.register_corpus(swapped)
        monkeypatch.setattr(
            m_module,
            "load_opportunities_generation",
            lambda: (swapped, "swapped-fixture"),
        )
        monkeypatch.setattr(
            m_module, "load_opportunities_by_id", lambda: {o["id"]: o for o in swapped}
        )
        snap2 = asyncio.run(m_module._get_or_compute_snapshot(profile_dict, False))
        assert snap2 is not snap1
        assert snap2.corpus_identity == id(swapped)
        assert snap1 not in m_module._match_snapshots.values()
        # Its rows are the swapped generation's own records, never the
        # previous generation's.
        swapped_by_id = {opportunity["id"]: opportunity for opportunity in swapped}
        assert snap2.view_rows and all(
            row.record is swapped_by_id[opportunity_id]
            for opportunity_id, row in snap2.view_rows.items()
        )

    def test_stale_loader_result_never_rebinds_ranker_backwards(
        self,
        snapshot_env,
        monkeypatch,
    ):
        import asyncio

        import src.matcher.ranker as rk
        from backend.schemas import ProfileRequest

        stale = snapshot_env["corpus"]
        current = [dict(opportunity) for opportunity in stale]
        rk.register_corpus(current)
        monkeypatch.setattr(
            m_module,
            "load_opportunities_generation",
            lambda: (stale, "stale-generation"),
        )
        profile_dict = m_module._normalized_profile(
            ProfileRequest(**_profile())
        )

        with pytest.raises(HTTPException) as error:
            asyncio.run(
                m_module._get_or_compute_snapshot(profile_dict, False)
            )

        assert error.value.status_code == 409
        assert error.value.detail["code"] == "MATCH_DATA_CHANGED"
        assert rk._corpus_ref is current

    def test_matcher_version_participates_in_snapshot_key(self, snapshot_env, monkeypatch):
        profile_dict = m_module._normalized_profile(
            __import__("backend.schemas", fromlist=["ProfileRequest"]).ProfileRequest(
                **_profile()
            )
        )
        key_now = m_module._snapshot_key(profile_dict, True)
        monkeypatch.setattr(m_module, "MATCHER_VERSION", "test-other-version")
        assert m_module._snapshot_key(profile_dict, True) != key_now

    def test_llm_flag_participates_in_snapshot_key(self, snapshot_env):
        profile_dict = m_module._normalized_profile(
            __import__("backend.schemas", fromlist=["ProfileRequest"]).ProfileRequest(
                **_profile()
            )
        )
        assert m_module._snapshot_key(profile_dict, True) != m_module._snapshot_key(
            profile_dict, False
        )

    def test_the_running_release_participates_in_snapshot_key(self, snapshot_env, monkeypatch):
        # The result-set id leaves the cards to the key, so the key has to
        # change with the code that projects them.
        profile_dict = m_module._normalized_profile(ProfileRequest(**_profile()))
        monkeypatch.setenv("RENDER_GIT_COMMIT", "a" * 40)
        key_now = m_module._snapshot_key(profile_dict, False, "corpus-1")
        monkeypatch.setenv("RENDER_GIT_COMMIT", "b" * 40)
        assert m_module._snapshot_key(profile_dict, False, "corpus-1") != key_now

    def test_same_key_concurrent_miss_is_single_flight(self, snapshot_env, monkeypatch):
        import asyncio
        import time

        from backend.schemas import ProfileRequest
        from src.matcher.ranker import rank_visible_universe as real_rank

        calls = {"count": 0}

        def slow_rank(profile, opportunities, responsiveness=None):
            calls["count"] += 1
            time.sleep(0.05)
            return real_rank(profile, opportunities, responsiveness)

        monkeypatch.setattr(m_module, "rank_visible_universe", slow_rank)
        m_module._match_snapshots.clear()
        profile_dict = m_module._normalized_profile(ProfileRequest(**_profile()))

        async def run_concurrently():
            return await asyncio.gather(*[
                m_module._get_or_compute_snapshot(profile_dict, False)
                for _ in range(4)
            ])

        snapshots = asyncio.run(run_concurrently())
        assert calls["count"] == 1
        assert all(snapshot is snapshots[0] for snapshot in snapshots)

    def test_different_key_queue_is_hard_bounded(self, snapshot_env, monkeypatch):
        import asyncio
        import threading

        from backend.schemas import ProfileRequest
        from src.matcher.ranker import RankedMatchUniverse

        release = threading.Event()

        def blocked_rank(_profile, _opportunities, responsiveness=None):
            assert release.wait(timeout=2)
            return RankedMatchUniverse(
                visible=[],
                buckets={
                    "high_priority": 0,
                    "good_match": 0,
                    "reach": 0,
                    "low_fit": 0,
                },
                field_relevant_count=0,
            )

        monkeypatch.setattr(m_module, "rank_visible_universe", blocked_rank)
        m_module._match_snapshots.clear()
        # Derived from the constants, not pinned to a literal: the queue depth
        # is a tuning number (raised to 8 once an uncached snapshot was measured
        # at 6.4s against the live corpus), while "capacity is bounded and the
        # overflow is a retryable 503" is the contract worth keeping.
        capacity = m_module._MATCH_MAX_WORKERS + m_module._MATCH_MAX_PENDING
        profiles = [
            m_module._normalized_profile(
                ProfileRequest(**_profile(coursework=[f"CS {101 + n}"]))
            )
            for n in range(capacity + 1)
        ]

        async def exercise_capacity():
            pending = [
                asyncio.create_task(
                    m_module._get_or_compute_snapshot(profile, False)
                )
                for profile in profiles[:capacity]
            ]
            await asyncio.sleep(0.05)
            with pytest.raises(HTTPException) as error:
                await m_module._get_or_compute_snapshot(profiles[capacity], False)
            assert error.value.status_code == 503
            assert error.value.detail["code"] == "MATCH_BUSY"
            # The client is told this clears on its own — the browser now acts
            # on it (frontend/src/lib/api.ts honours Retry-After).
            assert error.value.detail["retryable"] is True
            assert error.value.headers["Retry-After"] == "5"
            release.set()
            await asyncio.gather(*pending)

        asyncio.run(exercise_capacity())

    def test_low_fit_explain_is_not_reported_as_listed(
        self, snapshot_env, monkeypatch
    ):
        corpus = snapshot_env["corpus"] + [
            _opp(
                "weak-low-fit",
                title="Unrelated archive",
                paid="no",
                on_campus=False,
                contact_email="",
                # A program that already started, long ago. Before the
                # small-universe thresholds were fixed this fixture scored 42.9
                # and fell into low_fit only because a 15-record universe
                # collapsed good/reach up to the 70 high cutoff — the same
                # cliff that hid a 69 there. With the flat floors restored,
                # 42.9 is a reach by the product's own constants; the
                # started-program penalty (x0.7) makes this the unambiguous
                # low_fit the test needs. Not a stated past deadline: that now
                # closes the listing, and a closed listing is refused, not
                # explained as weak (see the deadline test above).
                start_date="2024-01-15",
                keywords=["medieval history"],
                description_raw="Archive cataloging.",
                description_clean="Archive cataloging.",
                eligibility={
                    "preferred_year": ["senior"],
                    "majors": ["History"],
                    "skills_required": ["Latin"],
                    "international_friendly": "unknown",
                },
                application={},
            )
        ]
        by_id = {o["id"]: o for o in corpus}
        ranker.register_corpus(corpus)
        monkeypatch.setattr(
            m_module,
            "load_opportunities_generation",
            lambda: (corpus, "low-fit-fixture"),
        )
        monkeypatch.setattr(m_module, "load_opportunities_by_id", lambda: by_id)
        m_module._match_snapshots.clear()
        profile = _profile(
            preferences={
                "min_match_threshold": 0,
                "show_reach_opportunities": True,
                "prioritize_paid": True,
                "exclude_citizenship_restricted": True,
            }
        )
        baseline = ranker.rank_all(profile, corpus)
        low_fit_ids = {
            result.opportunity_id for result in baseline if result.bucket == "low_fit"
        }
        assert low_fit_ids
        opportunity_id = sorted(low_fit_ids)[0]

        listing = client.post("/api/matches", json=profile).json()
        assert opportunity_id not in {
            result["opportunity_id"] for result in listing["results"]
        }
        explanation = client.post(
            f"/api/matches/{opportunity_id}/explain",
            json=profile,
        ).json()
        assert explanation["in_results"] is False
        assert explanation["excluded_reason"] == "below_threshold"


class TestRowsListedForCitizensOnly:
    """The third choice of the international filter (owner's decision,
    2027-01-01): "Show all (incl. US-only)" changed nothing, because the
    ranking had already dropped those records."""

    def _serve(self, monkeypatch, profile, llm=False, **view):
        corpus = _varied_corpus()
        corpus += [
            _opp("us-strong", eligibility={**corpus[0]["eligibility"], "international_friendly": "no",
                                           "citizenship_required": True}),
            _opp("us-strong-2", eligibility={**corpus[0]["eligibility"], "international_friendly": "no",
                                             "citizenship_required": True}),
            _opp("us-other-type", opportunity_type="internship",
                 eligibility={**corpus[0]["eligibility"], "international_friendly": "no"}),
        ]
        ranker.register_corpus(corpus)
        monkeypatch.setattr(m_module, "load_opportunities_generation", lambda: (corpus, "citizens-fixture"))
        request = {**TestServerMatchView._request(profile, **view), "page_size": 30}
        response = client.post("/api/matches/view", params={"llm": llm}, json=request)
        assert response.status_code == 200, response.text
        return response.json()

    def test_an_international_student_sees_how_many_are_left_out_and_can_list_them(self, snapshot_env, monkeypatch):
        profile = _profile(international_student=True)
        default = self._serve(monkeypatch, profile)
        listed = {row["opportunity_id"]: row["bucket"] for row in default["results"]}
        assert not any(ident.startswith("us-") for ident in listed)
        assert default["view_counts"]["citizens_only"] == 2

        shown = self._serve(monkeypatch, profile, intl="no")
        rows = {row["opportunity_id"]: row for row in shown["results"]}
        assert set(rows) == {*listed, "us-strong", "us-strong-2"}
        assert shown["view_counts"]["all"] == default["view_counts"]["all"] + 2
        assert shown["view_counts"]["high_priority"] == default["view_counts"]["high_priority"]
        for ident in ("us-strong", "us-strong-2"):
            assert rows[ident]["bucket"] in ("good_match", "reach")
            assert rows[ident]["opportunity"]["eligibility"]["citizenship_required"] is True
        # The student's own list keeps its order and its labels.
        assert [ident for ident in rows if ident in listed] == list(listed)
        assert {ident: rows[ident]["bucket"] for ident in listed} == listed

    def test_they_are_ranked_by_the_words_the_model_read_as_well(self, snapshot_env, monkeypatch):
        ranked_by, ranked_on = [], set()
        plain = m_module._rank_citizens_only

        def recording(profile, *rest):
            ranked_by.append(profile.get("added_topics"))
            ranked_on.add(threading.current_thread().name.rsplit("_", 1)[0])
            return plain(profile, *rest)

        monkeypatch.setattr(m_module, "_rank_citizens_only", recording)
        profile = _profile(international_student=True)
        for llm in (False, True):
            shown = self._serve(monkeypatch, profile, llm=llm, intl="no")
            assert {"us-strong", "us-strong-2"} <= {row["opportunity_id"] for row in shown["results"]}
        assert ranked_by == [None, ["statistical learning"]]
        # In the ranking's own job. A thread of the shared pool would wait there
        # for the ranking in hand, and a few such students would stop every
        # other request that needs a thread.
        assert ranked_on == {m_module._match_executor._thread_name_prefix}

    def test_an_explorer_still_gets_the_areas_in_turn(self, snapshot_env, monkeypatch):
        profile = _profile(international_student=True, exploring=True)
        calls = []
        plain = m_module._diversify_explore
        monkeypatch.setattr(
            m_module, "_diversify_explore", lambda results, records, **kw: calls.append(set(records)) or plain(results, records, **kw),
        )
        default = {row["opportunity_id"] for row in self._serve(monkeypatch, profile)["results"]}
        calls.clear()
        shown = {row["opportunity_id"] for row in self._serve(monkeypatch, profile, intl="no")["results"]}
        assert shown == {*default, "us-strong", "us-strong-2"}
        assert calls and all({"us-strong", "us-strong-2"} <= records for records in calls)

    def test_the_list_with_them_in_it_is_made_once_and_off_the_event_loop(self, snapshot_env, monkeypatch):
        """Over every school it takes seconds, and nobody else is answered
        while the event loop sorts."""
        made, plain = [], m_module._with_citizens_only

        def recording(own, added, *rest):
            with pytest.raises(RuntimeError):
                asyncio.get_running_loop()
            made.append((len(own), len(added)))
            return plain(own, added, *rest)

        monkeypatch.setattr(m_module, "_with_citizens_only", recording)
        profile = _profile(international_student=True)
        listed = self._serve(monkeypatch, profile, intl="no")
        for view in ({"intl": "no", "sort_by": "newest"}, {"intl": "no", "tab": "reach"}, {}):
            assert client.post("/api/matches/view", json=TestServerMatchView._request(profile, **view)).status_code == 200
        assert made == [(listed["view_counts"]["all"] - 2, 2)]

    def test_a_star_orders_the_starred_rows_alone(self, snapshot_env, monkeypatch):
        profile = _profile(international_student=True)
        other = self._serve(monkeypatch, profile)["results"][0]["opportunity_id"]
        made, plain = [], m_module._with_citizens_only
        monkeypatch.setattr(
            m_module, "_with_citizens_only", lambda own, added, *rest: made.append((len(own), len(added))) or plain(own, added, *rest),
        )
        self._serve(monkeypatch, profile, tab="starred", favorite_ids=["us-strong", other])
        assert made == [(1, 1)]

    def test_the_rows_page_through_a_cursor(self, snapshot_env, monkeypatch):
        profile = _profile(international_student=True)
        everything = self._serve(monkeypatch, profile, intl="no")
        request = {**TestServerMatchView._request(profile, intl="no"), "page_size": 3}
        seen, cursor = [], None
        while True:
            page = client.post("/api/matches/view", json={**request, "cursor": cursor}).json()
            seen += [row["opportunity_id"] for row in page["results"]]
            cursor = page["next_cursor"]
            if not cursor:
                break
        assert seen == [row["opportunity_id"] for row in everything["results"]]

    def test_the_count_follows_the_other_filters(self, snapshot_env, monkeypatch):
        profile = _profile(international_student=True)
        assert self._serve(monkeypatch, profile, search_query="us-strong-2")["view_counts"]["citizens_only"] == 1
        assert self._serve(monkeypatch, profile, opportunity_type="internship")["view_counts"]["citizens_only"] == 0
        assert self._serve(monkeypatch, profile, tab="high_priority")["view_counts"]["citizens_only"] == 2

    def test_a_starred_row_stays_in_the_starred_tab_when_the_set_is_hidden(self, snapshot_env, monkeypatch):
        """A star is the student's own. Hiding the set emptied the Starred tab
        of a program they had just starred there."""
        profile = _profile(international_student=True)
        plain = self._serve(monkeypatch, profile)
        other = plain["results"][0]["opportunity_id"]
        favorites = {"favorite_ids": ["us-strong", other]}
        starred = self._serve(monkeypatch, profile, tab="starred", **favorites)
        assert {row["opportunity_id"] for row in starred["results"]} == {"us-strong", other}
        assert starred["filtered_total"] == starred["view_counts"]["starred"] == 2
        assert next(row for row in starred["results"] if row["opportunity_id"] == "us-strong")["bucket"] != "high_priority"

        everything = self._serve(monkeypatch, profile, **favorites)
        assert everything["view_counts"] == {**plain["view_counts"], "starred": 2}
        assert "us-strong" not in {row["opportunity_id"] for row in everything["results"]}
        # The other filters still hold.
        assert self._serve(monkeypatch, profile, tab="starred", intl="yes", **favorites)["view_counts"]["starred"] <= 1
        assert self._serve(monkeypatch, profile, search_query="us-strong-2", **favorites)["view_counts"]["starred"] == 0

    def test_a_student_who_is_not_international_gets_no_count_and_no_change(self, snapshot_env, monkeypatch):
        default = self._serve(monkeypatch, _profile())
        assert "citizens_only" not in default["view_counts"]
        assert "us-strong" in {row["opportunity_id"] for row in default["results"]}
        shown = self._serve(monkeypatch, _profile(), intl="no")
        assert [row["opportunity_id"] for row in shown["results"]] == [
            row["opportunity_id"] for row in default["results"]
        ]


class TestServerMatchView:
    @staticmethod
    def _request(profile, **view_overrides):
        view = {
            "tab": "all",
            "search_query": "",
            "paid": "",
            "intl": "",
            "source": "",
            "on_campus": "",
            "deadline": "",
            "min_score": 0,
            "scope": "",
            "sort_by": "score",
            "show_dismissed": False,
            "favorite_ids": [],
            "dismissed_ids": [],
            "today": date.today().isoformat(),
        }
        view.update(view_overrides)
        return {"profile": profile, "view": view, "page_size": 4}

    def test_the_refine_flag_reaches_the_route_the_results_page_calls(
        self, snapshot_env, monkeypatch
    ):
        """?llm=true must actually run the refine pass here.

        This route passed a hardcoded False to the snapshot resolver, so the
        AI toggle changed the client's cache key and the header copy while the
        list stayed deterministic — an accepted, flag-open feature that no
        student could reach. Assert the pass runs, not merely that the
        parameter parses.
        """
        from backend.routes import matches as matches_mod

        seen: list[bool] = []
        original = matches_mod._get_or_compute_snapshot

        async def _record(profile_dict, llm, *rest):
            seen.append(llm)
            return await original(profile_dict, llm, *rest)

        monkeypatch.setattr(matches_mod, "_get_or_compute_snapshot", _record)

        request = self._request(_profile())
        assert client.post("/api/matches/view?llm=true", json=request).status_code == 200
        assert client.post("/api/matches/view?llm=false", json=request).status_code == 200
        assert client.post("/api/matches/view", json=request).status_code == 200
        assert seen == [True, False, False]

    def test_the_response_reports_the_mode_it_got_not_the_one_asked_for(
        self, snapshot_env, monkeypatch
    ):
        """?llm=true is a request; ai_refined is what happened.

        Every degrade — provider unconfigured, budget exhausted, an unusable
        batch — leaves a complete rule ranking behind, so the results cannot
        be told apart from a refined set by looking at them. Without an
        attestation the client badge has nothing to read but the request flag,
        and claims a paid pass that never ran.
        """
        request = self._request(_profile())

        def served(llm, topics, order):
            monkeypatch.setattr(match_ai, "interest_topics", lambda *_args: topics)
            monkeypatch.setattr(match_ai, "order_professors", lambda *_args: order)
            m_module._match_snapshots.clear()
            response = client.post(f"/api/matches/view?llm={llm}", json=request)
            assert response.status_code == 200
            return response.json()["ai_refined"], response.json()["interest_topics"]

        assert served("true", (), ()) == (False, [])
        assert served("true", (), ("opp-04",)) == (True, [])
        assert served("true", ("robot learning",), ()) == (True, ["robot learning"])
        assert served("false", ("robot learning",), ("opp-04",)) == (False, [])

    def test_unfiltered_cursor_walk_equals_canonical_visible_universe(
        self, snapshot_env
    ):
        profile = _profile()
        expected = [
            result.opportunity_id
            for result in ranker.rank_all(profile, snapshot_env["corpus"])
            if result.bucket != "low_fit"
        ]
        request = self._request(profile)
        seen: list[str] = []
        response_pages = []
        while True:
            response = client.post("/api/matches/view", json=request)
            assert response.status_code == 200
            page = response.json()
            response_pages.append(page)
            seen.extend(result["opportunity_id"] for result in page["results"])
            if not page["has_more"]:
                break
            request["cursor"] = page["next_cursor"]

        assert seen == expected
        assert len(seen) == len(set(seen))
        first = response_pages[0]
        assert first["filtered_total"] == len(expected)
        assert first["view_counts"]["all"] == len(expected)
        # Stage 1: the wire version is deliberately unchanged so a still-running
        # old frontend keeps working. The target-truth promise travels as its
        # own marker, present on every page including an empty one.
        assert first["contract_version"] == "match-view-v3-faculty-trust"
        assert all(page["target_truth_contract"] == "target-truth-v2" for page in response_pages)
        assert all(page["result_set_id"] == first["result_set_id"] for page in response_pages)
        assert all(page["view_id"] == first["view_id"] for page in response_pages)

    def test_favorites_dismissals_and_tab_counts_are_complete(self, snapshot_env):
        profile = _profile()
        canonical = [
            result.opportunity_id
            for result in ranker.rank_all(profile, snapshot_env["corpus"])
            if result.bucket != "low_fit"
        ]
        assert len(canonical) >= 4
        favorites = canonical[:4]
        request = self._request(
            profile,
            tab="starred",
            favorite_ids=favorites,
            dismissed_ids=[favorites[0]],
        )
        body = client.post("/api/matches/view", json=request).json()
        assert body["filtered_total"] == 3
        assert body["view_counts"]["starred"] == 3
        assert [result["opportunity_id"] for result in body["results"]] == favorites[1:]
        assert (
            body["view_counts"]["all"]
            == body["view_counts"]["high_priority"]
            + body["view_counts"]["good_match"]
            + body["view_counts"]["reach"]
        )

    def test_repeated_pages_reuse_only_the_current_filtered_snapshot(self, snapshot_env, monkeypatch):
        scans = []
        apply_view = m_module._apply_match_view_rows

        def record_scan(results, rows, view, home_school, **late):
            scans.append(view)
            return apply_view(results, rows, view, home_school, **late)

        monkeypatch.setattr(m_module, "_apply_match_view_rows", record_scan)
        request = self._request(_profile())
        first = client.post("/api/matches/view", json=request).json()
        assert first["next_cursor"]
        again = client.post("/api/matches/view", json=request).json()
        assert again == first
        next_page = client.post(
            "/api/matches/view", json={**request, "cursor": first["next_cursor"], "page_size": 1}
        ).json()
        assert next_page["view_start"] == len(first["results"])
        assert next_page["view_counts"] == first["view_counts"]
        assert len(scans) == 1

        saved = first["results"][0]["opportunity_id"]
        favorites = self._request(_profile(), tab="starred", favorite_ids=[saved])
        starred = client.post("/api/matches/view", json=favorites).json()
        assert [r["opportunity_id"] for r in starred["results"]] == [saved]
        assert starred["field_relevant_count"] <= 1
        empty = client.post("/api/matches/view", json=self._request(_profile(), tab="starred")).json()
        assert empty["filtered_total"] == 0
        assert empty["field_relevant_count"] == 0
        assert len(scans) == 3

        # Rebuilding a ranking cannot reuse a filtered list from the old one.
        m_module._match_snapshots.clear()
        assert client.post("/api/matches/view", json=self._request(_profile(), tab="starred")).json() == empty
        assert len(scans) == 4

    def test_view_cursor_rejects_filter_change(self, snapshot_env):
        profile = _profile()
        request = self._request(profile)
        request["page_size"] = 1
        first = client.post("/api/matches/view", json=request).json()
        assert first["next_cursor"]

        changed = self._request(profile, paid="yes")
        changed["page_size"] = 1
        changed["cursor"] = first["next_cursor"]
        response = client.post("/api/matches/view", json=changed)
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "MATCH_CURSOR_EXPIRED"

    def test_view_cursor_pages_across_workers_that_never_saw_its_snapshot(
        self, snapshot_env, monkeypatch
    ):
        # RN-1 / F1: production answered about half of all Next clicks with
        # 409 MATCH_CURSOR_EXPIRED, because the page-2 request reached the
        # other worker, which had ranked the identical list under its own id.
        profile = _profile()
        expected = [
            result.opportunity_id
            for result in ranker.rank_all(profile, snapshot_env["corpus"])
            if result.bucket != "low_fit"
        ]
        request = self._request(profile)
        workers = ({}, {})
        pages = []
        seen: list[str] = []
        for turn in range(len(expected)):
            _serve_from(monkeypatch, workers[turn % 2])
            response = client.post("/api/matches/view", json=request)
            assert response.status_code == 200, response.text
            page = response.json()
            pages.append(page)
            seen.extend(result["opportunity_id"] for result in page["results"])
            if not page["has_more"]:
                break
            request["cursor"] = page["next_cursor"]

        assert len(pages) >= 3, "both workers must serve a cursor page"
        assert seen == expected
        assert len(seen) == len(set(seen))
        assert [page["view_start"] for page in pages] == list(range(0, len(expected), 4))
        assert {page["result_set_id"] for page in pages} == {pages[0]["result_set_id"]}
        assert all(len(worker) == 1 for worker in workers)

    def test_view_cursor_rejects_a_recomputed_snapshot_whose_order_moved(
        self, snapshot_env, monkeypatch
    ):
        request = self._request(_profile())
        first = client.post("/api/matches/view", json=request).json()
        assert first["next_cursor"]

        _promote_last_result(monkeypatch)
        _serve_from(monkeypatch, {})
        request["cursor"] = first["next_cursor"]
        response = client.post("/api/matches/view", json=request)
        assert response.status_code == 409
        assert response.json()["detail"]["code"] == "MATCH_CURSOR_EXPIRED"

    def test_view_cursor_pages_across_workers_whose_rows_differ_only_in_wording(
        self, snapshot_env, monkeypatch
    ):
        """The id names what a page is cut from, not every sentence on it.

        Whole rows used to be hashed, so any wording one worker produced and
        its sibling did not (a next step, a gap line, a refine reason) split
        the id and refused the cursor, although no view selects or orders by
        that text. It also cost about a second per cross-school snapshot.
        """
        rank = m_module.rank_visible_universe
        wording = {"line": "Email the lab"}

        def worded(*args, **kwargs):
            universe = rank(*args, **kwargs)
            for result in universe.visible:
                result.next_steps = [*result.next_steps, wording["line"]]
                result.reasons_gap = [*result.reasons_gap, wording["line"]]
            return universe

        monkeypatch.setattr(m_module, "rank_visible_universe", worded)
        request = self._request(_profile())
        workers = ({}, {})

        _serve_from(monkeypatch, workers[0])
        page_one = client.post("/api/matches/view", json=request).json()

        wording["line"] = "Write to the lab"
        _serve_from(monkeypatch, workers[1])
        response = client.post(
            "/api/matches/view", json={**request, "cursor": page_one["next_cursor"]}
        )
        assert response.status_code == 200, response.text
        assert response.json()["result_set_id"] == page_one["result_set_id"]
        assert response.json()["results"][0]["next_steps"][-1] == "Write to the lab"

    def test_view_cursor_minted_in_one_process_pages_in_another(
        self, snapshot_env, tmp_path
    ):
        """Two real interpreters with different hash seeds, one corpus.

        The simulated workers above share one interpreter. This one does not:
        process B has never seen process A's snapshot and hashes strings with
        another seed, which is what the second production worker looks like.
        """
        corpus_path = tmp_path / "corpus.json"
        corpus_path.write_text(json.dumps(snapshot_env["corpus"]))
        request = self._request(_profile())

        def run(seed: str, body: dict, pages: int) -> list[dict]:
            request_path = tmp_path / f"request-{seed}.json"
            request_path.write_text(json.dumps(body))
            completed = subprocess.run(
                [
                    sys.executable, "-c", _VIEW_WORKER_PROCESS,
                    str(corpus_path), str(request_path), str(pages),
                ],
                cwd=os.path.join(os.path.dirname(__file__), ".."),
                env={
                    **os.environ,
                    "PYTHONHASHSEED": seed,
                    "OFE_MATCH_SNAPSHOT_TTL": "600",
                },
                capture_output=True,
                text=True,
                timeout=120,
                check=True,
            )
            return json.loads(completed.stdout.strip().splitlines()[-1])

        minted = run("1", request, 2)
        assert [page["status"] for page in minted] == [200, 200]
        followed = run("2", {**request, "cursor": minted[0]["body"]["next_cursor"]}, 1)

        assert followed[0]["status"] == 200, followed[0]["body"]
        page_two = followed[0]["body"]
        assert page_two["result_set_id"] == minted[0]["body"]["result_set_id"]
        assert page_two["view_start"] == minted[1]["body"]["view_start"] == 4
        assert [row["opportunity_id"] for row in page_two["results"]] == [
            row["opportunity_id"] for row in minted[1]["body"]["results"]
        ]

    def test_view_cursor_pages_between_workers_that_published_the_data_unequally(
        self, tmp_path
    ):
        """The corpus token names the data, not how often a worker loaded it.

        It read "<publishes>:<mtime>", and each process keeps its own count. A
        worker that had published once more than its sibling (the files
        rewritten with the same bytes, or a reload caught mid-rewrite) named
        the identical list differently and refused every cursor it minted.
        """
        data_dir = tmp_path / "processed"
        data_dir.mkdir()
        (data_dir / "opportunities.json").write_text(json.dumps(_varied_corpus()))
        request = self._request(_profile())

        def run(body: dict, publishes: int) -> dict:
            request_path = tmp_path / f"request-{publishes}.json"
            request_path.write_text(json.dumps(body))
            completed = subprocess.run(
                [
                    sys.executable, "-c", _LOADER_WORKER_PROCESS,
                    str(data_dir), str(request_path), "1", str(publishes),
                ],
                cwd=os.path.join(os.path.dirname(__file__), ".."),
                env={**os.environ, "OFE_MATCH_SNAPSHOT_TTL": "600"},
                capture_output=True,
                text=True,
                timeout=120,
                check=True,
            )
            return json.loads(completed.stdout.strip().splitlines()[-1])

        minted = run(request, publishes=2)
        page_one = minted["pages"][0]
        assert page_one["status"] == 200, page_one["body"]
        assert page_one["body"]["next_cursor"]
        followed = run({**request, "cursor": page_one["body"]["next_cursor"]}, publishes=1)

        assert (minted["publishes"], followed["publishes"]) == (2, 1)
        assert followed["pages"][0]["status"] == 200, followed["pages"][0]["body"]
        page_two = followed["pages"][0]["body"]
        assert page_two["result_set_id"] == page_one["body"]["result_set_id"]
        assert page_two["view_start"] == 4

    def test_view_cursor_pages_across_workers_after_the_day_turns(
        self, snapshot_env, monkeypatch
    ):
        """No worker keeps serving yesterday's ranking once the day turns.

        The ranker reads the calendar: a deadline that has just passed costs a
        record its place. A worker that had ranked a profile before midnight
        kept that list for the rest of its TTL while its sibling ranked the
        same key with today's date, and each refused the other's cursors.
        """
        yesterday, today = date(2026, 9, 30), date(2026, 10, 1)
        calendar = {"today": yesterday}

        class _Calendar(date):
            @classmethod
            def today(cls):
                return calendar["today"]

        monkeypatch.setattr(m_module, "date", _Calendar)
        monkeypatch.setattr(ranker, "date", _Calendar)
        # The truth reads the same calendar: on the real one 09-30 is long
        # gone, the record would be closed on both days, and nothing would move.
        monkeypatch.setattr(evidence_module, "_today", lambda: calendar["today"])
        corpus = sorted(
            [*snapshot_env["corpus"], _opp("due-sep-30", deadline=yesterday.isoformat())],
            key=lambda record: record["id"],
        )
        ranker.register_corpus(corpus)
        monkeypatch.setattr(
            m_module, "load_opportunities_generation", lambda: (corpus, "calendar-fixture")
        )
        monkeypatch.setattr(
            m_module, "load_opportunities_by_id", lambda: {o["id"]: o for o in corpus}
        )
        request = self._request(_profile())
        workers = ({}, {})

        _serve_from(monkeypatch, workers[0])
        ranked_yesterday = client.post("/api/matches/view", json=request).json()

        calendar["today"] = today
        _serve_from(monkeypatch, workers[1])
        page_one = client.post("/api/matches/view", json=request).json()
        assert page_one["result_set_id"] != ranked_yesterday["result_set_id"], (
            "the passed deadline must move this list, or the test proves nothing"
        )

        _serve_from(monkeypatch, workers[0])
        response = client.post(
            "/api/matches/view", json={**request, "cursor": page_one["next_cursor"]}
        )
        assert response.status_code == 200, response.text
        assert response.json()["result_set_id"] == page_one["result_set_id"]
        assert response.json()["view_start"] == 4

    def test_view_cursor_pages_across_workers_either_side_of_a_contact_stamp_expiry(
        self, snapshot_env, monkeypatch
    ):
        """The ranking reads the day, never the moment within it.

        A contact stamp is good for 60 days, and the evidence rank it earns
        breaks score ties and is part of the result-set id. The ranker judged
        the stamp's age at the moment it ranked, so two workers that ranked one
        profile minutes apart on the same day, either side of an expiry, named
        the list differently and refused each other's cursors. The committed
        corpus has 388 UCB stamps expiring on 2026-11-28 between 06:12 and
        07:02 UTC.
        """
        day = date(2026, 11, 28)
        # Noon of the server's own day, so the day before and the day itself
        # fall either side of the expiry whatever zone the server runs in.
        expiry = datetime(2026, 11, 28, 12, 0).astimezone(UTC)
        clock = {"now": expiry - timedelta(days=1)}
        calendar = {"today": day - timedelta(days=1)}

        class _Instant(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock["now"] if tz is not None else clock["now"].replace(tzinfo=None)

        class _Calendar(date):
            @classmethod
            def today(cls):
                return calendar["today"]

        monkeypatch.setattr(contact_visibility, "datetime", _Instant)
        monkeypatch.setattr(m_module, "date", _Calendar)
        monkeypatch.setattr(ranker, "date", _Calendar)
        stamped = _opp(
            "opp-00b",
            contact_email="prof@cs.berkeley.edu",
            metadata={
                "is_active": True,
                "identity_bound": True,
                "email_source": "bound_directory_card",
                "contact_verified_email": "prof@cs.berkeley.edu",
                "contact_source_url": "https://www2.eecs.berkeley.edu/Faculty/Lists/faculty.html",
                "contact_verified_at": (
                    expiry - timedelta(days=contact_visibility.CONTACT_VERIFICATION_TTL_DAYS)
                ).isoformat(),
            },
        )
        corpus = sorted([*snapshot_env["corpus"], stamped], key=lambda record: record["id"])
        ranker.register_corpus(corpus)
        monkeypatch.setattr(
            m_module, "load_opportunities_generation", lambda: (corpus, "stamp-fixture")
        )
        monkeypatch.setattr(
            m_module, "load_opportunities_by_id", lambda: {o["id"]: o for o in corpus}
        )
        request = self._request(_profile(), today=day.isoformat())
        workers = ({}, {})

        _serve_from(monkeypatch, {})
        while_good = client.post("/api/matches/view", json=request).json()
        calendar["today"] = day
        clock["now"] = expiry + timedelta(minutes=2)
        _serve_from(monkeypatch, {})
        expired = client.post("/api/matches/view", json=request).json()
        assert expired["result_set_id"] != while_good["result_set_id"], (
            "the expiry must move this list, or the test proves nothing"
        )

        clock["now"] = expiry - timedelta(minutes=2)
        _serve_from(monkeypatch, workers[0])
        page_one = client.post("/api/matches/view", json=request).json()

        clock["now"] = expiry + timedelta(minutes=2)
        _serve_from(monkeypatch, workers[1])
        page_two = client.post(
            "/api/matches/view", json={**request, "cursor": page_one["next_cursor"]}
        )
        assert page_two.status_code == 200, page_two.text
        assert page_two.json()["result_set_id"] == page_one["result_set_id"]
        assert page_two.json()["view_start"] == 4

        # The worker that ranked before the expiry keeps serving its list.
        _serve_from(monkeypatch, workers[0])
        page_three = client.post(
            "/api/matches/view", json={**request, "cursor": page_two.json()["next_cursor"]}
        )
        assert page_three.status_code == 200, page_three.text
        assert page_three.json()["result_set_id"] == page_one["result_set_id"]
        assert page_three.json()["view_start"] == 8

    def test_search_cursor_neither_repeats_nor_skips_a_row_across_the_servers_midnight(
        self, snapshot_env, monkeypatch
    ):
        """A search reads nothing the result-set id leaves out.

        The id leaves fit-reason wording out, and the search read all of it,
        including "Deadline in 7 days — apply soon", which a record gains at the
        server's midnight (00:00 UTC on Render, evening in the US) with no
        change to its score. A search cursor minted before that midnight kept
        its id after it, and every record entering the window that ranked above
        the cursor's offset shifted the page under it: a row repeated or a row
        skipped.
        """
        today, tomorrow = date(2026, 11, 2), date(2026, 11, 3)
        calendar = {"today": today}

        class _Calendar(date):
            @classmethod
            def today(cls):
                return calendar["today"]

        monkeypatch.setattr(m_module, "date", _Calendar)
        monkeypatch.setattr(ranker, "date", _Calendar)
        opening = [_opp(f"soon-{name}", title=f"ML lab opening soon {name}") for name in "abc"]
        # Ranks above the three (equal score, earlier id) and only enters the
        # 7-day window tomorrow; nothing in its own text says "soon".
        due = _opp("due-in-8-days", deadline=(today + timedelta(days=8)).isoformat())
        corpus = sorted(
            [*snapshot_env["corpus"], *opening, due], key=lambda record: record["id"]
        )
        ranker.register_corpus(corpus)
        monkeypatch.setattr(
            m_module, "load_opportunities_generation", lambda: (corpus, "search-fixture")
        )
        monkeypatch.setattr(
            m_module, "load_opportunities_by_id", lambda: {o["id"]: o for o in corpus}
        )
        profile = m_module._normalized_profile(ProfileRequest(**_profile()))
        assert ranker.rank_opportunity(profile, due).final_score == max(
            ranker.rank_opportunity(profile, record).final_score for record in opening
        ), "the dated record must rank above the three, or the test proves nothing"
        request = self._request(_profile(), search_query="soon", today=today.isoformat())
        request["page_size"] = 1

        _serve_from(monkeypatch, {})
        page = client.post("/api/matches/view", json=request).json()

        calendar["today"] = tomorrow
        rows = [row["opportunity_id"] for row in page["results"]]
        _serve_from(monkeypatch, {})
        while page["has_more"]:
            response = client.post(
                "/api/matches/view", json={**request, "cursor": page["next_cursor"]}
            )
            assert response.status_code == 200, response.text
            page = response.json()
            rows.extend(row["opportunity_id"] for row in page["results"])

        assert rows == ["soon-a", "soon-b", "soon-c"]

    @staticmethod
    def _signals_on(monkeypatch, snapshot_env) -> _Clock:
        """Professor signals released, with one reply that moves opp-12.

        opp-12 ties three others at the top of the fixture list and wins the
        tie only with the reply bonus, so whether a worker's map counts that
        reply decides the order every cursor indexes into.
        """
        released = m_module.feature_enabled
        monkeypatch.setattr(
            m_module,
            "feature_enabled",
            lambda feature: feature == "professor_signals" or released(feature),
        )
        monkeypatch.setenv("SUPABASE_URL", "https://proj.supabase.co")
        monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-key")
        clock = _Clock(_WINDOW_START)
        _install_status_log(monkeypatch, _window_rows("opp-12"), clock)

        profile = m_module._normalized_profile(ProfileRequest(**_profile()))
        record = snapshot_env["by_id"]["opp-12"]
        replied = {"opp-12": {"contacted_n": 3, "replied_n": 1}}
        assert (
            ranker.rank_opportunity(profile, record, responsiveness=replied).final_score
            > ranker.rank_opportunity(profile, record).final_score
        ), "the reply must move opp-12, or these tests prove nothing"
        return clock

    def test_view_cursor_pages_across_workers_that_fetched_signals_at_different_moments(
        self, snapshot_env, monkeypatch
    ):
        """Within one signals window every worker ranks with the same map.

        Each worker caches the map it fetched. Fetched at different moments,
        the two maps differed by whatever had been logged in between, so one
        profile ranked differently per worker and each refused the other's
        cursors.
        """
        clock = self._signals_on(monkeypatch, snapshot_env)
        request = self._request(_profile())
        workers = (_signals_worker(), _signals_worker())

        clock.now = _WINDOW_START + 60
        page_one = _view_as(monkeypatch, workers[0], request).json()

        clock.now = _WINDOW_START + 1800
        response = _view_as(
            monkeypatch, workers[1], {**request, "cursor": page_one["next_cursor"]}
        )
        assert response.status_code == 200, response.text
        assert response.json()["result_set_id"] == page_one["result_set_id"]
        assert response.json()["view_start"] == 4

    def test_view_cursor_pages_across_workers_after_the_signals_window_turns(
        self, snapshot_env, monkeypatch
    ):
        """No worker keeps serving a ranking from the previous signals window.

        Both workers agree on the map within a window. A list stored in the
        last one has to be re-ranked once the window turns, as the sibling
        does, instead of being served for the rest of its TTL.
        """
        clock = self._signals_on(monkeypatch, snapshot_env)
        request = self._request(_profile())
        workers = (_signals_worker(), _signals_worker())

        clock.now = _WINDOW_START + 60
        ranked_before = _view_as(monkeypatch, workers[0], request).json()

        clock.now = _WINDOW_START + resp_mod._CACHE_TTL + 60
        page_one = _view_as(monkeypatch, workers[1], request).json()
        assert page_one["result_set_id"] != ranked_before["result_set_id"], (
            "the reply must move this list, or the test proves nothing"
        )

        response = _view_as(
            monkeypatch, workers[0], {**request, "cursor": page_one["next_cursor"]}
        )
        assert response.status_code == 200, response.text
        assert response.json()["result_set_id"] == page_one["result_set_id"]
        assert response.json()["view_start"] == 4

    def test_paid_filter_and_bucket_counts_match_full_snapshot(self, snapshot_env):
        profile = _profile()
        request = self._request(profile, paid="yes")
        body = client.post("/api/matches/view", json=request).json()
        baseline = [
            result
            for result in ranker.rank_all(profile, snapshot_env["corpus"])
            if result.bucket != "low_fit"
            and snapshot_env["by_id"][result.opportunity_id].get("paid")
            in {"yes", "stipend"}
        ]
        assert body["filtered_total"] == len(baseline)
        assert body["view_counts"]["all"] == len(baseline)
        assert body["view_counts"]["high_priority"] == sum(
            result.bucket == "high_priority" for result in baseline
        )

    def test_view_predicates_match_browser_rounding_alias_and_facets(self):
        from backend.schemas import MatchViewState
        from src.matcher.ranker import MatchResult

        results = [
            MatchResult(
                opportunity_id="ml-stipend",
                eligibility_score=80,
                readiness_score=80,
                upside_score=80,
                final_score=79.5,
                bucket="good_match",
                reasons_fit=["Machine learning fit"],
                reasons_gap=[],
                next_steps=[],
            ),
            MatchResult(
                opportunity_id="history",
                eligibility_score=80,
                readiness_score=80,
                upside_score=80,
                final_score=79.4,
                bucket="good_match",
                reasons_fit=["Archive fit"],
                reasons_gap=[],
                next_steps=[],
            ),
        ]
        opportunities = {
            "ml-stipend": _opp(
                "ml-stipend",
                title="Machine Learning Lab",
                paid="stipend",
                source="source-a",
                deadline="2026-08-01",
            ),
            "history": _opp(
                "history",
                title="Medieval Archive",
                paid="yes",
                source="source-b",
                deadline="2026-08-20",
            ),
        }
        view = MatchViewState(
            tab="all",
            search_query="ml",
            paid="yes",
            min_score=80,
            deadline="7",
            today="2026-07-31",
        )
        filtered, counts, facets, scope_available, _deadlines = (
            m_module._apply_match_view(
                results,
                opportunities,
                view,
                "uiuc",
            )
        )
        assert [result.opportunity_id for result in filtered] == ["ml-stipend"]
        assert counts["all"] == 1
        # Facets describe the complete canonical universe, not the filtered row.
        assert facets == [
            {"source": "source-a", "count": 1},
            {"source": "source-b", "count": 1},
        ]
        assert scope_available is True

    def test_search_does_not_read_the_reasons_that_state_the_servers_calendar(self):
        """The countdown and the season line describe the server's day, not the record.

        Their wording turns at the server's midnight while everything the
        result-set id names stays put, so a search that read them could move
        under a cursor the id still vouched for. Every other fit reason is the
        same on every day for one profile and one record.
        """
        from backend.schemas import MatchViewState
        from src.matcher.ranker import MatchResult

        def row(ident: str, reasons: list[str]) -> MatchResult:
            return MatchResult(
                opportunity_id=ident,
                eligibility_score=80,
                readiness_score=80,
                upside_score=80,
                final_score=80.0,
                bucket="good_match",
                reasons_fit=reasons,
                reasons_gap=[],
                next_steps=[],
            )

        results = [
            row("due", [
                "Deadline in 3 days — apply soon",
                "Your interest in robotics matches this lab",
            ]),
            row("season", [
                "Summer research — in season; applications are typically active now",
            ]),
        ]
        opportunities = {ident: _opp(ident, title="Lab") for ident in ("due", "season")}

        def search(query: str) -> list[str]:
            view = MatchViewState(search_query=query, today="2026-11-02")
            filtered, *_rest = m_module._apply_match_view(results, opportunities, view, "uiuc")
            return [result.opportunity_id for result in filtered]

        assert search("apply soon") == []
        assert search("in season") == []
        assert search("robotics") == ["due"]

    def test_search_cannot_find_a_record_by_a_contact_its_card_redacts(
        self, snapshot_env, monkeypatch
    ):
        """The fit reasons the search reads quote the keywords and the lab name.

        The card serves those fields, and the reasons built from them, as
        "[email redacted]", so the search must read no more, or it finds and
        counts the record by the detail its card withholds.
        """
        corpus = [dict(record) for record in snapshot_env["corpus"]]
        corpus[0]["keywords"] = [
            "machine learning",
            "robot learning (contact zqxlab.jane@example.edu)",
            "robotics",
        ]
        corpus[1]["lab_or_program"] = "Write zqxpi.bob@example.edu Lab"
        ranker.register_corpus(corpus)
        monkeypatch.setattr(
            m_module, "load_opportunities_generation", lambda: (corpus, "contact-fixture")
        )
        monkeypatch.setattr(
            m_module, "load_opportunities_by_id", lambda: {o["id"]: o for o in corpus}
        )
        profile = _profile()

        def view(query: str) -> dict:
            request = {**self._request(profile, search_query=query), "page_size": 20}
            response = client.post("/api/matches/view", json=request)
            assert response.status_code == 200, response.text
            return response.json()

        everything = view("")
        visible = [
            result.opportunity_id
            for result in ranker.rank_all(profile, corpus)
            if result.bucket != "low_fit"
        ]
        assert {"opp-00", "opp-01"} <= set(visible)
        assert everything["filtered_total"] == everything["view_counts"]["all"] == len(visible)
        assert {row["opportunity_id"] for row in everything["results"]} == set(visible)

        for hidden in ("zqxlab", "zqxpi", "jane@example", "bob@example.edu"):
            found = view(hidden)
            assert found["results"] == [], hidden
            assert found["filtered_total"] == 0
            assert not any(found["view_counts"].values())
            # Facets describe the universe behind the search, not the search.
            assert found["source_facets"] == everything["source_facets"]
            assert found["deadline_facets"] == everything["deadline_facets"]
        # What the record states in the open still finds it.
        assert [row["opportunity_id"] for row in view("robotics")["results"]] == ["opp-00"]

    def test_rolling_deadline_excludes_unconfirmed_faculty_contacts(self):
        """A legacy faculty stamp cannot turn a directory profile into an opening."""
        from backend.schemas import MatchViewState
        from src.matcher.ranker import MatchResult

        results = [
            MatchResult(
                opportunity_id="rolling-program", eligibility_score=80,
                readiness_score=80, upside_score=80, final_score=79.5,
                bucket="good_match", reasons_fit=[], reasons_gap=[], next_steps=[],
            ),
            MatchResult(
                opportunity_id="faculty-contact", eligibility_score=80,
                readiness_score=80, upside_score=80, final_score=79.4,
                bucket="good_match", reasons_fit=[], reasons_gap=[], next_steps=[],
            ),
            MatchResult(
                opportunity_id="dated-program", eligibility_score=80,
                readiness_score=80, upside_score=80, final_score=79.3,
                bucket="good_match", reasons_fit=[], reasons_gap=[], next_steps=[],
            ),
        ]
        opportunities = {
            "rolling-program": {
                **_opp("rolling-program"), "is_rolling": True, "deadline": None,
            },
            # Old shards stamped every faculty profile rolling. Source type +
            # unreviewed metadata must fail closed even before loader cleanup.
            "faculty-contact": {
                **_opp("faculty-contact"),
                "source_type": "faculty_research",
                "is_rolling": True,
                "deadline": None,
                "metadata": {"manually_reviewed": False},
            },
            # A real closing date, and explicitly not rolling.
            "dated-program": {
                **_opp("dated-program"), "is_rolling": False, "deadline": "2026-08-01",
            },
        }
        view = MatchViewState(tab="all", deadline="rolling", today="2026-07-31")

        filtered, _counts, _facets, _scope, _deadlines = m_module._apply_match_view(
            results, opportunities, view, "uiuc",
        )
        assert [r.opportunity_id for r in filtered] == ["rolling-program"]

    def test_poisoned_faculty_never_satisfies_opening_facets_or_date_sort(self):
        from backend.schemas import MatchViewState
        from src.matcher.ranker import MatchResult

        faculty = MatchResult(
            opportunity_id="faculty-poison",
            eligibility_score=80,
            readiness_score=80,
            upside_score=80,
            final_score=90,
            bucket="high_priority",
            reasons_fit=[],
            reasons_gap=[],
            next_steps=[],
        )
        listing = MatchResult(
            opportunity_id="real-listing",
            eligibility_score=80,
            readiness_score=80,
            upside_score=80,
            final_score=80,
            bucket="good_match",
            reasons_fit=[],
            reasons_gap=[],
            next_steps=[],
        )
        opportunities = {
            "faculty-poison": {
                **_opp("faculty-poison"),
                "source_type": "faculty_research",
                "paid": "yes",
                "on_campus": True,
                "deadline": "2026-08-01",
                "posted_date": "2099-01-01",
                "is_rolling": True,
                "eligibility": {"international_friendly": "yes"},
            },
            "real-listing": {
                **_opp("real-listing"),
                "source_type": "campus_program",
                "deadline": "2026-08-05",
                "posted_date": "2026-07-01",
            },
        }

        for view in (
            MatchViewState(tab="all", paid="yes", today="2026-07-31"),
            MatchViewState(tab="all", intl="yes", today="2026-07-31"),
            MatchViewState(tab="all", on_campus="yes", today="2026-07-31"),
            MatchViewState(tab="all", on_campus="no", today="2026-07-31"),
            MatchViewState(tab="all", deadline="7", today="2026-07-31"),
            MatchViewState(tab="all", deadline="rolling", today="2026-07-31"),
        ):
            filtered, *_ = m_module._apply_match_view(
                [faculty], opportunities, view, "uiuc",
            )
            assert filtered == []

        unfiltered, *_rest, deadline_facets = m_module._apply_match_view(
            [faculty],
            opportunities,
            MatchViewState(tab="all", today="2026-07-31"),
            "uiuc",
        )
        assert [result.opportunity_id for result in unfiltered] == ["faculty-poison"]
        assert deadline_facets == {"7": 0, "14": 0, "30": 0, "passed": 0}

        deadline_sorted, *_ = m_module._apply_match_view(
            [faculty, listing],
            opportunities,
            MatchViewState(tab="all", sort_by="deadline", today="2026-07-31"),
            "uiuc",
        )
        newest_sorted, *_ = m_module._apply_match_view(
            [faculty, listing],
            opportunities,
            MatchViewState(tab="all", sort_by="newest", today="2026-07-31"),
            "uiuc",
        )
        assert [result.opportunity_id for result in deadline_sorted] == [
            "real-listing",
            "faculty-poison",
        ]
        assert [result.opportunity_id for result in newest_sorted] == [
            "real-listing",
            "faculty-poison",
        ]

    def test_unknown_campus_is_neither_yes_nor_no(self):
        from backend.schemas import MatchViewState
        from src.matcher.ranker import MatchResult

        results = [
            MatchResult(
                opportunity_id=ident,
                eligibility_score=80,
                readiness_score=80,
                upside_score=80,
                final_score=80 - index,
                bucket="good_match",
                reasons_fit=[],
                reasons_gap=[],
                next_steps=[],
            )
            for index, ident in enumerate(("campus-yes", "campus-no", "campus-unknown"))
        ]
        opportunities = {
            "campus-yes": {**_opp("campus-yes"), "on_campus": True},
            "campus-no": {**_opp("campus-no"), "on_campus": False},
            "campus-unknown": {**_opp("campus-unknown"), "on_campus": None},
        }

        def selected(value: str) -> list[str]:
            view = MatchViewState(tab="all", on_campus=value, today="2026-07-31")
            filtered, *_ = m_module._apply_match_view(results, opportunities, view, "uiuc")
            return [result.opportunity_id for result in filtered]

        assert selected("yes") == ["campus-yes"]
        assert selected("no") == ["campus-no"]

    def test_deadline_facets_count_what_each_chip_would_return(self):
        """The rail renders on these counts, so they must match the predicate.

        A chip that is shown because the count says 1 and then returns 0 is the
        same defect one layer along. Both sides are computed from
        `_calendar_days_until` against the caller's `today`.
        """
        from backend.schemas import MatchViewState
        from src.matcher.ranker import MatchResult

        def _result(opportunity_id: str, score: float) -> MatchResult:
            return MatchResult(
                opportunity_id=opportunity_id, eligibility_score=80,
                readiness_score=80, upside_score=80, final_score=score,
                bucket="good_match", reasons_fit=[], reasons_gap=[], next_steps=[],
            )

        results = [_result("closes-in-3", 80.0), _result("closes-in-20", 79.0),
                   _result("already-closed", 78.0), _result("no-date", 77.0)]
        opportunities = {
            "closes-in-3": {**_opp("closes-in-3"), "deadline": "2026-08-03"},
            "closes-in-20": {**_opp("closes-in-20"), "deadline": "2026-08-20"},
            "already-closed": {**_opp("already-closed"), "deadline": "2026-07-01"},
            "no-date": {**_opp("no-date"), "deadline": None},
        }
        view = MatchViewState(tab="all", today="2026-07-31")

        _f, _c, _s, _sc, deadlines = m_module._apply_match_view(
            results, opportunities, view, "uiuc",
        )
        assert deadlines == {"7": 1, "14": 1, "30": 2, "passed": 1}

        for window, expected in (("7", 1), ("14", 1), ("30", 2), ("passed", 1)):
            chosen = MatchViewState(tab="all", deadline=window, today="2026-07-31")
            rows, _c2, _f2, _s2, _d2 = m_module._apply_match_view(
                results, opportunities, chosen, "uiuc",
            )
            assert len(rows) == expected, window


class TestUnknownPolicy:
    """null / missing key / empty string / unknown enum must produce identical
    conclusions, and unknowns are traced, never silently converted."""

    def test_missing_year_forms_are_identical_and_neutral(self):
        opp = _opp("year-test")
        r_empty = ranker.rank_opportunity(_profile(year=""), opp)
        p_missing = _profile()
        del p_missing["year"]
        r_missing = ranker.rank_opportunity(p_missing, opp)
        r_unknown = ranker.rank_opportunity(_profile(year="unknown"), opp)
        assert r_empty.final_score == r_missing.final_score == r_unknown.final_score
        assert r_empty.eligibility_score == r_missing.eligibility_score
        for r in (r_empty, r_missing, r_unknown):
            assert "profile.year" in r.unknowns
            assert any("class year" in g.lower() for g in r.reasons_gap)
        # Neutral, not near-ineligible: a known-fit year scores higher but the
        # unknown-year profile is NOT floored to the old year_score=0 regime.
        r_known = ranker.rank_opportunity(_profile(), opp)
        assert r_known.final_score >= r_empty.final_score
        assert ranker._year_match_score("", ["freshman", "sophomore"]) == 40.0

    def test_paid_null_missing_unknown_enum_identical(self):
        base = _profile()
        scores = []
        for paid in (None, "unknown", "weird-enum"):
            o = _opp("paid-test", paid=paid)
            scores.append(ranker.rank_opportunity(base, o).final_score)
        o_missing = _opp("paid-test")
        del o_missing["paid"]
        scores.append(ranker.rank_opportunity(base, o_missing).final_score)
        assert len(set(scores)) == 1, f"paid unknown-forms diverged: {scores}"
        r = ranker.rank_opportunity(base, _opp("paid-test", paid=None))
        assert "opportunity.paid" in r.unknowns

    def test_unknown_intl_not_silently_omitted(self, snapshot_env):
        profile = _profile(international_student=True)
        listing = client.post("/api/matches", json=profile).json()
        unknown_intl_ids = {
            o["id"] for o in snapshot_env["corpus"]
            if o["eligibility"].get("international_friendly") == "unknown"
        }
        served = {r["opportunity_id"] for r in listing["results"]}
        assert unknown_intl_ids & served, (
            "verify-don't-rule-out: unknown-intl records must stay visible"
        )
        for r in listing["results"]:
            if r["opportunity_id"] in unknown_intl_ids:
                assert "opportunity.international_friendly" in r["unknowns"]

    def test_min_gpa_surfaces_as_unknown_and_never_scores(self):
        base = _profile()
        with_gpa = ranker.rank_opportunity(
            base, _opp("gpa-test", eligibility={
                "preferred_year": ["sophomore"], "majors": ["CS"],
                "skills_required": ["Python"], "international_friendly": "yes",
                "min_gpa": 3.7,
            })
        )
        without_gpa = ranker.rank_opportunity(
            base, _opp("gpa-test", eligibility={
                "preferred_year": ["sophomore"], "majors": ["CS"],
                "skills_required": ["Python"], "international_friendly": "yes",
            })
        )
        assert with_gpa.final_score == without_gpa.final_score
        assert "profile.gpa" in with_gpa.unknowns
        assert "profile.gpa" not in without_gpa.unknowns

    def test_open_majors_never_emits_empty_prefers_gap(self):
        r = ranker.rank_opportunity(
            _profile(major="History"),
            _opp("open-majors", eligibility={
                "preferred_year": ["sophomore"], "majors": [],
                "skills_required": [], "international_friendly": "yes",
            }),
        )
        assert not any(g.startswith("Prefers") for g in r.reasons_gap)
        assert "opportunity.majors" in r.unknowns

    def test_null_subobjects_survive_ranking(self):
        o = _opp("null-subs")
        o["eligibility"] = None
        o["application"] = None
        o["metadata"] = None
        r = ranker.rank_opportunity(_profile(), o)
        assert 0.0 <= r.final_score <= 100.0
        results = ranker.rank_all(_profile(), [o, _opp("normal")])
        assert {x.opportunity_id for x in results} >= {"null-subs", "normal"}

    def test_hard_exclusion_shared_codes(self):
        ctx = ranker._filter_context(_profile(international_student=True))
        assert ranker.hard_exclusion(
            _opp("x", metadata={"is_active": False}), ctx) == "inactive"
        assert ranker.hard_exclusion(
            _opp("x", school="ucb", audience="campus"), ctx) == "other_school_campus"
        restricted = _opp("x")
        restricted["eligibility"]["international_friendly"] = "no"
        assert ranker.hard_exclusion(restricted, ctx) == "citizenship_restricted"
        assert ranker.hard_exclusion(_opp("x"), ctx) is None


class TestResultSetId:
    """The id names the ranked rows a page is cut from, and only those."""

    @staticmethod
    def _rows():
        return [
            ranker.MatchResult(
                opportunity_id=f"rs-{index}",
                eligibility_score=70.0,
                readiness_score=60.0,
                upside_score=50.0,
                final_score=90.0 - index,
                bucket="good_match",
                reasons_fit=["fit"],
                reasons_gap=["gap"],
                next_steps=["step"],
                field_relevant=True,
                evidence_rank=1,
            )
            for index in range(3)
        ]

    @staticmethod
    def _id(rows, key="key", refined=False, buckets=None, field_relevant_count=3):
        return m_module._result_set_id(
            key,
            rows,
            buckets or {"high_priority": 0, "good_match": 3, "reach": 0, "low_fit": 2},
            field_relevant_count,
            refined=refined,
        )

    @pytest.mark.parametrize(
        "move",
        [
            lambda rows: rows.reverse(),
            lambda rows: rows.pop(),
            lambda rows: setattr(rows[1], "opportunity_id", "rs-other"),
            lambda rows: setattr(rows[1], "final_score", 88.9),
            lambda rows: setattr(rows[1], "bucket", "reach"),
            lambda rows: setattr(rows[1], "evidence_rank", 2),
            lambda rows: setattr(rows[1], "field_relevant", False),
        ],
        ids=["order", "membership", "id", "score", "bucket", "tie_break", "field"],
    )
    def test_every_row_field_a_view_cuts_by_moves_the_id(self, move):
        rows = self._rows()
        move(rows)
        assert self._id(rows) != self._id(self._rows())

    def test_the_key_and_the_counts_move_the_id(self):
        base = self._id(self._rows())
        assert self._id(self._rows(), key="other") != base
        assert self._id(self._rows(), refined=True) != base
        assert self._id(self._rows(), field_relevant_count=2) != base
        assert self._id(
            self._rows(),
            buckets={"high_priority": 0, "good_match": 3, "reach": 0, "low_fit": 3},
        ) != base

    def test_an_id_cannot_pass_for_two_rows(self):
        two = self._rows()[:2]
        # One row whose id spells out the first row and the start of the
        # second, and whose own fields finish the second: written unquoted,
        # the two lists would encode to the same bytes.
        one = self._rows()[1:2]
        one[0].opportunity_id = "rs-0 90.0 good_match 1 1\nrs-1"
        assert self._id(one) != self._id(two)


class TestCorpusDedup:
    @pytest.fixture
    def _reset_loader(self):
        from src.matcher import embeddings

        saved = (
            data_loader._opp_cache,
            data_loader._opp_cache_by_id,
            data_loader._opp_cache_mtime,
            data_loader._opp_cache_generation,
            data_loader._tfidf_fitted_mtime,
            embeddings._tfidf_vectorizer,
            embeddings._tfidf_fitted,
            ranker._corpus_ref,
            ranker._corpus_rows,
            ranker._static_cache,
            ranker._sim_matrix,
            dict(ranker._kw_word_res),
        )
        data_loader._opp_cache = []
        data_loader._opp_cache_by_id = {}
        data_loader._opp_cache_mtime = 0
        yield
        (
            data_loader._opp_cache,
            data_loader._opp_cache_by_id,
            data_loader._opp_cache_mtime,
            data_loader._opp_cache_generation,
            data_loader._tfidf_fitted_mtime,
            embeddings._tfidf_vectorizer,
            embeddings._tfidf_fitted,
            ranker._corpus_ref,
            ranker._corpus_rows,
            ranker._static_cache,
            ranker._sim_matrix,
            old_keyword_res,
        ) = saved
        ranker._kw_word_res.clear()
        ranker._kw_word_res.update(old_keyword_res)

    def test_duplicate_id_across_shards_loads_once(self, tmp_path, monkeypatch, _reset_loader):
        shards = tmp_path / "shards"
        shards.mkdir()
        a = [_opp("dup-1", title="From shard A"), _opp("uniq-a")]
        b = [_opp("dup-1", title="From shard B"), _opp("uniq-b")]
        (shards / "a.json").write_text(json.dumps(a))
        (shards / "b.json").write_text(json.dumps(b))
        monkeypatch.setattr(data_loader, "DATA_DIR", tmp_path)

        loaded = data_loader.load_opportunities()
        ids = [o["id"] for o in loaded]
        assert len(ids) == len(set(ids)) == 3
        assert ids == sorted(ids), "corpus must be id-sorted for deterministic paging"
        # First occurrence wins, and the by-id map points at the SAME record
        # the list serves — never a second interpretation of the identity.
        by_id = data_loader.load_opportunities_by_id()
        dup = next(o for o in loaded if o["id"] == "dup-1")
        assert by_id["dup-1"] is dup
        assert dup["title"] == "From shard A"

    def test_a_worker_that_published_twice_names_the_data_like_one_that_published_once(
        self, tmp_path, monkeypatch, _reset_loader
    ):
        # The match snapshot key embeds this token, and two API workers have to
        # agree on it before a cursor can page across them. It used to carry
        # the process's own publish count: "2:<mtime>" here, "1:<mtime>" in the
        # sibling that loaded the same file once.
        corpus_file = tmp_path / "opportunities.json"
        corpus_file.write_text(json.dumps([_opp("t-1"), _opp("t-2")]))
        monkeypatch.setattr(data_loader, "DATA_DIR", tmp_path)
        data_loader._opp_cache_generation = 0

        data_loader.load_opportunities()
        stat = corpus_file.stat()
        os.utime(corpus_file, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        twice, twice_token = data_loader.load_opportunities_generation()
        assert data_loader._opp_cache_generation == 2

        # The sibling process, started after the rewrite: same file, one load.
        data_loader._opp_cache = []
        data_loader._opp_cache_by_id = {}
        data_loader._opp_cache_mtime = 0
        data_loader._opp_cache_generation = 0
        data_loader._tfidf_fitted_mtime = -1
        once, once_token = data_loader.load_opportunities_generation()
        assert data_loader._opp_cache_generation == 1

        assert [o["id"] for o in once] == [o["id"] for o in twice]
        assert once_token == twice_token

    def test_corpus_version_tracks_load(self, tmp_path, monkeypatch, _reset_loader):
        shards = tmp_path / "shards"
        shards.mkdir()
        (shards / "a.json").write_text(
            json.dumps([
                _opp("v-1", title="Machine learning laboratory"),
                _opp("v-2", title="Quantum materials laboratory"),
            ])
        )
        monkeypatch.setattr(data_loader, "DATA_DIR", tmp_path)
        data_loader.load_opportunities()
        assert data_loader.corpus_version() != "0.000000"


class TestTheSmallModelsPartInAList:
    """Around one rule ranking: topic phrases before it, the first professors'
    order after it (match_ai). snapshot_env stands in for the model."""

    def _ask(self, llm="true", **profile):
        response = client.post(f"/api/matches?llm={llm}", json=_profile(**profile))
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["total"] == body["high_priority"] + body["good_match"] + body["reach"] == len(body["results"])
        return body

    def test_the_list_is_ranked_by_the_added_topics_and_stored_once(self, snapshot_env, monkeypatch):
        ranked = []
        rank = m_module._compute_rule_snapshot

        def recorded(key, profile, *rest):
            ranked.append((profile["research_interests_text"], profile.get("added_topics")))
            return rank(key, profile, *rest)

        monkeypatch.setattr(m_module, "_compute_rule_snapshot", recorded)
        self._ask()
        assert ranked == [("machine learning", ["statistical learning"])]
        # The rewritten profile's own list is nobody's to ask for again.
        assert len(m_module._match_snapshots) == 1
        # Nor is it the list of a student who typed the same.
        self._ask(llm="false")
        assert ranked[1:] == [("machine learning", None)]

    def test_it_is_not_shown_professors_nobody_scored(self, monkeypatch):
        records = {ident: {"opportunity_type": "research", "keywords": ["optics"]} for ident in ("scored", "bare")}
        snap = SimpleNamespace(
            visible=[
                SimpleNamespace(opportunity_id=ident, opportunity_type="research", unscored=ident == "bare") for ident in records
            ],
            view_rows={ident: SimpleNamespace(record=record) for ident, record in records.items()},
        )
        assert m_module._professors_to_order(snap) == [records["scored"]]

    def test_the_students_own_list_stays_when_the_model_adds_no_topic(self, snapshot_env, monkeypatch):
        monkeypatch.setattr(match_ai, "interest_topics", lambda *_args: ())
        rules = self._ask(llm="false")
        ordered = self._ask()
        assert len(m_module._match_snapshots) == 2
        assert self._ask(llm="false") == rules
        assert {row["opportunity_id"] for row in ordered["results"]} == {row["opportunity_id"] for row in rules["results"]}

    def test_the_placed_professors_lead_with_their_scores_unchanged(self, snapshot_env, monkeypatch):
        monkeypatch.setattr(match_ai, "interest_topics", lambda *_args: ())
        rules = {row["opportunity_id"]: row for row in self._ask(llm="false")["results"]}
        placed = list(rules)[:1:-1][:3]
        monkeypatch.setattr(match_ai, "order_professors", lambda *_args: tuple(placed))
        listed = self._ask()["results"]
        assert [row["opportunity_id"] for row in listed[:3]] == placed
        assert [row["opportunity_id"] for row in listed if row["model_placed"]] == placed
        assert not any(row["model_placed"] for row in rules.values())
        assert {row["opportunity_id"] for row in listed if row["bucket"] == "high_priority"} == set(placed)
        assert all(row["final_score"] == rules[row["opportunity_id"]]["final_score"] for row in listed)
        # The labels moved, so they are counted again.
        assert sum(row["bucket"] == "high_priority" for row in rules.values()) != len(placed)
        assert self._ask()["high_priority"] == len(placed)

    def test_it_is_shown_the_first_research_rows_that_say_what_they_are_about(self, monkeypatch):
        records = {
            "program": {"opportunity_type": "summer_program", "keywords": ["optics"]},
            "silent": {"opportunity_type": "research", "keywords": []},
            "topic": {"opportunity_type": "research", "keywords": ["optics"]},
            "area": {"opportunity_type": "research", "metadata": {"research_areas_raw": "Photonics"}},
        }
        snap = SimpleNamespace(
            visible=[
                SimpleNamespace(opportunity_id=ident, opportunity_type=record["opportunity_type"], unscored=False)
                for ident, record in records.items()
            ],
            view_rows={ident: SimpleNamespace(record=record) for ident, record in records.items()},
        )
        assert m_module._professors_to_order(snap) == [records["topic"], records["area"]]
        monkeypatch.setattr(match_ai, "PROFESSORS_SHOWN", 1)
        assert m_module._professors_to_order(snap) == [records["topic"]]

    def test_a_reach_professor_it_places_takes_a_high_priority_place(self, snapshot_env, monkeypatch):
        monkeypatch.setattr(match_ai, "interest_topics", lambda *_args: ())
        rules = self._ask(seeking_type=["research"])["results"]
        placed = rules[-1]["opportunity_id"]
        assert rules[-1]["bucket"] != "high_priority"
        m_module._match_snapshots.clear()
        monkeypatch.setattr(m_module, "_professors_to_order", lambda snap: [snap.view_rows[placed].record])
        monkeypatch.setattr(match_ai, "order_professors", lambda *_args: (placed,))
        first = self._ask(seeking_type=["research"])["results"][0]
        assert (first["opportunity_id"], first["bucket"], first["final_score"]) == (placed, "high_priority", rules[-1]["final_score"])

    def test_a_list_in_score_order_is_not_reordered(self, snapshot_env, monkeypatch):
        monkeypatch.setattr(m_module, "RESEARCH_ROWS_PER_OTHER", 0)
        self._ask()
        assert snapshot_env["calls"] == {"topics": 1, "order": 0}

    @pytest.mark.parametrize("text, asked", [("not sure yet", 0), ("\u8fd8\u6ca1\u60f3\u597d", 0), ("machine learning", 1)])
    def test_a_list_that_goes_by_the_major_is_not_reordered(self, snapshot_env, monkeypatch, text, asked):
        monkeypatch.setattr(match_ai, "interest_topics", lambda *_args: ())
        listed = self._ask(research_interests_text=text, desired_fields=[])
        assert snapshot_env["calls"]["order"] == asked
        assert listed["ai_refined"] is bool(asked)

    def test_both_jobs_are_told_whose_request_it_is(self, snapshot_env, monkeypatch):
        seen = []
        monkeypatch.setattr(match_ai, "interest_topics", lambda _profile, visitor: seen.append(visitor) or ())
        monkeypatch.setattr(match_ai, "order_professors", lambda _profile, _records, visitor: seen.append(visitor) or ())
        monkeypatch.setattr(main_module, "RATE_LIMIT_DISABLED", False)
        monkeypatch.setattr(main_module, "PROXY_SECRET", "s" * 32)
        main_module._rate_buckets.clear()
        for path, body in (("", _profile()), ("/view", TestServerMatchView._request(_profile()))):
            for headers in ({"cf-connecting-ip": "203.0.113.7"}, {"x-forwarded-for": "203.0.113.7"}):
                m_module._match_snapshots.clear()
                assert client.post(f"/api/matches{path}?llm=true", json=body, headers=headers).status_code == 200
        # An address the caller wrote themselves is no address.
        assert seen == ["203.0.113.7", "203.0.113.7", "", ""] * 2

    def test_with_no_room_to_ask_the_rule_list_is_served(self, snapshot_env, monkeypatch):
        rules = self._ask(llm="false")
        monkeypatch.setattr(m_module, "_refine_capacity", threading.BoundedSemaphore(1))
        m_module._refine_capacity.acquire()
        m_module._match_snapshots.clear()
        asked = self._ask()
        assert asked["ai_refined"] is False
        assert asked["results"] == rules["results"]
        assert snapshot_env["calls"] == {"topics": 0, "order": 0}

    @pytest.mark.parametrize("failure", [TimeoutError(), m_module._match_busy()])
    def test_a_ranking_late_or_without_room_gives_the_rule_list(self, snapshot_env, monkeypatch, failure):
        rules = self._ask(llm="false")

        def refuse(*_args):
            raise failure

        monkeypatch.setattr(m_module, "_compute_refined_snapshot", refuse)
        asked = self._ask()
        assert (asked["ai_refined"], asked["results"]) == (False, rules["results"])

    @pytest.mark.parametrize("path, body", [
        ("?llm=true&limit=5", _profile()),
        ("/view?llm=true", {"profile": _profile(), "view": {"tab": "all", "today": date.today().isoformat()}, "page_size": 5}),
    ])
    @pytest.mark.parametrize("kept", [True, False])
    def test_the_next_page_of_a_rule_list_is_of_that_list(self, snapshot_env, monkeypatch, path, body, kept):
        """The model was busy for page 1 and is free for page 2: a list in its
        order would refuse the cursor and send the student back to the top.
        Eight other students' lists later the store no longer has the list."""
        def page(cursor=None):
            sent = {**body, "cursor": cursor} if "view" in body else body
            query = f"&cursor={cursor}" if cursor and "view" not in body else ""
            response = client.post(f"/api/matches{path}{query}", json=sent)
            assert response.status_code == 200, response.text
            return response.json()

        with monkeypatch.context() as busy:
            busy.setattr(m_module, "_refine_capacity", SimpleNamespace(acquire=lambda **_: False))
            first = page()
        if not kept:
            m_module._match_snapshots.clear()
        second = page(first["next_cursor"])
        assert (first["ai_refined"], second["ai_refined"]) == (False, False)
        assert first["result_set_id"] == second["result_set_id"]
        assert not {r["opportunity_id"] for r in first["results"]} & {r["opportunity_id"] for r in second["results"]}
        assert snapshot_env["calls"] == {"topics": 0, "order": 0}
        # A new visit gets the model's order, and keeps it from page to page.
        again = page()
        assert again["ai_refined"] is True and page(again["next_cursor"])["result_set_id"] == again["result_set_id"]

    def test_a_cursor_of_another_list_asks_the_model_nothing(self, snapshot_env):
        """It is refused, and the model's list stays the one it was."""
        self._ask()
        asked = dict(snapshot_env["calls"])
        cursor = client.post("/api/matches?llm=false&limit=2", json=_profile(research_interests_text="optics")).json()["next_cursor"]
        assert cursor
        assert client.post(f"/api/matches?llm=true&limit=2&cursor={cursor}", json=_profile()).status_code == 409
        assert snapshot_env["calls"] == asked

    def test_it_waits_for_room_to_rank(self, snapshot_env, monkeypatch):
        full = threading.BoundedSemaphore(1)
        full.acquire()
        monkeypatch.setattr(m_module, "_match_capacity", full)
        threading.Timer(0.3, full.release).start()
        assert self._ask()["ai_refined"] is True

    def test_a_model_that_never_answers_gives_the_rule_list(self, snapshot_env, monkeypatch):
        answer = threading.Event()
        monkeypatch.setattr(m_module, "_REFINE_TIMEOUT_SECONDS", 0.05)
        monkeypatch.setattr(match_ai, "interest_topics", lambda *_args: answer.wait(10) and ())
        try:
            assert self._ask()["ai_refined"] is False
        finally:
            answer.set()

    def test_changed_data_is_still_said(self, snapshot_env, monkeypatch):
        def changed(*_args):
            raise m_module._MatchGenerationChanged

        monkeypatch.setattr(m_module, "_compute_refined_snapshot", changed)
        response = client.post("/api/matches?llm=true", json=_profile())
        assert (response.status_code, response.json()["detail"]["code"]) == (409, "MATCH_DATA_CHANGED")

    def test_its_rankings_take_one_place_in_the_queue(self, snapshot_env, monkeypatch):
        room = m_module._match_capacity._value
        finish = threading.Event()
        rank = m_module._compute_rule_snapshot
        monkeypatch.setattr(m_module, "_compute_rule_snapshot", lambda *args: finish.wait(10) and rank(*args))
        with ThreadPoolExecutor(3) as students:
            asked = [students.submit(self._ask, research_interests_text=text) for text in ("robotics", "genomics", "optics")]
            deadline = time.monotonic() + 10
            while snapshot_env["calls"]["topics"] < 3 and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.05)
            taken = room - m_module._match_capacity._value
            finish.set()
            assert all(list_.result(timeout=20)["ai_refined"] for list_ in asked)
        assert taken == 1


class TestAListOverEverySchool:
    """Of the professors at other schools it scores those who have a word of the
    student's on their page or are of the major or a related one. The others
    are the last Reach rows, scored when one is shown."""

    PROFESSORS = {
        # id: (school, department, keywords)
        "home-silent": ("uiuc", "Department of History", []),
        "home-other": ("uiuc", "Department of Music", ["opera"]),
        "far-topic": ("ucb", "Department of Linguistics", ["machine learning"]),
        "far-major": ("ucb", "Department of Computer Science", []),
        "far-related": ("ucb", "Department of Statistics", []),
        "far-silent": ("ucb", "Department of History", []),
        "far-other": ("mit", "Department of Music", ["opera"]),
    }

    @pytest.fixture
    def professors(self, snapshot_env):
        rows = []
        for ident, (school, department, keywords) in self.PROFESSORS.items():
            title = f"Dana {ident.title().replace('-', ' ')}"
            rows.append(_opp(
                ident, source_type="faculty_research", title=title, pi_name=title, school=school, department=department,
                keywords=keywords, description_clean="",
                description_raw=f"Faculty research profile for {title} in {department}. Contact this faculty member to ask "
                "whether undergraduate research opportunities are currently available.",
                eligibility={"majors": [department.removeprefix("Department of ")]}, application={},
            ))
        snapshot_env["corpus"].extend(rows)
        snapshot_env["by_id"].update((row["id"], row) for row in rows)
        ranker.register_corpus(snapshot_env["corpus"])
        return rows

    @staticmethod
    def _student(**overrides):
        return {**_profile(research_interests_text="machine learning", desired_fields=[], include_cross_school=True), **overrides}

    @pytest.mark.parametrize("overrides, unscored", [
        ({}, {"far-silent", "far-other"}),
        ({"major": "History"}, {"far-major", "far-related", "far-other"}),
        ({"research_interests_text": "opera"}, {"far-topic", "far-silent"}),
        # "Whether" is in the text every professor comes with.
        ({"research_interests_text": "whether an opera is moral"}, {"far-topic", "far-silent"}),
        # Nothing typed, or no more than the major: the list goes by that.
        ({"research_interests_text": ""}, {"far-silent", "far-other"}),
        ({"research_interests_text": "Music", "major": "Music"}, {"far-topic", "far-major", "far-related", "far-silent"}),
        # A phrase the small model added counts whole.
        ({"research_interests_text": "robots", "added_topics": ["opera"]}, {"far-topic", "far-silent"}),
        ({"include_cross_school": False}, set()),
        ({"exploring": True}, set()),
        # A student who set a lowest score wants every one of them scored, and
        # one who named neither a topic nor a major has nothing to share.
        ({"preferences": {"min_match_threshold": 30}}, set()),
        ({"preferences": {"min_match_threshold": 25}}, {"far-silent", "far-other"}),
        ({"research_interests_text": "", "major": ""}, set()),
        ({"research_interests_text": "", "major": "Undeclared"}, set()),
    ])
    def test_who_is_listed_without_a_score(self, professors, snapshot_env, overrides, unscored):
        student = self._student(**overrides)
        listed = ranker.rank_visible_universe(student, snapshot_env["corpus"]).visible
        assert {row.opportunity_id for row in listed if row.unscored} == unscored
        tail = listed[len(listed) - len(unscored):]
        assert all(row.unscored and row.off_topic and (row.bucket, row.final_score) == ("reach", 0) for row in tail)
        # The others stand where they did, with the labels and scores they had.
        everyone = [row for row in ranker.rank_all(student, snapshot_env["corpus"]) if row.bucket != "low_fit"]
        assert [row for row in listed if not row.unscored] == [row for row in everyone if row.opportunity_id not in unscored]

    @pytest.mark.parametrize("student, page, scored", [
        # A topic's other names, as the scoring knows them.
        ("AI", {"keywords": ["artificial intelligence"]}, True),
        ("CV", {"keywords": ["computer vision"]}, True),
        ("machine learning", {"keywords": ["ML systems"]}, True),
        ({"desired_fields": ["computer vision"]}, {"keywords": ["image processing"]}, True),
        ("AI", {"keywords": ["artificial reefs"]}, False),
        ("AI", {"keywords": ["trustworthy A.I."]}, True),
        # A short word with a digit before it, which the scoring reads alone.
        ("20th c. art", {"keywords": ["music in the 20th century"]}, True),
        # No topic the rules can read, and one the page lists.
        ({"research_interests_text": "well-being", "desired_fields": ["well-being"]}, {"keywords": ["well-being"]}, True),
        # The letters a family of words begins with: "migraine" is none of migration's.
        ("biology", {"keywords": ["evolutionary biologists"]}, True),
        ("migration", {"keywords": ["migraine headaches"]}, False),
        # The department's name, where the page lists no topic.
        ("opera", {"department": "Opera Program", "eligibility": {"majors": ["Voice"]}}, True),
        # A department of the major that names none of the majors it lists.
        ({"major": "Music"}, {"department": "School of Music", "eligibility": {"majors": ["Music Technology"]}}, True),
    ])
    def test_what_a_page_is_met_by(self, professors, snapshot_env, student, page, scored):
        [row] = [row for row in professors if row["id"] == "far-silent"]
        row.update(page)
        student = {"research_interests_text": student} if isinstance(student, str) else student
        listed = ranker.rank_visible_universe(self._student(**student), snapshot_env["corpus"]).visible
        assert [not row.unscored for row in listed if row.opportunity_id == "far-silent"] == [scored]

    def test_a_short_word_counts_in_each_of_its_forms(self, professors, snapshot_env):
        pages = {"far-silent": ["world wars history"], "far-other": ["military history and warfare"], "far-topic": ["warm-water fish"]}
        for row in professors:
            row["keywords"] = pages.get(row["id"], row["keywords"])
        ranker.register_corpus(snapshot_env["corpus"])
        listed = ranker.rank_visible_universe(self._student(research_interests_text="war"), snapshot_env["corpus"]).visible
        assert {row.opportunity_id for row in listed if row.unscored} == {"far-topic"}

    def test_the_page_leaves_them_out_and_counts_them(self, professors, snapshot_env):
        def view(**overrides):
            request = TestServerMatchView._request(self._student(), **overrides)
            return client.post("/api/matches/view", json={**request, "page_size": 50}).json()

        default = view(professors="on_topic")
        assert not {"far-silent", "far-other"} & {row["opportunity_id"] for row in default["results"]}
        assert default["view_counts"]["off_topic_professors"] >= 2
        assert [row["opportunity_id"] for row in view()["results"]][-2:] == ["far-silent", "far-other"]
        assert [row["opportunity_id"] for row in view(professors="on_topic", search_query="far other")["results"]] == ["far-other"]

    def test_a_row_is_scored_when_it_is_shown(self, professors, snapshot_env, monkeypatch):
        asked, score = [], m_module.score_unscored
        monkeypatch.setattr(
            m_module, "score_unscored",
            lambda profile, records, signals: asked.append([record["id"] for record in records]) or score(profile, records, signals),
        )
        student = self._student()
        expected = ranker.rank_opportunity(student, snapshot_env["by_id"]["far-other"], precomputed_sim=0.0)
        request = TestServerMatchView._request(student, search_query="far other")
        for _ in range(2):
            [row] = client.post("/api/matches/view", json=request).json()["results"]
            assert (row["bucket"], row["final_score"], row["reasons_fit"]) == ("reach", expected.final_score, expected.reasons_fit)
        listed = client.post("/api/matches?limit=100", json=student).json()["results"]
        assert listed[-1]["opportunity_id"] == "far-other" and listed[-1]["final_score"] == expected.final_score
        explained = client.post("/api/matches/far-other/explain", json=student).json()
        assert (explained["in_results"], explained["bucket"], explained["final_score"]) == (True, "reach", expected.final_score)
        # Once each: the page, then the one the whole list had not shown yet.
        assert asked == [["far-other"], ["far-silent"]]

    @pytest.mark.parametrize("score", [11.0, 88.0])
    def test_a_shown_row_keeps_its_place_whatever_it_scores(self, professors, snapshot_env, monkeypatch, score):
        """A ranking would have dropped it under the 25 every profile asks for,
        and made it a Good Match from 62."""
        pin_scores(monkeypatch).update({row["id"]: (63.0, 1) for row in snapshot_env["corpus"]} | {"far-other": (score, 1)})
        student = self._student(preferences={"min_match_threshold": 25})
        request = TestServerMatchView._request(student, search_query="far other")
        [row] = client.post("/api/matches/view", json=request).json()["results"]
        assert (row["opportunity_id"], row["bucket"], row["final_score"]) == ("far-other", "reach", score)

    def test_a_search_holds_them_to_a_lowest_score(self, professors, snapshot_env, monkeypatch):
        """They reach none without a score, so whom a search finds is scored
        first. Let through instead, 745 of them stood under the 23 professors
        with 60 points or more for "robotics"."""
        asked, score = [], m_module.score_unscored
        monkeypatch.setattr(
            m_module, "score_unscored",
            lambda profile, records, signals: asked.append([record["id"] for record in records]) or score(profile, records, signals),
        )

        def far(**overrides):
            request = TestServerMatchView._request(self._student(), **overrides)
            page = client.post("/api/matches/view", json={**request, "page_size": 50}).json()
            listed = {row["opportunity_id"]: row["final_score"] for row in page["results"]}
            return {ident: points for ident, points in listed.items() if ident.startswith("far-")}, page["view_counts"]["reach"]

        assert "far-other" not in far(min_score=1)[0] and asked == []
        [(ident, points)] = far(min_score=1, search_query="far other")[0].items()
        assert ident == "far-other" and points >= 1
        # Counted for its own label whichever one is open.
        reached = int(points + 0.5)
        assert far(min_score=reached, search_query="far other", tab="high_priority") == ({}, 1)
        assert far(min_score=reached + 1, search_query="far other", tab="high_priority") == ({}, 0)
        assert asked == [["far-other"]]

    def test_one_for_citizens_only_is_scored_when_it_is_shown(self, professors, snapshot_env):
        [row] = [row for row in professors if row["id"] == "far-other"]
        row["eligibility"] = {**row["eligibility"], "international_friendly": "no", "citizenship_required": True}
        row["metadata"] = {"faculty_citizenship_restriction_stated": True}
        for filters in ({"search_query": "far other", "min_score": 1}, {}):
            request = TestServerMatchView._request(self._student(international_student=True), intl="no", **filters)
            response = client.post("/api/matches/view", json={**request, "page_size": 50})
            assert response.status_code == 200
            [listed] = [row for row in response.json()["results"] if row["opportunity_id"] == "far-other"]
            assert listed["final_score"] > 0

    def test_scoring_one_to_show_leaves_the_shared_threads_free(self, professors, snapshot_env, monkeypatch):
        """It waits for the corpus while a ranking runs, and every other request
        waited for a thread."""
        threads, score = [], m_module.score_unscored
        monkeypatch.setattr(
            m_module, "score_unscored", lambda *args: threads.append(threading.current_thread().name) or score(*args))
        client.post("/api/matches/view", json=TestServerMatchView._request(self._student(), search_query="far other"))
        assert [name.startswith("ofe-late-score") for name in threads] == [True]

    def test_a_row_is_scored_with_the_topics_the_list_was_ranked_by(self, professors, snapshot_env, monkeypatch):
        asked, score = [], m_module.score_unscored
        monkeypatch.setattr(m_module, "score_unscored", lambda profile, *rest: asked.append(profile) or score(profile, *rest))
        request = TestServerMatchView._request(self._student(), search_query="far other")
        for llm in ("false", "true"):
            assert client.post(f"/api/matches/view?llm={llm}", json=request).status_code == 200
        assert [profile.get("added_topics") for profile in asked] == [None, ["statistical learning"]]


class TestOpportunitiesSurfaceConsistency:
    @pytest.fixture
    def browse_corpus(self, monkeypatch):
        from datetime import date, timedelta

        import backend.routes.opportunities as o_module
        soon = (date.today() + timedelta(days=30)).isoformat()
        corpus = sorted(
            [
                _opp("z-active", opportunity_type="summer_program", deadline=soon),
                _opp("a-active", opportunity_type="summer_program", deadline=soon),
                _opp("m-retired", opportunity_type="summer_program",
                     deadline=soon, metadata={"is_active": False}),
            ],
            key=lambda o: o["id"],
        )
        monkeypatch.setattr(o_module, "load_opportunities", lambda: corpus)
        monkeypatch.setattr(
            o_module, "load_opportunities_by_id", lambda: {o["id"]: o for o in corpus}
        )
        monkeypatch.setattr(o_module, "load_indexed_opportunities", lambda: (corpus, o_module.load_opportunities_by_id()))
        return corpus

    def test_inactive_excluded_from_list_but_detail_resolves(self, browse_corpus):
        body = client.get("/api/opportunities?opportunity_type=summer_program").json()
        ids = [o["id"] for o in body["opportunities"]]
        assert "m-retired" not in ids
        assert body["total"] == len(ids) == 2
        # Saved links keep working: direct id fetch still resolves. Asked with
        # the current release scope because the rollout bridge serves a
        # historical record only to a client that has declared it can read a
        # target truth; what is under test here is that the record resolves at
        # all, not which clients may read it.
        detail = client.get(
            "/api/opportunities/m-retired",
            params={
                "_release_scope":
                    "mvp-core-close-v1-contact-trust-v1-faculty-trust-v1-target-truth-v2",
            },
        )
        assert detail.status_code == 200

    def test_upcoming_excludes_inactive_and_tie_breaks_by_id(self, browse_corpus):
        body = client.get("/api/opportunities/upcoming?days=60").json()
        ids = [o["id"] for o in body["opportunities"]]
        assert "m-retired" not in ids
        assert ids == sorted(ids), "equal deadlines must order by id"
        assert body["total"] == len(ids)

    def test_similar_total_is_found_count_not_page_size(self, browse_corpus):
        body = client.get("/api/opportunities/a-active/similar?limit=1").json()
        assert len(body["opportunities"]) <= 1
        assert body["total"] >= len(body["opportunities"])


TRUTH_KEYS = {
    "listing_state", "reference_only", "actionable", "accepting_state",
    "reason_code", "verified_at", "expires_at",
}

# One record per way a target can be dead, alongside two live ones. Built
# here rather than sampled from the served corpus: a shard refresh changes
# which shapes happen to be present, and a test that quietly stops covering
# `reference_only` because the data moved is worse than no test.
_DEAD_SHAPES = {
    "m-closed": {"metadata": {"is_active": True, "urap_status": "closed"}},
    "m-reference": {"metadata": {"is_active": True, "reference_only": True}},
    "m-inactive": {"metadata": {"is_active": False}},
    "m-faculty-stop": {
        "source_type": "faculty_research",
        "description_raw": "I am not currently accepting undergraduate students.",
        "metadata": {"is_active": True},
    },
    # Nobody has reviewed what this is, and it looks exactly like a live paid
    # on-campus listing in every field a surface might read. The truth is the
    # only thing standing between it and the ranked universe.
    "m-unreviewed": {
        "source_type": None,
        "paid": "yes",
        "on_campus": True,
        "is_rolling": True,
        "deadline": "2099-12-31",
        "deadline_is_estimate": False,
        "posted_date": "2099-01-01",
        "eligibility": {
            "preferred_year": ["sophomore"],
            "majors": ["CS"],
            "skills_required": ["Python"],
            "international_friendly": "yes",
        },
        "application": {"application_url": "https://example.edu/unreviewed/apply"},
        "metadata": {"is_active": True},
    },
}
LIVE_IDS = ["opp-00", "opp-01"]


@pytest.fixture
def mixed_corpus(monkeypatch):
    """Two live records and one of every non-actionable shape."""
    corpus = [_opp(ident) for ident in LIVE_IDS]
    corpus += [_opp(ident, **overrides) for ident, overrides in _DEAD_SHAPES.items()]
    by_id = {o["id"]: o for o in corpus}
    ranker_state = (
        ranker._corpus_ref,
        ranker._corpus_rows,
        ranker._static_cache,
        ranker._sim_matrix,
        dict(ranker._kw_word_res),
    )
    monkeypatch.setattr(
        m_module, "load_opportunities_generation", lambda: (corpus, "mixed-fixture"),
    )
    monkeypatch.setattr(m_module, "load_opportunities_by_id", lambda: by_id)
    ranker.register_corpus(corpus)
    m_module._match_snapshots.clear()
    yield corpus
    m_module._match_snapshots.clear()
    with ranker.corpus_generation_lock:
        (
            ranker._corpus_ref,
            ranker._corpus_rows,
            ranker._static_cache,
            ranker._sim_matrix,
            old_keyword_res,
        ) = ranker_state
        ranker._kw_word_res.clear()
        ranker._kw_word_res.update(old_keyword_res)


def _view_body(**view):
    return {
        "profile": _profile(),
        "view": {"today": "2026-08-20", **view},
        "page_size": 50,
    }


class TestDeadlineSoonestMeansSoonest:
    """831 of the 836 listings carrying a deadline have already passed, so
    ordering by the raw date string answered "soonest" with February 2025 — the
    one the student missed by the widest margin — at the top of the page.
    This is the authoritative sort; the client re-sorts the same way."""

    def test_expired_listings_sort_after_the_ones_still_open(self):
        from backend.routes import matches as m_module
        from backend.schemas import MatchViewState
        from src.matcher.ranker import MatchResult

        def result(opportunity_id):
            return MatchResult(
                opportunity_id=opportunity_id, eligibility_score=80,
                readiness_score=80, upside_score=80, final_score=80,
                bucket="good_match", reasons_fit=[], reasons_gap=[], next_steps=[],
            )

        opportunities = {
            "long-expired": {**_opp("long-expired"), "source_type": "campus_program",
                             "deadline": "2025-02-15"},
            "recently-expired": {**_opp("recently-expired"), "source_type": "campus_program",
                                 "deadline": "2026-07-28"},
            "soon": {**_opp("soon"), "source_type": "campus_program",
                     "deadline": "2026-08-10"},
            "later": {**_opp("later"), "source_type": "campus_program",
                      "deadline": "2026-11-01"},
            "rolling": {**_opp("rolling"), "source_type": "campus_program"},
        }
        ordered, *_ = m_module._apply_match_view(
            [result(i) for i in ("long-expired", "soon", "recently-expired",
                                 "later", "rolling")],
            opportunities,
            MatchViewState(tab="all", sort_by="deadline", today="2026-07-31"),
            "uiuc",
        )
        assert [r.opportunity_id for r in ordered] == [
            "soon", "later",        # still open, soonest first
            "rolling",              # no date
            "recently-expired",     # gone, least stale first
            "long-expired",
        ]


class TestMatchResponsesAttestToTheirOwnContract:
    """What a client is entitled to assume, asserted at the endpoint.

    A response carrying the marker is a promise: every row has a complete
    target truth and every historical record has already been removed. The
    frontend's shared validator refuses any page that fails this, so a backend
    that stamped the marker onto a page it had not filtered would take the
    whole Results view down rather than degrade quietly.
    """

    def test_a_normal_page_states_both_versions(self, mixed_corpus):
        body = client.post("/api/matches", json=_profile()).json()

        assert body["contract_version"] == "match-page-v3-faculty-trust"
        assert body["target_truth_contract"] == "target-truth-v2"

    def test_the_view_endpoint_states_its_own_wire_version_and_the_same_marker(
        self, mixed_corpus,
    ):
        body = client.post("/api/matches/view", json=_view_body()).json()

        assert body["contract_version"] == "match-view-v3-faculty-trust"
        assert body["target_truth_contract"] == "target-truth-v2"

    @pytest.mark.parametrize("path", ["/api/matches", "/api/matches/view"])
    def test_every_row_carries_a_complete_actionable_truth(self, path, mixed_corpus):
        body = (
            client.post(path, json=_view_body()).json()
            if path.endswith("/view")
            else client.post(path, json=_profile()).json()
        )

        assert body["results"], "the fixture has live records to return"
        for row in body["results"]:
            opportunity = row["opportunity"]
            truth = opportunity.get("target_truth")
            assert truth is not None, row["opportunity_id"]
            # Exactly seven: a missing key breaks the client's parser, and an
            # extra one means an internal evidence pointer rode along.
            assert set(truth) == TRUTH_KEYS, row["opportunity_id"]
            assert truth["actionable"] is True, row["opportunity_id"]
            # The client keys favourites, compare and export off the outer id
            # while rendering from the nested record. A drift between them
            # exports one target's fields under another's identity.
            assert row["opportunity_id"] == opportunity["id"]

    @pytest.mark.parametrize("path", ["/api/matches", "/api/matches/view"])
    def test_no_dead_shape_survives_into_a_response(self, path, mixed_corpus):
        body = (
            client.post(path, json=_view_body()).json()
            if path.endswith("/view")
            else client.post(path, json=_profile()).json()
        )
        returned = {row["opportunity_id"] for row in body["results"]}

        assert returned == set(LIVE_IDS)
        for dead in _DEAD_SHAPES:
            assert dead not in returned, dead

    def test_the_counts_describe_the_same_universe_the_rows_came_from(
        self, mixed_corpus,
    ):
        """Totals padded with dead records are the subtler half of the bug.

        Filtering only the rows would leave "247 matches" above a list the
        student can never page to — and the bucket counts driving the tabs
        would be counting targets that are gone.
        """
        body = client.post("/api/matches", json=_profile()).json()
        buckets = ("high_priority", "good_match", "reach", "low_fit")

        assert body["total"] == len(LIVE_IDS)
        assert sum(body[b] for b in buckets) == len(LIVE_IDS)
        assert body["field_relevant_count"] <= len(LIVE_IDS)

    def test_the_view_counts_and_facets_exclude_them_too(self, mixed_corpus):
        body = client.post("/api/matches/view", json=_view_body()).json()

        assert body["filtered_total"] == len(LIVE_IDS)
        assert body["view_counts"]["all"] == len(LIVE_IDS)
        facet_total = sum(f["count"] for f in body["source_facets"])
        assert facet_total <= len(LIVE_IDS)
        assert sum(body["deadline_facets"].values()) <= len(LIVE_IDS)

    def test_the_field_relevance_count_follows_the_view(self, mixed_corpus):
        """Three testers walking production read "31 strong matches in your
        field" beside chips that a filter had just taken from High Priority 21
        to 1. view_counts follows the filter; field_relevant_count was the
        snapshot's and did not. It is the same number as /api/matches on an
        unfiltered view, and it is what the filter keeps otherwise — a view
        that keeps nothing has nothing in the student's field either.
        """
        unfiltered = client.post("/api/matches/view", json=_view_body()).json()
        universe = client.post("/api/matches", json=_profile()).json()
        # Precondition, so a fixture change cannot make the next assertion
        # true for the wrong reason.
        assert universe["field_relevant_count"] >= 1
        assert unfiltered["field_relevant_count"] == universe["field_relevant_count"]

        nothing = client.post(
            "/api/matches/view", json=_view_body(tab="starred", favorite_ids=[]),
        ).json()
        assert nothing["filtered_total"] == 0
        assert nothing["field_relevant_count"] == 0
        # thin_inventory is about the corpus, not the view: still not thin.
        assert nothing["thin_inventory"] == unfiltered["thin_inventory"]

    def test_an_empty_page_past_the_end_still_carries_the_marker(self, mixed_corpus):
        """The case a row-inspecting client cannot check for itself.

        With no rows there is nothing to examine, so an unmarked empty page is
        indistinguishable from an old backend's — and the client would have to
        either trust it or discard a legitimately empty result.
        """
        body = client.post("/api/matches?offset=9999", json=_profile()).json()

        assert body["results"] == []
        assert body["contract_version"] == "match-page-v3-faculty-trust"
        assert body["target_truth_contract"] == "target-truth-v2"

    def test_a_genuinely_empty_view_still_carries_the_marker(self, mixed_corpus):
        body = client.post(
            "/api/matches/view",
            json=_view_body(tab="starred", favorite_ids=["no-such-record"]),
        ).json()

        assert body["results"] == []
        assert body["filtered_total"] == 0
        assert body["contract_version"] == "match-view-v3-faculty-trust"
        assert body["target_truth_contract"] == "target-truth-v2"

    @pytest.mark.parametrize(
        ("label", "cursor", "status"),
        [
            # Structurally unreadable: not our encoding at all. A malformed
            # request is 400 — the server rejects it, nothing conflicts.
            ("invalid", "not-a-real-cursor", 400),
            # Well-formed and correctly signed, but naming a result set that no
            # longer exists — the shape a client gets after a data refresh.
            # 409, because the request is fine and the state it refers to is
            # what moved.
            ("expired", None, 409),
        ],
    )
    @pytest.mark.parametrize("path", ["/api/matches", "/api/matches/view"])
    def test_a_dead_cursor_never_asks_the_client_to_retry_it(
        self, path, label, cursor, status, mixed_corpus, monkeypatch,
    ):
        """Asserted on the real response, not on the constant in the source.

        `retryable: true` here would be a loop: the same cursor fails the same
        way forever, and the client's automatic retry turns one dead page into
        sustained traffic. Recovery is a fresh page-1 request, which the
        frontend does once — so the flag has to say "do not repeat this".
        """
        if cursor is None:
            # Mint a real signed cursor, then refresh the data it points at.
            # page_size 1 on both endpoints: the mixed fixture holds two live
            # records, so a default page would return everything and there
            # would be no next_cursor to expire. Dropping the snapshot alone
            # no longer kills it: any worker re-ranks the identical list under
            # the identical id and pages on.
            live = (
                client.post(path, json={**_view_body(), "page_size": 1}).json()
                if path.endswith("/view")
                else client.post("/api/matches?limit=1", json=_profile()).json()
            )
            cursor = live["next_cursor"]
            assert cursor, f"{path}: fixture must produce a second page"
            monkeypatch.setattr(
                m_module,
                "load_opportunities_generation",
                lambda: (mixed_corpus, "mixed-fixture-refreshed"),
            )

        if path.endswith("/view"):
            body = {**_view_body(), "page_size": 1, "cursor": cursor}
            response = client.post(path, json=body)
        else:
            response = client.post(f"{path}?cursor={cursor}", json=_profile())

        assert response.status_code == status, f"{path}/{label}"
        detail = response.json()["detail"]
        assert detail["code"] == f"MATCH_CURSOR_{label.upper()}", f"{path}/{label}"
        assert detail["retryable"] is False, f"{path}/{label}"

    def test_the_marker_has_no_default_to_fall_back_to(self):
        """A forgotten field must fail loudly at the server, not silently.

        With `= ""` a new construction site that omitted it would serve a
        page claiming nothing, and every client would correctly refuse it —
        an outage discovered in production instead of at the type level.
        """
        import pydantic
        import pytest as _pytest

        from backend.schemas import MatchesResponse

        field = MatchesResponse.model_fields["target_truth_contract"]
        assert field.is_required(), "target_truth_contract must be required"
        with _pytest.raises(pydantic.ValidationError):
            MatchesResponse(
                total=0, high_priority=0, good_match=0, reach=0, low_fit=0,
                results=[], contract_version="match-page-v3-faculty-trust",
            )


class TestAnEstimatedDeadlineAnswersNoDeadlineQuestion:
    """An NSF REU date is derived from the award start and stamped an estimate.
    The card renders it "· estimated" and getDeadlineUrgency deliberately
    refuses a 'passed' verdict — but the facet counted it, so "Deadline passed"
    became the only deadline chip on the page and selected 151 records not one
    of which says passed."""

    @staticmethod
    def _view(**kw):
        from backend.schemas import MatchViewState

        return MatchViewState(tab="all", today="2026-09-04", **kw)

    def _run(self, view, marker="flag", deadline="2025-02-15"):
        from backend.routes import matches as m_module
        from src.matcher.ranker import MatchResult

        opportunities = {
            "estimated": {**_opp("estimated"), "source_type": "campus_program",
                          "deadline": deadline,
                          "deadline_is_estimate": marker == "flag",
                          "metadata": {"inferred_fields": {"deadline": "estimate:award_start_date"}}
                          if marker == "stamp" else {}},
            "real": {**_opp("real"), "source_type": "campus_program",
                     "deadline": "2025-03-01"},
        }
        results = [
            MatchResult(opportunity_id=i, eligibility_score=80, readiness_score=80,
                        upside_score=80, final_score=80, bucket="good_match",
                        reasons_fit=[], reasons_gap=[], next_steps=[])
            for i in opportunities
        ]
        return m_module._apply_match_view(results, opportunities, view, "uiuc")

    @pytest.mark.parametrize("marker", ["flag", "stamp"])
    def test_it_is_not_counted_as_passed(self, marker):
        *_rest, facets = self._run(self._view(), marker)
        assert facets["passed"] == 1

    @pytest.mark.parametrize("marker", ["flag", "stamp"])
    def test_it_is_not_selected_by_the_passed_filter(self, marker):
        filtered, *_ = self._run(self._view(deadline="passed"), marker)
        assert [r.opportunity_id for r in filtered] == ["real"]

    @pytest.mark.parametrize("marker", ["flag", "stamp"])
    def test_a_future_estimate_is_not_due_soon(self, marker):
        filtered, *_rest, facets = self._run(self._view(deadline="7"), marker, "2026-09-07")
        assert filtered == []
        assert facets == {"7": 0, "14": 0, "30": 0, "passed": 1}

    @pytest.mark.parametrize("marker", ["flag", "stamp"])
    def test_an_estimate_sorts_as_unknown_not_as_a_passed_deadline(self, marker):
        filtered, *_ = self._run(self._view(sort_by="deadline"), marker)
        assert [r.opportunity_id for r in filtered] == ["estimated", "real"]


class TestEverySelectionServesTheRowsItCounts:
    """F2 at the route: a combined type selection serves exactly the rows of
    its single-type selections, and every count in the response — totals,
    bucket counts, view counts — describes the rows that are served."""

    @pytest.fixture
    def typed_corpus(self, snapshot_env, monkeypatch):
        from tests.test_matcher_core_contract import pin_scores

        scores = pin_scores(monkeypatch)
        corpus = []
        for kind, low, step, count in (
            ("research", 30.0, 1.5, 30),
            ("summer_program", 50.0, 1.0, 25),
            ("internship", 56.0, 2.0, 22),
        ):
            for index in range(count):
                ident = f"{kind}-{index:02}"
                corpus.append(_opp(ident, opportunity_type=kind))
                scores[ident] = (low + step * index, 1)
        by_id = {o["id"]: o for o in corpus}
        ranker.register_corpus(corpus)
        monkeypatch.setattr(
            m_module, "load_opportunities_generation", lambda: (corpus, "typed-fixture")
        )
        monkeypatch.setattr(m_module, "load_opportunities_by_id", lambda: by_id)
        m_module._match_snapshots.clear()
        return corpus

    @staticmethod
    def _matches(profile):
        rows, query = [], "?limit=9"
        while True:
            response = client.post(f"/api/matches{query}", json=profile)
            assert response.status_code == 200, response.text
            page = response.json()
            rows += page["results"]
            if not page["has_more"]:
                return page, rows
            query = f"?limit=9&cursor={page['next_cursor']}"

    @staticmethod
    def _view(profile, tab):
        rows, cursor = [], None
        while True:
            body = {
                "profile": profile,
                "view": {"tab": tab, "today": "2026-09-30"},
                "page_size": 9,
                "cursor": cursor,
            }
            response = client.post("/api/matches/view", json=body)
            assert response.status_code == 200, response.text
            page = response.json()
            rows += page["results"]
            if not page["has_more"]:
                return page, rows
            cursor = page["next_cursor"]

    def test_counts_describe_the_served_rows_for_every_selection(self, typed_corpus):
        from collections import Counter

        from backend.schemas import ProfileRequest
        from tests.test_matcher_core_contract import (
            SELECTIONS,
            SERVED_TYPES,
            expected_selection_labels,
        )

        single = {
            kind: ranker.rank_all(
                m_module._normalized_profile(ProfileRequest(**_profile(seeking_type=[kind]))),
                typed_corpus,
            )
            for kind in SERVED_TYPES
        }
        for selection in SELECTIONS:
            profile = _profile(seeking_type=selection)
            page, rows = self._matches(profile)
            served = {row["opportunity_id"]: row["bucket"] for row in rows}
            assert len(served) == len(rows) == page["total"]
            assert served == expected_selection_labels(single, selection)
            counts = Counter(served.values())
            for label in ("high_priority", "good_match", "reach"):
                assert page[label] == counts[label]
            assert page["total"] + page["low_fit"] == sum(
                record["opportunity_type"] in selection for record in typed_corpus
            )
            for tab in ("all", "high_priority", "good_match", "reach"):
                view, view_rows = self._view(profile, tab)
                assert view["total"] == view["view_counts"]["all"] == page["total"]
                assert view["filtered_total"] == len(view_rows) == view["view_counts"][tab]
                assert {row["opportunity_id"]: row["bucket"] for row in view_rows} == {
                    ident: bucket
                    for ident, bucket in served.items()
                    if tab == "all" or bucket == tab
                }


class TestTheReportedPersonaOnTheCommittedCorpus:
    """F2 was measured for this profile on 2026-09-30: Summer alone showed 307
    of 510 summer programs while 200 of the hidden ones scored at least 42 and
    appeared once Research was ticked too, and Research + Internship hid 578
    rows the single-type views showed."""

    PERSONA = {
        "school": "UIUC",
        "home_school": "uiuc",
        "year": "sophomore",
        "major": "Computer Science",
        "college": "Grainger College of Engineering",
        "desired_fields": [
            "machine learning for medical imaging",
            "interpretable deep learning",
            "low-resource NLP",
        ],
        "research_interests_text": (
            "machine learning for medical imaging; interpretable deep learning; low-resource NLP"
        ),
    }

    def test_every_selection_serves_exactly_its_single_type_rows(self):
        from backend.lib.release_scope import release_visible_opportunities
        from backend.lib.target_actionability import actionable_opportunities
        from backend.schemas import ProfileRequest
        from tests.test_matcher_core_contract import (
            SELECTIONS,
            SERVED_TYPES,
            expected_selection_labels,
        )

        opportunities = actionable_opportunities(
            release_visible_opportunities(data_loader.load_opportunities())
        )
        universes = {
            tuple(selection): ranker.rank_visible_universe(
                m_module._normalized_profile(
                    ProfileRequest(**self.PERSONA, seeking_type=selection)
                ),
                opportunities,
            )
            for selection in SELECTIONS
        }
        single = {kind: universes[(kind,)].visible for kind in SERVED_TYPES}
        assert all(single.values())
        for selection in SELECTIONS:
            universe = universes[tuple(selection)]
            served = {row.opportunity_id: row.bucket for row in universe.visible}
            assert served == expected_selection_labels(single, selection)
            assert universe.buckets["low_fit"] == sum(
                universes[(kind,)].buckets["low_fit"] for kind in selection
            )


def test_home_only_ranking_skips_evidence_reads_for_out_of_scope_records(monkeypatch):
    profile = _profile(include_cross_school=False, seeking_type=[])
    rows = [
        _opp("home"),
        _opp("national", school=None),
        _opp("summer", school="ucb", opportunity_type="summer_program", audience="open"),
        _opp("away", school="ucb", audience="open"),
        _opp("archived", school="ucb", metadata={"is_active": False}),
    ]
    truth = ranker.target_truth
    ctx = ranker._filter_context(profile)
    assert ranker.hard_exclusion(rows[-1], ctx) == truth(rows[-1]).reason_code
    reads = set()

    def track(record):
        reads.add(record["id"])
        return truth(record)

    monkeypatch.setattr(ranker, "target_truth", track)
    ranker.rank_visible_universe(profile, rows)
    assert reads == {"home", "national", "summer"}
    reads.clear()
    ranker.rank_visible_universe({**profile, "include_cross_school": True}, rows)
    assert reads == {row["id"] for row in rows}


@pytest.mark.parametrize("work_source", ["github", "resume"])
def test_confirmed_external_work_changes_both_match_routes_with_its_receipt_and_withdrawal(snapshot_env, work_source):
    target = _opp("work-b", source="manual", eligibility={"skills_required": ["Python"]})
    unrelated = _opp("work-a", source="manual", eligibility={"skills_required": ["JavaScript"]})
    inferred = _opp("work-c", source="test-catalog", eligibility={"skills_required": ["Python"]})
    snapshot_env["corpus"][:] = [target, unrelated, inferred]
    snapshot_env["by_id"].clear()
    snapshot_env["by_id"].update({o["id"]: o for o in snapshot_env["corpus"]})
    profile = _profile(experience_level="beginner", hard_skills=[])
    entry = {"id": "work-log", "status": "confirmed", "revision": 2, "source": work_source,
             "text": "I implemented Python data validation for a team project."}

    def results(profile):
        view = client.post("/api/matches/view", json={"profile": profile, "view": {"today": "2026-11-26"}, "page_size": 50})
        original = client.post("/api/matches", json=profile)
        assert view.status_code == original.status_code == 200, (view.text, original.text)
        rows = {item["opportunity_id"]: item for item in view.json()["results"]}
        old_rows = {item["opportunity_id"]: item for item in original.json()["results"]}
        for key, item in rows.items():
            assert (item["final_score"], item["experience_basis"]) == (old_rows[key]["final_score"], old_rows[key]["experience_basis"])
        return rows

    before = results(profile)
    for status in ["candidate", "confirmed", "withdrawn", "rejected"]:
        p = {**profile, "match_experiences": [{**entry, "status": status}]}
        observed = results(p)
        row = observed[target["id"]]
        explain = client.post("/api/matches/work-b/explain", json=p)
        assert explain.status_code == 200
        assert explain.json()["experience_basis"] == row["experience_basis"]
        assert explain.json()["final_score"] == row["final_score"]
        assert row["eligibility_score"] == before[target["id"]]["eligibility_score"]
        if status == "confirmed":
            assert row["final_score"] > before[target["id"]]["final_score"]
            assert row["experience_basis"] == {"entry_id": "work-log", "revision": 2, "method": "Python", "target_source": "stated_requirement"}
            assert entry["text"] not in str(row)
            assert any(key and key["key"] == "experience_method" for key in row["reasons_fit_keys"])
        else:
            assert row["experience_basis"] is None
            assert row["final_score"] == before[target["id"]]["final_score"]
        for unchanged in (unrelated, inferred):
            assert observed[unchanged["id"]]["experience_basis"] is None
            assert observed[unchanged["id"]]["final_score"] == before[unchanged["id"]]["final_score"]


def test_confirmed_work_requires_a_performed_action_and_owned_target_source():
    from src.matcher.experience_fit import confirmed_methods, experience_for_target, target_methods
    data = {"id": "real", "revision": 3, "status": "confirmed", "source": "manual"}
    target = target_methods([], ["Spatial planning and GIS"])
    assert experience_for_target(confirmed_methods([{**data, "text": "Water Lab — Research assistant\nFrom May to August\nMapped habitat loss using GIS."}]), target) == {
        "entry_id": "real", "revision": 3, "method": "GIS", "target_source": "research_area"}
    for text in ["I did not use GIS.", "My colleague used GIS.", "I plan to build a GIS tool.",
                 "Alex used GIS.", "My professor used GIS.", "I observed how students used GIS.",
                 "I wrote a project report, but Alex used GIS.", "I wrote reports and Alex used GIS.",
                 "I analyzed how the department used GIS.", "导师使用GIS开展研究。", "GIS laboratory"]:
        assert not experience_for_target(confirmed_methods([{**data, "text": text}]), target)
    for text in ["我使用GIS绘制了栖息地图。", "使用GIS分析数据。", "I personally used GIS in the lab."]:
        assert experience_for_target(confirmed_methods([{**data, "text": text}]), target)["method"] == "GIS"
    assert target_methods([], ["使用GIS研究城市规划"]) == (("gis", "research_area"),)
    assert not experience_for_target(confirmed_methods([{**data, "text": "I used GIS."}]), target_methods([], []))
    # Some faculty keyword taggers generated "GIS" from "logistics". Only the
    # actual target source, not a collection-level topic label, may support this.
    faculty = _opp("faculty-qa", source="example_faculty", source_type="faculty_directory",
                   opportunity_type="research", keywords=["GIS"], metadata={"research_areas_raw": "Logistics and urban planning"})
    profile = {**_profile(), "match_experiences": [{**data, "text": "I used GIS."}]}
    assert ranker.rank_opportunity(profile, faculty).experience_basis is None
    faculty = {**faculty, "id": "faculty-verified", "metadata": {"research_areas_raw": "GIS and urban planning"}}
    assert ranker.rank_opportunity(profile, faculty).experience_basis["target_source"] == "research_area"


def test_confirmed_robotics_work_is_not_matched_to_a_biology_topic_with_the_same_abbreviation():
    work = {"id": "real", "revision": 1, "status": "confirmed", "source": "manual",
            "text": "Implemented ROS nodes for lidar SLAM on a mobile robot."}
    faculty = _opp("faculty-redox", source="example_faculty", source_type="faculty_directory",
                   opportunity_type="research", keywords=["ROS"],
                   metadata={"research_areas_raw": "aging, oxidative damage, ROS, life span, mitochondria"})
    plain = ranker.rank_opportunity(_profile(), faculty)
    confirmed = ranker.rank_opportunity({**_profile(), "match_experiences": [work]}, faculty)
    assert not any(reason.startswith("Confirmed work") for reason in confirmed.reasons_fit)
    assert confirmed.experience_basis is None and confirmed.readiness_score == plain.readiness_score
    # The second release of the robotics framework has no other meaning.
    robotics = {**faculty, "id": "faculty-robots", "keywords": ["ROS 2"],
                "metadata": {"research_areas_raw": "Mobile manipulation; ROS 2 navigation"}}
    work = {**work, "text": "Implemented ROS 2 nodes for lidar SLAM on a mobile robot."}
    assert ranker.rank_opportunity({**_profile(), "match_experiences": [work]}, robotics).experience_basis["method"] == "ROS 2"
    assert ranker.rank_opportunity({**_profile(), "match_experiences": [work]}, faculty).experience_basis is None
