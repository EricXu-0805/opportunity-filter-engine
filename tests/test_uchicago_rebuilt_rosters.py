"""UChicago's Harris directory and four Arts & Humanities rosters were rebuilt; they must still be read."""

import importlib
import json
import pkgutil
import warnings
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

import src.collectors.schools as schools
from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import uchicago_faculty
from src.collectors.schools.uchicago_faculty import SCHOOL
from src.normalizers.deactivate_stale_faculty import finalize_unit_ledger


def _fetcher(pages):
    def fetch(url, **_kwargs):
        page = pages.get(url)
        return BeautifulSoup(page, "html.parser") if page else None

    return fetch


def _tile(slug, name, subtitle):
    return f"""
  <div class="views-row"><div class="person-search-block">
    <div class="image-wrapper"><a href="/directory/{slug}"><picture><img alt="{name}"></picture></a></div>
    <div class="text-wrapper"><div class="block-text">
      <h2 class="no-tags"><a href="/directory/{slug}" target="_self">{name}</a></h2>
      <div class="bio-subtitle">{subtitle}</div></div></div></div></div>"""


_PAGER = '<nav class="pager"><a href="?page=0">Page 1</a><a href="?page=1">Page 2</a></nav>'
_FIRST = "<main><h1>Faculty</h1>" + "".join([
    _tile("avery-sample", "Avery  Sample", "Associate Professor in the Department of Examples and the College"),
    _tile("blake-retired", "Blake Retired", "Professor Emeritus in the Department of Examples and the College"),
    _tile("casey-fellow", "Casey Fellow", "Teaching Fellow in the Department of Examples and the College"),
    _tile("devon-teaching", "Devon Teaching", "Assistant Instructional Professor in the Department of Examples"),
    _tile("gray-lecturer", "Gray Lecturer", "Lecturer in the Department of Other Examples and the College"),
    _tile("harper-instructor", "Harper Instructor", "Instructor in the Department of Examples and the College"),
]) + _PAGER + "</main>"
_SECOND = "<main><h1>Faculty</h1>" + "".join([
    _tile("ellis-postdoc", "Ellis Postdoc", "Postdoctoral Researcher at the Rank of Instructor in the Department of Examples"),
    _tile("finley-second", "Finley Second", "Example Family Professor in the Department of Examples; and the College"),
]) + _PAGER + "</main>"


@pytest.mark.parametrize(("short", "url"), [
    ("TAPS", "https://taps.uchicago.edu/people/faculty-lecturers"),
    ("MUSI", "https://music.uchicago.edu/people/faculty-lecturers"),
    ("LING", "https://linguistics.uchicago.edu/people/linguistics-faculty-directory"),
    ("RLL", "https://rll.uchicago.edu/people/faculty-instructors"),
])
def test_humanities_views_cards_are_read_across_pages_and_the_ladder_still_applies(monkeypatch, short, url):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    monkeypatch.setattr(ucb_common, "fetch_soup", _fetcher({url: _FIRST, url + "?page=1": _SECOND}))
    specs = faculty_graph._scrape_directory(dept)
    host = url.split("/people/")[0]
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor in the Department of Examples and the College",
         f"{host}/directory/avery-sample"),
        ("Finley Second", "Example Family Professor in the Department of Examples; and the College",
         f"{host}/directory/finley-second"),
    ]


def test_a_card_whose_person_another_unit_holds_is_left_out_by_its_exact_profile_slug(monkeypatch):
    """The cards print no address, so nothing else could join such a card to the stored row."""
    url = "https://examples.uchicago.edu/people/faculty"
    dept = uchicago_faculty._views("EXAMPLES", "Department of Examples", ["Examples"], url, max_pages=3,
                                   held_elsewhere={"avery-sample": "faculty-uchicago-other-0000beef"})
    page = "<main>" + "".join([
        _tile("avery-sample", "Avery Sample", "Professor in the Department of Other Examples; Committee on Examples"),
        _tile("avery-sample-0", "Avery Sample", "Assistant Professor in the Department of Examples"),
        _tile("blake-example", "Blake Example", "Associate Professor in the Department of Examples"),
    ]) + "</main>"
    monkeypatch.setattr(ucb_common, "fetch_soup", _fetcher({url: page}))
    ledger: dict = {}
    rows = faculty_graph.fetch_and_normalize(dict(SCHOOL, departments=[dept]), deep=True, unit_ledger=ledger)
    assert [row["url"] for row in rows] == ["https://examples.uchicago.edu/directory/avery-sample-0",
                                            "https://examples.uchicago.edu/directory/blake-example"]
    # The held-back card is accounted for, so the unit can still retire a professor who left.
    finalize_unit_ledger(ledger, rows, "uchicago_faculty")
    assert ledger["examples"]["retirement_authorized"] is True


