"""Penn State Smeal's directory: since late 2026 one Next.js page at
smeal.psu.edu/directory/faculty that carries everyone in the college (faculty,
staff, doctoral students, emeriti) in its flight payload, which the six
department units read once between them. Every person here is invented."""

import copy
import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools.psu_faculty import SCHOOL
from src.normalizers import deactivate_stale_faculty as retirement

URL = "https://smeal.psu.edu/directory/faculty"
CODES = {"ACCTG": "acctg", "FIN": "finance", "MGMT": "mgmt", "MKTG": "mktg", "SCIS": "scis", "RM": "rm"}
UNITS = [u for u in SCHOOL["departments"] if u["short"] in CODES]
SMEAL = {**SCHOOL, "departments": UNITS}


def person(name, code, title="Professor", *, context="Faculty", status="ACT", email=""):
    first, *middle, last = name.split()
    slug = name.lower().replace(" ", "-")
    return {"accessId": slug, "nameFirst": first, "nameMiddle": " ".join(middle) or "$undefined",
            "nameLast": last, "fullName": f"{last}, {first}", "titles": [f"{title} Some Department"],
            "departmentCodesLower": code.split("+"),
            "email": "$undefined" if email is None else email or f"{slug}@smeal.example.edu",
            "directoryUrl": f"/directory/person/{slug}", "context": context, "status": status,
            "emeritus": status == "EMR",
            "card": {"name": name, "role": {"title": title, "qualifier": ""}, "additionalRoles": []}}


def page(people, key="people", cuts=(9, 140, 141)):
    """The page as the server sends it: the payload cut into pushed strings."""
    payload = ('1:"$Sreact.fragment"\nb:["$","$L1e",null,'
               + json.dumps({key: people, "departments": [], "roleSlug": "faculty"},
                            separators=(",", ":")) + "]\n")
    pieces = [payload[a:b] for a, b in zip((0, *cuts), (*cuts, None), strict=True)]
    return ("<html><body><h1>Directory</h1><script>(self.__next_f=self.__next_f||[]).push([0])</script>"
            + "".join(f"<script>self.__next_f.push([1,{json.dumps(piece)}])</script>" for piece in pieces)
            + "</body></html>")


def read(monkeypatch, html, failure="http_503"):
    asked = []

    def fetch(url, **_kwargs):
        asked.append(url)
        if html is None:
            return ucb_common._fetch_failed(failure) if failure else None
        soup = BeautifulSoup(html, "html.parser")
        soup._ofe_final_url = url
        return soup

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    ledger: dict = {}
    rows = faculty_graph.fetch_and_normalize(SMEAL, deep=True, unit_ledger=ledger)
    return rows, asked, ledger


def test_the_six_departments_read_the_college_page_once_between_them(monkeypatch):
    rows, asked, ledger = read(monkeypatch, page([
        person("Ann Alpha", "acctg"),
        person("Ben Beta", "finance", "Associate Professor of Finance"),
        person("Cy Gamma", "mgmt", "Assistant Teaching Professor"),
        person("Di Delta", "mktg", "Clinical Professor"),
        person("Ed Epsilon", "scis", "Instructor of Supply Chain Management"),
        person("Flo Zeta", "rm+bires", "Professor of Real Estate"),
        person("Gil Eta", "acctg", "Academic Adviser", context="Staff"),
        person("Lou Mu", "acctg", "Professor of Practice", context="Staff"),
        person("Hal Theta", "finance", "PhD Student", context="Doctoral"),
        person("Ida Iota", "mgmt", "Director of the Honors Program"),
        person("Jo Kappa", "mktg", "Visiting Assistant Professor"),
        person("Kit Lambda", "uge", "Professor"),
    ]))

    assert asked == [URL]
    assert {(r["id"].split("-")[2], r["pi_name"]) for r in rows} == {
        ("acctg", "Ann Alpha"), ("fin", "Ben Beta"), ("mgmt", "Cy Gamma"),
        ("mktg", "Di Delta"), ("scis", "Ed Epsilon"), ("rm", "Flo Zeta")}
    ann = next(r for r in rows if r["pi_name"] == "Ann Alpha")
    assert ann["url"] == "https://smeal.psu.edu/directory/person/ann-alpha"
    assert ann["contact_email"] == "ann-alpha@smeal.example.edu"
    assert ann["metadata"]["faculty_title"] == "Professor"
    assert {e["shared_roster"] for e in ledger.values()} == {URL}
    assert ledger["acctg"]["coverage"]["raw_roster_rows"] == 3
    assert ledger["acctg"]["coverage"]["classified_nonfaculty_rows"] == 2


