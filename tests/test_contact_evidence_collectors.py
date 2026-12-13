"""Atomic producer, carry/clear, and weak-merge contact evidence tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from bs4 import BeautifulSoup

from backend.lib.contact_visibility import (
    CONTACT_EVIDENCE_FIELDS,
    build_identity_bound_contact_evidence,
    verified_send_target,
)
from src.collectors.faculty_graph import _merge_faculty_fields
from src.collectors.ucb_common import (
    _mark_fetched_soup_observation,
    clear_contact_claim,
    fetch_soup,
    normalize_faculty,
    stamp_bound_directory_contact,
    stamp_bound_profile_contact,
    unique_bound_container_contact,
)
from src.collectors.uiuc_faculty import _carry_forward_enrichment

NOW = datetime.now(UTC).replace(microsecond=0)
CONFIG = {
    "short": "TEST",
    "name": "Test Department",
    "source": "ucb_test_faculty",
    "majors": ["Computer Science"],
    "keywords": ["computer science"],
}
LISTING_URL = "https://directory.berkeley.edu/faculty"
PROFILE_URL = "https://statistics.berkeley.edu/people/ada-lovelace"
PROFILE_CONTRACT = {
    "container_selector": "article.node--type-faculty",
    "identity_selector": "h1.page--title",
    "contact_selector": "div.field--name-field-email",
    "nested_person_selector": (
        "article.node--type-faculty, .related-person, aside"
    ),
}


def _marked_soup(
    *,
    requested_url: str = LISTING_URL,
    final_url: str = LISTING_URL,
    observed_at: datetime | str = NOW,
) -> BeautifulSoup:
    return _mark_fetched_soup_observation(
        BeautifulSoup("<div class='faculty'></div>", "html.parser"),
        requested_url=requested_url,
        final_url=final_url,
        observed_at=observed_at,
    )


def _no_bound_evidence(metadata: dict) -> bool:
    """True when nothing PROVING a binding remains. The clear tombstone
    (identity_bound: False — "reviewed, not bound") is allowed; any other
    evidence field, or identity_bound True, is residue."""
    residue = {k for k in CONTACT_EVIDENCE_FIELDS if k in metadata}
    if metadata.get("identity_bound") is False:
        residue.discard("identity_bound")
    return not residue


def _bound_record(
    *,
    email: str = "ada@berkeley.edu",
    observed_at: datetime = NOW,
) -> dict:
    evidence = build_identity_bound_contact_evidence(
        email=email,
        email_source="bound_directory_card",
        contact_source_url=LISTING_URL,
        contact_verified_at=observed_at,
    )
    assert evidence is not None
    return {
        "id": "faculty-ada",
        "source": "ucb_test_faculty",
        "organization": "University of California, Berkeley",
        "pi_name": "Ada Lovelace",
        "url": PROFILE_URL,
        "department": "Test Department",
        "keywords": ["computing"],
        "contact_email": email.casefold(),
        "metadata": {"other": "kept", **evidence},
    }


def _marked_profile_soup(
    html: str,
    *,
    requested_url: str = PROFILE_URL,
    final_url: str = PROFILE_URL,
    observed_at: datetime | str = NOW,
) -> BeautifulSoup:
    return _mark_fetched_soup_observation(
        BeautifulSoup(html, "html.parser"),
        requested_url=requested_url,
        final_url=final_url,
        observed_at=observed_at,
    )


def test_evidence_builder_returns_one_canonical_five_field_bundle():
    evidence = build_identity_bound_contact_evidence(
        email=" ADA@BERKELEY.EDU ",
        email_source="bound_directory_card",
        contact_source_url=LISTING_URL,
        contact_verified_at=NOW,
    )
    assert evidence == {
        "identity_bound": True,
        "email_source": "bound_directory_card",
        "contact_verified_email": "ada@berkeley.edu",
        "contact_source_url": LISTING_URL,
        "contact_verified_at": NOW.isoformat(),
    }


@pytest.mark.parametrize(
    "url",
    [
        "http://directory.berkeley.edu/faculty",
        "https://localhost/faculty",
        "https://faculty.local/person",
        "https://127.0.0.1/person",
        "https://127.1/person",
        "https://0177.0.0.1/person",
        "https://10.0.0.4/person",
        "https://8.8.8.8/person",
        "https://%31%32%37.0.0.1/person",
        "https://１２７.０.０.１/person",
        "https://ada@directory.berkeley.edu/person",
    ],
)
def test_evidence_builder_rejects_weak_or_nonpublic_source_urls(url):
    assert build_identity_bound_contact_evidence(
        email="ada@berkeley.edu",
        email_source="bound_directory_card",
        contact_source_url=url,
        contact_verified_at=NOW,
    ) is None


def test_evidence_builder_rejects_noncanonical_source_and_bad_observation_time():
    assert build_identity_bound_contact_evidence(
        email="ada@berkeley.edu",
        email_source="BOUND_DIRECTORY_CARD",
        contact_source_url=LISTING_URL,
        contact_verified_at=NOW,
    ) is None
    assert build_identity_bound_contact_evidence(
        email="ada@berkeley.edu",
        email_source="bound_directory_card",
        contact_source_url=LISTING_URL,
        contact_verified_at=NOW.replace(tzinfo=None),
    ) is None
    assert build_identity_bound_contact_evidence(
        email="ada@berkeley.edu",
        email_source="bound_directory_card",
        contact_source_url=LISTING_URL,
        contact_verified_at=datetime.now(UTC) + timedelta(minutes=6),
    ) is None


def test_stamp_requires_exact_fetch_and_cites_same_host_final_response():
    final_url = "https://directory.berkeley.edu/faculty/"
    person = {"name": "Ada Lovelace", "url": "https://example.edu/ada"}
    assert stamp_bound_directory_contact(
        person,
        "Ada@berkeley.edu",
        CONFIG,
        source_soup=_marked_soup(final_url=final_url),
        requested_url=LISTING_URL,
    )
    opp = normalize_faculty(person, CONFIG)
    assert opp is not None
    assert verified_send_target(opp) == "ada@berkeley.edu"
    assert opp["metadata"]["contact_source_url"] == final_url


def test_stamp_rejects_navigation_label_as_person_identity():
    person = {"name": "Contact Us"}
    assert not stamp_bound_directory_contact(
        person,
        "helper.person@berkeley.edu",
        CONFIG,
        source_soup=_marked_soup(),
        requested_url=LISTING_URL,
    )
    assert "_contact_claim" not in person


@pytest.mark.parametrize(
    ("soup", "email"),
    [
        (BeautifulSoup("<div></div>", "html.parser"), "ada@berkeley.edu"),
        (
            _marked_soup(final_url="https://other.berkeley.edu/faculty"),
            "ada@berkeley.edu",
        ),
        (_marked_soup(), "office@berkeley.edu"),
        (_marked_soup(), "webmanager@berkeley.edu"),
        (_marked_soup(), "researchadmin@berkeley.edu"),
        (_marked_soup(), "mcbchair@berkeley.edu"),
        (_marked_soup(), "communications@berkeley.edu"),
        (_marked_soup(), "graduate@berkeley.edu"),
        (_marked_soup(), "mcbinfo@berkeley.edu"),
        (_marked_soup(), "facultycontact@berkeley.edu"),
        (_marked_soup(), "gradadvising@berkeley.edu"),
        (_marked_soup(), "departmentstaff@berkeley.edu"),
        (_marked_soup(), "mcbhr@berkeley.edu"),
        (
            _marked_soup(),
            ["ada@berkeley.edu", "grace@berkeley.edu"],
        ),
    ],
)
def test_stamp_fails_closed_without_fetch_scope_or_personal_same_host_email(
    soup, email,
):
    person = {"name": "Ada Lovelace"}
    assert not stamp_bound_directory_contact(
        person,
        email,
        CONFIG,
        source_soup=soup,
        requested_url=LISTING_URL,
    )
    assert "_contact_claim" not in person


def test_naive_fixture_time_cannot_be_promoted_by_marker():
    person = {"name": "Ada Lovelace"}
    assert not stamp_bound_directory_contact(
        person,
        "ada@berkeley.edu",
        CONFIG,
        source_soup=_marked_soup(observed_at=NOW.replace(tzinfo=None)),
        requested_url=LISTING_URL,
    )
    assert "_contact_claim" not in person


def test_empty_fixture_time_cannot_be_promoted_by_marker():
    person = {"name": "Ada Lovelace"}
    assert not stamp_bound_directory_contact(
        person,
        "ada@berkeley.edu",
        CONFIG,
        source_soup=_marked_soup(observed_at=""),
        requested_url=LISTING_URL,
    )
    assert "_contact_claim" not in person


def test_builder_cannot_invent_a_missing_fetch_timestamp():
    assert build_identity_bound_contact_evidence(
        email="ada@berkeley.edu",
        email_source="bound_directory_card",
        contact_source_url=LISTING_URL,
    ) is None


@pytest.mark.parametrize(
    "html",
    [
        (
            "<div class='card'>ada@berkeley.edu "
            "<a href='mailto:grace@berkeley.edu'>ada@berkeley.edu</a></div>"
        ),
        (
            "<div class='card'>"
            "<a href='mailto:ada@berkeley.edu?cc=grace@berkeley.edu'>"
            "ada@berkeley.edu</a></div>"
        ),
        (
            "<div class='card'>"
            "<a href=' MAILTO:grace@berkeley.edu'>ada@berkeley.edu</a></div>"
        ),
        (
            "<div class='card'>ada@berkeley.edu grace@berkeley.edu</div>"
        ),
        (
            "<div class='card'>Ada"
            "<div class='card'>grace@berkeley.edu</div></div>"
        ),
    ],
)
def test_container_contact_fails_on_href_text_recipient_or_nesting_ambiguity(
    html,
):
    container = BeautifulSoup(html, "html.parser").select_one("div.card")
    assert unique_bound_container_contact(
        container,
        CONFIG,
        nested_record_selector="div.card",
    ) is None


def test_fetch_final_url_flows_into_normalized_contact_evidence(monkeypatch):
    requested_url = "https://directory.berkeley.edu/faculty"
    final_url = "https://directory.berkeley.edu/faculty/"

    class FakeResponse:
        content = (
            b"<div class='card'><a href='mailto:ada@berkeley.edu'>"
            b"ada@berkeley.edu</a></div>"
        )
        url = final_url

        @staticmethod
        def raise_for_status():
            return None

    class FakeSession:
        def __init__(self):
            self.headers = {}
            self.verify = True

        @staticmethod
        def get(_url, timeout=None):
            return FakeResponse()

    monkeypatch.setattr(
        "src.collectors.ucb_common.requests.Session",
        FakeSession,
    )
    soup = fetch_soup(requested_url, max_retries=1)
    assert soup is not None
    container = soup.select_one("div.card")
    email = unique_bound_container_contact(
        container,
        CONFIG,
        nested_record_selector="div.card",
    )
    person = {"name": "Ada Lovelace", "url": "https://example.edu/ada"}
    assert stamp_bound_directory_contact(
        person,
        email,
        CONFIG,
        source_soup=soup,
        requested_url=requested_url,
    )
    opp = normalize_faculty(person, CONFIG)
    assert opp["metadata"]["contact_source_url"] == final_url


def test_profile_stamp_requires_one_strong_identity_and_one_contact_container():
    final_url = f"{PROFILE_URL}/"
    soup = _marked_profile_soup(
        """
        <article class="node--type-faculty">
          <h1 class="page--title">Ada Lovelace</h1>
          <div class="field--name-field-email">
            <a href="mailto:ada@berkeley.edu">ada@berkeley.edu</a>
          </div>
        </article>
        """,
        final_url=final_url,
    )
    person = {"name": "Ada Lovelace", "url": PROFILE_URL}
    assert stamp_bound_profile_contact(
        person,
        CONFIG,
        source_soup=soup,
        requested_url=PROFILE_URL,
        **PROFILE_CONTRACT,
    )
    opp = normalize_faculty(person, CONFIG)
    assert opp is not None
    assert verified_send_target(opp) == "ada@berkeley.edu"
    assert opp["metadata"]["contact_source_url"] == final_url
    assert opp["metadata"]["contact_verified_at"] == NOW.isoformat()


@pytest.mark.parametrize(
    "html",
    [
        # A weak browser title or body mention cannot override another person's
        # strong name node.
        """
        <title>Ada Lovelace | Faculty</title>
        <article class="node--type-faculty">
          <h1 class="page--title">Grace Hopper</h1>
          <p>Ada Lovelace collaborated with this group.</p>
          <div class="field--name-field-email">grace@berkeley.edu</div>
        </article>
        """,
        # Middle initials are identity-bearing: John A is not John B.
        """
        <article class="node--type-faculty">
          <h1 class="page--title">Ada B. Lovelace</h1>
          <div class="field--name-field-email">ada@berkeley.edu</div>
        </article>
        """,
        # The address is outside the reviewed person container.
        """
        <article class="node--type-faculty">
          <h1 class="page--title">Ada Lovelace</h1>
        </article>
        <footer><div class="field--name-field-email">ada@berkeley.edu</div></footer>
        """,
        # Two disjoint person containers are ambiguous even if only one matches.
        """
        <article class="node--type-faculty">
          <h1 class="page--title">Ada Lovelace</h1>
          <div class="field--name-field-email">ada@berkeley.edu</div>
        </article>
        <article class="node--type-faculty">
          <h1 class="page--title">Grace Hopper</h1>
          <div class="field--name-field-email">grace@berkeley.edu</div>
        </article>
        """,
        # Visible and mailto recipients disagree.
        """
        <article class="node--type-faculty">
          <h1 class="page--title">Ada Lovelace</h1>
          <div class="field--name-field-email">
            <a href="mailto:grace@berkeley.edu">ada@berkeley.edu</a>
          </div>
        </article>
        """,
        # More than one address is not resolved by choosing the first.
        """
        <article class="node--type-faculty">
          <h1 class="page--title">Ada Lovelace</h1>
          <div class="field--name-field-email">
            ada@berkeley.edu assistant@berkeley.edu
          </div>
        </article>
        """,
        # Role/unit mailboxes never become a professor send target.
        """
        <article class="node--type-faculty">
          <h1 class="page--title">Ada Lovelace</h1>
          <div class="field--name-field-email">smithlab@berkeley.edu</div>
        </article>
        """,
        # Nested person identity under the reviewed container is ambiguous.
        """
        <article class="node--type-faculty">
          <h1 class="page--title">Ada Lovelace</h1>
          <div class="related-person">
            <h1 class="page--title">Grace Hopper</h1>
            <div class="field--name-field-email">grace@berkeley.edu</div>
          </div>
        </article>
        """,
        # A related person can use a different template and heading level. The
        # reviewed nested-person contract must still reject their contact.
        """
        <article class="node--type-faculty">
          <h1 class="page--title">Ada Lovelace</h1>
          <aside>
            <h2>Grace Hopper</h2>
            <div class="field--name-field-email">grace@berkeley.edu</div>
          </aside>
        </article>
        """,
        # Arbitrary future wrapper names cannot evade the exact owner scope.
        """
        <article class="node--type-faculty">
          <h1 class="page--title">Ada Lovelace</h1>
          <section class="person-card">
            <h2>Grace Hopper</h2>
            <div class="field--name-field-email">grace@berkeley.edu</div>
          </section>
        </article>
        """,
    ],
)
def test_profile_stamp_fails_closed_on_identity_or_contact_ambiguity(html):
    person = {"name": "Ada Lovelace", "url": PROFILE_URL}
    assert not stamp_bound_profile_contact(
        person,
        CONFIG,
        source_soup=_marked_profile_soup(html),
        requested_url=PROFILE_URL,
        **PROFILE_CONTRACT,
    )
    assert "_contact_claim" not in person


@pytest.mark.parametrize(
    ("expected_name", "observed_name"),
    [
        ("Ada Ma", "Ada"),
        ("Ma Li", "Li"),
        ("Ada Lovelace", "Ada Lovelace, PhD"),
        ("王 Ada", "李 Ada"),
    ],
)
def test_profile_stamp_never_drops_name_or_degree_looking_identity_tokens(
    expected_name,
    observed_name,
):
    soup = _marked_profile_soup(
        f"""
        <article class="node--type-faculty">
          <h1 class="page--title">{observed_name}</h1>
          <div class="field--name-field-email">ada@berkeley.edu</div>
        </article>
        """
    )
    person = {"name": expected_name, "url": PROFILE_URL}
    assert not stamp_bound_profile_contact(
        person,
        CONFIG,
        source_soup=soup,
        requested_url=PROFILE_URL,
        **PROFILE_CONTRACT,
    )
    assert "_contact_claim" not in person


@pytest.mark.parametrize(
    ("soup", "requested_url", "person_url"),
    [
        (
            BeautifulSoup(
                """
                <article class="node--type-faculty">
                  <h1 class="page--title">Ada Lovelace</h1>
                  <div class="field--name-field-email">ada@berkeley.edu</div>
                </article>
                """,
                "html.parser",
            ),
            PROFILE_URL,
            PROFILE_URL,
        ),
        (
            _marked_profile_soup(
                """
                <article class="node--type-faculty">
                  <h1 class="page--title">Ada Lovelace</h1>
                  <div class="field--name-field-email">ada@berkeley.edu</div>
                </article>
                """,
                final_url="https://statistics.berkeley.edu/people/grace",
            ),
            PROFILE_URL,
            PROFILE_URL,
        ),
        (
            _marked_profile_soup(
                """
                <article class="node--type-faculty">
                  <h1 class="page--title">Ada Lovelace</h1>
                  <div class="field--name-field-email">ada@berkeley.edu</div>
                </article>
                """,
                final_url="https://profiles.berkeley.edu/people/ada-lovelace",
            ),
            PROFILE_URL,
            PROFILE_URL,
        ),
        (
            _marked_profile_soup(
                """
                <article class="node--type-faculty">
                  <h1 class="page--title">Ada Lovelace</h1>
                  <div class="field--name-field-email">ada@berkeley.edu</div>
                </article>
                """,
            ),
            PROFILE_URL,
            "https://statistics.berkeley.edu/people/grace",
        ),
        (
            _marked_profile_soup(
                """
                <article class="node--type-faculty">
                  <h1 class="page--title">Ada Lovelace</h1>
                  <div class="field--name-field-email">ada@berkeley.edu</div>
                </article>
                """,
                requested_url=(
                    "https://statistics.berkeley.edu/people/grace"
                ),
            ),
            PROFILE_URL,
            PROFILE_URL,
        ),
    ],
)
def test_profile_stamp_requires_exact_fetch_scoped_profile_url(
    soup,
    requested_url,
    person_url,
):
    person = {"name": "Ada Lovelace", "url": person_url}
    assert not stamp_bound_profile_contact(
        person,
        CONFIG,
        source_soup=soup,
        requested_url=requested_url,
        **PROFILE_CONTRACT,
    )
    assert "_contact_claim" not in person


def test_clear_removes_whole_evidence_bundle_and_preserves_other_metadata():
    record = _bound_record()
    clear_contact_claim(record)
    assert record["contact_email"] is None
    assert record["metadata"] == {"other": "kept", "identity_bound": False}


def test_stable_id_carry_moves_complete_bundle_without_refreshing_timestamp():
    existing = _bound_record()
    incoming = {
        "id": "faculty-ada",
        "source": "ucb_test_faculty",
        "organization": "University of California, Berkeley",
        "pi_name": "Ada Lovelace",
        "url": PROFILE_URL,
        "department": "Test Department",
        "keywords": [],
        "metadata": {"incoming": True},
    }
    original_timestamp = existing["metadata"]["contact_verified_at"]
    _carry_forward_enrichment(existing, incoming)
    assert verified_send_target(incoming) == "ada@berkeley.edu"
    assert incoming["metadata"]["contact_verified_at"] == original_timestamp
    assert incoming["metadata"]["incoming"] is True


def _archived_duplicate_read_again(*, observed_at=NOW, **card):
    """A stored row archived as the duplicate of a live one, and the card its
    department lists the person on this week, after the carry."""
    existing = _bound_record(observed_at=observed_at)
    existing["metadata"].update({"is_active": False, "deactivation_reason": "duplicate_of_live_record",
                                 "duplicate_of": "faculty-ada-kept"})
    incoming = {"id": "faculty-ada", "source": "ucb_test_faculty",
                "organization": "University of California, Berkeley", "pi_name": "Ada Lovelace",
                "url": PROFILE_URL, "department": "Test Department", "keywords": [], "metadata": {}, **card}
    stored = {**existing, "metadata": dict(existing["metadata"])}
    _carry_forward_enrichment(existing, incoming)
    assert existing == stored
    return incoming


@pytest.mark.parametrize("age_days", [0, 13, 61])
@pytest.mark.parametrize("card", [{}, {"contact_email": "Ada@Berkeley.edu"}])
def test_an_archived_duplicate_passes_on_its_address_and_neither_proof_nor_verdict(age_days, card):
    """The row is read again whenever its department lists the person, and
    its address is what the merge knows the person by. Its proof was judged
    as a send target, which no archived row is, and the address came back
    beside a tombstone no review had earned (2026-12-09). The person's proof
    is the kept row's; in date or run out, this one's is not carried, whether
    the card gives no address or the same one."""
    incoming = _archived_duplicate_read_again(observed_at=NOW - timedelta(days=age_days), **card)
    assert incoming["contact_email"].casefold() == "ada@berkeley.edu"
    assert not CONTACT_EVIDENCE_FIELDS & set(incoming["metadata"])


@pytest.mark.parametrize("age_days, bound", [(0, True), (61, False)])
def test_a_live_row_that_still_names_a_duplicate_reason_is_judged_as_a_live_row(age_days, bound):
    """Archived is inactive and that reason together. A row brought back
    active holds its own proof again, whatever stamp was left on it, and
    proof of its own that ran out is rejected as any live row's is."""
    existing = _bound_record(observed_at=NOW - timedelta(days=age_days))
    existing["metadata"].update({"is_active": True, "deactivation_reason": "duplicate_of_live_record"})
    incoming = {"id": "faculty-ada", "source": "ucb_test_faculty",
                "organization": "University of California, Berkeley", "pi_name": "Ada Lovelace",
                "url": PROFILE_URL, "department": "Test Department", "keywords": [], "metadata": {}}
    _carry_forward_enrichment(existing, incoming)
    assert incoming["metadata"].get("identity_bound") is bound
    assert verified_send_target(incoming) == ("ada@berkeley.edu" if bound else "")


