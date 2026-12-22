"""Rendered A&S directories now include programs outside the two legacy rosters."""

import json
import re
from datetime import UTC, date, datetime

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import vanderbilt_faculty as vu
from src.normalizers import deactivate_stale_faculty as stale
from src.normalizers.vanderbilt_profiles import MERGED_DIRECTORY_PROFILES as PROFILES

_FRIT = "https://as.vanderbilt.edu/romance-languages/people/faculty/"
_THTR = "https://as.vanderbilt.edu/cinema-media-arts-theatre/people/faculty/"
_HOLLY = "https://as.vanderbilt.edu/romance-languages/bio/holly-tucker/"
_HANNAH = "https://as.vanderbilt.edu/cinema-media-arts-theatre/bio/hannah-chalman/"


def _card(name, url, title="Professor"):
    return f"""
    <li class="people-list__list-item js-people-directory-list-item js-pagination-item">
      <div class="people-list__image"><a class="people-list__img-link" href="{url}"></a></div>
      <div class="people-list__name-and-departments">
        <h4 class="people-list__name filter-target__name"><a href="{url}">{name}</a></h4>
        <p class="people-list__primary-title">{title}</p>
        <p class="people-list__profile-cta"><a href="{url}">View profile</a></p>
      </div>
    </li>"""


def _group(cards, container="Faculty", heading="Faculty"):
    return f"""
    <div class="people-directory js-people-directory" data-container="{container}">
      <div class="people-directory__results-controls"><h2 class="people-directory__heading">{heading}</h2></div>
      <ul class="people-list__list js-people-directory-list js-pagination-items">{cards}</ul>
    </div>"""


@pytest.fixture
def pages(monkeypatch):
    depts = [d for d in vu.SCHOOL["departments"] if d["short"] in {"FRIT", "THTR"}]
    for dept in depts:
        monkeypatch.setitem(dept["scrape"]["profile_enrich"], "throttle", 0)
    monkeypatch.setattr(vu, "SCHOOL", {**vu.SCHOOL, "departments": depts})
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda *a, **k: pytest.fail("unexpected static request"))
    responses = {_FRIT: None, _THTR: None}

    def render(url, **kwargs):
        if url not in responses:
            pytest.fail(f"unreviewed URL or unscheduled profile read: {url}")
        if url in {_FRIT, _THTR}:
            assert "li.people-list__list-item" in kwargs["expect_selector"]
        else:
            assert kwargs["bounded"]
        page = responses[url]
        return BeautifulSoup(page, "html.parser") if isinstance(page, str) else page

    monkeypatch.setattr(faculty_graph, "_render_soup", render)
    return responses


