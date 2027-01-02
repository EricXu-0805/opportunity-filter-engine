"""Offline tests for shared ucb_common boundary behavior.

Focus: normalize_faculty must reject scraped "names" that are actually
institution/place labels. An Open-Berkeley directory card occasionally
mis-selects a non-person element (a "UC Berkeley" footer link, a breadcrumb,
a section heading) as a faculty name; sharing a normalized value like
"berkeley" these records enter the corpus as pi_name="Berkeley" and trip the
joint-appointment dedup data-quality gate (TestR70ADataQuality), which blocks
the entire scheduled data refresh. Guard at the universal normalization
boundary so any of the 41 collectors is covered.
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest
import requests
from bs4 import BeautifulSoup

from src.collectors import ucb_common
from src.collectors.ucb_common import _is_person_name, normalize_faculty

_CONFIG = {
    "short": "IB",
    "name": "Integrative Biology",
    "source": "ucb_ib_faculty",
    "majors": ["Biology"],
    "keywords": ["biology"],
}


def test_is_person_name_rejects_institution_labels():
    for bad in [
        "Berkeley",
        "UC Berkeley",
        "University of California",
        "Department of Statistics",
        "School of Information",
        "Contact Us",
        "Learn More",
        "Read More",
        "Support",
        "Research Areas",
        "  ",
        "",
    ]:
        assert not _is_person_name(bad), f"should reject {bad!r}"


def test_is_person_name_keeps_real_people():
    # Including the edge case of a real person whose name contains a place token.
    for good in ["David Ackerly", "Doris Bachtrog", "Li Wei", "Berkeley Breathed"]:
        assert _is_person_name(good), f"should keep {good!r}"


def test_normalize_faculty_drops_institution_name():
    assert normalize_faculty({"name": "Berkeley", "url": "https://x/y"}, _CONFIG) is None
    assert (
        normalize_faculty({"name": "University of California", "url": "https://x/z"}, _CONFIG)
        is None
    )


def test_normalize_faculty_drops_a_postdoc():
    """Dropped, not emitted: the int ledger counts emitted rows, so an emitted
    postdoc would stand in for a professor the scrape missed."""
    assert normalize_faculty(
        {"name": "Jane Doe", "url": "https://x/jd", "title": "NSF Postdoctoral Fellow"}, _CONFIG) is None


def test_normalize_faculty_drops_a_misspelt_emeritus_title():
    for title in ("Professor Emeritus", "Professor Emerit", "Professor Emertius"):
        assert normalize_faculty(
            {"name": "Jane Doe", "url": "https://x/jd", "title": title}, _CONFIG) is None, title
    assert normalize_faculty(
        {"name": "Jane Doe", "url": "https://x/jd", "title": "Professor of Emergency Medicine"},
        _CONFIG) is not None


def test_normalize_faculty_drops_a_card_that_says_the_person_has_died():
    for person in ({"name": "Jane Doe", "url": "https://x/jd", "title": "In Memoriam, Professor"},
                   {"name": "Jane Doe (In Memoriam)", "url": "https://x/jd", "title": "Professor"},
                   {"name": "Jane Doe", "url": "https://x/jd", "title": "Professor, Deceased"}):
        assert normalize_faculty(person, _CONFIG) is None, person
    assert normalize_faculty(
        {"name": "Jane Doe", "url": "https://x/jd", "title": "Jane Roe Memorial Professor"},
        _CONFIG) is not None


def test_normalize_faculty_keeps_real_person():
    opp = normalize_faculty({"name": "David Ackerly", "url": "https://x/a"}, _CONFIG)
    assert opp is not None
    assert opp["pi_name"] == "David Ackerly"


def test_normalize_faculty_strips_navmenu_from_description():
    """Regression: nav-furniture reaching research_areas (e.g. a BioE profile
    excerpt) must not survive into description_clean — the DQ gate forbids it.
    The defensive strip on the fully assembled description guarantees this no
    matter how the phrase entered."""
    nav = [
        "Once Research Secured", "Administration & Staff", "Colloquia Calendar",
        "Affiliated Faculty", "Labs & Facilities", "Research Institutes and Centers",
    ]
    person = {
        "name": "Jane Doe",
        "url": "https://x/jane",
        "title": "Professor",
        "research_areas": (
            "tissue engineering; Labs & Facilities Research Institutes and "
            "Centers Affiliated Faculty Administration & Staff"
        ),
    }
    opp = normalize_faculty(person, _CONFIG)
    assert opp is not None
    for phrase in nav:
        assert phrase not in opp["description_clean"], f"leaked: {phrase!r}"
        assert phrase not in opp["eligibility"]["eligibility_text_raw"]
    # the real research area survives
    assert "tissue engineering" in opp["description_clean"]


def test_null_shared_and_unit_mailbox_emails():
    """UIUC-aligned DQ: a dept/coordinator inbox shared by 2+ different ucb_*
    professors, or a generic unit mailbox local-part, is nulled — so a re-scrape
    can't reintroduce a shared-email DQ failure or a misfiring cold-email target,
    without hand-maintaining NOISE_EMAILS. Personal emails are kept."""
    from src.collectors.ucb_common import (
        _null_shared_contact_emails,
        _null_unit_mailbox_emails,
    )
    opps = [
        {"source": "ucb_tdps_faculty", "source_type": "faculty_research",
         "pi_name": "Alice A", "contact_email": "tdps@berkeley.edu"},
        {"source": "ucb_tdps_faculty", "source_type": "faculty_research",
         "pi_name": "Bob B", "contact_email": "tdps@berkeley.edu"},
        {"source": "ucb_music_faculty", "source_type": "faculty_research",
         "pi_name": "Carol C", "contact_email": "office@music.berkeley.edu"},
        {"source": "ucb_music_faculty", "source_type": "faculty_research",
         "pi_name": "Dan D", "contact_email": "dan@berkeley.edu"},
    ]
    assert _null_shared_contact_emails(opps) == 2   # both tdps@ records
    assert _null_unit_mailbox_emails(opps) == 1     # office@
    assert [o["contact_email"] for o in opps] == [None, None, None, "dan@berkeley.edu"]


def _ib_row(rid, name, url, keywords, email="asample@testu.edu"):
    return {"id": rid, "source": "ucb_ib_faculty", "source_type": "faculty_research", "school": "ucb",
            "department": "Integrative Biology", "pi_name": name, "contact_email": email, "url": url,
            "keywords": keywords, "title": f"Research with Prof. {name} — IB", "metadata": {"is_active": True}}


def test_an_archived_spelling_never_takes_a_live_ucb_professors_address():
    """Consolidation keeps a published duplicate inactive with its address and
    its own spelling of the name; on the next run that spelling is not a second
    professor on the live row's address."""
    from src.collectors.faculty_graph import collapse_same_person_faculty
    from src.collectors.ucb_common import _null_shared_contact_emails

    # One person's two cards on one profile page; the richer card has no address.
    rows = [_ib_row("ucb-ib-0001", "Avery Sample", "https://ib.testu.edu/people/asample",
                    ["ecology", "evolution"], email=None),
            _ib_row("ucb-ib-0002", "Avery Sample, Ph.D.", "https://ib.testu.edu/people/asample/", ["ecology"])]
    assert _null_shared_contact_emails(rows) == 0
    rows = collapse_same_person_faculty(rows, published_ids=frozenset(o["id"] for o in rows))["kept"]

    assert _null_shared_contact_emails(rows) == 0
    assert [(o["id"], o["metadata"]["is_active"], o["contact_email"]) for o in rows] == [
        ("ucb-ib-0001", True, "asample@testu.edu"), ("ucb-ib-0002", False, "asample@testu.edu")]


def test_two_live_ucb_professors_on_one_inbox_lose_it_and_an_inactive_row_keeps_it():
    from src.collectors.ucb_common import _null_shared_contact_emails

    rows = [_ib_row(f"ucb-ib-000{i}", name, f"https://ib.testu.edu/people/{i}", ["ecology"])
            for i, name in enumerate(["Avery Sample", "Blair Example", "Casey Placeholder"])]
    rows[2]["metadata"]["is_active"] = False
    assert _null_shared_contact_emails(rows) == 2
    assert [o["contact_email"] for o in rows] == [None, None, "asample@testu.edu"]

    # Another school's row on the address is neither counted nor nulled here.
    other = {**_ib_row("faculty-testu-bio-0000aaaa", "Devon Example", "https://bio.testu.edu/p/1", ["ecology"]),
             "source": "testu_faculty", "school": "testu"}
    rows = [_ib_row("ucb-ib-0009", "Avery Sample", "https://ib.testu.edu/people/9", ["ecology"]), other]
    assert _null_shared_contact_emails(rows) == 0
    assert [o["contact_email"] for o in rows] == ["asample@testu.edu", "asample@testu.edu"]


