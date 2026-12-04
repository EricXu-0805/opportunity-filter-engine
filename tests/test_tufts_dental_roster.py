"""Tufts Dental moved its faculty directory to /academics/faculty with new cards, twelve to a page."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.tufts_faculty import SCHOOL


def _card(slug: str, name: str, title: str) -> str:
    return f"""
  <div class="views-view-responsive-grid__item"><div class="views-view-responsive-grid__item-inner">
    <a href="/academics/faculty/{slug}" class="node node--type-person node--view-mode-teaser">
      <div class="profile-card-wrapper">
        <div class="profile-image-wrapper"><img alt=""></div>
        <div class="profile-name"><h4><span class="field field--name-title">{name}</span></h4></div>
        <div class="profile-list-item--title">{title}</div>
        <div class="person__department">Orthodontics</div>
      </div></a></div></div>"""


def _page(cards: str, more: int | None) -> str:
    pager = f'<ul class="js-pager__items pager"><li><a href="?page={more}" rel="next">Load More</a></li></ul>' if more else ""
    return f'<main><div class="view-content">{cards}</div>{pager}</main>'


_PAGES = {
    "": _page(_card("avery-sample", "Avery Sample", "Assistant Professor, Clinic Site Director")
              + _card("blake-retired", "Blake Retired", "Professor Emeritus"), 1),
    "?page=1": _page(_card("casey-adjunct", "Casey Adjunct", "Adjunct Faculty")
                     + _card("devon-visitor", "Devon Visitor", "Visiting Lecturer")
                     + _card("emery-example", "Emery Example", "Clinical Instructor"), 2),
    "?page=2": _page(_card("finley-staff", "Finley Staff", "Dental Assistant")
                     + _card("gray-sample", "Gray Sample", "Professor"), None),
    "?page=3": _page("", None),
}


def _dept() -> dict:
    return next(d for d in SCHOOL["departments"] if d["short"] == "DENT")


def _read(monkeypatch, pages: dict[str, str]) -> list[dict]:
    dept = _dept()
    monkeypatch.setitem(dept["scrape"], "profile_enrich", None)  # the profile pass is not under test

    def fetch(url, **_kwargs):
        # The site serves the roster here now; its old address redirects.
        roster = "https://dental.tufts.edu/academics/faculty"
        page = pages.get(url.removeprefix(roster)) if url.startswith(roster) else None
        return BeautifulSoup(page, "html.parser") if page is not None else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    rows = [faculty_graph._normalize(SCHOOL, dept, s) for s in faculty_graph._scrape_directory(dept)]
    return [r for r in rows if r]


def test_dental_cards_are_read_across_pages_and_the_rank_gate_still_applies(monkeypatch):
    rows = _read(monkeypatch, _PAGES)
    assert [(r["pi_name"], r["metadata"]["faculty_title"], r["url"]) for r in rows] == [
        ("Avery Sample", "Assistant Professor, Clinic Site Director",
         "https://dental.tufts.edu/academics/faculty/avery-sample"),
        ("Emery Example", "Clinical Instructor", "https://dental.tufts.edu/academics/faculty/emery-example"),
        ("Gray Sample", "Professor", "https://dental.tufts.edu/academics/faculty/gray-sample"),
    ]


def test_dental_pager_reaches_the_last_of_forty_pages(monkeypatch):
    names = [f"{first} {last}" for last in ("Sample", "Example", "Specimen", "Model")
             for first in ("Avery", "Blake", "Casey", "Devon", "Emery", "Finley", "Gray", "Harper", "Indigo", "Jules")]
    pages = {"" if n == 0 else f"?page={n}": _page(_card(f"person-{n}", name, "Associate Professor"), n + 1 if n < 39 else None)
             for n, name in enumerate(names)}
    assert [r["pi_name"] for r in _read(monkeypatch, pages)] == names


def test_dental_cards_under_a_new_surname_keep_the_ids_first_stored():
    dept = _dept()
    ids = {faculty_graph._normalize(SCHOOL, dept, {"name": page_name, "url": "https://x.example.edu/p"})["id"]
           for page_name in dept.get("id_names") or {}}
    # The rows stored on 2026-07-21 under the surnames the page wrote then. For
    # the last two a second row was minted when the surname changed.
    assert ids == {"faculty-tufts-dent-c76b7a43", "faculty-tufts-dent-5bdedd88", "faculty-tufts-dent-bad46d07"}
