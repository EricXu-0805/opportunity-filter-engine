"""A same-person collapse keeps the stored row, and that row takes the newest
sighting when the sighting is its own (M140).

Every pass that folds one person's rows into one keeps the id published
first. A row stored under a spelling the page no longer writes ("Ana
Belmonte, Ph.D., P.E.") is kept over the row this run read ("Ana Belmonte"),
so the person kept the old row's ``last_seen_at`` after every refresh and
read as stale. The uiuc dedups already carry the newest sighting onto the
survivor (#815); these pin the same rule on every other path, without
changing which row survives.

Only a sighting of the survivor's own listing moves: a row of its own scrape
unit under the same person's name, or a row on a profile page the refresh
observed as one person's identity. deactivate_stale_faculty runs before the
collapse, so a sighting carried every week from another department, through a
school directory page, or from a colleague on a shared inbox would keep a row
its own department dropped inside the grace window for ever.

A test whose docstring starts with "Guard" holds on every version of this
code; every other test fails without the rule it names.
"""
from __future__ import annotations

import copy
from datetime import date, timedelta

import pytest

from src.collectors import faculty_graph as fg
from src.collectors.ucb_common import (
    collapse_ucb_joint_appointments,
    drop_joint_appointment_duplicates,
)
from src.normalizers.deactivate_stale_faculty import (
    canonical_profile_url,
    deactivate_stale_faculty,
    identity_key,
    observed_profile_pages,
)

OLD = "2026-07-18T07:02:23.799409"
MID = "2026-09-12T08:15:00.000000"
NEW = "2026-10-17T11:30:39.500947"
RETIRED = {"is_active": False, "deactivated_at": "2026-08-10",
           "deactivation_reason": "absent_from_directory_rescrape"}


def _row(rid, name, *, school="testu", dept="Department of Testing", url="",
         email=None, keywords=(), seen=NEW, source=None, **meta):
    return {
        "id": rid, "source": source or f"{school}_faculty",
        "source_type": "faculty_research", "school": school,
        "department": dept, "pi_name": name, "url": url,
        "contact_email": email, "keywords": list(keywords),
        "metadata": {"is_active": True, "last_seen_at": seen, **meta},
    }


def _pairs():
    """(pass, stored stale row, fresh row this run minted that it absorbs,
    profile pages the refresh observed, whether the fresh row's sighting is
    the stale row's own)."""
    for label, pages, own in (
            ("url_and_name", frozenset({"testu.edu/users/ana-belmonte"}), True),
            ("url_and_name_unobserved", frozenset(), False)):
        # One profile page linked from two departments' directories, one of
        # them writing it in capitals with a trailing slash. It is the
        # person's page across units only when the refresh observed it so.
        yield (label,
               _row("faculty-testu-cee-0000aaaa", "Ana Belmonte, Ph.D., P.E.",
                    dept="Department of Civil Engineering",
                    url="https://www.testu.edu/users/Ana-Belmonte/",
                    keywords=["hydrology", "climate extremes"], seen=OLD),
               _row("faculty-testu-ess-0000bbbb", "Ana Belmonte",
                    dept="Department of Earth System Science",
                    url="https://www.testu.edu/users/ana-belmonte", seen=NEW),
               pages, own)
    # One unit whose page moved the profile link to another host.
    yield ("syndicated_slug",
           _row("faculty-testu-ee-0000aaaa", "Jo Smith", url="https://cms.testu.edu/people/jsmith",
                keywords=["optics", "lasers"], seen=OLD),
           _row("faculty-testu-ee-0000bbbb", "Jo Smith", url="https://ee.testu.edu/people/jsmith",
                keywords=["optics"], seen=NEW),
           frozenset(), True)
    # One unit's rows on its own directory page, the stored name in HTML entities.
    listing = "https://www.testu.edu/faculty-directory.php"
    yield ("same_email",
           _row("faculty-testu-chem-0000aaaa", "Jos&eacute; Ib&aacute;&ntilde;ez", url=listing,
                email="person1@testu.edu", seen=OLD),
           _row("faculty-testu-chem-0000bbbb", "José Ibáñez", url=listing,
                email="person1@testu.edu", seen=NEW),
           frozenset(), True)
    # One unit whose page now adds a degree the stored name lacks.
    yield ("degree_suffix",
           _row("faculty-testu-nurs-0000aaaa", "Dana Ellis", email="person5@testu.edu",
                url="https://nurs.testu.edu/people/dana-ellis", keywords=["palliative care"],
                seen=OLD),
           _row("faculty-testu-nurs-0000bbbb", "Dana Ellis DNP", email="person5@testu.edu",
                url="https://nurs.testu.edu/people/dana-ellis-dnp", seen=NEW),
           frozenset(), True)
    # Another department's listing, on another page.
    yield ("cross_unit_email",
           _row("faculty-testu-math-0000aaaa", "Pat Q. Smith", dept="Department of Mathematics",
                url="https://math.testu.edu/people/psmith", email="person4@testu.edu",
                keywords=["topology", "geometry"], seen=OLD),
           _row("faculty-testu-stat-0000bbbb", "Pat Smith", dept="Department of Statistics",
                url="https://stat.testu.edu/people/pat-smith", email="person4@testu.edu",
                seen=NEW),
           frozenset(), False)
    # One collector's two units that print one department name.
    yield ("same_label_other_unit",
           _row("faculty-testu-cs-0000aaaa", "Pat Q. Smith", dept="Computer Science",
                url="https://cs.testu.edu/people/psmith", email="person4@testu.edu",
                keywords=["compilers", "verification"], seen=OLD),
           _row("faculty-testu-csaff-0000bbbb", "Pat Smith", dept="Computer Science",
                url="https://affiliates.testu.edu/people/pat-smith", email="person4@testu.edu",
                seen=NEW),
           frozenset(), False)
    yield ("medical_seed",
           _row("faculty-jhu-bme-0000aaaa", "Pat Lee", school="jhu",
                dept="Department of Biomedical Engineering",
                url="https://bme.testu.edu/pat-lee", seen=OLD),
           _row("faculty-jhu-som-bme-0000bbbb", "Pat Lee", school="jhu",
                dept="School of Medicine — Biomedical Engineering",
                url="https://som.testu.edu/pat-lee", seen=NEW),
           frozenset(), False)
    yield ("umbrella",
           _row("faculty-gatech-ic-0000aaaa", "Kim Park", school="gatech",
                dept="School of Interactive Computing",
                url="https://ic.testu.edu/kim-park", seen=OLD),
           _row("faculty-gatech-coc-0000bbbb", "Kim Park", school="gatech",
                dept="College of Computing", url="https://cc.testu.edu/kim-park", seen=NEW),
           frozenset(), False)
    # One unit's office inbox on two colleagues who share a first name: the
    # email pass folds them, but one person's listing is not the other's.
    yield ("shared_inbox_first_name",
           _row("faculty-testu-math-0000aaaa", "John Smith", dept="Department of Mathematics",
                url="https://math.testu.edu/people/jsmith", email="office@math.testu.edu",
                keywords=["topology", "geometry"], seen=OLD),
           _row("faculty-testu-math-0000bbbb", "John Doe", dept="Department of Mathematics",
                url="https://math.testu.edu/people/jdoe", email="office@math.testu.edu",
                seen=NEW),
           frozenset(), False)