def test_derive_keywords_from_raw_enriches_broad_only():
    """UCB analog of UIUC's Experts enrichment: a broad-only ucb_* faculty record
    with stored research_areas_raw gets specific keywords mined from that text,
    and its title parenthetical is rebuilt to stay a subset of the keywords."""
    import re

    from src.collectors.ucb_common import _derive_keywords_from_raw
    opp = {
        "source": "ucb_stat_faculty", "source_type": "faculty_research",
        "pi_name": "Jane Doe", "department": "Department of Statistics",
        "keywords": ["statistics"],  # broad-only
        "title": "Research with Prof. Jane Doe — STAT (statistics)",
        "metadata": {"research_areas_raw":
                     "nonparametric estimation; shape-constrained inference; bayesian methods"},
    }
    n = _derive_keywords_from_raw([opp])
    assert n == 1
    assert opp["keywords"] == ["nonparametric estimation", "shape-constrained inference",
                               "bayesian methods"]
    # title parenthetical rebuilt and ⊆ keywords (the DQ invariant)
    shown = set(re.search(r"\((.+)\)$", opp["title"]).group(1).split(", "))
    assert shown <= set(opp["keywords"])
    assert "statistics" not in opp["title"]  # stale broad field dropped


def test_derive_keywords_skips_already_specific():
    from src.collectors.ucb_common import _derive_keywords_from_raw
    opp = {"source": "ucb_cs_faculty", "source_type": "faculty_research",
           "pi_name": "X Y", "department": "EECS",
           "keywords": ["machine learning", "computer vision"],
           "title": "Research with Prof. X Y — EECS (machine learning, computer vision)",
           "metadata": {"research_areas_raw": "robotics; control"}}
    assert _derive_keywords_from_raw([opp]) == 0  # already has specific keywords


class TestMergeCarriesForwardEnrichment:
    def test_broad_rescrape_does_not_clobber_prior_enrichment(self, tmp_path, monkeypatch):
        """merge_into_processed must carry richer prior keywords forward, or a
        fresh broad dept re-scrape silently wipes enrichment (the guard the
        UIUC/faculty_graph paths already had; ucb_common lacked it)."""
        import json as _json

        from src.collectors import ucb_common as uc

        pf = tmp_path / "opportunities.json"
        enriched = {
            "id": "ucb-enrich-1",
            "source": "ucb_mcb_faculty",
            "source_type": "faculty_research",
            "pi_name": "Jane Roe",
            "department": "Molecular & Cell Biology",
            "keywords": ["genomics", "genetics", "evolution"],
            "title": "Research with Prof. Jane Roe — MCB (genomics)",
            "contact_email": None,
            "metadata": {"first_seen_at": "2026-01-01T00:00:00Z", "research_areas_raw": ""},
        }
        pf.write_text(_json.dumps([enriched]))
        monkeypatch.setattr(uc, "PROCESSED_FILE", pf)

        broad_rescrape = {
            "id": "ucb-enrich-1",
            "source": "ucb_mcb_faculty",
            "source_type": "faculty_research",
            "pi_name": "Jane Roe",
            "department": "Molecular & Cell Biology",
            "keywords": ["biology"],  # dept-label-only re-scrape
            "title": "Research with Prof. Jane Roe — MCB",
            "contact_email": None,
            "metadata": {"first_seen_at": "2026-06-01T00:00:00Z", "research_areas_raw": ""},
        }
        uc.merge_into_processed([broad_rescrape])

        saved = {o["id"]: o for o in _json.loads(pf.read_text())}["ucb-enrich-1"]
        assert saved["keywords"] == ["genomics", "genetics", "evolution"]


def test_a_listing_again_brings_an_archived_duplicate_back_live_without_its_pointer(tmp_path, monkeypatch):
    # Guard: the merge replaces the stored metadata of a row its directory
    # lists again, the inactive state of a consolidation archive with it.
    import json as _json

    from src.collectors import ucb_common as uc

    def row(metadata):
        return {"id": "ucb-ib-0001", "source": "ucb_ib_faculty", "source_type": "faculty_research",
                "pi_name": "Avery Sample", "department": "Integrative Biology", "keywords": ["ecology"],
                "title": "Research with Prof. Avery Sample — IB (ecology)", "contact_email": None,
                "metadata": metadata}

    pf = tmp_path / "opportunities.json"
    pf.write_text(_json.dumps([row({
        "first_seen_at": "2026-09-01", "is_active": False, "deactivated_at": "2026-11-06",
        "deactivation_reason": "duplicate_of_live_record", "duplicate_of": "ucb-ib-0002"})]))
    monkeypatch.setattr(uc, "PROCESSED_FILE", pf)

    uc.merge_into_processed([row({"first_seen_at": "2026-11-13", "is_active": True})])
    (saved,) = _json.loads(pf.read_text())
    assert saved["metadata"] == {"first_seen_at": "2026-09-01", "is_active": True}


def test_incommon_ca_bundle_appends_intermediates_to_certifi():
    """The CA bundle fetch_soup uses must include certifi's roots AND the bundled
    InCommon intermediates, so an incomplete-chain .edu host verifies without
    ever falling back to verify=False. Offline: just inspect the bundle file.
    """
    from pathlib import Path

    import certifi

    from src.collectors import ucb_common

    pem = Path(ucb_common.__file__).parent / "incommon_intermediates.pem"
    text = pem.read_text()
    assert text.count("BEGIN CERTIFICATE") == 2
    assert "InCommon RSA Server CA 2" in text  # UCLA Physics / UW Stat
    assert "InCommon RSA OV SSL CA 3" in text  # UCLA Statistics

    ucb_common._CA_BUNDLE = None  # force a fresh build
    bundle = ucb_common._ca_bundle()
    combined = Path(bundle).read_text()
    assert "InCommon RSA Server CA 2" in combined
    assert len(combined) > len(Path(certifi.where()).read_text())


class TestReadableExcerptChrome:
    def test_strip_page_chrome_removes_skip_and_toggle(self):
        from src.collectors.ucb_common import _strip_page_chrome
        out = _strip_page_chrome("Real content here Skip to main content Toggle navigation Home About")
        assert "skip to" not in out.lower()
        assert "toggle navigation" not in out.lower()
        assert "Real content here" in out

    def test_readable_excerpt_prefers_main_landmark(self):
        from bs4 import BeautifulSoup

        from src.collectors.ucb_common import _readable_excerpt
        html = (
            "<html><body><nav>Home About People Faculty</nav>"
            "<a href='#main'>Skip to main content</a>"
            "<main>Undergraduate research in observational astrophysics.</main>"
            "<footer>Instagram Linkedin</footer></body></html>"
        )
        soup = BeautifulSoup(html, "html.parser")
        out = _readable_excerpt(soup)
        assert out == "Undergraduate research in observational astrophysics."

    def test_readable_excerpt_drops_chrome_dump_without_main(self):
        # No main landmark and the page text carries chrome -> return nothing
        # rather than ship a nav dump into the description.
        from bs4 import BeautifulSoup

        from src.collectors.ucb_common import _readable_excerpt
        html = "<html><body><div>Skip to content Home About People Faculty Staff</div></body></html>"
        soup = BeautifulSoup(html, "html.parser")
        assert _readable_excerpt(soup) == ""


# --- A host's stated crawl delay ----------------------------------------------

class TestStatedCrawlDelay:
    """fetch_soup leaves the delay a host's robots.txt states between its
    requests, retries included; a host that states none is not slowed."""

    import pytest as _pytest

    @_pytest.fixture(autouse=True)
    def _site(self, monkeypatch):
        import time

        import requests

        from src.collectors import ucb_common

        test = self
        test.now, test.asked, test.status = 1000.0, [], {}

        class Clock:
            monotonic = staticmethod(lambda: test.now)

            @staticmethod
            def sleep(seconds):
                test.now += seconds

            def __getattr__(self, name):
                return getattr(time, name)

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.verify = True

            def get(self, url, timeout=None):
                host = url.split("/")[2]
                test.asked.append((host, test.now))
                test.now += 0.5  # the answer takes half a second
                resp = requests.Response()
                resp.status_code = test.status.get(host, 200)
                resp.url = url
                resp._content = b"<html><body>ok</body></html>"
                return resp

        ucb_common._reset_rate_limit_circuit()
        monkeypatch.setattr(ucb_common, "time", Clock())
        monkeypatch.setattr(ucb_common.requests, "Session", FakeSession)
        monkeypatch.setattr(ucb_common, "_host_last_answer", {})
        monkeypatch.setitem(ucb_common.HOST_CRAWL_DELAY, "slow.example.edu", 10.0)
        yield
        ucb_common._reset_rate_limit_circuit()

    def test_each_request_waits_the_delay_out_after_the_last_answer(self):
        from src.collectors import ucb_common
        for page in "abc":
            assert ucb_common.fetch_soup(f"https://slow.example.edu/{page}") is not None
        assert self.asked == [("slow.example.edu", 1000.0), ("slow.example.edu", 1010.5), ("slow.example.edu", 1021.0)]

    def test_a_host_that_states_no_delay_is_not_slowed(self):
        from src.collectors import ucb_common
        ucb_common.fetch_soup("https://slow.example.edu/a")
        ucb_common.fetch_soup("https://quick.example.edu/a")
        ucb_common.fetch_soup("https://quick.example.edu/b")
        assert self.asked[1:] == [("quick.example.edu", 1000.5), ("quick.example.edu", 1001.0)]

    def test_a_retry_waits_too(self):
        from src.collectors import ucb_common
        self.status["slow.example.edu"] = 429
        assert ucb_common.fetch_soup("https://slow.example.edu/a", max_retries=3) is None
        # The two-second and four-second backoffs alone would ask again at 1002.5 and 1007.
        assert [at for _host, at in self.asked] == [1000.0, 1010.5, 1021.0]

    def test_the_tamu_card_hosts_state_ten_seconds(self):
        from src.collectors import ucb_common
        from src.collectors.schools.tamu_faculty import SCHOOL
        carded = [d["scrape"]["url"] for d in SCHOOL["departments"]
                  if ((d.get("scrape") or {}).get("profile_enrich") or {}).get("rank_from_card")]
        assert len(carded) == 5
        assert {ucb_common.stated_crawl_delay(url) for url in carded} == {10.0}
        assert ucb_common.stated_crawl_delay("https://bush.tamu.edu/directory/") == 0.0


