"""Tests for src.saved_searches.filter — the cron-side filter port.

These tests are the *only* defence against silent drift between the
frontend filter logic (frontend/src/app/results/page.tsx) and the
cron-side Python port. If the frontend gains a new filter dimension and
the port doesn't, saved searches start producing stale match-sets and
the user gets either missing or spurious "new match" notifications —
neither is caught by any other test.

Each filter dimension gets its own class; helper rows are intentionally
small so the asserts read like a truth table.
"""

from __future__ import annotations

import os
import sys
from datetime import date, timedelta

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from src.saved_searches.filter import (
    _matches_query,
    _served_query_fields,
    days_until,
    filter_opportunities,
    match_filter,
    matching_ids,
)

EMPTY_FILTERS: dict = {
    "paid": "",
    "intl": "",
    "source": "",
    "onCampus": "",
    "deadline": "",
    "minScore": 0,
}


def _opp(**overrides) -> dict:
    base = {
        "id": "opp-1",
        "title": "Software Engineering Intern",
        "organization": "Acme Robotics",
        "department": "ECE",
        "description_clean": "Build computer vision pipelines for autonomous systems.",
        "paid": "yes",
        "on_campus": True,
        "deadline": (date.today() + timedelta(days=5)).isoformat(),
        "source": "uiuc_faculty",
        "source_type": "campus_program",
        "keywords": ["machine learning", "robotics"],
        "eligibility": {"international_friendly": "yes"},
    }
    base.update(overrides)
    return base


class TestDaysUntil:
    def test_future_date(self):
        future = (date.today() + timedelta(days=10)).isoformat()
        assert days_until(future) == 10

    def test_today_is_zero(self):
        assert days_until(date.today().isoformat()) == 0

    def test_past_is_negative(self):
        past = (date.today() - timedelta(days=3)).isoformat()
        assert days_until(past) == -3

    def test_none_returns_none(self):
        assert days_until(None) is None
        assert days_until("") is None

    def test_malformed_returns_none(self):
        assert days_until("not-a-date") is None
        assert days_until("2026-13-99") is None

    def test_accepts_extended_iso_date_time(self):
        future = (date.today() + timedelta(days=2)).isoformat()
        assert days_until(f"{future}T12:00:00Z") == 2


class TestMatchFilterPaid:
    def test_empty_passes_everything(self):
        assert match_filter(_opp(paid="yes"), EMPTY_FILTERS) is True
        assert match_filter(_opp(paid="no"), EMPTY_FILTERS) is True
        assert match_filter(_opp(paid="unknown"), EMPTY_FILTERS) is True

    def test_paid_yes_includes_stipend(self):
        f = {**EMPTY_FILTERS, "paid": "yes"}
        assert match_filter(_opp(paid="yes"), f) is True
        assert match_filter(_opp(paid="stipend"), f) is True
        assert match_filter(_opp(paid="no"), f) is False
        assert match_filter(_opp(paid="unknown"), f) is False

    def test_paid_no_includes_unknown_and_missing(self):
        f = {**EMPTY_FILTERS, "paid": "no"}
        assert match_filter(_opp(paid="no"), f) is True
        assert match_filter(_opp(paid="unknown"), f) is True
        assert match_filter(_opp(paid=None), f) is True
        assert match_filter(_opp(paid="yes"), f) is False


class TestMatchFilterIntl:
    def test_intl_yes_requires_friendly(self):
        f = {**EMPTY_FILTERS, "intl": "yes"}
        assert match_filter(_opp(eligibility={"international_friendly": "yes"}), f) is True
        assert match_filter(_opp(eligibility={"international_friendly": "no"}), f) is False
        assert match_filter(_opp(eligibility={}), f) is False

    def test_intl_empty_includes_everyone(self):
        assert match_filter(_opp(eligibility={"international_friendly": "no"}), EMPTY_FILTERS) is True


class TestMatchFilterSource:
    def test_source_exact_match(self):
        f = {**EMPTY_FILTERS, "source": "uiuc_faculty"}
        assert match_filter(_opp(source="uiuc_faculty"), f) is True
        assert match_filter(_opp(source="nsf_reu"), f) is False

    def test_empty_passes_everything(self):
        assert match_filter(_opp(source="nsf_reu"), EMPTY_FILTERS) is True
        assert match_filter(_opp(source=None), EMPTY_FILTERS) is True


