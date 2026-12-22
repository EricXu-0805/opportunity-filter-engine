"""Case Western's College of Arts and Sciences rosters after the December 2026
move to "bios" cards. Every person on these pages is invented."""

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph
from src.collectors.schools.casewestern_faculty import SCHOOL

DIRECTORY = "https://case.edu/artsci/about/faculty-and-staff-directory"
COLLEGE = "College of Arts and Sciences"


def unit(short):
    return next(u for u in SCHOOL["departments"] if u["short"] == short)


def bios(name, slug, positions=None):
    line = f'<p class="cwru-bios__positions">{positions}</p>' if positions else ""
    return ('<li class="cwru-bios__person"><div class="cwru-bios__photo"></div>'
            f'<div class="cwru-bios__body"><h3 class="cwru-bios__name"><a href="{DIRECTORY}/{slug}/">{name}</a></h3>'
            f'{line}<p>Email: <a href="mailto:{slug}@cw.example.edu">{slug}@cw.example.edu</a></p>'
            "<p>Phone: 555.0100</p></div></li>")


def bios_list(*cards):
    return ('<div class="cwru-bios"><h2 class="cwru-bios__heading">Faculty</h2>'
            f'<ul class="cwru-bios__list">{"".join(cards)}</ul></div>')


def cells(tag, classes, *values):
    return f'<div class="{classes}">' + "".join(f'<div class="{tag}">{v}</div>' for v in values) + "</div>"


def read(short, html, monkeypatch):
    monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                        lambda *_a, **_kw: BeautifulSoup(html, "html.parser"))
    dept = unit(short)
    rows = [faculty_graph._normalize(SCHOOL, dept, person) for person in faculty_graph._scrape_directory(dept)]
    return {row["pi_name"]: row for row in rows}


FACULTY = bios_list(
    bios("Ada Quill", "ada-quill", f"Professor, Department of Philosophy, {COLLEGE}"),
    bios("Ben Marsh", "ben-marsh", f"Faculty Director, Ethics Program, {COLLEGE}"),
    bios("Cy Dale", "cy-dale", f"Senior Instructor, Department of Philosophy, {COLLEGE}"),
    bios("Dee Frost", "dee-frost"),
    bios("Eve Lund", "eve-lund", f"Department Assistant, Department of Philosophy, {COLLEGE}"),
)


def test_a_grid_department_reads_the_new_cards_and_the_sections_it_kept(monkeypatch):
    kept = ("<h3>Secondary Faculty</h3>"
            + cells("directory-data", "directory-row directory-header", "Name", "Title", "Email", "Phone")
            + cells("directory-data", "directory-row", '<a href="/faculty/finn-hale/">Finn Hale</a>',
                    "Professor of Law", "finn.hale@cw.example.edu", "555.0101"))
    people = read("PHIL", FACULTY + kept, monkeypatch)

    # An instructor, a card that states no position and a staff card are not faculty rows.
    assert set(people) == {"Ada Quill", "Ben Marsh", "Finn Hale"}
    assert people["Ada Quill"]["url"].rstrip("/") == f"{DIRECTORY}/ada-quill"
    assert people["Ada Quill"]["contact_email"] == "ada-quill@cw.example.edu"
    assert people["Ada Quill"]["metadata"]["faculty_title"] == f"Professor, Department of Philosophy, {COLLEGE}"
    assert people["Ben Marsh"]["metadata"]["faculty_title"].startswith("Faculty Director")
    assert people["Finn Hale"]["url"].rstrip("/") == "https://philosophy.case.edu/faculty/finn-hale"
    assert people["Finn Hale"]["contact_email"] == "finn.hale@cw.example.edu"
    assert people["Finn Hale"]["metadata"]["faculty_title"] == "Professor of Law"


def test_a_person_in_a_card_and_in_an_older_row_is_one_record_and_an_older_row_keeps_its_own_address(
        monkeypatch):
    older = (cells("directory-data", "directory-row", '<a href="/faculty/ada-quill/">Ada Quill</a>',
                   "Professor of Law", "ada.quill@cw.example.edu", "555.0101")
             # The title cell links to the office mailbox; the address is the third cell.
             + cells("directory-data", "directory-row", '<a href="/faculty/finn-hale/">Finn Hale</a>',
                     'Professor of Law <a href="mailto:office@cw.example.edu">office</a>',
                     "finn.hale@cw.example.edu", "555.0101"))
    monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                        lambda *_a, **_kw: BeautifulSoup(FACULTY + "<h3>Secondary Faculty</h3>" + older,
                                                         "html.parser"))
    rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [unit("PHIL")]}, deep=True)

    assert sorted(r["pi_name"] for r in rows) == ["Ada Quill", "Ben Marsh", "Finn Hale"]
    people = {r["pi_name"]: r for r in rows}
    # The card comes first on the page and is the record.
    assert people["Ada Quill"]["url"].rstrip("/") == f"{DIRECTORY}/ada-quill"
    assert people["Ada Quill"]["contact_email"] == "ada-quill@cw.example.edu"
    assert people["Finn Hale"]["contact_email"] == "finn.hale@cw.example.edu"


@pytest.mark.parametrize("short", ["MATH", "CHEM"])
def test_mathematics_and_chemistry_read_the_new_cards_alone(short, monkeypatch):
    assert set(read(short, FACULTY, monkeypatch)) == {"Ada Quill", "Ben Marsh"}


