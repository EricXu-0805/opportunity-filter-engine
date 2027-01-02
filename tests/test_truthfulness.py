"""Truthfulness W11 — evidence model, unknown semantics, no optimistic completion.

Covers the cross-cutting invariants:

    verified evidence            -> value may be presented as verified
    missing/inferred/conflicting -> value stays unknown/unverified/conflicting

and the category-specific rules introduced by the W11 close-out: position
rank honesty, citizenship tri-state, inference stamping, source priority,
conflict recording, estimated-deadline lifecycle, and the serving-side
honorific rewrite. Publication trust and grounding already have their own
suites (test_publication_trust.py, test_grounding.py).
"""
from __future__ import annotations

import importlib
import pkgutil
import re
import time
from datetime import UTC, date, datetime, timedelta

import pytest

from backend.lib.contact_visibility import contact_email_status, verified_send_target
from backend.lib.position_truth import displayed_title, stated_rank
from src.collectors import schools
from src.collectors.faculty_graph import _normalize as fg_normalize
from src.collectors.nsf_reu import _detect_international, _is_reu_site
from src.evidence import (
    _STAFF_LISTING_UNITS,
    can_override,
    harvested_contact_email,
    inferred_method,
    is_deceased_listing,
    is_inferred,
    is_listed_staff,
    is_professor_rank,
    is_retired_title,
    is_synthesized_email_source,
    is_trainee_title,
    record_conflict,
    source_rank,
    stamp_inferred,
)
from src.matcher.ranker import _evidence_rank, _is_actionable
from src.normalizers.deactivate_past import deactivate_past
from src.parsers.llm_tagger import (
    _detect_intl_from_org,
    _detect_intl_from_text,
    _detect_paid_from_text,
    apply_updates,
)

SCHOOL = {
    "id_prefix": "test", "source": "test_faculty", "organization": "Test University",
    "location": "Testville, TS", "school_slug": "uiuc", "audience": "open",
}
DEPT = {"short": "CS", "name": "Department of Computer Science", "directory_url": "https://cs.test.edu/people"}
# The schools another maintainer built. Until 2026-11-24 the title rules
# counted their rows and kept their cards (M159).
BUILT_BY_ANOTHER_MAINTAINER = ("bc", "emory", "georgetown", "nyu", "tufts", "uga", "unc", "uva")


def _person(**kw):
    base = {"name": "Jane Doe", "url": "https://cs.test.edu/jane-doe"}
    base.update(kw)
    return base


# ---------------------------------------------------------------------------
# Position: missing rank stays unknown, never "Professor"
# ---------------------------------------------------------------------------

