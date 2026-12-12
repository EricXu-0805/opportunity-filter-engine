"""Ohio State Social Work moved its faculty page to BUX cards; the roster must still be read."""

import hashlib

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.osu_faculty import SCHOOL

_URL = "https://csw.osu.edu/people/our-faculty/"


def _card(name, title, slug):
    return (
        '<div class="wp-block-column"><div class="card-faculty">'
        '<div class="bux-card" role="group" aria-roledescription="Card">'
        f'<div class="bux-card__image"><a class="bux-card__image-link" href="/people/our-faculty/{slug}">'
        '<img class="bux-image" alt="Headshot"></a></div>'
        f'<div class="bux-card__content"><h2 class="bux-card__heading"><span>{name}</span>'
        '<span class="bux-card__heading-icon" aria-hidden="true"></span></h2>'
        f'<div class="bux-card__subtitle">{title}</div>'
        '<div class="bux-card__body">A short biography paragraph.</div></div>'
        f'<div class="bux-card__cta"><a class="bux-card__link" href="/people/our-faculty/{slug}">'
        '<span class="bux-card__link__text">View profile</span></a></div></div></div></div>')


_PAGE = (
    '<main><div class="wp-block-columns bux-grid">'
    + _card("Sample, Avery, PhD", "Associate Professor", "sample-avery-phd")
    + _card("Example, Blake, PhD, LISW-S", "Assistant Clinical Professor", "example-blake")
    + _card("Retired, Casey, PhD", "Professor Emeritus", "retired-casey")
    + _card("Visitor, Devon", "Visiting Assistant Professor", "visitor-devon")
    + _card("Office, Gray", "Program Coordinator", "office-gray")
    + '</div><h2>Related News</h2>'
    '<div class="bux-card"><div class="bux-card__content"><h2 class="bux-card__heading">'
    '<span>College Welcomes Students</span></h2></div>'
    '<div class="bux-card__cta"><a class="bux-card__link" href="/news/welcome">Read</a></div></div></main>'
)


def test_faculty_cards_are_read_and_the_ladder_still_applies(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "CSW")
    # The old address only redirects here.
    monkeypatch.setattr(ucb_common, "fetch_soup",
                        lambda url, **_kwargs: BeautifulSoup(_PAGE, "html.parser") if url == _URL else None)
    specs = faculty_graph._scrape_directory(dept)
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor", "https://csw.osu.edu/people/our-faculty/sample-avery-phd"),
        ("Blake Example", "Assistant Clinical Professor", "https://csw.osu.edu/people/our-faculty/example-blake"),
    ]
    assert dept["directory_url"] == _URL


def _profile(name, address):
    # The college's own inbox is in the page header and footer of every profile.
    return (f'<html><head><title>{name} | College of Social Work</title></head><body>'
            '<header><a href="mailto:office@example.edu">Contact us</a></header>'
            f'<main><div class="single-faculty"><h1>{name}</h1><div class="contact-details">'
            f'<div class="bux-card__meta"><span class="faculty-email"><a href="mailto:{address}">{address}</a>'
            '</span></div></div></div></main>'
            '<footer><p class="bux_footer__email"><a class="bux-link" href="mailto:office@example.edu">'
            'office@example.edu</a></p></footer></body></html>')


