from copy import deepcopy
from datetime import UTC, date, datetime

import pytest

from backend.data_loader import _sanitize_opportunity
from src.normalizers.deactivate_stale_faculty import deactivate_retired_title_faculty, deactivate_trainee_faculty
from src.normalizers.reviewed_faculty_profiles import (
    REVIEWS,
    ProfileReview,
    apply_reviewed_faculty_profiles,
    carry_forward_reviewed_appointment,
    reviewed_department_staff_role,
)

AS_OF = date(2026, 11, 26)
ALL_REVIEWS_AS_OF = date(2026, 12, 22)
BEISE = "faculty-umd-phys-5e8e0edd"
HERSHATTER = "faculty-ucsc-hist-d64a8110"
VT_APPOINTMENTS = {
    "faculty-vt-che-be391032": ("Professor Emeritus", "retired_title"),
    "faculty-vt-che-762a80d6": ("Professor Emeritus", "retired_title"),
    "faculty-vt-che-8d99f667": ("Professor Emeritus", "retired_title"),
    "faculty-vt-che-23e0354e": ("Joseph H. Collie Professor Emeritus", "retired_title"),
    "faculty-vt-che-2b84e643": ("Postdoctoral researchers", "trainee_title"),
    "faculty-vt-che-b0225752": ("Postdoctoral researcher", "trainee_title"),
}
NANO_ADJUNCTS = {"faculty-ucsd-nano-2aa92754", "faculty-ucsd-nano-04ac1d79", "faculty-ucsd-nano-27240933"}
NANO_EMERITI = {"faculty-ucsd-nano-25a6d469", "faculty-ucsd-nano-dc9e3de3"}
VANDERBILT_ARCHIVED = {
    "faculty-vanderbilt-frit-b2e8b891": ("Emeriti", "retired_title"),
    "faculty-vanderbilt-frit-4388a977": ("Emeriti", "retired_title"),
    "faculty-vanderbilt-frit-ba7fb994": ("Emeriti", "retired_title"),
    "faculty-vanderbilt-frit-54451e4e": ("Retired", "retired_title"),
    "faculty-vanderbilt-thtr-048c15c8": ("Emeritus Faculty", "retired_title"),
    "faculty-vanderbilt-thtr-2c73a060": ("Emeritus Faculty", "retired_title"),
    "faculty-vanderbilt-thtr-0385137a": ("Emeritus Faculty", "retired_title"),
}
PREVIOUS_TITLES = {
    **dict.fromkeys(VANDERBILT_ARCHIVED, ""),
    "faculty-law-be3dcbed": "Research Professor; Swanlund Chair Emeritus",
    "faculty-cmu-lti-91ee2cae": "",
    "faculty-msu-mgi-6af109e0": "Executive Assistant to the Chair",
    "faculty-msu-bmb-350c8c60": "Barnett Rosenberg Chair",
    "faculty-gatech-arch-3a9c2373": "Assistant Professor",
    "faculty-gatech-arch-e98bc4d9": "Professor; Director, MS in Urban Design Program",
    "faculty-gatech-arch-196687bf": "Associate Professor",
    "faculty-gatech-itm-21b8dd50": "Steven A. Denning Professor in Technology & Management",
    **dict.fromkeys(NANO_EMERITI | NANO_ADJUNCTS, ""),
    **dict.fromkeys(VT_APPOINTMENTS, ""),
    "faculty-duke-nurs-36cb4f9e": "Associate Professor",
    "faculty-pitt-cs-0a7196f1": "Associate Professor; Research Scientist, LRDC; Associate Dean for Research, SCI",
    "faculty-pitt-ling-14fc90c7": "Professor of psychology and linguistics",
    "faculty-pitt-ling-00bb851a": "Associate Professor, Department of Psychology",
    "faculty-pitt-ling-0dbe04f3": "Associate Professor, English Education and",
    "faculty-pitt-ling-84276229": "Professor of foreign language education,",
    "faculty-pitt-ling-b87b919a": "Associate Professor, Carnegie Mellon",
    "faculty-pitt-ling-84c5021c": "Professor of philosophy, Carnegie Mellon",
    "faculty-pitt-ling-e0bda033": "Assistant Professor, Philosophy &",
    "faculty-pitt-phil-2930bf5f": "Associate Professor of Philosophy and Admissions Director (Spring 2027)",
    "faculty-ucsc-envs-c7e85a3f": "Distinguished Professor",
    HERSHATTER: "Research Professor and Distinguished Professor of History Emer.",
    "faculty-ucsc-lit-f8043691": "Professor of Literature",
}
ARCHIVED = {
    **VANDERBILT_ARCHIVED,
    "faculty-law-be3dcbed": ("In Memoriam — Research Professor", "listed_as_deceased"),
    "faculty-cmu-lti-91ee2cae": ("In Memoriam — Research Professor", "listed_as_deceased"),
    "faculty-udel-me-4b7217c7": ("Professor Emeritus", "retired_title"),
    "faculty-msu-mgi-6af109e0": ("Executive Assistant to the Chair and Communications Manager", "outside_unit_ladder"),
    "faculty-msu-bmb-350c8c60": ("Professor Emeritus", "retired_title"),
    "faculty-gatech-arch-e98bc4d9": ("Professor Emeritus", "retired_title"),
    "faculty-gatech-arch-196687bf": ("Associate Professor Emeritus", "retired_title"),
    "faculty-gatech-itm-21b8dd50": ("Professor Emeritus", "retired_title"),
    "faculty-msu-mgi-5ca9b09b": ("Professor Emeritum", "retired_title"),
    **dict.fromkeys(NANO_EMERITI, ("Professor Emeritus", "retired_title")),
    **dict.fromkeys(NANO_ADJUNCTS, ("Adjunct Professor", "outside_unit_ladder")),
    **VT_APPOINTMENTS,
    "faculty-duke-nurs-36cb4f9e": ("Retired Associate Clinical Professor", "retired_title"),
    "faculty-pitt-ling-84276229": ("Emeritus Faculty, School of Education", "retired_title"),
    "faculty-pitt-ling-14fc90c7": ("Retired Distinguished University Professor of Psychology", "retired_title"),
    "faculty-ucsc-envs-c7e85a3f": ("Distinguished Professor Emeritus; Director of UCSC Forest Ecology Research Plot", "retired_title"),
    "faculty-ucsc-lit-f8043691": ("Professor Emeritx of Literature; Founding Director, Teaching and Learning Center", "retired_title"),
    HERSHATTER: ("Research Professor and Distinguished Professor of History Emerita", "retired_title"),
    BEISE: ("Professor Emerita", "retired_title"),
    "faculty-sbu-geo-d49b7576": ("Distinguished Professor Emeritus", "retired_title"),
    "faculty-sbu-geo-07129e92": ("In Memoriam — Distinguished Professor Emeritus", "listed_as_deceased"),
}


