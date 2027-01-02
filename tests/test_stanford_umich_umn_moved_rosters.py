"""Applied Physics (Stanford), Robotics (Michigan) and Statistics (Minnesota) rebuilt their list pages; each is read again."""

from bs4 import BeautifulSoup

from src.collectors import faculty_graph, ucb_common
from src.collectors.schools import stanford_faculty, umich_faculty, umn_faculty


def _dept(module, short):
    return next(d for d in module.SCHOOL["departments"] if d["short"] == short)


def _read(monkeypatch, module, short, html):
    """The unit's specs, and the coverage of the read, from a site that answers only the list page."""
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", False)
    monkeypatch.setattr("time.sleep", lambda *_args: None)
    dept = _dept(module, short)
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda url, **_kwargs: (
        BeautifulSoup(html, "html.parser") if url == dept["directory_url"] else None))
    monkeypatch.setattr(faculty_graph, "_ACTIVE_COVERAGE", faculty_graph._new_coverage())
    return faculty_graph._scrape_directory(dept), faculty_graph._ACTIVE_COVERAGE


def _shielded(address, key=0x5A):
    return f"{key:02x}" + "".join(f"{ord(ch) ^ key:02x}" for ch in address)


# ---- Stanford Applied Physics ----------------------------------------------
def _hb(name, slug, rank, *areas):
    heading = f'<a href="/people/{slug}" hreflang="und">{name}</a>' if slug else name
    topics = "".join(f'<li><a href="/research/{n}" hreflang="en">{area}</a></li>' for n, area in enumerate(areas))
    return ('<div class="hb-grid__item"><div class="hb-card hb-vertical-card">'
            '<div class="hb-card__graphics"><div class="hb-card__img"><img alt=""></div></div>'
            f'<div class="hb-card__content"><div class="hb-card__title"><div><h3>{heading}</h3></div></div>'
            '<div class="hb-card__description"><div class="views-field views-field-field-hs-person-title">'
            f'<div class="field-content hb-subtitle">{rank}</div></div>'
            '<div class="views-field views-field-field-hs-person-research">'
            '<span class="views-label views-label-field-hs-person-research">Research Areas</span>'
            f'<div class="field-content hb-categories"><ul>{topics}</ul></div></div></div></div></div></div>')


_APPHYS = ('<h2 class="hb-secondary-nav__heading">People</h2><main><h1>Faculty</h1><h2>Faculty</h2>'
           + _hb("Avery Sample", "avery-sample", "Assistant Professor of Applied Physics", "Photonics", "Quantum Materials")
           + _hb("Blake Example", "blake-example", "Professor (Research) of Applied Physics", "Photonics")
           + _hb("Casey Retired", "casey-retired", "Sample Family Professor, Emeritus", "Photonics")
           + _hb("Devon Unlinked", None, "Professor of Applied Physics")
           + "<h2>Courtesy</h2>" + _hb("Ellis Courtesy", "ellis-courtesy", "Associate Professor of Physics", "Photonics")
           + "<h2>Adjunct</h2>" + _hb("Finley Adjunct", "finley-adjunct", "Adjunct Professor, Applied Physics")
           + '</main><h2 class="block__title">Contact Us</h2>')


def test_stanford_applied_physics_reads_its_own_faculty_section(monkeypatch):
    specs, coverage = _read(monkeypatch, stanford_faculty, "APPHYS", _APPHYS)
    page = "https://appliedphysics.stanford.edu/people"
    assert [(s["name"], s["title"], s["url"], s["keywords"]) for s in specs] == [
        ("Avery Sample", "Assistant Professor of Applied Physics", f"{page}/avery-sample", ["Photonics", "Quantum Materials"]),
        ("Blake Example", "Professor (Research) of Applied Physics", f"{page}/blake-example", ["Photonics"]),
        ("Devon Unlinked", "Professor of Applied Physics", f"{page}/faculty", []),
    ]
    # The retired professor's card was read and turned away, not lost.
    assert coverage["raw_roster_rows"] == 4
    assert coverage["classified_nonfaculty_rows"] == 1
    assert not coverage.get("unparsed_rows")