def test_a_title_the_page_does_not_state_and_an_address_it_leaves_out_are_not_made_up(monkeypatch):
    rows, _asked, _ledger = read(monkeypatch, page([
        person("Ann Alpha", "acctg", "Faculty"),
        person("Ben Beta", "acctg", email=None),
    ]))

    by_name = {r["pi_name"]: r for r in rows}
    assert set(by_name) == {"Ann Alpha", "Ben Beta"}
    assert by_name["Ann Alpha"]["metadata"]["faculty_title"] == ""
    assert "Faculty Ann Alpha" not in json.dumps(by_name["Ann Alpha"])
    assert not by_name["Ben Beta"]["contact_email"]
    assert "$undefined" not in json.dumps(rows)


def test_a_field_the_server_left_out_is_read_as_missing(monkeypatch):
    html = page([person("Ann Alpha", "acctg", email=None)])
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kw: BeautifulSoup(html, "html.parser"))

    rows, failure = faculty_graph._flight_json_rows(URL, "people")

    assert failure is None and len(rows) == 1
    assert rows[0]["email"] is None and rows[0]["nameMiddle"] is None
    assert rows[0]["card"]["name"] == "Ann Alpha"


def test_an_emeritus_under_the_title_held_before_is_left_out(monkeypatch):
    rows, _asked, ledger = read(monkeypatch, page([
        person("Ann Alpha", "acctg"),
        person("Ben Beta", "acctg", "Professor of Accounting", status="EMR"),
    ]))

    assert [r["pi_name"] for r in rows] == ["Ann Alpha"]
    assert ledger["acctg"]["coverage"]["classified_nonfaculty_rows"] == 1


@pytest.mark.parametrize("html", [
    page([person("Ann Alpha", "acctg")], key="staff"),
    "<html><body><h1>Directory</h1></body></html>",
    page([person("Ann Alpha", "acctg")]).replace("Ann Alpha", 'Ann " Alpha'),
    page([person("Ann Alpha", "acctg")]).replace("Ann Alpha", "Ann \\x3c Alpha"),
    page([person("Ann Alpha", "acctg")], cuts=(9, 140, 400))[:-300],
])
def test_a_page_without_its_people_reads_as_zero_rows(monkeypatch, html):
    rows, asked, ledger = read(monkeypatch, html)

    assert rows == [] and asked == [URL]
    assert {e["parse_status"] for e in ledger.values()} == {"zero_rows"}


def test_a_pushed_string_the_reader_cannot_take_apart_leaves_no_shorter_list(monkeypatch):
    """Three people pushed one a string: without the middle string the other
    two still join into a list that parses."""
    people = [person(name, "acctg") for name in ("Ann Alpha", "Ben Beta", "Cy Gamma")]
    first, second, third = (json.dumps(p, separators=(",", ":")) for p in people)
    pieces = ['b:["$","$L1e",null,{"people":[' + first + ",", second + ",", third + '],"roleSlug":"faculty"}]\n']

    def served(spacing):
        pushes = [f"self.__next_f.push([1,{json.dumps(piece)}])" for piece in pieces]
        pushes[1] = pushes[1].replace("push([1,", "push([1," + spacing)
        return "<html><body>" + "".join(f"<script>{push}</script>" for push in pushes) + "</body></html>"

    rows, _asked, _ledger = read(monkeypatch, served(""))
    assert sorted(r["pi_name"] for r in rows) == ["Ann Alpha", "Ben Beta", "Cy Gamma"]

    rows, _asked, ledger = read(monkeypatch, served(" "))
    assert rows == []
    assert {e["parse_status"] for e in ledger.values()} == {"zero_rows"}


