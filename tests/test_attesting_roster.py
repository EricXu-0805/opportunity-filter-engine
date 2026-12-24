"""A unit whose own page returns nobody can have its stored people confirmed
by another official list (``attesting_roster``): a college catalogue's
department page, which names people and carries no link or address.

It dates a stored row and says which list named it. It changes nothing else
on the row, mints no row, and retires nobody. It is no read of the unit, whose
record stays the failed read. Every name here is invented.
"""

import json
from copy import deepcopy
from datetime import UTC, date, datetime
from unittest.mock import Mock

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, source_health, ucb_common
from src.collectors.schools import columbia_faculty, haverford_faculty
from src.evidence import source_page_seen_at
from src.normalizers.deactivate_stale_faculty import unit_retirement_authority

_ATTESTING_PAGE = faculty_graph._attesting_page
_ATTESTING_NOW = faculty_graph._attesting_now
# The lists in these tests are the 2026-2027 edition, and the engine asks the clock which year is in progress.
TODAY = datetime(2027, 3, 2, 12)
OWN = "https://www.example.edu/biology/faculty"
LIST = "https://catalog.example.edu/programs/biology/"
ROSTER = {
    "urls": [LIST],
    "container": "#facultytextcontainer",
    "edition": "#edition",
    "ladder_filter": {"require": r"\bfaculty\b|professor|lecturer", "drop": r"emerit|adjunct|visiting|memori"},
}
# A list that prints each name in bold on a line of its own, the title on the next.
BOLD = {**ROSTER, "bold_names": True}
DEPT = {
    "short": "BIOL", "name": "Department of Biology", "majors": ["Biology"], "directory_url": OWN,
    "scrape": {"url": OWN, "render": True,
               "selectors": {"card": "div.card", "name": "h3", "link": "a", "title": "p.rank"},
               "ladder_filter": {"require": r"professor|lecturer", "drop": r"emerit"}},
    "attesting_roster": ROSTER,
}
SCHOOL = {"school_slug": "example", "source": "example_faculty", "organization": "Example College",
          "location": "Town, ST", "id_prefix": "example", "departments": [DEPT]}


def _page(body: str, edition: str = "2026-2027 Catalog") -> BeautifulSoup:
    return BeautifulSoup(f'<html><div id="edition">{edition}</div>'
                         f'<div id="facultytextcontainer"><a name="facultytext"></a>{body}</div></html>', "html.parser")


def _row(name: str, **metadata) -> dict:
    record_id = f"faculty-example-{faculty_graph._id_tail('BIOL', name)}"
    return {
        "id": record_id, "source": "example_faculty", "source_type": "faculty_research", "pi_name": name,
        "department": "Department of Biology", "title": f"Prof. {name} — BIOL",
        "url": f"https://www.example.edu/users/{record_id[-8:]}", "source_url": f"https://www.example.edu/users/{record_id[-8:]}",
        "contact_email": f"{record_id[-8:]}@example.edu", "keywords": ["cell biology"],
        "metadata": {"is_active": True, "faculty_title": "Professor of Biology", "verification_scope": "directory",
                     "last_verified": "2026-11-30T07:00:00", "last_seen_at": "2026-11-30T07:00:00",
                     "first_seen_at": "2026-07-23T07:00:00", **metadata},
    }


RANKED = """
<h2>Professors</h2><ul><li>Dana Ellis</li><li>Robin Okafor (on leave)</li></ul>
<h2>Lecturers</h2><p>Morgan Vance<br/>Tracy Halloran</p>
<h2>Professors Emeriti</h2><ul><li>Lee Castellan</li></ul>
<h2>Adjunct Faculty</h2><ul><li>Pat Lindqvist</li></ul>
"""


@pytest.fixture(autouse=True)
def a_day_of_the_2026_2027_year(monkeypatch):
    monkeypatch.setattr(faculty_graph, "_attesting_now", lambda: TODAY)