# ---- Michigan Robotics -----------------------------------------------------
def _rob(name, slug, departments, research, *lines):
    return (f'<div class="faculty-card h-full" data-name="{name.lower()}" data-title="{lines[0].lower()}" '
            f'data-department="{departments.lower()}" data-department-display="{departments}" '
            f'data-research="{research.lower()}" data-research-display="{research}" '
            'data-focusareas="a" data-focusareas-display="A"><a class="group surface card-base" '
            f'href="/people/faculty/{slug}/"><img alt="{name}"><div class="p-4 flex-grow border-t">'
            f'<h2 class="text-lg font-bold">{name}</h2><div class="space-y-1">'
            + "".join(f'<p class="text-sm">{line}</p>' for line in lines)
            + '</div><p class="match-context hidden"></p></div></a></div>')


_ROB_PAGE = ('<main><h1>Faculty Directory</h1><div class="grid">'
             + _rob("Avery Sample", "avery-sample", "Robotics", "Legged robots, actuator design &amp; control", "Assistant Professor")
             + _rob("Blake Example", "blake-example", "Naval Architecture and Marine Engineering and Robotics", "Field robotics",
                    "Professor", "Department Chair, Robotics")
             + _rob("Casey Teaching", "casey-teaching", "Robotics", "", "Lecturer", "Associate Chair of Sample Studies")
             + _rob("Devon Retired", "devon-retired", "Robotics", "", "Professor Emeritus")
             + _rob("Ellis Elsewhere", "ellis-elsewhere", "Biomedical Engineering", "Sample prostheses", "Professor")
             + "{held}</div></main><h2>Partnerships</h2>")


def test_michigan_robotics_reads_the_professors_whose_department_it_is(monkeypatch):
    held = next(iter(_dept(umich_faculty, "ROB")["scrape"]["held_elsewhere"]))
    page = _ROB_PAGE.replace("{held}", _rob("Finley Joint", held, "Robotics", "Motion control", "Professor")
                             # A longer slug that begins like a held one is somebody else.
                             + _rob("Gray Namesake", held + "-2", "Robotics", "Grasping", "Associate Professor"))
    specs, coverage = _read(monkeypatch, umich_faculty, "ROB", page)
    base = "https://robotics.umich.edu/people/faculty/"
    assert [(s["name"], s["title"], s["url"], s["research_areas"]) for s in specs] == [
        ("Avery Sample", "Assistant Professor", base + "avery-sample/", "Legged robots, actuator design & control"),
        ("Blake Example", "Professor", base + "blake-example/", "Field robotics"),
        ("Gray Namesake", "Associate Professor", f"{base}{held}-2/", "Grasping"),
    ]
    assert coverage["classified_nonfaculty_rows"] == 3
    assert not coverage.get("unparsed_rows")


def test_michigan_robotics_takes_the_address_from_the_profile(monkeypatch):
    profile = ('<header><a href="mailto:office@example.edu">Office</a></header><main><h1>Avery Sample</h1>'
               '<div class="mb-6"><p class="flex flex-col">Email <a class="text-lg" '
               'href="mailto:asample@example.edu">asample@example.edu</a></p></div></main>')
    base = "https://robotics.umich.edu/people/faculty/"
    pages = {base: _ROB_PAGE.replace("{held}", ""), base + "avery-sample/": profile}

    def saved(url, **_kwargs):
        if url not in pages:
            return None
        return ucb_common._mark_fetched_soup_observation(
            BeautifulSoup(pages[url], "html.parser"), requested_url=url, final_url=url)

    monkeypatch.setattr("time.sleep", lambda *_args: None)
    monkeypatch.setattr(ucb_common, "fetch_soup", saved)
    monkeypatch.setattr(faculty_graph, "_PROFILE_ENRICH", True)
    specs = faculty_graph._scrape_directory(_dept(umich_faculty, "ROB"))
    assert {s["name"]: s["email"] for s in specs} == {"Avery Sample": "asample@example.edu", "Blake Example": None}


