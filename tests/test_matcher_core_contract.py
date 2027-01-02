"""Regressions for the accepted, bounded Profile -> deterministic Match fixes.

Synthetic records only. Provider calls in reranking tests are replaced at their
boundary; the release gates and the production scoring weights are unchanged.
"""

import random
from collections import Counter
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import date, timedelta
from itertools import combinations, permutations

import pytest

from src import evidence as evidence_module
from src.matcher import embeddings, ranker
from src.matcher.config import MATCHER_VERSION

RELEASE_CONTRACT_TESTS = True

SERVED_TYPES = ("research", "summer_program", "internship")
SELECTIONS = [list(combo) for size in (1, 2, 3) for combo in combinations(SERVED_TYPES, size)]
BUCKETS = ("high_priority", "good_match", "reach", "low_fit")


def _profile(**overrides):
    return {
        "year": "sophomore", "major": "CS", "home_school": "uiuc",
        "seeking_type": ["research", "summer_program"],
        "hard_skills": [{"name": "Python", "level": "experienced"}],
        "resume_ready": True, "experience_level": "some", "can_cold_email": True,
        "preferences": {"min_match_threshold": 0},
        **overrides,
    }


def _opp(ident="listing", **overrides):
    return {
        "id": ident, "source_type": "campus_program", "school": "uiuc",
        "title": "Computer vision research", "opportunity_type": "research",
        "keywords": ["computer vision"], "paid": "yes", "on_campus": True,
        "eligibility": {"preferred_year": ["sophomore"], "majors": ["CS"],
                        "skills_required": ["Python"], "international_friendly": "yes"},
        "application": {"contact_method": "portal", "application_effort": "medium",
                        "application_url": "https://example.edu/apply"},
        "metadata": {"is_active": True},
        **overrides,
    }


def _result(ident, score, evidence=1):
    return ranker.MatchResult(
        opportunity_id=ident, eligibility_score=score, readiness_score=score,
        upside_score=score, final_score=score, bucket="low_fit",
        reasons_fit=[], reasons_gap=[], next_steps=[], evidence_rank=evidence,
    )


def dealt(rows):
    """The order one label lists its rows in, dealt by hand: three research
    rows, then one row of each other type, round after round; a type that runs
    out is skipped. Each type's own rows keep _stream_key order. Programs and
    offices' pages about something else are not dealt, and come last. All are
    of different people."""
    hands, last = {}, []
    for row in sorted(rows, key=ranker._stream_key):
        undealt = row.on_topic is False and not row.professor
        (last if undealt else hands.setdefault(row.opportunity_type, [])).append(row)
    research, order = hands.pop("research", []), []
    while research or any(hands.values()):
        order += [research.pop(0) for _ in range(3) if research]
        order += sorted((hand.pop(0) for hand in hands.values() if hand), key=ranker._stream_key)
    return order + last


def expected_selection_labels(single, selection):
    """What a selection must serve, derived from its single-type views alone:
    every row they show, under the label they show it with — except that the
    selection keeps one twenty-place High Priority shortlist, the first twenty
    of those rows when the types take turns. Single-type High Priority rows
    past it are Good Matches."""
    rows = [row for kind in selection for row in single[kind] if row.bucket != "low_fit"]
    kept = {row.opportunity_id for row in dealt(row for row in rows if row.bucket == "high_priority")[:20]}
    return {
        row.opportunity_id: (
            "good_match"
            if row.bucket == "high_priority" and row.opportunity_id not in kept
            else row.bucket
        )
        for row in rows
    }


def pin_scores(monkeypatch):
    """Choose each record's final score and evidence rank; the real scorer,
    type filter and banding still run around them."""
    table = {}
    score = ranker._rank_opportunity_unlocked

    def pinned(profile, opportunity, *args, **kwargs):
        result = score(profile, opportunity, *args, **kwargs)
        result.final_score, result.evidence_rank = table[result.opportunity_id]
        result.bucket = next(label for floor, label in ranker.BUCKET_THRESHOLDS if result.final_score >= floor)
        return result

    monkeypatch.setattr(ranker, "_rank_opportunity_unlocked", pinned)
    return table


@pytest.fixture(autouse=True)
def no_words_of_an_earlier_corpus(monkeypatch):
    """Equal scores go by text similarity. A test that reads the committed
    corpus leaves its word weights behind, and made these orders its own."""
    monkeypatch.setattr(embeddings, "_tfidf_vectorizer", None)
    monkeypatch.setattr(embeddings, "_tfidf_fitted", False)


@pytest.fixture
def pinned_scores(monkeypatch):
    return pin_scores(monkeypatch)


# A listing about nothing the CS profile studies, for another major.
OFF_TOPIC = {
    "title": "Renaissance painting workshop", "keywords": ["art history"],
    "eligibility": {"preferred_year": ["sophomore"], "majors": ["Art History"],
                    "skills_required": [], "international_friendly": "yes"},
}


def _generated_corpus(seed, scores):
    """Three types with independent sizes and score distributions, ties on a
    half-point grid, the type sometimes spelled the way a form sends it, and
    about a third of the rows about something else."""
    rng = random.Random(seed)
    corpus = []
    for kind in SERVED_TYPES:
        centre, spread = rng.uniform(30, 95), rng.uniform(2, 20)
        for index in range(rng.choice([0, 4, 9, 10, 14, 21, 35, 60])):
            ident = f"{kind}-{index:03}"
            spelling = rng.choice([kind, kind.replace("_", " ").title()])
            corpus.append(_opp(ident, opportunity_type=spelling, deadline=rng.choice([None, "2099-02-01"]),
                               **rng.choice([{}, {}, OFF_TOPIC])))
            score = min(100.0, max(0.0, round(rng.gauss(centre, spread) * 2) / 2))
            scores[ident] = (score, rng.choice([0, 1, 2]))
    rng.shuffle(corpus)
    return corpus


class TestDeadlineEvidenceControlsEveryScoringClaim:
    @pytest.fixture(autouse=True)
    def _clock(self, monkeypatch):
        class FixedDate(date):
            @classmethod
            def today(cls):
                return cls(2026, 3, 1)

        monkeypatch.setattr(ranker, "date", FixedDate)
        monkeypatch.setattr(evidence_module, "_today", lambda: FixedDate(2026, 3, 1))

    @pytest.mark.parametrize("marker", ["estimate_flag", "inferred_stamp", "both"])
    @pytest.mark.parametrize("days", [-27, 3, 30])
    def test_estimates_never_become_expiry_urgency_or_in_season_claims(self, marker, days):
        dateless = _opp(opportunity_type="summer_program")
        derived = deepcopy(dateless)
        derived["deadline"] = (ranker.date.today() + timedelta(days=days)).isoformat()
        if marker in {"estimate_flag", "both"}:
            derived["deadline_is_estimate"] = True
        if marker in {"inferred_stamp", "both"}:
            derived["metadata"]["inferred_fields"] = {"deadline": "estimate:award_start_date"}

        baseline = ranker.rank_opportunity(_profile(), dateless, today=ranker.date.today())
        result = ranker.rank_opportunity(_profile(), derived, today=ranker.date.today())
        assert result.final_score == baseline.final_score
        assert result.reasons_fit == baseline.reasons_fit
        assert result.reasons_gap == baseline.reasons_gap
        assert "opportunity.deadline" in result.unknowns
        assert "Verify the application deadline on the source page" in result.next_steps
        assert not any(step.startswith("Apply before deadline:") for step in result.next_steps)
        assert ranker._seasonal_multiplier(derived, today=ranker.date.today()) == 1.0

    def test_stated_past_deadline_still_penalizes_and_explains(self):
        dateless = _opp()
        expired = _opp(deadline="2026-02-01T12:00:00Z")
        base = ranker.rank_opportunity(_profile(), dateless)
        result = ranker.rank_opportunity(_profile(), expired)
        assert result.final_score == pytest.approx(base.final_score * 0.7, abs=0.1)
        assert any("Deadline has passed" in gap for gap in result.reasons_gap)
        assert "opportunity.deadline" not in result.unknowns

    def test_a_stated_deadline_two_days_past_is_a_hard_exclusion(self):
        """M05, a deliberate contract change: this used to assert `None` — the
        record stayed in the universe with only the x0.7 haircut. A deadline
        the source stated now closes the listing in target truth, and
        hard_exclusion reads the truth first. The day after the deadline is
        still inside the time-zone grace and is only penalized; an estimate
        never excludes."""
        ctx = ranker._filter_context(_profile())
        assert ranker.hard_exclusion(_opp(deadline="2026-02-27"), ctx) == "listing_closed"
        assert ranker.hard_exclusion(_opp(deadline="2026-02-28"), ctx) is None
        assert ranker.hard_exclusion(_opp(deadline="2026-02-01", deadline_is_estimate=True), ctx) is None
        # The fingerprint hashes knobs and cannot see a truth change, so the
        # base had to move with it or cached rankings keep the closed listings.
        assert int(MATCHER_VERSION.split(".")[0]) >= 19

    def test_stated_future_deadline_keeps_urgency_and_seasonal_lift(self):
        listing = _opp(opportunity_type="summer_program", deadline="2026-03-04T12:00:00Z")
        result = ranker.rank_opportunity(_profile(), listing, today=ranker.date.today())
        assert any("Deadline in 3 days" in reason for reason in result.reasons_fit)
        assert any("Summer research — in season" in reason for reason in result.reasons_fit)
        assert "opportunity.deadline" not in result.unknowns


class TestSeekingTypesAreAnUnorderedPreferenceSet:
    @pytest.mark.parametrize("opportunity_type, expected", [
        ("internship", 60.0), ("research", 100.0), ("summer_program", 100.0), ("volunteer", 30.0),
    ])
    def test_order_aliases_and_duplicates_do_not_change_affinity(self, opportunity_type, expected):
        for values in permutations(["Research", "Summer program", "research"]):
            assert ranker._type_preference_score(list(values), opportunity_type) == expected

    def test_empty_or_blank_preferences_keep_the_neutral_prior(self):
        assert ranker._type_preference_score([], "internship") == 60.0
        assert ranker._type_preference_score(["", "  "], "internship") == 60.0

    def test_the_complete_ranked_conclusion_survives_reordering(self):
        corpus = [_opp("research"), _opp("internship", opportunity_type="internship")]
        left = ranker.rank_all(_profile(seeking_type=["research", "summer_program"]), corpus)
        right = ranker.rank_all(_profile(seeking_type=["summer_program", "research", "research"]), corpus)
        assert [asdict(row) for row in left] == [asdict(row) for row in right]


class TestHighPriorityIsAStrictStableShortlist:
    @pytest.mark.parametrize("count", [0, 1, 9, 10, 19, 20, 21, 100])
    def test_equal_scores_cannot_overflow_the_twenty_places(self, count):
        rows = [_result(f"row-{i:03}", 75.0) for i in range(count)]
        ranker._assign_buckets(rows)
        assert [r.opportunity_id for r in rows if r.bucket == "high_priority"] == [
            f"row-{i:03}" for i in range(min(count, 20))
        ]
        assert all(row.bucket == "good_match" for row in rows[20:])

    def test_twentieth_boundary_uses_evidence_then_id_not_input_order(self, monkeypatch):
        rows = [_result(f"strong-{i:02}", 90.0) for i in range(19)] + [
            _result("a-legacy", 80.0, 1),
            _result("z-bound", 80.0, 2),
            _result("b-bound", 80.0, 2),
        ]
        selections = []
        for order in (rows, list(reversed(rows))):
            monkeypatch.setattr(ranker, "_iter_scored_results", lambda *args, order=order, **_kwargs: iter(map(replace, order)))
            ranked = ranker.rank_all(_profile(), [])
            selections.append([r.opportunity_id for r in ranked if r.bucket == "high_priority"])
            assert [r.opportunity_id for r in ranked if r.bucket == "good_match"] == ["z-bound", "a-legacy"]
        assert selections[0] == selections[1]
        assert selections[0][-1] == "b-bound"
        assert len(selections[0]) == 20

    @pytest.mark.parametrize("scores", [
        list(range(100, 70, -1)), [75.0] * 100,
        [70.0] * 19 + [69.9] * 10, [65.0] * 12 + [50.0] * 9 + [10.0] * 30,
    ])
    def test_quality_floor_and_ordered_cutoffs_hold_even_in_small_universes(self, scores):
        rows = [_result(f"row-{i:03}", score) for i, score in enumerate(scores)]
        high, good, reach = ranker._bucket_thresholds(len(rows), lambda index: scores[index])
        assert high >= good >= reach
        assert high >= 70 and good >= 62 and reach >= 42
        ranker._assign_buckets(rows)
        assert len([row for row in rows if row.bucket == "high_priority"]) <= 20
        assert all(row.final_score >= 70 for row in rows if row.bucket == "high_priority")

    def test_compact_and_full_universes_choose_the_same_tied_members_and_counts(self, monkeypatch):
        rows = [_result(f"row-{i:03}", 75.0, i % 3) for i in range(100)]
        rows += [_result("low", 10.0), _result("reach", 45.0), _result("good", 65.0)]
        for order in (rows, list(reversed(rows))):
            monkeypatch.setattr(ranker, "_iter_scored_results", lambda *args, order=order, **_kwargs: iter(map(replace, order)))
            full = ranker.rank_all(_profile(), [])
            compact = ranker.rank_visible_universe(_profile(), [])
            assert [asdict(r) for r in compact.visible] == [asdict(r) for r in full if r.bucket != "low_fit"]
            expected_counts = Counter(r.bucket for r in full)
            assert compact.buckets == {
                label: expected_counts[label]
                for label in ("high_priority", "good_match", "reach", "low_fit")
            }
            assert compact.buckets["high_priority"] == 20

    def test_semantic_rerank_reassigns_a_new_tied_boundary(self, monkeypatch):
        from src.matcher import embeddings

        rows = [_result(f"row-{i:03}", 100.0 - i, 2 if i == 29 else 1) for i in range(30)]
        ranker._assign_buckets(rows)
        monkeypatch.setattr(embeddings, "_has_embedding_provider", lambda: True)
        monkeypatch.setattr(embeddings, "semantic_similarity_batch", lambda q, texts: [0.75] * len(texts))
        result = ranker.semantic_rerank(
            _profile(research_interests_text="computer vision"), rows,
            {r.opportunity_id: _opp(r.opportunity_id) for r in rows}, top_k=30, semantic_weight=1.0,
        )
        assert result[0].opportunity_id == "row-029"
        assert [r.bucket for r in result] == ["high_priority"] * 20 + ["good_match"] * 10


