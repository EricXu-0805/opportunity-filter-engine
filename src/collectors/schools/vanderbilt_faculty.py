"""Vanderbilt University faculty config (via the faculty_graph engine).

Most College of Arts & Science rosters use a shared WordPress multisite
(``as.vanderbilt.edu/<dept>/``, the older AnchorDown-CAS child theme) that
server-renders each department's faculty into a striped HTML table. ONE
selector set covers all of them — rows are ``table.table-striped tr``, the name
is the ``td strong a`` link (whose href is the ``/bio/<slug>`` profile), and the
public email is the row's ``mailto:`` — only the listing path differs per dept
(``/people/`` vs ``/faculty/``, resolved per entry from a live probe). The rank in most departments
sits as bare ``<br>``-separated text in the same cell (no stable element), so
records ship without a title and are recovered by the profile-enrichment pass;
email is present inline for essentially every row. Mathematics exposes the full
appointment in paragraphs beneath each name. The former French & Italian
and Theatre rosters now share rendered directories with other programs.
Only reviewed active appointments in those directories retain these unit IDs.

Single source ("vanderbilt_faculty"); department rides each record's
``department``, ids namespaced by short-code. Audience "unknown".

Deferred (tracked for a later pass): the A&S departments on the newer FL-Builder
"people-card" template (no striped table — African American & Diaspora Studies,
Communication Studies, Earth & Environmental Sciences, German-Russian, History
of Art, Mathematics, Cinema & Media Arts, Classical & Mediterranean, Asian
Studies, Gender & Sexuality, European Studies); the School of Engineering
(client-side FutureVU people directory — needs headless render); and Peabody
College + Blair School of Music (shared ``/wp-json/wp/v2/person`` REST — a
future ``api`` config once the faculty taxonomy categories are mapped).
"""

from __future__ import annotations

import re
from copy import copy
from datetime import date

from bs4 import Tag

from ...contact_instructions import CAPTURE_KEY
from ...evidence import NOT_A_PERSON_REASON, is_trainee_title
from ...normalizers.vanderbilt_profiles import MERGED_DIRECTORY_PROFILES, MERGED_UNITS
from .. import faculty_graph, ucb_common

# Shared College of Arts & Science striped-table selector (static HTML).
_CAS_SELECTORS = {
    "card": "table.table-striped tr",
    "name": "td strong a",
    "link": "td strong a",
    "email": "a[href^='mailto:']",
}

# CAS /bio/<slug> profiles are static HTML: when present, research areas sit
# under a "Specialization(s)" heading (h3 or h4) immediately followed by the
# content block, whose tag varies by dept (<p>/<table>/<ul>). The any-tag
# adjacent-sibling union captures all three; the engine get_text + comma/
# semicolon split downstream yields research keywords. Gated by
# OFE_ENRICH_PROFILES (no "always"); persisted via _carry_forward_enrichment.
_CAS_ENRICH = {
    # Where the interests are a <ul><li> chip list (English, part of Sociology),
    # take the chips — the plain research_selector only splits the first <li>.
    # STEM depts (Math, …) label the same block "Research Interest(s)" instead of
    # "Specialization(s)", so both headings are matched. Items win when a <ul>
    # exists; the research_selector below covers the <p>/<table> line depts.
    "research_items_selector": (
        'h3:-soup-contains("Specialization") + ul li, '
        'h4:-soup-contains("Specialization") + ul li, '
        'h3:-soup-contains("Research Interest") + ul li, '
        'h4:-soup-contains("Research Interest") + ul li'),
    "research_selector": 'h3:-soup-contains("Specialization") + *, '
                         'h4:-soup-contains("Specialization") + *, '
                         'h3:-soup-contains("Research Interest") + *, '
                         'h4:-soup-contains("Research Interest") + *',
    "throttle": 0.3,
    "timeout": 8,
    "max_retries": 1,
}


def _cas(short: str, name: str, majors: list[str], slug: str, path: str) -> dict:
    """A College of Arts & Science department (as.vanderbilt.edu/<slug>/<path>)."""
    url = f"https://as.vanderbilt.edu/{slug}/{path}"
    return {"short": short, "name": name, "majors": majors, "directory_url": url,
            "scrape": {"url": url, "selectors": _CAS_SELECTORS,
                       "profile_enrich": _CAS_ENRICH}}


# Two links of the chemistry directory that were published as people.
_CHEMISTRY_DIRECTORY_LINKS = ("faculty-vanderbilt-chem-b0f20085", "faculty-vanderbilt-chem-6968c3d1")


