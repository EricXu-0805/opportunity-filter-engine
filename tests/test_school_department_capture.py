"""Department-level capture and per-person profile links (backlog D23).

Two coarse spots in the faculty corpus, both fixed in the collector configs so
the data changes through the normal refresh:

* JHU School of Medicine and Northwestern's Feinberg School of Medicine landed
  every professor under the school umbrella although their committed seeds
  already carry the department; ``json_dir`` now reads it, keeping only names on
  the school's own department list and falling back to the umbrella otherwise.
* Six schools (UCR, ASU, UF, Iowa, Houston, Utah) stored the department's
  directory page as the profile link of every professor whose feed or card had
  no link. ``json_dir`` gained ``link_template`` / ``link_rewrite`` for feeds that
  carry a person id but no absolute URL, and the scrape units gained link
  selectors.

Fixtures under ``tests/fixtures/school_department_capture`` are trimmed copies
of the live pages and feeds (2026-10-09), with names and addresses replaced.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from pathlib import Path

import pytest

from src.collectors import faculty_graph as fg

FIXTURES = Path(__file__).parent / "fixtures" / "school_department_capture"


def _feed(monkeypatch, payload):
    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return payload

    monkeypatch.setattr("requests.get", lambda *a, **k: _Resp())


class _Page:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


# --- engine: json_dir link_template / link_rewrite ---------------------------

class TestJsonDirLinkTemplate:
    def test_template_builds_a_per_person_url_from_record_fields(self, monkeypatch):
        _feed(monkeypatch, [{"name": "Ada Byron", "title": "Professor",
                             "ids": {"net": "ada b"}}])
        people = fg._fetch_json_dir({"short": "X", "json_dir": {
            "url": "https://feed.example.edu/api", "name_fields": ["name"],
            "link_template": "https://profiles.example.edu/p/{ids.net}"}})
        # Dotted path, and the value is quoted so it cannot add path segments.
        assert people[0]["url"] == "https://profiles.example.edu/p/ada%20b"

    def test_link_field_value_wins_over_the_template(self, monkeypatch):
        _feed(monkeypatch, [
            {"name": "Ada Byron", "id": "1", "site": "https://ada.example.org/"},
            {"name": "Bob Lee", "id": "2", "site": None},
        ])
        people = fg._fetch_json_dir({"short": "X", "json_dir": {
            "url": "https://feed.example.edu/api", "name_fields": ["name"],
            "link_field": "site",
            "link_template": "https://dir.example.edu/profile/{id}"}})
        assert [p["url"] for p in people] == [
            "https://ada.example.org/", "https://dir.example.edu/profile/2"]

    def test_missing_template_field_leaves_the_link_empty(self, monkeypatch):
        _feed(monkeypatch, [{"name": "Ada Byron", "id": ""},
                            {"name": "Bob Lee"}])
        people = fg._fetch_json_dir({"short": "X", "json_dir": {
            "url": "https://feed.example.edu/api", "name_fields": ["name"],
            "link_template": "https://dir.example.edu/profile/{id}"}})
        # "" falls back to the directory URL in _normalize — never a half-built
        # ".../profile/" that would be shared by everyone without an id.
        assert [p["url"] for p in people] == ["", ""]

    def test_rewrite_maps_a_staging_link_to_the_public_host(self, monkeypatch):
        _feed(monkeypatch, [
            {"name": "Ada Byron", "link": "http://cop-a2.sites.example.edu/blog/profile/byron-ada/"},
            {"name": "Bob Lee", "link": "http://cop-a2.sites.example.edu/profile/lee-bob-1/"},
            {"name": "Cy Dee", "link": "http://cop-a2.sites.example.edu/blog/news/2020/"},
        ])
        people = fg._fetch_json_dir({"short": "X", "json_dir": {
            "url": "https://feed.example.edu/api", "name_fields": ["name"],
            "link_field": "link",
            "link_rewrite": [r"^https?://[^/]+(?:/blog)?/profile/([^/?#]+)/?$",
                             r"https://pharmacy.example.edu/profile/\1/"]}})
        # A link that does not have the profile shape is dropped, not kept: the
        # staging host is unreachable from outside the campus network.
        assert [p["url"] for p in people] == [
            "https://pharmacy.example.edu/profile/byron-ada/",
            "https://pharmacy.example.edu/profile/lee-bob-1/",
            ""]


class TestJsonDirNestedRecords:
    def test_records_key_may_be_a_dotted_path(self, monkeypatch):
        _feed(monkeypatch, {"success": True, "data": {"results": {"profiles": [
            {"name": "Ada Byron", "title": "Professor"}]}}})
        people = fg._fetch_json_dir({"short": "X", "json_dir": {
            "url": "https://feed.example.edu/api", "name_fields": ["name"],
            "records_key": "data.results.profiles"}})
        assert [p["name"] for p in people] == ["Ada Byron"]

    def test_a_plain_records_key_reads_exactly_like_dict_get(self, monkeypatch):
        # Every json_dir config before PHHP used a dotless records_key; the
        # dotted-path change must leave their result untouched.
        monkeypatch.setattr("requests.get", lambda *a, **k: _Page(
            {"results": [{"name": "Ada Byron"}]}))
        people = fg._fetch_json_dir({"short": "X", "json_dir": {
            "url": "https://feed.example.edu/api", "name_fields": ["name"],
            "records_key": "results"}})
        assert [p["name"] for p in people] == ["Ada Byron"]

    @pytest.mark.parametrize("payload", [
        {"other": [{"name": "Ada Byron"}]},   # key missing
        {"results": None},                    # key null
        {"results": "oops"},                  # not a list
    ])
    def test_a_plain_records_key_with_no_list_yields_no_people_when_paged(
            self, monkeypatch, payload):
        monkeypatch.setattr("requests.get", lambda *a, **k: _Page(payload))
        people = fg._fetch_json_dir({"short": "X", "json_dir": {
            "url": "https://feed.example.edu/api", "name_fields": ["name"],
            "records_key": "results", "paginate": {"max": 2}}})
        assert people == []


# --- engine: json_dir total_key — a walk that read the roster it states -------

_ADA = {"name": "Ada Byron", "title": "Professor", "url": "https://x.edu/p/ada"}
_SAM = {"name": "Sam Staff", "title": "Program Coordinator", "url": "https://x.edu/p/sam"}
_CY = {"name": "Cy Gamma", "title": "Associate Professor", "url": "https://x.edu/p/cy"}
_FEED = {1: {"count": 3, "rows": [_ADA, _SAM]}, 2: {"count": 3, "rows": [_CY]},
         3: {"count": 3, "rows": []}}


class TestJsonDirStatedTotal:
    """Every json_dir unit reported an all-zero roster coverage, which the stale
    pass reads as an empty roster, so a JSON roster could never retire anyone.
    A paged feed that states its size can prove the walk read every row; a page
    that failed, a roster longer than the walk's cap, a total that moved mid-walk
    or a reorder that served one row twice and another never must then withhold
    the unit rather than retire the people unread."""

    @staticmethod
    def _unit(monkeypatch, pages, **json_dir):
        def get(url, **_kw):
            page = pages[int(url.rsplit("page=", 1)[1])]
            if isinstance(page, Exception):
                raise page
            return _Page(page)

        monkeypatch.setattr("requests.get", get)
        school = {"school_slug": "x", "source": "x_faculty", "organization": "X University",
                  "id_prefix": "x", "location": "Somewhere",
                  "departments": [{"short": "X", "name": "Department of X", "majors": [],
                                   "directory_url": "https://x.edu/people",
                                   "json_dir": {"url": "https://x.edu/api?all=1",
                                                "records_key": "rows",
                                                "name_fields": ["name"], "link_field": "url",
                                                "total_distinct_key": "url",
                                                "paginate": {"param": "page", "max": 5},
                                                "ladder_filter": {"require": "professor"},
                                                **json_dir}}]}
        ledger: dict = {}
        fg.fetch_and_normalize(school, deep=True, unit_ledger=ledger)
        return ledger["x"]

    def test_only_a_feed_that_states_its_total_counts_its_rows(self, monkeypatch):
        from src.normalizers.deactivate_stale_faculty import unit_identity_completeness
        unit = self._unit(monkeypatch, _FEED, total_key="count")
        assert {k: v for k, v in unit["coverage"].items() if v} == {
            "raw_roster_rows": 3, "parsed_faculty_rows": 2,
            "classified_nonfaculty_rows": 1}
        assert unit_identity_completeness(unit) == (True, "identity_complete")
        # Without one, the unit reports what every json_dir unit reported before.
        unit = self._unit(monkeypatch, _FEED)
        assert not any(unit["coverage"].values())
        assert "listed_identities" not in unit

    @pytest.mark.parametrize("pages, json_dir, reason", [
        pytest.param({**_FEED, 2: ConnectionError("reset")}, {},
                     "blocked_partial_render_rows", id="page-2-does-not-load"),
        pytest.param(_FEED, {"paginate": {"param": "page", "max": 1}},
                     "blocked_partial_render_rows", id="walk-stops-at-its-cap"),
        pytest.param({**_FEED, 2: {"count": 4, "rows": [_CY]}}, {},
                     "blocked_partial_render_rows", id="total-moves-mid-walk"),
        pytest.param({p: {"rows": v["rows"]} for p, v in _FEED.items()}, {},
                     "blocked_partial_render_rows", id="feed-states-no-total"),
        pytest.param({**_FEED, 1: {"count": 3, "rows": [_ADA, {"name": "Faculty",
                                                               "title": "Professor",
                                                               "url": "https://x.edu/p/f"}]}},
                     {}, "blocked_unparsed_rows", id="a-row-that-is-not-a-person"),
        # The feed reordered after page 1 was served: Sam slid onto page 2, so
        # Sam is read twice, Cy never, and the walk still reads 3 rows.
        pytest.param({**_FEED, 2: {"count": 3, "rows": [_SAM]}}, {},
                     "blocked_partial_render_rows", id="a-reorder-repeats-one-row-and-skips-another"),
        pytest.param({**_FEED, 2: {"count": 3, "rows": [dict(_CY, url="")]}}, {},
                     "blocked_partial_render_rows", id="a-row-without-its-key"),
        pytest.param(dict.fromkeys((1, 2), {"count": 3, "rows": [_ADA, _SAM, _CY]}),
                     {"paginate": {"param": "page", "max": 2}},
                     "blocked_partial_render_rows", id="the-server-ignores-the-page-parameter"),
    ])
    def test_a_walk_that_did_not_read_every_row_withholds_the_unit(
            self, monkeypatch, pages, json_dir, reason):
        from src.normalizers.deactivate_stale_faculty import unit_identity_completeness
        unit = self._unit(monkeypatch, pages, total_key="count", **json_dir)
        assert unit_identity_completeness(unit) == (False, reason)

    @pytest.mark.parametrize("stated_total, requests_per_page", [(True, 1), (False, 2)])
    def test_units_that_split_one_stated_total_feed_share_one_walk(
            self, monkeypatch, stated_total, requests_per_page):
        # UF PHHP splits one directory tree into three units by first name; one
        # walk means one request per page and one order of the feed per run.
        # Feeds without a stated total keep walking once per unit.
        from src.normalizers.deactivate_stale_faculty import unit_identity_completeness
        calls: Counter = Counter()

        def get(url, **_kw):
            calls[url] += 1
            return _Page(_FEED[int(url.rsplit("page=", 1)[1])])

        monkeypatch.setattr("requests.get", get)
        total = {"total_key": "count", "total_distinct_key": "url"} if stated_total else {}
        school = {"school_slug": "x", "source": "x_faculty", "organization": "X University",
                  "id_prefix": "x", "location": "Somewhere", "departments": [
                      {"short": short, "name": f"Department of {short}", "majors": [],
                       "directory_url": "https://x.edu/people",
                       "json_dir": {"url": "https://x.edu/api?all=1", "records_key": "rows",
                                    "name_fields": ["name"], "link_field": "url",
                                    "paginate": {"param": "page", "max": 5},
                                    "ladder_filter": {"require": "professor"},
                                    "field_filters": [{"field": "name", "include": f"^{short}"}],
                                    **total}}
                      for short in ("A", "C")]}
        ledger: dict = {}
        people = fg.fetch_and_normalize(school, deep=True, unit_ledger=ledger)
        assert sorted(p["pi_name"] for p in people) == ["Ada Byron", "Cy Gamma"]
        assert set(calls.values()) == {requests_per_page}
        if stated_total:
            assert [unit_identity_completeness(ledger[u]) for u in ("a", "c")] == [
                (True, "identity_complete")] * 2

    def test_a_required_title_keeps_a_row_without_one_out_and_withholds_the_unit(
            self, monkeypatch):
        from src.normalizers.deactivate_stale_faculty import unit_identity_completeness
        sam = dict(_SAM, title="")
        pages = {1: {"count": 3, "rows": [_ADA, sam]}, 2: {"count": 3, "rows": [_CY]},
                 3: {"count": 3, "rows": []}}

        def people(**json_dir):
            unit = self._unit(monkeypatch, pages, total_key="count", **json_dir)
            return unit, sorted(p.split("-")[2] for p in unit["observed_entity_ids"])

        unit, kept = people(require_title=True)
        assert len(kept) == 2
        assert unit["coverage"]["unparsed_rows"] == 1
        assert unit_identity_completeness(unit) == (False, "blocked_unparsed_rows")
        # The title it requires is the one a title_map leaves: a code the map
        # does not know is no title.
        unit, kept = people(require_title=True, title_map={"Professor": "Professor"})
        assert len(kept) == 1
        assert unit["coverage"]["unparsed_rows"] == 2
        # And a row with no title that the map gives one is kept.
        unit, kept = people(require_title=True, title_map={"_default": "Professor"})
        assert len(kept) == 3
        # Without it, a row with no title passes the ladder gate as before.
        unit, kept = people()
        assert len(kept) == 3
        assert unit_identity_completeness(unit) == (True, "identity_complete")

    @pytest.mark.parametrize("json_dir, error", [
        ({"paginate": None}, "X: json_dir total_key needs paginate"),
        ({"total_distinct_key": None}, "X: json_dir total_key needs total_distinct_key"),
    ])
    def test_a_stated_total_needs_a_paged_walk_and_a_row_key(
            self, monkeypatch, json_dir, error):
        with pytest.raises(ValueError, match=error):
            self._unit(monkeypatch, _FEED, total_key="count", **json_dir)


# --- retirement: a stored person a stated-total walk still lists -------------

def _person(name, title="Professor"):
    slug = name.lower().replace(" ", "-")
    return {"name": name, "title": title, "url": f"https://x.edu/p/{slug}",
            "email": f"{slug}@x.edu"}


_BO, _DI, _ED = _person("Bo Chen"), _person("Di Evans"), _person("Ed Fox")


class TestJsonDirStillListed:
    """Owner decision 2026-10-11: a stored person whom the directory still lists,
    by profile link or by an address only one row carries under their name, is
    not retired whatever the title gate makes of their row (UF PHHP lists Thomas
    A Pearson with no title). It is a per-row protection: the people the walk no
    longer lists are still retired."""

    @staticmethod
    def _run(monkeypatch, feeds):
        def get(url, **_kw):
            base, page = url.rsplit("page=", 1)
            rows = feeds[base.split("/api/")[1].split("?")[0]]
            return _Page({"count": len(rows), "rows": rows if page == "1" else []})

        monkeypatch.setattr("requests.get", get)
        school = {"school_slug": "x", "source": "x_faculty", "organization": "X University",
                  "id_prefix": "x", "location": "Somewhere", "departments": [
                      {"short": short, "name": f"Department of {short}", "majors": [],
                       "directory_url": "https://x.edu/people",
                       "json_dir": {"url": f"https://x.edu/api/{short}?all=1",
                                    "records_key": "rows", "name_fields": ["name"],
                                    "link_field": "url", "total_key": "count",
                                    "total_distinct_key": "name",
                                    "paginate": {"param": "page", "max": 3},
                                    "field_filters": [{"field": "title",
                                                       "include": "professor"}],
                                    "ladder_filter": {"require": "professor",
                                                      "drop": "emerit"}}}
                      for short in feeds]}
        ledger: dict = {}
        return fg.fetch_and_normalize(school, deep=True, unit_ledger=ledger), ledger

    def _retire(self, monkeypatch, before, after, edit=None, unlisted=()):
        """Store what ``before`` lists, re-walk ``after``, run the stale pass.
        The ``unlisted`` units record no listed rows, as an HTML roster does."""
        from datetime import date

        from src.normalizers.deactivate_stale_faculty import deactivate_stale_faculty, finalize_unit_ledger
        corpus, _ = self._run(monkeypatch, before)
        for r in corpus:
            r["metadata"]["last_seen_at"] = "2026-01-01T00:00:00"
            (edit or {}).get(r["pi_name"], dict)(r)
        fresh, ledger = self._run(monkeypatch, after)
        by_id = {r["id"]: r for r in corpus}
        for r in fresh:  # merge_into_processed: upsert by id
            if r["id"] in by_id:
                by_id[r["id"]].update(r)
            else:
                corpus.append(r)
        for unit in unlisted:
            del ledger[unit]["listed_identities"]
        finalize_unit_ledger(ledger, corpus, "x_faculty")
        counts = deactivate_stale_faculty(corpus, {"x_faculty": ledger},
                                          today=date(2026, 10, 11))
        retired = sorted(r["id"].split("-")[2] + "/" + r["pi_name"] for r in corpus
                         if r["metadata"].get("is_active") is False)
        return retired, counts, ledger

    @pytest.mark.parametrize("bo", [
        dict(_BO, title=""),
        dict(_BO, title="Professor Emeritus"),
        dict(_BO, title="Program Coordinator", email=None),  # by profile link
        dict(_BO, title="", url="https://x.edu/p/bo-chen-2"),  # by address
        dict(_BO, title="", url="https://x.edu/p/bo-chen-2", name="BO CHÉN"),
    ])
    def test_a_listed_person_the_gate_drops_stays_and_the_absent_are_retired(
            self, monkeypatch, bo):
        retired, counts, _ = self._retire(
            monkeypatch, {"X": [_BO, _DI, _ED]}, {"X": [bo, _DI]})
        assert retired == ["x/Ed Fox"]
        assert counts["records_preserved_still_listed"] == 1

    def test_a_listing_under_another_unit_keeps_a_row_whose_link_is_the_listing_page(
            self, monkeypatch):
        # Pearson: stored under the college with the college listing page as
        # his link, listed today only under Epidemiology, with no title.
        def listing_page(r):
            r["url"] = "https://x.edu/people"

        retired, _, _ = self._retire(
            monkeypatch, {"X": [_BO, _DI], "Y": [_ED]},
            {"X": [_DI], "Y": [_ED, dict(_BO, title="", url="https://x.edu/y/bo")]},
            edit={"Bo Chen": listing_page})
        assert retired == []

    def test_a_person_published_under_a_new_row_leaves_the_old_row_to_retire(
            self, monkeypatch):
        # The person is live in the new row; keeping the old one active beside
        # it would show them twice. The tombstone pass folds the retired row.
        retired, counts, _ = self._retire(
            monkeypatch, {"X": [_BO, _DI], "Y": [_ED]},
            {"X": [_DI], "Y": [_ED, dict(_BO, url="https://x.edu/y/bo")]})
        assert retired == ["x/Bo Chen"]
        assert counts["records_preserved_still_listed"] == 0

    def test_a_directory_page_link_lists_no_one(self, monkeypatch):
        def listing_page(r):
            r["url"] = "https://x.edu/people"

        office = {"name": "Front Office", "title": "Staff", "url": "https://x.edu/people/"}
        retired, _, _ = self._retire(
            monkeypatch, {"X": [_BO, _DI]}, {"X": [_DI, office]},
            edit={"Bo Chen": listing_page})
        assert retired == ["x/Bo Chen"]

    @pytest.mark.parametrize("rows_after", [
        # Bo left; his stored address is the office's, which a staff row carries.
        {"X": [_DI, dict(_person("Sam Staff", title="Program Coordinator"),
                         email="epi-office@x.edu")]},
        # Two rows carry it, one under a name that reads like his.
        {"X": [_DI, *(dict(_person(n, title="Program Coordinator"), email="epi-office@x.edu")
                      for n in ("Bea Chen", "Tia Staff"))]},
        # A row that names no person carries it, under another unit.
        {"X": [_DI], "Y": [_ED, {"name": "Epidemiology Front Office", "title": "Office",
                                 "url": "https://x.edu/y/office", "email": "epi-office@x.edu"}]},
    ], ids=["one-staff-row", "two-rows", "office-row-in-another-unit"])
    def test_an_office_address_keeps_no_one_whose_name_its_one_row_does_not_read(
            self, monkeypatch, rows_after):
        def office_address(r):
            r["contact_email"] = "epi-office@x.edu"

        retired, counts, _ = self._retire(
            monkeypatch, {"X": [_BO, _DI], "Y": [_ED]}, rows_after,
            edit={"Bo Chen": office_address})
        assert retired == ["x/Bo Chen"]
        assert counts["records_preserved_still_listed"] == 0

    def test_a_listing_keeps_no_one_in_a_unit_that_records_no_listed_rows(
            self, monkeypatch):
        # X stands for an HTML roster that dropped Bo; Y's directory lists him.
        retired, counts, _ = self._retire(
            monkeypatch, {"X": [_BO, _DI], "Y": [_ED]},
            {"X": [_DI], "Y": [_ED, dict(_BO, title="", url="https://x.edu/y/bo")]},
            unlisted=("x",))
        assert retired == ["x/Bo Chen"]

    def test_the_ledger_carries_no_listed_address_or_link(self, monkeypatch):
        sam = _person("Sam Staff", title="Program Coordinator")
        _, ledger = self._run(monkeypatch, {"X": [_DI, sam]})
        tokens = ledger["x"]["listed_identities"]
        assert len(tokens) == 4 and all(len(t) == 16 for t in tokens)
        assert ledger["x"]["listed_rows"] == 2
        dumped = json.dumps(ledger)
        assert "sam-staff" not in dumped
        assert "di-evans@x.edu" not in dumped

    def test_a_listed_digest_is_keyed_and_the_key_lasts_one_process(self, monkeypatch):
        # Without the key a digest must test no guessed address: it is no plain
        # hash of it, it changes with the key, and every process draws a new key.
        import hashlib
        import subprocess
        import sys

        from src.normalizers import deactivate_stale_faculty as deactivate
        value = "di-evans@x.edu evans d"
        token = deactivate.listed_token("email", value)
        for plain in ("di-evans@x.edu", value, f"email:{value}"):
            for algorithm in (hashlib.sha256, hashlib.sha1, hashlib.md5):
                assert token not in algorithm(plain.encode()).hexdigest()
        code = ("from src.normalizers.deactivate_stale_faculty import listed_token; "
                f"print(listed_token('email', {value!r}))")
        others = {subprocess.run([sys.executable, "-c", code], capture_output=True,
                                 text=True, check=True, cwd=Path(__file__).parents[1],
                                 ).stdout.strip() for _ in range(2)}
        assert len(others | {token}) == 3
        monkeypatch.setattr(deactivate, "_LISTED_KEY", b"another key")
        assert deactivate.listed_token("email", value) != token


# --- engine: json_dir department_field / department_units --------------------

_UNITS = {
    "prefix": "School of Medicine — ",
    "strip": r"^Clinical\s+",
    "names": ["Medicine", "Pediatrics", "Radiology and Radiological Science",
              "Neurology"],
    "aliases": {"Neurology - Davee Department": "Neurology"},
    "boundary": r"\s*$|\s*[(,]|\s+(?:Additional|Find)\b",
}


class TestJsonDirDepartment:
    def _people(self, monkeypatch, raws, units=_UNITS):
        _feed(monkeypatch, [{"name": f"Person {chr(65 + i)} Example", "dept": raw}
                            for i, raw in enumerate(raws)])
        cfg = {"url": "https://feed.example.edu/api", "name_fields": ["name"],
               "department_field": "dept"}
        if units is not None:
            cfg["department_units"] = units
        return fg._fetch_json_dir({"short": "X", "json_dir": cfg})

    def test_field_without_units_passes_the_value_through(self, monkeypatch):
        people = self._people(monkeypatch, ["Physics", None], units=None)
        assert [p["department"] for p in people] == ["Physics", ""]

    def test_a_listed_department_is_kept_with_the_school_prefix(self, monkeypatch):
        people = self._people(monkeypatch, [
            "School of Medicine — Pediatrics",
            "School of Medicine — Radiology and Radiological Science",
        ])
        assert [p["department"] for p in people] == [
            "School of Medicine — Pediatrics",
            "School of Medicine — Radiology and Radiological Science"]

    def test_clinical_rank_modifier_and_page_spillover_are_cut(self, monkeypatch):
        people = self._people(monkeypatch, [
            "School of Medicine — Clinical Pediatrics",
            "School of Medicine — Medicine Find a Clinical Trial",
            "School of Medicine — Neurology Additional Academic Titles",
            "School of Medicine — Medicine (General Internal Medicine) , Medica",
        ])
        assert [p["department"] for p in people] == [
            "School of Medicine — Pediatrics", "School of Medicine — Medicine",
            "School of Medicine — Neurology", "School of Medicine — Medicine"]

    def test_alias_maps_to_its_department(self, monkeypatch):
        people = self._people(monkeypatch, [
            "School of Medicine — Neurology - Davee Department"])
        assert people[0]["department"] == "School of Medicine — Neurology"

    def test_anything_else_falls_back_to_the_umbrella(self, monkeypatch):
        people = self._people(monkeypatch, [
            # Another institution's appointment, read off a biography.
            "School of Medicine — Medicine at Georgetown University",
            "School of Medicine — Radiology and Surgery at the",
            "School of Medicine — Medicine/Cardiology. He was the past",
            # Not on the list at all, and not this school.
            "School of Medicine — Strategy and Entrepreneurship",
            "Bloomberg School of Public Health",
        ])
        assert [p["department"] for p in people] == [""] * 5

    def test_a_value_without_the_school_prefix_is_not_trusted(self, monkeypatch):
        # Another school's row, or a seed regenerated in a different shape.
        # "School of Pharmacy — " is as long as the prefix, so cutting it off
        # unchecked would leave a listed name behind.
        people = self._people(monkeypatch, [
            "Pediatrics", "Medicine (Cardiology)", "School of Pharmacy — Pediatrics"])
        assert [p["department"] for p in people] == ["", "", ""]

    def test_the_longest_listed_name_wins(self, monkeypatch):
        units = {"prefix": "", "names": ["Radiology", "Radiology and Radiological Science"],
                 "boundary": r"\s*$|\s+\S"}
        people = self._people(monkeypatch, ["Radiology and Radiological Science Find"],
                              units=units)
        assert people[0]["department"] == "Radiology and Radiological Science"

    def test_umbrella_record_keeps_the_config_department(self, monkeypatch):
        people = self._people(monkeypatch, [
            "School of Medicine — Pediatrics",
            "School of Medicine — Pediatrics at the",
        ])
        school = {"school_slug": "x", "source": "x_faculty", "organization": "X U",
                  "location": "X", "id_prefix": "x"}
        dept = {"short": "SOM", "name": "School of Medicine", "majors": []}
        recs = [fg._normalize(school, dept, p) for p in people]
        assert [r["department"] for r in recs] == [
            "School of Medicine — Pediatrics", "School of Medicine"]
        # The unit stays the config short, so ids and the retirement ledger
        # do not move when the department label becomes finer.
        assert all(r["id"].startswith("faculty-x-som-") for r in recs)


# --- the finer labels must not hand the author gate a wrong field family -----

class TestDepartmentFieldFamily:
    """openalex_enrich._dept_fields scans substrings in order, so a clinical
    department named after "physical", "gynecology" or "reconstructive" fell
    into Physics ("physic"), Ecology ("ecolog") or Economics ("econ") — and the
    wrong-person gate then rejects the professor's real OpenAlex author. Under
    the old umbrella ("School of Medicine") all of them read as medicine."""

    @pytest.mark.parametrize("department", [
        "School of Medicine — Physical Medicine and Rehabilitation",
        "Feinberg School of Medicine — Physical Therapy and Human Movement Sciences",
        "Department of Physical Therapy",
        "School of Medicine — Gynecology and Obstetrics",
        "Feinberg School of Medicine — Obstetrics and Gynecology",
        "School of Medicine — Plastic and Reconstructive Surgery",
    ])
    def test_clinical_departments_keep_the_health_family(self, department):
        from src.collectors.openalex_enrich import _HEALTH, _dept_fields
        assert _dept_fields(department) == _HEALTH

    @pytest.mark.parametrize("department, field", [
        ("Department of Physics", "Physics and Astronomy"),
        ("Department of Physics and Astronomy", "Physics and Astronomy"),
        ("Department of Economics", "Economics, Econometrics and Finance"),
        ("Department of Ecology and Evolutionary Biology",
         "Agricultural and Biological Sciences"),
    ])
    def test_the_stems_they_collided_with_still_answer(self, department, field):
        from src.collectors.openalex_enrich import _dept_fields
        assert field in _dept_fields(department)

    @pytest.mark.parametrize("module_name, units_attr", [
        ("jhu_faculty", "_SOM_DEPARTMENTS"),
        ("northwestern_faculty", "_FEINBERG_DEPARTMENTS"),
    ])
    def test_every_medical_department_keeps_a_biomedical_field(self, module_name, units_attr):
        # The umbrella read as medicine; a finer label may narrow that family
        # but must not leave it with no biomedical field at all ("Biophysics
        # and Biophysical Chemistry" reads as Physics, so it is not listed).
        import importlib

        from src.collectors.openalex_enrich import _dept_fields
        units = getattr(importlib.import_module(f"src.collectors.schools.{module_name}"),
                        units_attr)
        biomedical = {"Medicine", "Biochemistry, Genetics and Molecular Biology"}
        labels = {units["prefix"] + n for n in units["names"]} | {
            units["prefix"] + n for n in units["aliases"].values()}
        assert not [label for label in sorted(labels)
                    if not (_dept_fields(label) or set()) & biomedical]


def _dept(module, short):
    return next(d for d in module.SCHOOL["departments"] if d["short"] == short)


def _lift_robots_rule(monkeypatch, host):
    """Read a feed as though its host's robots.txt allowed it. A refresh does
    not ask that host for anything; the test keeps the feed's parsing covered."""
    from src.collectors import ucb_common
    monkeypatch.delitem(ucb_common.ROBOTS_RULES, host, raising=False)