class TestTheModelsOrderOfProfessors:
    """``with_model_order``: the professors the small model placed lead the
    research rows of the list the rules served."""

    @staticmethod
    def _listed(professors=30, programs=3):
        rows = [_program(f"prof-{n:02}", 90.0 - n, kind="research", topic_sim=0.5) for n in range(professors)]
        rows += [_program(f"prog-{n}", 80.0 - n, topic_sim=0.3) for n in range(programs)]
        ranker._assign_buckets(rows)
        return ranker.served_order(rows)

    def test_placed_professors_lead_and_hold_the_research_places(self):
        listed = self._listed()
        placed = ["prof-25", "prof-02", "prof-19"]
        out = ranker.with_model_order(listed, placed)
        research = [row for row in out if row.opportunity_type == "research"]
        assert [row.opportunity_id for row in research[:3]] == placed
        assert sorted(row.opportunity_id for row in out) == sorted(row.opportunity_id for row in listed)
        # High Priority's research rows are the placed professors and nobody else.
        high = {row.opportunity_id for row in out if row.bucket == "high_priority"}
        assert {ident for ident in high if ident.startswith("prof")} == set(placed)
        # Who loses a place is a Good Match; nobody else's label moves.
        before = {row.opportunity_id: row.bucket for row in listed}
        assert "high_priority" in {before[ident] for ident in before if ident not in high}
        assert {row.opportunity_id: row.bucket for row in out if row.opportunity_id not in high} == {
            ident: "good_match" if label == "high_priority" else label
            for ident, label in before.items() if ident not in high
        }

    def test_programs_keep_their_turns_and_the_list_its_length_limit(self):
        listed = self._listed()
        out = ranker.with_model_order(listed, [f"prof-{n:02}" for n in range(29, 9, -1)])
        high = [row for row in out if row.bucket == "high_priority"]
        assert len(high) == ranker.HIGH_PRIORITY_TARGET_COUNT
        assert high == out[:len(high)]
        assert [n for n, row in enumerate(high) if row.opportunity_type != "research"] == [3, 7, 11]

    def test_scores_stay_and_the_rules_own_list_is_untouched(self):
        listed = self._listed()
        before = deepcopy(listed)
        out = ranker.with_model_order(listed, ["prof-25", "prof-02"])
        assert listed == before
        scores = {row.opportunity_id: row.final_score for row in listed}
        assert all(row.final_score == scores[row.opportunity_id] for row in out)

    def test_a_placed_professor_is_not_called_a_different_area(self):
        mismatch = ranker.TOPIC_MISMATCH_GAP
        odd = replace(_result("odd", 60.0), bucket="good_match", off_topic=True, reasons_gap=[mismatch, "Prefers juniors"])
        left = replace(odd, opportunity_id="left", reasons_gap=[mismatch])
        rows = {row.opportunity_id: row for row in ranker.with_model_order([odd, left], ["odd"])}
        assert rows["odd"].reasons_gap == ["Prefers juniors"] and rows["odd"].off_topic is False
        assert rows["left"].reasons_gap == [mismatch] and rows["left"].off_topic is True

    def test_a_row_the_rules_held_back_takes_its_place_once_the_model_names_it(self):
        listed = self._listed(professors=18, programs=0)
        held_back = [
            _program("posting", 50.0, kind="research", on_topic=False, bucket="reach"),
            _program("own-major", 45.0, kind="research", professor="uiuc B", own_major=3, bucket="good_match"),
        ]
        out = ranker.with_model_order(ranker.served_order([*listed, *held_back]), ["posting", "own-major", "prof-04"])
        assert [(row.opportunity_id, row.bucket) for row in out[:3]] == [
            ("posting", "high_priority"), ("own-major", "high_priority"), ("prof-04", "high_priority")]

    def test_a_professor_named_from_two_departments_takes_one_place(self):
        twice = [
            _program(ident, 80.0, kind="research", professor="uiuc B", bucket="high_priority")
            for ident in ("first", "second")
        ]
        out = ranker.with_model_order([*self._listed(professors=4, programs=0), *twice], ["second", "prof-03", "first"])
        labels = {row.opportunity_id: row.bucket for row in out}
        assert [row.opportunity_id for row in out[:2]] == ["second", "prof-03"]
        assert labels["second"] == "high_priority" and labels["first"] == "good_match"
        assert out[-1].opportunity_id == "first"


def _program(ident, score, *unknowns, kind="summer_program", **fields):
    return replace(_result(ident, score), opportunity_type=kind, unknowns=list(unknowns), **fields)


class TestASummerProgramWithoutAStatedDeadlineIsNotHighPriority:
    """A deliberate contract change (owner's decision, 2026-12-30): High
    Priority is the list to act on first, and a program whose source gives no
    date, or only an estimate, gives nothing to act by. Its score stands."""

    def test_ranked_alone_it_is_a_good_match_too(self, monkeypatch):
        """Explain ranks one record by itself, off the flat floors."""
        monkeypatch.setattr(ranker, "BUCKET_THRESHOLDS", ((0, "high_priority"),))
        labels = {
            deadline: ranker.rank_opportunity(
                _profile(seeking_type=["summer_program"]), _opp("p", opportunity_type="summer_program", deadline=deadline),
            ).bucket
            for deadline in (None, "2099-02-01")
        }
        assert labels == {None: "good_match", "2099-02-01": "high_priority"}

    @pytest.mark.parametrize("listing", [
        {}, {"deadline": "2099-02-01", "deadline_is_estimate": True},
        {"deadline": "2099-02-01", "metadata": {"is_active": True, "inferred_fields": {
            "deadline": "estimate:award_start_date"}}},
    ])
    def test_it_is_a_good_match_at_the_score_a_dated_one_is_high_priority_at(self, listing, pinned_scores):
        corpus = [_opp("undated", opportunity_type="summer_program", **listing),
                  _opp("dated", opportunity_type="summer_program", deadline="2099-02-01")]
        pinned_scores.update({"undated": (95.0, 1), "dated": (75.0, 1)})
        profile = _profile(seeking_type=["summer_program"])
        for ranked in (ranker.rank_all(profile, corpus), ranker.rank_visible_universe(profile, corpus).visible):
            assert [(r.opportunity_id, r.bucket, r.final_score) for r in ranked] == [
                ("dated", "high_priority", 75.0), ("undated", "good_match", 95.0)]

    @pytest.mark.parametrize("kind", ["internship", "research", "fellowship"])
    def test_the_rule_is_for_summer_programs_only(self, kind):
        rows = [_program("undated", 95.0, "opportunity.deadline", kind=kind)]
        ranker._assign_buckets(rows)
        assert rows[0].bucket == "high_priority"

    def test_the_next_dated_program_takes_the_place(self):
        rows = [_program(f"row-{i:02}", 99.0 - i * 0.5, *(["opportunity.deadline"] if i < 12 else []))
                for i in range(60)]
        ranker._assign_buckets(rows)
        assert [r.opportunity_id for r in rows if r.bucket == "high_priority"] == [
            f"row-{i:02}" for i in range(12, 32)]
        assert all(r.bucket == "good_match" for r in rows[:12])

    def test_a_place_is_not_filled_from_below_the_types_good_cutoff(self):
        # The Good cutoff is the 31st score, 84. Four dated programs clear it;
        # the ones below it score over 70 and stay Reach.
        rows = [_program(f"row-{i:02}", 99.0 - i * 0.5, *(["opportunity.deadline"] if i < 27 else []))
                for i in range(20)]
        rows += [_program(f"row-{i:02}", 85.0 - (i - 20) * 0.1, *(["opportunity.deadline"] if i < 27 else []))
                 for i in range(20, 100)]
        _, good, _ = ranker._bucket_thresholds(len(rows), lambda index: rows[index].final_score)
        assert good == rows[30].final_score == 84.0
        ranker._assign_buckets(rows)
        assert [r.opportunity_id for r in rows if r.bucket == "high_priority"] == [f"row-{i}" for i in range(27, 31)]
        assert rows[31].final_score > 70 and rows[31].bucket == "reach"


def _professor(ident, keywords, major="Computer Science", **overrides):
    return {
        "id": ident, "title": f"Professor {ident}", "opportunity_type": "research",
        "source": "uiuc_faculty", "source_type": "faculty_research", "school": "uiuc",
        "department": f"Department of {major}", "keywords": list(keywords), "pi_name": f"Professor {ident}",
        "description_raw": "Leads a research group at the university.",
        "eligibility": {"majors": [major]}, "application": {"contact_method": "email"},
        "metadata": {"is_active": True}, **overrides,
    }


def _places(ranked, label="high_priority"):
    return [row.opportunity_id for row in ranked if row.bucket == label]