def test_primary_groups_preserve_the_reviewed_ids_and_rank_evidence(pages):
    titles = {
        "Holly Tucker": "Professor of Romance Languages, Cultures, and Diasporas<br>Mellon Foundation Chair",
        "Hannah Chalman": "Assistant Professor of the Practice of Cinema, Media Arts, and Theatre",
        "Krista Knight": "Writer in Residence of Cinema, Media Arts, and Theatre",
        "Christin Essin": "Chair of the Department of Gender and Sexuality Studies",
    }

    def cards(url):
        return "".join(_card(p.name, p.url, titles.get(p.name, "Senior Lecturer"))
                       for p in PROFILES.values() if p.directory_url == url)

    for dept in vu.SCHOOL["departments"]:
        enrich = dept["scrape"]["profile_enrich"]
        assert enrich["render"] and enrich["always"]
        pattern = enrich["profile_url_re"]
        for p in PROFILES.values():
            assert bool(re.match(pattern, p.url)) == (p.directory_url == dept["directory_url"])
            assert not re.match(pattern, p.url + "?redirect") and not re.match(pattern, p.old_url)
            pages[p.url] = None
    pages[_FRIT] = _group(cards(_FRIT))
    pages[_THTR] = _group(cards(_THTR), "cma-theatre-faculty", "Primary Faculty")
    ledger = {}
    with faculty_graph.run_start_ids(frozenset(PROFILES)):
        rows = vu.fetch_and_normalize(unit_ledger=ledger)
    assert len(rows) == 24
    assert {r["id"]: (r["pi_name"], r["url"], r["department"]) for r in rows} == {
        rid: (p.name, p.url, p.department) for rid, p in PROFILES.items()
    }
    assert PROFILES["faculty-vanderbilt-frit-c601201f"].old_name == "Robert Barsky"
    assert PROFILES["faculty-vanderbilt-frit-c601201f"].name == "Robert Franklin Barsky"
    assert PROFILES["faculty-vanderbilt-frit-2268415f"].url == _HOLLY
    assert PROFILES["faculty-vanderbilt-thtr-3037e100"].url == _HANNAH
    assert {key: entry["live_roster_count"] for key, entry in ledger.items()} == {"frit": 15, "thtr": 9}
    for row in rows:
        assert row["contact_email"] is None and row["application"]["contact_method"] == "website"
        metadata = row["metadata"]
        assert metadata["verification_scope"] == "directory"
        assert "contact_verified_at" not in metadata
        observation = metadata["faculty_title_observation"]
        assert observation["source"] == PROFILES[row["id"]].directory_url
        assert observation["profile"] == row["url"]
        assert observation["title"] == titles.get(row["pi_name"], "Senior Lecturer").replace("<br>", " ")
        assert row["title"].startswith("Prof. ") == ("Professor" in observation["title"])


def test_group_name_url_rank_and_unit_must_all_match(pages):
    holly = _card("Holly Tucker", _HOLLY)
    hannah = _card("Hannah Chalman", _HANNAH)
    pages[_FRIT] = (
        _group(holly, "Emeriti", "Faculty") + _group(holly, "Faculty", "Secondary Faculty")
        + _group(hannah + _card("Holly Tucker", _HOLLY + "?other=1")
                 + _card("Robert Franklin Barsky", _HOLLY)
                 + _card("Holly Tucker", _HOLLY, "Professor Emerita")
                 + _card("Holly Tucker", _HOLLY, "Program Coordinator")
                 + _card("Holly Tucker", _HOLLY, "")
                 + _card("Another Person", _HOLLY.replace("holly-tucker", "another-person")))
    )
    pages[_THTR] = _group(hannah, "cma-theatre-faculty", "Emeritus Faculty")
    assert vu.fetch_and_normalize() == []


def test_missing_or_partial_directory_never_authorizes_departure(pages):
    pages[_FRIT] = _group(_card("Holly Tucker", _HOLLY))
    pages[_HOLLY] = None
    ledger = {}
    assert [r["id"] for r in vu.fetch_and_normalize(unit_ledger=ledger)] == ["faculty-vanderbilt-frit-2268415f"]
    assert ledger["thtr"]["fetch_status"] == "failed"
    assert ledger["thtr"]["failure_reason"] == "rendered_directory_unavailable"
    assert stale.unit_identity_completeness(ledger["frit"]) == (False, "known_partial_roster")
    source = vu.SCHOOL["source"]
    corpus = [{"id": rid, "source": source, "source_type": "faculty_research", "school": "vanderbilt",
               "department": p.department, "pi_name": p.name, "url": p.url,
               "metadata": {"is_active": True, "last_seen_at": "2026-08-01"}} for rid, p in PROFILES.items()]
    stale.finalize_unit_ledger(ledger, corpus, source)
    assert all(not e["retirement_authorized"] for e in ledger.values())
    result = stale.deactivate_stale_faculty(corpus, {source: ledger}, today=date(2026, 12, 22), dry_run=True)
    assert result["proposals"] == []


def _profile(name="Holly Tucker", mail="fixture.user@vanderbilt.edu", final=_HOLLY):
    page = BeautifulSoup(f"""
    <div class="topper-profile__text">
      <h1 class="topper-profile__name">{name}</h1>
      <div class="topper-profile__contact"><a href="mailto:{mail}">Email</a></div>
    </div><footer><a href="mailto:other.person@vanderbilt.edu">Email</a></footer>""", "html.parser")
    page._ofe_requested_url, page._ofe_final_url = _HOLLY, final
    page._ofe_observed_at = datetime.now(UTC).isoformat()
    return page


