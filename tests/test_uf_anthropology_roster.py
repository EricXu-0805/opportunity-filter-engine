"""UF Anthropology moved from a table to the CLAS team-grid cards; the roster must still be read."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.uf_faculty import SCHOOL


def _card(name, slug, position=None, address=None):
    address = address or f"{slug}@example.edu"
    return (
        '<article class="ufclas-team-grid__item"><div class="ufclas-team-grid__image">'
        f'<a href="https://anthro.example.edu/directory/{slug}/" aria-label="View bio for {name}">'
        '<img class="ufclas-team-grid__photo" alt="Headshot"></a></div>'
        f'<div class="ufclas-team-grid__content"><h3 class="ufclas-team-grid__name">{name}</h3>'
        + (f'<p class="ufclas-team-grid__position">{position}</p>' if position else "")
        + f'<p class="ufclas-team-grid__email"><a href="mailto:{address}">{address}</a></p>'
        '<p class="ufclas-team-grid__phone">555-0100</p>'
        f'<p class="ufclas-team-grid__bio"><a href="https://anthro.example.edu/directory/{slug}/">View Bio</a></p>'
        '</div></article>')


_PAGE = ('<main><h1>Core Faculty (A-Z)</h1><div class="ufclas-team-grid"><div class="ufclas-team-grid__container">'
         + _card("Avery Sample", "avery-sample", "Graduate Coordinator &amp; Associate Professor")
         + _card("Blake Example", "blake-example", "Associate Instructional Professor (Senior Lecturer)")
         + _card("Casey Retired", "casey-retired", "Professor Emeritus")
         + _card("Harper Lab", "harper-lab", "Research Assistant Scientist")
         + _card("Jules Untitled", "jules-untitled")
         + _card("Kit Typo", "kit-typo", "Professor", address="kit-typo@example.efu")
         + _card("Lane Upper", "lane-upper", "Professor", address="Lane-Upper@Sub.Example.EDU")
         + '</div></div></main>')


def test_team_grid_cards_are_read_and_the_ladder_still_applies(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "ANT")

    def fetch(url, **_kwargs):
        assert url == dept["directory_url"]
        return BeautifulSoup(_PAGE, "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    specs = faculty_graph._scrape_directory(dept)
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Graduate Coordinator & Associate Professor", "avery-sample@example.edu",
         "https://anthro.example.edu/directory/avery-sample/"),
        ("Blake Example", "Associate Instructional Professor (Senior Lecturer)", "blake-example@example.edu",
         "https://anthro.example.edu/directory/blake-example/"),
        # A card that prints no position is kept, without a rank.
        ("Jules Untitled", "", "jules-untitled@example.edu", "https://anthro.example.edu/directory/jules-untitled/"),
        # A card whose address is misspelled is read without one: the stored address then stays.
        ("Kit Typo", "Professor", None, "https://anthro.example.edu/directory/kit-typo/"),
        ("Lane Upper", "Professor", "lane-upper@sub.example.edu", "https://anthro.example.edu/directory/lane-upper/"),
    ]


def test_people_the_cards_name_differently_keep_their_stored_ids():
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "ANT")
    rows = [faculty_graph._normalize(SCHOOL, dept, {"name": page_name, "url": "https://x.example.edu/p"})
            for page_name in dept["id_names"]]
    assert sorted(r["id"] for r in rows) == [f"faculty-uf-ant-{tail}" for tail in (
        "0147a393 077f0a09 0b1a7dca 16b84a45 4a749c07 86ab3350 c0fff3f7 da18fcb9 f397c4ab").split()]
