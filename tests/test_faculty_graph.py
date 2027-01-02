"""Tests for the school-agnostic faculty_graph engine + the Michigan config.

Curated-seed path only for the data assertions (no network). The best-effort
scrape layer is exercised with injected sample HTML so the reusable parser is
covered without hitting a (Cloudflare-walled) live directory.

Locks in the invariants the data-quality gate depends on — every record is
``faculty_research`` with a person pi_name, clean keywords, a title whose
parenthetical is a subset of its keywords, and no two records in the school
sharing a non-null contact_email — so a config edit can't silently break them.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime

import pytest

from backend.lib.contact_visibility import build_identity_bound_contact_evidence, contact_email_status
from src.collectors import faculty_graph as fg
from src.collectors.import_document import MAX_DEPTH, parse_import_html
from src.collectors.schools.umich_faculty import SCHOOL
from src.collectors.ucb_common import _is_person_name
from src.collectors.uiuc_faculty import _is_junk_keyword
from src.evidence import FACULTY_MAJOR_LABELS_MARKER, faculty_positive_major_labels, is_inferred
from src.normalizers.deactivate_stale_faculty import FACULTY_SOURCES
from src.normalizers.school_audience import SOURCE_DEFAULTS
from tests.test_import_document import CROWDED_MARKUP, _growth, crawled_page

# --- Validator --------------------------------------------------------------

class TestValidator:
    def test_michigan_config_is_valid(self):
        assert fg.validate(SCHOOL) == []

    def test_missing_required_field_flagged(self):
        bad = {k: v for k, v in SCHOOL.items() if k != "source"}
        assert any("source" in e for e in fg.validate(bad))

    def test_department_without_faculty_or_scrape_flagged(self):
        bad = {**SCHOOL, "departments": [{"short": "X", "name": "X Dept"}]}
        assert any("no curated faculty" in e for e in fg.validate(bad))

    @pytest.mark.parametrize("harvested_on", [None, "", "July 2026", "2026-07", "2026-07-10T03:04:43", 20260710])
    def test_a_roster_file_must_say_the_day_it_was_harvested(self, harvested_on):
        roster = {"file": "data/faculty_seeds/x.json", "name_fields": ["name"]}
        school = {**SCHOOL, "departments": [{"short": "X", "name": "X School", "json_dir": roster}]}
        if harvested_on is not None:
            roster["harvested_on"] = harvested_on
        assert fg.validate(school) == ["X: json_dir file needs harvested_on, the day (YYYY-MM-DD) the file was harvested"]
        roster["harvested_on"] = "2026-07-10"
        assert fg.validate(school) == []
        # A live feed reads its page every run and has no such day.
        live = {**SCHOOL, "departments": [{"short": "X", "name": "X School",
                                           "json_dir": {"url": "https://x.example.edu/api"}}]}
        assert fg.validate(live) == []

    @staticmethod
    def _walk_units(*units):
        return {**SCHOOL, "departments": [
            {"short": short, "name": "College of X", "id_names": id_names,
             "json_dir": {"url": "https://x.example.edu/api", "id_namespaces": shorts}}
            for short, shorts, id_names in units]}

    @pytest.mark.parametrize("id_names", [
        [{"Ada M. Example": "Ada Example"}] * 2, [None, {}]])
    def test_units_that_split_one_walk_alike_are_valid(self, id_names):
        assert fg.validate(self._walk_units(("X", ["X", "X2"], id_names[0]),
                                            ("X2", ["X", "X2"], id_names[1]))) == []

    def test_a_unit_left_out_of_its_own_id_namespaces_is_flagged(self):
        errors = fg.validate(self._walk_units(("X", ["X", "X2"], None),
                                              ("X2", ["X", "X3"], None)))
        assert errors == ["X2: json_dir id_namespaces leaves out X2"]

    @pytest.mark.parametrize("id_names", [
        [{"Ada M. Example": "Ada Example"}, None, None],
        [{"Ada M. Example": "Ada Example"}, {"Ada M. Example": "Ada M Example"},
         {"Ada M. Example": "Ada Example"}],
        [None, None, {"Ada M. Example": "Ada Example"}],
    ])
    def test_units_of_one_walk_with_different_id_names_are_flagged(self, id_names):
        shorts = ["X", "X2", "X3"]
        errors = fg.validate(self._walk_units(
            *[(short, shorts, names) for short, names in zip(shorts, id_names, strict=True)]))
        assert errors == ["X, X2, X3: the units of one json_dir walk need the same id_names"]

    _HOLD = {"evidence_url": "https://x.example.edu/group/faculty/",
             "reviewed_on": "2026-11-27", "lapses_on": "2027-02-26"}

    @staticmethod
    def _held_unit(holds):
        return {**SCHOOL, "id_prefix": "tu", "departments": [
            {"short": "BIO", "name": "Biology", "absence_holds": holds,
             "scrape": {"url": "https://x.example.edu/people/"}}]}

    def test_a_reviewed_hold_on_a_stored_id_of_its_unit_is_valid(self):
        school = self._held_unit({"faculty-tu-bio-00000002": self._HOLD})
        assert fg.validate(school) == []
        assert fg.validate(school, frozenset({"bio-00000001", "bio-00000002"})) == []

    @pytest.mark.parametrize("holds, error", [
        ([{"faculty-tu-bio-00000002": _HOLD}], "BIO: absence_holds is not a mapping of id to hold"),
        ({"faculty-tu-bio-00000002": ["2027-02-26"]},
         "BIO: the absence hold on faculty-tu-bio-00000002 is not a mapping"),
        ({"faculty-tu-bio-00000002": {k: v for k, v in _HOLD.items() if k != "evidence_url"}},
         "BIO: the absence hold on faculty-tu-bio-00000002 lacks evidence_url"),
        ({"faculty-tu-bio-00000002": {**_HOLD, "reviewed_on": ""}},
         "BIO: the absence hold on faculty-tu-bio-00000002 lacks reviewed_on"),
        ({"faculty-tu-bio-00000002": {**_HOLD, "lapses_on": "2027-2-6"}},
         "BIO: the absence hold on faculty-tu-bio-00000002 has lapses_on '2027-2-6', which is not a date"),
        ({"faculty-tu-bio-00000002": {**_HOLD, "lapses_on": "26/02/2027"}},
         "BIO: the absence hold on faculty-tu-bio-00000002 has lapses_on '26/02/2027', which is not a date"),
        ({"faculty-tu-bio-00000002": {**_HOLD, "reviewed_on": "2026-11-27T09:00:00"}},
         "BIO: the absence hold on faculty-tu-bio-00000002 has reviewed_on '2026-11-27T09:00:00', "
         "which is not a date"),
        ({"faculty-tu-chem-00000002": _HOLD},
         "BIO: an absence hold names faculty-tu-chem-00000002, which is not a stored id of this unit"),
    ])
    def test_a_hold_the_retirement_pass_could_not_read_is_flagged(self, holds, error):
        assert fg.validate(self._held_unit(holds)) == [error]

    def test_a_hold_on_an_id_the_corpus_does_not_hold_is_flagged(self):
        school = self._held_unit({"faculty-tu-bio-00000020": self._HOLD})
        assert fg.validate(school, frozenset({"bio-00000001", "bio-00000002", "chem-00000020"})) == [
            "BIO: an absence hold names faculty-tu-bio-00000020, which is not a stored id of this unit"]

    def test_fetch_rejects_a_hold_on_an_id_the_work_file_does_not_hold(self, tmp_path, monkeypatch):
        import json as _json

        from src.collectors import ucb_common
        work = tmp_path / "opportunities.json"
        work.write_text(_json.dumps([{"id": "faculty-tu-bio-00000001", "metadata": {}}]), encoding="utf-8")
        monkeypatch.setattr(ucb_common, "PROCESSED_FILE", work)
        with pytest.raises(ValueError, match="not a stored id of this unit"):
            fg.fetch_and_normalize(self._held_unit({"faculty-tu-bio-00000020": self._HOLD}), deep=True)

    def test_fetch_rejects_invalid_config(self):
        with pytest.raises(ValueError):
            fg.fetch_and_normalize({"school_slug": "x", "departments": []})


# --- Registration contract --------------------------------------------------

class TestRegistration:
    def test_source_in_source_defaults(self):
        assert SOURCE_DEFAULTS[SCHOOL["source"]] == ("umich", "unknown")

    def test_source_in_faculty_sources(self):
        # Else stale professors are never retired by deactivate_stale_faculty.
        assert SCHOOL["source"] in FACULTY_SOURCES


# --- Seed normalization -----------------------------------------------------

@pytest.fixture(scope="module")
def recs():
    return fg.fetch_and_normalize(SCHOOL, deep=False)


class TestSeedNormalization:
    def test_produces_records(self, recs):
        assert len(recs) >= 40

    def test_all_faculty_research(self, recs):
        for o in recs:
            assert o["source_type"] == "faculty_research"
            assert o["source"] == "umich_faculty"
            assert o["school"] == "umich"
            assert o["audience"] == "unknown"

    def test_ids_unique_and_namespaced(self, recs):
        ids = [o["id"] for o in recs]
        assert len(ids) == len(set(ids))
        assert all(o["id"].startswith("faculty-umich-") for o in recs)

    def test_pi_names_are_people(self, recs):
        for o in recs:
            assert _is_person_name(o["pi_name"]), o["pi_name"]

    def test_required_schema_fields(self, recs):
        for o in recs:
            assert isinstance(o["eligibility"], dict)
            assert isinstance(o["metadata"], dict)
            assert isinstance(o["keywords"], list)
            assert len(o["description_clean"]) <= 1500
            assert o["deadline"] is None

    def test_department_labels_are_internal_positive_only_evidence(self, recs):
        by_name = {d["name"]: d for d in SCHOOL["departments"]}
        for o in recs:
            assert o["eligibility"]["majors"] == []
            expected = by_name[o["department"]].get("majors") or []
            assert o["metadata"][FACULTY_MAJOR_LABELS_MARKER] == expected

    def test_title_parenthetical_is_subset_of_keywords(self, recs):
        for o in recs:
            m = re.search(r" — .+? \((.+)\)$", o["title"])
            if not m:
                continue
            shown = {a.strip().lower() for a in m.group(1).split(",")}
            kws = {(k or "").strip().lower() for k in o["keywords"]}
            assert not (shown - kws), f"{o['id']}: {shown - kws}"

    def test_keywords_have_no_junk(self, recs):
        for o in recs:
            for k in o["keywords"]:
                assert not _is_junk_keyword(k), f"{o['id']}: {k!r}"

    def test_no_shared_non_null_email(self, recs):
        """The school-scoped equivalent of the ucb joint-appointment gate: two
        umich_faculty records must not share a non-null contact_email."""
        from collections import defaultdict
        by_email = defaultdict(list)
        for o in recs:
            e = (o.get("contact_email") or "").strip().lower()
            if e:
                by_email[e].append(o["pi_name"])
        dups = {e: v for e, v in by_email.items() if len(v) > 1}
        assert not dups, f"shared emails: {dups}"

    def test_distinct_same_name_professors_both_kept(self, recs):
        """Michigan has two different professors named 'Wei Lu' (ECE memristors,
        ME batteries). A name-based de-dup would drop one; keep both."""
        wei_lu = [o for o in recs if o["pi_name"] == "Wei Lu"]
        assert len(wei_lu) == 2
        assert {o["contact_email"] for o in wei_lu} == {"wluee@umich.edu", "weilu@umich.edu"}

    def test_email_optional(self, recs):
        # Some have confirmed emails, some intentionally None (not guessed).
        assert any(o["contact_email"] for o in recs)
        assert any(o["contact_email"] is None for o in recs)


# --- Best-effort scrape layer (injected HTML, no network) -------------------

SAMPLE_HTML = """
<html><body>
  <div class="card"><h3><a href="/people/jane-doe/">Jane Q. Researcher</a></h3>
    <span class="rank">Assistant Professor</span></div>
  <div class="card"><h3><a href="/people/john-roe/">John Roe</a></h3>
    <span class="rank">Professor</span></div>
  <div class="card"><h3><a href="/about/">Department of Widgets</a></h3>
    <span class="rank">Office</span></div>
</body></html>
"""


class TestScrapeLayer:
    def test_scrape_disabled_without_config(self):
        assert fg._scrape_directory({"short": "X"}) == []

    def test_scrape_parses_cards_and_skips_nonpersons(self, monkeypatch):
        from bs4 import BeautifulSoup
        monkeypatch.setattr(
            "src.collectors.ucb_common.fetch_soup",
            lambda url, **_kw: BeautifulSoup(SAMPLE_HTML, "html.parser"),
        )
        dept = {
            "short": "WID",
            "scrape": {
                "url": "https://example.edu/widgets/faculty",
                "selectors": {"card": "div.card", "name": "h3 a", "link": "h3 a", "title": "span.rank"},
            },
        }
        people = fg._scrape_directory(dept)
        names = {p["name"] for p in people}
        assert "Jane Q. Researcher" in names and "John Roe" in names
        # "Department of Widgets" is an institution label, not a person.
        assert "Department of Widgets" not in names

    def test_sbu_ecology_reads_only_the_titled_faculty_groups(self, monkeypatch):
        """Stony Brook Ecology and Evolution's 2026-10 page is one tabbed
        directory: the Faculty tab holds titled Department and Program Faculty
        groups, the emeritus and student tabs have no group title, and the
        staff groups are titled. Only faculty are read, each with the card's
        "View Profile" link rather than the lab site listed before it."""
        from bs4 import BeautifulSoup

        from src.collectors.schools.sbu_faculty import SCHOOL

        def card(name, title, slug):
            view = ('<a class="dept-people-profile-card-link" '
                    f'href="https://www.example.edu/ecoevo/people/faculty/{slug}.html">View Profile</a>')
            return (
                '<div class="dept-people-profile-card"><div class="dept-people-profile-card-body">'
                f'<p class="dept-people-profile-card-name">{name}</p>'
                f'<p class="dept-people-profile-card-title">{title}</p>'
                '<p class="dept-people-profile-card-email">'
                f'<a href="mailto:{slug}@example.edu">Email</a></p>'
                '<p class="dept-people-profile-card-desc">Population ecology</p></div>'
                '<div class="dept-people-profile-card-footer">'
                f'<a class="dept-people-profile-card-link" href="https://lab.example.org/{slug}">'
                f'Lab site</a>{view}</div></div>')

        def group(title, *cards):
            head = f'<H2 class="dept-people-profile-group-title">{title}</H2>' if title else ""
            return ('<section class="dept-people-profile-group"><div class="dept-people-profile-wrap">'
                    f'{head}<div class="dept-people-profile-grid">{"".join(cards)}</div></div></section>')

        html = ('<div class="dtib-tab-content">'
                '<div class="dtib-panel">'
                + group("Department Faculty", card("Ada Roe", "Professor", "aroe"),
                        card("Lee Doe", "Adjunct Professor", "ldoe"))
                + group("Program Faculty", card("Kim Poe", "Associate Professor, SOMAS", "kpoe"))
                + '</div><div class="dtib-panel">'
                + group(None, card("Old Prof", "Professor, Emeritus", "oprof")) + '</div>'
                + '<div class="dtib-panel">' + group(None, card("Pat Student", "", "pstudent"))
                + '</div><div class="dtib-panel">'
                + group("Department Administration", card("Sam Staff", "Assistant to the Chair", "sstaff"))
                + group("Student Professional Staff",
                        card("Dee Aide", "Student Office Assistant", "daide"))
                + '</div></div>')
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = next(d for d in SCHOOL["departments"] if d["short"] == "EEB")

        people = {p["name"]: p for p in fg._scrape_directory(dept)}

        assert sorted(people) == ["Ada Roe", "Kim Poe"]
        assert people["Ada Roe"]["url"] == "https://www.example.edu/ecoevo/people/faculty/aroe.html"
        assert people["Ada Roe"]["email"] == "aroe@example.edu"
        assert "Population ecology" in people["Kim Poe"]["research_areas"]

    def test_sbu_geosciences_reads_department_faculty_and_keeps_original_ids(self, monkeypatch):
        from bs4 import BeautifulSoup

        from src.collectors.schools.sbu_faculty import SCHOOL

        dept = next(d for d in SCHOOL["departments"] if d["short"] == "GEO")
        base = "https://www.stonybrook.edu/geosciences/people/faculty_profiles/"
        groups = {
            "Department Faculty": ["Troy Rasbury", "Deanne Rogers"],
            "Emeritus Faculty": ["Scott McLennan"],
            "In Memoriam": ["Gilbert Hanson"],
            "Affiliated Faculty": ["Other Professor"],
        }
        sections = []
        for heading, names in groups.items():
            cards = []
            for name in names:
                url = base + name.lower().replace(" ", "-") + ".html"
                cards.append(f'<article class="dept-faculty-directory__card">'
                             f'<a class="dept-faculty-directory__profile-link" href="{url}">'
                             f'<span class="dept-faculty-directory__name">{name}</span></a>'
                             '<p class="dept-faculty-directory__title">Professor</p></article>')
            sections.append(f'<h3>{heading}</h3><div>{"".join(cards)}</div>')
        soup = BeautifulSoup("".join(sections), "html.parser")
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup", lambda url, **kwargs: soup)
        people = fg._scrape_directory(dept)
        assert {p["name"]: fg._normalize(SCHOOL, dept, p)["id"] for p in people} == {
            "Troy Rasbury": "faculty-sbu-geo-77fdf238",
            "Deanne Rogers": "faculty-sbu-geo-2392f6f1",
        }
        other = {"name": "Troy Rasbury", "url": base + "different-professor.html"}
        assert fg._normalize(SCHOOL, dept, other)["id"] != "faculty-sbu-geo-77fdf238"

    def test_sbu_computer_science_reads_the_core_and_research_tabs(self, monkeypatch):
        """Stony Brook Computer Science's 2026-11 page is the department
        directory theme with one panel per tab; the tab buttons sit together
        above every panel and each panel names its tab by id. Core and Research
        Faculty are read, each with the link, address and interests line of
        its own card."""
        from bs4 import BeautifulSoup

        from src.collectors.schools.sbu_faculty import SCHOOL

        def card(name, title, site, local, interests=""):
            link = (f'<a class="dept-faculty-directory__profile-link" href="{site}">'
                    f'<span class="dept-faculty-directory__name">{name}</span></a>' if site else
                    f'<span class="dept-faculty-directory__name">{name}</span>')
            line = (f'<p class="dept-faculty-directory__custom-line"><strong>Interests:</strong> {interests}</p>'
                    if interests else "")
            view = (f'<a class="dept-faculty-directory__link dept-faculty-directory__link--profile" href="{site}">'
                    'View Profile</a>' if site else "")
            return ('<article class="dept-faculty-directory__card" role="listitem">'
                    f'{link}<p class="dept-faculty-directory__title">{title}</p>{line}'
                    '<p class="dept-faculty-directory__custom-line"><strong>Location:</strong> 101 Example Hall</p>'
                    '<div class="dept-faculty-directory__contact"><a class="dept-faculty-directory__contact-link '
                    f'dept-faculty-directory__contact-link--email" href="mailto:{local}@example.edu">'
                    f'<span>Email</span></a></div>{view}</article>')

        panels = {
            "Affiliated Faculty": [card("Ora Finch", "Professor, Applied Mathematics", "https://ams.example.edu/~ofinch", "ofinch")],
            "Core Faculty": [
                card("Ada Quill", "Associate Professor", "https://quill.example.edu/", "aquill",
                     "Databases, distributed systems"),
                card("Ben Stowe", "Senior Lecturer", "https://www.example.edu/~bstowe", "bstowe")],
            "Emeritus Faculty": [card("Cy Marsh", "Professor Emeritus", "", "cmarsh")],
            "Research Faculty": [card("Dee Holt", "Research Assistant Professor", "", "dholt", "Visualization")],
            "In Memoriam": [card("Ed Vale", "In Memoriam - Professor", "", "evale")],
        }
        tabs = "".join(f'<button class="dept-faculty-directory__tab" id="tab-{n}" role="tab">\n {label}\n</button>'
                       for n, label in enumerate(panels))
        body = "".join(f'<section class="dept-faculty-directory__panel" role="tabpanel" aria-labelledby="tab-{n}">'
                       f'<div class="dept-faculty-directory__grid" role="list">{"".join(cards)}</div></section>'
                       for n, cards in enumerate(panels.values()))
        html = ('<section class="dept-faculty-directory"><div class="dept-faculty-directory__tabs" role="tablist">'
                f'{tabs}</div>{body}</section>')
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = next(d for d in SCHOOL["departments"] if d["short"] == "CS")

        people = {p["name"]: p for p in fg._scrape_directory(dept)}

        assert sorted(people) == ["Ada Quill", "Ben Stowe", "Dee Holt"]
        assert people["Ada Quill"]["url"] == "https://quill.example.edu/"
        assert people["Ada Quill"]["email"] == "aquill@example.edu"
        assert people["Ada Quill"]["research_areas"] == "Databases, distributed systems"
        assert people["Ben Stowe"]["research_areas"] == ""
        assert people["Dee Holt"]["title"] == "Research Assistant Professor"
        assert people["Dee Holt"]["url"] == dept["directory_url"]

    def test_sbu_computer_science_keeps_the_stored_id_of_a_renamed_card(self):
        from src.collectors.schools.sbu_faculty import SCHOOL

        dept = next(d for d in SCHOOL["departments"] if d["short"] == "CS")
        ids = {fg._normalize(SCHOOL, dept, {"name": page_name, "url": "https://x.edu/p"})["id"]
               for page_name in dept["id_names"]}
        # The row stored on 2026-07-18 under the name with a leading initial.
        assert ids == {"faculty-sbu-cs-8681605e"}

    def test_sbu_ecology_keeps_the_stored_ids_of_renamed_cards(self):
        """A card whose page now writes the name differently keeps the id its
        row was stored under (id_names), so the row updates in place."""
        from src.collectors.schools.sbu_faculty import SCHOOL

        dept = next(d for d in SCHOOL["departments"] if d["short"] == "EEB")
        ids = {fg._normalize(SCHOOL, dept, {"name": page_name, "url": "https://x.edu/p"})["id"]
               for page_name in dept["id_names"]}
        # The row stored on 2026-07-18 under the spelling without the accent.
        assert ids == {"faculty-sbu-eeb-aebbec37"}

    @pytest.mark.parametrize(("unit", "uid", "name", "saved_id"), [
        ("LALS", "mdohara", "Matt O'Hara", "faculty-ucsc-lals-c5e0a095"),
        ("HIST", "gomalley", "Gregory O'Malley", "faculty-ucsc-hist-7835742d"),
        ("FMST", "reardon1", "Jenny Reardon", "faculty-ucsc-fmst-929c275c"),
    ])
    def test_ucsc_directory_name_changes_keep_ids_only_at_the_reviewed_uid(self, unit, uid, name, saved_id):
        from src.collectors.schools.ucsc_faculty import SCHOOL

        dept = next(d for d in SCHOOL["departments"] if d["short"] == unit)
        url = "https://campusdirectory.ucsc.edu/cd_detail?uid="
        current = fg._normalize(SCHOOL, dept, {"name": name, "url": url + uid})
        assert (current["pi_name"], current["id"]) == (name, saved_id)
        assert fg._normalize(SCHOOL, dept, {"name": name, "url": url + "another-person"})["id"] != saved_id
        assert fg._normalize(SCHOOL, dept, {"name": "Another Person", "url": url + uid})["id"] != saved_id

    def test_ucsc_pre_professoriate_fellow_card_is_not_a_professor_row(self):
        """A President's Pre-Professoriate Fellow is a doctoral student: the
        "professor" inside the fellowship's name must not pass the rank gate."""
        from src.collectors.schools.ucsc_faculty import SCHOOL

        dept = next(d for d in SCHOOL["departments"] if d["short"] == "CRES")
        card = {"name": "Jordan Example", "url": "https://campusdirectory.ucsc.edu/cd_detail?uid=jexample",
                "title": "UC President’s Pre-Professoriate Fellow"}
        assert re.search(dept["scrape"]["field_filter"]["include"], card["title"], re.I)
        assert fg._normalize(SCHOOL, dept, card) is None
        assert fg._normalize(SCHOOL, dept, {**card, "title": "Assistant Professor"})["id"].startswith(
            "faculty-ucsc-cres-")

    def test_sbu_ecology_is_read_after_the_units_its_program_faculty_belong_to(self):
        """EEB's Program Faculty are cross-listed professors whose home units
        (Anthropology, the SoMAS divisions) list them too. A person is read once
        per school run, by the first unit that lists them, so EEB must come after
        those units; read first, it takes their cards and blocks their units."""
        from src.collectors.schools.sbu_faculty import SCHOOL

        order = [d["short"] for d in SCHOOL["departments"]]
        assert all(order.index("EEB") > order.index(u) for u in ("ANTH", "MAR", "ATM", "SUS"))

    def test_scrape_failure_degrades_to_empty(self, monkeypatch):
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup", lambda url, **_kw: None)
        dept = {"short": "WID", "scrape": {"url": "https://example.edu/x", "selectors": {"card": "div"}}}
        assert fg._scrape_directory(dept) == []

    def test_scrape_captures_research_email_and_absolutizes_href(self, monkeypatch):
        """Rich cards (e.g. UW ECE) expose interests + a mailto inline, and link
        with a relative href — deep mode must land keyworded, emailed faculty
        with an absolute profile URL in one pass."""
        from bs4 import BeautifulSoup
        html = """
        <div class="entry">
          <span class="nm"><a href="/people/ada/">Ada Q. Lovelace</a></span>
          <span class="ti">Associate Professor</span>
          <span class="ri">Machine learning, computer vision, and Robotics</span>
          <span class="em"><a href="mailto:ada@uw.edu?subject=hi">ada@uw.edu</a></span>
        </div>
        """
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = {"short": "ECE", "scrape": {
            "url": "https://www.ece.uw.edu/faculty/",
            "selectors": {"card": "div.entry", "name": ".nm a", "link": ".nm a",
                          "title": ".ti", "research": ".ri", "email": ".em a"},
        }}
        people = fg._scrape_directory(dept)
        assert len(people) == 1
        p = people[0]
        assert p["url"] == "https://www.ece.uw.edu/people/ada/"  # relative -> absolute
        assert p["email"] == "ada@uw.edu"  # mailto: + ?subject stripped
        assert "Machine learning" in p["research_areas"]

    def test_title_label_prefix_stripped_from_description(self):
        """A card whose rank field carries its scraped label ("Position title:
        Professor …") must not leak the label into the title or description."""
        dept = SCHOOL["departments"][0]
        person = {"name": "Henry Bunn", "url": "https://x.edu/p/bunn",
                  "title": "Position title: Glynn LL Isaac Professor"}
        opp = fg._normalize(SCHOOL, dept, person)
        assert opp is not None
        assert "Position title:" not in opp["description_clean"]
        assert "Glynn LL Isaac Professor" in opp["description_clean"]

    def test_link_filter_drops_nonperson_cards(self, monkeypatch):
        """Some directory pages (e.g. Stanford English /people/faculty) mix
        person cards with featured-publication cards in the same markup; the
        publication cards link to /publications/<book> and were leaking in as
        faculty named after book titles. ``link_filter`` keeps only cards whose
        href matches the person path."""
        from bs4 import BeautifulSoup
        html = """
        <div class="hb-card"><span class="hb-card__title"><a href="/people/jane-roe">Jane Roe</a></span></div>
        <div class="hb-card"><span class="hb-card__title"><a href="/publications/the-wayfinder">The Wayfinder</a></span></div>
        """
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = {"short": "ENGLISH", "scrape": {
            "url": "https://english.stanford.edu/people/faculty",
            "link_filter": "/people/",
            "selectors": {"card": "div.hb-card", "name": ".hb-card__title a", "link": ".hb-card__title a"},
        }}
        people = fg._scrape_directory(dept)
        assert [p["name"] for p in people] == ["Jane Roe"]

    def test_scrape_follows_pagination_until_no_new(self, monkeypatch):
        """A paginated directory (e.g. GT College of Computing) must be followed
        via ``?page=N`` and stop the moment a page surfaces no new (name, url) —
        so a 200-professor school isn't truncated to its first page or looped."""
        from bs4 import BeautifulSoup
        pages = {
            "https://x.edu/f": '<div class="c"><a class="n" href="/p/a">Ann Alpha</a></div>',
            "https://x.edu/f?page=1": '<div class="c"><a class="n" href="/p/b">Ben Beta</a></div>',
            "https://x.edu/f?page=2": '<div class="c"><a class="n" href="/p/a">Ann Alpha</a></div>',
        }
        monkeypatch.setattr(
            "src.collectors.ucb_common.fetch_soup",
            lambda url, **_kw: BeautifulSoup(pages[url], "html.parser") if url in pages else None,
        )
        dept = {"short": "X", "scrape": {
            "url": "https://x.edu/f",
            "selectors": {"card": "div.c", "name": ".n", "link": ".n"},
            "paginate": {"param": "page", "start": 1, "max": 5},
        }}
        names = [p["name"] for p in fg._scrape_directory(dept)]
        assert names == ["Ann Alpha", "Ben Beta"]  # page 2 repeats -> pagination stops

    def test_scrape_merges_extra_urls_deduped(self, monkeypatch):
        """A department split across sibling roster pages (rank-split med-school
        galleries, art-history + studio art, core + teaching faculty) lists them
        via ``extra_urls`` — same selectors, merged under one short/name and
        deduped on (name, url) so a person cross-listed on two pages lands once."""
        from bs4 import BeautifulSoup
        pages = {
            "https://x.edu/profs": '<div class="c"><a class="n" href="/p/a">Ann Alpha</a></div>',
            "https://x.edu/assoc": ('<div class="c"><a class="n" href="/p/b">Ben Beta</a></div>'
                                    '<div class="c"><a class="n" href="/p/a">Ann Alpha</a></div>'),
        }
        monkeypatch.setattr(
            "src.collectors.ucb_common.fetch_soup",
            lambda url, **_kw: BeautifulSoup(pages[url], "html.parser") if url in pages else None,
        )
        dept = {"short": "GEN", "scrape": {
            "url": "https://x.edu/profs",
            "extra_urls": ["https://x.edu/assoc"],
            "selectors": {"card": "div.c", "name": ".n", "link": ".n"},
        }}
        names = [p["name"] for p in fg._scrape_directory(dept)]
        assert names == ["Ann Alpha", "Ben Beta"]  # Ann on the extra page is deduped

    def test_rank_html_entities_are_decoded_like_the_name(self, monkeypatch):
        """The rank is spliced into the generated prose, so an undecoded entity
        reaches the student ("Professor of Materials Science &amp; Engineering").
        The name was already decoded; the title was not."""
        from bs4 import BeautifulSoup
        listing = ('<div class="c"><a class="n" href="/p/a">Jane Roe</a>'
                   '<span class="t">Professor of Materials Science &amp;amp; Engineering</span></div>')
        monkeypatch.setattr(
            "src.collectors.ucb_common.fetch_soup",
            lambda url, **_kw: BeautifulSoup(listing, "html.parser"),
        )
        school = {"school_slug": "x", "source": "x_faculty", "organization": "X University",
                  "id_prefix": "x", "location": "Somewhere"}
        dept = {"short": "MSE", "name": "Department of Materials Science", "majors": [],
                "scrape": {"url": "https://x.edu/f",
                           "selectors": {"card": "div.c", "name": ".n", "link": ".n", "title": ".t"}}}
        people = fg._scrape_directory(dept)
        rec = fg._normalize(school, dept, people[0])
        desc = rec.get("description_clean") or ""
        assert "&amp;" not in desc
        assert "Materials Science & Engineering" in desc

    def test_pagination_survives_a_transient_page_failure(self, monkeypatch):
        """A page that fails to fetch must not end the walk. Drexel's CoE lost 25
        of ~116 professors — the whole Sh-Z tail — because page 16 of 21 came
        back slow and the loop treated that as the end of the directory."""
        from bs4 import BeautifulSoup
        pages = {
            "https://x.edu/f": '<div class="c"><a class="n" href="/p/a">Ann Alpha</a></div>',
            "https://x.edu/f?page=1": '<div class="c"><a class="n" href="/p/b">Ben Beta</a></div>',
            "https://x.edu/f?page=2": '<div class="c"><a class="n" href="/p/c">Cy Gamma</a></div>',
        }
        failed = {"once": False}

        def flaky(url, **_kw):
            # page=1 fails the first time only, exactly like a slow render.
            if url.endswith("?page=1") and not failed["once"]:
                failed["once"] = True
                return None
            return BeautifulSoup(pages[url], "html.parser") if url in pages else None

        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup", flaky)
        dept = {"short": "X", "scrape": {
            "url": "https://x.edu/f",
            "selectors": {"card": "div.c", "name": ".n", "link": ".n"},
            "paginate": {"param": "page", "start": 1, "max": 5},
        }}
        names = [p["name"] for p in fg._scrape_directory(dept)]
        assert names == ["Ann Alpha", "Ben Beta", "Cy Gamma"]

    def test_pagination_survives_one_barren_page_then_continues(self, monkeypatch):
        """A single page whose cards haven't hydrated yields nothing new, which
        is indistinguishable from the end of the roster — keep walking, and stop
        only after two barren pages in a row."""
        from bs4 import BeautifulSoup
        pages = {
            "https://x.edu/f": '<div class="c"><a class="n" href="/p/a">Ann Alpha</a></div>',
            "https://x.edu/f?page=1": "<div></div>",  # hydrated late: no cards
            "https://x.edu/f?page=2": '<div class="c"><a class="n" href="/p/c">Cy Gamma</a></div>',
        }
        monkeypatch.setattr(
            "src.collectors.ucb_common.fetch_soup",
            lambda url, **_kw: BeautifulSoup(pages[url], "html.parser") if url in pages else None,
        )
        dept = {"short": "X", "scrape": {
            "url": "https://x.edu/f",
            "selectors": {"card": "div.c", "name": ".n", "link": ".n"},
            "paginate": {"param": "page", "start": 1, "max": 5},
        }}
        names = [p["name"] for p in fg._scrape_directory(dept)]
        assert names == ["Ann Alpha", "Cy Gamma"]

    # A page of the roster that was not read must withhold the unit's
    # retirement authority: otherwise every professor listed on it is retired
    # as "absent from the directory". These go through fetch_and_normalize to
    # the unit ledger's coverage, which is what the stale pass judges.
    _NAV = '<a href="?page={0}">{0}</a>'

    @staticmethod
    def _coverage(monkeypatch, pages, **scrape):
        from bs4 import BeautifulSoup

        def serve(url, **_kw):
            page = pages.get(url)
            return BeautifulSoup(page, "html.parser") if isinstance(page, str) else page

        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup", serve)
        monkeypatch.setattr(fg, "_render_soup", serve)
        school = {"school_slug": "x", "source": "x_faculty", "organization": "X University",
                  "id_prefix": "x", "location": "Somewhere",
                  "departments": [{"short": "X", "name": "Department of X", "majors": [],
                                   "directory_url": "https://x.edu/f",
                                   "scrape": {"url": "https://x.edu/f",
                                              "selectors": {"card": "div.c", "name": ".n",
                                                            "link": ".n"},
                                              **scrape}}]}
        ledger: dict = {}
        fg.fetch_and_normalize(school, deep=True, unit_ledger=ledger)
        return ledger["x"]["coverage"]

    @staticmethod
    def _card(slug, name):
        return f'<div class="c"><a class="n" href="/p/{slug}">{name}</a></div>'

    def test_a_page_the_pager_links_that_does_not_load_withholds_the_unit(self, monkeypatch):
        # fetch_soup returns None for a 403 or a timeout, the same as for the 404
        # that ends some pagers. The roster's own pager link to page 1 tells them
        # apart.
        pages = {"https://x.edu/f": self._card("a", "Ann Alpha") + self._NAV.format(1)}
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["partial_render_rows"] == 1

    def test_a_missing_page_past_the_last_linked_one_ends_the_roster(self, monkeypatch):
        pages = {
            "https://x.edu/f": self._card("a", "Ann Alpha") + self._NAV.format(1),
            "https://x.edu/f?page=1": self._card("b", "Ben Beta") + '<a href="?page=0">0</a>',
        }
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["partial_render_rows"] == 0
        assert cov["raw_roster_rows"] == cov["parsed_faculty_rows"] == 2

    def test_a_next_link_on_a_follow_up_page_counts(self, monkeypatch):
        # A pager that shows only "next" names page 2 on page 1, not on the
        # first page of the roster.
        pages = {
            "https://x.edu/f": self._card("a", "Ann Alpha") + self._NAV.format(1),
            "https://x.edu/f?page=1": self._card("b", "Ben Beta") + self._NAV.format(2),
        }
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["partial_render_rows"] == 1

    def test_a_malformed_link_does_not_cost_the_roster(self, monkeypatch):
        # urljoin raises on "http://[bad"; the pager reading its links must
        # not throw away the page's rows.
        from bs4 import BeautifulSoup
        page = self._card("a", "Ann Alpha") + '<a href="http://[bad">x</a>'
        monkeypatch.setattr(
            "src.collectors.ucb_common.fetch_soup",
            lambda url, **_kw: BeautifulSoup(page, "html.parser") if url == "https://x.edu/f" else None)
        dept = {"short": "X", "scrape": {
            "url": "https://x.edu/f", "selectors": {"card": "div.c", "name": ".n", "link": ".n"},
            "paginate": {"param": "page", "start": 1, "max": 5}}}
        assert [p["name"] for p in fg._scrape_directory(dept)] == ["Ann Alpha"]

    def test_another_listing_s_pager_on_the_page_is_not_the_roster_s(self, monkeypatch):
        pages = {"https://x.edu/f": (self._card("a", "Ann Alpha")
                                     + '<a href="/news?page=3">3</a>'
                                     + '<a href="https://other.edu/f?page=3">3</a>')}
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["partial_render_rows"] == 0

    def test_an_empty_page_before_a_full_one_withholds_the_unit(self, monkeypatch):
        pages = {
            "https://x.edu/f": self._card("a", "Ann Alpha"),
            "https://x.edu/f?page=1": "<html><title>Faculty</title><body><p>Faculty</p></body></html>",
            "https://x.edu/f?page=2": self._card("c", "Cy Gamma"),
        }
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["partial_render_rows"] == 1

    def test_a_render_that_comes_back_empty_handed_withholds_the_unit(self, monkeypatch):
        # A render returns a document for any HTTP status, so None is a failure
        # (Cloudflare's shell, a timeout) even on the last page and even with
        # no pager on the roster. The page after it is the site past the end.
        pages = {"https://x.edu/f": self._card("a", "Ann Alpha"),
                 "https://x.edu/f?page=2": "<html><title>Faculty</title><body><p>Faculty</p></body></html>"}
        cov = self._coverage(monkeypatch, pages, render=True,
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["partial_render_rows"] == 1

    @pytest.mark.parametrize("served", [
        pytest.param("<html><head></head><body></body></html>", id="blank-document"),
        pytest.param("<html><head><title>Just a moment...</title></head>"
                     "<body><p>Checking your browser</p></body></html>", id="cloudflare-shell"),
    ])
    def test_a_last_page_that_is_not_the_site_withholds_the_unit(self, monkeypatch, served):
        pages = {"https://x.edu/f": self._card("a", "Ann Alpha"), "https://x.edu/f?page=1": served}
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["partial_render_rows"] == 1

    def test_a_page_linked_past_the_cap_withholds_the_unit(self, monkeypatch):
        # The walk stops at ``max``; a pager that links a page past it says the
        # roster goes on (Harris's page 5 held Ryan Kellogg, retired while
        # listed, when its max was 4).
        pages = {
            "https://x.edu/f": self._card("a", "Ann Alpha") + self._NAV.format(1),
            "https://x.edu/f?page=1": self._card("b", "Ben Beta") + self._NAV.format(2),
        }
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 1})
        assert cov["partial_render_rows"] == 1

    def test_a_last_page_link_past_the_cap_withholds_the_unit(self, monkeypatch):
        # Drupal's full pager names the last page on the first one.
        pages = {"https://x.edu/f": (self._card("a", "Ann Alpha") + self._NAV.format(1)
                                     + self._NAV.format(7)),
                 "https://x.edu/f?page=1": self._card("b", "Ben Beta"),
                 "https://x.edu/f?page=2": self._card("c", "Cy Gamma")}
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 2})
        assert cov["partial_render_rows"] == 1

    def test_a_later_page_robots_txt_shuts_out_is_not_asked_for_and_withholds_the_unit(self, monkeypatch):
        # No pager link names page 1 here, so a page that merely failed to
        # load would read as the end of the roster.
        from src.collectors import ucb_common
        monkeypatch.setitem(ucb_common.ROBOTS_RULES, "x.edu", {"disallow": ("/*?",)})
        pages = {"https://x.edu/f": self._card("a", "Ann Alpha"),
                 "https://x.edu/f?page=1": self._card("b", "Ben Beta")}
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["raw_roster_rows"] == 1
        assert cov["partial_render_rows"] == 1

    # A follow-up page that serves cards the walk already read (the site
    # ignored the page parameter, or a cache answered with another page) did
    # not show the people of the page it was asked for.
    def test_a_linked_page_that_serves_an_earlier_page_withholds_the_unit(self, monkeypatch):
        first = self._card("a", "Ann Alpha") + self._NAV.format(1) + self._NAV.format(2)
        pages = {"https://x.edu/f": first,
                 "https://x.edu/f?page=1": self._card("b", "Ben Beta") + self._NAV.format(2),
                 "https://x.edu/f?page=2": first}
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["partial_render_rows"] == 1

    def test_a_repeated_page_before_a_new_one_withholds_the_unit(self, monkeypatch):
        first = self._card("a", "Ann Alpha")
        pages = {"https://x.edu/f": first, "https://x.edu/f?page=1": first,
                 "https://x.edu/f?page=2": self._card("c", "Cy Gamma")}
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["partial_render_rows"] == 1

    def test_a_site_that_repeats_its_last_page_past_the_end_keeps_the_unit(self, monkeypatch):
        # Stanford EE answers ?page=6 and ?page=7 with its last page (5) again,
        # and that page's pager links itself as the current page.
        last = self._card("b", "Ben Beta") + self._NAV.format(1) + '<a href="#top">top</a>'
        pages = {"https://x.edu/f": self._card("a", "Ann Alpha") + self._NAV.format(1),
                 "https://x.edu/f?page=1": last, "https://x.edu/f?page=2": last,
                 "https://x.edu/f?page=3": last}
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["partial_render_rows"] == 0

    def test_a_site_that_ignores_the_page_parameter_off_its_pager_keeps_the_unit(self, monkeypatch):
        # OSU Arts and Sciences lists the whole roster on one page and answers
        # ?page=N with it again; the roster has no pager.
        whole = self._card("a", "Ann Alpha") + self._card("b", "Ben Beta")
        pages = {"https://x.edu/f": whole, "https://x.edu/f?page=1": whole,
                 "https://x.edu/f?page=2": whole}
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 4})
        assert cov["partial_render_rows"] == 0

    def test_a_page_of_new_cards_the_filters_drop_counts_as_read(self, monkeypatch):
        # Pitt Chemistry's last two linked pages hold only staff: new cards that
        # yield no faculty rows. The page was read; it is not a repeat.
        staff = ('<div class="c"><a class="n" href="/p/{0}">{1}</a>'
                 '<span class="t">Staff Assistant</span></div>')
        pages = {"https://x.edu/f": (self._card("a", "Ann Alpha") + self._NAV.format(1)
                                     + self._NAV.format(2)),
                 "https://x.edu/f?page=1": staff.format("s1", "Sam Staff"),
                 "https://x.edu/f?page=2": staff.format("s2", "Sue Staff")}
        cov = self._coverage(monkeypatch, pages, ladder_filter={"drop": "(?i)staff"},
                             selectors={"card": "div.c", "name": ".n", "link": ".n",
                                        "title": ".t"},
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["raw_roster_rows"] == 3
        assert cov["parsed_faculty_rows"] == 1
        assert cov["partial_render_rows"] == 0

    def test_a_pager_on_the_page_the_directory_redirects_to_counts(self, monkeypatch):
        # cs.cornell.edu/people/faculty lands on /directory, and its pager's
        # relative links resolve there, not under the configured path.
        from bs4 import BeautifulSoup
        landed = BeautifulSoup(self._card("a", "Ann Alpha") + self._NAV.format(1), "html.parser")
        landed._ofe_final_url = "https://x.edu/directory"
        cov = self._coverage(monkeypatch, {"https://x.edu/f": landed},
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["partial_render_rows"] == 1

    def test_a_prefixed_pager_value_counts(self, monkeypatch):
        # Drupal's second view on a page pages as ?page=%2C1 ("page=,1").
        pages = {"https://x.edu/f": self._card("a", "Ann Alpha") + '<a href="?page=%2C1">2</a>'}
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "value_prefix": "%2C",
                                       "start": 1, "max": 5})
        assert cov["partial_render_rows"] == 1

    def test_path_pager_links_count_too(self, monkeypatch):
        pages = {"https://x.edu/f": self._card("a", "Ann Alpha") + '<a href="/f/page/2/">2</a>'}
        cov = self._coverage(monkeypatch, pages,
                             paginate={"mode": "path", "param": "page", "start": 2, "max": 5})
        assert cov["partial_render_rows"] == 1

    # Craft writes the page as one segment: /f/p2.
    _SEGMENT = {"mode": "segment", "param": "p", "start": 2, "max": 9}

    def test_a_one_segment_pager_is_walked_to_its_last_page(self, monkeypatch):
        # Past its last page the site serves the last page again, whose pager
        # links the page asked for as the current one.
        last = self._card("c", "Cy Gamma") + '<a href="/f/p2">2</a><a href="{0}">3</a>'
        pages = {"https://x.edu/f": self._card("a", "Ann Alpha") + '<a href="/f/p2">2</a><a href="/f/p3">3</a>',
                 "https://x.edu/f/p2": self._card("b", "Ben Beta") + '<a href="https://x.edu/f/p3">3</a>',
                 "https://x.edu/f/p3": last.format("/f/p3"),
                 "https://x.edu/f/p4": last.format("/f/p4"),
                 "https://x.edu/f/p5": last.format("/f/p5")}
        assert self._coverage(monkeypatch, pages, paginate=self._SEGMENT)["partial_render_rows"] == 0
        dept = {"short": "X", "scrape": {"url": "https://x.edu/f", "paginate": self._SEGMENT,
                                         "selectors": {"card": "div.c", "name": ".n", "link": ".n"}}}
        assert [p["name"] for p in fg._scrape_directory(dept)] == ["Ann Alpha", "Ben Beta", "Cy Gamma"]

    @pytest.mark.parametrize("linked_from", ["https://x.edu/f", "https://x.edu/f/p2"])
    def test_a_one_segment_page_the_pager_links_that_does_not_load_withholds_the_unit(self, monkeypatch, linked_from):
        pages = {"https://x.edu/f": self._card("a", "Ann Alpha") + '<a href="/f/p2">2</a>',
                 "https://x.edu/f/p2": self._card("b", "Ben Beta")}
        pages[linked_from] += '<a href="/f/p3">3</a>'
        cov = self._coverage(monkeypatch, pages, paginate=self._SEGMENT)
        assert cov["raw_roster_rows"] == 2
        assert cov["partial_render_rows"] == 1

    def test_a_one_segment_link_off_the_directory_or_the_parameter_promises_nothing(self, monkeypatch):
        # Another listing's pager, a profile whose slug starts with the
        # parameter, and the two-segment form of another site.
        links = '<a href="/news/p2">2</a><a href="/f/p2x">x</a><a href="/f/pat2">y</a><a href="/f/p/2/">z</a>'
        cov = self._coverage(monkeypatch, {"https://x.edu/f": self._card("a", "Ann Alpha") + links},
                             paginate=self._SEGMENT)
        assert cov["raw_roster_rows"] == 1
        assert cov["partial_render_rows"] == 0

    @staticmethod
    def _answered_from(final_url, page):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(page, "html.parser")
        soup._ofe_final_url = final_url
        return soup

    def test_a_page_past_the_end_answered_from_the_directory_s_first_url_is_not_read(self, monkeypatch):
        # The request past the roster's last page is redirected to a listing of
        # other people, whose pager runs far past this roster.
        elsewhere = self._card("s1", "Sam Staff") + self._card("s2", "Sue Staff") + self._NAV.format(30)
        pages = {
            "https://x.edu/f": self._card("a", "Ann Alpha") + self._NAV.format(1),
            "https://x.edu/f?page=1": self._card("b", "Ben Beta"),
            "https://x.edu/f?page=2": self._answered_from("https://x.edu/f", elsewhere),
            "https://x.edu/f?page=3": self._answered_from("https://x.edu/f", elsewhere),
        }
        cov = self._coverage(monkeypatch, pages, paginate={"param": "page", "start": 1, "max": 40})
        assert cov["raw_roster_rows"] == cov["parsed_faculty_rows"] == 2
        assert cov["partial_render_rows"] == 0

    def test_a_path_paged_request_answered_without_its_page_segment_is_not_read(self, monkeypatch):
        elsewhere = self._card("s1", "Sam Staff") + '<a href="/f/page/30/">30</a>'
        pages = {
            "https://x.edu/f": self._card("a", "Ann Alpha") + '<a href="/f/page/2/">2</a>',
            "https://x.edu/f/page/2/": self._answered_from("https://x.edu/f/page/2", self._card("b", "Ben Beta")),
            "https://x.edu/f/page/3/": self._answered_from("https://x.edu/f/", elsewhere),
            "https://x.edu/f/page/4/": self._answered_from("https://x.edu/f/", elsewhere),
        }
        cov = self._coverage(monkeypatch, pages,
                             paginate={"mode": "path", "param": "page", "start": 2, "max": 40})
        assert cov["raw_roster_rows"] == cov["parsed_faculty_rows"] == 2
        assert cov["partial_render_rows"] == 0

    def test_a_paged_request_answered_from_a_respelled_url_that_names_the_page_is_read(self, monkeypatch):
        pages = {
            "https://x.edu/f": self._card("a", "Ann Alpha") + self._NAV.format(1),
            "https://x.edu/f?page=1": self._answered_from(
                "https://www.x.edu/f/?sort=name&page=1", self._card("b", "Ben Beta")),
        }
        cov = self._coverage(monkeypatch, pages, paginate={"param": "page", "start": 1, "max": 5})
        assert cov["raw_roster_rows"] == cov["parsed_faculty_rows"] == 2
        assert cov["partial_render_rows"] == 0

    def test_a_prefixed_page_value_names_its_page_only_with_the_prefix(self, monkeypatch):
        # "?page=%2C1" is page 1 of the second view; "?page=1" is the first view's.
        paginate = {"param": "page", "value_prefix": "%2C", "start": 1, "max": 5}
        kept = {
            "https://x.edu/f": self._card("a", "Ann Alpha"),
            "https://x.edu/f?page=%2C1": self._answered_from("https://x.edu/f?page=%2C1", self._card("b", "Ben Beta")),
        }
        assert self._coverage(monkeypatch, kept, paginate=paginate)["raw_roster_rows"] == 2
        lost = {**kept, "https://x.edu/f?page=%2C1": self._answered_from(
            "https://x.edu/f?page=1", self._card("s1", "Sam Staff"))}
        assert self._coverage(monkeypatch, lost, paginate=paginate)["raw_roster_rows"] == 1

    def test_a_page_the_pager_links_that_is_answered_from_another_url_withholds_the_unit(self, monkeypatch):
        pages = {
            "https://x.edu/f": self._card("a", "Ann Alpha") + self._NAV.format(1),
            "https://x.edu/f?page=1": self._answered_from("https://x.edu/login", self._card("s1", "Sam Staff")),
        }
        cov = self._coverage(monkeypatch, pages, paginate={"param": "page", "start": 1, "max": 5})
        assert cov["raw_roster_rows"] == 1
        assert cov["partial_render_rows"] == 1

    def test_a_challenge_shell_answered_from_another_url_still_withholds_the_unit(self, monkeypatch):
        shell = "<html><head><title>Just a moment...</title></head><body><p>x</p></body></html>"
        pages = {
            "https://x.edu/f": self._card("a", "Ann Alpha"),
            "https://x.edu/f?page=1": self._answered_from("https://x.edu/cdn-cgi/x", shell),
        }
        cov = self._coverage(monkeypatch, pages, paginate={"param": "page", "start": 1, "max": 5})
        assert cov["raw_roster_rows"] == 1
        assert cov["partial_render_rows"] == 1

    def test_a_page_answered_from_another_url_between_two_real_pages_withholds_the_unit(self, monkeypatch):
        pages = {
            "https://x.edu/f": self._card("a", "Ann Alpha"),
            "https://x.edu/f?page=1": self._answered_from("https://x.edu/f", self._card("s1", "Sam Staff")),
            "https://x.edu/f?page=2": self._card("b", "Ben Beta"),
        }
        cov = self._coverage(monkeypatch, pages, paginate={"param": "page", "start": 1, "max": 5})
        assert cov["raw_roster_rows"] == cov["parsed_faculty_rows"] == 2
        assert cov["partial_render_rows"] == 1

    def test_a_one_segment_request_answered_without_its_segment_is_not_read(self, monkeypatch):
        elsewhere = self._card("s1", "Sam Staff") + '<a href="/f/p30">30</a>'
        pages = {
            "https://x.edu/f": self._card("a", "Ann Alpha") + '<a href="/f/p2">2</a>',
            "https://x.edu/f/p2": self._answered_from("https://x.edu/f/p2/", self._card("b", "Ben Beta")),
            "https://x.edu/f/p3": self._answered_from("https://x.edu/f", elsewhere),
            "https://x.edu/f/p4": self._answered_from("https://x.edu/f", elsewhere),
        }
        cov = self._coverage(monkeypatch, pages, paginate={**self._SEGMENT, "max": 40})
        assert cov["raw_roster_rows"] == cov["parsed_faculty_rows"] == 2
        assert cov["partial_render_rows"] == 0

    @pytest.mark.parametrize(("url", "named"), [
        ("https://x.edu/f/p3", True),
        ("https://x.edu/f/p3/", True),
        ("https://x.edu/f/p3?sort=a", True),
        ("https://x.edu/f/p30", False),
        ("https://x.edu/f/p13", False),
        ("https://x.edu/f/p/3/", False),
        ("https://x.edu/f/xp3", False),
        ("https://x.edu/f", False),
    ])
    def test_a_one_segment_url_names_a_page_only_by_its_whole_number(self, url, named):
        assert fg._names_page(url, 3, "p", joined=True) is named

    @pytest.mark.parametrize(("joined", "later"), [
        (True, "https://x.edu/f/p2?unit=a"), (False, "https://x.edu/f/p/2/?unit=a")])
    def test_a_filtered_roster_keeps_its_filter_on_a_later_page(self, joined, later):
        assert fg._paginated_url("https://x.edu/f/?unit=a", 2, "p", joined=joined) == later

    @pytest.mark.parametrize(("url", "named"), [
        ("https://x.edu/f/page/3/", True),
        ("https://x.edu/f/page/3", True),
        ("https://x.edu/f/page/30/", False),
        ("https://x.edu/f/page/13/", False),
        ("https://x.edu/f/3/", False),
        ("https://x.edu/f?sort=a&page=3", True),
        ("https://x.edu/f?page=30", False),
        ("https://x.edu/f?page=13", False),
        ("https://x.edu/f?pages=3", False),
        ("https://x.edu/f", False),
    ])
    def test_a_url_names_a_page_only_by_its_whole_number(self, url, named):
        assert fg._names_page(url, 3, "page") is named

    def test_a_rendered_page_is_read_whatever_url_the_browser_ended_on(self, monkeypatch):
        pages = {
            "https://x.edu/f": self._card("a", "Ann Alpha") + self._NAV.format(1),
            "https://x.edu/f?page=1": self._answered_from("https://x.edu/f#/people", self._card("b", "Ben Beta")),
        }
        cov = self._coverage(monkeypatch, pages, render=True,
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["raw_roster_rows"] == cov["parsed_faculty_rows"] == 2

    def test_an_extra_roster_page_that_does_not_load_withholds_the_unit(self, monkeypatch):
        pages = {"https://x.edu/f": self._card("a", "Ann Alpha")}
        cov = self._coverage(monkeypatch, pages, extra_urls=["https://x.edu/assoc"])
        assert cov["partial_render_rows"] == 1

    @pytest.mark.parametrize("served,unread", [
        ("<html><title>Faculty</title><body><div class='person'>Ben Beta</div></body></html>", 1),
        # Read: its one card is left out by the unit's own gate.
        ('<div class="c"><a class="n" href="/p/b">Ben Beta</a><i>Lecturer</i></div>', 0),
    ])
    def test_an_extra_roster_page_without_a_card_withholds_the_unit(self, monkeypatch, served, unread):
        pages = {"https://x.edu/f": self._card("a", "Ann Alpha"), "https://x.edu/assoc": served}
        cov = self._coverage(monkeypatch, pages, extra_urls=["https://x.edu/assoc"],
                             field_filter={"selector": "i", "exclude": "Lecturer"})
        assert cov["partial_render_rows"] == unread

    def test_a_first_roster_page_without_a_card_withholds_a_unit_with_extra_pages(self, monkeypatch):
        pages = {"https://x.edu/f": "<html><title>Faculty</title><body><p>Faculty</p></body></html>",
                 "https://x.edu/assoc": self._card("b", "Ben Beta")}
        cov = self._coverage(monkeypatch, pages, extra_urls=["https://x.edu/assoc"])
        assert cov["partial_render_rows"] == 1 and cov["parsed_faculty_rows"] == 1

    def test_a_block_gone_from_a_page_read_twice_withholds_nothing(self, monkeypatch):
        block = {"card": "div.chair", "name": ".n", "link": ".n"}
        cov = self._coverage(monkeypatch, {"https://x.edu/f": self._card("a", "Ann Alpha")},
                             extra_urls=[{"url": "https://x.edu/f", "selectors": block}])
        assert cov["partial_render_rows"] == 0 and cov["parsed_faculty_rows"] == 1

    def test_an_extra_page_is_judged_by_its_own_card(self, monkeypatch):
        pages = {"https://x.edu/f": self._card("a", "Ann Alpha"),
                 "https://x.edu/assoc": '<div class="person"><a class="n" href="/p/b">Ben Beta</a></div>'}
        own = {"card": "div.person", "name": ".n", "link": ".n"}
        cov = self._coverage(monkeypatch, pages, extra_urls=[{"url": "https://x.edu/assoc", "selectors": own}])
        assert cov["partial_render_rows"] == 0 and cov["parsed_faculty_rows"] == 2

    @pytest.mark.parametrize("start,unread", [(1, 1), (0, 0)])
    def test_a_directory_page_without_a_card_before_a_full_page_withholds_the_unit(self, monkeypatch, start, unread):
        # A walk that starts at 0 asks for the first page by its number.
        pages = {"https://x.edu/f": "<html><title>Faculty</title><body><p>Faculty</p></body></html>",
                 "https://x.edu/f?page=0": self._card("a", "Ann Alpha"),
                 "https://x.edu/f?page=1": self._card("b", "Ben Beta")}
        cov = self._coverage(monkeypatch, pages, paginate={"param": "page", "start": start, "max": 5})
        assert cov["partial_render_rows"] == unread

    def test_a_page_that_fails_to_parse_withholds_the_unit(self, monkeypatch):
        # The scrape returns no rows, but page 1 was already counted as fully
        # read; with curated people in the unit, it would keep its authority.
        parse, calls = fg._parse_cards, []

        def drifted_on_page_2(*a, **kw):
            calls.append(a[2])
            if len(calls) == 2:
                raise ValueError("markup drift")
            return parse(*a, **kw)

        monkeypatch.setattr(fg, "_parse_cards", drifted_on_page_2)
        pages = {"https://x.edu/f": self._card("a", "Ann Alpha"),
                 "https://x.edu/f?page=1": self._card("b", "Ben Beta")}
        cov = self._coverage(monkeypatch, pages,
                             paginate={"param": "page", "start": 1, "max": 5})
        assert cov["parser_errors"] == 1

    def test_profile_enrich_fills_research_from_profile_when_enabled(self, monkeypatch):
        """A listing that carries name/title only can be enriched per-profile: the
        gated pass follows each profile link and lifts a "<strong>Research Areas:
        </strong> A; B</p>" block into research_areas (GT College of Computing)."""
        from bs4 import BeautifulSoup
        listing = ('<div class="c"><a class="n" href="/people/ada">Ada Q. Lovelace</a>'
                   '<span class="t">Professor</span></div>')
        profile = ('<h1>Ada Q. Lovelace</h1>'
                   '<p class="card-block__text"><strong>Research Areas:</strong><br>'
                   'Machine Learning; Computer Vision; Robotics</p>')
        monkeypatch.setattr(
            "src.collectors.ucb_common.fetch_soup",
            lambda url, **_kw: BeautifulSoup(profile if url.endswith("/people/ada") else listing,
                                      "html.parser"),
        )
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        dept = {"short": "CS", "scrape": {
            "url": "https://www.cc.gatech.edu/people/faculty",
            "selectors": {"card": "div.c", "name": ".n", "link": ".n", "title": ".t"},
            "profile_enrich": {"research_html_re": r"Research Areas?:?\s*</strong>(.*?)</p>"},
        }}
        people = fg._scrape_directory(dept)
        assert len(people) == 1
        kws = fg._clean_keywords(people[0])
        assert {"Machine Learning", "Computer Vision", "Robotics"} <= set(kws)

    def test_profile_enrich_skipped_when_flag_disabled(self, monkeypatch):
        """The per-profile pass is cost-gated: with OFE_ENRICH_PROFILES unset the
        listing scrape never fetches profile pages (CI / weekly refresh pay
        nothing; richer-dedup keeps any prior enrichment), so broad stays broad."""
        from bs4 import BeautifulSoup
        calls = []

        def fake_soup(url, **_kw):
            calls.append(url)
            return BeautifulSoup('<div class="c"><a class="n" href="/people/ada">'
                                 'Ada Q. Lovelace</a></div>', "html.parser")

        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup", fake_soup)
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", False)
        dept = {"short": "CS", "scrape": {
            "url": "https://www.cc.gatech.edu/people/faculty",
            "selectors": {"card": "div.c", "name": ".n", "link": ".n"},
            "profile_enrich": {"research_html_re": r"Research Areas?:?\s*</strong>(.*?)</p>"},
        }}
        people = fg._scrape_directory(dept)
        assert len(people) == 1
        assert people[0]["research_areas"] == ""  # not enriched
        assert calls == ["https://www.cc.gatech.edu/people/faculty"]  # only the listing

    def test_profile_enrich_render_uses_headless_for_walled_profiles(self, monkeypatch):
        """render:True routes the per-profile fetch through the headless browser
        (Princeton dept subdomains / umich, whose profiles sit behind the same
        Cloudflare wall as the listing), lifting the email + research-areas the
        listing omits — and never falls back to a plain fetch_soup."""
        from bs4 import BeautifulSoup
        profile = ('<h1>Naveen Verma</h1>'
                   '<div class="field--name-field-ps-people-email">'
                   '<a href="mailto:nverma@princeton.edu">nverma@princeton.edu</a></div>'
                   '<div class="field--name-field-research-areas">'
                   '<div class="field__item">Computing &amp; Networking</div>'
                   '<div class="field__item">Integrated Circuits &amp; Systems</div></div>')
        monkeypatch.setattr(fg, "_render_soup",
                            lambda url, **kw: BeautifulSoup(profile, "html.parser"))
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: (_ for _ in ()).throw(
                                AssertionError("plain fetch_soup used for a render profile")))
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        enr = {"render": True,
               "email_selector": ".field--name-field-ps-people-email a[href^='mailto:']",
               "research_items_selector": ".field--name-field-research-areas .field__item"}
        people = [{"name": "Naveen Verma", "title": "Professor",
                   "url": "https://ece.princeton.edu/people/nverma",
                   "email": None, "research_areas": "", "keywords": []}]
        out = fg._apply_profile_enrich(people, enr)
        assert out[0]["email"] == "nverma@princeton.edu"
        assert {"Computing & Networking", "Integrated Circuits & Systems"} <= set(out[0]["keywords"])

    def test_hash_paginate_uses_single_render_session(self, monkeypatch):
        """A hash-router directory (scrape.paginate.mode='hash') is walked in one
        interactive render session via _render_paginated_soup, not the fetch-per-URL
        loop (a fresh load with the fragment pre-set never leaves page 1)."""
        from bs4 import BeautifulSoup
        page_html = ('<div class="person"><h2 class="name">'
                     '<a href="/p/a">Ada Prof</a></h2><p class="title">Professor</p></div>')
        calls = {"paged": 0}

        def fake_paginated(url, param="page", max_pages=12, card_sel="", timeout_ms=60000,
                           **_kw):
            calls["paged"] += 1
            return BeautifulSoup(page_html, "html.parser")

        monkeypatch.setattr(fg, "_render_paginated_soup", fake_paginated)
        monkeypatch.setattr(fg, "_render_soup",
                            lambda *a, **k: (_ for _ in ()).throw(
                                AssertionError("hash-paginate must not use per-URL render")))
        dept = {"short": "CHEM", "scrape": {
            "url": "https://lsa.umich.edu/chem/people/faculty.html", "render": True,
            "selectors": {"card": ".person", "name": ".name", "title": ".title"},
            "paginate": {"mode": "hash", "param": "page", "max": 5},
        }}
        people = fg._scrape_directory(dept)
        assert calls["paged"] == 1
        assert any(p["name"] == "Ada Prof" for p in people)

    # Michigan LSA's hash router: past the last page the grid is empty, and so
    # is a page whose cards have not rendered yet. The roster's own "next" link
    # (inactive on the last page) tells them apart.
    @staticmethod
    def _hash_router(monkeypatch, pages):
        """Headless Chromium on a hash-router roster. ``pages[n]`` is page n's
        card names, whether its "next" link is active, and how many waits its
        cards take to render (default one)."""
        import sys
        import types
        from urllib.parse import parse_qs, urlsplit

        class Page:
            def goto(self, url, **_kw):
                self.pg = int(parse_qs(urlsplit(url).fragment).get("page", ["1"])[0])
                self.waits = 0

            def wait_for_timeout(self, _ms):
                self.waits += 1

            def content(self):
                return "<html><head><title>People</title></head><body></body></html>"

            def _spec(self):
                spec = pages.get(self.pg, {"cards": []})
                return spec if self.waits >= spec.get("waits", 1) else {"cards": []}

            def eval_on_selector_all(self, _sel, _js):
                return [f'<div class="c"><a class="n" href="/p/{n}">{n}</a></div>'
                        for n in self._spec()["cards"]]

            def query_selector(self, _sel):
                return object() if self._spec().get("next") else None

        class Browser:
            def new_context(self, **_kw):
                return types.SimpleNamespace(new_page=Page)

            def close(self):
                pass

        class Session:
            chromium = types.SimpleNamespace(launch=lambda **_kw: Browser())

            def __enter__(self):
                return self

            def __exit__(self, *_a):
                return False

        sync_api = types.ModuleType("playwright.sync_api")
        sync_api.sync_playwright = Session
        package = types.ModuleType("playwright")
        package.sync_api = sync_api
        monkeypatch.setitem(sys.modules, "playwright", package)
        monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)

    def _hash_walk(self, monkeypatch, pages, max_pages=12, **paginate):
        self._hash_router(monkeypatch, pages)
        paginate = {"mode": "hash", "param": "page", "max": max_pages,
                    "next": "a.next:not(.inactive)", **paginate}
        cov = self._coverage(monkeypatch, {}, render=True, paginate=paginate)
        dept = {"short": "X", "scrape": {
            "url": "https://x.edu/f", "render": True, "paginate": paginate,
            "selectors": {"card": "div.c", "name": ".n", "link": ".n"}}}
        return cov, [p["name"] for p in fg._scrape_directory(dept)]

    def test_a_hash_roster_read_to_its_last_page_keeps_the_unit(self, monkeypatch):
        cov, names = self._hash_walk(monkeypatch, {
            1: {"cards": ["Ann Alpha", "Ben Beta"], "next": True},
            2: {"cards": ["Cy Gamma"], "next": False}})
        assert names == ["Ann Alpha", "Ben Beta", "Cy Gamma"]
        assert cov["partial_render_rows"] == 0

    def test_a_hash_page_that_does_not_render_withholds_the_unit(self, monkeypatch):
        cov, names = self._hash_walk(monkeypatch, {
            1: {"cards": ["Ann Alpha", "Ben Beta"], "next": True},
            2: {"cards": ["Cy Gamma"], "next": False, "waits": 99}})
        assert names == ["Ann Alpha", "Ben Beta"]
        assert cov["partial_render_rows"] == 1

    def test_a_slow_hash_page_gets_a_second_look(self, monkeypatch):
        cov, names = self._hash_walk(monkeypatch, {
            1: {"cards": ["Ann Alpha", "Ben Beta"], "next": True},
            2: {"cards": ["Cy Gamma"], "next": False, "waits": 2}})
        assert names == ["Ann Alpha", "Ben Beta", "Cy Gamma"]
        assert cov["partial_render_rows"] == 0

    def test_a_hash_walk_stopped_by_its_cap_withholds_the_unit(self, monkeypatch):
        cov, names = self._hash_walk(monkeypatch, {
            1: {"cards": ["Ann Alpha"], "next": True},
            2: {"cards": ["Ben Beta"], "next": True},
            3: {"cards": ["Cy Gamma"], "next": False}}, max_pages=2)
        assert names == ["Ann Alpha", "Ben Beta"]
        assert cov["partial_render_rows"] == 1

    def test_an_empty_first_hash_page_before_cards_withholds_the_unit(self, monkeypatch):
        cov, names = self._hash_walk(monkeypatch, {
            1: {"cards": ["Ann Alpha"], "next": True, "waits": 99},
            2: {"cards": ["Ben Beta"], "next": False}})
        assert names == ["Ben Beta"]
        assert cov["partial_render_rows"] == 1

    def test_a_hash_walk_with_no_next_selector_cannot_vouch_for_its_end(self, monkeypatch):
        # Without the roster's "next" link the walk cannot tell its last page
        # from a page that did not render, so the unit retires nobody.
        cov, names = self._hash_walk(monkeypatch, {
            1: {"cards": ["Ann Alpha"], "next": True},
            2: {"cards": ["Ben Beta"], "next": False}}, next="")
        assert names == ["Ann Alpha", "Ben Beta"]
        assert cov["partial_render_rows"] == 1

    def test_research_join_fills_areas_from_aggregator_page(self, monkeypatch):
        """When research areas live only on one shared page (a "research
        interests" index, or the directory card when the roster is fetched via
        API) keyed by each person's profile slug, research_join joins them: one
        fetch maps slug -> areas, accumulating across repeats (a person listed
        under several headings), and fills any spec with no areas of its own.
        GT Mathematics' aggregator + UCLA Sociology / UW Genome Sciences listings
        are the live cases."""
        page = ('<li><a href="https://x.edu/people/ada-l">Ada L</a> &mdash; '
                'Topology, Geometry</li>'
                '<li><a href="/people/ada-l">Ada L</a> &mdash; Number Theory</li>')

        class Resp:
            text = page

            def raise_for_status(self):
                return None

        monkeypatch.setattr("requests.get", lambda *a, **k: Resp())
        dept = {"research_join": {
            "url": "https://x.edu/agg",
            "item_re": (r'<li><a href="[^"]*/people/(?P<key>[^"]+)">'
                        r"(?P<name>[^<]+)</a>\s*&mdash;\s*(?P<areas>[^<]+)</li>"),
            "key": "slug"}}
        specs = [fg.faculty("Ada L", title="Professor",
                            url="https://x.edu/people/ada-l")]
        fg._apply_research_join(dept, specs)
        # areas accumulate across both <li> entries for the same slug
        assert {"Topology", "Geometry", "Number Theory"} <= set(
            fg._clean_keywords(specs[0]))

    def test_digitalmeasures_enrich_pulls_research_expertise(self, monkeypatch):
        """McCombs-style profiles render client-side from a public Digital
        Measures report keyed by ?username=; the enrich pulls the "Research
        Expertise" records block (tags stripped) as comma-split-ready text."""
        payload = {"items": [
            {"heading": {"value": "Biography"},
             "data": {"records": [{"value": "bio text"}]}},
            {"heading": {"value": "Research Expertise"}},
            {"data": {"records": [
                {"value": "Machine Learning, <b>Optimization</b>, Supply Chains"}]}},
        ]}

        class Resp:
            def json(self):
                return payload

        monkeypatch.setattr("requests.get", lambda *a, **k: Resp())
        txt = fg._fetch_digitalmeasures(
            "https://x.edu/profile/?username=abc123",
            {"client": "c", "report": "r", "heading": "Research Expertise"})
        assert txt == "Machine Learning, Optimization, Supply Chains"
        # no username in the URL -> no call, empty
        assert fg._fetch_digitalmeasures("https://x.edu/profile/", {"client": "c"}) == ""

    @pytest.mark.parametrize(
        ("identity_records", "expected_name", "expected_research", "verified"),
        [
            (
                ["<strong>Ada Lovelace</strong><br>Professor"],
                "Ada Lovelace",
                "Machine Learning",
                True,
            ),
            (["Grace Hopper"], "Ada Lovelace", "", False),
            (
                [
                    "Grace Hopper",
                    "Ada Lovelace Distinguished Professor of Computing",
                ],
                "Ada Lovelace",
                "",
                False,
            ),
            (
                ["Grace Hopper — Ada Lovelace Distinguished Professor"],
                "Ada Lovelace",
                "",
                False,
            ),
            (
                ["John Smith, Professor, University of Texas at Austin"],
                "Austin Smith",
                "",
                False,
            ),
        ],
    )
    def test_digitalmeasures_enrich_requires_matching_report_identity(
        self,
        monkeypatch,
        identity_records,
        expected_name,
        expected_research,
        verified,
    ):
        payload = {"items": [
            {
                "id": "personalDetails1",
                "data": {
                    "records": [
                        {"value": value}
                        for value in identity_records
                    ],
                },
            },
            {"heading": {"value": "Research Expertise"}},
            {"data": {"records": [{"value": "Machine Learning"}]}},
        ]}

        class Resp:
            def json(self):
                return payload

        monkeypatch.setattr("requests.get", lambda *a, **k: Resp())

        _pos, research, items, email, fetched = fg._enrich_profile(
            "https://x.edu/profile/?username=ada",
            {"digitalmeasures": {
                "client": "c",
                "report": "r",
                "heading": "Research Expertise",
            }},
            expected_name=expected_name,
        )

        assert research == expected_research
        assert items == []
        assert email is None
        assert fetched is verified

    def test_research_join_does_not_override_existing_areas(self, monkeypatch):
        """The join only fills genuine blanks — a spec that already carries its
        own research_areas is left untouched."""
        class Resp:
            text = '<li><a href="/people/x">X</a> &mdash; Wrong Area</li>'

            def raise_for_status(self):
                return None

        monkeypatch.setattr("requests.get", lambda *a, **k: Resp())
        dept = {"research_join": {
            "url": "https://x.edu/agg",
            "item_re": r'/people/(?P<key>[^"]+)">[^<]+</a>\s*&mdash;\s*(?P<areas>[^<]+)</li>',
            "key": "slug"}}
        specs = [fg.faculty("X", url="https://x.edu/people/x",
                            research_areas="Real Area")]
        fg._apply_research_join(dept, specs)
        assert specs[0]["research_areas"] == "Real Area"

    def test_profile_enrich_selector_harvests_taxonomy_links_as_atomic_keywords(self, monkeypatch):
        """Taxonomy-links markup (UW Drupal "Fields of Interest": each area is a
        separate <a>, no delimiter) must be harvested per-element, NOT comma-split:
        a comma-bearing area ("Astrophysics, Cosmology & Gravitation") stays one
        keyword. The selector path sets ``keywords`` directly (the atomic, curated
        path), so it never re-shatters. In-scope junk + dup are dropped."""
        from bs4 import BeautifulSoup
        listing = ('<div class="c"><a class="n" href="/people/ada">Ada Q. Lovelace</a>'
                   '<span class="t">Professor</span></div>')
        profile = ('<h1>Ada Q. Lovelace</h1>'
                   '<div class="views-field views-field-term-node-tid"><span class="field-content">'
                   '<a href="/fields/cm">Condensed Matter</a>'
                   '<a href="/fields/ac">Astrophysics, Cosmology &amp; Gravitation</a>'
                   '<a href="/fields/cm">Condensed Matter</a>'      # dup → folded
                   '<a href="/fields/faculty">Faculty</a>'          # in-scope but junk-gated
                   '</span></div>'
                   '<nav class="menu"><a href="/people/faculty">All Faculty</a></nav>')  # out of scope
        monkeypatch.setattr(
            "src.collectors.ucb_common.fetch_soup",
            lambda url, **_kw: BeautifulSoup(profile if url.endswith("/people/ada") else listing,
                                      "html.parser"),
        )
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        dept = {"short": "PHYS", "scrape": {
            "url": "https://phys.washington.edu/people/faculty",
            "selectors": {"card": "div.c", "name": ".n", "link": ".n", "title": ".t"},
            "profile_enrich": {"research_items_selector": ".views-field-term-node-tid a"},
        }}
        people = fg._scrape_directory(dept)
        assert len(people) == 1
        assert people[0]["keywords"] == ["Condensed Matter", "Astrophysics, Cosmology & Gravitation"]
        kws = fg._clean_keywords(people[0])
        assert "Condensed Matter" in kws
        # comma folded to " / " so the title-parenthetical subset invariant holds
        assert "Astrophysics / Cosmology & Gravitation" in kws
        assert "Faculty" not in kws and "All Faculty" not in kws

    def test_emory_rollins_research_list_keeps_long_areas_and_excludes_neighboring_lists(self, monkeypatch):
        from bs4 import BeautifulSoup

        from src.collectors import ucb_common
        from src.collectors.schools.emory_faculty import SCHOOL

        school_dept = next(dept for dept in SCHOOL["departments"] if dept["short"] == "RSPH")
        profile_url = "https://sph.emory.edu/profile/faculty/avery-sample"
        # This free-text profile uses a bold paragraph label instead of the
        # standard taxonomy heading. Its first complete area exceeds the chip limit.
        interests = ["Access to care and outcomes for adults in rural and remote communities",
                     "Research ethics"]
        html = (f"<article><h1>Avery Sample</h1><p><strong>Professional experience</strong></p>"
                f"<ul><li>Board member</li></ul><p><strong>Students’ Research Interests</strong></p>"
                f"<ul><li>Someone else’s project</li></ul><p><strong>Research Interests</strong></p>"
                f"<ul><li><p>{interests[0]}</p></li><li>{interests[1]}</li></ul>"
                "<p><strong>Courses taught</strong></p><ul><li>Introduction to policy</li></ul></article>")
        soup = BeautifulSoup(html, "html.parser")
        monkeypatch.setattr(ucb_common, "fetch_soup", lambda *_a, **_k: soup)
        config = school_dept["scrape"]["profile_enrich"]
        _position, research, items, _email, fetched = fg._enrich_profile(profile_url, config, expected_name="Avery Sample")
        assert fetched and items == ["Research ethics"]
        assert research == "; ".join(interests)
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        [person] = fg._apply_profile_enrich([fg.faculty("Avery Sample", title="Professor", url=profile_url)], config)
        marked = fg._normalize(SCHOOL, school_dept, person)
        assert marked["metadata"]["research_areas_raw"] == research
        assert marked["keywords"] == ["Research ethics"]
        assert fg._clean_keywords({"keywords": [], "_profile_list_keywords": True,
                                   "research_areas": "A complete lengthy area, with a geographical qualifier"}) == []

    def test_clean_selector_items_dedupes_filters_junk_and_caps(self):
        """The selector harvest is defended even when a selector slightly
        over-captures: dedupe (case-insensitive), drop DQ-junk terms and prose
        fragments (>8 words), and cap the count so a runaway selector can't dump
        a whole nav/publication list into one faculty's keywords."""
        from bs4 import BeautifulSoup
        parts = ['<a>Faculty</a>',                       # junk → dropped
                 '<a>Machine Learning</a>',
                 '<a>machine learning</a>',              # case-dup → dropped
                 '<a>' + 'word ' * 10 + '</a>']          # prose fragment → dropped
        parts += [f'<a>Area {i}</a>' for i in range(1, 14)]  # 13 distinct areas
        soup = BeautifulSoup('<div class="r">' + ''.join(parts) + '</div>', "html.parser")
        items = fg._clean_selector_items(soup, ".r a")
        assert len(items) == fg._RESEARCH_ITEMS_CAP            # capped at 12
        assert "Faculty" not in items
        assert items.count("Machine Learning") == 1           # deduped
        assert all(len(i.split()) <= 8 for i in items)        # no prose fragment

    def test_profile_enrich_research_html_re_splits_on_br(self, monkeypatch):
        """A profile research block that separates areas with <br> (no comma/semi)
        — e.g. UTexas ME's "<p class=dept-resarea-p>A<br>B<br>C</p>" — must split
        into separate keywords; the engine converts <br> to a delimiter before
        flattening tags so _clean_keywords can split it (else one >6-word blob is
        dropped and the faculty wrongly stays broad)."""
        from bs4 import BeautifulSoup
        listing = ('<div class="c"><a class="n" href="/people/ada">Ada Lovelace</a></div>')
        profile = ('<h1>Ada Lovelace</h1>'
                   '<p class="dept-resarea-p">Advanced Manufacturing<br>'
                   'Robotics and Intelligent Systems<br>Thermal Fluids</p>')
        monkeypatch.setattr(
            "src.collectors.ucb_common.fetch_soup",
            lambda url, **_kw: BeautifulSoup(profile if url.endswith("/people/ada") else listing,
                                      "html.parser"))
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        dept = {"short": "ME", "scrape": {
            "url": "https://www.me.utexas.edu/people/faculty-directory",
            "selectors": {"card": "div.c", "name": ".n", "link": ".n"},
            "profile_enrich": {"research_html_re": r'<p class="dept-resarea-p">(.*?)</p>'}}}
        people = fg._scrape_directory(dept)
        kws = fg._clean_keywords(people[0])
        assert {"Advanced Manufacturing", "Robotics and Intelligent Systems",
                "Thermal Fluids"} <= set(kws)

    def test_scrape_card_research_re_extracts_delimited_line(self, monkeypatch):
        """A listing card with the research as a plain <br>-delimited text line (no
        per-area element) — e.g. UCLA Physics — is harvested via a card-level
        research_re; _clean_keywords then splits the captured line into keywords."""
        from bs4 import BeautifulSoup
        html = ('<table><tbody>'
                '<tr><td><h5>Ada Lovelace</h5><p>Professor<br>'
                'High Energy, Astroparticle, Neurophysics<br>Office: 1-234<br>'
                'Phone: 5</p></td></tr></tbody></table>')
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = {"short": "PHYS", "scrape": {
            "url": "https://pa.ucla.edu/faculty.html",
            "selectors": {"card": "tbody tr", "name": "h5", "link": "a",
                          "research_re": r"<br\s*/?>\s*([^<]+?)\s*<br\s*/?>\s*(?:Office|Phone)"},
        }}
        people = fg._scrape_directory(dept)
        assert len(people) == 1
        kws = fg._clean_keywords(people[0])
        assert {"High Energy", "Astroparticle", "Neurophysics"} <= set(kws)

    def test_profile_enrich_cap_keywords_two_hop(self, monkeypatch):
        """Stanford's on-site profiles are prose but link to a central CAP profile
        whose JSON API exposes a clean ``data.keywords`` field. The two-hop pass
        (page -> CAP id -> CAP JSON) folds the comma/newline-delimited keywords
        into separate research keywords."""
        from bs4 import BeautifulSoup
        listing = '<ul><li><a class="t" href="/people/ada">Ada Lovelace</a></li></ul>'
        profile = ('<h1>Ada Lovelace</h1>'
                   '<a href="https://profiles.stanford.edu/41654">View Full '
                   'Stanford Profile</a><p>prose bio only here</p>')
        monkeypatch.setattr(
            "src.collectors.ucb_common.fetch_soup",
            lambda url, **_kw: BeautifulSoup(profile if url.endswith("/people/ada") else listing,
                                      "html.parser"))
        monkeypatch.setattr(fg, "_wp_get_json", lambda url, **_kw: {"data": {"keywords": [
            "Oceanography, Biogeochemistry, Climate Change"]}} if "41654" in url else None)
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        dept = {"short": "ESYS", "scrape": {
            "url": "https://earthsystemscience.stanford.edu/faculty/faculty",
            "selectors": {"card": "li", "name": ".t", "link": ".t"},
            "profile_enrich": {"cap_keywords": True}}}
        people = fg._scrape_directory(dept)
        kws = fg._clean_keywords(people[0])
        assert {"Oceanography", "Biogeochemistry", "Climate Change"} <= set(kws)

    def test_in_memoriam_name_is_dropped(self):
        """A name carrying a (birth-death) year range is an in-memoriam directory
        entry, not active faculty — drop it (GT CoC lists the late
        'Alberto Apostolico (1948-2015)' among its people)."""
        school = {**SCHOOL, "departments": [{
            "short": "CS", "name": "Computer Science", "majors": ["Computer Science"],
            "faculty": [fg.faculty("Ada Lovelace", keywords=["computing"]),
                        fg.faculty("Alberto Apostolico (1948-2015)", keywords=["algorithms"])],
        }]}
        names = {r["pi_name"] for r in fg.fetch_and_normalize(school, deep=False)}
        assert "Ada Lovelace" in names
        assert not any("Apostolico" in n for n in names)

    def test_clean_keywords_strips_oxford_comma_connective(self):
        """An Oxford-comma tail ("..., and Robotics") splits into a clause led by
        'and' — the connective must be stripped so the keyword clears the DQ junk
        filter (regression: UW ECE 'and Wireless power transfer')."""
        person = {"research_areas": "Machine learning, computer vision, and Robotics"}
        kws = fg._clean_keywords(person)
        assert "Robotics" in kws
        assert not any(k.lower().startswith("and ") for k in kws)
        for k in kws:
            assert not _is_junk_keyword(k), k

    def test_unc_enriches_only_the_subdomains_that_publish_research(self):
        """UNC's school-wide profile follow stays deferred (ITS bans request
        bursts). The two professional schools on their own subdomains are the
        exception — and Hussman is deliberately NOT one of them: 0/10 sampled
        profiles there publish research under any label, so the fetches would
        buy nothing but risk the burst ban."""
        from src.collectors.schools.unc_faculty import SCHOOL
        enriched = {
            d["short"] for d in SCHOOL["departments"]
            if (d.get("scrape") or {}).get("profile_enrich")
        }
        assert enriched == {"EDUC", "KFBS"}, enriched

    def test_unc_research_label_is_not_the_bare_nav_word(self):
        """Every UNC page carries a site-wide "Research" nav item. A bare
        `^research\\b` label matches it on every profile and tags the whole
        school with the menu block that follows."""
        import re

        from src.collectors.schools.unc_faculty import _RESEARCH_LABEL
        label = re.compile(_RESEARCH_LABEL, re.I)
        assert not label.match("Research")
        assert label.match("Research Interests")
        assert label.match("Areas of Expertise")
    def test_clean_keywords_drops_in_particular_fragment(self):
        """Comma-splitting a "Research Interests" sentence strands the qualifier
        clause "in particular" as its own term — the same family the leadin gate
        already drops (regression: NJIT Data Science "Spatial statistics, in
        particular, the analysis of spatial point patterns")."""
        person = {"research_areas":
                  "Spatial statistics, in particular, the analysis of spatial "
                  "point patterns; bootstrap"}
        kws = fg._clean_keywords(person)
        assert "Spatial statistics" in kws
        assert "bootstrap" in kws
        assert not any(k.lower().startswith("in particular") for k in kws)

    def test_clean_keywords_strips_bullet_marker(self):
        """A research block written as a bullet list flattens to text with the
        markers still attached ("- Synthesis, processing…") — the marker is edge
        punctuation (regression: NJIT Chemical Engineering)."""
        person = {"research_areas":
                  "- Synthesis, processing and characterization of "
                  "cell-instructive biomaterials - Hydrogels"}
        kws = fg._clean_keywords(person)
        assert "Synthesis" in kws
        assert not any(k.startswith(("-", "\u2013", "\u2014", "*", "\u2022")) for k in kws)

    def test_njit_reads_research_from_the_profile_it_already_fetches(self):
        """NJIT's listing carries no research; its profile does, under a
        "Research Interests" label. The email pass already fetches every
        profile, so the label pass must ride that same fetch — and must name
        the label in full: a bare "Research" matches the site-wide nav item on
        every profile page."""
        from src.collectors.schools.njit_faculty import SCHOOL
        enrich = {
            e["scrape"]["profile_enrich"]
            .get("research_label_re")
            for e in SCHOOL["departments"]
        }
        assert enrich == {r"^research\s+interests?\b"}, enrich

    def test_clean_keywords_trims_edge_punct_and_drops_unbalanced_parens(self):
        """Comma-splitting a parenthetical research blob leaves a dangling
        "(species interactions" and a trailing period ("Genomics.") — trim the
        edge punctuation and drop the unbalanced-paren fragment (GT Biology)."""
        person = {"research_areas": "Speciation, secondary contact (species interactions, Genomics."}
        kws = fg._clean_keywords(person)
        assert "Speciation" in kws
        assert "Genomics" in kws  # trailing period trimmed
        assert "secondary contact (species interactions" not in kws
        assert not any("(" in k and ")" not in k for k in kws)  # no dangling open paren

    def test_clean_keywords_strips_research_label_prefix(self):
        """A directory that prefixes its research block with a section label
        ("Research Interests: semantics, syntax") leaves the label stuck to the
        first term after the comma split — it must be dropped so the term clears
        the DQ junk filter (regression: UCLA Linguistics 'dd.interest')."""
        person = {"research_areas": "Research Interests: semantics, syntax, phonology"}
        kws = fg._clean_keywords(person)
        assert "semantics" in kws
        assert not any(k.lower().startswith("research interest") for k in kws)
        for k in kws:
            assert not _is_junk_keyword(k), k
        # other common labels
        assert "machine learning" in fg._clean_keywords(
            {"research_areas": "Areas of Expertise: machine learning, robotics"}
        )
        # clemson.edu/business/about/profiles/AKTURK opens its list "Topics:"
        assert "Business Analytics" in fg._clean_keywords(
            {"research_areas": "Topics: Business Analytics, Retail Operations"}
        )

    def test_a_link_telling_you_where_to_click_is_not_a_research_area(self):
        """case.edu/artsci/cognitivescience/about/faculty-and-staff/fey-parrill.

        Her research paragraph is written as links, so the label path's <a>
        taxonomy read "Click here to find recent papers" and "clicking here" as
        her two research areas — and every other gate passed them: multi-word,
        not a venue, not a prose lead-in.
        """
        assert fg._clean_keywords({"keywords": [
            "Click here to find recent papers", "clicking here"]}) == []

    def test_the_click_here_filter_leaves_real_areas_alone(self):
        kept = ["Here and Now in Phenomenology", "Hereditary disease genetics",
                "Learn-to-rank models", "Visitation ecology",
                "Reading comprehension"]
        assert fg._clean_keywords({"keywords": kept}) == kept

    def test_clean_keywords_drops_prose_and_gate_junk(self):
        """A free-text interests field (some directories store a bio there) must
        not ship sentence fragments or anything the DQ junk gate would reject —
        the derived keywords honour the same junk definition the gate enforces."""
        person = {"research_areas": (
            "Phonology, My research interests include the politics of memory, "
            "African American literature (1945-present), working memory")}
        kws = fg._clean_keywords(person)
        assert "Phonology" in kws            # a real short topic survives
        from src.collectors.uiuc_faculty import _is_junk_keyword
        for k in kws:
            assert not _is_junk_keyword(k), k
        # the prose clause / date-tagged / gerund-flagged fragments are gone
        assert not any("research interests include" in k.lower() for k in kws)
        assert not any("1945" in k for k in kws)


class TestRejectedCertificateHost:
    """Listings and profile pages on a host whose certificate fails
    verification cost one request for the run, not one per page (udel's 35
    department listings on 2026-10-08, three attempts each)."""

    @pytest.fixture(autouse=True)
    def _clean_circuit(self):
        from src.collectors import ucb_common
        ucb_common.reset_certificate_circuit()
        yield
        ucb_common.reset_certificate_circuit()

    @staticmethod
    def _install(monkeypatch, host, calls):
        from src.collectors import ucb_common
        from tests.test_ucb_common import rejected_certificate

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.verify = True

            def get(self, url, timeout=None):
                calls.append(url)
                assert url.split("/")[2] == host
                raise rejected_certificate(url)

        monkeypatch.setattr(ucb_common.requests, "Session", FakeSession)
        monkeypatch.setattr(ucb_common.time, "sleep", lambda s: None)

    def test_departments_on_a_rejected_host_cost_one_request(self, monkeypatch):
        from src.collectors import ucb_common
        calls: list[str] = []
        self._install(monkeypatch, "www.udel.edu", calls)
        depts = [{"short": f"D{i}", "scrape": {"url": f"https://www.udel.edu/d{i}/our-people/",
                                               "selectors": {"card": "div.card"}}} for i in range(3)]

        assert [fg._scrape_directory(dept) for dept in depts] == [[], [], []]

        assert calls == [depts[0]["scrape"]["url"]]
        assert ucb_common.rejected_certificate_report() == {"hosts": {"www.udel.edu": 2}, "skipped": 2}

    def test_a_skipped_profile_records_the_failure_a_failed_fetch_records(self, monkeypatch):
        """Condition-capture evidence counts failed profile checks, so a
        skipped page must not read as never attempted."""
        calls: list[str] = []
        self._install(monkeypatch, "people.udel.edu", calls)
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        people = [{"name": "Ada Lovelace", "url": "https://people.udel.edu/ada"},
                  {"name": "Alan Turing", "url": "https://people.udel.edu/alan"}]

        enriched = fg._apply_profile_enrich(people, {"research_selector": ".research"})

        assert calls == ["https://people.udel.edu/ada"]
        captures = [person["_contact_instruction_capture"] for person in enriched]
        assert [(c["status"], c["reason"], c["record_source_url"]) for c in captures] == [
            ("failed", "fetch_failed", "https://people.udel.edu/ada"),
            ("failed", "fetch_failed", "https://people.udel.edu/alan"),
        ]
        assert all("_verification_scope" not in person for person in enriched)


class TestResearchBlockText:
    """A block of topics keeps its lines apart: run together, "Ecology Disease
    Ecology Conservation" names nothing. Prose stays prose."""

    PROSE = "The water that moves through old wells carries microbes from soil to town."

    @pytest.mark.parametrize("html,text", [
        ("<ul><li>Ecology</li><li> Disease\n Ecology. </li></ul>", "Ecology; Disease Ecology."),
        ("Ecology<br>Disease ecology<br/>Conservation", "Ecology; Disease ecology; Conservation"),
        ("<p>• Ecology</p><p>• Conservation</p>", "Ecology; Conservation"),
        ("<p><span>•</span> Ecology</p><p><span>•</span> Wells</p>", "Ecology; Wells"),
        (f"<p>• {PROSE}<br>• {PROSE}</p>", f"{PROSE.rstrip('.')}; {PROSE}"),
        ("<p>Ecology of <em>Vibrio</em> species</p><p>Wells</p>", "Ecology of Vibrio species; Wells"),
        (f"<p>{PROSE}</p><p>{PROSE}</p>", f"{PROSE} {PROSE}"),
        (f"<p>{PROSE}</p><ul><li>Ecology</li><li>Wells</li></ul>", f"{PROSE.rstrip('.')}; Ecology; Wells"),
        (f"<ul><li><p>{PROSE}</p></li><li><p>{PROSE}</p></li></ul>", f"{PROSE.rstrip('.')}; {PROSE}"),
        ("<p>Topics:</p><ul><li>Ecology</li><li>Wells</li></ul>", "Topics: Ecology; Wells"),
        ("<table><tr><td>Ecology</td><td>Wells</td></tr></table>", "Ecology; Wells"),
        ("<dl><dd>Ecology</dd><dd>Wells</dd></dl>", "Ecology; Wells"),
        ("<p>Ecology, wells</p>", "Ecology, wells"),
        ("<!-- note --><p> </p>", ""),
        # A heading names what follows it; one after another they are a list.
        ("<h3>Current projects</h3><ul><li>Ecology</li><li>Wells</li></ul>", "Current projects: Ecology; Wells"),
        (f"<h4>Wells</h4><p>{PROSE}</p><h4>Towns</h4><p>{PROSE}</p>", f"Wells: {PROSE} Towns: {PROSE}"),
        ("<h4>Ecology</h4><h4>Wells</h4>", "Ecology; Wells"),
        ("<h2>Soil</h2><p>Ecology</p><h5>Water</h5><p>Wells</p><h6>Towns</h6><p>Roads</p>",
         "Soil: Ecology; Water: Wells; Towns: Roads"),
        # A sentence that runs over several short lines.
        ("Ecology<br>I study the history<br>of the early modern<br>Atlantic world.<br>Wells",
         "Ecology; I study the history of the early modern Atlantic world; Wells"),
        ("The history<br>of wells", "The history of wells"),
        ("Electrophysiology<br>in vivo imaging<br>Optogenetics", "Electrophysiology; in vivo imaging; Optogenetics"),
        ("My research interests are:<br>Ecology<br>Wells", "My research interests are: Ecology; Wells"),
        ("<h3>My research interests</h3><p>Ecology</p><p>Wells</p>", "My research interests: Ecology; Wells"),
    ])
    def test_lines_and_bullets_are_kept_apart(self, html, text):
        from bs4 import BeautifulSoup
        assert fg._block_text(BeautifulSoup(f"<div>{html}</div>", "html.parser").div) == text

    @staticmethod
    def _enriched(monkeypatch, html):
        from bs4 import BeautifulSoup

        from src.collectors import ucb_common
        page = BeautifulSoup(f"<h1>Avery Sample</h1><div id='r'>{html}</div>", "html.parser")
        monkeypatch.setattr(ucb_common, "fetch_soup", lambda *_args, **_kwargs: page)
        _title, text, items, _mail, _read = fg._enrich_profile(
            "https://example.edu/avery", {"research_selector": "#r"}, expected_name="Avery Sample")
        return {"keywords": items, "research_areas": text}

    @pytest.mark.parametrize("html,topics", [
        ("<h3>Areas of Interest</h3><ul><li>Distributed computing</li><li>Wells</li></ul>", ["Distributed computing", "Wells"]),
        ("<p>Research Fields</p><p>Courts, Elections, Parties, Public opinion, Political behavior, Legislatures</p>",
         ["Courts", "Elections", "Parties", "Public opinion", "Political behavior", "Legislatures"]),
        ("<p>Interests</p><p>Courts</p><p>Elections</p>", ["Courts", "Elections"]),
        ("<p>Areas of Expertise</p><p>Courts</p><p>Elections</p>", ["Courts", "Elections"]),
        ("<p>Fields of Interest</p><p>Courts</p><p>Elections</p>", ["Courts", "Elections"]),
        ("<h3>Research Projects</h3><ul><li>Courts</li><li>Elections</li></ul>", ["Courts", "Elections"]),
        ("Courts • \u200b\u200b\u200b • Elections", ["Courts", "Elections"]),
    ])
    def test_the_heading_of_the_block_is_no_topic(self, monkeypatch, html, topics):
        person = self._enriched(monkeypatch, html)
        assert person["research_areas"].startswith((topics[0], "Research Projects:"))
        assert fg._clean_keywords(person) == topics

    @pytest.mark.parametrize("text", [
        "Areas of interest include courts, elections, and parties.",
        "Research fieldwork in river towns, courts, elections",
    ])
    def test_a_sentence_that_begins_like_a_heading_keeps_its_first_words(self, monkeypatch, text):
        assert self._enriched(monkeypatch, f"<p>{text}</p>")["research_areas"] == text

    @pytest.mark.parametrize("html", [
        "Wells.<br>Dr. Sample is not accepting<br>new undergraduate students",
        "<p>Wells</p><p>Not accepting new</p><p>undergraduate students this year</p>",
        "<p>Wells</p><h4>Not accepting</h4><p>undergraduate students</p>",
        "<h3>Research</h3><p>Wells</p><h3>Teaching</h3><p>Statistics</p>"
        "<h3>Prospective students</h3><p>I am not accepting undergraduate students.</p>",
        "<h3>Teaching</h3><p>Statistics. I am not taking undergraduate students in my lab.</p><h3>Research</h3><p>Wells</p>",
    ])
    def test_that_undergraduates_are_not_taken_is_read_however_it_is_laid_out(self, monkeypatch, html):
        from src.evidence import faculty_availability_status
        person = {"name": "Avery Sample", "url": "https://example.edu/avery", **self._enriched(monkeypatch, html)}
        row = fg._normalize(SCHOOL, SCHOOL["departments"][0], person)
        assert faculty_availability_status(row) == "not_accepting_undergraduates"

    @pytest.mark.parametrize("text", [
        "Research: Courts; Elections; Teaching: American government, statistics",
        "Teaching: American government, statistics; Research: Courts; Elections",
    ])
    def test_of_a_research_and_teaching_block_only_the_research_is_read(self, text):
        person = {"name": "Avery Sample", "url": "https://example.edu/avery", "research_areas": text}
        row = fg._normalize(SCHOOL, SCHOOL["departments"][0], person)
        assert (row["metadata"]["research_areas_raw"], row["keywords"]) == ("Courts; Elections", ["Courts", "Elections"])

    @pytest.mark.parametrize("text", [
        "The teaching of history; research methods",
        "Language teaching: theory and practice; second language acquisition",
    ])
    def test_teaching_as_a_subject_stays(self, text):
        assert fg._research_text({"research_areas": text}) == text
        assert fg._research_text({"research_areas": f"Research: {text}"}) == text


class TestCuratedKeywordHygiene:
    """Curated/taxonomy keyword lists get the same hygiene the derived branch
    already applies (regression: the 6 multi-school configs shipped trailing
    periods, prose fragments, and duplicate keywords verbatim)."""

    def test_curated_strips_edge_punct_and_dedupes(self):
        person = {"keywords": ["Genetics.", "genetics", " Genomics ", "Evolution"]}
        kws = fg._clean_keywords(person)
        assert kws == ["Genetics", "Genomics", "Evolution"]  # period + dup dropped

    def test_curated_drops_prose_fragment_lead(self):
        person = {"keywords": ["with emphasis on control", "robotics",
                               "my research explores memory"]}
        kws = fg._clean_keywords(person)
        assert kws == ["robotics"]

    def test_curated_keeps_determiner_led_humanities_area(self):
        """The narrow prose-lead filter must NOT nuke legitimate determiner-led
        research areas ("the Enlightenment", "in situ microscopy")."""
        person = {"keywords": ["the Enlightenment", "in situ microscopy", "the Cold War"]}
        assert fg._clean_keywords(person) == ["the Enlightenment", "in situ microscopy", "the Cold War"]

    def test_curated_folds_internal_comma(self):
        person = {"keywords": ["Plants, Soil and Algae"]}
        assert fg._clean_keywords(person) == ["Plants / Soil and Algae"]

    def test_curated_splits_semicolon_chip(self):
        """A semicolon inside one taxonomy chip always delimits separate areas
        (regression: USC Thornton shipped 'Classical Guitar; Composition')."""
        person = {"keywords": ["Classical Guitar; Composition", "jazz"]}
        assert fg._clean_keywords(person) == ["Classical Guitar", "Composition", "jazz"]

    def test_curated_drops_academic_unit_name(self):
        """An academic-unit name is never a research area (regression: USC
        Annenberg profiles fill the expertise field with the school name)."""
        person = {"keywords": [
            "USC Annenberg School for Communication and Journalism",
            "Department of Chemistry", "media studies"]}
        assert fg._clean_keywords(person) == ["media studies"]

    @pytest.mark.parametrize("heading", [
        "Publications", "Selected Publications:", "SELECT PUBLICATIONS", "Recent publications",
        "Full Publication List", "Complete list of publications", "Articles", "Book chapters",
        "Edited Books", "Books and selected articles:", "Books Edited or Co-Edited", "Monographs",
        "Preprints",
    ])
    def test_curated_drops_publication_heading(self, heading):
        """A profile's publication-list heading is where its papers start, not
        a research area: stored as a keyword, the template email said "your
        work on Selected Publications" (M163 follow-up)."""
        assert fg._clean_keywords({"keywords": [heading, "neural interfaces"]}) == ["neural interfaces"]

    def test_curated_keeps_topics_that_hold_a_heading_word(self):
        kws = ["book history", "Patents", "publication design", "Articles of Confederation",
               "preprints and peer review"]
        assert fg._clean_keywords({"keywords": kws}) == kws


class TestEmailObfuscationDecoding:
    """UMass-style obfuscation: rot13 ``data-mail-to`` on teaser profiles,
    spamspan "[at]/[dot]" text on person-theme profiles, and hand-quoted
    '"at"' text (Rochester CS) — all decode to the published address."""

    def test_clean_email_normalizes_written_out_at_dot(self):
        assert fg._clean_email("anderson [at] ecs [dot] umass [dot] edu") == "anderson@ecs.umass.edu"
        assert fg._clean_email('lane "at" cs.rochester.edu') == "lane@cs.rochester.edu"
        assert fg._clean_email("plain@umass.edu") == "plain@umass.edu"

    def test_clean_email_hyphen_wrapped_at(self):
        # "-at-" / " -at- " obfuscation (umich, utexas directories)
        assert fg._clean_email("aclassen-at-umich.edu") == "aclassen@umich.edu"
        assert fg._clean_email("eckirk -at- austin.utexas.edu") == "eckirk@austin.utexas.edu"
        # a real hyphenated local part containing "at" must NOT be split
        assert fg._clean_email("jane.at-large@stanford.edu") == "jane.at-large@stanford.edu"

    def test_clean_email_repairs_clipped_edu_tld(self):
        assert fg._clean_email("premg@arizona.ed") == "premg@arizona.edu"
        assert fg._clean_email("jnisbet@uci.ed") == "jnisbet@uci.edu"
        # a well-formed .edu is untouched
        assert fg._clean_email("x@duke.edu") == "x@duke.edu"

    def test_clean_email_rejects_domainless_and_junk(self):
        assert fg._clean_email("mtcraig@umich") is None  # no TLD
        assert fg._clean_email("n/a") is None
        assert fg._clean_email("(301) 405-5935") is None

    def test_is_person_name_rejects_error_pages(self):
        from src.collectors.ucb_common import _is_person_name
        assert not _is_person_name("403 - Page Not Available")
        assert not _is_person_name("404 Not Found")
        assert not _is_person_name("500 Internal Server Error")
        assert not _is_person_name("n/a")
        # real names that merely contain "null"/one-word must still pass
        assert _is_person_name("Susan Cohen Pannullo")
        assert _is_person_name("Haroon Burhanullah")

    def test_an_office_on_the_roster_is_read_as_no_person_and_costs_the_unit_nothing(self, monkeypatch):
        """Washington's College of Education lists five offices among its
        people. Counted as a card the parser failed to read, each would keep
        the unit from ever retiring anyone."""
        from bs4 import BeautifulSoup
        cards = ["Dean's Office", "Jane Roe", "CLA Directory", "No Results for this filter set"]
        html = "".join(f'<li class="p"><a href="/p/{i}">{name}</a></li>' for i, name in enumerate(cards))
        ledger = fg._new_coverage()
        monkeypatch.setattr(fg, "_ACTIVE_COVERAGE", ledger)
        people = fg._parse_cards(BeautifulSoup(html, "html.parser"),
                                 {"card": "li.p", "name": "a", "link": "a"}, "https://example.edu/people")
        assert [person["name"] for person in people] == ["Jane Roe"]
        assert (ledger["raw_roster_rows"], ledger["classified_nonfaculty_rows"],
                ledger["parsed_faculty_rows"], ledger["unparsed_rows"]) == (4, 3, 1, 0)

    def test_a_heading_read_in_place_of_a_person_is_no_person_and_counts_as_a_card_not_read(self, monkeypatch):
        """An office's card is known for what it is. A heading may stand in a
        person's own card, so the unit must not go on as if nobody was missed."""
        from bs4 import BeautifulSoup
        html = "".join(f'<li class="p"><a href="/p/{i}">{name}</a></li>'
                       for i, name in enumerate(["Jane Roe", "Example load interactions:"]))
        ledger = fg._new_coverage()
        monkeypatch.setattr(fg, "_ACTIVE_COVERAGE", ledger)
        people = fg._parse_cards(BeautifulSoup(html, "html.parser"),
                                 {"card": "li.p", "name": "a", "link": "a"}, "https://example.edu/people")
        assert [person["name"] for person in people] == ["Jane Roe"]
        assert (ledger["raw_roster_rows"], ledger["classified_nonfaculty_rows"],
                ledger["parsed_faculty_rows"], ledger["unparsed_rows"]) == (2, 0, 1, 1)

    def test_virginia_techs_biomaterials_head_is_read_from_his_own_heading(self):
        """His card states his name in an h3 and his research topics in bold
        paragraphs, where the other cards state the name."""
        from bs4 import BeautifulSoup

        from src.collectors.schools import vt_faculty
        [dept] = [d for d in vt_faculty.SCHOOL["departments"] if d["short"] == "SBIO"]
        html = """<h2>Department Head</h2>
            <div class="vt-col"><h3><strong><a href="/people/pat-doe.html">Pat Doe</a></strong><br/><em>Head</em></h3>
              <p>Research interests:</p><p><strong>Example load interactions:</strong> Loads.</p></div>
            <div class="vt-col"><p><strong><a href="/people/jane-roe.html">Jane Roe</a></strong></p>
              <p><strong>Expertise:</strong> Wood.</p></div>"""
        people = fg._parse_cards(BeautifulSoup(html, "html.parser"), dept["scrape"]["selectors"],
                                 "https://example.edu/people.html",
                                 section_filter=dept["scrape"]["section_filter"])
        assert [(person["name"], person["url"]) for person in people] == [
            ("Pat Doe", "https://example.edu/people/pat-doe.html"),
            ("Jane Roe", "https://example.edu/people/jane-roe.html")]

    def test_a_page_label_makes_no_row_whatever_path_read_it(self):
        dept = {"short": "X", "name": "Department of Example", "majors": ["Example"],
                "directory_url": "https://example.edu/people"}
        school = {"school_slug": "testu", "source": "testu_faculty", "organization": "Test University",
                  "location": "Testville", "id_prefix": "tu", "audience": "unknown", "work_auth_notes": ""}
        made = {name: fg._normalize(school, dept, fg.faculty(name, url="https://example.edu/people/jane-roe"))
                for name in ("Proxy Error", "Fiscal Office", "Error establishing a database connection",
                             "Example load interactions:", "Jane Roe")}
        assert made.pop("Jane Roe")["pi_name"] == "Jane Roe"
        assert [name for name, row in made.items() if row is not None] == []

    def test_decode_rot13_data_mail_to(self):
        from bs4 import BeautifulSoup
        el = BeautifulSoup(
            '<a data-mail-to="nyunevev/ng/purz/qbg/hznff/qbg/rqh">Email</a>',
            "html.parser").a
        assert fg._decode_rot13email(el) == "alhariri@chem.umass.edu"
        assert fg._email_from_el(el) == "alhariri@chem.umass.edu"

    def test_rot13_ignores_plain_anchor(self):
        from bs4 import BeautifulSoup
        el = BeautifulSoup('<a href="mailto:x@y.edu">x</a>', "html.parser").a
        assert fg._decode_rot13email(el) is None
        assert fg._email_from_el(el) == "x@y.edu"

    def test_template_placeholder_addresses_are_rejected(self):
        # UKy Math publishes the literal "firstname.lastname[AT]uky.edu"; the
        # [AT] de-obfuscation turns that stub into an address-shaped string that
        # belongs to nobody. Shipping it is a guaranteed bounce that reads as a
        # fabricated contact. (Yale had the same stub already in the corpus.)
        assert fg._clean_email("firstname.lastname[AT]uky.edu") is None
        assert fg._clean_email("firstname.lastname@yale.edu") is None
        assert fg._clean_email("noreply@x.edu") is None

    def test_placeholder_rule_does_not_eat_real_surnames(self):
        # The rule anchors on the whole local part, so real people whose names
        # merely start with those letters are untouched.
        assert fg._clean_email("nameera.patel@x.edu") == "nameera.patel@x.edu"
        assert fg._clean_email("testa.rossi@x.edu") == "testa.rossi@x.edu"
        assert fg._clean_email("emailia.smith@x.edu") == "emailia.smith@x.edu"

    def test_stale_mailto_href_loses_to_displayed_address(self):
        # UTD MSE/CS ship rows whose mailto: was copy-pasted from the row above,
        # so the link points at a DIFFERENT professor than the address it
        # displays. Taking the href handed students the wrong person's address
        # and, because merge dedupes on email, deleted the person the stale href
        # named (I-Ling Yen). The rendered text wins when the two disagree.
        from bs4 import BeautifulSoup
        el = BeautifulSoup(
            '<a href="mailto:orlando.auciello@utdallas.edu">'
            'kevin.brenner@utdallas.edu</a>', "html.parser").a
        assert fg._email_from_el(el) == "kevin.brenner@utdallas.edu"

    def test_href_still_wins_over_non_address_link_text(self):
        # The carve-out is narrow: only when BOTH are addresses. A normal
        # "Email Me" label must not shadow the real mailto.
        from bs4 import BeautifulSoup
        el = BeautifulSoup('<a href="mailto:real@x.edu">Email Me</a>', "html.parser").a
        assert fg._email_from_el(el) == "real@x.edu"

    def test_decode_reversed_data_user_domain(self):
        # UGA College of Education (people.coe.uga.edu) cloak: both attribute
        # strings are simply reversed and joined client-side.
        from bs4 import BeautifulSoup
        el = BeautifulSoup(
            '<span class="cloaked-e-mail" data-user="maharba.anna"'
            ' data-domain="ude.agu">E-mail</span>', "html.parser").span
        assert fg._decode_reversed_email(el) == "anna.abraham@uga.edu"
        assert fg._email_from_el(el) == "anna.abraham@uga.edu"
        # ...also when the attrs sit on a descendant of the selected element.
        wrap = BeautifulSoup(
            '<p><span data-user="eod.nhoj" data-domain="ude.agu">E-mail</span></p>',
            "html.parser").p
        assert fg._decode_reversed_email(wrap) == "john.doe@uga.edu"

    def test_reversed_ignores_plain_anchor(self):
        from bs4 import BeautifulSoup
        el = BeautifulSoup('<a href="mailto:x@y.edu">x</a>', "html.parser").a
        assert fg._decode_reversed_email(el) is None


class TestCorpusFacultyHygiene:
    def test_clean_corpus_rebuilds_title_parenthetical(self):
        rec = {
            "source_type": "faculty_research",
            "title": "Research with Prof. Ada Lovelace — CS (genetics, genetics, foo.)",
            "keywords": ["genetics", "genetics", "foo."],
        }
        fg.clean_corpus_faculty_keywords([rec])
        assert rec["keywords"] == ["genetics", "foo"]
        assert rec["title"] == "Research with Prof. Ada Lovelace — CS (genetics, foo)"

    def test_clean_corpus_leaves_parenless_title_alone(self):
        rec = {
            "source_type": "faculty_research",
            "title": "Research with Prof. Ada Lovelace — HIST",
            "keywords": ["architecture, design, and social history"],
        }
        fg.clean_corpus_faculty_keywords([rec])
        assert rec["keywords"] == ["architecture / design / and social history"]
        assert rec["title"] == "Research with Prof. Ada Lovelace — HIST"

    def test_clean_corpus_strips_bare_nav_keyword(self):
        """A bare nav word ("Research", "News") entering via the monthly
        profile-enrichment pass (not the collector's own _clean_keywords) must
        be stripped by the corpus-wide hygiene — else it fails the DQ gate's
        no-bare-nav-keyword invariant (2026-07-13: a Gies faculty carried a bare
        "research"). Multi-word phrases containing the word are kept."""
        rec = {
            "source_type": "faculty_research",
            "title": "Research with Prof. Grace Hopper — BUS",
            "keywords": ["Research", "supply chain", "News", "health services research"],
        }
        fg.clean_corpus_faculty_keywords([rec])
        assert rec["keywords"] == ["supply chain", "health services research"]

    def test_clean_corpus_drops_publication_heading_keyword(self):
        """A stored row keeps a publication heading until the corpus-wide
        hygiene of its next refresh drops it, title parenthetical included."""
        rec = {
            "source_type": "faculty_research",
            "title": "Prof. Test Person — ECE (neural interfaces, Selected Publications, device modeling)",
            "keywords": ["neural interfaces", "Selected Publications", "device modeling", "biophysics"],
        }
        fg.clean_corpus_faculty_keywords([rec])
        assert rec["keywords"] == ["neural interfaces", "device modeling", "biophysics"]
        assert rec["title"] == "Prof. Test Person — ECE (neural interfaces, device modeling, biophysics)"


def _fac_rec(id_, *, school, pi_name, dept, email=None, url="", keywords=None,
             source=None, is_active=True):
    return {
        "id": id_,
        "source": source or f"{school}_faculty",
        "source_type": "faculty_research",
        "school": school,
        "pi_name": pi_name,
        "department": dept,
        "contact_email": email,
        "url": url,
        "title": f"Research with Prof. {pi_name} — X",
        "keywords": keywords or [],
        "metadata": {"is_active": is_active},
    }


class TestCollapseSamePersonFaculty:
    def test_same_email_same_person_collapses_keeping_richer(self):
        a = _fac_rec("a", school="utexas", pi_name="J. Eric Bickel", dept="ME",
                     email="bickel@utexas.edu", url="https://me/bickel", keywords=["decision analysis"])
        b = _fac_rec("b", school="utexas", pi_name="Eric Bickel", dept="PGE",
                     email="bickel@utexas.edu", url="", keywords=["a", "b", "c", "d"])
        res = fg.collapse_same_person_faculty([a, b])
        kept_ids = {o["id"] for o in res["kept"]}
        assert kept_ids == {"b"}  # b is keyword-richer
        assert res["removed_by_school"] == {"utexas": 1}
        # loser's profile URL is merged onto the survivor (b had none)
        assert next(o for o in res["kept"] if o["id"] == "b")["url"] == "https://me/bickel"

    def test_same_email_different_people_nulls_shared_inbox(self):
        a = _fac_rec("a", school="uiuc", pi_name="Lauren Anaya", dept="Law",
                     email="jhadler@illinois.edu")
        b = _fac_rec("b", school="uiuc", pi_name="Stephen Rushin", dept="Law",
                     email="jhadler@illinois.edu")
        res = fg.collapse_same_person_faculty([a, b])
        assert {o["id"] for o in res["kept"]} == {"a", "b"}  # both kept
        assert a["contact_email"] is None and b["contact_email"] is None
        assert res["nulled_by_school"] == {"uiuc": 2}

    def test_same_email_one_person_spelled_with_and_without_accents_collapses(self):
        """One department writes the name with its accents and another without:
        the same address on both rows is the person's own, not a shared inbox,
        so it must not be taken from both (no plain-letter word of two letters
        or more is common to "Renée Dubé" and "Renee Dube")."""
        a = _fac_rec("a", school="sbu", pi_name="Renée Dubé", dept="Biomedical Engineering",
                     email="renee.dube@example.edu")
        b = _fac_rec("b", school="sbu", pi_name="Renee Dube", dept="Ecology and Evolution",
                     email="renee.dube@example.edu", keywords=["population ecology"])
        res = fg.collapse_same_person_faculty([a, b], published_ids=frozenset({"a", "b"}))
        assert res["nulled_by_school"] == {}
        assert b["contact_email"] == "renee.dube@example.edu" and b["metadata"]["is_active"] is True
        assert a["metadata"]["is_active"] is False and a["metadata"]["duplicate_of"] == "b"

    def test_umbrella_collapse_keeps_peer_appointment(self):
        """A College of Computing umbrella listing collapses into the specific
        home school, but a genuine second appointment (City & Regional Planning)
        is left as its own record."""
        coc = _fac_rec("coc", school="gatech", pi_name="Clio Andris",
                       dept="College of Computing", keywords=["gis"])
        ic = _fac_rec("ic", school="gatech", pi_name="Clio Andris",
                      dept="School of Interactive Computing", keywords=["gis", "hci", "maps"])
        crp = _fac_rec("crp", school="gatech", pi_name="Clio Andris",
                       dept="School of City & Regional Planning", keywords=["planning"])
        res = fg.collapse_same_person_faculty([coc, ic, crp])
        assert {o["id"] for o in res["kept"]} == {"ic", "crp"}  # only umbrella dropped
        assert res["removed_by_school"] == {"gatech": 1}

    def test_credential_suffix_same_url_same_dept_collapses(self):
        """"Scott L. Delp, Ph.D." and "Scott L. Delp" on ONE profile URL in ONE
        department are a scrape artifact, not a joint appointment (2026-07
        audit: two such Stanford pairs survived every dedup pass)."""
        a = _fac_rec("a", school="stanford", pi_name="Scott L. Delp, Ph.D.",
                     dept="Department of Mechanical Engineering",
                     url="https://me.stanford.edu/delp", keywords=["biomechanics"])
        b = _fac_rec("b", school="stanford", pi_name="Scott L. Delp",
                     dept="Department of Mechanical Engineering",
                     url="https://me.stanford.edu/delp/",
                     keywords=["biomechanics", "neuromuscular simulation"])
        res = fg.collapse_same_person_faculty([a, b])
        assert {o["id"] for o in res["kept"]} == {"b"}
        assert res["removed_by_school"] == {"stanford": 1}

    def test_credential_suffix_across_depts_stays(self):
        """The same name variants on DIFFERENT departments AND DIFFERENT URLs
        (a genuine cross-appointment, one profile page per department) keep both
        records — only the shared-profile-URL case collapses."""
        a = _fac_rec("a", school="stanford", pi_name="Scott L. Delp, Ph.D.",
                     dept="Department of Mechanical Engineering",
                     url="https://me.stanford.edu/delp")
        b = _fac_rec("b", school="stanford", pi_name="Scott L. Delp",
                     dept="Department of Bioengineering",
                     url="https://bioe.stanford.edu/delp")
        res = fg.collapse_same_person_faculty([a, b])
        assert {o["id"] for o in res["kept"]} == {"a", "b"}

    def test_cross_dept_same_profile_url_collapses(self):
        """A cross-listed professor whose ONE profile URL is linked from several
        department directories (UCLA Luskin: Public Policy + Urban Planning +
        Social Welfare) is scraped once per directory, email-less. Same name +
        same profile URL ⟹ one person, so collapse regardless of department —
        exactly what the data-quality gate (no two faculty at one URL) requires.
        (2026-07-10: 5 such UCLA profs failed every UCLA-shard refresh.)"""
        recs = [
            _fac_rec("pp", school="ucla", pi_name="Michael Lens", dept="Public Policy",
                     url="https://luskin.ucla.edu/person/michael-lens", keywords=["housing"]),
            _fac_rec("up", school="ucla", pi_name="Michael Lens", dept="Urban Planning",
                     url="https://luskin.ucla.edu/person/michael-lens",
                     keywords=["housing", "urban inequality", "transportation"]),
            _fac_rec("sw", school="ucla", pi_name="Michael Lens", dept="Social Welfare",
                     url="https://luskin.ucla.edu/person/michael-lens/", keywords=["housing"]),
        ]
        res = fg.collapse_same_person_faculty(recs)
        assert {o["id"] for o in res["kept"]} == {"up"}  # richest record kept
        assert res["removed_by_school"] == {"ucla": 2}

    def test_same_url_collapses_when_emails_differ(self):
        """Same profile URL + same name but the two department rosters scraped
        DIFFERENT (or only one) emails. The email pass never groups them (keys
        differ) and the name pass skips them (it only considers email-less
        records) — so the pair slipped through and failed the data-quality gate
        (2026-07-14: Cornell's Kin Fai Mak, Physics + Applied & Engineering
        Physics, at one physics.cornell.edu profile URL). One URL + one name is
        one person regardless of email: collapse and keep the richer record."""
        a = _fac_rec("phys", school="cornell", pi_name="Kin Fai Mak", dept="Physics",
                     email="kfm61@cornell.edu",
                     url="https://physics.cornell.edu/kin-fai-mak",
                     keywords=["condensed matter", "2d materials"])
        b = _fac_rec("aep", school="cornell", pi_name="Kin Fai Mak",
                     dept="Applied & Engineering Physics", email=None,
                     url="https://physics.cornell.edu/kin-fai-mak/", keywords=["physics"])
        res = fg.collapse_same_person_faculty([a, b])
        assert {o["id"] for o in res["kept"]} == {"phys"}  # keyword-richer + has email
        assert res["removed_by_school"] == {"cornell": 1}
        # the survivor keeps its email; no duplicate remains at the shared URL
        assert next(o for o in res["kept"] if o["id"] == "phys")["contact_email"] == "kfm61@cornell.edu"

    def test_inactive_tombstone_duplicate_is_dropped(self):
        """A partial re-scrape can deactivate one department's listing while the
        same professor stays active under another. Collapse only dedupes active
        faculty, but the DQ gate counts inactive ones too, so the stale
        tombstone + live record collide on shared email (2026-07-12: UC Berkeley
        Tony Keaveny, ME tombstone vs live BioE, every Tuesday). Drop the
        tombstone; never touch the live record."""
        live = _fac_rec("bioe", school="ucb", pi_name="Tony Keaveny", dept="Bioengineering",
                        source="ucb_bioe_faculty", email="tonykeaveny@berkeley.edu",
                        url="https://bioeng.berkeley.edu/person/tony-keaveny", keywords=["biomechanics"])
        tomb = _fac_rec("me", school="ucb", pi_name="Tony M. Keaveny", dept="Mechanical Engineering",
                        source="ucb_me_faculty", email="tonykeaveny@berkeley.edu",
                        url="https://me.berkeley.edu/people/tony-keaveny", keywords=["orthopaedics"],
                        is_active=False)
        res = fg.collapse_same_person_faculty([live, tomb])
        assert {o["id"] for o in res["kept"]} == {"bioe"}  # live survives, tombstone dropped
        assert res["removed_by_school"] == {"ucb": 1}

    def test_inactive_tombstone_kept_when_no_active_duplicate(self):
        """An inactive tombstone with no live duplicate is a real deactivation
        record — left in place (the drop only removes tombstones a live record
        supersedes)."""
        tomb = _fac_rec("gone", school="ucb", pi_name="Departed Prof", dept="Physics",
                        source="ucb_phys_faculty", email="departed@berkeley.edu",
                        url="https://physics.berkeley.edu/departed", is_active=False)
        res = fg.collapse_same_person_faculty([tomb])
        assert {o["id"] for o in res["kept"]} == {"gone"}
        assert res["removed_by_school"] == {}

    def test_syndicated_same_slug_profile_collapses(self):
        """A professor cross-listed on two department sites serving the SAME
        profile slug with the same (or stub-subset) keywords is one syndicated
        profile, not a joint appointment (2026-07 dogfood: Caltech Abu-Mostafa
        appeared twice in Eric's top-100; 15% of Caltech faculty duplicated)."""
        cms = _fac_rec("cms", school="caltech", pi_name="Yaser S. Abu-Mostafa",
                       dept="Computing + Mathematical Sciences",
                       url="https://www.cms.caltech.edu/people/yaser",
                       keywords=["machine learning", "artificial intelligence"])
        ee = _fac_rec("ee", school="caltech", pi_name="Yaser S. Abu-Mostafa",
                      dept="Electrical Engineering",
                      url="https://www.ee.caltech.edu/people/yaser",
                      keywords=["machine learning", "artificial intelligence", "neural networks"])
        res = fg.collapse_same_person_faculty([cms, ee])
        assert {o["id"] for o in res["kept"]} == {"ee"}  # keyword-richer
        assert res["removed_by_school"] == {"caltech": 1}

    def test_syndicated_slug_merges_across_email_states_and_keeps_address(self):
        """The syndication pass must work across email states: one department's
        scrape captured the mailto, the other didn't — the email-keyed passes
        all miss that pair, the richer email-less twin outranks the contactable
        one, and the user sees the person twice (35 such groups measured
        2026-07-16). The merge keeps the richer record and propagates the
        loser's address onto it."""
        rich = _fac_rec("rich", school="gatech", pi_name="Divya Mahajan",
                        dept="School of Computer Science",
                        url="https://scs.gatech.edu/people/divya-mahajan",
                        keywords=["computer architecture", "ML systems", "accelerators"])
        stub = _fac_rec("stub", school="gatech", pi_name="Divya Mahajan",
                        dept="School of ECE", email="divya.mahajan@gatech.edu",
                        url="https://ece.gatech.edu/people/divya-mahajan",
                        keywords=["computer architecture", "ML systems"])
        res = fg.collapse_same_person_faculty([rich, stub])
        kept = res["kept"]
        assert [o["id"] for o in kept] == ["rich"]
        assert kept[0]["contact_email"] == "divya.mahajan@gatech.edu"

    def test_syndicated_slug_merges_keywordless_stub_into_rich_record(self):
        """A keyword-less directory stub sharing the rich record's slug has no
        department-specific content to preserve — it merges (GT CS listed a
        keyword-less Divya Mahajan stub next to her rich contactable ECE
        record). Both-empty pairs still stay (no evidence either way)."""
        rich = _fac_rec("rich", school="gatech", pi_name="Divya Mahajan",
                        dept="ECE", email="divya.mahajan@gatech.edu",
                        url="https://ece.gatech.edu/directory/divya-mahajan",
                        keywords=["computer architecture"])
        stub = _fac_rec("stub", school="gatech", pi_name="Divya Mahajan",
                        dept="College of Computing",
                        url="https://www.cc.gatech.edu/people/divya-mahajan")
        res = fg.collapse_same_person_faculty([rich, stub])
        assert [o["id"] for o in res["kept"]] == ["rich"]

    def test_same_slug_but_department_specific_keywords_stays(self):
        """Same slug across dept sites but genuinely different research blurbs
        (neither keyword set contains the other) = per-department curated
        profiles — both records stay."""
        a = _fac_rec("a", school="cornell", pi_name="Jo Roe", dept="Physics",
                     url="https://physics.cornell.edu/jo-roe",
                     keywords=["quantum optics", "photonics"])
        b = _fac_rec("b", school="cornell", pi_name="Jo Roe", dept="Applied Physics",
                     url="https://aep.cornell.edu/jo-roe",
                     keywords=["superconductivity", "materials"])
        res = fg.collapse_same_person_faculty([a, b])
        assert {o["id"] for o in res["kept"]} == {"a", "b"}

    def test_peer_joint_appointment_without_umbrella_is_left(self):
        """Stanford Applied Physics + Physics (no email, no umbrella) stay two
        records — the conservative no-email rule only collapses umbrella rosters."""
        a = _fac_rec("a", school="stanford", pi_name="Jane Doe", dept="Department of Applied Physics")
        b = _fac_rec("b", school="stanford", pi_name="Jane Doe", dept="Department of Physics")
        res = fg.collapse_same_person_faculty([a, b])
        assert {o["id"] for o in res["kept"]} == {"a", "b"}
        assert res["removed_by_school"] == {}


def _same_person_pair(collapse_pass):
    """(kept row, dropped row) for one person, paired by one collapse pass only."""
    name = "Avery Sample"
    if collapse_pass == "url_and_name":
        return (_fac_rec("keep", school="testu", pi_name=name, dept="Physics",
                         email="asample@testu.edu", url="https://testu.edu/people/avery-sample",
                         keywords=["optics", "lasers"]),
                _fac_rec("drop", school="testu", pi_name=name, dept="Applied Physics",
                         url="https://testu.edu/people/avery-sample/", keywords=["optics"]))
    if collapse_pass == "syndicated_slug":
        return (_fac_rec("keep", school="testu", pi_name=name, dept="Electrical Engineering",
                         url="https://ee.testu.edu/people/asample", keywords=["optics", "lasers"]),
                _fac_rec("drop", school="testu", pi_name=name, dept="Computing",
                         url="https://cs.testu.edu/people/asample", keywords=["optics"]))
    if collapse_pass == "same_email":
        return (_fac_rec("keep", school="testu", pi_name=name, dept="Chemistry",
                         email="asample@testu.edu", url="https://chem.testu.edu/p/1",
                         keywords=["catalysis", "kinetics"]),
                _fac_rec("drop", school="testu", pi_name="A. Sample", dept="Chemical Engineering",
                         email="asample@testu.edu", url="https://cheme.testu.edu/q/2",
                         keywords=["catalysis"]))
    if collapse_pass == "medical_seed":
        return (_fac_rec("keep", school="jhu", pi_name=name, dept="Department of Biomedical Engineering",
                         email="asample@testu.edu", url="https://bme.testu.edu/people/x2",
                         keywords=["imaging", "ultrasound"]),
                _fac_rec("drop", school="jhu", pi_name=name,
                         dept="School of Medicine — Biomedical Engineering",
                         email="asample@med.testu.edu", url="https://med.testu.edu/profiles/x1",
                         keywords=["imaging"]))
    if collapse_pass == "campus_login":
        return (_fac_rec("keep", school="testu", pi_name=name, dept="Statistics",
                         email="asample@testu.edu", url="https://stat.testu.edu/p/7",
                         keywords=["inference", "sampling"]),
                _fac_rec("drop", school="testu", pi_name=name, dept="Computing",
                         email="asample@cs.testu.edu", url="https://cs.testu.edu/q/8",
                         keywords=["inference"]))
    assert collapse_pass == "umbrella"
    return (_fac_rec("keep", school="gatech", pi_name=name, dept="School of Interactive Computing",
                     url="https://ic.testu.edu/people/avery-sample", keywords=["vision", "robotics"]),
            _fac_rec("drop", school="gatech", pi_name=name, dept="College of Computing",
                     url="https://cc.testu.edu/people/1001", keywords=["vision"]))


_COLLAPSE_PASSES = ["url_and_name", "syndicated_slug", "same_email", "medical_seed", "campus_login", "umbrella"]


class TestCollapseSameCampusLogin:
    """One mailbox name on two of a school's mail domains under one person's
    name is one person. Neither half is enough alone."""

    @staticmethod
    def _pair(first, second):
        a = _fac_rec("older", school="testu", dept="Biology", url="https://bio.example.edu/p/1",
                     keywords=["ecology"], **first)
        b = _fac_rec("newer", school="testu", dept="Public Health", url="https://sph.example.edu/q/2",
                     keywords=["ecology", "epidemiology", "statistics"], **second)
        a["metadata"]["first_seen_at"] = "2026-06-29T10:24:13"
        b["metadata"]["first_seen_at"] = "2026-11-26T15:07:46"
        return a, b

    def test_the_id_published_first_keeps_the_person_and_the_other_points_at_it(self):
        older, newer = self._pair(dict(pi_name="Avery Sample", email="asample@example.edu"),
                                  dict(pi_name="Avery Sample", email="asample@med.example.edu"))
        res = fg.collapse_same_person_faculty(
            [newer, older], published_ids=frozenset({"older", "newer"}), today=date(2026, 11, 27))
        assert sorted(o["id"] for o in res["kept"]) == ["newer", "older"]
        assert older["metadata"]["is_active"] is True
        assert older["contact_email"] == "asample@example.edu"
        assert {k: newer["metadata"][k] for k in ("is_active", "deactivation_reason", "duplicate_of")} == {
            "is_active": False, "deactivation_reason": fg.DUPLICATE_REASON, "duplicate_of": "older"}
        assert res["archived_by_school"] == {"testu": 1}

    def test_a_fuller_spelling_of_the_name_is_the_same_person(self):
        older, newer = self._pair(dict(pi_name="Avery Q. Sample", email="asample@example.edu"),
                                  dict(pi_name="Avery Quinn Sample", email="asample@med.example.edu"))
        res = fg.collapse_same_person_faculty([older, newer])
        assert [o["id"] for o in res["kept"]] == ["older"]

    def test_one_mailbox_name_under_two_names_stays_two_people(self):
        older, newer = self._pair(dict(pi_name="Avery Sample", email="sample@bio.example.edu"),
                                  dict(pi_name="Robin Sample", email="sample@sph.example.edu"))
        res = fg.collapse_same_person_faculty([older, newer])
        assert [o["id"] for o in res["kept"]] == ["older", "newer"]
        assert (older["contact_email"], newer["contact_email"]) == (
            "sample@bio.example.edu", "sample@sph.example.edu")
        assert res["nulled_by_school"] == {}

    def test_one_name_with_two_mailbox_names_stays_two_rows(self):
        older, newer = self._pair(dict(pi_name="Avery Sample", email="asample@example.edu"),
                                  dict(pi_name="Avery Sample", email="avery.sample@example.edu"))
        res = fg.collapse_same_person_faculty([older, newer])
        assert [o["id"] for o in res["kept"]] == ["older", "newer"]

    @staticmethod
    def _namesakes():
        """Two professors of one name whose mailbox name is built from it, on
        two of the school's mail systems, with nothing else in common."""
        eng = _fac_rec("eng", school="testu", pi_name="Jordan Doe", dept="Walker Department of Mechanical Engineering",
                       email="jdoe@mail.example.edu", url="https://me.example.edu/people/doe",
                       keywords=["thermal fluids"])
        gov = _fac_rec("gov", school="testu", pi_name="Jordan Doe", dept="Department of Government",
                       email="jdoe@dept.example.edu", url="https://liberalarts.example.edu/government/doejr",
                       keywords=["electoral systems"])
        eng["metadata"].update(first_seen_at="2026-06-28T10:00:00", faculty_title="Professor")
        gov["metadata"].update(first_seen_at="2026-07-16T10:00:00",
                               faculty_title="Associate Dean for Facilities; Professor")
        return eng, gov

    def test_two_namesakes_with_a_mailbox_name_built_from_the_name_stay_two_people(self):
        eng, gov = self._namesakes()
        res = fg.collapse_same_person_faculty(
            [eng, gov], published_ids=frozenset({"eng", "gov"}), today=date(2026, 11, 27))
        assert [o["id"] for o in res["kept"]] == ["eng", "gov"]
        assert eng["metadata"]["is_active"] is True and gov["metadata"]["is_active"] is True
        assert "duplicate_of" not in eng["metadata"] and "duplicate_of" not in gov["metadata"]
        assert res["archived_by_school"] == {}

    def _collapsed(self, change, *others):
        eng, gov = self._namesakes()
        change(eng, gov)
        res = fg.collapse_same_person_faculty([eng, gov, *others])
        return [o["id"] for o in res["kept"]]

    def test_an_issued_id_on_two_domains_is_one_person(self):
        def issued(eng, gov):
            eng["contact_email"], gov["contact_email"] = "jdoe7@mail.example.edu", "jdoe7@dept.example.edu"
        assert self._collapsed(issued) == ["eng"]

    def test_the_same_department_is_one_person(self):
        def same_department(eng, gov):
            gov["department"] = "Walker Department of Mechanical Engineering"
        assert self._collapsed(same_department) == ["eng"]

    @staticmethod
    def _one_chair(eng, gov):
        eng["metadata"]["faculty_title"] = gov["metadata"]["faculty_title"] = "Rowan Family Professor"

    def test_a_title_nobody_else_at_the_school_holds_is_one_person(self):
        assert self._collapsed(self._one_chair) == ["eng"]

    def test_a_title_another_professor_also_holds_is_not_evidence(self):
        third = _fac_rec("third", school="testu", pi_name="Robin Roe", dept="History",
                         email="rroe@example.edu", url="https://history.example.edu/roe")
        third["metadata"]["faculty_title"] = "Rowan Family Professor"
        assert self._collapsed(self._one_chair, third) == ["eng", "gov", "third"]

    def test_a_title_that_names_the_other_department_is_one_person(self):
        def cross_listed(eng, gov):
            gov["metadata"]["faculty_title"] = "Professor of Government & Mechanical Engineering"
        assert self._collapsed(cross_listed) == ["eng"]

    def test_a_title_that_names_its_own_department_is_not_evidence(self):
        def nested_names(eng, gov):
            eng["department"], gov["department"] = "Department of Art", "Department of Art History"
            gov["metadata"]["faculty_title"] = "Professor of Art History"
        assert self._collapsed(nested_names) == ["eng", "gov"]

    def test_an_address_on_the_other_departments_host_is_one_person(self):
        def hosted(eng, gov):
            gov["contact_email"] = "jdoe@me.example.edu"
        assert self._collapsed(hosted) == ["eng"]

    def test_a_shared_keyword_is_one_person(self):
        def keyword(eng, gov):
            gov["keywords"] = ["Electoral systems", "Thermal Fluids"]
        assert self._collapsed(keyword) == ["eng"]

    @pytest.mark.parametrize("stamp", ["derived:openalex_topics", fg.SAME_PERSON_KEYWORDS_METHOD])
    def test_a_keyword_shared_by_two_inferred_lists_is_not_evidence(self, stamp):
        def topics(eng, gov):
            eng["keywords"], gov["keywords"] = ["Thermal Fluids", "Machine Learning"], ["Electoral Systems", "Machine Learning"]
            eng["metadata"]["inferred_fields"] = {"keywords": "derived:openalex_topics"}
            gov["metadata"]["inferred_fields"] = {"keywords": stamp}
        assert self._collapsed(topics) == ["eng", "gov"]

    def test_a_keyword_one_page_states_and_the_other_list_infers_is_one_person(self):
        def keyword(eng, gov):
            gov["keywords"] = ["Electoral Systems", "Thermal Fluids"]
            gov["metadata"]["inferred_fields"] = {"keywords": "derived:openalex_topics"}
        assert self._collapsed(keyword) == ["eng"]

    def test_the_same_bound_author_is_not_evidence(self):
        """The binding is found by name and institution: two professors of
        one name can hold one author id."""
        def author(eng, gov):
            eng["metadata"]["publication_author_id"] = gov["metadata"]["publication_author_id"] = "A1"
        assert self._collapsed(author) == ["eng", "gov"]

    def test_two_different_bound_authors_are_not_evidence(self):
        def authors(eng, gov):
            eng["metadata"]["publication_author_id"], gov["metadata"]["publication_author_id"] = "A1", "A2"
        assert self._collapsed(authors) == ["eng", "gov"]


class TestCampusLoginSurvivor:
    """Which of one person's two rows is kept, and what it takes from the other."""

    ONE_RUN = ("2026-07-19T10:02:00", "2026-07-19T10:40:00")

    @staticmethod
    def _joint(first_seen=("2026-06-28T10:02:00", "2026-07-19T10:40:00"),
               last_seen=("2026-11-26T09:00:00", "2026-11-26T09:30:00")):
        """One person under an issued id on two mail domains; "med" is the older id."""
        med = _fac_rec("med", school="testu", pi_name="Jordan Doe", dept="Medicine",
                       email="jdoe7@med.example.edu", url="https://med.example.edu/people/jdoe7")
        sph = _fac_rec("sph", school="testu", pi_name="Jordan Doe", dept="Public Health",
                       email="jdoe7@sph.example.edu", url="https://sph.example.edu/faculty/jordan-doe")
        for row, first, last in zip((med, sph), first_seen, last_seen, strict=True):
            row["metadata"].update(first_seen_at=first, last_seen_at=last)
        return med, sph

    @staticmethod
    def _kept(*rows):
        res = fg.collapse_same_person_faculty(list(rows))
        return [o["id"] for o in res["kept"]]

    def test_first_seen_on_one_day_the_row_listed_most_recently_is_kept(self):
        med, sph = self._joint(self.ONE_RUN, last_seen=("2026-08-27T09:00:00", "2026-11-26T09:30:00"))
        assert self._kept(med, sph) == ["sph"]

    def test_the_older_id_is_kept_even_when_its_roster_listed_it_longer_ago(self):
        med, sph = self._joint(last_seen=("2026-08-27T09:00:00", "2026-11-26T09:30:00"))
        sph["keywords"] = ["epidemiology", "biostatistics"]
        assert self._kept(med, sph) == ["med"]

    def test_first_and_last_seen_on_the_same_days_the_richer_row_is_kept(self):
        med, sph = self._joint(self.ONE_RUN)
        sph["keywords"] = ["epidemiology", "biostatistics"]
        assert self._kept(med, sph) == ["sph"]

    @staticmethod
    def _refresh(rows, day, unread=()):
        """One refresh: each roster that is read lists its row again (active,
        seen that day, without the stamps, as the merge leaves it), then the
        collapse runs. Returns the pointer of each row left inactive."""
        stamps = fg.duplicate_archive_stamps(rows)
        for row in rows:
            if row["id"] not in unread:
                row["metadata"] = {k: v for k, v in row["metadata"].items()
                                   if k not in ("deactivation_reason", "deactivated_at", "duplicate_of")
                                   } | {"is_active": True, "last_seen_at": f"{day}T09:00:00"}
        fg.collapse_same_person_faculty(rows, published_ids=frozenset(o["id"] for o in rows), archived=stamps)
        return {o["id"]: o["metadata"].get("duplicate_of") for o in rows if o["metadata"]["is_active"] is False}

    def test_one_unread_roster_does_not_move_the_person_to_the_other_id(self):
        med, sph = self._joint(self.ONE_RUN)
        sph["keywords"] = ["epidemiology", "biostatistics"]
        rows = [med, sph]
        assert self._refresh(rows, "2026-11-27") == {"med": "sph"}
        assert self._refresh(rows, "2026-12-04", unread={"sph"}) == {"med": "sph"}
        assert self._refresh(rows, "2026-12-11") == {"med": "sph"}

    def test_the_row_a_stored_pointer_names_is_kept_over_an_older_id(self):
        med, sph = self._joint()
        fg.collapse_same_person_faculty(
            [med, sph], published_ids=frozenset({"med", "sph"}),
            archived={"med": {"deactivated_at": "2026-11-06", "duplicate_of": "sph"}})
        assert (sph["metadata"]["is_active"], med["metadata"]["duplicate_of"]) == (True, "sph")

    def test_a_kept_row_retired_for_absence_leaves_the_person_under_the_other_id(self):
        med, sph = self._joint(self.ONE_RUN)
        sph["keywords"] = ["epidemiology", "biostatistics"]
        rows = [med, sph]
        assert self._refresh(rows, "2026-11-27") == {"med": "sph"}
        sph["metadata"].update(is_active=False, deactivation_reason="absent_from_directory_rescrape")
        assert self._refresh(rows, "2027-03-05", unread={"sph"}) == {"sph": None}

    def test_an_address_that_can_be_shown_replaces_a_constructed_one(self):
        med, sph = self._joint()
        med["metadata"]["email_source"] = "constructed_sunetid"
        assert contact_email_status(med, authenticated=True) == ("unavailable", "")
        assert self._kept(med, sph) == ["med"]
        assert med["contact_email"] == "jdoe7@sph.example.edu"
        assert contact_email_status(med, authenticated=True) == ("revealed", "jdoe7@sph.example.edu")

    def test_a_moved_address_leaves_the_other_rows_proof_behind(self):
        med, sph = self._joint()
        med["contact_email"] = "jdoe7@mail.example.com"
        sph["metadata"].update(build_identity_bound_contact_evidence(
            email=sph["contact_email"], email_source="bound_directory_card",
            contact_source_url=sph["url"], contact_verified_at=datetime.now(UTC)))
        assert contact_email_status(sph, authenticated=True)[0] == "revealed"
        assert self._kept(med, sph) == ["med"]
        assert med["contact_email"] == "jdoe7@sph.example.edu"
        assert med["metadata"]["identity_bound"] is False
        assert not {"contact_verified_email", "contact_verified_at", "contact_source_url"} & set(med["metadata"])

    def test_a_campus_address_replaces_one_off_campus(self):
        med, sph = self._joint()
        med["contact_email"] = "jdoe7@mail.example.com"
        assert self._kept(med, sph) == ["med"]
        assert med["contact_email"] == "jdoe7@sph.example.edu"

    def test_a_campus_address_that_can_be_shown_is_kept(self):
        med, sph = self._joint()
        assert self._kept(med, sph) == ["med"]
        assert med["contact_email"] == "jdoe7@med.example.edu"

    def test_the_persons_own_page_replaces_a_listing_page(self):
        med, sph = self._joint()
        other = _fac_rec("other", school="testu", pi_name="Robin Roe", dept="Medicine",
                         email="rroe@med.example.edu", url="https://med.example.edu/people")
        med["url"] = med["source_url"] = "https://med.example.edu/people"
        assert self._kept(med, sph, other) == ["med", "other"]
        assert med["url"] == "https://sph.example.edu/faculty/jordan-doe"
        assert med["source_url"] == "https://med.example.edu/people"

    def test_the_older_id_is_still_kept_when_the_other_row_is_listed_again(self):
        med, sph = self._joint()
        other = _fac_rec("other", school="testu", pi_name="Robin Roe", dept="Medicine",
                         email="rroe@med.example.edu", url="https://med.example.edu/people")
        med["url"] = "https://med.example.edu/people"
        med["keywords"], sph["keywords"] = ["oncology"], ["epidemiology", "biostatistics"]
        published = frozenset({"med", "sph", "other"})
        fg.collapse_same_person_faculty([med, sph, other], published_ids=published)
        assert (med["metadata"]["is_active"], sph["metadata"]["duplicate_of"]) == (True, "med")
        sph["metadata"] = {k: v for k, v in sph["metadata"].items()
                           if k not in ("deactivation_reason", "deactivated_at", "duplicate_of")} | {"is_active": True}
        fg.collapse_same_person_faculty([med, sph, other], published_ids=published)
        assert (med["metadata"]["is_active"], sph["metadata"]["duplicate_of"]) == (True, "med")

    def test_a_listing_page_does_not_replace_the_persons_own_page(self):
        med, sph = self._joint()
        other = _fac_rec("other", school="testu", pi_name="Robin Roe", dept="Public Health",
                         email="rroe@sph.example.edu", url="https://sph.example.edu/faculty")
        sph["url"] = "https://sph.example.edu/faculty"
        assert self._kept(med, sph, other) == ["med", "other"]
        assert med["url"] == "https://med.example.edu/people/jdoe7"

    def test_the_other_pages_keywords_reach_a_card_without_any_as_our_inference(self):
        med, sph = self._joint()
        sph["keywords"] = ["Epidemiology"]
        assert not is_inferred(sph, "keywords")
        assert self._kept(med, sph) == ["med"]
        assert med["keywords"] == ["Epidemiology"]
        assert is_inferred(med, "keywords")

    def test_inferred_keywords_move_with_their_stamp(self):
        med, sph = self._joint()
        sph["keywords"] = ["Epidemiology"]
        sph["metadata"]["inferred_fields"] = {"keywords": "derived:openalex_topics"}
        assert self._kept(med, sph) == ["med"]
        assert med["keywords"] == ["Epidemiology"]
        assert med["metadata"]["inferred_fields"] == {"keywords": "derived:openalex_topics"}

    def test_inferred_keywords_take_the_other_rows_and_stay_inferred(self):
        med, sph = self._joint()
        med["keywords"] = ["Oncology"]
        med["metadata"]["inferred_fields"] = {"keywords": "derived:openalex_topics"}
        sph["keywords"] = ["oncology", "Epidemiology"]
        assert self._kept(med, sph) == ["med"]
        assert med["keywords"] == ["Oncology", "Epidemiology"]
        assert med["metadata"]["inferred_fields"] == {"keywords": "derived:openalex_topics"}

    def test_a_cards_own_page_keywords_take_nothing(self):
        med, sph = self._joint()
        med["keywords"] = ["Oncology"]
        sph["keywords"] = ["Epidemiology"]
        sph["metadata"]["inferred_fields"] = {"keywords": "derived:openalex_topics"}
        assert self._kept(med, sph) == ["med"]
        assert med["keywords"] == ["Oncology"]
        assert not is_inferred(med, "keywords")

    def test_the_kept_card_is_under_both_departments_majors(self):
        med, sph = self._joint()
        med["eligibility"] = {"majors": ["Biology"]}
        sph["metadata"][FACULTY_MAJOR_LABELS_MARKER] = ["Public Health", "biology"]
        assert self._kept(med, sph) == ["med"]
        assert faculty_positive_major_labels(med) == ["Biology", "Public Health"]


class TestCollapseKeepsPublishedIds:
    """A row the collapse drops is deleted only when this run minted it. A
    published id (in the corpus before the run) may sit in a student's saved
    list, so it stays, inactive, naming the row that was kept."""

    @pytest.mark.parametrize("collapse_pass", _COLLAPSE_PASSES)
    def test_a_published_duplicate_is_kept_inactive_naming_the_kept_row(self, collapse_pass):
        keep, drop = _same_person_pair(collapse_pass)
        res = fg.collapse_same_person_faculty(
            [keep, drop], published_ids=frozenset({"keep", "drop"}), today=date(2026, 11, 6))
        assert [o["id"] for o in res["kept"]] == ["keep", "drop"]
        assert res["removed_by_school"] == {}
        assert res["archived_by_school"] == {keep["school"]: 1}
        assert keep["metadata"]["is_active"] is True
        assert drop["metadata"] == {
            "is_active": False, "deactivated_at": "2026-11-06",
            "deactivation_reason": fg.DUPLICATE_REASON, "duplicate_of": "keep",
        }

    @pytest.mark.parametrize("collapse_pass", _COLLAPSE_PASSES)
    def test_a_duplicate_minted_this_run_is_still_deleted(self, collapse_pass):
        keep, drop = _same_person_pair(collapse_pass)
        res = fg.collapse_same_person_faculty([keep, drop], published_ids=frozenset({"keep"}))
        assert [o["id"] for o in res["kept"]] == ["keep"]
        assert res["removed_by_school"] == {keep["school"]: 1}
        assert res["archived_by_school"] == {}

    def test_a_published_tombstone_keeps_its_own_retirement_and_names_the_live_row(self):
        live = _fac_rec("live", school="testu", pi_name="Avery Sample", dept="Biology",
                        email="asample@testu.edu", url="https://bio.testu.edu/asample")
        tomb = _fac_rec("tomb", school="testu", pi_name="Avery Sample", dept="Ecology",
                        email="asample@testu.edu", url="https://eco.testu.edu/asample",
                        is_active=False)
        tomb["metadata"].update(deactivated_at="2026-10-01",
                                deactivation_reason="absent_from_directory_rescrape")
        res = fg.collapse_same_person_faculty(
            [live, tomb], published_ids=frozenset({"live", "tomb"}), today=date(2026, 11, 6))
        assert [o["id"] for o in res["kept"]] == ["live", "tomb"]
        assert res["archived_by_school"] == {"testu": 1}
        assert tomb["metadata"] == {
            "is_active": False, "deactivated_at": "2026-10-01",
            "deactivation_reason": "absent_from_directory_rescrape", "duplicate_of": "live",
        }

    def test_a_tombstone_names_the_live_row_not_one_archived_beside_it(self):
        keep, drop = _same_person_pair("same_email")
        tomb = _fac_rec("tomb", school="testu", pi_name="Avery Sample", dept="Biochemistry",
                        email="asample@testu.edu", url="https://biochem.testu.edu/r/3",
                        is_active=False)
        fg.collapse_same_person_faculty(
            [keep, drop, tomb], published_ids=frozenset({"keep", "drop", "tomb"}))
        assert (drop["metadata"]["duplicate_of"], tomb["metadata"]["duplicate_of"]) == ("keep", "keep")

    def test_an_archived_row_keeps_its_date_on_the_next_run(self):
        keep, drop = _same_person_pair("same_email")
        published = frozenset({"keep", "drop"})
        fg.collapse_same_person_faculty([keep, drop], published_ids=published, today=date(2026, 11, 6))
        res = fg.collapse_same_person_faculty([keep, drop], published_ids=published, today=date(2026, 11, 13))
        assert [o["id"] for o in res["kept"]] == ["keep", "drop"]
        assert res["archived_by_school"] == {}
        assert drop["metadata"]["deactivated_at"] == "2026-11-06"
        assert drop["metadata"]["duplicate_of"] == "keep"

    def test_a_row_its_unit_lists_again_keeps_its_date_through_the_merge(self, tmp_path, monkeypatch):
        """The merge replaces the metadata of a row its unit lists again, so an
        archived row comes back active without its stamps. Archived again under
        the same kept row, it keeps the run-start date and is not counted."""
        import json as _json

        def listed():  # what the two department pages give on every run
            rows = _same_person_pair("syndicated_slug")
            for o in rows:
                o["metadata"]["first_seen_at"] = "2026-09-01"
            return list(rows)

        work = tmp_path / "opportunities.json"
        work.write_text(_json.dumps(listed()), encoding="utf-8")
        monkeypatch.setattr("src.collectors.ucb_common.PROCESSED_FILE", work)
        counts = []
        for today in (date(2026, 11, 6), date(2026, 11, 13), date(2026, 11, 20)):
            start = _json.loads(work.read_text(encoding="utf-8"))
            fg.merge_into_processed(listed())
            res = fg.collapse_same_person_faculty(
                _json.loads(work.read_text(encoding="utf-8")),
                published_ids=frozenset(o["id"] for o in start), today=today,
                archived=fg.duplicate_archive_stamps(start))
            work.write_text(_json.dumps(res["kept"]), encoding="utf-8")
            counts.append(res["archived_by_school"])
        drop = {o["id"]: o for o in res["kept"]}["drop"]
        assert counts == [{"testu": 1}, {}, {}]
        assert {k: drop["metadata"][k] for k in ("is_active", "deactivated_at", "duplicate_of")} == {
            "is_active": False, "deactivated_at": "2026-11-06", "duplicate_of": "keep"}

    @pytest.mark.parametrize("collapse_pass", ["same_email", "syndicated_slug"])
    def test_a_proven_duplicate_its_unit_lists_again_leaves_no_address_beside_a_tombstone(
            self, tmp_path, monkeypatch, collapse_pass):
        """The stored duplicate holds an address with proof, and the card its
        unit gives this week has none. The merge carries the address and the
        collapse archives the card again. The kept row has that address
        already (same_email) or is given it (syndicated_slug), and shows it
        as an address nobody stamped; either way no row is stamped: an
        address beside a tombstone stops the refresh."""
        import json as _json
        from datetime import UTC, datetime, timedelta

        from backend.lib.contact_visibility import (
            build_identity_bound_contact_evidence,
            carries_contact_evidence,
            verified_send_target,
        )

        keep, drop = _same_person_pair(collapse_pass)
        address = "asample@testu.edu"
        for o in (keep, drop):
            o["metadata"]["first_seen_at"] = "2026-09-01"
        stored = _json.loads(_json.dumps(drop))
        stored["contact_email"] = address
        stored["metadata"].update(
            is_active=False, deactivation_reason="duplicate_of_live_record",
            deactivated_at="2026-11-06", duplicate_of="keep",
            **build_identity_bound_contact_evidence(
                email=address, email_source="bound_directory_card", contact_source_url=drop["url"],
                contact_verified_at=datetime.now(UTC) - timedelta(days=13)))
        card = _json.loads(_json.dumps(drop))
        card["contact_email"] = None
        work = tmp_path / "opportunities.json"
        work.write_text(_json.dumps([keep, stored]), encoding="utf-8")
        monkeypatch.setattr("src.collectors.ucb_common.PROCESSED_FILE", work)
        fg.merge_into_processed([card])
        res = fg.collapse_same_person_faculty(
            _json.loads(work.read_text(encoding="utf-8")), published_ids=frozenset({"keep", "drop"}),
            today=date(2026, 11, 13), archived=fg.duplicate_archive_stamps([keep, stored]))
        rows = {o["id"]: o for o in res["kept"]}
        assert {k: rows["drop"]["metadata"][k] for k in ("is_active", "deactivated_at", "duplicate_of")} == {
            "is_active": False, "deactivated_at": "2026-11-06", "duplicate_of": "keep"}
        assert rows["drop"]["contact_email"] == address and not carries_contact_evidence(rows["drop"])
        assert rows["keep"]["contact_email"] == address
        assert verified_send_target(rows["keep"]) == address and not carries_contact_evidence(rows["keep"])
        assert not [i for i, o in rows.items()
                    if o["metadata"].get("identity_bound") is False and o.get("contact_email")]

    def test_a_row_archived_under_another_kept_row_is_dated_and_counted_anew(self):
        keep, drop = _same_person_pair("same_email")
        res = fg.collapse_same_person_faculty(
            [keep, drop], published_ids=frozenset({"keep", "drop"}), today=date(2026, 11, 13),
            archived={"drop": {"deactivated_at": "2026-11-06", "duplicate_of": "gone"}})
        assert res["archived_by_school"] == {"testu": 1}
        assert (drop["metadata"]["deactivated_at"], drop["metadata"]["duplicate_of"]) == ("2026-11-13", "keep")

    @pytest.mark.parametrize("middle_published", [False, True], ids=["minted", "published"])
    def test_every_pointer_names_the_row_the_person_is_kept_under(self, middle_published):
        """A later pass can drop the row an earlier pass kept (same page and name,
        then same profile slug, then same address): each pointer skips such rows,
        deleted or archived, to the row kept at the end."""
        def row(rid, dept, url, keywords, email=None):
            return _fac_rec(rid, school="testu", pi_name="Avery Sample", dept=dept, email=email,
                            url=url, keywords=keywords)

        rows = [row("first", "Physics", "https://testu.edu/people/asample", ["optics"]),
                row("second", "Applied Physics", "https://testu.edu/people/asample/", ["optics", "lasers"]),
                row("third", "Electrical Engineering", "https://ee.testu.edu/people/asample",
                    ["optics", "lasers", "imaging"], email="asample@testu.edu"),
                row("last", "Computing", "https://cs.testu.edu/p/1",
                    ["optics", "lasers", "imaging", "sensing"], email="asample@testu.edu")]
        published = {"first", "last"} | ({"second", "third"} if middle_published else set())
        res = fg.collapse_same_person_faculty(rows, published_ids=frozenset(published))
        kept = {o["id"]: o for o in res["kept"]}
        assert sorted(kept) == sorted(published)
        assert {i: kept[i]["metadata"]["duplicate_of"] for i in sorted(published - {"last"})} == {
            i: "last" for i in sorted(published - {"last"})}
        assert res["archived_by_school"] == {"testu": len(published) - 1}

    def test_the_run_start_stamps_are_those_of_archived_duplicates(self):
        def meta(rid, **m):
            return {"id": rid, "metadata": m}

        rows = [meta("archived", is_active=False, deactivated_at="2026-11-06",
                     deactivation_reason=fg.DUPLICATE_REASON, duplicate_of="keep"),
                meta("tomb", is_active=False, deactivated_at="2026-10-01",
                     deactivation_reason="absent_from_directory_rescrape", duplicate_of="keep"),
                meta("live", is_active=True, deactivation_reason=fg.DUPLICATE_REASON, duplicate_of="keep")]
        assert fg.duplicate_archive_stamps(rows) == {
            "archived": {"deactivated_at": "2026-11-06", "duplicate_of": "keep"}}

    def test_a_published_row_with_no_active_flag_is_archived(self):
        keep, drop = _same_person_pair("same_email")
        del drop["metadata"]["is_active"]
        fg.collapse_same_person_faculty(
            [keep, drop], published_ids=frozenset({"keep", "drop"}), today=date(2026, 11, 6))
        assert drop["metadata"] == {
            "is_active": False, "deactivated_at": "2026-11-06",
            "deactivation_reason": fg.DUPLICATE_REASON, "duplicate_of": "keep",
        }

    def test_a_tombstone_is_matched_only_against_rows_kept_live(self):
        """A tombstone whose address only a row dropped this run carries is left
        as it is: the kept row's own address and page are the evidence."""
        kept = _fac_rec("kept", school="testu", pi_name="Avery Sample", dept="Physics",
                        email="asample@testu.edu", url="https://testu.edu/people/asample",
                        keywords=["optics", "lasers"])
        dropped = _fac_rec("dropped", school="testu", pi_name="Avery Sample", dept="Applied Physics",
                           email="avery.sample@testu.edu", url="https://testu.edu/people/asample/",
                           keywords=["optics"])
        tomb = _fac_rec("tomb", school="testu", pi_name="Avery Sample", dept="Optics",
                        email="avery.sample@testu.edu", url="https://optics.testu.edu/p/4",
                        is_active=False)
        res = fg.collapse_same_person_faculty(
            [kept, dropped, tomb], published_ids=frozenset({"kept", "dropped", "tomb"}))
        assert res["archived_by_school"] == {"testu": 1}
        assert tomb["metadata"] == {"is_active": False}

    def test_a_tombstone_names_the_row_on_its_page_over_one_on_its_address(self):
        """An inbox can be shared; a profile page and name are the person's."""
        own = _fac_rec("own", school="testu", pi_name="Avery Sample", dept="Biology",
                       url="https://bio.testu.edu/asample", keywords=["ecology"])
        other = _fac_rec("other", school="testu", pi_name="Jordan Example", dept="Biology",
                         email="biolab@testu.edu", url="https://bio.testu.edu/jexample",
                         keywords=["genomics"])
        tomb = _fac_rec("tomb", school="testu", pi_name="Avery Sample", dept="Biology",
                        email="biolab@testu.edu", url="https://bio.testu.edu/asample/",
                        is_active=False)
        fg.collapse_same_person_faculty(
            [own, other, tomb], published_ids=frozenset({"own", "other", "tomb"}))
        assert tomb["metadata"]["duplicate_of"] == "own"

    @pytest.mark.parametrize("target_published", [False, True], ids=["minted", "published"])
    def test_a_row_archived_under_a_row_the_run_drops_follows_it(self, target_published):
        """The retirement pass archives a moved list-page row under the row
        another unit read, before the collapse runs (M178). When the collapse
        then drops that row, the archived one names the row it was dropped
        into: a row minted this run is deleted, and a published one is kept
        inactive with a pointer of its own, which a saved id is not followed
        through."""
        kept = _fac_rec("kept", school="testu", pi_name="Avery Sample", dept="Physics",
                        url="https://phys.testu.edu/faculty", keywords=["optics"])
        target = _fac_rec("target", school="testu", pi_name="Avery Sample",
                          dept="Applied Physics", url="https://ap.testu.edu/faculty")
        moved = _fac_rec("moved", school="testu", pi_name="Avery Sample", dept="Chemistry",
                         url="https://chem.testu.edu/people", is_active=False)
        moved["metadata"].update(deactivated_at="2026-11-01",
                                 deactivation_reason=fg.DUPLICATE_REASON, duplicate_of="target")
        published = {"kept", "moved"} | ({"target"} if target_published else set())
        res = fg.collapse_same_person_faculty(
            [kept, target, moved], published_ids=frozenset(published), today=date(2026, 11, 6))
        assert [o["id"] for o in res["kept"]] == [
            "kept", *(["target"] if target_published else []), "moved"]
        assert moved["metadata"] == {
            "is_active": False, "deactivated_at": "2026-11-01",
            "deactivation_reason": fg.DUPLICATE_REASON, "duplicate_of": "kept"}
        if target_published:
            assert target["metadata"]["duplicate_of"] == "kept"


def _one_person_twice(collapse_pass, first_keywords=(), second_keywords=("optics", "lasers")):
    """(first, second): one invented person in two rows that only
    ``collapse_pass`` pairs. ``second`` is the row richness would keep."""
    name = "Avery Sample"

    def row(rid, dept, url, keywords, email=None, school="testu", pi_name=name):
        return _fac_rec(rid, school=school, pi_name=pi_name, dept=dept, email=email, url=url,
                        keywords=list(keywords))

    if collapse_pass == "url_and_name":
        return (row("first", "Applied Physics", "https://www.example.edu/people/avery-sample/", first_keywords),
                row("second", "Physics", "https://www.example.edu/people/avery-sample", second_keywords,
                    email="asample@example.edu"))
    if collapse_pass == "syndicated_slug":
        return (row("first", "Computing", "https://cs.example.edu/people/asample", first_keywords),
                row("second", "Electrical Engineering", "https://ee.example.edu/people/asample", second_keywords))
    if collapse_pass == "same_email":
        return (row("first", "Chemical Engineering", "https://cheme.example.edu/q/2", first_keywords,
                    email="asample@example.edu", pi_name="A. Sample"),
                row("second", "Chemistry", "https://chem.example.edu/p/1", second_keywords,
                    email="asample@example.edu"))
    if collapse_pass == "medical_seed":
        return (row("first", "School of Medicine — Biomedical Engineering", "https://med.example.edu/profiles/x1",
                    first_keywords, email="avery.sample@med.example.edu", school="jhu"),
                row("second", "Department of Biomedical Engineering", "https://bme.example.edu/people/x2",
                    second_keywords, email="asample@example.edu", school="jhu"))
    if collapse_pass == "campus_login":
        return (row("first", "Computing", "https://cs.example.edu/q/8", first_keywords,
                    email="asample7@cs.example.edu"),
                row("second", "Statistics", "https://stat.example.edu/p/7", second_keywords,
                    email="asample7@example.edu"))
    assert collapse_pass == "umbrella"
    return (row("first", "College of Computing", "https://cc.example.edu/people/1001", first_keywords,
                school="gatech"),
            row("second", "School of Interactive Computing", "https://ic.example.edu/people/avery-sample",
                second_keywords, school="gatech"))


class TestCollapseKeepsTheIdPublishedFirst:
    """In every pass the person stays under the id published first, as in the
    campus-login pass: a refresh never moves a saved professor to the id a
    second roster minted later, however much fuller that roster's row is."""

    RUN = "2026-12-05T16:00:00"

    def _published_and_minted(self, collapse_pass):
        published, minted = _one_person_twice(collapse_pass)
        published["id"], minted["id"] = "published", "minted"
        published["metadata"].update(first_seen_at="2026-06-29T10:00:00", last_seen_at=self.RUN)
        minted["metadata"].update(first_seen_at=self.RUN, last_seen_at=self.RUN)
        return published, minted

    @pytest.mark.parametrize("collapse_pass", _COLLAPSE_PASSES)
    def test_a_fuller_row_minted_today_is_folded_into_the_published_row_and_deleted(self, collapse_pass):
        published, minted = self._published_and_minted(collapse_pass)
        department = published["department"]
        res = fg.collapse_same_person_faculty(
            [published, minted], published_ids=frozenset({"published"}), today=date(2026, 12, 5))
        assert [o["id"] for o in res["kept"]] == ["published"]
        assert res["removed_by_school"] == {published["school"]: 1}
        assert res["archived_by_school"] == {}
        assert published["metadata"]["is_active"] is True
        assert published["department"] == department
        # What the minted row's page stated reaches the kept card as our inference.
        assert published["keywords"] == ["optics", "lasers"]
        assert is_inferred(published, "keywords")

    def test_the_published_row_also_takes_the_address_it_lacks(self):
        published, minted = self._published_and_minted("url_and_name")
        fg.collapse_same_person_faculty([published, minted], published_ids=frozenset({"published"}))
        assert published["contact_email"] == "asample@example.edu"

    @pytest.mark.parametrize("collapse_pass", _COLLAPSE_PASSES)
    def test_of_two_published_rows_the_one_first_seen_earlier_is_kept(self, collapse_pass):
        older, newer = _one_person_twice(collapse_pass, first_keywords=("optics",))
        older["metadata"].update(first_seen_at="2026-06-29T10:00:00", last_seen_at=self.RUN)
        newer["metadata"].update(first_seen_at="2026-11-26T15:00:00", last_seen_at=self.RUN)
        res = fg.collapse_same_person_faculty(
            [newer, older], published_ids=frozenset({"first", "second"}), today=date(2026, 12, 5))
        assert sorted(o["id"] for o in res["kept"]) == ["first", "second"]
        assert older["metadata"]["is_active"] is True
        assert {k: newer["metadata"][k] for k in ("is_active", "deactivation_reason", "duplicate_of")} == {
            "is_active": False, "deactivation_reason": fg.DUPLICATE_REASON, "duplicate_of": "first"}
        assert res["archived_by_school"] == {older["school"]: 1}
        # Keywords read off the kept row's own page take nothing from another page.
        assert older["keywords"] == ["optics"]
        assert not is_inferred(older, "keywords")

    def test_first_seen_on_one_day_the_row_listed_most_recently_is_kept(self):
        stale, listed = _one_person_twice("same_email", first_keywords=("optics", "lasers", "imaging"))
        stale["metadata"].update(first_seen_at="2026-07-19T10:02:00", last_seen_at="2026-08-27T09:00:00")
        listed["metadata"].update(first_seen_at="2026-07-19T10:40:00", last_seen_at=self.RUN)
        fg.collapse_same_person_faculty([stale, listed], published_ids=frozenset({"first", "second"}))
        assert (listed["metadata"]["is_active"], stale["metadata"]["duplicate_of"]) == (True, "second")

    def test_first_and_last_seen_on_the_same_days_the_richer_row_is_kept(self):
        poorer, richer = _one_person_twice("same_email", first_keywords=("optics",))
        for row, minute in ((poorer, "02"), (richer, "40")):
            row["metadata"].update(first_seen_at=f"2026-07-19T10:{minute}:00", last_seen_at=self.RUN)
        fg.collapse_same_person_faculty([poorer, richer], published_ids=frozenset({"first", "second"}))
        assert (richer["metadata"]["is_active"], poorer["metadata"]["duplicate_of"]) == (True, "second")

    def test_a_reviewed_appointment_is_kept_over_an_id_published_earlier(self, monkeypatch):
        from src.normalizers import pitt_cs_appointments as reviewed

        name = "Avery Sample"
        department_url = "https://cs.example.edu/people/avery-sample"
        college_url = "https://sci.example.edu/people/avery-sample"
        appointment = reviewed.Appointment(name, college_url, "reviewed")
        monkeypatch.setitem(reviewed._PROFILES, (department_url, name), appointment)
        monkeypatch.setitem(reviewed._PROFILES, (college_url, name), appointment)
        kept = _fac_rec("reviewed", school="pitt", pi_name=name, dept="Department of Computer Science",
                        url=department_url)
        older = _fac_rec("older", school="pitt", pi_name=name, dept="School of Computing and Information",
                         url=college_url, keywords=["optics", "lasers"])
        kept["metadata"].update(first_seen_at="2026-11-26T15:00:00", last_seen_at=self.RUN)
        older["metadata"].update(first_seen_at="2026-06-29T10:00:00", last_seen_at=self.RUN)
        fg.collapse_same_person_faculty([older, kept], published_ids=frozenset({"reviewed", "older"}))
        assert (kept["metadata"]["is_active"], older["metadata"]["duplicate_of"]) == (True, "reviewed")

    @staticmethod
    def _refresh(rows, day, unread=()):
        """One refresh of published rows: each roster that is read lists its
        row again (active, seen that day, without the stamps, and with the
        description the merge writes and the stored shard prunes), then the
        collapse runs. Returns the pointer of each row left inactive."""
        stamps = fg.duplicate_archive_stamps(rows)
        for row in rows:
            row.pop("description_raw", None)
            if row["id"] not in unread:
                row["description_raw"] = "Faculty research profile."
                row["metadata"] = {k: v for k, v in row["metadata"].items()
                                   if k not in ("deactivation_reason", "deactivated_at", "duplicate_of")
                                   } | {"is_active": True, "last_seen_at": f"{day}T09:00:00"}
        fg.collapse_same_person_faculty(rows, published_ids=frozenset(o["id"] for o in rows), archived=stamps)
        return {o["id"]: o["metadata"].get("duplicate_of") for o in rows if o["metadata"]["is_active"] is False}

    @pytest.mark.parametrize("collapse_pass", ["url_and_name", "syndicated_slug", "same_email"])
    def test_one_unread_roster_does_not_change_the_kept_row_and_change_it_back(self, collapse_pass):
        first, second = _one_person_twice(collapse_pass, first_keywords=("optics", "lasers"))
        first["pi_name"] = second["pi_name"]
        for row in (first, second):
            row["metadata"]["first_seen_at"] = "2026-07-19T10:00:00"
        rows = [first, second]
        assert self._refresh(rows, "2026-11-21") == {"second": "first"}
        assert self._refresh(rows, "2026-11-28", unread={"first"}) == {"second": "first"}
        assert self._refresh(rows, "2026-12-05") == {"second": "first"}

    @pytest.mark.parametrize("collapse_pass", _COLLAPSE_PASSES)
    def test_the_published_row_is_kept_while_its_own_roster_is_unread(self, collapse_pass):
        published, _ = self._published_and_minted(collapse_pass)
        published["metadata"]["last_seen_at"] = "2026-11-21T15:00:00"
        for _run in ("2026-11-28", "2026-12-05"):
            _, minted = self._published_and_minted(collapse_pass)
            res = fg.collapse_same_person_faculty(
                [published, minted], published_ids=frozenset({"published"}))
            assert [o["id"] for o in res["kept"]] == ["published"]
            assert published["metadata"]["is_active"] is True

    @pytest.mark.parametrize("collapse_pass", _COLLAPSE_PASSES)
    def test_a_second_run_changes_nothing(self, collapse_pass):
        import copy

        published, minted = self._published_and_minted(collapse_pass)
        fg.collapse_same_person_faculty([published, minted], published_ids=frozenset({"published"}))
        after_first = copy.deepcopy(published)
        _, minted = self._published_and_minted(collapse_pass)
        res = fg.collapse_same_person_faculty([published, minted], published_ids=frozenset({"published"}))
        assert [o["id"] for o in res["kept"]] == ["published"]
        assert published == after_first

    def test_a_pointer_at_a_row_archived_this_run_is_moved_to_the_kept_row(self):
        """A row archived in an earlier run under a row this run archives must
        not be left naming an inactive row: a saved id follows one pointer."""
        newer, older = _one_person_twice("same_email", first_keywords=("optics",))
        older["metadata"].update(first_seen_at="2026-06-29T10:00:00", last_seen_at=self.RUN)
        newer["metadata"].update(first_seen_at="2026-11-26T15:00:00", last_seen_at=self.RUN)
        earlier = _fac_rec("earlier", school="testu", pi_name="Avery Sample", dept="Materials",
                           email="avery.sample@mse.example.edu", url="https://mse.example.edu/r/3",
                           is_active=False)
        earlier["metadata"].update(deactivated_at="2026-11-06", deactivation_reason=fg.DUPLICATE_REASON,
                                   duplicate_of="first")
        rows = [newer, older, earlier]
        res = fg.collapse_same_person_faculty(
            rows, published_ids=frozenset({"first", "second", "earlier"}), today=date(2026, 12, 5),
            archived=fg.duplicate_archive_stamps(rows))
        assert (older["metadata"]["is_active"], newer["metadata"]["duplicate_of"]) == (True, "second")
        assert earlier["metadata"] == {
            "is_active": False, "deactivated_at": "2026-11-06",
            "deactivation_reason": fg.DUPLICATE_REASON, "duplicate_of": "second"}
        assert sorted(o["id"] for o in res["kept"]) == ["earlier", "first", "second"]


# --- WordPress-REST api source (UCLA-style, no network in tests) -------------

class TestWordPressApiSource:
    def test_flip_name_inverts_last_first(self):
        assert fg._flip_name("Zhou, Hong") == "Hong Zhou"
        assert fg._flip_name("Wang, Sining (Cindy)") == "Sining (Cindy) Wang"
        assert fg._flip_name("Giulia Palermo") == "Giulia Palermo"  # no comma untouched

    def test_wp_api_filters_category_and_drops_junk_keywords(self, monkeypatch):
        """A WP directory mixes faculty + staff; the category filter keeps only
        the Faculty term, taxonomy terms become keywords, and a non-research term
        (Instructional) is dropped — all without per-profile fetches."""
        records = [
            {"title": {"rendered": "Zhao, Lei"}, "link": "https://x.edu/d/zhao/",
             "directory-category": [88], "specialties": [10, 11]},
            {"title": {"rendered": "Helpdesk, Staff"}, "link": "https://x.edu/d/help/",
             "directory-category": [136], "specialties": []},
        ]

        def fake_json(url):
            if "/specialties" in url:
                return [{"id": 10, "name": "Robotics"}, {"id": 11, "name": "Instructional"}]
            if "page=1" in url:
                return records
            return []

        monkeypatch.setattr(fg, "_wp_get_json", fake_json)
        dept = {"short": "CHEM", "api": {
            "type": "wp", "base": "https://x.edu", "post_type": "directory",
            "category_include": {"directory-category": [88]},
            "keyword_tax": ["specialties"], "keyword_drop": ["instructional"],
            "name_flip": True,
        }}
        people = fg._fetch_wp_api(dept)
        assert len(people) == 1  # staff excluded by category
        assert people[0]["name"] == "Lei Zhao"  # flipped
        assert people[0]["keywords"] == ["Robotics"]  # Instructional dropped

    def test_wp_api_profile_enrich_requires_professor(self, monkeypatch):
        """profile_enrich sets rank from the profile and, with require_professor,
        drops a Lecturer while keeping a professor + their Primary-Area keyword."""
        records = [
            {"title": {"rendered": "Ada Prof"}, "link": "https://x.edu/f/ada/"},
            {"title": {"rendered": "Lee Lecturer"}, "link": "https://x.edu/f/lee/"},
        ]
        monkeypatch.setattr(fg, "_wp_get_json",
                            lambda url, **_kw: records if "page=1" in url else [])
        monkeypatch.setattr(fg, "_enrich_profile", lambda url, enrich, **_kwargs:
                            ("Associate Professor", "Cognitive Psychology", [], None, True)
                            if "ada" in url else ("Lecturer", "", [], None, True))
        dept = {"short": "PSYCH", "api": {
            "type": "wp", "base": "https://x.edu", "post_type": "faculty-page",
            "profile_enrich": {"require_professor": True},
        }}
        people = fg._fetch_wp_api(dept)
        assert [p["name"] for p in people] == ["Ada Prof"]  # lecturer dropped
        assert people[0]["title"] == "Associate Professor"
        assert "Cognitive Psychology" in people[0]["keywords"]

    def test_wp_api_degrades_to_empty_without_block(self):
        assert fg._fetch_wp_api({"short": "X"}) == []
        assert fg._fetch_wp_api({"short": "X", "api": {"type": "drupal"}}) == []


# --- UCLA Samueli seas-people AJAX source (no network in tests) --------------

class TestSeasAjaxSource:
    _AJAX_HTML = """
      <div class="seas-people-container core-cs">
        <div class="card">
          <div class="people-title"><a href="https://samueli.ucla.edu/people/ada/">Ada Byron</a></div>
          <div class="card_description"><p><i>Professor</i></p></div>
          <a class="mailto-link" href="mailto:ada@ucla.edu?subject=x">email</a>
        </div>
      </div>
      <div class="seas-people-container emeriti-cs">
        <div class="card">
          <div class="people-title"><a href="https://samueli.ucla.edu/people/old/">Olde Prof</a></div>
          <div class="card_description"><p><i>Professor Emeritus</i></p></div>
        </div>
      </div>
    """
    _PROFILE_HTML = """
      <div class="et_pb_toggle"><div class="et_pb_toggle_title">Research and Interests</div>
      <div class="et_pb_toggle_content"><p>Machine learning</p><p>Cryptography</p>
      <p>This is a long prose sentence describing the research program in great detail and depth.</p>
      </div></div>
    """

    def test_seas_keeps_ladder_drops_emeriti_and_enriches(self, monkeypatch):
        from bs4 import BeautifulSoup

        class _Resp:
            text = self._AJAX_HTML
            def raise_for_status(self): pass

        monkeypatch.setattr("requests.post", lambda *a, **k: _Resp())
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(self._PROFILE_HTML, "html.parser"))
        dept = {"short": "CS", "ajax": {"type": "seas", "department": "cs",
                                        "research_enrich": True}}
        people = fg._fetch_seas_ajax(dept)
        assert [p["name"] for p in people] == ["Ada Byron"]  # emeriti container dropped
        p = people[0]
        assert p["email"] == "ada@ucla.edu"  # ?subject stripped
        assert p["keywords"] == ["Machine learning", "Cryptography"]  # prose line dropped

    def test_seas_degrades_to_empty_without_block(self):
        assert fg._fetch_seas_ajax({"short": "X"}) == []
        assert fg._fetch_seas_ajax({"short": "X", "ajax": {"type": "other"}}) == []


# --- scrape title-based ladder filter + name-flip (no network) ---------------

class TestScrapeLadderFilter:
    def test_ladder_filter_drops_nonladder_titles(self, monkeypatch):
        from bs4 import BeautifulSoup
        html = """
        <div class="c"><a class="n" href="/p/a">Ada Real</a><span class="t">Professor</span></div>
        <div class="c"><a class="n" href="/p/b">Bob Old</a><span class="t">Professor Emeritus</span></div>
        <div class="c"><a class="n" href="/p/c">Cy Adj</a><span class="t">Adjunct Professor</span></div>
        <div class="c"><a class="n" href="/p/d">Di Teach</a><span class="t">Teaching Professor</span></div>
        """
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = {"short": "X", "scrape": {
            "url": "https://x.edu/f",
            "selectors": {"card": "div.c", "name": ".n", "link": ".n", "title": ".t"},
            "ladder_filter": {"require": r"professor", "drop": r"emerit|adjunct|teaching"},
        }}
        names = [p["name"] for p in fg._scrape_directory(dept)]
        assert names == ["Ada Real"]

    def test_section_filter_keeps_only_matching_heading(self, monkeypatch):
        """A single-page role-grouped directory: keep only cards under the
        ``Faculty`` heading, excluding Teaching Faculty / Affiliate / Emeritus —
        even when an Affiliate carries a real "Professor" title that a
        ladder_filter would wrongly keep."""
        from bs4 import BeautifulSoup
        html = """
        <h2>Faculty</h2>
        <div class="c"><a class="n" href="/p/a">Ada Core</a></div>
        <div class="c"><a class="n" href="/p/b">Bea Core</a></div>
        <h2>Teaching Faculty</h2>
        <div class="c"><a class="n" href="/p/c">Cy Teach</a></div>
        <h2>Affiliate</h2>
        <div class="c"><a class="n" href="/p/d">Di Other</a></div>
        <h2>Emeritus Professor</h2>
        <div class="c"><a class="n" href="/p/e">Ed Old</a></div>
        """
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = {"short": "X", "scrape": {
            "url": "https://x.edu/f",
            "selectors": {"card": "div.c", "name": ".n", "link": ".n"},
            "section_filter": {"include": r"^faculty$"},
        }}
        names = [p["name"] for p in fg._scrape_directory(dept)]
        assert names == ["Ada Core", "Bea Core"]

    def test_title_strip_after_trims_contact_blob(self, monkeypatch):
        """A directory that crams rank + office + phone into one cell keeps only
        the text before the first contact marker, and the trimmed title still
        drives ladder filtering (the emeritus row is dropped)."""
        from bs4 import BeautifulSoup
        html = """
        <div class="c"><h5>Ada Real</h5><p>Professor Plasma Physics Office: PAB 1 Phone: 310-000</p></div>
        <div class="c"><h5>Bob Old</h5><p>Professor Emeritus Astro Office: PAB 2 Phone: 310-111</p></div>
        """
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = {"short": "X", "scrape": {
            "url": "https://x.edu/f",
            "selectors": {"card": "div.c", "name": "h5", "link": "h5", "title": "p",
                          "title_strip_after": r"\s*(Office|Phone)\b"},
            "ladder_filter": {"require": r"professor", "drop": r"emerit"},
        }}
        people = fg._scrape_directory(dept)
        assert [p["name"] for p in people] == ["Ada Real"]
        assert people[0]["title"] == "Professor Plasma Physics"

    def test_scrape_name_flip(self, monkeypatch):
        from bs4 import BeautifulSoup
        html = '<div class="c"><a class="n" href="/p/a">Zhang, Wei</a></div>'
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = {"short": "X", "scrape": {
            "url": "https://x.edu/f",
            "selectors": {"card": "div.c", "name": ".n", "link": ".n"},
            "name_flip": True,
        }}
        assert fg._scrape_directory(dept)[0]["name"] == "Wei Zhang"

    def test_scrape_name_title_case_only_when_all_caps(self, monkeypatch):
        """SHOUTING rosters (UGA Pharmacy) retitle; mixed-case names (McLean)
        pass through untouched so their internal caps survive."""
        from bs4 import BeautifulSoup
        html = """
        <div class="c"><a class="n" href="/p/a">J. WARREN BEACH</a><p>Professor</p></div>
        <div class="c"><a class="n" href="/p/b">Sarah McLean</a><p>Professor</p></div>
        """
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = {"short": "X", "scrape": {
            "url": "https://x.edu/f",
            "selectors": {"card": "div.c", "name": ".n", "link": ".n", "title": "p",
                          "name_title_case": True},
        }}
        assert [p["name"] for p in fg._scrape_directory(dept)] == [
            "J. Warren Beach", "Sarah McLean"]

    def test_scrape_title_html_re_captures_bare_text_rank(self, monkeypatch):
        """A rank that lives as bare text between markup with no element of its
        own (UGA Law's ``<a>Name</a><br>Title<br><a mailto>``) comes out of the
        serialized card, and still drives the ladder gate."""
        from bs4 import BeautifulSoup
        html = """
        <table>
        <tr><td class="t"><a href="/profile/ada">Ada Real</a><br/>Associate Professor of Law<br/>
            <a href="mailto:ada@x.edu">ada@x.edu</a></td></tr>
        <tr><td class="t"><a href="/profile/em">Em Past</a><br/>Professor Emerita<br/>
            <a href="mailto:em@x.edu">em@x.edu</a></td></tr>
        </table>
        """
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = {"short": "LAW", "scrape": {
            "url": "https://x.edu/f",
            "selectors": {"card": "tr:has(td.t)", "name": "td.t > a[href^='/profile/']",
                          "link": "td.t > a[href^='/profile/']",
                          "title_html_re": r"</a>\s*<br\s*/?>\s*(.*?)<br",
                          "email": "a[href^='mailto:']"},
            "ladder_filter": {"require": r"professor", "drop": r"emerit"},
        }}
        people = fg._scrape_directory(dept)
        assert [p["name"] for p in people] == ["Ada Real"]
        assert people[0]["title"] == "Associate Professor of Law"
        assert people[0]["email"] == "ada@x.edu"

    def test_scrape_name_strip_and_self_link_list(self, monkeypatch):
        """A link-list directory (each faculty is a bare <a> whose text is
        prefixed boilerplate) is parsed with card=the anchor, name=":self", and a
        ``name_strip`` regex to recover the clean name."""
        from bs4 import BeautifulSoup
        html = """
        <div class="grid">
          <a href="/directory/ada-byron">Learn more about Ada Byron</a>
          <a href="/directory/grace-hopper">Learn more about Grace Hopper</a>
        </div>
        """
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = {"short": "X", "scrape": {
            "url": "https://x.edu/dir",
            "selectors": {"card": "a[href*='/directory/']", "name": ":self",
                          "link": ":self", "name_strip": r"^Learn more about\s+"},
        }}
        people = fg._scrape_directory(dept)
        assert [p["name"] for p in people] == ["Ada Byron", "Grace Hopper"]
        assert people[0]["url"] == "https://x.edu/directory/ada-byron"

    def test_scrape_research_items_collects_clean_keywords(self, monkeypatch):
        """A Stanford-style hb-card lists each research area as its own taxonomy
        link; ``research_items`` collects them as separate keywords and drops the
        "Research Area(s)" label cell + any institute-affiliation junk."""
        from bs4 import BeautifulSoup
        html = """
        <div class="hb-card">
          <span class="views-field-title"><a href="/people/ada">Ada Lovelace</a></span>
          <div class="views-field-field-hs-person-research">
            <div class="field__label">Research Area(s)</div>
            <a href="/t/1">Probability Theory</a>
            <a href="/t/2">Information Theory</a>
            <a href="/inst">Stanford Institute for Theoretical Physics</a>
          </div>
        </div>
        """
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = {"short": "STATS", "scrape": {
            "url": "https://statistics.stanford.edu/people/faculty",
            "selectors": {"card": "div.hb-card", "name": ".views-field-title a",
                          "link": ".views-field-title a",
                          "research_items": ".views-field-field-hs-person-research a"},
        }}
        people = fg._scrape_directory(dept)
        assert len(people) == 1
        kws = people[0]["keywords"]
        assert "Probability Theory" in kws and "Information Theory" in kws
        assert not any("Institute" in k for k in kws)  # affiliation junk dropped


# --- Algolia directory source (no network in tests) -------------------------

class TestAlgoliaSource:
    def test_algolia_joins_name_research_and_drops_emeriti(self, monkeypatch):
        hits = [
            {"name_first": "Ada", "name_last": "Byron",
             "areas_of_research": ["Particle Physics", "Cosmology"],
             "titles_general": "Professor", "email": "ada@utexas.edu",
             "profile_link": "https://physics.utexas.edu/directory/ada/"},
            {"name_first": "Old", "name_last": "Timer",
             "areas_of_research": "Optics", "titles_general": "Professor Emeritus",
             "profile_link": "https://physics.utexas.edu/directory/old/"},
        ]

        class _Resp:
            def raise_for_status(self): pass
            def json(self): return {"hits": hits}

        monkeypatch.setattr("requests.post", lambda *a, **k: _Resp())
        dept = {"short": "PHYS", "algolia": {
            "app_id": "R1M3WN6NBD", "api_key": "k", "index": "directory_LIVE",
            "filters": 'department:"Physics"', "drop_title_re": r"emerit",
        }}
        people = fg._fetch_algolia(dept)
        assert [p["name"] for p in people] == ["Ada Byron"]  # emeritus dropped
        assert people[0]["email"] == "ada@utexas.edu"
        assert "Particle Physics" in people[0]["research_areas"]

    def test_algolia_degrades_without_block(self):
        assert fg._fetch_algolia({"short": "X"}) == []


class TestColaSource:
    """UT Liberal Arts shared JSON:API (a Vue SPA backed by webeditor.la JSON:API)."""

    def _payload(self):
        return {"data": [
            {"attributes": {"first": "Ada", "last": "Byron",
                            "display_title": "Associate Professor",
                            "email": "ada@utexas.edu", "eid": "ab42",
                            "interests": "Logic, Computation"}},
            {"attributes": {"first": "Old", "last": "Timer",
                            "display_title": "Professor Emeritus",
                            "email": "old@utexas.edu", "eid": "ot1",
                            "interests": "Optics"}},
            {"attributes": {"first": "Vee", "last": "Sitor",
                            "display_title": "Visiting Lecturer",
                            "eid": "vs9", "interests": ""}},
        ]}

    def test_cola_maps_fields_ladder_filters_and_builds_profile_url(self, monkeypatch):
        payload = self._payload()

        class _Resp:
            def raise_for_status(self): pass
            def json(self): return payload

        monkeypatch.setattr("requests.get", lambda *a, **k: _Resp())
        dept = {"short": "GOV", "cola": {
            "base": "https://webeditor.la.utexas.edu/api/v2", "division": "government",
            "profile_base": "https://liberalarts.utexas.edu/government/faculty",
            "ladder_filter": {"require": "profess", "drop": r"emerit|lecturer|visiting"},
        }}
        people = fg._fetch_cola(dept)
        assert [p["name"] for p in people] == ["Ada Byron"]  # emeritus + lecturer dropped
        assert people[0]["email"] == "ada@utexas.edu"
        assert people[0]["url"] == "https://liberalarts.utexas.edu/government/faculty/ab42"
        assert "Logic" in people[0]["research_areas"]

    def test_cola_degrades_without_block(self):
        assert fg._fetch_cola({"short": "X"}) == []

    def test_validate_accepts_cola_block(self):
        school = {"school_slug": "utexas", "source": "utexas_faculty",
                  "organization": "UT Austin", "location": "Austin, TX",
                  "id_prefix": "utexas", "departments": [
                      {"short": "GOV", "name": "Government", "cola": {
                          "base": "b", "division": "government"}}]}
        assert fg.validate(school) == []


class TestJsonDirSource:
    """An authoritative JSON directory feed (Scheller-style static export)."""

    def _payload(self):
        return [
            {"firstName": "Ada", "lastName": "Byron", "title": "Professor",
             "status": ["Faculty"], "academic": ["Finance"],
             "email": "ada@gt.edu", "link": "https://x.edu/ada/"},
            {"firstName": "Old", "lastName": "Timer", "title": "Professor Emeritus",
             "status": ["Faculty"], "academic": ["Finance"], "email": "o@gt.edu"},
            {"firstName": "Gradus", "lastName": "Student", "title": "Ph.D. Student",
             "status": ["Ph.D."], "academic": ["Finance"]},
            {"firstName": "Mark", "lastName": "Etter", "title": "Associate Professor",
             "status": ["Faculty"], "academic": ["Marketing"]},
        ]

    def test_json_dir_filters_area_status_and_ladder(self, monkeypatch):
        payload = self._payload()

        class _Resp:
            def raise_for_status(self): pass
            def json(self): return payload

        monkeypatch.setattr("requests.get", lambda *a, **k: _Resp())
        dept = {"short": "FIN", "json_dir": {
            "url": "https://x.edu/index.json",
            "filter_field": "academic", "filter_value": "Finance",
            "status_field": "status", "status_value": "Faculty",
            "ladder_filter": {"drop": r"emerit"}}}
        people = fg._fetch_json_dir(dept)
        # Marketing (other area) + emeritus + PhD-status all dropped
        assert [p["name"] for p in people] == ["Ada Byron"]
        assert people[0]["email"] == "ada@gt.edu"
        assert people[0]["url"] == "https://x.edu/ada/"

    def test_json_dir_degrades_without_block(self):
        assert fg._fetch_json_dir({"short": "X"}) == []

    def test_json_dir_paginates_and_reads_title_from_list(self, monkeypatch):
        """MSU NatSci shape: a paginated REST feed (?page=N up to pageCount) whose
        rank lives in an appointment list keyed by the queried org id."""
        pages = {
            1: {"pageCount": 2, "results": [
                {"name": "Ada Prof", "email": "ada@msu.edu",
                 "organizationTitles": [{"organizationId": 3, "title": "Professor"},
                                        {"organizationId": 9, "title": "Adjunct Professor"}]},
                {"name": "Gina Grad", "email": "gg@msu.edu",
                 "organizationTitles": [{"organizationId": 3, "title": "Graduate Student"}]}]},
            2: {"pageCount": 2, "results": [
                {"name": "Lee Chair", "email": "lee@msu.edu",
                 "organizationTitles": [{"organizationId": 3, "title": "Associate Chair and Professor"}]}]},
        }

        def _get(url, **k):
            import urllib.parse as up
            page = int(up.parse_qs(up.urlparse(url).query).get("page", ["1"])[0])

            class _R:
                def raise_for_status(self): pass
                def json(self): return pages.get(page, {"pageCount": 2, "results": []})
            return _R()

        monkeypatch.setattr("requests.get", _get)
        dept = {"short": "MATH", "json_dir": {
            "url": "https://d.msu.edu/api/Directory/3",
            "records_key": "results",
            "paginate": {"param": "page", "count_key": "pageCount", "max": 8},
            "name_fields": ["name"],
            "title_from_list": {"field": "organizationTitles", "match_field": "organizationId",
                                "match_value": 3, "value_field": "title"},
            "email_field": "email",
            "ladder_filter": {"require": r"professor|chair"}}}
        people = fg._fetch_json_dir(dept)
        # Both pages walked; grad student dropped by the require gate; Ada's rank
        # comes from the org-3 appointment ("Professor"), NOT the org-9 adjunct one.
        names = {p["name"]: p for p in people}
        assert set(names) == {"Ada Prof", "Lee Chair"}
        assert names["Ada Prof"]["title"] == "Professor"
        assert names["Lee Chair"]["title"] == "Associate Chair and Professor"

    @staticmethod
    def _walk_two_pages(monkeypatch, count_key, stated):
        """Names read and pages requested from a two-page feed that states
        ``stated`` on every page; page 3 is empty."""
        rows = {1: [{"name": "Ada Example", "title": "Professor"}],
                2: [{"name": "Bo Sample", "title": "Professor"}]}
        requested = []

        def _get(url, **k):
            page = int(url.rsplit("page=", 1)[1])
            requested.append(page)

            class _R:
                def raise_for_status(self): pass
                def json(self): return {"profiles": rows.get(page, []), **stated}
            return _R()

        monkeypatch.setattr("requests.get", _get)
        dept = {"short": "X", "json_dir": {
            "url": "https://x.example.edu/api/search?q=",
            "records_key": "profiles",
            "paginate": {"param": "page", "count_key": count_key, "max": 5},
            "name_fields": ["name"]}}
        return [p["name"] for p in fg._fetch_json_dir(dept)], requested

    @pytest.mark.parametrize("count_key, stated", [
        # UF Apollo states its page count under "pagination".
        ("pagination.total_pages", {"pagination": {"total_pages": 2}}),
        ("pageCount", {"pageCount": 2}),
    ])
    def test_json_dir_walk_ends_at_the_page_count_the_feed_states(
            self, monkeypatch, count_key, stated):
        assert self._walk_two_pages(monkeypatch, count_key, stated) == (
            ["Ada Example", "Bo Sample"], [1, 2])

    @pytest.mark.parametrize("count_key, stated", [
        ("pageCount", {"pageCount": "2"}),
        ("pagination.total_pages", {"pagination": {"total_pages": "2"}}),
        ("pageCount", {"pageCount": 2.0}),
        ("pageCount", {"pageCount": -1}),
        ("pageCount", {"pageCount": 0}),
    ])
    def test_json_dir_walk_reads_on_past_a_count_that_is_not_a_positive_integer(
            self, monkeypatch, count_key, stated):
        # A value that is no page count neither ends the walk nor breaks it:
        # the walk runs on to the first empty page.
        assert self._walk_two_pages(monkeypatch, count_key, stated) == (
            ["Ada Example", "Bo Sample"], [1, 2, 3])

    def test_json_dir_walk_ends_after_the_first_page_on_a_count_of_one(self, monkeypatch):
        assert self._walk_two_pages(monkeypatch, "pageCount", {"pageCount": 1}) == (
            ["Ada Example"], [1])

    def test_json_dir_research_field_list_and_array_segment(self, monkeypatch):
        """UCSD-Biology shape: sections[].title area tags win, prose fallback."""
        payload = [
            {"fname": "Tag", "lname": "Ged",
             "titleInfo": {"standardTitle": "Professor"},
             "profileInfo": {"sections": [{"title": "Neurobiology"},
                                          {"title": "Genetics"}],
                             "researchSummary": "prose fallback"}},
            {"fname": "Pro", "lname": "Se",
             "titleInfo": {"standardTitle": "Professor"},
             "profileInfo": {"sections": [],
                             "researchSummary": "Studies kelp forests"}},
        ]

        class _Resp:
            def raise_for_status(self): pass
            def json(self): return payload

        monkeypatch.setattr("requests.get", lambda *a, **k: _Resp())
        dept = {"short": "BIO", "json_dir": {
            "url": "https://x.edu/api", "name_fields": ["fname", "lname"],
            "title_field": "titleInfo.standardTitle",
            "research_field": ["profileInfo.sections[].title",
                               "profileInfo.researchSummary"]}}
        people = fg._fetch_json_dir(dept)
        assert people[0]["keywords"] == ["Neurobiology", "Genetics"]
        assert people[1]["research_areas"] == "Studies kelp forests"

    def test_json_dir_dotted_paths_reach_nested_fields(self, monkeypatch):
        """UCSD-Biology shape: rank nested at titleInfo.standardTitle."""
        payload = [
            {"person": {"first": "Rosalind", "last": "Franklin"},
             "titleInfo": {"standardTitle": "Distinguished Professor"},
             "contact": {"email": "rf@ucsd.edu"}, "profileUrl": "https://x.edu/rf/"},
            {"person": {"first": "Ret", "last": "Ired"},
             "titleInfo": {"standardTitle": "Professor Emeritus"},
             "contact": {"email": "ri@ucsd.edu"}},
            # missing nested hop → rank stays unknown ("" — W11), ladder-kept
            {"person": {"first": "Flat", "last": "Record"}, "titleInfo": None},
        ]

        class _Resp:
            def raise_for_status(self): pass
            def json(self): return payload

        monkeypatch.setattr("requests.get", lambda *a, **k: _Resp())
        dept = {"short": "BIO", "json_dir": {
            "url": "https://x.edu/api/faculty",
            "name_fields": ["person.first", "person.last"],
            "title_field": "titleInfo.standardTitle",
            "email_field": "contact.email",
            "link_field": "profileUrl",
            "ladder_filter": {"require": r"\bprofessor\b", "drop": r"\bemerit"}}}
        people = fg._fetch_json_dir(dept)
        assert [p["name"] for p in people] == ["Rosalind Franklin", "Flat Record"]
        assert people[0]["title"] == "Distinguished Professor"
        assert people[0]["email"] == "rf@ucsd.edu"
        assert people[0]["url"] == "https://x.edu/rf/"


class TestCleanEmail:
    def test_percent_encoded_display_name_form(self):
        assert fg._clean_email(
            "mailto:Anthony%20Harb%20%3Canharb%40ucsd.edu%3E") == "anharb@ucsd.edu"

    def test_trailing_whitespace_and_query(self):
        assert fg._clean_email("mailto:bchoivanos@ucsd.edu ") == "bchoivanos@ucsd.edu"
        assert fg._clean_email("mailto:a@x.edu?subject=hi") == "a@x.edu"

    def test_empty_degrades_to_none(self):
        assert fg._clean_email("") is None


class TestTitleRe:
    def test_title_re_extracts_loose_text_rank(self):
        """UCSD Communication-style card: rank is loose text, no stable element."""
        from bs4 import BeautifulSoup
        html = """<ul>
        <li class='card'><span class='data'>
          <p class='h3'><a href='/f/ada.html'>Ada Prof</a></p>
          Associate Professor, Chair
          <p>Research Interests: media studies</p>
        </span></li>
        </ul>"""
        soup = BeautifulSoup(html, "html.parser")
        people = fg._parse_cards(soup, {
            "card": "li.card", "name": "p.h3 > a",
            "title_re": r"((?:(?:Distinguished|Associate|Assistant)\s+)?Professor(?:,\s*Chair)?)",
        }, "https://x.edu/")
        assert people[0]["title"] == "Associate Professor, Chair"

    def test_title_re_miss_stays_unknown(self):
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(
            "<li class='card'><a href='/a.html'>Ada Prof</a></li>", "html.parser")
        people = fg._parse_cards(soup, {
            "card": "li.card", "name": ":self", "title_re": r"(Regius Chair)"},
            "https://x.edu/")
        # W11: a rank the page never stated is unknown, not "Professor".
        assert people[0]["title"] == ""


class TestDepartmentField:
    """A single college-wide directory that carries each person's home
    department/school in a card field lands per-record department attribution
    (OSU Liberal Arts' ``div.school``), overriding the config's umbrella name."""

    _HTML = """<div>
      <div class='row'>
        <div class='dir-name'><a href='/directory/ada'>Ada Prof</a></div>
        <div class='school'>School of Public Policy</div>
        <div class='position'>Associate Professor</div>
      </div>
      <div class='row'>
        <div class='dir-name'><a href='/directory/lee'>Lee Prof</a></div>
        <div class='school'>School of Writing, Literature &amp; Film</div>
        <div class='position'>Professor</div>
      </div>
      <div class='row'>
        <div class='dir-name'><a href='/directory/kim'>Kim Prof</a></div>
        <div class='position'>Professor</div>
      </div>
    </div>"""

    _SEL = {"card": "div.row", "name": "div.dir-name a",
            "link": "div.dir-name a", "title": "div.position",
            "department_field": "div.school"}

    def test_parse_reads_per_card_department(self):
        from bs4 import BeautifulSoup
        people = fg._parse_cards(BeautifulSoup(self._HTML, "html.parser"),
                                 self._SEL, "https://x.edu/directory")
        by_name = {p["name"]: p for p in people}
        assert by_name["Ada Prof"]["department"] == "School of Public Policy"
        # HTML entity in the field is decoded to text.
        assert by_name["Lee Prof"]["department"] == "School of Writing, Literature & Film"
        # A card missing the field yields an empty override (falls back downstream).
        assert by_name["Kim Prof"]["department"] == ""

    def test_normalize_prefers_card_department_over_config(self):
        dept = {"short": "CLA", "name": "College of Liberal Arts", "majors": []}
        school = {"school_slug": "oregonstate", "source": "oregonstate_faculty",
                  "organization": "Oregon State University", "location": "Corvallis, OR",
                  "id_prefix": "oregonstate", "audience": "unknown", "work_auth_notes": ""}
        spec = fg.faculty("Ada Prof", url="https://x.edu/directory/ada",
                          department="School of Public Policy")
        rec = fg._normalize(school, dept, spec)
        assert rec["department"] == "School of Public Policy"
        # Absent per-card department → config umbrella name is kept.
        spec2 = fg.faculty("Kim Prof", url="https://x.edu/directory/kim")
        assert fg._normalize(school, dept, spec2)["department"] == "College of Liberal Arts"

    def test_normalize_department_map_rewrites_and_drops(self):
        dept = {"short": "CLA", "name": "College of Liberal Arts", "majors": [],
                "department_map": {"SPP": "School of Public Policy"}}
        school = {"school_slug": "oregonstate", "source": "oregonstate_faculty",
                  "organization": "Oregon State University", "location": "Corvallis, OR",
                  "id_prefix": "oregonstate", "audience": "unknown", "work_auth_notes": ""}
        spec = fg.faculty("Ada Prof", url="https://x.edu/a", department="SPP")
        assert fg._normalize(school, dept, spec)["department"] == "School of Public Policy"
        # An unmapped raw value falls back to the umbrella name.
        spec2 = fg.faculty("Lee Prof", url="https://x.edu/l", department="Unknown Unit")
        assert fg._normalize(school, dept, spec2)["department"] == "College of Liberal Arts"


class TestColumbiaHistoryCrossListing:
    """Columbia History's directory lists faculty other departments hold, each
    with a letter after the name; the page's legend reads them as East Asian
    Languages and Cultures (E), Barnard History (B) and other schools or
    departments (O). The letter is not part of the name and the person is not
    History's, but the id hashes the name as listed, so it stays."""

    _HTML = """<ul>
      <li class="cmed_list_view_item"><p class="cmed_list_view_title">
        <a href="/person/example-ada"><b>Example, Ada</b></a></p>
        <span class="cmed_list_view_position">Professor of History</span></li>
      <li class="cmed_list_view_item"><p class="cmed_list_view_title">
        <a href="/person/sample-bo"><b>Sample, Bo (E)</b></a></p>
        <span class="cmed_list_view_position">Professor, East Asian Languages and Cultures</span></li>
      <li class="cmed_list_view_item"><p class="cmed_list_view_title">
        <a href="/person/fixture-cy"><b>Fixture, Cy (O)</b></a></p>
        <span class="cmed_list_view_position">Professor of Economics</span></li>
      <li class="cmed_list_view_item"><p class="cmed_list_view_title">
        <a href="/person/mockup-di"><b>Mockup, Di (B)</b></a></p>
        <span class="cmed_list_view_position">Professor of History</span></li>
      <li class="cmed_list_view_item"><p class="cmed_list_view_title">
        <a href="/person/testcase-ed"><b>Testcase, Ed (Eddie)</b></a></p>
        <span class="cmed_list_view_position">Associate Professor of History</span></li>
    </ul>"""

    @classmethod
    def _records(cls):
        from bs4 import BeautifulSoup

        from src.collectors.schools import columbia_faculty
        dept = next(d for d in columbia_faculty.SCHOOL["departments"] if d["short"] == "HIST")
        cfg = dept["scrape"]
        people = fg._parse_cards(BeautifulSoup(cls._HTML, "html.parser"), cfg["selectors"],
                                 cfg["url"], cfg.get("ladder_filter"), cfg.get("name_flip"))
        return {r["pi_name"]: r for p in people
                if (r := fg._normalize(columbia_faculty.SCHOOL, dept, p))}

    @staticmethod
    def _id(listed_name):
        import hashlib
        return "faculty-columbia-hist-" + hashlib.md5(
            f"HIST-{listed_name}".encode()).hexdigest()[:8]

    def test_a_marked_name_shows_without_its_letter_and_keeps_its_id(self):
        recs = self._records()
        assert set(recs) == {"Ada Example", "Bo Sample", "Cy Fixture", "Di Mockup",
                             "Ed (Eddie) Testcase"}
        assert {n: r["id"] for n, r in recs.items()} == {
            "Ada Example": self._id("Ada Example"),
            "Bo Sample": self._id("Bo (E) Sample"),
            "Cy Fixture": self._id("Cy (O) Fixture"),
            "Di Mockup": self._id("Di (B) Mockup"),
            "Ed (Eddie) Testcase": self._id("Ed (Eddie) Testcase"),
        }

    def test_a_marked_row_names_no_department(self):
        from src.evidence import faculty_profile_summary_fields, render_faculty_profile_summary
        recs = self._records()
        assert {n: r["department"] for n, r in recs.items()} == {
            "Ada Example": "Department of History", "Bo Sample": "", "Cy Fixture": "",
            "Di Mockup": "", "Ed (Eddie) Testcase": "Department of History"}
        bo = recs["Bo Sample"]
        # The page's own fact: the History faculty page lists the person.
        assert bo["description_raw"].startswith(
            "Faculty research profile for Professor, East Asian Languages and Cultures "
            "Bo Sample, listed on the Department of History's faculty page at "
            "Columbia University.")
        assert "History" not in bo["title"]
        assert "HIST" not in bo["title"]
        assert recs["Ada Example"]["description_raw"].startswith(
            "Faculty research profile for Professor of History Ada Example in the "
            "Department of History at Columbia University.")
        assert render_faculty_profile_summary(faculty_profile_summary_fields(bo)).startswith(
            "Faculty research profile for Bo Sample at Columbia University.")
        # Where the row was read is still the History directory.
        assert bo["metadata"]["notes"] == (
            "Curated from Department of History faculty directory (Columbia University)")
        assert recs["Ada Example"]["title"] == "Prof. Ada Example — HIST"

    def test_a_marked_row_gets_no_lab_type(self):
        # Nothing on a marked row says what field the person works in: no
        # department, no research text. An unmarked History row is humanities.
        from backend.data_loader import _sanitize_opportunity
        from src.recommender.cold_email import _detect_lab_type
        recs = self._records()
        assert {n: _detect_lab_type(_sanitize_opportunity(r)) for n, r in recs.items()} == {
            "Ada Example": "humanities", "Bo Sample": None, "Cy Fixture": None,
            "Di Mockup": None, "Ed (Eddie) Testcase": "humanities"}

    def test_notes_name_the_department_a_card_gives(self):
        dept = {"short": "SCI", "name": "College of Science", "majors": []}
        rec = fg._normalize(SCHOOL, dept, {"name": "Ada Example", "title": "Professor",
                                           "department": "Department of Chemistry"})
        assert rec["department"] == "Department of Chemistry"
        assert rec["metadata"]["notes"] == (
            f"Curated from Department of Chemistry faculty directory ({SCHOOL['organization']})")


class TestProfileCoreFieldEnrich:
    """Link-list directories (UCSD Literature/Theatre): title/email/ladder all
    live on the profile page; the ``always`` flag runs the pass without the
    OFE_ENRICH_PROFILES env gate and ``ladder_recheck`` gates after titles exist."""

    _LISTING = """<div><h1>Faculty</h1><div class='row'>
      <a href='/people/faculty/ada.html'>Prof, Ada</a>
      <a href='/people/faculty/lee.html'>Lect, Lee</a>
    </div></div>"""

    def _run(self, monkeypatch):
        from bs4 import BeautifulSoup
        profiles = {
            "https://x.edu/people/faculty/ada.html": (
                "<h1>Ada Prof</h1>"
                "<header class='hd'><p class='subhead'>Professor</p></header>"
                "<article class='ct'><li class='email'>"
                "<a href='mailto:ada@x.edu'>e</a></li></article>"),
            "https://x.edu/people/faculty/lee.html": (
                "<h1>Lee Lect</h1>"
                "<header class='hd'><p class='subhead'>Senior Continuing Lecturer"
                "</p></header><article class='ct'><li class='email'>"
                "<a href='mailto:lee@x.edu'>e</a></li></article>"),
        }
        import src.collectors.ucb_common as ucb_common
        monkeypatch.setattr(
            ucb_common, "fetch_soup",
            lambda url, **k: BeautifulSoup(self._LISTING, "html.parser")
            if "faculty/index" in url else BeautifulSoup(profiles[url], "html.parser"))
        dept = {"short": "LIT", "scrape": {
            "url": "https://x.edu/people/faculty/index.html",
            "selectors": {"card": "div.row > a", "name": ":self", "link": ":self"},
            "name_flip": True,
            "profile_enrich": {
                "always": True,
                "title_selector": "header.hd p.subhead",
                "email_selector": "article.ct li.email a[href^='mailto:']",
                "ladder_recheck": {"require": r"\bprofessor\b",
                                   "drop": r"\blecturer|\bemerit"},
            },
        }}
        return dept

    def test_profile_pass_fills_title_email_and_ladder_gates(self, monkeypatch):
        dept = self._run(monkeypatch)
        people = fg._scrape_directory(dept)
        assert [p["name"] for p in people] == ["Ada Prof"]
        assert people[0]["title"] == "Professor"
        assert people[0]["email"] == "ada@x.edu"

    def test_a_stored_persons_card_whose_profile_did_not_load_is_identity_loss(self, monkeypatch):
        # The gate asks for a rank and the card prints none: on a read where the
        # profile does not load, the card is turned away without being judged.
        from bs4 import BeautifulSoup

        import src.collectors.ucb_common as ucb_common
        dept = {**self._run(monkeypatch), "name": "Department of Literature", "majors": [],
                "id_names": {"Lee Lect": "Lee A. Lect"}}
        dept["scrape"]["profile_enrich"]["ladder_recheck"]["require_present"] = True
        profiles = {"ada.html": "<h1>Ada Prof</h1><header class='hd'><p class='subhead'>Professor</p></header>",
                    "lee.html": "<h1>Lee Lect</h1><header class='hd'><p class='subhead'>Coordinator</p></header>"}
        school = {"school_slug": "x", "source": "x_faculty", "organization": "X University",
                  "id_prefix": "x", "location": "Somewhere", "departments": [dept]}
        lee = f"faculty-x-{fg._id_tail('LIT', 'Lee A. Lect')}"

        def loss(stored, down=()):
            monkeypatch.setattr(
                ucb_common, "fetch_soup",
                lambda url, **k: BeautifulSoup(self._LISTING, "html.parser") if "faculty/index" in url
                else None if url.rsplit("/", 1)[-1] in down
                else BeautifulSoup(profiles[url.rsplit("/", 1)[-1]], "html.parser"))
            ledger: dict = {}
            with fg.run_start_ids(frozenset(stored)):
                rows = fg.fetch_and_normalize(school, deep=True, unit_ledger=ledger)
            assert [r["pi_name"] for r in rows] == ["Ada Prof"]
            return ledger["lit"]["coverage"]["identity_match_failures"]

        assert loss({lee}, down={"lee.html"}) == 1
        # A card the corpus holds no row for is nobody the unit could retire.
        assert loss(set(), down={"lee.html"}) == 0
        # A profile that loads and states no rank was judged.
        assert loss({lee}) == 0


class TestJsonDirPostAndMaps:
    def test_post_field_filters_and_title_map(self, monkeypatch):
        """UCSD-Math shape: POST-only HR feed, job codes, class/status gates."""
        payload = [
            {"employee_preferred_first_name_current": "Ada",
             "employee_preferred_last_name_current": "Lovelace",
             "employee_class": "Academic: Faculty", "employee_status": "Active",
             "job_code": "001200", "identity_email_address_current": "ada@x.edu"},
            {"employee_preferred_first_name_current": "Ret",
             "employee_preferred_last_name_current": "Ired",
             "employee_class": "Academic: Faculty", "employee_status": "Retired",
             "job_code": "001100", "identity_email_address_current": "ri@x.edu"},
            {"employee_preferred_first_name_current": "Sta",
             "employee_preferred_last_name_current": "Ffer",
             "employee_class": "Staff", "employee_status": "Active",
             "job_code": "007700", "identity_email_address_current": "st@x.edu"},
        ]

        class _Resp:
            def raise_for_status(self): pass
            def json(self): return payload

        posts = {}

        def _post(url, data=None, headers=None, timeout=None):
            posts["data"] = data
            return _Resp()

        monkeypatch.setattr("requests.post", _post)
        monkeypatch.setattr("requests.get",
                            lambda *a, **k: (_ for _ in ()).throw(AssertionError("GET used")))
        dept = {"short": "MATH", "json_dir": {
            "url": "https://soeapp.x.edu/tools/eah/department.php",
            "method": "post", "data": {"department_code[]": "000212"},
            "name_fields": ["employee_preferred_first_name_current",
                            "employee_preferred_last_name_current"],
            "title_field": "job_code",
            "title_map": {"001100": "Professor", "001200": "Associate Professor"},
            "email_field": "identity_email_address_current",
            "field_filters": [
                {"field": "employee_class", "include": r"^Academic: Faculty$"},
                {"field": "employee_status", "exclude": r"Retired|Terminated"},
                {"field": "job_code", "include": r"^(001100|001200)$"},
            ]}}
        people = fg._fetch_json_dir(dept)
        assert posts["data"] == {"department_code[]": "000212"}
        assert [p["name"] for p in people] == ["Ada Lovelace"]
        assert people[0]["title"] == "Associate Professor"


class TestResearchJoinEmailKey:
    def test_email_keyed_join_fills_research(self, monkeypatch):
        """UCSD-Math shape: export feed keyed by work email."""
        page = ('[{"field_work_email":"ada@x.edu","view_node_1":"/p/ada",'
                '"field_primary_research_area":"Statistics"}]')

        class _Resp:
            text = page
            def raise_for_status(self): pass

        monkeypatch.setattr("requests.get", lambda *a, **k: _Resp())
        dept = {"short": "MATH", "research_join": {
            "url": "https://x.edu/export", "key": "email",
            "item_re": (r'"field_work_email":\s*"(?P<key>[^"]+)"[^{}]*?'
                        r'"field_primary_research_area":\s*"(?P<areas>[^"]+)"')}}
        specs = [fg.faculty("Ada Lovelace", email="ADA@x.edu"),
                 fg.faculty("No Match", email="nm@x.edu")]
        fg._apply_research_join(dept, specs)
        assert specs[0]["research_areas"] == "Statistics"
        assert not specs[1]["research_areas"]


class TestLinklessDirectoryDedup:
    def test_linkless_directory_is_not_collapsed_to_one(self, monkeypatch):
        """A directory with no per-person profile link (each card's only "link"
        is a shared listing route) must NOT collapse to a single record: every
        card stores the department's listing URL, and the joint-appointment
        URL de-dup ignores that shared listing URL."""
        from bs4 import BeautifulSoup
        html = """
        <div class="card"><div class="nm">Ada Lovelace</div><div class="rk">Professor</div></div>
        <div class="card"><div class="nm">Alan Turing</div><div class="rk">Professor</div></div>
        <div class="card"><div class="nm">Grace Hopper</div><div class="rk">Professor</div></div>
        """
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        listing = "https://stat.example.edu/faculty/"
        school = {
            "school_slug": "ex", "source": "ex_faculty", "id_prefix": "ex",
            "organization": "Example U", "location": "Anytown", "audience": "unknown",
            "departments": [{
                "short": "STAT", "name": "Statistics", "majors": ["Statistics"],
                "scrape": {"url": listing,
                           "selectors": {"card": "div.card", "name": ".nm", "title": ".rk"}},
            }],
        }
        recs = fg.fetch_and_normalize(school, deep=True)
        assert sorted(r["pi_name"] for r in recs) == ["Ada Lovelace", "Alan Turing", "Grace Hopper"]
        assert all(r["url"] == listing for r in recs)  # listing URL kept, not blanked


# --- University of Washington config (live-scraped, no network in tests) ----

class TestUWConfig:
    def test_uw_config_valid(self):
        from src.collectors.schools.uw_faculty import SCHOOL as UW
        assert fg.validate(UW) == []

    def test_uw_registered_in_source_defaults_and_faculty_sources(self):
        from src.collectors.schools.uw_faculty import SCHOOL as UW
        assert SOURCE_DEFAULTS[UW["source"]] == ("uw", "unknown")
        assert UW["source"] in FACULTY_SOURCES

    def test_uw_every_department_has_a_live_source(self):
        from src.collectors.schools.uw_faculty import SCHOOL as UW
        for dept in UW["departments"]:
            has_scrape = dept.get("scrape", {}).get("selectors", {}).get("card")
            has_api = dept.get("api", {}).get("type") == "wp"
            has_f180 = bool(dept.get("faculty180", {}).get("base"))
            assert has_scrape or has_api or has_f180, dept["short"]


class TestGatechConfig:
    def test_gatech_config_valid(self):
        from src.collectors.schools.gatech_faculty import SCHOOL as GT
        assert fg.validate(GT) == []

    def test_gatech_registered(self):
        from src.collectors.schools.gatech_faculty import SCHOOL as GT
        assert SOURCE_DEFAULTS[GT["source"]] == ("gatech", "unknown")
        assert GT["source"] in FACULTY_SOURCES

    def test_gatech_coc_paginates(self):
        from src.collectors.schools.gatech_faculty import SCHOOL as GT
        cs = next(d for d in GT["departments"] if d["short"] == "CS")
        assert cs["scrape"].get("paginate", {}).get("param") == "page"


class TestStanfordConfig:
    def test_stanford_config_valid(self):
        from src.collectors.schools.stanford_faculty import SCHOOL as SF
        assert fg.validate(SF) == []

    def test_stanford_registered(self):
        from src.collectors.schools.stanford_faculty import SCHOOL as SF
        assert SOURCE_DEFAULTS[SF["source"]] == ("stanford", "unknown")
        assert SF["source"] in FACULTY_SOURCES

    def test_stanford_every_department_has_a_live_source(self):
        from src.collectors.schools.stanford_faculty import SCHOOL as SF
        for dept in SF["departments"]:
            has_scrape = bool(dept.get("scrape", {}).get("selectors", {}).get("card"))
            has_api = bool(dept.get("api", {}).get("base"))  # Law = WordPress REST
            assert has_scrape or has_api, dept["short"]


class TestUTexasConfig:
    def test_utexas_config_valid(self):
        from src.collectors.schools.utexas_faculty import SCHOOL as UT
        assert fg.validate(UT) == []

    def test_utexas_registered(self):
        from src.collectors.schools.utexas_faculty import SCHOOL as UT
        assert SOURCE_DEFAULTS[UT["source"]] == ("utexas", "unknown")
        assert UT["source"] in FACULTY_SOURCES

    def test_utexas_cs_extracts_research_groups(self):
        from src.collectors.schools.utexas_faculty import SCHOOL as UT
        cs = next(d for d in UT["departments"] if d["short"] == "CS")
        assert cs["scrape"]["selectors"].get("research")


class TestWiscConfig:
    def test_wisc_config_valid(self):
        from src.collectors.schools.wisc_faculty import SCHOOL as W
        assert fg.validate(W) == []

    def test_wisc_registered(self):
        from src.collectors.schools.wisc_faculty import SCHOOL as W
        assert SOURCE_DEFAULTS[W["source"]] == ("wisc", "unknown")
        assert W["source"] in FACULTY_SOURCES


class TestUCLAConfig:
    def test_ucla_config_valid(self):
        from src.collectors.schools.ucla_faculty import SCHOOL as U
        assert fg.validate(U) == []

    def test_ucla_registered(self):
        from src.collectors.schools.ucla_faculty import SCHOOL as U
        assert SOURCE_DEFAULTS[U["source"]] == ("ucla", "unknown")
        assert U["source"] in FACULTY_SOURCES

    def test_ucla_every_department_has_a_live_source(self):
        from src.collectors.schools.ucla_faculty import SCHOOL as U
        for dept in U["departments"]:
            if "api" in dept:
                assert dept["api"]["type"] == "wp", dept["short"]
                assert dept["api"]["base"].startswith("https://"), dept["short"]
            elif "ajax" in dept:
                assert dept["ajax"]["type"] == "seas", dept["short"]
                assert dept["ajax"]["department"], dept["short"]
            else:
                assert dept["scrape"]["selectors"].get("card"), dept["short"]


class TestFullCoverageEngineAdditions:
    """Engine capabilities added for the UW full-coverage expansion."""

    def test_strip_pronouns_drops_trailing_clause_only(self):
        assert fg._strip_pronouns("Laura E Frantz she,her") == "Laura E Frantz"
        assert fg._strip_pronouns("Jonika Hash - she, her") == "Jonika Hash"
        assert fg._strip_pronouns("X Y (they/them)") == "X Y"
        # a real name is never touched
        assert fg._strip_pronouns("Christopher Hees") == "Christopher Hees"
        assert fg._strip_pronouns("Sarah Theimer") == "Sarah Theimer"

    def test_field_filter_keeps_home_department_cards(self, monkeypatch):
        """A flat grid mixes home-department faculty with cross-listed affiliates
        that carry a clean 'Professor' title; field_filter gates on the per-card
        department field, and an empty field counts as home (kept)."""
        from bs4 import BeautifulSoup
        html = """
        <div class="c"><a class="n" href="/p/a">Home One</a><span class="dept">Microbiology</span></div>
        <div class="c"><a class="n" href="/p/b">Away Two</a><span class="dept">Department of Pediatrics</span></div>
        <div class="c"><a class="n" href="/p/c">Home Three</a><span class="dept"></span></div>
        """
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        dept = {"short": "MICRO", "scrape": {
            "url": "https://micro.x.edu/faculty",
            "selectors": {"card": "div.c", "name": ".n", "link": ".n"},
            "field_filter": {"selector": ".dept", "exclude": r"pediatric|harvard|surgery"},
        }}
        names = [p["name"] for p in fg._scrape_directory(dept)]
        assert names == ["Home One", "Home Three"]  # away affiliate dropped, blank kept

    def test_wp_api_category_exclude_and_meta_fields(self, monkeypatch):
        """category_exclude prunes a person double-tagged Faculty+Emeritus; rank +
        email are read off the WP meta box."""
        records = [
            {"title": {"rendered": "Pat Active"}, "link": "https://x.edu/p/pat/",
             "people-group": [84], "meta_box": {"job_title": "Teaching Professor",
                                                 "email_address": "pat@x.edu"}},
            {"title": {"rendered": "Em Retired"}, "link": "https://x.edu/p/em/",
             "people-group": [84, 99], "meta_box": {"job_title": "Professor"}},
        ]
        monkeypatch.setattr(fg, "_wp_get_json",
                            lambda url, **_kw: records if "page=1" in url else [])
        dept = {"short": "COM", "api": {
            "type": "wp", "base": "https://x.edu", "post_type": "person",
            "category_include": {"people-group": [84]},
            "category_exclude": {"people-group": [99]},
            "meta_title_field": "job_title", "meta_email_field": "email_address",
        }}
        people = fg._fetch_wp_api(dept)
        assert [p["name"] for p in people] == ["Pat Active"]  # emeritus excluded
        assert people[0]["title"] == "Teaching Professor"
        assert people[0]["email"] == "pat@x.edu"

    def test_wp_api_acf_fields_and_ladder_filter(self, monkeypatch):
        """acf_fields walks a dotted path into the ACF block (UGA Terry keeps
        rank at job_titles[0].position.title and a plain acf.email); the same
        ladder gate as the scrape path then drops non-ladder ranks — Terry
        tags lecturers `faculty` too, so the taxonomy alone can't."""
        records = [
            {"title": {"rendered": "Amin Shiri"}, "link": "https://x.edu/d/amin/",
             "employee-type": [4],
             "acf": {"email": "amin@x.edu", "job_titles": [
                 {"position": {"title": "Assistant Professor"}}]}},
            {"title": {"rendered": "Lex Lecturer"}, "link": "https://x.edu/d/lex/",
             "employee-type": [4],
             "acf": {"email": "lex@x.edu", "job_titles": [
                 {"position": {"title": "Senior Lecturer"}}]}},
            {"title": {"rendered": "No Acf"}, "link": "https://x.edu/d/na/",
             "employee-type": [4], "acf": {"email": "", "job_titles": []}},
        ]
        monkeypatch.setattr(fg, "_wp_get_json",
                            lambda url, **_kw: records if "page=1" in url else [])
        dept = {"short": "TERRY", "api": {
            "type": "wp", "base": "https://x.edu", "post_type": "directory",
            "category_include": {"employee-type": [4]},
            "acf_fields": {"title": "job_titles.0.position.title", "email": "email"},
            "ladder_filter": {"drop": r"lecturer|emerit|adjunct"},
        }}
        people = fg._fetch_wp_api(dept)
        assert [p["name"] for p in people] == ["Amin Shiri", "No Acf"]
        assert people[0]["title"] == "Assistant Professor"
        assert people[0]["email"] == "amin@x.edu"
        # ACF miss leaves the rank unknown (W11) — never raises, never fabricates.
        assert people[1]["title"] == ""
        assert people[1]["email"] is None

    def test_faculty180_paginates_filters_and_keeps_ladder(self, monkeypatch):
        """faculty180 reads the admin-ajax users feed, drops non-ladder by rank,
        and builds first+last names."""
        pages = {
            "1": {"users": [
                {"pid": 1, "firstname": "Ada", "lastname": "Real", "rank": "Professor",
                 "email": "ada@x.edu", "slug": "ada-real"},
                {"pid": 2, "firstname": "Em", "lastname": "Past", "rank": "Professor Emeritus",
                 "email": "em@x.edu", "slug": "em-past"},
            ]},
            "2": {"users": []},
        }

        class _Resp:
            def __init__(self, page): self._page = page
            def raise_for_status(self): pass
            def json(self): return pages.get(self._page, {"users": []})

        monkeypatch.setattr("requests.post",
                            lambda *a, **k: _Resp(k.get("data", {}).get("searchpage", "1")))
        dept = {"short": "NURS", "faculty180": {
            "base": "https://nursing.x.edu", "per_page": 2,
            "ladder_filter": {"require": r"profess", "drop": r"emerit"},
        }}
        people = fg._fetch_faculty180(dept)
        assert [p["name"] for p in people] == ["Ada Real"]  # emeritus dropped
        assert people[0]["url"] == "https://nursing.x.edu/person/1-ada-real/"
        assert people[0]["email"] == "ada@x.edu"

    def test_faculty180_degrades_without_block(self):
        assert fg._fetch_faculty180({"short": "X"}) == []


class TestNameCleaners:
    def test_strip_credentials(self):
        assert fg._strip_credentials("Frank Alber, PhD") == "Frank Alber"
        assert fg._strip_credentials("Jane Doe, MD, MPH") == "Jane Doe"
        assert fg._strip_credentials("Anne Marie, RN") == "Anne Marie"
        # professional fellowship/licensure acronyms after the degree (pharmacy/
        # nursing/medical directories) — an unknown trailing acronym must not
        # block the whole strip.
        assert fg._strip_credentials("Jamie C. Barner, Ph.D., FAACP, FAPhA") == "Jamie C. Barner"
        assert fg._strip_credentials("Travis J. Carlson, Pharm.D., BCPS") == "Travis J. Carlson"
        assert fg._strip_credentials("Noël Busch-Armendariz, Ph.D., LMSW, MSSW") == "Noël Busch-Armendariz"
        # hyphenated board-certification suffixes (nursing/medical): "ACNS-BC", "FNP-BC"
        assert fg._strip_credentials("Élise Knudsen, PhD, RN, ACNS-BC") == "Élise Knudsen"
        assert fg._strip_credentials("Jane Doe, DNP, FNP-BC") == "Jane Doe"
        # a hyphenated surname is not a credential
        assert fg._strip_credentials("Anne Lopez-Garcia") == "Anne Lopez-Garcia"
        # a real two-part name with an internal comma is not a credential
        assert fg._strip_credentials("Garcia, Maria") == "Garcia, Maria"
        assert fg._strip_credentials("Christopher Hees") == "Christopher Hees"
        # generational suffix is not a credential (handled by _flip_name)
        assert fg._strip_credentials("Martin Luther King, Jr.") == "Martin Luther King, Jr."

    def test_flip_name_handles_generational_suffix(self):
        assert fg._flip_name("Little, Jr., Arthur L.") == "Arthur L. Little Jr."
        assert fg._flip_name("Smith, Arthur, III") == "Arthur Smith III"
        assert fg._flip_name("Zhou, Hong") == "Hong Zhou"  # plain still works


class TestCleanKeywordsBareNav:
    def test_drops_bare_nav_junk_word(self):
        # A curated keyword list that scraped in a bare "Research" tag drops it
        # but keeps the real areas; a multi-word phrase is never touched.
        person = {"keywords": ["Sustainability", "High Performance Buildings", "Research"]}
        assert fg._clean_keywords(person) == ["Sustainability", "High Performance Buildings"]

    def test_keeps_broad_but_real_field(self):
        # "Design"/"Theory" are broad but real research fields — NOT nav junk.
        person = {"keywords": ["Design", "Theory", "People"]}
        assert fg._clean_keywords(person) == ["Design", "Theory"]

    def test_multiword_with_nav_token_kept(self):
        person = {"keywords": ["Water Resources", "Research Methods"]}
        assert fg._clean_keywords(person) == ["Water Resources", "Research Methods"]


class TestUchicagoConfig:
    def test_uchicago_config_valid(self):
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        assert fg.validate(UC) == []

    def test_uchicago_registered(self):
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        assert SOURCE_DEFAULTS[UC["source"]] == ("uchicago", "unknown")
        assert UC["source"] in FACULTY_SOURCES

    def test_uchicago_every_department_has_a_live_source(self):
        """33 scrape directories (incl. Booth via headless render) + 9 live
        json_dir feeds (Chemistry's own Pantheon API + the eight BSD depts on
        the shared Referer-gated endpoint). No curated seeds remain — every
        department resolves to a live source, or it's a wiring bug."""
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        scraped = {d["short"] for d in UC["departments"] if d.get("scrape", {}).get("selectors", {}).get("card")}
        json_dir = {d["short"] for d in UC["departments"] if d.get("json_dir")}
        curated = {d["short"] for d in UC["departments"] if d.get("faculty")}
        assert scraped == {"CS", "STAT", "MATH", "PHYS", "ASTRO", "ECON", "PSYCH", "PME",
                           "SOC", "POLISCI", "HIST", "ANTHRO", "HDEV",
                           "PHIL", "ENGL", "LING", "GEOS",
                           "HARRIS", "LAW", "CROWN", "DIV", "BOOTH",
                           "CLAS", "CMLT", "EALC", "RLL", "SLAV", "SALC", "CMS",
                           "MUSI", "TAPS", "ARTH", "DOVA"}
        assert json_dir == {"CHEM", "ECEV", "NEURO", "HG", "MGCB", "BMB",
                            "OBA", "PBHS", "MICRO"}
        assert curated == set()  # curated seeds fully migrated to live json_dir
        for d in UC["departments"]:
            assert d["short"] in scraped or d["short"] in json_dir, d["short"]

    def test_uchicago_booth_uses_networkidle_render(self):
        """Booth's Coveo grid populates only after late XHRs — it must render
        (headless) and wait for networkidle, not a fixed settle that grabs 0."""
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        booth = next(d for d in UC["departments"] if d["short"] == "BOOTH")
        assert booth["scrape"]["render"] is True
        assert booth["scrape"]["render_wait"] == "networkidle"

    def test_uchicago_bsd_json_dir_uses_referer_primary_and_link_list(self):
        """The BSD feed is shared + Referer-gated + lists joint appointments; the
        config must send a Referer, key on the PRIMARY department (index 0), and
        pull the stable profiles.uchicago.edu link from the websites list."""
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        micro = next(d for d in UC["departments"] if d["short"] == "MICRO")
        jd = micro["json_dir"]
        assert jd["headers"]["Referer"].startswith("https://")
        assert jd["filter_index"] == 0 and jd["filter_value"] == "Microbiology"
        assert jd["link_list"]["match_value"] == "Research Network Profile"
        assert jd["research_field"] == "interests[]"

    def test_uchicago_dova_section_filter_is_exact_faculty(self):
        """DoVA groups Faculty / Associate Faculty / Teaching Fellows / Emeritus
        under sibling <h3>s; the filter must anchor ^faculty$ so the adjacent
        'Associate Faculty' and 'Visual Arts Teaching Fellows' groups don't leak."""
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        dova = next(d for d in UC["departments"] if d["short"] == "DOVA")
        assert dova["scrape"]["section_filter"] == {"heading": "h3", "include": r"^faculty$"}

    def test_uchicago_paginated_views_carry_page_param(self):
        """The Drupal Views depts (Econ/Psych + the five SSD bio-* views + the
        four professional schools) paginate via ?page=N."""
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        for short in ("ECON", "PSYCH", "SOC", "POLISCI", "HIST", "ANTHRO", "HDEV",
                      "HARRIS", "LAW", "CROWN", "DIV"):
            dept = next(d for d in UC["departments"] if d["short"] == short)
            assert dept["scrape"]["paginate"]["param"] == "page", short

    def test_uchicago_philosophy_slices_core_faculty_section(self):
        """Philosophy's single page lists Core/Affiliated/Emeritus under sibling
        <h3> headings; the section_filter keeps only the Core Faculty group."""
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        phil = next(d for d in UC["departments"] if d["short"] == "PHIL")
        assert phil["scrape"]["section_filter"] == {"heading": "h3", "include": r"core faculty"}

    def test_uchicago_family_b_tile_selectors(self):
        """The Humanities profile-tile variant reads the name from h2.info and
        title/email from field--name-field-* divs (distinct from the bio-* views)."""
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        engl = next(d for d in UC["departments"] if d["short"] == "ENGL")
        sel = engl["scrape"]["selectors"]
        assert sel["name"] == "h2.info > a > span"
        assert sel["title"] == "div.field--name-field-person-faculty-title"

    def test_uchicago_psd_mixitup_fixture_parses_and_ladder_filters(self, monkeypatch):
        """The four PSD departments share one MixItUp CMS: <li class="mix
        <role>"> cards, name in the h3 span, rank in the h3 b. The role class
        scopes the card selector (emeriti carry "emeriti-faculty", never
        "faculty") and stray emeritus *titles* inside .faculty are dropped by
        the title filter."""
        from bs4 import BeautifulSoup
        html = """
        <ul>
          <li class="mix faculty"><a href="/people/profile/matthew-stephens/">
            <div class="people_content"><h3><span>Matthew Stephens</span>
            <b>Chair, Ralph W. Gerard Professor</b></h3></div></a></li>
          <li class="mix faculty"><a href="/people/profile/old-timer/">
            <div class="people_content"><h3><span>Old Timer</span>
            <b>Professor Emeritus</b></h3></div></a></li>
          <li class="mix emeriti-faculty"><a href="/people/profile/gone-emerita/">
            <div class="people_content"><h3><span>Gone Emerita</span>
            <b>Professor</b></h3></div></a></li>
        </ul>
        """
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(html, "html.parser"))
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        stat = next(d for d in UC["departments"] if d["short"] == "STAT")
        people = fg._scrape_directory(stat)
        assert [p["name"] for p in people] == ["Matthew Stephens"]
        assert people[0]["url"] == "https://stat.uchicago.edu/people/profile/matthew-stephens/"

    def test_uchicago_bsd_json_dir_primary_link_keywords_and_chair(self, monkeypatch):
        """Drive the MICRO json_dir over a fake shared-BSD payload (no network):
        the primary-appointment filter keeps department[0]=="Microbiology" and
        drops a record whose Microbiology appointment is secondary; the chair
        (title "Chair") survives the drop-only rank filter; interests[] become
        keywords; and link_list resolves the profiles.uchicago.edu URL."""
        class _Resp:
            status_code = 200
            def raise_for_status(self): pass
            def json(self):
                return {"data": [
                    {"firstName": "Tatyana", "lastName": "Golovkina", "title": "Professor",
                     "department": ["Microbiology"], "interests": ["viruses", "bacteria"],
                     "websites": [{"name": "Research Network Profile",
                                   "url": "https://profiles.uchicago.edu/profiles/profile/37082"}]},
                    {"firstName": "Dom", "lastName": "Chair", "title": "Chair",
                     "department": ["Microbiology"], "interests": ["pathogenesis"],
                     "websites": [{"name": "Research Network Profile",
                                   "url": "https://profiles.uchicago.edu/profiles/profile/1"}]},
                    {"firstName": "Cross", "lastName": "Listed", "title": "Professor",
                     "department": ["Medicine", "Microbiology"], "interests": ["x"],
                     "websites": []},
                    {"firstName": "Em", "lastName": "Past", "title": "Professor Emeritus",
                     "department": ["Microbiology"], "interests": [], "websites": []},
                ]}
        monkeypatch.setattr("requests.get", lambda *a, **k: _Resp())
        # The feed's host shuts every crawler out; lifted here to test the parser.
        from src.collectors import ucb_common
        monkeypatch.delitem(ucb_common.ROBOTS_RULES, "bsd-data.prod.uchicago.edu", raising=False)
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        micro = next(d for d in UC["departments"] if d["short"] == "MICRO")
        people = fg._fetch_json_dir(micro)
        names = {p["name"] for p in people}
        assert "Tatyana Golovkina" in names          # primary Microbiology
        assert "Dom Chair" in names                   # chair kept (drop-only filter)
        assert "Cross Listed" not in names            # secondary appt excluded
        assert "Em Past" not in names                 # emeritus dropped
        golovkina = next(p for p in people if p["name"] == "Tatyana Golovkina")
        assert golovkina["url"] == "https://profiles.uchicago.edu/profiles/profile/37082"
        assert golovkina["keywords"] == ["viruses", "bacteria"]

    def test_uchicago_chemistry_json_dir_link_base_join(self, monkeypatch):
        """Chemistry's feed carries a relative pathAlias; link_base joins it onto
        the department host, and interests[] land as keywords."""
        class _Resp:
            status_code = 200
            def raise_for_status(self): pass
            def json(self):
                return {"data": [
                    {"fullName": "Paul Alivisatos", "title": "Distinguished Service Professor",
                     "pathAlias": "/paul-alivisatos",
                     "interests": ["Materials Chemistry", "Physical Chemistry"]},
                ]}
        monkeypatch.setattr("requests.get", lambda *a, **k: _Resp())
        # The feed's host shuts every crawler out; lifted here to test the parser.
        from src.collectors import ucb_common
        monkeypatch.delitem(ucb_common.ROBOTS_RULES, "live-ucchem.pantheonsite.io", raising=False)
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        chem = next(d for d in UC["departments"] if d["short"] == "CHEM")
        people = fg._fetch_json_dir(chem)
        assert people[0]["name"] == "Paul Alivisatos"
        assert people[0]["url"] == "https://chemistry.uchicago.edu/paul-alivisatos"
        assert people[0]["keywords"] == ["Materials Chemistry", "Physical Chemistry"]

    def test_uchicago_bsd_id_is_deterministic(self):
        """The dept+name id scheme is stable (same person ⇒ same id every run),
        so a re-scrape upserts rather than duplicating (SOP §E)."""
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        micro = next(d for d in UC["departments"] if d["short"] == "MICRO")
        spec = fg.faculty("Tatyana Golovkina", title="Professor")
        a = fg._normalize(UC, micro, spec)
        b = fg._normalize(UC, micro, spec)
        assert a["id"] == b["id"] == "faculty-uchicago-micro-42a25379"

    def test_id_names_keeps_the_id_a_stored_name_minted(self):
        """A page that now writes a stored person's name another way keeps that
        person's row: the id hashes the stored name, the row shows today's."""
        from src.collectors.schools.uchicago_faculty import SCHOOL as UC
        micro = next(d for d in UC["departments"] if d["short"] == "MICRO")
        renamed = {**micro, "id_names": {"Tatyana A. Golovkina": "Tatyana Golovkina"}}
        rec = fg._normalize(UC, renamed, fg.faculty("Tatyana A. Golovkina", title="Professor"))
        assert rec["id"] == "faculty-uchicago-micro-42a25379"
        assert rec["pi_name"] == "Tatyana A. Golovkina"
        other = fg._normalize(UC, renamed, fg.faculty("Jane Roe", title="Professor"))
        assert other["id"] == fg._normalize(UC, micro, fg.faculty("Jane Roe"))["id"]


class TestUciConfig:
    def test_uci_config_valid(self):
        from src.collectors.schools.uci_faculty import SCHOOL as UCI
        assert fg.validate(UCI) == []

    def test_uci_registered(self):
        from src.collectors.schools.uci_faculty import SCHOOL as UCI
        assert SOURCE_DEFAULTS[UCI["source"]] == ("uci", "unknown")
        assert UCI["source"] in FACULTY_SOURCES

    def test_uci_engineering_shares_one_selector_set(self):
        """The six Samueli departments reuse the OmniUpdate showcase-card selectors."""
        from src.collectors.schools.uci_faculty import SCHOOL as UCI
        eng = [d for d in UCI["departments"]
               if d.get("directory_url", "").startswith("https://engineering.uci.edu/dept/")]
        assert {d["short"] for d in eng} == {"EECS", "MAE", "BME", "CBE", "CEE", "MSE"}
        cards = {d["scrape"]["selectors"]["card"] for d in eng}
        assert cards == {'div.showcase-grid:has(a[href*="/directory/"])'}

    def test_uci_socsci_field_filter_anchors_on_primary_department(self):
        """The shared social-sciences table concatenates the primary department
        with research-center names; the filter must anchor on 'Department of X'."""
        from src.collectors.schools.uci_faculty import SCHOOL as UCI
        poli = next(d for d in UCI["departments"] if d["short"] == "POLISCI")
        assert poli["scrape"]["field_filter"]["include"].startswith(r"^\s*Department of")

    def test_uci_depth_humanities_bio_professional_added(self):
        """Depth expansion: Bio-Sci central pages, Humanities T1 cards, Merage,
        and the cp-dir professional schools are all registered."""
        from src.collectors.schools.uci_faculty import SCHOOL as UCI
        shorts = {d["short"] for d in UCI["departments"]}
        for s in ("MBB", "NBB", "DCB", "EEB", "HIST", "PHIL", "ARTH", "CLAS",
                  "FMS", "MERAGE", "PUBHLTH", "PHARM", "NURS"):
            assert s in shorts, s

    def test_uci_bio_uses_central_server_rendered_pages(self):
        """Bio depts must scrape the central www.bio.uci.edu pages (server-
        rendered), not the JS-only dept subdomains."""
        from src.collectors.schools.uci_faculty import SCHOOL as UCI
        for s in ("MBB", "NBB", "DCB", "EEB"):
            dept = next(d for d in UCI["departments"] if d["short"] == s)
            assert dept["scrape"]["url"].startswith("https://www.bio.uci.edu/academics/faculty/"), s
            assert not dept["scrape"].get("render")  # server-rendered, no headless needed

    def test_uci_merage_extracts_rank_via_title_re(self):
        """Merage's static table has no rank field — title_re must capture the
        rank from the row text so _LADDER can drop emeriti/lecturers."""
        from src.collectors.schools.uci_faculty import SCHOOL as UCI
        mer = next(d for d in UCI["departments"] if d["short"] == "MERAGE")
        assert mer["scrape"]["selectors"].get("title_re")
        assert "emerit" in mer["scrape"]["ladder_filter"]["drop"]

    def test_uci_hard_depts_added(self):
        """ICS Informatics/Statistics (incomplete-TLS hosts, fetched via the
        engine's InCommon bundle) + the Humanities WYSIWYG core-faculty pages."""
        from src.collectors.schools.uci_faculty import SCHOOL as UCI
        shorts = {d["short"] for d in UCI["departments"]}
        for s in ("INFO", "STAT", "ENGL", "COMPLIT", "EALC", "ELS"):
            assert s in shorts, s

    def test_uci_humanities_wysiwyg_anchors_on_name_paragraph(self):
        """The T2 pages have no card element — the card must anchor on the name
        <p> that carries both a <strong> name and a mailto, or it grabs prose."""
        from src.collectors.schools.uci_faculty import SCHOOL as UCI
        engl = next(d for d in UCI["departments"] if d["short"] == "ENGL")
        assert engl["scrape"]["selectors"]["card"] == "p:has(strong):has(a[href^='mailto:'])"
        assert engl["scrape"]["selectors"]["name"] == "strong"


class TestUcsbConfig:
    def test_ucsb_config_valid(self):
        from src.collectors.schools.ucsb_faculty import SCHOOL as UCSB
        assert fg.validate(UCSB) == []

    def test_ucsb_registered(self):
        from src.collectors.schools.ucsb_faculty import SCHOOL as UCSB
        assert SOURCE_DEFAULTS[UCSB["source"]] == ("ucsb", "unknown")
        assert UCSB["source"] in FACULTY_SOURCES

    def test_ucsb_unfiltered_pages_carry_strict_ladder_filter(self):
        """Family C all-people pages (polsci/soc/chem/math) list grad students and
        emeriti — each must ship a ladder_filter or it pollutes the corpus."""
        from src.collectors.schools.ucsb_faculty import SCHOOL as UCSB
        for short in ("POLSCI", "SOC", "CHEM", "MATH", "MATSCI"):
            dept = next(d for d in UCSB["departments"] if d["short"] == short)
            assert dept["scrape"].get("ladder_filter"), short

    def test_ucsb_depth_humanities_arts_added(self):
        """Depth expansion: the Humanities & Fine Arts + ethnic-studies block
        (Family B) and the custom-theme depts are all registered."""
        from src.collectors.schools.ucsb_faculty import SCHOOL as UCSB
        shorts = {d["short"] for d in UCSB["departments"]}
        for s in ("PHIL", "ARTHI", "LING", "GLOBAL", "CHICST", "BLKST", "THDA",
                  "FRIT", "ASAM", "GEOL", "ENGL", "HIST", "EALCS", "TMP",
                  "MUS", "FAMST", "FEMST"):
            assert s in shorts, s

    def test_ucsb_famB_and_profile_email_depts_use_the_shared_selectors(self):
        """Every Family-B / no-listing-email dept scrapes name+rank off the
        people-profiles theme and backfills email from the profile page (gated)."""
        from src.collectors.schools.ucsb_faculty import SCHOOL as UCSB
        for short in ("PHIL", "ARTHI", "LING", "THDA", "MUS", "FAMST", "FEMST"):
            dept = next(d for d in UCSB["departments"] if d["short"] == short)
            assert dept["scrape"]["profile_enrich"]["email_selector"] == "a[href^='mailto:']", short
            assert dept["scrape"].get("ladder_filter"), short


class TestBoulderConfig:
    def test_boulder_config_valid(self):
        from src.collectors.schools.boulder_faculty import SCHOOL as BOULDER
        assert fg.validate(BOULDER) == []

    def test_boulder_registered(self):
        from src.collectors.schools.boulder_faculty import SCHOOL as BOULDER
        assert SOURCE_DEFAULTS[BOULDER["source"]] == ("boulder", "unknown")
        assert BOULDER["source"] in FACULTY_SOURCES

    def test_boulder_every_dept_gates_the_vivo_role_sections(self):
        """Every CU Experts dept page lists the roster in role-grouped h3
        sections ("faculty administrative position" / "faculty position" /
        "other researchers and staff") — each dept must keep only the anchored
        faculty-position section AND ladder-filter the loose-text ranks
        (Adjoint/clinical/visiting ride the same section)."""
        from src.collectors.schools.boulder_faculty import SCHOOL as BOULDER
        for dept in BOULDER["departments"]:
            sf = dept["scrape"].get("section_filter")
            assert sf and sf["include"] == r"^faculty position$", dept["short"]
            assert dept["scrape"].get("ladder_filter"), dept["short"]

    def test_boulder_vivo_cards_parse(self):
        """Representative CU Experts markup: the section gate keeps only the
        faculty-position rows, the last-comma title_re extracts the loose-text
        rank, name_flip un-inverts "Last, First", and the ladder gate drops the
        Adjoint/Lecturer rows and the rank-less row (whose mis-captured first
        name never matches the professor require-gate)."""
        from bs4 import BeautifulSoup

        from src.collectors.schools.boulder_faculty import SCHOOL as BOULDER
        html = """
        <ul><li class="subclass"><h3>faculty administrative position</h3>
          <ul class="subclass-property-list">
            <li><a href="/display/fisid_1" title="person name">Evans, John A</a>, Chair</li>
          </ul></li>
        <li class="subclass"><h3>faculty position</h3>
          <ul class="subclass-property-list">
            <li><a href="/display/fisid_1" title="person name">Evans, John A</a>, Associate Professor</li>
            <li><a href="/display/fisid_2" title="person name">Baker, Daniel N</a>, Professor Adjoint (Academic)</li>
            <li><a href="/display/fisid_3" title="person name">Allred, Aaron</a>, Lecturer</li>
            <li><a href="/display/fisid_4" title="person name">Doe, Jane</a></li>
            <li><a href="/display/fisid_5" title="person name">Frew, Eric W</a>, Professor</li>
          </ul></li>
        <li class="subclass"><h3>other researchers and staff</h3>
          <ul class="subclass-property-list">
            <li><a href="/display/fisid_6" title="person name">Smith, Bob</a>, Research Associate</li>
          </ul></li></ul>
        """
        scrape = BOULDER["departments"][0]["scrape"]
        people = fg._parse_cards(
            BeautifulSoup(html, "html.parser"), scrape["selectors"],
            "https://experts.colorado.edu/display/deptid_10318",
            ladder_filter=scrape["ladder_filter"], name_flip=True,
            section_filter=scrape["section_filter"])
        assert [(p["name"], p["title"]) for p in people] == [
            ("John A Evans", "Associate Professor"),
            ("Eric W Frew", "Professor"),
        ]
        assert people[0]["url"] == "https://experts.colorado.edu/display/fisid_1"


class TestNameLastSplitCells:
    def test_two_cell_name_is_joined(self, monkeypatch):
        """UCI Chemistry's Drupal table splits the name across a first-name and a
        last-name cell; the engine joins them via the ``name_last`` selector."""
        from bs4 import BeautifulSoup
        html = """<table><tbody>
          <tr class='odd'>
            <td class='first'>Ioan</td><td class='last'>Andricioaei</td>
            <td class='title'>Professor</td>
            <td class='email'>andricio@uci.edu</td>
            <td class='pos'>Faculty</td>
          </tr>
          <tr class='even'>
            <td class='first'>Retta</td><td class='last'>Retired</td>
            <td class='title'>Professor Emeritus</td>
            <td class='email'>rr@uci.edu</td>
            <td class='pos'>Emeritus Faculty</td>
          </tr>
        </tbody></table>"""
        soup = BeautifulSoup(html, "html.parser")
        people = fg._parse_cards(soup, {
            "card": "tr.odd, tr.even",
            "name": "td.first", "name_last": "td.last",
            "title": "td.title", "email": "td.email",
        }, "https://x.edu/", ladder_filter={"require": r"\bprofessor\b", "drop": r"\bemerit"})
        assert [p["name"] for p in people] == ["Ioan Andricioaei"]
        assert people[0]["email"] == "andricio@uci.edu"


class TestMergePreservesRecentWorks:
    def _record(self, **overrides):
        rec = {
            "id": "umich-eng-jane-roe",
            "source": "umich_faculty",
            "source_type": "faculty_research",
            "school": "umich",
            "pi_name": "Jane Roe",
            "department": "Mechanical Engineering",
            "keywords": ["soft robotics", "grippers"],
            "title": "Research with Prof. Jane Roe — ME (soft robotics, grippers)",
            "url": "https://me.umich.edu/jane-roe",
            "metadata": {"first_seen_at": "2026-01-01T00:00:00Z"},
        }
        rec.update(overrides)
        return rec

    def test_equally_rich_rescrape_keeps_recent_works(self, tmp_path, monkeypatch):
        """metadata.recent_works is run-once OpenAlex enrichment no scrape can
        reproduce, and the merge replaces metadata wholesale — so it must be
        carried even when the richer-gate does NOT fire (equal keywords)."""
        import json as _json

        works = [{"title": "Soft Robotic Grippers for Fruit Harvesting", "year": 2026}]
        committed = self._record()
        committed["metadata"]["recent_works"] = works
        pf = tmp_path / "opportunities.json"
        pf.write_text(_json.dumps([committed]))
        monkeypatch.setattr("src.collectors.ucb_common.PROCESSED_FILE", pf)

        added, updated = fg.merge_into_processed([self._record()])
        assert (added, updated) == (0, 1)
        saved = _json.loads(pf.read_text())
        assert len(saved) == 1
        assert saved[0]["metadata"]["recent_works"] == works
        assert saved[0]["metadata"]["first_seen_at"] == "2026-01-01T00:00:00Z"

    def test_keyword_richer_rescrape_updates_keywords_but_keeps_works(
        self, tmp_path, monkeypatch,
    ):
        import json as _json

        works = [{"title": "Soft Robotic Grippers for Fruit Harvesting", "year": 2026}]
        committed = self._record()
        committed["metadata"]["recent_works"] = works
        pf = tmp_path / "opportunities.json"
        pf.write_text(_json.dumps([committed]))
        monkeypatch.setattr("src.collectors.ucb_common.PROCESSED_FILE", pf)

        richer = self._record(
            keywords=["soft robotics", "grippers", "haptics"],
            title="Research with Prof. Jane Roe — ME (soft robotics, grippers, haptics)",
        )
        fg.merge_into_processed([richer])
        saved = _json.loads(pf.read_text())[0]
        assert saved["keywords"] == ["soft robotics", "grippers", "haptics"]
        assert saved["metadata"]["recent_works"] == works


def test_a_unit_listing_an_archived_row_again_brings_it_back_live_without_its_pointer(tmp_path, monkeypatch):
    # Guard (holds before the pointer rule too): the merge replaces the stored
    # metadata of a row its unit lists again, the inactive state with it.
    import json as _json

    stored = _fac_rec("drop", school="testu", pi_name="Avery Sample", dept="Computing",
                      url="https://cs.testu.edu/people/asample", keywords=["optics"], is_active=False)
    stored["metadata"].update(first_seen_at="2026-09-01", deactivated_at="2026-11-06",
                              deactivation_reason=fg.DUPLICATE_REASON, duplicate_of="keep")
    fresh = _fac_rec("drop", school="testu", pi_name="Avery Sample", dept="Computing",
                     url="https://cs.testu.edu/people/asample", keywords=["optics"])
    fresh["metadata"]["first_seen_at"] = "2026-11-13"
    pf = tmp_path / "opportunities.json"
    pf.write_text(_json.dumps([stored]))
    monkeypatch.setattr("src.collectors.ucb_common.PROCESSED_FILE", pf)

    fg.merge_into_processed([fresh])
    (saved,) = _json.loads(pf.read_text())
    assert saved["metadata"] == {"is_active": True, "first_seen_at": "2026-09-01"}


class TestFreshmanNotLockedOut:
    def test_directory_contact_does_not_invent_year_eligibility(self):
        """A directory proves who a faculty member is, not which class years
        they are currently recruiting. Unknown stays neutral; only a real
        posting may narrow or affirm year eligibility."""
        school = {"source": "x_faculty", "organization": "X", "location": "X",
                  "school_slug": "uw", "work_auth_notes": "", "id_prefix": "x"}
        rec = fg._normalize(school, {"name": "Dept of Widgets", "short": "WID"},
                            {"name": "Jane Q. Researcher", "link": "https://x.edu/jane"})
        assert rec["eligibility"]["preferred_year"] == ["unknown"]
        assert rec["application"]["application_effort"] == "unknown"
        assert rec["eligibility"]["citizenship_required"] is None
        assert rec["on_campus"] is None
        assert rec["eligibility"]["skills_required"] == []
        assert rec["eligibility"]["skills_preferred"] == []
        assert rec["eligibility"]["work_auth_notes"] == ""


# --- Additive identity provenance (W7a) --------------------------------------

class TestIdentityProvenance:
    """Provenance annotates where a record's fields were extracted; it is never
    a condition for keeping them. A person spec without hints (legacy path,
    un-tagged collector) must normalize byte-identically to the historical
    output — email included."""

    def _dept(self):
        return SCHOOL["departments"][0]

    def test_no_hints_produces_historical_metadata(self):
        person = {"name": "Grace Hopper", "url": "https://x.edu/p/hopper",
                  "title": "Professor", "email": "ghopper@x.edu"}
        opp = fg._normalize(SCHOOL, self._dept(), person)
        assert opp["contact_email"] == "ghopper@x.edu"
        assert opp["metadata"]["curated"] is True
        assert "verification_scope" not in opp["metadata"]
        assert "email_source" not in opp["metadata"]

    def test_hints_copied_into_metadata(self):
        person = {"name": "Grace Hopper", "url": "https://x.edu/p/hopper",
                  "title": "Professor", "email": "ghopper@x.edu",
                  "_verification_scope": "profile", "_email_source": "profile_page"}
        opp = fg._normalize(SCHOOL, self._dept(), person)
        assert opp["contact_email"] == "ghopper@x.edu"
        assert opp["metadata"]["verification_scope"] == "profile"
        assert opp["metadata"]["email_source"] == "profile_page"

    def test_bogus_scope_hint_ignored(self):
        person = {"name": "Grace Hopper", "url": "https://x.edu/p/hopper",
                  "title": "Professor", "email": "ghopper@x.edu",
                  "_verification_scope": "trust_me"}
        opp = fg._normalize(SCHOOL, self._dept(), person)
        assert "verification_scope" not in opp["metadata"]

    def test_curated_seeds_tagged_curated(self, recs):
        assert all(r["metadata"]["verification_scope"] == "curated" for r in recs)
        assert all(r["metadata"]["last_verified"] is None and r["metadata"]["last_seen_at"] is None for r in recs)
        # and the curated tag never leaks the internal hint key into records
        assert all("_verification_scope" not in r for r in recs)

    def test_directory_sighting_of_a_seed_survives_offline_reruns(self, monkeypatch, tmp_path):
        import json

        from src.collectors import ucb_common

        person = {"name": "Grace Hopper", "url": "https://x.edu/hopper", "title": "Professor"}
        dept = {"name": "Engineering", "short": "ENG", "directory_url": "https://x.edu/eng", "faculty": [person]}
        school = {**SCHOOL, "departments": [dept]}
        saved = tmp_path / "opportunities.json"
        saved.write_text("[]")
        monkeypatch.setattr(ucb_common, "PROCESSED_FILE", saved)
        monkeypatch.setattr(fg, "_scrape_directory", lambda _: [person.copy()])
        [live] = fg.fetch_and_normalize(school, deep=True)
        assert live["metadata"]["last_verified"] is None
        seen = live["metadata"]["last_seen_at"]
        assert seen and live["metadata"]["listing_seen_on_source"] is True
        fg.merge_into_processed([live])

        for _ in range(2):
            [fallback] = fg.fetch_and_normalize(school, deep=False)
            fg.merge_into_processed([fallback])
            [stored] = json.loads(saved.read_text())
            assert stored["metadata"]["listing_seen_on_source"] is True
            assert stored["metadata"]["last_seen_at"] == seen
            assert stored["metadata"]["last_verified"] is None

        # Older curated rows carry the run clock with no sighting evidence.
        del stored["metadata"]["listing_seen_on_source"]
        stored["metadata"]["last_verified"] = seen
        saved.write_text(json.dumps([stored]))
        [fallback] = fg.fetch_and_normalize(school, deep=False)
        fg.merge_into_processed([fallback])
        [stored] = json.loads(saved.read_text())
        assert stored["metadata"]["last_seen_at"] is None
        assert stored["metadata"]["last_verified"] is None

        # A directory URL now naming a different professor cannot date the seed.
        monkeypatch.setattr(fg, "_scrape_directory", lambda _: [{**person, "name": "Jane Doe"}])
        [mismatch] = fg.fetch_and_normalize(school, deep=True)
        assert mismatch["metadata"]["last_seen_at"] is None

    def test_committed_file_is_a_seed_until_a_live_source_names_the_person(self, monkeypatch, tmp_path):
        import json

        from src.collectors import ucb_common

        person = {"name": "Grace Hopper", "url": "https://example.edu/hopper", "title": "Professor"}
        snapshot = tmp_path / "snapshot.json"
        snapshot.write_text(json.dumps([person]))
        dept = {"name": "School of Medicine", "short": "SOM", "directory_url": "https://example.edu/faculty",
                "json_dir": {"file": str(snapshot), "harvested_on": "2026-07-26",
                             "name_fields": ["name"], "link_field": "url"}}
        school = {**SCHOOL, "source": "jhu_faculty", "id_prefix": "jhu", "departments": [dept]}
        [row] = fg.fetch_and_normalize(school, deep=True)
        assert row["metadata"]["verification_scope"] == "curated"
        # Read on the day the file was harvested, and seen listed by no run since.
        assert row["metadata"]["last_verified"] == "2026-07-26"
        assert row["metadata"]["last_seen_at"] is None
        assert "listing_seen_on_source" not in row["metadata"]

        old = {**row, "metadata": {**row["metadata"], "verification_scope": "directory",
                                  "last_seen_at": "2026-11-15", "last_verified": "2026-11-15"}}
        corpus = tmp_path / "opportunities.json"
        corpus.write_text(json.dumps([old]))
        monkeypatch.setattr(ucb_common, "PROCESSED_FILE", corpus)
        fg.merge_into_processed([row])
        [saved] = json.loads(corpus.read_text())
        assert saved["metadata"]["last_seen_at"] is None
        assert saved["metadata"]["last_verified"] == "2026-07-26"

        # The same person in the config seed and in the file is still one offline source.
        [duplicate] = fg.fetch_and_normalize({**school, "departments": [{**dept, "faculty": [person]}]}, deep=True)
        assert duplicate["metadata"]["last_seen_at"] is None

        # A live directory that replaces the archived feed establishes a new, genuine sighting.
        monkeypatch.setattr(fg, "_fetch_json_dir", lambda *args: [person.copy()])
        [live] = fg.fetch_and_normalize(school, deep=True)
        assert live["metadata"]["verification_scope"] == "directory"
        assert live["metadata"]["listing_seen_on_source"] is True
        assert live["metadata"]["last_seen_at"] == live["metadata"]["last_verified"]

    def test_the_units_read_from_a_file_are_the_ones_whose_config_names_a_file(self, monkeypatch):
        from src.collectors.schools import jhu_faculty, northwestern_faculty
        from src.evidence import legacy_file_roster

        assert fg.file_roster_units() == {
            "jhu_faculty": {"faculty-jhu-bsph": "2026-07-10", "faculty-jhu-som": "2026-07-26"},
            "northwestern_faculty": {"faculty-northwestern-feinberg": "2026-07-10",
                                     "faculty-northwestern-kellogg": "2026-07-10"},
        }
        live = next(d for d in northwestern_faculty.SCHOOL["departments"] if not d.get("json_dir"))
        row_id = f"faculty-northwestern-{live['short'].lower()}-0123abcd"
        assert legacy_file_roster("jhu_faculty", "faculty-jhu-bsph-0123abcd")
        assert not legacy_file_roster("northwestern_faculty", row_id)
        assert not legacy_file_roster("northwestern_faculty", "faculty-northwestern-kellogg-notahash")
        assert not legacy_file_roster("jhu_faculty", "faculty-northwestern-kellogg-0123abcd")

        # Moving a unit onto a file, or off one, is a config edit and nothing else.
        som = next(d for d in jhu_faculty.SCHOOL["departments"] if d["short"] == "SOM")
        monkeypatch.setitem(live, "json_dir", {"file": "data/faculty_seeds/x.json", "harvested_on": "2027-01-15"})
        monkeypatch.setitem(som, "json_dir", {**som["json_dir"], "file": None, "url": "https://example.edu/api"})
        fg.file_roster_units.cache_clear()
        try:
            assert legacy_file_roster("northwestern_faculty", row_id)
            assert not legacy_file_roster("jhu_faculty", "faculty-jhu-som-0123abcd")
        finally:
            monkeypatch.undo()
            fg.file_roster_units.cache_clear()

    def test_seed_configs_not_mutated_by_harvest(self):
        dept = SCHOOL["departments"][0]
        before = [dict(p) for p in dept["faculty"]]
        fg.fetch_and_normalize(SCHOOL, deep=False)
        assert dept["faculty"] == before  # copies were tagged, not the config

    def test_merge_faculty_fields_carries_email_with_its_provenance(self):
        survivor = {"contact_email": None, "metadata": {}}
        loser = {"contact_email": "ada@x.edu",
                 "metadata": {"email_source": "profile_page"}}
        fg._merge_faculty_fields(survivor, loser)
        assert survivor["contact_email"] == "ada@x.edu"
        assert survivor["metadata"]["email_source"] == "profile_page"

    def test_merge_faculty_fields_adopts_provenance_less_email(self):
        # Legacy emails without provenance are first-class forever.
        survivor = {"contact_email": "", "metadata": {}}
        loser = {"contact_email": "legacy@x.edu", "metadata": {}}
        fg._merge_faculty_fields(survivor, loser)
        assert survivor["contact_email"] == "legacy@x.edu"
        assert "email_source" not in survivor["metadata"]

    def test_merge_faculty_fields_never_clears_surviving_email(self):
        # The anti-gating invariant: a survivor's provenance-less email is
        # kept, never wiped for lacking a stamp.
        survivor = {"contact_email": "keep@x.edu", "metadata": {}}
        loser = {"contact_email": "other@x.edu",
                 "metadata": {"email_source": "profile_page"}}
        fg._merge_faculty_fields(survivor, loser)
        assert survivor["contact_email"] == "keep@x.edu"
        assert "email_source" not in survivor["metadata"]

    def test_profile_enrich_stamps_scope_and_email_source(self, monkeypatch):
        monkeypatch.setattr(fg, "_enrich_profile", lambda url, enr, **_kwargs:
                            ("", "robotics", [], "ada@x.edu", True))
        people = [{"name": "Ada", "url": "https://x.edu/p/ada"}]
        out = fg._apply_profile_enrich(
            people, {"always": True, "email_selector": ".email"})
        assert out[0]["email"] == "ada@x.edu"
        assert out[0]["_email_source"] == "profile_page"
        assert out[0]["_verification_scope"] == "profile"

    def test_profile_enrich_failed_fetch_stamps_nothing(self, monkeypatch):
        monkeypatch.setattr(fg, "_enrich_profile", lambda url, enr, **_kwargs:
                            ("", "", [], None, False))
        people = [{"name": "Ada", "url": "https://x.edu/p/ada",
                   "email": "kept@x.edu"}]
        out = fg._apply_profile_enrich(
            people, {"always": True, "email_selector": ".email"})
        assert out[0]["email"] == "kept@x.edu"
        assert "_verification_scope" not in out[0]
        assert "_email_source" not in out[0]

    def test_http_200_denial_page_is_not_profile_verification(
        self,
        monkeypatch,
    ):
        from bs4 import BeautifulSoup

        from src.collectors import ucb_common

        denial = BeautifulSoup(
            "<html><title>Access denied</title>"
            "<body>Please enable JavaScript and verify you are human.</body></html>",
            "html.parser",
        )
        monkeypatch.setattr(ucb_common, "fetch_soup", lambda *_a, **_k: denial)

        result = fg._enrich_profile(
            "https://x.edu/p/ada",
            {"email_selector": ".email"},
            expected_name="Ada Lovelace",
        )

        assert result == ("", "", [], None, False)

    def test_long_login_overlay_invalidates_all_profile_fields_and_ttl(
        self,
        monkeypatch,
    ):
        from bs4 import BeautifulSoup

        from src.collectors import ucb_common

        filler = "substantive faculty biography " * 100
        page = BeautifulSoup(
            "<html><h1>Ada Lovelace</h1>"
            "<div class='position'>Professor</div>"
            '<a class="email" href="mailto:ada@x.edu">ada@x.edu</a>'
            "<div class='research'>Robotics</div>"
            f"<p>{filler}</p>"
            "<div class='overlay'>"
            "JavaScript is required to view this page"
            "</div></html>",
            "html.parser",
        )
        monkeypatch.setattr(ucb_common, "fetch_soup", lambda *_a, **_k: page)

        result = fg._enrich_profile(
            "https://x.edu/p/ada",
            {
                "title_selector": ".position",
                "email_selector": ".email",
                "research_selector": ".research",
            },
            expected_name="Ada Lovelace",
        )

        assert len(page.get_text(" ", strip=True)) > 1200
        assert result == ("", "", [], None, False)

    def test_decorated_wrong_identity_invalidates_all_profile_fields_and_ttl(
        self,
        monkeypatch,
    ):
        from bs4 import BeautifulSoup

        from src.collectors import ucb_common

        suffix = (
            "Distinguished Chair in Computational Science, Electrical Systems, "
            "Applied Mathematics, Biomedical Innovation, and Public Policy, "
            "Department of Advanced Interdisciplinary Engineering"
        )
        page = BeautifulSoup(
            "<html><title>Ada Lovelace | Faculty</title>"
            f"<h1>Grace Hopper | {suffix}</h1>"
            "<div class='position'>Professor</div>"
            '<a class="email" href="mailto:grace@x.edu">grace@x.edu</a>'
            "<div class='research'>Compilers</div></html>",
            "html.parser",
        )
        monkeypatch.setattr(ucb_common, "fetch_soup", lambda *_a, **_k: page)

        result = fg._enrich_profile(
            "https://x.edu/p/ada",
            {
                "title_selector": ".position",
                "email_selector": ".email",
                "research_selector": ".research",
            },
            expected_name="Ada Lovelace",
        )

        assert len(page.h1.get_text(" ", strip=True)) > 80
        assert result == ("", "", [], None, False)

    @pytest.mark.parametrize(
        "html",
        [
            (
                "<html><title>Authentication required</title>"
                "<h1>Sign in</h1><p>Sign in to view Ada Lovelace</p>"
                '<a class="email" href="mailto:support@x.edu">support</a>'
                "</html>"
            ),
            (
                "<html><h1>Grace Hopper</h1>"
                '<a class="email" href="mailto:grace@x.edu">grace@x.edu</a>'
                "</html>"
            ),
        ],
    )
    def test_wrong_identity_invalidates_extracted_profile_fields(
        self,
        monkeypatch,
        html,
    ):
        from bs4 import BeautifulSoup

        from src.collectors import ucb_common

        page = BeautifulSoup(html, "html.parser")
        monkeypatch.setattr(ucb_common, "fetch_soup", lambda *_a, **_k: page)

        result = fg._enrich_profile(
            "https://x.edu/p/ada",
            {"email_selector": ".email"},
            expected_name="Ada Lovelace",
        )

        assert result == ("", "", [], None, False)

    def test_structured_matching_identity_can_verify_profile(
        self,
        monkeypatch,
    ):
        from bs4 import BeautifulSoup

        from src.collectors import ucb_common

        page = BeautifulSoup(
            "<html><h1>Ada Lovelace</h1>"
            '<a class="email" href="mailto:ada@x.edu">ada@x.edu</a></html>',
            "html.parser",
        )
        monkeypatch.setattr(ucb_common, "fetch_soup", lambda *_a, **_k: page)

        result = fg._enrich_profile(
            "https://x.edu/p/ada",
            {"email_selector": ".email"},
            expected_name="Ada Lovelace",
        )

        assert result == ("", "", [], "ada@x.edu", True)


class TestRenderBudget:
    """A per-URL wall-clock budget across render attempts. The 2026-08-07
    scheduled run spent ~11 minutes per unresolved carey.jhu.edu page (3
    goto+settle+selector rounds); the budget stops RETRYING once spent —
    attempt 1 always runs."""

    def _fake_playwright(self, sys_modules_setter, goto_calls):
        import types

        class _Page:
            def goto(self, *a, **k):
                goto_calls.append(1)

            def wait_for_timeout(self, ms):
                pass

            def wait_for_selector(self, *a, **k):
                raise RuntimeError("no cards")

            def content(self):
                return "<html><body><p>challenge shell</p></body></html>"

        class _Context:
            def new_page(self):
                return _Page()

        class _Browser:
            def new_context(self, **k):
                return _Context()

            def close(self):
                pass

        class _Chromium:
            def launch(self, **k):
                return _Browser()

        class _P:
            chromium = _Chromium()

        class _SyncPW:
            def __enter__(self):
                return _P()

            def __exit__(self, *a):
                return False

        pw_pkg = types.ModuleType("playwright")
        pw_sync = types.ModuleType("playwright.sync_api")
        pw_sync.sync_playwright = lambda: _SyncPW()
        pw_pkg.sync_api = pw_sync
        sys_modules_setter("playwright", pw_pkg)
        sys_modules_setter("playwright.sync_api", pw_sync)

    def test_zero_budget_stops_after_first_attempt(self, monkeypatch):
        import sys

        from src.collectors.faculty_graph import _render_soup

        calls: list[int] = []
        self._fake_playwright(
            lambda name, mod: monkeypatch.setitem(sys.modules, name, mod), calls,
        )
        soup = _render_soup(
            "https://example.edu/dir", expect_selector=".card", total_budget_s=0,
        )
        assert soup is None
        assert len(calls) == 1, "an exhausted budget must not retry the render"

    def test_default_budget_still_retries_three_times(self, monkeypatch):
        import sys

        from src.collectors.faculty_graph import _render_soup

        calls: list[int] = []
        self._fake_playwright(
            lambda name, mod: monkeypatch.setitem(sys.modules, name, mod), calls,
        )
        soup = _render_soup("https://example.edu/dir", expect_selector=".card")
        assert soup is None
        assert len(calls) == 3


class TestInRunDedupKeepsAStoredPersonsRow:
    """The school-wide dedup emits one row per address and profile link, the
    first unit's. When that row would be minted this run and a later unit reads
    a row whose id the corpus already holds, the stored row is emitted with
    this run's read instead: otherwise it reads as absent from its own unit and
    is retired though its page still lists the person. The row left out still
    counts as observed by its unit, but not toward its unit's row count."""

    _SCHOOL = {"school_slug": "x", "source": "x_faculty", "organization": "X University",
               "id_prefix": "x", "location": "Somewhere"}
    _CC = fg.faculty("Casey Placeholder", title="Professor", url="https://x.edu/cc/casey")

    def _run(self, aa, bb, stored=()):
        depts = [{"short": short, "name": f"Department of {short}", "majors": [], "faculty": people}
                 for short, people in (("AA", [aa]), ("BB", [bb]), ("CC", [self._CC]))]
        school = {**self._SCHOOL, "departments": depts}
        ids = {short.lower(): fg._normalize(school, dept, dict(dept["faculty"][0]))["id"]
               for short, dept in zip(("AA", "BB", "CC"), depts, strict=True)}
        ledger: dict = {}
        with fg.run_start_ids(frozenset(ids[u] for u in stored)):
            rows = fg.fetch_and_normalize(school, unit_ledger=ledger)
        return rows, ledger, ids

    @staticmethod
    def _pair(shared):
        aa = fg.faculty("Avery Sample", title="Professor", url="https://x.edu/aa/avery-sample",
                        email="asample@x.edu")
        bb = fg.faculty("Avery Sample", title="Professor",
                        url="https://x.edu/" + ("bb" if shared == "email" else "aa") + "/avery-sample",
                        email="asample@x.edu" if shared == "email" else None)
        return aa, bb

    @pytest.mark.parametrize("shared", ["email", "profile_link"])
    def test_a_stored_row_read_later_is_emitted_over_one_minted_earlier(self, shared):
        rows, ledger, ids = self._run(*self._pair(shared), stored=("bb", "cc"))
        assert [r["id"] for r in rows] == [ids["bb"], ids["cc"]]
        assert rows[0]["department"] == "Department of BB"
        assert (ledger["bb"]["observed_entity_ids"], ledger["bb"]["observed_count"]) == ([ids["bb"]], 1)
        # The left-out row: still observed by its unit, no longer counted.
        assert (ledger["aa"]["observed_entity_ids"], ledger["aa"]["observed_count"]) == ([ids["aa"]], 0)
        assert ledger["aa"]["observed_identities"] == [["url", "x.edu/aa/avery-sample"]]

    @pytest.mark.parametrize("shared", ["email", "profile_link"])
    def test_a_row_minted_later_is_observed_by_its_unit_but_not_counted(self, shared):
        rows, ledger, ids = self._run(*self._pair(shared), stored=("aa", "cc"))
        assert [r["id"] for r in rows] == [ids["aa"], ids["cc"]]
        bb = ledger["bb"]
        assert (bb["observed_entity_ids"], bb["observed_count"], bb["parse_status"]) == (
            [ids["bb"]], 0, "zero_rows")
        expected = "x.edu/bb/avery-sample" if shared == "email" else "x.edu/aa/avery-sample"
        assert bb["observed_identities"] == [["url", expected]]

    @pytest.mark.parametrize("stored", [("aa", "bb", "cc"), ()], ids=["both_stored", "neither_stored"])
    def test_otherwise_the_first_units_row_is_emitted_and_the_other_unobserved(self, stored):
        # Guard: as before this rule.
        rows, ledger, ids = self._run(*self._pair("email"), stored=stored)
        assert [r["id"] for r in rows] == [ids["aa"], ids["cc"]]
        assert (ledger["bb"]["observed_entity_ids"], ledger["bb"]["observed_count"]) == ([], 0)
        assert (ledger["aa"]["observed_entity_ids"], ledger["aa"]["observed_count"]) == ([ids["aa"]], 1)

    def test_the_replacing_row_takes_over_the_link_of_the_row_it_replaced(self):
        # A third unit links the person's first profile only: its row is left
        # to the stored row now holding that link, and observed by its unit.
        aa, bb = self._pair("email")
        cc = fg.faculty("Avery Sample", title="Professor", url="https://x.edu/aa/avery-sample")
        depts = [{"short": s, "name": f"Department of {s}", "majors": [], "faculty": [p]}
                 for s, p in (("AA", aa), ("BB", bb), ("CC", cc))]
        school = {**self._SCHOOL, "departments": depts}
        ids = {d["short"].lower(): fg._normalize(school, d, dict(d["faculty"][0]))["id"] for d in depts}
        ledger: dict = {}
        with fg.run_start_ids(frozenset({ids["bb"]})):
            rows = fg.fetch_and_normalize(school, unit_ledger=ledger)
        assert [r["id"] for r in rows] == [ids["bb"]]
        assert (ledger["cc"]["observed_entity_ids"], ledger["cc"]["observed_count"]) == ([ids["cc"]], 0)

    def test_a_row_replaced_on_its_own_page_is_observed_once(self):
        # One page lists the person under two links with one address: the
        # stored card read second takes the place of the one read first.
        school = {**self._SCHOOL, "departments": [{"short": "AA", "name": "Department of AA", "majors": [],
                                                   "faculty": [
            fg.faculty("Avery Sample", title="Professor", url="https://x.edu/aa/a-sample", email="asample@x.edu"),
            fg.faculty("Avery Q. Sample", title="Professor", url="https://x.edu/aa/avery-sample",
                       email="asample@x.edu")]}]}
        dept = school["departments"][0]
        first, second = (fg._normalize(school, dept, dict(p))["id"] for p in dept["faculty"])
        ledger: dict = {}
        with fg.run_start_ids(frozenset({second})):
            rows = fg.fetch_and_normalize(school, unit_ledger=ledger)
        assert [r["id"] for r in rows] == [second]
        assert (ledger["aa"]["observed_entity_ids"], ledger["aa"]["observed_count"]) == ([second, first], 1)

    def test_outside_the_window_no_id_is_stored(self):
        with fg.run_start_ids(frozenset({"faculty-x-bb-0000aaaa"})):
            assert fg._RUN_START_IDS == frozenset({"faculty-x-bb-0000aaaa"})
        assert fg._RUN_START_IDS == frozenset()


class TestTheMonthlyPassSkipsACapturedPage:
    """The monthly profile pass skips a person only when their stored row holds
    a capture of the page that did not fail and every field the block reads
    there; a block that reads titles fetches everyone (M176). It used to read
    only this run's listing row, so it fetched almost every profile again each
    month: 513 of the 517 CMU pages fetched on 2026-11-06 had a stored capture."""

    _NAME = "Avery Sample"
    _URL = "https://x.edu/people/avery-sample"
    _SCHOOL = {"school_slug": "x", "source": "x_faculty", "organization": "X University",
               "id_prefix": "x", "location": "Somewhere"}
    _DEPT = {"short": "AA", "name": "Department of AA", "majors": []}
    _ENRICH = {"research_selector": ".research", "email_selector": ".email"}
    _FACTS = ('<p class="research">Compilers; program analysis</p>'
              '<p><a class="email" href="mailto:asample@x.edu">asample@x.edu</a></p>')
    _PAGES = {
        "captured": "<h2>Undergraduate applicants</h2><p>Please email us with a resume.</p>",
        "empty": "<h2>Teaching</h2><p>Courses on parsing.</p>",
        "unsupported": "<div>Please email us.</div>",
    }

    @pytest.fixture(autouse=True)
    def _no_network(self, monkeypatch):
        import socket
        monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: pytest.fail("network"))

    def _stored(self, monkeypatch, status, enrich=None, page=None, final=None, link=_URL, **listing):
        """The row a pass that read ``page`` (the listing ``link`` unless given)
        as ``status``, its fetch ending at ``final`` (the page unless given),
        leaves in the corpus, merged over the row a listing-only run left."""
        from bs4 import BeautifulSoup

        from src.collectors import ucb_common
        from src.collectors.uiuc_faculty import _carry_forward_enrichment

        page = page or link
        soup = None
        if status != "failed":
            soup = BeautifulSoup(f"<body><h1>{self._NAME}</h1>{self._FACTS}{self._PAGES[status]}</body>",
                                 "html.parser")
            ucb_common._mark_fetched_soup_observation(soup, requested_url=page, final_url=final or page,
                                                      observed_at="2026-10-02T12:00:00+00:00")
        monkeypatch.setattr(ucb_common, "fetch_soup", lambda *_a, **_k: soup)
        listed = fg.faculty(self._NAME, title="Professor", url=link, **listing)
        [person] = fg._apply_profile_enrich([dict(listed)], {**(enrich or self._ENRICH), "always": True})
        row = fg._normalize(self._SCHOOL, self._DEPT, person)
        _carry_forward_enrichment(fg._normalize(self._SCHOOL, self._DEPT, dict(listed)), row)
        assert row["metadata"]["contact_instruction_capture"]["status"] == status
        return row

    def _lacking(self, monkeypatch, *fields):
        """A captured row that holds neither ``fields`` (email, research)."""
        row = self._stored(monkeypatch, "captured")
        if "email" in fields:
            row["contact_email"] = None
        if "research" in fields:
            row["metadata"]["research_areas_raw"] = ""
            row["keywords"] = []
        return row

    def _fetches(self, monkeypatch, corpus, people=None, enrich=None):
        """The pages a monthly pass over ``people`` fetches with ``corpus`` stored."""
        fetched = []
        monkeypatch.setattr(fg, "_enrich_profile",
                            lambda url, _enr, **_k: fetched.append(url) or ("", "", [], None, False))
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        people = people or [{"name": self._NAME, "url": self._URL}]
        with fg.run_start_profiles(fg.captured_profile_pages(corpus)):
            fg._apply_profile_enrich(people, enrich or self._ENRICH)
        return fetched

    @pytest.mark.parametrize("status", ["captured", "empty", "unsupported"])
    def test_a_page_captured_without_a_failure_is_not_fetched_again(self, monkeypatch, status):
        assert self._fetches(monkeypatch, [self._stored(monkeypatch, status)]) == []

    def test_a_page_whose_capture_failed_is_fetched_again(self, monkeypatch):
        # Even when the row holds an email and research from elsewhere.
        stored = self._stored(monkeypatch, "failed")
        stored["contact_email"], stored["metadata"]["research_areas_raw"] = "asample@x.edu", "Compilers"
        assert self._fetches(monkeypatch, [stored]) == [self._URL]

    def test_a_person_the_corpus_holds_no_capture_of_is_fetched(self, monkeypatch):
        listed = fg._normalize(self._SCHOOL, self._DEPT, fg.faculty(self._NAME, title="Professor", url=self._URL))
        assert self._fetches(monkeypatch, []) == [self._URL]
        assert self._fetches(monkeypatch, [listed]) == [self._URL]

    @pytest.mark.parametrize(("name", "url"), [
        ("Blake Sample", _URL), (_NAME, "https://x.edu/people/a-sample")], ids=["another_person", "another_page"])
    def test_a_capture_counts_only_for_its_own_person_and_page(self, monkeypatch, name, url):
        stored = self._stored(monkeypatch, "captured")
        assert self._fetches(monkeypatch, [stored], [{"name": name, "url": url}]) == [url]

    def test_a_listing_link_counts_for_the_page_it_normalizes_to(self, monkeypatch):
        # The ledger keys a page by its normalized address: host case and a
        # fragment do not make it another page.
        stored = self._stored(monkeypatch, "captured")
        link = "https://X.EDU/people/avery-sample#research"
        assert self._fetches(monkeypatch, [stored], [{"name": self._NAME, "url": link}]) == []

    @pytest.mark.parametrize(("link", "final"), [(_URL, f"{_URL}/"), (_URL.replace("https:", "http:"), _URL)],
                             ids=["trailing_slash", "https"])
    def test_a_capture_counts_for_the_page_requested_not_the_address_reached(self, monkeypatch, link, final):
        # A fetch may end at the trailing-slash or https form of the link
        # (same_source_page); the ledger keys the page by the link requested.
        from src.contact_instructions import contact_instruction_pages

        stored = self._stored(monkeypatch, "captured", final=final, link=link)
        assert [page["source_url"] for page in contact_instruction_pages(stored)] == [final]
        assert self._fetches(monkeypatch, [stored], [{"name": self._NAME, "url": link}]) == []

    def test_a_capture_counts_for_the_page_the_pass_fetches(self, monkeypatch):
        # A url_template block fetches a page built from the address, not the
        # row's link, and its capture is of that page.
        api = "https://x.edu/api/profile/asample"
        enrich = {"url_template": "https://x.edu/api/profile/{email_local}", "research_selector": ".research"}
        stored = self._stored(monkeypatch, "captured", enrich, page=api, email="asample@x.edu")
        person = {"name": self._NAME, "url": self._URL, "email": "asample@x.edu"}
        assert self._fetches(monkeypatch, [stored], [person], enrich) == []

    def test_a_page_with_a_source_but_no_capture_is_fetched(self, monkeypatch):
        # A row stored before captures existed holds the page's source alone.
        from src.contact_instructions import SOURCE_KEY, contact_instruction_pages, source_from_html

        row = fg._normalize(self._SCHOOL, self._DEPT, fg.faculty(
            self._NAME, title="Professor", url=self._URL, email="asample@x.edu", research_areas="Compilers"))
        row["metadata"][SOURCE_KEY] = [source_from_html(
            "<body><h2>Undergraduate applicants</h2><p>Please email us.</p></body>",
            source_url=self._URL, identity_name=self._NAME, checked_at="2026-10-02T12:00:00+00:00")]
        assert [page["receipt"] for page in contact_instruction_pages(row)] == [None]
        assert self._fetches(monkeypatch, [row]) == [self._URL]

    def test_the_listing_spelling_of_the_name_is_cleaned_as_the_record_is(self, monkeypatch):
        stored = self._stored(monkeypatch, "captured")
        assert self._fetches(monkeypatch, [stored], [{"name": f"{self._NAME}*", "url": self._URL}]) == []

    def test_an_always_block_still_fetches_a_captured_page(self, monkeypatch):
        stored = self._stored(monkeypatch, "captured")
        assert self._fetches(monkeypatch, [stored], enrich={"always": True, **self._ENRICH}) == [self._URL]

    @pytest.mark.parametrize(("keys", "fetched"), [
        ({"title_selector": ".rank"}, [_URL]), ({"use_position_title": True, "position_re": "Professor"}, [_URL]),
        ({"use_position_title": True}, []), ({"position_re": "Professor"}, [])],
        ids=["title_selector", "position_title", "no_position_re", "position_not_used"])
    def test_a_block_that_reads_titles_fetches_a_captured_page(self, monkeypatch, keys, fetched):
        # The merge keeps no title read off a page, so skipping the page would
        # drop that title and the ladder_recheck that reads it. The pass writes
        # one from title_selector, or from position_re with use_position_title.
        stored = self._stored(monkeypatch, "captured")
        assert self._fetches(monkeypatch, [stored], enrich={**keys, **self._ENRICH}) == fetched

    @pytest.mark.parametrize(("lacking", "fetched"), [((), []), (("email",), [_URL])], ids=["held", "lacking"])
    def test_a_block_reading_only_an_email_needs_the_stored_email(self, monkeypatch, lacking, fetched):
        # The listing states research, so the block reads only the email.
        person = {"name": self._NAME, "url": self._URL, "research_areas": "Compilers"}
        stored = self._lacking(monkeypatch, "research", *lacking)
        assert self._fetches(monkeypatch, [stored], [person]) == fetched

    def test_a_block_reads_no_email_for_a_person_the_listing_gives_one(self, monkeypatch):
        # The block reads only research here, so the stored row needs no email.
        person = {"name": self._NAME, "url": self._URL, "email": "asample@x.edu"}
        stored = self._lacking(monkeypatch, "email")
        assert self._fetches(monkeypatch, [stored], [person]) == []

    @pytest.mark.parametrize(("raw", "keywords", "fetched"), [
        ("Compilers", [], []), ("", ["Compilers"], []), ("", [], [_URL])],
        ids=["research_text", "keywords", "neither"])
    def test_a_block_reading_research_needs_the_stored_research(self, monkeypatch, raw, keywords, fetched):
        stored = self._lacking(monkeypatch, "research")
        stored["metadata"]["research_areas_raw"], stored["keywords"] = raw, keywords
        assert self._fetches(monkeypatch, [stored]) == fetched

    def test_monthly_pass_replaces_inferred_only_topics_then_skips_the_sourced_result(self, monkeypatch):
        from bs4 import BeautifulSoup

        from src.collectors import ucb_common
        from src.collectors.uiuc_faculty import _carry_forward_enrichment
        from src.evidence import inferred_method, stamp_inferred

        stored = self._lacking(monkeypatch, "research")
        stored["keywords"] = ["signal processing", "speech recognition", "statistical learning", "related topic"]
        stamp_inferred(stored["metadata"], "keywords", "derived:openalex_topics")
        html = (f"<body><h1>{self._NAME}</h1><h2>Research interests</h2><ul>"
                "<li>1) Video temporal segmentation, video chaptering, video scene detection</li>"
                "<li>2) Key-frame extraction</li><li>3) Dense caption generation</li></ul></body>")
        soup = BeautifulSoup(html, "html.parser")
        ucb_common._mark_fetched_soup_observation(soup, requested_url=self._URL, final_url=self._URL,
                                                  observed_at="2026-11-26T09:00:00+00:00")
        reads = []

        def read(url, **kwargs):
            reads.append(url)
            return soup

        monkeypatch.setattr(ucb_common, "fetch_soup", read)
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        config = {"research_label_re": fg.RESEARCH_LABEL_RE}
        listed = fg.faculty(self._NAME, title="Professor", url=self._URL)
        with fg.run_start_profiles(fg.captured_profile_pages([stored])):
            [person] = fg._apply_profile_enrich([dict(listed)], config)
        assert reads == [self._URL]
        fresh = fg._normalize(self._SCHOOL, self._DEPT, person)
        _carry_forward_enrichment(stored, fresh)
        assert fresh["id"] == stored["id"]
        assert fresh["keywords"] == [
            "Video temporal segmentation / video chaptering / video scene detection",
            "Key-frame extraction", "Dense caption generation",
        ]
        assert inferred_method(fresh, "keywords") is None
        assert self._fetches(monkeypatch, [fresh], enrich=config) == []

    def test_stated_research_text_still_counts_beside_inferred_keywords(self, monkeypatch):
        from src.evidence import stamp_inferred

        stored = self._stored(monkeypatch, "captured")
        stamp_inferred(stored["metadata"], "keywords", "derived:openalex_topics")
        assert self._fetches(monkeypatch, [stored]) == []

    @pytest.mark.parametrize("key", ["research_selector", "research_items_selector", "research_label_re",
                                     "research_html_re", "research_re", "cap_keywords", "digitalmeasures"])
    def test_every_research_key_reads_research(self, monkeypatch, key):
        stored = self._lacking(monkeypatch, "research")
        assert self._fetches(monkeypatch, [stored], enrich={key: "x", "email_selector": ".email"}) == [self._URL]

    def test_a_block_reading_no_research_does_not_need_it(self, monkeypatch):
        stored = self._lacking(monkeypatch, "research")
        assert self._fetches(monkeypatch, [stored], enrich={"email_selector": ".email"}) == []

    @pytest.mark.parametrize("order", [1, -1], ids=["lacking_last", "lacking_first"])
    def test_two_rows_with_one_capture_must_both_hold_the_field(self, monkeypatch, order):
        # One person listed by two departments has one page and two rows.
        held, lacking = self._stored(monkeypatch, "captured"), self._lacking(monkeypatch, "email")
        lacking["id"] = held["id"] + "-other"
        assert self._fetches(monkeypatch, [held, lacking][::order]) == [self._URL]

    def test_an_inactive_stored_row_counts(self, monkeypatch):
        # The merge carries a stored row's capture, research and email by id
        # whether or not it is active, so a person who returns to the listing
        # gets them back (test_a_skipped_persons_stored_profile_facts_survive_the_merge).
        stored = self._stored(monkeypatch, "captured")
        stored["metadata"]["is_active"] = False
        assert self._fetches(monkeypatch, [stored]) == []

    def test_a_row_that_is_not_a_faculty_row_does_not_count(self, monkeypatch):
        # The pass writes a faculty row; another kind of row's fields are not
        # merged into it.
        stored = self._stored(monkeypatch, "captured")
        stored["source_type"] = "lab_program"
        assert self._fetches(monkeypatch, [stored]) == [self._URL]

    @pytest.mark.parametrize("active", [True, False], ids=["active", "inactive"])
    def test_a_skipped_persons_stored_profile_facts_survive_the_merge(self, monkeypatch, tmp_path, active):
        import json

        from src.collectors import ucb_common

        stored = self._stored(monkeypatch, "captured")
        stored["metadata"]["is_active"] = active
        assert (stored["contact_email"], stored["metadata"]["research_areas_raw"]) == (
            "asample@x.edu", "Compilers; program analysis")
        path = tmp_path / "opportunities.json"
        path.write_text(json.dumps([stored]), encoding="utf-8")
        monkeypatch.setattr(ucb_common, "PROCESSED_FILE", path)
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        monkeypatch.setattr(fg, "_enrich_profile", lambda *_a, **_k: pytest.fail("fetched a captured page"))
        dept = {**self._DEPT, "profile_enrich": self._ENRICH,
                "faculty": [fg.faculty(self._NAME, title="Professor", url=self._URL)]}
        with fg.run_start_profiles(fg.captured_profile_pages(json.loads(path.read_text(encoding="utf-8")))):
            rows = fg.fetch_and_normalize({**self._SCHOOL, "departments": [dept]}, deep=True)
        assert fg.merge_into_processed(rows) == (0, 1)
        [saved] = json.loads(path.read_text(encoding="utf-8"))
        assert saved["metadata"]["is_active"] is True
        for key in ("contact_email", "keywords"):
            assert saved[key] == stored[key], key
        for key in ("research_areas_raw", "contact_instruction_capture",
                    "contact_instruction_sources", "contact_instruction_pages"):
            assert saved["metadata"][key] == stored["metadata"][key], key
        # The carried text keeps the time it was read, not this run's.
        assert saved["metadata"]["research_areas_verified_at"] == stored["metadata"]["last_verified"]

    def test_outside_the_window_no_page_is_captured(self):
        pages = {(self._URL, "avery sample"): frozenset({"email"})}
        with fg.run_start_profiles(pages):
            assert fg._RUN_START_PROFILES == pages
        assert fg._RUN_START_PROFILES == {}


class TestSourceBudget:
    """Cooperative per-source wall-clock budget. #712's run budget only stops
    STARTING sources — a source that started just under the deadline still ran
    unbounded into the CI job's 300-minute hard kill (ucsd's 4.5h, 2026-08-07).
    Under ``source_budget`` the engine checks the clock at loop boundaries
    (departments, listing pages, profile hops) and returns a partial harvest."""

    def _school(self, departments):
        return {"school_slug": "x", "source": "x_faculty",
                "organization": "X University", "id_prefix": "x",
                "location": "Somewhere", "departments": departments}

    def _dept(self, short, names):
        return {"short": short, "name": f"Department of {short}", "majors": [],
                "faculty": [fg.faculty(n, title="Professor",
                                       url=f"https://x.edu/{n.split()[0].lower()}")
                            for n in names]}

    def test_no_budget_is_no_behavior_change(self):
        school = self._school([self._dept("AA", ["Ann Alpha"]),
                               self._dept("BB", ["Ben Beta"])])
        with fg.source_budget(None) as budget:
            recs = fg.fetch_and_normalize(school, deep=False)
        assert {r["pi_name"] for r in recs} == {"Ann Alpha", "Ben Beta"}
        assert budget.exhausted is False
        assert budget.skipped_departments == 0

    def test_expired_budget_skips_departments_and_flags(self):
        school = self._school([self._dept("AA", ["Ann Alpha"]),
                               self._dept("BB", ["Ben Beta"])])
        with fg.source_budget(0) as budget:
            recs = fg.fetch_and_normalize(school, deep=False)
        assert recs == []
        assert budget.exhausted is True
        assert budget.skipped_departments == 2

    def test_mid_flight_expiry_keeps_completed_departments(self, monkeypatch):
        """The clock running out inside department 1's scrape must not discard
        department 1's records — only the un-started tail is skipped."""
        def slow_scrape(dept):
            fg._ACTIVE_BUDGET.deadline = 0.0  # monotonic() is always past this
            return [fg.faculty("Cy Gamma", title="Professor",
                               url="https://x.edu/cy")]

        monkeypatch.setattr(fg, "_scrape_directory", slow_scrape)
        dept1 = {"short": "AA", "name": "Department of AA", "majors": [],
                 "scrape": {"url": "https://x.edu/f",
                            "selectors": {"card": "div.c", "name": ".n"}}}
        school = self._school([dept1, self._dept("BB", ["Ben Beta"])])
        with fg.source_budget(3600) as budget:
            recs = fg.fetch_and_normalize(school, deep=True)
        assert {r["pi_name"] for r in recs} == {"Cy Gamma"}
        assert budget.exhausted is True
        assert budget.skipped_departments == 1

    def test_outside_context_manager_nothing_is_budgeted(self):
        school = self._school([self._dept("AA", ["Ann Alpha"])])
        recs = fg.fetch_and_normalize(school, deep=False)
        assert len(recs) == 1

    def test_profile_enrich_stops_at_expired_budget(self, monkeypatch):
        """Mid-enrichment expiry keeps the un-enriched tail as listing-level
        records (the merge's richer-guard protects previously committed
        fields) instead of fetching profiles past the deadline."""
        enriched: list[str] = []

        def fake_enrich(url, enr, *, expected_name=None):
            enriched.append(url)
            fg._ACTIVE_BUDGET.deadline = 0.0
            return ("Professor", "robotics", [], None, True)

        monkeypatch.setattr(fg, "_enrich_profile", fake_enrich)
        people = [fg.faculty("Ann Alpha", url="https://x.edu/a"),
                  fg.faculty("Ben Beta", url="https://x.edu/b")]
        with fg.source_budget(3600) as budget:
            out = fg._apply_profile_enrich(
                people, {"always": True, "research_re": "x"},
            )
        assert enriched == ["https://x.edu/a"]
        assert len(out) == 2, "the un-enriched tail must survive"
        assert budget.exhausted is True


class TestResearchByLabel:
    """The label-anchored research extractor, against markup captured live.

    Recon over 391 profiles at bu / arizona / uconn / uva found no CSS container
    in common — 30+ departments per school, one theme each, and the commonest
    shape was a bare ``<p>`` after a heading. The label is the only thing they
    share. Every fixture below is real markup from a real profile, named in its
    docstring, because a fixture someone typed from memory is how this repo has
    twice proven a selector that does not exist.
    """

    def _by_label(self, html, pattern=None):
        from bs4 import BeautifulSoup

        from src.collectors import faculty_graph as fg
        return fg._research_by_label(
            BeautifulSoup(html, "html.parser"),
            pattern or fg.RESEARCH_LABEL_RE,
        )

    def test_a_prose_block_after_the_label_is_returned_as_prose(self):
        """bu.edu/anthrop/profile/christopher-schmitt — <h3> then <p><i><span>."""
        items, prose = self._by_label(
            '<div class="profile-single-bio"><h3>Areas of Expertise</h3>'
            '<p><i><span>Mechanistic and adaptive aspects of developmental '
            'variation in primates; genetics and genomics; behavioral ecology'
            '</span></i></p></div>')
        assert items == []
        assert prose.startswith("Mechanistic and adaptive aspects")
        assert "behavioral ecology" in prose

    def test_an_empty_spacer_between_label_and_content_is_stepped_over(self):
        """researchdirectory.uc.edu/p/cahaymm — the whole university on one
        template, 1,061 faculty, and the matcher read "" on every one of them.

        The content is not the label's next sibling: an empty <p> sits between
        the <header> that wraps the <h2> and the <p> that carries the areas.
        Taking find_next_sibling() verbatim returned the spacer, whose text
        fails the length floor, so the profile yielded nothing.
        """
        items, prose = self._by_label(
            '<article class="accordion">'
            '<header><h2>Research and Practice Interests</h2></header>'
            '<p></p>'
            '<p class="indent_full">Nanoelectronics, spintronics, '
            'vacuum microelectronics.</p></article>',
            pattern=(r"^\s*(research\s+(and\s+practice\s+interests?|interests?"
                     r"|areas?)|areas?\s+of\s+expertise)\s*[:：]?\s*$"),
        )
        assert items == []
        assert prose.startswith("Nanoelectronics, spintronics")

    def test_the_lookahead_stops_before_it_reaches_the_next_section(self):
        """A label with nothing under it must stay empty, not borrow the page.

        Three siblings is enough for a spacer or two; unbounded would let a
        heading with no content annex whatever section came next.
        """
        items, prose = self._by_label(
            '<div><h3>Research Interests</h3>'
            '<p></p><p></p><p></p>'
            '<p>Selected Publications and other unrelated page furniture</p>'
            '</div>')
        assert (items, prose) == ([], "")

    def test_a_nav_menu_item_does_not_become_a_research_area(self):
        """udel.edu left rail — div.leftNavigation > ul, and the entry after
        "Research Areas" is "Make a Gift".

        _in_navigation is deliberately narrow (<nav> and ARIA roles only; a
        broader class-name version took bu from 22% of profiles to 9%), and a
        plain styled div escapes it. The tell is structural instead: in a real
        labelled section the content is never a sibling <li> of the label
        inside the same list. Three of nine udel departments would otherwise
        have published "Make a Gift" as a professor's research area — and that
        phrase clears the downstream DQ junk gate.
        """
        items, prose = self._by_label(
            '<div class="leftNavigation"><ul>'
            '<li><a>Research Areas</a></li>'
            '<li><a>Make a Gift</a></li>'
            '</ul></div>')
        assert (items, prose) == ([], "")

    def test_a_real_labelled_section_is_untouched_by_the_menu_guard(self):
        # The guard keys on label-and-content being siblings in ONE list, not
        # on lists in general: a heading followed by a <ul> of areas still
        # yields its items.
        items, _prose = self._by_label(
            '<div><h3>Research Interests</h3><ul>'
            '<li>Machine Learning</li><li>Computer Vision</li></ul></div>')
        assert items == ["Machine Learning", "Computer Vision"]

    def test_a_list_block_becomes_atomic_items(self):
        """animalscience.uconn.edu/person/abhinav-upadhyay — <h3> then <ul><li>."""
        items, prose = self._by_label(
            "<div><h3>Research Interests</h3><ul>"
            "<li>Reducing pathogen survival in poultry gut</li>"
            "<li>Inactivation of pathogens in food products</li>"
            "<li>Improving preharvest and postharvest poultry safety</li>"
            "</ul></div>")
        assert prose == ""
        assert "Reducing pathogen survival in poultry gut" in items
        assert len(items) == 3

    def test_a_departments_nav_menu_is_not_a_professors_research(self):
        """psychology.as.virginia.edu — the superfish menu carries a "Research
        Areas" item whose dropdown lists the DEPARTMENT's areas. Without this
        guard every professor in the department gets the same six keywords:
        confident, uniform, and wrong."""
        items, prose = self._by_label(
            '<nav><a role="menuitem" class="sf-depth-2 menuparent" '
            'href="/research-areas">Research Areas</a>'
            '<ul role="menu">'
            '<li><a href="/development-lifespan">Development in the Lifespan</a></li>'
            '<li><a href="/quant">Quantitative Methods &amp; Data Science</a></li>'
            '<li><a href="/social">Social Determinants of Health</a></li>'
            "</ul></nav>")
        assert (items, prose) == ([], "")

    def test_a_tab_header_whose_neighbour_is_another_tab_header_is_refused(self):
        """uconn BME and arizona ChemE: on a tabbed profile the label is a tab
        and its next sibling is the NEXT TAB'S name. "Projects" was extracted as
        a research area four times before this."""
        items, prose = self._by_label(
            '<div class="tabs"><h4>Research Interests</h4><h4>Projects</h4></div>')
        assert (items, prose) == ([], "")

    def test_a_later_label_still_wins_after_a_refused_one(self):
        assert self._by_label(
            '<div><h4>Research Interests</h4><h4>Publications</h4></div>'
            "<div><h4>Research Areas</h4><p>Coastal geomorphology</p></div>",
        ) == ([], "Coastal geomorphology")

    def test_areas_beside_the_label_are_read_instead_of_the_next_block(self):
        """clemson.edu/cecas/departments/bioe/people/directory/gao.html — the
        areas are the label's own siblings, split by <br>.

        There is no block after the label to take, so the sibling walk runs off
        the end of the paragraph and reads whatever section follows it. 54 of
        Bioengineering's 67 profiles are shaped this way, and Chemical and
        Industrial Engineering share the template.
        """
        items, prose = self._by_label(
            "<p><strong>Research Interests</strong><br/>Optical Imaging<br/> "
            "Microfabrication<br/>Cell-ECM Interaction</p>"
            "<p>Selected Publications</p>")
        assert items == ["Optical Imaging", "Microfabrication",
                         "Cell-ECM Interaction"]
        assert prose == ""

    def test_a_link_closing_the_inline_list_is_not_an_area(self):
        """clemson.edu/cecas/departments/ie/people/faculty/madathil.html ends
        its areas with a link to the department's research page."""
        items, _ = self._by_label(
            '<p><strong>Research Areas</strong> <br/>Human-centered design <br/>'
            'Human factors engineering <br/> <a href="/ie/research/">Applied '
            'research at Clemson IE</a></p>')
        assert items == ["Human-centered design", "Human factors engineering"]

    def test_prose_opening_with_the_label_is_not_split_into_areas(self):
        """A paragraph is not a list. The per-item length ceiling keeps the
        inline path to what it was built for and leaves prose to the splitter
        below it."""
        assert self._by_label(
            "<div><p><strong>Research Interests</strong> My research is broadly "
            "focused on equity in STEM education through the lens of identity, "
            "and on how students come to see themselves as mathematicians.</p>"
            "</div>") == ([], "")

    def test_a_heading_followed_by_a_block_is_unaffected(self):
        """The inline path fires only when real text sits beside the label;
        whitespace between a heading and its block must not trip it."""
        assert self._by_label(
            '<div class="content_section"><h3>Research Interests</h3>\n  '
            '<p class="indent">Equity in STEM education.</p></div>',
        ) == ([], "Equity in STEM education.")

    def test_a_cv_block_is_not_a_research_block(self):
        assert self._by_label(
            "<div><h3>Research Interests</h3>"
            "<div>Ph.D. Princeton University 2012, M.A. Johns Hopkins 2005</div>"
            "</div>") == ([], "")

    def test_the_shared_pattern_refuses_a_bare_expertise_label(self):
        """A JHU profile labels a tab "Expertise" next to a degree list. Schools
        whose theme genuinely uses the bare word opt in per school."""
        html = "<div><h3>Expertise</h3><p>Causal inference</p></div>"
        assert self._by_label(html) == ([], "")
        from src.collectors import faculty_graph as fg
        opted_in = fg.RESEARCH_LABEL_RE.replace(
            r"|scholarly\s+interests?)", r"|scholarly\s+interests?|expertise)")
        assert self._by_label(html, opted_in) == ([], "Causal inference")

    def test_profile_enrich_wires_the_label_path_into_keywords(self, monkeypatch):
        """ece.engineering.arizona.edu/faculty-staff/faculty/xiaolong-ma.

        The fixture carries the person's name because _enrich_profile refuses a
        page whose identity does not match — a 200 from a WAF is still a 200.
        """
        from bs4 import BeautifulSoup

        from src.collectors import faculty_graph as fg
        profile = ('<h1>Xiaolong Ma</h1>'
                   '<h3 class="field-label">Research Interests</h3>'
                   '<div class="field-research-interests"><p>Machine learning, '
                   "computer vision, scalable AI systems, trustworthy AI</p></div>")
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(profile, "html.parser"))
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        people = [{"name": "Xiaolong Ma", "title": "Assistant Professor",
                   "url": "https://ece.engineering.arizona.edu/x", "email": None,
                   "research_areas": "", "keywords": []}]
        out = fg._apply_profile_enrich(
            people, {"research_label_re": fg.RESEARCH_LABEL_RE})
        assert "Machine learning" in out[0]["research_areas"]
        assert "trustworthy AI" in out[0]["research_areas"]

    def test_a_roster_link_to_the_professors_own_site_is_not_followed(
            self, monkeypatch):
        """18 of 65 links in UConn CSE's roster point at derekaguiar.com or a
        github.io page. The identity gate cannot refuse those — a personal
        homepage carries its owner's name — so profile_url_re is the guard,
        and whatever it refuses must be left untouched rather than half-read.
        """
        from bs4 import BeautifulSoup

        from src.collectors import faculty_graph as fg
        fetched = []

        def _fetch(url, **_kw):
            fetched.append(url)
            # Each page names its own owner: _enrich_profile discards a page
            # whose identity does not match, so a shared fixture would prove
            # nothing about the URL guard.
            who = "Derek Aguiar" if "derekaguiar" in url else "Phillip Bradford"
            return BeautifulSoup(
                f"<h1>{who}</h1><h3>Research Interests</h3>"
                "<p>Bayesian nonparametrics</p>", "html.parser")

        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup", _fetch)
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        enr = {"research_label_re": fg.RESEARCH_LABEL_RE,
               "profile_url_re": r"^https?://[a-z0-9.-]*\.uconn\.edu/"}
        people = [
            {"name": "Derek Aguiar", "url": "https://derekaguiar.com/",
             "research_areas": "", "keywords": []},
            {"name": "Phillip Bradford",
             "url": "https://cse.uconn.edu/person/phillip-bradford/",
             "research_areas": "", "keywords": []},
        ]
        out = fg._apply_profile_enrich(people, enr)
        assert fetched == ["https://cse.uconn.edu/person/phillip-bradford/"]
        assert not out[0]["research_areas"] and not out[0]["keywords"]
        assert "Bayesian nonparametrics" in out[1]["research_areas"]

    def test_without_the_pattern_every_target_is_still_followed(self, monkeypatch):
        """profile_url_re is opt-in: the schools that do not set it must keep
        fetching exactly what they fetched before."""
        from bs4 import BeautifulSoup

        from src.collectors import faculty_graph as fg
        fetched = []

        def _fetch(url, **_kw):
            fetched.append(url)
            return BeautifulSoup("<h1>Ada Prof</h1>", "html.parser")

        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup", _fetch)
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        fg._apply_profile_enrich(
            [{"name": "Ada Prof", "url": "https://example.org/ada",
              "research_areas": "", "keywords": []}],
            {"research_label_re": fg.RESEARCH_LABEL_RE})
        assert fetched == ["https://example.org/ada"]

    def test_a_configured_selector_still_wins_over_the_label(self, monkeypatch):
        """The label is a fallback. uva keeps its taxonomy selector in front of
        it, and a curated taxonomy term beats a block found by its heading."""
        from bs4 import BeautifulSoup

        from src.collectors import faculty_graph as fg
        profile = ('<h1>Ada Prof</h1>'
                   '<div class="field-field_research_areas">'
                   '<a href="/a">Nuclear Physics</a><a href="/b">Astrophysics</a>'
                   "</div>"
                   "<h3>Research Interests</h3><p>everything and anything</p>")
        monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                            lambda url, **_kw: BeautifulSoup(profile, "html.parser"))
        monkeypatch.setattr(fg, "_PROFILE_ENRICH", True)
        people = [{"name": "Ada Prof", "title": "Professor",
                   "url": "https://psychology.as.virginia.edu/people/ada",
                   "email": None, "research_areas": "", "keywords": []}]
        out = fg._apply_profile_enrich(people, {
            "research_items_selector": ".field-field_research_areas a",
            "research_label_re": fg.RESEARCH_LABEL_RE,
        })
        assert out[0]["keywords"] == ["Nuclear Physics", "Astrophysics"]
        assert out[0]["research_areas"] == ""
    def test_the_next_heading_down_the_page_is_not_a_research_area(self):
        """Live at economics.uconn.edu/person/talia-bar/: the block after the
        label is the page's own "Selected Publications" heading. The old
        single-word guard let it through and it shipped as an Arizona
        professor's keyword."""
        assert self._by_label(
            "<h1>Talia Bar</h1>"
            "<h3>Research Interests</h3><div><h3>Selected Publications</h3></div>"
        ) == ([], "")

    def test_a_real_area_that_contains_a_section_word_survives(self):
        """"Education policy" is research; "Education" alone is a heading. The
        guard must not be a word blacklist."""
        assert self._by_label(
            "<h1>Ada Reyes</h1>"
            "<h3>Research Interests</h3><p>Education policy</p>"
        ) == ([], "Education policy")


# --- Profile pages are parsed within the import reader's limits ---------------
# A profile page reached capture_from_html parsed with plain bs4, from
# fetch_soup or the renderer, and so did a condition-refresh response. On
# 2026-10-09 a profile of 30,000 <br> then 30,000 </p> held the enrichment
# 3.7 s of CPU and a <meta> content of 100,000 line breaks 5.4 s, each quadratic
# in the markup; the condition refresh took the same. Listings stay unbounded:
# a roster is one page and may hold more than a profile's limits.

_PROFILE = "https://example.edu/people/jane-doe"


class _Profile:
    def __init__(self, html):
        self.content, self.url, self.status_code = html.encode(), _PROFILE, 200
        self._ofe_checked_at = datetime.now(UTC).isoformat()

    def raise_for_status(self):
        pass


def fake_chromium(monkeypatch, pages):
    """Playwright that serves ``pages`` by URL and records each navigation in pages['calls']."""
    import sys
    import types

    calls = pages.setdefault("calls", [])

    class Page:
        def goto(self, url, **_):
            calls.append(url)
            self.url = url

        def wait_for_timeout(self, _ms):
            pass

        def content(self):
            return pages[self.url]

    class Browser:
        def new_context(self, **_):
            return types.SimpleNamespace(new_page=Page)

        def close(self):
            pass

    class Session:
        chromium = types.SimpleNamespace(launch=lambda **_: Browser())

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = Session
    playwright = types.ModuleType("playwright")
    playwright.sync_api = sync_api
    monkeypatch.setitem(sys.modules, "playwright", playwright)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)


@pytest.mark.parametrize(("where", "build", "size"), CROWDED_MARKUP)
def test_a_crowded_profile_page_is_enriched_in_linear_time(monkeypatch, where, build, size):
    import requests
    page = {}
    monkeypatch.setattr(requests.Session, "get", lambda self, url, **_: _Profile(page["html"]))

    def enrich(html):
        page["html"] = html
        return fg._enrich_profile(_PROFILE, {}, expected_name="Jane Doe").contact_instruction_capture["status"]
    small, large = (crawled_page(where, build(count)) for count in (size // 4, size))
    assert enrich(small) == enrich(large) == "captured"
    growth = _growth(enrich, small, large)
    assert growth < 8, f"four times the markup took {growth:.1f} times as long"


@pytest.mark.parametrize(("where", "build", "size"), CROWDED_MARKUP)
def test_a_crowded_condition_response_is_captured_in_linear_time(where, build, size):
    def capture(html):
        return fg.capture_profile_condition_response(
            _Profile(html), requested_url=_PROFILE, record_source_url=_PROFILE, expected_name="Jane Doe")["status"]
    small, large = (crawled_page(where, build(count)) for count in (size // 4, size))
    assert capture(small) == capture(large) == "captured"
    growth = _growth(capture, small, large)
    assert growth < 8, f"four times the markup took {growth:.1f} times as long"


_TOO_DEEP = crawled_page("body", "<div>" * (MAX_DEPTH + 1) + "x")


@pytest.mark.parametrize("enrich", [pytest.param({}, id="fetched"), pytest.param({"render": True}, id="rendered")])
def test_a_profile_page_past_the_limits_fails_that_profile_alone(monkeypatch, enrich):
    import requests
    monkeypatch.setattr(requests.Session, "get", lambda self, url, **_: _Profile(_TOO_DEEP))
    pages = {_PROFILE: _TOO_DEEP}
    fake_chromium(monkeypatch, pages)
    result = fg._enrich_profile(_PROFILE, enrich, expected_name="Jane Doe")
    assert tuple(result) == ("", "", [], None, False)
    capture = result.contact_instruction_capture
    assert (capture["status"], capture["reason"], capture["source_url"]) == ("failed", "too_large", _PROFILE)
    assert result.contact_instruction_sources == []
    assert len(pages["calls"]) == (1 if enrich else 0), "a page past the limits is not rendered again"


def test_a_condition_response_past_the_limits_is_a_failed_capture():
    capture = fg.capture_profile_condition_response(
        _Profile(_TOO_DEEP), requested_url=_PROFILE, record_source_url=_PROFILE, expected_name="Jane Doe")
    assert (capture["status"], capture["reason"]) == ("failed", "too_large")


def test_a_listing_is_still_parsed_past_a_profiles_limits(monkeypatch):
    import requests

    from src.collectors.ucb_common import fetch_soup
    monkeypatch.setattr(requests.Session, "get", lambda self, url, **_: _Profile(_TOO_DEEP))
    assert fetch_soup(_PROFILE).find("h1").get_text() == "Jane Doe"


# The identity check read a profile's text without its nav, header and footer
# by copying the whole page and decomposing them, twice per profile. bs4's copy
# walks up through every open tag for each node it appends: 1.2 s of the 1.5 s
# a profile 505 tags deep around 14,600 text runs took on 2026-10-09. Reading
# the page's own strings, less those inside the chrome, reads the same text.
def _page_text_by_copy(soup):
    import copy
    stripped = copy.copy(soup)
    for element in stripped.select("nav, header, footer"):
        element.decompose()
    return re.sub(r"\s+", " ", stripped.get_text(" ", strip=True)).strip()


_CHROME_PIECES = ["<nav>", "</nav>", "<header>", "</header>", "<footer>", "</footer>", "<NAV>", "<div>", "</div>",
                  "<p>", "</p>", "<br>", "Jane", " Doe ", "Sign in", "\n", "<!-- note -->", "<script>x</script>",
                  "<style>s</style>", "<template>t</template>", "<![CDATA[c]]>", "<ruby>R<rt>r</rt></ruby>"]


def test_profile_text_without_chrome_reads_what_the_copy_read():
    import random

    from bs4 import BeautifulSoup

    from src.collectors.ucb_common import _profile_page_text
    rng = random.Random(20261009)
    for _ in range(2_000):
        html = "".join(rng.choice(_CHROME_PIECES) for _ in range(rng.randint(1, 60)))
        for soup in (BeautifulSoup(html, "html.parser"), parse_import_html(html)):
            assert _profile_page_text(soup) == _page_text_by_copy(soup), html


def test_profile_text_without_chrome_is_read_in_linear_time():
    # Eight times the page, not four: at four times a linear read measures
    # about 4 and a quadratic one 16, and a CI runner measured 8.3 on main
    # (2026-10-14) against a limit of 8. At eight times a linear read measures
    # about 8.3 and a quadratic one 64, so 32 leaves room on both sides. The
    # large page is already near the parser's size limit, so the small one
    # shrinks instead.
    from src.collectors.ucb_common import _profile_page_text
    small, large = (parse_import_html(crawled_page("body", "<nav>" * (runs // 28) + "<b></b>x" * runs))
                    for runs in (1_750, 14_000))
    assert _profile_page_text(large) == _page_text_by_copy(large)
    growth = _growth(_profile_page_text, small, large)
    assert growth < 32, f"eight times the page took {growth:.1f} times as long"


@pytest.mark.parametrize(("unit", "role", "rank", "uid"), [
    ("CS", "Chair", "Professor", "sbrandt"),
    ("ANTH", "Director of Undergraduate Studies", "Associate Professor", "sshangeb"),
])
def test_ucsc_leadership_title_needs_a_current_person_profile(monkeypatch, unit, role, rank, uid):
    from bs4 import BeautifulSoup

    from src.collectors import ucb_common
    from src.collectors.schools.ucsc_faculty import SCHOOL as ucsc

    department = next(d for d in ucsc["departments"] if d["short"] == unit)
    settings = department["profile_enrich"]
    url = f"https://campusdirectory.ucsc.edu/cd_detail?uid={uid}"
    candidate = {"name": "Example Person", "title": role, "url": url}
    regular = {"name": "Separate Person", "title": "Lecturer", "url": url + "2"}
    calls = []

    def fetch(target, **kwargs):
        calls.append(target)
        return BeautifulSoup(f"<div class='col2'><h2>Example Person</h2></div><p><label>Title</label> {role}<br>{rank}</p>",
                             "html.parser")

    monkeypatch.setattr(ucb_common, "fetch_soup", fetch)
    resolved = fg._apply_profile_enrich([dict(candidate), regular], settings)
    assert [p["title"] for p in resolved] == [f"{role} {rank}", "Lecturer"]
    assert calls == [url]
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda *args, **kwargs: None)
    assert fg._apply_profile_enrich([dict(candidate), regular], settings) == [regular]


def test_ucsc_cs_supplement_scopes_people_and_withholds_unread_roster(monkeypatch):
    from bs4 import BeautifulSoup

    from src.collectors import ucb_common
    from src.collectors.schools.ucsc_faculty import SCHOOL as ucsc

    dept = next(d for d in ucsc["departments"] if d["short"] == "CS")
    extra = dept["scrape"]["extra_urls"][0]["url"]
    assert extra in fg._listing_urls(ucsc)

    def card(name, uid, unit, rank="Associate Professor"):
        return (f'<div class="section-item h-card wrap"><h3 class="item-name">'
                f'<a class="u-url" href="https://campusdirectory.ucsc.edu/cd_detail?uid={uid}">'
                f'<span class="p-name">{name}</span></a></h3><ul class="item-info">'
                f'<li><strong>Title</strong><ul class="inline-list"><li>{rank}</li></ul></li>'
                f'<li><strong>Department</strong><ul><li>{unit}</li></ul></li></ul></div>')

    unit = "Computer Science and Engineering"
    primary = card("Common Professor", "common", unit)
    mixed = (primary + card("Ian Lane", "ialane", unit) + card("Other Person", "other", "Linguistics")
             + card("Local Student", "student", unit, "Graduate Student"))
    pages = {dept["directory_url"]: primary, extra: mixed}
    monkeypatch.setattr(ucb_common, "fetch_soup",
                        lambda url, **kwargs: BeautifulSoup(pages[url], "html.parser") if pages[url] else None)
    monkeypatch.setattr(fg, "_apply_profile_enrich", lambda people, cfg: people)
    for html, blocked in ((mixed, False), (mixed + card("Unknown Person", "unknown", ""), True),
                          ("<h1>Directory</h1>", True), ("", True)):
        pages[extra] = html
        cov = fg._new_coverage()
        monkeypatch.setattr(fg, "_ACTIVE_COVERAGE", cov)
        people = fg._scrape_directory(dept)
        expected = ["Common Professor", "Ian Lane"] if html.startswith(primary) else ["Common Professor"]
        assert [person["name"] for person in people] == expected
        assert bool(cov["partial_render_rows"] or cov["unparsed_rows"]) == blocked


@pytest.mark.parametrize(("subject", "degree", "expected"), [
    ("Judicial Behavior, American Politics", "Ph.D. Emory University", "Judicial Behavior, American Politics"),
    ("American Politics, Legislative Studies, and Political Economy", "Ph.D. University of Texas at Austin",
     "American Politics, Legislative Studies, and Political Economy"),
    ('<span style="color:#333">Comparative Politics, Political Economy, Energy and Environmental Politics</span>',
     "Ph.D. University of Texas at Austin", "Comparative Politics, Political Economy, Energy and Environmental Politics"),
    ("Director of Graduate Studies", "Ph.D. University of Connecticut", ""),
    ("Selected Publications", "Ph.D. University of Connecticut", ""),
    ("American Politics", "Fall semester, room 112", ""),
])
def test_uconn_political_science_subjects_precede_the_persons_doctoral_credential(monkeypatch, subject, degree, expected):
    from bs4 import BeautifulSoup

    from src.collectors import ucb_common
    from src.collectors.schools.uconn_faculty import SCHOOL

    html = (f"<article><h1>Avery Sample</h1><p><strong>{subject}</strong></p>"
            f"<p><em>{degree}</em></p><p><strong>Selected Publications</strong></p></article>")
    soup = BeautifulSoup(html, "html.parser")
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda *_a, **_k: soup)
    school_dept = next(d for d in SCHOOL["departments"] if d["short"] == "POLS")
    config = school_dept["scrape"]["profile_enrich"]
    _position, research, _items, _email, fetched = fg._enrich_profile(
        "https://polisci.uconn.edu/person/avery-sample/", config, expected_name="Avery Sample")
    assert fetched and research == expected


def test_research_captured_from_serialized_html_decodes_exactly_one_layer(monkeypatch):
    from bs4 import BeautifulSoup

    from src.collectors import ucb_common
    from src.collectors.schools.ncsu_faculty import SCHOOL

    fragment = "Policy &amp; evaluation<br/>Temperatures &gt; 10<sup>10</sup>; the literal &amp;amp;"
    expected = "Policy & evaluation; Temperatures > 10¹⁰; the literal &amp;"
    profile = BeautifulSoup(
        f'<main><h1>Avery Sample</h1><div class="ncst-people-person__research-description">'
        f'<p>{fragment}</p></div></main>', "html.parser")
    monkeypatch.setattr(ucb_common, "fetch_soup", lambda *_a, **_k: profile)
    dept = next(d for d in SCHOOL["departments"] if d["short"] == "CHASS")
    _pos, research, _items, _email, read = fg._enrich_profile(
        "https://chass.ncsu.edu/people/avery-sample/", dept["profile_enrich"], expected_name="Avery Sample")
    assert read and research == expected

    card = BeautifulSoup(f'<div class="person"><a href="/avery">Avery Sample</a>'
                         f'<p class="area">{fragment}</p></div>', "html.parser")
    spec, = fg._parse_cards(card, {"card": ".person", "name": "a", "link": "a",
                                   "research_re": r'<p class="area">(.*?)</p>'}, "https://example.edu/")
    assert spec["research_areas"] == expected


def test_research_excerpt_clipped_inside_a_space_keeps_the_source_ellipsis():
    assert fg._research_html_text("Devices, &amp; input,&amp;nb...") == "Devices, & input..."
    assert fg._research_html_text("Devices &amp;nbsp; input") == "Devices &nbsp; input"


def test_a_unit_read_notes_which_gate_left_each_card_out(monkeypatch):
    """The unit's observation lists the profile link of each card a gate left
    out, by gate, for finalize_unit_ledger: the card's own link in the stored
    spelling, never its other links, and for a person with two cards the gate
    the further card met, however each card spells the link. A title the rank
    gate turns away is told apart: none, one that names no kept rank, one
    with a dropped word. A link that cannot be read costs no row. The
    published coverage keeps none of it."""
    from bs4 import BeautifulSoup

    def card(slug, name, rank, path="people", more=""):
        return (f'<div class="c"><a class="n" href="/{path}/{slug}">{name}</a>'
                f'<span class="t">{rank}</span><span class="k">{more and "x"}</span>{more}</div>')

    page = ("<h2>Students</h2>"
            + card("student", "Ed Epsilon", "Professor",
                   more='<a href="/people/kept">Adviser</a>')
            + card("twice", "Flo Zeta", "Professor")
            + '<div class="c"><a class="n" href="https://www.x.edu/people/pair/">Ida Iota</a>'
              '<span class="t">Professor</span><span class="k"></span></div>'
            + "<h2>Faculty</h2>" + card("kept", "Ann Alpha", "Professor")
            + card("retired", "Ben Beta", "Professor Emeritus", path="index%2ephp/people",
                   more='<a href="http://[bad">site</a>')
            + card("blank", "Cy Gamma", "")
            + card("office", "Di Delta", "Professor", path="staff")
            + card("manager", "Jo Kappa", "Office Manager")
            + card("pair", "Ida Iota", "Adjunct Lecturer")
            + card("index.php/twice", "Flo Zeta", "Professor Emerita")
            + '<div class="c"><a class="n" href="http://[bad">Gil Eta</a>'
              '<span class="t">Professor Emeritus</span><span class="k"></span></div>'
            + '<div class="c"><a class="n" href="/people/other-field">Hal Theta</a>'
              '<span class="t">Professor</span><span class="k">Adjunct</span></div>')
    monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                        lambda url, **_kw: BeautifulSoup(page, "html.parser"))
    school = {"school_slug": "x", "source": "x_faculty", "organization": "X University",
              "id_prefix": "x", "location": "Somewhere",
              "departments": [{"short": "X", "name": "Department of X", "majors": [],
                               "directory_url": "https://x.edu/f",
                               "scrape": {"url": "https://x.edu/f",
                                          "selectors": {"card": "div.c", "name": ".n", "link": ".n",
                                                        "title": ".t",
                                                        "link_sub": (r"/index\.php/", "/")},
                                          "ladder_filter": {"require": "professor", "drop": "emerit|adjunct",
                                                            "require_present": True},
                                          "link_filter": "/people/",
                                          "field_filter": {"selector": ".k", "exclude": "adjunct"},
                                          "section_filter": {"include": "faculty"}}}]}
    ledger: dict = {}
    rows = fg.fetch_and_normalize(school, deep=True, unit_ledger=ledger)

    assert [row["pi_name"] for row in rows] == ["Ann Alpha"]
    assert ledger["x"]["left_out_identities"] == {
        "field": ["x.edu/people/other-field"],
        "link": ["x.edu/staff/office"],
        "no_rank": ["x.edu/people/blank"],
        "other_title": ["x.edu/people/manager"],
        # "Adjunct Lecturer" names no kept rank and has a dropped word.
        "excluded_rank": ["x.edu/people/pair", "x.edu/people/retired", "x.edu/people/twice"],
        "section": ["x.edu/people/student"],
    }
    assert "_left_out" not in ledger["x"]["coverage"]


def test_a_left_out_card_that_is_its_own_link_is_noted_under_that_link(monkeypatch):
    from bs4 import BeautifulSoup

    page = ('<h2>Faculty</h2><a class="c" href="/people/kept">Ann Alpha</a>'
            '<h2>Emeriti</h2><a class="c" href="/people/retired">Ben Beta</a>')
    monkeypatch.setattr("src.collectors.ucb_common.fetch_soup",
                        lambda url, **_kw: BeautifulSoup(page, "html.parser"))
    school = {"school_slug": "x", "source": "x_faculty", "organization": "X University",
              "id_prefix": "x", "location": "Somewhere",
              "departments": [{"short": "X", "name": "Department of X", "majors": [],
                               "directory_url": "https://x.edu/f",
                               "scrape": {"url": "https://x.edu/f",
                                          "selectors": {"card": "a.c", "name": ":self"},
                                          "section_filter": {"include": "faculty"}}}]}
    ledger: dict = {}
    rows = fg.fetch_and_normalize(school, deep=True, unit_ledger=ledger)

    assert [row["pi_name"] for row in rows] == ["Ann Alpha"]
    assert ledger["x"]["left_out_identities"] == {"section": ["x.edu/people/retired"]}


# --- What a host's robots.txt shuts out ---------------------------------------

def test_a_unit_whose_roster_address_robots_txt_shuts_out_is_not_attempted(monkeypatch):
    from bs4 import BeautifulSoup

    from src.collectors import ucb_common
    from src.normalizers.deactivate_stale_faculty import unit_retirement_authority

    asked: list[str] = []

    people = {"f": "Ann Alpha", "g": "Ben Beta"}

    def serve(url, **_kw):
        asked.append(url)
        return BeautifulSoup(f'<div class="c"><a class="n" href="/p/{url[-1]}">{people[url[-1]]}</a></div>',
                             "html.parser")

    monkeypatch.setattr("src.collectors.ucb_common.fetch_soup", serve)
    monkeypatch.setattr(fg, "_render_soup", serve)
    monkeypatch.setitem(ucb_common.ROBOTS_RULES, "closed.example.edu", {"disallow": ("/",)})

    def unit(short, roster, shown=None):
        return {"short": short, "name": f"Department of {short}", "majors": [],
                "directory_url": shown or roster,
                "scrape": {"url": roster, "selectors": {"card": "div.c", "name": ".n", "link": ".n"}}}

    school = {"school_slug": "x", "source": "x_faculty", "organization": "X University",
              "id_prefix": "x", "location": "Somewhere",
              "departments": [unit("SHUT", "https://closed.example.edu/f"),
                              unit("OPEN", "https://open.example.edu/f"),
                              # The link shown with a unit is not an address its read asks for.
                              unit("LINK", "https://open.example.edu/g", shown="https://closed.example.edu/g")]}
    ledger: dict = {}
    rows = fg.fetch_and_normalize(school, deep=True, unit_ledger=ledger)
    assert asked == ["https://open.example.edu/f", "https://open.example.edu/g"]
    assert sorted(row["id"].split("-")[2] for row in rows) == ["link", "open"]
    shut = ledger["shut"]
    assert (shut["fetch_status"], shut["failure_reason"]) == ("deferred", "robots_disallowed")
    assert unit_retirement_authority(shut, 5)[0] is False

    # A school whose every unit is shut out leaves no unit's counters behind.
    alone: dict = {}
    assert fg.fetch_and_normalize({**school, "departments": school["departments"][:1]},
                                  deep=True, unit_ledger=alone) == []
    assert fg._ACTIVE_COVERAGE is None and list(alone) == ["shut"]
    assert ledger["open"]["fetch_status"] == ledger["link"]["fetch_status"] == "ok"


def test_the_json_and_browser_readers_ask_for_nothing_robots_txt_shuts_out(monkeypatch):
    import sys
    import types

    import requests

    from src.collectors import ucb_common

    started: list[str] = []
    monkeypatch.setattr("requests.get", lambda url, **_kw: started.append(url))
    browser = types.ModuleType("playwright.sync_api")
    browser.sync_playwright = lambda: started.append("browser")
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", browser)
    monkeypatch.setitem(ucb_common.ROBOTS_RULES, "rules.example.edu", {"disallow": ("/*?",)})

    assert fg._wp_get_json("https://rules.example.edu/wp-json/people?per_page=100") is None
    assert fg._render_soup("https://rules.example.edu/people?view=all") is None
    rows, _stated, failure = fg._walk_json_pages(
        {"url": "https://rules.example.edu/api/people"}, {"param": "page"}, {}, requests)
    assert (rows, failure) == ([], "robots_disallowed")
    assert started == []


def test_the_readers_that_call_requests_themselves_ask_for_nothing_robots_txt_shuts_out(monkeypatch):
    """The address is judged as it would go out, query parameters included, and
    an address the rules leave open is asked for exactly as before."""
    from src.collectors import ucb_common

    started: list[tuple] = []
    monkeypatch.setattr("requests.get", lambda url, **kw: started.append(("get", url, kw)) or "answer")
    monkeypatch.setattr("requests.post", lambda url, **kw: started.append(("post", url, kw)) or "answer")
    monkeypatch.setitem(ucb_common.ROBOTS_RULES, "rules.example.edu", {"disallow": ("/*?", "/shut/")})

    with pytest.raises(fg._RobotsShut):
        fg._ask("get", "https://rules.example.edu/api/people", params={"page": 2})
    with pytest.raises(fg._RobotsShut):
        fg._ask("post", "https://rules.example.edu/shut/search", data={"q": "x"})
    assert started == []

    assert fg._ask("get", "https://rules.example.edu/api/people", timeout=5) == "answer"
    assert fg._ask("post", "https://open.example.edu/search", data={"q": "x"}) == "answer"
    assert started == [("get", "https://rules.example.edu/api/people", {"timeout": 5}),
                       ("post", "https://open.example.edu/search", {"data": {"q": "x"}})]


def test_a_reader_whose_address_is_built_at_run_time_reads_nothing_from_a_shut_host(monkeypatch):
    from src.collectors import ucb_common

    started: list[str] = []
    monkeypatch.setattr("requests.get", lambda url, **_kw: started.append(url))
    monkeypatch.setitem(ucb_common.ROBOTS_RULES, "profiles.digitalmeasures.com", {"disallow": ("/",)})

    assert fg._fetch_digitalmeasures_profile(
        "https://open.example.edu/profile?username=asample", {"client": "x", "report": "1"}) == ("", "")
    assert started == []


def test_the_roster_walk_sees_an_address_kept_in_a_set(monkeypatch):
    from src.collectors import ucb_common

    monkeypatch.setitem(ucb_common.ROBOTS_RULES, "closed.example.edu", {"disallow": ("/",)})

    assert fg._robots_shut_roster(
        {"short": "X", "scrape": {"pages": frozenset({"https://closed.example.edu/people"})}}
    ) == "https://closed.example.edu/people"
    assert fg._robots_shut_roster(
        {"short": "X", "directory_url": "https://closed.example.edu/people",
         "scrape": {"url": "https://open.example.edu/people"}}) is None


@pytest.mark.parametrize("key", ["directory_url", "faculty", "id_names", "absence_holds",
                                 "profile_id_names", "profile_enrich"])
def test_an_address_that_is_no_roster_address_does_not_stop_the_unit(monkeypatch, key):
    """The link shown with the unit, its curated people, its pins and holds
    and its per-person profile block are not what the roster read asks for;
    each profile request is checked when it is made."""
    from src.collectors import ucb_common

    monkeypatch.setitem(ucb_common.ROBOTS_RULES, "closed.example.edu", {"disallow": ("/",)})

    assert fg._robots_shut_roster(
        {"short": "X", key: {"somewhere": ["https://closed.example.edu/people/sample"]},
         "scrape": {"url": "https://open.example.edu/people"}}) is None
    assert fg._robots_shut_roster(
        {"short": "X", "scrape": {"url": "https://open.example.edu/people",
                                  "extra": {"somewhere": ["https://closed.example.edu/people/sample"]}}}
    ) == "https://closed.example.edu/people/sample"


def test_a_unit_whose_feed_address_robots_txt_shuts_out_is_stopped_before_it_asks(monkeypatch):
    """The WordPress reader's address is not written in the config; it is put
    together from the base and the post type."""
    from src.collectors import ucb_common

    monkeypatch.setitem(ucb_common.ROBOTS_RULES, "closed.example.edu", {"disallow": ("*/wp-json/*",)})
    feed = {"type": "wp", "base": "https://closed.example.edu/", "post_type": "person", "query": "&group=3"}

    assert fg._robots_shut_roster({"short": "X", "api": feed}) == (
        "https://closed.example.edu/wp-json/wp/v2/person?per_page=100&page=1&group=3")
    assert fg._robots_shut_roster({"short": "X", "api": {**feed, "base": "https://open.example.edu"}}) is None


def test_no_read_in_the_faculty_reader_calls_requests_past_the_robots_guard():
    """A new reader that calls ``requests.get`` or ``requests.post`` itself would
    ask for an address without anyone looking at its host's rules. The three
    functions named here check the address before they call."""
    import ast
    import inspect

    guarded = {"_ask", "_wp_get_json", "_walk_json_pages"}
    tree = ast.parse(inspect.getsource(fg))
    direct = []
    for func in ast.walk(tree):
        if not isinstance(func, ast.FunctionDef | ast.AsyncFunctionDef) or func.name in guarded:
            continue
        for node in ast.walk(func):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in {"get", "post", "request", "head"}
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "requests"):
                direct.append((func.name, node.lineno))
    assert direct == []
    for name in guarded - {"_ask"}:
        assert "robots_disallowed(" in inspect.getsource(getattr(fg, name))
    # A browser navigation is a request too.
    browsers = {func.name for func in ast.walk(tree)
                if isinstance(func, ast.FunctionDef) and not func.name.startswith("test")
                and any(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "goto" for node in ast.walk(func))}
    assert browsers == {"_render_soup", "_render_paginated_soup", "_krieger_rows"}
    for name in browsers:
        assert "robots_disallowed(" in inspect.getsource(getattr(fg, name))
        # Nor is a browser started for a page whose host refuses the plain request.
        assert "_render_refused(" in inspect.getsource(getattr(fg, name))


# --- JHU Krieger table: the browser is for the table's JavaScript only ------
#
# krieger.jhu.edu answers a plain request with 403 and ``cf-mitigated:
# challenge``. Until 2026-12-24 the reader opened the page in headless
# Chromium anyway and polled until the challenge cleared.

_KRIEGER_CHALLENGE = ("<html><head><title>Just a moment...</title></head><body>"
                      "<script src='/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1'></script></body></html>")
_KRIEGER_PAGE = "<html><head><title>Faculty Directory</title></head><body><table id='tablepress-54'></table></body></html>"
_KRIEGER_TABLE = [
    ["Example, Alex", "Chemistry", "Professor", "<a href='mailto:aexample1@jhu.example'>aexample1@jhu.example</a>"],
    ["Sample, Robin", "Chemistry", "Senior Lecturer", "<a href='mailto:rsample2@jhu.example'>rsample2@jhu.example</a>"],
    ["Placeholder, Kim", "History", "Associate Professor", ""],
]


class _PlainAnswer:
    """What a site answered a plain request with."""

    def __init__(self, status, html="", headers=None):
        self.status_code, self.content = status, html.encode()
        self.headers = {"cf-mitigated": "challenge"} if status == 403 and headers is None else headers or {}


def _plain_answers(monkeypatch, answer):
    """Every plain request before a render gets ``answer`` (a _PlainAnswer, or
    a function of the address); returns the addresses asked."""
    from src.collectors import ucb_common

    asked = []

    def plain_answer(url):
        asked.append(url)
        return answer(url) if callable(answer) else answer

    monkeypatch.setattr(ucb_common, "_plain_answer", plain_answer)
    return asked


def _krieger(monkeypatch, plain, shown=None, close_fails=False, answered=None):
    """The plain answer and, when the browser may start, the page it is shown
    (``answered`` is the site's answer to the browser's own request).
    Returns what was asked of the site and what the reader did in the browser."""
    import sys
    import types

    asked, did = _plain_answers(monkeypatch, plain), []

    class Page:
        def goto(self, url, **_):
            did.append("goto")
            return answered

        def content(self):
            return shown

        def wait_for_timeout(self, _ms):
            did.append("wait")

        def evaluate(self, _script):
            did.append("evaluate")
            return _KRIEGER_TABLE

    class Browser:
        def new_context(self, **_):
            return types.SimpleNamespace(new_page=Page)

        def close(self):
            if close_fails:
                raise RuntimeError("the browser was already gone")
            did.append("close")

    class Session:
        chromium = types.SimpleNamespace(launch=lambda **_: Browser())

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    def start():
        if shown is None:
            # The reader swallows what the browser raises, so the start is recorded too.
            did.append("browser started")
            raise AssertionError("the browser was started for a page the site refused")
        if isinstance(shown, Exception):
            raise shown
        return Session()

    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = start
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)
    monkeypatch.setattr(fg, "_KRIEGER_CACHE", {})
    return asked, did


def _krieger_unit(monkeypatch):
    from src.collectors.schools import jhu_faculty

    dept = next(d for d in jhu_faculty.SCHOOL["departments"]
                if (d.get("krieger_table") or {}).get("department") == "Chemistry")
    ledger: dict = {}
    records = fg.fetch_and_normalize({**jhu_faculty.SCHOOL, "departments": [dept]}, deep=True, unit_ledger=ledger)
    [unit] = ledger.values()
    return records, unit


def test_krieger_is_not_read_when_the_site_refuses_the_plain_request(monkeypatch):
    asked, did = _krieger(monkeypatch, _PlainAnswer(403, _KRIEGER_CHALLENGE))

    records, unit = _krieger_unit(monkeypatch)

    assert asked == [fg._KRIEGER_URL] and did == []
    assert records == []
    # A failed read, with the site's answer as the reason: that is what keeps
    # the unit's stored rows and retires nobody on it.
    assert (unit["fetch_status"], unit["failure_reason"]) == ("failed", "http_403")
    from src.normalizers.deactivate_stale_faculty import unit_retirement_authority

    assert unit_retirement_authority(unit, 20) == (False, "fetch_failed")
    assert fg._krieger_rows() == [] and asked == [fg._KRIEGER_URL], "asked once per run"


def test_krieger_is_not_read_when_the_plain_answer_is_a_challenge_page(monkeypatch):
    asked, did = _krieger(monkeypatch, _PlainAnswer(200, _KRIEGER_CHALLENGE))

    assert fg._krieger_rows() == []
    assert did == [] and fg._KRIEGER_CACHE["failure"] == "challenge_page"


def test_krieger_does_not_wait_out_a_challenge_shown_to_the_browser(monkeypatch):
    asked, did = _krieger(monkeypatch, _PlainAnswer(200, _KRIEGER_PAGE), shown=_KRIEGER_CHALLENGE)

    _records, unit = _krieger_unit(monkeypatch)

    assert did == ["goto", "close"], "no polling for the challenge to clear, and the table is not asked for"
    assert (unit["fetch_status"], unit["failure_reason"]) == ("failed", "challenge_page")


def test_krieger_goes_on_to_the_browser_when_the_plain_request_gets_no_answer(monkeypatch):
    # A timeout or a dropped connection is not the site refusing. The browser's
    # own request is still checked for a refusal.
    asked, did = _krieger(monkeypatch, None, shown=_KRIEGER_PAGE)

    records, unit = _krieger_unit(monkeypatch)

    assert asked == [fg._KRIEGER_URL] and did == ["goto", "evaluate", "close"]
    assert len(records) == 1 and (unit["fetch_status"], unit["failure_reason"]) == ("ok", None)


def test_a_browser_that_fails_before_the_table_is_read_is_a_failed_read(monkeypatch):
    _asked, _did = _krieger(monkeypatch, _PlainAnswer(200, _KRIEGER_PAGE), shown=RuntimeError("no browser"))

    _records, unit = _krieger_unit(monkeypatch)

    assert (unit["fetch_status"], unit["failure_reason"]) == ("failed", "rendered_directory_unavailable")


def test_krieger_is_not_read_when_the_site_refuses_the_browsers_own_request(monkeypatch):
    import types

    refusal = types.SimpleNamespace(status=403, headers={"cf-mitigated": "challenge"})
    _asked, did = _krieger(monkeypatch, _PlainAnswer(200, _KRIEGER_PAGE), shown=_KRIEGER_PAGE, answered=refusal)

    _records, unit = _krieger_unit(monkeypatch)

    assert did == ["goto", "close"]
    assert (unit["fetch_status"], unit["failure_reason"]) == ("failed", "http_403")


def test_a_challenge_stays_the_reason_when_the_browser_then_fails_to_close(monkeypatch):
    _asked, did = _krieger(monkeypatch, _PlainAnswer(200, _KRIEGER_PAGE), shown=_KRIEGER_CHALLENGE, close_fails=True)

    _records, unit = _krieger_unit(monkeypatch)

    assert did == ["goto"]
    assert (unit["fetch_status"], unit["failure_reason"]) == ("failed", "challenge_page")


def test_krieger_without_a_browser_installed_is_a_failed_read(monkeypatch):
    import sys

    _krieger(monkeypatch, _PlainAnswer(200, _KRIEGER_PAGE), shown=_KRIEGER_PAGE)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)

    _records, unit = _krieger_unit(monkeypatch)

    assert (unit["fetch_status"], unit["failure_reason"]) == ("failed", "rendered_directory_unavailable")


def test_krieger_keeps_the_table_it_read_when_the_browser_fails_to_close(monkeypatch):
    _asked, did = _krieger(monkeypatch, _PlainAnswer(200, _KRIEGER_PAGE), shown=_KRIEGER_PAGE, close_fails=True)

    records, unit = _krieger_unit(monkeypatch)

    assert did == ["goto", "evaluate"]
    assert [r["pi_name"] for r in records] == ["Alex Example"]
    assert (unit["fetch_status"], unit["failure_reason"]) == ("ok", None)


def test_krieger_reads_the_table_from_a_page_the_site_serves(monkeypatch):
    asked, did = _krieger(monkeypatch, _PlainAnswer(200, _KRIEGER_PAGE), shown=_KRIEGER_PAGE)

    records, unit = _krieger_unit(monkeypatch)

    assert asked == [fg._KRIEGER_URL] and did == ["goto", "evaluate", "close"]
    assert [(r["pi_name"], r["metadata"]["faculty_title"], r["contact_email"]) for r in records] == [
        ("Alex Example", "Professor", "aexample1@jhu.example")]
    assert (unit["fetch_status"], unit["failure_reason"]) == ("ok", None)


# --- the renderer does not sit through a refusal ----------------------------

_GRID_PAGE = "<html><head><title>People</title></head><body><div class='card'>Alex Example</div></body></html>"
_EMPTY_GRID = "<html><head><title>People</title></head><body><div id='app'></div></body></html>"
_RENDERED = "https://people.example.edu/faculty"


def _render_browser(monkeypatch, shown, status=200, headers=None, close_fails=False):
    """A browser that is shown ``shown`` (a list is what it holds each time it
    is read, the last one from then on; an exception is a read that fails) and
    whose own request for the page is answered with ``status`` (a number, or
    a function of the address) and ``headers``; returns what the renderer did."""
    import sys
    import types

    did = []
    held = list(shown) if isinstance(shown, list) else [shown]

    class Page:
        url = _RENDERED

        def goto(self, url, **_):
            did.append("goto")
            return types.SimpleNamespace(status=status(url) if callable(status) else status, headers=headers or {})

        def wait_for_timeout(self, _ms):
            did.append("wait")

        def wait_for_selector(self, _selector, **_):
            did.append("wait")

        def content(self):
            did.append("content")
            now = held.pop(0) if len(held) > 1 else held[0]
            if isinstance(now, Exception):
                raise now
            return now

        def eval_on_selector_all(self, _selector, _script):
            did.append("cards")
            return []

        def query_selector(self, _selector):
            return None

    class Browser:
        def new_context(self, **_):
            return types.SimpleNamespace(new_page=Page)

        def close(self):
            if close_fails:
                raise RuntimeError("the browser was already gone")
            did.append("close")

    class Session:
        chromium = types.SimpleNamespace(launch=lambda **_: Browser())

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

    sync_api = types.ModuleType("playwright.sync_api")
    sync_api.sync_playwright = Session
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.sync_api", sync_api)
    return did


def _rendered(read):
    from src.collectors import ucb_common

    with ucb_common.observe_fetch_failure() as receipt:
        return read(), receipt.get("reason")


@pytest.mark.parametrize("read", [
    pytest.param(lambda: fg._render_soup(_RENDERED, expect_selector="div.card"), id="page"),
    pytest.param(lambda: fg._render_paginated_soup(_RENDERED, "page", 3, "div.card"), id="hash-router"),
])
@pytest.mark.parametrize("plain, reason", [
    (_PlainAnswer(403), "http_403"),
    (_PlainAnswer(401, headers={}), "http_401"),
    (_PlainAnswer(202, headers={"x-amzn-waf-action": "challenge"}), "challenge_page"),
    (_PlainAnswer(200, _KRIEGER_CHALLENGE), "challenge_page"),
])
def test_a_page_is_not_rendered_on_a_host_that_refuses_the_plain_request(monkeypatch, read, plain, reason):
    asked = _plain_answers(monkeypatch, plain)
    did = _render_browser(monkeypatch, _GRID_PAGE)

    assert _rendered(read) == (None, reason)
    assert asked == [_RENDERED] and did == []
    assert _rendered(read) == (None, reason) and asked == [_RENDERED], "the host is asked once a run"


@pytest.mark.parametrize("read, done", [
    pytest.param(lambda: fg._render_soup(_RENDERED, expect_selector="div.card"), ["goto", "close"], id="page"),
    pytest.param(lambda: fg._render_paginated_soup(_RENDERED, "page", 3, "div.card"), ["goto", "close"], id="hash-router"),
])
@pytest.mark.parametrize("status, headers, reason", [
    (403, {}, "http_403"),
    (200, {"cf-mitigated": "challenge"}, "challenge_page"),
])
def test_a_refusal_of_the_browsers_own_request_ends_the_render(monkeypatch, read, done, status, headers, reason):
    _plain_answers(monkeypatch, _PlainAnswer(200, _GRID_PAGE))
    did = _render_browser(monkeypatch, _GRID_PAGE, status, headers)

    assert _rendered(read) == (None, reason)
    assert did == done, "nothing is waited for and the page is not read"


@pytest.mark.parametrize("read", [
    pytest.param(lambda: fg._render_soup(_RENDERED, expect_selector="div.card"), id="page"),
    pytest.param(lambda: fg._render_soup(_RENDERED, bounded=True), id="page within the import reader's limits"),
    pytest.param(lambda: fg._render_paginated_soup(_RENDERED, "page", 3, "div.card"), id="hash-router"),
])
def test_a_challenge_page_shown_to_the_browser_ends_the_render_before_any_wait(monkeypatch, read):
    asked = _plain_answers(monkeypatch, _PlainAnswer(200, _GRID_PAGE))
    did = _render_browser(monkeypatch, _KRIEGER_CHALLENGE)

    assert _rendered(read) == (None, "challenge_page")
    assert did == ["goto", "content", "close"], "not waited out, not retried"
    # That is the host's answer for the run: its next page starts no browser.
    assert _rendered(lambda: fg._render_soup(_RENDERED + "/page/2")) == (None, "challenge_page")
    assert did == ["goto", "content", "close"] and asked == [_RENDERED]


@pytest.mark.parametrize("read", [
    pytest.param(lambda: fg._render_soup(_RENDERED, expect_selector="div.card"), id="page"),
    pytest.param(lambda: fg._render_paginated_soup(_RENDERED, "page", 3, "div.card"), id="hash-router"),
])
def test_a_challenge_that_takes_the_pages_place_during_the_settle_is_not_retried(monkeypatch, read):
    _plain_answers(monkeypatch, _PlainAnswer(200, _GRID_PAGE))
    did = _render_browser(monkeypatch, [_EMPTY_GRID, _KRIEGER_CHALLENGE])

    assert _rendered(read) == (None, "challenge_page")
    assert did.count("goto") == 1 and "cards" not in did
    assert _rendered(lambda: fg._render_soup(_RENDERED + "/page/2")) == (None, "challenge_page")
    assert did.count("goto") == 1, "remembered for the host"


def test_a_page_that_cannot_be_read_while_it_redirects_is_read_after_the_settle(monkeypatch):
    _plain_answers(monkeypatch, _PlainAnswer(200, _GRID_PAGE))
    did = _render_browser(monkeypatch, [RuntimeError("the page is navigating"), _GRID_PAGE])

    soup, reason = _rendered(lambda: fg._render_soup(_RENDERED, expect_selector="div.card"))
    assert reason is None and [card.get_text() for card in soup.select("div.card")] == ["Alex Example"]
    assert did.count("goto") == 1, "one browser: the failed read is not a failed render"


def test_a_hash_router_that_cannot_be_read_while_it_redirects_is_still_walked(monkeypatch):
    _plain_answers(monkeypatch, _PlainAnswer(200, _GRID_PAGE))
    did = _render_browser(monkeypatch, [RuntimeError("the page is navigating"), _GRID_PAGE])

    assert _rendered(lambda: fg._render_paginated_soup(_RENDERED, "page", 3, "div.card")) == (None, None)
    assert did[:5] == ["goto", "content", "wait", "content", "cards"], "the grid is read; this stub's is empty"


def test_a_refused_page_is_not_asked_for_again_when_the_browser_fails_to_close(monkeypatch):
    _plain_answers(monkeypatch, _PlainAnswer(200, _GRID_PAGE))
    did = _render_browser(monkeypatch, _KRIEGER_CHALLENGE, close_fails=True)

    assert _rendered(lambda: fg._render_soup(_RENDERED, expect_selector="div.card")) == (None, "challenge_page")
    assert did == ["goto", "content"]


def test_a_bare_403_to_the_browser_is_that_pages_answer_on_a_host_that_serves_plain_requests(monkeypatch):
    asked = _plain_answers(monkeypatch, _PlainAnswer(200, _GRID_PAGE))
    did = _render_browser(monkeypatch, _GRID_PAGE, 403)
    first, second, third = (f"{_RENDERED}/{page}" for page in "abc")

    assert _rendered(lambda: fg._render_soup(first)) == (None, "http_403")
    assert _rendered(lambda: fg._render_soup(first)) == (None, "http_403")
    assert did.count("goto") == 1, "a caller that asks for the page again starts no second browser"
    # Forbidden pages on a host that serves are each their own: two of them do
    # not stop the third from being asked for.
    assert _rendered(lambda: fg._render_soup(second)) == (None, "http_403") and did.count("goto") == 2
    assert _rendered(lambda: fg._render_soup(third)) == (None, "http_403") and did.count("goto") == 3
    assert "wait" not in did and asked == [first], "the plain request had been served"


def test_two_pages_refused_to_the_browser_close_a_host_that_answers_no_plain_request(monkeypatch):
    asked = _plain_answers(monkeypatch, None)
    did = _render_browser(monkeypatch, _GRID_PAGE, 403)
    pages = [f"{_RENDERED}/{page}" for page in "abcd"]

    for page in pages:
        assert _rendered(lambda page=page: fg._render_soup(page)) == (None, "http_403")
    # Silence is not the host serving: the second forbidden page is its answer.
    assert did.count("goto") == 2 and asked == pages[:2]


def test_a_host_that_served_after_one_silence_is_not_closed_by_forbidden_pages(monkeypatch):
    pages = [f"{_RENDERED}/{page}" for page in "abcd"]
    asked = _plain_answers(monkeypatch, lambda url: None if url == pages[0] else _PlainAnswer(200, _GRID_PAGE))
    did = _render_browser(monkeypatch, _GRID_PAGE, 403)

    for page in pages:
        assert _rendered(lambda page=page: fg._render_soup(page)) == (None, "http_403")
    # One request went unanswered and the next was served: the host is being read.
    assert did.count("goto") == 4 and asked == pages[:2]


_STAFF_PROFILE = ("<html><head><title>Sam Sample</title></head><body><h1>Sam Sample</h1>"
                  "<p class='rank'>Office Manager</p></body></html>")


@pytest.mark.parametrize("forbidden, recorded", [
    pytest.param(1, None, id="one profile forbidden, the rest read"),
    pytest.param(3, "http_403", id="every profile forbidden"),
])
def test_a_sitemap_unit_is_a_refused_read_only_when_no_profile_was_served(monkeypatch, forbidden, recorded):
    profiles = [f"{_RENDERED}/person-{n}" for n in range(3)]
    monkeypatch.setattr(fg, "_sitemap_collect", lambda _cfg: profiles)
    monkeypatch.setattr(fg, "_ACTIVE_COVERAGE", {})
    _plain_answers(monkeypatch, _PlainAnswer(200, _GRID_PAGE))
    did = _render_browser(monkeypatch, _STAFF_PROFILE,
                          status=lambda url: 403 if url in profiles[:forbidden] else 200)
    dept = {"short": "X", "sitemap": {"profile_render": True, "selectors": {"name": "h1", "title": "p.rank"},
                                      "ladder_filter": {"require": "professor"}}}

    # Nobody is emitted either way: the profiles that were served are staff.
    assert fg._fetch_sitemap_directory(dept) == []
    assert did.count("goto") == 3, "a forbidden profile does not close a host that serves plain requests"
    assert fg._ACTIVE_COVERAGE.get("_directory_fetch_failure") == recorded


def test_a_profile_pass_that_renders_is_not_run_on_a_host_that_refuses(monkeypatch):
    asked = _plain_answers(monkeypatch, _PlainAnswer(403))
    did = _render_browser(monkeypatch, _GRID_PAGE)
    enrich = {"render": True, "email_selector": "a[href^='mailto:']"}
    first, second = f"{_RENDERED}/person-1", f"{_RENDERED}/person-2"

    for profile in (first, second):
        found = fg._enrich_profile(profile, enrich, expected_name="Alex Example")
        assert tuple(found) == ("", "", [], None, False)
        assert found.contact_instruction_capture["status"] == "failed"
    assert did == [] and asked == [first], "no browser starts, and the host is asked once"


def test_a_grid_that_has_not_hydrated_is_still_tried_again(monkeypatch):
    _plain_answers(monkeypatch, _PlainAnswer(200, _GRID_PAGE))
    did = _render_browser(monkeypatch, _EMPTY_GRID)

    assert _rendered(lambda: fg._render_soup(_RENDERED, expect_selector="div.card")) == (None, None)
    assert did.count("goto") == 3


@pytest.mark.parametrize("plain", [
    pytest.param(_PlainAnswer(200, _GRID_PAGE), id="served"),
    pytest.param(_PlainAnswer(404, _GRID_PAGE), id="a 404 with the real page"),
    pytest.param(_PlainAnswer(503), id="a server error"),
    pytest.param(None, id="no answer"),
])
def test_a_page_whose_host_does_not_refuse_is_rendered(monkeypatch, plain):
    _plain_answers(monkeypatch, plain)
    did = _render_browser(monkeypatch, _GRID_PAGE)

    soup, reason = _rendered(lambda: fg._render_soup(_RENDERED, expect_selector="div.card"))
    assert reason is None and [card.get_text() for card in soup.select("div.card")] == ["Alex Example"]
    assert did.count("goto") == 1