def _old(oid):
    review = REVIEWS[oid]
    return {
        "id": oid, "pi_name": review.name, "department": review.department, "school": review.school,
        "source_type": "faculty_research", "source": f"{review.school}_faculty",
        "url": review.previous_url, "source_url": review.previous_url,
        "application": {"application_url": review.previous_url},
        "metadata": {"faculty_title": PREVIOUS_TITLES.get(oid, "Professor"), "last_verified": "2026-07-25",
                     "last_seen_at": "2026-07-25", "is_active": True},
    }


def test_reviewed_urls_and_title_replay_once_without_freshening_other_evidence():
    rows = [_old(oid) for oid in REVIEWS]
    assert apply_reviewed_faculty_profiles(rows, today=ALL_REVIEWS_AS_OF) == len(rows)
    assert sum(row["metadata"]["is_active"] is False for row in rows) == len(ARCHIVED)
    for row in rows:
        review = REVIEWS[row["id"]]
        md = row["metadata"]
        assert row["url"] == row["source_url"] == review.profile_url
        if review.staff_directory_reference:
            assert row["source_type"] == "campus_department" and row["application"]["application_url"] is None
            assert row["contact_email"] is None and md["reference_only"] is True
        elif review.memorial_notice:
            assert row["application"]["application_url"] is None and row["contact_email"] is None
        else:
            assert row["application"]["application_url"] == review.profile_url
        assert md["last_seen_at"] == md["last_verified"] == "2026-07-25"
        assert md["faculty_profile_review"]["source_url"] == review.roster_url
        if row["id"] in ARCHIVED:
            title, reason = ARCHIVED[row["id"]]
            assert md["faculty_title"] == title
            assert md["faculty_profile_review"]["previous_title"] == PREVIOUS_TITLES.get(row["id"], "Professor")
            assert md["is_active"] is False and md["deactivation_reason"] == reason
            assert md["deactivated_at"] == review.reviewed_on.isoformat()
        else:
            assert md["is_active"] is True
    before = deepcopy(rows)
    assert apply_reviewed_faculty_profiles(rows, today=ALL_REVIEWS_AS_OF) == 0
    assert deactivate_retired_title_faculty(rows, today=ALL_REVIEWS_AS_OF)["deactivated"] == 0
    assert rows == before


@pytest.mark.parametrize(("key", "value"), [
    ("id", "another-row"), ("pi_name", "A different person"), ("school", "another-school"),
    ("source", "manual"), ("source_type", "internship"), ("department", "Department of Astronomy"),
    ("url", "https://umd.edu/a-new-appointment"),
])
def test_review_matches_the_same_person_and_original_unit_only(key, value):
    row = _old(BEISE)
    row[key] = value
    before = deepcopy(row)
    assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 0
    assert row == before


@pytest.mark.parametrize(("seen", "verified"), [
    (None, None), ("unknown", None), ("2026-11-25T12:20:00", "2026-11-25T12:20:00"),
    ("2026-11-26", "2026-11-26"),
])
def test_directory_timestamps_cannot_restore_old_urls_or_appointments(seen, verified):
    rows = [_old(oid) for oid in REVIEWS]
    for row in rows:
        row["metadata"].update(last_seen_at=seen, last_verified=verified, verification_scope="directory")
    assert apply_reviewed_faculty_profiles(rows, today=ALL_REVIEWS_AS_OF) == len(rows)
    assert all(row["url"] == REVIEWS[row["id"]].profile_url for row in rows)
    retired = next(row for row in rows if row["id"] == BEISE)
    assert retired["metadata"]["is_active"] is False
    assert retired["metadata"]["faculty_title"] == "Professor Emerita"


def test_emeritus_profile_updates_generated_invitation_but_keeps_independent_source_text():
    row = _old("faculty-gatech-itm-21b8dd50")
    row["organization"] = "Georgia Institute of Technology"
    old = (f"Research opportunity with {row['metadata']['faculty_title']} Han Zhang in the {row['department']} "
           "at Georgia Institute of Technology. Contact the professor directly to inquire about "
           "undergraduate research positions in their lab.")
    row.update(description_clean=old, description_raw="A separately sourced research statement.",
               eligibility={"eligibility_text_raw": old})
    assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 1
    assert row["description_raw"] == "A separately sourced research statement."
    assert row["description_clean"] == row["eligibility"]["eligibility_text_raw"]
    assert "Professor Emeritus" in row["description_clean"] and "Contact" not in row["description_clean"]
    assert row["metadata"]["is_active"] is False

    updated = _old("faculty-gatech-itm-21b8dd50")
    updated["metadata"]["faculty_title"] = "Visiting Professor"
    before = deepcopy(updated)
    assert apply_reviewed_faculty_profiles([updated], today=AS_OF) == 0 and updated == before


