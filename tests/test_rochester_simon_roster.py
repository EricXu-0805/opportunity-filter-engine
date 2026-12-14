"""Rochester's Simon Business School lists its faculty as link cards, 18 to a page."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.rochester_faculty import SCHOOL

_URL = "https://simon.rochester.edu/faculty-research/faculty-directory"


def _card(name, slug, rank, path="/faculty/"):
    return ('<div class="block--link_card horizontal"><div class="block-content">'
            f'<a class="card-link" href="{path}{slug}"><div class="field--name-field-dm-photo"><img alt=""/></div>'
            f'<div class="text-areas"><h3 class="card-title">{name}</h3>'
            f'<div class="faculty-title">{rank}</div></div></a></div></div>')


def _read(monkeypatch, pages):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "SIMON")
    asked = []

    def saved(url, **_kwargs):
        asked.append(url)
        cards = pages.get(url, "")
        return BeautifulSoup("<main>" + cards + '<a class="card-link" href="/programs/mba">MBA</a></main>',
                             "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", saved)
    return faculty_graph._scrape_directory(dept), asked


def test_link_cards_are_read_across_the_pages(monkeypatch):
    specs, asked = _read(monkeypatch, {
        _URL: _card("Avery Sample", "avery-sample", "Assistant Professor"),
        f"{_URL}?page=1": _card("Blake Example", "blake-example", "Clinical Professor"),
        f"{_URL}?page=2": _card("Casey Placeholder", "casey-placeholder", "Professor of Sample Economics")})
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Assistant Professor", "https://simon.rochester.edu/faculty/avery-sample"),
        ("Blake Example", "Clinical Professor", "https://simon.rochester.edu/faculty/blake-example"),
        ("Casey Placeholder", "Professor of Sample Economics",
         "https://simon.rochester.edu/faculty/casey-placeholder")]
    assert asked[:3] == [_URL, f"{_URL}?page=1", f"{_URL}?page=2"]


def test_adjunct_emeritus_and_visiting_cards_are_left_out(monkeypatch):
    specs, _ = _read(monkeypatch, {_URL: (
        _card("Avery Sample", "avery-sample", "Associate Professor")
        + _card("Blake Example", "blake-example", "Adjunct Professor")
        + _card("Casey Placeholder", "casey-placeholder", "Professor Emeritus of Sample Finance")
        + _card("Devon Specimen", "devon-specimen", "Visiting Assistant Professor"))})
    assert [s["name"] for s in specs] == ["Avery Sample"]


def test_a_professor_whose_card_links_outside_the_faculty_path_is_read(monkeypatch):
    specs, _ = _read(monkeypatch, {_URL: (
        _card("Avery Sample", "avery-sample", "Associate Professor")
        + _card("Blake Example", "blake-example", "Professor of Sample Marketing",
                path="/programs/phd/marketing/faculty/"))})
    assert [(s["name"], s["url"]) for s in specs] == [
        ("Avery Sample", "https://simon.rochester.edu/faculty/avery-sample"),
        ("Blake Example", "https://simon.rochester.edu/programs/phd/marketing/faculty/blake-example")]
