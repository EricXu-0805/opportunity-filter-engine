"""Department lists that were rebuilt or moved by 2027-01-02 and read nobody with the old settings:
Penn Physiology, Yale Medieval Studies, two Vassar programs, Stony Brook Linguistics, Chicago EALC.
Every person on these pages is invented."""

import re

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import sbu_faculty, uchicago_faculty, upenn_faculty, vassar_faculty, yale_faculty


def _unit(module, short):
    return next(d for d in module.SCHOOL["departments"] if d["short"] == short)


def _read(monkeypatch, dept, pages):
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    monkeypatch.setattr(faculty_graph.time, "sleep", lambda *_a: None)
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_k: (
        BeautifulSoup(f"<main>{pages[url]}</main>", "html.parser") if url in pages else None))
    return faculty_graph._scrape_directory(dept)


@pytest.mark.parametrize(("module", "short"), [(yale_faculty, "MDVL"), (uchicago_faculty, "EALC")])
def test_a_name_the_new_list_spells_another_way_keeps_its_id(module, short):
    def ident(dept, name):
        return faculty_graph._normalize(module.SCHOOL, dept, faculty_graph.faculty(name, url=dept["directory_url"]))["id"]

    dept = _unit(module, short)
    unpinned = {**dept, "id_names": {}}
    assert dept["id_names"]
    for today, stored in dept["id_names"].items():
        assert ident(dept, today) == ident(unpinned, stored) != ident(unpinned, today)


# ---- Penn Physiology: a grid of people where each card carries the facts ----

def _phgy_card(slug, name, title, terms, linked=True):
    heading = f'<a href="https://www.med.upenn.edu/physiol/people/{slug}/">{name}</a>' if linked else name
    return (f'<div class="vc_grid-item vc_clearfix vc_visible-item post-type-pendari_people"><a class="anchor-link" id="{slug}"></a>'
            '<div class="vc_grid-item-mini"><div class="main-pane"><div class="vc_gitem-zone vc_gitem-zone-c">'
            f'<div class="vc_custom_heading vc_gitem-post-data"><h3>{heading}</h3></div><div class="vc_gitem-align-left fields">'
            f'<div class="pendari-post-meta pendari_people_title"><span class="meta-item pendari_people_title-item">{title}</span></div>'
            f'<div class="pendari-post-meta pendari_people_email"><span class="meta-item pendari_people_email-item">{slug}@example.edu</span></div>'
            f'<div class="field post_categories">{"".join(f"<span class=term>{t}</span>" for t in terms)}</div></div>'
            '</div></div></div></div>')


def test_physiology_reads_rank_address_and_themes_off_the_card(monkeypatch):
    dept = _unit(upenn_faculty, "PHGY")
    url = "https://www.med.upenn.edu/physiol/faculty/"
    people = _read(monkeypatch, dept, {url: (
        '<h3>Filter By Research Focus</h3>'
        + _phgy_card("avery-sample", "Avery Sample, M.D., Ph.D.", "Professor, Chair", ["Signal Transduction", "Membrane Transport"])
        + _phgy_card("blake-example", "Blake Example, PhD", "Assistant Professor", ["Faculty"])
        + _phgy_card("casey-unlinked", "Casey Unlinked, Ph.D.", "Associate Professor", [], linked=False)
        + _phgy_card("devon-retired", "Devon Retired, Ph.D.", "Professor Emeritus", ["Signal Transduction"]))})
    base = "https://www.med.upenn.edu/physiol/people/"
    assert [(p["name"], p["title"], p["email"], p["url"], p["keywords"]) for p in people] == [
        ("Avery Sample", "Professor, Chair", "avery-sample@example.edu", base + "avery-sample/",
         ["Signal Transduction", "Membrane Transport"]),
        ("Blake Example", "Assistant Professor", "blake-example@example.edu", base + "blake-example/", []),
        ("Casey Unlinked", "Associate Professor", "casey-unlinked@example.edu", url, []),
    ]


# ---- Yale Medieval Studies: reference cards on a core and an affiliated page ----

def _yale_card(slug, name, rank, address=None):
    return ('<li class="reference-card"><div class="reference-card__content">'
            '<div class="reference-card__department"><div>Sample Studies</div></div>'
            f'<h2 class="reference-card__heading"><a class="reference-card__heading-link" href="https://samples.yale.edu/people/{slug}">{name}</a></h2>'
            f'<div class="reference-card__subheading"><div>{rank}</div></div><div class="reference-card__snippet"></div>'
            '<ul class="reference-card__contact"><li class="reference-card__contact-item">'
            f'<a class="reference-card__link" href="mailto:{address or slug + "@example.edu"}">Email</a></li></ul></div></li>')