def test_archived_appointment_keeps_research_from_the_legacy_invitation():
    row = _old("faculty-gatech-arch-196687bf")
    row["organization"] = "Georgia Institute of Technology"
    intro = ("Research opportunity with Associate Professor W. Jude LeBlanc in the School of Architecture "
             "at Georgia Institute of Technology.")
    invitation = " Contact the professor directly to inquire about undergraduate research positions in their lab."
    research = " Research areas: Furniture , Architecture , Urban Design"
    original_source = intro + " A different, independently sourced sentence." + invitation
    row.update(description_clean=intro + research + invitation, description_raw=original_source)
    assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 1
    assert row["description_clean"] == ("Georgia Institute of Technology lists W. Jude LeBlanc as "
                                        "Associate Professor Emeritus in School of Architecture." + research)
    assert row["description_raw"] == original_source
    assert row["metadata"]["is_active"] is False


def test_a_changed_ucsc_appointment_is_outside_the_review():
    row = _old(HERSHATTER)
    row["metadata"]["faculty_title"] = "Research Professor of History"
    before = deepcopy(row)
    assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 0
    assert row == before


def test_the_abbreviated_ucsc_emerita_title_is_retired_by_the_title_rule_not_this_review():
    # On 2026-12-04 the directory dropped "Research Professor and" from the
    # title, so the review above stopped matching and the row was listed again.
    row = _old(HERSHATTER)
    row["metadata"]["faculty_title"] = "Distinguished Professor of History Emer."
    assert apply_reviewed_faculty_profiles([row], today=ALL_REVIEWS_AS_OF) == 0
    assert row["metadata"]["is_active"] is True
    assert deactivate_retired_title_faculty([row], lambda school: school == "ucsc", today=date(2026, 12, 29)) == {
        "deactivated": 1, "by_school": {"ucsc": 1}, "held": {}}
    assert {k: row["metadata"][k] for k in ("is_active", "deactivation_reason", "deactivated_at")} == {
        "is_active": False, "deactivation_reason": "retired_title", "deactivated_at": "2026-12-29"}


def test_unrelated_archive_is_preserved():
    row = _old(BEISE)
    row["metadata"].update(is_active=False, deactivation_reason="duplicate_of")
    before = deepcopy(row)
    assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 0 and row == before


def _successful_profile_read(row, attempted="2026-11-25T12:03:00+00:00", **changes):
    row["metadata"]["contact_instruction_capture"] = {
        "version": 1, "status": "empty", "reason": None, "attempted_at": attempted,
        "source_url": row["url"], "record_source_url": row["url"], "requested_source_url": row["url"],
        "identity_name": row["pi_name"], **changes,
    }


def test_observed_math_roster_keeps_individual_profile_and_accepts_new_personal_site():
    oid = "faculty-umd-math-0f940cb3"
    row = _old(oid)
    _successful_profile_read(row, attempted="2026-11-26T13:00:00+00:00")
    assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 1
    assert row["url"] == REVIEWS[oid].profile_url
    row["url"] = row["source_url"] = "https://example.edu/new-faculty-profile"
    assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 0
    assert row["url"] == "https://example.edu/new-faculty-profile"


def test_restored_link_requires_a_newer_success_for_the_same_person_and_page():
    oid = "faculty-tamu-inta-c32e8252"
    for changes in ({"status": "failed"}, {"identity_name": "Another Person"},
                    {"source_url": "https://bush.tamu.edu/"}, {"requested_source_url": "https://bush.tamu.edu/"},
                    {"attempted": "2026-11-25T11:59:00+00:00"}):
        row = _old(oid)
        _successful_profile_read(row, **changes)
        assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 1
        assert row["url"] == REVIEWS[oid].profile_url
    restored = _old(oid)
    _successful_profile_read(restored)
    assert apply_reviewed_faculty_profiles([restored], today=AS_OF) == 0
    assert restored["url"] == REVIEWS[oid].previous_url


@pytest.mark.parametrize("restored_url", [False, True])
def test_reappearing_umd_roster_keeps_verified_retirement(restored_url):
    row = _old(BEISE)
    if restored_url:
        _successful_profile_read(row)
    else:
        row["url"] = REVIEWS[BEISE].profile_url
    url = row["url"]
    assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 1
    assert row["url"] == url
    assert row["metadata"]["is_active"] is False
    assert row["metadata"]["deactivation_reason"] == "retired_title"


def test_selection_review_date_and_independent_destinations_are_respected():
    row = _old(BEISE)
    row["application"]["application_url"] = "https://umd.edu/another-destination"
    row["source_url"] = "https://umd.edu/another-source"
    assert apply_reviewed_faculty_profiles([row], lambda school: school == "sbu", today=AS_OF) == 0
    assert apply_reviewed_faculty_profiles([row], today=date(2026, 11, 24)) == 0
    assert apply_reviewed_faculty_profiles([row], lambda school: school == "umd", today=AS_OF) == 1
    assert row["application"]["application_url"] == "https://umd.edu/another-destination"
    assert row["source_url"] == "https://umd.edu/another-source"


def test_serving_legacy_shards_applies_the_same_retirement_and_profile_evidence(monkeypatch):
    class ReviewDate(date):
        @classmethod
        def today(cls):
            return AS_OF
    monkeypatch.setattr("src.normalizers.reviewed_faculty_profiles.date", ReviewDate)
    retired = _sanitize_opportunity(_old(BEISE))
    assert retired["metadata"]["deactivation_reason"] == "retired_title"
    assert retired["metadata"]["is_active"] is False
    active = _sanitize_opportunity(_old("faculty-sbu-cs-890dcd54"))
    assert active["url"] == "https://alps-lab.github.io/"
    assert active["metadata"]["is_active"] is True
    assert active["metadata"]["last_seen_at"] == "2026-07-25"