class TestHighPriorityIsAboutTheStudentsTopic:
    """Owner's decision, 2027-01-01: a program that is not about the student's
    topic takes no High Priority place, programs take at most one place in
    four, and professors qualify from the Good floor. Before it half of a
    student's first 20 rows were programs, many of them about something else."""

    STATED = {"major": "Computer Science", "research_interests_text": "computer vision", "desired_fields": ["computer vision"]}

    def _program(self, ident, **overrides):
        return _opp(ident, opportunity_type="summer_program", deadline="2099-02-01", **overrides)

    def test_professors_in_the_sixties_lead_programs_in_the_nineties_three_to_one(self, pinned_scores):
        corpus = [_professor(f"prof-{i:02}", ["computer vision"]) for i in range(30)]
        corpus += [self._program(f"program-{i:02}") for i in range(30)]
        pinned_scores.update({row["id"]: (63.0 if row["id"].startswith("prof") else 95.0, 1) for row in corpus})
        places = [ident for turn in range(5)
                  for ident in (*(f"prof-{i:02}" for i in range(turn * 3, turn * 3 + 3)), f"program-{turn:02}")]
        # An explorer's places go to the same rows; rank_all then mixes fields.
        explorer = _profile(**self.STATED, exploring=True)
        assert sorted(_places(ranker.rank_all(explorer, corpus))) == sorted(places)
        for profile in (_profile(**self.STATED), _profile(major="Computer Science")):
            ranked = ranker.rank_all(profile, corpus)
            assert _places(ranked) == places
            assert [asdict(row) for row in ranker.rank_visible_universe(profile, corpus).visible] == [
                asdict(row) for row in ranked if row.bucket != "low_fit"]

    def test_a_type_that_runs_out_leaves_its_turns_to_the_rest(self, pinned_scores):
        corpus = [_professor(f"prof-{i:02}", ["computer vision"]) for i in range(4)]
        corpus += [self._program(f"program-{i:02}") for i in range(30)]
        pinned_scores.update({row["id"]: (80.0, 1) for row in corpus})
        assert _places(ranker.rank_all(_profile(**self.STATED), corpus)) == [
            "prof-00", "prof-01", "prof-02", "program-00", "prof-03", *(f"program-{i:02}" for i in range(1, 16))]

    def test_a_program_about_something_else_is_a_reach_row_at_any_score(self, pinned_scores):
        corpus = [self._program("about-it"), self._program("about-art", **OFF_TOPIC)]
        pinned_scores.update({"about-it": (71.0, 1), "about-art": (99.0, 1)})
        for profile in (_profile(**self.STATED), _profile(major="Computer Science")):
            assert {r.opportunity_id: r.bucket for r in ranker.rank_all(profile, corpus)} == {
                "about-it": "high_priority", "about-art": "reach"}
        # An explorer asked for breadth.
        assert set(_places(ranker.rank_all(_profile(**self.STATED, exploring=True), corpus))) == {"about-it", "about-art"}

    def test_what_is_about_something_else_follows_every_row_that_is_not(self, pinned_scores):
        """Down to the last Reach row, so the first 20 hold one only when
        there is nothing else. An office's page is read as a program is."""
        corpus = [_professor(f"prof-{i:02}", ["computer vision"]) for i in range(4)]
        corpus += [self._program("vision"), self._program("art", **OFF_TOPIC), _opp("office", **OFF_TOPIC)]
        corpus += [_professor(f"far-{i:02}", [], "Physics") for i in range(14)]
        pinned_scores.update({row["id"]: (63.0, 1) for row in corpus})
        pinned_scores.update({row["id"]: (45.0, 1) for row in corpus if row["id"].startswith("far")})
        pinned_scores.update({"art": (99.0, 2), "office": (98.0, 2)})
        ranked = ranker.rank_all(_profile(**self.STATED), corpus)
        assert _places(ranked) == [f"prof-{i:02}" for i in range(4)]
        assert _places(ranked, "good_match") == ["vision"]
        assert _places(ranked, "reach") == [*(f"far-{i:02}" for i in range(14)), "art", "office"]

    def test_a_posting_is_read_by_its_text(self, pinned_scores):
        """Most carry one keyword, which names no topic."""
        corpus = [_opp(ident, title=title, keywords=["undergraduate research"], eligibility={"preferred_year": ["sophomore"]})
                  for ident, title in (("gauges", "Computer vision for river gauges"), ("letters", "Letters of a painter"))]
        pinned_scores.update({"gauges": (72.0, 1), "letters": (99.0, 1)})
        ranked = ranker.rank_all(_profile(**self.STATED), corpus)
        assert [(r.opportunity_id, r.bucket, r.on_topic) for r in ranked] == [
            ("gauges", "high_priority", True), ("letters", "reach", False)]

    def test_a_professor_two_departments_list_takes_one_place(self, pinned_scores):
        corpus = [_professor(f"prof-{i:02}", ["computer vision"]) for i in range(22)]
        corpus.append(_professor("prof-00-b", ["computer vision"], "Statistics", pi_name="Professor prof-00"))
        # Without a name nothing says that two rows are one person.
        corpus += [_professor(f"unnamed-{i}", ["computer vision"], pi_name=None) for i in range(2)]
        pinned_scores.update({row["id"]: (63.0, 1) for row in corpus})
        ranked = ranker.rank_all(_profile(**self.STATED), corpus)
        assert _places(ranked) == [f"prof-{i:02}" for i in range(20)]
        assert _places(ranked, "good_match") == ["prof-20", "prof-21", "unnamed-0", "unnamed-1", "prof-00-b"]

    def test_a_major_without_topics_gets_the_programs_open_to_every_major(self, pinned_scores):
        """Nothing here knows what a program is not about for a student of
        theatre; a list of other majors on its page says so."""
        corpus = [self._program(ident, eligibility={"majors": majors, "preferred_year": ["sophomore"]}) for ident, majors in (
            ("everyone", ["all"]), ("space", ["engineering", "physics", "all"]), ("unsaid", []), ("computing", ["Computer Science"]))]
        corpus.append(self._program("theatre", title="Theatre institute", keywords=["theatre"]))
        pinned_scores.update({row["id"]: (80.0, 1) for row in corpus})
        assert set(_places(ranker.rank_all(_profile(major="Theatre"), corpus))) == {"everyone", "theatre"}

    def test_a_program_about_the_topic_is_not_cut_by_the_other_programs_scores(self, pinned_scores):
        # A hundred others from 99 down put their own cutoffs above 72 and 65.
        corpus = [self._program(f"art-{i:03}", **OFF_TOPIC) for i in range(100)]
        corpus += [self._program(f"vision-{score}") for score in (72, 65, 45, 41)]
        pinned_scores.update({f"art-{i:03}": (99.0 - i * 0.5, 1) for i in range(100)})
        pinned_scores.update({f"vision-{score}": (float(score), 1) for score in (72, 65, 45, 41)})
        ranked = ranker.rank_all(_profile(**self.STATED), corpus)
        scores = sorted((row.final_score for row in ranked), reverse=True)
        _, good, reach = ranker._bucket_thresholds(len(scores), scores.__getitem__)
        assert good > 72 and reach > 65
        assert {row.opportunity_id: row.bucket for row in ranked if row.opportunity_id.startswith("vision")} == {
            "vision-72": "high_priority", "vision-65": "good_match", "vision-45": "reach", "vision-41": "low_fit"}

    def test_programs_are_listed_closest_to_the_topic_first(self, pinned_scores):
        corpus = [
            self._program("mostly", title="Summer institute", keywords=["computer vision", "marine biology", "economics",
                                                                        "chemistry", "civil engineering"]),
            self._program("exactly", title="Computer vision", keywords=["computer vision"]),
        ]
        pinned_scores.update({"mostly": (95.0, 2), "exactly": (72.0, 1)})
        ranked = ranker.rank_all(_profile(**self.STATED), corpus)
        assert _places(ranked) == ["exactly", "mostly"]
        assert ranked[0].topic_sim > ranked[1].topic_sim > 0

    def test_a_page_with_the_whole_topic_comes_before_one_with_a_part_of_it(self, pinned_scores):
        areas = {"part": ["signal processing"], "pieces": ["neural engineering", "signal processing"],
                 "whole": ["adaptive neural signal processing"], "second": ["radar"]}
        corpus = [_professor(ident, keywords) for ident, keywords in areas.items()]
        corpus.append(_professor("from-page", [], metadata={
            "is_active": True, "research_areas_raw": "Optics; Neural signal processing | Circuits"}))
        corpus.append(_opp("posting", title="Neural signal processing for prosthetics", keywords=["undergraduate research"]))
        pinned_scores.update({"posting": (99.0, 1), "part": (95.0, 2), "pieces": (90.0, 2), "whole": (74.0, 1),
                              "second": (73.0, 1), "from-page": (72.0, 1)})
        typed = _profile(major="Computer Science", research_interests_text="neural signal processing, radar", desired_fields=[])
        ranked = ranker.rank_all(typed, corpus)
        assert _places(ranked) == ["posting", "whole", "second", "from-page", "part", "pieces"]
        # Nor does a card about the topic say that it is about something else.
        assert not any(ranker.TOPIC_MISMATCH_GAP in row.reasons_gap for row in ranked)
        # Who typed nothing has no topic to be met in part.
        blank = ranker.rank_all(_profile(major="Computer Science", research_interests_text="", desired_fields=[]), corpus)
        assert not any(row.part_topic for row in blank)

    def test_a_professor_of_something_else_takes_no_place(self, pinned_scores, monkeypatch):
        corpus = [_professor("sees", ["computer vision"]), _professor("routes", ["computer networks"])]
        pinned_scores.update({"sees": (64.0, 1), "routes": (90.0, 2)})
        # The topic is asked of a professor whose score clears the Good floor.
        monkeypatch.setattr(ranker, "BUCKET_THRESHOLDS", ((70, "high_priority"), (20, "good_match"), (10, "reach"), (0, "low_fit")))
        ranked = ranker.rank_all(_profile(**self.STATED), corpus)
        assert [(r.opportunity_id, r.bucket) for r in ranked] == [("sees", "high_priority"), ("routes", "good_match")]

    @pytest.fixture
    def judge(self, monkeypatch):
        """on_topic of a professor read as one below the High floor, and as one from it up."""
        def judged(row, text, chips=(), major="Computer Science", **fields):
            profile = _profile(major=major, research_interests_text=text, desired_fields=list(chips), **fields)
            answers = []
            for high in (101, 1):
                monkeypatch.setattr(
                    ranker, "BUCKET_THRESHOLDS", ((high, "high_priority"), (1, "good_match"), (0, "reach"), (0, "low_fit")))
                answers.append(ranker.rank_opportunity(profile, row).on_topic)
            return answers
        return judged

    @pytest.mark.parametrize("keywords, areas, text, chips, about", [
        # A chosen field by another of its names, with no text to align.
        (["deep learning"], "", "", ["neural networks"], [True, True]),
        # One word in common, where no whole phrase of either is in the other.
        (["circuit neuroscience"], "", "neural circuits in memory", ["neural circuits in memory"], [False, True]),
        (["forest biology"], "", "reproductive biology", ["reproductive biology"], [False, True]),
        # Both words of one thing the student listed, or its only word.
        (["biology of reproductive aging"], "", "reproductive biology", ["reproductive biology"], [True, True]),
        # One word of each of two things is not one of them.
        (["forest biology"], "", "reproductive biology and forest ecology", [], [False, True]),
        (["forest biology"], "", "reproductive biology\uff0cforest ecology", [], [False, True]),
        (["quantum memory"], "", "memory", ["memory"], [True, True]),
        # Two words of a longer thing.
        (["marine mammal ecology"], "", "marine mammal acoustics", [], [True, True]),
        # Two words that name a field only together.
        (["social theory"], "", "critical social theory of music", [], [True, True]),
        # The area list on the page, where the keywords name something else.
        (["flickr30k"], "Robotics; Motion planning", "robotics", ["robotics"], [True, True]),
        # Two topics named and no keyword meets either: marked as another area.
        (["flickr30k"], "Robotics; Motion planning", "robotics, motion planning", ["robotics", "motion planning"], [False, False]),
    ])
    def test_what_makes_a_professor_on_topic(self, judge, keywords, areas, text, chips, about):
        row = _professor("p", keywords, metadata={"is_active": True, "research_areas_raw": areas})
        assert judge(row, text, chips) == about

    @pytest.mark.parametrize("department, keywords, areas, about", [
        # Another field: one word of a phrase is not its topic, the phrase is.
        ("Architecture", ["spatial design"], "", [False, False]),
        ("Architecture", ["spatial memory in museums"], "", [True, True]),
        ("Architecture", ["museums"], "Museums; Spatial memory", [True, True]),
        ("Architecture", ["museums"], "Spatial planning; Cultural memory", [False, False]),
        # A word the student typed counts alone, and from the High floor up so
        # does one that two phrases have.
        ("Engineering", ["hippocampus imaging"], "", [True, True]),
        ("Engineering", ["synaptic transistors"], "", [False, True]),
        # Words that name a field only together, or beside one that says little.
        ("Engineering", ["information theory"], "", [True, True]),
        ("Engineering", ["information systems"], "", [False, False]),
        ("Engineering", ["machine learning methods"], "", [True, True]),
        ("Engineering", ["machine tools"], "", [False, False]),
        # One word twice, and half of many other topics.
        ("Engineering", ["sex differences"], "", [False, False]),
        # The student's own field: every word.
        ("Psychology", ["spatial cognition"], "", [False, True]),
    ])
    def test_where_a_word_of_an_added_topic_counts_alone(self, judge, department, keywords, areas, about):
        added = [
            "spatial memory", "synaptic plasticity", "synaptic transmission", "information theory", "machine learning",
            "difference-in-differences",
        ]
        row = _professor("p", keywords, department, metadata={"is_active": True, "research_areas_raw": areas})
        assert judge(row, "hippocampus", ["hippocampus"], major="Psychology", added_topics=added) == about

    def test_an_added_topic_broader_than_the_typed_one_is_looked_for_whole(self, judge):
        typed = {"text": "open source software", "chips": ["open source software"], "added_topics": ["open source development"]}
        assert judge(_professor("p", ["light sources"], "Physics"), **typed) == [False, True]
        assert judge(_professor("p", ["open source development tools"], "Physics"), **typed) == [True, True]

    def test_a_phrase_that_says_no_more_than_the_typed_word_is_looked_for_as_written(self, judge):
        """"Design" says too little to be a topic's word, so "sustainable
        design" was the word "sustainable", which an accountant of sustainable
        investing has."""
        typed = {"text": "buildings with a sustainable footprint", "major": "Architecture", "added_topics": ["sustainable design", "student housing"]}
        assert judge(_professor("p", ["sustainable investing"], "Accounting"), **typed) == [False, True]
        assert judge(_professor("p", ["design of sustainable roofs"], "Engineering"), **typed) == [True, True]

    @pytest.fixture
    def pages(self, monkeypatch):
        """Word weights as if the corpus were these pages."""
        monkeypatch.setattr(embeddings, "_tfidf_vectorizer", None)
        monkeypatch.setattr(embeddings, "_tfidf_fitted", False)
        return lambda *texts: embeddings.fit_tfidf_corpus(texts)

    @pytest.mark.parametrize("added, keywords, about", [
        (["place cells", "grid cells"], ["fuel cells"], [False, False]),
        (["bird migration", "insect migration"], ["human migration"], [False, True]),
        # A field's own name, however many pages have it.
        (["maritime history", "medieval history"], ["history of medicine"], [False, True]),
    ])
    def test_a_word_many_pages_have_does_not_count_alone(self, judge, pages, added, keywords, about):
        typed = {"text": "hippocampus", "chips": ["hippocampus"], "major": "Psychology", "added_topics": added}
        row = _professor("p", keywords, "Engineering")
        assert judge(row, **typed) == [False, True]
        assert pages(*["cells in history"] * 20, "migration of birds", *["a page about nothing else"] * 400)
        assert judge(row, **typed) == about

    @pytest.mark.parametrize("added, keywords, about", [
        (["user studies", "user research"], ["user behaviour in marketing"], [False, False]),
        (["user studies", "user research"], ["user studies of maps"], [True, True]),
        (["viral pathogenesis", "fungal pathogenesis"], ["pathogenesis of psoriasis"], [False, False]),
    ])
    def test_a_word_that_names_no_topic_does_not_count_alone_however_few_pages_have_it(self, judge, added, keywords, about):
        typed = {"text": "hippocampus", "chips": ["hippocampus"], "major": "Psychology", "added_topics": added}
        assert judge(_professor("p", keywords, "Engineering"), **typed) == about

    def test_a_field_is_also_a_department_of_the_loaded_corpus(self, pages, monkeypatch):
        for name in ("_corpus_ref", "_corpus_rows", "_static_cache", "_static_texts", "_sim_matrix", "_rank_contact_cache", "_field_words"):
            monkeypatch.setattr(ranker, name, getattr(ranker, name))
        assert pages(*["epidemiology"] * 20, *["a page about nothing else"] * 400)
        answers = []
        for department in ("Engineering", "Epidemiology"):
            ranker.register_corpus([_professor("p", ["epidemiology"], department)])
            answers.append(ranker._says_little_alone("epidemiology"))
        assert answers == [True, False]

    def test_one_list_of_majors_on_every_department_of_a_school_is_not_each_ones_field(self):
        """Two medical schools file all their departments under about ten majors."""
        majors = ["Medicine", "Neuroscience", "Cell Biology", *(f"Major {n}" for n in range(7))]
        ties = {}
        for department in ("Surgery", "Neuroscience", "Cell Biology"):
            row = _professor("p", ["x"], department=f"School of Medicine \u2014 {department}", eligibility={"majors": majors})
            ties[department] = [ranker._major_tie(_profile(major=major), row, narrow=True) for major in ("Neuroscience", "Cell Biology")]
            # The score still reads the whole list.
            assert ranker._major_tie(_profile(major="Neuroscience"), row) == (3 if department == "Neuroscience" else 2)
        assert ties == {"Surgery": [0, 0], "Neuroscience": [3, 0], "Cell Biology": [0, 3]}

    def test_an_added_phrase_is_read_in_pieces_only_in_the_department_itself(self):
        """Not by everyone the medical school files under the student's major."""
        student = _profile(major="Neuroscience", research_interests_text="memory", desired_fields=["memory"],
                           added_topics=["synaptic plasticity mechanisms"])
        majors = ["Medicine", "Neuroscience", *(f"Major {n}" for n in range(8))]
        gained = {}
        for department in ("Surgery", "Neuroscience"):
            part, none = (ranker.rank_opportunity(student, _professor(
                "p", [topic], department=f"School of Medicine \u2014 {department}", eligibility={"majors": majors},
            )).final_score for topic in ("synaptic plasticity", "spatial reasoning"))
            gained[department] = part - none
        assert gained["Surgery"] == 0 < gained["Neuroscience"]

    def test_a_professor_who_names_no_added_topic_is_compared_with_the_typed_text(self):
        """Nor is a likeness to the added phrases alone given out as one to the student's interests."""
        typed = {"major": "Economics", "research_interests_text": "interest rates", "desired_fields": []}
        added = ["monetary policy rules", "inflation expectations", "central bank communication"]
        horses = _professor("p", ["policy"], "Veterinary Medicine", description_raw="Horses. Rules and policy of communication.")
        plain, with_added = (ranker.rank_opportunity(_profile(**typed, **fields), horses) for fields in ({}, {"added_topics": added}))
        assert with_added.final_score == plain.final_score
        # In the student's own department the whole text counts, and the line says whose topics they are.
        row = _professor("p", ["policy"], "Economics", description_raw="Monetary policy rules and inflation expectations.",
                         metadata={"is_active": True, "inferred_fields": {"keywords": "derived:openalex_topics"}})
        lines = [
            [line for line in ranker.rank_opportunity(_profile(**{**typed, **fields}), row).reasons_fit if " align with " in line]
            for fields in ({}, {"added_topics": added}, {"added_topics": added, "research_interests_text": "monetary policy"})
        ]
        assert lines == [[], ["Topics AI added to your interests align with topics we inferred for Professor p"],
                         ["Your research interests align with topics we inferred for Professor p"]]

    def test_a_phrase_that_says_no_more_than_the_one_typed_word_adds_nothing(self):
        """The page of an engineer of oxidative stress has the "stress" that
        was typed, and no "student stress"."""
        row = _professor("p", ["oxidative stress"], "Engineering")
        typed = {"major": "Psychology", "research_interests_text": "stress", "desired_fields": ["stress"]}
        plain, with_added = (ranker.rank_opportunity(_profile(**typed, **more), row) for more in ({}, {"added_topics": ["student stress"]}))
        assert with_added.final_score == plain.final_score

    def test_the_forms_of_a_word_are_counted_together(self, pages):
        """One page in two hundred has "cell" and another "cells": with both
        it is a word that many pages have."""
        filler = ["a page about nothing else"] * 398
        for has in (("stem cell", "stem cell"), ("stem cell", "stem cells")):
            assert pages(*has, *filler)
        assert ranker._says_little_alone("cells")
        assert pages("stem cells", "no stem", *filler)
        assert not ranker._says_little_alone("cells")

    @pytest.mark.parametrize("text, alone", [
        ("soft robotics", True), ("soft robotics for surgeons, tactile sensing, prosthetic hands", False),
    ])
    def test_only_a_short_text_is_compared_with_programs_by_itself(self, text, alone):
        """A longer one has words that any program's page prints."""
        typed = {"major": "Mechanical Engineering", "research_interests_text": text, "desired_fields": []}
        read = ranker._ProfileInterests(_profile(**typed, added_topics=["compliant grippers"]))
        assert (read.typed_program_text != read.program_text) is alone

    def test_a_list_judges_its_rows_as_one_row_is_judged(self, pages):
        """A list compares them in batches."""
        programs = {"typed": "Soft robotics for undergraduates.", "added": "Compliant grippers and textile sensors.", "other": "Art history in Rome."}
        rows = [
            *(_opp(ident, opportunity_type="summer_program", title=ident, keywords=[], deadline="2099-02-01", description_raw=text)
              for ident, text in programs.items()),
            _professor("soft", ["soft robotics"], "Mechanical Engineering"), _professor("grips", ["compliant grippers"], "Physics"),
            # It has words of the added topics and none of them whole.
            _professor("dyes", ["textile dyes", "magnetic ink"], "Physics"),
        ]
        assert pages(*(ranker._similarity_corpus(row) for row in rows), *["a page about nothing else"] * 40)
        profile = _profile(
            major="Mechanical Engineering", research_interests_text="soft robotics", desired_fields=["soft robotics"],
            added_topics=["compliant grippers", "textile sensors", "magnetic locomotion", "pneumatic fabrication"],
        )
        listed = {row.opportunity_id: row for row in ranker.rank_all(profile, rows)}
        for row in rows:
            one, same = ranker.rank_opportunity(profile, row), listed[row["id"]]
            assert (same.on_topic, same.reasons_fit) == (one.on_topic, one.reasons_fit)
            assert [same.final_score, same.topic_sim] == pytest.approx([one.final_score, one.topic_sim])

    def test_a_program_on_the_typed_topic_stays_one_when_topics_are_added(self):
        row = _opp("p", opportunity_type="summer_program", title="Robotics summer scholars", keywords=["robotics"], deadline="2099-02-01",
                   description_raw="Soft robotics for undergraduates.")
        added = [f"{first} {second}" for first in ("pneumatic", "elastomer", "compliant", "textile", "magnetic")
                 for second in ("grippers", "sensors", "locomotion", "fabrication")]
        typed = {"major": "Mechanical Engineering", "research_interests_text": "soft robotics", "desired_fields": ["soft robotics"]}
        plain, with_added = (ranker.rank_opportunity(_profile(**typed, **fields), row) for fields in ({}, {"added_topics": added}))
        assert (plain.on_topic, with_added.on_topic) == (True, True)
        assert with_added.topic_sim == plain.topic_sim

    def test_added_topics_count_as_typed_where_the_rules_cannot_read_the_text(self, judge):
        row = _professor("p", ["spatial design"], "Architecture")
        added = ["spatial memory", "synaptic plasticity"]
        assert judge(row, "\u6d77\u9a6c\u4f53", major="Psychology", added_topics=added) == [False, True]

    def test_each_added_topic_on_the_page_raises_the_score_and_comes_first(self):
        def read(**fields):
            return ranker.rank_opportunity(_profile(major="Psychology", research_interests_text="hippocampus", **fields), row)

        row = _professor("p", ["spatial memory", "place cells"], "Biology")
        added = ["spatial memory", "place cells", "synaptic plasticity"]
        plain, one, two = read(), read(added_topics=added[:1]), read(added_topics=added[:2])
        assert plain.final_score < one.final_score < two.final_score == read(added_topics=added).final_score
        assert (plain.on_topic, plain.part_topic) == (False, True) and (two.on_topic, two.part_topic) == (True, False)

    def test_the_reasons_tell_added_topics_from_what_the_student_typed(self):
        row = _professor("p", ["robotics", "motion planning", "optics"])
        typed = {"major": "Computer Science", "research_interests_text": "robotics", "desired_fields": ["robotics"]}
        fit = ranker.rank_opportunity(_profile(**typed, added_topics=["motion planning", "robot learning"]), row).reasons_fit
        assert fit[:3] == [
            "Your interest in robotics closely matches Professor p's work on robotics, motion planning, optics",
            "Matches topics AI added to your interests: motion planning",
            "Professor p (Department of Computer Science) \u2014 robotics, motion planning, optics",
        ]
        # A page that says "planning" does not name the topic.
        fit = ranker.rank_opportunity(_profile(**typed, added_topics=["motion planning"]), _professor("p", ["planning"])).reasons_fit
        assert not any(line.startswith("Matches topics AI added") for line in fit)

    def test_the_department_is_one_of_a_professors_areas(self, judge):
        row = _professor("p", ["string theory"], "Physics")
        assert judge(row, "physics", ["physics"], major="Mathematics") == [True, True]
        assert judge(row, "chemistry", ["chemistry"], major="Mathematics") == [False, False]

    def test_a_penalty_of_nothing_marks_no_one_as_another_area(self, judge, monkeypatch):
        """OFE_TOPIC_MISMATCH_PEN=1."""
        monkeypatch.setattr(ranker, "TOPIC_MISMATCH_PENALTY", 1.0)
        assert judge(_professor("p", ["computer vision"]), "computer vision, robotics") == [True, True]

    @pytest.mark.parametrize("keywords, department, about", [
        (["distributed systems"], "Computer Science", True), (["computer vision"], "Computer Science", False),
        (["ergonomics"], "Industrial and Enterprise Systems Engineering", False),
    ])
    def test_one_broad_word_is_looked_for_as_typed(self, judge, keywords, department, about):
        assert judge(_professor("p", keywords, department), "systems", ["systems"]) == [about, about]
        # Two of them are still nothing to have missed.
        typed = ranker._ProfileInterests(_profile(major="Computer Science", research_interests_text="systems, data"))
        assert ranker._topic_alignment_penalty({}, _professor("p", keywords), typed) == 1.0

    def test_one_broad_word_is_read_beside_the_major_for_programs(self):
        """"Systems" alone met systems biology and aquaculture programs."""
        for major, topic in (("Computer Science", "machine learning"), ("Biology", "genomics")):
            read = ranker._ProfileInterests(_profile(major=major, research_interests_text="systems", desired_fields=["systems"]))
            assert read.stated and read.program_text.startswith("systems, ") and topic in read.program_text
            assert read.query_text == "systems"

    @pytest.mark.parametrize("text, compared", [
        ("stress and coping in college students", "stress and coping in"),
        ("I want to build prosthetic limbs with my hands", "i to prosthetic limbs with my"),
        ("design", "design"), ("AI", "ai artificial intelligence"),
    ])
    def test_a_program_is_not_met_on_the_words_every_program_prints(self, text, compared):
        read = ranker._ProfileInterests(_profile(major="Psychology", research_interests_text=text))
        assert " ".join(read.program_text.split()).startswith(compared)
        assert "college" not in read.program_text and "hands" not in read.program_text

    def test_programs_are_compared_with_the_chosen_fields_where_the_box_is_empty(self):
        read = ranker._ProfileInterests(_profile(major="Computer Science", desired_fields=["Robotics", "Computer vision"]))
        assert (read.program_text, read.query_text) == ("computer vision, robotics", "")

    @pytest.mark.parametrize("similarity, stated, blank", [(0.04, False, False), (0.07, False, True), (0.10, True, True)])
    def test_how_close_a_program_has_to_be(self, monkeypatch, similarity, stated, blank):
        monkeypatch.setattr(ranker, "_text_similarity", lambda *_: similarity)
        row = self._program("p")
        assert ranker.rank_opportunity(_profile(**self.STATED), row).on_topic is stated
        assert ranker.rank_opportunity(_profile(major="Computer Science"), row).on_topic is blank

    def test_a_reranked_list_still_takes_turns(self, monkeypatch):
        corpus = [_professor(f"prof-{i}", ["computer vision"]) for i in range(4)] + [self._program(f"program-{i}") for i in range(4)]
        profile = _profile(**self.STATED)
        monkeypatch.setattr(embeddings, "_has_embedding_provider", lambda: True)
        monkeypatch.setattr(embeddings, "semantic_similarity_batch", lambda _query, texts, **_: [0.75] * len(texts))
        ranked = ranker.semantic_rerank(
            profile, ranker.rank_all(profile, corpus), {row["id"]: row for row in corpus}, top_k=8, semantic_weight=1.0)
        assert [row.opportunity_type == "research" for row in ranked] == [True, True, True, False, True, False, False, False]

    def test_professors_the_view_leaves_out_come_last_among_professors(self, pinned_scores):
        corpus = [_professor(f"routes-{i:02}", ["computer networks"], "Physics") for i in range(5)]
        corpus += [_professor("sees", ["computer vision"], "Bioengineering", title="Retinal prostheses")]
        pinned_scores.update({row["id"]: (60.0, 1) for row in corpus})
        pinned_scores["sees"] = (50.0, 1)
        ranked = ranker.rank_all(_profile(**self.STATED), corpus)
        assert [r.off_topic for r in ranked] == [False] + [True] * 5
        assert ranked[0].opportunity_id == "sees"

    def test_the_switch_restores_one_score_order_without_the_topic_question(self, pinned_scores, monkeypatch):
        """OFE_RESEARCH_ROWS_PER_OTHER=0."""
        monkeypatch.setattr(ranker, "RESEARCH_ROWS_PER_OTHER", 0)
        corpus = [_professor(f"prof-{i:02}", ["computer vision"]) for i in range(5)]
        corpus += [self._program(f"art-{i:02}", **OFF_TOPIC) for i in range(5)]
        corpus += [self._program(f"vision-{i:02}") for i in range(5)]
        for start, kind in ((69.0, "prof"), (95.0, "art"), (85.0, "vision")):
            pinned_scores.update({f"{kind}-{i:02}": (start - i, 1) for i in range(5)})
        ranked = ranker.rank_all(_profile(**self.STATED), corpus)
        assert [r.opportunity_id for r in ranked] == [f"{kind}-{i:02}" for kind in ("art", "vision", "prof") for i in range(5)]
        assert _places(ranked) == [f"{kind}-{i:02}" for kind in ("art", "vision") for i in range(5)]
        assert {r.on_topic for r in ranked} == {None}

    def test_the_switch_restores_the_order_of_equal_scores(self, pinned_scores, monkeypatch):
        """By id, as before. With the turns on, a page that names a topic
        comes before one that names only its field."""
        corpus = [_professor("a", []), _professor("b", ["computer vision"])]
        pinned_scores.update({"a": (63.0, 1), "b": (63.0, 1)})
        profile = _profile(major="Computer Science")
        assert [r.opportunity_id for r in ranker.rank_all(profile, corpus)] == ["b", "a"]
        monkeypatch.setattr(ranker, "RESEARCH_ROWS_PER_OTHER", 0)
        assert [r.opportunity_id for r in ranker.rank_all(profile, corpus)] == ["a", "b"]

    def test_one_record_by_itself_is_scored_and_judged_as_in_the_list(self):
        corpus = [_professor("sees", ["computer vision"]), _professor("routes", ["computer networks"], "Physics"),
                  self._program("about-it"), self._program("about-art", **OFF_TOPIC)]
        for profile in (
            _profile(**self.STATED), _profile(major="Computer Science"), _profile(**self.STATED, exploring=True),
            # Programs are compared without "college students", professors with it.
            _profile(major="Computer Science", research_interests_text="computer vision for college students"),
        ):
            for row in ranker.rank_all(profile, corpus):
                alone = ranker.rank_opportunity(profile, next(o for o in corpus if o["id"] == row.opportunity_id))
                assert (alone.final_score, alone.on_topic, alone.topic_sim, alone.off_topic) == (
                    row.final_score, row.on_topic, row.topic_sim, row.off_topic)


