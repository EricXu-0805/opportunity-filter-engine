"""M03: opportunity detail coverage with explicit provenance and fail-closed unknowns.

Every test here is about one of three states — source, inferred, unknown — and
the collapses the brief forbids: unknown → false, unknown → unpaid, unknown →
not eligible, unknown → no deadline, school location → opportunity location,
inferred skill → hard requirement.
"""
from __future__ import annotations

import copy
import inspect
import json
import time
from datetime import UTC, date, datetime

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from backend.lib.opportunity_detail import (
    BASIS_COLLECTOR_DEFAULT,
    BASIS_CONFIGURED,
    DETAIL_FIELD_NAMES,
    DETAIL_FIELDS_VERSION,
    FIELD_FACETS,
    build_detail_fields,
    research_text_is_generic,
    unknown_facets,
)
from backend.lib.public_opportunity_detail import writing_target_version
from backend.main import app
from backend.routes import opportunities as opportunities_module
from backend.routes.opportunities import _redact
from backend.routes.target_resume_ai import authoritative_target
from scripts import configured_facts_report as facts_report
from scripts.generate_detail_fields_contract import CASES, CONTRACT_PATH, render_contract
from src.collectors import campus_graph as cg
from src.collectors import pi_enricher, ucb_campus, ucb_common, ucb_sources
from src.collectors import uiuc_sro as sro
from src.collectors.base import RawOpportunity
from src.collectors.simplify_internships import normalize_listing as simplify_listing
from src.collectors.uiuc_faculty import stamp_department_field_keywords
from src.contact_instructions import CAPTURE_KEY
from src.evidence import (
    CONFIGURED_FACT_PATHS,
    CONFIGURED_PROGRAM_METHOD,
    DESCRIPTION_LIMIT,
    EXCERPT_LIMIT,
    FACT_CONTRADICTED,
    FACT_STATED,
    FACT_UNSTATED,
    SRO_SCANNED_CITIZENSHIP_METHOD,
    SRO_SCANNED_PAY_METHOD,
    ConfiguredFact,
    _page_sentences,
    configured_fact,
    inferred_method,
    neutralize_unverified_faculty_claims,
    stamp_collector_templates,
    stamp_inferred,
)
from src.matcher import ranker
from src.matcher.config import MATCHER_VERSION
from src.matcher.ranker import _reason_priority, rank_opportunity, score_eligibility, score_upside
from src.normalizers.normalizer import normalize
from src.normalizers.reviewed_faculty_profiles import (
    REVIEWS,
    PageQuote,
    ProfileReview,
    apply_reviewed_faculty_profiles,
)

_CASES = dict(CASES)


def _served(record: dict) -> tuple[dict, dict]:
    """(public payload, canonical) exactly as the detail route builds them."""
    canonical = copy.deepcopy(record)
    stamp_department_field_keywords(canonical)
    neutralize_unverified_faculty_claims(canonical)
    stamp_collector_templates(canonical)
    return _redact(canonical), canonical


def _fields(record: dict) -> dict:
    payload, canonical = _served(record)
    return build_detail_fields(payload, canonical)["fields"]


def _listing(**overrides) -> dict:
    # A posting collector no registry rule covers, so each test sees the
    # generic listing rules. A campus program spec row (a `*_research_programs`
    # source) is configuration; TestCampusGraphContract covers that shape.
    base = {
        "id": "m03-listing",
        "source": "example_postings",
        "source_type": "campus_program",
        "source_url": "https://example.edu/p",
        "url": "https://example.edu/p",
        "title": "Program",
        "organization": "Duke University",
        "eligibility": {},
        "application": {},
        "metadata": {"is_active": True, "last_verified": "2026-09-01T00:00:00"},
    }
    base.update(overrides)
    return base


def _where(field: dict, facet: str) -> str:
    in_source = facet in field["explicit"]
    in_inferred = facet in field["inferred"]
    in_unknown = facet in field["unknown"]
    # A facet is unknown only when it is in neither value bucket.
    assert in_unknown == (not in_source and not in_inferred)
    if in_source:
        return "source"
    return "inferred" if in_inferred else "unknown"


# ---------------------------------------------------------------------------
# Envelope shape
# ---------------------------------------------------------------------------

class TestEnvelope:
    def test_every_field_and_facet_is_reported(self):
        detail = build_detail_fields(*_served(_listing()))
        assert detail["version"] == DETAIL_FIELDS_VERSION
        assert tuple(detail["fields"]) == DETAIL_FIELD_NAMES
        for name, field in detail["fields"].items():
            facets = set(field["explicit"]) | set(field["inferred"]) | set(field["unknown"])
            assert facets == set(FIELD_FACETS[name]), name
            assert field["state"] in {"source", "inferred", "unknown"}
            assert set(field["provenance"]) == {"source_url", "observed_at"}

    def test_builder_does_not_mutate_its_inputs(self):
        payload, canonical = _served(_CASES["simplify_internship_template"])
        before = (copy.deepcopy(payload), copy.deepcopy(canonical))
        build_detail_fields(payload, canonical)
        assert (payload, canonical) == before

    def test_rejects_non_dict_inputs(self):
        with pytest.raises(TypeError):
            build_detail_fields([], {})


# ---------------------------------------------------------------------------
# Source-confirmed, inferred, unknown
# ---------------------------------------------------------------------------

class TestThreeStates:
    def test_source_confirmed_field_is_confirmed(self):
        # A labelled SRO detail page. The configured campus program that used
        # to stand here is collector configuration (TestCampusGraphContract).
        fields = _fields(_CASES["sro_structured_listing"])
        assert fields["eligibility"]["state"] == "source"
        assert fields["eligibility"]["explicit"]["citizenship"] == "required"
        assert fields["funding"]["explicit"] == {"paid": "yes", "compensation": "$7,000"}
        assert fields["location"]["explicit"]["location"] == "Springfield, IL"
        assert fields["timing"]["explicit"]["application_window"] == "3/15/27 (anticipated)"

    def test_inferred_field_is_labeled_inferred_with_a_basis(self):
        fields = _fields(_CASES["stamped_listing"])
        assert fields["funding"]["state"] == "inferred"
        assert fields["funding"]["inferred"]["paid"] == {"value": "yes", "basis": "text_scan"}
        assert fields["eligibility"]["inferred"]["majors"]["basis"] == "text_scan"
        # And never double-counted as a source statement.
        assert "paid" not in fields["funding"]["explicit"]
        assert "majors" not in fields["eligibility"]["explicit"]

    def test_missing_field_is_unknown(self):
        fields = _fields(_CASES["legacy_sparse"])
        for name in DETAIL_FIELD_NAMES:
            assert fields[name]["state"] == "unknown", name
            assert fields[name]["explicit"] == {} and fields[name]["inferred"] == {}

    def test_corpus_spelling_of_unknown_is_unknown(self):
        fields = _fields(_listing(
            paid="unknown", remote_option="unknown",
            eligibility={"international_friendly": "unknown", "preferred_year": ["unknown"]},
        ))
        assert _where(fields["funding"], "paid") == "unknown"
        assert _where(fields["eligibility"], "international_students") == "unknown"
        assert _where(fields["eligibility"], "class_year") == "unknown"
        assert _where(fields["location"], "remote_option") == "unknown"

    def test_unrecognised_stamp_prefix_is_still_an_inference(self):
        record = _listing(paid="yes")
        record["metadata"]["inferred_fields"] = {"paid": "heuristic:new_producer"}
        fields = _fields(record)
        assert _where(fields["funding"], "paid") == "inferred"

    def test_research_areas_keep_explicit_and_inferred_apart(self):
        fields = _fields(_CASES["faculty_profile"])
        research = fields["research_content"]
        assert research["explicit"]["research_areas"] == "Analytical engines; number theory"
        assert research["inferred"]["research_areas"] == {
            "value": ["analytical engines", "number theory"],
            "basis": "external_enrichment",
            "source_name": "OpenAlex",
        }
        assert research["unknown"] == []


# ---------------------------------------------------------------------------
# The forbidden collapses
# ---------------------------------------------------------------------------

class TestNoCollapse:
    @pytest.mark.parametrize(("method", "source_name"), [
        ("derived:openalex_topics", "OpenAlex"),
        ("derived:illinois_experts_concepts", "Illinois Experts"),
        ("derived:unrecognized_provider", None),
    ])
    @pytest.mark.parametrize("has_stated_research", [False, True])
    def test_external_topics_do_not_borrow_profile_provenance(self, method, source_name, has_stated_research):
        record = copy.deepcopy(_CASES["faculty_profile"])
        record["metadata"]["inferred_fields"]["keywords"] = method
        if not has_stated_research:
            record["metadata"].pop("research_areas_raw")
        research = _fields(record)["research_content"]
        inferred = research["inferred"]["research_areas"]
        assert inferred["basis"] == "external_enrichment"
        assert inferred.get("source_name") == source_name
        # The profile's URL/date describe only its own text. The collectors
        # did not retain an external-topic URL or observation date.
        assert "source_url" not in inferred and "observed_at" not in inferred
        assert research["provenance"] == (
            {"source_url": record["url"], "observed_at": record["metadata"]["last_verified"]}
            if has_stated_research else {"source_url": None, "observed_at": None}
        )

    def test_only_research_drops_the_page_provenance_for_external_topics(self):
        # Only research topics stop citing the page: another field whose only
        # values come from a matched external record keeps its link and date.
        record = copy.deepcopy(_CASES["stamped_listing"])
        record["metadata"]["inferred_fields"]["paid"] = "derived:unrecognized_provider"
        fields = _fields(record)
        funding = fields["funding"]
        assert funding["explicit"] == {}
        assert funding["inferred"] == {"paid": {"value": "yes", "basis": "external_enrichment"}}
        assert funding["provenance"] == fields["school"]["provenance"]
        assert funding["provenance"]["source_url"] == record["url"]
        assert funding["provenance"]["observed_at"]

    def test_unknown_eligibility_is_not_ineligible(self):
        # The template most collectors write when the page is silent:
        # citizenship_required False beside international_friendly unknown.
        fields = _fields(_listing(
            source="ucb_urap_projects", source_type="ucb_program",
            eligibility={"citizenship_required": False, "international_friendly": "unknown"},
        ))
        elig = fields["eligibility"]
        assert _where(elig, "international_students") == "unknown"
        assert _where(elig, "citizenship") == "unknown"
        # Nothing anywhere says "no" or "required".
        assert "no" not in json.dumps(elig["explicit"])

    def test_unknown_eligibility_is_not_ineligible_in_the_ranker(self):
        profile = {"international_student": True, "year": "sophomore", "major": "Biology"}
        unknown = _listing(
            opportunity_type="research",
            eligibility={"citizenship_required": None, "international_friendly": "unknown"},
        )
        restricted = _listing(
            opportunity_type="research",
            eligibility={"citizenship_required": True, "international_friendly": "no"},
        )
        unknown_score, _, unknown_gaps = score_eligibility(profile, unknown)
        restricted_score, _, restricted_gaps = score_eligibility(profile, restricted)
        assert unknown_score > restricted_score
        assert "Requires US citizenship or permanent residency" in restricted_gaps
        assert "Requires US citizenship or permanent residency" not in unknown_gaps

    def test_an_intl_answer_we_read_off_the_page_is_said_as_ours(self):
        # M96: the badge hedges a welcome or restriction a scan of the page
        # produced; the match reasons stated it as the program's. A funding
        # program's published rule (`policy:`) stays the program's.
        profile = {"international_student": True, "year": "sophomore", "major": "Biology"}
        ours = ", by our reading of the page — not confirmed on the program page"
        for method, fit, gap in (
            ("rule:title_scan", f"Open to international students{ours}",
             f"May require US citizenship or permanent residency{ours}"),
            ("policy:nsf_reu", "Open to international students", "Requires US citizenship or permanent residency"),
            (None, "Open to international students", "Requires US citizenship or permanent residency"),
        ):
            stamps = {} if method is None else {
                "eligibility.international_friendly": method, "eligibility.citizenship_required": method,
            }
            welcome = _listing(eligibility={"international_friendly": "yes"})
            restricted = _listing(eligibility={"international_friendly": "no", "citizenship_required": True})
            for record in (welcome, restricted):
                record["metadata"]["inferred_fields"] = dict(stamps)
            assert fit in score_eligibility(profile, welcome)[1], method
            assert gap in score_eligibility(profile, restricted)[2], method

    def test_a_restriction_partly_configured_and_partly_read_names_both(self):
        # Neither "our listing says" nor "by our reading of the page" alone is
        # true of a rule whose parts came from each.
        profile = {"international_student": True, "year": "sophomore", "major": "Biology"}
        restricted = _listing(eligibility={"international_friendly": "no", "citizenship_required": True})
        restricted["metadata"]["inferred_fields"] = {
            "eligibility.international_friendly": "rule:title_scan",
            "eligibility.citizenship_required": CONFIGURED_PROGRAM_METHOD,
        }
        assert score_eligibility(profile, restricted)[2][0] == (
            "May require US citizenship or permanent residency, per our listing and our reading of the page"
            " — not confirmed on the program page"
        )

    def test_a_listing_our_collector_labels_no_sponsorship_is_not_said_to_require_citizenship(self):
        # M110: Simplify's "Does Not Offer Sponsorship" is international_friendly
        # "no" with no citizenship rule, and those internships told an
        # international student they require US citizenship or permanent
        # residency. The line quotes the listing's label (M121).
        profile = {"international_student": True, "year": "sophomore", "major": "Computer Science"}
        raw = {
            "id": "d07dc6c0-69ed-42e6-a0f0-732bbe5b72fc", "company_name": "Veeva",
            "title": "Intern Software Engineer", "url": "https://example.com/jobs/1",
            "locations": ["Remote"], "terms": ["Summer 2026"], "category": "Software",
            "sponsorship": "Does Not Offer Sponsorship",
        }
        no_sponsorship = simplify_listing(raw)
        _, _, gaps = score_eligibility(profile, no_sponsorship)
        assert ('Listing says: "Does Not Offer Sponsorship" '
                "(our note: CPT/OPT may still apply for internships; check with the employer)") in gaps
        assert not any("citizenship" in gap.lower() for gap in gaps)
        # A listing that states the citizenship rule keeps its line.
        required = simplify_listing(dict(raw, sponsorship="U.S. Citizenship is Required"))
        assert "Requires US citizenship or permanent residency" in score_eligibility(profile, required)[2]
        # A "no" a tagger read off the page keeps its hedge.
        no_sponsorship["metadata"]["inferred_fields"] = {"eligibility.international_friendly": "rule:text_scan"}
        assert self._READ_RESTRICTION in score_eligibility(profile, no_sponsorship)[2]
        # A sentence change the fingerprint cannot see.
        assert int(MATCHER_VERSION.split(".")[0]) >= 27

    _READ_RESTRICTION = (
        "May require US citizenship or permanent residency, by our reading of the page"
        " — not confirmed on the program page"
    )

    @pytest.mark.parametrize(("text", "stamp", "gap"), [
        ("We do not sponsor visas.", None, "Requires US citizenship or permanent residency"),
        ("The program does not provide sponsorship for conference travel.", "rule:text_scan", _READ_RESTRICTION),
        ("Employer does not offer visa sponsorship; CPT/OPT may still apply for internships.", None,
         "Requires US citizenship or permanent residency"),
    ])
    def test_a_page_saying_it_sponsors_no_visa_keeps_its_line(self, text, stamp, gap):
        # M110 recognises only our Simplify collector's row, not a page's
        # wording: "sponsorship" elsewhere is travel, a mentor, a club.
        profile = {"international_student": True, "year": "sophomore", "major": "Biology"}
        restricted = _listing(description_clean=text, eligibility={"international_friendly": "no", "work_auth_notes": text})
        if stamp:
            restricted["metadata"]["inferred_fields"] = {"eligibility.international_friendly": stamp}
        gaps = score_eligibility(profile, restricted)[2]
        assert gap in gaps
        assert not any("sponsor" in line.lower() for line in gaps)

    def test_citizenship_false_counts_only_beside_a_stated_welcome(self):
        stated = _fields(_listing(eligibility={
            "citizenship_required": False, "international_friendly": "yes",
        }))
        assert stated["eligibility"]["explicit"]["citizenship"] == "not_required"
        bare = _fields(_listing(eligibility={"citizenship_required": False}))
        assert _where(bare["eligibility"], "citizenship") == "unknown"

    def test_unknown_funding_is_not_unpaid(self):
        for paid in (None, "", "unknown", "garbage"):
            fields = _fields(_listing(paid=paid))
            assert _where(fields["funding"], "paid") == "unknown", paid
        # The ranker agrees: unknown scores above an explicit "no".
        unknown_score, _, unknown_gaps = score_upside({}, _listing(paid="unknown"))
        unpaid_score, _, _ = score_upside({}, _listing(paid="no"))
        assert unknown_score > unpaid_score
        assert not any("unpaid" in g.lower() for g in unknown_gaps)

    def test_explicit_unpaid_stays_unpaid(self):
        fields = _fields(_listing(source="ucb_urap_projects", source_type="ucb_program", paid="no"))
        assert fields["funding"]["explicit"]["paid"] == "no"

    def test_absent_deadline_is_unknown_not_no_deadline(self):
        # is_rolling=True is Simplify's blanket default and is_rolling=False
        # the faculty default; neither is a statement about deadlines.
        for is_rolling in (True, False, None):
            fields = _fields(_listing(deadline=None, is_rolling=is_rolling))
            assert _where(fields["timing"], "deadline") == "unknown"
            assert _where(fields["timing"], "rolling") == "unknown"

    def test_rolling_needs_a_source_note(self):
        record = _listing(deadline=None)
        record["metadata"]["deadline_note"] = "Rolling admissions through May"
        fields = _fields(record)
        assert fields["timing"]["explicit"]["rolling"] is True

    def test_estimated_deadline_is_inferred(self):
        fields = _fields(_CASES["nsf_reu_policy"])
        assert fields["timing"]["inferred"]["deadline"] == {"value": "2027-02-01", "basis": "estimate"}
        unstamped = _listing(deadline="2027-03-01", deadline_is_estimate=True)
        assert _where(_fields(unstamped)["timing"], "deadline") == "inferred"


class TestLocation:
    def test_school_location_is_not_opportunity_location(self):
        payload, canonical = _served(_CASES["curated_campus_program"])
        fields = build_detail_fields(payload, canonical)["fields"]
        assert _where(fields["location"], "location") == "unknown"
        assert payload["location_attribution"] == "institution"

    def test_faculty_affiliation_is_not_opportunity_location(self):
        payload, canonical = _served(_CASES["faculty_profile"])
        fields = build_detail_fields(payload, canonical)["fields"]
        assert _where(fields["location"], "location") == "unknown"
        assert payload["location_attribution"] == "institution"

    def test_posting_location_is_source(self):
        payload, canonical = _served(_CASES["simplify_internship_template"])
        fields = build_detail_fields(payload, canonical)["fields"]
        assert fields["location"]["explicit"]["location"] == "Seattle, WA"
        assert "location_attribution" not in payload

    def test_campus_fallback_only_is_the_template(self):
        parsed = _fields(_listing(source="ucb_urap_projects", source_type="ucb_program", location="Richmond, CA"))
        fallback = _fields(_listing(source="ucb_urap_projects", source_type="ucb_program", location="Berkeley, CA"))
        assert parsed["location"]["explicit"]["location"] == "Richmond, CA"
        assert _where(fallback["location"], "location") == "unknown"

    def test_award_institution_location_is_inferred(self):
        payload, canonical = _served(_CASES["nsf_reu_policy"])
        fields = build_detail_fields(payload, canonical)["fields"]
        assert fields["location"]["inferred"]["location"]["basis"] == "derived_from_source"
        assert payload["location_attribution"] == "inferred"