def _yale_page(*cards):
    return ('<div class="card-collection" data-collection-type="grid" data-collection-source="profile">'
            f'<ul class="card-collection__cards">{"".join(cards)}</ul></div>')


def test_medieval_studies_reads_both_pages_and_no_address_that_is_somebody_elses(monkeypatch):
    dept = _unit(yale_faculty, "MDVL")
    wrong, = re.findall(r"href\$='/([^']+)'", dept["scrape"]["selectors"]["email"])
    elsewhere, = dept["scrape"]["held_elsewhere"]
    base = "https://medieval.yale.edu/people/"
    people = _read(monkeypatch, dept, {
        base + "core-faculty": _yale_page(
            _yale_card("avery-sample", "Avery Sample", "Professor of Examples"),
            _yale_card(wrong, "Blake Example", "Assistant Professor of Examples", "avery-sample@example.edu"),
            _yale_card(elsewhere, "Casey Elsewhere", "Senior Lector I", "avery-sample@example.edu"),
            _yale_card("devon-curator", "Devon Curator", "Curator; Example Library"),
            _yale_card("ellis-retired", "Ellis Retired", "Professor Emeritus of Examples"),
            _yale_card("finley-blank", "Finley Blank", "")),
        base + "affiliated-faculty": _yale_page(_yale_card("gray-affiliate", "Gray Affiliate", "Senior Lecturer of English")),
    })
    assert [(p["name"], p["title"], p["email"], p["url"].rsplit("/", 1)[1]) for p in people] == [
        ("Avery Sample", "Professor of Examples", "avery-sample@example.edu", "avery-sample"),
        ("Blake Example", "Assistant Professor of Examples", None, wrong),
        ("Gray Affiliate", "Senior Lecturer of English", "gray-affiliate@example.edu", "gray-affiliate"),
    ]


# ---- Vassar: the title field sits inside the link on two programs' pages ----

def _vassar_card(slug, name, title, heading, linked=True):
    field = f'<span class="field field--name-title field--type-string field--label-hidden">{name}</span>'
    name_html = f'<a href="/faculty/{slug}">{field}</a>' if linked else field
    return ('<article class="node node--faculty--teaser node--type-faculty node--view-mode-teaser clearfix">'
            '<div class="node__content clearfix"><div class="item__content">'
            f'<div>{f"<h3>{name_html}</h3>" if heading else name_html}</div><div class="faculty-title">{title}</div></div>'
            f'<div class="item__imageContainer"><div class="field--name-field-faculty-photo-media"><a href="/faculty/{slug}"><img alt=""></a></div></div>'
            '</div></article>')


@pytest.mark.parametrize(("short", "slug", "heading"), [
    ("AFRS", "africana-studies", True), ("INTL", "internationalstudies", False)])
def test_a_vassar_program_reads_the_name_inside_its_link(monkeypatch, short, slug, heading):
    people = _read(monkeypatch, _unit(vassar_faculty, short), {f"https://www.vassar.edu/{slug}/faculty": (
        "<h2>Steering Committee</h2>"
        + _vassar_card("averysample", "Avery Sample", "Assistant Professor of Examples", heading)
        + _vassar_card("blakeadjunct", "Blake Adjunct", "Adjunct Professor of Examples", heading)
        + _vassar_card("caseyunlinked", "Casey Unlinked", "Professor of Examples", heading, linked=False)
        + "<h2>Participating Faculty</h2>"
        + _vassar_card("devonexample", "Devon Example", "Lecturer in Examples", heading)
        + _vassar_card("ellisretired", "Ellis Retired", "Professor Emerita of Examples", heading))})
    assert [(p["name"], p["title"], p["url"]) for p in people] == [
        ("Avery Sample", "Assistant Professor of Examples", "https://www.vassar.edu/faculty/averysample"),
        ("Devon Example", "Lecturer in Examples", "https://www.vassar.edu/faculty/devonexample")]


# ---- Stony Brook Linguistics: one panel per tab, the retired on their own ----

def _sbu_card(slug, name, title, research="", linked=True):
    profile = f"https://www.stonybrook.edu/linguistics/people/people-individual-pages/{slug}"
    inner = f'<img class="dept-faculty-directory__image"><span class="dept-faculty-directory__name">{name}</span>'
    return ('<article class="dept-faculty-directory__card">'
            + (f'<a class="dept-faculty-directory__profile-link" href="{profile}">{inner}</a>' if linked else inner)
            + f'<p class="dept-faculty-directory__title">{title}</p>'
            '<p class="dept-faculty-directory__custom-line"><strong>Education:</strong> Ph.D., Example University</p>'
            + (f'<p class="dept-faculty-directory__custom-line"><strong>Research:</strong> {research}</p>' if research else "")
            + '<div class="dept-faculty-directory__contact">'
            f'<a class="dept-faculty-directory__contact-link dept-faculty-directory__contact-link--email" href="mailto:{slug}@example.edu">'
            '<span class="dept-faculty-directory__icon"></span></a></div></article>')