class TestPositionUnknown:
    def test_missing_title_is_not_professor(self):
        rec = fg_normalize(SCHOOL, DEPT, _person())
        assert rec["metadata"]["faculty_title"] == ""
        assert "Prof." not in rec["title"]
        assert "Professor" not in rec["description_clean"]

    def test_stated_professor_rank_keeps_honorific(self):
        rec = fg_normalize(SCHOOL, DEPT, _person(title="Associate Professor"))
        assert rec["metadata"]["faculty_title"] == "Associate Professor"
        assert rec["title"].startswith("Prof. Jane Doe")
        assert "Research with" not in rec["title"]

    def test_stated_non_professor_rank_is_preserved_not_upgraded(self):
        rec = fg_normalize(SCHOOL, DEPT, _person(title="Senior Lecturer"))
        assert rec["metadata"]["faculty_title"] == "Senior Lecturer"
        assert "Prof." not in rec["title"]
        assert "Senior Lecturer Jane Doe" in rec["description_clean"]

    def test_no_fabricated_lab_entity(self):
        rec = fg_normalize(SCHOOL, DEPT, _person())
        assert rec["lab_or_program"] == ""

    def test_professor_rank_predicate(self):
        assert is_professor_rank("Assistant Professor")
        assert is_professor_rank("Prof.")
        assert is_professor_rank("Adjunct Professor of Chemistry")
        assert not is_professor_rank("Professional Specialist")
        assert not is_professor_rank("UC President’s Pre-Professoriate Fellow")
        assert is_professor_rank("Jane Roe Professorship in Chemistry")
        assert is_professor_rank("Dean's Distinguished Professorial Scholar")
        assert not is_professor_rank("Senior Lecturer")
        assert not is_professor_rank("")
        assert not is_professor_rank(None)

    def test_emeritus_is_dropped_not_relabeled(self):
        # A retired-status rank never ships as an active contact at all.
        assert fg_normalize(SCHOOL, DEPT, _person(title="Professor Emeritus")) is None

    @pytest.mark.parametrize("title", [
        "Graduate Student Advisor: Professor Doe",
        "Graduate Student Advisors: Professor Doe and Professor E. Roe",
        "PhD Candidate in Geodetic Science | Advisor: Professor Jane Doe",
        "PhD Candidate, Bridge Fellow Advisor: Professor Doe",
        "Ph.D. Student",
        "Graduate Student",
        "PhD; Major Professor: Doe",
        "MS; Major Professor: Doe/Roe",
        "Postdoctoral Fellow",
        "Post-Doctoral Associate",
        "Post Doctoral Scholar, Civil Engineering",
        "Postdoc-Employee",
        "Postdoctoral Researcher | Incentives, Real Effort",
        "NSF Postdoctoral Fellow",
        "Political Science Post Doctoral Fellow",
        "Legal Studies Graduate Student Instructor",
        "Extension Program Specialist II Ph.D. student in Agronomy",
        "MS Candidate; Major Professor: Doe",
        "Farm Manager/PhD; Major Professor: Doe",
        "Lecturer, Ph. D. student",
        "Postdoctoral Fellow; Mentor: Professor Doe",
        "Postdoctoral Fellow (PI: Professor Doe)",
        "Postdoctoral Researcher in Professor Doe's lab",
        "MFA '27",
        "Miller Research Fellow",
        "UC President’s Pre-Professoriate Fellow",
        "President's Pre-Professoriate Fellow, Literature",
    ])
    def test_trainee_titles(self, title):
        assert is_trainee_title(title)

    @pytest.mark.parametrize("title", [
        "Postdoctoral Fellow, Teaching Assistant Professor",
        "Postdoctoral Fellow and Lecturer in Chemistry",
        "Postdoctoral Teaching Associate, Part Time Lecturer",
        "PhD Student Placement Co-Officer",
        "Graduate Student Advisor",
        "Graduate Program Director, Associate Professor",
        "PhD, RN Assistant Professor",
        "Professor and Associate Dean for Graduate Students and Postdoctoral Fellows",
        "Lecturer in Biology; Director, Postdoctoral Affairs",
        "Graduate Research Professor",
        "PhD Research Assistant Professor",
        "Ph.D. Teaching Assistant Professor",
        "Graduate Student Liaison; Associate Professor",
        "Graduate Teaching Assistant Supervisor; Senior Lecturer",
        "Director of Graduate Students",
        "Director of Postdoctoral Affairs",
        "NSF Postdoctoral Fellow/Evans Instructor",
        "PhD Assistant Professor",
        "Director, Postdoctoral Affairs",
        "Postdoctoral Affairs Coordinator",
        "Assistant Dean for Graduate and Postdoctoral Studies",
        "Postdoctoral Training Program Director",
        "Senior Lecturer, Ph.D.; Advisor: Undergraduate Majors",
        "Research Scientist, PhD | Advisor: Doe",
        "Academic Advisor, Graduate Students",
        "Program Coordinator, PhD Students",
        "Graduate Student Ombudsperson",
        "Program Director, Biology, M.S./Ph.D.",
        "Lecturer (not accepting graduate students)",
        "Charles B. Morrey, Jr. Math Fellow",
        "Miller Senior Fellow",
        "Senior Research Fellow",
        "Executive Director, Miller Institute for Basic Research in Science",
        "Miller Research Professor of Physics",
        "Professor of Law | Co-Faculty Director, Miller Institute for Global Challenges and the Law",
        "Assistant Professor (President's Pre-Professoriate Fellow, 2024)",
        "Director, Pre-Professoriate Fellowship Program",
        "",
        None,
    ])
    def test_faculty_titles_are_not_trainee_titles(self, title):
        assert not is_trainee_title(title)

    @pytest.mark.parametrize("title", [
        "Accountant",
        "Registrar",
        "Senior Administrative Assistant",
        "Senior Financial Assistant",
        "Administrative Associate",
        "Program Support Specialist",
        "University Program Specialist",
        "Academic Programs Specialist",
        "Human Resources Specialist",
        "Technology Support Analyst",
        "Assistant to the Director",
        "Unix Systems Administrator",
        "Pre-Award Research Administrator",
        "Research Accounts Manager",
        "Communications and Marketing Content Manager",
        "Outreach & Recruitment Coordinator",
        "Internship and Career Coordinator for the Humanities",
        "Undergraduate Academic and Career Advisor",
        "Academic and Student Support Advisor",
        "Undergraduate Advising Director",
        "Director of Administration and Finance",
        "Assistant Director for Business Operations",
        "Chief Development Officer",
        "Example Academy First Grade Teacher",
        "Example Academy Assistant Principal",
    ])
    def test_an_office_or_school_job_is_dropped_where_the_page_lists_its_staff(self, title):
        assert is_listed_staff("faculty-unc-educ", title)
        staff_page = {**SCHOOL, "id_prefix": "unc"}, {**DEPT, "short": "EDUC"}
        assert fg_normalize(*staff_page, _person(title=title)) is None
        # Anywhere else a card may state only the duty of someone who teaches.
        assert not is_listed_staff("faculty-buffalo-thd", title)
        assert fg_normalize(SCHOOL, DEPT, _person(title=title))["metadata"]["is_active"] is True

    @pytest.mark.parametrize("title", [
        "Professor and Academic Advisor",
        "Clinical Associate Professor, Recruitment Coordinator",
        "Sr. Lec. and Academic Coordinator",
        "Instr. & Career Coordinator",
        "Academic Professional and Director of Communications",
        "BSLA Program Director & Academic Advisor",
        "Associate Dean for Finance and Operations",
        "Department Head and Director of Administration",
        "Extension Program Specialist II",
        "Senior Staff Associate",
        "Director of Communications and Signal Processing Laboratory",
        # Research and laboratory work.
        "Research Coordinator/Interventionist",
        "Research Technician III",
        "Environmental/Agricultural Research Manager",
        "Electron Microprobe Laboratory Manager",
        "Instructional Lab Coordinator",
        "Research Project Manager",
        "Research Program Manager",
        # Duties professors take turns at.
        "Director of Undergraduate Studies",
        "Director of Undergraduate Studies and Academic Advisor",
        "Graduate Coordinator",
        "Graduate Coordinator and Academic Advisor",
        "Graduate Placement Coordinator",
        "Undergraduate Advisor",
        "Practicum Coordinator",
        "Clinical Mental Health Counseling Internship Coordinator",
        "Coordinator, SPAN 1001 & 1002",
        "Professor",
        "",
        None,
    ])
    def test_a_rank_research_work_or_a_teaching_duty_is_no_office_job(self, title):
        assert not is_listed_staff("faculty-unc-educ", title)

    def test_a_unit_that_lists_its_staff_does_not_ask_the_card_for_a_rank(self):
        """Where the reader keeps only cards that say professor or lecturer, a
        stored title without one is the first line of such a card."""
        seen = set()
        for module in pkgutil.iter_modules(schools.__path__):
            school = getattr(importlib.import_module(f"{schools.__name__}.{module.name}"), "SCHOOL", {})
            for dept in school.get("departments", []):
                unit = f"faculty-{school['id_prefix']}-{dept['short'].lower()}"
                if unit not in _STAFF_LISTING_UNITS:
                    continue
                seen.add(unit)
                for source in ("scrape", "ajax", "json_dir", "api"):
                    config = dept.get(source) or {}
                    asked = [(config.get("ladder_filter") or {}).get("require"),
                             (config.get("field_filter") or {}).get("include")]
                    assert not re.search("profess|lectur", str(asked), re.IGNORECASE), (unit, asked)
        assert seen == _STAFF_LISTING_UNITS

    def test_graduate_student_and_postdoc_cards_are_dropped_not_relabeled(self):
        for title in ("Graduate Student Advisor: Professor Doe", "Postdoctoral Scholar"):
            assert fg_normalize(SCHOOL, DEPT, _person(title=title)) is None
        kept = fg_normalize(SCHOOL, DEPT, _person(title="Postdoctoral Fellow and Lecturer"))
        assert kept["metadata"]["is_active"] is True

    @pytest.mark.parametrize("slug", BUILT_BY_ANOTHER_MAINTAINER)
    def test_a_school_another_maintainer_built_drops_its_trainee_cards(self, slug):
        school = {**SCHOOL, "school_slug": slug}
        for title in ("PhD; Major Professor: Doe", "Postdoctoral Researcher", "Post Doctoral Fellow"):
            assert fg_normalize(school, DEPT, _person(title=title)) is None, title
        kept = fg_normalize(school, DEPT, _person(title="Postdoctoral Fellow and Lecturer"))
        assert kept["metadata"]["is_active"] is True

    @pytest.mark.parametrize("title", [
        "Professor Emeritus",
        "Professor Emerita of History",
        "Professor Emeritx of Literature",
        "Professor (Retired)",
        "Professor Emerit",
        "Associate Professor Emerit",
        "Teaching Faculty Emerit",
        "Jane Roe Professor Emerit of Electrical Engineering, and Alex Poe Professor Emerit of Computing",
        "Emertius, Professor of Chemistry",
        "In Memoriam, Professor Emertius",
        "Emeritas Professor*",
        "Adjunct Assistant Professor Emeriti",
        "Professor Emeritum",
        "Retiree",
        # A professor rank that ends in the abbreviation.
        "Distinguished Professor of History Emer.",
        "Professor Emer.",
        "Lecturer; Professor of History Emer. ",
    ])
    def test_emeritus_and_retired_titles_as_directories_spell_them(self, title):
        assert is_retired_title(title)

    @pytest.mark.parametrize("title", [
        "Associate Professor (Tenure), Emergency Medicine",
        "Professor of Emerging Media",
        "Emerson Professor of Engineering",
        "Professor and Director, EMERGE Institute",
        "Professor and Vice Provost Emeritum",
        "Professor Emeritum and current program faculty",
        "Zemerov Professor of Physics",
        "Associate Professor (phased retiree)",
        "Professor, English (phase retirement as of July 1, 2025)",
        # "Emer." also abbreviates "Emergency": read only where it ends the
        # title after a professor rank.
        "Professor of Emer. Medicine",
        "Clinical Professor, Emer. Med.",
        "Emer. Medicine Physician",
        "Professor Emer.; Director of the Example Center",
        "Physician, Emer.",
        "Professor",
        "",
        None,
    ])
    def test_titles_that_only_look_like_emeritus_are_not_retired_titles(self, title):
        assert not is_retired_title(title)

    def test_a_misspelt_emeritus_card_is_dropped_like_an_emeritus_one(self):
        for title in ("Professor Emerit", "Emertius, Professor of Chemistry",
                      "Emeritas Professor*", "Adjunct Assistant Professor Emeriti",
                      "Distinguished Professor of History Emer."):
            assert fg_normalize(SCHOOL, DEPT, _person(title=title)) is None, title
        kept = fg_normalize(SCHOOL, DEPT, _person(title="Professor of Emergency Medicine"))
        assert kept["metadata"]["is_active"] is True

    @pytest.mark.parametrize("slug", BUILT_BY_ANOTHER_MAINTAINER)
    def test_a_school_another_maintainer_built_drops_a_misspelt_emeritus_card(self, slug):
        school = {**SCHOOL, "school_slug": slug}
        for title in ("Professor Emerit", "Professor Emeritus"):
            assert fg_normalize(school, DEPT, _person(title=title)) is None, title
        kept = fg_normalize(school, DEPT, _person(title="Professor of Emergency Medicine"))
        assert kept["metadata"]["is_active"] is True

    @pytest.mark.parametrize("name, title", [
        ("Jane Roe", "In Memoriam, Professor"),
        ("Jane Roe", "In Memoriam: Alex Poe Sr. Professor"),
        ("Jane Roe", "(In Memoriam) Assistant Teaching Professor, Labor Studies"),
        ("Jane Roe", "in memoriam , Distinguished Research Professor"),
        ("Jane Roe", "Professor of Anthropology, Deceased"),
        ("Jane Roe", "Professor (deceased)"),
        ("Jane Roe", "Deceased"),
        ("Jane Roe (In Memoriam)", "Professor of German Studies"),
        ("Jane Roe, Ph.D. (In Memoriam)", "Professor"),
        ("In Memoriam \u2014 Jane Roe", "Professor of Marketing"),
        ("In Memoriam: Jane Roe", "Senior Lecturer"),
        ("Jane Roe (deceased)", ""),
        ("Jane Roe - Deceased", None),
    ])
    def test_a_name_or_title_that_says_the_person_has_died(self, name, title):
        assert is_deceased_listing(name, title)

    @pytest.mark.parametrize("name, title", [
        ("John Doe", "Jane Roe Memorial Professor of History"),
        ("John Doe", "Roe Memorial Endowed Professor; Director, Poe Memorial Garden"),
        ("John Doe", "Surgical Director, Deceased Donor Kidney Transplant Program"),
        ("John Doe", "Associate Professor of Roman History, Late Antiquity"),
        ("John Doe", "Professor Emeritus"),
        ("John Doe", "Professor (2019-2023)"),
        ("Memory Doe", "Professor"),
        ("John Doe", ""),
        ("John Doe", None),
        (None, None),
    ])
    def test_a_living_persons_name_and_title(self, name, title):
        assert not is_deceased_listing(name, title)

    def test_a_card_that_says_the_person_has_died_is_dropped(self):
        for person in (_person(title="In Memoriam, Professor"),
                       _person(title="Professor of Anthropology, Deceased"),
                       _person(name="Jane Doe (In Memoriam)", title="Professor"),
                       _person(name="In Memoriam: Jane Doe", title="Senior Lecturer"),
                       # The name cleanup strips a trailing "(deceased)".
                       _person(name="Jane Doe (deceased)", title="Professor")):
            assert fg_normalize(SCHOOL, DEPT, person) is None, person
        kept = fg_normalize(SCHOOL, DEPT, _person(title="Jane Roe Memorial Professor of History"))
        assert kept["metadata"]["is_active"] is True

    @pytest.mark.parametrize("slug", BUILT_BY_ANOTHER_MAINTAINER)
    def test_a_school_another_maintainer_built_drops_a_card_that_says_the_person_has_died(self, slug):
        school = {**SCHOOL, "school_slug": slug}
        for person in (_person(title="In Memoriam, Professor"),
                       _person(name="In Memoriam: Jane Doe", title="Senior Lecturer")):
            assert fg_normalize(school, DEPT, person) is None, person
        kept = fg_normalize(school, DEPT, _person(title="Jane Roe Memorial Professor of History"))
        assert kept["metadata"]["is_active"] is True


