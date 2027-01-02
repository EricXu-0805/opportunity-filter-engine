"""Rutgers Nutritional Sciences is read from the page its faculty list moved to."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import rutgers_faculty

PAGE = "https://nutrition.rutgers.edu/faculty"


def _card(name, title, login=None, description=""):
    image = f'<a class="image-link" href="/faculty/{login}"><img src="/photo.jpg"></a>' if login else ""
    more = (f'<div class="learn-more"><div class="f--field f--link"><a class="button--alt" '
            f'href="/faculty/{login}">View full profile</a></div></div>') if login else ""
    return (
        '<section class="cc--component-container cc--person-card"><div class="c--component c--person-card">'
        f'{image}<div class="text-container"><header class="title-location">'
        f'<div class="f--field f--sub-title"><h3>{name}</h3></div></header><div class="meta">'
        f'<div class="f--field f--text"><p class="title">{title}</p></div>'
        '<div class="f--field f--text"><p class="department"></p></div><div class="contact-meta">'
        '<div class="f--field f--text"><p class="phone"><strong>Phone</strong><a href="tel:5550100">555-0100</a></p></div>'
        f'<div class="f--field f--text"><p class="email"><strong>Email</strong>'
        f'<a href="mailto:{login or "office"}@example.edu">{login or "office"}@example.edu</a></p></div></div></div>'
        f"{description}{more}</div></div></section>")


def _about(inner):
    return f'<div class="f--field f--description">{inner}</div>'


def test_rutgers_nutrition_is_read_from_the_person_cards(monkeypatch):
    dept = next(d for d in rutgers_faculty.SCHOOL["departments"] if d["short"] == "NUTR")
    html = "<body><h2>Enter a Search Term</h2><main><h1>Department Faculty</h1>" + "".join([
        _card("Avery Q. Sample, Ph.D., R.D., F.A.N.D.", "Distinguished Professor, Department Chair", "asample",
              _about("<p>Research:<span> Example metabolism; sample vitamins</span></p>")),
        _card("Blake Example-Smith, Ph.D., M.S.", "Associate Professor of Samples, Extension Specialist", "bexample",
              _about("<p><em>Research:</em><span> Community samples</span></p>")),
        # The rank line runs on into a post held elsewhere.
        _card("Casey Placeholder, D.Phil.",
              "Professor of Samples &amp; Program Director, Rutgers       Post-doc/Instructor, Example University",
              "cplaceholder", _about("<p><em>Research: Glucose examples</em></p>")),
        _card("Devon Specimen, MS, RDN", "Assistant Teaching Professor"),
        _card("Ellis Office, Ph.D.", "Director of the Sample Program, Rutgers", "eoffice"),
        '<section class="cc--component-container cc--rich-text"><div class="f--field f--rich-text"><h2>Lecturers</h2>'
        '<p><a href="mailto:flecturer@example.edu">Finley Lecturer</a></p></div></section>',
        '<section class="cc--component-container cc--people-collection"><header class="title-header">'
        '<div class="f--field f--section-title"><h2>Emeritus Faculty</h2></div></header>',
        _card("Gray Retired, Ph.D.", "Professor", "gretired"),
        "</section></main></body>",
    ])
    asked = []

    def saved(url, **_kwargs):
        asked.append(url)
        return BeautifulSoup(html, "html.parser") if url == PAGE else None

    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    monkeypatch.setattr(ucb_common, "fetch_soup", saved)
    monkeypatch.setattr(faculty_graph, "_ACTIVE_COVERAGE", faculty_graph._new_coverage())
    specs = faculty_graph._scrape_directory(dept)

    assert asked == [PAGE] and dept["directory_url"] == PAGE
    assert [(s["name"], s["title"], s["url"], s["email"], s["research_areas"]) for s in specs] == [
        ("Avery Q. Sample", "Distinguished Professor, Department Chair", f"{PAGE}/asample",
         "asample@example.edu", "Example metabolism; sample vitamins"),
        ("Blake Example-Smith", "Associate Professor of Samples, Extension Specialist", f"{PAGE}/bexample",
         "bexample@example.edu", "Community samples"),
        ("Casey Placeholder", "Professor of Samples & Program Director", f"{PAGE}/cplaceholder",
         "cplaceholder@example.edu", "Glucose examples"),
        ("Devon Specimen", "Assistant Teaching Professor", PAGE, "office@example.edu", ""),
    ]
    coverage = faculty_graph._ACTIVE_COVERAGE
    assert coverage["classified_nonfaculty_rows"] == 1 and not coverage["unparsed_rows"]