def test_the_list_is_read_on_the_utc_day(monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            assert tz is UTC, "the machine's own zone does not decide the day"
            return datetime(2027, 9, 1, 1, 30, tzinfo=UTC)

    monkeypatch.setattr(faculty_graph, "datetime", Clock)
    assert _ATTESTING_NOW() == datetime(2027, 9, 1, 1, 30)


@pytest.fixture
def read(monkeypatch):
    """The pages the run may read, by address; returns the addresses asked, in order."""
    pages, asked = {}, []

    monkeypatch.setattr(faculty_graph, "_attesting_page", lambda url: asked.append(url) or pages.get(url))
    monkeypatch.setattr(faculty_graph, "_render_soup", lambda url, **kwargs: asked.append(url) or pages.get(url))
    return pages, asked


@pytest.fixture
def stored(monkeypatch, tmp_path):
    """Write the stored corpus the engine reads; returns the writer and the file."""
    work = tmp_path / "opportunities.json"
    monkeypatch.setattr(ucb_common, "PROCESSED_FILE", work)

    def write(rows):
        work.write_text(json.dumps(rows))
        return work

    return write


# --- the edition ------------------------------------------------------------

@pytest.mark.parametrize("label, today, expected", [
    ("2026-2027 Bulletin", date(2026, 12, 24), "2026-2027"),
    ("Academic Catalog 2026–2027", date(2027, 8, 31), "2026-2027"),
    ("2026-2027 Bulletin", date(2026, 6, 1), "2026-2027"),
    # Last year's list, still served: it says who was listed then.
    ("2025-2026 Catalogue", date(2026, 12, 24), None),
    ("2026-2027 Bulletin", date(2027, 9, 1), None),
    # Next year's, published early.
    ("2027-2028 Bulletin", date(2027, 5, 31), None),
    ("2026-2028 Bulletin", date(2026, 12, 24), None),
    ("Faculty", date(2026, 12, 24), None),
    ("", date(2026, 12, 24), None),
])
def test_an_edition_counts_only_while_it_is_the_year_in_progress(label, today, expected):
    assert faculty_graph._edition_in_force(label, today) == expected


# --- the hand-edited layouts ------------------------------------------------

def _people(body: str, bold_names: bool = False) -> list[tuple[str, str, str]]:
    """The people a list names, the headings above each written "outer / inner"."""
    listed = faculty_graph._listed_people(_page(body).select_one("#facultytextcontainer"), bold_names)
    return [(" / ".join(headings), name, rank) for headings, name, rank in listed]


def test_names_under_rank_headings_are_read_from_lists_and_line_breaks():
    assert _people(RANKED) == [
        ("Professors", "Dana Ellis", ""), ("Professors", "Robin Okafor", "on leave"),
        ("Lecturers", "Morgan Vance", ""), ("Lecturers", "Tracy Halloran", ""),
        ("Professors Emeriti", "Lee Castellan", ""), ("Adjunct Faculty", "Pat Lindqvist", ""),
    ]


def test_a_bold_line_of_its_own_is_a_heading_and_bulleted_paragraphs_are_names():
    body = ("<p><strong>Professors</strong></p><p>·\xa0\xa0\xa0 Dana Ellis (Other Campus)</p>"
            "<p>. \xa0 Robin Okafor (History, Law and Music)</p>"
            "<p><strong>Senior Lecturers</strong></p><p>· Morgan Vance-Halloran</p><p> Tracy Halloran</p><ul> </ul>")
    assert _people(body) == [
        ("Professors", "Dana Ellis", "Other Campus"), ("Professors", "Robin Okafor", "History, Law and Music"),
        ("Senior Lecturers", "Morgan Vance-Halloran", ""), ("Senior Lecturers", "Tracy Halloran", ""),
    ]


@pytest.mark.parametrize("heading", ["Retired", "Visiting Scholars", "Courtesy Appointments", "Example Studies Department",
                                     "Jordan Avery", "Also Teaching in the Department of Biology This Year"])
def test_where_names_are_plain_a_bold_line_of_its_own_is_a_heading_whatever_it_says(heading):
    # Bold is the heading style there: a heading of a few capitalised words reads like a name and is none.
    body = f"<p><strong>Professors</strong></p><p>Dana Ellis</p><p><strong>{heading}</strong></p><p>Robin Okafor</p><p>Morgan Vance</p>"
    assert _people(body) == [("Professors", "Dana Ellis", ""), (heading, "Robin Okafor", ""), (heading, "Morgan Vance", "")]


@pytest.mark.parametrize("heading", ["Retired", "Visiting Scholars", "Affiliated Members",
                                     "Also Teaching in the Department of Biology This Year"])
def test_where_names_are_bold_a_bold_line_that_is_no_name_is_a_heading(heading):
    body = ("<h2>Faculty</h2><p><strong>Dana Ellis</strong><br/>Professor of Biology</p>"
            f"<p><strong>{heading}</strong></p><p><strong>Robin Okafor</strong><br/>Professor of Biology</p>")
    assert _people(body, bold_names=True) == [("Faculty", "Dana Ellis", "Professor of Biology"),
                                              (f"Faculty / {heading}", "Robin Okafor", "Professor of Biology")]


def test_a_bold_heading_sits_under_the_tag_heading_above_it_and_ends_at_the_next():
    body = ("<h2>Visiting Faculty</h2><p><strong>Fall Term</strong></p><p>Dana Ellis</p>"
            "<p><strong>Spring Term</strong></p><p>Robin Okafor</p><h2>Professors</h2><p>Morgan Vance</p>")
    assert _people(body) == [("Visiting Faculty / Fall Term", "Dana Ellis", ""),
                             ("Visiting Faculty / Spring Term", "Robin Okafor", ""), ("Professors", "Morgan Vance", "")]


def test_a_name_and_its_title_on_one_line_split_at_the_first_comma():
    body = ("<p><strong>Professors</strong><br/> Dana R. Ellis, Lee Castellan Professor of Biology &amp; Chair<br/>"
            " Robin Okafor, Professor Emeritus of Biology<br/> Morgan Vance - Director</p>")
    assert _people(body) == [
        ("Professors", "Dana R. Ellis", "Lee Castellan Professor of Biology & Chair"),
        ("Professors", "Robin Okafor", "Professor Emeritus of Biology"),
        ("Professors", "Morgan Vance", "Director"),
    ]


@pytest.mark.parametrize("body", [
    # One paragraph a person.
    "<p><strong>Faculty</strong></p><p><strong>Dana Ellis</strong><br/>Associate Professor of Biology</p>"
    "<p><strong>Robin Okafor</strong><br/>The Lee and Pat Castellan Professor of Biology</p>"
    "<h2>Emeritus Faculty</h2><p><strong>Morgan Vance</strong><br/>Professor Emeritus of Biology</p>",
    # No paragraphs: bold name, break, title, two breaks.
    '<div class="sc_faculty"><h2>Faculty</h2><strong>Dana Ellis</strong><br/>Associate Professor of Biology<br/><br/>'
    "<strong>Robin Okafor</strong><br/>The Lee and Pat Castellan Professor of Biology<br/><br/>"
    "<h2>Emeritus Faculty</h2><strong>Morgan Vance</strong><br/>Professor Emeritus of Biology<br/><br/></div>",
])
def test_a_bold_name_takes_the_line_after_it_as_its_title(body):
    assert _people(body, bold_names=True) == [
        ("Faculty", "Dana Ellis", "Associate Professor of Biology"),
        ("Faculty", "Robin Okafor", "The Lee and Pat Castellan Professor of Biology"),
        ("Emeritus Faculty", "Morgan Vance", "Professor Emeritus of Biology"),
    ]


def test_a_bold_name_with_a_heading_below_it_has_no_title_and_the_heading_stands():
    body = ("<h2>Faculty</h2><p><strong>Dana Ellis</strong></p>"
            "<h2>Emeritus Faculty</h2><p><strong>Morgan Vance</strong><br/>Professor Emeritus of Biology</p>")
    assert _people(body, bold_names=True) == [
        ("Faculty", "Dana Ellis", ""), ("Emeritus Faculty", "Morgan Vance", "Professor Emeritus of Biology")]


def test_a_newline_in_preformatted_text_ends_a_name():
    body = "<h2>Professors</h2><ul><li>\n<pre>Dana Ellis</pre>\n<pre><span>Robin Okafor\nMorgan Vance</span></pre>\n</li><li>Tracy\nHalloran</li></ul>"
    assert _people(body) == [("Professors", name, "") for name in ("Dana Ellis", "Robin Okafor", "Morgan Vance", "Tracy Halloran")]


def test_a_sub_heading_stays_under_its_heading_and_a_new_heading_ends_both():
    body = ("<h2>Adjunct Faculty</h2><h3>Example Museum</h3><ul><li>Dana Ellis</li></ul>"
            "<h2>Professors</h2><ul><li>Robin Okafor</li></ul>")
    assert _people(body) == [("Adjunct Faculty / Example Museum", "Dana Ellis", ""), ("Professors", "Robin Okafor", "")]


def test_a_line_that_is_not_a_person_is_left_out():
    body = ("<h2>Professors</h2><p>Faculty are listed by rank. See the department for details.</p>"
            "<ul><li>Dana Ellis</li><li>Chair</li><li></li></ul><p>Please see the Graduate School for more information</p>")
    assert _people(body) == [("Professors", "Dana Ellis", "")]


# --- who is attested --------------------------------------------------------

def _attest(read, rows, body=RANKED, edition="2026-2027 Catalog", roster=None):
    pages, _ = read
    pages[LIST] = _page(body, edition)
    return faculty_graph._attested_rows({**DEPT, "attesting_roster": roster or ROSTER}, rows)


def test_a_stored_person_the_list_names_is_dated_and_nothing_else_changes(read):
    rows = [_row("Dana Ellis"), _row("Robin R. Okafor"), _row("Morgan Vance"), _row("Sam Whitlock")]
    before = deepcopy(rows)
    got = _attest(read, rows)

    assert [r["pi_name"] for r in got] == ["Dana Ellis", "Robin R. Okafor", "Morgan Vance"]
    assert rows == before, "the stored rows are copied, never written"
    for copy, row in zip(got, before, strict=False):
        observation = copy["metadata"].pop("listing_observation")
        seen = copy["metadata"].pop("last_seen_at")
        assert seen[:10] == observation["checked_on"] == "2027-03-02"
        assert observation["source"] == LIST and observation["edition"] == "2026-2027"
        assert observation["page_seen_at"] == row["metadata"].pop("last_seen_at"), "the day the page was last read is kept"
        assert copy == row, "the address, the page, the title and the day the fields were read stay as stored"
    assert got[1]["metadata"] is not rows[1]["metadata"]


def test_the_list_spelling_is_kept_as_the_evidence(read):
    got = _attest(read, [_row("Robin R. Okafor")])
    assert got[0]["metadata"]["listing_observation"]["name"] == "Robin Okafor"
    assert got[0]["pi_name"] == "Robin R. Okafor"


def test_a_row_named_again_keeps_the_day_its_page_was_last_read(read):
    first = _attest(read, [_row("Dana Ellis")])[0]
    again = _attest(read, [first])[0]
    assert again["metadata"]["listing_observation"]["page_seen_at"] == "2026-11-30T07:00:00"
    never = _row("Dana Ellis")
    del never["metadata"]["last_seen_at"]
    assert "page_seen_at" not in _attest(read, [never])[0]["metadata"]["listing_observation"]


@pytest.mark.parametrize("metadata, expected", [
    ({"last_seen_at": "2026-12-18T09:00:00"}, "2026-12-18T09:00:00"),
    # A list named the person that day: the page sighting from before it, when there was one.
    ({"last_seen_at": "2026-12-18T09:00:00",
      "listing_observation": {"checked_on": "2026-12-18", "page_seen_at": "2026-11-30T07:00:00"}}, "2026-11-30T07:00:00"),
    ({"last_seen_at": "2026-12-18T09:00:00", "listing_observation": {"checked_on": "2026-12-18"}}, None),
    # The page was read on a later day than the list's.
    ({"last_seen_at": "2026-12-18T09:00:00",
      "listing_observation": {"checked_on": "2026-12-11", "page_seen_at": "2026-11-30T07:00:00"}}, "2026-12-18T09:00:00"),
    ({}, None),
])
def test_the_page_sighting_is_the_one_from_before_a_list_named_the_row(metadata, expected):
    row = _row("Dana Ellis")
    del row["metadata"]["last_seen_at"]
    row["metadata"].update(metadata)
    assert source_page_seen_at(row) == expected


def test_emeriti_and_adjuncts_on_the_list_are_not_attested(read):
    assert _attest(read, [_row("Lee Castellan"), _row("Pat Lindqvist")]) == []


def test_a_title_that_names_a_dropped_rank_is_not_attested_under_any_heading(read):
    body = ("<h2>Faculty</h2><p><strong>Dana Ellis</strong><br/>Visiting Assistant Professor of Biology</p>"
            "<p><strong>Robin Okafor</strong><br/>Professor of Biology</p>")
    assert [r["pi_name"] for r in _attest(read, [_row("Dana Ellis"), _row("Robin Okafor")], body, roster=BOLD)] == ["Robin Okafor"]


def test_a_bold_line_that_is_no_name_does_not_lift_the_people_after_it_out_of_their_group(read):
    # "Ellis, Dana" in bold is no name the list can use. It is a heading under "Visiting Faculty", not in its place.
    body = ("<h2>Visiting Faculty</h2><p><strong>Ellis, Dana</strong></p>"
            "<p><strong>Robin Okafor</strong><br/>Assistant Professor of Biology</p>")
    assert _attest(read, [_row("Robin Okafor")], body, roster=BOLD) == []
    assert _attest(read, [_row("Robin Okafor")], body.replace("Visiting Faculty", "Faculty"), roster=BOLD) != []


@pytest.mark.parametrize("body, named", [
    # The nearest heading states no ladder rank, whatever the one above it says.
    ("<h2>Faculty</h2><p><strong>Staff</strong></p><p>Dana Ellis</p>", []),
    ("<h2>Faculty</h2><h3>Laboratory Staff</h3><ul><li>Dana Ellis</li></ul>", []),
    # The person's own rank text states it.
    ("<h2>Faculty</h2><p><strong>Staff</strong></p><p>Dana Ellis, Professor of Biology</p>", ["Dana Ellis"]),
    ("<h2>Faculty</h2><h3>Associate Professors</h3><ul><li>Dana Ellis</li></ul>", ["Dana Ellis"]),
    # A dropped rank two headings up.
    ("<h2>Adjunct Faculty</h2><h3>Example Museum</h3><p><strong>Professors</strong></p><p>Dana Ellis</p>", []),
    # A heading is taken whole, a slash of its own included.
    ("<h3>Lecturers / Preceptors</h3><ul><li>Dana Ellis</li></ul>", ["Dana Ellis"]),
    ("<h2>Staff</h2><h3>Lecturers / Preceptors</h3><ul><li>Dana Ellis</li></ul>", ["Dana Ellis"]),
])
def test_the_nearest_heading_or_the_rank_states_the_group_and_a_dropped_rank_above_still_drops(read, body, named):
    assert [r["pi_name"] for r in _attest(read, [_row("Dana Ellis")], body)] == named


@pytest.mark.parametrize("tag", ["<h3></h3>", "<h3> \xa0</h3>", "<h4><span></span></h4>"])
def test_an_empty_heading_tag_ends_the_group_above_it_and_names_none(read, tag):
    # The people below it are in no stated group, whichever group came before.
    body = f"<h2>Faculty</h2><p><strong>Professors Emeriti</strong></p><p>Lee Castellan</p>{tag}<p>Dana Ellis</p>"
    assert _people(body) == [("Faculty / Professors Emeriti", "Lee Castellan", ""), ("Faculty / ", "Dana Ellis", "")]
    assert _attest(read, [_row("Dana Ellis")], body) == []
    # A group's label can follow it in a form that is not read as a heading.
    body = f"<h3>Professors</h3><ul><li>Dana Ellis</li></ul>{tag}<p>Emeriti</p><p>Lee Castellan</p>"
    assert [r["pi_name"] for r in _attest(read, [_row("Dana Ellis"), _row("Lee Castellan")], body)] == ["Dana Ellis"]
    # Nor does their own rank text say which group the tag opened: it can have ended the emeriti.
    for above in ("<h2>Faculty</h2>", "<h3>Professors Emeriti</h3>"):
        body = f"<h3>Professors</h3><ul><li>Dana Ellis</li></ul>{above}{tag}<p>Lee Castellan, Professor of Biology</p>"
        assert [r["pi_name"] for r in _attest(read, [_row("Dana Ellis"), _row("Lee Castellan")], body)] == ["Dana Ellis"]


@pytest.mark.parametrize("empty", ["<h2></h2>", "<h3>\u200b</h3>", "<h3>\u2014</h3>", "<h3> - </h3>", "<h3>____</h3>"])
@pytest.mark.parametrize("below", [
    "<h4>Professors</h4><ul><li>Dana Ellis</li></ul>",
    "<p><strong>Professors</strong></p><p>Dana Ellis</p>",
    "<p><strong>Main Campus</strong></p><p>Dana Ellis, Professor of Biology</p>",
    "<p>Dana Ellis, Professor of Biology</p>",
])
def test_a_heading_that_says_nothing_leaves_everyone_below_it_unnamed_whatever_heading_follows(read, stored, empty, below):
    # It may have opened the emeriti: a heading under it, or a rank, does not say which group it is.
    body = f"<h2>Professors</h2><ul><li>Robin Okafor</li></ul>{empty}{below}"
    assert [r["pi_name"] for r in _attest(read, [_row("Dana Ellis"), _row("Robin Okafor")], body)] == ["Robin Okafor"]
    stored([_row("Dana Ellis"), _row("Robin Okafor")])
    _, ledger = _run()
    assert ledger["biol"]["coverage"]["attesting_unplaced"] == 1


@pytest.mark.parametrize("separator, unplaced", [
    ("<hr/>", 2),
    ("<p>Emeriti</p>", 2),
    ("<p><em>Professors Emeriti</em></p>", 2),
    ("<p>Faculty on leave in 2026-2027</p>", 2),
    # A heading tag is read for what it says: these two are emeriti, not people left out.
    ("<h1>Emeriti</h1>", None),
])
def test_a_rule_or_a_group_label_in_plain_text_ends_the_group_above_it_and_states_none(read, stored, separator, unplaced):
    body = (f"<h2>Professors</h2><ul><li>Robin Okafor</li></ul>{separator}"
            "<p>Dana Ellis, Professor of Biology</p><ul><li>Lee Castellan</li></ul>")
    rows = [_row("Dana Ellis"), _row("Lee Castellan"), _row("Robin Okafor")]
    assert [r["pi_name"] for r in _attest(read, rows, body)] == ["Robin Okafor"]
    stored(rows)
    _, ledger = _run()
    assert ledger["biol"]["coverage"].get("attesting_unplaced") == unplaced


@pytest.mark.parametrize("heading", ["<h2>Lecturers</h2>", "<p><strong>Lecturers</strong></p>"])
@pytest.mark.parametrize("separator", ["<hr/>", "<p>Emeriti</p>"])
def test_the_next_heading_states_a_group_again(read, separator, heading):
    body = f"<h2>Professors</h2><ul><li>Robin Okafor</li></ul>{separator}<p>Lee Castellan</p>{heading}<p>Dana Ellis</p>"
    rows = [_row("Dana Ellis"), _row("Lee Castellan"), _row("Robin Okafor")]
    assert [r["pi_name"] for r in _attest(read, rows, body)] == ["Dana Ellis", "Robin Okafor"]


def test_a_person_whose_line_states_a_rank_and_a_sentence_are_no_group_label():
    body = ("<h2>Professors</h2><p>Dana Ellis (Associate Professor)</p><p>Robin Okafor, Professor of Biology</p>"
            "<p>The faculty below teach in the program part of the year</p><p>Members are listed by rank.</p><p>Lee Castellan</p>")
    assert [(headings, name) for headings, name, _ in _people(body)] == [
        ("Professors", "Dana Ellis"), ("Professors", "Robin Okafor"), ("Professors", "Lee Castellan")]
    # A line that opens in bold is not read as a person or as a label, as before.
    body = "<h2>Professors</h2><p><strong>Chair:</strong> Robin Okafor, Professor of Biology</p><p>Lee Castellan</p>"
    assert [(headings, name) for headings, name, _ in _people(body)] == [("Professors", "Lee Castellan")]


@pytest.mark.parametrize("words, label", [
    ("Faculty on leave in the spring", True),
    ("Faculty on leave in the spring term", False),
    ("Faculty on leave!", False),
    ("Who are the visiting faculty?", False),
])
def test_a_group_label_is_six_words_at_most_and_ends_like_no_sentence(words, label):
    body = f"<h2>Professors</h2><p>Robin Okafor</p><p>{words}</p><p>Lee Castellan</p>"
    assert _people(body) == [("Professors", "Robin Okafor", ""), ("Professors / " if label else "Professors", "Lee Castellan", "")]


@pytest.mark.parametrize("entry, heading", [
    # A title below a name that has a note beside it, in the name's paragraph, in its own, in the next cell.
    ("<p><strong>Robin Okafor</strong> (on leave)<br/>Associate Professor of Biology</p>", "Faculty"),
    ("<p><strong>Robin Okafor</strong> (on leave)</p><p>Associate Professor of Biology</p>", "Faculty"),
    ("<table><tr><td><strong>Robin Okafor</strong>*</td><td>Associate Professor of Biology</td></tr></table>", "Faculty"),
    # A second title, and a title below a blank line.
    ("<p><strong>Robin Okafor</strong><br/>Associate Professor of Biology<br/>Assistant Professor of Chemistry</p>", "Faculty"),
    ("<p><strong>Robin Okafor</strong></p><p>Associate Professor of Biology</p><p>Lecturer in Chemistry</p>", "Faculty"),
    ("<p><strong>Robin Okafor</strong><br/><br/>Associate Professor of Biology<br/>Visiting Lecturer</p>", "Faculty"),
    # A bold line that is no name is a heading over the people below it, and it says something.
    ("<p><strong>Okafor, Robin</strong><br/>Associate Professor of Biology<br/>Lecturer in Chemistry</p>", "Faculty / Okafor, Robin"),
    # What may be a group's label reads the same as a title: it is not one here, as before.
    ("<p><strong>Robin Okafor</strong><br/>Professor of Biology</p><p>Emeriti</p>", "Faculty"),
])
def test_where_names_are_bold_a_plain_line_is_an_entrys_text_and_no_group_label(entry, heading):
    body = f"<h2>Faculty</h2>{entry}<p><strong>Lee Castellan</strong><br/>Assistant Professor of Biology</p>"
    assert _people(body, bold_names=True)[-1] == (heading, "Lee Castellan", "Assistant Professor of Biology")


@pytest.mark.parametrize("bold_names, entry, read", [
    # The two halves run together, as before: a name with no comma before its rank is no person,
    (False, "<ul><li>Dana Ellis<hr/>Professor Emeritus of Biology</li></ul>", []),
    # and a bold name keeps the rank that takes it out.
    (True, "<p><strong>Dana Ellis</strong><hr/>Professor Emeritus of Biology</p>",
     [("Professors", "Dana Ellis", "Professor Emeritus of Biology")]),
    # A rule below a line that has ended is one between two lines.
    (False, "<p>Dana Ellis<br/>\n<hr/>Robin Okafor</p>", [("Professors", "Dana Ellis", ""), ("Professors / ", "Robin Okafor", "")]),
    (False, "<ul><li>Dana Ellis</li></ul>\n<hr/>\n<p>Robin Okafor</p>",
     [("Professors", "Dana Ellis", ""), ("Professors / ", "Robin Okafor", "")]),
])
def test_a_rule_that_cuts_a_line_is_not_read_and_one_between_two_lines_is(bold_names, entry, read):
    assert _people(f"<h2>Professors</h2>{entry}", bold_names) == read


@pytest.mark.parametrize("entry", [
    # A rule below the name's line, in its paragraph or between two, does not part a name from its title,
    "<p><strong>Dana Ellis</strong><br/><hr/>Professor Emeritus of Biology</p>",
    "<p><strong>Dana Ellis</strong></p><hr/><p>Professor Emeritus of Biology</p>",
])
def test_where_names_are_bold_no_rule_is_read_as_before(entry):
    lee = "<p><strong>Lee Castellan</strong><br/>Assistant Professor of Biology</p>"
    assert _people(f"<h2>Faculty</h2>{entry}<hr/>{lee}", bold_names=True) == [
        ("Faculty", "Dana Ellis", "Professor Emeritus of Biology"),
        # and one between two entries sets nobody apart: each states their own title.
        ("Faculty", "Lee Castellan", "Assistant Professor of Biology")]


def test_a_top_level_heading_tag_is_a_heading():
    body = "<h2>Professors</h2><p>Robin Okafor</p><h1>Lecturers</h1><p>Dana Ellis</p><h2>Emeriti</h2><p>Lee Castellan</p>"
    assert [(headings, name) for headings, name, _ in _people(body)] == [
        ("Professors", "Robin Okafor"), ("Lecturers", "Dana Ellis"), ("Lecturers / Emeriti", "Lee Castellan")]


def test_a_name_with_no_heading_and_no_rank_states_no_group_and_is_not_attested(read):
    assert _attest(read, [_row("Dana Ellis")], "<ul><li>Dana Ellis</li></ul>") == []


@pytest.mark.parametrize("title", ["The Robin and Lee Okafor Professor of Biology", "Robin Okafor Chair in Biology"])
def test_a_donor_named_in_a_chair_is_not_the_person_holding_it(read, title):
    body = f"<h2>Faculty</h2><p><strong>Dana Ellis</strong><br/>{title}</p>"
    assert [r["pi_name"] for r in _attest(read, [_row("Dana Ellis"), _row("Robin Okafor")], body, roster=BOLD)] == ["Dana Ellis"]


def test_a_list_name_that_fits_two_stored_people_attests_neither(read):
    rows = [_row("Dana Ellis"), _row("Dana Q. Ellis"), _row("Morgan Vance")]
    assert [r["pi_name"] for r in _attest(read, rows)] == ["Morgan Vance"]


def test_two_list_spellings_that_fit_one_stored_person_attest_nobody(read):
    body = "<h2>Professors</h2><ul><li>Dana Ellis Okafor</li><li>Dana Ellis Vance</li><li>Morgan Vance</li></ul>"
    assert [r["pi_name"] for r in _attest(read, [_row("Dana Ellis"), _row("Morgan Vance")], body)] == ["Morgan Vance"]


def test_a_stored_person_who_fits_a_spelling_the_list_does_not_place_is_not_named(read, stored):
    # With both spellings under the ladder heading neither is named: a rule between them does not say which is theirs.
    rows = [_row("Dana Ellis"), _row("Robin Okafor")]
    listed = "<h2>Professors</h2><ul><li>Robin Okafor</li><li>Dana Ellis</li></ul>"
    for second in ("<ul><li>Robin Okafor Vance</li></ul>", "<hr/><p>Robin Okafor Vance</p>"):
        assert [r["pi_name"] for r in _attest(read, rows, listed + second)] == ["Dana Ellis"]
    stored(rows)
    _, ledger = _run()
    assert ledger["biol"]["coverage"]["attesting_unplaced"] == 1
    # The same spelling above the rule and below it is one person, and is named.
    assert [r["pi_name"] for r in _attest(read, rows, listed + "<hr/><p>Robin Okafor</p>")] == ["Dana Ellis", "Robin Okafor"]


@pytest.mark.parametrize("roster, placed, unplaced", [
    (ROSTER, "<h2>Professors</h2><ul><li>{}</li></ul>", "<h2>Professors</h2><hr/><p>{}</p>"),
    (BOLD, "<h2>Faculty</h2><p><strong>{}</strong><br/>Professor of Biology</p>",
     "<h2>____</h2><h3>Faculty</h3><p><strong>{}</strong><br/>Professor of Biology</p>"),
])
def test_a_spelling_the_list_does_not_place_counts_where_names_are_bold_and_across_the_lists_pages(
        read, roster, placed, unplaced):
    pages, _ = read
    urls = [LIST, "https://catalog.example.edu/programs/astronomy/"]

    def named(*bodies):
        pages.update(zip(urls, map(_page, bodies), strict=False))
        got = faculty_graph._attested_rows(
            {**DEPT, "attesting_roster": {**roster, "urls": urls[:len(bodies)]}}, [_row("Robin Okafor")])
        return [(r["pi_name"], r["metadata"]["listing_observation"]["source"]) for r in got]

    here, there = placed.format("Robin Okafor"), unplaced.format("Robin Okafor Vance")
    assert named(here) == [("Robin Okafor", urls[0])]
    assert named(here + there) == []
    assert named(here, there) == []
    assert named(there, here) == []
    # The same spelling the list places on another page is one person, and is named there.
    assert named(unplaced.format("Robin Okafor"), here) == [("Robin Okafor", urls[1])]


def test_one_person_listed_twice_is_attested_once(read):
    body = "<h2>Professors</h2><ul><li>Dana Ellis</li></ul><h2>Lecturers</h2><ul><li>Dana Ellis</li></ul>"
    assert len(_attest(read, [_row("Dana Ellis")], body)) == 1


def test_a_surname_and_an_initial_are_not_a_name(read):
    assert _attest(read, [_row("Dana Ellis")], "<h2>Professors</h2><ul><li>D. Ellis</li></ul>") == []


@pytest.mark.parametrize("edition", ["2025-2026 Catalogue", "Catalog", "2027-2028 Catalog"])
def test_a_list_for_another_year_names_nobody(read, edition, caplog):
    with caplog.at_level("WARNING"):
        assert _attest(read, [_row("Dana Ellis")], edition=edition) == []
    assert "does not state the academic year in progress" in caplog.text


def test_a_page_without_a_faculty_list_names_nobody(read):
    pages, _ = read
    pages[LIST] = BeautifulSoup('<div id="edition">2026-2027 Catalog</div><p>Dana Ellis</p>', "html.parser")
    assert faculty_graph._attested_rows(DEPT, [_row("Dana Ellis")]) == []


def test_the_lists_pages_are_spaced_out(read, monkeypatch):
    pages, asked = read
    second = "https://catalog.example.edu/programs/astronomy/"
    pages[LIST] = pages[second] = _page(RANKED)
    monkeypatch.setattr(faculty_graph.time, "sleep", lambda seconds: asked.append(seconds))
    faculty_graph._attested_rows({**DEPT, "attesting_roster": {**ROSTER, "urls": [LIST, second], "throttle": 1.5}}, [])
    assert asked == [1.5, LIST, 1.5, second]
    del asked[:]
    faculty_graph._attested_rows(DEPT, [])
    assert asked == [LIST]


def test_a_second_page_adds_its_names_and_a_page_not_read_is_skipped(read):
    pages, asked = read
    second = "https://catalog.example.edu/programs/astronomy/"
    third = "https://catalog.example.edu/programs/missing/"
    pages[LIST] = _page("<h2>Professors</h2><ul><li>Dana Ellis</li></ul>")
    pages[second] = _page("<h2>Professors</h2><ul><li>Robin Okafor</li></ul>")
    roster = {**ROSTER, "urls": [third, LIST, second]}
    got = faculty_graph._attested_rows({**DEPT, "attesting_roster": roster}, [_row("Dana Ellis"), _row("Robin Okafor")])
    assert asked == [third, LIST, second]
    assert [r["metadata"]["listing_observation"]["source"] for r in got] == [LIST, second]


# --- in a run ---------------------------------------------------------------

def _run(school=SCHOOL, ids=None):
    ledger: dict = {}
    with faculty_graph.run_start_ids(frozenset(ids or ())):
        rows = faculty_graph.fetch_and_normalize(school, deep=True, unit_ledger=ledger)
    named = sum("listing_observation" in row["metadata"] for row in rows)
    assert named == sum(unit.get("attested_count", 0) for unit in ledger.values()), "the rows a list named are the rows counted as named"
    return rows, ledger


def test_a_unit_whose_page_returns_nobody_emits_the_people_its_list_names(read, stored):
    pages, asked = read
    evidence = {"inferred_fields": {"keywords": "openalex_concepts"}, "recent_works": [{"title": "On cells"}],
                "publication_attribution_status": "verified", "email_source": "profile_page"}
    rows = [_row("Dana Ellis", **evidence), _row("Sam Whitlock"), _row("Lee Castellan", is_active=False)]
    work = stored(rows)
    pages[LIST] = _page(RANKED + "<h2>Professors</h2><ul><li>Lee Castellan</li><li>Jo Newcomer</li></ul>")

    emitted, ledger = _run(ids=[r["id"] for r in rows])

    assert asked == [OWN, LIST]
    assert [r["id"] for r in emitted] == [rows[0]["id"]], "no row for a new name, none for a retired one"
    # The list is no read of the unit: its record is the failed read, and the row named is counted beside it.
    unit = ledger["biol"]
    assert (unit["fetch_status"], unit["parse_status"]) == ("failed", "zero_rows")
    assert unit["failure_reason"] == unit["directory_fetch_failure"] == "rendered_directory_unavailable"
    assert (unit["observed_count"], unit["observed_entity_ids"], unit["observed_identities"]) == (0, [], [])
    assert (unit["live_roster_count"], unit["retained_only_count"], unit["attested_count"]) == (0, 0, 1)
    assert unit["coverage"]["supplemental_roster_url"] == LIST
    assert unit["coverage"]["primary_roster_failure"] == "rendered_directory_unavailable"
    assert unit_retirement_authority({**unit, "retirement_authorized": True}, 2) == (False, "fetch_failed")
    units, _ = source_health._unit_reads("example_faculty", {"status": "ok", "stale_unit_ledger": ledger})
    assert units == {"biol": (source_health.UNIT_FETCH_FAILED, "rendered_directory_unavailable")}

    assert faculty_graph.merge_into_processed(emitted) == (0, 1)
    after = {r["id"]: r for r in json.loads(work.read_text())}
    kept, unlisted, retired = (after[r["id"]] for r in rows)
    assert kept["metadata"]["listing_observation"]["edition"] == "2026-2027"
    assert kept["metadata"]["last_seen_at"] > rows[0]["metadata"]["last_seen_at"]
    expected = deepcopy(rows[0])
    expected["metadata"].update({k: kept["metadata"][k] for k in ("last_seen_at", "listing_observation")})
    assert kept == expected, "the upsert writes the sighting and nothing else"
    assert unlisted == rows[1] and retired == rows[2]


def test_two_named_rows_of_one_unit_that_share_an_address_are_one_row_and_one_count(read, stored):
    pages, _ = read
    rows = [_row("Dana Ellis"), _row("Morgan Vance")]
    rows[1]["contact_email"] = rows[0]["contact_email"]
    stored(rows)
    pages[LIST] = _page(RANKED)
    emitted, ledger = _run(ids=[r["id"] for r in rows])
    assert [r["id"] for r in emitted] == [rows[0]["id"]]
    unit = ledger["biol"]
    assert (unit["attested_count"], unit["observed_count"], unit["observed_entity_ids"]) == (1, 0, [])
    assert unit["fetch_status"] == "failed"


def test_a_page_that_was_read_and_lists_nobody_stays_a_zero(read, stored):
    # The department's own page answered: an empty parse is its own failure
    # to look into, and the list would cover it up.
    pages, asked = read
    rows = [_row("Dana Ellis")]
    stored(rows)
    pages[OWN] = BeautifulSoup("<main>Faculty</main>", "html.parser")
    pages[LIST] = _page(RANKED)
    emitted, ledger = _run(ids=[rows[0]["id"]])
    assert emitted == [] and asked == [OWN]
    unit = ledger["biol"]
    assert unit["fetch_status"] == "ok" and unit["parse_status"] == "zero_rows"
    assert "supplemental_roster_url" not in unit["coverage"]


def test_a_unit_with_curated_people_keeps_them_and_does_not_ask_the_list(read, stored):
    pages, asked = read
    stored([_row("Dana Ellis")])
    pages[LIST] = _page(RANKED)
    curated = {**DEPT, "faculty": [faculty_graph.faculty("Sam Whitlock", title="Professor of Biology",
                                                         url="https://www.example.edu/users/swhitlock")]}
    emitted, _ = _run({**SCHOOL, "departments": [curated]})
    assert [r["pi_name"] for r in emitted] == ["Sam Whitlock"] and asked == [OWN]


def test_a_run_with_no_ledger_asks_for_nothing(read, stored):
    # Without the ledger nothing records that the unit may retire nobody.
    pages, asked = read
    stored([_row("Dana Ellis")])
    pages[LIST] = _page(RANKED)
    assert faculty_graph.fetch_and_normalize(SCHOOL, deep=True) == [] and asked == [OWN]


def test_the_list_is_asked_for_through_the_request_robots_txt_governs(monkeypatch):
    asked = []
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url: asked.append(url) or "page")
    assert _ATTESTING_PAGE(LIST) == "page" and asked == [LIST]