# --- What a host's robots.txt shuts out ---------------------------------------

class TestRobotsRules:
    """No request is started for an address the host's robots.txt shuts out."""

    import pytest as _pytest

    @_pytest.fixture(autouse=True)
    def _rules(self, monkeypatch):
        from src.collectors import ucb_common
        monkeypatch.setitem(ucb_common.ROBOTS_RULES, "closed.example.edu", {"disallow": ("/",)})
        monkeypatch.setitem(ucb_common.ROBOTS_RULES, "rules.example.edu", {
            "disallow": ("/*?", "/private/", "/files/*.pdf$", "/tie"),
            "allow": ("/*?page=*", "/private/open/", "/tie")})

    @_pytest.mark.parametrize(("url", "shut"), [
        ("https://closed.example.edu/", True),
        ("https://closed.example.edu", True),
        ("https://CLOSED.example.edu/people/a", True),
        ("https://open.example.edu/people/a", False),
        ("https://rules.example.edu/people", False),
        ("https://rules.example.edu/people?dept=x", True),
        ("https://rules.example.edu/people?", True),
        ("https://rules.example.edu/people#a?b", False),
        # The longer rule decides, and "allow" wins a tie.
        ("https://rules.example.edu/people?page=2", False),
        ("https://rules.example.edu/people?dept=x&page=2", True),
        ("https://rules.example.edu/private/a", True),
        ("https://rules.example.edu/private/open/a", False),
        ("https://rules.example.edu/tie", False),
        # A rule is a prefix of the path, not a piece of it; "$" ends it.
        ("https://rules.example.edu/about/private/a", False),
        ("https://rules.example.edu/a/tie", False),
        ("https://rules.example.edu/privateer", False),
        ("https://rules.example.edu/files/a.pdf", True),
        ("https://rules.example.edu/files/a.pdf.html", False),
        ("not an address", False),
        (None, False),
    ])
    def test_a_rule_is_read_the_way_robots_txt_reads_it(self, url, shut):
        from src.collectors import ucb_common
        assert ucb_common.robots_disallowed(url) is shut

    def test_fetch_soup_starts_no_request_and_says_why(self, monkeypatch):
        from src.collectors import ucb_common

        def session():
            raise AssertionError("a request was started")

        monkeypatch.setattr(ucb_common.requests, "Session", session)
        with ucb_common.observe_fetch_failure() as receipt:
            assert ucb_common.fetch_soup("https://closed.example.edu/people") is None
        assert receipt == {"reason": "robots_disallowed"}

    def test_every_recorded_rule_is_a_path_on_a_lower_case_host(self):
        from src.collectors import ucb_common
        for table in (ucb_common.ROBOTS_RULES, ucb_common._ROBOTS_RULES_BY_DIGEST):
            for host, rules in table.items():
                assert host == host.lower() and "/" not in host
                assert set(rules) <= {"disallow", "allow"} and rules.get("disallow")
                # A rule starts at the root, or with "*" as two of the files write it.
                assert all(rule.startswith(("/", "*/")) for kind in rules.values() for rule in kind)
        assert all(len(key) == 16 and set(key) <= set("0123456789abcdef")
                   for key in ucb_common._ROBOTS_RULES_BY_DIGEST)

    def test_a_host_kept_by_its_digest_is_read_like_one_kept_by_name(self, monkeypatch):
        import hashlib

        from src.collectors import ucb_common
        key = hashlib.sha256(b"sample-person.example.com").hexdigest()[:16]
        monkeypatch.setitem(ucb_common._ROBOTS_RULES_BY_DIGEST, key, {"disallow": ("/private/",)})

        assert ucb_common.robots_disallowed("https://Sample-Person.example.com/private/cv")
        assert not ucb_common.robots_disallowed("https://sample-person.example.com/")
        assert not ucb_common.robots_disallowed("https://other-person.example.com/private/cv")

    def test_the_recorded_rules_shut_out_what_their_files_do(self):
        from src.collectors import ucb_common
        shut = ucb_common.robots_disallowed
        assert shut("https://www.umass.edu/engineering/about/directory?s=")
        assert not shut("https://www.umass.edu/engineering/about/directory")
        assert shut("https://gsll.unc.edu/people/?s=x") and not shut("https://gsll.unc.edu/people/?paged=2")
        assert shut("https://www.grinnell.edu/profiles/sample") and not shut("https://www.grinnell.edu/about")
        assert shut("https://case.edu/artsci/node/12") and not shut("https://case.edu/artsci/people")

    # One address each file shuts out and one it leaves open, for every host
    # kept by name that is not shut whole (read from the files of 2026-12-23).
    _BY_PATH = {
        "cbs.umn.edu": ("/contacts?page=1", "/contacts"),
        "gsll.unc.edu": ("/people/?s=x", "/people/?p=12"),
        "sph.emory.edu": ("/faculty/index.html?page=2", "/faculty/index.html"),
        "www.nursing.emory.edu": ("/faculty-and-research/directory?page=2", "/faculty-and-research/directory"),
        "www.umass.edu": ("/biology/about/directory?page=1", "/biology/about/directory"),
        "case.edu": ("/law/node/12", "/law/our-school/faculty-directory"),
        "datascience.virginia.edu": ("/search?type=people", "/people"),
        "gufaculty360.georgetown.edu": ("/s/global-search/sample", "/s/contact/sample"),
        "informatics.ics.uci.edu": ("/people/faculty", "/about"),
        "slavic.uchicago.edu": ("/profiles/sample", "/people"),
        "www.bauer.uh.edu": ("/search/directory/index2.asp?dept=acct", "/search/directory/profile.asp?firstname=a"),
        "www.grinnell.edu": ("/profiles/sample", "/academics/majors-concentrations/biology/faculty"),
        "www.math.columbia.edu": ("/people/faculty-by-rank/", "/programs-math/"),
        "www.stat.uci.edu": ("/people", "/research"),
        # A roster's later pages, a JSON feed, a profile API.
        "dornsife.usc.edu": ("/physics/faculty/page/2/", "/physics/faculty/"),
        "roski.usc.edu": ("/people/faculty/page/2/", "/people/faculty/"),
        "www.khoury.northeastern.edu": ("/people/page/2/", "/people/"),
        "pharmacy.unc.edu": ("/wp-json/wp/v2/faculty?per_page=100&page=1", "/directory/"),
        "sdis.unc.edu": ("/wp-json/wp/v2/person?per_page=100&page=1", "/people/"),
        "profiles.stanford.edu": ("/proxy/api/cap/profiles/12345", "/sample-person"),
        # Hosts that a few rows link as the person's own page.
        "dova.uchicago.edu": ("/profiles/sample", "/people"),
        "philosophy.berkeley.edu": ("/people/detail/53", "/people/detail/54"),
        "scholar.google.com": ("/citations?hl=en&user=sample", "/citations?user=sample&hl=en"),
        "www.usf.edu": ("/arts/documents/sample-cv.pdf", "/arts/art/people/faculty.aspx"),
    }

    def test_every_recorded_host_shuts_out_an_address_and_only_what_its_rules_cover(self):
        from src.collectors import ucb_common
        shut = ucb_common.robots_disallowed
        recorded = {host: rules for host, rules in ucb_common.ROBOTS_RULES.items()
                    if not host.endswith(".example.edu")}   # the two this class adds
        whole = {host for host, rules in recorded.items() if rules == {"disallow": ("/",)}}
        assert len(recorded) == 42 and len(whole) == 18
        assert whole | set(self._BY_PATH) == set(recorded) and not whole & set(self._BY_PATH)
        for host in whole:
            assert shut(f"https://{host}/") and shut(f"https://{host}/people/sample?tab=1")
        for host, (closed, opened) in self._BY_PATH.items():
            assert shut(f"https://{host}{closed}"), host
            assert not shut(f"https://{host}{opened}"), host
        # Scholar lets a profile in by its user id and nothing else on that path.
        assert shut("https://scholar.google.com/citations?user=sample&cstart=20")
        assert shut("https://scholar.google.com/citations?user=sample@example.edu")
        assert shut("https://scholar.google.com/citations?user=sample%40example.edu")

    def test_the_hosts_kept_by_digest_are_seventeen_and_shut_whole_or_by_one_path(self):
        from src.collectors import ucb_common
        kept = ucb_common._ROBOTS_RULES_BY_DIGEST
        assert len(kept) == 17 and not any(rules.get("allow") for rules in kept.values())
        assert sum(rules == {"disallow": ("/",)} for rules in kept.values()) == 16

    def test_the_other_collectors_ask_for_nothing_robots_txt_shuts_out(self, monkeypatch):
        """The Illinois and Berkeley collectors make their own requests; each
        looks at the same table first."""
        from datetime import date

        import requests

        from src.collectors import faculty_graph, ucb_campus, uiuc_faculty

        asked: list = []

        def started(url, *_a, **_k):
            # Several of these readers swallow any failure, so a request that
            # began is counted here, not raised.
            asked.append(url)
            raise requests.exceptions.ConnectionError("no network in tests")

        monkeypatch.setattr(requests, "get", started)
        self._browser(monkeypatch, asked)
        shut = "https://closed.example.edu/people/sample"

        assert uiuc_faculty._fetch_soup(shut) is None
        assert uiuc_faculty._scrape_individual_page_keywords(shut) == []
        assert ucb_campus._fetch(shut) is None
        assert faculty_graph._render_paginated_soup(shut, "page", 3, "div.card") is None

        row = {"id": "faculty-uiuc-x-00000000", "source": "uiuc_faculty", "source_url": shut,
               "metadata": {"is_active": True, "last_seen_at": "2026-01-01T00:00:00+00:00"}}
        result = uiuc_faculty.deactivate_gone_profiles([row], today=date(2026, 12, 24), ask=started)
        assert (result["probed"], result["deactivated"], result["kept"]) == (0, 0, {"robots_disallowed": 1})
        assert row["metadata"]["is_active"] is True
        assert asked == []

        # The same readers do ask for an address the table leaves open.
        opened = "https://open.example.edu/people/sample"
        assert uiuc_faculty._fetch_soup(opened) is None
        assert faculty_graph._render_paginated_soup(opened, "page", 3, "div.card") is None
        assert asked == [opened, "browser"]

    @staticmethod
    def _browser(monkeypatch, asked):
        """A browser that is counted when a reader starts it and then fails."""
        import sys
        import types

        def start():
            asked.append("browser")
            raise RuntimeError("no browser in tests")

        module = types.ModuleType("playwright.sync_api")
        module.sync_playwright = start
        monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
        monkeypatch.setitem(sys.modules, "playwright.sync_api", module)

    def test_the_two_fixed_address_readers_ask_for_nothing_when_their_host_is_shut(self, monkeypatch):
        import requests

        from src.collectors import faculty_graph, ucb_common
        from src.collectors.schools import wesleyan_faculty

        asked: list = []

        def started(url, *_a, **_k):
            asked.append(url)
            raise requests.exceptions.ConnectionError("no network in tests")

        monkeypatch.setattr(requests, "get", started)
        self._browser(monkeypatch, asked)
        monkeypatch.setitem(ucb_common.ROBOTS_RULES, "krieger.jhu.edu", {"disallow": ("/",)})
        monkeypatch.setattr(faculty_graph, "_KRIEGER_CACHE", {})
        assert faculty_graph._krieger_rows() == []

        kept = [{"id": "faculty-wesleyan-x-00000000"}]
        monkeypatch.setattr(wesleyan_faculty.faculty_graph, "fetch_and_normalize", lambda *_a, **_k: kept)
        monkeypatch.setitem(ucb_common.ROBOTS_RULES, "www.wesleyan.edu", {"disallow": ("/*?",)})
        assert wesleyan_faculty.fetch_and_normalize(deep=True) is kept
        assert asked == []

        monkeypatch.delitem(ucb_common.ROBOTS_RULES, "www.wesleyan.edu")
        monkeypatch.delitem(ucb_common.ROBOTS_RULES, "krieger.jhu.edu")
        monkeypatch.setattr(faculty_graph, "_KRIEGER_CACHE", {})
        wesleyan_faculty.fetch_and_normalize(deep=True)
        assert faculty_graph._krieger_rows() == []
        assert asked == [wesleyan_faculty._DIRECTORY_URL, "browser"]