def test_each_address_is_read_from_the_profile_and_a_joint_appointee_is_left_to_the_other_row(monkeypatch):
    # The cards carry no address, and the page also lists people another department holds.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    pages = {_URL: _PAGE,
             "https://csw.osu.edu/people/our-faculty/sample-avery-phd": _profile("Avery Sample, PhD", "sample.1@example.edu"),
             "https://csw.osu.edu/people/our-faculty/example-blake": _profile("Blake Example", "example.2@example.edu")}
    monkeypatch.setattr(ucb_common, "fetch_soup",
                        lambda url, **_kwargs: BeautifulSoup(pages[url], "html.parser") if url in pages else None)
    csw = next(d for d in SCHOOL["departments"] if d["short"] == "CSW")
    assert [(s["name"], s["email"]) for s in faculty_graph._scrape_directory(csw)] == [
        ("Avery Sample", "sample.1@example.edu"), ("Blake Example", "example.2@example.edu")]

    home = {"short": "HOME", "name": "Department of Example Studies", "majors": ["Example Studies"],
            "directory_url": "https://home.example.edu/people",
            "faculty": [faculty_graph.faculty("Avery Sample", title="Associate Professor",
                                              url="https://home.example.edu/people/sample.1",
                                              email="sample.1@example.edu")]}
    stored = f"faculty-osu-{faculty_graph._id_tail('HOME', 'Avery Sample')}"
    with faculty_graph.run_start_ids(frozenset({stored})):
        rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [home, csw]}, deep=True)
    assert [(r["id"], r["contact_email"]) for r in rows] == [
        (stored, "sample.1@example.edu"),
        (f"faculty-osu-{faculty_graph._id_tail('CSW', 'Blake Example')}", "example.2@example.edu")]


# The two Psychology professors the page lists, by the id each card would get: a digest of
# Psychology's page for the person, so a reviewed link that changes fails here without being spelled.
_PSYCHOLOGY_PAGES = {
    "csw-2d3e6225": "fe80ffa3c2a1b49c",
    "csw-8b721172": "e875182e58d97e81",
}


@pytest.mark.parametrize("card_id", sorted(_PSYCHOLOGY_PAGES))
def test_a_reviewed_joint_appointee_is_left_to_the_psychology_row_when_the_profile_cannot_be_fetched(
        monkeypatch, card_id):
    # A card left to that row by its profile's address alone was given an id of its own, for good,
    # the first time the profile could not be fetched.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    csw = next(d for d in SCHOOL["departments"] if d["short"] == "CSW")
    reviewed = csw["scrape"]["selectors"].get("reviewed_profile_links", {})
    names = {faculty_graph._id_tail("CSW", name): name for _card_link, name in reviewed}
    assert card_id in sorted(names)
    home_page = next(link for (_card_link, name), link in reviewed.items() if name == names[card_id])
    assert hashlib.sha256(home_page.encode()).hexdigest()[:16] == _PSYCHOLOGY_PAGES[card_id]
    first, last = names[card_id].split()
    avery = "https://csw.osu.edu/people/our-faculty/sample-avery-phd"
    pages = {_URL: ('<main><div class="wp-block-columns bux-grid">'
                    + _card("Sample, Avery, PhD", "Associate Professor", "sample-avery-phd")
                    + _card(f"{last}, {first}, PhD", "Professor", f"{last}-{first}-phd".lower())
                    + '</div></main>'),
             avery: _profile("Avery Sample, PhD", "sample.1@example.edu")}
    asked = []

    def fetch(url, **_kwargs):
        # The listing and the invented person's profile answer; nothing else does.
        asked.append(url)
        return BeautifulSoup(pages[url], "html.parser") if url in pages else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    home = {"short": "PSYCH", "name": "Department of Example Studies", "majors": ["Example Studies"],
            "directory_url": "https://home.example.edu/people",
            "faculty": [faculty_graph.faculty(names[card_id], title="Professor", url=home_page)]}
    stored = f"faculty-osu-{faculty_graph._id_tail('PSYCH', names[card_id])}"
    ledger = {}
    with faculty_graph.run_start_ids(frozenset({stored})):
        rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [home, csw]}, deep=True,
                                                 unit_ledger=ledger)
    assert [(r["id"], r["contact_email"]) for r in rows] == [
        (stored, None),
        (f"faculty-osu-{faculty_graph._id_tail('CSW', 'Avery Sample')}", "sample.1@example.edu")]
    # Read on this page all the same: the unit has seen the person it leaves to Psychology.
    assert f"faculty-osu-{card_id}" in ledger["csw"]["observed_entity_ids"]
    # The address pass reads the college's own profile pages only, not Psychology's.
    assert asked == [_URL, avery]