class TestSkills:
    def test_inferred_skills_are_never_required(self):
        for name in ("stamped_listing", "simplify_internship_template"):
            skills = _fields(_CASES[name])["required_skills"]
            assert "required" not in skills["explicit"], name
            assert "preferred" not in skills["explicit"], name
            assert skills["inferred"]["mentioned"]["basis"] == "text_scan"

    def test_unstamped_uncurated_skills_are_still_inferred(self):
        # ~2,400 internship skill lists predate the tagger's stamps.
        fields = _fields(_listing(
            source="simplify_internships", source_type="internship",
            eligibility={"skills_required": ["Python"]},
        ))
        assert "required" not in fields["required_skills"]["explicit"]
        assert fields["required_skills"]["inferred"]["mentioned"]["value"] == ["Python"]

    def test_curated_skills_are_required(self):
        fields = _fields(_listing(
            source="manual", source_type="manual",
            eligibility={"skills_required": ["Python"], "skills_preferred": ["R"]},
        ))
        assert fields["required_skills"]["explicit"] == {"required": ["Python"], "preferred": ["R"]}
        assert "mentioned" not in fields["required_skills"]["inferred"]


# ---------------------------------------------------------------------------
# Collector templates and old records
# ---------------------------------------------------------------------------

class TestCollectorTemplates:
    def test_simplify_stipend_is_a_collector_default(self):
        payload, canonical = _served(_CASES["simplify_internship_template"])
        fields = build_detail_fields(payload, canonical)["fields"]
        assert fields["funding"]["inferred"]["paid"] == {"value": "stipend", "basis": "collector_default"}
        assert payload["paid_attribution"] == "inferred"
        assert inferred_method(canonical, "paid") == "default:simplify_feed_has_no_pay_field"

    def test_simplify_stipend_no_longer_claims_includes_stipend(self):
        _, canonical = _served(_CASES["simplify_internship_template"])
        score, fits, _ = score_upside({}, canonical)
        assert "Includes stipend" not in fits
        # The expectation still scores: only the claim is withdrawn.
        stated = _listing(source="duke_research_programs", paid="stipend")
        stated_score, stated_fits, _ = score_upside({}, stated)
        assert "Includes stipend" in stated_fits
        assert score == pytest.approx(stated_score, abs=25)

    def test_template_stamp_never_overrides_and_is_idempotent(self):
        record = copy.deepcopy(_CASES["simplify_internship_template"])
        record["metadata"]["inferred_fields"] = {"paid": "rule:detect_paid_from_text"}
        stamp_collector_templates(record)
        stamp_collector_templates(record)
        assert inferred_method(record, "paid") == "rule:detect_paid_from_text"
        real = copy.deepcopy(_CASES["simplify_internship_template"])
        real["paid"] = "yes"
        stamp_collector_templates(real)
        assert inferred_method(real, "paid") is None

    def test_template_class_years_are_unknown(self):
        for years in (
            ["freshman", "sophomore", "junior", "senior"],
            ["sophomore", "junior", "senior"],
            ["freshman", "sophomore", "junior"],
        ):
            fields = _fields(_listing(eligibility={"preferred_year": years}))
            assert _where(fields["eligibility"], "class_year") == "unknown", years
        stated = _fields(_listing(eligibility={"preferred_year": ["junior", "senior"]}))
        assert stated["eligibility"]["explicit"]["class_year"] == ["junior", "senior"]

    def test_class_years_read_from_a_listing_title_quote_the_title(self):
        raw = {
            "id": "0f1e2d3c-0000-4000-8000-000000000003", "company_name": "Example Robotics",
            "title": "Controls Research Intern - PhD", "url": "https://jobs.example.com/apply/3",
            "locations": ["Remote"], "terms": ["Summer 2027"], "category": "Software", "sponsorship": "Other",
        }
        row = simplify_listing(raw)
        eligibility = _fields(row)["eligibility"]
        assert eligibility["explicit"]["class_year"] == ["phd"]
        assert "class_year" not in eligibility["inferred"]
        # The listing's title is the quoted source. We read no employer page
        # for it, so the quote carries no link of its own.
        assert eligibility["quotes"]["class_year"] == {
            "text": "Controls Research Intern - PhD", "source_url": None,
            "observed_at": row["metadata"]["last_verified"][:32],
        }
        # A list the title does not give is not vouched for by the title.
        rewritten = copy.deepcopy(row)
        rewritten["eligibility"]["preferred_year"] = ["masters"]
        assert "class_year" not in _fields(rewritten)["eligibility"]["quotes"]
        # No level in the title: the class years stay unknown.
        plain = _fields(simplify_listing(dict(raw, title="Controls Research Intern")))["eligibility"]
        assert _where(plain, "class_year") == "unknown" and plain["quotes"] == {}

    def test_default_effort_and_template_requirements_are_unknown(self):
        fields = _fields(_CASES["simplify_internship_template"])
        app = fields["application_method"]
        assert _where(app, "effort") == "unknown"
        assert _where(app, "requirements") == "unknown"
        assert app["inferred"]["contact_method"]["basis"] == "collector_default"

    def test_nsf_program_element_is_not_a_department(self):
        assert _where(_fields(_CASES["nsf_reu_policy"])["department"], "department") == "unknown"

    def test_company_is_not_a_lab(self):
        fields = _fields(_CASES["simplify_internship_template"])
        assert _where(fields["professor_or_lab"], "lab_or_program") == "unknown"

    def test_a_word_from_the_company_is_not_a_principal_investigator(self):
        # Unstamped on 47 internship listings retired June to August 2026.
        record = copy.deepcopy(_CASES["simplify_internship_template"])
        record.update(organization="Example Analytics Group", lab_or_program="Example Analytics Group",
                      pi_name="Example Analytics")
        payload, fields = _detail(record)
        assert "pi_name" not in payload
        assert _where(fields["professor_or_lab"], "principal_investigator") == "unknown"


class TestOldRecordsDegradeSafely:
    @pytest.mark.parametrize("shape", [
        {},
        {"eligibility": None, "application": None, "metadata": None},
        {"eligibility": "open to all", "application": ["x"], "metadata": "m"},
        {"eligibility": {"skills_required": "Python", "majors": [1, None, "CS"]}},
        {"eligibility": {"min_gpa": True}},
        {"deadline": "March 1", "posted_date": 20260101},
    ])
    def test_malformed_legacy_shapes_do_not_crash_or_fabricate(self, shape):
        record = {"id": "m03-legacy", "title": "Legacy", **shape}
        fields = _fields(record)
        assert set(fields) == set(DETAIL_FIELD_NAMES)
        elig = fields["eligibility"]
        assert "min_gpa" not in elig["explicit"]
        assert _where(fields["timing"], "deadline") == "unknown"

    def test_unverified_kind_exposes_no_offer_terms(self):
        # 26 rows carry no source_type; the projector strips their offer terms
        # and the detail model must not read them back off the canonical row.
        record = _listing(
            source_type=None, paid="yes", deadline="2027-01-01", location="Anywhere, USA",
            eligibility={"international_friendly": "yes", "majors": ["CS"]},
            application={"application_url": "https://example.edu/apply"},
        )
        del record["source_type"]
        fields = _fields(record)
        for name in ("funding", "timing", "eligibility", "location", "application_method"):
            assert fields[name]["state"] == "unknown", name

    def test_historical_listing_exposes_no_application_url(self):
        record = _listing(application={"application_url": "https://example.edu/apply"})
        record["metadata"]["urap_status"] = "closed"
        assert _where(_fields(record)["application_method"], "application_url") == "unknown"

    def test_backfill_counter_names_unknown_facets(self):
        detail = build_detail_fields(*_served(_CASES["legacy_sparse"]))
        names = set(unknown_facets(detail))
        assert "funding.paid" in names and "eligibility.international_students" in names


class TestCollectorsStopWritingFalse:
    def test_normalizer_citizenship_is_tri_state(self):
        silent = normalize({"title": "RA", "description_raw": "Help in the lab.", "url": "https://x.edu"})
        stated = normalize({
            "title": "RA", "description_raw": "Must be a U.S. citizen.", "url": "https://x.edu",
        })
        assert silent["eligibility"]["citizenship_required"] is None
        assert stated["eligibility"]["citizenship_required"] is True

    def test_normalizer_stamps_keyword_bank_lists(self):
        # A plain mention is not a requirement (it lands in skill_mentions);
        # only requirement wording fills skills_required, and it is still
        # stamped as the rule's reading, never as the source's own list.
        out = normalize({"title": "RA", "description_raw": "Required: Python and machine learning.", "url": "https://x.edu"})
        assert out["eligibility"]["skills_required"]
        assert inferred_method(out, "eligibility.skills_required") == "rule:opportunity_terms"

    def test_simplify_other_sponsorship_is_unknown_citizenship(self):
        from src.collectors.simplify_internships import _SPONSORSHIP_MAP

        assert _SPONSORSHIP_MAP["Other"][1] is None
        assert _SPONSORSHIP_MAP["Does Not Offer Sponsorship"][1] is None
        assert _SPONSORSHIP_MAP["U.S. Citizenship is Required"][1] is True


# ---------------------------------------------------------------------------
# API ↔ frontend
# ---------------------------------------------------------------------------

_CLIENT = TestClient(app)


class TestApiAndFrontendAgree:
    def test_detail_endpoint_serves_the_same_envelope(self, monkeypatch):
        record = copy.deepcopy(_CASES["curated_campus_program"])
        canonical = copy.deepcopy(record)
        neutralize_unverified_faculty_claims(canonical)
        stamp_collector_templates(canonical)
        monkeypatch.setattr(
            opportunities_module, "load_opportunities_by_id", lambda: {canonical["id"]: canonical},
        )
        monkeypatch.setattr(
            opportunities_module, "release_visible_opportunity_by_id",
            lambda by_id, oid: by_id.get(oid),
        )
        response = _CLIENT.get(f"/api/opportunities/{canonical['id']}")
        assert response.status_code == 200, response.text
        body = response.json()
        expected = build_detail_fields(_redact(canonical), canonical)
        assert body["detail_fields"] == expected
        assert body["location_attribution"] == "institution"

    def test_committed_contract_matches_the_backend(self):
        # Regenerate with: python scripts/generate_detail_fields_contract.py
        assert CONTRACT_PATH.read_text(encoding="utf-8") == render_contract()

    # Every contract case, and one row per listing collector whose skills,
    # topics or majors a keyword bank or category map wrote with no stamp (the
    # 2026-10-12 corpus had 99 actionable listings showing "Required skills",
    # 5,920 showing topics and 4,652 showing majors as stated while their
    # detail facts said inferred).
    _FLAG_CASES = [*CASES, *[
        (f"unstamped_{source}", _listing(
            id=f"flags-{source}", source=source, keywords=["machine learning"],
            eligibility={"skills_required": ["Python"], "skills_preferred": ["Linux"],
                         "majors": ["Computer Science"]},
        ))
        for source in ("cmu_uro_projects", "uiuc_our_rss", "nsf_reu", "uiuc_sro", "simplify_internships", "manual")
    ], ("faculty_unstamped", {**_CASES["faculty_profile"], "metadata": {"is_active": True}})]

    @pytest.mark.parametrize("name,record", _FLAG_CASES, ids=[name for name, _ in _FLAG_CASES])
    def test_the_flat_flags_say_inferred_exactly_where_the_detail_facts_do(self, name, record):
        """The cards, Ask AI, the compare table, the page keywords and the
        saved résumé target read `skills_attribution` / `keywords_attribution`
        / `majors_attribution`, not the detail facts; the two must not
        disagree about whose words a list is."""
        payload, canonical = _served(record)
        fields = build_detail_fields(payload, canonical)["fields"]
        skills_inferred = "mentioned" in fields["required_skills"]["inferred"]
        topics_inferred = "research_areas" in fields["research_content"]["inferred"]
        majors = fields["eligibility"]["inferred"].get("majors")
        assert (payload.get("skills_attribution") == "inferred") is skills_inferred
        assert (payload.get("keywords_attribution") == "inferred") is topics_inferred
        assert (payload.get("majors_attribution") == "inferred") is (majors is not None)
        assert (payload.get("majors_basis") == "configured") is (majors is not None and majors["basis"] == "configured")

    @pytest.mark.parametrize("source,department,word", [
        ("uiuc_faculty", "Department of Physics", "physics"),
        ("uiuc_faculty", "College of Law", "law"),
        ("ucb_ib_faculty", "Department of Integrative Biology", "integrative biology"),
    ])
    def test_a_department_field_on_a_silent_profile_is_our_tag(self, source, department, word):
        # M154: a profile that states no research gets its department's field
        # as keywords; the facts showed that word as the professor's own
        # research, dated as if read off the page.
        record = {**_CASES["faculty_profile"], "source": source, "department": department, "keywords": [word],
                  "metadata": {"is_active": True, "last_verified": "2026-10-05T00:00:00"}}
        payload, canonical = _served(record)
        research = build_detail_fields(payload, canonical)["fields"]["research_content"]
        assert research["explicit"] == {}
        assert research["inferred"]["research_areas"] == {"value": [word], "basis": "system_tag"}
        assert research["provenance"]["observed_at"] is None
        assert payload["keywords_attribution"] == "inferred"

    def test_illinois_experts_concepts_are_an_external_inference(self):
        # M161: Elsevier's concepts from a person's papers were shown as the
        # profile's own research, dated as if read off the page.
        from src.collectors.uiuc_experts import CONCEPTS_METHOD

        record = {**_CASES["faculty_profile"], "source": "uiuc_faculty", "department": "Department of Animal Sciences",
                  "keywords": ["Oviduct", "Porcine Sperm"],
                  "metadata": {"is_active": True, "last_verified": "2026-10-05T00:00:00",
                               "inferred_fields": {"keywords": CONCEPTS_METHOD}}}
        payload, canonical = _served(record)
        research = build_detail_fields(payload, canonical)["fields"]["research_content"]
        assert research["explicit"] == {}
        assert research["inferred"]["research_areas"] == {"value": ["Oviduct", "Porcine Sperm"],
                                                          "basis": "external_enrichment",
                                                          "source_name": "Illinois Experts"}
        assert payload["keywords_attribution"] == "inferred"

    def test_directory_keywords_are_an_external_inference(self, monkeypatch):
        # M166: the UIUC WIGG directory's keyword list, which looks like
        # Illinois Experts concepts, was stored as research text and shown as
        # the profile's own research ("Source says").
        import src.collectors.uiuc_json_faculty as wigg

        person = {"fullName": "Avery Example", "email": "person1@example.edu", "primaryTitle": "Professor",
                  "profileUrl": "https://ahs.example.edu/directory/profile/person1",
                  "primaryOffice": "Speech and Hearing Science", "keywords": ["Vocal Fatigue", "Room Acoustics"],
                  "jobProfiles": [{"jobType": "Faculty"}]}
        monkeypatch.setattr(wigg, "_fetch_json", lambda url: {"people": [person]})
        [record] = wigg.fetch_ahs()
        payload, canonical = _served(record)
        research = build_detail_fields(payload, canonical)["fields"]["research_content"]
        assert research["explicit"] == {}
        assert research["inferred"]["research_areas"] == {"value": ["Vocal Fatigue", "Room Acoustics"],
                                                          "basis": "external_enrichment"}
        assert payload["keywords_attribution"] == "inferred"

    def test_stated_research_beside_a_department_field_keeps_both_apart(self):
        record = {**_CASES["faculty_profile"], "source": "uiuc_faculty", "department": "Department of Physics",
                  "keywords": ["physics"],
                  "metadata": {"is_active": True, "last_verified": "2026-10-05T00:00:00",
                               "research_areas_raw": "Ultracold atoms; quantum simulation"}}
        research = _fields(record)["research_content"]
        assert research["explicit"]["research_areas"] == "Ultracold atoms; quantum simulation"
        assert research["inferred"]["research_areas"] == {"value": ["physics"], "basis": "system_tag"}

    def test_a_campus_collectors_own_tags_are_flagged_though_the_facts_drop_them(self):
        # The facts leave out the source-type tags a campus collector appends
        # (no topic); the cards still print them, so the flag marks them ours.
        record = _listing(source="duke_research_programs", campus_source_type="announcement",
                          keywords=["announcement", "undergraduate research"])
        record["metadata"]["discovered"] = True
        payload, canonical = _served(record)
        fields = build_detail_fields(payload, canonical)["fields"]
        assert "research_areas" not in fields["research_content"]["inferred"]
        assert payload["keywords_attribution"] == "inferred"

    @pytest.mark.parametrize("source,topics,majors", [
        # Simplify maps its category to topics and majors.
        ("simplify_internships", "system_tag", "system_tag"),
        # Tags a person typed into a program spec or a manual row.
        ("duke_research_programs", "system_tag", "configured"),
        ("manual", "system_tag", None),
        # A keyword bank or tagger read of the text.
        ("nsf_reu", "text_scan", "text_scan"),
        ("cmu_uro_projects", "text_scan", "text_scan"),
    ])
    def test_tags_we_assign_are_not_called_a_reading_of_the_page(self, source, topics, majors):
        # "Read from the page text by our pipeline" was the facts' label for a
        # program spec's or manual row's tags and Simplify's category-map
        # majors, none of them read off any page.
        fields = _fields(_listing(source=source, keywords=["machine learning"], eligibility={"majors": ["Biology"]}))
        assert fields["research_content"]["inferred"]["research_areas"]["basis"] == topics
        if topics == "system_tag":
            assert fields["research_content"]["provenance"]["observed_at"] is None
        elig = fields["eligibility"]
        assert (elig["inferred"].get("majors") or {}).get("basis") == majors
        assert ("majors" in elig["explicit"]) is (majors is None)


