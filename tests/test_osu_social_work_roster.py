"""Ohio State Social Work moved its faculty page to BUX cards; the roster must still be read."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.osu_faculty import SCHOOL

_URL = "https://csw.osu.edu/people/our-faculty/"


def _card(name, title, slug):
    return (
        '<div class="wp-block-column"><div class="card-faculty">'
        '<div class="bux-card" role="group" aria-roledescription="Card">'
        f'<div class="bux-card__image"><a class="bux-card__image-link" href="/people/our-faculty/{slug}">'
        '<img class="bux-image" alt="Headshot"></a></div>'
        f'<div class="bux-card__content"><h2 class="bux-card__heading"><span>{name}</span>'
        '<span class="bux-card__heading-icon" aria-hidden="true"></span></h2>'
        f'<div class="bux-card__subtitle">{title}</div>'
        '<div class="bux-card__body">A short biography paragraph.</div></div>'
        f'<div class="bux-card__cta"><a class="bux-card__link" href="/people/our-faculty/{slug}">'
        '<span class="bux-card__link__text">View profile</span></a></div></div></div></div>')


_PAGE = (
    '<main><div class="wp-block-columns bux-grid">'
    + _card("Sample, Avery, PhD", "Associate Professor", "sample-avery-phd")
    + _card("Example, Blake, PhD, LISW-S", "Assistant Clinical Professor", "example-blake")
    + _card("Retired, Casey, PhD", "Professor Emeritus", "retired-casey")
    + _card("Visitor, Devon", "Visiting Assistant Professor", "visitor-devon")
    + _card("Office, Gray", "Program Coordinator", "office-gray")
    + '</div><h2>Related News</h2>'
    '<div class="bux-card"><div class="bux-card__content"><h2 class="bux-card__heading">'
    '<span>College Welcomes Students</span></h2></div>'
    '<div class="bux-card__cta"><a class="bux-card__link" href="/news/welcome">Read</a></div></div></main>'
)


def test_faculty_cards_are_read_and_the_ladder_still_applies(monkeypatch):
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "CSW")
    # The old address only redirects here.
    monkeypatch.setattr(ucb_common, "fetch_soup",
                        lambda url, **_kwargs: BeautifulSoup(_PAGE, "html.parser") if url == _URL else None)
    specs = faculty_graph._scrape_directory(dept)
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor", "https://csw.osu.edu/people/our-faculty/sample-avery-phd"),
        ("Blake Example", "Assistant Clinical Professor", "https://csw.osu.edu/people/our-faculty/example-blake"),
    ]
    assert dept["directory_url"] == _URL
