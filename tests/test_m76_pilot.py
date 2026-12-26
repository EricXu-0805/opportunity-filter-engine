"""M76: the 24-pair pilot specification and its (matcher-independent) selection rules, on synthetic records only."""
import datetime as dt
import math

import pytest

from src.benchmarks.m76 import pilot as P
from src.benchmarks.m76.pairing import make_pair_id
from src.benchmarks.m76.profiles import PILOT_PROFILES_PATH, load_profile_file
from src.benchmarks.m76.spend import SpendError

PX1 = next(e for e in load_profile_file(PILOT_PROFILES_PATH) if e["profile_id"] == "PX1")["request"]


def _faculty(i, topic, school="uiuc", **extra):
    return {
        "id": f"fac-{i:03d}", "school": school, "source_type": "faculty_research",
        "title": f"Person {i} - {topic.title()}", "keywords": [topic, f"{topic} methods"],
        "description_clean": f"Research on {topic} and related {topic} problems in the department.",
        "metadata": {"is_active": True}, **extra,
    }


def _corpus():
    topics = (
        ["embedded machine learning devices", "computer architecture hardware"] * 4  # near PX1's interests
        + ["machine learning systems", "computer vision", "robotics control", "signal processing"] * 3
        + ["medieval literature", "ecology of wetlands", "labor history", "marine biology", "linguistics",
           "organic chemistry", "epidemiology", "poetry"] * 4
    )
    faculty = [_faculty(i, topic) for i, topic in enumerate(topics)]
    listings = [
        {"id": f"lst-{i}", "school": "uiuc", "source_type": "campus_program", "title": f"Summer program {i}",
         "keywords": ["summer research"], "description_clean": "A program.", "metadata": {"is_active": True}}
        for i in range(5)
    ]
    other_school = [_faculty(900 + i, "machine learning systems", school="ucb") for i in range(10)]
    inactive = [_faculty(950, "embedded machine learning devices", metadata={"is_active": False})]
    return faculty + listings + other_school + inactive


# --- the specification ---

def test_the_pilot_has_24_pairs_and_two_uncounted_controls():
    slots = P.pilot_slots()
    assert len(slots) == 24
    assert sum(s.kind == "sampled" for s in slots) == 16 and sum(s.kind == "constructed" for s in slots) == 8
    assert len(P.CONTROLS) == 2
    assert len({s.slot_id for s in slots}) == 24


def test_sampled_slots_cover_every_pilot_profile_and_slot_kind():
    sampled = [s for s in P.pilot_slots() if s.kind == "sampled"]
    for pid in P.PILOT_PROFILE_IDS:
        assert {s.slot_id for s in sampled if s.profile_id == pid} == {f"{pid}-{k}" for k in P.SAMPLED_SLOTS}
    assert {pid for pid in P.PILOT_PROFILE_IDS} == {e["profile_id"] for e in load_profile_file(PILOT_PROFILES_PATH)}


def test_the_repeat_subset_is_predefined_by_slot_not_by_content():
    repeats = {s.slot_id for s in P.pilot_slots() if s.repeat}
    assert repeats == {"PX1-strong", "PX2-adjacent", "PX3-unrelated", "PX4-random", "C1", "C3", "C4", "C8"}
    assert len(repeats) == 8  # a small subset, not every pair


def test_call_counts_do_not_default_to_three_runs_per_pair():
    c = P.call_counts()
    assert c["rea_primary_calls"] == 24 and c["repeat_subset"] == 8 and P.REPEAT_EXTRA_RUNS == 2
    assert c["rea_repeat_calls"] == 16 and c["source_calls"] == 24 and c["control_calls"] == 2
    assert c["total_calls"] == 24 + 16 + 24 + 2 == 66
    assert c["total_calls"] < 24 * 3 * 2  # far below three runs of both passes on every pair