class TestMatchFilterOnCampus:
    def test_on_campus_yes(self):
        f = {**EMPTY_FILTERS, "onCampus": "yes"}
        assert match_filter(_opp(on_campus=True), f) is True
        assert match_filter(_opp(on_campus=False), f) is False
        assert match_filter(_opp(on_campus=None), f) is False

    def test_on_campus_no(self):
        f = {**EMPTY_FILTERS, "onCampus": "no"}
        assert match_filter(_opp(on_campus=False), f) is True
        assert match_filter(_opp(on_campus=None), f) is False
        assert match_filter(_opp(on_campus=True), f) is False


class TestMatchFilterDeadline:
    def test_deadline_passed(self):
        f = {**EMPTY_FILTERS, "deadline": "passed"}
        past = (date.today() - timedelta(days=1)).isoformat()
        future = (date.today() + timedelta(days=5)).isoformat()
        assert match_filter(_opp(deadline=past), f) is True
        assert match_filter(_opp(deadline=future), f) is False
        assert match_filter(_opp(deadline=None), f) is False

    def test_deadline_within_7(self):
        f = {**EMPTY_FILTERS, "deadline": "7"}
        soon = (date.today() + timedelta(days=3)).isoformat()
        later = (date.today() + timedelta(days=10)).isoformat()
        past = (date.today() - timedelta(days=1)).isoformat()
        assert match_filter(_opp(deadline=soon), f) is True
        assert match_filter(_opp(deadline=later), f) is False
        assert match_filter(_opp(deadline=past), f) is False
        assert match_filter(_opp(deadline=None), f) is False

    def test_today_counted_as_within_window(self):
        f = {**EMPTY_FILTERS, "deadline": "7"}
        today = date.today().isoformat()
        assert match_filter(_opp(deadline=today), f) is True

    def test_estimated_dates_never_match_any_calendar_window(self):
        today = date.today()
        for evidence in ({"deadline_is_estimate": True},
                         {"metadata": {"inferred_fields": {"deadline": "estimate:award"}}}):
            for value, offset in (("passed", -10), ("7", 7), ("14", 14), ("30", 30)):
                row = _opp(deadline=(today + timedelta(days=offset)).isoformat())
                assert match_filter(row, {"deadline": value})
                assert not match_filter({**row, **evidence}, {"deadline": value})
                assert match_filter({**row, **evidence, "is_rolling": True}, {"deadline": "rolling"})

    def test_faculty_contact_never_matches_any_deadline_facet(self):
        soon = (date.today() + timedelta(days=3)).isoformat()
        past = (date.today() - timedelta(days=3)).isoformat()
        for value, deadline in (("7", soon), ("30", soon), ("passed", past)):
            filters = {**EMPTY_FILTERS, "deadline": value}
            faculty = _opp(
                source_type="faculty_research",
                deadline=deadline,
                is_rolling=True,
            )
            assert match_filter(faculty, filters) is False

    def test_rolling_selects_rolling_records_only(self):
        """The value the digest cron would otherwise wave through.

        'rolling' reads is_rolling, not deadline, so the int(want) fallthrough
        below it raised ValueError and returned True — a saved search for
        "open now" silently matched every record in the corpus, and the digest
        emailed the user the whole database as "new matches".
        """
        f = {**EMPTY_FILTERS, "deadline": "rolling"}
        assert match_filter(_opp(is_rolling=True), f) is True
        assert match_filter(_opp(is_rolling=False), f) is False
        assert match_filter(_opp(), f) is False  # field absent entirely

    def test_rolling_ignores_the_deadline_field(self):
        f = {**EMPTY_FILTERS, "deadline": "rolling"}
        past = (date.today() - timedelta(days=30)).isoformat()
        assert match_filter(_opp(is_rolling=True, deadline=past), f) is True
        assert match_filter(_opp(is_rolling=True, deadline=None), f) is True