class TestWhenFewProfessorsMatchWhatWasTyped:
    """The student's own department follows those who do. Programs and offices
    about other things had those places (2027-01-02)."""

    TYPED = {"major": "Computer Science", "research_interests_text": "medieval poetry", "desired_fields": ["medieval poetry"]}

    @staticmethod
    def _corpus(pinned_scores, met):
        corpus = [_professor(f"met-{i:02}", ["medieval poetry"], "English") for i in range(met)]
        corpus += [
            _professor("group", ["survey methods"], "CS"),
            _professor("label", ["stochastic processes"], "Mathematics", eligibility={"majors": ["Computer Science"]}),
            _professor("own-untold", []), _professor("own-2", ["computer networks"]), _professor("own-1", ["compilers"]),
            _professor("elsewhere", ["compilers"], school="mit"), _professor("other", ["dark matter"], "Physics"),
            _opp("painting", opportunity_type="summer_program", deadline="2099-02-01", **OFF_TOPIC),
        ]
        # Under the Reach floor, where the list is made without them, or a
        # Reach row that the view leaves out.
        pinned_scores.update({row["id"]: (30.0, 1) for row in corpus})
        pinned_scores.update({row["id"]: (63.0, 1) for row in corpus if row["id"].startswith("met")})
        pinned_scores.update({"own-2": (50.0, 1), "painting": (90.0, 1)})
        return corpus

    @pytest.mark.parametrize("met, own", [
        # The closest department first, then who names a topic, then the score.
        (0, [("own-2", 3), ("own-1", 3), ("own-untold", 3), ("label", 2), ("group", 1)]),
        (14, [("own-2", 3), ("own-1", 3), ("own-untold", 3), ("label", 2), ("group", 1)]),
        # Three research rows in four of the first 20 are about what was typed.
        (15, []),
    ])
    def test_the_own_department_first_then_who_names_the_major_then_its_group(self, pinned_scores, met, own):
        corpus, profile = self._corpus(pinned_scores, met), _profile(**self.TYPED)
        ranked = ranker.rank_all(profile, corpus)
        assert _places(ranked) == [f"met-{i:02}" for i in range(met)]
        assert _places(ranked, "good_match") == [ident for ident, _ in own]
        assert [(r.opportunity_id, r.own_major) for r in ranked if r.own_major] == own
        # Listed for the major, so the view does not leave them out.
        assert not any(r.off_topic for r in ranked if r.own_major)
        assert _places(ranked, "reach") == (["painting"] if own else ["own-2", "painting"])
        universe = ranker.rank_visible_universe(profile, corpus)
        assert [asdict(row) for row in universe.visible] == [asdict(row) for row in ranked if row.bucket != "low_fit"]
        assert universe.buckets == {label: len(_places(ranked, label)) for label in universe.buckets}

    def test_who_scores_a_good_match_on_a_word_waits_behind_the_own_department(self, pinned_scores, monkeypatch):
        """"Chemical biology" is no marine biology, and Florida State's chemists
        who name it stood before its biologists, whose pages name no topic. So
        did its economists before the finance department of a student who typed
        something else. Before the other departments of the major's group,
        though, which have as little to do with what was typed."""
        closeness = {"close": 0.15, "one-word": 0.14, "by-department": 0.2}
        monkeypatch.setattr(ranker, "_chunk_similarities", lambda _text, rows, *_: [closeness.get(row["id"], 0.0) for row in rows])
        corpus = [
            _professor("neighbour", [], "Economics"), _professor("own", ["asset pricing"], "Finance"),
            # Neither is about medieval poetry by its topics.
            _professor("one-word", ["social poetry"], "Sociology"), _professor("close", ["social poetry"], "Classics"),
            # Close only because the department's name has the word.
            _professor("by-department", [], "Poetry"),
        ]
        pinned_scores.update({
            "by-department": (68.0, 1), "one-word": (67.0, 1), "neighbour": (64.0, 1), "close": (63.0, 1), "own": (40.0, 1)})
        ranked = ranker.rank_all(_profile(major="Finance", research_interests_text="medieval poetry", desired_fields=["medieval poetry"]), corpus)
        assert [row.opportunity_id for row in ranked] == ["close", "own", "one-word", "neighbour", "by-department"]
        assert {row.bucket for row in ranked} == {"good_match"}

    def test_the_groups_own_professors_with_a_word_in_common_stand_with_the_others_who_have_one(self):
        def waits(ident, major_tie, text_sim=0.0, **more):
            return _program(ident, 60.0, kind="research", professor=f"uiuc {ident}", bucket="good_match", on_topic=False,
                            major_tie=major_tie, text_sim=text_sim, **{"names_topic": True, **more})

        rows = [
            waits("group", 1), waits("group-word", 1, 0.1), waits("group-reach", 1, 0.1), waits("group-untold", 1, 0.1, names_topic=False),
            waits("elsewhere", 0, 0.12), waits("by-department", 0, 0.2, names_topic=False), waits("names-it", 2, 0.1), waits("own", 3),
            waits("joint-name", 1.5, 0.11),
        ]
        rows[2].bucket = "reach"
        ranker._list_own_major(_profile(**self.TYPED), [], None, rows)
        assert [(row.opportunity_id, row.own_major) for row in ranker.served_order(rows)] == [
            ("own", 3), ("names-it", 2), ("elsewhere", 1.5), ("joint-name", 1.5), ("group-word", 1.5),
            ("group-reach", 1), ("group", 1), ("group-untold", 1), ("by-department", 0.5)]
        assert {row.bucket for row in rows} == {"good_match"}
        # A school without a department of the major's own name.
        rows = [waits("group", 1), waits("elsewhere", 0, 0.12)]
        ranker._list_own_major(_profile(**self.TYPED), [], None, rows)
        assert [row.opportunity_id for row in ranker.served_order(rows)] == ["elsewhere", "group"]

    @pytest.mark.parametrize("change", [
        {"exploring": True}, {"seeking_type": ["summer_program"]}, {"major": "Theatre"},
        {"research_interests_text": "", "desired_fields": []},
    ])
    def test_not_for_every_student(self, pinned_scores, change):
        ranked = ranker.rank_all(_profile(**{**self.TYPED, **change}), self._corpus(pinned_scores, 0))
        assert not any(row.own_major for row in ranked)

    def test_the_switch_turns_it_off(self, pinned_scores, monkeypatch):
        monkeypatch.setattr(ranker, "RESEARCH_ROWS_PER_OTHER", 0)
        ranked = ranker.rank_all(_profile(**self.TYPED), self._corpus(pinned_scores, 0))
        assert not any(row.own_major for row in ranked)