def test_constructed_cases_reference_pilot_profiles_and_cover_the_planned_ambiguities():
    ids = [c[0] for c in P.CONSTRUCTED]
    assert ids == [f"C{i}" for i in range(1, 9)]
    assert {c[1] for c in P.CONSTRUCTED} <= set(P.PILOT_PROFILE_IDS)
    text = " ".join(c[2].lower() for c in P.CONSTRUCTED)
    for phrase in ("beginner", "lookalike", "topic unknown", "verified irrelevant", "not accepting", "deadline", "international", "cannot be fetched"):
        assert phrase in text


# --- selection on synthetic records ---

def test_selection_is_deterministic_distinct_and_seed_sensitive():
    corpus = _corpus()
    a = P.select_sampled(PX1, "PX1", corpus, seed="s1")
    assert a == P.select_sampled(PX1, "PX1", corpus, seed="s1")
    assert set(a) == set(P.SAMPLED_SLOTS) and len(set(a.values())) == 4
    assert any(P.select_sampled(PX1, "PX1", corpus, seed=f"s{i}") != a for i in range(2, 8))


def test_selection_follows_the_similarity_bands():
    corpus = _corpus()
    pool = P.pool_for(PX1, corpus)
    sims = P.similarity(PX1, pool)
    faculty = sorted((r for r in pool if r["source_type"] == "faculty_research"), key=lambda r: (-sims[r["id"]], r["id"]))
    n = len(faculty)
    rank = {r["id"]: i for i, r in enumerate(faculty)}
    for seed in ("a", "b", "c", "d"):
        chosen = P.select_sampled(PX1, "PX1", corpus, seed=seed)
        assert rank[chosen["strong"]] < max(P.STRONG_TOP_MIN, math.ceil(P.STRONG_TOP_FRACTION * n))
        assert math.ceil(P.ADJACENT_BAND[0] * n) <= rank[chosen["adjacent"]] < math.ceil(P.ADJACENT_BAND[1] * n)
        assert rank[chosen["unrelated"]] >= n // 2
        assert sims[chosen["strong"]] > sims[chosen["unrelated"]]


def test_the_pool_is_the_home_school_active_records_minus_exclusions():
    corpus = _corpus()
    pool = P.pool_for(PX1, corpus)
    assert all(r["school"] == "uiuc" for r in pool)
    assert "fac-950" not in {r["id"] for r in pool}  # inactive
    assert not any(r["id"].startswith("fac-9") for r in pool)  # other school
    assert "fac-000" not in {r["id"] for r in P.pool_for(PX1, corpus, exclude_ids=["fac-000"])}
    chosen = P.select_sampled(PX1, "PX1", corpus, seed="x", exclude_ids=["fac-000", "fac-001"])
    assert not {"fac-000", "fac-001"} & set(chosen.values())


def test_the_random_slot_can_be_a_listing_and_listings_are_never_strong_adjacent_or_unrelated():
    corpus = _corpus()
    kinds = []
    for i in range(40):
        chosen = P.select_sampled(PX1, "PX1", corpus, seed=f"k{i}")
        assert not any(chosen[s].startswith("lst-") for s in ("strong", "adjacent", "unrelated"))
        kinds.append(chosen["random"].startswith("lst-"))
    assert any(kinds) and not all(kinds)


def test_too_small_a_pool_is_refused():
    with pytest.raises(ValueError, match="at least 20"):
        P.select_sampled(PX1, "PX1", _corpus()[:15], seed="s")


def test_selection_uses_no_matcher_output():
    import inspect

    source = inspect.getsource(P)
    assert "rank_all" not in source and "final_score" not in source and "bucket" not in source


# --- mechanical candidate finders ---

def test_lookalike_candidates_find_terms_hidden_inside_other_words():
    profile = {"desired_fields": ["synthesis"], "research_interests_text": ""}
    pool = [
        {"id": "a", "title": "Photosynthesis lab", "keywords": [], "description_clean": ""},
        {"id": "b", "title": "Synthesis of polymers", "keywords": [], "description_clean": ""},
        {"id": "c", "title": "Poetry", "keywords": [], "description_clean": ""},
    ]
    assert P.candidates_lookalike(profile, pool) == ["a"]