def test_a_new_address_on_an_archived_duplicates_card_is_no_rejection_of_the_old_one():
    incoming = _archived_duplicate_read_again(contact_email="ada.lovelace@berkeley.edu")
    assert incoming["contact_email"] == "ada.lovelace@berkeley.edu"
    assert not CONTACT_EVIDENCE_FIELDS & set(incoming["metadata"])


def test_a_claim_read_on_an_archived_duplicates_card_this_run_is_its_own():
    fresh = _bound_record(observed_at=NOW)
    incoming = _archived_duplicate_read_again(
        observed_at=NOW - timedelta(days=30), contact_email=fresh["contact_email"],
        metadata=dict(fresh["metadata"]))
    assert incoming["metadata"]["contact_verified_at"] == fresh["metadata"]["contact_verified_at"]
    assert verified_send_target(incoming) == "ada@berkeley.edu"


def test_a_row_its_roster_stopped_listing_keeps_its_proof_when_it_is_listed_again():
    """Retired for being absent is not a rejection, and there is no other row
    of the person to hold the proof. ``verified_send_target`` refuses every
    deactivated row, so the stored claim would read as failed."""
    existing = _bound_record()
    existing["metadata"].update({"is_active": False, "deactivation_reason": "absent_from_directory_rescrape"})
    incoming = {
        "id": "faculty-ada",
        "source": "ucb_test_faculty",
        "organization": "University of California, Berkeley",
        "pi_name": "Ada Lovelace",
        "url": PROFILE_URL,
        "department": "Test Department",
        "keywords": [],
        "metadata": {},
    }
    original_timestamp = existing["metadata"]["contact_verified_at"]
    _carry_forward_enrichment(existing, incoming)
    assert incoming["contact_email"] == "ada@berkeley.edu"
    assert incoming["metadata"].get("identity_bound") is True
    assert incoming["metadata"]["contact_verified_at"] == original_timestamp
    assert verified_send_target(incoming) == "ada@berkeley.edu"
    assert existing["metadata"]["is_active"] is False