def person_row(classes, name, title):
    slug = name.lower().replace(" ", "-")
    return cells("wpb_column", classes, f'<a href="/people/{slug}/">{name}</a>', title,
                 f'<a href="mailto:{slug}@cw.example.edu">{slug}@cw.example.edu</a>', "555.0102")


def test_political_science_reads_the_list_beside_its_own_rows(monkeypatch):
    html = ('<div class="entry-content">'
            f'<div class="vc_row wpb_row"><div class="wpb_column">{FACULTY}</div></div>'
            '<div class="vc_row wpb_row"><div class="wpb_column"><h3>Lecturers</h3>'
            + person_row("vc_row vc_inner", "Gus Vane", "Lecturer")
            + person_row("vc_row vc_inner", "Hal Ives", "Department Administrator")
            + "</div></div></div>")
    people = read("POLI", html, monkeypatch)

    assert set(people) == {"Ada Quill", "Ben Marsh", "Gus Vane"}
    assert people["Gus Vane"]["url"].rstrip("/") == "https://politicalscience.case.edu/people/gus-vane"
    assert people["Gus Vane"]["contact_email"] == "gus-vane@cw.example.edu"


def test_the_classics_row_that_holds_the_list_is_not_a_roster_row(monkeypatch):
    # The list sits in the first cell of one of the page's own four-cell rows.
    html = ('<div class="entry-content">'
            + cells("wpb_column", "vc_row wpb_row", "<h3>Faculty</h3>" + FACULTY, "", "", "")
            + cells("wpb_column", "vc_row wpb_row", "<h3>Adjunct Faculty</h3>")
            + cells("wpb_column", "vc_row wpb_row", "<h4>Name</h4>", "<h4>Title</h4>", "<h4>E-mail</h4>", "<h4>Phone</h4>")
            + person_row("vc_row wpb_row", "Ida Wren", "Associate Professor")
            + "</div>")

    def fetch(url, **_kwargs):
        page = BeautifulSoup(html, "html.parser")
        page._ofe_final_url = url
        return page

    monkeypatch.setattr("src.collectors.ucb_common.fetch_soup", fetch)
    ledger = {}
    rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": [unit("CLSC")]}, deep=True,
                                             unit_ledger=ledger)

    assert {r["pi_name"] for r in rows} == {"Ada Quill", "Ben Marsh", "Ida Wren"}
    [ida] = [r for r in rows if r["pi_name"] == "Ida Wren"]
    assert ida["url"].rstrip("/") == "https://classics.case.edu/people/ida-wren"
    # Five cards, the column labels and one person: the row around the list
    # is not counted, so nothing is left unparsed.
    coverage = ledger["clsc"]["coverage"]
    assert coverage["raw_roster_rows"] == 7
    assert not coverage.get("unparsed_rows")


# The ids the corpus held on 2026-12-19 for the people whose names the new
# cards write another way.
STORED = {
    "PHYS": "213455ef 9ddc9fd7",
    "ANTH": "2e383db7 4e663539",
    "EEPS": "2c800ce2 79ece657 a2b36396 cf85d101 e5eca59b",
    "ENGL": "094906be 25a89451 3c280a01 3dfe5f8d 6b205ee4 cb93bc10",
    "PHIL": "9107c571 b8f171a1 df122e66",
    "SOC": "0258931a 55aa83af 75879b6d b7c890e7 ff84aa50",
    "ARTH": "ec331737 f263e051",
    "MLL": "4a333fa6 8f02f422 abd754d9 d0b98c5e d224248d e8186c2b f19aba9a",
    "RLGN": "7d105efe ddfd69e3",
    "MATH": (
        "09f07b8a 14f30e97 17f2c24a 28e4695c 2e8f3192 30adf8db 46810f27 4a4c1f46 4b522275 5654ee79 6740774c "
        "72791e23 72f806c7 7986acd1 847fca55 9d6775ba a1af4a61 a3e87192 a5b2e484 a99a6ce1 c1c17216 c7da9f85 "
        "ca922cd0 d0a445d9 d674e493 dd944c65 e2d1d066 ea7e123e edf95d3f f0f69a8b f9e978ea"
    ),
    "POLI": "336e6ffd a8e54539 decfb6ab",
    "CLSC": "9e79b572",
    "CHEM": "35fcb5ec 83872fa8 a2aedaa9 b2abcfed c4b54a65 cf7315cd ffe62e74",
}


def test_people_the_new_cards_respell_keep_their_stored_ids():
    pinned = {}
    for dept in SCHOOL["departments"]:
        names = dept.get("id_names") or {}
        if not names:
            continue
        short = dept["short"]
        assert len(set(names.values())) == len(names), short
        assert not set(names) & set(names.values()), short
        rows = [faculty_graph._normalize(SCHOOL, dept, {"name": today, "url": f"{DIRECTORY}/x/"})
                for today in names]
        assert [r["pi_name"] for r in rows] == list(names), short
        assert {r["id"].rsplit("-", 1)[0] for r in rows} == {f"faculty-casewestern-{short.lower()}"}
        pinned[short] = " ".join(sorted(r["id"].rsplit("-", 1)[1] for r in rows))
        for today, row in zip(names, rows, strict=True):
            assert row["id"] != f"faculty-casewestern-{faculty_graph._id_tail(short, today)}", short
    assert pinned == STORED
