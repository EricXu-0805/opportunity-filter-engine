"""Eight Wisconsin departments whose people pages changed markup are read from the site's own staff feed."""

import pytest

from src.collectors import faculty_graph
from src.collectors.schools.wisc_faculty import SCHOOL


def _dept(short):
    return next(d for d in SCHOOL["departments"] if d["short"] == short)


def _record(slug, listed_as, rank, *types, address=True):
    return {"title": {"rendered": listed_as}, "link": f"https://dept.example.edu/staff/{slug}/",
            "uw_staff_type": list(types),
            "meta": {"_uw_title": rank, "_uw_email": f"{slug}@example.edu" if address else ""}}


def _read(monkeypatch, short, records):
    dept = _dept(short)
    asked = []

    def feed(url):
        asked.append(url)
        return records

    monkeypatch.setattr(faculty_graph, "_wp_get_json", feed)
    specs = faculty_graph._fetch_wp_api(dept)
    assert asked == [f"{dept['api']['base']}/wp-json/wp/v2/uw_staff?per_page=100&page=1"]
    return [(s["name"], s["title"], s["email"], s["url"]) for s in specs]


@pytest.mark.parametrize("short", ["PSYCH", "POLISCI", "BIOCHEM", "GEN", "CPSYCH"])
def test_the_faculty_group_is_read_with_the_rank_and_address_the_record_carries(monkeypatch, short):
    group = _dept(short)["api"]["category_include"]["uw_staff_type"][0]
    assert "ladder_filter" not in _dept(short)["api"]
    assert _read(monkeypatch, short, [
        _record("asample", "Sample, Avery", "Associate Professor", group),
        _record("bexample", "Example, Blake", "", group, address=False),
        _record("cstudent", "Student, Casey", "Graduate Student", 99901),
        _record("dretired", "Retired, Drew", "Professor Emeritus", 99902),
        _record("eloose", "Loose, Emery", "Professor"),
    ]) == [
        ("Avery Sample", "Associate Professor", "asample@example.edu", "https://dept.example.edu/staff/asample/"),
        ("Blake Example", "", None, "https://dept.example.edu/staff/bexample/"),
    ]


@pytest.mark.parametrize("short", ["EDPSYCH", "CI"])
def test_area_groups_are_read_and_only_professors_on_the_ladder_are_kept(monkeypatch, short):
    areas = _dept(short)["api"]["category_include"]["uw_staff_type"]
    assert _read(monkeypatch, short, [
        _record("asample", "Sample, Avery", "Professor", areas[0]),
        _record("bexample", "Example, Blake", "Assistant Professor", areas[-1]),
        _record("cclinic", "Clinic, Casey", "Clinical Associate Professor", areas[0]),
        _record("dteach", "Teach, Drew", "Teaching Professor", areas[0]),
        _record("eretired", "Retired, Emery", "Professor Emerita", areas[0]),
        _record("fstaff", "Staff, Finley", "Graduate Coordinator", areas[0]),
        _record("gother", "Other, Gray", "Professor", 99901),
    ]) == [
        ("Avery Sample", "Professor", "asample@example.edu", "https://dept.example.edu/staff/asample/"),
        ("Blake Example", "Assistant Professor", "bexample@example.edu", "https://dept.example.edu/staff/bexample/"),
    ]


def test_curriculum_leaves_out_a_professor_who_is_also_in_a_group_it_does_not_read(monkeypatch):
    api = _dept("CI")["api"]
    area, left_out = api["category_include"]["uw_staff_type"][0], api["category_exclude"]["uw_staff_type"]
    assert _read(monkeypatch, "CI", [
        _record(f"p{group}", f"Person{group}, Avery", "Professor", area, group) for group in left_out
    ] + [_record("asample", "Sample, Avery", "Professor", area)]) == [
        ("Avery Sample", "Professor", "asample@example.edu", "https://dept.example.edu/staff/asample/"),
    ]


def test_rehabilitation_psychology_reads_professors_whether_or_not_the_record_names_a_group(monkeypatch):
    api = _dept("RPSE")["api"]
    assert api["category_include"] == {}
    staff = api["category_exclude"]["uw_staff_type"]
    assert _read(monkeypatch, "RPSE", [
        _record("asample", "Sample, Avery", "Associate Professor"),
        _record("bexample", "Example, Blake", "Professor", 99901),
        _record("cblank", "Blank, Casey", ""),
        _record("dcoord", "Coord, Drew", "Program Coordinator"),
        _record("eclinic", "Clinic, Emery", "Clinical Professor"),
        _record("fstaff", "Staff, Finley", "Professor", staff[0]),
        _record("gstaff", "Staff, Gray", "Professor", staff[-1]),
    ]) == [
        ("Avery Sample", "Associate Professor", "asample@example.edu", "https://dept.example.edu/staff/asample/"),
        ("Blake Example", "Professor", "bexample@example.edu", "https://dept.example.edu/staff/bexample/"),
    ]


@pytest.mark.parametrize("short,count", [("EDPSYCH", 1), ("CI", 3), ("RPSE", 1), ("CPSYCH", 1)])
def test_a_person_the_feed_spells_another_way_keeps_the_stored_id(short, count):
    dept = _dept(short)
    assert len(dept["id_names"]) == count
    for listed_as, stored_as in dept["id_names"].items():
        row = faculty_graph._normalize(SCHOOL, dept, {"name": listed_as, "url": "https://dept.example.edu/staff/p/"})
        assert row["id"] == f"faculty-wisc-{faculty_graph._id_tail(short, stored_as)}"
        assert row["pi_name"] == listed_as