def test_an_archived_row_whose_proof_ran_out_is_judged_like_a_live_one():
    """Only the liveness bar is set aside. An archived row's proof still has
    to be complete and in date to be carried."""
    existing = _bound_record(observed_at=NOW - timedelta(days=61))
    existing["metadata"].update({"is_active": False, "deactivation_reason": "absent_from_directory_rescrape"})
    incoming = {"id": "faculty-ada", "source": "ucb_test_faculty",
                "organization": "University of California, Berkeley", "pi_name": "Ada Lovelace",
                "url": PROFILE_URL, "department": "Test Department", "keywords": [], "metadata": {}}
    _carry_forward_enrichment(existing, incoming)
    assert _no_bound_evidence(incoming["metadata"])


@pytest.mark.parametrize("reason", ["profile_identity_mismatch", "profile_page_gone", "listed_as_emeritus", None])
def test_a_row_deactivated_by_a_finding_does_not_pass_its_proof_on(reason):
    """A name that did not match, a profile taken down, a title: the row was
    deactivated for what was found, and its proof is not carried as if live."""
    existing = _bound_record()
    existing["metadata"].update({"is_active": False, "deactivation_reason": reason})
    incoming = {"id": "faculty-ada", "source": "ucb_test_faculty",
                "organization": "University of California, Berkeley", "pi_name": "Ada Lovelace",
                "url": PROFILE_URL, "department": "Test Department", "keywords": [], "metadata": {}}
    _carry_forward_enrichment(existing, incoming)
    assert _no_bound_evidence(incoming["metadata"])
    assert verified_send_target(incoming) == ""