@pytest.mark.parametrize("changes", [
    {"name": "Another Person"}, {"final": _HANNAH}, {"mail": "fixture.user@example.org"},
    {"mail": "office@vanderbilt.edu"}, {"mail": ""}, {"final": None},
])
def test_profile_contact_requires_named_current_page_and_personal_address(pages, changes):
    pages[_FRIT] = _group(_card("Holly Tucker", _HOLLY))
    pages[_HOLLY] = _profile(**changes)
    row, = vu.fetch_and_normalize()
    assert row["contact_email"] is None
    assert row["application"]["contact_method"] == "website"
    assert "contact_verified_at" not in row["metadata"]
    if "name" in changes or "final" in changes:
        assert row["metadata"]["verification_scope"] == "directory"


def test_routine_refresh_binds_independent_proof_and_keeps_its_date_on_read_failure(pages, monkeypatch, tmp_path):
    pages[_FRIT] = _group(_card("Holly Tucker", _HOLLY))
    pages[_HOLLY] = _profile()
    verified, = vu.fetch_and_normalize()
    proof = ucb_common.record_contact_claim(verified)
    assert proof["contact_email"] == "fixture.user@vanderbilt.edu"
    assert proof["metadata"]["contact_source_url"] == _HOLLY
    assert proof["metadata"]["contact_verified_at"] == pages[_HOLLY]._ofe_observed_at
    pages[_HOLLY] = None
    listing, = vu.fetch_and_normalize()
    assert listing["contact_email"] is None
    path = tmp_path / "processed.json"
    monkeypatch.setattr(ucb_common, "PROCESSED_FILE", path)
    path.write_text(json.dumps([verified]))
    assert vu.merge_into_processed([listing]) == (0, 1)
    stored, = json.loads(path.read_text())
    assert ucb_common.record_contact_claim(stored) == proof
    assert stored["application"]["contact_method"] == "email"

    for bad_profile in (_profile(name="Another Person"), _profile(final=_HANNAH), _profile(mail="")):
        pages[_HOLLY] = bad_profile
        path.write_text(json.dumps([verified]))
        vu.merge_into_processed(vu.fetch_and_normalize())
        rejected, = json.loads(path.read_text())
        assert rejected["contact_email"] is None

    pages[_HOLLY] = None
    expired = {**stored, "metadata": {**stored["metadata"], "contact_verified_at": "2000-01-01T00:00:00+00:00"}}
    old_url = "https://as.vanderbilt.edu/french-italian/bio/tucker-holly"
    stored.update(url=old_url, source_url=old_url)
    stored["metadata"]["contact_source_url"] = old_url
    for previous in (expired, stored, {**stored, "metadata": {"is_active": True}}):
        path.write_text(json.dumps([previous]))
        assert vu.merge_into_processed(vu.fetch_and_normalize()) == (0, 1)
        updated, = json.loads(path.read_text())
        assert updated["url"] == _HOLLY and updated["contact_email"] is None
        assert "contact_verified_at" not in updated["metadata"]
        assert updated["application"]["contact_method"] == "website"


def test_exhausted_profile_budget_keeps_only_the_directory_observation(monkeypatch, pages):
    pages[_FRIT] = _group(_card("Holly Tucker", _HOLLY))
    render = faculty_graph._render_soup

    def last_read(url, **kwargs):
        soup = render(url, **kwargs)
        monkeypatch.setattr(faculty_graph, "_source_budget_spent", lambda **kw: True)
        return soup

    monkeypatch.setattr(faculty_graph, "_render_soup", last_read)
    row, = vu.fetch_and_normalize()
    assert row["url"] == _HOLLY and row["metadata"]["verification_scope"] == "directory"
    assert row["contact_email"] is None
