"""Offline replay of the MIT Literature WordPress directory, 2026-12-22."""

from datetime import date

import pytest
from bs4 import BeautifulSoup

from backend.lib.contact_visibility import verified_send_target
from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import mit_faculty
from src.normalizers import deactivate_stale_faculty as stale

DIRECTORY = "https://lit.mit.edu/our-people/faculty/"
LIT = next(d for d in mit_faculty.SCHOOL["departments"] if d["short"] == "LIT")
SCHOOL = {**mit_faculty.SCHOOL, "departments": [LIT]}
# Published IDs predate the URL migration. This is a regression fixture, not
# an allowlist of the appointments the directory can supply in future.
PEOPLE = (
    ("598c64f9", "Sandy Alexandre", "sandy-alexandre", "Associate Professor – On leave Fall 2026 and Spring 2027"),
    ("8c8e9d61", "Arthur Bahr", "arthur-bahr", "Professor, Head"),
    ("b4220b5a", "Joshua Bennett", "joshua-bennett", "Professor, Distinguished Chair of the Humanities"),
    ("ef25430c", "Eugenie Brinkema", "eugenie-brinkema", "Professor"),
    ("8d6dbcbd", "Wiebke Denecke", "wiebke-denecke", "S. C. Fang Professor of Chinese Language and Culture"),
    ("27fda007", "Caitlyn Doyle", "caitlyn-doyle", "Lecturer"),
    ("bcd304d6", "Eric Driscoll", "eric-driscoll", "Lecturer"),
    ("138296cd", "Mary C. Fuller", "mary-c-fuller", "Professor"),
    ("0cfc8353", "Diana Henderson", "diana-henderson", "Arthur J. Conner Professor"),
    ("51b3bb2b", "Noel Jackson", "noel-jackson", "Associate Professor"),
    ("8a45447b", "Benjamin Mangrum", "benjamin-mangrum", "Associate Professor"),
    ("96873ac7", "Bruno Perreau", "bruno-perreau", "Cynthia L. Reed Professor of French Studies"),
    ("2f75890b", "Shankar Raman", "shankar-raman", "Professor"),
    ("1c1e6c2d", "Margery Resnick", "margery-resnick", "Associate Professor"),
    ("43a90093", "Jessica Ruffin", "jessica-ruffin", "Assistant Professor"),
    ("7dd299cd", "Stephanie Seed", "stephanie-seed", "Associate Professor"),
    ("2376027a", "Stephen Tapscott", "stephen-tapscott", "Professor"),
    ("1243ae30", "Joaquín Terrones", "joaquin-terrones", "Lecturer II"),
)


def _card(name="Ada Quill", slug="ada-quill", rank="Professor", contact="", *, url=None):
    url = url or f"https://lit.mit.edu/people/{slug}/"
    return f"""<div class="person-card"><a class="person-avatar-link" href="{url}"><img alt="{name}"></a>
      <h4 class="person-name"><a href="{url}">{name}</a></h4>
      <p class="person-role">{rank}</p><div class="person-contact">{contact}</div></div>"""


def _read(monkeypatch, cards, *, heading="Faculty", final=DIRECTORY, stamped=True):
    def fetch(url):
        assert url == DIRECTORY
        if cards is None:
            return None
        soup = BeautifulSoup(f"""<h1>{heading}</h1><div class="global-people-archive">
            <div class="people-grid people-grid--cols-3">{cards}</div></div>
            <footer><a href="mailto:someone.else@mit.edu">Email</a></footer>""", "html.parser")
        if stamped:
            ucb_common._mark_fetched_soup_observation(soup, requested_url=url, final_url=final)
        return soup

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    monkeypatch.setattr(faculty_graph, "_render_soup", lambda *a, **kw: pytest.fail("static roster"))
    ledger = {}
    rows = faculty_graph.fetch_and_normalize(SCHOOL, deep=True, unit_ledger=ledger)
    return rows, ledger


def test_moved_profiles_keep_all_published_ids_and_directory_ranks(monkeypatch):
    cards = "".join(_card(name, slug, title) for _, name, slug, title in PEOPLE)
    cards += _card("James Buzard", "james-buzard", "Professor Post-Tenure")
    cards += _card("Wyn Kelley", "wyn-kelley", "Senior Lecturer Emerita")
    rows, ledger = _read(monkeypatch, cards)
    assert LIT["directory_url"] == LIT["scrape"]["url"] == DIRECTORY
    assert ledger["lit"]["coverage"]["classified_nonfaculty_rows"] == 2
    assert {row["id"]: (row["pi_name"], row["url"], row["metadata"]["faculty_title"]) for row in rows} == {
        f"faculty-mit-lit-{suffix}": (name, f"https://lit.mit.edu/people/{slug}/", title)
        for suffix, name, slug, title in PEOPLE
    }
    for row in rows:
        assert row["source_url"] == row["url"]
        assert row["metadata"]["is_active"]
        evidence = row["metadata"]["faculty_title_observation"]
        assert evidence["source"] == DIRECTORY and evidence["profile"] == row["url"]
        assert evidence["title"] == row["metadata"]["faculty_title"]
        assert not row["contact_email"]