def _merged_department(short: str, majors: list[str]) -> dict:
    unit = MERGED_UNITS[short]
    profiles = {p.url: p for p in MERGED_DIRECTORY_PROFILES.values() if p.directory_url == unit.directory_url}
    approved_urls = r"\A(?:" + "|".join(map(re.escape, profiles)) + r")\Z"
    name_link = "h4.people-list__name a[href]"

    def reviewed_rank(card: Tag) -> str | None:
        # The larger department also lists people from other programs. A
        # reviewed link on its own cannot identify the person in this row.
        links = card.select(name_link)
        titles = card.select("p.people-list__primary-title")
        if len(links) != 1 or len(titles) != 1:
            return None
        profile = profiles.get(links[0]["href"])
        if not profile or links[0].get_text(" ", strip=True).split() != profile.name.split():
            return None
        return " ".join(titles[0].get_text(" ", strip=True).split())

    return {
        "short": short, "name": unit.department, "majors": majors, "directory_url": unit.directory_url,
        # The reviewed subset cannot establish that anyone else has left.
        "roster_is_partial": True,
        "profile_id_names": {p.url: (p.name, p.old_name) for p in profiles.values() if p.name != p.old_name},
        "scrape": {
            "url": unit.directory_url, "render": True,
            "selectors": {
                "card": f'.people-directory[data-container="{unit.container}"] li.people-list__list-item',
                "name": name_link, "link": name_link, "directory_rank": reviewed_rank,
            },
            "section_filter": {"heading": "h2", "include": f"^{unit.heading}$"},
            "link_filter": approved_urls,
            "ladder_filter": {
                # Christin Essin's directory card can lead with her chair
                # appointment. Do not turn that title into a professorship.
                "require_present": True,
                "require": (r"\b(?:professor|lecturer|writer in residence)\b"
                            r"|^Chair of the Department of Gender and Sexuality Studies$"),
                "drop": r"\bemerit|\bretired\b",
            },
            "profile_enrich": {
                # The directory has no mailboxes. Only these reviewed pages
                # supply that core field, subject to the shared source budget.
                **_CAS_ENRICH, "render": True, "always": True, "profile_url_re": approved_urls,
                "identity_selector": ".topper-profile__text > h1.topper-profile__name",
            },
        },
    }


def _mathematics_rank(card: Tag) -> str:
    paragraphs = card.select("td.biolink > p")
    if not paragraphs:
        return ""
    # A primary-faculty card can also name a retired appointment. Retain the
    # person without assigning either of two competing statuses to the record.
    statements = [p.get_text(" ", strip=True) for p in paragraphs]
    retired_role = re.compile(r"\bemerit|\bretired\b", re.I)
    academic_role = re.compile(r"\b(?:professor|lecturer|instructor)\b", re.I)
    if not any(retired_role.search(text) for text in statements):
        if not any(academic_role.search(text) or is_trainee_title(text) for text in statements):
            return ""
        return " · ".join(text for text in statements if text)
    lines = []
    for paragraph in paragraphs:
        block = copy(paragraph)
        for newline in block.find_all("br"):
            newline.replace_with("\n")
        parts = re.split(r"\n|[;/|]|\s+(?:and|&)\s+", block.get_text(), flags=re.I)
        lines.extend(part.strip() for part in parts if part.strip())
    retired = [line for line in lines if retired_role.search(line)]
    if any(academic_role.search(line) for line in lines if line not in retired):
        return ""
    return retired[0] if retired else ""


def _mathematics_department() -> dict:
    dept = _cas("MATH", "Department of Mathematics", ["Mathematics"], "math", "faculty/")
    dept["scrape"]["selectors"] = {**_CAS_SELECTORS, "directory_rank": _mathematics_rank}
    dept["profile_id_names"] = {
        "as.vanderbilt.edu/math/bio/krzysztof-kapulkin": ("Chris Kapulkin", "Krzysztof Kapulkin"),
    }
    return dept


def _chemistry_department() -> dict:
    dept = _cas("CHEM", "Department of Chemistry", ["Chemistry"], "chemistry", "faculty/")
    # The two navigation rows have the same markup as individual faculty. Their
    # group filter links to this directory, while faculty link to their bios.
    dept["scrape"]["link_filter"] = r"^(?!(?:[^?#]*/faculty/?)?\?group=)"
    return dept