@pytest.mark.parametrize("label,stale,fresh,pages,own", list(_pairs()),
                         ids=[p[0] for p in _pairs()])
def test_the_kept_row_takes_only_its_own_fresher_sighting(label, stale, fresh, pages, own):
    sid, name = stale["id"], stale["pi_name"]
    out = fg.collapse_same_person_faculty([stale, fresh], person_pages=pages,
                                          published_ids=frozenset({sid}))
    # Which row survives, its id and its name are unchanged.
    assert [o["id"] for o in out["kept"]] == [sid]
    kept = out["kept"][0]
    assert kept["pi_name"] == name
    assert kept["metadata"]["last_seen_at"] == (NEW if own else OLD)
    assert kept["metadata"]["is_active"] is True


def test_the_kept_row_is_never_backdated():
    """Guard: an older dropped row leaves the kept row's date alone."""
    profile = "https://www.testu.edu/users/ana-belmonte"
    kept = _row("faculty-testu-cee-0000aaaa", "Ana Belmonte, Ph.D., P.E.", url=profile,
                keywords=["hydrology", "climate extremes"], seen=NEW)
    older = _row("faculty-testu-cee-0000bbbb", "Ana Belmonte", url=profile, seen=OLD)
    out = fg.collapse_same_person_faculty([kept, older])
    assert [o["id"] for o in out["kept"]] == ["faculty-testu-cee-0000aaaa"]
    assert kept["metadata"]["last_seen_at"] == NEW


def test_a_retired_row_listed_again_in_its_unit_comes_back():
    """The #815 rule in full: a row of the kept row's own unit listed after
    the kept row was retired disproves the retirement. No collapse pass keeps
    a retired row beside a listed one today, so this pins the merge itself."""
    profile = "https://www.testu.edu/users/lee-chen"
    survivor = _row("faculty-testu-test-0000aaaa", "Lee Chen", url=profile, seen=OLD, **RETIRED)
    listed = _row("faculty-testu-test-0000bbbb", "Lee Chen", url=profile, seen=NEW)
    fg._merge_faculty_fields(survivor, listed)
    meta = survivor["metadata"]
    assert (meta["last_seen_at"], meta["is_active"]) == (NEW, True)
    assert "deactivated_at" not in meta and "deactivation_reason" not in meta


_COVERAGE = {"raw_roster_rows": 2, "parsed_faculty_rows": 2, "classified_nonfaculty_rows": 0,
             "unparsed_rows": 0, "ambiguous_rows": 0, "parser_errors": 0,
             "partial_render_rows": 0, "duplicate_rows": 0, "identity_match_failures": 0}


def _read(unit, rows, day, directory=None):
    """An authorised, complete read of one unit that listed ``rows``. A row
    whose link is the unit's directory page is recorded by its address, as an
    identity a directory page cannot be."""
    unit_url = directory or f"https://{unit}.testu.edu/people/"
    listing = {canonical_profile_url(unit_url)}
    return {"unit_id": unit, "fetch_status": "ok", "parse_status": "ok",
            "validation_status": "ok", "roster_source_confirmed": True,
            "coverage": dict(_COVERAGE), "retirement_authorized": True,
            "observed_entity_ids": [r["id"] for r in rows],
            "observed_identities": [list(identity_key(r, listing)) for r in rows],
            "school": "testu", "source": "testu_faculty",
            "started_at": f"{day.isoformat()}T09:00:00+00:00", "unit_url": unit_url}


def _at(day):
    return f"{day.isoformat()}T10:00:00"


def _upsert(corpus, emitted):
    """The id-keyed merge: a stored id takes the fresh row's metadata."""
    by_id = {o["id"]: o for o in corpus}
    for row in emitted:
        if row["id"] in by_id:
            by_id[row["id"]]["metadata"] = copy.deepcopy(row["metadata"])
        else:
            corpus.append(copy.deepcopy(row))


def _refresh(corpus, ledger, day, published):
    """One weekly refresh after the merge, in the refresh_all order: retire,
    then collapse with the profile pages the run observed and the ids the
    corpus held before the merge."""
    fetched = {"testu_faculty": ledger}
    deactivate_stale_faculty(corpus, fetched, today=day)
    return fg.collapse_same_person_faculty(
        corpus, person_pages=observed_profile_pages(fetched), published_ids=published)["kept"]


