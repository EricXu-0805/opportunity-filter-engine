"""Yale's Arts and Sciences sites list their people as YaleSites reference cards.
Every person on these pages is invented."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.yale_faculty import SCHOOL


def _card(name, slug, rank, snippet=""):
    return ('<li class="reference-card"><div class="reference-card__content">'
            '<div class="reference-card__department"><div>Sample Studies</div></div>'
            f'<h2 class="reference-card__heading"><a class="reference-card__heading-link" href="/profile/{slug}"> {name}</a></h2>'
            f'<div class="reference-card__subheading"><div>{rank}</div></div>'
            f'<div class="reference-card__snippet">{f"<div>{snippet}</div>" if snippet else ""}</div>'
            '<ul class="reference-card__contact"><li class="reference-card__contact-item">'
            f'<a class="reference-card__link" href="mailto:{slug}@example.edu"> Email</a></li></ul></div></li>')


def _collection(cards, source="profile", kind="grid"):
    return (f'<div class="card-collection" data-collection-type="{kind}" data-collection-source="{source}">'
            f'<div class="card-collection__inner"><ul class="card-collection__cards">{cards}</ul></div></div>')


def _post(headline, slug):
    return ('<li class="reference-card"><div class="reference-card__content">'
            '<div class="reference-card__overline">December 1, 2026</div>'
            f'<h2 class="reference-card__heading"><a class="reference-card__heading-link" href="/posts/{slug}"> {headline}</a></h2>'
            '<div class="reference-card__snippet"></div></div></li>')


_PAGER = ('<nav class="pager"><ul class="pager__items"><li><a href="?page=%2C%2C1">2</a></li>'
          '<li><a href="?page=%2C%2C1">Next</a></li></ul></nav>')


def _unit(short):
    return next(d for d in SCHOOL["departments"] if d["short"] == short)


def _read(monkeypatch, short, cards, asked=None, pages=None):
    """The unit's read of ``cards`` on its own page; ``pages`` maps other URLs to their cards."""
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    dept = _unit(short)
    html = {dept["directory_url"]: cards, **(pages or {})}

    def fetch(url, **_kwargs):
        if asked is not None:
            asked.append(url)
        return BeautifulSoup(f"<main>{html[url]}</main>", "html.parser") if url in html else None
    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    return faculty_graph._scrape_directory(dept)


@pytest.mark.parametrize(("short", "host"), [("PHYS", "physics"), ("CLSS", "classics"), ("SPAN", "span-port")])
def test_a_reference_card_is_read(monkeypatch, short, host):
    specs = _read(monkeypatch, short,
                  _collection(_card("Avery Sample", "avery-sample", "Associate Professor of Sample Studies")))
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor of Sample Studies", "avery-sample@example.edu",
         f"https://{host}.yale.edu/profile/avery-sample")]


@pytest.mark.parametrize("short", ["PHYS", "CLSS", "SPAN"])
def test_a_card_that_leads_with_an_office_takes_its_rank_from_the_line_under_it(monkeypatch, short):
    page = (_card("Avery Sample", "avery-sample", "Chair of Sample Studies", "Professor of Sample Studies")
            + _card("Blake Example", "blake-example", "Language Program Director", "Senior Lector I")
            + _card("Casey Placeholder", "casey-placeholder", "Lecturer", "Presidential Fellow"))
    assert [(s["name"], s["title"]) for s in _read(monkeypatch, short, _collection(page))] == [
        ("Avery Sample", "Professor of Sample Studies"), ("Blake Example", "Senior Lector I"),
        ("Casey Placeholder", "Lecturer")]


@pytest.mark.parametrize("short", ["PHYS", "CLSS", "SPAN"])
def test_emeriti_and_cards_without_a_rank_are_left_out(monkeypatch, short):
    page = (_card("Avery Sample", "avery-sample", "Senior Lector I")
            + _card("Blake Example", "blake-example", "Professor Emeritus of Sample Studies")
            + _card("Casey Placeholder", "casey-placeholder", "Deputy Director - Sample Institute",
                    "Professor Emeritus of Sample Studies")
            + _card("Devon Specimen", "devon-specimen", "Curator; Sample Library")
            + _card("Ellis Student", "ellis-student", "Graduate Student")
            + _card("Finley Staff", "finley-staff", "Registrar"))
    assert [s["name"] for s in _read(monkeypatch, short, _collection(page))] == ["Avery Sample"]


def test_spanish_reads_one_page_for_everyone_and_keeps_only_cards_that_state_a_rank(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "SPAN")
    assert dept["directory_url"] == dept["scrape"]["url"] == "https://span-port.yale.edu/all-of-us"
    # A student or staff card left blank states no rank to judge by.
    page = _collection(_card("Avery Sample", "avery-sample", "Senior Lector I") + _card("Blake Blank", "blake-blank", ""))
    assert [s["name"] for s in _read(monkeypatch, "SPAN", page)] == ["Avery Sample"]
    assert [s["name"] for s in _read(monkeypatch, "CLSS", page)] == ["Avery Sample", "Blake Blank"]


