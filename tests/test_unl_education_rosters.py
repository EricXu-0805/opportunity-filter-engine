"""Nebraska's Education and Human Sciences pages write the rank in a <p>, the other hosts in a <span>."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.unl_faculty import SCHOOL

_EDUCATION = ["SECD", "CYAF", "TLTE", "NHS", "EDPS", "EDAD", "TMFD"]


def _card(name, slug, rank, tag):
    title = f'<{tag} itemprop="jobTitle">{rank}</{tag}>' if rank else ""
    return (f'<div class="unlcms-teaser-person" data-uid="{slug}">'
            f'<a class="dcf-card-link" itemprop="name" href="/person/{slug}/"> <span>{name}</span> </a>'
            f'{title}<address><a href="mailto:{slug}@example.edu">{slug}@example.edu</a></address></div>')


def _read(monkeypatch, short, page):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: (
        BeautifulSoup("<main>" + page + "</main>", "html.parser") if url == dept["directory_url"] else None))
    return faculty_graph._scrape_directory(dept)


@pytest.mark.parametrize("short", _EDUCATION)
def test_a_rank_written_in_a_paragraph_is_read(monkeypatch, short):
    specs = _read(monkeypatch, short, _card("Avery Sample", "avery-sample", "Associate Professor", "p"))
    assert [(s["name"], s["title"], s["email"]) for s in specs] == [
        ("Avery Sample", "Associate Professor", "avery-sample@example.edu")]


@pytest.mark.parametrize("short", ["SECD", "MATH"])
def test_a_rank_written_in_a_span_is_still_read(monkeypatch, short):
    specs = _read(monkeypatch, short, _card("Avery Sample", "avery-sample", "Professor", "span"))
    assert [(s["name"], s["title"]) for s in specs] == [("Avery Sample", "Professor")]


@pytest.mark.parametrize("tag", ["p", "span"])
def test_staff_and_cards_without_a_rank_are_still_left_out(monkeypatch, tag):
    page = (_card("Avery Sample", "avery-sample", "Lecturer", tag)
            + _card("Blake Example", "blake-example", "Administrative Associate", tag)
            + _card("Casey Placeholder", "casey-placeholder", "", tag))
    assert [s["name"] for s in _read(monkeypatch, "SECD", page)] == ["Avery Sample"]