@pytest.mark.parametrize("shared", [False, True], ids=["own_pages", "school_directory_page"])
def test_a_row_its_own_department_dropped_still_retires(shared):
    """Mathematics stops listing a cross-listed professor after the first week;
    Statistics keeps listing them under the same address, on its own page or
    on the school directory page both departments' rows link. The Mathematics
    row is the stored one and keeps the person, so if it took the Statistics
    sighting it would never leave the grace window, showing a department no page
    states any more. It retires after the grace and the Statistics row is shown."""
    start = date(2026, 9, 1)
    directory = "https://www.testu.edu/people/faculty-directory/" if shared else None
    math = _row("faculty-testu-math-0000aaaa", "Pat Q. Smith", dept="Department of Mathematics",
                url=directory or "https://math.testu.edu/people/psmith",
                email="person4@testu.edu", keywords=["topology", "geometry"], seen=_at(start))
    stat = _row("faculty-testu-stat-0000bbbb", "Pat Smith", dept="Department of Statistics",
                url=directory or "https://stat.testu.edu/people/pat-smith",
                email="person4@testu.edu")
    other = _row("faculty-testu-math-0000cccc", "Lee Chen", dept="Department of Mathematics",
                 url="https://math.testu.edu/people/lchen", email="person3@testu.edu")
    corpus = [math, other]
    for week in range(5):
        day = start + timedelta(days=7 * week)
        listed_math = [other] + ([math] if week == 0 else [])
        for row in listed_math:
            row["metadata"]["last_seen_at"] = _at(day)
        emitted = copy.deepcopy(stat)
        emitted["metadata"]["last_seen_at"] = _at(day)
        published = frozenset(o["id"] for o in corpus)
        _upsert(corpus, [emitted])
        corpus = _refresh(corpus, {"math": _read("math", listed_math, day, directory),
                                   "stat": _read("stat", [emitted], day, directory)}, day, published)
        shown = [(o["id"], o["metadata"]["last_seen_at"], o["metadata"]["is_active"])
                 for o in corpus if o["contact_email"] == "person4@testu.edu"]
        if week < 3:
            # Inside the grace: the stored row survives, with its own date.
            assert shown == [(math["id"], _at(start), True)]
    assert shown == [(math["id"], _at(start), False), (stat["id"], _at(day), True)]


@pytest.mark.parametrize("left_name,listed_name", [
    ("John Smith", "John Doe"),            # a shared first name
    ("Mei Tanaka", "Ren Tanaka"),          # a shared surname
    ("R. Tanaka", "Mei Tanaka"),           # an initial and a shared surname
    ("Ana Ruiz Vega", "Ana Ruiz Soto"),    # two shared words, neither name inside the other
], ids=["first_name", "surname", "initial_and_surname", "two_shared_words"])
def test_a_colleague_on_a_shared_inbox_does_not_keep_a_departed_row(left_name, listed_name):
    """One department's office inbox sits on two colleagues who share a name
    word, so the collapse folds the listed one into the departed, stored one.
    The listed colleague's sighting is not the departed one's: the departed row
    retires after the grace and the listed colleague is shown."""
    start = date(2026, 9, 1)
    inbox = "office@math.testu.edu"
    left = _row("faculty-testu-math-0000aaaa", left_name, dept="Department of Mathematics",
                url="https://math.testu.edu/people/jsmith", email=inbox,
                keywords=["topology", "geometry"], seen=_at(start))
    listed = _row("faculty-testu-math-0000bbbb", listed_name, dept="Department of Mathematics",
                  url="https://math.testu.edu/people/jdoe", email=inbox)
    corpus = [left]
    for week in range(5):
        day = start + timedelta(days=7 * week)
        if week == 0:
            left["metadata"]["last_seen_at"] = _at(day)
        emitted = copy.deepcopy(listed)
        emitted["metadata"]["last_seen_at"] = _at(day)
        published = frozenset(o["id"] for o in corpus)
        _upsert(corpus, [emitted])
        read = [emitted] + ([left] if week == 0 else [])
        corpus = _refresh(corpus, {"math": _read("math", read, day)}, day, published)
        shown = [(o["pi_name"], o["metadata"]["last_seen_at"], o["metadata"]["is_active"])
                 for o in corpus if o["contact_email"] == inbox]
        if week < 3:
            assert shown == [(left_name, _at(start), True)]
    assert shown == [(left_name, _at(start), False), (listed_name, _at(day), True)]


def test_a_unit_directory_page_is_nobodys_profile_page():
    """A linkless card links its unit's directory page, and a refresh can
    record that page among the unit's identities. Two departments sharing one
    school directory page then give one person two rows on it; the page does
    not say which department lists them, so no date crosses between them."""
    directory = "https://www.testu.edu/people/faculty-directory/"
    day = date(2026, 10, 17)
    math = _row("faculty-testu-math-0000aaaa", "Pat Q. Smith", dept="Department of Mathematics",
                url=directory, email="person4@testu.edu", keywords=["topology", "geometry"],
                seen=OLD)
    stat = _row("faculty-testu-stat-0000bbbb", "Pat Smith", dept="Department of Statistics",
                url=directory, email="person4@testu.edu", seen=NEW)
    recorded = {}
    for unit, row in (("math", math), ("stat", stat)):
        recorded[unit] = _read(unit, [row], day, directory)
        recorded[unit]["observed_identities"] = [list(identity_key(row))]
    assert ["url", "testu.edu/people/faculty-directory"] in recorded["stat"]["observed_identities"]
    pages = observed_profile_pages({"testu_faculty": recorded})
    out = fg.collapse_same_person_faculty([math, stat], person_pages=pages,
                                          published_ids=frozenset({math["id"]}))
    assert [o["id"] for o in out["kept"]] == [math["id"]]
    assert math["metadata"]["last_seen_at"] == OLD