def _fixture_json(name):
    return json.loads((FIXTURES / name).read_text())


# --- the two medical schools, on their committed seeds -----------------------

class TestMedicalSchoolDepartments:
    @pytest.mark.parametrize("module_name, short, umbrella, units_attr", [
        ("jhu_faculty", "SOM", "School of Medicine", "_SOM_DEPARTMENTS"),
        ("northwestern_faculty", "FEINBERG", "Feinberg School of Medicine",
         "_FEINBERG_DEPARTMENTS"),
    ])
    def test_seed_lands_at_department_level(self, module_name, short, umbrella, units_attr):
        import importlib
        module = importlib.import_module(f"src.collectors.schools.{module_name}")
        dept = _dept(module, short)
        records = [r for r in (fg._normalize(module.SCHOOL, dept, p)
                               for p in fg._fetch_json_dir(dept)) if r]
        departments = Counter(r["department"] for r in records)
        units = getattr(module, units_attr)
        allowed = {units["prefix"] + n for n in units["names"]} | {
            units["prefix"] + n for n in units["aliases"].values()} | {umbrella}
        assert set(departments) <= allowed
        # Before D23 every one of these records said only the school.
        assert departments[umbrella] < 0.05 * len(records)
        assert len(departments) > 20
        assert all(r["id"].startswith(f"faculty-{module.SCHOOL['id_prefix']}-{short.lower()}-")
                   for r in records)

    def test_jhu_title_text_from_another_institution_stays_umbrella(self):
        from src.collectors.schools import jhu_faculty
        units = jhu_faculty._SOM_DEPARTMENTS
        assert fg._json_department(
            "School of Medicine — Surgery, Georgetown University", units) == ""
        assert fg._json_department(
            "School of Medicine — Clinical Anesthesiology and Critical Care", units
        ) == "School of Medicine — Anesthesiology and Critical Care Medicine"
        assert fg._json_department(
            "School of Medicine — Pediatric Surgery", units) == "School of Medicine — Surgery"
        assert fg._json_department(
            "School of Medicine — Cardiac Surgery", units) == "School of Medicine — Surgery"
        assert fg._json_department(
            "School of Medicine — Biophysics and Biophysical Chemistry", units) == ""

    @pytest.mark.parametrize("title, department", [
        # The harvest kept at most five words after "Professor of", leaving
        # only the first word of the "Research Summary" / "Lab Website"
        # heading, or the department name without its last word.
        ("Assistant Professor of Radiology and Radiological Science Research",
         "Radiology and Radiological Science"),
        ("Assistant Professor of Physical Medicine and Rehabilitation Research",
         "Physical Medicine and Rehabilitation"),
        ("Assistant Professor of Functional Anatomy and Evolution Lab",
         "Functional Anatomy and Evolution"),
        ("Professor of Clinical Art as Applied to", "Art as Applied to Medicine"),
    ])
    def test_jhu_title_cut_inside_a_heading_keeps_its_department(self, title, department):
        from src.collectors.schools import jhu_faculty
        dept = _dept(jhu_faculty, "SOM")
        appointment = title.split(" of ", 1)[1]
        row = {"name": "Dana Q. Example", "title": title,
               "email": "dexample1@jh.edu",
               "url": "https://profiles.hopkinsmedicine.org/provider/dana-example/1",
               "department": "School of Medicine — " + appointment}
        [spec] = fg._json_dir_records(dept, dept["json_dir"], [row])
        record = fg._normalize(jhu_faculty.SCHOOL, dept, spec)
        assert record["department"] == "School of Medicine — " + department

    @pytest.mark.parametrize("title, department", [
        # A second appointment after the first-listed department, as Feinberg
        # files them; the harvest's five-word cut ends most of them mid-name.
        ("Professor of Biomedical Engineering and Medicine", "Biomedical Engineering"),
        ("Professor of Biomedical Engineering, Computer Science, and",
         "Biomedical Engineering"),
        ("Professor of Biomedical Engineering, Professor of Urology",
         "Biomedical Engineering"),
        ("Professor of Neuroscience and of Psychological and", "Neuroscience"),
        ("Professor of Oncology and Associate", "Oncology"),
        ("Professor of Orthopaedic Surgery, Professor of Physical", "Orthopaedic Surgery"),
        ("Associate Professor of Psychiatry and Behavioral Sciences Clinical",
         "Psychiatry and Behavioral Sciences"),
    ])
    def test_jhu_second_appointment_keeps_the_first_department(self, title, department):
        from src.collectors.schools import jhu_faculty
        dept = _dept(jhu_faculty, "SOM")
        appointment = title.split(" of ", 1)[1]
        row = {"name": "Dana Q. Example", "title": title,
               "email": "dexample1@jh.edu",
               "url": "https://profiles.hopkinsmedicine.org/provider/dana-example/1",
               "department": "School of Medicine — " + appointment}
        [spec] = fg._json_dir_records(dept, dept["json_dir"], [row])
        record = fg._normalize(jhu_faculty.SCHOOL, dept, spec)
        assert record["department"] == "School of Medicine — " + department

    @pytest.mark.parametrize("appointment", [
        # Another institution's title read off a biography.
        "Neurology and Neurosciences at the",
        "Dermatology, Dr. Example was the",
        "Medicine, George Washington Univ. School",
        "Surgery , Uniformed Services University,",
        # The first-listed part is not a department #1062 files.
        "Biophysics and Biophysical Chemistry, Professor of Medicine",
        "Electrical Engineering and Medicine",
    ])
    def test_jhu_second_appointment_needs_an_accepted_first_department(self, appointment):
        from src.collectors.schools import jhu_faculty
        assert fg._json_department(
            "School of Medicine — " + appointment, jhu_faculty._SOM_DEPARTMENTS) == ""

    def test_jhu_heading_word_inside_the_title_is_not_a_cut(self):
        from src.collectors.schools import jhu_faculty
        units = jhu_faculty._SOM_DEPARTMENTS
        assert fg._json_department(
            "School of Medicine — Pediatrics Research Fellow at the", units) == ""
        assert fg._json_department(
            "School of Medicine — Art as Applied to Design", units) == ""

    def test_feinberg_first_appointment_wins_without_its_division(self):
        from src.collectors.schools import northwestern_faculty
        units = northwestern_faculty._FEINBERG_DEPARTMENTS
        p = "Feinberg School of Medicine — "
        assert fg._json_department(
            p + "Medicine (General Internal Medicine) , Medica", units) == p + "Medicine"
        assert fg._json_department(
            p + "Pharmacology Research Associate Professor, We", units) == p + "Pharmacology"
        assert fg._json_department(
            p + "Neurology - Ken and Ruth Davee Department Pro", units) == p + "Neurology"
        assert fg._json_department(
            p + "Otolaryngology (Pediatric Otolaryngology", units
        ) == p + "Otolaryngology - Head and Neck Surgery"
        assert fg._json_department(
            p + "Robert H. Lurie Comprehensive Cancer Center", units) == ""


