"""Three NC State engineering departments list everyone as person cards over /people/page/N/."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.ncsu_faculty import SCHOOL

_HOSTS = {"MAE": "mae.ncsu.edu", "MSE": "mse.ncsu.edu", "ISE": "ise.ncsu.edu"}


def _card(url, name, slug, rank, address=True):
    link = f'<a class="email" href="mailto:{slug}@example.edu">{slug}@example.edu</a>' if address else ""
    return ('<div class="person-card"><div class="person-card__container"><div class="person-card__info-container">'
            f'<a class="name" href="{url}{slug}/"> {name} </a><p class="title">{rank}</p>{link}</div></div></div>')


def _read(monkeypatch, short, pages):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    asked = []

    def saved(url, **_kwargs):
        asked.append(url)
        cards = pages.get(url)
        return None if cards is None else BeautifulSoup("<main>" + cards + "</main>", "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", saved)
    return faculty_graph._scrape_directory(dept), asked


@pytest.mark.parametrize("short", sorted(_HOSTS))
def test_person_cards_are_read_across_the_pages(monkeypatch, short):
    url = f"https://{_HOSTS[short]}/people/"
    specs, asked = _read(monkeypatch, short, {
        url: _card(url, "Avery Sample", "asample", "Assoc Professor"),
        f"{url}page/2/": _card(url, "Blake Example", "bexample", "Lecturer"),
        f"{url}page/3/": _card(url, "Casey Placeholder", "cplaceholder", "Asst Teaching Professor")})
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Assoc Professor", "asample@example.edu", f"{url}asample/"),
        ("Blake Example", "Lecturer", "bexample@example.edu", f"{url}bexample/"),
        ("Casey Placeholder", "Asst Teaching Professor", "cplaceholder@example.edu", f"{url}cplaceholder/")]
    assert asked[:3] == [url, f"{url}page/2/", f"{url}page/3/"]


def test_staff_students_and_emeriti_are_left_out_and_an_office_does_not_drop_a_professor(monkeypatch):
    url = f"https://{_HOSTS['MAE']}/people/"
    specs, _ = _read(monkeypatch, "MAE", {url: (
        _card(url, "Avery Sample", "asample",
              "Distinguished Professor and Associate Dean for Graduate Programs and Postdoctoral Affairs")
        + _card(url, "Blake Example", "bexample", "Postdoctoral Research Scholar")
        + _card(url, "Casey Placeholder", "cplaceholder", "Professor Emeritus")
        + _card(url, "Devon Specimen", "dspecimen", "Graduate Student")
        + _card(url, "Emery Standin", "estandin", "Unpaid Faculty All Ranks")
        + _card(url, "Finley Dummy", "fdummy", "Academic Advisor/Coordinator"))})
    assert [s["name"] for s in specs] == ["Avery Sample"]


def test_an_advisory_board_member_who_is_a_professor_elsewhere_is_left_out(monkeypatch):
    url = f"https://{_HOSTS['ISE']}/people/"
    specs, _ = _read(monkeypatch, "ISE", {url: (
        _card(url, "Avery Sample", "asample", "Associate Professor")
        + _card(url, "Blake Example", "bexample", "School Chair and Professor, Another University", address=False)
        + _card(url, "Casey Placeholder", "cplaceholder", "Vice President of Manufacturing", address=False))})
    assert [s["name"] for s in specs] == ["Avery Sample"]