def test_a_page_several_people_link_is_nobodys_profile_page():
    """A profile script that keeps the person in its query reduces to one page
    for every person it serves, and the refresh observes that page. Rows of
    several people on it make it no one's profile, so the date stays put."""
    script = "https://www.testu.edu/people/profile.html?id="
    math = _row("faculty-testu-math-0000aaaa", "Pat Q. Smith", dept="Department of Mathematics",
                url=script + "17", keywords=["topology", "geometry"], seen=OLD)
    stat = _row("faculty-testu-stat-0000bbbb", "Pat Smith", dept="Department of Statistics",
                url=script + "17", seen=NEW)
    others = [_row("faculty-testu-math-0000cccc", "Lee Chen", dept="Department of Mathematics",
                   url=script + "18", seen=NEW),
              _row("faculty-testu-stat-0000dddd", "Kim Park", dept="Department of Statistics",
                   url=script + "19", seen=NEW)]
    page = canonical_profile_url(script + "17")
    out = fg.collapse_same_person_faculty([math, stat, *others], person_pages=frozenset({page}),
                                          published_ids=frozenset({math["id"]}))
    assert math["id"] in [o["id"] for o in out["kept"]]
    assert stat["id"] not in [o["id"] for o in out["kept"]]
    assert math["metadata"]["last_seen_at"] == OLD


def test_ucb_collapse_keeps_the_listed_row_over_a_retired_richer_one():
    """collapse_ucb_joint_appointments also folds retired rows. The richer row
    retired from its own department used to win, so the person was not shown
    although another department's page listed them this run."""
    retired = _row("faculty-ucb-me-0000aaaa", "Toni M. Varga", school="ucb",
                   source="ucb_me_faculty", dept="Mechanical Engineering",
                   keywords=["biomechanics", "bone"], seen=OLD, **RETIRED)
    listed = _row("faculty-ucb-bioe-0000bbbb", "Toni Varga", school="ucb",
                  source="ucb_bioe_faculty", dept="Bioengineering", seen=NEW)
    out = collapse_ucb_joint_appointments([retired, listed])
    assert [o["id"] for o in out["kept"]] == ["faculty-ucb-bioe-0000bbbb"]
    assert listed["pi_name"] == "Toni Varga"
    assert listed["metadata"]["is_active"] is True
    assert listed["metadata"]["last_seen_at"] == NEW
    # The retired row is not brought back by the fold either.
    assert retired["metadata"]["is_active"] is False


def test_ucb_collapse_of_retired_rows_takes_only_its_own_departments_sighting():
    """With no listed row the richer retired row survives the fold, still
    retired. It takes the sighting of its own department's row under another
    spelling, not another department's, even when all three link one profile
    page: a Berkeley department retires a row by its date alone."""
    page = "https://research.testu.edu/faculty/toni-varga"
    survivor = _row("faculty-ucb-me-0000aaaa", "Toni M. Varga", school="ucb",
                    source="ucb_me_faculty", dept="Mechanical Engineering", url=page,
                    keywords=["biomechanics", "bone"], seen=OLD, **RETIRED)
    renamed = _row("faculty-ucb-me-0000bbbb", "Toni Varga", school="ucb", url=page,
                   source="ucb_me_faculty", dept="Mechanical Engineering", seen=MID, **RETIRED)
    other = _row("faculty-ucb-bioe-0000cccc", "Toni Varga", school="ucb", url=page,
                 source="ucb_bioe_faculty", dept="Bioengineering", seen=NEW, **RETIRED)
    out = collapse_ucb_joint_appointments([survivor, renamed, other])
    assert [o["id"] for o in out["kept"]] == ["faculty-ucb-me-0000aaaa"]
    meta = survivor["metadata"]
    assert meta["last_seen_at"] == MID
    assert meta["is_active"] is False
    assert meta["deactivated_at"] == RETIRED["deactivated_at"]


def _berkeley_twice(shared: str) -> tuple[dict, dict]:
    """One person under two Berkeley departments: the richer row the collapse
    keeps and the one it drops, the same by name or by address and profile slug."""
    kept = _row("faculty-ucb-bioe-0000aaaa", "Toni Varga", school="ucb", source="ucb_bioe_faculty",
                dept="Bioengineering", url="https://bioe.testu.edu/people/toni-varga",
                email="person6@testu.edu", keywords=["biomechanics", "bone"])
    dup = _row("faculty-ucb-me-0000bbbb", "Antonia Varga" if shared == "address_and_slug" else "Toni M. Varga",
               school="ucb", source="ucb_me_faculty", dept="Mechanical Engineering",
               url="https://me.testu.edu/people/toni-varga", email="person6@testu.edu")
    return kept, dup


@pytest.mark.parametrize("shared", ["name", "address_and_slug"])
def test_ucb_collapse_keeps_a_published_duplicate_inactive_naming_the_row_kept(shared):
    """A row the Berkeley collapse drops is deleted only when this run minted
    it: a published id may sit in a student's saved list, so it stays, inactive,
    naming the row kept, as the same-person collapse keeps one."""
    kept, dup = _berkeley_twice(shared)
    out = collapse_ucb_joint_appointments([kept, dup], published_ids=frozenset({kept["id"], dup["id"]}),
                                          today=date(2026, 11, 9))
    assert [o["id"] for o in out["kept"]] == [kept["id"], dup["id"]]
    assert (out["removed"], out["archived"]) == (0, 1)
    assert kept["metadata"]["is_active"] is True
    assert {k: dup["metadata"].get(k) for k in ("is_active", "deactivated_at", "deactivation_reason",
                                                 "duplicate_of")} == {
        "is_active": False, "deactivated_at": "2026-11-09",
        "deactivation_reason": fg.DUPLICATE_REASON, "duplicate_of": kept["id"]}