# ---------------------------------------------------------------------------
# Serving: legacy "Prof." titles are rewritten only against a stated rank
# ---------------------------------------------------------------------------

class TestServingPositionTruth:
    def test_stated_non_professor_rank_strips_honorific(self):
        opp = {"title": "Research with Prof. R. Levin — BIOL",
               "metadata": {"faculty_title": "Senior Lecturer"}}
        assert displayed_title(opp) == "Research with R. Levin — BIOL"

    def test_professor_rank_keeps_title(self):
        opp = {"title": "Research with Prof. J. Doe — CS",
               "metadata": {"faculty_title": "Professor"}}
        assert displayed_title(opp) == "Research with Prof. J. Doe — CS"

    def test_unknown_rank_leaves_legacy_title_untouched(self):
        # Legacy records with no stated rank are indistinguishable — documented
        # residual; the rewrite must not fire without contradicting evidence.
        opp = {"title": "Research with Prof. J. Doe — CS", "metadata": {}}
        assert displayed_title(opp) == "Research with Prof. J. Doe — CS"
        assert stated_rank(opp) == ""


# ---------------------------------------------------------------------------
# International / citizenship: unknown never becomes an optimistic value
# ---------------------------------------------------------------------------

class TestCitizenshipTriState:
    def test_faculty_normalize_keeps_intl_unknown(self):
        rec = fg_normalize(SCHOOL, DEPT, _person())
        assert rec["eligibility"]["international_friendly"] == "unknown"

    def test_no_mention_is_unknown_not_yes(self):
        assert _detect_intl_from_text("A great summer research program.") == "unknown"

    def test_explicit_restriction_is_no(self):
        assert _detect_intl_from_text("Applicants must be U.S. citizens.") == "no"

    def test_explicit_welcome_is_yes(self):
        assert _detect_intl_from_text("International students are eligible to apply.") == "yes"

    def test_negated_welcome_is_not_yes(self):
        text = "This program is not open to international students."
        assert _detect_intl_from_text(text) != "yes"

    def test_condition_bearing_phrase_is_not_yes(self):
        # "international applicants" + a work-auth condition used to flip to
        # "yes" on bare substring match.
        text = "International applicants must already hold US work authorization."
        assert _detect_intl_from_text(text) == "unknown"

    def test_federal_org_match_is_word_bounded(self):
        opp = {"organization": "Transfer Student Center", "title": "Transfer Student Research Program", "source": "x"}
        assert _detect_intl_from_org(opp) == "unknown"
        opp2 = {"organization": "NSF", "title": "Summer Research", "source": "x"}
        assert _detect_intl_from_org(opp2) == "no"

    def test_inference_never_writes_citizenship_false(self):
        opp = {"paid": "unknown", "eligibility": {"international_friendly": "unknown"}}
        apply_updates(opp, {"international_friendly": "yes"})
        assert "citizenship_required" not in opp["eligibility"]

    def test_inferred_restriction_is_stamped(self):
        opp = {"paid": "unknown", "eligibility": {"international_friendly": "unknown"}}
        apply_updates(opp, {"international_friendly": "no", "citizenship_required": True})
        assert opp["eligibility"]["citizenship_required"] is True
        assert is_inferred(opp, "eligibility.international_friendly")
        assert is_inferred(opp, "eligibility.citizenship_required")

    def test_stated_value_is_never_overwritten_by_inference(self):
        opp = {"paid": "unknown", "eligibility": {"international_friendly": "yes"}}
        apply_updates(opp, {"international_friendly": "no", "citizenship_required": True})
        assert opp["eligibility"]["international_friendly"] == "yes"
        assert not is_inferred(opp, "eligibility.international_friendly")

    def test_nsf_reu_no_mention_is_policy_no(self):
        # The REU solicitation's citizenship bar is program-family policy —
        # kept, but as "no", never converted to an optimistic yes.
        assert _detect_international("We study rivers.") == "no"
        assert _detect_international("International students are eligible.") == "yes"


