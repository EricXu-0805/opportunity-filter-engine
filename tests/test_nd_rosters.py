"""Notre Dame's engineering sites changed their faculty cards and History moved its roster; both must still be read."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.nd_faculty import SCHOOL


def _card(site: str, slug: str, name: str, title: str, more: str = "") -> str:
    return f"""
  <li class="card hover-bg hover-grow align-center results-list__item results-list__item--faculty">
    <p class="card-image"><img alt=""></p>
    <div class="card-body">
      <p class="card-title"><a href="{site}/faculty/{slug}/" class="card-link" rel="bookmark">{name}</a></p>
      <p>{title}</p>{more}
      <hr class="title-separator">
      <p><strong>Research Areas/Expertise:</strong></p>
      <p class="research-areas">Robotics, Controls</p>
    </div></li>"""


def _page(cards: str, pager: str = "") -> str:
    return f'<main><ul class="results-list">{cards}</ul><nav class="pagination">{pager}</nav></main>'


@pytest.mark.parametrize("short", ["AME", "CSE", "CEEES", "EE", "CBE"])
def test_engineering_cards_are_read_across_pages_and_the_rank_gate_still_applies(monkeypatch, short):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    base = dept["scrape"]["url"]
    site = base.removesuffix("/faculty/")
    monkeypatch.setitem(dept["scrape"], "profile_enrich", None)  # the profile pass is not under test
    pages = {
        base: _page(
            _card(site, "avery-sample", "Avery Sample", "Associate Professor",
                  "<p>Director, Center for Invented Systems</p>")
            + _card(site, "blake-retired", "Blake Retired", "Professor Emeritus")
            + _card(site, "casey-visitor", "Casey Visitor", "Visiting Assistant Professor"),
            f'<a class="page-numbers" href="{base}page/2/">2</a>'),
        f"{base}page/2/": _page(
            _card(site, "devon-adjunct", "Devon Adjunct", "Adjunct Professor")
            + _card(site, "emery-staff", "Emery Staff", "Director, Engineering Outreach")
            + _card(site, "finley-example", "Finley Example", "Teaching Professor"),
            f'<a class="page-numbers" href="{base}">1</a>'),
        f"{base}page/3/": _page(""),
    }
    monkeypatch.setattr(ucb_common, "fetch_soup",
                        lambda url, **_kwargs: BeautifulSoup(pages[url], "html.parser") if url in pages else None)
    rows = [faculty_graph._normalize(SCHOOL, dept, s) for s in faculty_graph._scrape_directory(dept)]
    assert [(r["pi_name"], r["metadata"]["faculty_title"], r["url"]) for r in rows if r] == [
        ("Avery Sample", "Associate Professor", f"{site}/faculty/avery-sample/"),
        ("Finley Example", "Teaching Professor", f"{site}/faculty/finley-example/"),
    ]


def test_history_is_read_from_its_people_faculty_page(monkeypatch):
    def card(name_html: str, title: str) -> str:
        return f"""
  <li class="card-container" data-query-item data-keywords="invented keywords" data-specialties="modern-europe|">
    <div class="card card--person"><figure class="avatar card-image"><img alt=""></figure>
      <div class="card-body"><p class="card-title person-name">{name_html}</p>
        <p class="person-title">{title}</p></div></div></li>"""

    page = "<main><ul>" + card(
        '<a class="card-link" href="/people/faculty/avery-sample">Avery Sample</a>', "Associate Professor") + card(
        '<a class="card-link" href="/people/faculty/blake-visitor">Blake Visitor</a>', "Visiting Assistant Professor") + card(
        "Casey Example", "Assistant Professor") + "</ul></main>"
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "Hist")
    monkeypatch.setitem(dept["scrape"], "profile_enrich", None)  # the profile pass is not under test
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: BeautifulSoup(page, "html.parser"))
    rows = [faculty_graph._normalize(SCHOOL, dept, s) for s in faculty_graph._scrape_directory(dept)]
    assert [(r["pi_name"], r["metadata"]["faculty_title"], r["url"]) for r in rows if r] == [
        ("Avery Sample", "Associate Professor", "https://history.nd.edu/people/faculty/avery-sample"),
        # a card without a profile link points at the roster
        ("Casey Example", "Assistant Professor", "https://history.nd.edu/people/faculty/"),
    ]
    assert dept["scrape"]["url"] == dept["directory_url"] == "https://history.nd.edu/people/faculty/"
