"""Unit tests for src.normalizers.school_audience.apply_school_audience.

The data-quality gate (TestSchoolAudience in test_opportunity_data_quality.py)
only fires if a malformed record has already landed in the corpus — it's a
backstop, not the first line of defense. This file exercises the boundary
coercion directly: mapped sources re-stamp idempotently from SOURCE_DEFAULTS,
and unmapped/manual sources have their free-form school/audience normalized so
a hand-imported record can never carry a value the gate would reject. 33 manual
records exist and manual_importer accepts free-form kwargs, so this coercion is
the sole guard before the gate.
"""

from __future__ import annotations

import copy
import os
import sys
from datetime import date

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

from backend import data_loader
from backend.lib.opportunity_detail import build_detail_fields
from backend.lib.public_projection import project_public_opportunity_payload
from src import evidence
from src.collectors import campus_graph as cg
from src.collectors.schools import SCHOOL_CONFIGS
from src.matcher.ranker import _filter_context, hard_exclusion
from src.normalizers.school_audience import (
    REVIEWED_PROGRAM_AUDIENCES,
    SOURCE_DEFAULTS,
    VALID_AUDIENCES,
    apply_program_audience,
    apply_school_audience,
)


def test_mapped_source_is_restamped_from_defaults_ignoring_record_values():
    # A mapped source's per-record school/audience are overwritten by
    # SOURCE_DEFAULTS — the pass is idempotent and self-healing even if a
    # record arrives with garbage.
    expected_school, expected_audience = SOURCE_DEFAULTS["ucb_eecs_faculty"]
    opp = {"source": "ucb_eecs_faculty", "school": "WRONG", "audience": "everyone"}
    apply_school_audience([opp])
    assert opp["school"] == expected_school
    assert opp["audience"] == expected_audience


def test_faculty_sources_are_uniformly_unknown_audience():
    # Symmetry pin: every faculty directory (uiuc_faculty included — it was
    # 'campus' pre-toggle, hiding 3k+ UIUC professors from every other
    # school's students) is a cold-email target with professor-specific
    # openness. Visibility is the cross-school toggle's job, not a per-school
    # audience tag.
    offenders = {
        source: pair for source, pair in SOURCE_DEFAULTS.items()
        if source.endswith("_faculty") and pair[1] != "unknown"
    }
    assert not offenders


def test_unmapped_invalid_audience_coerced_to_unknown():
    opp = {"source": "manual", "school": "uiuc", "audience": "everyone"}
    apply_school_audience([opp])
    assert opp["audience"] == "unknown"
    assert opp["audience"] in VALID_AUDIENCES


def test_unmapped_valid_audience_is_preserved():
    opp = {"source": "manual", "school": "uiuc", "audience": "open"}
    apply_school_audience([opp])
    assert opp["audience"] == "open"


def test_unmapped_blank_or_whitespace_school_becomes_none():
    for raw in ("", "   "):
        opp = {"source": "manual", "school": raw, "audience": "open"}
        apply_school_audience([opp])
        assert opp["school"] is None


def test_unmapped_school_is_trimmed_and_lowercased():
    opp = {"source": "manual", "school": "  Stanford  ", "audience": "open"}
    apply_school_audience([opp])
    assert opp["school"] == "stanford"


def test_unmapped_missing_school_is_none_and_missing_audience_is_unknown():
    opp = {"source": "manual"}
    apply_school_audience([opp])
    assert opp["school"] is None
    assert opp["audience"] == "unknown"


def test_missing_source_defaults_to_unknown_bucket_and_coerces():
    # No source key at all → treated as the 'unknown' source (not in
    # SOURCE_DEFAULTS), so it takes the coercion branch.
    opp = {"audience": "bogus", "school": "  UCLA "}
    counts = apply_school_audience([opp])
    assert opp["school"] == "ucla"
    assert opp["audience"] == "unknown"
    assert counts.get("unknown") == 1


def test_returns_per_source_counts():
    opps = [
        {"source": "ucb_eecs_faculty"},
        {"source": "ucb_eecs_faculty"},
        {"source": "manual", "audience": "open", "school": "uiuc"},
    ]
    counts = apply_school_audience(opps)
    assert counts["ucb_eecs_faculty"] == 2
    assert counts["manual"] == 1


