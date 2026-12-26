"""M76: the 12 benchmark profiles and 4 pilot profiles validate against ProfileRequest and the matcher's vocabulary."""
import copy

import pytest

from src.benchmarks.m76 import profiles as P
from src.benchmarks.m76.packets import scan_payload
from src.matcher import ranker


@pytest.fixture(scope="module")
def benchmark_entries():
    return P.load_profile_file(P.PROFILES_PATH)


@pytest.fixture(scope="module")
def pilot_entries():
    return P.load_profile_file(P.PILOT_PROFILES_PATH)


@pytest.fixture(scope="module")
def vocab():
    v = P._matcher_vocabulary()
    return {"slugs": P.shard_slugs(), "skill_levels": v["skill_levels"], "colleges": v["colleges"]}


def test_benchmark_set_validates(benchmark_entries):
    assert P.validate_entries(benchmark_entries) == []


def test_benchmark_set_composition_matches_protocol(benchmark_entries):
    assert len(benchmark_entries) == 12  # official scope: 10-12 profiles
    assert P.validate_benchmark_set(benchmark_entries) == []


def test_pilot_set_validates_and_is_disjoint(benchmark_entries, pilot_entries):
    assert len(pilot_entries) == 4
    assert P.validate_entries(pilot_entries, min_match_thresholds=P.PILOT_MIN_MATCH_THRESHOLDS) == []
    assert not {e["profile_id"] for e in pilot_entries} & {e["profile_id"] for e in benchmark_entries}
    assert not {e["request"]["name"] for e in pilot_entries} & {e["request"]["name"] for e in benchmark_entries}


def test_profile_text_is_not_duplicated_between_sets(benchmark_entries, pilot_entries):
    texts = [e["request"]["research_interests_text"] for e in benchmark_entries + pilot_entries]
    assert len(texts) == len(set(texts))


def test_ranker_profile_round_trips_every_field(benchmark_entries, pilot_entries):
    for entry in benchmark_entries + pilot_entries:
        profile = P.to_ranker_profile(entry)
        for key, value in entry["request"].items():
            if key in ("hard_skills", "preferences"):
                continue
            assert profile[key] == value, (entry["profile_id"], key)
        assert [s["name"] for s in profile["hard_skills"]] == [s["name"] for s in entry["request"]["hard_skills"]]
        expected = P.PILOT_MIN_MATCH_THRESHOLDS.get(entry["profile_id"], P.FORMAL_MIN_MATCH_THRESHOLD)
        assert profile["preferences"]["min_match_threshold"] == expected


def test_every_profile_builds_a_ranker_filter_context(benchmark_entries, pilot_entries):
    for entry in benchmark_entries + pilot_entries:
        ctx = ranker._filter_context(P.to_ranker_profile(entry))
        assert ctx.home_school == entry["request"]["home_school"]
        assert ctx.seeking == set(entry["request"]["seeking_type"])
        assert ctx.international_student == entry["request"]["international_student"]
        assert ctx.hide_cross_school == (not entry["request"]["include_cross_school"])


def test_profile_requests_carry_no_matcher_tokens(benchmark_entries, pilot_entries):
    # The request body is what reaches a packet. The wrapper keeps benchmark bookkeeping (profile_id, holdout),
    # which is exactly what an annotator must never see, so only the request is scanned.
    assert scan_payload([e["request"] for e in benchmark_entries]) == []
    assert scan_payload([e["request"] for e in pilot_entries]) == []
    assert any(scan_payload(e) for e in benchmark_entries), "the wrapper's bookkeeping keys must be flagged"


def test_sparse_profiles_are_actually_sparse(benchmark_entries):
    by_id = {e["profile_id"]: e["request"] for e in benchmark_entries}
    for pid in ("P02", "P12"):
        assert len(by_id[pid]["coursework"]) <= 1
        assert by_id[pid]["resume_ready"] is False
    assert by_id["P02"]["exploring"] is True
    assert len(by_id["P02"]["research_interests_text"].split()) <= 12


def test_authorship_is_recorded_and_pending(benchmark_entries):
    assert {e["authored_by"] for e in benchmark_entries} == {"claude_draft"}
    assert {e["human_review"] for e in benchmark_entries} == {"pending"}