@pytest.mark.parametrize("failure, reason", [("http_503", "http_503"), (None, "fetch_failed")])
def test_a_page_that_does_not_load_is_asked_for_once_and_every_unit_says_why(monkeypatch, failure, reason):
    rows, asked, ledger = read(monkeypatch, None, failure)

    assert rows == [] and asked == [URL]
    assert {(e["fetch_status"], e["failure_reason"]) for e in ledger.values()} == {("failed", reason)}


def _stored_and_reread(monkeypatch, change):
    """Rows stored from a read sixty days ago, then today's read of the page
    after ``change``: the ledger and what the retirement pass proposes."""
    people = [person(f"{given} {unit.title()}son", code)
              for unit, code in CODES.items()
              for given in ("Ann", "Ben", "Cy", "Di", "Ed", "Flo")]
    stored, _asked, _ledger = read(monkeypatch, page(people))
    assert len(stored) == 36
    long_ago = (date.today() - timedelta(days=60)).isoformat() + "T00:00:00+00:00"
    for row in stored:
        row["metadata"].update(last_seen_at=long_ago, first_seen_at=long_ago, is_active=True)
    corpus = copy.deepcopy(stored)
    by_id = {row["id"]: row for row in corpus}

    after = change(people)
    rows, _asked, ledger = read(monkeypatch, after if isinstance(after, str) else page(after))
    for row in rows:
        by_id[row["id"]].update(copy.deepcopy(row))
    retirement.finalize_unit_ledger(ledger, corpus, SCHOOL["source"])
    result = retirement.deactivate_stale_faculty(
        corpus, {SCHOOL["source"]: ledger}, today=date.today(), dry_run=True,
        run_start_active_ids=frozenset(by_id))
    return ledger, {by_id[p["entity_id"]]["pi_name"] for p in result["proposals"]}


def test_a_stored_person_now_emeritus_or_gone_is_retired_and_one_under_another_unit_is_kept(monkeypatch):
    def change(people):
        after = [p for p in copy.deepcopy(people) if p["card"]["name"] != "Ann Acctgson"]
        for p in after:
            if p["card"]["name"] == "Ben Acctgson":
                p.update(status="EMR", emeritus=True)       # the title stays "Professor"
            if p["card"]["name"] == "Cy Acctgson":
                p["departmentCodesLower"] = ["uge"]         # still an active professor
        return after

    ledger, proposed = _stored_and_reread(monkeypatch, change)

    assert {e["shared_roster_check"]["withheld"] for e in ledger.values()} == {None}
    assert {e["shared_roster_check"]["observed_count"] for e in ledger.values()} == {33}
    assert proposed == {"Ann Acctgson", "Ben Acctgson"}


def test_a_page_that_lists_too_few_of_the_stored_people_retires_no_one(monkeypatch):
    def change(people):
        return [p for p in people if p["card"]["name"].split()[0] not in ("Ann", "Ben")]

    ledger, proposed = _stored_and_reread(monkeypatch, change)

    assert {e["shared_roster_check"]["withheld"] for e in ledger.values()} == {"shared_roster_short"}
    assert proposed == set()


def test_a_page_that_comes_without_its_people_after_a_good_read_retires_no_one(monkeypatch):
    ledger, proposed = _stored_and_reread(monkeypatch, lambda people: "<html><body><h1>Directory</h1></body></html>")

    assert {e["parse_status"] for e in ledger.values()} == {"zero_rows"}
    assert proposed == set()


def test_every_pinned_name_is_a_stored_person_of_its_unit():
    """The directory writes some stored people's names another way; each pin
    maps today's spelling to the one a stored id was made from."""
    shard = Path(__file__).resolve().parents[1] / "data/processed/shards/psu.json"
    stored = {row["id"] for row in json.loads(shard.read_text(encoding="utf-8"))}
    pins = [(unit["short"], now, then) for unit in UNITS for now, then in unit["id_names"].items()]

    assert len(pins) == 20
    for short, now, then in pins:
        assert now != then
        assert f"faculty-psu-{faculty_graph._id_tail(short, then)}" in stored