def test_the_reason_a_roster_absence_writes_is_one_the_carry_treats_as_archived():
    """The reason is spelled where the row is retired and again where the
    carry reads it. Renamed in one place, the carry would fall back to judging
    the row as a send target without a test saying so."""
    from src.collectors import uiuc_faculty
    from src.normalizers import deactivate_stale_faculty

    row: dict = {}
    deactivate_stale_faculty._retire(row, NOW.date())
    assert row["metadata"]["deactivation_reason"] in uiuc_faculty._ARCHIVED_REASONS
    # A duplicate is told by the stamp the collapse writes, and carries no proof on.
    from src.collectors.faculty_graph import settle_dropped_rows

    duplicate, kept = {"id": "dup", "metadata": {}}, {"id": "kept", "metadata": {}}
    settle_dropped_rows({id(duplicate): (duplicate, kept, "testu")}, frozenset({"dup"}), NOW.date())
    assert uiuc_faculty._archived_duplicate(duplicate)
    assert duplicate["metadata"]["deactivation_reason"] not in uiuc_faculty._ARCHIVED_REASONS


def test_new_same_email_observation_wins_over_older_carried_claim():
    existing = _bound_record(observed_at=NOW - timedelta(days=5))
    incoming = _bound_record(observed_at=NOW)
    incoming["metadata"]["incoming"] = True
    _carry_forward_enrichment(existing, incoming)
    assert incoming["metadata"]["contact_verified_at"] == NOW.isoformat()
    assert verified_send_target(incoming) == "ada@berkeley.edu"