class TestResearchTextIsGeneric:
    """A professor's page that states only a field names no topic to write about.

    The detail payload says so, so the page can tell the student to read the
    profile first. Ranking reads the same two word lists and is not touched.
    """

    def _faculty(self, stated, **overrides) -> dict:
        record = {
            "id": "faculty-broad-1", "source": "example_faculty", "source_type": "faculty_research",
            "source_url": "https://example.edu/people/one", "url": "https://example.edu/people/one",
            "title": "Robin Example", "pi_name": "Robin Example", "organization": "Example University",
            "department": "Computing", "keywords": [], "eligibility": {}, "application": {},
            "metadata": {"is_active": True, "last_verified": "2026-12-28T00:00:00",
                         "research_areas_raw": stated},
        }
        record.update(overrides)
        return record

    def _flag(self, record: dict) -> bool:
        return research_text_is_generic(*_served(record))

    @pytest.mark.parametrize("stated", [
        "Artificial Intelligence", "mathematics", "Statistics and machine learning",
        "Materials science; mechanical engineering", "  Economics,  Statistics. ",
    ])
    def test_only_broad_fields(self, stated):
        assert self._flag(self._faculty(stated)) is True

    @pytest.mark.parametrize("stated", [
        "Computer vision", "Artificial Intelligence, scene understanding",
        "Mathematics of soft matter", None, "", " , ",
        # A heading the scrape kept. It names no field at all.
        "Research", " research. ",
    ])
    def test_a_named_topic_or_no_text_is_not_broad(self, stated):
        assert self._flag(self._faculty(stated)) is False

    def test_the_lists_are_the_rankers_own(self, monkeypatch):
        monkeypatch.setattr(ranker, "_BROAD_FIELDS", frozenset({"scene understanding"}))
        assert self._flag(self._faculty("Scene understanding")) is True

    def test_a_program_listing_is_never_flagged(self):
        record = self._faculty("Mathematics", source_type="summer_program", source="uiuc_sro")
        assert self._flag(record) is False

    def test_inferred_topics_do_not_answer_for_the_page(self):
        record = self._faculty("Artificial Intelligence", keywords=["image region"])
        record["metadata"]["inferred_fields"] = {"keywords": "derived:openalex_topics"}
        assert self._flag(record) is True
        record["metadata"]["research_areas_raw"] = None
        assert self._flag(record) is False

    def test_the_detail_endpoint_serves_the_flag(self, monkeypatch):
        for stated, expected in (("Artificial Intelligence", True), ("Computer vision", False)):
            record = self._faculty(stated)
            monkeypatch.setattr(opportunities_module, "load_opportunities_by_id", lambda r=record: {r["id"]: r})
            monkeypatch.setattr(opportunities_module, "release_visible_opportunity_by_id",
                                lambda by_id, oid: by_id.get(oid))
            response = _CLIENT.get(f"/api/opportunities/{record['id']}")
            assert response.status_code == 200, response.text
            body = response.json()
            assert body["research_text_is_generic"] is expected
            # A display hint: it may not move the version the writing tools bind to.
            assert body["writing_target_version"] == writing_target_version(body)


class TestLastSeenListed:
    """M177: a faculty page's footer dates the last run that listed the person.

    The duplicate merge carries a newer `last_seen_at` to the kept row without
    touching `last_verified`, because the row's own fields were read on the
    older day. The footer gets the first; every field keeps the second.
    """

    _VERIFIED = "2026-07-22T07:01:58.564068"
    _SEEN = "2026-11-04T15:41:29.960406"

    def _faculty(self, **metadata) -> dict:
        return {
            "id": "faculty-m177-1", "source": "dartmouth_faculty", "source_type": "faculty_research",
            "source_url": "https://example.edu/people/one", "url": "https://example.edu/people/one",
            "title": "Faculty One", "pi_name": "Faculty One", "organization": "Dartmouth College",
            "department": "Engineering", "keywords": ["fluid dynamics"],
            "eligibility": {}, "application": {"contact_method": "email"},
            "metadata": {"is_active": True, "last_verified": self._VERIFIED, "last_seen_at": self._SEEN,
                         "research_areas_raw": "Fluid dynamics", **metadata},
        }

    def _get(self, monkeypatch, record: dict) -> dict:
        monkeypatch.setattr(opportunities_module, "load_opportunities_by_id", lambda: {record["id"]: record})
        monkeypatch.setattr(opportunities_module, "release_visible_opportunity_by_id",
                            lambda by_id, oid: by_id.get(oid))
        response = _CLIENT.get(f"/api/opportunities/{record['id']}",
                               params={"_release_scope": opportunities_module.CURRENT_TRUTH_AWARE_SCOPE})
        assert response.status_code == 200, response.text
        return response.json()

    def test_a_faculty_detail_carries_the_day_it_was_last_seen_listed(self, monkeypatch):
        body = self._get(monkeypatch, self._faculty())
        assert body["last_seen_listed_at"] == "2026-11-04"
        # The day the fields were read is not moved by the listing.
        assert body["target_truth"]["verified_at"] == self._VERIFIED
        observed = {f["provenance"]["observed_at"] for f in body["detail_fields"]["fields"].values()}
        assert observed - {None} == {self._VERIFIED}
        assert "last_seen_at" not in body["metadata"]

    @pytest.mark.parametrize("witnessed", [False, True])
    def test_curated_fields_do_not_turn_the_run_date_into_a_page_read(self, monkeypatch, witnessed):
        metadata = {"verification_scope": "curated"}
        if witnessed:
            metadata["listing_seen_on_source"] = True
        body = self._get(monkeypatch, self._faculty(**metadata))
        assert body["last_seen_listed_at"] == ("2026-11-04" if witnessed else None)
        assert body["target_truth"]["verified_at"] is None
        assert all(f["provenance"]["observed_at"] is None for f in body["detail_fields"]["fields"].values())
        assert "listing_seen_on_source" not in body["metadata"]

    @pytest.mark.parametrize("source,unit", [
        ("jhu", "som"), ("jhu", "bsph"), ("northwestern", "kellogg"), ("northwestern", "feinberg"),
    ])
    def test_old_file_rosters_labeled_directory_do_not_date_a_faculty_page(self, monkeypatch, source, unit):
        record = self._faculty(verification_scope="directory")
        record.update(source=f"{source}_faculty", id=f"faculty-{source}-{unit}-abcde012")
        body = self._get(monkeypatch, record)
        assert body["metadata"]["verification_scope"] == "curated"
        assert body["last_seen_listed_at"] is None
        assert body["target_truth"]["verified_at"] is None

        # A subsequent real directory fetch under this stable id stays dated.
        record["metadata"]["listing_seen_on_source"] = True
        body = self._get(monkeypatch, record)
        assert body["metadata"]["verification_scope"] == "directory"
        assert body["last_seen_listed_at"] == "2026-11-04"
        assert body["target_truth"]["verified_at"] == self._VERIFIED

        # An individually verified profile was never simply a file-backed row.
        record["metadata"].update(verification_scope="profile", listing_seen_on_source=False)
        body = self._get(monkeypatch, record)
        assert body["last_seen_listed_at"] == "2026-11-04"
        assert body["target_truth"]["verified_at"] == self._VERIFIED

    @pytest.mark.parametrize("source,unit,harvested", [
        ("jhu", "bsph", "2026-07-10"), ("jhu", "som", "2026-07-26"),
        ("northwestern", "kellogg", "2026-07-10"), ("northwestern", "feinberg", "2026-07-10"),
    ])
    def test_a_file_roster_row_is_dated_by_the_day_its_file_was_harvested(
            self, monkeypatch, source, unit, harvested):
        """What a refresh writes for these rows: the file's day as the day the
        fields were read, and no sighting, because no run has listed them."""
        record = self._faculty(verification_scope="curated")
        record.update(source=f"{source}_faculty", id=f"faculty-{source}-{unit}-abcde012")
        record["metadata"].update(last_verified=harvested, last_seen_at=None)
        body = self._get(monkeypatch, record)
        assert body["last_seen_listed_at"] is None
        assert body["target_truth"]["verified_at"] == harvested
        observed = {f["provenance"]["observed_at"] for f in body["detail_fields"]["fields"].values()}
        assert observed - {None} == {harvested}

        # A run's clock under the same label is no read: the stamp every such
        # row carried until its first refresh with a harvest day to write.
        record["metadata"]["last_verified"] = self._VERIFIED
        body = self._get(monkeypatch, record)
        assert body["target_truth"]["verified_at"] is None and body["last_seen_listed_at"] is None

        # Nor does the day belong to a configured seed of a unit read live.
        record["metadata"]["last_verified"] = harvested
        record.update(source="dartmouth_faculty", id="faculty-dartmouth-engs-abcde012")
        assert self._get(monkeypatch, record)["target_truth"]["verified_at"] is None

    def test_a_deactivated_faculty_row_still_says_when_it_was_last_listed(self, monkeypatch):
        body = self._get(monkeypatch, self._faculty(is_active=False))
        assert body["target_truth"]["reason_code"] == "inactive"
        assert body["last_seen_listed_at"] == "2026-11-04"

    @pytest.mark.parametrize("seen", ["absent", None, "", "unknown", "last week", 20261104])
    def test_no_readable_sighting_is_never_filled_in_from_last_verified(self, monkeypatch, seen):
        record = self._faculty()
        if seen == "absent":
            del record["metadata"]["last_seen_at"]
        else:
            record["metadata"]["last_seen_at"] = seen
        assert self._get(monkeypatch, record)["last_seen_listed_at"] is None

    # A confirmed listing, and a row whose kind nobody has reviewed.
    @pytest.mark.parametrize("source_type", ["campus_program", None])
    def test_any_other_row_carries_none(self, monkeypatch, source_type):
        from backend.lib.public_opportunity_detail import project_public_detail

        record = _listing(source_type=source_type, metadata={
            "is_active": True, "listing_status": "open", "last_verified": self._VERIFIED, "last_seen_at": self._SEEN})
        body = self._get(monkeypatch, record)
        assert body["last_seen_listed_at"] is None
        assert body["target_truth"]["verified_at"] == self._VERIFIED
        assert "last_seen_at" not in body["metadata"]
        poisoned = {**record, "last_seen_listed_at": "2099-01-01"}
        poisoned_body = self._get(monkeypatch, poisoned)
        assert poisoned_body["last_seen_listed_at"] is None
        assert poisoned_body["writing_target_version"] == body["writing_target_version"]
        # The writing generators read this projection, not the response.
        assert "last_seen_listed_at" not in project_public_detail(poisoned)

    def test_a_corpus_value_of_the_same_name_is_neither_served_nor_versioned(self, monkeypatch):
        from backend.lib.public_opportunity_detail import project_public_detail

        clean = self._get(monkeypatch, self._faculty())
        poisoned = {**self._faculty(), "last_seen_listed_at": "2099-01-01"}
        body = self._get(monkeypatch, poisoned)
        assert body["last_seen_listed_at"] == "2026-11-04"
        assert body["writing_target_version"] == clean["writing_target_version"]
        # The writing generators read this projection, not the response.
        assert "last_seen_listed_at" not in project_public_detail(poisoned)

    def test_a_new_sighting_alone_does_not_change_the_writing_target(self, monkeypatch):
        from backend.lib.public_opportunity_detail import project_public_detail, writing_target_version

        record = self._faculty()
        before = self._get(monkeypatch, record)["writing_target_version"]
        record = self._faculty(last_seen_at="2026-11-09T15:00:00")
        after = self._get(monkeypatch, record)
        assert after["writing_target_version"] == before
        assert after["last_seen_listed_at"] == "2026-11-09"
        # The version the writing routes compute from the same record.
        assert writing_target_version(project_public_detail(record)) == before

    _LISTED_IN = {"name": "Faculty One", "source": "https://catalog.example.edu/programs/engineering/",
                  "edition": "2026-2027", "checked_on": "2026-11-04"}

    def test_a_day_that_a_course_catalogue_gave_names_its_edition(self, monkeypatch):
        from backend.lib.public_opportunity_detail import project_public_detail, writing_target_version

        plain = self._get(monkeypatch, self._faculty())
        assert "last_seen_listed_in" not in plain
        record = self._faculty(listing_observation=self._LISTED_IN)
        body = self._get(monkeypatch, record)
        assert body["last_seen_listed_at"] == "2026-11-04" and body["last_seen_listed_in"] == "2026-2027"
        # Which list named the person is the footer's, like the day: the row's
        # fields were not read again, so no draft's target moved.
        assert "listing_observation" not in body["metadata"]
        assert body["writing_target_version"] == plain["writing_target_version"]
        assert writing_target_version(project_public_detail(record)) == plain["writing_target_version"]
        assert "catalog.example.edu" not in json.dumps(body)

    @pytest.mark.parametrize("observation", [
        # The department's own page was read on a later day: that day is not the catalogue's.
        {**_LISTED_IN, "checked_on": "2026-10-28"},
        {**_LISTED_IN, "edition": "the current one"},
        {**_LISTED_IN, "edition": None},
        "2026-2027",
    ])
    def test_a_day_the_catalogue_did_not_give_names_no_edition(self, monkeypatch, observation):
        body = self._get(monkeypatch, self._faculty(listing_observation=observation))
        assert body["last_seen_listed_at"] == "2026-11-04" and "last_seen_listed_in" not in body

    def test_a_corpus_value_named_like_the_edition_is_neither_served_nor_versioned(self, monkeypatch):
        from backend.lib.public_opportunity_detail import project_public_detail

        clean = self._get(monkeypatch, self._faculty())
        poisoned = {**self._faculty(), "last_seen_listed_in": "2099-2100"}
        body = self._get(monkeypatch, poisoned)
        assert "last_seen_listed_in" not in body
        assert body["writing_target_version"] == clean["writing_target_version"]
        assert "last_seen_listed_in" not in project_public_detail(poisoned)


# ---------------------------------------------------------------------------
# Listing collectors wired to the contract (campus_graph, ucb_campus, uiuc_sro)
# ---------------------------------------------------------------------------
# One contract test per collector: each runs the collector's own record
# builder, then the detail route, and checks every facet it emits lands in the
# state its page supports. The spot check behind these rules (20 live pages
# per collector, 2026-10-09) found configured campus values stated on the page
# for 10 of 33 facets and contradicted by it for 5, and every SRO detail field
# either missed or read out of keyword windows.


def _detail(record: dict) -> tuple[dict, dict]:
    payload, canonical = _served(record)
    return payload, build_detail_fields(payload, canonical)["fields"]


# --- uiuc_sro ---------------------------------------------------------------

_SRO_LIST = "https://researchops.web.illinois.edu/?page=0"
_SRO_DETAIL = "https://researchops.web.illinois.edu/opportunity/example-reu"
_SRO_LINK = "https://reu.example.edu/"


def _sro_field(name: str, label: str, *items: str, hidden: bool = False) -> str:
    if hidden:
        return (f'<div class="block"><div class="field field--name-field-{name} '
                f'field--label-hidden field__item">{items[0]}</div></div>')
    inner = "".join(f'<div class="field__item">{item}</div>' for item in items)
    return (f'<div class="block"><div class="field field--name-field-{name} field--label-inline clearfix">'
            f'<div class="field__label">{label}</div>{inner}</div></div>')


def _sro_detail_html(*, citizenship="US Citizen, National, or Permanent Resident required",
                     compensation="$7,000", deadline=("deadline-date", "3/15/27"), anticipated="Yes",
                     body="<p>Students join a faculty lab for ten weeks.</p>",
                     heading="<h3>Eligibility Requirements</h3>", hidden_link=_SRO_LINK, extra="",
                     timing="Summer", duration="10 weeks") -> str:
    link = f'<a href="{_SRO_LINK}">{_SRO_LINK}</a>'
    first = [
        _sro_field("link-to-opportunity", "Link to Opportunity", link),
        _sro_field("contact-email", "Contact Email(s)", '<a href="mailto:reu@example.edu">reu@example.edu</a>'),
    ]
    second = [
        _sro_field("link-to-opportunity", "", f'<a href="{hidden_link}">{hidden_link}</a>', hidden=True),
        _sro_field("sponsoring-institution", "Sponsoring Institution", "Example State University"),
        _sro_field("location", "Location", "Springfield, IL"),
        _sro_field("timing", "Timing", timing) if timing else "",
        _sro_field(deadline[0], "Deadline", deadline[1]) if deadline else "",
        _sro_field("deadline-anticipated", "Anticipated Deadline?", anticipated) if anticipated else "",
        _sro_field("research-area", "Research Area", "Natural Sciences", "Science &amp; Technology"),
        _sro_field("duration", "Duration", duration) if duration else "",
        _sro_field("compensation", "Compensation", compensation) if compensation else "",
        _sro_field("citizenship-requirement", "Citizenship Requirement", citizenship) if citizenship else "",
    ]
    footer = ('<div class="views-element-container"><div class="views-row"><em class="views-field '
              'views-field-changed"><span class="views-label views-label-changed">This opportunity was '
              'last updated on </span><span class="field-content"><time datetime="2026-03-15T19:16:46-05:00" '
              'class="datetime">3/15/26</time></span></em></div></div>')
    return (f'<html><head><title>Example REU | Undergraduate Research Opportunities</title></head><body><main>'
            f'<article><h1>Example REU</h1><div class="field--name-body">{heading}{body}</div>'
            f'{"".join(first)}<div class="layout__region--second">{"".join(second)}</div>{extra}</article>'
            f'{footer}</main></body></html>')


def _sro_list_html(deadline="Anticipated 3/2/27", timing="Summer") -> str:
    return (
        '<html><body><table class="views-table"><tbody><tr>'
        '<td class="views-field views-field-title"><strong><a href="/opportunity/example-reu">Example REU</a>'
        '</strong><br>Students join a faculty lab.</td>'
        '<td class="views-field views-field-field-research-area">Natural Sciences, Science &amp; Technology</td>'
        f'<td class="views-field views-field-field-timing">{timing}</td>'
        f'<td class="views-field views-field-field-deadline-anticipated views-field-nothing">{deadline}</td>'
        '</tr></tbody></table></body></html>'
    )


def _sro_response(html: str, url: str):
    class Response:
        status_code, headers = 200, {}
        text = html
        content = html.encode()

        def raise_for_status(self):
            return None

    response = Response()
    response.url = url
    return response


def _sro_fetch(monkeypatch, detail_html: str | None, *, list_html: str | None = None) -> dict:
    """One list page, one detail page, through the collector's own fetch path."""
    empty = '<html><body><table class="views-table"><tbody></tbody></table></body></html>'

    def get(url, **kwargs):
        if url.endswith("?page=0"):
            return _sro_response(list_html or _sro_list_html(), url)
        if "?page=" in url:
            return _sro_response(empty, url)
        if detail_html is None:
            raise TimeoutError("detail page down")
        return _sro_response(detail_html, url)

    monkeypatch.setattr(sro.requests, "get", get)
    monkeypatch.setattr(sro, "DEEP_SCRAPE_DELAY", 0)
    monkeypatch.setattr(sro.UIUCSROCollector, "_rate_limit", lambda self: None)
    records, _ = sro.fetch_and_normalize_with_evidence(deep=True)
    assert len(records) == 1
    return records[0]