# --- collector configs on saved feeds: per-person links ----------------------

def _feed_urls(monkeypatch, module, short, fixture):
    _feed(monkeypatch, _fixture_json(fixture))
    return {p["name"]: p["url"] for p in fg._fetch_json_dir(_dept(module, short))}


class TestFeedProfileLinks:
    """Feeds that carry an id or slug, not a URL. Before D23 every one of these
    records stored the department's directory page as its profile link."""

    def test_ucr_profile_comes_from_the_net_id(self, monkeypatch):
        from src.collectors.schools import ucr_faculty
        assert _feed_urls(monkeypatch, ucr_faculty, "CS", "ucr_profile_api.json") == {
            "Ada Example": "https://profiles.ucr.edu/app/home/profile/adaexam",
            "Bo Sample": "",  # no netId: falls back to the directory page
        }

    def test_asu_prefers_the_declared_website_then_the_isearch_profile(self, monkeypatch):
        from src.collectors.schools import asu_faculty
        assert _feed_urls(monkeypatch, asu_faculty, "PHYS", "asu_isearch.json") == {
            "Ada Example": "https://search.asu.edu/profile/1000001",
            "Bo Sample": "https://bosample.example.org",
        }

    def test_uf_warrington_profile_comes_from_the_link_name(self, monkeypatch):
        from src.collectors.schools import uf_faculty
        assert _feed_urls(monkeypatch, uf_faculty, "WCB", "uf_warrington.json") == {
            "Ada Example": "https://warrington.ufl.edu/directory/ada-example/",
        }

    @pytest.mark.parametrize("short, host", [
        ("COP", "https://pharmacy.ufl.edu"),
        ("NUR2", "https://nursing.ufl.edu"),
        ("CVM3", "https://www.vetmed.ufl.edu"),
    ])
    def test_uf_apollo_staging_links_move_to_the_public_host(self, monkeypatch, short, host):
        from src.collectors.schools import uf_faculty
        urls = _feed_urls(monkeypatch, uf_faculty, short, "uf_apollo.json")
        assert urls == {"Ada Example": f"{host}/profile/example-ada/",
                        "Bo Sample": f"{host}/profile/sample-bo/"}

    @pytest.mark.parametrize("short, expected", [
        # PHHP/PHHP2/PHHP3 split the college tree at the first-name boundaries
        # of the retired Apollo pages, so existing ids keep resolving ("J. Quinn"
        # sorted before "Ja" on those pages, so it stays on page 1).
        ("PHHP", {"Ada Example", "Ian Sample", "J. Quinn Sample"}),
        ("PHHP2", {"Joseph Sample"}),
        ("PHHP3", {"Tanja Example"}),
        # Biostatistics / Epidemiology are their own URLs: no name split.
        ("PHHP4", {"Ada Example", "Ian Sample", "J. Quinn Sample", "Joseph Sample",
                  "Tanja Example"}),
    ])
    def test_uf_phhp_reads_faculty_from_the_directory_api(
            self, monkeypatch, short, expected):
        from src.collectors.schools import uf_faculty
        _lift_robots_rule(monkeypatch, "directory.ufhealth.org")
        pages = _fixture_json("uf_phhp_directory.json")

        # The feed pages with ?page=N and answers an empty list past the end.
        monkeypatch.setattr(
            "requests.get",
            lambda url, **k: _Page(pages[url.rsplit("page=", 1)[1]]))
        people = fg._fetch_json_dir(_dept(uf_faculty, short))
        # Rows with no title, a student/assistant title or emeritus are gated out.
        assert {p["name"] for p in people} == expected
        by_name = {p["name"]: p for p in people}
        for name, person in by_name.items():
            slug = {"Ada Example": "example-ada", "Ian Sample": "sample-ian",
                    "Joseph Sample": "sample-joseph", "J. Quinn Sample": "sample-j",
                    "Tanja Example": "example-tanja"}[name]
            assert person["url"] == f"https://directory.ufhealth.org/{slug}"
            assert person["email"].endswith("@ufl.edu")
        if "Ada Example" in by_name:
            # research_interests is the profile's own term list; an empty list
            # stays empty rather than becoming invented research text.
            assert by_name["Ada Example"]["keywords"] == [
                "Health disparities", "Type 2 Diabetes"]
            assert not by_name["Ian Sample"].get("keywords")

    @pytest.mark.parametrize("title, published", [
        # The directory writes many professor titles in HR shorthand.
        ("AST PROF", True), ("ASO PROF", True), ("CLIN AST PROF", True),
        ("RES AST PROF", True), ("PROF", True), ("PROF, INTERIM CHAIR", True),
        ("CHAIR & PROF", True), ("Clin Assoc Prof & Assistant Chair, Dept PT", True),
        ("ASO DIR & CLIN PROF", True),
        # Its shorthand for courtesy, adjunct and emeritus stays out, as do
        # staff titles and rows with no title.
        ("CO PROF", False), ("CO CLIN ASO PROF", False), ("ADJ LECTURER", False),
        ("PROF EMER", False), ("IT Professional 1", False), ("", False),
        # "PROF" that is not a rank of its own (titles made up for the test).
        *((t, False) for t in (
            "PROF DEV COORD", "PROF DEV SPEC", "PROF STAFF", "PROF ASST", "ASST TO PROF",
            "IT PROF'L", "IT PROF.", "PROF TRAINEE", "OPS - PROF", "STUDENT ASST - PROF LAB",
            "Co Prof", "Co-Prof", "CO-PROF", "CRTSY PROF", "VST PROF", "PROF EMRT",
            "AFFILIATE PROF", "RETIRED PROF", "PROF, RETIRED")),
    ])
    def test_uf_phhp_reads_the_directorys_shorthand_titles(
            self, monkeypatch, title, published):
        from src.collectors.schools import uf_faculty
        _lift_robots_rule(monkeypatch, "directory.ufhealth.org")
        ada = {"slug": "example-ada", "full_name": "Ada Example", "title": title,
               "email": "ada@ufl.edu", "profile_url": "https://directory.ufhealth.org/example-ada"}
        monkeypatch.setattr("requests.get", lambda url, **k: _Page({"data": {
            "count": 1, "results": {"profiles": [ada] if url.endswith("page=1") else []}}}))
        people = fg._fetch_json_dir(_dept(uf_faculty, "PHHP4"))
        assert [p["name"] for p in people] == (["Ada Example"] if published else [])

    @pytest.mark.parametrize("short, base", [
        ("ACCT", "https://tippie.uiowa.edu/people"),
        ("EDUTL", "https://education.uiowa.edu/directory"),
    ])
    def test_uiowa_profile_comes_from_the_slug(self, monkeypatch, short, base):
        from src.collectors.schools import uiowa_faculty
        urls = _feed_urls(monkeypatch, uiowa_faculty, short, "uiowa_profiles.json")
        # The emeritus row is gated out by personType.
        assert urls == {"Ada Example": f"{base}/ada-example"}

    def test_uiowa_record_never_carries_the_api_key(self, monkeypatch):
        from src.collectors.schools import uiowa_faculty
        dept = _dept(uiowa_faculty, "ACCT")
        _feed(monkeypatch, _fixture_json("uiowa_profiles.json"))
        school = uiowa_faculty.SCHOOL
        recs = [fg._normalize(school, dept, p) for p in fg._fetch_json_dir(dept)]
        assert recs and all("api-key" not in r["url"] for r in recs)

    def test_utah_engineering_profile_comes_from_the_unid(self, monkeypatch):
        from src.collectors.schools import utah_faculty
        assert _feed_urls(monkeypatch, utah_faculty, "CHE", "utah_coe.json") == {
            "Ada Example": "https://profiles.faculty.utah.edu/u0000001",
            "Bo Sample": "",
        }