@pytest.mark.parametrize("shared", ["name", "address_and_slug"])
def test_ucb_collapse_still_deletes_a_duplicate_minted_this_run(shared):
    kept, dup = _berkeley_twice(shared)
    out = collapse_ucb_joint_appointments([kept, dup], published_ids=frozenset({kept["id"]}))
    assert [o["id"] for o in out["kept"]] == [kept["id"]]
    assert (out["removed"], out["archived"]) == (1, 0)


def test_ucb_collapse_leaves_a_row_already_archived_as_a_duplicate_alone(caplog):
    """An archived duplicate keeps the address it had. Merged again on the next
    run, it would put back an address the shared-mailbox passes cleared from the
    live row, and log the person's name again, every run."""
    kept, dup = _berkeley_twice("name")
    published = frozenset({kept["id"], dup["id"]})
    collapse_ucb_joint_appointments([kept, dup], published_ids=published, today=date(2026, 11, 9))
    kept["contact_email"] = None
    with caplog.at_level("INFO", logger="src.collectors.ucb_common"):
        out = collapse_ucb_joint_appointments([kept, dup], published_ids=published, today=date(2026, 11, 16))
    assert (out["removed"], out["archived"]) == (0, 0)
    assert kept["contact_email"] is None
    assert (dup["metadata"]["deactivated_at"], dup["metadata"]["duplicate_of"]) == ("2026-11-09", kept["id"])
    assert "Collapsing" not in caplog.text


def test_ucb_collapse_keeps_a_published_retired_row_with_its_own_retirement():
    retired = _row("faculty-ucb-me-0000aaaa", "Toni M. Varga", school="ucb",
                   source="ucb_me_faculty", dept="Mechanical Engineering",
                   keywords=["biomechanics", "bone"], seen=OLD, **RETIRED)
    listed = _row("faculty-ucb-bioe-0000bbbb", "Toni Varga", school="ucb",
                  source="ucb_bioe_faculty", dept="Bioengineering", seen=NEW)
    out = collapse_ucb_joint_appointments([retired, listed], published_ids=frozenset({retired["id"], listed["id"]}))
    assert [o["id"] for o in out["kept"]] == [retired["id"], listed["id"]]
    assert retired["metadata"] == {**RETIRED, "last_seen_at": OLD, "duplicate_of": listed["id"]}
    assert listed["metadata"]["is_active"] is True


def test_ucb_collapse_keeps_the_date_of_a_duplicate_its_department_lists_again():
    """The merge replaces the stored row of a card listed again, stamps
    included; the run-start stamps keep the day it was first archived."""
    kept, dup = _berkeley_twice("name")
    archived = {dup["id"]: {"deactivated_at": "2026-10-30", "duplicate_of": kept["id"]}}
    out = collapse_ucb_joint_appointments([kept, dup], published_ids=frozenset({kept["id"], dup["id"]}),
                                          today=date(2026, 11, 9), archived=archived)
    assert out["archived"] == 0
    assert (dup["metadata"]["deactivated_at"], dup["metadata"]["duplicate_of"]) == ("2026-10-30", kept["id"])


def test_ucb_merge_keeps_a_department_that_lists_the_person():
    """drop_joint_appointment_duplicates kept this run's row out whenever
    another ucb source had stored the person, even as a retired row: the
    person then disappeared for good."""
    stored = _row("faculty-ucb-eecs-0000aaaa", "Robin Hale", school="ucb",
                  source="ucb_eecs_faculty", email="person2@testu.edu",
                  seen=OLD, **RETIRED)
    incoming = _row("faculty-ucb-stat-0000bbbb", "Robin Hale", school="ucb",
                    source="ucb_stat_faculty", email="person2@testu.edu", seen=NEW)
    kept, dropped = drop_joint_appointment_duplicates([incoming], [stored])
    assert (kept, dropped) == ([incoming], 0)
    assert stored["metadata"]["is_active"] is False
    assert stored["metadata"]["last_seen_at"] == OLD


@pytest.mark.parametrize("stat_url", [
    "https://www.testu.edu/people/robin-hale",
    "https://statistics.testu.edu/people/robin-hale",
], ids=["same_profile_page", "own_department_page"])
def test_ucb_merge_leaves_the_stored_row_its_own_date(stat_url):
    """The stored row of another ucb source stays and this run's row is
    dropped. The stored row keeps its own date, even on the same profile page:
    its department retires it by that date alone."""
    stored = _row("faculty-ucb-eecs-0000aaaa", "Robin Hale", school="ucb",
                  source="ucb_eecs_faculty", email="person2@testu.edu",
                  url="https://www.testu.edu/people/robin-hale", seen=OLD)
    incoming = _row("faculty-ucb-stat-0000bbbb", "Robin Hale", school="ucb",
                    source="ucb_stat_faculty", email="person2@testu.edu",
                    url=stat_url, seen=NEW)
    kept, dropped = drop_joint_appointment_duplicates([incoming], [stored])
    assert (kept, dropped) == ([], 1)
    assert stored["metadata"]["last_seen_at"] == OLD
    assert stored["metadata"]["is_active"] is True