class TestMatchFilterCombinations:
    def test_poisoned_faculty_contact_never_satisfies_positive_opening_facets(self):
        faculty = _opp(
            source_type="faculty_research",
            paid="yes",
            on_campus=True,
            eligibility={"international_friendly": "yes"},
        )
        assert match_filter(faculty, {**EMPTY_FILTERS, "paid": "yes"}) is False
        assert match_filter(faculty, {**EMPTY_FILTERS, "intl": "yes"}) is False
        assert match_filter(faculty, {**EMPTY_FILTERS, "onCampus": "yes"}) is False
        assert match_filter(faculty, {**EMPTY_FILTERS, "onCampus": "no"}) is False
        # "Unpaid / not disclosed" intentionally includes unknown pay; a
        # faculty profile is unknown, never promoted to a positive paid fact.
        assert match_filter(faculty, {**EMPTY_FILTERS, "paid": "no"}) is True

    def test_all_filters_must_pass_aand_logic(self):
        f = {**EMPTY_FILTERS, "paid": "yes", "onCampus": "yes", "source": "uiuc_faculty"}
        assert match_filter(_opp(paid="yes", on_campus=True, source="uiuc_faculty"), f) is True
        assert match_filter(_opp(paid="no", on_campus=True, source="uiuc_faculty"), f) is False
        assert match_filter(_opp(paid="yes", on_campus=False, source="uiuc_faculty"), f) is False
        assert match_filter(_opp(paid="yes", on_campus=True, source="nsf_reu"), f) is False

    def test_min_score_is_ignored_even_when_set(self):
        f = {**EMPTY_FILTERS, "minScore": 99}
        assert match_filter(_opp(), f) is True


class TestQuerySearch:
    def test_query_against_title(self):
        results = filter_opportunities([_opp(title="Computer Vision Internship")], EMPTY_FILTERS, "computer vision")
        assert len(results) == 1

    def test_query_against_organization(self):
        results = filter_opportunities([_opp(organization="Acme Robotics")], EMPTY_FILTERS, "robotics")
        assert len(results) == 1

    def test_query_against_keywords(self):
        results = filter_opportunities([_opp(keywords=["machine learning", "nlp"])], EMPTY_FILTERS, "nlp")
        assert len(results) == 1

    def test_query_against_description(self):
        results = filter_opportunities(
            [_opp(description_clean="Build autonomous robotics systems.", description_raw=None)],
            EMPTY_FILTERS,
            "autonomous",
        )
        assert len(results) == 1

    def test_query_falls_back_to_description_raw(self):
        opp = _opp()
        opp["description_clean"] = None
        opp["description_raw"] = "Working with quantum systems."
        assert len(filter_opportunities([opp], EMPTY_FILTERS, "quantum")) == 1

    def test_query_no_match_excludes(self):
        results = filter_opportunities([_opp(title="Software Engineering")], EMPTY_FILTERS, "xenobiology")
        assert results == []

    def test_query_case_insensitive(self):
        results = filter_opportunities([_opp(title="Machine Learning Researcher")], EMPTY_FILTERS, "MACHINE")
        assert len(results) == 1

    def test_empty_query_matches_everything(self):
        results = filter_opportunities([_opp(title="Anything")], EMPTY_FILTERS, "")
        assert len(results) == 1

    def test_query_combines_with_filters(self):
        f = {**EMPTY_FILTERS, "paid": "yes"}
        opps = [
            _opp(id="a", title="ML role", paid="yes"),
            _opp(id="b", title="ML role", paid="no"),
            # Its keywords must be cleared too: the fixture default tags every
            # record "machine learning", which "ML" now legitimately matches.
            _opp(id="c", title="Bio role", paid="yes", keywords=["ecology"],
                 description_clean="Field sampling in salt marshes."),
        ]
        ids = matching_ids(opps, f, "ML")
        assert ids == ["a"]


class TestMatchFilterDefensive:
    def test_missing_eligibility_does_not_crash(self):
        opp = _opp()
        del opp["eligibility"]
        assert match_filter(opp, {**EMPTY_FILTERS, "intl": "yes"}) is False

    def test_non_dict_eligibility_does_not_crash(self):
        opp = _opp(eligibility="not a dict")
        assert match_filter(opp, {**EMPTY_FILTERS, "intl": "yes"}) is False

    def test_malformed_deadline_filter_value_passes_safely(self):
        f = {**EMPTY_FILTERS, "deadline": "garbage"}
        assert match_filter(_opp(), f) is True


class TestFilterOpportunities:
    def test_preserves_input_order(self):
        opps = [
            _opp(id="a", paid="yes"),
            _opp(id="b", paid="yes"),
            _opp(id="c", paid="yes"),
        ]
        out = filter_opportunities(opps, {**EMPTY_FILTERS, "paid": "yes"})
        assert [o["id"] for o in out] == ["a", "b", "c"]

    def test_empty_input_returns_empty(self):
        assert filter_opportunities([], EMPTY_FILTERS) == []

    def test_no_filter_matches_passes_through(self):
        opps = [_opp(id="a"), _opp(id="b")]
        out = filter_opportunities(opps, EMPTY_FILTERS)
        assert len(out) == 2