# ---------------------------------------------------------------------------
# Paid: absence of compensation text stays unknown
# ---------------------------------------------------------------------------

class TestPaidDetection:
    def test_unfunded_is_not_paid(self):
        assert _detect_paid_from_text("This is an unfunded volunteer position.") == "no"

    def test_bare_dollar_sign_is_not_evidence(self):
        assert _detect_paid_from_text("A $50 application fee applies.") == "unknown"

    def test_explicit_stipend_is_paid(self):
        assert _detect_paid_from_text("Participants receive a stipend.") == "yes"


# ---------------------------------------------------------------------------
# Deadline: estimates are labeled guesses, not lifecycle facts
# ---------------------------------------------------------------------------

class TestDeadlineEstimates:
    def test_estimated_deadline_never_deactivates(self):
        opps = [{"deadline": "2020-03-01", "deadline_is_estimate": True,
                 "is_rolling": False, "metadata": {"is_active": True}}]
        counts = deactivate_past(opps, today=date(2026, 7, 31))
        assert counts["skipped_estimate"] == 1
        assert opps[0]["metadata"]["is_active"] is True

    def test_real_past_deadline_still_deactivates(self):
        opps = [{"deadline": "2020-03-01", "is_rolling": False, "metadata": {"is_active": True}}]
        counts = deactivate_past(opps, today=date(2026, 7, 31))
        assert counts["newly_deactivated"] == 1

    def test_missing_deadline_stays_unknown_not_expired(self):
        opps = [{"deadline": None, "is_rolling": False, "metadata": {"is_active": True}}]
        counts = deactivate_past(opps, today=date(2026, 7, 31))
        assert counts["skipped_no_deadline"] == 1
        assert opps[0]["metadata"]["is_active"] is True