def _english_department() -> dict:
    dept = _cas("ENGL", "Department of English", ["English"], "english", "faculty/")
    # The page's second table, under its own heading, lists the emeritus and
    # retired faculty.
    dept["scrape"]["section_filter"] = {"heading": "h1", "exclude": r"emerit"}
    return dept


def _retire_directory_links(stored: dict, _incoming: list[dict]) -> None:
    for record_id in _CHEMISTRY_DIRECTORY_LINKS:
        metadata = stored.get(record_id, {}).get("metadata", {})
        if metadata.get("is_active"):
            metadata.update(is_active=False, deactivated_at=date.today().isoformat(),
                            deactivation_reason=NOT_A_PERSON_REASON)


# Keep ladder faculty across the FutureVU JSON rosters (Engineering, Blair):
# titles carry every rank; drop emeriti.
_LADDER = {"require": r"\bprofessor\b|\blecturer\b|\bartist\b", "drop": r"emerit"}


def _fv(short: str, name: str, majors: list[str], host: str, school: int,
        department="all", affiliated="primary", group="all") -> dict:
    """A school served by Vanderbilt's shared FutureVU peoplemanager JSON API."""
    return {"short": short, "name": name, "majors": majors,
            "directory_url": f"https://{host}/people/",
            "ajax": {"type": "futurevu", "host": host, "school": school,
                     "department": department, "affiliated": affiliated, "group": group,
                     "profile_base": f"https://{host}/bio/", "ladder_filter": _LADDER}}


# The feed the A&S directory pages fill their lists from, one group a list.
_AS_FEED = ("https://as.vanderbilt.edu/wp-content/themes/anchordown-futurevu/library/remote/"
            "peoplemanager-directory-remote-webcomm.php?option=choose-department&school=1"
            "&department={department}&group={group}&affiliated=all&neighborhood=none&showdept=true")


def _as_directory(short: str, name: str, majors: list[str], slug: str, department: int,
                  group: int, home: str, *, second_group: int | None = None,
                  units: list[str] | None = None, id_names: dict[str, str] | None = None) -> dict:
    """An A&S department whose page (as.vanderbilt.edu/<slug>/people/faculty/)
    fills its lists by script. Its profile pages are filled the same way, so
    a plain read of them finds no address or interests.

    ``group`` is the page's list of primary faculty, ``second_group`` another
    list of the department's own people. ``home`` is the department's name as
    the feed prints it: a person's first appointment line names their home,
    and a list also holds people whose home is another department.
    ``units`` are the units that share the directory."""
    first_line = r"\A\s*[^\n]*"
    at_home = rf", {re.escape(home)}\s*<br"
    drop = r"emerit|retired|visiting|adjunct|adjoint"
    bio = f"https://as.vanderbilt.edu/{slug}/bio/"
    dept = {"short": short, "name": name, "majors": majors,
            "directory_url": f"https://as.vanderbilt.edu/{slug}/people/faculty/",
            "json_dir": {
                "url": _AS_FEED.format(department=department, group=group),
                "records_key": "data",
                # The feed is one page. Only a paged read is split between
                # units and reports a failed read.
                "paginate": {"max": 1}, "report_page_failures": True,
                "name_fields": ["full_name"], "title_field": "titles",
                "link_template": bio + "{slug}/",
                "field_filters": [{"field": "titles", "include": first_line + at_home}],
                "ladder_filter": {"require": r"\bprofessor\b|\blecturer\b", "drop": drop},
            }}
    if units:
        dept["json_dir"]["id_namespaces"] = units
    if id_names:
        dept["id_names"] = id_names
    if second_group:
        dept["ajax"] = {"type": "futurevu", "host": "as.vanderbilt.edu", "school": 1,
                        "department": department, "affiliated": "all", "group": second_group,
                        "profile_base": bio,
                        "ladder_filter": {
                            "require": first_line + r"\b(?:professor|lecturer)\b[^\n]*" + at_home,
                            "drop": drop}}
    return dept


_CLASSICAL_RELIGIOUS = ("Department of Classical and Religious Studies",
                        ["Classical & Mediterranean Studies", "Religious Studies"])
# Today's spelling -> the one their record was first read with (RLST and CMS).
_CLASSICAL_RELIGIOUS_NAMES = {
    "Jason Harris": "Jason R. Harris",
    "Joseph Rife": "Joseph L. Rife",
    "Daniel Solomon": "Daniel P. Solomon",
    "Anand Taneja": "Anand V. Taneja",
}