def test_refresh_of_old_umd_directory_without_a_live_personal_page(tmp_path, monkeypatch):
    import json

    from bs4 import BeautifulSoup

    from src.collectors import faculty_graph, ucb_common
    from src.collectors.schools.umd_faculty import SCHOOL

    review = REVIEWS[BEISE]
    dept = next(dept for dept in SCHOOL["departments"] if dept["short"] == "PHYS")
    soup = BeautifulSoup(
        f'<div class="itemContainer"><h4 class="catItemTitle"><a href="{review.previous_url}">'
        'Beise, Elizabeth</a></h4><div class="catItemExtraFields">Title Professor E-mail</div></div>',
        "html.parser",
    )

    def fetch(url, **kwargs):
        assert url == dept["directory_url"]
        return soup

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    path = tmp_path / "opportunities.json"
    monkeypatch.setattr(ucb_common, "PROCESSED_FILE", path)
    old = _old(BEISE)
    apply_reviewed_faculty_profiles([old], today=AS_OF)
    path.write_text(json.dumps([old]))
    for _ in range(2):
        [incoming] = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [dept]}, deep=True)
        assert incoming["id"] == BEISE and incoming["metadata"]["verification_scope"] == "directory"
        assert incoming["url"] == review.previous_url and incoming["metadata"]["faculty_title"] == "Professor"
        faculty_graph.merge_into_processed([incoming])
        merged = json.loads(path.read_text())
        apply_reviewed_faculty_profiles(merged, lambda school: school == "umd", today=AS_OF)
        deactivate_retired_title_faculty(merged, today=AS_OF)
        assert merged[0]["metadata"]["is_active"] is False
        assert merged[0]["metadata"]["faculty_title"] == "Professor Emerita"
        assert merged[0]["url"] == review.profile_url
        path.write_text(json.dumps(merged))


@pytest.mark.parametrize(("raw", "expected"), [("Neuroscience", ""), ("Sensory systems", "Sensory systems")])
def test_texas_profile_labels_department_and_preserves_other_readings(raw, expected):
    oid = "faculty-utexas-neuro-ed6d4734"
    row = _old(oid)
    row["metadata"].update(research_areas_raw=raw, research_areas_verified_at="2026-08-06")
    row["keywords"] = ["Neuroscience"]
    assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 1
    assert row["url"] == "https://research.utexas.edu/profiles/harold-zakon"
    assert row["metadata"]["research_areas_raw"] == expected
    assert ("research_areas_verified_at" in row["metadata"]) == bool(expected)
    public = _sanitize_opportunity(deepcopy(row))
    assert ("Research areas:" in public["description_clean"]) == bool(expected)
    assert row["metadata"]["last_seen_at"] == "2026-07-25"
    assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 0


def test_vt_chemical_review_only_retires_the_same_unranked_appointment(monkeypatch):
    class ReviewDate(date):
        @classmethod
        def today(cls):
            return AS_OF

    monkeypatch.setattr("src.normalizers.reviewed_faculty_profiles.date", ReviewDate)
    for oid, (_, reason) in VT_APPOINTMENTS.items():
        old = _old(oid)
        served = _sanitize_opportunity(deepcopy(old))
        assert served["metadata"]["deactivation_reason"] == reason
        assert served["metadata"]["faculty_profile_review"]["source_url"] == old["url"]
        assert served["id"] == old["id"]
        assert served["metadata"]["last_seen_at"] == old["metadata"]["last_seen_at"]
        for field, new_value in (("pi_name", "Different Person"), ("url", "https://che.vt.edu/People/other.html")):
            changed = {**old, field: new_value}
            assert apply_reviewed_faculty_profiles([changed], today=AS_OF) == 0
        old["metadata"]["faculty_title"] = "Assistant Professor"
        assert apply_reviewed_faculty_profiles([old], today=AS_OF) == 0
        assert old["metadata"]["is_active"] is True


def test_vt_chemical_refresh_counts_reviewed_appointments_before_comparing_the_roster():
    rows = [_old(oid) for oid in VT_APPOINTMENTS]
    assert apply_reviewed_faculty_profiles(rows, today=AS_OF, classify_title=False) == 6
    assert deactivate_retired_title_faculty(rows, today=AS_OF)["by_school"] == {"vt": 4}
    assert deactivate_trainee_faculty(rows, today=AS_OF)["by_school"] == {"vt": 2}
    assert apply_reviewed_faculty_profiles(rows, today=AS_OF, classify_title=False) == 0


def test_an_unranked_refresh_preserves_a_review_until_the_source_reports_a_new_appointment():
    oid = "faculty-vt-che-2b84e643"
    archived = _old(oid)
    assert apply_reviewed_faculty_profiles([archived], today=AS_OF) == 1
    archived["metadata"]["deactivated_at"] = "2026-11-27"
    repeat = _old(oid)
    carry_forward_reviewed_appointment(archived, repeat)
    assert repeat["metadata"]["is_active"] is False
    assert repeat["metadata"]["deactivated_at"] == "2026-11-27"
    assert deactivate_trainee_faculty([repeat], today=date(2026, 12, 3))["deactivated"] == 0

    confirmed = _old(oid)
    confirmed["metadata"]["faculty_title"] = archived["metadata"]["faculty_title"]
    carry_forward_reviewed_appointment(archived, confirmed)
    assert confirmed["metadata"]["is_active"] is False
    assert confirmed["metadata"]["deactivated_at"] == "2026-11-27"

    promoted = _old(oid)
    promoted["metadata"].update(faculty_title="Assistant Professor", last_seen_at="2026-12-03")
    carry_forward_reviewed_appointment(repeat, promoted)
    assert promoted["metadata"]["is_active"] is True
    assert apply_reviewed_faculty_profiles([promoted], today=date(2026, 12, 3)) == 0
    later = _old(oid)
    carry_forward_reviewed_appointment(promoted, later)
    assert later["metadata"]["faculty_title"] == "Assistant Professor"
    assert later["metadata"]["is_active"] is True
    assert apply_reviewed_faculty_profiles([later], today=date(2026, 12, 10)) == 0

    for changed in ({"pi_name": "Another Person"}, {"url": "https://che.vt.edu/People/new"}):
        other = {**_old(oid), **changed}
        carry_forward_reviewed_appointment(archived, other)
        assert other["metadata"]["is_active"] is True