# ---------------------------------------------------------------------------
# NSF REU: only genuine REU Sites carry REU-specific claims
# ---------------------------------------------------------------------------

class TestReuSiteFilter:
    def test_reu_site_passes(self):
        assert _is_reu_site({"title": "REU Site: Coastal Ecology"})

    def test_supplement_fails(self):
        assert not _is_reu_site({"title": "REU Supplement: Coastal Ecology"})

    def test_unrelated_award_fails(self):
        # The old boolean admitted every non-supplement award, shipping REU
        # stipend/eligibility boilerplate on unrelated grants.
        assert not _is_reu_site({"title": "Collaborative Research: Deep Learning for Materials"})


# ---------------------------------------------------------------------------
# Email: synthesized provenance never ranks, reveals, or actions
# ---------------------------------------------------------------------------

_BOUND_URL = "https://cs.example.edu/people/jane-doe"


def _bound_metadata(email: str, *, source: str = "bound_profile_container") -> dict:
    """A complete, fresh identity-bound evidence tuple for `email`."""
    return {
        "identity_bound": True,
        "email_source": source,
        "contact_verified_email": email,
        "contact_source_url": _BOUND_URL,
        "contact_verified_at": datetime.now(UTC).isoformat(),
    }


def _bound_opp(email: str) -> dict:
    """A complete opp: identity-bound evidence + matching url/source_url/
    application_url — a bound_profile_* source additionally requires every
    profile-identity projection to agree with the evidence's source URL."""
    return {
        "contact_email": email,
        "url": _BOUND_URL,
        "source_url": _BOUND_URL,
        "metadata": _bound_metadata(email),
        "application": {"contact_method": "email", "application_url": _BOUND_URL},
    }