# --- 429 rate-limit circuit (W7a) -------------------------------------------

class Test429Circuit:
    """fetch_soup respects Retry-After (capped) and, after consecutive 429s
    from one host, skips that host's remaining URLs for the run. In-memory
    only; other hosts are unaffected."""

    import pytest as _pytest

    @_pytest.fixture(autouse=True)
    def _clean_circuit(self):
        from src.collectors import ucb_common
        ucb_common._reset_rate_limit_circuit()
        yield
        ucb_common._reset_rate_limit_circuit()

    def _install_fake_session(self, monkeypatch, status_by_host, calls, retry_after=None):
        import requests

        from src.collectors import ucb_common

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.verify = True

            def get(self, url, timeout=None):
                calls.append(url)
                host = url.split("/")[2]
                resp = requests.Response()
                resp.status_code = status_by_host.get(host, 200)
                resp.url = url
                resp._content = b"<html><body>ok</body></html>"
                if retry_after is not None and resp.status_code == 429:
                    resp.headers["Retry-After"] = retry_after
                return resp

        monkeypatch.setattr(ucb_common.requests, "Session", FakeSession)
        monkeypatch.setattr(ucb_common.time, "sleep", lambda s: None)

    def test_circuit_opens_after_consecutive_429s_and_spares_other_hosts(self, monkeypatch):
        from src.collectors import ucb_common
        calls: list[str] = []
        self._install_fake_session(
            monkeypatch, {"limited.berkeley.edu": 429}, calls)

        for _ in range(ucb_common._RATE_LIMIT_THRESHOLD):
            assert ucb_common.fetch_soup(
                "https://limited.berkeley.edu/x", max_retries=1) is None
        n_before = len(calls)
        # circuit open: no request is issued for this host any more
        assert ucb_common.fetch_soup(
            "https://limited.berkeley.edu/y", max_retries=1) is None
        assert len(calls) == n_before
        # a different host is untouched
        assert ucb_common.fetch_soup(
            "https://fine.berkeley.edu/z", max_retries=1) is not None
        assert len(calls) == n_before + 1

    def test_success_resets_the_streak(self, monkeypatch):
        from src.collectors import ucb_common
        calls: list[str] = []
        status = {"flaky.berkeley.edu": 429}
        self._install_fake_session(monkeypatch, status, calls)

        for _ in range(ucb_common._RATE_LIMIT_THRESHOLD - 1):
            ucb_common.fetch_soup("https://flaky.berkeley.edu/x", max_retries=1)
        status["flaky.berkeley.edu"] = 200
        assert ucb_common.fetch_soup(
            "https://flaky.berkeley.edu/ok", max_retries=1) is not None
        status["flaky.berkeley.edu"] = 429
        # streak restarted — one more 429 must not open the circuit
        ucb_common.fetch_soup("https://flaky.berkeley.edu/x2", max_retries=1)
        assert "flaky.berkeley.edu" not in ucb_common._rate_limited_hosts

    def test_retry_after_respected_and_capped(self, monkeypatch):
        from src.collectors import ucb_common
        calls: list[str] = []
        self._install_fake_session(
            monkeypatch, {"slow.berkeley.edu": 429}, calls, retry_after="999")
        slept: list[float] = []
        monkeypatch.setattr(ucb_common.time, "sleep", lambda s: slept.append(s))

        ucb_common.fetch_soup("https://slow.berkeley.edu/x", max_retries=2)
        assert slept == [ucb_common._RETRY_AFTER_CAP]  # 999 capped to 120

    def test_unparseable_retry_after_falls_back_to_backoff(self, monkeypatch):
        from src.collectors import ucb_common
        calls: list[str] = []
        self._install_fake_session(
            monkeypatch, {"odd.berkeley.edu": 429}, calls,
            retry_after="Wed, 21 Oct 2026 07:28:00 GMT")
        slept: list[float] = []
        monkeypatch.setattr(ucb_common.time, "sleep", lambda s: slept.append(s))

        ucb_common.fetch_soup("https://odd.berkeley.edu/x", max_retries=2)
        assert slept == [ucb_common._RETRY_BACKOFF]


def rejected_certificate(url, reason=None):
    """The exception requests raises when a host's certificate fails
    verification, nested the way requests nests it (checked against a live
    failure from www.udel.edu on 2026-10-08)."""
    import ssl

    import requests
    import urllib3

    reason = reason or ssl.SSLCertVerificationError(
        1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
           "unable to get local issuer certificate (_ssl.c:1016)")
    retry = urllib3.exceptions.MaxRetryError(None, url, urllib3.exceptions.SSLError(reason))
    return requests.exceptions.SSLError(retry, request=requests.Request("GET", url).prepare())