class TestUiucSroContract:
    def test_detail_page_fields_are_read_as_the_page_states_them(self, monkeypatch):
        record = _sro_fetch(monkeypatch, _sro_detail_html())
        assert record["metadata"][CAPTURE_KEY]["status"] == "captured"
        payload, fields = _detail(record)
        assert fields["school"]["explicit"] == {"institution": "Example State University"}
        assert fields["location"]["explicit"] == {"location": "Springfield, IL"}
        assert "location_attribution" not in payload
        assert fields["timing"]["inferred"]["deadline"] == {"value": "2027-03-15", "basis": "estimate"}
        assert fields["timing"]["explicit"]["application_window"] == "3/15/27 (anticipated)"
        assert fields["timing"]["explicit"]["duration"] == "Summer (10 weeks)"
        assert fields["funding"]["explicit"] == {"paid": "yes", "compensation": "$7,000"}
        elig = fields["eligibility"]
        assert elig["explicit"]["citizenship"] == "required"
        assert elig["explicit"]["work_authorization_notes"] == "US Citizen, National, or Permanent Resident required"
        assert elig["inferred"]["international_students"] == {"value": "no", "basis": "derived_from_source"}
        assert fields["research_content"]["explicit"]["research_areas"] == ["Natural Sciences", "Science & Technology"]
        assert fields["application_method"]["explicit"]["application_url"] == _SRO_LINK
        # Every fact is on the detail page; the list page it was found on
        # moves as rows are added and states none of the detail fields.
        checked = record["metadata"]["last_verified"]
        assert checked
        for name in ("school", "eligibility", "funding", "timing", "research_content"):
            assert fields[name]["provenance"] == {"source_url": _SRO_DETAIL, "observed_at": checked}, name

    def test_capture_accepts_the_structured_page(self):
        result = sro.UIUCSROCollector._capture_detail_html(
            _sro_detail_html(), source_url=_SRO_DETAIL, checked_at="2026-10-09T00:00:00+00:00",
        )
        assert result["status"] == "captured"
        sections = result["sources"][0]["sections"]
        assert any(s["heading"].endswith("Citizenship Requirement") for s in sections)

    @pytest.mark.parametrize("variant", ["unlabelled_condition", "hidden_link_differs"])
    def test_capture_still_refuses_what_it_cannot_place(self, variant):
        html = (_sro_detail_html(extra="<div>Applicants must be U.S. citizens.</div>")
                if variant == "unlabelled_condition"
                else _sro_detail_html(hidden_link="https://other.example.edu/apply"))
        result = sro.UIUCSROCollector._capture_detail_html(html, source_url=_SRO_DETAIL)
        assert result["status"] == "unsupported"

    def test_rolling_free_text_deadline(self, monkeypatch):
        record = _sro_fetch(monkeypatch, _sro_detail_html(deadline=("deadline-free-text", "Rolling"), anticipated=""))
        _, fields = _detail(record)
        assert fields["timing"]["explicit"]["rolling"] is True
        assert _where(fields["timing"], "deadline") == "unknown"

    def test_no_requirement_beside_a_restriction_is_unknown(self, monkeypatch):
        record = _sro_fetch(monkeypatch, _sro_detail_html(
            citizenship="No Citizenship Requirements",
            body="<p>Most program funding is restricted to U.S. citizens and permanent residents.</p>",
        ))
        _, fields = _detail(record)
        assert _where(fields["eligibility"], "citizenship") == "unknown"
        assert _where(fields["eligibility"], "international_students") == "unknown"
        assert fields["eligibility"]["explicit"]["work_authorization_notes"] == "No Citizenship Requirements"

    def test_no_requirement_is_stated_not_required(self, monkeypatch):
        record = _sro_fetch(monkeypatch, _sro_detail_html(citizenship="No Citizenship Requirements"))
        _, fields = _detail(record)
        assert fields["eligibility"]["explicit"]["citizenship"] == "not_required"
        assert fields["eligibility"]["inferred"]["international_students"]["value"] == "yes"

    def test_pay_without_a_compensation_field_is_a_text_scan(self, monkeypatch):
        record = _sro_fetch(monkeypatch, _sro_detail_html(
            compensation="", body="<p>Participants receive a stipend and housing.</p>",
        ))
        payload, fields = _detail(record)
        assert fields["funding"]["inferred"]["paid"] == {"value": "yes", "basis": "text_scan"}
        assert _where(fields["funding"], "compensation") == "unknown"
        assert payload["paid_attribution"] == "inferred"

    @pytest.mark.parametrize("compensation, paid", [
        ("Unpaid", "no"), ("No stipend", "no"), ("Not paid", "no"),
        ("$7,000", "yes"), ("Paid Program", "yes"), ("Stipend not provided", None),
    ])
    def test_compensation_field_decides_pay(self, monkeypatch, compensation, paid):
        # The description mentions a stipend: a keyword scan would say "yes"
        # whatever the field says, so it must not run behind a field.
        record = _sro_fetch(monkeypatch, _sro_detail_html(
            compensation=compensation, body="<p>Participants receive a stipend.</p>",
        ))
        _, fields = _detail(record)
        assert fields["funding"]["explicit"]["compensation"] == compensation
        if paid is None:
            assert _where(fields["funding"], "paid") == "unknown"
        else:
            assert fields["funding"]["explicit"]["paid"] == paid

    def test_a_compensation_value_without_pay_words_falls_back_to_the_description(self, monkeypatch):
        # "Varies" says neither paid nor unpaid, so the description's stipend
        # is read, and stamped as the keyword scan it is.
        record = _sro_fetch(monkeypatch, _sro_detail_html(
            compensation="Varies", body="<p>Participants receive a stipend.</p>",
        ))
        assert inferred_method(record, "paid") == sro.PAID_METHOD
        payload, fields = _detail(record)
        assert fields["funding"]["explicit"]["compensation"] == "Varies"
        assert fields["funding"]["inferred"]["paid"] == {"value": "yes", "basis": "text_scan"}
        assert payload["paid_attribution"] == "inferred"

    @pytest.mark.parametrize("compensation", [
        "Unpaid", "Unfunded", "Volunteer", "None", "No compensation", "No pay", "No stipend",
        "No salary", "Not paid", "Not funded",
    ])
    def test_each_unpaid_wording_reads_no(self, compensation):
        assert sro._paid_from_compensation(compensation) == "no"

    @pytest.mark.parametrize("compensation", [
        "Stipend: no", "Stipend: none", "Stipend not provided", "Housing, without stipend",
    ])
    def test_a_negated_pay_word_is_not_read_as_paid(self, compensation):
        # Each value names a stipend only to deny it; whether that is "no" or
        # unknown, it is not pay.
        assert sro._paid_from_compensation(compensation) != "yes"

    @pytest.mark.parametrize("compensation", [
        "$5,000 stipend; no housing", "$600/week, not including housing", "Paid, without housing",
        "Stipend: $3,000. Housing not provided.", "$15.60/hour, without housing",
        "$4,000 stipend. No housing or meals.", "$5,000 stipend; room and board not provided",
    ])
    def test_a_denied_benefit_beside_named_pay_reads_paid(self, compensation):
        assert sro._paid_from_compensation(compensation) == "yes"

    @pytest.mark.parametrize("compensation", [
        # The negation may run on through a list or past a full stop, the money
        # may be for something else, or the rest denies pay in other words:
        # none of these is read as paid.
        "No housing", "no housing, meals, or stipend", "No housing; $500 travel", "$5,000, no housing",
        "Room and board not included, $400", "No housing, $500", "$500 stipend; no housing or stipend",
        "Program fee: $500/week, housing not included", "Cost: $150 per week, housing not included",
        "Tuition must be paid in full; housing not included", "Housing: $800/month, no meals",
        "Housing and meals paid; no travel", "$500 travel stipend; no housing",
        "Housing is not provided. Neither is a stipend.", "No housing or meals; or stipend",
        "No housing. We don't offer a stipend.", "Stipend: N/A; no housing", "Stipend: $0; no housing",
        "Excluding travel and stipend; no housing",
        # Only the last comma clause is set aside: an earlier one may open a
        # list the negation runs through.
        "Room and board not included, $400 stipend", "No housing, $500 stipend",
    ])
    def test_a_denied_benefit_without_a_plain_pay_statement_stays_unknown(self, compensation):
        assert sro._paid_from_compensation(compensation) == "unknown"

    def test_a_field_that_only_denies_a_benefit_still_blocks_the_description_scan(self, monkeypatch):
        record = _sro_fetch(monkeypatch, _sro_detail_html(
            compensation="No housing", body="<p>Participants receive a $6,000 stipend.</p>",
        ))
        assert record["paid"] == "unknown"
        assert inferred_method(record, "paid") is None

    @pytest.mark.parametrize("value", [
        # "room and board" once read two ways, which doubled the work per item.
        "$5 stipend; no " + " and ".join(["room and board"] * 24) + " and x",
        # A looser amount or "Stipend:" pattern goes quadratic on these.
        "Stipend $5" + "," * 50000 + "x; no housing",
        "Stipend" + " " * 50000 + "x; no housing",
    ])
    def test_a_long_field_is_read_in_linear_time(self, value):
        started = time.perf_counter()
        assert sro._paid_from_compensation(value) == "unknown"
        assert time.perf_counter() - started < 0.5

    def test_page_without_timing_or_duration_has_no_duration(self, monkeypatch):
        record = _sro_fetch(monkeypatch, _sro_detail_html(timing="", duration=""),
                            list_html=_sro_list_html(timing=""))
        assert record["duration"] is None
        _, fields = _detail(record)
        assert _where(fields["timing"], "duration") == "unknown"

    def test_anticipated_flag_alone_is_not_a_deadline(self, monkeypatch):
        # A page with the "Anticipated Deadline? Yes" flag and no date: the
        # list row's "Anticipated 3/2/27" stands, not a deadline of "?Yes".
        record = _sro_fetch(monkeypatch, _sro_detail_html(deadline=None))
        assert record["deadline"] == "2027-03-02" and record["deadline_is_estimate"] is True
        assert record["metadata"]["deadline_note"] == "3/2/27 (anticipated)"

    def test_list_only_citizenship_scan_is_stamped(self):
        raw = RawOpportunity(
            source="uiuc_sro", source_url=_SRO_LIST, title="Example REU",
            description_raw="Applicants must be U.S. citizens or permanent residents.",
            url=_SRO_DETAIL, extra_fields={"research_area": "Natural Sciences", "timing": "Summer",
                                           "deadline_raw": "Anticipated 3/2/27"},
        )
        record = sro.raw_to_normalized(raw)
        assert record["eligibility"]["citizenship_required"] is True
        for path in ("eligibility.international_friendly", "eligibility.citizenship_required"):
            assert inferred_method(record, path) == sro.CITIZENSHIP_METHOD, path
        payload, fields = _detail(record)
        assert fields["eligibility"]["inferred"]["citizenship"] == {"value": "required", "basis": "text_scan"}
        assert payload["citizenship_attribution"] == "inferred"

    def test_scanned_welcome_is_not_a_stated_no_requirement(self):
        raw = RawOpportunity(
            source="uiuc_sro", source_url=_SRO_LIST, title="Example REU",
            description_raw="This program is open to international applicants.",
            url=_SRO_DETAIL, extra_fields={"research_area": "Natural Sciences", "timing": "Summer",
                                           "deadline_raw": "Anticipated 3/2/27"},
        )
        record = sro.raw_to_normalized(raw)
        assert record["eligibility"]["citizenship_required"] is False
        _, fields = _detail(record)
        assert _where(fields["eligibility"], "citizenship") == "unknown"
        assert fields["eligibility"]["inferred"]["international_students"] == {"value": "yes", "basis": "text_scan"}

    def test_a_firm_deadline_does_not_get_the_rolling_skill_boost(self):
        # A deadline with no "Anticipated" label is the posting's own, so the
        # row is not rolling and scores below a rolling posting that likewise
        # lists no skills.
        raw = RawOpportunity(
            source="uiuc_sro", source_url=_SRO_LIST, title="Example REU", description_raw="",
            url=_SRO_DETAIL, extra_fields={"research_area": "Natural Sciences", "timing": "Summer",
                                           "deadline_raw": "3/2/27"},
        )
        firm = sro.raw_to_normalized(raw)
        assert firm["deadline_is_estimate"] is False and firm["is_rolling"] is False
        rolling = dict(copy.deepcopy(firm), deadline=None, is_rolling=True)
        profile = {"year": "junior", "major": "Physics", "hard_skills": ["Python"]}
        assert score_eligibility(profile, firm)[0] < score_eligibility(profile, rolling)[0]

    def test_list_row_anticipated_deadline_is_an_estimate(self):
        raw = RawOpportunity(
            source="uiuc_sro", source_url=_SRO_LIST, title="Example REU", description_raw="",
            url=_SRO_DETAIL, extra_fields={"research_area": "Natural Sciences", "timing": "Summer",
                                           "deadline_raw": "Anticipated 3/2/27"},
        )
        record = sro.raw_to_normalized(raw)
        assert record["deadline"] == "2027-03-02" and record["deadline_is_estimate"] is True
        _, fields = _detail(record)
        assert fields["timing"]["inferred"]["deadline"]["basis"] == "estimate"
        assert fields["timing"]["explicit"]["application_window"] == "3/2/27 (anticipated)"

    def test_an_anticipated_deadline_keeps_the_rolling_skill_boost(self):
        # The cell used to fail to parse and R70-A then called the row rolling,
        # which the ranker rewards with a neutral skill score when a posting
        # lists no skills. The row is not rolling, but its score stays where it
        # was until the owner decides; an NSF REU Site, whose deadline is also
        # an estimate, never had the boost and does not gain it.
        raw = RawOpportunity(
            source="uiuc_sro", source_url=_SRO_LIST, title="Example REU", description_raw="",
            url=_SRO_DETAIL, extra_fields={"research_area": "Natural Sciences", "timing": "Summer",
                                           "deadline_raw": "Anticipated 3/2/27"},
        )
        record = sro.raw_to_normalized(raw)
        assert record["is_rolling"] is False
        profile = {"year": "junior", "major": "Physics", "hard_skills": ["Python"]}
        nsf_like = dict(copy.deepcopy(record), source="nsf_reu")
        rolling = dict(copy.deepcopy(record), deadline=None, deadline_is_estimate=False, is_rolling=True)
        score = score_eligibility(profile, record)[0]
        assert score == score_eligibility(profile, rolling)[0]
        assert score_eligibility(profile, nsf_like)[0] < score

    def test_list_only_refresh_keeps_the_detail_facts(self, monkeypatch, tmp_path):
        before = _sro_fetch(monkeypatch, _sro_detail_html())
        incoming = _sro_fetch(monkeypatch, None, list_html=_sro_list_html(deadline=""))
        path = tmp_path / "records.json"
        path.write_text(json.dumps([before]))
        sro.merge_into_processed([incoming], str(path))
        saved = json.loads(path.read_text())[0]
        for key in ("organization", "location", "duration", "deadline", "deadline_is_estimate",
                    "compensation_details", "eligibility", "application"):
            assert saved[key] == before[key], key
        assert saved["metadata"]["deadline_note"] == before["metadata"]["deadline_note"]
        assert saved["metadata"]["last_verified"] == before["metadata"]["last_verified"]

    def test_list_only_refresh_takes_the_lists_anticipated_deadline(self, monkeypatch, tmp_path):
        before = _sro_fetch(monkeypatch, _sro_detail_html(anticipated="No"))
        assert before["deadline"] == "2027-03-15" and before["deadline_is_estimate"] is False
        incoming = _sro_fetch(monkeypatch, None)
        path = tmp_path / "records.json"
        path.write_text(json.dumps([before]))
        sro.merge_into_processed([incoming], str(path))
        saved = json.loads(path.read_text())[0]
        # The list row is the newer deadline observation, and its "Anticipated"
        # label travels with it rather than the old page's "No".
        assert saved["deadline"] == "2027-03-02"
        assert saved["deadline_is_estimate"] is True
        assert saved["metadata"]["deadline_note"] == "3/2/27 (anticipated)"

    @pytest.mark.parametrize("citizenship, intl, notes", [
        (False, "yes", "weeks Compensation $7,000 Citizenship Requirement No Citize | Citizenship Re"),
        (True, "no", "Citizenship Requirement US Citizen, National, or Permanent Re"),
        # windows from the description alone, joined with no field label in them
        (True, "no", "nts must be US citizens or permanent residents. Apply | must be US citizens or perm"),
        (True, "no", ""),  # the page had no keyword window at all: the description was scanned
        (True, "no", "  "),  # blank is empty
    ])
    def test_legacy_record_degrades_without_a_rescrape(self, citizenship, intl, notes):
        # The shape every SRO row has on main: found on a list page, notes
        # assembled from keyword windows, and the citizenship rule and intl
        # answer read by a keyword scan of the whole page — 5 such rows say
        # "required" beside a field reading "No Citizenship Requirements".
        legacy = _listing(
            id="sro-legacy", source="uiuc_sro", source_type="summer_program",
            source_url=_SRO_LIST, url=_SRO_DETAIL, organization="", location="",
            keywords=["Natural Sciences"], duration="Summer", paid="yes",
            eligibility={
                "citizenship_required": citizenship, "international_friendly": intl,
                "work_auth_notes": notes,
            },
        )
        payload, fields = _detail(legacy)
        _, canonical = _served(legacy)
        for path in ("eligibility.international_friendly", "eligibility.citizenship_required"):
            assert inferred_method(canonical, path) == SRO_SCANNED_CITIZENSHIP_METHOD, path
        # A window note dates the row to before Compensation was read; an
        # empty one does not (the current collector writes it when the page
        # has no Citizenship Requirement field, and reads Compensation).
        if notes.strip():
            assert inferred_method(canonical, "paid") == SRO_SCANNED_PAY_METHOD
            assert fields["funding"]["inferred"]["paid"] == {"value": "yes", "basis": "text_scan"}
            assert payload["paid_attribution"] == "inferred"
        else:
            assert inferred_method(canonical, "paid") is None
        elig = fields["eligibility"]
        assert elig["inferred"]["international_students"] == {"value": intl, "basis": "text_scan"}
        if citizenship:
            assert elig["inferred"]["citizenship"] == {"value": "required", "basis": "text_scan"}
        else:
            assert _where(elig, "citizenship") == "unknown"
        assert payload["international_attribution"] == payload["citizenship_attribution"] == "inferred"
        assert _where(elig, "work_authorization_notes") == "unknown"
        assert fields["research_content"]["explicit"]["research_areas"] == ["Natural Sciences"]
        assert fields["eligibility"]["provenance"]["source_url"] == _SRO_DETAIL

    @pytest.mark.parametrize("paid, method", [
        ("stipend", SRO_SCANNED_PAY_METHOD), ("no", SRO_SCANNED_PAY_METHOD), ("unknown", None),
    ])
    def test_legacy_scanned_pay_is_stamped_whatever_it_says(self, paid, method):
        legacy = _listing(
            id="sro-legacy", source="uiuc_sro", source_url=_SRO_LIST, url=_SRO_DETAIL, paid=paid,
            eligibility={"work_auth_notes": "Citizenship Requirement US Citizen, National, or Permanent Re"},
        )
        _, canonical = _served(legacy)
        assert inferred_method(canonical, "paid") == method

    @pytest.mark.parametrize("citizenship, intl, method", [
        (True, "no", SRO_SCANNED_CITIZENSHIP_METHOD), (False, "yes", SRO_SCANNED_CITIZENSHIP_METHOD),
        (None, "unknown", None),
    ])
    def test_legacy_scanned_citizenship_is_stamped_only_when_it_answers(self, citizenship, intl, method):
        legacy = _listing(
            id="sro-legacy", source="uiuc_sro", source_url=_SRO_LIST, url=_SRO_DETAIL,
            eligibility={"citizenship_required": citizenship, "international_friendly": intl,
                         "work_auth_notes": ""},
        )
        _, canonical = _served(legacy)
        assert inferred_method(canonical, "eligibility.citizenship_required") == method
        assert inferred_method(canonical, "eligibility.international_friendly") == method


# --- campus_graph / ucb_campus ---------------------------------------------

_SPEC_URL = "https://example.edu/surf"


def _campus_school() -> dict:
    spec = cg.program(
        "surf", "Summer Research Fellowship", _SPEC_URL, "Ten weeks in a faculty lab.",
        department="Biology", lab_or_program="SURF", paid="stipend", compensation="$5,000",
        eligibility_majors=["Biology"], preferred_year=["junior", "senior"],
        international_friendly="yes", deadline_note="Applications due March 1",
        keywords=["cell biology"],
    )
    return {
        "school_slug": "example", "organization": "Example University", "location": "Example, ST",
        "emit": {"campus": ("example_research_programs", "example", "campus")},
        "sources": [{
            "source_name": "example_programs", "source_type": cg.PROGRAM, "emit": "campus",
            "crawl": cg.STATIC, "seeds": [_SPEC_URL], "programs": [spec],
        }],
    }