def test_a_test_that_borrows_a_units_config_reads_no_list():
    # tests/conftest.py: the two schools' catalogues are not asked from a test.
    assert faculty_graph._attesting_page is not _ATTESTING_PAGE and faculty_graph._attesting_page(LIST) is None


def test_a_unit_whose_own_page_reads_does_not_ask_the_list(read, stored):
    pages, asked = read
    stored([_row("Dana Ellis")])
    pages[OWN] = BeautifulSoup('<div class="card"><h3>Robin Okafor</h3><a href="/users/rokafor">page</a>'
                               '<p class="rank">Professor of Biology</p></div>', "html.parser")
    pages[LIST] = _page(RANKED)
    emitted, ledger = _run()
    assert asked == [OWN]
    assert [r["pi_name"] for r in emitted] == ["Robin Okafor"]
    assert "supplemental_roster_url" not in ledger["biol"]["coverage"]
    assert "listing_observation" not in emitted[0]["metadata"]


@pytest.mark.parametrize("render", [False, True], ids=["plain", "rendered"])
def test_a_page_answered_with_a_challenge_asks_the_list(read, stored, monkeypatch, render):
    # The browser path hands back no challenge page; if one came through, it is the same refusal.
    pages, asked = read
    rows = [_row("Dana Ellis")]
    stored(rows)
    pages[LIST] = _page(RANKED)
    pages[OWN] = challenge = BeautifulSoup(
        '<div id="challenge-container"></div>'
        '<script src="https://0123abcd.edge.token.awswaf.com/0123abcd/challenge.js"></script>', "html.parser")
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **kwargs: asked.append(url) or challenge)
    dept = DEPT if render else {**DEPT, "scrape": {k: v for k, v in DEPT["scrape"].items() if k != "render"}}
    emitted, ledger = _run({**SCHOOL, "departments": [dept]}, ids=[rows[0]["id"]])
    assert asked == [OWN, LIST] and [r["id"] for r in emitted] == [rows[0]["id"]]
    unit = ledger["biol"]
    assert (unit["failure_reason"], unit["attested_count"]) == ("challenge_page", 1)
    assert unit["coverage"]["primary_roster_failure"] == "challenge_page"
    assert ucb_common.plain_request_refused(OWN) == "challenge_page"