# ---- Minnesota Statistics --------------------------------------------------
def _teaser(name, login, rank=None, specialties=None, address=True):
    title = f'<div class="field field--name-field-role-title field__item">{rank}</div>' if rank else ""
    payload = _shielded(f"{login}@example.edu")
    mail = ('<div class="field field--name-mail field__item"><a href="/cdn-cgi/l/email-protection">'
            f'<span class="__cf_email__" data-cfemail="{payload}">[email&#160;protected]</span></a></div>' if address else "")
    topics = ('<div class="user--specialties--container"><h4>Specialties</h4>'
              f'<p class="user--specialties">{specialties}</p></div>' if specialties else "")
    return ('<div class="views-row"><article class="user user--view-mode-teaser-grid">'
            '<div class="grid-item--user-photo"><img alt=""></div><div class="grid-item--body">'
            f'<h3 class="user--display-name"><a href="/about/directory/profile/{login}">{name}</a></h3>'
            '<div class="user--role"><div class="field field--name-field-roles"><div class="field__item"><div class="cla_user">'
            f'<div class="user--role--title-type">{title}</div><div class="user--contact"></div></div></div></div></div>'
            f"{mail}{topics}</div></article></div>")


def test_minnesota_statistics_reads_its_regular_faculty(monkeypatch):
    page = ('<h2 id="-menu">In This Section</h2><main><h1>Faculty</h1><h2>Regular Faculty</h2>'
            + _teaser("Avery Sample", "asample", "Associate Professor", "bootstrap methods; spatial statistics")
            + _teaser("Blake Example", "bexample")
            + _teaser("Casey Quiet", "cquiet", address=False, specialties="survey sampling")
            + _teaser("Devon Former", "dformer", "Professor Emeritus")
            + "<h2>Associate Faculty</h2>" + _teaser("Ellis Teaching", "eteaching", "Senior Lecturer")
            + "<h2>Affiliate Faculty</h2>" + _teaser("Finley Joint", "fjoint", "Associate Professor")
            + "<h2>Postdocs</h2>" + _teaser("Gray Fellow", "gfellow")
            + "<h2>Visiting Faculty and Scholars</h2>" + _teaser("Harper Visitor", "hvisitor")
            + "<h2>Emeriti</h2>" + _teaser("Indigo Retired", "iretired", "Professor")
            + "</main><h2>Connect</h2>")
    specs, coverage = _read(monkeypatch, umn_faculty, "Stat", page)
    base = "https://cla.umn.edu/about/directory/profile/"
    assert [(s["name"], s["title"], s["email"], s["url"], s["research_areas"]) for s in specs] == [
        ("Avery Sample", "Associate Professor", "asample@example.edu", base + "asample", "bootstrap methods; spatial statistics"),
        ("Blake Example", "", "bexample@example.edu", base + "bexample", ""),
        ("Casey Quiet", "", None, base + "cquiet", "survey sampling"),
    ]
    assert coverage["raw_roster_rows"] == 4
    assert coverage["classified_nonfaculty_rows"] == 1


# ---- Names the rebuilt pages write another way -----------------------------
def test_a_name_spelled_another_way_keeps_its_stored_id():
    def ident(school, dept, name):
        return faculty_graph._normalize(school, dept, faculty_graph.faculty(name, url=dept["directory_url"]))["id"]

    for module, short in ((stanford_faculty, "APPHYS"), (umich_faculty, "ROB"), (umn_faculty, "Stat")):
        school, dept = module.SCHOOL, _dept(module, short)
        unpinned = {**dept, "id_names": {}}
        assert dept["id_names"]
        for today, stored in dept["id_names"].items():
            assert ident(school, dept, today) == ident(school, unpinned, stored) != ident(school, unpinned, today)