_CONFIGURED_FACETS = (
    ("eligibility", "majors", ["Biology"]),
    ("eligibility", "class_year", ["junior", "senior"]),
    ("eligibility", "international_students", "yes"),
    ("funding", "paid", "stipend"),
    ("funding", "compensation", "$5,000"),
    ("timing", "application_window", "Applications due March 1"),
)


class TestCampusGraphContract:
    def _configured(self) -> dict:
        school = _campus_school()
        source = school["sources"][0]
        return cg._normalize_program(school, source, source["programs"][0], seed_page_verified=True)

    def _discovered(self) -> dict:
        school = _campus_school()
        return cg._normalize_discovered(
            school, school["sources"][0], "Summer research openings", "https://example.edu/news/1", "Openings.",
        )

    def test_configured_values_are_ours_not_the_pages(self):
        payload, fields = _detail(self._configured())
        assert fields["school"]["explicit"] == {"institution": "Example University"}
        assert fields["department"]["explicit"] == {"department": "Biology"}
        assert fields["professor_or_lab"]["explicit"] == {"lab_or_program": "SURF"}
        for field, facet, value in _CONFIGURED_FACETS:
            assert fields[field]["inferred"][facet] == {"value": value, "basis": BASIS_CONFIGURED}, facet
            assert facet not in fields[field]["explicit"], facet
        assert _where(fields["eligibility"], "citizenship") == "unknown"
        assert _where(fields["location"], "location") == "unknown"

    def test_badges_and_ranker_agree_with_the_detail_facts(self):
        payload, _ = _detail(self._configured())
        for key in ("paid_attribution", "international_attribution", "citizenship_attribution",
                    "majors_attribution", "preferred_year_attribution"):
            assert payload[key] == "inferred", key
        _, canonical = _served(self._configured())
        _, fits, _ = score_upside({}, canonical)
        assert "Includes stipend" not in fits

    def test_configured_compensation_is_flagged_for_the_cards(self):
        # M96: the results card and compare table print compensation prose
        # beside the pay badge; a program spec's prose is ours, as its pay is.
        payload, _ = _detail(self._configured())
        assert payload["compensation_details"] == "$5,000"
        assert payload["compensation_attribution"] == "inferred"
        stated, _ = _detail(self._with_page(self._STATES))
        assert "compensation_attribution" not in stated
        posting, _ = _detail(_listing(compensation_details="$600 per week"))
        assert "compensation_attribution" not in posting

    def test_configured_majors_and_years_say_they_came_from_our_config(self):
        payload, _ = _detail(self._configured())
        assert payload["majors_basis"] == "configured"
        assert payload["preferred_year_basis"] == "configured"

    def test_a_stamped_list_keeps_its_own_basis(self):
        record = self._configured()
        record["metadata"]["inferred_fields"] = {
            "eligibility.majors": "rule:research_area_bank", "eligibility.preferred_year": "rule:text_scan"}
        payload, _ = _detail(record)
        assert payload["majors_attribution"] == payload["preferred_year_attribution"] == "inferred"
        assert "majors_basis" not in payload
        assert "preferred_year_basis" not in payload

    def test_a_programs_own_lists_are_configured_not_a_source_default(self):
        # Shaped like purdue-7dc8e5d17382 (2026-10-12): the program spec's own
        # major and class-year lists, unstamped, and no page text states them.
        # The detail facts called them "A default we apply to this source"
        # while the payload already said `configured`.
        record = _listing(
            id="purdue-like", source="purdue_research_programs", source_type="campus_department",
            title="Summer Undergraduate Research Fellowship (SURF) — Engineering (Purdue)", paid="stipend",
            eligibility={"preferred_year": ["sophomore", "junior"], "majors": ["Engineering", "Computer Science"],
                         "international_friendly": "unknown", "citizenship_required": None},
            metadata={"is_active": True, "last_verified": "2026-09-30T06:06:42", "shared_program_page": False,
                      "deadline_note": "Annual summer cycle; applications typically due late winter."},
        )
        payload, fields = _detail(record)
        assert payload["majors_basis"] == payload["preferred_year_basis"] == "configured"
        assert fields["eligibility"]["inferred"] == {
            "majors": {"value": ["Engineering", "Computer Science"], "basis": BASIS_CONFIGURED},
            "class_year": {"value": ["sophomore", "junior"], "basis": BASIS_CONFIGURED},
        }
        # Nothing on the page produced them, so the field is not dated by it.
        assert fields["eligibility"]["provenance"]["observed_at"] is None

    def test_a_programs_own_pay_intl_and_deadline_note_are_configured(self):
        # Shaped like purdue-af71941ba814 (2026-10-12): a lab spec's intl
        # answer, compensation and deadline note, none stated on a page the row
        # carries. The facts called each "A default we apply to this source".
        record = _listing(
            id="purdue-like-lab", source="purdue_labs", source_type="campus_lab",
            title="Purdue Experimental Mathematics Lab (PXML) — Purdue University", paid="yes",
            compensation_details="Varies; some credit/funded roles",
            eligibility={"international_friendly": "yes", "citizenship_required": False},
            metadata={"is_active": True, "last_verified": "2026-09-30T06:06:42", "shared_program_page": False,
                      "deadline_note": "Applications each semester"},
        )
        _, canonical = _served(record)
        # The load-time stamp is the configured program's own, not a source default.
        assert inferred_method(canonical, "paid") == CONFIGURED_PROGRAM_METHOD
        assert inferred_method(canonical, "eligibility.international_friendly") == CONFIGURED_PROGRAM_METHOD
        _, fields = _detail(record)
        assert fields["eligibility"]["inferred"] == {
            "international_students": {"value": "yes", "basis": BASIS_CONFIGURED}}
        assert fields["funding"]["inferred"] == {
            "paid": {"value": "yes", "basis": BASIS_CONFIGURED},
            "compensation": {"value": "Varies; some credit/funded roles", "basis": BASIS_CONFIGURED},
        }
        assert fields["timing"]["inferred"]["application_window"] == {
            "value": "Applications each semester", "basis": BASIS_CONFIGURED}
        record["eligibility"] = {"international_friendly": "no", "citizenship_required": True}
        _, fields = _detail(record)
        assert fields["eligibility"]["inferred"]["citizenship"] == {"value": "required", "basis": BASIS_CONFIGURED}
        assert fields["funding"]["provenance"]["observed_at"] is None

    def test_a_source_wide_default_keeps_the_collector_default_basis(self):
        record = self._configured()
        record["metadata"]["inferred_fields"] = {"eligibility.majors": "default:every_row", "paid": "default:every_row"}
        _, fields = _detail(record)
        assert fields["eligibility"]["inferred"]["majors"]["basis"] == BASIS_COLLECTOR_DEFAULT
        assert fields["funding"]["inferred"]["paid"]["basis"] == BASIS_COLLECTOR_DEFAULT
        _, fields = _detail(_CASES["simplify_internship_template"])
        assert fields["funding"]["inferred"]["paid"]["basis"] == BASIS_COLLECTOR_DEFAULT

    @pytest.mark.parametrize("paid", ["yes", "stipend", "no"])
    def test_configured_pay_is_stamped_whatever_it_says(self, paid):
        record = self._configured()
        record["paid"] = paid
        _, canonical = _served(record)
        assert inferred_method(canonical, "paid") == CONFIGURED_PROGRAM_METHOD

    _HEDGED_YEARS = "Our listing suggests junior, senior students — not confirmed on the program page"
    _HEDGED_MAJORS = "Our listing suggests Biology majors — not confirmed on the program page"

    def test_match_reasons_do_not_call_configured_terms_the_programs(self):
        # Configured majors and class years still score as stated (an owner
        # decision); only the sentences stop presenting them as the program's.
        _, canonical = _served(self._configured())
        fit = {"year": "junior", "major": "Biology", "hard_skills": []}
        miss = {"year": "freshman", "major": "History", "hard_skills": []}
        _, fits, _ = score_eligibility(fit, canonical)
        assert "Your major (Biology) may fit this program" in fits
        assert "Your class year (junior) may fit this program" in fits
        assert not any("direct match" in text or text.startswith("Accepts ") for text in fits)
        # Same display tier as the sentences they replace.
        assert {_reason_priority(text) for text in fits} == {6}
        _, related, _ = score_eligibility(dict(fit, major="Chemistry"), canonical)
        assert "Your major (Chemistry) may be related to this program" in related
        # A miss is still a concern (the owner, 2026-10-10), said as ours.
        _, _, gaps = score_eligibility(miss, canonical)
        assert gaps == [self._HEDGED_YEARS, self._HEDGED_MAJORS]
        posting = dict(copy.deepcopy(canonical), source="example_postings")
        for profile in (fit, miss):
            assert score_eligibility(profile, canonical)[0] == score_eligibility(profile, posting)[0]
        _, posting_fits, _ = score_eligibility(fit, posting)
        _, _, posting_gaps = score_eligibility(miss, posting)
        assert "Your major (Biology) is a direct match" in posting_fits
        assert posting_gaps == ["Typically targets junior, senior", "Prefers Biology"]
        # Reasons are part of the matcher version, and the fingerprint cannot
        # see a sentence change: cached explanations must not keep the old ones.
        assert int(MATCHER_VERSION.split(".")[0]) >= 21

    def test_template_class_years_get_no_attribution(self):
        record = self._configured()
        record["eligibility"]["preferred_year"] = ["freshman", "sophomore", "junior", "senior"]
        payload, fields = _detail(record)
        assert _where(fields["eligibility"], "class_year") == "unknown"
        assert "preferred_year_attribution" not in payload

    def test_collector_constants_are_not_research_areas(self):
        _, configured = _detail(self._configured())
        assert configured["research_content"]["inferred"]["research_areas"]["value"] == ["cell biology"]
        _, discovered = _detail(self._discovered())
        assert configured["research_content"]["explicit"] == {}
        assert discovered["research_content"]["state"] == "unknown"

    def test_observed_at_only_where_something_was_read_off_the_page(self):
        record = self._configured()
        _, fields = _detail(record)
        seen = record["metadata"]["last_verified"]
        assert fields["school"]["provenance"] == {"source_url": _SPEC_URL, "observed_at": seen}
        for name in ("eligibility", "funding"):
            # Every facet is a configured value: the page was loaded, but
            # nothing on it was read to produce these.
            assert fields[name]["provenance"] == {"source_url": _SPEC_URL, "observed_at": None}, name

    def test_discovered_lists_are_not_curated(self):
        record = self._discovered()
        record["eligibility"]["majors"] = ["Chemistry"]
        _, fields = _detail(record)
        assert fields["eligibility"]["inferred"]["majors"]["basis"] == "text_scan"

    @pytest.mark.parametrize("kind", ["configured", "discovered"])
    def test_page_scanned_name_is_not_a_principal_investigator(self, kind):
        record = self._configured() if kind == "configured" else self._discovered()
        record["pi_name"] = "Team ProjectsGroup Conference Travel"
        payload, fields = _detail(record)
        assert "pi_name" not in payload
        assert _where(fields["professor_or_lab"], "principal_investigator") == "unknown"

    def test_hand_entered_rows_stay_source(self):
        fields = _fields(_listing(
            source="manual", source_type="manual", paid="stipend",
            eligibility={"majors": ["Biology"], "international_friendly": "yes"},
        ))
        assert fields["eligibility"]["explicit"]["majors"] == ["Biology"]
        assert fields["funding"]["explicit"]["paid"] == "stipend"

    # The owner's rule (2026-10-09): a configured value the page text states
    # is the page's, shown in its words with where and when they were read;
    # one it does not state, or says otherwise about, stays ours.

    def _with_page(self, excerpt: str) -> dict:
        school = _campus_school()
        source = school["sources"][0]
        return cg._normalize_program(school, source, source["programs"][0], extra_desc=excerpt,
                                     seed_page_verified=True)

    _STATES = (
        "Fellows receive a $5,000 stipend. International students are eligible to apply. "
        "Open to juniors and seniors majoring in Biology. Applications are due March 1."
    )

    def test_values_the_page_text_states_are_the_pages_in_its_words(self):
        record = self._with_page(self._STATES)
        _, fields = _detail(record)
        seen = record["metadata"]["last_verified"]
        sentences = {
            ("eligibility", "majors"): "Open to juniors and seniors majoring in Biology.",
            ("eligibility", "class_year"): "Open to juniors and seniors majoring in Biology.",
            ("eligibility", "international_students"): "International students are eligible to apply.",
            ("funding", "paid"): "Fellows receive a $5,000 stipend.",
            ("funding", "compensation"): "Fellows receive a $5,000 stipend.",
            ("timing", "application_window"): "Applications are due March 1.",
        }
        for field, facet, value in _CONFIGURED_FACETS:
            assert fields[field]["explicit"][facet] == value, facet
            assert facet not in fields[field]["inferred"], facet
            assert fields[field]["quotes"][facet] == {
                "text": sentences[field, facet], "source_url": _SPEC_URL, "observed_at": seen}, facet
        # "Not required" rests on the same sentence as the welcome.
        assert fields["eligibility"]["explicit"]["citizenship"] == "not_required"
        assert fields["eligibility"]["quotes"]["citizenship"]["text"] == "International students are eligible to apply."
        for name in ("eligibility", "funding", "timing"):
            assert fields[name]["provenance"] == {"source_url": _SPEC_URL, "observed_at": seen}, name
        for facet in CONFIGURED_FACT_PATHS:
            assert configured_fact(record, facet).state == FACT_STATED, facet

    def test_badges_stamps_and_reasons_follow_the_page_text(self):
        stated = self._with_page(self._STATES)
        payload, _ = _detail(stated)
        for key in ("paid_attribution", "international_attribution", "citizenship_attribution",
                    "majors_attribution", "preferred_year_attribution"):
            assert key not in payload, key
        _, canonical = _served(stated)
        for path in ("paid", "eligibility.international_friendly", "eligibility.citizenship_required"):
            assert inferred_method(canonical, path) is None, path
        assert "Includes stipend" in score_upside({}, canonical)[1]
        fit = {"year": "junior", "major": "Biology", "hard_skills": []}
        miss = {"year": "freshman", "major": "History", "hard_skills": []}
        assert {"Your major (Biology) is a direct match", "Accepts junior students"} <= set(
            score_eligibility(fit, canonical)[1])
        assert {"Prefers Biology", "Typically targets junior, senior"} <= set(score_eligibility(miss, canonical)[2])
        # Scores do not move (an owner decision): only words and labels do.
        _, ours = _served(self._configured())
        for profile in (fit, miss, {}):
            assert score_eligibility(profile, canonical)[0] == score_eligibility(profile, ours)[0]
            assert score_upside(profile, canonical)[0] == score_upside(profile, ours)[0]

    def test_values_the_page_text_does_not_state_stay_ours(self):
        # Near words that are not the value: a scholarship is not a stipend,
        # "International" names a research-abroad office, Biochemistry is not
        # Biology, a senior thesis names no class year, and a hedge states
        # nothing.
        record = self._with_page(
            "Scholars receive a scholarship through International Programs. "
            "Biochemistry students write a senior thesis. Applications may be due March 1."
        )
        payload, fields = _detail(record)
        for field, facet, value in _CONFIGURED_FACETS:
            assert fields[field]["inferred"][facet] == {"value": value, "basis": BASIS_CONFIGURED}, facet
            assert facet not in fields[field]["explicit"], facet
        for name in ("eligibility", "funding", "timing"):
            assert fields[name]["quotes"] == {}, name
            assert fields[name]["provenance"]["observed_at"] is None, name
        for key in ("paid_attribution", "international_attribution", "majors_attribution",
                    "preferred_year_attribution"):
            assert payload[key] == "inferred", key
        for facet in CONFIGURED_FACT_PATHS:
            assert configured_fact(record, facet) == ConfiguredFact(FACT_UNSTATED), facet

    def test_values_the_page_contradicts_stay_ours_and_are_flagged(self):
        record = self._with_page(
            "Research positions are unpaid. Applicants must be U.S. citizens. "
            "Open to sophomores and juniors from all majors. Application deadline: February 12, 2027."
        )
        payload, fields = _detail(record)
        for field, facet, value in _CONFIGURED_FACETS:
            assert fields[field]["inferred"][facet] == {"value": value, "basis": BASIS_CONFIGURED}, facet
            assert fields[field]["quotes"] == {}, facet
        expected = {
            "paid": "Research positions are unpaid.",
            "international_students": "Applicants must be U.S. citizens.",
            "majors": "Open to sophomores and juniors from all majors.",
            "class_year": "Open to sophomores and juniors from all majors.",
            "application_window": "Application deadline: February 12, 2027.",
        }
        seen = record["metadata"]["last_verified"]
        for facet, quote in expected.items():
            assert configured_fact(record, facet) == ConfiguredFact(FACT_CONTRADICTED, quote, _SPEC_URL, seen), facet
        assert payload["paid_attribution"] == "inferred"

    def test_the_saved_resume_target_flags_a_deadline_note_the_page_does_not_state(self):
        # M92: the tracker résumé page labels the saved note from this flag,
        # by the rule the detail facts use for the application window.
        contradicted = self._with_page("Application deadline: February 12, 2027.")
        posting = _listing(metadata={"is_active": True, "deadline_note": "Applications due March 1"})
        for record, flag in ((self._configured(), "inferred"), (contradicted, "inferred"),
                             (self._with_page(self._STATES), None), (posting, None)):
            payload, canonical = _served(record)
            assert payload.get("deadline_note_attribution") == flag
            target = authoritative_target(canonical)
            assert target["criteria"]["timing"]["deadline_note"] == "Applications due March 1"
            assert target["criteria"]["attribution"].get("deadline_note_attribution") == flag

    _NOT_ON_PAGE = " — not confirmed on the program page"

    def test_ask_ai_gives_configured_terms_the_page_does_not_state_as_our_listings(self):
        # M92: Ask AI's prompt and its local fallback say such a value is our
        # listing's suggestion; a value the page text states stays the program's.
        _, ours = _served(self._configured())
        unstated = opportunities_module._configured_unstated(ours)
        prompt = opportunities_module._build_chat_system_prompt(_redact(ours), None, unstated)
        fallback = opportunities_module._local_chat_fallback(_redact(ours), "Who can apply?", unstated)
        for line in (f"- Majors: our listing suggests Biology{self._NOT_ON_PAGE}",
                     f"- Class years: our listing suggests junior, senior{self._NOT_ON_PAGE}",
                     f"- Paid: our listing suggests stipend{self._NOT_ON_PAGE}; "
                     f"compensation: our listing suggests $5,000{self._NOT_ON_PAGE}",
                     f"- International friendly: our listing suggests yes{self._NOT_ON_PAGE}",
                     "never present it as the program's requirement"):
            assert line in prompt, line
        assert "Eligible majors" not in prompt and "Preferred years" not in prompt
        assert f"- Majors: our listing suggests Biology{self._NOT_ON_PAGE}." in fallback
        assert f"paid: our listing suggests stipend{self._NOT_ON_PAGE};" in fallback
        assert f"International-friendly: our listing suggests yes{self._NOT_ON_PAGE};" in fallback
        assert "Eligible majors" not in fallback

        _, stated = _served(self._with_page(self._STATES))
        prompt = opportunities_module._build_chat_system_prompt(_redact(stated), None, None)
        for line in ("- Eligible majors: Biology", "- Preferred years: junior, senior",
                     "- Paid: stipend; compensation: $5,000", "- International friendly: yes"):
            assert line in prompt, line
        assert "our listing suggests" not in prompt
        assert "our listing suggests" not in opportunities_module._local_chat_fallback(_redact(stated), "?")

    def test_ask_ai_does_not_state_rolling_from_the_blanket_default(self):
        # is_rolling is True on every campus program row. The prompt called a
        # row with a March deadline note "rolling: True"; it now says rolling
        # only for a note that says so, as our listing's when the page does not.
        record = self._configured()
        assert record["is_rolling"] is True
        _, ours = _served(record)
        prompt = opportunities_module._build_chat_system_prompt(
            _redact(ours), None, opportunities_module._configured_unstated(ours))
        assert "(rolling: not stated)" in prompt and "rolling: True" not in prompt

        record["metadata"]["deadline_note"] = "Rolling; SURF cycles for summer"
        _, ours = _served(record)
        prompt = opportunities_module._build_chat_system_prompt(
            _redact(ours), None, opportunities_module._configured_unstated(ours))
        assert f"(rolling: our listing's note says rolling{self._NOT_ON_PAGE})" in prompt

        stated = self._with_page("Applications are accepted on a rolling basis.")
        stated["metadata"]["deadline_note"] = "Rolling"
        _, theirs = _served(stated)
        prompt = opportunities_module._build_chat_system_prompt(
            _redact(theirs), None, opportunities_module._configured_unstated(theirs))
        assert "(rolling: True)" in prompt

    def test_ask_ai_reads_the_page_text_off_the_canonical_record(self, monkeypatch):
        # The public payload drops the captured passages, so the route checks
        # the record it loaded: the years and pay this passage states stay
        # the program's, and the majors it does not state are ours.
        record = self._configured()
        record["metadata"]["contact_instruction_sources"] = [{
            "source_url": _SPEC_URL + "/apply", "record_source_url": _SPEC_URL,
            "checked_at": "2026-10-05T15:17:16+00:00",
            "sections": [{"heading": "Eligibility", "text": "Open to juniors and seniors. "
                                                            "Fellows receive a $5,000 stipend."}]}]
        _, canonical = _served(record)
        captured = {}

        def capture(messages, _model_id=None):
            captured["system"] = messages[0]["content"]

        monkeypatch.setattr(opportunities_module, "load_opportunities_by_id", lambda: {canonical["id"]: canonical})
        monkeypatch.setattr(opportunities_module, "release_visible_opportunity_by_id", lambda by_id, oid: by_id.get(oid))
        monkeypatch.setattr(opportunities_module, "_llm_chat_call", capture)
        response = _CLIENT.post(f"/api/opportunities/{canonical['id']}/chat", json={"message": "Who can apply?"})
        assert response.status_code == 200, response.text
        reply = response.json()["reply"]
        for text in (captured["system"], reply):
            assert f"Majors: our listing suggests Biology{self._NOT_ON_PAGE}" in text
        for line in ("- Preferred years: junior, senior", "- Paid: stipend; compensation: $5,000"):
            assert line in captured["system"], line
        assert "paid: stipend;" in reply

    def test_a_default_class_year_list_the_page_names_is_the_pages(self):
        record = self._with_page("Awards are made to first-years, sophomores, and juniors.")
        record["eligibility"]["preferred_year"] = ["freshman", "sophomore", "junior"]
        _, fields = _detail(record)
        assert fields["eligibility"]["explicit"]["class_year"] == ["freshman", "sophomore", "junior"]
        assert fields["eligibility"]["quotes"]["class_year"]["text"] == (
            "Awards are made to first-years, sophomores, and juniors.")
        silent = self._with_page("Ten weeks in a faculty lab.")
        silent["eligibility"]["preferred_year"] = ["freshman", "sophomore", "junior"]
        assert _where(_detail(silent)[1]["eligibility"], "class_year") == "unknown"

    def test_a_stated_all_majors_answer_names_no_preference(self):
        record = self._with_page("Open to students of all majors.")
        record["eligibility"]["majors"] = ["all"]
        _, canonical = _served(record)
        assert configured_fact(canonical, "majors").quote == "Open to students of all majors."
        _, _, gaps = score_eligibility({"year": "junior", "major": "History", "hard_skills": []}, canonical)
        assert not any(text.startswith("Prefers") for text in gaps)
        # Beside majors it names, the answer is no preference either: the page
        # still welcomes every major.
        record = self._with_page("Open to students in Biology or any department.")
        record["eligibility"]["majors"] = ["Biology", "any department"]
        _, canonical = _served(record)
        assert configured_fact(canonical, "majors").state == FACT_STATED
        _, _, gaps = score_eligibility({"year": "junior", "major": "History", "hard_skills": []}, canonical)
        assert not any(text.startswith("Prefers") for text in gaps), gaps

    # The owner (2026-10-10): a configured class year or major list the page
    # text does not state is a concern where a stated one would be, in words
    # that say it is our listing's. "Typically targets" and "Prefers" stay the
    # sentences for a list the page states.

    def test_unstated_configured_class_years_are_a_hedged_gap(self):
        freshman = {"year": "freshman", "major": "Biology", "hard_skills": []}
        _, ours = _served(self._configured())
        _, stated = _served(self._with_page(self._STATES))
        assert score_eligibility(freshman, ours)[2] == [self._HEDGED_YEARS]
        assert score_eligibility(freshman, stated)[2] == ["Typically targets junior, senior"]
        # A graduate student hears it as ours too.
        graduate = dict(freshman, year="graduate")
        assert score_eligibility(graduate, ours)[2] == [
            "Our listing suggests this is for undergraduates — not confirmed on the program page"]
        assert score_eligibility(graduate, stated)[2] == ["For undergraduates — not a graduate-level opening"]
        # Where the stated list gives no targeting line, neither does ours: a
        # profile without a class year, and the year next to one named (it
        # scores 50).
        for year, gaps in (("", ["Add your class year to confirm year eligibility"]),
                           ("sophomore", [])):
            profile = dict(freshman, year=year)
            assert score_eligibility(profile, ours)[2] == score_eligibility(profile, stated)[2] == gaps, year
        # "unknown" is not a year to name.
        record = self._configured()
        record["eligibility"]["preferred_year"] = ["junior", "unknown"]
        assert score_eligibility(freshman, _served(record)[1])[2] == [
            "Our listing suggests junior students — not confirmed on the program page"]
        # A list another producer derived is no targeting claim of anyone's.
        derived = self._configured()
        stamp_inferred(derived["metadata"], "eligibility.preferred_year", "rule:llm_tagger")
        assert score_eligibility(freshman, _served(derived)[1])[2] == []

    def test_an_unstated_configured_major_list_is_a_hedged_gap(self):
        history = {"year": "junior", "major": "History", "hard_skills": []}
        _, ours = _served(self._configured())
        _, stated = _served(self._with_page(self._STATES))
        assert score_eligibility(history, ours)[2] == [self._HEDGED_MAJORS]
        assert score_eligibility(history, stated)[2] == ["Prefers Biology"]
        # The lists that earn no "Prefers" earn no hedged line either: one
        # another producer derived, the all-majors answer (alone, or beside
        # majors it names, as Duke's ["all", "ethics", "philosophy", "public
        # policy"] does), an empty list, and a faculty member's department.
        derived = self._configured()
        stamp_inferred(derived["metadata"], "eligibility.majors", "rule:enricher")
        all_majors = []
        for majors in (["all"], ["all", "Biology"], ["Biology", "All majors"], ["Biology", "any department"]):
            record = self._configured()
            record["eligibility"]["majors"] = majors
            all_majors.append(record)
        empty = self._configured()
        empty["eligibility"]["majors"] = []
        department = dict(self._configured(), source_type="faculty_research")
        for record in (derived, *all_majors, empty, department):
            gaps = score_eligibility(history, _served(record)[1])[2]
            assert not any(text.startswith(("Prefers", "Our listing suggests")) for text in gaps), gaps

    # The owner (2026-10-10): a list that welcomes every major is a full major
    # fit for every student, as a direct match is. It used to score as a
    # mismatch: 15 for a History student, below the 30 of a list naming none.
    _OURS_ALL_MAJORS = "Our listing says this is open to all majors — not confirmed on the program page"

    def test_a_list_that_welcomes_every_major_is_a_full_major_fit(self):
        students = ({"year": "junior", "major": "History", "hard_skills": []},
                    {"year": "junior", "major": "Biology", "hard_skills": []},
                    {"year": "junior", "major": "Undeclared", "hard_skills": [], "exploring": True},
                    {"year": "junior", "major": "", "hard_skills": []})
        # What a direct match scores: only the major layer reads the major.
        _, biology = _served(self._configured())
        for majors in (["all"], ["All majors"], ["any department"],
                       ["all", "ethics", "philosophy", "public policy"], ["Chemistry", "any department"]):
            record = self._configured()
            record["eligibility"]["majors"] = majors
            _, ours = _served(record)
            assert configured_fact(ours, "majors").state == FACT_UNSTATED, majors
            for student in students:
                score, fits, gaps = score_eligibility(student, ours)
                assert score == score_eligibility(dict(student, major="Biology"), biology)[0], (majors, student)
                assert self._OURS_ALL_MAJORS in fits, (majors, student, fits)
                assert not any(text.startswith("Your major (") for text in fits), fits
                assert not any(text.startswith(("Prefers", "Our listing suggests")) for text in gaps), gaps
        assert _reason_priority(self._OURS_ALL_MAJORS) == _reason_priority("Open to all majors") == 6
        # A major the list names is still a direct match, and says so.
        record = self._configured()
        record["eligibility"]["majors"] = ["all", "ethics", "philosophy", "public policy"]
        _, fits, _ = score_eligibility({"year": "junior", "major": "Philosophy", "hard_skills": []},
                                       _served(record)[1])
        assert "Your major (Philosophy) may fit this program" in fits
        assert self._OURS_ALL_MAJORS not in fits
        assert int(MATCHER_VERSION.split(".")[0]) >= 22

    def test_a_page_that_welcomes_every_major_makes_it_the_pages_line(self):
        history = {"year": "junior", "major": "History", "hard_skills": []}
        for majors, page, state in (
            (["all"], "Open to students of all majors.", FACT_STATED),
            (["Biology", "any department"], "Open to students in Biology or any department.", FACT_STATED),
            # Beside a major it names, it is the page's welcome to every major
            # that contradicts the list: the all-majors answer is the page's.
            (["all", "Biology"], "Open to students of all majors.", FACT_CONTRADICTED),
        ):
            record = self._with_page(page)
            record["eligibility"]["majors"] = majors
            _, canonical = _served(record)
            assert configured_fact(canonical, "majors").state == state, majors
            _, fits, _ = score_eligibility(history, canonical)
            assert "Open to all majors" in fits, (majors, fits)
            assert self._OURS_ALL_MAJORS not in fits, (majors, fits)
        # A posting's own list is the posting's answer.
        posting = dict(copy.deepcopy(_served(self._configured())[1]), source="example_postings")
        posting["eligibility"]["majors"] = ["all"]
        assert "Open to all majors" in score_eligibility(history, posting)[1]

    _HEDGED_CITIZENSHIP = (
        "Our listing says this requires US citizenship or permanent residency — not confirmed on the program page"
    )

    def test_an_intl_answer_from_our_listing_is_said_as_ours(self):
        # M96: the cards say "Intl OK (inferred)" for a configured welcome; the
        # match reasons said "Open to international students" as the program's.
        profile = {"year": "junior", "major": "Biology", "international_student": True}
        _, welcome = _served(self._configured())
        _, fits, gaps = score_eligibility(profile, welcome)
        assert "Our listing says this is open to international students — not confirmed on the program page" in fits
        assert "Open to international students" not in fits
        record = self._configured()
        record["eligibility"]["international_friendly"] = "no"
        _, gaps = score_eligibility(profile, _served(record)[1])[::2]
        assert self._HEDGED_CITIZENSHIP in gaps
        assert "Requires US citizenship or permanent residency" not in gaps
        # The page text stating the welcome makes it the program's again.
        _, fits, _ = score_eligibility(profile, _served(self._with_page(self._STATES))[1])
        assert "Open to international students" in fits

    def test_a_concern_from_our_listing_comes_after_the_firmer_eligibility_ones(self):
        # The compare view, the local summary and the AI prompt read only the
        # first two or three gap lines. Our listing's concerns follow the firmer
        # eligibility ones and still explain the eligibility score ahead of the
        # readiness lines.
        record = self._configured()
        record["eligibility"]["international_friendly"] = "no"
        record["application"] = dict(record.get("application") or {}, requires_resume="yes")
        _, ours = _served(record)
        profile = {"year": "freshman", "major": "History", "hard_skills": [], "international_student": True}
        gaps = rank_opportunity(profile, ours, precomputed_sim=0.2).reasons_gap
        # The configured "no" is said as our listing's (M96) but is still the
        # restriction that zeroes the score: it keeps its place ahead of them.
        citizenship = gaps.index(self._HEDGED_CITIZENSHIP)
        resume = gaps.index("Resume required — prepare one before applying")
        assert citizenship < gaps.index(self._HEDGED_YEARS) < gaps.index(self._HEDGED_MAJORS) < resume, gaps
        # A page that states the lists keeps them where they were.
        record = self._with_page(self._STATES)
        record["eligibility"]["international_friendly"] = "no"
        gaps = rank_opportunity(profile, _served(record)[1], precomputed_sim=0.2).reasons_gap
        assert gaps[:2] == ["Typically targets junior, senior", "Prefers Biology"], gaps

    def test_a_restriction_from_our_listing_leads_the_gaps_however_it_is_worded(self):
        # The upenn-657700f0564a shape: a configured external program whose
        # "US only" and lists the page text does not state. The local summary
        # reads only the first two gap lines; the restriction moved from first
        # to third when its wording began "Our listing …".
        record = {
            "id": "upenn-msap", "source": "upenn_external_research", "source_type": "summer_program",
            "opportunity_type": "summer_program", "title": "Science Apprenticeship Program",
            "organization": "University of Pennsylvania", "url": _SPEC_URL, "source_url": _SPEC_URL,
            "eligibility": {"preferred_year": ["freshman", "sophomore", "junior"],
                            "majors": ["biology", "neuroscience", "psychology", "chemistry"],
                            "skills_required": ["Python", "MATLAB"], "skills_preferred": [],
                            "citizenship_required": True, "international_friendly": "no"},
            "application": {}, "metadata": {"is_active": True, "last_verified": "2026-09-01T00:00:00"},
        }
        profile = {"year": "graduate", "major": "History", "hard_skills": [], "international_student": True,
                   "seeking_type": ["internship"]}
        _, ours = _served(record)
        gaps = score_eligibility(profile, ours)[2]
        assert gaps[0] == self._HEDGED_CITIZENSHIP, gaps
        listing = [i for i, gap in enumerate(gaps) if gap.startswith("Our listing suggests")]
        assert len(listing) == 2 and listing == list(range(len(gaps) - 2, len(gaps))), gaps
        assert rank_opportunity(profile, ours, precomputed_sim=0.2).reasons_gap[0] == self._HEDGED_CITIZENSHIP

    def test_a_year_list_that_names_no_year_tells_a_graduate_nothing(self):
        # A faculty row carries ["unknown"]: nobody said the opening is for
        # undergraduates, so a graduate student is not told it is.
        faculty = _listing(source_type="faculty_research", eligibility={"preferred_year": ["unknown"]})
        for year in ("graduate", "PhD", "Masters"):
            gaps = score_eligibility({"year": year, "major": "History", "hard_skills": []}, faculty)[2]
            assert not any("undergraduates" in text for text in gaps), (year, gaps)
        # A posting's list that names an undergraduate year still says so.
        posting = dict(copy.deepcopy(_served(self._configured())[1]), source="example_postings")
        posting["eligibility"]["preferred_year"] = ["junior", "unknown"]
        gaps = score_eligibility({"year": "graduate", "major": "History", "hard_skills": []}, posting)[2]
        assert "For undergraduates — not a graduate-level opening" in gaps, gaps

    def test_a_configured_preference_the_page_text_contradicts_is_no_gap(self):
        # The page text says otherwise: that is for a person to read
        # (configured_facts_report), not a shortfall to put to the student.
        _, canonical = _served(self._with_page("Open to sophomores and juniors from all majors."))
        for facet in ("majors", "class_year"):
            assert configured_fact(canonical, facet).state == FACT_CONTRADICTED, facet
        _, _, gaps = score_eligibility({"year": "freshman", "major": "History", "hard_skills": []}, canonical)
        assert not any(text.startswith(("Prefers", "Typically targets", "Our listing suggests")) for text in gaps)
        # Nor is a graduate student told the program is for undergraduates.
        _, _, gaps = score_eligibility({"year": "graduate", "major": "History", "hard_skills": []}, canonical)
        assert not any("undergraduates" in text for text in gaps), gaps

    def test_the_hedged_gaps_move_no_score(self):
        # Configured majors and class years keep their scores (an owner
        # decision): the page text stating them changes sentences, not numbers.
        _, ours = _served(self._configured())
        _, stated = _served(self._with_page(self._STATES))
        for profile in ({"year": "freshman", "major": "History", "hard_skills": []},
                        {"year": "graduate", "major": "Physics", "hard_skills": []},
                        {"year": "sophomore", "major": "Chemistry", "hard_skills": []},
                        {"year": "", "major": "", "hard_skills": []}):
            assert score_eligibility(profile, ours)[0] == score_eligibility(profile, stated)[0], profile
            hedged = rank_opportunity(profile, ours, precomputed_sim=0.2)
            plain = rank_opportunity(profile, stated, precomputed_sim=0.2)
            assert (hedged.eligibility_score, hedged.final_score, hedged.bucket) == (
                plain.eligibility_score, plain.final_score, plain.bucket), profile

    def test_a_quote_the_projection_would_withhold_is_never_shown(self):
        # The projector serves a description holding an address as "[email
        # redacted]", so no sentence of it can be the page's words here.
        record = self._with_page(self._STATES + " Questions: surf@example.edu")
        payload, fields = _detail(record)
        assert payload["description"] == "[email redacted]"
        assert fields["funding"]["inferred"]["paid"]["basis"] == BASIS_CONFIGURED
        assert configured_fact(record, "paid") == ConfiguredFact(FACT_UNSTATED)

    def test_the_sentence_a_cut_excerpt_ends_on_is_not_read(self):
        # The crawl keeps the first 400 characters of the page, and the
        # description stops at 1,500, so the last sentence may have lost the
        # words that qualify it ("…, except …").
        welcome = "International students are eligible to apply"
        lead = "Ten weeks of full-time research in a faculty lab. "
        pad = "x" * (EXCERPT_LIMIT - len(lead) - len(welcome) - 2) + ". "
        cut = lead + pad + welcome
        assert len(cut) == cg_excerpt_limit()
        assert configured_fact(self._with_page(cut), "international_students").state == FACT_UNSTATED
        # The same words, ending a page short enough to have kept whole.
        whole = self._with_page(lead + welcome)
        assert configured_fact(whole, "international_students").state == FACT_STATED
        # Cut by the description's cap instead.
        tail = f"\n\nFrom the program page: {lead}{welcome}"
        for length, state in ((DESCRIPTION_LIMIT, FACT_UNSTATED), (DESCRIPTION_LIMIT - 1, FACT_STATED)):
            record = dict(whole, description="y" * (length - len(tail)) + tail)
            assert configured_fact(record, "international_students").state == state, length

    def test_the_excerpt_limits_are_the_collectors(self):
        assert cg_excerpt_limit() == EXCERPT_LIMIT
        assert cg._DESC_CAP == ucb_campus._DESC_CAP == DESCRIPTION_LIMIT

    # The condition capture's passages are page text too, each read at its
    # own URL and time.

    def _passage(self, text: str, *, heading: str = "Eligibility", record_source_url: str = _SPEC_URL,
                 checked_at: str = "2026-10-05T15:17:16+00:00") -> dict:
        return {"source_url": _SPEC_URL + "/apply", "record_source_url": record_source_url,
                "checked_at": checked_at, "sections": [{"heading": heading, "text": text}]}

    def test_a_captured_passage_states_values_with_its_own_url_and_date(self):
        record = self._configured()
        record["metadata"]["contact_instruction_sources"] = [
            self._passage("Open to juniors and seniors. Fellows receive a $5,000 stipend.")]
        payload, fields = _detail(record)
        read = {"source_url": _SPEC_URL + "/apply", "observed_at": "2026-10-05T15:17:16+00:00"}
        assert fields["eligibility"]["quotes"]["class_year"] == {"text": "Open to juniors and seniors.", **read}
        assert fields["funding"]["quotes"]["paid"] == {"text": "Fellows receive a $5,000 stipend.", **read}
        assert fields["funding"]["explicit"] == {"paid": "stipend", "compensation": "$5,000"}
        assert "paid_attribution" not in payload
        # The excerpt is read first: its sentence, its page, its date.
        both = self._with_page("Participants receive a stipend.")
        both["metadata"]["contact_instruction_sources"] = record["metadata"]["contact_instruction_sources"]
        assert configured_fact(both, "paid") == ConfiguredFact(
            FACT_STATED, "Participants receive a stipend.", _SPEC_URL, both["metadata"]["last_verified"])

    @pytest.mark.parametrize("passage", [
        # Read off another row's page, or at a time that has not happened.
        {"record_source_url": "https://other.example.edu/surf"},
        {"checked_at": "2999-01-01T00:00:00+00:00"},
        {"checked_at": "2026-10-05T15:17:16"},
        # About another audience's program on the same page.
        {"heading": "Graduate Students > Visiting Graduate Fellowship"},
        # About another program the page lists, named by an acronym the row's
        # title and program do not carry.
        {"heading": "Research Opportunities > Early Research Scholars Program (ERSP)"},
        {"heading": "Programs (ERSP) > Eligibility"},
        {"heading": "Programs > Summer Undergraduate Research (SUR)"},
    ])
    def test_a_passage_from_elsewhere_states_nothing(self, passage):
        record = self._configured()
        record["metadata"]["contact_instruction_sources"] = [
            self._passage("Fellows receive a $5,000 stipend.", **passage)]
        assert configured_fact(record, "paid") == ConfiguredFact(FACT_UNSTATED)
        assert _detail(record)[1]["funding"]["inferred"]["paid"]["basis"] == BASIS_CONFIGURED

    def test_a_passage_under_its_own_programs_acronym_is_read(self):
        record = self._configured()
        record["metadata"]["contact_instruction_sources"] = [
            self._passage("Fellows receive a $5,000 stipend.", heading="Summer Research Fellowship (SURF) > Awards")]
        assert configured_fact(record, "paid").state == FACT_STATED
        # The acronym may be in the title alone.
        titled = dict(record, title="Summer Research Fellowship (SURF)", lab_or_program="Summer Research Fellowship")
        assert configured_fact(titled, "paid").state == FACT_STATED

    def test_a_passage_holding_an_address_is_not_quoted(self):
        record = self._configured()
        record["metadata"]["contact_instruction_sources"] = [
            self._passage("Fellows receive a $5,000 stipend. Questions: surf@example.edu")]
        assert configured_fact(record, "paid") == ConfiguredFact(FACT_UNSTATED)

    def test_a_passage_can_contradict_the_excerpt(self):
        record = self._with_page("Open to juniors and seniors.")
        record["metadata"]["contact_instruction_sources"] = [
            self._passage("Requirements: Open to all years and experience levels.")]
        fact = configured_fact(record, "class_year")
        assert (fact.state, fact.quote) == (FACT_CONTRADICTED, "Requirements: Open to all years and experience levels.")
        assert _detail(record)[1]["eligibility"]["inferred"]["class_year"]["basis"] == BASIS_CONFIGURED


