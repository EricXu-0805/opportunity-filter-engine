"""Listings that link one profile under /index%2ephp/… in some weeks store it in the plain spelling."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import mit_faculty, ucsb_faculty, upenn_faculty, yale_faculty


def _som(link):
    return ('<article class="node-teaser--faculty"><h3 class="node-teaser__heading">'
            f'<a href="{link}">Avery Sample</a></h3>'
            '<div class="node-teaser__professional-title">Professor of Finance</div></article>')


def _bcs(link):
    return ('<article class="node--type-people-faculty"><div class="person-name">'
            f'<a href="{link}">Avery Sample</a></div>'
            '<div class="field--name-field-primary-job-title">Professor</div></article>')


def _frit(link):
    return ('<div class="views-view-responsive-grid__item-inner"><div class="views-field-nothing">'
            f'<h3><a href="{link}">Avery Sample</a></h3></div>'
            '<div class="views-field-field-title">Professor</div></div>')


def _music(link):
    return ('<div class="node--type-people node--view-mode-teaser"><div class="group-right">'
            '<h2>Avery Sample</h2><div class="field--name-field-position">Professor</div></div>'
            f'<div class="node-readmore"><a href="{link}">Read more</a></div></div>')


def _gse(link):
    return ('<div class="people_list_item"><h2>'
            f'<a href="{link}"><span class="people_list_item_name_link_label">Avery Sample</span></a></h2>'
            '<div class="people_list_item_job_title">Professor</div></div>')


_UNITS = {
    "som": (yale_faculty, "SOM", _som, "https://som.yale.edu/faculty-research/faculty-directory/avery-sample"),
    "bcs": (mit_faculty, "BCS", _bcs, "https://bcs.mit.edu/directory/avery-sample"),
    "frit": (ucsb_faculty, "FRIT", _frit, "https://frit.ucsb.edu/people/avery-sample"),
    "music": (ucsb_faculty, "MUS", _music, "https://music.ucsb.edu/people/faculty/avery-sample"),
    "gse": (upenn_faculty, "GSE", _gse, "https://www.gse.upenn.edu/faculty/avery-sample"),
}

_CASES = [
    ("som", "/faculty-research/faculty-directory/avery-sample"),
    ("som", "/index%2Ephp/faculty-research/faculty-directory/avery-sample"),
    # As the listing linked 73 profiles in the read of 2026-12-02; it answers 404.
    ("som", "/index%2Ephp/index%252Ephp/faculty-research/faculty-directory/avery-sample"),
    ("bcs", "/directory/avery-sample"),
    ("bcs", "/index%2ephp/directory/avery-sample"),
    ("frit", "/people/avery-sample"),
    ("frit", "/index%2Ephp/people/avery-sample"),
    ("music", "/people/faculty/avery-sample"),
    ("music", "/index%2ephp/people/faculty/avery-sample"),
    ("music", "/index.php/people/faculty/avery-sample"),
    ("gse", "/faculty/avery-sample"),
    ("gse", "/index%2ephp/faculty/avery-sample"),
]


@pytest.mark.parametrize(("unit", "link"), _CASES)
def test_a_profile_link_is_stored_in_the_plain_spelling(monkeypatch, unit, link):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    school, short, card, stored = _UNITS[unit]
    dept = next(d for d in school.SCHOOL["departments"] if d["short"] == short)
    page = "<main>" + card(link) + "</main>"
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: (
        BeautifulSoup(page, "html.parser") if url == dept["directory_url"] else None))
    assert [(s["name"], s["url"]) for s in faculty_graph._scrape_directory(dept)] == [("Avery Sample", stored)]


def test_the_rule_is_no_units_own(monkeypatch):
    # Houston's electrical engineers were stored as /index%2Ephp/index%252Ephp/faculty/…, a 404.
    # "/index.php/" is a real part of other sites' profile addresses (Penn Medicine's faculty app).
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    dept = {"short": "EX", "name": "Department of Examples", "majors": ["Physics"],
            "directory_url": "https://ex.example.edu/people",
            "scrape": {"url": "https://ex.example.edu/people",
                       "selectors": {"card": "li", "name": "a", "link": "a", "title": "i"}}}
    links = {
        "/index%2Ephp/index%252Ephp/faculty/avery-sample": "/faculty/avery-sample",
        "https://ex.example.edu/index%2ephp/faculty/blake-example?tab=1": "/faculty/blake-example?tab=1",
        "/apps/index.php/g1/p2": "/apps/index.php/g1/p2",
        "/faculty/reindex%2ephp-notes/casey-person": "/faculty/reindex%2ephp-notes/casey-person",
        "/faculty/index%2ephp": "/faculty/index%2ephp",
    }
    page = "<ul>" + "".join(
        f'<li><a href="{link}">{name}</a><i>Professor</i></li>' for link, name in zip(
            links, ["Avery Sample", "Blake Example", "Casey Person", "Dana Person", "Eden Person"], strict=True)) + "</ul>"
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: (
        BeautifulSoup(page, "html.parser") if url == dept["directory_url"] else None))
    assert [s["url"] for s in faculty_graph._scrape_directory(dept)] == [
        "https://ex.example.edu" + link for link in links.values()]


def test_a_listing_read_for_its_links_alone_gives_the_plain_spelling(monkeypatch):
    page = '<a href="/index%2ephp/people/avery-sample">Avery Sample</a><a href="/people/avery-sample">More</a>'
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: BeautifulSoup(page, "html.parser"))
    assert faculty_graph._sitemap_collect({"list_pages": ["https://ex.example.edu/people"], "include": "/people/"}) == [
        "https://ex.example.edu/people/avery-sample"]


def test_a_path_that_only_contains_the_words_is_left_alone(monkeypatch):
    # UCSB Music's own rule takes a plain /index.php/ off as well; it reads whole segments.
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    school, short, card, _stored = _UNITS["music"]
    dept = next(d for d in school.SCHOOL["departments"] if d["short"] == short)
    page = "<main>" + card("/people/faculty/reindex.php-notes/avery-sample") + "</main>"
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: (
        BeautifulSoup(page, "html.parser") if url == dept["directory_url"] else None))
    assert [s["url"] for s in faculty_graph._scrape_directory(dept)] == [
        "https://music.ucsb.edu/people/faculty/reindex.php-notes/avery-sample"]