SCHOOL: dict = {
    "school_slug": "vanderbilt",
    "source": "vanderbilt_faculty",
    "organization": "Vanderbilt University",
    "location": "Nashville, TN",
    "id_prefix": "vanderbilt",
    "audience": "unknown",
    "work_auth_notes": (
        "External campus (Vanderbilt University) — work authorization depends on "
        "the arrangement; ask the professor."
    ),
    "departments": [
        _cas("ANTH", "Department of Anthropology", ["Anthropology"], "anthropology", "faculty/"),
        _cas("BSCI", "Department of Biological Sciences", ["Biological Sciences"],
             "biological-sciences", "people/"),
        _chemistry_department(),
        _cas("ECON", "Department of Economics", ["Economics"], "economics", "people/"),
        _english_department(),
        _merged_department("FRIT", ["French", "Italian"]),
        _cas("HIST", "Department of History", ["History"], "history", "people/"),
        _cas("MHS", "Medicine, Health & Society", ["Medicine, Health & Society"],
             "medicine-health-society", "faculty/"),
        _cas("NSC", "Program in Neuroscience", ["Neuroscience"], "neuroscience", "faculty/"),
        _cas("PHIL", "Department of Philosophy", ["Philosophy"], "philosophy", "people/"),
        # The second list is the instructional faculty, on a page of their own.
        _as_directory("PHYS", "Department of Physics & Astronomy", ["Physics", "Astronomy"],
                      "physics-astronomy", 410, 328, "Physics and Astronomy", second_group=338,
                      id_names={"John C Gore": "John Gore",
                                "Keivan Stassun": "Keivan G. Stassun"}),
        _cas("PSCI", "Department of Political Science", ["Political Science"],
             "political-science", "people/"),
        _cas("PSY", "Department of Psychology", ["Psychology"], "psychology", "faculty/"),
        # RLST and CMS below have merged into this department.
        _as_directory("RLST", *_CLASSICAL_RELIGIOUS,
                      "classical-religious", 456, 317, "Classical and Religious Studies",
                      units=["RLST", "CMS"], id_names=_CLASSICAL_RELIGIOUS_NAMES),
        _cas("SOC", "Department of Sociology", ["Sociology"], "sociology", "people/"),
        # Merged with FRIT above, which reads its own reviewed people.
        _as_directory("SPAN", MERGED_UNITS["FRIT"].department, ["Spanish", "Portuguese"],
                      "romance-languages", 457, 320, "Romance Languages, Cultures, and Diasporas",
                      units=["SPAN", "FRIT"],
                      id_names={"Jose Cardenas Bunsen": "Jose Cardenas-Bunsen",
                                "Lorraine Catanzaro": "Lori Catanzaro",
                                "Sarah Delassus": "Sarah S. Delassus",
                                "Heraldo Falconi": "Heraldo Falconí",
                                "Earl Fitz": "Earl E. Fitz",
                                "Luis Lopez Gonzalez": "Luis F. López González",
                                "Alicia Lorenzo-Garcia": "Alicia Lorenzo",
                                "Patrick Murphy": "Patrick R. Murphy",
                                "Philip Rasico": "Philip D. Rasico",
                                "Robert Franklin Barsky": "Robert Barsky"}),
        _merged_department("THTR", ["Theatre"]),
        _cas("JS", "Program in Jewish Studies", ["Jewish Studies"], "jewish-studies", "faculty/"),
        _cas("ART", "Department of Art", ["Art", "Studio Art", "History of Art"], "art", "faculty/"),
        _cas("PPS", "Public Policy Studies", ["Public Policy"], "public-policy-studies", "people/"),
        # ---- A&S depts on the striped table but at other paths -----------
        _cas("AADS", "Department of African American & Diaspora Studies",
             ["African American & Diaspora Studies"], "african-american-diaspora-studies", "faculty/"),
        _as_directory("GRES", "Department of European, German, and Russian Studies",
                      ["German Studies", "Russian Studies"], "european-german-russian", 455, 315,
                      "European, German, and Russian Studies",
                      id_names={"Meike G. Werner": "Meike Werner"}),
        _cas("HART", "Department of History of Art & Architecture",
             ["History of Art", "Architecture"], "history-art-architecture", "faculty/"),
        _mathematics_department(),
        # The second list is the secondary faculty: one person's only
        # appointment is in the department.
        _as_directory("CMS", *_CLASSICAL_RELIGIOUS, "classical-religious", 456, 317,
                      "Classical and Religious Studies", second_group=318, units=["RLST", "CMS"],
                      id_names=_CLASSICAL_RELIGIOUS_NAMES),
        # ---- School of Engineering (FutureVU peoplemanager JSON) ---------
        _fv("ENG", "School of Engineering",
            ["Biomedical Engineering", "Chemical Engineering", "Civil Engineering",
             "Computer Science", "Electrical Engineering", "Mechanical Engineering",
             "Engineering Science"], "engineering.vanderbilt.edu", 2),
        # ---- Blair School of Music (FutureVU peoplemanager JSON) ---------
        _fv("BLAIR", "Blair School of Music", ["Music", "Performance", "Composition"],
            "blair.vanderbilt.edu", 3, affiliated="all"),
        # ---- Peabody College of Education & Human Development ------------
        # Faculty live in group 31 (affiliated=all captures secondary appts too).
        _fv("PEAB", "Peabody College of Education & Human Development",
            ["Human & Organizational Development", "Child Development", "Special Education",
             "Education Policy", "Psychology & Human Development"],
            "peabody.vanderbilt.edu", 11, affiliated="all", group="31"),
        # A&S Communication Studies is on the FutureVU widget, not the striped table.
        _fv("CMST", "Department of Communication Studies", ["Communication Studies"],
            "as.vanderbilt.edu", 1, department="406"),
    ],
}