class TestWhatTheStudentTypedIsRead:
    """2027-01-01. Professors' pages write the words; students type letters."""

    CORPUS = [
        _professor("ml", ["machine learning"]), _professor("nlp", ["natural language processing"]),
        _professor("cv", ["computer vision"]), _professor("hci", ["human-computer interaction"]),
        _professor("rl", ["reinforcement learning"]), _professor("vr", ["virtual reality"]),
        _professor("gis", ["geographic information systems"], "Geography"), _professor("os", ["operating systems"]),
    ]

    def _list(self, text, **overrides):
        profile = _profile(major="Computer Science", research_interests_text=text,
                           desired_fields=[text] if text else [], **overrides)
        return ranker.rank_all(profile, self.CORPUS)

    @pytest.mark.parametrize("typed, meant", [
        ("ML", "ml"), ("NLP", "nlp"), ("CV", "cv"), ("HCI", "hci"), ("RL", "rl"), ("VR", "vr"), ("GIS", "gis"),
        ("AR/VR", "vr"), ("VR/AR", "vr"), ("AR and VR", "vr"),
    ])
    def test_an_initialism_finds_the_professor_whose_page_writes_it_out(self, typed, meant):
        ranked = self._list(typed)
        assert ranked[0].opportunity_id == meant and ranked[0].on_topic is not False
        assert ranked[0].field_relevant and not ranked[1].field_relevant

    @pytest.mark.parametrize("letters, words", [
        ("ml", "machine learning"), ("dl", "deep learning"), ("rl", "reinforcement learning"),
        ("nlp", "natural language processing"), ("llm", "large language models"), ("llms", "large language models"),
        ("cv", "computer vision"), ("hci", "human-computer interaction"), ("vr", "virtual reality"),
        ("xr", "extended reality"), ("iot", "internet of things"), ("hpc", "high performance computing"),
        ("bci", "brain-computer interfaces"), ("gis", "geographic information systems"), ("cs", "computer science"),
        ("cfd", "computational fluid dynamics"), ("uav", "unmanned aerial vehicles"), ("uavs", "unmanned aerial vehicles"),
        ("gnc", "guidance, navigation, control systems"), ("ptsd", "posttraumatic stress disorder, trauma"),
        ("adhd", "attention deficit hyperactivity disorder"),
    ])
    def test_the_letters_count_as_the_words_and_no_more(self, letters, words):
        """A professor of something else scores the same either way: the letters
        beside their words are not a second topic to have missed."""
        assert ranker._spell_out(letters) == words
        rows = [_professor("other", ["medieval poetry"], "English"), _professor("same", [words])]
        typed, written = (
            {row.opportunity_id: (row.final_score, row.off_topic, row.on_topic) for row in ranker.rank_all(
                _profile(major="Statistics", research_interests_text=text, desired_fields=[text]), rows)}
            for text in (letters, words)
        )
        assert typed["other"] == written["other"]
        assert typed["same"][1:] == written["same"][1:]

    @pytest.mark.parametrize("major, text", [
        ("Public Health", "cv disease, health disparities"), ("Chemistry", "cv and impedance of battery electrodes"),
        ("Biomedical Engineering", "cv devices, tissue engineering"), ("Psychology", "cs and us pairing"),
        ("Pharmaceutical Sciences", "xr tablets"), ("Neuroscience", "hpc place cells"), ("Animal Science", "dl-methionine"),
        ("Electrical Engineering", "rl circuits, filters"), ("Industrial Engineering", "nonlinear programming (nlp)"),
        ("Computer Science", "cs-137 decay"), ("Computer Science", "i can send my cv"),
        ("Computer Science", "ar signaling in prostate cancer"), ("Computer Science", "html, mlops, docs"),
    ])
    def test_letters_that_mean_something_else_are_left_alone(self, major, text):
        read = ranker._ProfileInterests(_profile(major=major, research_interests_text=text, desired_fields=[text]))
        assert (read.research_text, read.desired) == (text, {text})

    @pytest.mark.parametrize("major, text, adds", [
        # A computing, mathematics or machine-building major, or a second field.
        ("Mechanical Engineering", "cv", ["computer vision"]), ("Robotics", "rl", ["reinforcement learning"]),
        ("Computational Biology", "dl", ["deep learning"]), ("Software Engineering", "cv", ["computer vision"]),
        ("Cybersecurity", "rl", ["reinforcement learning"]), ("Aeronautics and Astronautics", "cv", ["computer vision"]),
        ("Industrial and Systems Engineering", "rl", ["reinforcement learning"]),
        # Another computing word beside the letters.
        ("Biology", "cv, machine learning", ["computer vision"]), ("Biology", "cv and rl", ["computer vision", "reinforcement learning"]),
        # Letters with one meaning, in any major.
        ("Linguistics", "nlp", ["natural language processing"]), ("Psychology", "vr, ar", ["virtual reality", "augmented reality"]),
        # Typed without spaces around them, as in Chinese.
        ("Computer Science", "想做ml和nlp方向", ["machine learning", "natural language processing"]),
        # Said already, or said many times.
        ("Computer Science", "computer vision (cv)", []), ("Computer Science", "hci/" * 50 + "hci", ["human-computer interaction"]),
    ])
    def test_each_meaning_is_added_to_the_text_once(self, major, text, adds):
        read = ranker._ProfileInterests(_profile(major=major, research_interests_text=text))
        assert read.research_text == ", ".join([text, *adds])

    def test_a_second_field_can_be_the_computing_one(self):
        fields = {"major": "Biology", "secondary_interests": ["Computer Science"], "research_interests_text": "cv"}
        assert ranker._ProfileInterests(_profile(**fields)).research_text == "cv, computer vision"

    @pytest.mark.parametrize("typed, keyword, meets", [
        ("lasers", "laser physics", True), ("compiler", "compilers", True), ("soft robots", "soft robot design", True),
        ("galaxies", "galaxy formation", True), ("viral disease", "viral diseases", True), ("stem cell", "stem cells", True),
        # Two subjects, unless another word says which.
        ("language", "programming languages", False), ("securities", "food security", False), ("film", "thin films", False),
        ("languages", "language acquisition", True), ("cells", "cell biology", True), ("films", "film history", True),
        # Another word, or one that names no topic by itself.
        ("news", "new materials", False), ("genetics", "genetic counseling", False), ("systems", "system identification", False),
    ])
    def test_one_of_a_thing_is_many_of_it(self, typed, keyword, meets):
        chips = ranker._ChipMatch({typed}, ranker._word_re)
        assert chips.overlap([keyword]) == ({typed} if meets else set())

    def test_ai_meets_the_word_and_not_the_words_it_begins(self):
        profile = _profile(research_interests_text="AI")
        rows = [_professor(ident, [keyword]) for ident, keyword in (
            ("ai", "trustworthy ai"), ("aircraft", "aircraft structures"), ("aid", "foreign aid"))]
        assert [ranker._interest_bonus(profile, row) > 0 for row in rows] == [True, False, False]

    @pytest.mark.parametrize("text, query, is_ai", [
        ("AI", "ai artificial intelligence", True), ("robotics (AI, ML)", "robotics (ai artificial intelligence, ml), machine learning", True),
        ("\u5bf9AI\u82af\u7247\u611f\u5174\u8da3", "\u5bf9ai artificial intelligence\u82af\u7247\u611f\u5174\u8da3", True),
        ("machine learning (AI)", "machine learning (ai artificial intelligence)", True),
        # Written out already, so not twice.
        ("artificial intelligence (AI)", "artificial intelligence (ai)", True),
        ("artificial insemination (AI) in dairy cattle", "artificial insemination in dairy cattle", False),
        ("airway biology", "airway biology", False),
    ])
    def test_which_ai_is_artificial_intelligence(self, text, query, is_ai):
        read = ranker._ProfileInterests(_profile(major="Animal Sciences", research_interests_text=text))
        assert (read.query_text, "ai" in read.topic_stems) == (query, is_ai)

    @pytest.mark.parametrize("text", [
        "not sure yet", "Undecided", "N/A", "idk", "I don't know", "open to anything", "still exploring", "???",
        "I haven't decided", "no preference", "just looking", "whatever fits", "looking for research", "to be determined",
        "no clue", "I want research experience", "nothing specific", "anything in my major", "help me find a lab",
        "first year, want to learn", "计算机视觉", "I am not sure yet", "just looking around", "no idea, maybe something in science",
    ])
    def test_a_text_that_names_no_topic_ranks_as_a_blank_one(self, text):
        assert [asdict(row) for row in self._list(text)] == [asdict(row) for row in self._list("")]

    @pytest.mark.parametrize("major, text", [
        ("Physics", "Physics"), ("Mechanical Engineering", "mechanical engineering"), ("Mathematics", "math"),
        ("Applied Mathematics", "applied maths"), ("Computer Science", "CS"), ("Art History", "art history"),
        ("Physics", "I want to learn more about physics"), ("Artificial Intelligence", "Artificial Intelligence"),
        ("Civil and Environmental Engineering", "civil and environmental engineering"),
        # Cut short.
        ("Economics", "econ"), ("Psychology", "Psych!"), ("Biological Sciences", "bio"), ("Chemical Engineering", "chem eng"),
        ("Materials Science and Engineering", "materials"),
    ])
    def test_the_majors_own_name_is_a_topic_beside_the_major(self, major, text):
        read = ranker._ProfileInterests(_profile(major=major, research_interests_text=text, desired_fields=[text]))
        assert (read.stated, read.only_major) == (True, True)

    def test_who_types_their_majors_name_gets_those_who_print_it_then_the_department(self, pinned_scores):
        """Artificial intelligence is a major at Carnegie Mellon and no
        department; most physicists list narrower areas than physics."""
        corpus = [_professor("prints-it", ["artificial intelligence"], "Computer Science"),
                  _professor("narrower", ["planning"], "Artificial Intelligence"), _professor("elsewhere", ["painting"], "Art")]
        typed = _profile(major="Artificial Intelligence", research_interests_text="Artificial Intelligence", desired_fields=[])
        pinned_scores.update({row["id"]: (60.0, 1) for row in corpus})
        ranked = ranker.rank_all(typed, corpus)
        assert {row.opportunity_id for row in ranked if row.on_topic} == {"prints-it", "narrower"}
        assert not any(row.off_topic for row in ranked)

    def test_a_name_of_one_broad_word_counts_its_department_too(self, pinned_scores):
        """"Design" meets no area by itself, as "systems" does not."""
        corpus = [_professor("own", ["typography"], "Design"), _professor("elsewhere", ["circuit design"], "Electrical Engineering")]
        pinned_scores.update({row["id"]: (60.0, 1) for row in corpus})
        ranked = ranker.rank_all(_profile(major="Design", research_interests_text="design", desired_fields=["design"]), corpus)
        assert {row.opportunity_id for row in ranked if row.on_topic} >= {"own"}

    @pytest.mark.parametrize("major, part", [
        ("Computer Science + Education", "education"), ("Mathematics & Computer Science", "computer science"),
        ("Business + Data Science", "business"), ("Electrical Engineering and Computer Science", "electrical engineering"),
        ("Computer Science + Economics", "econ"), ("Art History", "art"),
    ])
    def test_a_part_of_the_majors_name_is_a_topic_like_any_other(self, major, part):
        read = ranker._ProfileInterests(_profile(major=major, research_interests_text=part, desired_fields=[part]))
        assert (read.stated, read.only_major) == (True, False)

    @pytest.mark.parametrize("word", [
        "sure", "unsure", "yet", "still", "maybe", "know", "idea", "ideas", "idk", "don't", "undecided", "undeclared",
        "exploring", "exploratory", "open", "any", "anything", "everything", "nothing", "something", "whatever", "none",
        "NA", "TBD", "C++",
    ])
    def test_a_word_that_names_no_topic(self, word):
        assert not ranker._names_a_topic(_profile(major="Computer Science", research_interests_text=word, desired_fields=[word]))

    @pytest.mark.parametrize("major, text", [
        ("Statistics", "Computer Science"), ("Computer Science", "AI"), ("Computer Science", "data science"),
        ("Computer Engineering", "Computer Science"), ("Computer Science", "not sure, maybe robotics"),
        ("Neuroscience", "psychology"), ("Civil and Environmental Engineering", "environmental engineering"),
        ("Computer Science + Music", "music"), ("Educational Sciences", "learning sciences"), ("Biology", "engineering"),
        ("Computer Science", "systems"), ("Undeclared / Exploring", "data"), ("Architecture", "AR"),
        # A field inside the major, which holds the major's own name.
        ("Political Science", "political theory"), ("Psychology", "social psychology"), ("Biology", "computational biology"),
        ("Economics", "development economics"), ("Mathematics", "applied math"), ("History", "history of science"),
        ("Mechanical Engineering", "mechanical design"), ("Computer Science", "cs theory"),
    ])
    def test_a_text_that_names_one_is_stated(self, major, text):
        assert ranker._ProfileInterests(_profile(major=major, research_interests_text=text)).stated


