"""Yale Physics, Classics and Spanish & Portuguese list their faculty as YaleSites reference cards."""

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


def _read(monkeypatch, short, cards):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: (
        BeautifulSoup('<main><ul class="card-collection__cards">' + cards + "</ul></main>", "html.parser")
        if url == dept["directory_url"] else None))
    return faculty_graph._scrape_directory(dept)


@pytest.mark.parametrize(("short", "host"), [("PHYS", "physics"), ("CLSS", "classics"), ("SPAN", "span-port")])
def test_a_reference_card_is_read(monkeypatch, short, host):
    specs = _read(monkeypatch, short, _card("Avery Sample", "avery-sample", "Associate Professor of Sample Studies"))
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor of Sample Studies", "avery-sample@example.edu",
         f"https://{host}.yale.edu/profile/avery-sample")]


@pytest.mark.parametrize("short", ["PHYS", "CLSS", "SPAN"])
def test_a_card_that_leads_with_an_office_takes_its_rank_from_the_line_under_it(monkeypatch, short):
    page = (_card("Avery Sample", "avery-sample", "Chair of Sample Studies", "Professor of Sample Studies")
            + _card("Blake Example", "blake-example", "Language Program Director", "Senior Lector I")
            + _card("Casey Placeholder", "casey-placeholder", "Lecturer", "Presidential Fellow"))
    assert [(s["name"], s["title"]) for s in _read(monkeypatch, short, page)] == [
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
    assert [s["name"] for s in _read(monkeypatch, short, page)] == ["Avery Sample"]


def test_spanish_reads_one_page_for_everyone_and_keeps_only_cards_that_state_a_rank(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "SPAN")
    assert dept["directory_url"] == dept["scrape"]["url"] == "https://span-port.yale.edu/all-of-us"
    # A student or staff card left blank states no rank to judge by.
    page = _card("Avery Sample", "avery-sample", "Senior Lector I") + _card("Blake Blank", "blake-blank", "")
    assert [s["name"] for s in _read(monkeypatch, "SPAN", page)] == ["Avery Sample"]
    assert [s["name"] for s in _read(monkeypatch, "CLSS", page)] == ["Avery Sample", "Blake Blank"]