def test_people_under_a_ladder_heading_with_another_heading_between_are_counted_on_the_units_record(read, stored, caplog):
    pages, _ = read
    rows = [_row("Dana Ellis"), _row("Robin Okafor"), _row("Lee Castellan")]
    stored(rows)
    pages[LIST] = _page("<h2>Faculty</h2><ul><li>Dana Ellis</li></ul><h3>Example Campus</h3><ul><li>Robin Okafor</li>"
                        "<li>Morgan Vance</li></ul><h3>Emeriti</h3><ul><li>Lee Castellan</li></ul>"
                        "<h2>Staff</h2><ul><li>Tracy Halloran</li></ul>")
    with caplog.at_level("WARNING"):
        emitted, ledger = _run(ids=[r["id"] for r in rows])
    assert [r["pi_name"] for r in emitted] == ["Dana Ellis"]
    # The two under the campus heading. The emeritus is left out by rank and the staff member is under no ladder heading.
    assert ledger["biol"]["coverage"]["attesting_unplaced"] == 2
    assert "attesting roster lists 2 people whose group is not stated (below an empty heading, a rule or" in caplog.text

    caplog.clear()
    pages[LIST] = _page(RANKED)
    with caplog.at_level("WARNING"):
        _, ledger = _run(ids=[r["id"] for r in rows])
    assert "attesting_unplaced" not in ledger["biol"]["coverage"] and "ladder heading" not in caplog.text


