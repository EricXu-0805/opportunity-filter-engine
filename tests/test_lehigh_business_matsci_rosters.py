"""Lehigh Business and Materials Science changed their roster markup; both must still be read."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.lehigh_faculty import SCHOOL


def _card(slug, name, lines):
    return f"""
  <li class="az-profile"><div class="az-profile">
    <div class="az-profile-image"><a href="/directory/{slug}"><picture><img alt="{name}"></picture></a></div>
    <div class="az-profile-info"><h3><a href="/directory/{slug}">{name}</a></h3>
      <p>{lines}<br><a href="mailto:{slug}@example.edu">{slug}@example.edu</a><br></p></div>
  </div></li>"""


_BUSINESS_PAGE = "<main><ul>" + "".join([
    _card("avery-sample", "Avery Sample", "Assistant Professor<br>Department of Examples"),
    _card("blake-example", "Blake Example '08", "Professor; and Department Chair<br>Department of Examples"),
    _card("casey-practice", "Casey Practice", "Professor of Practice<br>Department of Examples<br>610-555-0100"),
    _card("devon-visitor", "Devon Visitor", "Visiting Assistant Professor<br>Department of Examples"),
    _card("ellis-adjunct", "Ellis Adjunct", "Adjunct Professor<br>Department of Examples"),
]) + "</ul></main>"


def _tile(href, name):
    return f"""
  <div class="grid-template-columns">
    <p><a href="{href}"><img alt="{name}"></a></p>
    <p><b><a href="{href}">{name}</a></b></p></div>"""


_MATSCI_PAGE = (
    '<main><h1>Faculty</h1><div class="four-col-flex">'
    + _tile("/matsci/faculty/101", "Avery Sample") + _tile("/faculty/blake-example", "Blake Example")
    + '</div><h3>Affiliated Faculty</h3><div class="four-col-flex">'
    + _tile("/faculty/casey-affiliate", "Casey Affiliate")
    + """
  <div class="grid-template-columns">
    <p><b><a href="/faculty/devon-affiliate"><img alt="Devon Affiliate"></a></b></p>
    <p><b><a href="/faculty/devon-affiliate">Devon Affiliate</a></b></p></div>
</div></main>"""
)


def _scrape(monkeypatch, short, page):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)

    def fetch(url, **_kwargs):
        if url != dept["directory_url"]:
            return None  # a profile page: not part of this roster
        return BeautifulSoup(page, "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    return dept, faculty_graph._scrape_directory(dept)


@pytest.mark.parametrize("short", ["ACCT", "DATA", "ECON", "FIN", "MGT", "MKT"])
def test_business_cards_are_read_from_the_heading_link_and_the_ladder_still_applies(monkeypatch, short):
    _dept, specs = _scrape(monkeypatch, short, _BUSINESS_PAGE)
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Assistant Professor", "avery-sample@example.edu",
         "https://business.lehigh.edu/directory/avery-sample"),
        ("Blake Example", "Professor", "blake-example@example.edu",
         "https://business.lehigh.edu/directory/blake-example"),
        ("Casey Practice", "Professor of Practice", "casey-practice@example.edu",
         "https://business.lehigh.edu/directory/casey-practice"),
    ]


def test_materials_science_tiles_are_read_without_the_affiliated_section(monkeypatch):
    _dept, specs = _scrape(monkeypatch, "MATSCI", _MATSCI_PAGE)
    assert [(s["name"], s["url"]) for s in specs] == [
        ("Avery Sample", "https://engineering.lehigh.edu/matsci/faculty/101"),
        ("Blake Example", "https://engineering.lehigh.edu/faculty/blake-example"),
    ]