class TestEmailProvenance:
    def test_synthesized_prefixes(self):
        assert is_synthesized_email_source("constructed_netid")
        assert is_synthesized_email_source("pattern_guess")
        assert not is_synthesized_email_source("profile_page")
        assert not is_synthesized_email_source("")
        assert not is_synthesized_email_source(None)

    def test_harvested_contact_email_is_a_loose_observed_helper_not_the_actionability_bar(self):
        # harvested_contact_email only screens out synthesized provenance —
        # it is NOT the send/reveal/actionability predicate (that's
        # verified_send_target). profile_page and bare-legacy (unstamped)
        # sources both pass here even though neither is actionable or
        # revealable without a full identity-bound evidence tuple.
        assert harvested_contact_email(
            {"contact_email": "jdoe@test.edu", "metadata": {"email_source": "profile_page"}}
        ) == "jdoe@test.edu"
        assert harvested_contact_email(
            {"contact_email": "jdoe@test.edu", "metadata": {}}
        ) == "jdoe@test.edu"
        assert harvested_contact_email(
            {"contact_email": "jdoe@test.edu", "metadata": {"email_source": "constructed_netid"}}
        ) == ""

    def test_actionable_requires_verified_send_target_evidence(self):
        synth = {"contact_email": "jdoe@test.edu",
                 "metadata": {"email_source": "constructed_netid"},
                 "application": {"contact_method": "email"}}
        assert not _is_actionable(synth)
        # profile_page / bare-legacy / wayback sources are OBSERVED
        # (non-synthesized) and carry no binding fields at all — the W7a
        # legacy rule (W12 merge reconciliation): they ARE actionable, since
        # the product reveals and sends them; the evidence LADDER (not this
        # boolean) is what keeps fully-bound proof above them in a tie.
        profile_page = {"contact_email": "jdoe@test.edu",
                         "metadata": {"email_source": "profile_page"},
                         "application": {"contact_method": "email"}}
        assert _is_actionable(profile_page)
        assert _evidence_rank(profile_page) == 1
        legacy = {"contact_email": "jdoe@test.edu", "metadata": {},
                  "application": {"contact_method": "email"}}
        assert _is_actionable(legacy)
        assert _evidence_rank(legacy) == 1
        wayback = {"contact_email": "jdoe@test.edu",
                   "metadata": {"email_source": "wayback"},
                   "application": {"contact_method": "email"}}
        assert _is_actionable(wayback)
        assert _evidence_rank(wayback) == 1
        # A PARTIAL binding stamp is not legacy — it fails closed entirely.
        partial = {"contact_email": "jdoe@test.edu",
                   "metadata": {"email_source": "profile_page", "identity_bound": False},
                   "application": {"contact_method": "email"}}
        assert not _is_actionable(partial)
        assert _evidence_rank(partial) == 0
        complete = _bound_opp("jdoe@test.edu")
        assert _is_actionable(complete)
        assert _evidence_rank(complete) == 2

    def test_ranker_and_reveal_bars_agree(self):
        # The real invariant: _is_actionable (ranker tie-break) and
        # verified_send_target (reveal/send) must return the same
        # truthy/falsy verdict for every contact_method='email' record — a
        # record the product won't reveal must never win a ranking tie as
        # actionable. harvested_contact_email is deliberately excluded from
        # this comparison; it's a looser, unrelated provenance helper (see
        # the dedicated test above).
        stale = _bound_opp("jdoe@test.edu")
        stale["metadata"] = dict(stale["metadata"])
        stale["metadata"]["contact_verified_at"] = (
            datetime.now(UTC) - timedelta(days=61)
        ).isoformat()
        mismatched = _bound_opp("jdoe@test.edu")
        mismatched["metadata"] = dict(mismatched["metadata"])
        mismatched["metadata"]["contact_verified_email"] = "someoneelse@test.edu"
        cases = [
            {"contact_email": "jdoe@test.edu", "metadata": {"email_source": "constructed_netid"},
             "application": {"contact_method": "email"}},
            {"contact_email": "jdoe@test.edu", "metadata": {"email_source": "profile_page"},
             "application": {"contact_method": "email"}},
            {"contact_email": "jdoe@test.edu", "metadata": {},
             "application": {"contact_method": "email"}},
            {"contact_email": "jdoe@test.edu", "metadata": {"email_source": "wayback"},
             "application": {"contact_method": "email"}},
            _bound_opp("jdoe@test.edu"),
            stale,  # past the 60-day TTL
            mismatched,  # verified-email mismatch
        ]
        for opp in cases:
            assert bool(_is_actionable(opp)) == bool(verified_send_target(opp)), opp

    def test_the_ranker_judges_a_stamp_by_its_day_and_never_more_kindly_than_the_reveal(
        self, monkeypatch
    ):
        """Ranking reads the server's day; the reveal flow reads the moment.

        A stamp that expires at 21:00 counts as expired for ranking all that
        day (evidence 0, not actionable, the step that verifies a channel),
        while the reveal flow still hands the address out until 21:00. So a
        ranking is the same at every moment of a day, which is what lets two
        API workers agree on it, and it never prefers an address the reveal
        flow would refuse later that day. The server here keeps Chicago time,
        so its day ends at local midnight, six hours after the UTC one.
        """
        from backend.lib import contact_visibility
        from backend.lib.contact_visibility import CONTACT_VERIFICATION_TTL_DAYS
        from src.matcher import ranker

        monkeypatch.setenv("TZ", "America/Chicago")
        time.tzset()
        try:
            day = date(2026, 11, 28)
            expiry = datetime(2026, 11, 28, 21, 0).astimezone(UTC)
            clock = {"today": day, "now": expiry}

            class _Instant(datetime):
                @classmethod
                def now(cls, tz=None):
                    return clock["now"]

            class _Calendar(date):
                @classmethod
                def today(cls):
                    return clock["today"]

            monkeypatch.setattr(contact_visibility, "datetime", _Instant)
            monkeypatch.setattr(ranker, "date", _Calendar)
            opp = {**_bound_opp("jdoe@test.edu"), "id": "jdoe", "source_type": "faculty_research"}
            opp["metadata"] = {
                **opp["metadata"],
                "contact_verified_at": (
                    expiry - timedelta(days=CONTACT_VERIFICATION_TTL_DAYS)
                ).isoformat(),
            }
            profile = {"major": "CS", "year": "sophomore", "can_cold_email": True}

            def local(on: date, hour: int, minute: int) -> datetime:
                return datetime(on.year, on.month, on.day, hour, minute).astimezone(UTC)

            eve = day - timedelta(days=1)
            moments = [
                (eve, local(eve, 0, 1), True, 2),
                (eve, local(eve, 23, 59), True, 2),
                (day, local(day, 0, 1), True, 0),
                (day, local(day, 20, 58), True, 0),
                (day, local(day, 21, 2), False, 0),
                (day, local(day, 23, 59), False, 0),
            ]
            ranked: dict[date, object] = {}
            for today, now, revealed, evidence in moments:
                clock["today"], clock["now"] = today, now
                assert bool(verified_send_target(opp)) is revealed, now
                assert _evidence_rank(opp) == evidence, now
                assert _is_actionable(opp) is (evidence == 2), now
                result = ranker.rank_opportunity(profile, opp)
                assert result == ranked.setdefault(today, result), now
            assert ranked[eve].evidence_rank == 2
            assert "Send a brief cold email to the PI expressing interest" in ranked[eve].next_steps
            assert ranked[day].evidence_rank == 0
            assert "Open the faculty profile and verify a contact channel" in ranked[day].next_steps
        finally:
            monkeypatch.undo()
            time.tzset()

    def test_missing_email_is_unavailable_not_guessed(self):
        status, email = contact_email_status({"contact_email": None, "metadata": {}}, authenticated=True)
        assert status == "unavailable" and email == ""