@pytest.mark.parametrize("second, unplaced", [
    # Below an empty heading tag, whatever is above it and whatever their own line says.
    ("<h3>Professors</h3><ul><li>Dana Ellis</li></ul><h3></h3><ul><li>Tracy Halloran</li><li>Morgan Vance, Professor of Biology</li></ul>", 3),
    # A person is counted once, on however many of the list's pages.
    ("<h2>Faculty</h2><h3>Example Campus</h3><ul><li>Robin Okafor</li><li>Robin Okafor</li></ul>", 1),
    # And not at all when another page of the list names them.
    ("<h2>Professors</h2><ul><li>Robin Okafor</li></ul>", None),
])
def test_the_people_left_out_are_counted_once_each_and_not_when_another_page_names_them(read, stored, second, unplaced):
    pages, _ = read
    rows = [_row("Dana Ellis"), _row("Robin Okafor")]
    stored(rows)
    more = "https://catalog.example.edu/programs/biochemistry/"
    pages[LIST] = _page("<h2>Faculty</h2><ul><li>Dana Ellis</li></ul><h3>Example Campus</h3><ul><li>Robin Okafor</li></ul>")
    pages[more] = _page(second)
    dept = {**DEPT, "attesting_roster": {**ROSTER, "urls": [LIST, more]}}
    emitted, ledger = _run({**SCHOOL, "departments": [dept]}, ids=[r["id"] for r in rows])
    assert sorted(r["pi_name"] for r in emitted) == (["Dana Ellis"] if unplaced else ["Dana Ellis", "Robin Okafor"])
    assert ledger["biol"]["coverage"].get("attesting_unplaced") == unplaced