def test_spelling_variants_are_scoped_to_the_matching_profile(monkeypatch):
    rows, _ = _read(monkeypatch, _card("Joaquin Terrones", "joaquin-terrones", "Lecturer II")
                    + _card("Mary C Fuller", "mary-c-fuller")
                    + _card("Mary C Fuller", "joaquin-terrones"))
    assert {r["id"] for r in rows} == {"faculty-mit-lit-1243ae30", "faculty-mit-lit-138296cd"}


def test_new_person_can_join_but_only_their_card_supplies_contact(monkeypatch):
    mail = '<a href="mailto:Example.Person@mit.edu">example.person@mit.edu</a>'
    rows, _ = _read(monkeypatch, _card(contact=mail) + _card("Jules Finch", "jules-finch"))
    assert len(rows) == 2
    ada, jules = sorted(rows, key=lambda row: row["pi_name"])
    assert verified_send_target(ada) == "example.person@mit.edu"
    assert ada["metadata"]["email_source"] == "bound_directory_card"
    assert ada["metadata"]["contact_source_url"] == DIRECTORY
    assert not jules["contact_email"]
    unstamped, _ = _read(monkeypatch, _card(contact=mail), stamped=False)
    assert not unstamped[0]["contact_email"]


@pytest.mark.parametrize("contact", [
    '<a href="mailto:example.person@mit.edu.example.org">Email</a>',
    '<a href="mailto:lit@mit.edu">Email</a>',
    '<a href="mailto:example.person@mit.edu">other.person@mit.edu</a>',
    '<a href="mailto:example.person@mit.edu">Email</a><a href="mailto:other.person@mit.edu">Email</a>',
    '<a href="mailto:example.person@mit.edu?cc=other.person@mit.edu">Email</a>',
])
def test_unproven_contact_cannot_be_offered(monkeypatch, contact):
    rows, _ = _read(monkeypatch, _card(contact=contact))
    assert not rows[0]["contact_email"] and not verified_send_target(rows[0])
    assert "contact_verified_at" not in rows[0]["metadata"]


def test_archival_or_unrelated_cards_cannot_replace_a_published_identity(monkeypatch):
    invalid = ("", "Professor Emeritus", "Professor Post Tenure", "Professor Post-Tenure",
               "Lecturer Emerita", "Visiting Professor", "Staff", "Retired Professor")
    cards = "".join(_card(rank=title) for title in invalid)
    cards += "".join(_card(url=url) for url in (
        "https://lit.mit.edu/ada-quill/", "https://lit.mit.edu/people/ada-quill/?q=other",
        "https://lit.mit.edu.example.org/people/ada-quill/", "/people/jules-finch/",
    ))
    cards += _card().replace("ada-quill/", "wrong-person/", 1)
    cards += _card().replace("</h4>", "</h4><p class='person-role'>Professor Emeritus</p>")
    cards += _card(contact=_card("Jules Finch", "jules-finch"))
    assert not _read(monkeypatch, cards)[0]
    assert not _read(monkeypatch, _card(), heading="Staff")[0]
    assert not _read(monkeypatch, _card(), final="https://lit.mit.edu/our-people/staff/")[0]


@pytest.mark.parametrize("cards", [None, "", _card("Arthur Bahr", "arthur-bahr", "Professor, Head")])
def test_missing_or_partial_grid_cannot_retire_unseen_people(monkeypatch, cards):
    rows, ledger = _read(monkeypatch, cards)
    corpus = [{"id": "faculty-mit-lit-c9804bdd", "school": "mit", "source": SCHOOL["source"],
               "source_type": "faculty_research", "department": LIT["name"], "pi_name": "Janet Sylvester",
               "url": "https://lit.mit.edu/jsylvester/", "metadata": {"is_active": True, "last_seen_at": "2026-11-24"}}]
    stale.finalize_unit_ledger(ledger, corpus, SCHOOL["source"])
    assert not ledger["lit"]["retirement_authorized"]
    assert not any(r["id"] in {"faculty-mit-lit-c9804bdd", "faculty-mit-lit-5e6cf5db"} for r in rows)
    result = stale.deactivate_stale_faculty(corpus, {SCHOOL["source"]: ledger}, today=date(2026, 12, 22), dry_run=True)
    assert not result["proposals"]
