"""USC's Rossier School of Education lists its faculty on one WordPress page of teaser cards."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.usc_faculty import SCHOOL

_URL = "https://rossier.usc.edu/faculty-research/directory"


def _card(name, slug, rank):
    return (f'<div class="faculty-teaser"><a href="{_URL}/{slug}/"><div class="image"><img alt=""/></div>'
            f'<div class="copy"><h2 class="name">{name}</h2><div class="title"><p>{rank}</p></div></div></a></div>')


def _read(monkeypatch, cards):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "EDUC")
    asked = []

    def saved(url, **_kwargs):
        asked.append(url)
        return BeautifulSoup('<main><div class="directory-grid">' + cards + "</div></main>", "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", saved)
    return faculty_graph._scrape_directory(dept), asked


def test_a_teaser_card_is_read_from_the_one_page(monkeypatch):
    specs, asked = _read(monkeypatch, _card("Avery Sample", "avery-sample", "Associate Professor of Education"))
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor of Education", f"{_URL}/avery-sample/")]
    assert asked == [_URL]


def test_adjunct_part_time_and_retired_cards_are_left_out(monkeypatch):
    specs, _ = _read(monkeypatch, (
        _card("Avery Sample", "avery-sample", "Professor of Clinical Education")
        + _card("Blake Example", "blake-example", "Adjunct Assistant Professor")
        + _card("Casey Placeholder", "casey-placeholder", "Part-Time Senior Lecturer")
        + _card("Devon Specimen", "devon-specimen", "Emeriti/Retired")
        + _card("Emery Standin", "emery-standin", "Master Lecturer")))
    assert [s["name"] for s in specs] == ["Avery Sample"]