# ---------------------------------------------------------------------------
# Evidence model: stamps, priority, conflicts
# ---------------------------------------------------------------------------

class TestEvidenceModel:
    def test_stamp_and_read_inference(self):
        rec = {"metadata": {}}
        stamp_inferred(rec["metadata"], "keywords", "llm:bio_extraction")
        assert is_inferred(rec, "keywords")
        assert inferred_method(rec, "keywords") == "llm:bio_extraction"
        assert not is_inferred(rec, "deadline")

    def test_legacy_records_have_no_inference_stamps(self):
        assert not is_inferred({"metadata": {}}, "keywords")
        assert not is_inferred({}, "keywords")

    def test_source_priority_ordering(self):
        assert source_rank("official_page") < source_rank("academic_identity")
        assert source_rank("academic_identity") < source_rank("approved_third_party")
        assert source_rank("approved_third_party") < source_rank("llm_inference")
        assert source_rank("llm_inference") < source_rank("constructed")
        assert source_rank("discovery") > source_rank("constructed")

    def test_lower_priority_cannot_override(self):
        assert not can_override("llm_inference", "official_page")
        assert not can_override("approved_third_party", "official_page")
        assert can_override("official_page", "llm_inference")
        assert can_override("official_page", "official_page")
        assert can_override("llm_inference", None)  # empty field may be filled

    def test_unknown_source_kind_ranks_last(self):
        assert source_rank("something_new") > source_rank("discovery")

    def test_conflict_is_recorded_not_silently_dropped(self):
        meta = {}
        record_conflict(meta, "deadline", kept="2026-02-01", rejected="2026-03-01",
                        kept_source="official_page", rejected_source="approved_third_party")
        assert len(meta["conflicts"]) == 1
        c = meta["conflicts"][0]
        assert c["kept"] == "2026-02-01" and c["rejected"] == "2026-03-01"

    def test_conflicts_dedupe_and_cap(self):
        meta = {}
        for _ in range(3):
            record_conflict(meta, "deadline", kept="a", rejected="b",
                            kept_source="official_page", rejected_source="discovery")
        assert len(meta["conflicts"]) == 1
        for i in range(30):
            record_conflict(meta, "deadline", kept="a", rejected=f"r{i}",
                            kept_source="official_page", rejected_source="discovery")
        assert len(meta["conflicts"]) <= 10


