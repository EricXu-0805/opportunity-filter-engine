"""A reviewed surname ending in hr is not a general exception for HR mailboxes."""
from datetime import UTC, datetime

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common

DIRECTORY = "https://lit.mit.edu/our-people/faculty/"
PROFILE = "https://lit.mit.edu/people/arthur-bahr/"
ADDRESS = "awbahr@mit.edu"
SELECTORS = {
    "card": ".person-card", "name": "h4 a", "link": "h4 a",
    "bound_contact": {"allowed_email_domains": ["mit.edu"]},
}


def _card(name="Arthur Bahr", profile=PROFILE, address=ADDRESS, extra=""):
    return (f'<div class="person-card"><h4><a href="{profile}">{name}</a></h4>'
            f'<a href="mailto:{address}">{address}</a>{extra}</div>')


def _parse(html, request=DIRECTORY, final=DIRECTORY):
    soup = ucb_common._mark_fetched_soup_observation(
        BeautifulSoup(html, "html.parser"), requested_url=request, final_url=final,
        observed_at=datetime.now(UTC),
    )
    return faculty_graph._parse_cards(soup, SELECTORS, request)


def test_exact_directory_owns_the_observed_address_for_just_one_person():
    rows = _parse(_card() + _card(name="Another Person"))
    assert len(rows) == 2
    assert rows[0]["email"] == ADDRESS
    assert rows[0]["_contact_claim"]["metadata"]["contact_source_url"] == DIRECTORY
    assert not rows[1]["email"] and "_contact_claim" not in rows[1]
    assert "_directory_identity" not in SELECTORS["bound_contact"]
    assert ucb_common.unique_bound_contact(ADDRESS, SELECTORS["bound_contact"]) is None


@pytest.mark.parametrize("changes", [
    {"profile": "https://lit.mit.edu/people/another-person/"}, {"name": "Other Bahr"},
    {"address": "hr@mit.edu"}, {"address": "literature-hr@mit.edu"},
    {"address": "awbahr@other.mit.edu"}, {"address": "a.w.bahr@mit.edu"},
    {"address": "awbahr@mit.edu?cc=another@mit.edu"},
    {"extra": '<a href="mailto:other@mit.edu">Other</a>'}, {"extra": _card()},
])
def test_no_name_guess_or_mailbox_exception(changes):
    first = _parse(_card(**changes))[0]
    assert not first["email"] and "_contact_claim" not in first


def test_redirect_or_different_roster_cannot_claim_the_address():
    other = "https://lit.mit.edu/our-people/staff/"
    for request, final in ((DIRECTORY, other), (other, DIRECTORY), (other, other)):
        row, = _parse(_card(), request, final)
        assert not row["email"] and "_contact_claim" not in row