def test_directory_bound_carry_requires_stable_profile_identity():
    existing = _bound_record()
    incoming = {
        "id": "faculty-ada",
        "source": "ucb_test_faculty",
        "organization": "University of California, Berkeley",
        "pi_name": "Ada Lovelace",
        "url": "https://statistics.berkeley.edu/people/grace",
        "keywords": [],
        "metadata": {},
    }
    _carry_forward_enrichment(existing, incoming)
    assert incoming["contact_email"] == "ada@berkeley.edu"
    assert _no_bound_evidence(incoming["metadata"])
    assert verified_send_target(incoming) == ""

    application_only = {
        "id": "faculty-ada",
        "source": "ucb_test_faculty",
        "organization": "University of California, Berkeley",
        "pi_name": "Ada Lovelace",
        "application": {"application_url": LISTING_URL},
        "keywords": [],
        "metadata": {},
    }
    existing_application_only = {
        **existing,
        "url": None,
        "application": {"application_url": LISTING_URL},
    }
    _carry_forward_enrichment(existing_application_only, application_only)
    assert application_only["contact_email"] == "ada@berkeley.edu"
    assert _no_bound_evidence(
        application_only["metadata"]
    )
    assert verified_send_target(application_only) == ""


def test_different_email_and_partial_or_expired_claims_fail_closed():
    existing = _bound_record()
    incoming = _bound_record(email="grace@berkeley.edu")
    # Attach the old person's proof fields to the new address: they must all go.
    incoming["metadata"].update({
        field: existing["metadata"][field] for field in CONTACT_EVIDENCE_FIELDS
    })
    _carry_forward_enrichment(existing, incoming)
    assert incoming["contact_email"] == "grace@berkeley.edu"
    assert _no_bound_evidence(incoming["metadata"])

    partial = _bound_record()
    partial["metadata"].pop("contact_source_url")
    incoming_partial = {"metadata": {}, "keywords": []}
    _carry_forward_enrichment(partial, incoming_partial)
    assert incoming_partial["contact_email"] == "ada@berkeley.edu"
    assert _no_bound_evidence(incoming_partial["metadata"])

    expired = _bound_record(observed_at=NOW - timedelta(days=61))
    incoming_expired = {"metadata": {}, "keywords": []}
    _carry_forward_enrichment(expired, incoming_expired)
    assert incoming_expired["contact_email"] == "ada@berkeley.edu"
    assert _no_bound_evidence(incoming_expired["metadata"])