class TestExplicitCampusOnlyDetection:
    """A UCSB-only summer internship (audience='unknown') ranked #1 for a
    Northwestern student — the 'summer programs recruit nationally' rule
    assumed openness. Only an EXPLICIT own-campus restriction flips the tag."""

    def _opp(self, school, source, desc):
        return {"source": source, "school": school, "audience": "unknown",
                "description_raw": desc, "eligibility": {}}

    def test_rise_phrasing_becomes_campus(self):
        from src.normalizers.school_audience import apply_school_audience
        opp = self._opp("ucsb", "not-in-defaults",
                        "RISE research internships for UCSB undergraduates. Science "
                        "and engineering students from UCSB acquire research experience.")
        apply_school_audience([opp])
        assert opp["audience"] == "campus"

    def test_must_be_enrolled_becomes_campus(self):
        from src.normalizers.school_audience import apply_school_audience
        opp = self._opp("purdue", "not-in-defaults",
                        "Applicants must be enrolled at Purdue at time of application.")
        apply_school_audience([opp])
        assert opp["audience"] == "campus"

    def test_other_school_mention_stays_unknown(self):
        from src.normalizers.school_audience import apply_school_audience
        # a UIUC record mentioning another school's students never self-restricts
        opp = self._opp("northwestern", "not-in-defaults",
                        "This program welcomes participants; for UCSB undergraduates "
                        "a parallel session exists.")
        apply_school_audience([opp])
        assert opp["audience"] == "unknown"

    def test_plain_description_stays_unknown(self):
        from src.normalizers.school_audience import apply_school_audience
        opp = self._opp("ucsb", "not-in-defaults",
                        "Summer materials research internship with faculty mentorship.")
        apply_school_audience([opp])
        assert opp["audience"] == "unknown"

    def test_source_default_campus_not_downgraded(self):
        from src.normalizers.school_audience import apply_school_audience
        opp = self._opp("uiuc", "uiuc_our_rss", "Open position in a lab.")
        apply_school_audience([opp])
        assert opp["audience"] == "campus"


# --- Programs whose own page says who may apply ------------------------------

def _configured_row(school_slug: str, key: str) -> dict:
    school = next(s for s in SCHOOL_CONFIGS if s["school_slug"] == school_slug)
    for source in school["sources"]:
        for spec in source.get("programs", []):
            if spec["key"] == key:
                return cg._normalize_program(school, source, spec)
    raise LookupError((school_slug, key))


_UIUC_STUDENT = {"home_school": "uiuc"}
# SROP and the Nebraska program state closing dates (2027-02-10 and 2027-03-01,
# src/program_windows.py). Past them hard_exclusion answers listing_closed before
# any audience rule, so the tests that ask it read the rows while both are open.
_WHILE_OPEN = date(2026, 11, 25)


@pytest.mark.parametrize(("school", "key"), sorted(REVIEWED_PROGRAM_AUDIENCES))
def test_every_reviewed_audience_is_for_the_page_its_program_is_configured_at(school, key):
    row = _configured_row(school, key)
    reviewed = REVIEWED_PROGRAM_AUDIENCES[(school, key)]

    assert (row["source"], row["url"]) == (reviewed.source, reviewed.url)


@pytest.mark.parametrize(("school", "key"), [
    ("northwestern", "nu_tgs_srop"), ("unl", "unl_summer_research_program"), ("bu", "surf"), ("rutgers", "dimacs_reu"),
])
def test_a_visiting_student_program_reaches_students_of_other_schools(monkeypatch, school, key):
    monkeypatch.setattr(evidence, "_today", lambda: _WHILE_OPEN)
    row = _configured_row(school, key)
    assert row["audience"] == "campus"

    apply_school_audience([row])

    assert (row["school"], row["audience"]) == (school, "open")
    assert hard_exclusion(row, _filter_context(_UIUC_STUDENT)) is None
    assert hard_exclusion(row, _filter_context({"home_school": school})) is None


def test_a_stored_row_gets_its_reviewed_audience_when_the_corpus_loads(monkeypatch):
    monkeypatch.setattr(evidence, "_today", lambda: _WHILE_OPEN)
    stored = _configured_row("northwestern", "nu_tgs_srop")
    assert hard_exclusion(stored, _filter_context(_UIUC_STUDENT)) == "other_school_campus"

    loaded = data_loader._sanitize_opportunity(stored)

    assert loaded["audience"] == "open"
    assert hard_exclusion(loaded, _filter_context(_UIUC_STUDENT)) is None