def test_a_berkeley_row_its_department_dropped_gives_way_to_the_listing_one():
    """EECS stops listing a jointly appointed professor after the first week;
    Statistics keeps listing them on the same profile page. Each weekly refresh
    merges EECS, then Statistics (another department's stored row wins), then
    retires each department's rows by count and date and folds the rest. The
    EECS row retires after the grace and the Statistics row is shown."""
    start = date(2026, 9, 1)
    profile = "https://www.testu.edu/people/robin-hale"
    eecs_dept = "Electrical Engineering and Computer Sciences"

    def ucb_row(rid, name, source, dept, day):
        return _row(rid, name, school="ucb", source=source, dept=dept, url=profile,
                    email="person2@testu.edu", seen=_at(day))

    staff = [_row(f"faculty-ucb-eecs-{i:08x}", f"Eecs Member {chr(97 + i)}{chr(97 + i)}",
                  school="ucb", source="ucb_eecs_faculty", dept=eecs_dept,
                  url=f"https://www.testu.edu/people/member-{i}") for i in range(19)]
    person = ucb_row("faculty-ucb-eecs-0000aaaa", "Robin Hale", "ucb_eecs_faculty",
                     eecs_dept, start)
    person["keywords"] = ["statistical learning", "causal inference"]
    corpus = [*staff, person]
    for week in range(5):
        day = start + timedelta(days=7 * week)
        eecs = copy.deepcopy(staff + ([person] if week == 0 else []))
        for row in eecs:
            row["metadata"]["last_seen_at"] = _at(day)
        _upsert(corpus, eecs)
        stat = [ucb_row("faculty-ucb-stat-0000bbbb", "Robin Hale", "ucb_stat_faculty",
                        "Statistics", day)]
        stat, _ = drop_joint_appointment_duplicates(stat, corpus)
        _upsert(corpus, stat)
        deactivate_stale_faculty(corpus, {"ucb_eecs_faculty": len(eecs),
                                          "ucb_stat_faculty": 1}, today=day)
        corpus = collapse_ucb_joint_appointments(corpus)["kept"]
        shown = [(o["id"], o["metadata"]["last_seen_at"]) for o in corpus
                 if o["pi_name"] == "Robin Hale" and o["metadata"]["is_active"]]
        if week < 3:
            assert shown == [(person["id"], _at(start))]
    assert shown == [("faculty-ucb-stat-0000bbbb", _at(day))]


def test_a_dropped_tombstone_leaves_its_sighting_but_not_its_retirement():
    live = _row("faculty-testu-test-0000aaaa", "Lee Chen", email="person3@testu.edu", seen=OLD)
    tomb = _row("faculty-testu-test-0000bbbb", "Lee Chen", email="person3@testu.edu",
                seen=NEW, **RETIRED)
    out = fg.collapse_same_person_faculty([live, tomb])
    assert [o["id"] for o in out["kept"]] == ["faculty-testu-test-0000aaaa"]
    assert live["metadata"]["last_seen_at"] == NEW
    assert live["metadata"]["is_active"] is True
    assert "deactivated_at" not in live["metadata"]


@pytest.mark.parametrize("other", ["Sam Ortiz", "Lee Ortiz"],
                         ids=["other_name", "shared_first_name"])
def test_a_tombstone_on_a_shared_inbox_leaves_another_person_alone(other):
    live = _row("faculty-testu-test-0000aaaa", "Lee Chen", email="person3@testu.edu", seen=OLD)
    tomb = _row("faculty-testu-test-0000bbbb", other, email="person3@testu.edu",
                seen=NEW, **RETIRED)
    out = fg.collapse_same_person_faculty([live, tomb])
    # The tombstone still goes (the gate counts it on the address); its date stays.
    assert [o["id"] for o in out["kept"]] == ["faculty-testu-test-0000aaaa"]
    assert live["metadata"]["last_seen_at"] == OLD


def test_a_berkeley_name_variant_its_richer_department_dropped_gives_way():
    """BioE writes "Toni Varga", ME "Toni M. Varga", one profile page and no
    address at merge time, so ME's row is merged every week and the Berkeley
    collapse folds the two. BioE stops listing the person after week 0: its
    row retires after the grace and ME's row is shown."""
    start = date(2026, 9, 1)
    page = "https://research.testu.edu/faculty/toni-varga"

    def ucb(rid, name, source, dept, day, url, keywords=()):
        return _row(rid, name, school="ucb", source=source, dept=dept, url=url,
                    keywords=keywords, seen=_at(day))

    staff = [ucb(f"faculty-ucb-bioe-{i:08x}", f"Bioe Member {chr(97 + i)}{chr(97 + i)}",
                 "ucb_bioe_faculty", "Bioengineering", start,
                 f"https://bioe.testu.edu/people/member-{i}") for i in range(19)]
    person = ucb("faculty-ucb-bioe-0000aaaa", "Toni Varga", "ucb_bioe_faculty", "Bioengineering",
                 start, page, ["biomechanics", "bone"])
    corpus = copy.deepcopy(staff) + [copy.deepcopy(person)]
    for week in range(5):
        day = start + timedelta(days=7 * week)
        bioe = copy.deepcopy(staff + ([person] if week == 0 else []))
        for r in bioe:
            r["metadata"]["last_seen_at"] = _at(day)
        _upsert(corpus, bioe)
        me, _ = drop_joint_appointment_duplicates(
            [ucb("faculty-ucb-me-0000bbbb", "Toni M. Varga", "ucb_me_faculty",
                 "Mechanical Engineering", day, page)], corpus)
        _upsert(corpus, me)
        deactivate_stale_faculty(corpus, {"ucb_bioe_faculty": len(bioe), "ucb_me_faculty": 1},
                                 today=day)
        corpus = collapse_ucb_joint_appointments(corpus)["kept"]
        shown = [(o["id"], o["metadata"]["last_seen_at"]) for o in corpus
                 if "Varga" in o["pi_name"] and o["metadata"]["is_active"]]
        if week < 3:
            assert shown == [(person["id"], _at(start))]
    assert shown == [("faculty-ucb-me-0000bbbb", _at(day))]