# --- UF Apollo: one walk per college, each id in the namespace it is stored in

_APOLLO_NAMES = ["Ada Example", "Bo Sample", "Cy Fixture", "Di Placeholder",
                 "Ed Testcase", "Flo Mockup", "Gus Newcomer"]
_APOLLO_ROWS = [
    {"profile_id": 100 + i, "full_name": name, "title": "Professor",
     "email": f"{name.split()[0].lower()}@example.edu",
     "link": ("http://cop-main-a2-new.sites.medinfo.ufl.edu/blog/profile/"
              f"{name.lower().replace(' ', '-')}/")}
    for i, name in enumerate(_APOLLO_NAMES)]
# The record shows, and the id hashes, the name without its credential.
_APOLLO_ROWS[3]["full_name"] = "Di Placeholder, PharmD"


def _uf_id(short, name):
    # faculty_graph mints faculty-{id_prefix}-{short}-{md5("SHORT-name")[:8]}.
    return f"faculty-uf-{short.lower()}-{hashlib.md5(f'{short}-{name}'.encode()).hexdigest()[:8]}"


class TestUfApolloWalk:
    """The Apollo feeds serve at most 100 rows a page, and each college used to
    be one unit per page, so a person's id hashed the page the feed put them on:
    when the feed reordered, people already stored were minted again under
    another page's unit. Each college is now read in one walk, and each of its
    units keeps the people whose id the corpus holds under that unit; a person
    new to the corpus goes to the college's first unit."""

    # Stored two to a page, as the page units minted them. Ed's row has been
    # retired since; it is still his id if he is listed again.
    STORED = {"COP": _APOLLO_NAMES[0:2], "COP2": _APOLLO_NAMES[2:4],
              "COP3": _APOLLO_NAMES[4:6]}
    SHORTS = ("cop", "cop2", "cop3", "cop4", "cop5")

    @classmethod
    def _run(cls, monkeypatch, tmp_path, rows=_APOLLO_ROWS, fault=None, stored=True,
             id_names=None, also_stored=()):
        from src.collectors import ucb_common
        from src.collectors.schools import uf_faculty
        corpus = tmp_path / "opportunities.json"
        if isinstance(stored, list):
            corpus.write_text(json.dumps([{"id": i, "metadata": {}} for i in stored]))
        elif stored:
            corpus.write_text(json.dumps([
                {"id": _uf_id(short, name),
                 "metadata": {"is_active": name != "Ed Testcase"}}
                for short, names in [*cls.STORED.items(), *also_stored]
                for name in names]))
        monkeypatch.setattr(ucb_common, "PROCESSED_FILE", corpus)
        # Warrington stands for the school's units that split no walk.
        monkeypatch.setattr(uf_faculty, "SCHOOL", {**uf_faculty.SCHOOL, "departments": [
            {**d, "id_names": id_names} if id_names else d
            for d in uf_faculty.SCHOOL["departments"]
            if d["short"].lower() in cls.SHORTS + ("wcb",)]})
        pages = [rows[i:i + 2] for i in range(0, len(rows), 2)]
        requested = []

        def get(url, **_kw):
            if "pharmacy.ufl.edu" not in url:
                raise ConnectionError(url)
            n = int(re.search(r"[?&]page=(\d+)", url)[1])
            requested.append(n)
            if fault == "failed_page" and n == 2:
                raise ConnectionError("reset")
            page = pages[n - 1] if n <= len(pages) else []
            total = len(rows) + (fault == "changed_total" and n == 2)
            if fault == "repeated_page" and n == 2:
                page = pages[0]
            elif fault == "early_empty" and n == 2:
                page = []
            return _Page({"profiles": page,
                          "pagination": {"total": total, "total_pages": len(pages)}})

        def post(url, **_kw):
            raise ConnectionError(url)

        monkeypatch.setattr("requests.get", get)
        monkeypatch.setattr("requests.post", post)
        ledger: dict = {}
        people = uf_faculty.fetch_and_normalize(unit_ledger=ledger)
        return people, ledger, requested

    def test_ids_do_not_depend_on_where_the_feed_puts_a_person(self, monkeypatch, tmp_path):
        stored = {_uf_id(s, n) for s, names in self.STORED.items() for n in names}
        runs = [self._run(monkeypatch, tmp_path, rows) for rows in
                (_APOLLO_ROWS, _APOLLO_ROWS[::-1])]
        ids = [{p["pi_name"]: p["id"] for p in people} for people, _, _ in runs]
        assert ids[0] == ids[1]
        assert set(ids[0].values()) == stored | {_uf_id("COP", "Gus Newcomer")}
        # One walk of the college serves its five units: four pages, once each.
        assert [requested for _, _, requested in runs] == [[1, 2, 3, 4]] * 2

    def test_a_corpus_without_the_college_mints_everyone_in_its_first_unit(
            self, monkeypatch, tmp_path):
        people, ledger, _ = self._run(monkeypatch, tmp_path, stored=False)
        assert {p["id"] for p in people} == {_uf_id("COP", n) for n in _APOLLO_NAMES}
        assert [ledger[u]["coverage"]["parsed_faculty_rows"] for u in self.SHORTS] == [
            7, 0, 0, 0, 0]

    # No work file; a work file that holds the school but none of the college.
    @pytest.mark.parametrize("stored", [False, [_uf_id("WCB", "Ada Example")]])
    def test_a_corpus_that_holds_none_of_the_college_retires_no_one_in_it(
            self, monkeypatch, tmp_path, stored):
        from src.normalizers.deactivate_stale_faculty import finalize_unit_ledger
        people, ledger, _ = self._run(monkeypatch, tmp_path, stored=stored)
        finalize_unit_ledger(ledger, people, "uf_faculty")
        assert {p["id"] for p in people} == {_uf_id("COP", n) for n in _APOLLO_NAMES}
        assert not any(ledger[u]["retirement_authorized"] for u in self.SHORTS)
        assert ledger["cop"]["coverage"]["identity_match_failures"] == 7

    def test_a_stored_id_under_any_unit_of_the_college_lets_the_walk_split(
            self, monkeypatch, tmp_path):
        from src.normalizers.deactivate_stale_faculty import finalize_unit_ledger
        people, ledger, _ = self._run(monkeypatch, tmp_path,
                                      stored=[_uf_id("COP2", "Cy Fixture")])
        finalize_unit_ledger(ledger, people, "uf_faculty")
        assert {p["pi_name"]: p["id"] for p in people}["Cy Fixture"] == _uf_id(
            "COP2", "Cy Fixture")
        assert {u: ledger[u]["retirement_authorized"] for u in self.SHORTS[:2]} == {
            "cop": True, "cop2": True}

    @pytest.mark.parametrize("listed", [
        "Cy Fixture*", "Cy Fixture (he/him)", "Cy Fixtur&#101;"])
    def test_the_split_reads_the_name_as_the_id_hashes_it(
            self, monkeypatch, tmp_path, listed):
        # A footnote mark, pronouns or an HTML entity on the feed's name do
        # not move a person stored under a later unit to the first.
        rows = [dict(r, full_name=listed) if r["full_name"] == "Cy Fixture" else r
                for r in _APOLLO_ROWS[::-1]]
        people, _, _ = self._run(monkeypatch, tmp_path, rows)
        assert {p["pi_name"]: p["id"] for p in people}["Cy Fixture"] == _uf_id(
            "COP2", "Cy Fixture")

    def test_a_person_held_under_two_units_stays_with_the_first_of_them(
            self, monkeypatch, tmp_path):
        people, _, _ = self._run(monkeypatch, tmp_path, _APOLLO_ROWS[::-1],
                                 also_stored=[("COP3", ["Bo Sample"])])
        assert [p["id"] for p in people if p["pi_name"] == "Bo Sample"] == [
            _uf_id("COP", "Bo Sample")]

    def test_two_rows_that_share_a_name_still_count_as_two_rows_read(
            self, monkeypatch, tmp_path):
        # Two people with one name are two rows of the feed (two profile_ids),
        # not one row served twice.
        from src.normalizers.deactivate_stale_faculty import finalize_unit_ledger
        rows = [*_APOLLO_ROWS, dict(_APOLLO_ROWS[6], profile_id=200,
                                    email="gus.other@example.edu")]
        people, ledger, _ = self._run(monkeypatch, tmp_path, rows)
        finalize_unit_ledger(ledger, people, "uf_faculty")
        assert {u: ledger[u]["retirement_authorized"] for u in self.SHORTS[:3]} == {
            "cop": True, "cop2": True, "cop3": True}

    def test_a_name_the_units_map_keeps_the_unit_that_holds_the_mapped_name(
            self, monkeypatch, tmp_path):
        rows = [dict(r, full_name="Flo M. Mockup") if r["full_name"] == "Flo Mockup" else r
                for r in _APOLLO_ROWS[::-1]]
        people, _, _ = self._run(monkeypatch, tmp_path, rows,
                                 id_names={"Flo M. Mockup": "Flo Mockup"})
        assert {p["pi_name"]: p["id"] for p in people}["Flo M. Mockup"] == _uf_id(
            "COP3", "Flo Mockup")

    def test_a_complete_walk_lets_the_units_that_read_their_people_retire(
            self, monkeypatch, tmp_path):
        from src.normalizers.deactivate_stale_faculty import finalize_unit_ledger
        people, ledger, _ = self._run(monkeypatch, tmp_path)
        finalize_unit_ledger(ledger, people, "uf_faculty")
        assert {u: ledger[u]["retirement_authorized"] for u in self.SHORTS} == {
            "cop": True, "cop2": True, "cop3": True, "cop4": False, "cop5": False}
        assert {u: ledger[u]["observed_count"] for u in self.SHORTS} == {
            "cop": 3, "cop2": 2, "cop3": 2, "cop4": 0, "cop5": 0}

    @pytest.mark.parametrize("fault", ["failed_page", "repeated_page", "early_empty",
                                       "changed_total"])
    def test_a_walk_that_missed_rows_retires_no_one_in_the_college(
            self, monkeypatch, tmp_path, fault):
        from src.normalizers.deactivate_stale_faculty import finalize_unit_ledger
        people, ledger, _ = self._run(monkeypatch, tmp_path, fault=fault)
        finalize_unit_ledger(ledger, people, "uf_faculty")
        assert not any(ledger[u]["retirement_authorized"] for u in self.SHORTS)
        assert all(ledger[u]["coverage"]["partial_render_rows"] > 0 for u in self.SHORTS)

    @pytest.mark.parametrize("title", ["", None])
    @pytest.mark.parametrize("name, unit", [("Bo Sample", "cop"), ("Cy Fixture", "cop2")])
    def test_a_row_without_a_title_is_not_published_and_holds_its_unit(
            self, monkeypatch, tmp_path, title, name, unit):
        # The feeds mix staff and students with faculty; a row with no title
        # cannot be called either. Bo is stored under COP, Cy under COP2.
        from src.normalizers.deactivate_stale_faculty import finalize_unit_ledger
        rows = [dict(r, title=title) if r["full_name"] == name else r
                for r in _APOLLO_ROWS]
        people, ledger, _ = self._run(monkeypatch, tmp_path, rows)
        finalize_unit_ledger(ledger, people, "uf_faculty")
        assert name not in {p["pi_name"] for p in people}
        assert {u: ledger[u]["coverage"]["unparsed_rows"] for u in self.SHORTS[:3]} == {
            u: int(u == unit) for u in self.SHORTS[:3]}
        assert {u: ledger[u]["retirement_authorized"] for u in self.SHORTS[:3]} == {
            u: u != unit for u in self.SHORTS[:3]}

    def test_a_row_that_reads_as_no_one_holds_every_unit_of_the_college(
            self, monkeypatch, tmp_path):
        from src.normalizers.deactivate_stale_faculty import finalize_unit_ledger
        rows = list(_APOLLO_ROWS)
        rows[3] = dict(rows[3], full_name="Faculty")
        people, ledger, _ = self._run(monkeypatch, tmp_path, rows)
        finalize_unit_ledger(ledger, people, "uf_faculty")
        assert [ledger[u]["coverage"]["unparsed_rows"] for u in self.SHORTS] == [1] * 5
        assert not any(ledger[u]["retirement_authorized"] for u in self.SHORTS)