@pytest.mark.parametrize("oid", ["faculty-msu-mgi-6af109e0", "faculty-msu-bmb-350c8c60"])
def test_msu_chair_office_and_retirement_support_both_saved_link_versions(oid):
    review = REVIEWS[oid]
    for saved_url in (review.previous_url, review.profile_url):
        row = _old(oid)
        row["url"] = saved_url
        assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 1
        assert row["metadata"]["is_active"] is False
        assert row["url"] == review.profile_url

        reappointed = _old(oid)
        reappointed["url"] = saved_url
        reappointed["metadata"]["faculty_title"] = "Associate Professor"
        assert apply_reviewed_faculty_profiles([reappointed], today=AS_OF) == 0
        assert reappointed["metadata"]["is_active"] is True


def test_msu_retirement_notice_preserves_a_later_current_personal_appointment():
    oid = "faculty-msu-mgi-5ca9b09b"
    historic = _old(oid)
    original_sighting = historic["metadata"]["last_seen_at"]
    assert apply_reviewed_faculty_profiles([historic], today=AS_OF) == 1
    assert historic["metadata"]["last_seen_at"] == original_sighting
    assert historic["metadata"]["faculty_profile_review"]["source_url"] == REVIEWS[oid].roster_url
    assert historic["metadata"]["faculty_title"] == "Professor Emeritum"
    assert not historic["metadata"]["is_active"]
    assert apply_reviewed_faculty_profiles([historic], today=AS_OF) == 0

    returned = _old(oid)
    returned["url"] = "https://directory.natsci.msu.edu/directory/Profiles/Person/100054"
    returned["metadata"].update(faculty_title="Professor", last_seen_at="2026-12-01")
    assert apply_reviewed_faculty_profiles([returned], today=date(2026, 12, 1)) == 0
    assert returned["metadata"]["is_active"] is True


@pytest.mark.parametrize("oid", [
    "faculty-pitt-ling-b87b919a", "faculty-pitt-ling-84c5021c",
    "faculty-pitt-ling-e0bda033", "faculty-duke-nurs-36cb4f9e",
    "faculty-pitt-ling-14fc90c7", "faculty-pitt-ling-00bb851a",
])
def test_padded_saved_profile_and_unchanged_roster_are_reviewed_without_touching_later_appointments(oid):
    review = REVIEWS[oid]
    row = _old(oid)
    row["url"] = row["source_url"] = row["application"]["application_url"] = f"\n  {review.previous_url} "
    row["organization"] = "Duke University" if review.school == "duke" else "University of Pittsburgh"
    source_summary = (f"Faculty research profile for {review.previous_title} {review.name} in the "
                      f"{review.department} at {row['organization']}. Contact this faculty member "
                      "to ask whether undergraduate research opportunities are currently available.")
    row["eligibility"] = {"eligibility_text_raw": source_summary}
    row["description_raw"] = "Independently reported source text."
    row["description_clean"] = source_summary
    assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 1
    assert row["url"] == row["source_url"] == row["application"]["application_url"] == review.profile_url
    assert row["description_clean"] == row["eligibility"]["eligibility_text_raw"] == review.appointment_summary
    assert row["description_raw"] == "Independently reported source text."
    assert row["metadata"]["is_active"] == (oid not in ARCHIVED)
    assert not apply_reviewed_faculty_profiles([row], today=AS_OF)

    fresh = _old(oid)
    fresh["metadata"]["faculty_title"] = "Professor and Department Chair"
    fresh["url"] = fresh["source_url"] = "https://campus.example.edu/faculty/new-biography"
    original = deepcopy(fresh)
    assert not apply_reviewed_faculty_profiles([fresh], today=AS_OF)
    assert fresh == original


def test_pitt_reappointment_keeps_the_new_rank_and_current_profile_independently():
    oid = "faculty-pitt-ling-e0bda033"
    row = _old(oid)
    row["metadata"]["faculty_title"] = "Professor of Philosophy"
    assert apply_reviewed_faculty_profiles([row], today=AS_OF)
    assert row["url"] == row["source_url"] == REVIEWS[oid].profile_url
    assert row["metadata"]["faculty_title"] == "Professor of Philosophy"
    assert "previous_title" not in row["metadata"]["faculty_profile_review"]


@pytest.mark.parametrize("padded_receipt", [False, True])
def test_recovered_personal_page_is_publishable_from_a_padded_saved_row(padded_receipt):
    oid = "faculty-pitt-ling-e0bda033"
    row = _old(oid)
    if not padded_receipt:
        _successful_profile_read(row, attempted="2026-11-26T19:09:00+00:00")
    row["url"] = row["source_url"] = f"  {row['url']} "
    if padded_receipt:
        _successful_profile_read(row, attempted="2026-11-26T19:09:00+00:00")
    assert apply_reviewed_faculty_profiles([row], today=AS_OF)
    assert row["url"] == row["source_url"] == REVIEWS[oid].previous_url

def test_staff_appointment_requires_the_same_verified_person_role_source_and_date():
    oid = "faculty-msu-mgi-6af109e0"
    row = _old(oid)
    assert apply_reviewed_faculty_profiles([row], today=AS_OF) == 1
    assert reviewed_department_staff_role(row) == {
        "en": "Executive Assistant to the Chair and Communications Manager",
        "zh": "系主任行政助理兼传播事务经理",
    }
    for field, value in (("id", "faculty-msu-bmb-350c8c60"), ("pi_name", "Another person"),
                         ("url", "https://msu.edu"), ("source_type", "faculty_research"),
                         ("source_url", REVIEWS["faculty-msu-bmb-350c8c60"].profile_url)):
        assert reviewed_department_staff_role({**row, field: value}) is None
    for field, value in (("is_active", True), ("faculty_title", "Professor"), ("reference_only", False),
                         ("faculty_profile_review", {"source_url": "https://msu.edu"})):
        assert reviewed_department_staff_role({**row, "metadata": {**row["metadata"], field: value}}) is None