class TestCertificateCircuit:
    """A certificate the trust store rejects is rejected on every request to
    its host, so fetch_soup stops at the first rejection. On 2026-10-08,
    www.udel.edu's 35 department listings each took three attempts and 225 s
    in all."""

    import pytest as _pytest

    @_pytest.fixture(autouse=True)
    def _clean_circuit(self):
        from src.collectors import ucb_common
        ucb_common.reset_certificate_circuit()
        yield
        ucb_common.reset_certificate_circuit()

    def _install(self, monkeypatch, errors, calls):
        """``errors`` maps a requested https host to the exception it raises."""
        import requests

        from src.collectors import ucb_common

        class FakeSession:
            def __init__(self):
                self.headers = {}
                self.verify = True

            def get(self, url, timeout=None):
                calls.append(url)
                host = url.split("/")[2]
                if url.startswith("https://") and host in errors and self.verify is not False:
                    raise errors[host](url)
                resp = requests.Response()
                resp.status_code = 200
                resp.url = url
                resp._content = b"<html><body>ok</body></html>"
                return resp

        slept: list[float] = []
        monkeypatch.setattr(ucb_common.requests, "Session", FakeSession)
        monkeypatch.setattr(ucb_common.time, "sleep", lambda s: slept.append(s))
        return slept

    def test_one_rejection_skips_the_hosts_remaining_https_urls(self, monkeypatch):
        from src.collectors import ucb_common
        calls: list[str] = []
        slept = self._install(monkeypatch, {"www.udel.edu": rejected_certificate}, calls)
        urls = [f"https://www.udel.edu/departments/d{i}/our-people/" for i in range(35)]

        assert [ucb_common.fetch_soup(url) for url in urls] == [None] * 35

        assert calls == urls[:1]
        assert slept == []
        assert ucb_common.rejected_certificate_report() == {"hosts": {"www.udel.edu": 34}, "skipped": 34}
        # Another host, a fetch that does not verify, and plain http still go out.
        for url, kwargs in (("https://fine.udel.edu/x", {}), ("https://www.udel.edu/y", {"insecure": True}),
                            ("http://www.udel.edu/z", {})):
            assert ucb_common.fetch_soup(url, **kwargs) is not None
            assert calls[-1] == url
        assert ucb_common.rejected_certificate_report()["skipped"] == 34

    def test_a_handshake_that_fails_another_way_is_retried_and_opens_nothing(self, monkeypatch):
        import ssl

        from src.collectors import ucb_common
        calls: list[str] = []

        def eof(url):
            return rejected_certificate(url, reason=ssl.SSLEOFError(8, "EOF occurred in violation of protocol"))

        self._install(monkeypatch, {"flaky.udel.edu": eof}, calls)

        assert ucb_common.fetch_soup("https://flaky.udel.edu/x") is None
        assert ucb_common.fetch_soup("https://flaky.udel.edu/y") is None

        assert len(calls) == 2 * ucb_common._MAX_RETRIES
        assert ucb_common.rejected_certificate_report() == {"hosts": {}, "skipped": 0}

    def test_the_endpoint_that_rejected_is_the_redirect_target(self, monkeypatch):
        """A page that redirects to a host with a bad certificate says nothing
        about the certificate of the host it was requested from."""
        from src.collectors import ucb_common
        calls: list[str] = []
        self._install(monkeypatch, {"vanity.udel.edu": lambda url: rejected_certificate(
            "https://people.udel.edu:8443/x")}, calls)

        assert ucb_common.fetch_soup("https://vanity.udel.edu/x") is None
        assert ucb_common.fetch_soup("https://people.udel.edu:8443/y") is None
        assert ucb_common.fetch_soup("https://people.udel.edu/z") is not None

        assert calls == ["https://vanity.udel.edu/x", "https://people.udel.edu/z"]
        assert ucb_common.rejected_certificate_report() == {"hosts": {"people.udel.edu:8443": 1}, "skipped": 1}


# --- Open-Berkeley person-template fallbacks (W7a) ---------------------------

