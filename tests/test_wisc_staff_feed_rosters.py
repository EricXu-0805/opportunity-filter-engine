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
    assert asked == [f"{dept['api']['base']}/wp-json/wp/v2/uw_staff?per_page=100&page=1{dept['api'].get('query', '')}"]
    return [(s["name"], s["title"], s["email"], s["url"]) for s in specs]


def test_physics_asks_for_its_two_faculty_groups_and_reads_the_interests_the_record_states(monkeypatch):
    dept = _dept("PHYS")
    # The site's own group numbers, as its listing block names them (2026-12-23):
    # faculty 6, affiliated-faculty 11, emeritus-faculty 7, deceased-emeritus-faculty 50.
    assert dept["api"]["category_include"] == {"uw_staff_type": [6, 11]}
    assert dept["api"]["category_exclude"] == {"uw_staff_type": [7, 50]}
    faculty_group, affiliated, emeritus = 6, 11, 50
    stated = _record("asample", "Sample, Avery", "Professor", faculty_group)
    stated["meta"]["research_interests"] = "<p>Cold atoms &amp; quantum simulation; plasma turbulence</p>"
    asked = []

    def feed(url):
        asked.append(url)
        return [stated,
                _record("bexample", "Example, Blake", "Affiliate Professor", affiliated),
                _record("cretired", "Retired, Casey", "Professor", faculty_group, emeritus),
                _record("dmaker", "Maker, Drew", "Instrument Maker", 99901)]

    monkeypatch.setattr(faculty_graph, "_wp_get_json", feed)
    specs = faculty_graph._fetch_wp_api(dept)

    # One request, for the two groups only: the feed also holds every student and board member.
    assert asked == ["https://www.physics.wisc.edu/wp-json/wp/v2/uw_staff?per_page=100&page=1&uw_staff_type=6,11"]
    assert [(s["name"], s["title"], s["email"], s["research_areas"]) for s in specs] == [
        ("Avery Sample", "Professor", "asample@example.edu", "Cold atoms & quantum simulation; plasma turbulence"),
        ("Blake Example", "Affiliate Professor", "bexample@example.edu", ""),
    ]
    row = faculty_graph._normalize(SCHOOL, dept, specs[0])
    assert row["keywords"] == ["Cold atoms & quantum simulation", "plasma turbulence"]
    assert "keywords" not in row["metadata"].get("inferred_fields", {})


@pytest.mark.parametrize("stated,read", [
    ("<p>Cold atoms</p><p>Plasma turbulence</p>", "Cold atoms; Plasma turbulence"),
    ("Cold atoms<br />Plasma turbulence", "Cold atoms; Plasma turbulence"),
    ("<ul><li>Cold atoms</li><li>Plasma turbulence</li></ul>", "Cold atoms; Plasma turbulence"),
    (["Cold atoms", "Plasma turbulence"], ""),
    ({"rendered": "Cold atoms"}, ""),
    (None, ""),
])
def test_interests_in_several_blocks_stay_apart_and_a_value_that_is_no_text_is_not_read(monkeypatch, stated, read):
    record = _record("asample", "Sample, Avery", "Professor", 6)
    record["meta"]["research_interests"] = stated
    monkeypatch.setattr(faculty_graph, "_wp_get_json", lambda url: [record])

    assert [s["research_areas"] for s in faculty_graph._fetch_wp_api(_dept("PHYS"))] == [read]


def test_physics_is_read_after_the_departments_its_affiliated_faculty_belong_to():
    """Of two stored rows with one address the pass emits the one it reads
    first; the home department's row has to be that one."""
    order = [d["short"] for d in SCHOOL["departments"]]

    assert order.index("PHYS") > max(order.index("EP"), order.index("MSE"))


def test_a_unit_that_names_no_interests_field_reads_none(monkeypatch):
    group = _dept("PSYCH")["api"]["category_include"]["uw_staff_type"][0]
    record = _record("asample", "Sample, Avery", "Professor", group)
    record["meta"]["research_interests"] = "Memory"
    monkeypatch.setattr(faculty_graph, "_wp_get_json", lambda url: [record])

    assert [s["research_areas"] for s in faculty_graph._fetch_wp_api(_dept("PSYCH"))] == [""]