def test_the_report_lists_the_values_the_page_text_contradicts(tmp_path, capsys):
    school = _campus_school()
    source = school["sources"][0]
    contradicted = cg._normalize_program(school, source, source["programs"][0], seed_page_verified=True,
                                         extra_desc="Research positions are unpaid.")
    stated = dict(cg._normalize_program(school, source, source["programs"][0], seed_page_verified=True,
                                        extra_desc="Fellows receive a $5,000 stipend."), id="stated-row")
    # A tagger's pay on a configured row is not the config's value.
    tagged = dict(cg._normalize_program(school, source, source["programs"][0], seed_page_verified=True,
                                        extra_desc="Research positions are unpaid."), id="tagged-row")
    tagged["metadata"]["inferred_fields"] = {"paid": "rule:llm_tagger"}
    corpus = tmp_path / "opportunities.json"
    corpus.write_text(json.dumps([contradicted, stated, tagged, _listing()]), encoding="utf-8")
    rows = {(row["id"], row["facet"]): row for row in facts_report.check_records(json.loads(corpus.read_text()))}
    assert {row_id for row_id, _ in rows} == {contradicted["id"], "stated-row", "tagged-row"}
    assert ("tagged-row", "paid") not in rows
    assert ("tagged-row", "majors") in rows
    seen = contradicted["metadata"]["last_verified"]
    assert rows[contradicted["id"], "paid"] == {
        "id": contradicted["id"], "facet": "paid", "value": "stipend", "page_text": FACT_CONTRADICTED,
        "served": "inferred", "quote": "Research positions are unpaid.", "source_url": _SPEC_URL, "observed_at": seen}
    assert (rows["stated-row", "paid"]["page_text"], rows["stated-row", "paid"]["served"]) == (FACT_STATED, "source")
    assert (rows["stated-row", "majors"]["page_text"], rows["stated-row", "majors"]["served"]) == (
        FACT_UNSTATED, "inferred")
    assert facts_report.main(["--corpus", str(corpus)]) == 0
    out = capsys.readouterr().out
    assert "Contradicted by the page text (1;" in out
    assert f'- {contradicted["id"]} paid = "stipend"' in out
    assert f'page ({_SPEC_URL}, {seen}): "Research positions are unpaid."' in out