# --- collector configs on saved pages: per-person link selectors -------------

def _card_urls(module, short, fixture):
    from bs4 import BeautifulSoup
    cfg = _dept(module, short)["scrape"]
    soup = BeautifulSoup((FIXTURES / fixture).read_text(), "html.parser")
    people = fg._parse_cards(soup, cfg["selectors"], cfg["url"],
                             cfg.get("ladder_filter"), cfg.get("name_flip", False),
                             cfg.get("link_filter"), cfg.get("section_filter"),
                             cfg.get("field_filter"))
    return [p["url"] for p in people]


class TestCardProfileLinks:
    def test_uiowa_h2_headline_links_its_profile(self):
        from src.collectors.schools import uiowa_faculty
        # Psychology/History/Sociology/Nursing render the headline as an h2.
        assert _card_urls(uiowa_faculty, "PSYC", "uiowa_sitenow_h2.html") == [
            "https://psychology.uiowa.edu/people/ada-example",
            "https://psychology.uiowa.edu/people/bo-sample"]

    def test_uf_abe_links_the_profile_where_the_card_has_one(self):
        from src.collectors.schools import uf_faculty
        assert _card_urls(uf_faculty, "ABE", "uf_abe.html") == [
            "https://abe.ufl.edu/people/faculty/ada-example/",
            "https://abe.ufl.edu/people/"]

    @pytest.mark.parametrize("short, fixture, expected", [
        ("MUSIC", "utah_music.html", [
            "https://music.utah.edu/faculty/ada-Ada-example.php",
            "https://profiles.faculty.utah.edu/u9000001"]),
        ("CS", "utah_cs.html", [
            "https://cs.utah.edu/~ada/", "https://www.cs.utah.edu/people/faculty/"]),
        ("ECON", "utah_econ.html", [
            "https://profiles.faculty.utah.edu/u9000002",
            "https://faculty.utah.edu/u9000001-EXAMPLE_PERSON/research/index.hml"]),
        ("MSE", "utah_mse.html", [
            "https://faculty.utah.edu/u9000001-EXAMPLE_PERSON/research/index.hml",
            "https://mse.utah.edu/faculty/"]),
        ("CVEEN", "utah_cveen.html", [
            "https://profiles.faculty.utah.edu/u9000001",
            "https://profiles.faculty.utah.edu/u9000002"]),
        ("PRT", "utah_prt.html", [
            "https://profiles.faculty.utah.edu/u9000001",
            "https://profiles.faculty.utah.edu/u9000002"]),
    ])
    def test_utah_cards_link_their_profiles(self, short, fixture, expected):
        from src.collectors.schools import utah_faculty
        assert _card_urls(utah_faculty, short, fixture) == expected


