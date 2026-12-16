"""Georgia's Warnell School lists everyone on one portal grid; faculty cards carry the class."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.uga_faculty import SCHOOL

_URL = "https://warnell.uga.edu/about/directory/"


def _card(name, slug, rank, classes="faculty forestry"):
    return (f'<div class="element-item portal_item team_member box equalheight {classes}">'
            f'<div class="post_thumbnail"><a href="https://warnell.uga.edu/team-member/{slug}/"><img alt=""/></a></div>'
            '<div class="post_info"><div class="inner"><h6 class="portal_title">'
            f'<a href="https://warnell.uga.edu/team-member/{slug}/"> {name} </a></h6>'
            f'<p class="job_title"> {rank}</p><div class="tm_info"><p class="email">'
            f'<a href="mailto:{slug}@example.edu">{slug}@example.edu</a></p>'
            '<p class="phone_number"><a href="tel:555-0100">555-0100</a></p></div></div></div></div>')


def _read(monkeypatch, cards):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "WARNELL")
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: (
        BeautifulSoup('<main><div class="grid portal">' + cards + "</div></main>", "html.parser")
        if url == _URL else None))
    return faculty_graph._scrape_directory(dept)


def test_a_faculty_card_on_the_grid_is_read(monkeypatch):
    specs = _read(monkeypatch, _card("Avery Sample", "avery-sample", "Associate Professor of Sample Soils"))
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor of Sample Soils", "avery-sample@example.edu",
         "https://warnell.uga.edu/team-member/avery-sample/")]


def test_staff_courtesy_emeritus_and_teaching_cards_are_left_out(monkeypatch):
    specs = _read(monkeypatch, (
        _card("Avery Sample", "avery-sample", "Professor of Sample Ecology")
        + _card("Blake Example", "blake-example", "Business Manager", "staff business-office")
        + _card("Casey Placeholder", "casey-placeholder", "Associate Professor, Sample Fisheries",
                "emeritus-faculty fisheries-aquatic-sciences")
        + _card("Devon Specimen", "devon-specimen", "Professor of Sample Policy",
                "faculty adjunct-courtesy-faculty")
        + _card("Emery Standin", "emery-standin", "Senior Lecturer")))
    assert [s["name"] for s in specs] == ["Avery Sample"]


def test_an_address_behind_cloudflare_email_protection_is_decoded(monkeypatch):
    key, address = 0x2B, "avery-sample@example.edu"
    payload = f"{key:02x}" + "".join(f"{ord(ch) ^ key:02x}" for ch in address)
    card = _card("Avery Sample", "avery-sample", "Professor of Sample Ecology").replace(
        f'<a href="mailto:{address}">{address}</a>',
        f'<a href="/cdn-cgi/l/email-protection#{payload}">'
        f'<span class="__cf_email__" data-cfemail="{payload}">[email&#160;protected]</span></a>')
    assert payload in card
    assert [s["email"] for s in _read(monkeypatch, card)] == [address]
