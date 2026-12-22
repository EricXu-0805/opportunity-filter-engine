"""Penn State IST's faculty directory: twenty cards a page since December
2026, the next page at /faculty/p2. Every person here is invented."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.psu_faculty import SCHOOL

IST = next(u for u in SCHOOL["departments"] if u["short"] == "IST")
ROOT = "https://ist.psu.edu/about/directory/faculty"


def card(name, title):
    slug = name.lower().replace(" ", "-")
    return ('<div class="directory-card"><div class="directory-details">'
            f'<h3><a href="/directory/{slug}">{name}</a></h3>'
            f'<ul class="directory-title-list"><li>{title}</li></ul>'
            f'<a href="mailto:{slug}@ist.example.edu">{slug}@ist.example.edu</a></div></div>')


def pager(*pages):
    links = "".join(f'<a href="{ROOT}/p{n}">{n}</a>' for n in pages)
    return f'<div class="channel-listing-pagination">{links}</div>'


def read(monkeypatch, pages):
    asked = []

    def fetch(url, **_kwargs):
        asked.append(url)
        if url not in pages:
            return None
        page = BeautifulSoup(pages[url], "html.parser")
        page._ofe_final_url = url
        return page

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    ledger: dict = {}
    rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [IST]}, deep=True, unit_ledger=ledger)
    return {r["pi_name"] for r in rows}, [u for u in asked if u.startswith(ROOT)], ledger["ist"]["coverage"]


def test_every_page_of_the_directory_is_read(monkeypatch):
    # Past the last page the site serves the last page again.
    last = card("Cy Gamma", "Associate Professor") + pager(2, 3)
    names, asked, coverage = read(monkeypatch, {
        ROOT: card("Ann Alpha", "Professor") + card("Sam Staff", "Adjunct Lecturer") + pager(2, 3),
        f"{ROOT}/p2": card("Ben Beta", "Assistant Teaching Professor") + pager(2, 3),
        f"{ROOT}/p3": last, f"{ROOT}/p4": last, f"{ROOT}/p5": last})

    assert names == {"Ann Alpha", "Ben Beta", "Cy Gamma"}
    assert asked == [ROOT, f"{ROOT}/p2", f"{ROOT}/p3", f"{ROOT}/p4", f"{ROOT}/p5"]
    assert not coverage.get("partial_render_rows")


def test_a_page_that_does_not_load_withholds_the_unit(monkeypatch):
    names, _asked, coverage = read(monkeypatch, {
        ROOT: card("Ann Alpha", "Professor") + pager(2, 3),
        f"{ROOT}/p3": card("Cy Gamma", "Associate Professor") + pager(2, 3)})

    assert names == {"Ann Alpha", "Cy Gamma"}
    assert coverage["partial_render_rows"] == 1