class TestWebAddressesAreNotSearched:
    """M104: the digest reads the words a student can read, as the results
    page does, so a URL or bare domain in the description matches nothing."""

    LINKED = "Details at https://croy.web.engr.illinois.edu/ and go.illinois.edu/FGSRP."

    def test_a_web_address_in_the_description_matches_nothing(self):
        opp = _opp(title="Robot Perception Lab", organization="Example University",
                   keywords=["robotics"], description_clean=self.LINKED)
        for query in ("illinois.edu", "illinois", "https", "croy", "fgsrp", "edu"):
            assert _matches_query(opp, query) is False, query
        assert _matches_query(opp, "details") is True

    def test_a_word_beside_the_address_still_matches(self):
        opp = _opp(description_clean="Field work across Illinois prairies; apply at go.illinois.edu/prairie.")
        assert _matches_query(opp, "illinois") is True
        assert _matches_query(opp, "illinois.edu") is False

    def test_the_title_and_organization_still_match(self):
        titled = _opp(title="Illinois Robotics Scholars", description_clean=self.LINKED)
        organized = _opp(organization="University of Illinois", description_clean=self.LINKED)
        assert _matches_query(titled, "illinois") is True
        assert _matches_query(organized, "illinois") is True

    def test_the_description_raw_fallback_is_read_the_same_way(self):
        opp = _opp(description_clean=None, description_raw=self.LINKED)
        assert _matches_query(opp, "illinois.edu") is False

    def test_the_digest_and_the_results_page_agree(self):
        from backend.routes.matches import _match_view_row

        for text in (self.LINKED, "M.Phil and ASP.NET at lbl.gov's scintillator.lbl.gov site."):
            listing = _opp(source="example_board", source_type="campus_program", description_clean=text)
            assert _served_query_fields(listing)[3] == _match_view_row(listing).description


class TestMatchingIds:
    def test_returns_ids_only(self):
        opps = [_opp(id="opp-1"), _opp(id="opp-2")]
        assert matching_ids(opps, EMPTY_FILTERS) == ["opp-1", "opp-2"]

    def test_skips_opps_without_id(self):
        opps = [_opp(id="a"), {**_opp(), "id": None}, _opp(id="c")]
        assert matching_ids(opps, EMPTY_FILTERS) == ["a", "c"]

    def test_coerces_int_ids_to_string(self):
        opps = [_opp(id=42)]
        assert matching_ids(opps, EMPTY_FILTERS) == ["42"]


class TestTheDigestMatchesWhatTheSiteShowed:
    """The results page tells a student their search is "(also matching:
    machine learning)". The emailed digest used the bare token, so a saved
    "nlp" matched 37 records by mail against 324 on the site."""

    def test_an_abbreviation_finds_what_it_stands_for(self):
        opp = _opp(title="Robotics lab", keywords=["machine learning"],
                   description_clean="")
        assert _matches_query(opp, "ml") is True

    def test_an_unrelated_abbreviation_still_does_not_match(self):
        opp = _opp(title="Robotics lab", keywords=["machine learning"],
                   description_clean="")
        assert _matches_query(opp, "nlp") is False

    def test_the_digest_and_the_route_expand_identically(self):
        """One alias table. A second copy is how the two drifted apart."""
        from backend.routes.matches import expand_search_aliases as route_expand
        from src.matcher.ranker import expand_search_aliases as shared_expand

        assert route_expand is shared_expand
        for query in ("ml", "ai", "nlp", "hci", "cs", "ml robotics"):
            assert shared_expand(query) == route_expand(query)