class TestAStudentWhoTypedNothingSeesTheirOwnDepartment:
    def test_own_major_then_its_group_then_no_one_else(self, monkeypatch):
        corpus = [_professor("a-econ", ["labor markets"], "Economics"), _professor("b-finance", ["asset pricing"], "Finance"),
                  _professor("c-physics", ["dark matter"], "Physics"),
                  _opp("d-anyone", title="Visiting student program", keywords=["visiting students"],
                       eligibility={"majors": ["all"], "preferred_year": ["sophomore"], "international_friendly": "yes"})]
        ranked = ranker.rank_all(_profile(major="Finance"), corpus)
        bonus = {row["id"]: ranker._empty_interest_major_bonus(_profile(major="Finance"), row) for row in corpus}
        assert bonus == {"b-finance": 11.0, "a-econ": 6.0, "c-physics": 0.0, "d-anyone": 0.0}
        order = [r.opportunity_id for r in ranked]
        assert order.index("b-finance") < order.index("a-econ") < order.index("c-physics")
        # Judged at any score, only professors of the major's group may take a place.
        monkeypatch.setattr(ranker, "BUCKET_THRESHOLDS", ((70, "high_priority"), (0, "good_match"), (0, "reach"), (0, "low_fit")))
        judged = {r.opportunity_id: r.on_topic for r in ranker.rank_all(_profile(major="Finance"), corpus)}
        assert judged == {"b-finance": True, "a-econ": True, "c-physics": False, "d-anyone": False}

    def test_a_page_that_names_only_the_field_gains_nothing_by_it(self):
        """The department's label has said it already."""
        score = {words: ranker.rank_opportunity(_profile(major="Economics"), _professor("p", words, "Economics")).final_score
                 for words in ((), ("economics",), ("economics", "labor economics"))}
        assert score[()] == score[("economics",)] < score[("economics", "labor economics")]

    def test_the_department_is_enough_where_the_labels_name_another_field(self):
        row = _professor("p", ["asset pricing"], "Finance", eligibility={"majors": ["Statistics"]})
        assert ranker._empty_interest_major_bonus(_profile(major="Finance"), row) == 11.0

    def test_another_department_that_lists_the_major_comes_second(self):
        row = _professor("p", ["galaxies"], "Astronomy", eligibility={"majors": ["Astronomy", "Physics"]})
        assert ranker._empty_interest_major_bonus(_profile(major="Physics"), row) == 8.5

    @pytest.mark.parametrize("major, department", [
        ("Earth, Atmospheric, and Planetary Sciences", "Department of Earth, Atmospheric & Planetary Sciences"),
        ("Aeronautics and Astronautics", "Department of Aeronautics & Astronautics"), ("Nursing", "College of Nursing"),
        ("Theater, Dance and Performance Studies", "Program in Theater, Dance & Performance Studies"),
    ])
    def test_a_department_is_known_by_its_name_alone(self, major, department):
        """These majors are not in the table, and 62 of them had no professor
        of their own department in the first 20 rows."""
        row = _professor("p", ["x"], department=department, eligibility={"majors": ["Something Else"]})
        assert ranker._empty_interest_major_bonus(_profile(major=major), row) == 11.0

    @pytest.mark.parametrize("major, department, tie", [
        ("Environmental Studies", "Environmental Studies Program", 3), ("Nursing (BSN)", "School of Nursing", 3),
        ("Business Economics & Public Policy", "Business Economics & Public Policy Department (Wharton)", 3),
        # Named after someone.
        ("Electrical and Computer Engineering", "Elmore Family School of Electrical & Computer Engineering", 3),
        ("Business", "D'Amore-McKim School of Business", 3), ("Communication", "Annenberg School for Communication", 3),
        ("History of Art", "Department of the History of Art", 3), ("Neuroscience", "Interdisciplinary Program in Neuroscience", 3),
        ("Computer Engineering", "Lee Family School of Electrical & Computer Engineering", 1.5),
        # The school's name beside the department's.
        ("Finance", "Finance (Lee College of Business)", 3), ("Finance", "Lee School of Business - Finance", 3),
        ("Accounting", "Lee School \u2014 Accounting", 3), ("Neurology", "School of Medicine \u2014 Neurology", 3),
        ("Dance", "School of Music, Theatre and Dance \u2014 Dance", 3), ("Theatre", "School of Music, Theatre and Dance \u2014 Music", 0),
        # Another name of the same department.
        ("Accounting", "School of Accountancy", 1), ("Classical Studies", "Department of Classics", 1),
        ("Theatre Arts", "Department of Theater", 1),
        # One of the fields a joint name joins.
        ("Dance", "Department of Theatre and Dance", 1.5), ("Business: Marketing", "Department of Marketing", 1.5),
        ("Planetary Science", "Department of Earth & Planetary Science", 1.5),
        ("Environmental Design", "Architecture (College of Environmental Design)", 1.5),
        # A word of it is not.
        ("Design", "Department of Communication Design", 0), ("History", "History of Art", 0),
        ("Management", "Department of Natural Resource Ecology and Management", 0),
        # Nor is one of the people it is named after.
        ("Craft", "Craft & Lee Department of Petroleum Engineering", 0),
    ])
    def test_a_department_by_another_name_or_by_a_joint_one(self, major, department, tie):
        row = _professor("p", ["x"], department=department, eligibility={"majors": []})
        assert ranker._major_tie(_profile(major=major), row) == tie

    def test_a_label_is_read_whole(self):
        """Cornell writes "Fiber Science & Apparel Design" on every professor of
        a college, its nutritionists too."""
        row = _professor("p", ["x"], department="Nutritional Sciences", eligibility={"majors": ["Nutrition", "Fiber Science & Apparel Design"]})
        assert [ranker._major_tie(_profile(major=major), row) for major in ("Fiber Science", "Fiber Science and Apparel Design")] == [0, 2]

    def test_the_whole_major_goes_before_a_field_it_shares(self):
        """At Austin the computer scientists, whose list has one half of
        "Electrical and Computer Engineering", stood before its own professors."""
        student = _profile(major="Electrical and Computer Engineering")
        rows = [_professor(ident, ["x"], department="Department of X", eligibility={"majors": [major]}) for ident, major in (
            ("half", "Computer Engineering"), ("whole", "Electrical & Computer Engineering"), ("group", "Electrical Engineering"))]
        lifts = [ranker._empty_interest_major_bonus(student, row) for row in rows]
        assert lifts == [7.25, 8.5, 6.0]

    def test_the_own_department_is_in_the_students_college(self):
        """The word list of Purdue's College of Science has no computing."""
        student = _profile(major="Computer Science", college="College of Science", home_school="purdue")
        lift = {field: ranker._college_affinity(student, _professor("p", ["x"], field)) for field in ("Computer Science", "Biology", "History")}
        assert lift == {"Computer Science": ranker.COLLEGE_AFFINITY_MAX, "Biology": ranker.COLLEGE_AFFINITY_MAX, "History": 0.0}

    def test_a_professor_elsewhere_who_lists_a_topic_of_the_major_may_take_a_place(self, monkeypatch):
        monkeypatch.setattr(ranker, "BUCKET_THRESHOLDS", ((70, "high_priority"), (1, "good_match"), (0, "reach"), (0, "low_fit")))
        judged = [ranker.rank_opportunity(_profile(major="Computer Science"), _professor("p", [topic], field)).on_topic
                  for topic, field in (("machine learning", "Statistics"), ("baroque music", "Music"))]
        assert judged == [True, False]

    def test_programs_are_compared_with_the_topics_of_every_field_the_student_has(self):
        row = _opp("p", opportunity_type="summer_program", deadline="2099-02-01")
        art = _opp("p", opportunity_type="summer_program", deadline="2099-02-01", **OFF_TOPIC)
        judged = [ranker.rank_opportunity(_profile(**fields), program).on_topic for fields, program in (
            ({"major": "History"}, row), ({"major": "History", "secondary_interests": ["Computer Science"]}, row),
            ({"major": "History and Computer Science"}, row), ({"major": "History and Computer Science"}, art))]
        assert judged == [False, True, True, False]

    def test_a_major_without_topics_lists_programs_that_print_its_name_first(self):
        rows = [_opp(ident, opportunity_type="summer_program", deadline="2099-02-01", title=title, keywords=[topic])
                for ident, title, topic in (("a-far", "Marine station", "marine biology"), ("z-near", "Theatre institute", "theatre"))]
        ranked = ranker.rank_all(_profile(major="Theatre"), rows)
        assert [row.opportunity_id for row in ranked] == ["z-near", "a-far"]
        assert ranked[0].topic_sim > ranked[1].topic_sim == 0

    @pytest.mark.parametrize("text, finance, economics", [
        ("", 11.0, 6.0), ("asset pricing", 0.0, 0.0),
        # The major's name is a topic, and a neighbouring department is not about it.
        ("finance", 11.0, 0.0),
    ])
    def test_typing_an_interest_ends_it(self, text, finance, economics):
        student = _profile(major="Finance", research_interests_text=text)
        rows = _professor("b-finance", ["asset pricing"], "Finance"), _professor("a-econ", ["labor markets"], "Economics")
        assert [ranker._empty_interest_major_bonus(student, row) for row in rows] == [finance, economics]

    def test_a_tie_goes_to_the_page_closest_to_what_the_student_typed(self, monkeypatch):
        """Two topics in common or five score the same. The address still
        settles a tie first, and the switch that turns the new order off takes
        the closeness out of it."""
        asked = ["protein folding", "molecular simulation", "drug design"]
        closeness = {"a-few": 0.4, "b-close": 0.5}
        monkeypatch.setattr(ranker, "_chunk_similarities", lambda _text, rows, *_: [closeness[row["id"]] for row in rows])
        student = _profile(major="Chemistry", research_interests_text=", ".join(asked))
        ranked = ranker.rank_all(student, [_professor(ident, asked) for ident in closeness])
        assert ranked[0].final_score == ranked[1].final_score
        assert [(r.opportunity_id, r.text_sim) for r in ranked] == [("b-close", 0.5), ("a-few", 0.4)]
        ranked[1].evidence_rank = ranked[0].evidence_rank + 1
        assert sorted(ranked, key=ranker.canonical_sort_key)[0].opportunity_id == "a-few"
        ranked[1].evidence_rank = ranked[0].evidence_rank
        # A page without topics is close to "research" and "computer science".
        ranked[0].names_topic = False
        assert sorted(ranked, key=ranker.canonical_sort_key)[0].opportunity_id == "a-few"
        ranked[0].names_topic = True
        monkeypatch.setattr(ranker, "RESEARCH_ROWS_PER_OTHER", 0)
        assert sorted(ranked, key=ranker.canonical_sort_key)[0].opportunity_id == "a-few"

    def test_then_to_the_department_closest_to_the_major(self, monkeypatch):
        """Economists and accountants are one group and score the same."""
        monkeypatch.setattr(ranker, "_chunk_similarities", lambda _text, rows, *_: [0.4 for _ in rows])
        student = _profile(major="Finance", research_interests_text="asset pricing")
        rows = [_professor("a-econ", ["asset pricing"], "Economics"), _professor("b-label", ["asset pricing"], "Economics",
                eligibility={"majors": ["Economics", "Finance"]}), _professor("c-own", ["asset pricing"], "Finance"),
                _opp("d-post", keywords=["asset pricing"], department="Finance", eligibility={"majors": ["Finance"]})]
        ranked = {row.opportunity_id: row for row in ranker.rank_all(student, rows)}
        assert {ident: row.major_tie for ident, row in ranked.items()} == {"a-econ": 1, "b-label": 2, "c-own": 3, "d-post": 0}
        for row in ranked.values():
            row.final_score, row.evidence_rank, row.text_sim = 70.0, 1, 0.4
        assert [row.opportunity_id for row in sorted(ranked.values(), key=ranker.canonical_sort_key)] == ["c-own", "b-label", "a-econ", "d-post"]
        ranked["a-econ"].text_sim = 0.5
        assert sorted(ranked.values(), key=ranker.canonical_sort_key)[0].opportunity_id == "a-econ"
        monkeypatch.setattr(ranker, "RESEARCH_ROWS_PER_OTHER", 0)
        assert [row.opportunity_id for row in sorted(ranked.values(), key=ranker.canonical_sort_key)] == ["a-econ", "b-label", "c-own", "d-post"]

    def test_what_stands_in_brackets_after_a_department_is_read_as_a_topic(self):
        row = _professor("p", ["oncologic pathology"], department="Department of Molecular Biomedical Sciences (Vet Med)")
        vet = ranker._ProfileInterests(_profile(major="Animal Science", research_interests_text="I want to be a vet"))
        assert ranker._area_may_match(row, vet)
        assert not ranker._area_may_match({**row, "department": "Department of Molecular Biomedical Sciences"}, vet)

    def test_the_marks_of_a_departments_name_do_not_part_two_words_of_it(self):
        row = _professor("p", ["control"], department="Department of Electrical, Computer, and Systems Engineering")
        typed = ranker._ProfileInterests(_profile(major="Computer Science", research_interests_text="computer systems"))
        assert ranker._area_may_match(row, typed)
        assert not ranker._area_may_match({**row, "department": "Department of Electrical, Computer, and Power Engineering"}, typed)

    def test_a_page_that_names_only_the_field_gives_way_to_one_that_names_a_topic(self):
        corpus = [_professor("a-field", ["computer science"]), _professor("b-topic", ["program synthesis"])]
        ranked = ranker.rank_all(_profile(major="Computer Science"), corpus)
        assert [(r.opportunity_id, r.names_topic) for r in ranked] == [("b-topic", True), ("a-field", False)]
        assert ranked[0].final_score == ranked[1].final_score

    @pytest.mark.parametrize("major, fields", [
        ("Electrical Engineering and Computer Sciences", {"ECE", "CS"}), ("Computer Science and Engineering", {"CS"}),
        ("Business: Finance, Investment, and Banking", {"ECON"}), ("Mathematics\u2014Computer Science", {"MATH", "CS"}),
        ("Philosophy-Neuroscience-Psychology", {"PHIL", "BIO", "PSYCH"}), ("Computer Science: Computer Game Design", {"CS"}),
        ("Statistics and Machine Learning", {"STAT"}), ("Computer Science and Economics", {"CS", "ECON"}),
        ("Mathematics/Economics", {"MATH", "ECON"}), ("Physics with Specialization in Astrophysics", {"PHYS"}),
        ("Computer Science (CS)", {"CS"}), ("Philosophy, Politics, and Economics", {"PHIL", "POLS", "ECON"}),
        ("Food Science & Human Nutrition", set()), ("Arts and Sciences", set()),
    ])
    def test_a_joint_major_counts_as_each_field_it_joins(self, major, fields):
        assert set(ranker._major_fields(major)) == {major.upper(), *fields}
        for field in fields:
            assert ranker._major_match_score([major], [field]) == 100.0
        assert ranker._major_match_score([major], [major]) == 100.0

    @pytest.mark.parametrize("major, fields", [
        ("Computer Science + Economics", ("CS",)), ("Accountancy + Data Science", ("ACCY",)),
        ("Statistics & Computer Science", ("CS",)), ("Materials Science and Engineering", ("MSE",)), ("CS", ("CS",)),
    ])
    def test_a_major_the_table_has_counts_as_its_group_alone(self, major, fields):
        assert ranker._major_fields(major) == fields