@pytest.mark.parametrize("short", ["PSYCH", "GEN", "CPSYCH"])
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


def test_biochemistry_does_not_read_its_office_and_years_field_as_a_rank(monkeypatch):
    group = _dept("BIOCHEM")["api"]["category_include"]["uw_staff_type"][0]
    assert _read(monkeypatch, "BIOCHEM", [
        _record("asample", "Sample, Avery", "Department Chair 2015-2025", group),
        _record("bexample", "Example, Blake", "", group),
        _record("cretired", "Retired, Casey", "Professor 1967-2001", 99901),
    ]) == [
        ("Avery Sample", "", "asample@example.edu", "https://dept.example.edu/staff/asample/"),
        ("Blake Example", "", "bexample@example.edu", "https://dept.example.edu/staff/bexample/"),
    ]


def test_political_science_keeps_the_rank_out_of_a_title_that_also_lists_offices_and_subfields(monkeypatch):
    group = _dept("POLISCI")["api"]["category_include"]["uw_staff_type"][0]
    listed = [
        ("Department Chair | Professor: Comparative Politics | International Relations", "Professor"),
        ("Associate Professor: Political Theory | Director of Graduate Studies", "Associate Professor"),
        ("Sample Family Professor: American Politics", "Sample Family Professor"),
        ("Assistant Professor", "Assistant Professor"),
        ("Director of Undergraduate Studies", ""),
        ("", ""),
    ]
    assert [(name, rank) for name, rank, _, _ in _read(monkeypatch, "POLISCI", [
        _record(f"p{n}", f"Person{n}, Avery", title, group) for n, (title, _) in enumerate(listed)
    ] + [_record("cstudent", "Student, Casey", "Professor: Methods", 99901)])] == [
        (f"Avery Person{n}", rank) for n, (_, rank) in enumerate(listed)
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
        _record("hblank", "Blank, Harper", "", areas[0]),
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


def test_educational_psychology_reads_each_rank_group_the_site_defines(monkeypatch):
    ranks = {12: "Assistant Professor", 13: "Associate Professor", 18: "Professor"}
    assert [rank for _, rank, _, _ in _read(monkeypatch, "EDPSYCH", [
        _record(f"p{group}", f"Person{group}, Avery", rank, group) for group, rank in ranks.items()
    ])] == list(ranks.values())


@pytest.mark.parametrize("short,stored", [
    ("EDPSYCH", ["edpsych-0541a559"]),
    ("CI", ["ci-dcd9a3e3", "ci-11dd4589", "ci-504e47b4"]),
    ("RPSE", ["rpse-063c0b1d"]),
    ("CPSYCH", ["cpsych-21920199"]),
    ("PHYS", ["phys-e3a783c4"]),
])
def test_a_person_the_feed_spells_another_way_keeps_the_stored_id(monkeypatch, short, stored):
    dept = _dept(short)
    groups = dept["api"]["category_include"].get("uw_staff_type", [])[:1]
    # The feed lists "Last, First", with a generational suffix kept beside the surname.
    listed = {}
    for n, name in enumerate(dept["id_names"]):
        words = name.split(" ")
        cut = -2 if words[-1].rstrip(".") in ("Jr", "Sr", "II", "III") else -1
        listed[name] = _record(f"p{n}", f"{' '.join(words[cut:])}, {' '.join(words[:cut])}", "Professor", *groups)
    read = _read(monkeypatch, short, list(listed.values()))
    assert [name for name, _, _, _ in read] == list(listed)
    rows = [faculty_graph._normalize(SCHOOL, dept, {"name": name, "title": rank, "email": address, "url": url})
            for name, rank, address, url in read]
    assert [row["id"] for row in rows] == [f"faculty-wisc-{tail}" for tail in stored]
    assert [row["pi_name"] for row in rows] == list(listed)