def cg_excerpt_limit() -> int:
    return inspect.signature(ucb_common._readable_excerpt).parameters["limit"].default


def _page_row(facet: str, value: object, page: str) -> dict:
    """A configured campus row whose only page text is ``page``."""
    path = CONFIGURED_FACT_PATHS[facet].split(".")
    row = {
        "id": "rule-row", "source": "example_research_programs", "paid": "unknown",
        "description": f"Our summary.\n\nFrom the program page: {page}",
        "eligibility": {}, "metadata": {"deadline_note": ""},
    }
    target = row
    for part in path[:-1]:
        target = target.setdefault(part, {})
    target[path[-1]] = value
    return row


class TestConfiguredFactRules:
    """Each rule `configured_fact` reads a configured value by, one row each."""

    @pytest.mark.parametrize("facet, value, page, state", [
        # Pay: the value's own word, no negation; "unpaid" said of the position contradicts.
        ("paid", "stipend", "Participants receive a stipend for the summer.", FACT_STATED),
        ("paid", "stipend", "Scholars receive a $3,000 scholarship.", FACT_UNSTATED),
        ("paid", "stipend", "This is a paid research position.", FACT_UNSTATED),
        ("paid", "stipend", "Participants may receive a stipend.", FACT_UNSTATED),
        ("paid", "stipend", "The position is unpaid.", FACT_CONTRADICTED),
        ("paid", "stipend", "A stipend is not provided.", FACT_CONTRADICTED),
        ("paid", "stipend", "Funding is available for unpaid or underpaid summer internships.", FACT_UNSTATED),
        ("paid", "yes", "This is a paid research position.", FACT_STATED),
        ("paid", "yes", "Travel expenses are paid for by the program.", FACT_UNSTATED),
        ("paid", "yes", "This is an unpaid internship.", FACT_CONTRADICTED),
        ("paid", "no", "Positions are unpaid; students earn course credit.", FACT_STATED),
        ("paid", "no", "Students earn course credit.", FACT_UNSTATED),
        ("paid", "no", "Students receive an hourly wage.", FACT_CONTRADICTED),
        # A legend and a pointer say nothing about this program.
        ("paid", "stipend", "H = Housing provided, $$ = Stipend provided.", FACT_UNSTATED),
        ("paid", "stipend", "Check each program's website for details such as stipend amounts.", FACT_UNSTATED),
        # Free text: every word in one sentence beside a pay word; another dollar
        # amount for the same kind of pay contradicts.
        ("compensation", "$5,000 stipend", "Fellows receive a $5000 stipend.", FACT_STATED),
        ("compensation", "$5,000 stipend for ten weeks", "Fellows receive a $5,000 stipend.", FACT_UNSTATED),
        ("compensation", "$5,000", "Grants of up to $500 cover materials and travel.", FACT_CONTRADICTED),
        ("compensation", "$4,800 stipend", "Up to $400 covers round-trip travel.", FACT_UNSTATED),
        ("compensation", "$4,800 stipend", "Fellows receive a $4,500 stipend.", FACT_CONTRADICTED),
        ("compensation", "Varies by program", "Contact the office.", FACT_UNSTATED),
        # International students: welcomed by name, not negated; a citizenship bar contradicts.
        ("international_students", "yes", "International students are eligible to apply.", FACT_STATED),
        ("international_students", "yes", "Open to U.S. citizens and international students.", FACT_STATED),
        ("international_students", "yes", "Do research abroad through International Programs.", FACT_UNSTATED),
        ("international_students", "yes", "DACA recipients are eligible to apply.", FACT_UNSTATED),
        ("international_students", "yes", "International student applicants must have an eligible F-1 visa.",
         FACT_UNSTATED),
        ("international_students", "yes", "International students are not eligible.", FACT_CONTRADICTED),
        ("international_students", "yes", "Applicants must be U.S. citizens. Apply now.", FACT_CONTRADICTED),
        ("international_students", "no", "Available to US citizens and permanent residents.", FACT_STATED),
        ("international_students", "no", "International students are welcome to apply.", FACT_CONTRADICTED),
        ("citizenship", True, "U.S. citizens or permanent residents only.", FACT_STATED),
        ("citizenship", False, "Open to US citizens and non US citizens Deadline: 10/11/2026", FACT_STATED),
        # Majors: every one, named as a major; "all majors" contradicts a list and states "all".
        ("majors", ["Biology", "Chemistry"], "Open to Biology and Chemistry majors.", FACT_STATED),
        ("majors", ["Biology", "Chemistry"], "Open to Biology majors.", FACT_UNSTATED),
        ("majors", ["Chemistry"], "Open to Biochemistry majors.", FACT_UNSTATED),
        ("majors", ["Physics"], "Projects involve physics and engineering disciplines.", FACT_UNSTATED),
        ("majors", ["Engineering Sciences"],
         "Engineering majors are eligible for the Honors Program in Engineering Sciences.", FACT_UNSTATED),
        ("majors", ["Computer Science", "Informatics"],
         "A research program for early undergraduates studying computer science and informatics.", FACT_STATED),
        ("majors", ["Computer Science", "Informatics"],
         "The course may count for computer science and informatics majors.", FACT_UNSTATED),
        ("majors", ["Biology"], "Open to students of all majors.", FACT_CONTRADICTED),
        ("majors", ["Biology"], "Students from every major study life in all its forms.", FACT_UNSTATED),
        ("majors", ["all"], "Open to students of all majors.", FACT_STATED),
        ("majors", ["all"], "Grants support projects in all fields of study.", FACT_UNSTATED),
        ("majors", ["Library & Information Science"], "Open to Library and Information Science majors.",
         FACT_STATED),
        # Class years: exactly these years, in an eligibility sentence.
        ("class_year", ["junior", "senior"], "Open to juniors and seniors.", FACT_STATED),
        ("class_year", ["junior", "senior"], "Open to first-years, sophomores and juniors.", FACT_CONTRADICTED),
        ("class_year", ["freshman", "sophomore"], "Open to first-years.", FACT_UNSTATED),
        ("class_year", ["junior"], "Open to rising juniors.", FACT_UNSTATED),
        ("class_year", ["senior"], "Students apply to write a senior thesis.", FACT_UNSTATED),
        ("class_year", ["freshman"], "Research is open to all undergraduates.", FACT_CONTRADICTED),
        ("class_year", ["freshman"], "This grant program focuses on serving first year students.", FACT_STATED),
        # Deadline note: every word beside a timing word; a deadline on another date contradicts.
        ("application_window", "Applications due Jan 9", "Applications are due January 9.", FACT_STATED),
        ("application_window", "Applications due May 1", "Applications are due May 1.", FACT_STATED),
        ("application_window", "Rolling via faculty", "Contact faculty to apply.", FACT_UNSTATED),
        ("application_window", "Deadline Feb 13", "Application deadline: Friday, February 12, 2027.",
         FACT_CONTRADICTED),
        ("application_window", "Applications due in early November", "Deadline: 08/23/2027 (Tentative)",
         FACT_CONTRADICTED),
        ("application_window", "Applications due March 1",
         "Application deadline: February 12. Applications are due March 1.", FACT_STATED),
        # An uppercase label after an uppercase title stays with its date.
        ("application_window", "Deadline Feb 15, 2026 at 11:59 p.m.",
         "TITLE WORDS DEADLINE: February 14, 2027 at 11:59 p.m. (Application opens December 14, 2026)",
         FACT_CONTRADICTED),
        ("application_window", "Deadline February 14",
         "TITLE WORDS DEADLINE: February 14, 2027 at 11:59 p.m.", FACT_STATED),
    ])
    def test_rule(self, facet, value, page, state):
        assert configured_fact(_page_row(facet, value, page), facet).state == state

    def test_sentences_keep_abbreviations_and_drop_menus(self):
        nav = " ".join(["Overview"] * 60)
        page = f"{nav} Fellows receive a stipend. Applicants must be U.S. citizens. Apply now."
        row = _page_row("international_students", "no", page)
        assert configured_fact(row, "international_students").quote == "Applicants must be U.S. citizens."
        # The stipend sentence is glued to 60 menu words: too long to read.
        assert configured_fact(_page_row("paid", "stipend", page), "paid").state == FACT_UNSTATED
        heading = "Page Navigation Overview FAQs SUMMER RESEARCH GRANTS (SURG) Summer grants provide a $4,000 stipend."
        assert configured_fact(_page_row("paid", "stipend", heading), "paid").quote == (
            "Summer grants provide a $4,000 stipend.")
        labelled = "SOPHOMORE RESEARCH FELLOWSHIP APPLICATION DEADLINE: February 21, 2027 at 11:59 p.m."
        assert configured_fact(_page_row("application_window", "Deadline February 21", labelled),
                               "application_window").quote == "DEADLINE: February 21, 2027 at 11:59 p.m."

    def test_no_page_text_another_producer_or_another_row_is_unstated(self):
        row = _page_row("paid", "stipend", "Participants receive a stipend.")
        assert configured_fact(dict(row, description="Our summary."), "paid").state == FACT_UNSTATED
        stamped = copy.deepcopy(row)
        stamped["metadata"]["inferred_fields"] = {"paid": "rule:llm_tagger"}
        assert configured_fact(stamped, "paid").state == FACT_UNSTATED
        assert configured_fact(dict(row, source="example_postings"), "paid").state == FACT_UNSTATED
        discovered = copy.deepcopy(row)
        discovered["metadata"]["discovered"] = True
        assert configured_fact(discovered, "paid").state == FACT_UNSTATED
        # A page the config gives two programs: its sentence may be the other's.
        shared = copy.deepcopy(row)
        shared["metadata"]["shared_program_page"] = True
        assert configured_fact(shared, "paid").state == FACT_UNSTATED
        # A page the config calls a directory or hub lists other programs.
        for key, name in (("title", "Summer Research Opportunities Hub"),
                          ("lab_or_program", "Summer Undergraduate Research Opportunities directory")):
            assert configured_fact(dict(row, **{key: name}), "paid").state == FACT_UNSTATED, key
        # The loader's own stamp is not another producer's: still checked.
        own = copy.deepcopy(row)
        own["metadata"]["inferred_fields"] = {"paid": CONFIGURED_PROGRAM_METHOD}
        assert configured_fact(own, "paid").state == FACT_STATED

    def test_sentence_after_a_clock_time_ends_only_before_a_capital_or_digit(self):
        line = "DEADLINE: February 14, 2027 at 11:59 p.m. (Application opens December 14, 2026)"
        assert _page_sentences(line, cut=False) == (line,)
        assert _page_sentences("Applications close at 5 p.m. The program runs all summer.", cut=False) == (
            "Applications close at 5 p.m.", "The program runs all summer.")
        assert _page_sentences("Office hours end at 9 a.m. Applicants must attend.", cut=False) == (
            "Office hours end at 9 a.m.", "Applicants must attend.")
        assert _page_sentences('Due at 5 p.m. "Late" forms are refused.', cut=False) == (
            "Due at 5 p.m.", '"Late" forms are refused.')
        # Any other full stop still ends a sentence before "(".
        assert _page_sentences("Apply online. (Late forms are refused.)", cut=False) == (
            "Apply online.", "(Late forms are refused.)")

    # The two Wisconsin fellowship pages, as the committed shard carries them.
    _HILLDALE_PAGE = (
        "HILLDALE UNDERGRADUATE/FACULTY RESEARCH FELLOWSHIP DEADLINE: February 14, 2027 at 11:59 p.m. "
        "(Application opens December 14, 2026) DESCRIPTION: The Hilldale Undergraduate/Faculty Research "
        "Fellowship provides research training and support to undergraduates.")
    _SOPHOMORE_PAGE = (
        "SOPHOMORE RESEARCH FELLOWSHIP APPLICATION DEADLINE: February 21, 2027 at 11:59 p.m. "
        "(Application opens December 14, 2026) DESCRIPTION: Funded by grants from the Brittingham "
        "Wisconsin Trust, the Kemper K. Knapp Bequest, and the Provost\u2019s Office, the Sophomore "
        "Research Fellowship provides research training and support to undergraduates.")

    @pytest.mark.parametrize("page, note, state", [
        (_HILLDALE_PAGE, "Application opens Dec 14, 2026; deadline Feb 14, 2027 at 11:59 p.m.", FACT_STATED),
        (_SOPHOMORE_PAGE, "Application opens Dec 14, 2026; deadline Feb 21, 2027 at 11:59 p.m.", FACT_STATED),
        # A wrong day is not stated.
        (_HILLDALE_PAGE, "Application opens Dec 14, 2026; deadline Feb 15, 2027 at 11:59 p.m.", FACT_UNSTATED),
        (_SOPHOMORE_PAGE, "Application opens Dec 14, 2026; deadline Feb 22, 2027 at 11:59 p.m.", FACT_UNSTATED),
        # "Applications open" is not the page's "Application opens".
        (_HILLDALE_PAGE, "Applications open Dec 14, 2026; deadline Feb 14, 2027 at 11:59 p.m.", FACT_UNSTATED),
        (_SOPHOMORE_PAGE, "Applications open Dec 14, 2026; deadline Feb 21, 2027 at 11:59 p.m.", FACT_UNSTATED),
    ])
    def test_deadline_line_with_an_opening_date_in_brackets(self, page, note, state):
        fact = configured_fact(_page_row("application_window", note, page), "application_window")
        assert fact.state == state
        if state == FACT_STATED:
            # The whole line is the quote, opening date included.
            assert fact.quote.startswith("DEADLINE: February ")
            assert fact.quote.endswith("11:59 p.m. (Application opens December 14, 2026)")


    def test_wisconsin_fellowship_notes_are_stated_by_their_pages(self):
        from src.collectors.schools.wisc import SCHOOL

        notes = {p["key"]: p["deadline_note"] for src in SCHOOL["sources"] for p in src.get("programs", [])}
        for key, page in (("hilldale_fellowship", self._HILLDALE_PAGE),
                          ("sophomore_research_fellowship", self._SOPHOMORE_PAGE)):
            row = _page_row("application_window", notes[key], page)
            assert configured_fact(row, "application_window").state == FACT_STATED, key

    @pytest.mark.parametrize("gpa, page, state", [
        # A minimum GPA: the grade point the sentence gives a GPA, said as a floor.
        (3.45, "Applicants have maintained a Berkeley GPA of 3.450 or above.", FACT_STATED),
        (3.0, "Maintain a cumulative GPA of at least 3.0 on a 4.0 scale for all coursework.", FACT_STATED),
        (3.0, "A minimum overall GPA of 3.0 is required with upward trends in grades being preferable.", FACT_STATED),
        (2.0, "Undergraduates with a 2.0 GPA or above are eligible to apply.", FACT_STATED),
        (3.0, "Grade point average of at least 3.0.", FACT_STATED),
        (3.0, "Minimum GPA: 3.0", FACT_STATED),
        # A grade point that is no floor, a floor that is not this program's GPA, a hedge.
        (3.45, "Last year's scholars had an average GPA of 3.45.", FACT_UNSTATED),
        (3.0, "Applicants need at least 3.0 units of research credit and a strong GPA.", FACT_UNSTATED),
        (3.0, "A minimum GPA of 3.0 is not required.", FACT_UNSTATED),
        (3.0, "Scholars usually hold a GPA of 3.0 or above.", FACT_UNSTATED),
        (3.0, "Ten weeks in a faculty lab.", FACT_UNSTATED),
        # Another floor contradicts, and wins over a sentence that states ours.
        (3.45, "A minimum GPA of 3.0 is required.", FACT_CONTRADICTED),
        (3.0, "A minimum GPA of 3.0 is required. Transfer students must hold a GPA of at least 3.3.",
         FACT_CONTRADICTED),
    ])
    def test_minimum_gpa_rule(self, gpa, page, state):
        row = _page_row("paid", "unknown", page)
        row["eligibility"]["min_gpa"] = gpa
        assert configured_fact(row, "min_gpa").state == state