@pytest.mark.parametrize(
    "mutate, expected",
    [
        (lambda r: r.update(experience_level="intermediate"), "experience_level"),
        (lambda r: r.update(year="first-year"), "year"),
        (lambda r: r.update(college="Made Up College"), "college"),
        (lambda r: r.update(home_school="nowhere-u"), "home_school"),
        (lambda r: r.update(seeking_type=["fellowship"]), "seeking_type"),
        (lambda r: r.update(unknown_field="x"), "silently dropped"),
        (lambda r: r["preferences"].update(min_match_threshold=25), "min_match_threshold"),
        (lambda r: r.update(search_weight=80), "search_weight"),
        (lambda r: r.update(research_interests_text="  "), "research_interests_text"),
        (lambda r: r.update(hard_skills=[{"name": "C", "level": "guru"}]), "skill level"),
        (lambda r: r.update(name="someone-else"), "name must be"),
    ],
)
def test_validation_catches_silent_defaults(benchmark_entries, vocab, mutate, expected):
    entry = copy.deepcopy(benchmark_entries[0])
    mutate(entry["request"])
    problems = P.validate_entry(
        entry, slugs=vocab["slugs"], skill_levels=vocab["skill_levels"], colleges=vocab["colleges"]
    )
    assert any(expected in p for p in problems), problems


def test_set_validation_catches_composition_drift(benchmark_entries):
    drifted = copy.deepcopy(benchmark_entries)
    drifted[0]["request"]["international_student"] = True
    assert any("international" in p for p in P.validate_benchmark_set(drifted))
    assert any("expected 12" in p for p in P.validate_benchmark_set(drifted[:11]))


def test_duplicate_ids_are_rejected(benchmark_entries):
    doubled = benchmark_entries + [copy.deepcopy(benchmark_entries[0])]
    assert any("duplicate profile_id" in p for p in P.validate_entries(doubled))


# --- thresholds: formal 0 unchanged; PX1-PX3 mirror production (D-047) ---

def test_formal_profiles_still_require_threshold_zero(benchmark_entries, pilot_entries):
    assert {e["request"]["preferences"]["min_match_threshold"] for e in benchmark_entries} == {0}
    # The formal rule is the default and is not loosened by the pilot table: pilot values fail it ...
    problems = P.validate_entries(pilot_entries)
    assert sorted({p.split(":")[0] for p in problems if "min_match_threshold" in p}) == ["PX1", "PX2", "PX3"]
    # ... and a formal profile cannot borrow a pilot value through the table either.
    assert any("no min_match_threshold is defined" in p
               for p in P.validate_entries(benchmark_entries[:1], min_match_thresholds=P.PILOT_MIN_MATCH_THRESHOLDS))


def test_pilot_thresholds_are_enforced_per_profile(pilot_entries):
    assert P.PILOT_MIN_MATCH_THRESHOLDS == {"PX1": 25, "PX2": 25, "PX3": 25, "PX4": 0}
    drifted = copy.deepcopy(pilot_entries)
    drifted[0]["request"]["preferences"]["min_match_threshold"] = 0      # PX1 back to the formal value
    drifted[3]["request"]["preferences"]["min_match_threshold"] = 25     # PX4 is not in the pilot
    problems = P.validate_entries(drifted, min_match_thresholds=P.PILOT_MIN_MATCH_THRESHOLDS)
    assert any(p.startswith("PX1:") and "must be 25" in p for p in problems)
    assert any(p.startswith("PX4:") and "must be 0" in p for p in problems)


def test_the_pilot_threshold_is_what_the_production_route_applies(pilot_entries):
    # The frontend sends no preferences; the /matches route then fills its own default. Pin the constant to it.
    from backend.routes.matches import _normalized_profile
    from backend.schemas import ProfileRequest

    request = {k: v for k, v in pilot_entries[0]["request"].items() if k != "preferences"}
    served = _normalized_profile(ProfileRequest(**request))["preferences"]["min_match_threshold"]
    assert served == P.PRODUCTION_DEFAULT_MIN_MATCH_THRESHOLD == 25


def test_pilot_profiles_carry_the_owner_review(pilot_entries):
    by_id = {e["profile_id"]: e for e in pilot_entries}
    for pid in ("PX1", "PX2", "PX3"):
        entry = by_id[pid]
        assert entry["human_review"] == "approved" and entry["authored_by"] == "claude_draft"
        assert all("not information about a real or verified student" in r["basis"] for r in entry["revisions"])
    assert by_id["PX4"]["human_review"] == "pending" and "revisions" not in by_id["PX4"]
    px1, px2, px3 = (by_id[p]["request"] for p in ("PX1", "PX2", "PX3"))
    assert px1["desired_fields"] == ["machine learning on small devices", "computer architecture", "edge computing"]
    assert {s["name"]: s["level"] for s in px1["hard_skills"]} == {"C++": "experienced", "Python": "experienced"}
    assert ranker._normalize_major(px1["major"]) == "ECE"
    assert px2["desired_fields"] == ["ecology", "animal behavior", "climate change"]
    assert (px2["experience_level"], px2["resume_ready"]) == ("beginner", False)
    assert px2["research_interests_text"] == "How climate change affects the behavior and distribution of animals."
    assert px3["major"] == "Public Health-Global Health" and px3["international_student"] is True
    assert px3["research_interests_text"] == "Nutrition and food security policy for low-income families."