# The tests above build their rows and most expected values from REVIEWS, so a
# wrong table passes them. These pin what an entry does with invented entries
# and literal expectations.

INVENTED = "faculty-example-chem-0a1b2c3d"
OLD_PAGE = "https://chem.example.edu/faculty/ada-example"
NEW_PAGE = "https://chem.example.edu/people/ada-example"
EVIDENCE = "https://news.example.edu/2026/ada-example"


def _invented(monkeypatch, **entry):
    monkeypatch.setitem(REVIEWS, INVENTED, ProfileReview(
        "example", "Department of Chemistry", "Ada Example", OLD_PAGE, NEW_PAGE, EVIDENCE,
        datetime(2026, 11, 26, 19, 8, tzinfo=UTC), **entry))
    return {
        "id": INVENTED, "pi_name": "Ada Example", "department": "Department of Chemistry", "school": "example",
        "source_type": "faculty_research", "source": "example_faculty", "url": OLD_PAGE, "source_url": OLD_PAGE,
        "application": {"application_url": OLD_PAGE},
        "metadata": {"faculty_title": "Associate Professor", "last_verified": "2026-07-25",
                     "last_seen_at": "2026-07-25", "is_active": True},
    }


def test_an_invented_entry_moves_the_link_and_records_where_it_was_reviewed(monkeypatch):
    row = _invented(monkeypatch)
    assert apply_reviewed_faculty_profiles([row], today=date(2026, 11, 26)) == 1
    assert row["url"] == row["source_url"] == row["application"]["application_url"] == NEW_PAGE
    assert row["metadata"] == {
        "faculty_title": "Associate Professor", "last_verified": "2026-07-25", "last_seen_at": "2026-07-25",
        "is_active": True,
        "faculty_profile_review": {"previous_url": OLD_PAGE, "source_url": EVIDENCE, "reviewed_on": "2026-11-26"},
    }
    before = deepcopy(row)
    assert apply_reviewed_faculty_profiles([row], today=date(2026, 11, 27)) == 0 and row == before


def test_an_invented_entry_replaces_only_the_rank_it_reviewed(monkeypatch):
    row = _invented(monkeypatch, title="Professor of Chemistry and Physics", previous_title="Associate Professor")
    assert apply_reviewed_faculty_profiles([row], today=date(2026, 11, 26)) == 1
    assert row["url"] == NEW_PAGE and row["metadata"]["is_active"] is True
    assert row["metadata"]["faculty_title"] == "Professor of Chemistry and Physics"
    assert row["metadata"]["faculty_profile_review"] == {
        "previous_url": OLD_PAGE, "source_url": EVIDENCE, "reviewed_on": "2026-11-26",
        "previous_title": "Associate Professor",
    }

    # The roster has since reported another rank: neither it nor the link is ours to change.
    changed = _invented(monkeypatch, title="Professor of Chemistry and Physics", previous_title="Associate Professor")
    changed["metadata"]["faculty_title"] = "Distinguished Professor"
    before = deepcopy(changed)
    assert apply_reviewed_faculty_profiles([changed], today=date(2026, 11, 26)) == 0 and changed == before


def test_an_invented_retirement_archives_the_row_on_the_review_day(monkeypatch):
    row = _invented(monkeypatch, title="Professor Emerita", previous_title="Associate Professor")
    assert apply_reviewed_faculty_profiles([row], today=date(2026, 11, 30)) == 1
    assert row["metadata"]["faculty_title"] == "Professor Emerita"
    assert row["metadata"]["is_active"] is False
    assert row["metadata"]["deactivation_reason"] == "retired_title"
    assert row["metadata"]["deactivated_at"] == "2026-11-26"


@pytest.mark.parametrize(("key", "value"), [
    ("id", "faculty-example-chem-ffffffff"), ("pi_name", "Ben Sample"), ("school", "sample"),
    ("source", "manual"), ("source_type", "internship"), ("department", "Department of Physics"),
    ("url", "https://chem.example.edu/people/ben-sample"),
])
def test_an_invented_entry_leaves_any_other_person_unit_or_page_alone(monkeypatch, key, value):
    row = _invented(monkeypatch, title="Professor of Chemistry and Physics", previous_title="Associate Professor")
    row[key] = value
    before = deepcopy(row)
    assert apply_reviewed_faculty_profiles([row], today=date(2026, 11, 26)) == 0 and row == before


def test_an_invented_entry_waits_for_its_review_day(monkeypatch):
    row = _invented(monkeypatch, title="Professor of Chemistry and Physics", previous_title="Associate Professor")
    before = deepcopy(row)
    assert apply_reviewed_faculty_profiles([row], today=date(2026, 11, 25)) == 0 and row == before


def test_every_quoted_title_is_inside_the_page_words_its_entry_carries():
    # A quote that does not hold its title would quietly show the title as our entry.
    quoted = {oid: review for oid, review in REVIEWS.items() if review.title_quote}
    assert quoted
    for oid, review in quoted.items():
        assert review.title and review.title in review.title_quote.text, oid
        assert review.title_quote.source_url.startswith("https://"), oid


@pytest.fixture
def lti_profile(monkeypatch):
    class ReviewDate(date):
        @classmethod
        def today(cls):
            return ALL_REVIEWS_AS_OF

    monkeypatch.setattr("src.normalizers.reviewed_faculty_profiles.date", ReviewDate)
    return _lti_profile


