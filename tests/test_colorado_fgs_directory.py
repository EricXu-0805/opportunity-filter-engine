"""Colorado College moved FGS faculty and staff onto one People page."""
from datetime import date

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import coloradocollege_faculty as cc
from src.normalizers import deactivate_stale_faculty as stale

_ROSTER = "https://www.coloradocollege.edu/academics/dept/feministandgenderstudies/people/index.html"
_PROFILE = "https://www.coloradocollege.edu/basics/contact/directory/people/"
_FGS = {
    "faculty-coloradocollege-fgs-f347f3ab": ("Nadia Guessous", "guessous_nadia", "Associate Professor"),
    "faculty-coloradocollege-fgs-e812f77e": ("Heidi R. Lewis", "lewis_heidi-r", "Professor"),
    "faculty-coloradocollege-fgs-72c3e51d": ("Rushaan Kumar", "kumar_rushaan", "Associate Professor, Chair"),
}
_SWST = "faculty-coloradocollege-swst-aad897f1"


def _card(name, slug, rank):
    return f"""
    <div class="panel-body">
      <div class="panel-title"><a href="{_PROFILE}{slug}.html">{name}</a><em>she/her</em></div>
      <div class="text-muted depts">{rank}</div>
      <div class="email"><a href="mailto:{slug}@coloradocollege.edu">Email</a></div>
    </div>"""


def test_combined_page_preserves_fgs_and_southwest_studies_ids(monkeypatch):
    depts = [d for d in cc.SCHOOL["departments"] if d["short"] in ("FGS", "SWST")]
    monkeypatch.setattr(cc, "SCHOOL", {**cc.SCHOOL, "departments": depts})
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    joint = _card("Joana Chavez", "chavez_joana", "Assistant Professor")
    pages = {
        next(d["directory_url"] for d in depts if d["short"] == "SWST"): joint,
        _ROSTER: "<h2>Faculty</h2>" + "".join(_card(*p) for p in _FGS.values()) + joint
        + "<h2>Staff</h2>" + _card("Alex Example", "example_alex", "Academic Administrative Assistant"),
    }
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **kw: BeautifulSoup(pages[url], "html.parser"))
    ledger = {}
    with faculty_graph.run_start_ids(frozenset([*_FGS, _SWST])):
        rows = cc.fetch_and_normalize(deep=True, unit_ledger=ledger)
    assert {r["id"]: r["url"] for r in rows} == {
        **{rid: f"{_PROFILE}{slug}.html" for rid, (_, slug, _) in _FGS.items()},
        _SWST: f"{_PROFILE}chavez_joana.html",
    }
    assert len(rows) == 4
    assert ledger["fgs"]["live_roster_count"] == 4


def test_failed_combined_page_cannot_retire_stored_fgs_faculty(monkeypatch):
    dept = next(d for d in cc.SCHOOL["departments"] if d["short"] == "FGS")
    assert dept["directory_url"] == dept["scrape"]["url"] == _ROSTER
    monkeypatch.setattr(cc, "SCHOOL", {**cc.SCHOOL, "departments": [dept]})

    def missing(url, **kw):
        assert url == _ROSTER
        ucb_common._fetch_failed("http_404")
        return None

    monkeypatch.setattr(ucb_common, "fetch_soup", missing)
    ledger = {}
    assert cc.fetch_and_normalize(deep=True, unit_ledger=ledger) == []
    assert ledger["fgs"]["fetch_status"] == "failed"
    assert ledger["fgs"]["failure_reason"] == "http_404"
    source = cc.SCHOOL["source"]
    corpus = [{"id": rid, "source": source, "source_type": "faculty_research", "school": "coloradocollege",
               "department": dept["name"], "pi_name": name, "url": f"{_PROFILE}{slug}.html",
               "metadata": {"is_active": True, "last_seen_at": "2026-08-01"}}
              for rid, (name, slug, _) in _FGS.items()]
    stale.finalize_unit_ledger(ledger, corpus, source)
    assert not ledger["fgs"]["retirement_authorized"]
    result = stale.deactivate_stale_faculty(corpus, {source: ledger}, today=date(2026, 12, 22), dry_run=True)
    assert result["proposals"] == []