# --- JHU Biomedical Engineering: the roster pages 30 at a time ---------------

_BME = "https://www.bme.jhu.edu/people/faculty/"
_BME_PAGES = {_BME: "jhu_bme_page1.html", f"{_BME}?pg=2": "jhu_bme_page2.html",
              f"{_BME}?pg=3": "jhu_bme_page3.html"}
# Past the end of the roster bme.jhu.edu still serves the site, with an empty
# list (pg=4 on 2026-10-09: the page title and no cards).
_BME_PAST_THE_END = (
    "<html><head><title>Faculty - Johns Hopkins Biomedical Engineering</title></head>"
    "<body><header>Johns Hopkins Biomedical Engineering</header>"
    '<div class="zn-faculty-list"></div></body></html>')
# What two of the 2026-10-09 probes of follow-up pages got back.
_CLOUDFLARE_BLOCK = (
    "<html><head><title>Attention Required! | Cloudflare</title></head>"
    "<body><h1>Sorry, you have been blocked</h1></body></html>")


def _bme_roster(url):
    name = _BME_PAGES.get(url)
    return (FIXTURES / name).read_text() if name else _BME_PAST_THE_END


def _fake_chromium(monkeypatch, serve):
    """Headless Chromium that loads ``serve(url)``: the page's HTML, or an
    exception for the navigation to raise. ``_render_soup`` runs unchanged on
    top of it, retries and Cloudflare check included."""
    import sys
    import types

    class Page:
        def goto(self, url, **_kw):
            self.url, self._html = url, serve(url)
            if isinstance(self._html, Exception):
                raise self._html

        def wait_for_timeout(self, _ms):
            pass

        def wait_for_selector(self, *_a, **_kw):
            pass

        def content(self):
            return self._html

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