class TestEachTypeIsBandedOnItsOwnScores:
    """F2 (2026-09-30): the Reach cut was the 40th percentile of every ticked
    type at once, so a record's visibility and label moved with the other
    types in the selection while its own score stood still. Each type is now
    cut on its own distribution. A selection serves exactly the union of its
    single-type views, and the one thing the types share is the twenty-place
    High Priority shortlist, where they take turns (2027-01-01)."""

    def test_ticking_another_type_neither_reveals_nor_hides_a_summer_program(self, pinned_scores):
        # The production finding in miniature: thirty summer programs scoring
        # 69..40 are cut at their own p40, 51. Research rows all below 42 used
        # to drag the shared p40 down to the 42 floor and reveal nine of them;
        # internships scoring 95..76 used to push it up to 59 and hide eight.
        # The programs are about something else: one about the student's topic
        # answers to the absolute floors, not to the other programs' scores.
        corpus = []
        for kind, top, count in (
            ("summer_program", 69.0, 30), ("research", 39.0, 40), ("internship", 95.0, 20),
        ):
            for index in range(count):
                ident = f"{kind}-{index:02}"
                corpus.append(_opp(ident, opportunity_type=kind, **OFF_TOPIC))
                pinned_scores[ident] = (top - index, 1)

        def summer_rows(selection):
            return {
                row.opportunity_id: row.bucket
                for row in ranker.rank_all(_profile(seeking_type=selection), corpus)
                if row.bucket != "low_fit" and row.opportunity_id.startswith("summer")
            }

        alone = summer_rows(["summer_program"])
        assert sorted(alone) == [f"summer_program-{index:02}" for index in range(19)]
        assert summer_rows(["summer_program", "research"]) == alone
        assert summer_rows(["summer_program", "internship"]) == alone

    @pytest.mark.parametrize("seed", range(40))
    def test_every_selection_is_the_union_of_its_single_type_views(self, seed, pinned_scores):
        corpus = _generated_corpus(seed, pinned_scores)
        exploring = bool(seed % 2)
        single = {
            kind: ranker.rank_all(_profile(seeking_type=[kind], exploring=exploring), corpus)
            for kind in SERVED_TYPES
        }
        for selection in SELECTIONS:
            profile = _profile(seeking_type=selection, exploring=exploring)
            full = ranker.rank_all(profile, corpus)
            compact = ranker.rank_visible_universe(profile, corpus)
            served = {row.opportunity_id: row.bucket for row in compact.visible}
            assert set(served) == {
                row.opportunity_id
                for kind in selection
                for row in single[kind]
                if row.bucket != "low_fit"
            }
            assert served == expected_selection_labels(single, selection)
            assert [asdict(row) for row in compact.visible] == [
                asdict(row) for row in full if row.bucket != "low_fit"
            ]
            assert compact.buckets == {
                label: sum(row.bucket == label for row in full) for label in BUCKETS
            }
            assert sum(compact.buckets.values()) == sum(len(single[kind]) for kind in selection)

    def test_the_shortlist_is_the_first_twenty_nominees_across_the_selection(self, pinned_scores):
        # Alone, each type shortlists every one of its rows. Together the 42
        # nominees take turns for twenty places: three of the twelve professors,
        # then a program and an internship, four times over, each type in its
        # own order — strongest evidence first, then id. The professors score
        # lowest and still lead. The other 22 are Good Matches.
        corpus = []
        for kind, score, count in (
            ("research", 64.0, 12), ("summer_program", 80.0, 15), ("internship", 90.0, 15),
        ):
            for index in range(count):
                ident = f"{kind}-{index:02}"
                corpus.append(_opp(ident, opportunity_type=kind, deadline="2099-02-01"))
                pinned_scores[ident] = (score, index % 3)
        shortlist = [
            f"{kind}-{i:02}"
            for professors, other in (((2, 5, 8), 2), ((11, 1, 4), 5), ((7, 10, 0), 8), ((3, 6, 9), 11))
            for kind, i in (*(("research", i) for i in professors), ("summer_program", other), ("internship", other))
        ]

        for order in (corpus, corpus[::-1]):
            for kind in SERVED_TYPES:
                alone = ranker.rank_all(_profile(seeking_type=[kind]), order)
                assert {row.bucket for row in alone} == {"high_priority"}
            profile = _profile(seeking_type=list(SERVED_TYPES))
            ranked = ranker.rank_all(profile, order)
            assert [r.opportunity_id for r in ranked if r.bucket == "high_priority"] == shortlist
            assert Counter(row.bucket for row in ranked) == {"high_priority": 20, "good_match": 22}
            compact = ranker.rank_visible_universe(profile, order)
            assert [r.opportunity_id for r in compact.visible if r.bucket == "high_priority"] == shortlist
            assert compact.buckets == {"high_priority": 20, "good_match": 22, "reach": 0, "low_fit": 0}


