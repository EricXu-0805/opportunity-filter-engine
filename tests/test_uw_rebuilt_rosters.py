"""UW's directory-item department rosters and the Evans School directory were rebuilt; they must still be read."""

import copy
from datetime import date

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.uw_faculty import SCHOOL
from src.normalizers.deactivate_stale_faculty import deactivate_stale_faculty, finalize_unit_ledger


def _dept(short):
    return next(d for d in SCHOOL["departments"] if d["short"] == short)


def _scrape(monkeypatch, short, pages):
    def fetch(url, **_kwargs):
        page = pages.get(url)
        return BeautifulSoup(page, "html.parser") if page else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    return faculty_graph._scrape_directory(_dept(short))


def _item(slug, name, title, tags=()):
    tag_list = "".join(f'<li class="tags__list-item"><a class="tags__link" href="/fields/x">{t}</a></li>' for t in tags)
    return f"""
  <div class="thin-top-border-gray views-row"><div class="directory-item__wrapper"><div class="directory-item">
    <div class="directory-item__content"><div class="directory-item__photo"><img alt="{name}"></div>
      <div><h2 class="directory-item__name"><a href="/people/{slug}" hreflang="und">{name}</a></h2>
        <strong class="directory-item__title">{title}</strong></div></div>
    <div class="directory-item__info"><div class="text-content">
      <a href="mailto:{slug}@example.edu">{slug}@example.edu</a> / <a href="tel:5550100">555-0100</a></div></div>
    <div class="directory-item__tags"><div class="tags"><ul class="tags__list">{tag_list}</ul></div></div>
  </div></div></div>"""


_CARDS = "<main><h2>People</h2>" + "".join([
    _item("avery-sample", "Avery Sample", "Associate Professor", ["Sample Studies", "Example Theory"]),
    _item("blake-example", "Blake Example", "Professor Adjunct Professor, Examples"),
    _item("casey-retired", "Casey Retired", "Professor Emeritus"),
]) + ('<div class="views-element-container"><div class="photo-directory view view-id-people'
      ' view-display-id-attachment_emeriti"><header><h2>Emeriti Faculty</h2></header>'
      + _item("harper-former", "Harper Former", "Professor of Examples") + "</div></div></main>")
_SECOND = "<main><h2>People</h2>" + _item("devon-teaching", "Devon Teaching", "Associate Teaching Professor") + "</main>"


@pytest.mark.parametrize(("short", "second"), [
    ("SCAND", None), ("GERM", None),
    ("SPHSC", "https://sphsc.washington.edu/people/teaching-professors-lecturers"),
])
def test_directory_item_cards_are_read_and_emeriti_dropped(monkeypatch, short, second):
    url = _dept(short)["directory_url"]
    specs = _scrape(monkeypatch, short, {url: _CARDS, second: _SECOND})
    host = url.split("/people/")[0]
    expected = [
        ("Avery Sample", "Associate Professor", "avery-sample@example.edu", f"{host}/people/avery-sample"),
        ("Blake Example", "Professor Adjunct Professor, Examples", "blake-example@example.edu",
         f"{host}/people/blake-example"),
    ]
    if second:
        expected.append(("Devon Teaching", "Associate Teaching Professor", "devon-teaching@example.edu",
                         f"{host}/people/devon-teaching"))
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == expected
    assert specs[0]["keywords"] == ["Sample Studies", "Example Theory"]


def test_speech_and_hearing_asks_for_no_profile_page_on_the_monthly_profile_pass(monkeypatch):
    """The rebuilt profile pages hold no research field beyond the tags the roster card already carries."""
    dept = _dept("SPHSC")
    pages = {dept["directory_url"]: _CARDS, "https://sphsc.washington.edu/people/teaching-professors-lecturers": _SECOND}
    asked = []

    def fetch(url, **_kwargs):
        asked.append(url)
        return BeautifulSoup(pages[url], "html.parser") if url in pages else None

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", True)
    specs = faculty_graph._scrape_directory(dept)
    # Two of the three cards read carry no tag, so a profile pass would have asked for their pages.
    assert [bool(s["keywords"]) for s in specs] == [True, False, False]
    assert asked == list(pages)


def _table(heading, rows):
    body = "".join(
        f'<tr><td class="views-field views-field-field-last-name"><a href="https://amath.washington.edu/people/{slug}">'
        f'{name}</a> </td><td class="views-field views-field-field-job-title">{title} </td></tr>'
        for slug, name, title in rows)
    return (f'<div><h2>{heading}</h2><div class="views-element-container"><table class="cols-2">'
            f"<thead><tr><th>Name</th><th>Title</th></tr></thead><tbody>{body}</tbody></table></div></div>")