class TestJhuBmePagination:
    def test_every_page_of_the_roster_is_read(self, monkeypatch):
        from bs4 import BeautifulSoup

        from src.collectors.schools import jhu_faculty
        pages = {
            "https://www.bme.jhu.edu/people/faculty/": "jhu_bme_page1.html",
            "https://www.bme.jhu.edu/people/faculty/?pg=2": "jhu_bme_page2.html",
            "https://www.bme.jhu.edu/people/faculty/?pg=3": "jhu_bme_page3.html",
        }
        requested = []

        def render(url, **_kw):
            requested.append(url)
            name = pages.get(url)
            html = (FIXTURES / name).read_text() if name else _BME_PAST_THE_END
            return BeautifulSoup(html, "html.parser")

        monkeypatch.setattr(fg, "_render_soup", render)
        people = fg._scrape_directory(_dept(jhu_faculty, "WSE-BME"))
        assert [p["name"] for p in people] == [
            "Ada Example, MD, MSE, PhD", "Bo Sample, PhD",
            "Cy Placeholder, PhD", "Di Testcase, PhD"]
        # One empty page past the roster ends the walk.
        assert requested == [*pages, "https://www.bme.jhu.edu/people/faculty/?pg=4"]


# --- a follow-up page that does not load must not retire its professors -------

class TestJhuBmeFollowUpFailure:
    """The committed BME records were last seen on 2026-09-11 (the 2026-10-09
    refresh rendered no BME cards), so at the next run that reads the roster
    every one of them is past the 14-day grace window. If a follow-up page
    then fails to load and the unit still counts as fully read, the stale pass
    retires every professor listed on that page."""

    @staticmethod
    def _second_run(monkeypatch, served):
        """Read every page once, age the records past the grace window, then run
        again with ``served[pg]`` in place of page ``pg``."""
        from datetime import date, timedelta

        from src.collectors.schools import jhu_faculty
        from src.normalizers.deactivate_stale_faculty import (
            deactivate_stale_faculty,
            finalize_unit_ledger,
        )
        school = {**jhu_faculty.SCHOOL, "departments": [_dept(jhu_faculty, "WSE-BME")]}
        _fake_chromium(monkeypatch, _bme_roster)
        corpus = fg.fetch_and_normalize(school, deep=True, unit_ledger={})
        aged = (date.today() - timedelta(days=20)).isoformat() + "T00:00:00"
        for rec in corpus:
            rec["metadata"]["last_seen_at"] = aged
        by_url = {f"{_BME}?pg={pg}": page for pg, page in served.items()}
        _fake_chromium(monkeypatch, lambda u: by_url[u] if u in by_url else _bme_roster(u))
        ledger: dict = {}
        by_id = {r["id"]: r for r in corpus}
        for rec in fg.fetch_and_normalize(school, deep=True, unit_ledger=ledger):
            if rec["id"] in by_id:
                by_id[rec["id"]].update(rec)
            else:
                corpus.append(rec)
        finalize_unit_ledger(ledger, corpus, "jhu_faculty")
        report = deactivate_stale_faculty(corpus, {"jhu_faculty": ledger}, held_sources=set())
        active = sorted(r["pi_name"] for r in corpus
                        if r["metadata"].get("is_active") is not False)
        return ledger["wse-bme"], report, active

    def test_the_first_run_reads_all_four_professors(self, monkeypatch):
        from src.collectors.schools import jhu_faculty
        _fake_chromium(monkeypatch, _bme_roster)
        school = {**jhu_faculty.SCHOOL, "departments": [_dept(jhu_faculty, "WSE-BME")]}
        names = [r["pi_name"] for r in fg.fetch_and_normalize(school, deep=True)]
        assert names == ["Ada Example", "Bo Sample", "Cy Placeholder", "Di Testcase"]

    @pytest.mark.parametrize("served", [
        pytest.param({2: _CLOUDFLARE_BLOCK}, id="cloudflare-blocks-pg2"),
        pytest.param({3: _CLOUDFLARE_BLOCK}, id="cloudflare-blocks-pg3"),
        pytest.param({2: _CLOUDFLARE_BLOCK, 3: _CLOUDFLARE_BLOCK},
                     id="cloudflare-blocks-pg2-and-pg3"),
        pytest.param({2: TimeoutError("Timeout 60000ms exceeded")}, id="pg2-times-out"),
        pytest.param({3: ""}, id="pg3-renders-an-empty-document"),
        pytest.param({3: "<html><head></head><body></body></html>"}, id="pg3-renders-blank"),
        # The site came back but the list did not; page 2's pager links pg=3.
        pytest.param({3: _BME_PAST_THE_END}, id="linked-pg3-renders-no-cards"),
        # The site, or a cache in front of it, answered with a page the walk
        # had already read, so the people of the page it asked for went unseen.
        pytest.param({2: (FIXTURES / "jhu_bme_page1.html").read_text(),
                      3: (FIXTURES / "jhu_bme_page1.html").read_text()},
                     id="pg2-and-pg3-serve-page-1"),
        pytest.param({3: (FIXTURES / "jhu_bme_page2.html").read_text()},
                     id="pg3-serves-page-2"),
    ])
    def test_a_page_that_did_not_load_keeps_its_professors(self, monkeypatch, served):
        entry, report, active = self._second_run(monkeypatch, served)
        assert entry["retirement_authorized"] is False
        assert entry["completeness_status"] == "partial"
        # A block page is the host's answer for the rest of the run, so the
        # page after it is not asked for either.
        blocked = _CLOUDFLARE_BLOCK in served.values()
        assert entry["coverage"]["partial_render_rows"] == (2 if blocked else len(served))
        assert report["newly_deactivated"] == 0
        assert report["units_blocked_partial_fetch"] == 1
        assert [w["reason"] for w in report["units_withheld"]] == [
            "blocked_partial_render_rows"]
        assert active == ["Ada Example", "Bo Sample", "Cy Placeholder", "Di Testcase"]

    def test_a_professor_gone_from_a_fully_read_roster_is_retired(self, monkeypatch):
        # The empty pg=4 past the end is not a failed page: a roster read in
        # full keeps its authority, and someone it no longer lists is retired.
        page3 = (FIXTURES / "jhu_bme_page3.html").read_text().replace(
            "Di Testcase", "Fay Newcomer").replace("di-testcase", "fay-newcomer").replace(
            "di.testcase", "fay.newcomer")
        entry, report, active = self._second_run(monkeypatch, {3: page3})
        assert entry["retirement_authorized"] is True
        assert entry["coverage"]["partial_render_rows"] == 0
        assert report["newly_deactivated"] == 1
        assert active == ["Ada Example", "Bo Sample", "Cy Placeholder", "Fay Newcomer"]


# --- rosters whose pager went past the walk's cap ----------------------------

class TestPagerCaps:
    """A walk that stops short of a roster's last page now withholds the unit,
    so these four, whose live pagers linked pages past ``max``, would retire
    nobody until their cap reaches the last page. Last pages read live on
    2026-10-09; Harris and UTK Architecture had already retired a professor
    listed on an unread page (Ryan Kellogg, Cary Staples)."""

    @pytest.mark.parametrize("module, short, last_page", [
        ("uchicago_faculty", "HARRIS", 11),
        ("utk_faculty", "ARCH", 10),
        ("mit_faculty", "HST", 7),
        ("uva_faculty", "EDHD", 16),
    ])
    def test_the_walk_reaches_the_last_page(self, module, short, last_page):
        import importlib
        mod = importlib.import_module(f"src.collectors.schools.{module}")
        assert _dept(mod, short)["scrape"]["paginate"]["max"] >= last_page

    def test_michigan_lsa_names_its_next_link(self):
        # The LSA grid's "next" link stays in the page and turns inactive on
        # the last page (Statistics, 2026-10-09: 12 + 12 + 12 + 4 cards).
        from bs4 import BeautifulSoup

        from src.collectors.schools import umich_faculty
        pager = ('<div class="lsa-pagination"><a class="previous themeText{0}" href="#">'
                 'previous</a><a class="next themeText{1}" href="#page=2">next</a></div>')
        sel = umich_faculty._LSA_PAGINATE["next"]
        assert BeautifulSoup(pager.format(" inactive", ""), "html.parser").select(sel)
        assert not BeautifulSoup(pager.format("", " inactive"), "html.parser").select(sel)