class TestUcbCampusContract:
    def _source(self, emit=ucb_sources.EMIT_CAMPUS) -> dict:
        program = ucb_sources._prog(
            "bair", "Berkeley AI Research", "https://bair.example.edu/", "Undergraduate researchers.",
            department="Electrical Engineering and Computer Sciences", lab_or_program="BAIR",
            eligibility_majors=["Computer Science"], preferred_year=["junior", "senior"],
            keywords=["machine learning"],
        )
        return {"source_name": "ucb_labs_hub", "source_type": ucb_sources.LAB, "emit": emit,
                "programs": [program]}

    def test_configured_values_are_ours_not_the_pages(self):
        source = self._source()
        record = ucb_campus._normalize_program(source, source["programs"][0], seed_page_verified=True)
        payload, fields = _detail(record)
        assert fields["department"]["explicit"] == {"department": "Electrical Engineering and Computer Sciences"}
        assert fields["eligibility"]["inferred"]["majors"]["basis"] == BASIS_CONFIGURED
        assert fields["eligibility"]["inferred"]["class_year"]["basis"] == BASIS_CONFIGURED
        assert fields["eligibility"]["explicit"] == {}
        assert fields["research_content"]["inferred"]["research_areas"]["value"] == ["machine learning"]

    def test_values_its_page_text_states_are_the_pages(self):
        source = self._source()
        record = ucb_campus._normalize_program(
            source, source["programs"][0], seed_page_verified=True,
            extra_desc="BAIR brings together researchers. Open to juniors and seniors majoring in Computer Science.",
        )
        payload, fields = _detail(record)
        quote = {"text": "Open to juniors and seniors majoring in Computer Science.",
                 "source_url": "https://bair.example.edu/", "observed_at": record["metadata"]["last_verified"]}
        assert fields["eligibility"]["explicit"] == {"class_year": ["junior", "senior"], "majors": ["Computer Science"]}
        assert fields["eligibility"]["quotes"] == {"class_year": quote, "majors": quote}
        assert "majors_attribution" not in payload and "preferred_year_attribution" not in payload

    # A minimum GPA is typed into a program spec like its pay and class years
    # (three Berkeley specs carry one since 2026-11-25): ours, unless the page
    # text the row carries states it.

    def _with_gpa(self, **page) -> dict:
        program = ucb_sources._prog(
            "scholars", "Example Scholars Program", "https://scholars.example.edu/", "A year of mentored research.",
            lab_or_program="Example Scholars", min_gpa=3.45,
        )
        source = {"source_name": "ucb_example_scholars", "source_type": ucb_sources.PROGRAM,
                  "emit": ucb_sources.EMIT_CAMPUS, "programs": [program]}
        return ucb_campus._normalize_program(source, program, **page)

    @pytest.mark.parametrize("page", [
        {},
        {"seed_page_verified": True, "extra_desc": "Scholars design a project with a faculty mentor."},
        {"seed_page_verified": True, "extra_desc": "Last year's scholars had an average GPA of 3.45."},
    ], ids=["page_not_read", "page_silent", "page_gives_no_floor"])
    def test_a_configured_minimum_gpa_is_ours_not_the_pages(self, page):
        _, fields = _detail(self._with_gpa(**page))
        assert fields["eligibility"]["inferred"]["min_gpa"] == {"value": 3.45, "basis": BASIS_CONFIGURED}
        assert "min_gpa" not in fields["eligibility"]["explicit"]
        assert "min_gpa" not in fields["eligibility"]["quotes"]

    def test_a_minimum_gpa_its_page_text_states_is_the_pages(self):
        record = self._with_gpa(seed_page_verified=True,
                                extra_desc="Applicants have maintained a Berkeley GPA of 3.450 or above.")
        _, fields = _detail(record)
        assert fields["eligibility"]["explicit"]["min_gpa"] == 3.45
        assert "min_gpa" not in fields["eligibility"]["inferred"]
        assert fields["eligibility"]["quotes"]["min_gpa"] == {
            "text": "Applicants have maintained a Berkeley GPA of 3.450 or above.",
            "source_url": "https://scholars.example.edu/", "observed_at": record["metadata"]["last_verified"]}

    def test_every_berkeley_spec_with_a_minimum_gpa_serves_it_as_ours_until_its_page_is_read(self):
        specs = [(source, spec) for source in ucb_sources.UCB_SOURCES for spec in source["programs"]
                 if spec.get("min_gpa") is not None]
        assert specs
        for source, spec in specs:
            _, fields = _detail(ucb_campus._normalize_program(source, spec))
            assert fields["eligibility"]["inferred"]["min_gpa"] == {
                "value": spec["min_gpa"], "basis": BASIS_CONFIGURED}, spec["key"]
            assert "min_gpa" not in fields["eligibility"]["explicit"], spec["key"]

    def test_a_minimum_gpa_on_a_row_no_spec_wrote_stays_the_sources(self):
        fields = _fields(_listing(source="manual", source_type="manual", eligibility={"min_gpa": 2.7}))
        assert fields["eligibility"]["explicit"]["min_gpa"] == 2.7
        discovered = self._with_gpa()
        discovered["metadata"]["discovered"] = True
        assert _fields(discovered)["eligibility"]["explicit"]["min_gpa"] == 3.45

    def test_discovered_department_is_the_first_programs_not_the_pages(self):
        source = self._source()
        record = ucb_campus._normalize_discovered(
            source, "Jobs & Fellowships", "https://astro.example.edu/jobs", "Postdoc openings.",
        )
        assert record["department"] == "Electrical Engineering and Computer Sciences"
        _, fields = _detail(record)
        assert fields["department"]["inferred"]["department"]["basis"] == BASIS_COLLECTOR_DEFAULT
        assert fields["research_content"]["state"] == "unknown"


def test_pi_enricher_stamps_a_page_scanned_name(monkeypatch):
    page = BeautifulSoup("<html><body><h3>Contact</h3><p>Ada Lovelace</p></body></html>", "html.parser")
    monkeypatch.setattr(pi_enricher, "_fetch_soup", lambda url: page)
    monkeypatch.setattr(pi_enricher, "DELAY", 0)
    opp = {"id": "x", "source": "boulder_research_programs", "school": "boulder",
           "url": "https://www.colorado.edu/urop", "lab_or_program": "", "metadata": {}}
    pi_enricher.enrich_opportunities([opp])
    assert opp["pi_name"] == "Ada Lovelace"
    assert inferred_method(opp, "pi_name") == "rule:page_scan_name"


def test_ask_ai_says_a_value_we_inferred_is_ours():
    # M96: the public payload flags pay, eligibility, skills, topics and a
    # location we did not read off the page, and the cards hedge them; Ask AI's
    # prompt and its local fallback printed them as the program's terms.
    record = _listing(
        paid="yes", location="Example, ST", keywords=["optics"],
        eligibility={"international_friendly": "yes", "citizenship_required": False, "skills_required": ["Python"]},
    )
    record["metadata"]["inferred_fields"] = {
        "paid": "rule:detect_paid_from_text",
        "eligibility.international_friendly": "rule:title_scan",
        "eligibility.citizenship_required": "rule:title_scan",
        "eligibility.skills_required": "llm:tagger",
        "keywords": "derived:openalex",
    }
    payload, _ = _served(record)
    assert payload["location_attribution"] == "institution"
    ours = " (our inference, not confirmed on the program page)"
    prompt = opportunities_module._build_chat_system_prompt(payload, None, frozenset())
    for line in (f"- Paid: yes{ours}; compensation: —",
                 "- Location: not stated (the host institution is in Example, ST)",
                 f"- Skills mentioned: Python{ours}",
                 f"- International friendly: yes{ours}",
                 f"- Citizenship required: no{ours}",
                 f"- Keywords: optics{ours}",
                 "was inferred by our pipeline: never present it as the program's requirement"):
        assert line in prompt, line
    assert "Required skills" not in prompt
    fallback = opportunities_module._local_chat_fallback(payload, "Is it paid?", frozenset())
    for line in (f"paid: yes{ours};", f"- Skills mentioned: Python{ours}.",
                 f"International-friendly: yes{ours}; citizenship required: no{ours}."):
        assert line in fallback, line

    del record["metadata"]["inferred_fields"]
    # Unstamped, a listing's skills and topics are still ours: the keyword bank
    # or tagger wrote them (the detail facts' rule, `skills_basis`/`keywords_basis`).
    unstamped, _ = _served(_listing(**{k: v for k, v in record.items() if k != "location"}))
    prompt = opportunities_module._build_chat_system_prompt(unstamped, None, frozenset())
    assert f"- Skills mentioned: Python{ours}" in prompt and f"- Keywords: optics{ours}" in prompt
    # A hand-curated row states its skills; only an SRO row states its topics.
    stated, _ = _served(_listing(**{k: v for k, v in record.items() if k not in ("location", "keywords", "source")},
                                 source="manual"))
    prompt = opportunities_module._build_chat_system_prompt(stated, None, frozenset())
    assert "our inference" not in prompt
    assert "- Paid: yes; compensation: —" in prompt and "- Required skills: Python" in prompt


def test_a_category_map_major_list_is_ours_in_ask_ai_and_the_saved_target():
    # Simplify fills majors from its category map on every internship. The
    # detail facts called them inferred; the flag did not, so Ask AI printed
    # "Eligible majors: Computer Science" beside topics from the same map
    # marked as ours, and the compare table and saved résumé target agreed.
    record = copy.deepcopy(_CASES["simplify_internship_template"])
    payload, canonical = _served(record)
    assert payload["majors_attribution"] == "inferred"
    assert "majors_basis" not in payload  # not our config: the generic note
    ours = " (our inference, not confirmed on the program page)"
    prompt = opportunities_module._build_chat_system_prompt(payload, None, frozenset())
    assert f"- Majors: Computer Science{ours}" in prompt
    assert "Eligible majors" not in prompt
    fallback = opportunities_module._local_chat_fallback(payload, "Who can apply?", frozenset())
    assert f"- Majors: Computer Science{ours}." in fallback
    assert authoritative_target(canonical)["criteria"]["attribution"]["majors_attribution"] == "inferred"

    # A hand-curated row's list is the posting's own.
    stated, canonical = _served(_listing(source="manual", eligibility={"majors": ["Computer Science"]}))
    assert "majors_attribution" not in stated
    prompt = opportunities_module._build_chat_system_prompt(stated, None, frozenset())
    assert "- Eligible majors: Computer Science\n" in prompt
    assert "majors_attribution" not in authoritative_target(canonical)["criteria"]["attribution"]


def test_faculty_rank_uses_its_own_directory_observation_and_preserves_person_provenance():
    profile = "https://school.edu/people/example/"
    directory = "https://school.edu/group/faculty/"
    observed = {"name": "Example Teacher", "profile": profile, "source": directory,
                "checked_on": "2026-11-26", "title": "Senior Lecturer"}
    row = _listing(source="example_faculty", source_type="faculty_research", pi_name="Example Teacher",
                   url=profile, source_url=profile,
                   metadata={"is_active": True, "last_verified": "2026-11-23T20:00:00",
                             "faculty_title": "Senior Lecturer", "faculty_title_observation": observed})
    field = _fields(row)["professor_or_lab"]
    assert field["quotes"]["faculty_rank"] == {
        "text": "Senior Lecturer", "source_url": directory, "observed_at": "2026-11-26",
    }
    assert field["provenance"]["source_url"] == profile
    assert field["provenance"]["observed_at"].startswith("2026-11-23")
    assert "principal_investigator" not in field["quotes"]

    for key, value in (("name", "Another Teacher"), ("title", "Professor"), ("checked_on", "2026-02-31"),
                       ("profile", directory), ("source", "https://unrelated.edu/rank"),
                       ("source", "not a URL")):
        row["metadata"]["faculty_title_observation"] = {**observed, key: value}
        assert "faculty_rank" not in _fields(row)["professor_or_lab"]["quotes"]
    row["metadata"].pop("faculty_title_observation")
    assert "faculty_rank" not in _fields(row)["professor_or_lab"]["quotes"]


# A rank the reviewed-profile table wrote (src.normalizers.reviewed_faculty_profiles)
# was typed by a person: the page's words only when the entry quotes the page
# and the quoted words hold the title.

_REVIEWED_ID = "faculty-example-chem-0a1b2c3d"
_REVIEWED_OLD = "https://chem.example.edu/faculty/ada-example"
_REVIEWED_PROFILE = "https://chem.example.edu/people/ada-example"
_REVIEWED_EVIDENCE = "https://provost.example.edu/people/ada-example"


def _reviewed_row(monkeypatch, title: str, quote: PageQuote | None = None) -> dict:
    """An invented row after an invented table entry replaced its link and rank."""
    monkeypatch.setitem(REVIEWS, _REVIEWED_ID, ProfileReview(
        "example", "Department of Chemistry", "Ada Example", _REVIEWED_OLD, _REVIEWED_PROFILE, _REVIEWED_EVIDENCE,
        datetime(2026, 11, 26, 19, 8, tzinfo=UTC), title=title, previous_title="Associate Professor",
        title_quote=quote))
    row = _listing(id=_REVIEWED_ID, source="example_faculty", source_type="faculty_research", school="example",
                   department="Department of Chemistry", pi_name="Ada Example", url=_REVIEWED_OLD,
                   source_url=_REVIEWED_OLD,
                   metadata={"is_active": True, "last_verified": "2026-11-23T20:00:00",
                             "faculty_title": "Associate Professor"})
    assert apply_reviewed_faculty_profiles([row], today=date(2026, 11, 27)) == 1
    assert row["url"] == _REVIEWED_PROFILE and row["metadata"]["faculty_title"] == title
    return row


def test_a_typed_rank_with_no_quoted_words_is_our_entry_and_keeps_where_we_read_it(monkeypatch):
    title = "Professor of Chemistry · Secondary appointment in Physics"
    field = _fields(_reviewed_row(monkeypatch, title))["professor_or_lab"]
    assert field["inferred"]["faculty_rank"] == {
        "value": title, "basis": BASIS_CONFIGURED,
        "evidence": {"source_url": _REVIEWED_EVIDENCE, "reviewed_on": "2026-11-26"},
    }
    assert "faculty_rank" not in field["explicit"] and "faculty_rank" not in field["quotes"]
    # The person's name is still read off the page the row links to.
    assert field["explicit"] == {"principal_investigator": "Ada Example"}
    assert field["provenance"]["source_url"] == _REVIEWED_PROFILE


def test_a_typed_rank_the_quoted_page_words_hold_is_the_pages(monkeypatch):
    # The words can come from another page than the one the entry cites.
    quoted_page = "https://chem.example.edu/people/"
    quote = PageQuote("is also a Professor of Chemistry and Physics and a senior scientist",
                      quoted_page, date(2026, 11, 27))
    field = _fields(_reviewed_row(monkeypatch, "Professor of Chemistry and Physics", quote))["professor_or_lab"]
    assert field["explicit"]["faculty_rank"] == "Professor of Chemistry and Physics"
    assert "faculty_rank" not in field["inferred"]
    assert field["quotes"]["faculty_rank"] == {
        "text": "is also a Professor of Chemistry and Physics and a senior scientist",
        "source_url": quoted_page, "observed_at": "2026-11-27",
    }


def test_quoted_words_that_do_not_hold_the_typed_rank_leave_it_ours(monkeypatch):
    quote = PageQuote("Professor, Chemistry", _REVIEWED_PROFILE, date(2026, 11, 27))
    field = _fields(_reviewed_row(monkeypatch, "Professor of Chemistry", quote))["professor_or_lab"]
    assert field["inferred"]["faculty_rank"]["basis"] == BASIS_CONFIGURED
    assert "faculty_rank" not in field["explicit"] and "faculty_rank" not in field["quotes"]


def test_a_rank_the_table_did_not_write_stays_the_sources(monkeypatch):
    # A later run read another rank off the roster: not the table's words.
    row = _reviewed_row(monkeypatch, "Professor of Chemistry · Secondary appointment in Physics")
    row["metadata"]["faculty_title"] = "Distinguished Professor"
    field = _fields(row)["professor_or_lab"]
    assert field["explicit"]["faculty_rank"] == "Distinguished Professor" and "faculty_rank" not in field["inferred"]

    # The collector's own receipt for the same words is a reading of a page.
    title = "Professor of Chemistry"
    row = _reviewed_row(monkeypatch, title)
    row["metadata"]["faculty_title_observation"] = {
        "name": "Ada Example", "profile": _REVIEWED_PROFILE, "source": "https://chem.example.edu/people/",
        "checked_on": "2026-11-27", "title": title}
    field = _fields(row)["professor_or_lab"]
    assert field["quotes"]["faculty_rank"] == {
        "text": title, "source_url": "https://chem.example.edu/people/", "observed_at": "2026-11-27"}
    assert "faculty_rank" not in field["inferred"]