def test_a_list_that_cannot_be_read_leaves_the_unit_as_a_failed_read(read, stored):
    _, asked = read
    stored([_row("Dana Ellis")])
    emitted, ledger = _run()
    assert emitted == [] and asked == [OWN, LIST]
    assert ledger["biol"]["fetch_status"] == "failed"
    assert "supplemental_roster_url" not in ledger["biol"]["coverage"]


ANUBIS = BeautifulSoup("<html><head><title>Making sure you're not a bot!</title></head><body>"
                       '<script id="anubis_challenge" type="application/json">{}</script><p>Loading...</p></body></html>',
                       "html.parser")
AWS_WAF = BeautifulSoup('<html><body><div id="challenge-container"></div>'
                        '<script src="https://0123abcd.edge.token.awswaf.com/0123abcd/challenge.js"></script></body></html>',
                        "html.parser")


@pytest.mark.parametrize("challenge", [ANUBIS, AWS_WAF], ids=["anubis", "aws-waf"])
def test_a_list_answered_with_a_challenge_page_is_refused_and_its_host_is_not_asked_again(read, stored, caplog, challenge):
    pages, asked = read
    second = "https://catalog.example.edu/programs/astronomy/"
    pages[LIST] = challenge
    pages[second] = _page("<h2>Professors</h2><ul><li>Dana Ellis</li></ul>")
    roster = {**ROSTER, "urls": [LIST, second]}
    chem = {**CHEM, "attesting_roster": {**ROSTER, "urls": ["https://catalog.example.edu/programs/chemistry/"]}}
    stored([_row("Dana Ellis")])
    with caplog.at_level("INFO"):
        emitted, ledger = _run({**SCHOOL, "departments": [{**DEPT, "attesting_roster": roster}, chem]})

    # The second page of the list and the next unit's list are on the host that refused.
    assert emitted == [] and asked == [OWN, LIST, chem["scrape"]["url"]]
    refused = [r for r in caplog.records if r.levelname == "WARNING" and "was refused (challenge_page)" in r.getMessage()]
    assert len(refused) == 1 and "academic year" not in caplog.text
    assert ucb_common.refusal_on_record(second) == "challenge_page"
    assert [unit["fetch_status"] for unit in ledger.values()] == ["failed", "failed"]
    # Each unit's record says its list was refused, which a list with nobody on it does not.
    assert [unit["coverage"].get("attesting_roster_refusal") for unit in ledger.values()] == ["challenge_page"] * 2
    assert all("supplemental_roster_url" not in unit["coverage"] for unit in ledger.values())


def test_a_list_that_loads_a_challenge_platforms_script_is_still_the_list(read):
    pages, _ = read
    page = _page("<h2>Professors</h2><ul><li>Dana Ellis</li></ul>")
    page.html.append(BeautifulSoup('<script src="/cdn-cgi/challenge-platform/h/g/scripts/jsd/main.js"></script>', "html.parser"))
    assert ucb_common.challenge_page(page)
    pages[LIST] = page
    assert [r["pi_name"] for r in faculty_graph._attested_rows(DEPT, [_row("Dana Ellis")])] == ["Dana Ellis"]
    assert ucb_common.refusal_on_record(LIST) is None


@pytest.mark.parametrize("served, says", [
    ('<div id="edition">2026-2027 Catalog</div><p>Courses</p>', "has no faculty list"),
    ('<div id="facultytextcontainer"><h2>Professors</h2><ul><li>Dana Ellis</li></ul></div>',
     "does not state the academic year in progress"),
])
def test_a_served_page_missing_its_list_or_its_edition_that_loads_the_script_is_no_refusal(read, caplog, served, says):
    pages, _ = read
    pages[LIST] = BeautifulSoup(
        f'<html>{served}<script src="/cdn-cgi/challenge-platform/h/g/scripts/jsd/main.js"></script></html>', "html.parser")
    assert faculty_graph._attested_rows(DEPT, [_row("Dana Ellis")]) == []
    assert says in caplog.text and ucb_common.refusal_on_record(LIST) is None


def test_the_list_and_the_edition_say_a_page_was_served_whatever_its_title_and_marks(read, caplog):
    pages, _ = read
    page = _page("<h2>Professors</h2><ul><li>Dana Ellis</li></ul>")
    page.html.insert(0, BeautifulSoup("<head><title>Just a moment...</title></head>", "html.parser"))
    assert ucb_common.challenge_shell(page)
    pages[LIST] = page
    assert [r["pi_name"] for r in faculty_graph._attested_rows(DEPT, [_row("Dana Ellis")])] == ["Dana Ellis"]
    # The edition alone says so too: the page has no faculty list, and that is what the log says.
    pages[LIST] = BeautifulSoup('<html><head><title>Making sure you\'re not a bot!</title></head><div id="edition">2026-2027 '
                                'Catalog</div><script id="anubis_challenge" type="application/json">{}</script></html>',
                                "html.parser")
    assert ucb_common.challenge_shell(pages[LIST])
    assert faculty_graph._attested_rows(DEPT, [_row("Dana Ellis")]) == []
    assert "has no faculty list" in caplog.text and ucb_common.refusal_on_record(LIST) is None


def test_a_units_record_says_its_list_was_refused(read, stored):
    pages, _ = read
    pages[LIST] = ANUBIS
    stored([_row("Dana Ellis")])
    _, ledger = _run()
    assert ledger["biol"]["coverage"]["attesting_roster_refusal"] == "challenge_page"
    pages[LIST] = _page("<h2>Professors</h2><ul><li>Robin Okafor</li></ul>")
    ucb_common._plain_answers.clear()
    _, ledger = _run()
    assert "attesting_roster_refusal" not in ledger["biol"]["coverage"], "a list that was read and names nobody was not refused"