# --- JHU: a School of Medicine seed twin of a roster professor ---------------

def _som_row(n, name, title, appointment):
    return {"name": name, "title": title, "email": f"som.person{n}@jh.edu",
            "url": f"https://profiles.hopkinsmedicine.org/provider/som-person/{1000 + n}",
            "department": "School of Medicine — " + appointment}


class TestJhuMedicalSeedTwins:
    """The SOM seed gives each professor an @jh.edu address and a Hopkins
    Medicine profile; the BME roster publishes @jhu.edu and its own page. Read
    in full, the roster's pages 2-3 held 13 professors already filed under the
    School of Medicine, and no email, URL or name pass paired them, so each
    would have been listed twice."""

    _PAGES = {
        "https://www.bme.jhu.edu/people/faculty/": "jhu_bme_page1.html",
        "https://www.bme.jhu.edu/people/faculty/?pg=2": "jhu_bme_page2.html",
        "https://www.bme.jhu.edu/people/faculty/?pg=3": "jhu_bme_page3.html",
    }
    _SEED = [
        _som_row(1, "Bo Sample", "Professor of Biomedical Engineering",
                 "Biomedical Engineering"),
        # Page 2 of the roster; the seed carries the middle initial.
        _som_row(2, "Cy C. Placeholder", "Associate Professor of Biomedical Engineering",
                 "Biomedical Engineering"),
        # Same name, but the seed names another appointment: not evidence.
        _som_row(3, "Di Testcase", "Associate Professor of Ophthalmology",
                 "Ophthalmology"),
        # Biography text, so the seed record stays under the umbrella.
        _som_row(4, "Ada Example", "Assistant Professor of Medicine at",
                 "Medicine at Georgetown University"),
        _som_row(5, "Eve Other", "Professor of Biomedical Engineering",
                 "Biomedical Engineering"),
    ]

    def _records(self, monkeypatch, tmp_path, seed=_SEED):
        from bs4 import BeautifulSoup

        from src.collectors.schools import jhu_faculty

        def render(url, **_kw):
            name = self._PAGES.get(url)
            html = (FIXTURES / name).read_text() if name else _BME_PAST_THE_END
            return BeautifulSoup(html, "html.parser")

        monkeypatch.setattr(fg, "_render_soup", render)
        seed_file = tmp_path / "jhu_som.json"
        seed_file.write_text(json.dumps(seed))
        bme, som = _dept(jhu_faculty, "WSE-BME"), _dept(jhu_faculty, "SOM")
        som = {**som, "json_dir": {**som["json_dir"], "file": str(seed_file)}}
        people = [(bme, p) for p in fg._scrape_directory(bme)]
        people += [(som, p) for p in fg._fetch_json_dir(som)]
        return [r for r in (fg._normalize(jhu_faculty.SCHOOL, d, p) for d, p in people) if r]

    @staticmethod
    def _by_name(records):
        out: dict[str, list[dict]] = {}
        for r in records:
            out.setdefault(fg._norm_person_name(r["pi_name"]), []).append(r)
        return out

    def test_a_roster_professor_and_their_seed_twin_become_one_record(
            self, monkeypatch, tmp_path):
        res = fg.collapse_same_person_faculty(self._records(monkeypatch, tmp_path))
        counts = {name: len(recs) for name, recs in self._by_name(res["kept"]).items()}
        assert counts == {"bo sample": 1, "cy placeholder": 1, "di testcase": 2,
                          "ada example": 2, "eve other": 1}
        assert res["removed_by_school"] == {"jhu": 2}

    def test_the_roster_record_survives_a_tie_and_takes_the_seed_majors(
            self, monkeypatch, tmp_path):
        from src.collectors.schools import jhu_faculty
        res = fg.collapse_same_person_faculty(self._records(monkeypatch, tmp_path))
        (bo,) = self._by_name(res["kept"])["bo sample"]
        assert bo["id"].startswith("faculty-jhu-wse-bme-")
        assert bo["department"] == "Department of Biomedical Engineering"
        assert bo["contact_email"] == "bo.sample@jhu.edu"
        assert bo["metadata"]["_faculty_major_labels"] == [
            "Biomedical Engineering", *_dept(jhu_faculty, "SOM")["majors"]]

    def test_a_keyword_richer_seed_record_survives_with_the_roster_major(
            self, monkeypatch, tmp_path):
        # Neither id was published before the other and, as on most stored
        # JHU rows, neither has a sighting: the keywords decide.
        records = self._records(monkeypatch, tmp_path)
        seed_cy = next(r for r in records if r["id"].startswith("faculty-jhu-som-")
                       and r["pi_name"].startswith("Cy"))
        seed_cy["keywords"] = ["tissue engineering", "biomaterials"]
        roster_cy = next(r for r in records if r["id"].startswith("faculty-jhu-wse-bme-")
                         and r["pi_name"].startswith("Cy"))
        del roster_cy["metadata"]["last_seen_at"]
        res = fg.collapse_same_person_faculty(records)
        (cy,) = self._by_name(res["kept"])["cy placeholder"]
        assert cy is seed_cy
        assert cy["contact_email"] == "som.person2@jh.edu"
        assert cy["keywords"] == ["tissue engineering", "biomaterials"]
        assert "Biomedical Engineering" in cy["metadata"]["_faculty_major_labels"]

    def test_a_roster_record_listed_this_run_keeps_the_person_and_takes_the_seed_keywords(
            self, monkeypatch, tmp_path):
        # The seed is a stored snapshot with no sighting of its own. First
        # seen on one day, the row a roster listed keeps the person, and what
        # the seed record knew reaches it as our inference.
        records = self._records(monkeypatch, tmp_path)
        seed_cy = next(r for r in records if r["id"].startswith("faculty-jhu-som-")
                       and r["pi_name"].startswith("Cy"))
        seed_cy["keywords"] = ["tissue engineering", "biomaterials"]
        res = fg.collapse_same_person_faculty(records)
        (cy,) = self._by_name(res["kept"])["cy placeholder"]
        assert cy["id"].startswith("faculty-jhu-wse-bme-")
        assert cy["contact_email"] == "cy.placeholder@jhu.edu"
        assert cy["keywords"] == ["tissue engineering", "biomaterials"]
        assert fg.inferred_method(cy, "keywords") == fg.SAME_PERSON_KEYWORDS_METHOD
        assert "Biomedical Engineering" in cy["metadata"]["_faculty_major_labels"]

    def test_generic_seed_keywords_do_not_outweigh_the_roster_record(
            self, monkeypatch, tmp_path):
        # Only topical keywords count. "research" and "design" say nothing
        # about the person, so the seed record holds no more topical keywords
        # than the roster record, and the roster record keeps the person.
        records = self._records(monkeypatch, tmp_path)
        seed_bo = next(r for r in records if r["id"].startswith("faculty-jhu-som-")
                       and r["pi_name"] == "Bo Sample")
        seed_bo["keywords"] = ["research", "design"]
        res = fg.collapse_same_person_faculty(records)
        (bo,) = self._by_name(res["kept"])["bo sample"]
        assert bo["id"].startswith("faculty-jhu-wse-bme-")

    def test_the_same_name_in_another_department_stays_two_people(
            self, monkeypatch, tmp_path):
        # SOM's John Miller (Medicine) and Whiting's John Miller (Applied
        # Mathematics and Statistics) carry different JHED ids in the shard.
        from src.collectors.schools import jhu_faculty
        records = self._records(monkeypatch, tmp_path, seed=[
            _som_row(6, "Gil Example", "Assistant Professor of Medicine", "Medicine")])
        records.append(fg._normalize(jhu_faculty.SCHOOL, _dept(jhu_faculty, "WSE-AMS"), {
            "name": "Gil Example", "title": "Professor of the Practice",
            "email": "gil.example@jhu.edu",
            "url": "https://engineering.jhu.edu/ams/faculty/gil-example/"}))
        res = fg.collapse_same_person_faculty(records)
        assert len(self._by_name(res["kept"])[fg._norm_person_name("Gil Example")]) == 2
        assert res["removed_by_school"] == {}

    def test_only_a_school_with_a_listed_medical_seed_is_paired(
            self, monkeypatch, tmp_path):
        records = self._records(monkeypatch, tmp_path)
        for r in records:
            r["school"] = "elsewhere"
        res = fg.collapse_same_person_faculty(records)
        assert len(self._by_name(res["kept"])["bo sample"]) == 2

    def test_the_survivor_takes_the_address_it_lacked(self, monkeypatch, tmp_path):
        records = self._records(monkeypatch, tmp_path)
        roster_bo = next(r for r in records if r["id"].startswith("faculty-jhu-wse-bme-")
                         and r["pi_name"] == "Bo Sample")
        roster_bo["contact_email"] = None
        res = fg.collapse_same_person_faculty(records)
        (bo,) = self._by_name(res["kept"])["bo sample"]
        assert bo is roster_bo
        assert bo["contact_email"] == "som.person1@jh.edu"

    def test_a_record_an_earlier_pass_removed_is_not_merged_into(
            self, monkeypatch, tmp_path):
        # A stale copy of the roster record at the same profile URL is folded
        # into the live one first; the seed twin must join the live one.
        from src.collectors.schools import jhu_faculty
        records = self._records(monkeypatch, tmp_path)
        roster_bo = next(r for r in records if r["id"].startswith("faculty-jhu-wse-bme-")
                         and r["pi_name"] == "Bo Sample")
        roster_bo["keywords"] = ["drug delivery"]
        stale = json.loads(json.dumps(roster_bo))
        stale["id"], stale["keywords"] = "faculty-jhu-wse-bme-00000000", []
        records.append(stale)
        res = fg.collapse_same_person_faculty(records)
        (bo,) = self._by_name(res["kept"])["bo sample"]
        assert bo is roster_bo
        assert bo["metadata"]["_faculty_major_labels"] == [
            "Biomedical Engineering", *_dept(jhu_faculty, "SOM")["majors"]]