class TestOpenBerkeleyTemplateFallback:
    """The standard field-openberkeley-person-* wrappers (verified live on
    ourenvironment.berkeley.edu person pages, 2026-07) are extracted even when
    a department config carries no bespoke selectors."""

    _OB_PROFILE = """
    <html><body class="node-type-openberkeley-person">
      <h1>David Ackerly</h1>
      <div class="field-name-field-openberkeley-person-title">
        <div class="field-item">Title: Dean and Professor</div>
      </div>
      <div class="field-name-field-openberkeley-person-email">dackerly@berkeley.edu</div>
      <div class="field-name-field-resint">
        <div class="field-items"><div class="field-item">Plant ecology, climate change</div></div>
      </div>
    </body></html>
    """

    def _soup(self):
        from bs4 import BeautifulSoup
        return BeautifulSoup(self._OB_PROFILE, "html.parser")

    def test_email_found_without_config_selector(self):
        from src.collectors.ucb_common import extract_email_from_profile
        assert extract_email_from_profile(self._soup(), _CONFIG) == "dackerly@berkeley.edu"

    def test_research_found_without_config_selector(self):
        from src.collectors.ucb_common import extract_research_interests
        assert "Plant ecology" in extract_research_interests(self._soup(), _CONFIG)

    def test_configured_selectors_still_win(self):
        from bs4 import BeautifulSoup

        from src.collectors.ucb_common import extract_research_interests
        cfg = {**_CONFIG, "selectors": {"research_interests": ["div.custom .field-item"]}}
        html = ('<div class="custom"><div class="field-item">Custom text</div></div>'
                '<div class="field-name-field-resint"><div class="field-item">OB text</div></div>')
        got = extract_research_interests(BeautifulSoup(html, "html.parser"), cfg)
        assert got == "Custom text"

    def test_enrich_recovers_missing_title_and_stamps_provenance(self, monkeypatch):
        from src.collectors import ucb_common
        monkeypatch.setattr(ucb_common, "fetch_soup", lambda url: self._soup())
        person = {"name": "David Ackerly", "url": "https://x/people/david-ackerly"}
        ucb_common.enrich_faculty_from_profiles([person], _CONFIG)
        assert person["title"] == "Dean and Professor"  # "Title:" label stripped
        assert person["email"] == "dackerly@berkeley.edu"
        assert person["_email_source"] == "profile_page"
        assert person["_verification_scope"] == "profile"

    def test_failed_fetch_leaves_person_unstamped(self, monkeypatch):
        from src.collectors import ucb_common
        monkeypatch.setattr(ucb_common, "fetch_soup", lambda url: None)
        person = {"name": "A B", "url": "https://x/people/a-b", "email": "kept@berkeley.edu"}
        ucb_common.enrich_faculty_from_profiles([person], _CONFIG)
        assert person["email"] == "kept@berkeley.edu"
        assert "_verification_scope" not in person
        assert "_email_source" not in person

    def test_http_200_denial_page_does_not_stamp_profile_scope(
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
        monkeypatch.setattr(ucb_common, "fetch_soup", lambda _url: denial)
        person = {
            "name": "David Ackerly",
            "url": "https://x/people/david-ackerly",
        }

        ucb_common.enrich_faculty_from_profiles([person], _CONFIG)

        assert "_verification_scope" not in person
        assert "_email_source" not in person

    def test_sign_in_page_echoing_name_is_not_identity_evidence(
        self,
        monkeypatch,
    ):
        from bs4 import BeautifulSoup

        from src.collectors import ucb_common

        denial = BeautifulSoup(
            "<html><title>Authentication required</title><h1>Sign in</h1>"
            "<p>Sign in to view David Ackerly</p>"
            "<p>dackerly@berkeley.edu</p></html>",
            "html.parser",
        )
        monkeypatch.setattr(ucb_common, "fetch_soup", lambda _url: denial)
        person = {
            "name": "David Ackerly",
            "url": "https://x/people/david-ackerly",
        }

        ucb_common.enrich_faculty_from_profiles([person], _CONFIG)

        assert "_verification_scope" not in person
        assert "email" not in person


class TestProfileIdentityGate:
    def _soup(self, html):
        from bs4 import BeautifulSoup

        return BeautifulSoup(html, "html.parser")

    def test_strong_login_wall_phrases_ignore_body_length(self):
        from src.collectors.ucb_common import profile_page_is_denial

        filler = "substantive faculty biography " * 100
        for phrase in (
            "Authentication required",
            "Authentication is required",
            "Sign-in required",
            "Login required",
            "You must be logged in",
            "You must be signed-in",
            "Sign into account",
            "Log into your account",
            "Sign in to continue",
            "Log in to view this profile",
            "Sign in to access this profile",
            "Please enable JavaScript",
            "JavaScript is required to view this page",
            "JavaScript must be enabled",
            "Please turn on JavaScript",
            "This site requires JS",
            "Cookies are required to continue",
            "Cookies are disabled",
            "Browser must accept cookies",
            "Your browser must allow cookies",
            "Please allow cookies",
            "Enable browser cookies",
            "401 Unauthorized",
            "403: Unauthorized",
            "You are not authorized",
            "Access is restricted",
        ):
            soup = self._soup(
                f"<html><h1>Ada Lovelace</h1><p>{filler}</p>"
                f"<div class='overlay'>{phrase}</div></html>"
            )

            assert len(soup.get_text(" ", strip=True)) > 1200
            assert profile_page_is_denial(soup) is True, phrase

    def test_a_parenthetical_login_note_does_not_make_a_profile_a_wall(self):
        """case.edu/weatherhead/about/faculty-and-staff-directory/qi-wu.

        Weatherhead annotates one link on every faculty page as "Course
        evaluation ratings (login required)". That matched the login-wall
        pattern, so all 102 of its professors were discarded as walls — real
        pages, 7,000 characters of real content, no research and no tracking
        baseline written for any of them. A page refusing to serve you does not
        put the refusal in parentheses.
        """
        from src.collectors.ucb_common import (
            profile_page_is_denial,
            profile_page_matches_person,
        )

        soup = self._soup(
            "<html><h1>Qi Wu</h1><p>Course evaluation ratings "
            "(login required) Empirical Research in Operations Management"
            "</p></html>"
        )

        assert profile_page_is_denial(soup) is False
        assert profile_page_matches_person(soup, "Qi Wu") is True

    def test_a_wall_still_counts_when_it_sits_next_to_a_parenthetical(self):
        """The aside is dropped, not the sentence around it."""
        from src.collectors.ucb_common import profile_page_is_denial

        assert profile_page_is_denial(self._soup(
            "<html><h1>Just a moment</h1><p>(ray id 8f2c) "
            "Please enable JavaScript to continue.</p></html>"
        )) is True

    def test_bare_navigation_sign_in_does_not_block_a_long_profile(self):
        from src.collectors.ucb_common import profile_page_is_denial

        filler = "substantive faculty biography " * 100
        soup = self._soup(
            f"<html><nav>Sign in</nav><h1>Ada Lovelace</h1>"
            f"<p>{filler}</p>"
            "<footer>This site uses cookies for analytics.</footer></html>"
        )

        assert len(soup.get_text(" ", strip=True)) > 1200
        assert profile_page_is_denial(soup) is False

    def test_explicit_identity_selector_disables_default_fallbacks(self):
        from src.collectors.ucb_common import profile_page_matches_person

        soup = self._soup(
            "<html><title>Ada Lovelace</title><h1>Ada Lovelace</h1>"
            "<div class='canonical-name'>Grace Hopper</div></html>"
        )

        assert profile_page_matches_person(
            soup,
            "Ada Lovelace",
            identity_selectors=".canonical-name",
        ) is False

    def test_decorated_wrong_h1_and_related_h2_cannot_be_bypassed(self):
        from src.collectors.ucb_common import profile_page_matches_person

        soup = self._soup(
            "<html><title>Ada Lovelace | Faculty</title>"
            "<h1>Grace Hopper | Faculty Profile</h1>"
            "<h2>Related faculty: Ada Lovelace</h2></html>"
        )

        assert profile_page_matches_person(soup, "Ada Lovelace") is False

    def test_long_wrong_strong_identity_blocks_matching_weak_title(self):
        from src.collectors.ucb_common import profile_page_matches_person

        suffix = (
            "Distinguished Chair in Computational Science, Electrical Systems, "
            "Applied Mathematics, Biomedical Innovation, and Public Policy, "
            "Department of Advanced Interdisciplinary Engineering"
        )
        soup = self._soup(
            "<html><title>Ada Lovelace | Faculty</title>"
            f"<h1>Grace Hopper | {suffix}</h1></html>"
        )

        assert len(soup.h1.get_text(" ", strip=True)) > 80
        assert profile_page_matches_person(soup, "Ada Lovelace") is False

    def test_any_non_generic_strong_identity_blocks_matching_weak_title(self):
        from src.collectors.ucb_common import profile_page_matches_person

        soup = self._soup(
            "<html><title>Ada Lovelace | Faculty</title>"
            "<h1>Grace</h1></html>"
        )

        assert profile_page_matches_person(soup, "Ada Lovelace") is False

    def test_generic_heading_allows_matching_browser_title(self):
        from src.collectors.ucb_common import profile_page_matches_person

        soup = self._soup(
            "<html><title>Ada Lovelace | Faculty</title>"
            "<h1>Faculty Profile</h1></html>"
        )

        assert profile_page_matches_person(soup, "Ada Lovelace") is True

    def test_a_cookie_banner_ahead_of_the_name_does_not_veto_it(self):
        """The real UConn shape, and the reason this gate is being changed.

        Every uconn.edu profile carries a consent banner whose <h1> precedes the
        content, so the page has two: the banner and the person. The banner is
        not a competing identity claim — it names nobody — but it used to veto,
        and a dispatched deep refresh on 2026-08-14 visited all 1,169 uconn
        profiles and discarded every field it extracted.
        """
        from src.collectors.ucb_common import profile_page_matches_person

        soup = self._soup(
            "<html><title>Ming-Hui Chen | Department of Statistics</title>"
            "<h1>UConn Cookie Information</h1>"
            "<h3>Purpose of Cookies:</h3>"
            "<h1>Ming-Hui Chen</h1>"
            "<h2>Selected Publications</h2></html>"
        )

        assert profile_page_matches_person(soup, "Ming-Hui Chen") is True

    def test_a_wrong_name_alongside_the_right_one_still_resolves_to_the_page(self):
        """Two person-shaped headings, one of them ours: still ours.

        A directory page listing somebody else would not carry OUR name in an
        <h1> at all — it carries theirs. What this shape actually is, in the
        wild, is a profile with a "related faculty" or "lab members" heading.
        """
        from src.collectors.ucb_common import profile_page_matches_person

        soup = self._soup(
            "<html><title>Ada Lovelace | Faculty</title>"
            "<h1>Grace Hopper</h1><h1>Ada Lovelace</h1></html>"
        )

        assert profile_page_matches_person(soup, "Ada Lovelace") is True

    def test_a_wrong_name_alone_still_blocks_the_matching_title(self):
        """The veto this reordering must not weaken, restated as a regression.

        No strong node names the expected person, so the wrong-person <h1> must
        still stop the browser title from rescuing the page.
        """
        from src.collectors.ucb_common import profile_page_matches_person

        soup = self._soup(
            "<html><title>Ada Lovelace | Faculty</title>"
            "<h1>Cookie Notice</h1><h1>Grace Hopper</h1></html>"
        )

        assert profile_page_matches_person(soup, "Ada Lovelace") is False


# --- Additive contact provenance (W7a) ---------------------------------------

class TestContactProvenance:
    """Provenance is extra information, never a gate: a person spec without
    hints — listing-supplied email, un-migrated collector, legacy record —
    normalizes exactly as before and KEEPS its email."""

    def test_email_without_provenance_is_first_class(self):
        person = {"name": "Jane Doe", "url": "https://x/p/jane",
                  "title": "Professor", "email": "jdoe@berkeley.edu"}
        opp = normalize_faculty(person, _CONFIG)
        assert opp["contact_email"] == "jdoe@berkeley.edu"
        assert "email_source" not in opp["metadata"]
        assert "verification_scope" not in opp["metadata"]

    def test_hints_copied_into_metadata(self):
        person = {"name": "Jane Doe", "url": "https://x/p/jane",
                  "title": "Professor", "email": "jdoe@berkeley.edu",
                  "_email_source": "profile_page", "_verification_scope": "profile"}
        opp = normalize_faculty(person, _CONFIG)
        assert opp["contact_email"] == "jdoe@berkeley.edu"
        assert opp["metadata"]["email_source"] == "profile_page"
        assert opp["metadata"]["verification_scope"] == "profile"

    def test_email_source_not_stamped_without_email(self):
        person = {"name": "Jane Doe", "url": "https://x/p/jane",
                  "title": "Professor", "_email_source": "profile_page"}
        opp = normalize_faculty(person, _CONFIG)
        assert opp["contact_email"] is None
        assert "email_source" not in opp["metadata"]

    def test_clear_contact_claim_drops_stale_provenance(self):
        from src.collectors.ucb_common import clear_contact_claim
        opp = {"contact_email": "shared@berkeley.edu",
               "metadata": {"email_source": "profile_page", "faculty_title": "Professor"}}
        clear_contact_claim(opp)
        assert opp["contact_email"] is None
        assert "email_source" not in opp["metadata"]
        assert opp["metadata"]["faculty_title"] == "Professor"  # rest untouched

    def test_nulling_paths_clear_provenance(self):
        from src.collectors.ucb_common import (
            _null_shared_contact_emails,
            _null_unit_mailbox_emails,
        )
        opps = [
            {"source": "ucb_tdps_faculty", "source_type": "faculty_research",
             "pi_name": "Alice A", "contact_email": "tdps@berkeley.edu",
             "metadata": {"email_source": "profile_page"}},
            {"source": "ucb_tdps_faculty", "source_type": "faculty_research",
             "pi_name": "Bob B", "contact_email": "tdps@berkeley.edu",
             "metadata": {}},
            {"source": "ucb_music_faculty", "source_type": "faculty_research",
             "pi_name": "Carol C", "contact_email": "office@music.berkeley.edu",
             "metadata": {"email_source": "profile_page"}},
        ]
        assert _null_shared_contact_emails(opps) == 2
        assert _null_unit_mailbox_emails(opps) == 1
        assert all(o["contact_email"] is None for o in opps)
        assert all("email_source" not in o["metadata"] for o in opps)


# ---------------------------------------------------------------------------
# Site chrome is not a wall. Same failure family as the Case Western
# "(login required)" aside: a real page thrown away because a word appeared
# somewhere that was never the page's answer.
# ---------------------------------------------------------------------------

class TestChromeIsNotAWall:
    def _soup(self, html):
        from bs4 import BeautifulSoup
        return BeautifulSoup(html, "html.parser")

    # Texas A&M's education directory, reduced to its shape: a compact profile
    # whose nav says "login" and whose footer says "Logout".
    _TAMU = """
      <html><body>
        <nav>home directory education.tamu mycehd help login</nav>
        <div class="full_name">Sandra Acosta</div>
        <div style="font-size: 120%">Associate Professor</div>
        <div>Educational Psychology</div>
        <a href="mailto:sacosta@tamu.edu">sacosta@tamu.edu</a>
        <footer>&copy; 2026 College of Education. Logout | TAMU</footer>
      </body></html>
    """

    def test_a_nav_bar_login_link_does_not_condemn_a_real_profile(self):
        from src.collectors.ucb_common import profile_page_is_denial
        assert profile_page_is_denial(self._soup(self._TAMU)) is False

    def test_that_profile_still_verifies_its_person(self):
        from src.collectors.ucb_common import profile_page_matches_person
        assert profile_page_matches_person(
            self._soup(self._TAMU), "Sandra Acosta",
            identity_selectors=".full_name") is True

    def test_a_real_login_wall_in_the_content_still_blocks(self):
        """The rule keeps the job it was written for."""
        from src.collectors.ucb_common import profile_page_is_denial
        wall = self._soup(
            "<html><body><nav>home</nav>"
            "<h1>Sign in</h1><p>Please sign in to continue.</p>"
            "</body></html>")
        assert profile_page_is_denial(wall) is True

    def test_a_login_wall_whose_only_text_is_chrome_shaped_still_blocks(self):
        """Stripping chrome must not empty a page into looking innocent.

        An empty body is itself a denial, so a page that is nothing but a nav
        is refused rather than waved through.
        """
        from src.collectors.ucb_common import profile_page_is_denial
        assert profile_page_is_denial(
            self._soup("<html><body><nav>Log in</nav></body></html>")) is True

    def test_a_title_that_says_log_in_still_blocks(self):
        from src.collectors.ucb_common import profile_page_is_denial
        assert profile_page_is_denial(self._soup(
            "<html><head><title>Log in required</title></head>"
            "<body><p>" + ("filler content. " * 120) + "</p></body></html>",
        )) is True

    def test_a_denial_message_inside_the_content_still_blocks(self):
        from src.collectors.ucb_common import profile_page_is_denial
        assert profile_page_is_denial(self._soup(
            "<html><body><nav>home</nav>"
            "<p>Access denied. You do not have permission to view this page.</p>"
            "</body></html>")) is True

    def test_a_page_with_no_chrome_reads_exactly_as_before(self):
        from src.collectors.ucb_common import profile_page_is_denial
        plain = self._soup(
            "<html><body><h1>Jane Roe</h1><p>Professor of Physics. "
            + ("Research in condensed matter. " * 60) + "</p></body></html>")
        assert profile_page_is_denial(plain) is False


def test_profile_email_prefers_berkeley_over_a_lookalike_domain():
    from bs4 import BeautifulSoup

    from src.collectors.ucb_common import extract_email_from_profile

    soup = BeautifulSoup(
        '<a href="mailto:pi@notberkeley.edu">a</a> <a href="mailto:pi@eecs.berkeley.edu">b</a>',
        "html.parser",
    )
    assert extract_email_from_profile(soup, {}) == "pi@eecs.berkeley.edu"


# --- a plain request before a render ----------------------------------------

# conftest gives every test a stub for it; this is the function itself.
_real_plain_answer = ucb_common._plain_answer

_CLOUDFLARE_SHELL = ("<html><head><title>Just a moment...</title></head><body>"
                     "<script src='/cdn-cgi/challenge-platform/h/b/orchestrate/chl_page/v1'></script></body></html>")
_AWS_WAF_SCRIPT = "<script src='https://0123456789ab.fedcba987654.us-east-1.token.awswaf.com/0123456789ab/challenge.js'></script>"
_AWS_WAF_SHELL = ("<html><head><title></title><script>window.awsWafCookieDomainList = [];</script>" + _AWS_WAF_SCRIPT
                  + "</head><body><div id='challenge-container'></div><noscript>JavaScript is disabled.</noscript></body></html>")
# A served page that loads AWS WAF's script for its own forms.
_AWS_WAF_INTEGRATED = ("<html><head><title>Faculty</title>" + _AWS_WAF_SCRIPT + "</head><body><h1>Faculty</h1>"
                       "<div class='person'>Alex Example</div></body></html>")
_ANUBIS_SHELL = ("<html><head><title>Checking your browser</title>"
                 "<script id='anubis_challenge' type='application/json'>{}</script></head><body></body></html>")
_ANUBIS_TITLE = "<html><head><title>Making sure you're not a bot!</title></head><body><main></main></body></html>"
_ANUBIS_CURLY = _ANUBIS_TITLE.replace("'", "\u2019")
_ORDINARY = ("<html><head><title>Faculty</title><script src='/assets/app.js'></script></head>"
             "<body><p>Our site is protected by awswaf.com rules; just a moment of reading.</p></body></html>")


class _Plain:
    def __init__(self, status, headers=None, body=""):
        self.status_code, self.headers, self.content = status, headers or {}, body.encode()


class TestChallengeToAStepsOwnRequests:
    PAGE = "https://people.example.edu/a"

    @staticmethod
    def _answer(status, headers, body="", url=PAGE):
        answer = _Plain(status, headers, body)
        answer.url = url
        return answer

    @pytest.mark.parametrize("status, headers, body, reason", [
        (403, {"cf-mitigated": "challenge"}, "", "http_403"),
        (405, {"x-amzn-waf-action": "captcha"}, "", "challenge_page"),
        (202, {"x-amzn-waf-action": "challenge"}, "", "challenge_page"),
        (200, {}, _CLOUDFLARE_SHELL, "challenge_page"),
        (200, {}, _ANUBIS_SHELL, "challenge_page"),
        (403, {}, _CLOUDFLARE_SHELL, "http_403"),
        (403, {}, "Forbidden", None),
        (401, {}, "", None),
        (404, {}, _ORDINARY, None),
        (200, {}, _ORDINARY, None),
        (200, {}, _AWS_WAF_INTEGRATED, None),
        (200, {}, "<script src='/cdn-cgi/challenge-platform/scripts/jsd/main.js'></script><h1>Faculty</h1>", None),
    ])
    def test_three_challenges_in_a_row_close_their_host_for_the_step_that_got_them(self, status, headers, body, reason):
        for n in range(3):
            assert ucb_common.challenged("contact", "https://people.example.edu/b") is None
            assert ucb_common.note_challenge("contact", self._answer(status, headers, body, self.PAGE + str(n))) == reason
        assert ucb_common.challenged("contact", "https://PEOPLE.example.edu/b") == reason
        assert ucb_common.challenged("condition", self.PAGE) is None
        assert ucb_common.challenged("contact", "https://www.example.edu/a") is None
        # The gate before a browser keeps its own record.
        assert not ucb_common._plain_answers and not ucb_common._page_refusals

    def test_one_page_is_counted_once_and_a_served_one_starts_the_count_again(self):
        challenge = {"x-amzn-waf-action": "challenge"}
        for page in ("a", "a", "a", "b"):
            ucb_common.note_challenge("contact", self._answer(202, challenge, url=self.PAGE + page))
        assert ucb_common.challenged("contact", self.PAGE) is None
        # Judged by its headers alone, an answer does not say that its page was served.
        ucb_common.note_challenge("contact", self._answer(200, {}, _ORDINARY), text=False)
        ucb_common.note_challenge("contact", self._answer(202, challenge, url=self.PAGE + "c"))
        assert ucb_common.challenged("contact", self.PAGE) == "challenge_page"
        ucb_common.note_challenge("contact", self._answer(200, {}, _ORDINARY))
        assert ucb_common.challenged("contact", self.PAGE) is None

    @pytest.mark.parametrize("title, challenge", [
        ("Just a moment...", True), ("Just a moment\u2026", True), ("Attention Required! | Cloudflare", True),
        ("CrowdSec Challenge", True), ("Just a Moment: Time Perception Lab", False),
        ("Attention Required: Cognitive Load in Classrooms", False), ("Jordan Sample | CrowdSec Challenge Team", False),
    ])
    def test_only_the_whole_title_of_a_challenge_says_so(self, title, challenge):
        assert bool(ucb_common.note_challenge("contact", self._answer(200, {}, f"<title>{title}</title>"))) is challenge

    def test_a_link_that_is_no_address_has_no_host(self):
        assert ucb_common.challenged("contact", "http://[bad/people/x") is None

    def test_the_host_is_the_one_that_answered(self):
        for n in range(3):
            ucb_common.note_challenge("contact", self._answer(
                202, {"x-amzn-waf-action": "challenge"}, url=f"https://SSO.example.edu/start{n}"))
        assert ucb_common.challenged("contact", "https://sso.example.edu/x") == "challenge_page"
        assert ucb_common.challenged("contact", self.PAGE) is None

    def test_an_answer_whose_body_was_not_read_is_judged_by_its_headers(self):
        class Unread:
            status_code, headers, url = 200, {}, self.PAGE

            @property
            def content(self):
                pytest.fail("the body was read past the caller's byte limit")

        assert ucb_common.note_challenge("condition", Unread(), text=False) is None


class TestPlainRequestBeforeARender:
    @pytest.mark.parametrize("html, challenge", [
        (_CLOUDFLARE_SHELL, True), (_AWS_WAF_SHELL, True), (_ANUBIS_SHELL, True), (_ANUBIS_TITLE, True),
        (_ANUBIS_CURLY, True), (_ORDINARY, False), (_AWS_WAF_INTEGRATED, False),
    ], ids=["cloudflare", "aws-waf", "anubis by its script", "anubis by its title",
            "anubis by its title, typeset apostrophe", "ordinary page", "served page with the aws-waf script"])
    def test_a_challenge_page_is_told_from_content(self, html, challenge):
        assert ucb_common.challenge_page(BeautifulSoup(html, "html.parser")) is challenge

    @pytest.mark.parametrize("status, headers, reason", [
        (403, {}, "http_403"),
        (401, {}, "http_401"),
        (200, {"cf-mitigated": "challenge"}, "challenge_page"),
        (202, {"x-amzn-waf-action": "challenge"}, "challenge_page"),
        (405, {"x-amzn-waf-action": "captcha"}, "challenge_page"),
        (200, {}, None), (202, {}, None), (404, {}, None), (429, {}, None), (503, {}, None),
        (200, {"x-amzn-waf-action": "allow"}, None),
    ])
    def test_a_refusal_is_read_off_the_status_and_headers(self, status, headers, reason):
        assert ucb_common.refusal_headers(status, headers) == reason

    @staticmethod
    def _answers(monkeypatch, answer):
        asked = []
        monkeypatch.setattr(ucb_common, "_plain_answer", lambda url: asked.append(url) or answer)
        return asked

    @pytest.mark.parametrize("answer, reason", [
        (_Plain(403, {"cf-mitigated": "challenge"}, _CLOUDFLARE_SHELL), "http_403"),
        (_Plain(202, {"x-amzn-waf-action": "challenge"}, _AWS_WAF_SHELL), "challenge_page"),
        (_Plain(200, {}, _CLOUDFLARE_SHELL), "challenge_page"),
        (_Plain(202, {}, _AWS_WAF_SHELL), "challenge_page"),
        (_Plain(200, {}, _ORDINARY), None),
        (_Plain(404, {}, _ORDINARY), None),
        (_Plain(503, {}, ""), None),
    ])
    def test_a_host_answers_once_a_run(self, monkeypatch, answer, reason):
        asked = self._answers(monkeypatch, answer)
        assert ucb_common.plain_request_refused("https://people.example.edu/faculty") == reason
        assert ucb_common.plain_request_refused("https://people.example.edu/faculty/page/2") == reason
        assert asked == ["https://people.example.edu/faculty"]
        # Another host is its own question.
        ucb_common.plain_request_refused("https://www.example.edu/faculty")
        assert asked[1:] == ["https://www.example.edu/faculty"]

    def test_a_bare_403_is_one_pages_answer_until_a_second_page_gets_one(self, monkeypatch):
        asked = self._answers(monkeypatch, _Plain(403, {}, "Forbidden"))
        first, second, third = (f"https://people.example.edu/{page}" for page in "abc")
        assert ucb_common.plain_request_refused(first) == "http_403"
        ucb_common.remember_refusal(first, "http_403", challenge=False)  # the same page twice is still one page
        assert ucb_common.plain_request_refused(first) == "http_403" and asked == [first], "a page is asked once"
        # One forbidden page does not speak for the host: the next is its own question.
        assert ucb_common.plain_request_refused(second) == "http_403" and asked == [first, second]
        assert ucb_common.plain_request_refused(third) == "http_403" and asked == [first, second]

    def test_one_forbidden_page_on_a_host_that_serves_the_rest(self, monkeypatch):
        closed, served = "https://people.example.edu/private", "https://people.example.edu/faculty"
        asked = []

        def answer(url):
            asked.append(url)
            return _Plain(403, {}, "Forbidden") if url == closed else _Plain(200, {}, _ORDINARY)

        monkeypatch.setattr(ucb_common, "_plain_answer", answer)
        assert ucb_common.plain_request_refused(closed) == "http_403"
        assert ucb_common.plain_request_refused(served) is None
        assert ucb_common.plain_request_refused(closed) == "http_403"
        assert ucb_common.plain_request_refused(served + "/page/2") is None
        assert asked == [closed, served]

    def test_a_refusal_the_browser_met_is_the_pages_on_a_host_that_has_served(self, monkeypatch):
        asked = self._answers(monkeypatch, _Plain(200, {}, _ORDINARY))
        first, second, third, fourth = (f"https://people.example.edu/{page}" for page in "abcd")
        assert ucb_common.plain_request_refused(first) is None
        ucb_common.remember_refusal(first, "http_403", challenge=False)
        assert ucb_common.plain_request_refused(first) == "http_403" and ucb_common.plain_request_refused(second) is None
        ucb_common.remember_refusal(second, "http_403", challenge=False)
        assert ucb_common.plain_request_refused(second) == "http_403"
        assert ucb_common.plain_request_refused(third) is None, "two dead links do not close a site that is being read"
        # A challenge is the host's answer at once, whatever it served before.
        ucb_common.remember_refusal(third, "challenge_page", challenge=True)
        assert ucb_common.plain_request_refused(fourth) == "challenge_page"
        assert asked == [first]

    def test_two_pages_refused_to_the_browser_close_a_host_that_has_served_nothing(self, monkeypatch):
        asked = self._answers(monkeypatch, None)
        first, second, third = (f"https://people.example.edu/{page}" for page in "abc")
        assert ucb_common.plain_request_refused(first) is None, "the plain request got no answer"
        ucb_common.remember_refusal(first, "http_403", challenge=False)
        ucb_common.remember_refusal(second, "http_403", challenge=False)
        assert ucb_common.plain_request_refused(third) == "http_403" and asked == [first]

    def test_no_answer_refuses_nothing_and_is_asked_again_once(self, monkeypatch):
        asked = self._answers(monkeypatch, None)
        for page in "abc":
            assert ucb_common.plain_request_refused(f"https://people.example.edu/{page}") is None
        # A host that drops plain requests does not cost each of its pages a timeout.
        assert asked == ["https://people.example.edu/a", "https://people.example.edu/b"]
        assert ucb_common.plain_request_refused("https://other.example.edu/a") is None
        assert asked[-1] == "https://other.example.edu/a"

    def test_a_large_page_is_not_parsed_for_a_challenge(self, monkeypatch):
        self._answers(monkeypatch, _Plain(200, {}, _CLOUDFLARE_SHELL + "<p>x</p>" * 10000))
        assert ucb_common.plain_request_refused("https://people.example.edu/faculty") is None

    def test_crowdsecs_page_is_a_challenge_whatever_its_size(self, monkeypatch):
        """It answers 200, without a header, with 320 KB (classics.ucla.edu, 2027-01-02)."""
        shell = "<!DOCTYPE html><html><head><title>CrowdSec Challenge</title><script>" + "x" * 320_000 + "</script></head></html>"
        self._answers(monkeypatch, _Plain(200, {}, shell))
        assert ucb_common.plain_request_refused("https://people.example.edu/faculty") == "challenge_page"
        posting = "<html><head><title>Research with the CrowdSec challenge data set</title></head><p>x</p></html>"
        self._answers(monkeypatch, _Plain(200, {}, posting))
        assert ucb_common.plain_request_refused("https://www.example.edu/faculty") is None

    def test_nothing_is_asked_of_a_shut_or_rate_limited_host(self, monkeypatch):
        asked = self._answers(monkeypatch, _Plain(200, {}, _ORDINARY))
        monkeypatch.setitem(ucb_common.ROBOTS_RULES, "people.example.edu", {"disallow": ("/",)})
        assert ucb_common.plain_request_refused("https://people.example.edu/faculty") == "robots_disallowed"
        monkeypatch.setattr(ucb_common, "_rate_limited_hosts", {"www.example.edu"})
        assert ucb_common.plain_request_refused("https://www.example.edu/faculty") == "rate_limit_circuit_open"
        assert asked == []

    def test_robots_and_the_rate_limit_are_named_before_a_remembered_refusal(self, monkeypatch):
        page = "https://people.example.edu/faculty"
        self._answers(monkeypatch, _Plain(403, {"cf-mitigated": "challenge"}, _CLOUDFLARE_SHELL))
        assert ucb_common.plain_request_refused(page) == "http_403"
        monkeypatch.setattr(ucb_common, "_rate_limited_hosts", {"people.example.edu"})
        assert ucb_common.plain_request_refused(page) == "rate_limit_circuit_open"
        monkeypatch.setitem(ucb_common.ROBOTS_RULES, "people.example.edu", {"disallow": ("/",)})
        assert ucb_common.plain_request_refused(page) == "robots_disallowed"

    def test_the_plain_request_is_one_request_with_the_collectors_headers(self, monkeypatch):
        sent = []

        def get(url, **kwargs):
            sent.append((url, kwargs))
            return _Plain(200, {}, _ORDINARY)

        monkeypatch.setattr(requests, "get", get)
        answer = _real_plain_answer("https://people.example.edu/faculty")
        assert answer.status_code == 200
        [(url, kwargs)] = sent
        assert url == "https://people.example.edu/faculty"
        assert kwargs["headers"] is ucb_common.HEADERS and kwargs["verify"] == ucb_common._ca_bundle()
        assert kwargs["timeout"] == ucb_common._TIMEOUT

    @pytest.mark.parametrize("error", [requests.exceptions.ConnectionError("no route"),
                                       requests.exceptions.Timeout("no answer in time")],
                             ids=["unreachable", "timeout"])
    def test_a_plain_request_that_gets_no_answer_is_none(self, monkeypatch, error):
        def get(url, **kwargs):
            raise error

        monkeypatch.setattr(requests, "get", get)
        assert _real_plain_answer("https://people.example.edu/faculty") is None

    def test_the_plain_request_takes_its_turn_under_the_hosts_crawl_delay(self, monkeypatch):
        host, slept = "people.example.edu", []
        answered = ucb_common.time.monotonic() - 3
        monkeypatch.setitem(ucb_common.HOST_CRAWL_DELAY, host, 10)
        monkeypatch.setitem(ucb_common._host_last_answer, host, answered)
        monkeypatch.setattr(ucb_common.time, "sleep", slept.append)
        monkeypatch.setattr(requests, "get", lambda url, **kwargs: _Plain(200, {}, _ORDINARY))

        assert _real_plain_answer(f"https://{host}/faculty").status_code == 200
        [wait] = slept
        assert 6 < wait <= 7
        assert ucb_common._host_last_answer[host] >= answered + 3, "its answer starts the next wait"