def test_applied_mathematics_reads_cards_and_affiliate_tables_but_not_emeritus_or_memorial_tables(monkeypatch):
    url = "https://amath.washington.edu/people/faculty"
    page = (_CARDS
            + _table("Emeritus Faculty", [("ellis-former", "Former, Ellis", "Professor Emerita")])
            + _table("Affiliate Professors", [("finley-affiliate", "Affiliate, Finley Q", "Affiliate Professor, Example Lab")])
            + _table("In Memoriam", [("gray-remembered", "Remembered, Gray", "Professor, Joint with Examples")]))
    specs = _scrape(monkeypatch, "AMATH", {url: page})
    assert [(s["name"], s["title"], s["url"]) for s in specs] == [
        ("Avery Sample", "Associate Professor", "https://amath.washington.edu/people/avery-sample"),
        ("Blake Example", "Professor Adjunct Professor, Examples", "https://amath.washington.edu/people/blake-example"),
        ("Finley Q Affiliate", "Affiliate Professor, Example Lab", "https://amath.washington.edu/people/finley-affiliate"),
    ]


def _person(slug, name, title):
    return f"""
  <article class="person-card"><a class="person-card__photo-link" href="https://evans.uw.edu/profile/{slug}/"></a>
    <div class="person-card__body"><div class="person-card__header">
      <h2 class="person-card__name"><a href="https://evans.uw.edu/profile/{slug}/">{name}</a></h2></div>
      <p class="person-card__title">{title}</p>
      <div class="person-card__contact"><span class="person-card__contact-item">Example Hall, 100</span>
        <a class="person-card__contact-item person-card__contact-email" href="mailto:{slug}@example.edu">
          {slug}@example.edu</a></div></div></article>"""


def test_evans_faculty_facet_is_read_across_its_pages(monkeypatch):
    url = "https://evans.uw.edu/about/directory/?_profile_type=01-evans-school-faculty"
    grid = '<main><div class="fwp-template"><div class="person-directory__grid">{}</div></div></main>'
    specs = _scrape(monkeypatch, "Evans", {
        url: grid.format(_person("avery-sample", "Avery Sample", "Assistant Professor")),
        url + "&_paged=2": grid.format(_person("blake-example", "Blake Example", "Example Endowed Professor")),
    })
    assert [(s["name"], s["title"], s["email"], s["url"]) for s in specs] == [
        ("Avery Sample", "Assistant Professor", "avery-sample@example.edu", "https://evans.uw.edu/profile/avery-sample/"),
        ("Blake Example", "Example Endowed Professor", "blake-example@example.edu",
         "https://evans.uw.edu/profile/blake-example/"),
    ]


def test_evans_keeps_a_stored_professor_listed_when_the_second_facet_page_is_not_read(monkeypatch):
    """The facet prints no pager links, so a failed page 2 reads like the end of the roster."""
    url = "https://evans.uw.edu/about/directory/?_profile_type=01-evans-school-faculty"
    first = ('<main><div class="fwp-template"><div class="person-directory__grid">'
             + _person("avery-sample", "Avery Sample", "Assistant Professor") + "</div></div></main>")
    monkeypatch.setattr(ucb_common, "fetch_soup",
                        lambda page, **_kwargs: BeautifulSoup(first, "html.parser") if page == url else None)
    ledger: dict = {}
    read = faculty_graph.fetch_and_normalize(dict(SCHOOL, departments=[_dept("Evans")]), deep=True, unit_ledger=ledger)
    assert [row["pi_name"] for row in read] == ["Avery Sample"]
    on_page_two = copy.deepcopy(read[0])
    on_page_two.update(id="faculty-uw-evans-0000beef", pi_name="Blake Example",
                       url="https://evans.uw.edu/profile/blake-example/", contact_email="blake-example@example.edu")
    on_page_two["metadata"]["last_seen_at"] = "2026-09-09T00:00:00"
    corpus = [*read, on_page_two]
    finalize_unit_ledger(ledger, corpus, "uw_faculty")
    result = deactivate_stale_faculty(corpus, {"uw_faculty": ledger}, today=date(2026, 12, 5))
    assert on_page_two["metadata"]["is_active"] is not False
    assert not result["newly_deactivated"]