@pytest.mark.parametrize("school,unit,display,full,profile,original_id", [
    ("georgetown", "ENGL", "Marisa Koulen", "Marisa Holmes", "gufaculty360.georgetown.edu/s/contact/003uh00000vihw6yal/marisa-koulen", "faculty-georgetown-engl-be9bd333"),
    ("uky", "ACC", "Darci Fischer", "Darcia Fischer", "gatton.uky.edu/people/darcia-fischer", "faculty-uky-acc-2d66e7fe"),
    ("usf", "INFO", "Tameca Jewell", "Tameca Beckett", "www.usf.edu/arts-sciences/departments/information/people/tameca-beckett.aspx", "faculty-usf-info-e14bee11"),
    ("osu", "BME", "Ben Walter", "Benjamin Walter", "bme.osu.edu/people/walter.367", "faculty-osu-bme-16e6344f"),
    ("ucf", "CS", "Ali Alkinoon", "Ali Al Kinoon", "www.cs.ucf.edu/person/alialkinoon", "faculty-ucf-cs-edfc1c62"),
    ("ucsd", "PHIL", "J. Carr", "Jennifer Rose Carr", "philosophyfaculty.ucsd.edu/~j2carr", "faculty-ucsd-phil-a14e93b6"),
    ("wisc", "MHR", "Chia-Jung Tsay", "Chia-Jung  Tsay", "business.wisc.edu/directory/profile/chia-jung-tsay", "faculty-wisc-mhr-608e6b9e"),
    ("miami", "ART", "Nathan J. Timpano", "Nathan James Timpano", "people.miami.edu/profile/48a2c3ffab0fc77f5fa883edf97ace8c", "faculty-miami-art-604e3825"),
    ("miami", "MLL", "Chloe Summers Edmondson", "Chloe Ming Hwa Summers Edmondson", "people.miami.edu/profile/516e10f611757d73af54c09a763afdcd", "faculty-miami-mll-791077cc"),
    ("miami", "SONHS", "Tony Umadhay", "Lonar Anthony Umadhay", "people.miami.edu/profile/a1e7d2ef1ef8b9fd0c681b22e15044f7", "faculty-miami-sonhs-3042ed43"),
    ("unl", "AGRO", "Nic McMillan", "Nicholas McMillan", "agronomy.unl.edu/mcmillan", "faculty-unl-agro-f6340208"),
    ("colostate", "BUS", "Steve Kofford", "Steven Kofford", "biz.colostate.edu/about/directory/c838568788", "faculty-colostate-bus-9d210abe"),
    ("osu", "DESIGN", "Matt Lewis", "Matthew Lewis", "design.osu.edu/people/lewis.239", "faculty-osu-design-73e460f2"),
    ("purdue", "BSC", "Kyu Kang", "Kyubyung Kang", "polytechnic.purdue.edu/profile/kyukang", "faculty-purdue-bsc-e4bf6c5d"),
    ("utexas", "LINGUISTICS", "Akshay Aitha", "Akshayraj Aitha", "liberalarts.utexas.edu/linguistics/faculty/aa225967", "faculty-utexas-linguistics-ab991fd0"),
    ("tamu", "BME", "Jeff Reynolds", "Jeffery Reynolds", "engineering.tamu.edu/biomedical/profiles/reynolds-jeffery.html", "faculty-tamu-bme-dccdf5db"),
    ("purdue", "CS", "Kazem Taram", "Mohammadkazem Taram", "cs.purdue.edu/people/faculty/mtaram.html", "faculty-purdue-cs-bb6831d2"),
    ("vanderbilt", "MATH", "Chris Kapulkin", "Krzysztof Kapulkin", "as.vanderbilt.edu/math/bio/krzysztof-kapulkin", "faculty-vanderbilt-math-1d5fbacf"),
])
def test_reviewed_nickname_refreshes_the_published_id_only_at_its_profile(
    school, unit, display, full, profile, original_id, tmp_path, monkeypatch,
):
    import json
    from importlib import import_module

    from src.collectors import ucb_common

    config = import_module(f"src.collectors.schools.{school}_faculty").SCHOOL
    department = next(d for d in config["departments"] if d["short"] == unit)
    url = "https://" + profile

    def normalize(name, directory_url):
        return fg._normalize(config, department, fg.faculty(name, title="Associate Professor", url=directory_url))

    held = normalize(full, url)
    observed = normalize(display, url + "/")
    assert held["id"] == observed["id"] == original_id
    assert observed["pi_name"] == display
    assert normalize(display, "")["id"] != original_id
    assert normalize(display, url + "-another-person")["id"] != original_id
    assert normalize("Other " + display.split()[-1], url)["id"] != original_id

    held["metadata"].update(first_seen_at=OLD, last_seen_at=OLD)
    path = tmp_path / "opportunities.json"
    # A previously published short-name record may already point to the original.
    previous_alias = normalize(display, "")
    previous_alias["metadata"].update(is_active=False, duplicate_of=original_id)
    path.write_text(json.dumps([held, previous_alias]))
    monkeypatch.setattr(ucb_common, "PROCESSED_FILE", path)
    assert fg.merge_into_processed([observed]) == (0, 1)
    saved, archived = json.loads(path.read_text())
    assert archived == previous_alias
    assert saved["id"] == original_id
    assert saved["metadata"]["first_seen_at"] == OLD
    assert saved["metadata"]["last_seen_at"] == observed["metadata"]["last_seen_at"]


