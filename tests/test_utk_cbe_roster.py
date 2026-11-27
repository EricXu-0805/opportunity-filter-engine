"""Tennessee Chemical and Biomolecular Engineering moved from a table to the person gallery."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.utk_faculty import SCHOOL


def _person(name, slug, title):
    return (f'<div class="person"><a href="https://cbe.example.edu/people/{slug}/"><img alt="Headshot">'
            f'<span class="gal_name">{name}</span><br/><span class="gal_title"></span>'
            f'<span class="gal_title">{title}</span></a></div>')


_PAGE = ('<main><h2>Department of Chemical and Biomolecular Engineering Faculty</h2><div class="people">'
         + _person("Avery Sample", "avery-sample", "Associate Head and Associate Professor")
         + _person("Blake Example", "blake-example", "Example Endowed Chair in Engineering, Professor")
         + _person("Casey Retired", "casey-retired", "Professor Emeritus")
         + _person("Devon Visitor", "devon-visitor", "Visiting Assistant Professor")
         + _person("Kit Teacher", "kit-teacher", "Professor of Practice")
         + '</div></main>')


def test_gallery_cards_are_read_with_their_title_and_the_ladder_still_applies(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "CBE")

    def fetch(url, **_kwargs):
        # The always-on address pass asks for each profile; none is served here.
        return BeautifulSoup(_PAGE, "html.parser") if url == dept["directory_url"] else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    specs = faculty_graph._scrape_directory(dept)
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Head and Associate Professor", "https://cbe.example.edu/people/avery-sample/"),
        ("Blake Example", "Example Endowed Chair in Engineering, Professor",
         "https://cbe.example.edu/people/blake-example/"),
    ]