def test_every_card_left_to_another_unit_names_a_stored_row_of_that_other_unit():
    """An entry is profile slug -> the id of the row that holds the person, in every school that keeps such a list."""
    named, inactive = 0, []
    for module in pkgutil.iter_modules(schools.__path__):
        school = getattr(importlib.import_module(f"src.collectors.schools.{module.name}"), "SCHOOL", None)
        units = [d for d in (school or {}).get("departments", []) if (d.get("scrape") or {}).get("held_elsewhere")]
        if not units:
            continue
        shard = Path(__file__).parents[1] / "data/processed/shards" / f"{school['school_slug']}.json"
        stored = {row["id"]: row for row in json.loads(shard.read_text(encoding="utf-8"))}
        for dept in units:
            for holder in dept["scrape"]["held_elsewhere"].values():
                named += 1
                unit = f"{school['school_slug']}/{dept['short']}"
                # A refresh retires or archives a published row and never deletes
                # its id, so no data pull request can break these two.
                assert holder in stored, f"{unit}: {holder} is not a stored id"
                assert not holder.startswith(f"faculty-{school['id_prefix']}-{dept['short'].lower()}-"), (
                    f"{unit}: {holder} is the unit's own row, which the held-back card would never re-read")
                if (stored[holder].get("metadata") or {}).get("is_active") is False:
                    inactive.append(f"{unit} -> {holder}")
    assert named
    if inactive:
        # A refresh can retire a holder, so this is reported and never asserted:
        # the person is then listed nowhere until the entry is taken off the list.
        warnings.warn(f"{len(inactive)} held-back card(s) name a row that is no longer active: {inactive}", stacklevel=1)


def _row(slug, name, kind, job):
    return f"""
  <div class="views-row">
    <div class="views-field views-field-field-headshot"><div class="field-content">
      <a href="/directory/{slug}"><img alt="Headshot of {name}"></a></div></div>
    <div class="views-field views-field-field-profile-type"><div class="field-content">{kind}</div></div>
    <div class="views-field views-field-title"><span class="field-content"><a href="/directory/{slug}">{name}</a></span></div>
    <div class="views-field views-field-field-job-title"><div class="field-content">{job}</div></div>
    <div class="views-field views-field-field-policy-area"><div class="field-content"></div></div></div>"""


_HARRIS = '<main><div class="directory2026">' + "".join([
    _row("avery-sample", "Avery Sample", "Faculty", "Assistant Professor"),
    _row("blake-example", "Blake Example", "Faculty", "Example Family Professor; Director, Example Institute"),
    _row("casey-associate", "Casey Associate", "Faculty", "Senior Research Associate"),
    _row("devon-retired", "Devon Retired", "Faculty", "Example Distinguished Service Professor Emeritus"),
    _row("ellis-lecturer", "Ellis Lecturer", "Lecturer", "Lecturer"),
    _row("finley-visitor", "Finley Visitor", "Visiting Academic", "Visiting Professor"),
    _row("gray-staff", "Gray Staff", "Staff", "Director of Examples"),
    _row("harper-student", "Harper Student", "PhD Student", "PhD Student"),
]) + "</div></main>"


def test_harris_directory_rows_are_read_and_only_ladder_faculty_kept(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "HARRIS")
    url = "https://harris.uchicago.edu/directory"
    # The directory now ignores ?page=N and serves the whole list again.
    monkeypatch.setattr(ucb_common, "fetch_soup", _fetcher({url: _HARRIS, url + "?page=1": _HARRIS, url + "?page=2": _HARRIS}))
    specs = faculty_graph._scrape_directory(dept)
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Assistant Professor", url + "/avery-sample"),
        ("Blake Example", "Example Family Professor; Director, Example Institute", url + "/blake-example"),
    ]


def test_harris_leaves_the_person_the_corpus_keeps_under_physics_to_the_physics_row(monkeypatch):
    """The corpus archived this person's Harris row under the Physics one; a card read here would undo that."""
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "HARRIS")
    slug_of = {holder: slug for slug, holder in dept["scrape"]["held_elsewhere"].items()}
    assert "faculty-uchicago-phys-e110a4d1" in slug_of
    url = "https://harris.uchicago.edu/directory"
    page = '<main><div class="directory2026">' + "".join([
        _row(slug_of["faculty-uchicago-phys-e110a4d1"], "Avery Sample", "Faculty", "Example Distinguished Service Professor"),
        _row("blake-example", "Blake Example", "Faculty", "Assistant Professor"),
    ]) + "</div></main>"
    monkeypatch.setattr(ucb_common, "fetch_soup", _fetcher({url: page}))
    assert [s["url"] for s in faculty_graph._scrape_directory(dept)] == [url + "/blake-example"]