def fetch_and_normalize(deep: bool = True,
                        unit_ledger: dict | None = None) -> list[dict]:
    """Use only this run's observed individual pages for merged-unit addresses."""
    claims = {}

    def observe_profile(soup, url, expected_name):
        person = {"name": expected_name, "url": url}
        if ucb_common.stamp_bound_profile_contact(
            person, {"allowed_email_domains": ["vanderbilt.edu"]},
            source_soup=soup, requested_url=url, container_selector=".topper-profile__text",
            identity_selector="h1.topper-profile__name", contact_selector=".topper-profile__contact",
            nested_person_selector=".topper-profile__text, .people-list__list-item",
        ):
            claims[url] = person["_contact_claim"]

    departments = []
    for dept in SCHOOL["departments"]:
        if dept["short"] in MERGED_UNITS:
            scrape = dept["scrape"]
            enrich = {**scrape["profile_enrich"], "observe_profile": observe_profile}
            dept = {**dept, "scrape": {**scrape, "profile_enrich": enrich}}
        departments.append(dept)
    rows = faculty_graph.fetch_and_normalize({**SCHOOL, "departments": departments},
                                            deep=deep, unit_ledger=unit_ledger)
    for row in rows:
        profile = MERGED_DIRECTORY_PROFILES.get(row["id"])
        if profile and (row["pi_name"], row["url"]) == (profile.name, profile.url):
            metadata = row["metadata"]
            # A matching heading on a redirected or unattributed page does
            # not establish that the reviewed URL still belongs to this person.
            if metadata.get(CAPTURE_KEY, {}).get("reason") in {"redirect_mismatch", "fetch_metadata_missing"}:
                metadata["verification_scope"] = "directory"
            claim = claims.get(profile.url)
            if claim and metadata["verification_scope"] == "profile":
                ucb_common.apply_record_contact_claim(row, claim)
            if not row["contact_email"]:
                row["application"]["contact_method"] = "website"
    return rows


def _prepare_update(old: dict, new: dict) -> None:
    # The shared merge otherwise restores a legacy table address even when
    # the rendered directory and the profile pass returned none.
    profile = MERGED_DIRECTORY_PROFILES.get(new["id"])
    if (not profile or old.get("source") != SCHOOL["source"] or new.get("source") != SCHOOL["source"]
            or new.get("url") != profile.url or new.get("pi_name") != profile.name or new.get("contact_email")):
        return
    claim = ucb_common.record_contact_claim(old)
    if (claim and old.get("pi_name") == profile.name and old.get("url") == old.get("source_url") == profile.url
            and claim["metadata"]["email_source"] == "bound_profile_container"
            and claim["metadata"]["contact_source_url"] == profile.url
            and claim["contact_email"].endswith("@vanderbilt.edu")
            and new["metadata"].get("verification_scope") == "directory"
            and new["metadata"].get(CAPTURE_KEY, {}).get("reason") not in {"identity_mismatch", "redirect_mismatch"}
            and ucb_common.apply_record_contact_claim(new, claim)):
        # A listing-only observation cannot advance the profile evidence date.
        new["application"]["contact_method"] = "email"
    else:
        ucb_common.clear_contact_claim(old)


def merge_into_processed(opps: list[dict]):
    return faculty_graph.merge_into_processed(
        opps, prepare_update=_prepare_update, reconcile_snapshot=_retire_directory_links,
    )
