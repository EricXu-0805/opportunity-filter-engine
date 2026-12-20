"""Stanford's engineering and Doerr department sites changed their person cards; the rosters must still be read."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.stanford_faculty import SCHOOL


def _su_card(slug: str, name: str, title: str) -> str:
    return f"""
  <article class="su-card su-card--minimal" data-component-id="jumpstart_ui:card">
    <div class="su-person-photo node stanford-person entity-reference label-hidden">
      <div class="media image field-media-image label-hidden"><img alt=""></div></div>
    <div class="su-card__contents">
      <h3 class="su-card__link"><a href="/people/{slug}">{name}</a></h3>
      {title}
    </div></article>"""


_SU_PAGE = f"""
<main>
  <h2>Professor</h2>{_su_card("avery-sample", "Avery Sample", "Professor of Mechanical Engineering and, by courtesy, of Bioengineering")}
  <h2>Assistant Professor</h2>{_su_card("blake-example", "Blake Example", "Assistant Professor of Mechanical Engineering")}
  {_su_card("casey-retired", "Casey Retired", "Professor of Mechanical Engineering, Emeritus")}
  <h2>Adjunct</h2>{_su_card("devon-adjunct", "Devon Adjunct", "Adjunct Professor")}
  <h2>Emeritus</h2>{_su_card("emery-former", "Emery Former", "Professor")}
  <h2>In Memoriam</h2>{_su_card("finley-late", "Finley Late", "Professor")}
  <a href="?page=1">Load More People</a>
</main>
"""

_SU_PAGE_2 = f"""
<main>
  <h2>By Courtesy</h2>{_su_card("gray-courtesy", "Gray Courtesy", "Professor of Chemistry and, by courtesy, of Mechanical Engineering")}
</main>
"""


def _sdss_card(slug: str, name: str, title: str) -> str:
    return f"""
  <div class="sdss-person-card group min-w-0">
    <a href="/people/{slug}" aria-label="{name}" class="block">
      <div class="sdss-person-card__media sdss-card__media"><div class="sdss-person-card__img" role="img"></div></div>
      <h4 class="sdss-person-card__name sdss-card__title">{name}</h4>
      <p class="sdss-person-card__title">{title}</p>
    </a></div>"""


_SDSS_PAGE = f"""
<main><h2>People</h2><div class="grid">
  {_sdss_card("avery-sample", "Avery Sample", "Professor of Earth System Science")}
  {_sdss_card("blake-example", "Blake Example", "Assistant Professor of Earth System Science")}
  {_sdss_card("casey-retired", "Casey Retired", "Professor of Earth System Science, Emeritus")}
