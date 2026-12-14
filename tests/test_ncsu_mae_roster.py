"""NC State Mechanical and Aerospace Engineering lists everyone as person cards over /people/page/N/."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.ncsu_faculty import SCHOOL

_URL = "https://mae.ncsu.edu/people/"


def _card(name, slug, rank):
    return ('<div class="person-card"><div class="person-card__container"><div class="person-card__info-container">'
            f'<a class="name" href="{_URL}{slug}/"> {name} </a><p class="title">{rank}</p>'
            f'<a class="email" href="mailto:{slug}@example.edu">{slug}@example.edu</a></div></div></div>')


def _read(monkeypatch, pages):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "MAE")
    asked = []

    def saved(url, **_kwargs):
        asked.append(url)
        cards = pages.get(url)
        return None if cards is None else BeautifulSoup("<main>" + cards + "</main>", "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", saved)
    return faculty_graph._scrape_directory(dept), asked


def test_person_cards_are_read_across_the_pages(monkeypatch):
    specs, asked = _read(monkeypatch, {
        _URL: _card("Avery Sample", "asample", "Assoc Professor"),
        f"{_URL}page/2/": _card("Blake Example", "bexample", "Lecturer"),
        f"{_URL}page/3/": _card("Casey Placeholder", "cplaceholder", "Asst Teaching Professor")})
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Assoc Professor", "asample@example.edu", f"{_URL}asample/"),
        ("Blake Example", "Lecturer", "bexample@example.edu", f"{_URL}bexample/"),
        ("Casey Placeholder", "Asst Teaching Professor", "cplaceholder@example.edu", f"{_URL}cplaceholder/")]
    assert asked[:3] == [_URL, f"{_URL}page/2/", f"{_URL}page/3/"]


def test_staff_students_and_emeriti_are_left_out_and_an_office_does_not_drop_a_professor(monkeypatch):
    specs, _ = _read(monkeypatch, {_URL: (
        _card("Avery Sample", "asample",
              "Distinguished Professor and Associate Dean for Graduate Programs and Postdoctoral Affairs")
        + _card("Blake Example", "bexample", "Postdoctoral Research Scholar")
        + _card("Casey Placeholder", "cplaceholder", "Professor Emeritus")
        + _card("Devon Specimen", "dspecimen", "Graduate Student")
        + _card("Emery Standin", "estandin", "Unpaid Faculty All Ranks")
        + _card("Finley Dummy", "fdummy", "Academic Advisor/Coordinator"))})
    assert [s["name"] for s in specs] == ["Avery Sample"]