def test_weak_cross_record_merge_never_moves_bound_evidence():
    survivor = {"contact_email": None, "metadata": {"survivor": True}}
    loser = _bound_record()
    _merge_faculty_fields(survivor, loser)
    assert survivor["contact_email"] == "ada@berkeley.edu"
    assert _no_bound_evidence(survivor["metadata"])
    assert verified_send_target(survivor) == ""


def test_bound_profile_carry_requires_same_id_name_and_profile_url():
    evidence = build_identity_bound_contact_evidence(
        email="ada@berkeley.edu",
        email_source="bound_profile_container",
        contact_source_url=PROFILE_URL,
        contact_verified_at=NOW,
    )
    assert evidence is not None
    existing = {
        "id": "faculty-ada",
        "source": "ucb_test_faculty",
        "organization": "University of California, Berkeley",
        "pi_name": "Ada Lovelace",
        "url": PROFILE_URL,
        "source_url": PROFILE_URL,
        "application": {"application_url": PROFILE_URL},
        "contact_email": "ada@berkeley.edu",
        "keywords": ["computing"],
        "metadata": evidence,
    }

    matching = {
        "id": "faculty-ada",
        "source": "ucb_test_faculty",
        "organization": "University of California, Berkeley",
        "pi_name": "Ada Lovelace",
        "url": f"{PROFILE_URL}/",
        "source_url": PROFILE_URL,
        "application": {"application_url": PROFILE_URL},
        "keywords": [],
        "metadata": {},
    }
    _carry_forward_enrichment(existing, matching)
    assert verified_send_target(matching) == "ada@berkeley.edu"
    assert matching["metadata"]["contact_verified_at"] == NOW.isoformat()

    for changed in (
        {
            "id": "faculty-other",
            "source": "ucb_test_faculty",
            "organization": "University of California, Berkeley",
            "pi_name": "Ada Lovelace",
            "url": PROFILE_URL,
        },
        {
            "id": "faculty-ada",
            "source": "ucb_test_faculty",
            "organization": "University of California, Berkeley",
            "pi_name": "Grace Hopper",
            "url": PROFILE_URL,
        },
        {
            "id": "faculty-ada",
            "source": "ucb_test_faculty",
            "organization": "University of California, Berkeley",
            "pi_name": "Ada Lovelace",
            "url": "https://statistics.berkeley.edu/people/grace",
            "source_url": PROFILE_URL,
        },
        {
            "id": "faculty-ada",
            "source": "ucb_test_faculty",
            "organization": "University of California, Berkeley",
            "pi_name": "Ada Lovelace",
            "url": PROFILE_URL,
            "source_url": PROFILE_URL,
            "application": {
                "application_url": (
                    "https://statistics.berkeley.edu/people/grace"
                ),
            },
        },
        {
            "id": "",
            "source": "ucb_test_faculty",
            "organization": "University of California, Berkeley",
            "pi_name": "Ada Lovelace",
            "url": PROFILE_URL,
        },
    ):
        incoming = {**changed, "keywords": [], "metadata": {}}
        _carry_forward_enrichment(existing, incoming)
        assert incoming["contact_email"] == "ada@berkeley.edu"
        assert _no_bound_evidence(incoming["metadata"])
        assert verified_send_target(incoming) == ""