def test_the_rest_of_the_schools_campus_bucket_stays_campus():
    row = _configured_row("unl", "unl_ucare")

    apply_school_audience([row])

    assert row["audience"] == "campus"


@pytest.mark.parametrize("change", ["moved", "display_link_moved", "source_page_moved", "discovered", "other_source"])
def test_only_the_reviewed_program_at_its_reviewed_page_gets_the_audience(change):
    row = _configured_row("unl", "unl_summer_research_program")
    if change == "moved":
        row["url"] = row["source_url"] = "https://summerprogram.unl.edu/2027/"
    elif change == "display_link_moved":
        row["url"] = "https://summerprogram.unl.edu/2027/"
    elif change == "source_page_moved":
        row["source_url"] = "https://summerprogram.unl.edu/2027/"
    elif change == "discovered":
        row["metadata"]["discovered"] = True
    else:
        row["source"] = "unl_external_research"

    data_loader._sanitize_opportunity(row)

    assert row["audience"] == "campus"
    assert row["eligibility"]["international_friendly"] == "unknown"


def test_stanford_bio_x_summer_research_is_for_stanford_students_only():
    row = _configured_row("stanford", "biox_usrp")
    assert (row["audience"], row["opportunity_type"]) == ("unknown", "summer_program")
    assert hard_exclusion(row, _filter_context(_UIUC_STUDENT)) is None

    loaded = data_loader._sanitize_opportunity(row)

    assert loaded["audience"] == "campus"
    assert hard_exclusion(loaded, _filter_context(_UIUC_STUDENT)) == "other_school_campus"
    assert hard_exclusion(loaded, _filter_context({"home_school": "stanford"})) is None


def test_no_other_configured_program_changes_audience():
    changed = []
    for school in SCHOOL_CONFIGS:
        for source in school["sources"]:
            for spec in source.get("programs", []):
                if (school["school_slug"], spec["key"]) in REVIEWED_PROGRAM_AUDIENCES:
                    continue
                row = cg._normalize_program(school, source, spec)
                before = row["audience"]
                apply_program_audience(row)
                if row["audience"] != before:
                    changed.append(row["id"])

    assert changed == []


_INTL_UIUC_STUDENT = {"home_school": "uiuc", "international_student": True}
_DOMESTIC_ONLY = {
    ("northwestern", "nu_tgs_srop"): (
        "https://www.tgs.northwestern.edu/success/thoughtful-recruitment/summer-research-opportunity-program/"
        "srop-faq.html",
        "Applications from international students are not accepted for this opportunity. To be eligible, "
        "participants must be U.S. citizens or permanent residents.",
        "2026-11-05",
    ),
    ("unl", "unl_summer_research_program"): (
        "https://summerprogram.unl.edu/frequently-asked-questions/",
        "The Nebraska Summer Research Program is only open to domestic students (U.S. citizens, permanent "
        "residents, or non-U.S. citizens with DACA status) who are attending U.S. post-secondary institutions.",
        "2026-11-05",
    ),
    ("bu", "surf"): (
        "https://www.bu.edu/surf/faq/",
        "Unfortunately, our funding sources allow us to offer fellowships only to US citizens and Permanent Residents.",
        "2027-01-01",
    ),
    ("rutgers", "dimacs_reu"): (
        "https://dimacs.rutgers.edu/information-about-dimacs-reu",
        "Only U.S. Citizens and Permanent Residents are eligible to apply.",
        "2027-01-01",
    ),
}


@pytest.mark.parametrize(("school", "key"), sorted(_DOMESTIC_ONLY))
def test_a_program_its_page_keeps_to_domestic_students_is_no_match_for_an_international_student(
        monkeypatch, school, key):
    monkeypatch.setattr(evidence, "_today", lambda: _WHILE_OPEN)
    stored = _configured_row(school, key)

    loaded = data_loader._sanitize_opportunity(stored)

    assert loaded["eligibility"]["international_friendly"] == "no"
    assert hard_exclusion(loaded, _filter_context(_UIUC_STUDENT)) is None
    assert hard_exclusion(loaded, _filter_context(_INTL_UIUC_STUDENT)) == "citizenship_restricted"


def test_a_refreshed_row_carries_its_pages_international_answer(monkeypatch):
    monkeypatch.setattr(evidence, "_today", lambda: _WHILE_OPEN)
    row = _configured_row("unl", "unl_summer_research_program")
    assert row["eligibility"]["international_friendly"] == "unknown"

    apply_school_audience([row])

    assert row["eligibility"]["international_friendly"] == "no"
    assert hard_exclusion(row, _filter_context(_INTL_UIUC_STUDENT)) == "citizenship_restricted"