class TestTheSavedScopeIsTheMatchViews:
    """filters.scope was saved and restored on /results but ignored here, so a
    campus-scoped search counted every other campus's record as new."""

    SCOPED = {**EMPTY_FILTERS, "scope": "campus"}

    def _listing(self, opportunity_id: str, **overrides) -> dict:
        return _opp(id=opportunity_id, source_type="campus_program", **overrides)

    def test_a_campus_scope_keeps_only_the_students_own_school(self):
        opps = [
            self._listing("here", school="uiuc"),
            self._listing("there", school="ucb"),
            self._listing("national"),
        ]
        assert matching_ids(opps, self.SCOPED, home_school="uiuc") == ["here"]
        assert matching_ids(opps, self.SCOPED, home_school="ucb") == ["there"]

    def test_an_open_scope_drops_campus_only_records(self):
        opps = [
            self._listing("open", audience="open"),
            self._listing("unknown", audience="unknown"),
            self._listing("campus", audience="campus"),
        ]
        assert matching_ids(opps, {**EMPTY_FILTERS, "scope": "open"}) == ["open", "unknown"]

    def test_the_scope_reads_the_card_not_the_stored_record(self):
        """The view reads the card: a faculty profile's says audience
        'unknown', and an unreviewed record's carries none at all."""
        faculty = _opp(id="faculty", source_type="faculty_research", audience="campus")
        unreviewed = _opp(id="unreviewed", source_type=None, audience="open")
        assert matching_ids(
            [faculty, unreviewed], {**EMPTY_FILTERS, "scope": "open"},
        ) == ["faculty"]

    def test_a_search_saved_before_the_scope_existed_is_unscoped(self):
        opps = [self._listing("here", school="uiuc"), self._listing("there", school="ucb")]
        assert matching_ids(opps, EMPTY_FILTERS, home_school="uiuc") == ["here", "there"]

    def test_the_view_rows_given_are_the_ones_read(self):
        from backend.routes.matches import _match_view_row

        there = self._listing("there", school="ucb")
        rows = {"there": _match_view_row(self._listing("there", school="uiuc"))}
        assert matching_ids([there], self.SCOPED, home_school="uiuc", view_rows=rows) == ["there"]

    def test_the_refresh_and_the_view_share_one_scope_rule(self):
        """One predicate. A second copy is how the query search drifted."""
        from backend.routes import matches
        from src.saved_searches import filter as filter_module

        assert filter_module._in_view_scope is matches._in_view_scope
        assert filter_module._match_view_row is matches._match_view_row


class TestASavedSearchKeepsTheWholeTermRule:
    """The results page also folds accents and reads a term's words in any
    order in the title. The refresh does not: its stored baseline was built
    by the whole-term rule, and a wider rule here would mail every record it
    adds as a new match (tests/test_saved_search_digest.py holds the route)."""

    OPP = {
        "id": "adve", "title": "Sarita V Adve — CS (parallel computing, compilers)",
        "organization": "Example University", "department": "Computer Science",
        "description_clean": "Faculty research profile for Sarita V Adve.", "keywords": ["compilers"],
    }

    def test_the_stored_name_still_matches(self):
        assert _matches_query(self.OPP, "sarita v adve") is True
        assert _matches_query(self.OPP, "adve") is True

    def test_a_name_in_another_order_or_under_a_title_does_not(self):
        for query in ("sarita adve", "adve, sarita", "prof. adve", "sarita  adve"):
            assert _matches_query(self.OPP, query) is False, query

    def test_an_accent_on_one_side_only_does_not(self):
        stored = {**self.OPP, "title": "José Schutt-Ainé — ECE", "description_clean": "Faculty research profile."}
        assert _matches_query(stored, "josé schutt-ainé") is True
        assert _matches_query(stored, "jose schutt-aine") is False
        assert _matches_query({**stored, "title": "Jose Schutt-Aine — ECE"}, "josé schutt-ainé") is False

    def test_the_words_of_a_term_apart_in_the_title_do_not(self):
        program = {**self.OPP, "title": "Summer Undergraduate Research Fellowship",
                   "description_clean": "Ten weeks in a laboratory."}
        assert _matches_query(program, "summer research") is False
        assert _matches_query({**program, "title": "Summer Research Fellowship"}, "summer research") is True

    def test_a_name_answers_what_it_begins_with_only(self):
        """As on the results page: a saved "riss" mailed everyone named Morrissey."""
        person = {**self.OPP, "source_type": "faculty_research", "title": "Avery Morrissey — ECE",
                  "description_clean": "Research profile for Avery Morrissey."}
        assert _matches_query(person, "riss") is False
        assert _matches_query(person, "morris") is True
        program = {**self.OPP, "title": "Robotics Institute Summer Scholars (RISS)", "description_clean": "A summer of robotics."}
        assert _matches_query(program, "riss") is True