def test_linguistics_reads_every_tab_but_the_retired_one(monkeypatch):
    tabs = {
        "Linguistics Faculty": _sbu_card("avery.sample", "Avery Sample", "Professor &amp; Chair", "Sample syntax, example phonology"),
        "Tesol Faculty": _sbu_card("blake.example", "Blake Example", "Lecturer"),
        "Lecturers": _sbu_card("casey.unlinked", "Casey Unlinked", "Lecturer", linked=False),
        "Affiliated Faculty": _sbu_card("devon.affiliate", "Devon Affiliate", "Assistant Professor"),
        # No mark of it in the title: the tab alone says so.
        "Retired Faculty": _sbu_card("ellis.retired", "Ellis Retired", "Professor (retired)"),
    }
    url = "https://www.stonybrook.edu/linguistics/people/index.html"
    page = "".join(f'<button class="dept-faculty-directory__tab" id="tab-{n}">{tab}</button>' for n, tab in enumerate(tabs)) + "".join(
        f'<section class="dept-faculty-directory__panel" id="panel-{n}" role="tabpanel" aria-labelledby="tab-{n}">'
        f'<div class="dept-faculty-directory__grid">{cards}</div></section>' for n, cards in enumerate(tabs.values()))
    people = _read(monkeypatch, _unit(sbu_faculty, "LIN"), {url: page})
    profiles = "https://www.stonybrook.edu/linguistics/people/people-individual-pages/"
    assert [(p["name"], p["title"], p["email"], p["url"], p["research_areas"]) for p in people] == [
        ("Avery Sample", "Professor & Chair", "avery.sample@example.edu", profiles + "avery.sample", "Sample syntax, example phonology"),
        ("Blake Example", "Lecturer", "blake.example@example.edu", profiles + "blake.example", ""),
        ("Casey Unlinked", "Lecturer", "casey.unlinked@example.edu", url, ""),
        ("Devon Affiliate", "Assistant Professor", "devon.affiliate@example.edu", profiles + "devon.affiliate", ""),
    ]


# ---- Chicago EALC: a paged list that mixes professors and language teachers ----

def _ealc_card(slug, name, subtitle):
    return ('<div class="views-row"><div class="person-search-block">'
            f'<div class="image-wrapper"><a href="/directory/{slug}"><picture><img alt=""></picture></a></div>'
            f'<div class="text-wrapper"><div class="block-text"><h2 class="no-tags"><a href="/directory/{slug}">{name}</a></h2>'
            f'<div class="bio-subtitle">{subtitle}</div></div></div></div></div>')


def test_ealc_is_read_to_its_last_page_and_leaves_people_other_units_hold(monkeypatch):
    dept = _unit(uchicago_faculty, "EALC")
    url = ("https://ealc.uchicago.edu/department/department-east-asian-languages-and-civilizations/"
           "people/faculty-lecturers")
    pager = '<nav class="pager"><a href="?page=0">1</a><a href="?page=1">2</a></nav>'
    others = [_ealc_card(slug, f"Holder Elsewhere{chr(97 + n)}", "Professor in the Department of Other Examples")
              for n, slug in enumerate(dept["scrape"]["held_elsewhere"])]
    assert len(others) == 6
    past_the_end = "<h3>People by name</h3>" + pager
    people = _read(monkeypatch, dept, {
        url: "<h3>People by name</h3>" + "".join([
            _ealc_card("avery-sample", "Avery Sample", "Associate Professor in the Department of Examples and the College"),
            _ealc_card("blake-teaching", "Blake Teaching", "Senior Instructional Professor in the Department of Examples"),
            _ealc_card("casey-retired", "Casey Retired", "Professor Emeritus in the Department of Examples"),
            *others]) + pager,
        url + "?page=1": "".join([
            _ealc_card("devon-lecturer", "Devon Lecturer", "Lecturer in the Department of Examples"),
            _ealc_card("ellis-second", "Ellis Second", "Example Distinguished Service Professor in the Department of Examples")]) + pager,
        url + "?page=2": past_the_end, url + "?page=3": past_the_end})
    assert [(p["name"], p["url"]) for p in people] == [
        ("Avery Sample", "https://ealc.uchicago.edu/directory/avery-sample"),
        ("Ellis Second", "https://ealc.uchicago.edu/directory/ellis-second")]