@pytest.mark.parametrize(("school", "key"), sorted(_DOMESTIC_ONLY))
def test_the_international_answer_is_shown_as_the_pages_and_quoted(school, key):
    loaded = data_loader._sanitize_opportunity(_configured_row(school, key))
    card = project_public_opportunity_payload(copy.deepcopy(loaded), loaded)
    eligibility = build_detail_fields(card, loaded)["fields"]["eligibility"]

    assert "eligibility.international_friendly" not in loaded["metadata"].get("inferred_fields", {})
    assert "international_attribution" not in card
    assert eligibility["explicit"]["international_students"] == "no"
    page, quote, read_on = _DOMESTIC_ONLY[(school, key)]
    assert eligibility["quotes"]["international_students"] == {
        "text": quote, "source_url": page, "observed_at": read_on,
    }


def test_the_pages_answer_replaces_a_configured_yes(monkeypatch):
    monkeypatch.setattr(evidence, "_today", lambda: _WHILE_OPEN)
    row = _configured_row("unl", "unl_summer_research_program")
    row["eligibility"]["international_friendly"] = "yes"

    loaded = data_loader._sanitize_opportunity(row)

    assert loaded["eligibility"]["international_friendly"] == "no"
    assert hard_exclusion(loaded, _filter_context(_INTL_UIUC_STUDENT)) == "citizenship_restricted"


def test_srop_keeps_its_citizenship_rule_marked_as_our_configured_value():
    # The page's international answer replaces only that answer's stamp.
    loaded = data_loader._sanitize_opportunity(_configured_row("northwestern", "nu_tgs_srop"))
    card = project_public_opportunity_payload(copy.deepcopy(loaded), loaded)

    assert "eligibility.citizenship_required" in loaded["metadata"]["inferred_fields"]
    assert card["citizenship_attribution"] == "inferred"


def test_a_program_whose_page_states_no_citizenship_rule_keeps_its_international_answer():
    row = _configured_row("stanford", "biox_usrp")

    loaded = data_loader._sanitize_opportunity(row)

    assert loaded["eligibility"]["international_friendly"] == "unknown"
    assert hard_exclusion(loaded, _filter_context({"home_school": "stanford", "international_student": True})) is None


def test_the_pages_sentence_is_quoted_only_under_the_answer_it_gives():
    row = _configured_row("unl", "unl_summer_research_program")
    row["eligibility"].update(international_friendly="yes", citizenship_required=False)

    eligibility = build_detail_fields(copy.deepcopy(row), row)["fields"]["eligibility"]

    assert "international_students" not in eligibility["quotes"]
    assert eligibility["inferred"]["international_students"] == {"value": "yes", "basis": "configured"}



def test_cal_bridge_reaches_no_student_outside_the_california_state_universities_its_page_admits():
    stored = _configured_row("ucsb", "cal_bridge")
    assert (stored["school"], stored["audience"]) == (None, "open")

    loaded = data_loader._sanitize_opportunity(copy.deepcopy(stored))
    apply_school_audience([stored])

    # No school a student can choose here is a California State University.
    for row in (loaded, stored):
        assert (row["school"], row["audience"], row["eligibility"]["international_friendly"]) == (None, "campus", "no")
        for student in (_UIUC_STUDENT, _INTL_UIUC_STUDENT, {"home_school": "ucsb"}, {}):
            assert hard_exclusion(row, _filter_context(student)) == "other_school_campus"
    card = project_public_opportunity_payload(copy.deepcopy(loaded), loaded)
    assert build_detail_fields(card, loaded)["fields"]["eligibility"]["quotes"]["international_students"] == {
        "text": "Be a citizen, permanent resident of the United States, or DACA/AB 540 student",
        "source_url": "https://calbridge.org/undergraduate-program/", "observed_at": "2026-11-27",
    }


def test_a_national_program_open_to_every_school_is_not_campus_only():
    row = _configured_row("ucsb", "cal_bridge")
    row["metadata"]["collector_key"] = "another_national_program"

    loaded = data_loader._sanitize_opportunity(row)

    assert (loaded["school"], loaded["audience"]) == (None, "open")
    assert hard_exclusion(loaded, _filter_context(_UIUC_STUDENT)) is None