def test_topic_unknown_candidates_are_bare_faculty_pages():
    pool = [
        {"id": "bare", "source_type": "faculty_research", "keywords": [], "description_clean": "Professor."},
        {"id": "rich", "source_type": "faculty_research", "keywords": ["ecology"], "description_clean": "Professor."},
        {"id": "lst", "source_type": "campus_program", "keywords": [], "description_clean": ""},
    ]
    assert P.candidates_topic_unknown(pool) == ["bare"]


def test_known_irrelevant_candidates_have_a_stated_topic_far_from_the_profile():
    corpus = [r for r in _corpus() if r["school"] == "uiuc" and r["source_type"] == "faculty_research"]
    found = set(P.candidates_known_irrelevant(PX1, corpus))
    sims = P.similarity(PX1, corpus)
    assert found and all(sims[i] <= sorted(sims.values())[len(sims) // 2] for i in found)


def test_not_accepting_candidates_use_the_products_own_availability_rule():
    pool = [
        {"id": "no", "source_type": "faculty_research", "description_clean": "We are no longer accepting undergraduate students.",
         "keywords": [], "metadata": {}},
        {"id": "grad", "source_type": "faculty_research", "description_clean": "We are not accepting new graduate students.",
         "keywords": [], "metadata": {}},
        {"id": "open", "source_type": "faculty_research", "description_clean": "Undergraduates welcome.", "keywords": [], "metadata": {}},
    ]
    assert P.candidates_not_accepting(pool) == ["no"]


def test_closed_listing_candidates_follow_the_frozen_date():
    pool = [{"id": "l1", "source_type": "campus_program", "deadline": "2026-01-01", "deadline_is_estimate": False,
             "metadata": {"is_active": True}},
            {"id": "l2", "source_type": "campus_program", "deadline": "2027-01-01", "metadata": {"is_active": True}}]
    assert P.candidates_closed_listing(pool, dt.date(2026, 6, 1)) == ["l1"]
    assert P.candidates_closed_listing(pool, dt.date(2025, 12, 1)) == []


def test_intl_unknown_listing_candidates():
    pool = [
        {"id": "a", "source_type": "campus_program", "eligibility": {"international_friendly": "unknown"}},
        {"id": "b", "source_type": "campus_program", "eligibility": {"international_friendly": "yes"}},
        {"id": "c", "source_type": "campus_program", "eligibility": {}},
        {"id": "d", "source_type": "faculty_research", "eligibility": {"international_friendly": "unknown"}},
    ]
    assert P.candidates_intl_unknown_listing(pool) == ["a", "c"]


# --- pair ids and cost ---

def test_pair_ids_are_deterministic_per_secret_and_pair():
    secret = b"0123456789abcdef-secret"
    assert make_pair_id(secret, "PX1", "fac-001") == make_pair_id(secret, "PX1", "fac-001")
    assert len({make_pair_id(secret, "PX1", f"fac-{i}") for i in range(200)}) == 200


def test_cost_projection_has_expected_below_worst_case_and_uses_the_real_prompts():
    p = P.pilot_cost_projection("claude-opus-5-5", max_tokens=12_000, page_tokens=8_000, expected_output_tokens=6_000)
    assert 0 < p["expected_usd"] < p["worst_case_usd"]
    assert p["rea_calls"] == 24 + 16 + 2 and p["source_calls"] == 24
    assert p["rea_system_tokens"] > p["source_system_tokens"] > 0
    cheaper = P.pilot_cost_projection("claude-sonnet-5-5", max_tokens=12_000, page_tokens=8_000, expected_output_tokens=6_000)
    assert cheaper["worst_case_usd"] < p["worst_case_usd"]
    with pytest.raises(SpendError):
        P.pilot_cost_projection("claude-unknown", max_tokens=12_000, page_tokens=8_000, expected_output_tokens=6_000)
