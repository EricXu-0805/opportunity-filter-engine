"""Penn Dental Medicine's faculty archive changed its cards; the paginated roster must still be read."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.upenn_faculty import SCHOOL

_BASE = "https://www.dental.upenn.edu/faculty/"


def _card(slug, name, position):
    return f"""
  <a class="faculty-item" href="{_BASE}{slug}/"><div class="row my-4">
    <div class="col-sm-2"><img alt="" class="img-fluid" src="/photo.jpg"></div>
    <div class="col-sm-10"><span class="page-title">{name}</span>
      <span class="faculty-position">{position}</span></div></div></a>"""


_PAGER = f'<nav><a href="{_BASE}page/2/">Page 2</a><a href="{_BASE}page/2/">Next Page</a></nav>'
_PAGES = {
    _BASE: "<main>" + "".join([
        _card("avery-sample", "Avery Sample, DMD, PhD", "Assistant Professor of Example Dentistry"),
        _card("blake-example", "Blake Example, DDS", "Professor Director, Example Research Center"),
        _card("casey-retired", "Casey Retired, DMD", "Professor Emeritus"),
        _card("devon-visitor", "Devon Visitor, DDS", "Visiting Professor"),
        _card("ellis-clinic", "Ellis Clinic, DMD", "Clinical Associate"),
        _card("finley-adjunct", "Finley Adjunct, DMD", "Adjunct Assistant Professor"),
        _card("gray-staff", "Gray Staff, PhD", "Research Associate"),
        _card("indigo-former", "Indigo Former, DDS", "Emeritus Professor of Example Dentistry"),
        _card("jules-courtesy", "Jules Courtesy, DMD", "Adjunct assistant Professor"),
        _card("kit-research", "Kit Research, PhD", "Research Assistant Professor of Example Biology"),
    ]) + _PAGER + "</main>",
    _BASE + "page/2/": "<main>" + _card("harper-second", "Harper Second, DMD", "Associate Professor") + "</main>",
}


def test_archive_cards_are_read_across_pages_and_the_ladder_still_applies(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "DENT")

    def fetch(url, **_kwargs):
        page = _PAGES.get(url)  # a page past the last one is a 404
        return BeautifulSoup(page, "html.parser") if page else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    specs = faculty_graph._scrape_directory(dept)
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Assistant Professor of Example Dentistry", _BASE + "avery-sample/"),
        ("Blake Example", "Professor Director, Example Research Center", _BASE + "blake-example/"),
        ("Kit Research", "Research Assistant Professor of Example Biology", _BASE + "kit-research/"),
        ("Harper Second", "Associate Professor", _BASE + "harper-second/"),
    ]