@pytest.mark.parametrize("status", [401, 403])
def test_a_list_host_that_answers_403_is_on_record_at_its_second_page_and_then_not_asked(monkeypatch, status):
    import requests

    def answer(url, **kwargs):
        response = requests.Response()
        response.status_code, response.url, response._content = status, url, b""
        return response

    asked = []
    session = Mock()
    session.get.side_effect = lambda url, **kwargs: asked.append(url) or answer(url)
    monkeypatch.setattr(ucb_common.requests, "Session", lambda: session)
    monkeypatch.setattr(ucb_common.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(faculty_graph, "_attesting_page", _ATTESTING_PAGE)
    pages = [f"https://catalog.example.edu/programs/{slug}/" for slug in ("biology", "biochemistry", "chemistry", "physics")]
    for short, urls in (("BIOL", pages[:2]), ("CHEM", pages[2:3]), ("PHYS", pages[3:])):
        assert faculty_graph._attested_rows({"short": short, "attesting_roster": {**ROSTER, "urls": urls}}, []) == []
    # One page's 403 can be its own; the second says it is the host's.
    assert asked == pages[:2]
    assert ucb_common.refusal_on_record(pages[3]) == f"http_{status}"
    # The page that was refused is not asked for again either.
    monkeypatch.setattr(ucb_common, "_plain_answers", {})
    assert faculty_graph._attested_rows({"short": "BIOL", "attesting_roster": {**ROSTER, "urls": pages[:1]}}, []) == []
    assert asked == pages[:2]


def _list_host(monkeypatch, answers):
    """The catalogue host answering each page as ``answers`` says: a status, and headers or a body with it."""
    import requests

    def answer(url, **kwargs):
        status, headers, body = answers(url)
        response = requests.Response()
        response.status_code, response.url, response._content = status, url, body
        response.headers.update(headers)
        return response

    asked = []
    session = Mock()
    session.get.side_effect = lambda url, **kwargs: asked.append(url) or answer(url)
    monkeypatch.setattr(ucb_common.requests, "Session", lambda: session)
    monkeypatch.setattr(ucb_common.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(faculty_graph, "_attesting_page", _ATTESTING_PAGE)
    return asked


def test_a_403_that_carries_a_challenge_header_is_the_hosts_answer_at_the_first_page(monkeypatch, caplog):
    asked = _list_host(monkeypatch, lambda url: (403, {"cf-mitigated": "challenge"}, b""))
    pages = [f"https://catalog.example.edu/programs/{slug}/" for slug in ("biology", "biochemistry", "chemistry")]
    for short, urls in (("BIOL", pages[:2]), ("CHEM", pages[2:])):
        assert faculty_graph._attested_rows({"short": short, "attesting_roster": {**ROSTER, "urls": urls}}, []) == []
    assert asked == pages[:1] and ucb_common.refusal_on_record(pages[2]) == "http_403"
    assert caplog.text.count("was refused (http_403)") == 1


def test_a_challenge_header_under_another_status_is_the_hosts_answer_too(monkeypatch, caplog):
    # AWS WAF's challenge can come under a 405: the same answer under a 202 has a page, and is read as one.
    asked = _list_host(monkeypatch, lambda url: (405, {"x-amzn-waf-action": "captcha"}, b""))
    pages = [f"https://catalog.example.edu/programs/{slug}/" for slug in ("biology", "biochemistry", "chemistry")]
    for short, urls in (("BIOL", pages[:2]), ("CHEM", pages[2:])):
        assert faculty_graph._attested_rows({"short": short, "attesting_roster": {**ROSTER, "urls": urls}}, []) == []
    assert asked == pages[:1] and ucb_common.refusal_on_record(pages[2]) == "challenge_page"
    assert caplog.text.count("was refused (challenge_page)") == 1
    # The status alone is no refusal.
    ucb_common._plain_answers.clear()
    asked = _list_host(monkeypatch, lambda url: (405, {}, b""))
    assert faculty_graph._attested_rows({"short": "BIOL", "attesting_roster": {**ROSTER, "urls": pages[:2]}}, []) == []
    assert asked == pages[:2] and ucb_common.refusal_on_record(pages[2]) is None


def test_a_second_403_puts_the_list_host_on_record_whatever_it_served_in_between(monkeypatch):
    listing = str(_page("<h2>Professors</h2><ul><li>Dana Ellis</li></ul>")).encode()
    pages = [f"https://catalog.example.edu/programs/{slug}/" for slug in ("biology", "biochemistry", "chemistry", "physics")]
    asked = _list_host(monkeypatch, lambda url: (200, {}, listing) if url == pages[1] else (403, {}, b""))
    got = faculty_graph._attested_rows({"short": "BIOL", "attesting_roster": {**ROSTER, "urls": pages}}, [_row("Dana Ellis")])
    assert [r["pi_name"] for r in got] == ["Dana Ellis"]
    assert asked == pages[:3] and ucb_common.refusal_on_record(pages[3]) == "http_403"


def test_a_list_page_that_fails_some_other_way_is_not_a_refusal(monkeypatch):
    import requests

    def answer(url, **kwargs):
        response = requests.Response()
        response.status_code, response.url, response._content = 404, url, b""
        return response

    session = Mock()
    session.get.side_effect = answer
    monkeypatch.setattr(ucb_common.requests, "Session", lambda: session)
    monkeypatch.setattr(ucb_common.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(faculty_graph, "_attesting_page", _ATTESTING_PAGE)
    assert faculty_graph._attested_rows({**DEPT, "attesting_roster": {**ROSTER, "urls": [LIST, LIST + "more/"]}}, []) == []
    assert ucb_common.refusal_on_record(LIST) is None and ucb_common.refusal_on_record(LIST + "more/") is None


def test_a_list_on_a_host_another_reader_was_refused_by_is_not_asked_and_costs_the_run_clock_nothing(read, stored, monkeypatch):
    pages, asked = read
    pages[LIST] = _page("<h2>Professors</h2><ul><li>Dana Ellis</li></ul>")
    # As the render gate leaves it when a unit's own page on that host answers 403 with a challenge header.
    ucb_common.remember_refusal("https://catalog.example.edu/departments/", "http_403", challenge=True)
    stored([_row("Dana Ellis")])
    spent = faculty_graph._source_budget_spent
    monkeypatch.setattr(faculty_graph, "_source_budget_spent",
                        lambda delay=0: pytest.fail("the clock was asked for a page that is not requested") if delay else spent())
    emitted, ledger = _run({**SCHOOL, "departments": [{**DEPT, "attesting_roster": {**ROSTER, "throttle": 1}}]})
    assert emitted == [] and asked == [OWN]
    assert ledger["biol"]["coverage"]["attesting_roster_refusal"] == "http_403"


def test_a_list_on_two_hosts_still_reads_the_one_that_did_not_refuse(read):
    pages, asked = read
    other = "https://bulletin.example.edu/biology/"
    pages[other] = _page("<h2>Professors</h2><ul><li>Dana Ellis</li></ul>")
    ucb_common.remember_refusal(LIST, "challenge_page", challenge=True)
    roster = {**ROSTER, "urls": [LIST, other]}
    got = faculty_graph._attested_rows({**DEPT, "attesting_roster": roster}, [_row("Dana Ellis")])
    assert asked == [other] and [r["pi_name"] for r in got] == ["Dana Ellis"]


def test_a_list_its_host_shuts_out_is_not_requested_and_names_nobody(read, stored, monkeypatch):
    _, asked = read
    stored([_row("Dana Ellis")])
    monkeypatch.setattr(faculty_graph, "_attesting_page", _ATTESTING_PAGE)
    monkeypatch.setattr(ucb_common, "robots_disallowed", lambda url: url == LIST)
    monkeypatch.setattr(ucb_common.requests, "Session", lambda: pytest.fail("the list was requested"))
    emitted, ledger = _run()
    assert emitted == [] and asked == [OWN]
    assert ledger["biol"]["fetch_status"] == "failed" and "attested_count" not in ledger["biol"]


def test_a_run_clock_spent_before_the_lists_first_page_names_nobody(read, stored, monkeypatch):
    pages, asked = read
    stored([_row("Dana Ellis")])
    pages[LIST] = _page(RANKED)
    monkeypatch.setattr(faculty_graph, "_source_budget_spent", lambda delay=0: bool(asked))
    emitted, ledger = _run()
    assert emitted == [] and asked == [OWN]
    assert ledger["biol"]["fetch_status"] == "failed" and "supplemental_roster_url" not in ledger["biol"]["coverage"]


def test_a_list_its_host_shuts_out_does_not_stop_the_unit_reading_its_own_page(read, stored, monkeypatch):
    pages, asked = read
    stored([])
    pages[OWN] = BeautifulSoup('<div class="card"><h3>Robin Okafor</h3><a href="/users/rokafor">page</a>'
                               '<p class="rank">Professor of Biology</p></div>', "html.parser")
    monkeypatch.setattr(faculty_graph, "robots_disallowed", lambda url: url == LIST)
    emitted, ledger = _run()
    assert [r["pi_name"] for r in emitted] == ["Robin Okafor"]
    assert ledger["biol"]["fetch_status"] == "ok"


def test_a_shallow_run_asks_for_nothing(read, stored):
    _, asked = read
    stored([_row("Dana Ellis")])
    assert faculty_graph.fetch_and_normalize(SCHOOL, deep=False) == [] and asked == []


def test_a_row_another_unit_holds_under_the_same_short_prefix_is_not_this_units(read, stored):
    other = _row("Dana Ellis")
    other["id"] = other["id"].replace("-biol-", "-biol-chem-")
    stored([other])
    assert faculty_graph._stored_active_rows(SCHOOL) == {"biol-chem": [other]}


@pytest.mark.parametrize("missing", ["urls", "container", "edition", "ladder_filter"])
def test_a_list_without_its_edition_or_its_rank_gate_is_a_config_error(missing):
    roster = {k: v for k, v in ROSTER.items() if k != missing}
    errors = faculty_graph.validate({**SCHOOL, "departments": [{**DEPT, "attesting_roster": roster}]})
    assert errors == ["BIOL: attesting_roster needs urls, container, edition and a ladder_filter with require"]


# --- a person two units hold -------------------------------------------------

CHEM_OWN = "https://www.example.edu/chemistry/faculty"
CHEM = {"short": "CHEM", "name": "Department of Chemistry", "majors": ["Chemistry"], "directory_url": CHEM_OWN,
        "scrape": {**DEPT["scrape"], "url": CHEM_OWN}}


def _card(name: str, link: str) -> BeautifulSoup:
    return BeautifulSoup(f'<div class="card"><h3>{name}</h3><a href="{link}">page</a>'
                         '<p class="rank">Professor of Chemistry</p></div>', "html.parser")


def _two_units(read, stored, first, second, chem_row=None):
    """Biology is refused and named by its list; Chemistry reads its page, which shows Biology's stored person."""
    pages, _ = read
    named = _row("Dana Ellis")
    stored([named] + ([chem_row] if chem_row else []))
    pages[LIST] = _page(RANKED)
    pages[CHEM_OWN] = _card("Dana Ellis", named["url"])
    emitted, ledger = _run({**SCHOOL, "departments": [first, second]},
                           ids=[named["id"]] + ([chem_row["id"]] if chem_row else []))
    return named, emitted, ledger


@pytest.mark.parametrize("first, second", [(DEPT, CHEM), (CHEM, DEPT)])
def test_a_named_stored_row_keeps_its_place_over_a_row_another_unit_would_mint(read, stored, first, second):
    # As when the unit reads its own page: the person keeps the one published row.
    named, emitted, ledger = _two_units(read, stored, first, second)
    assert [r["id"] for r in emitted] == [named["id"]]
    assert "listing_observation" in emitted[0]["metadata"]
    assert (ledger["biol"]["attested_count"], ledger["biol"]["observed_count"]) == (1, 0)
    assert ledger["chem"]["observed_count"] == 0 and ledger["chem"]["live_roster_count"] == 1
    assert len(ledger["chem"]["observed_entity_ids"]) == 1, "Chemistry read the person on its page"


@pytest.mark.parametrize("first, second", [(DEPT, CHEM), (CHEM, DEPT)])
def test_a_stored_row_that_was_read_takes_the_place_of_a_named_copy(read, stored, first, second):
    # The copy was not read. Chemistry's own stored row for the person was, and is the one emitted.
    chem_row = _row("Dana Ellis")
    chem_row["id"] = f"faculty-example-{faculty_graph._id_tail('CHEM', 'Dana Ellis')}"
    named, emitted, ledger = _two_units(read, stored, first, second, chem_row)
    assert [r["id"] for r in emitted] == [chem_row["id"]]
    assert "listing_observation" not in emitted[0]["metadata"]
    assert ledger["biol"].get("attested_count", 0) == 0 and ledger["biol"]["fetch_status"] == "failed"
    assert ledger["biol"]["observed_count"] == 0, "the copy was never part of what Biology read"
    assert ledger["chem"]["observed_entity_ids"] == [chem_row["id"]] and ledger["chem"]["observed_count"] == 1


# --- the sighting that is carried takes its list with it --------------------

def test_a_carried_sighting_takes_the_list_that_made_it_and_keeps_the_page_read():
    from src.collectors.uiuc_faculty import _carry_newest_liveness

    observation = {"name": "Dana Ellis", "source": LIST, "edition": "2026-2027", "checked_on": "2026-12-24"}
    named = {"last_seen_at": "2026-12-24T07:00:05", "listing_observation": observation}
    page_read = "2026-11-30T07:00:00"  # _row's own sighting

    # The list's day goes to the row kept, with the day that row's page was read.
    kept, dropped = _row("Dana Ellis"), _row("Dana Ellis", **named)
    _carry_newest_liveness(kept, dropped)
    assert kept["metadata"]["last_seen_at"] == "2026-12-24T07:00:05"
    assert kept["metadata"]["listing_observation"] == {**observation, "page_seen_at": page_read}
    assert source_page_seen_at(kept) == page_read and dropped["metadata"]["listing_observation"] == observation

    # The row kept is the named one: the other row's page read is the one on record.
    kept, dropped = _row("Dana Ellis", **named), _row("Dana Ellis")
    _carry_newest_liveness(kept, dropped)
    assert kept["metadata"]["last_seen_at"] == "2026-12-24T07:00:05"
    assert kept["metadata"]["listing_observation"] == {**observation, "page_seen_at": page_read}

    # Of two page reads the newer is kept.
    older = {**observation, "page_seen_at": "2026-10-01T07:00:00"}
    kept, dropped = _row("Dana Ellis", last_seen_at="2026-12-24T07:00:05", listing_observation=older), _row("Dana Ellis")
    _carry_newest_liveness(kept, dropped)
    assert source_page_seen_at(kept) == page_read
    kept = _row("Dana Ellis", last_seen_at="2026-12-24T07:00:05", listing_observation={**observation, "page_seen_at": page_read})
    _carry_newest_liveness(kept, _row("Dana Ellis", last_seen_at="2026-10-01T07:00:00"))
    assert source_page_seen_at(kept) == page_read

    # A page read on the list's day dates the row, in either order, and the list is left behind.
    for kept, dropped in ((_row("Dana Ellis", last_seen_at="2026-12-24T07:00:01"), _row("Dana Ellis", **named)),
                          (_row("Dana Ellis", **named), _row("Dana Ellis", last_seen_at="2026-12-24T07:00:01"))):
        _carry_newest_liveness(kept, dropped)
        assert kept["metadata"]["last_seen_at"] == "2026-12-24T07:00:01"
        assert "listing_observation" not in kept["metadata"]

    # A newer sighting from the department's own page leaves the old list behind.
    kept, dropped = _row("Dana Ellis", **named), _row("Dana Ellis", last_seen_at="2026-12-26T07:00:00")
    _carry_newest_liveness(kept, dropped)
    assert kept["metadata"]["last_seen_at"] == "2026-12-26T07:00:00"
    assert "listing_observation" not in kept["metadata"]

    # A row dated by its own page is left as it is, an old list record and all.
    kept = _row("Dana Ellis", last_seen_at="2026-12-24T07:00:05", listing_observation={**observation, "checked_on": "2026-12-20"})
    before = deepcopy(kept)
    _carry_newest_liveness(kept, _row("Dana Ellis"))
    assert kept == before

    # Neither row's page was ever read: there is no day to keep.
    bare = {"last_seen_at": None}
    kept, dropped = _row("Dana Ellis", **bare), _row("Dana Ellis", **named)
    _carry_newest_liveness(kept, dropped)
    assert kept["metadata"]["listing_observation"] == observation and source_page_seen_at(kept) is None


# --- the two schools --------------------------------------------------------

@pytest.mark.parametrize("module, host, units, without, bold_names", [
    # Columbia's bulletin prints names plain under bold headings; Haverford's catalogue prints each name in bold.
    (columbia_faculty, "bulletin.columbia.edu", 20, {"ECON", "HIST", "MATH", "EALAC", "MESAAS", "CLST", "CS", "EE", "IEOR"}, False),
    (haverford_faculty, "catalog.haverford.edu", 21, set(), True),
])
def test_the_units_a_catalogue_covers_name_its_pages(module, host, units, without, bold_names):
    school = module.SCHOOL
    assert faculty_graph.validate(school) == []
    listed = {d["short"]: d["attesting_roster"] for d in school["departments"] if d.get("attesting_roster")}
    assert len(listed) == units
    assert {d["short"] for d in school["departments"]} - set(listed) == without
    pages = [url for roster in listed.values() for url in roster["urls"]]
    assert len(pages) == len(set(pages)), "one page serves one unit"
    for url in pages:
        assert url.startswith(f"https://{host}/") and url.endswith("/")
    for short, roster in listed.items():
        unit = next(d for d in school["departments"] if d["short"] == short)
        assert unit["scrape"].get("render") is True, "only a unit read through the browser needs the list"
        assert roster["container"] == "#facultytextcontainer"
        assert roster.get("bold_names", False) is bold_names
        assert roster["throttle"] >= 1, "every unit of the school asks the one catalogue host"
        assert "emerit" in roster["ladder_filter"]["drop"] and "visiting" in roster["ladder_filter"]["drop"]