@pytest.mark.parametrize("name", ["Suin Yi", "Su-in Yi"])
def test_tamu_ece_keeps_both_published_ids_for_the_same_person(name, tmp_path, monkeypatch):
    import json
    from copy import deepcopy

    from src.collectors import ucb_common
    from src.collectors.schools import tamu_faculty

    dept = next(unit for unit in tamu_faculty.SCHOOL["departments"] if unit["short"] == "ECE")
    owner = dept["reserved_profile_identity"]
    old_id, live_id = "faculty-tamu-ece-74ee208c", "faculty-tamu-ece-44b0285f"
    profile = "https://" + owner["profile"]
    new_page = profile.replace("yi-suin", "new-profile")
    other_page = profile.replace("yi-suin", "another-person")

    def normalize(url, email):
        return fg._normalize(tamu_faculty.SCHOOL, dept, fg.faculty(name, url=url, email=email))

    current = normalize(profile, owner["email"])
    assert current["id"] == normalize(profile + "/", None)["id"] == live_id
    assert normalize(new_page, owner["email"])["id"] == live_id
    assert normalize(None, None) is None
    assert normalize(dept["directory_url"], "different-campus-member@example.edu") is None
    other = normalize(other_page, "different-campus-member@example.edu")
    assert other["id"] not in (old_id, live_id)
    assert normalize(other_page + "/", "different-campus-member@example.edu")["id"] == other["id"]

    historic = deepcopy(current)
    historic.update(id=old_id, pi_name="Suin Yi")
    historic["metadata"].update(is_active=False, first_seen_at=OLD, last_seen_at=OLD, duplicate_of=live_id)
    stored = tmp_path / "opportunities.json"
    stored.write_text(json.dumps([historic, current]))
    monkeypatch.setattr(ucb_common, "PROCESSED_FILE", stored)
    fg.merge_into_processed([other])
    saved = {row["id"]: row for row in json.loads(stored.read_text())}
    assert saved[old_id] == historic and saved[live_id] == current
    assert saved[other["id"]]["pi_name"] == name

    # The verified contact can confirm a later sighting even on a card that
    # temporarily omits its link. Retain its latest home, including a move.
    missing = normalize(None, owner["email"])
    tamu_faculty.merge_into_processed([normalize(new_page, owner["email"])])
    tamu_faculty.merge_into_processed([deepcopy(missing)])
    retained = {row["id"]: row for row in json.loads(stored.read_text())}
    assert retained[live_id]["url"] == retained[live_id]["source_url"] == new_page
    assert retained[old_id] == historic
    stored.write_text("[]")
    tamu_faculty.merge_into_processed([deepcopy(missing)])
    restored = json.loads(stored.read_text())[0]
    assert restored["id"] == live_id and restored["url"] == restored["source_url"] == profile


def _shared_profile_move(day):
    page = "https://testu.edu/people/pat-smith"
    old = _row("faculty-testu-math-0000aaaa", "Pat Smith", dept="Mathematics",
               url=page, keywords=["geometry", "topology"], seen=_at(day))
    current = _row("faculty-testu-stat-0000bbbb", "Pat Smith", dept="Statistics", url=page)
    control = _row("faculty-testu-math-0000cccc", "Lee Chen", dept="Mathematics",
                   url="https://testu.edu/people/lee-chen")
    math = _read("math", [control], day)
    stat = _read("stat", [current], day)
    math["document_identities"] = math["observed_identities"].copy()
    return old, current, control, {"testu_faculty": {"math": math, "stat": stat}}


def test_shared_personal_page_cannot_renew_the_old_department_forever():
    start = date(2026, 9, 1)
    old, current, control, fetched = _shared_profile_move(start)
    corpus = [old, control]
    published_ids = frozenset(row["id"] for row in corpus)
    for days in (0, 7, 14, 21, 28):
        day = start + timedelta(days=days)
        current["metadata"]["last_seen_at"] = _at(day)
        _upsert(corpus, [current])
        audit = deactivate_stale_faculty(corpus, fetched, today=day)
        corpus = fg.collapse_same_person_faculty(
            corpus, person_pages=observed_profile_pages(fetched),
            published_ids=published_ids, unlisted_profile_ids=frozenset(audit["unlisted_profile_ids"]),
            today=day)["kept"]
        if days <= 14:
            assert old["metadata"]["last_seen_at"] == _at(start)
            assert old["metadata"]["is_active"] and not audit["archived_moved"]
        else:
            assert old["metadata"]["duplicate_of"] == current["id"]
            assert not old["metadata"]["is_active"]
            assert next(r for r in corpus if r["id"] == current["id"])["metadata"]["is_active"]
        assert control["metadata"]["is_active"]


@pytest.mark.parametrize("missing", ["old document", "still linked", "old id seen",
                                     "unconfirmed new roster", "unobserved successor", "different name"])
def test_profile_move_needs_positive_successor_and_negative_old_roster(missing):
    day = date(2026, 9, 23)
    old, current, control, fetched = _shared_profile_move(day - timedelta(days=22))
    math, stat = fetched["testu_faculty"].values()
    if missing == "old document":
        math.pop("document_identities")
    elif missing == "still linked":
        math["document_identities"] += stat["observed_identities"]
    elif missing == "old id seen":
        math["observed_entity_ids"].append(old["id"])
    elif missing == "unconfirmed new roster":
        stat["roster_source_confirmed"] = False
    elif missing == "unobserved successor":
        stat["observed_entity_ids"] = []
    else:
        current["pi_name"] = "Pat A Smith"
    audit = deactivate_stale_faculty([old, current, control], fetched, today=day)
    assert old["metadata"]["is_active"]
    assert not audit["unlisted_profile_ids"] and not audit["archived_moved"]


def test_profile_move_audit_and_holds_do_not_change_the_published_row():
    today = date(2026, 9, 23)
    old, current, control, fetched = _shared_profile_move(today - timedelta(days=22))
    rows = [old, current, control]
    before = copy.deepcopy(rows)
    for kwargs in ({"dry_run": True}, {"held_sources": {"testu_faculty"}}):
        audit = deactivate_stale_faculty(rows, fetched, today=today, **kwargs)
        assert audit["would_deactivate"] == [old["id"]]
        assert rows == before
        if "held_sources" in kwargs:
            assert not audit["unlisted_profile_ids"]