# The eighteen sites that left "directory listing cards" by 2026-12-02, each at
# the page that lists the people the unit held.
MOVED = {
    "MCDB": "https://mcdb.yale.edu/people/faculty",
    "CHEM": "https://chem.yale.edu/people/faculty",
    "EPS": "https://earth.yale.edu/faculty",
    "MATH": "https://math.yale.edu/people/faculty",
    "SDS": "https://statistics.yale.edu/people/faculty",
    "CGSC": "https://cogsci.yale.edu/people/faculty",
    "SOCY": "https://sociology.yale.edu/faculty",
    "PHIL": "https://philosophy.yale.edu/faculty",
    "CPLT": "https://complit.yale.edu/people/faculty",
    "FREN": "https://french.yale.edu/people/professors",
    "ITAL": "https://italian.yale.edu/people/faculty",
    "SLAV": "https://slavic.yale.edu/directory/faculty",
    "LING": "https://ling.yale.edu/people/linguistics-faculty",
    "RLST": "https://religiousstudies.yale.edu/people/core-faculty",
    "JDST": "https://jewishstudies.yale.edu/people/faculty",
    "TAPS": "https://tdps.yale.edu/faculty",
    "HUMS": "https://humanities.yale.edu/faculty",
    "EMST": "https://earlymodern.yale.edu/people",
}
FRENCH_LECTORS = "https://french.yale.edu/people/instructional-faculty"


def test_no_unit_is_left_on_the_cards_the_sites_dropped():
    assert not [d["short"] for d in SCHOOL["departments"]
                if "directory-listing-card" in str(d.get("scrape", {}).get("selectors"))]


@pytest.mark.parametrize(("short", "url"), sorted(MOVED.items()))
def test_a_moved_site_is_read_at_its_new_page(monkeypatch, short, url):
    dept = _unit(short)
    assert dept["directory_url"] == dept["scrape"]["url"] == url
    pages = {FRENCH_LECTORS: _collection("")} if short == "FREN" else None
    specs = _read(monkeypatch, short, _collection(
        _card("Avery Sample", "avery-sample", "Associate Professor of Sample Studies")
        + _card("Blake Example", "blake-example", "Professor Emeritus of Sample Studies")), pages=pages)
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor of Sample Studies", "avery-sample@example.edu",
         url.split("/", 3)[0] + "//" + url.split("/")[2] + "/profile/avery-sample")]


@pytest.mark.parametrize("short", sorted(MOVED))
def test_a_later_page_of_a_listing_is_never_asked_for(monkeypatch, short):
    # These sites' robots.txt disallows /*?page=.
    asked = []
    page = _collection(_card("Avery Sample", "avery-sample", "Professor of Sample Studies")) + _PAGER
    _read(monkeypatch, short, page, asked=asked, pages={FRENCH_LECTORS: page})
    assert asked == [MOVED[short]] + ([FRENCH_LECTORS] if short == "FREN" else [])


def test_the_two_listings_with_a_second_page_of_people_retire_nobody():
    assert sorted(d["short"] for d in SCHOOL["departments"] if d.get("roster_is_partial")) == ["EMST", "MCDB"]


def test_news_cards_under_the_people_are_not_people(monkeypatch):
    people = _collection(_card("Avery Sample", "avery-sample", "Sterling Professor of French"))
    news = _collection(_post("A long headline about a prize the department was awarded this term", "prize"),
                       source="post")
    school = dict(SCHOOL, departments=[_unit("FREN")])
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kw: BeautifulSoup(
        f"<main>{people + news + _PAGER if url == MOVED['FREN'] else _collection('')}</main>", "html.parser"))
    ledger = {}
    rows = faculty_graph.fetch_and_normalize(school, deep=True, unit_ledger=ledger)
    assert [row["pi_name"] for row in rows] == ["Avery Sample"]
    # A card the read could not parse would keep the unit from retiring anyone.
    assert not ledger["fren"]["coverage"].get("unparsed_rows")


def test_a_chair_repeated_in_a_list_above_the_people_is_read_once_with_their_address(monkeypatch):
    card = _card("Avery Sample", "avery-sample", "Professor of Chemistry")
    bare = card[:card.index('<ul class="reference-card__contact">')] + "</div></li>"
    specs = _read(monkeypatch, "CHEM", _collection(bare, kind="list") + _collection(card))
    assert [(s["name"], s["email"]) for s in specs] == [("Avery Sample", "avery-sample@example.edu")]


def test_chemistry_holds_the_six_people_its_faculty_page_leaves_out():
    chem = _unit("CHEM")
    stored = frozenset(rid.removeprefix("faculty-yale-") for rid in chem["absence_holds"])
    assert len(stored) == 6
    assert faculty_graph.validate(dict(SCHOOL, departments=[chem]), stored) == []
    assert faculty_graph.validate(dict(SCHOOL, departments=[chem]), frozenset()) != []


def test_french_reads_its_professors_and_its_lectors(monkeypatch):
    lectors = _collection(_card("Blake Example", "blake-example", "Senior Lector I, French")
                          + _card("Avery Sample", "avery-sample", "Associate Professor of French"))
    specs = _read(monkeypatch, "FREN", _collection(_card("Avery Sample", "avery-sample", "Associate Professor of French")),
                  pages={FRENCH_LECTORS: lectors})
    assert [s["name"] for s in specs] == ["Avery Sample", "Blake Example"]


@pytest.mark.parametrize(("short", "kept"), [("HUMS", ["Avery Sample"]), ("EMST", ["Avery Sample"]),
                                             ("CHEM", ["Avery Sample", "Blake Blank"])])
def test_a_card_that_states_no_rank_is_kept_only_on_a_page_of_faculty(monkeypatch, short, kept):
    page = _collection(_card("Avery Sample", "avery-sample", "Senior Lecturer") + _card("Blake Blank", "blake-blank", "")
                       + _card("Casey Placeholder", "casey-placeholder", "Postdoctoral Associate"))
    assert [s["name"] for s in _read(monkeypatch, short, page)] == kept
