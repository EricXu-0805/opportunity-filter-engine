"""Three NC State engineering departments are read from their one-page /group/faculty/ archive."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.ncsu_faculty import SCHOOL

_HOSTS = {"MAE": "mae.ncsu.edu", "MSE": "mse.ncsu.edu", "ISE": "ise.ncsu.edu"}


def _shielded(address, key=0x5A):
    return f"{key:02x}" + "".join(f"{ord(ch) ^ key:02x}" for ch in address)


def _card(host, name, slug, rank):
    payload = _shielded(f"{slug}@example.edu")
    return ('<div class="person-card"><div class="person-card__container"><div class="person-card__info-container">'
            f'<a class="name" href="https://{host}/people/{slug}/"> {name} </a><p class="title">{rank}</p>'
            f'<a class="email" href="/cdn-cgi/l/email-protection#{payload}">'
            f'<span class="__cf_email__" data-cfemail="{payload}">[email&#160;protected]</span></a>'
            '</div></div></div>')


def _read(monkeypatch, short, cards):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    dept = next(d for d in SCHOOL["departments"] if d["short"] == short)
    asked = []

    def saved(url, **_kwargs):
        asked.append(url)
        if url != f"https://{_HOSTS[short]}/group/faculty/":
            return None
        return BeautifulSoup("<main>" + cards + "</main>", "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", saved)
    return faculty_graph._scrape_directory(dept), asked


@pytest.mark.parametrize("short", sorted(_HOSTS))
def test_cards_are_read_from_the_one_group_page_with_their_shielded_addresses(monkeypatch, short):
    host = _HOSTS[short]
    specs, asked = _read(monkeypatch, short, (
        _card(host, "Avery Sample", "asample", "Assoc Professor")
        + _card(host, "Blake Example", "bexample", "Lecturer")))
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Assoc Professor", "asample@example.edu", f"https://{host}/people/asample/"),
        ("Blake Example", "Lecturer", "bexample@example.edu", f"https://{host}/people/bexample/")]
    assert asked == [f"https://{host}/group/faculty/"]


def test_a_department_head_and_a_professor_who_is_dean_for_postdoctoral_affairs_are_kept(monkeypatch):
    host = _HOSTS["MAE"]
    specs, _ = _read(monkeypatch, "MAE", (
        _card(host, "Avery Sample", "asample", "Interim Department Head")
        + _card(host, "Blake Example", "bexample",
                "Distinguished Professor and Associate Dean for Graduate Programs and Postdoctoral Affairs")))
    assert [s["name"] for s in specs] == ["Avery Sample", "Blake Example"]


def test_an_endowed_chair_whose_card_states_no_professor_rank_is_kept(monkeypatch):
    host = _HOSTS["ISE"]
    specs, _ = _read(monkeypatch, "ISE", (
        _card(host, "Avery Sample", "asample",
              "Sample Distinguished Chair in Example Research and Director of Example Research")
        + _card(host, "Blake Example", "bexample", "Director of Undergraduate Programs")))
    assert [s["name"] for s in specs] == ["Avery Sample"]


def test_emeritus_adjunct_unpaid_and_non_faculty_cards_are_left_out(monkeypatch):
    host = _HOSTS["MSE"]
    specs, _ = _read(monkeypatch, "MSE", (
        _card(host, "Avery Sample", "asample", "Asst Teaching Professor")
        + _card(host, "Blake Example", "bexample", "Professor Emeritus")
        + _card(host, "Casey Placeholder", "cplaceholder", "Adjunct Professor")
        + _card(host, "Devon Specimen", "dspecimen", "Visiting Assistant Professor")
        + _card(host, "Emery Standin", "estandin", "Unpaid Faculty All Ranks")
        + _card(host, "Finley Dummy", "fdummy", "Dean Emeritus")
        + _card(host, "Gray Mockup", "gmockup", "Dean, College of Samples")
        + _card(host, "Harper Filler", "hfiller", "Postdoctoral Research Scholar")
        + _card(host, "Indigo Proxy", "iproxy", "Academic Advisor/Coordinator")
        + _card(host, "Jules Token", "jtoken", "Graduate Student")
        + _card(host, "Kit Sampler", "ksampler", "Associate Faculty")))
    assert [s["name"] for s in specs] == ["Avery Sample"]