def _lti_profile(**fields):
    from src.collectors import faculty_graph
    from src.collectors.schools.cmu_faculty import SCHOOL

    dept = next(d for d in SCHOOL["departments"] if d["short"] == "LTI")
    row = faculty_graph._normalize(SCHOOL, dept, {
        "name": "Alexander Hauptmann",
        "url": "https://lti.cs.cmu.edu/people/faculty/hauptmann-alexander.html",
        **fields,
    })
    assert row["id"] == "faculty-cmu-lti-91ee2cae"
    return row


def test_lti_memorial_skips_pi_before_the_refresh_retirement_pass(monkeypatch, lti_profile):
    from src.collectors import pi_enricher
    from src.normalizers.deactivate_stale_faculty import deactivate_deceased_faculty

    monkeypatch.setattr(pi_enricher, "_fetch_soup", lambda _: pytest.fail("old profile was scanned"))
    row = lti_profile()
    seen = row["metadata"]["last_seen_at"]
    assert pi_enricher.enrich_opportunities([row])["skipped_in_memoriam"] == 1
    assert apply_reviewed_faculty_profiles([row], today=date(2026, 12, 19)) == 0
    assert apply_reviewed_faculty_profiles([row], lambda school: school != "cmu", today=ALL_REVIEWS_AS_OF) == 0
    assert apply_reviewed_faculty_profiles([row], today=ALL_REVIEWS_AS_OF, classify_title=False) == 1
    assert deactivate_deceased_faculty([row], today=date(2026, 12, 25))["by_school"] == {"cmu": 1}
    meta = row["metadata"]
    assert meta["last_seen_at"] == seen
    assert meta["faculty_profile_review"] == {
        "previous_url": "https://lti.cs.cmu.edu/people/faculty/hauptmann-alexander.html",
        "source_url": "https://lti.cmu.edu/news-and-events/news/2026/2026-11-18-hauptmann-obituary",
        "reviewed_on": "2026-12-20",
        "previous_title": "",
    }
    assert meta["deactivation_reason"] == "listed_as_deceased"
    assert row["contact_email"] is None
    assert all("Contact this faculty member" not in text for text in
               (row["description_raw"], row["description_clean"], row["eligibility"]["eligibility_text_raw"]))
    before = deepcopy(row)
    assert apply_reviewed_faculty_profiles([row], today=ALL_REVIEWS_AS_OF) == 0 and row == before

    incoming = lti_profile(title="Research Professor", email="old@cs.cmu.edu")
    carry_forward_reviewed_appointment(row, incoming)
    assert incoming["metadata"]["is_active"] is False
    assert incoming["metadata"]["deactivated_at"] == "2026-12-25"
    assert incoming["contact_email"] is None
    assert "Contact this faculty member" not in incoming["description_clean"]


def test_lti_memorial_sanitizes_old_contacts_on_load_without_waiting_for_a_refresh(lti_profile):
    from backend.lib.contact_visibility import contact_email_status

    row = lti_profile(email="old@cs.cmu.edu")
    row["metadata"].update(email_source="page_scan", contact_verified_email=row["contact_email"])
    for _ in range(2):
        _sanitize_opportunity(row)
        assert row["metadata"]["is_active"] is False
        assert row["url"] == row["source_url"] == "https://lti.cs.cmu.edu/people/faculty/hauptmann-alexander.html"
        assert row["contact_email"] is None
        assert "email_source" not in row["metadata"] and "contact_verified_email" not in row["metadata"]
        assert contact_email_status(row, authenticated=True) == ("unavailable", "")
        assert row["application"]["application_url"] is None
        assert "Contact this faculty member" not in row["description_clean"]


@pytest.mark.parametrize("change", [
    {"id": "faculty-cmu-lti-00000000"}, {"school": "other"}, {"pi_name": "Another Person"},
    {"source": "manual"}, {"source_type": "internship"}, {"url": None},
])
def test_lti_memorial_requires_the_same_record_and_person(change, lti_profile):
    from src.normalizers.reviewed_faculty_profiles import reviewed_memorial

    other = {**lti_profile(), **change}
    before = deepcopy(other)
    assert not reviewed_memorial(other)
    assert not apply_reviewed_faculty_profiles([other], today=ALL_REVIEWS_AS_OF)
    assert other == before


@pytest.mark.parametrize("change", [
    {"department": "Another institute"}, {"url": "https://lti.cmu.edu/people/faculty/someone-else"},
    {"url": "https://www.example.edu/people/moved-profile", "source_url": "https://www.example.edu/people/moved-profile"},
])
def test_lti_memorial_follows_the_record_to_another_address_or_unit_name(change, lti_profile):
    """The id and the name are the person: a roster that lists them again at
    another address, or under a renamed unit, brings back no one to write to."""
    from src.normalizers.reviewed_faculty_profiles import reviewed_memorial

    stored = lti_profile()
    assert apply_reviewed_faculty_profiles([stored], today=ALL_REVIEWS_AS_OF) == 1
    assert stored["metadata"]["is_active"] is False
    incoming = {**lti_profile(title="Research Professor", email="old@cs.cmu.edu"), **change}
    assert incoming["metadata"]["is_active"] is not False and incoming["contact_email"]
    assert reviewed_memorial(incoming)
    carry_forward_reviewed_appointment(stored, incoming)
    stored.update(incoming)
    assert stored["metadata"]["is_active"] is False
    assert stored["metadata"]["deactivation_reason"] == "listed_as_deceased"
    assert stored["contact_email"] is None and stored["application"]["application_url"] is None
    assert "Contact this faculty member" not in stored["description_clean"]
    # A row that reaches the store active all the same is withdrawn by the next pass.
    fresh = {**lti_profile(title="Research Professor", email="old@cs.cmu.edu"), **change}
    assert apply_reviewed_faculty_profiles([fresh], today=ALL_REVIEWS_AS_OF) == 1
    assert fresh["metadata"]["is_active"] is False and fresh["contact_email"] is None