# ---------------------------------------------------------------------------
# Derived keywords are labeled at rest; generated content renders unknowns
# ---------------------------------------------------------------------------

class TestDerivedContentLabels:
    def test_llm_keywords_are_stamped_at_write(self):
        from src.collectors.llm_enrich import apply_llm_keywords
        opp = {"source_type": "faculty_research", "keywords": [],
               "url": "https://x.edu/p", "metadata": {}}
        n = apply_llm_keywords([opp], {"https://x.edu/p": ["fluid dynamics"]})
        assert n == 1 and opp["keywords"] == ["fluid dynamics"]
        assert inferred_method(opp, "keywords") == "llm:bio_extraction"

    def test_openalex_keywords_are_stamped_at_write(self):
        from src.collectors.openalex_enrich import _person_key, apply_openalex
        opp = {"source_type": "faculty_research", "keywords": [],
               "url": "https://x.edu/p", "pi_name": "Jane Doe", "metadata": {}}
        n = apply_openalex([opp], {_person_key(opp): ["topology"]})
        assert n == 1 and opp["keywords"] == ["topology"]
        assert inferred_method(opp, "keywords") == "derived:openalex_topics"

    def test_scraped_keywords_carry_no_inference_stamp(self):
        rec = fg_normalize(SCHOOL, DEPT, _person(keywords=["robotics"]))
        assert rec["keywords"] == ["robotics"]
        assert not is_inferred(rec, "keywords")

    def test_chat_prompt_renders_missing_citizenship_as_unknown(self):
        from backend.routes.opportunities import _build_chat_system_prompt, _tri_state
        opp = {"title": "T", "eligibility": {}, "application": {}, "metadata": {}}
        prompt = _build_chat_system_prompt(opp, None)
        assert "Citizenship required: unknown" in prompt
        assert "Citizenship required: False" not in prompt
        assert _tri_state(True) == "yes" and _tri_state(False) == "no"
        assert _tri_state(None) == "unknown" and _tri_state(0) == "unknown"