class TestWhatTheAuditOfTheCandidateFound:
    """Three effects of the candidate's ranker changes, reproduced on the
    corpus or synthetically by an independent read-only audit."""

    def test_a_program_that_has_already_started_is_penalised_even_with_only_an_estimated_deadline(self):
        # 73 active NSF REU sites carried a past ESTIMATED deadline and a
        # start_date already behind us. _stated_deadline_date rightly refuses
        # to read urgency off the estimate — but that also lifted the 0.7
        # passed-penalty, and they took top-20 slots (#1 for a JHU biochem
        # profile). The start date is a stated field: a cycle that has begun is
        # over, whatever the estimate said.
        today = ranker.date.today()
        past_estimate = (today - timedelta(days=14)).isoformat()
        dateless = _opp(opportunity_type="summer_program")
        started = _opp(opportunity_type="summer_program", deadline=past_estimate,
                       deadline_is_estimate=True, start_date=(today - timedelta(days=60)).isoformat())
        upcoming = _opp(opportunity_type="summer_program", deadline=past_estimate,
                        deadline_is_estimate=True, start_date=(today + timedelta(days=200)).isoformat())

        base = ranker.rank_opportunity(_profile(), dateless, today=today)
        over = ranker.rank_opportunity(_profile(), started, today=today)
        ahead = ranker.rank_opportunity(_profile(), upcoming, today=today)

        assert over.final_score == pytest.approx(base.final_score * 0.7, abs=0.1)
        assert any("start date has passed" in gap for gap in over.reasons_gap)
        # An NSF row's start_date is the day its award began; the award pays
        # for several summers, and next summer's students apply now.
        award = ranker.rank_opportunity(_profile(), {**started, "source": "nsf_reu"}, today=today)
        assert award.final_score == base.final_score
        assert not any("start date has passed" in gap for gap in award.reasons_gap)
        # An estimate two weeks gone still claims nothing: no urgency, no "apply before".
        assert ahead.final_score == base.final_score
        assert not any(step.startswith("Apply before deadline:") for step in ahead.next_steps)
        assert not any("Deadline has passed" in gap for gap in over.reasons_gap)

    @pytest.mark.parametrize("days_ago, other, gone", [
        (-30, {}, False), (0, {}, False), (27, {}, False),
        (28, {}, True), (180, {}, True),
        # By then the next round is the nearer one.
        (181, {}, False),
        (60, {"is_rolling": True}, False), (60, {"deadline_is_estimate": None}, False),
    ])
    def test_an_estimated_deadline_counts_as_gone_by_four_weeks_after_it(self, days_ago, other, gone):
        today = ranker.date.today()
        fields = {"opportunity_type": "summer_program", "source": "nsf_reu"}
        row = _opp(**fields, deadline=(today - timedelta(days=days_ago)).isoformat(),
                   **{"deadline_is_estimate": True, **other})
        line = "Its estimated deadline has passed — verify if still accepting applications"
        base, ranked = ranker.rank_opportunity(_profile(), _opp(**fields)), ranker.rank_opportunity(_profile(), row)
        assert (line in ranked.reasons_gap) is gone
        if other.get("deadline_is_estimate", True):
            assert ranked.final_score == pytest.approx(base.final_score * (0.7 if gone else 1), abs=0.1)

    def test_rank_twenty_one_is_not_hidden_in_a_small_universe(self):
        # In a universe of 21–33 results the 70th percentile sits above the
        # 20th score; clamping good_match onto high_priority left rank 21 with
        # no band and hid it as low_fit.
        scores = [90.0 - 0.5 * i for i in range(21)]  # 90.0 … 80.0
        rows = [_result(f"row-{i:03}", s) for i, s in enumerate(scores)]
        ranker._assign_buckets(rows)
        assert Counter(r.bucket for r in rows)["high_priority"] == 20
        assert rows[20].bucket != "low_fit"
        assert rows[20].bucket in {"good_match", "reach"}

    def test_selected_types_are_normalised_the_same_way_in_the_hard_filter(self):
        # The candidate normalised selected types for affinity ("Research" ->
        # 100) but the hard filter still compared raw strings, so the same
        # profile could be excluded from the very listings it scored highest.
        ctx = ranker._filter_context(_profile(seeking_type=["Research", "", "  "]))
        assert ctx.seeking == {"research"}
        assert ranker.hard_exclusion(_opp(opportunity_type="research"), ctx) is None


class TestAMixedSelectionListsItsLabelsInOrder:
    """F2 follow-up, the owner's choice (2026-09-30): labels are cut per type
    and the types score on different scales, so a score-ordered mixed list put
    an internship Reach above a research Good Match. A selection now lists
    High Priority, then Good Match, then Reach. Inside a label the types take
    turns (2027-01-01); rows under the cutoff keep canonical order."""

    @pytest.mark.parametrize("seed", range(40))
    def test_labels_never_step_back_and_follow_the_scores_within_one_type(self, seed, pinned_scores):
        corpus = _generated_corpus(seed, pinned_scores)
        rank = {label: index for index, label in enumerate(BUCKETS)}
        for selection in SELECTIONS:
            profile = _profile(seeking_type=selection)
            for rows in (ranker.rank_all(profile, corpus), ranker.rank_visible_universe(profile, corpus).visible):
                assert [rank[row.bucket] for row in rows] == sorted(rank[row.bucket] for row in rows)
                for label in BUCKETS:
                    group = [row for row in rows if row.bucket == label]
                    in_order = sorted(group, key=ranker.canonical_sort_key) if label == "low_fit" else dealt(group)
                    assert [row.opportunity_id for row in group] == [row.opportunity_id for row in in_order]
                # One type alone goes by score across its labels too, but for a
                # row no place is for and one the view may leave out.
                if len(selection) == 1:
                    kept = [row for row in rows if ranker._shortlistable(row) and not row.off_topic]
                    assert kept == sorted(kept, key=ranker.canonical_sort_key)

    def test_rows_under_the_cutoff_go_by_score(self):
        rows = [_result("a", 10.0), _result("b", 30.0), _result("c", 20.0)]
        assert [row.opportunity_id for row in ranker.served_order(rows)] == ["b", "c", "a"]

    def test_a_research_good_match_comes_before_a_higher_scoring_internship_reach(self, pinned_scores):
        # Internships score higher across the board: their Reach band (71-82.5)
        # sits above research's Good Match band (65.6-66.5), the rows that the
        # shortlist has no place left for.
        corpus = []
        for kind, top, step, count in (("research", 68.0, 0.1, 80), ("internship", 95.0, 0.5, 80)):
            for index in range(count):
                ident = f"{kind}-{index:02}"
                corpus.append(_opp(ident, opportunity_type=kind))
                pinned_scores[ident] = (top - index * step, 1)
        rows = ranker.rank_visible_universe(_profile(seeking_type=["research", "internship"]), corpus).visible
        position = {row.opportunity_id: index for index, row in enumerate(rows)}
        pairs = [
            (good, reach)
            for good in rows if good.opportunity_type == "research" and good.bucket == "good_match"
            for reach in rows if reach.opportunity_type == "internship" and reach.bucket == "reach"
            if reach.final_score > good.final_score
        ]
        assert pairs, "the fixture must contain an internship Reach that outscores a research Good Match"
        assert all(position[good.opportunity_id] < position[reach.opportunity_id] for good, reach in pairs)


@pytest.mark.parametrize("major,year", [("History", "freshman"), ("Computer Science", "junior")])
def test_simplify_category_and_default_requirements_are_not_posting_claims(major, year):
    from backend.lib.public_opportunity_detail import project_public_detail

    row = _opp(source="simplify_internships", source_type="internship", opportunity_type="internship",
               eligibility={"preferred_year": ["sophomore", "junior", "senior"],
                            "majors": ["Computer Science", "Statistics", "Data Science"]},
               application={"requires_resume": "yes", "contact_method": "online"})
    profile = _profile(major=major, year=year, resume_ready=False)
    result = ranker.rank_opportunity(profile, row)
    assert result is not None
    assert {"opportunity.preferred_year", "opportunity.majors", "opportunity.resume_required"} <= set(result.unknowns)
    assert not any(line.startswith(("Accepts ", "Prefers ", "Typically targets ", "Resume required"))
                   or "is a direct match" in line for line in result.reasons_gap + result.reasons_fit)
    assert "Prepare a research-focused resume" not in result.next_steps
    if major == "Computer Science":
        assert "Your major may fit this field" in result.reasons_fit
    assert project_public_detail(row)["majors_attribution"] == "inferred"
    # Curated source statements still produce concrete advice.
    manual = ranker.rank_opportunity(profile, {**row, "id": "manual", "source": "manual"})
    assert "Resume required — prepare one before applying" in manual.reasons_gap
    assert "Prepare a research-focused resume" in manual.next_steps
    assert "opportunity.resume_required" not in manual.unknowns


def _simplify_row_as_collected(title="Software Engineering Intern"):
    from src.collectors.simplify_internships import normalize_listing

    return normalize_listing({
        "id": "0f1e2d3c-0000-4000-8000-000000000001", "company_name": "Example Robotics",
        "title": title, "url": "https://jobs.example.com/apply/1",
        "locations": ["Remote"], "active": True, "is_visible": True, "date_posted": 1759741194,
        "sponsorship": "Other", "terms": ["Summer 2027"], "category": "Software Engineering",
    })


@pytest.mark.parametrize("year", ["freshman", "sophomore", "junior", "senior", "masters", "phd", ""])
def test_simplify_listing_scores_like_the_rows_that_stored_the_assumed_class_years(year):
    """The collector stopped writing sophomore to senior on every row on
    2026-11-26. The list was our assumption, never the employer's, and the
    year layer goes on scoring against it."""
    from backend.lib.public_opportunity_detail import project_public_detail

    row = _simplify_row_as_collected()
    assert row["eligibility"]["preferred_year"] == []
    stored_before = deepcopy(row)
    stored_before["eligibility"]["preferred_year"] = ["sophomore", "junior", "senior"]
    profile = _profile(year=year, seeking_type=["internship"])
    result, before = ranker.rank_opportunity(profile, row), ranker.rank_opportunity(profile, stored_before)
    assert asdict(result) == asdict(before)
    # Nothing a student reads names the assumption, and the class years stay
    # among what to verify.
    assert "opportunity.preferred_year" in result.unknowns
    lines = " ".join(result.reasons_fit + result.reasons_gap + result.next_steps).lower()
    assert not any(word in lines for word in ("accepts", "targets", "sophomore", "junior", "senior", "undergraduates"))
    public = project_public_detail(row)
    assert public["eligibility"]["preferred_year"] == [] and public.get("preferred_year_attribution") is None


def test_simplify_class_year_assumption_is_this_source_only_and_yields_to_a_stated_list():
    row = _simplify_row_as_collected()
    score = {year: ranker.score_eligibility(_profile(year=year), row)[0]
             for year in ("freshman", "sophomore", "junior", "senior", "phd", "")}
    assert score["sophomore"] == score["junior"] == score["senior"] > score["freshman"] > score[""] > score["phd"]
    # Another source's empty list is still an unknown year for everyone.
    other = {**row, "source": "manual"}
    assert ranker.score_eligibility(_profile(year="junior"), other)[0] == ranker.score_eligibility(
        _profile(year="phd"), other)[0] < score["junior"]
    # Degree words read off the employer's requisition (Waymo) are scored as written.
    doctoral = deepcopy(row)
    doctoral["eligibility"]["preferred_year"] = ["phd"]
    assert ranker.score_eligibility(_profile(year="phd"), doctoral)[0] == score["junior"]
    assert ranker.score_eligibility(_profile(year="junior"), doctoral)[0] == score["phd"]
    # No hashed knob sees this rule, so cached rankings need the base to move.
    assert int(MATCHER_VERSION.split(".")[0]) >= 45


def test_a_simplify_title_for_phd_students_gives_an_undergraduate_no_class_year_credit():
    """A listing titled "... - PhD" was scored for a sophomore against our
    sophomore-to-senior assumption, as if the title named no level."""
    plain, doctoral = _simplify_row_as_collected(), _simplify_row_as_collected("Software Engineering Intern - PhD")
    sophomore, phd = (_profile(year=year, seeking_type=["internship"]) for year in ("sophomore", "phd"))
    full_credit = ranker.score_eligibility(sophomore, plain)[0]
    no_credit = ranker.score_eligibility(phd, plain)[0]
    assert full_credit > no_credit
    score, fit, gap = ranker.score_eligibility(sophomore, doctoral)
    assert score == no_credit
    assert "Typically targets phd" in gap and not any(line.startswith("Accepts ") for line in fit)
    assert ranker.score_eligibility(phd, doctoral)[0] == full_credit
    # The title states the level, so it is no longer among what to verify.
    assert "opportunity.preferred_year" not in ranker.rank_opportunity(sophomore, doctoral).unknowns
    # A title naming no level scores exactly as before, on the assumption.
    stored_before = deepcopy(plain)
    stored_before["eligibility"]["preferred_year"] = ["sophomore", "junior", "senior"]
    result = ranker.rank_opportunity(sophomore, plain)
    assert asdict(result) == asdict(ranker.rank_opportunity(sophomore, stored_before))
    assert "opportunity.preferred_year" in result.unknowns


@pytest.mark.parametrize("title, told_accepted", [
    ("Software Engineering Intern - PhD", {"phd"}),
    ("Software Engineering Intern - Master's", {"masters"}),
    ("Product Management MBA Intern", {"masters"}),
    ("Research Intern - MS/PhD", {"masters", "phd"}),
    ("Graduate Student Researcher Intern", {"masters", "phd"}),
    ("Hardware Intern - BS/MS", {"freshman", "sophomore", "senior", "masters"}),
    ("Software Intern (Undergraduate / Graduate)", {"freshman", "sophomore", "senior", "masters", "phd"}),
])
def test_a_graduate_student_is_told_accepted_only_where_the_list_names_their_level(title, told_accepted):
    """A master's student read "Accepts masters students" on a listing whose
    title says PhD only, and a PhD student the same on a Master's or MBA one."""
    row = _simplify_row_as_collected(title)
    read = {year: ranker.score_eligibility(_profile(year=year, seeking_type=["internship"]), row)
            for year in ("freshman", "sophomore", "senior", "masters", "phd")}
    for year, (_, fit, gap) in read.items():
        accepts = [line for line in fit if line.startswith("Accepts ")]
        assert accepts == ([f"Accepts {year} students"] if year in told_accepted else []), year
        # On another graduate level nothing is said about the class year, either way.
        if year in ("masters", "phd"):
            assert not any("targets" in line or "undergraduates" in line for line in gap), year
    # The sentence is all that changes: the year layer's credit across
    # graduate levels is as it was.
    assert read["masters"][0] == read["phd"][0]
    # No hashed knob sees a reason line, so cached rankings need the base to move.
    assert int(MATCHER_VERSION.split(".")[0]) >= 46


def test_the_accepts_line_is_unchanged_for_undergraduates_and_configured_programs():
    stated = _opp(source="example_postings")
    stated["eligibility"]["preferred_year"] = ["sophomore", "junior"]
    assert "Accepts sophomore students" in ranker.score_eligibility(_profile(), stated)[1]
    _, fit, gap = ranker.score_eligibility(_profile(year="phd"), stated)
    assert not any(line.startswith("Accepts ") for line in fit)
    assert "For undergraduates — not a graduate-level opening" in gap
    # A campus program spec's class years are our configuration: its hedged
    # line names the student's year, not the program's terms, and stays.
    configured = _opp(source="example_research_programs")
    configured["eligibility"]["preferred_year"] = ["phd"]
    for year in ("masters", "phd"):
        _, fit, _ = ranker.score_eligibility(_profile(year=year), configured)
        assert f"Your class year ({year}) may fit this program" in fit
        assert not any(line.startswith("Accepts ") for line in fit)