</div></main>
"""


def _read(monkeypatch, short: str, pages: dict[str, str]):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    asked = []

    def fetch(url, **_kwargs):
        asked.append(url)
        page = pages.get(url.removeprefix(dept["scrape"]["url"]))
        return BeautifulSoup(page, "html.parser") if page is not None else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    specs = faculty_graph._scrape_directory(dept)
    rows = [faculty_graph._normalize(SCHOOL, dept, s) for s in specs]
    return dept, asked, [r for r in rows if r]


@pytest.mark.parametrize("short", ["ME", "BIOE", "AA", "MSE", "CHEME", "CEE", "MSANDE", "BIOCHEM", "MCP"])
def test_engineering_cards_are_read_with_the_rank_the_card_states(monkeypatch, short):
    dept, _asked, rows = _read(monkeypatch, short, {"": _SU_PAGE, "?page=1": _SU_PAGE_2})
    site = dept["directory_url"].split("/people/")[0]
    read = [(r["pi_name"], r["metadata"]["faculty_title"], r["url"]) for r in rows]
    # The emeritus rank, and the cards under the Emeritus and In Memoriam headings, are not current faculty.
    assert read[:3] == [
        ("Avery Sample", "Professor of Mechanical Engineering and, by courtesy, of Bioengineering",
         f"{site}/people/avery-sample"),
        ("Blake Example", "Assistant Professor of Mechanical Engineering", f"{site}/people/blake-example"),
        ("Devon Adjunct", "Adjunct Professor", f"{site}/people/devon-adjunct"),
    ]
    assert [name for name, _title, _url in read[3:]] in ([], ["Gray Courtesy"])


@pytest.mark.parametrize("short", ["BIOE"])
def test_load_more_page_of_an_engineering_roster_is_read(monkeypatch, short):
    dept, asked, rows = _read(monkeypatch, short, {"": _SU_PAGE, "?page=1": _SU_PAGE_2})
    assert f"{dept['scrape']['url']}?page=1" in asked
    assert [r["pi_name"] for r in rows][-1] == "Gray Courtesy"


def test_materials_science_leaves_its_by_courtesy_page_unread_and_retires_nobody(monkeypatch):
    """Its second page lists only people other departments hold. A stored row
    of someone on that page is not retired for being on a page the unit skips."""
    from datetime import date

    from src.normalizers.deactivate_stale_faculty import deactivate_stale_faculty, finalize_unit_ledger

    dept = next(d for d in SCHOOL["departments"] if d["short"] == "MSE")
    pages = {"": _SU_PAGE, "?page=1": _SU_PAGE_2}
    asked = []

    def fetch(url, **_kwargs):
        asked.append(url)
        page = pages.get(url.removeprefix(dept["scrape"]["url"]))
        return BeautifulSoup(page, "html.parser") if page is not None else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    ledger: dict = {}
    read = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [dept]}, deep=True, unit_ledger=ledger)
    assert asked == [dept["scrape"]["url"]]
    assert [r["pi_name"] for r in read] == ["Avery Sample", "Blake Example", "Devon Adjunct"]
    courtesy = {"id": "faculty-stanford-mse-00000001", "pi_name": "Gray Courtesy", "source": SCHOOL["source"],
                "source_type": "faculty_research", "school": "stanford",
                "url": "https://mse.stanford.edu/people/gray-courtesy",
                "metadata": {"is_active": True, "last_seen_at": "2026-08-28T00:00:00"}}
    stored = [*read, courtesy]
    finalize_unit_ledger(ledger, stored, SCHOOL["source"])
    result = deactivate_stale_faculty(stored, {SCHOOL["source"]: ledger}, today=date(2026, 12, 3))
    assert result["newly_deactivated"] == 0 and courtesy["metadata"]["is_active"] is True
    assert ledger["mse"]["failure_reason"] == "known_partial_roster"


@pytest.mark.parametrize("short", ["ESYS", "ESOS", "EPS", "GEOPHYSICS", "OCEANS"])
def test_doerr_cards_are_read_and_an_emeritus_card_is_dropped(monkeypatch, short):
    dept, _asked, rows = _read(monkeypatch, short, {"": _SDSS_PAGE})
    site = dept["scrape"]["url"].split("/", 3)
    site = f"{site[0]}//{site[2]}"
    assert [(r["pi_name"], r["metadata"]["faculty_title"], r["url"]) for r in rows] == [
        ("Avery Sample", "Professor of Earth System Science", f"{site}/people/avery-sample"),
        ("Blake Example", "Assistant Professor of Earth System Science", f"{site}/people/blake-example"),
    ]


def test_earth_system_science_is_read_where_its_site_serves_the_roster_now(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "ESYS")
    # The site serves the roster here now; its old address redirects.
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: BeautifulSoup(
        _SDSS_PAGE, "html.parser") if url == "https://earthsystemscience.stanford.edu/faculty/" else None)
    rows = [faculty_graph._normalize(SCHOOL, dept, s) for s in faculty_graph._scrape_directory(dept)]
    assert [(r["pi_name"], r["metadata"]["faculty_title"], r["url"]) for r in rows if r] == [
        ("Avery Sample", "Professor of Earth System Science",
         "https://earthsystemscience.stanford.edu/people/avery-sample"),
        ("Blake Example", "Assistant Professor of Earth System Science",
         "https://earthsystemscience.stanford.edu/people/blake-example"),
    ]


def test_geophysics_is_read_where_its_site_serves_the_roster_now(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "GEOPHYSICS")
    page = f"""<main><h2>People</h2><div class="grid">
      {_sdss_card("avery-sample", "Avery Sample", "Professor of Geophysics")}
      {_sdss_card("casey-retired", "Casey Retired", "Professor of Geophysics, Emeritus")}
    </div></main>"""
    # The address stored before repeated two path segments and no longer answers.
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: BeautifulSoup(
        page, "html.parser") if url == "https://geophysics.stanford.edu/people/faculty/" else None)
    rows = [faculty_graph._normalize(SCHOOL, dept, s) for s in faculty_graph._scrape_directory(dept)]
    assert [(r["pi_name"], r["metadata"]["faculty_title"], r["url"]) for r in rows if r] == [
        ("Avery Sample", "Professor of Geophysics", "https://geophysics.stanford.edu/people/avery-sample"),
    ]


def test_an_environmental_social_sciences_card_keeps_the_id_its_person_was_first_stored_under():
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "ESOS")
    ids = {faculty_graph._normalize(SCHOOL, dept, {"name": page_name, "url": "https://x.example.edu/p"})["id"]
           for page_name in dept.get("id_names") or {}}
    # Stored on 2026-06-29. The page dropped a middle name and a second row was minted on 2026-08-28.
    assert ids == {"faculty-stanford-esos-fb3969d1"}


def _dlcl_card(name: str, link: str, rank: str = "Professor", *, heading: str = "h3") -> str:
    return f"""
    <div class="hb-card">
      <div class="views-field-title"><{heading}><a href="{link}">{name}</a></{heading}></div>
      <div class="views-field-field-hs-person-title"><div class="field-content">{rank}</div></div>
    </div>"""


@pytest.mark.parametrize(("short", "slug"), [
    ("FRENCHITAL", "french-and-italian"),
    ("COMPLIT", "comparative-literature"),
    ("GERMAN", "german-studies"),
    ("SLAVIC", "slavic-languages-and-literatures"),
    ("IBERLAC", "iberian-and-latin-american-cultures"),
])
def test_dlcl_reads_only_the_departments_faculty_section(monkeypatch, short, slug):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    page = f"""
    <h2>Departments</h2>{_dlcl_card("Other People", "/people/faculty")}
    <h2>Faculty</h2>
    {_dlcl_card("Avery Example", "/people/avery-example", "Professor of German and, by courtesy, of History")}
    {_dlcl_card("Blake Sample", "https://dlcl.stanford.edu/people/blake-sample", "Assistant Professor")}
    {_dlcl_card("Another Person", "https://example.org/people/not-stanford")}
    {_dlcl_card("Research Interests", "/research/topic")}
    <h2>Faculty by Courtesy</h2>{_dlcl_card("Ali Other", "/people/ali-other")}
    <h2>Emeriti Faculty</h2>{_dlcl_card("Devon Retired", "/people/devon-retired", heading="h4")}
    <h2>Graduate Students</h2>{_dlcl_card("Lee Learner", "/people/lee-learner")}"""
    dept, asked, rows = _read(monkeypatch, short, {"": page})
    assert asked == [f"https://dlcl.stanford.edu/departments/{slug}/{slug}-people"]
    assert [r["pi_name"] for r in rows] == ["Avery Example", "Blake Sample"]
    assert rows[0]["url"] == "https://dlcl.stanford.edu/people/avery-example"
    assert rows[1]["metadata"]["faculty_title"] == "Assistant Professor"
    assert all(r["id"].startswith(f"faculty-stanford-{short.lower()}-") for r in rows)
    assert dept["roster_is_partial"] is True


@pytest.mark.parametrize("rank", [
    "", "Senior Lecturer", "Visiting Professor", "Professor Emerita",
    "Adjunct Professor, Iberian and Latin American Cultures, Autumn 2026 and Spring 2027",
])
def test_dlcl_requires_an_eligible_rank_even_in_the_faculty_section(monkeypatch, rank):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    _, _, rows = _read(monkeypatch, "IBERLAC", {
        "": "<h2>Faculty</h2>" + _dlcl_card("Avery Example", "/people/avery-example", rank)})
    assert not rows


def test_dlcl_without_a_faculty_heading_is_not_an_empty_authoritative_roster(monkeypatch):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    dept, _, rows = _read(monkeypatch, "COMPLIT", {
        "": _dlcl_card("Avery Example", "/people/avery-example")})
    assert not rows
    assert dept["roster_is_partial"]
