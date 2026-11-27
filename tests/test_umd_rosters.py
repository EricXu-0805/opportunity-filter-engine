"""Maryland's journalism, public health, astronomy and entomology rosters moved to the campus person element; Biology moved its roster."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.umd_faculty import SCHOOL


def _grid_person(slug: str, name: str, title: str) -> str:
    # merrill, sph: the name is plain text and the profile link is a call to action
    return f"""
  <umd-element-person class="umd-shell-person-grid-helper" data-display="block">
    <img slot="image" alt="">
    <p slot="name">{name}</p>
    <p slot="job-title">{title}</p>
    <p slot="actions"><umd-element-call-to-action slot="actions">
      <a href="/people/{slug}" target="_self">View Profile <span class="sr-only">for {name}</span></a>
    </umd-element-call-to-action></p>
  </umd-element-person>"""


def _list_person(slug: str, name: str, title: str) -> str:
    # astro, ento: the name is the profile link
    return f"""
  <umd-element-person display="block">
    <img slot="image" alt="">
    <a href="/people/{slug}" slot="name">{name}</a>
    <p slot="job-title">{title}<br></p>
  </umd-element-person>"""


def _people(card) -> str:
    return (card("avery-sample", "Avery Sample", "Associate Professor")
            + card("blake-retired", "Blake Retired", "Professor Emeritus")
            + card("casey-visitor", "Casey Visitor", "Visiting Assistant Professor")
            + card("devon-adjunct", "Devon Adjunct", "Adjunct Lecturer")
            + card("emery-staff", "Emery Staff", "Director of Communications"))


def _read(monkeypatch, short: str, pages: dict[str, str]):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    monkeypatch.setitem(dept["scrape"], "profile_enrich", None)  # the profile pass is not under test
    asked = []

    def fetch(url, **_kwargs):
        asked.append(url)
        page = pages.get(url.removeprefix(dept["scrape"]["url"]))
        return BeautifulSoup(page, "html.parser") if page is not None else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    rows = [faculty_graph._normalize(SCHOOL, dept, s) for s in faculty_graph._scrape_directory(dept)]
    site = "/".join(dept["scrape"]["url"].split("/")[:3])
    return site, asked, [(r["pi_name"], r["metadata"]["faculty_title"], r["url"]) for r in rows if r]


@pytest.mark.parametrize("short", ["JOUR", "SPH"])
def test_grid_person_elements_are_read_and_staff_emeriti_and_visitors_dropped(monkeypatch, short):
    site, _asked, read = _read(monkeypatch, short, {"": f"<main>{_people(_grid_person)}</main>"})
    assert read == [("Avery Sample", "Associate Professor", f"{site}/people/avery-sample")]


@pytest.mark.parametrize("short", ["ASTR", "ENTM"])
def test_list_person_elements_are_read_and_emeriti_and_visitors_dropped(monkeypatch, short):
    site, _asked, read = _read(monkeypatch, short, {"": f"<main>{_people(_list_person)}</main>"})
    # These two pages are already filtered to faculty, so their gate only drops ranks.
    assert read == [("Avery Sample", "Associate Professor", f"{site}/people/avery-sample"),
                    ("Emery Staff", "Director of Communications", f"{site}/people/emery-staff")]


def test_public_health_pager_is_followed_to_its_last_page(monkeypatch):
    def page(n: int) -> str:
        pager = "".join(f'<a href="?page={m}">{m + 1}</a>' for m in range(29))
        return f'<main>{_grid_person(f"person-{n}", f"Avery Sample{chr(65 + n % 26)}{chr(97 + n // 26)}", "Professor")}<nav>{pager}</nav></main>'

    pages = {"" if n == 0 else f"?page={n}": page(n) for n in range(29)}
    _site, asked, read = _read(monkeypatch, "SPH", pages)
    assert len(read) == 29 and read[-1][2].endswith("/people/person-28")


def test_biology_is_read_from_the_people_page_filtered_to_faculty(monkeypatch):
    card = """
  <div class="team-block team-teaser-1"><div class="team-content">
    <div class="team-name"><a href="/people/{slug}">{name}</a></div>
    <div class="team-job"><div class="field field--name-field-team-position field__items">
      <div class="field__item">{title}</div></div></div>
    <div><div class="field field--name-field-team-email field--type-email field__item">
      <a href="mailto:{slug}@example.edu">{slug}@example.edu</a></div></div>
  </div></div>"""
    page = "<main>" + card.format(slug="asample", name="Avery Sample", title="Assistant Professor") + card.format(
        slug="bretired", name="Blake Retired", title="Professor Emeritus") + "</main>"
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "BIOL")
    monkeypatch.setitem(dept["scrape"], "profile_enrich", None)
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: BeautifulSoup(page, "html.parser"))
    rows = [faculty_graph._normalize(SCHOOL, dept, s) for s in faculty_graph._scrape_directory(dept)]
    assert [(r["pi_name"], r["metadata"]["faculty_title"], r["url"], r["contact_email"]) for r in rows if r] == [
        ("Avery Sample", "Assistant Professor", "https://biology.umd.edu/people/asample", "asample@example.edu")]
    assert dept["scrape"]["url"] == dept["directory_url"] == (
        "https://biology.umd.edu/people?field_bio_people_types_target_id=848")