@pytest.mark.parametrize("oid", VANDERBILT_ARCHIVED)
def test_merged_vanderbilt_directories_archive_only_the_reviewed_appointment(oid):
    from backend.lib.contact_visibility import contact_email_status, verified_send_target
    from backend.lib.school_coverage import browse_opportunities
    from backend.routes.opportunities import _redact

    row = _old(oid)
    row.update(contact_email="sample.person@vanderbilt.edu", organization="Vanderbilt University",
               title=f"Research with {row['pi_name']}", eligibility={})
    row["application"]["contact_method"] = "email"
    assert verified_send_target(row)
    for updated in [dict(pi_name="Another Person"), dict(department="Department of English"),
                    dict(url="https://as.vanderbilt.edu/new-appointment/")]:
        candidate = {**deepcopy(row), **updated}
        before = deepcopy(candidate)
        assert apply_reviewed_faculty_profiles([candidate], today=ALL_REVIEWS_AS_OF) == 0
        assert candidate == before
    promoted = deepcopy(row)
    promoted["metadata"]["faculty_title"] = "Visiting Professor"
    assert apply_reviewed_faculty_profiles([promoted], today=ALL_REVIEWS_AS_OF) == 0
    assert promoted["metadata"]["is_active"]
    assert not apply_reviewed_faculty_profiles([row], lambda s: s != "vanderbilt", today=ALL_REVIEWS_AS_OF)
    assert not apply_reviewed_faculty_profiles([row], today=date(2026, 12, 21))
    saved = _sanitize_opportunity(row)
    assert not verified_send_target(saved)
    assert contact_email_status(saved, authenticated=True)[0] == "unavailable"
    assert not browse_opportunities([saved])
    detail = _redact(saved)
    assert detail["id"] == oid and detail["department"] == REVIEWS[oid].department
    assert detail["metadata"]["deactivation_reason"] == "retired_title"
    assert not detail["target_truth"]["actionable"]
    assert "Contact this faculty member" not in detail["description_clean"]
    assert detail["url"] == detail["source_url"] == REVIEWS[oid].profile_url
    assert detail["metadata"]["faculty_profile_review"]["source_url"].endswith("/people/faculty/")


def test_vanderbilt_primary_profile_moves_do_not_assert_a_new_email_read():
    from src.normalizers.vanderbilt_profiles import MERGED_DIRECTORY_PROFILES

    assert len(MERGED_DIRECTORY_PROFILES) == 24
    for oid, profile in MERGED_DIRECTORY_PROFILES.items():
        row = _old(oid)
        row["contact_email"] = None
        assert apply_reviewed_faculty_profiles([row], today=ALL_REVIEWS_AS_OF) == 1
        assert row["url"] == row["source_url"] == row["application"]["application_url"] == profile.url
        assert row["metadata"]["is_active"] and row["department"] == profile.department
        assert row["contact_email"] is None and "contact_verified_at" not in row["metadata"]
        assert row["metadata"]["last_verified"] == "2026-07-25"
        assert not apply_reviewed_faculty_profiles([row], today=ALL_REVIEWS_AS_OF)


def test_mit_literature_moves_keep_names_dates_and_null_application_links():
    entries = {oid: review for oid, review in REVIEWS.items() if oid.startswith("faculty-mit-lit-")}
    assert len(entries) == 18
    for oid, review in entries.items():
        row = _old(oid)
        row["application"]["application_url"] = None
        assert apply_reviewed_faculty_profiles([row], today=ALL_REVIEWS_AS_OF) == 1
        assert row["url"] == row["source_url"] == review.profile_url
        assert row["application"]["application_url"] is None
        assert row["metadata"]["last_verified"] == "2026-07-25"
        assert row["pi_name"] == review.name
    assert entries["faculty-mit-lit-1243ae30"].profile_url == "https://lit.mit.edu/people/joaquin-terrones/"
    assert entries["faculty-mit-lit-138296cd"].profile_url == "https://lit.mit.edu/people/mary-c-fuller/"


def test_mit_old_biography_without_email_stays_readable_and_new_evidence_wins():
    from backend.lib.contact_visibility import verified_send_target

    old = "https://lit.mit.edu/jsylvester/"
    row = {
        "id": "faculty-mit-lit-c9804bdd", "school": "mit", "source": "mit_faculty",
        "source_type": "faculty_research", "pi_name": "Janet Sylvester", "department": "Literature Section",
        "url": old, "source_url": old, "contact_email": "sample.person@mit.edu",
        "metadata": {"email_source": "page_scan", "is_active": True, "faculty_title": "Lecturer"},
        "application": {"application_url": None, "contact_method": "email"},
    }
    assert verified_send_target(row)
    for edits in ({"url": "https://lit.mit.edu/people/new-profile/"}, {"id": "another"},
                  {"pi_name": "New Person"}, {"source_url": "https://lit.mit.edu/other/"},
                  {"metadata": {**row["metadata"], "email_source": "bound_directory_card"}},
                  {"metadata": {**row["metadata"], "manually_reviewed": True}}):
        candidate = {**deepcopy(row), **edits}
        before = deepcopy(candidate)
        assert apply_reviewed_faculty_profiles([candidate], today=ALL_REVIEWS_AS_OF) == 0
        assert candidate == before
    assert not apply_reviewed_faculty_profiles([row], lambda s: s != "mit", today=ALL_REVIEWS_AS_OF)
    assert not apply_reviewed_faculty_profiles([row], today=date(2026, 12, 21))
    assert apply_reviewed_faculty_profiles([row], today=ALL_REVIEWS_AS_OF) == 1
    assert row["url"] == old and row["metadata"]["is_active"]
    assert row["metadata"]["faculty_title"] == "Lecturer" and "deactivation_reason" not in row["metadata"]
    assert row["contact_email"] is None and not verified_send_target(row)
    assert row["application"]["contact_method"] == "website"
    assert apply_reviewed_faculty_profiles([row], today=ALL_REVIEWS_AS_OF) == 0
