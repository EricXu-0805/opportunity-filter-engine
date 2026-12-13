"""Stony Brook University faculty config (via the faculty_graph engine).

No WAF anywhere — every directory is server-rendered and fetchable with a
plain request (quirk: some /commcms/ paths 403 when a trailing slash is
APPENDED, so URLs are kept exactly as verified). Nine markup families across
29 departments, all selectors live-verified 2026-07-18:

* New OmniUpdate "dept-faculty-directory" theme (11 CAS/CEAS depts: AMS,
  Physics, Psychology, Geosciences, Biochem, Neurobiology, Sociology, English,
  History, Philosophy, Anthropology; since 2026-11 also ECE, MatSci, MechEng,
  WGSS and the College of Business, whose /commcms/ pages were retired — ECE
  and MechEng by group heading, WGSS and Business by tab, see the units).
  Cards carry name/profile-link/title AND
  a plain mailto on the listing, so no profile pass is needed. Grids are
  role-grouped: where ``h3.dept-faculty-directory__group-title`` headings
  exist (Physics ranks, Psychology areas, Sociology/History/Philosophy roles)
  a ``section_filter`` keeps the faculty grids; heading-less pages (AMS,
  Neurobiology, Biochem, English, Anthropology) are gated purely by the
  title-regex ladder. The ``__department`` tag is a clean research line on
  Physics (group tags), EcoEvo, English and Anthropology — wired as
  ``research`` there; elsewhere it is the unit name (skipped). Psychology
  cards carry NO title element (records default to "Professor"; its area
  grids are already faculty-only).

* Legacy commcms "person-wrapper" listing (Linguistics). Name, title
  (td.item-title) and mailto all on the listing; rank/degree/research are
  nested inside ``.views-field-value-5`` divs.

* "dept-people-profile" cards (BME and Technology and Society since 2026-11,
  Ecology and Evolution with its own tabbed variant): name, title and mailto
  on the listing; the footer links are lab sites, not profiles.

* Computer Science (since 2026-11): the same theme with one panel per
  faculty type, each named by its tab (``aria-labelledby``) rather than a
  heading — a ``tabs`` section filter keeps Core + Research Faculty
  (affiliated/emeritus/memoriam panels never parsed). Cards link personal
  sites and carry the mailto and an "Interests:" line on the listing.

* commcms "bio-list" (Political Science):
  ``li.equal-height-col`` cards with ``a.name`` and rank in the first
  ``.bio span.title``/``span.summary-1``. PolSci's summary-2 is
  office+mailto (wired as the email selector instead).

* Chemistry section pages (faculty_sections/Core%20Faculty): simple col-3
  cards, name link → faculty_profiles/*.php, rank in a styled span. No
  research on listing and profile research is prose (poison) — mailto-only
  profile_enrich.

* SoMAS "div.person" (Marine Sciences, Atmospheric Sciences, Sustainability
  divisions): name/title/italic research line/mailto all on the listing;
  name links open researchconnect.stonybrook.edu (Elsevier Pure) person
  pages — a future keyword-enrichment path like Illinois Experts.

* Civil Engineering one-off: hand-rolled inline-styled flex cards inside
  ``main.sbu-dept-main``; h3>a name → core-faculty-profiles/*.html, first
  <p> is the rank. Mailto on profiles → profile_enrich.

* Economics faculty.php: one <p> per person holding the _bios/ name link,
  rank, degree and a labelled "Research Interests:" keyword line —
  ``title_re`` + ``research_re_text`` extract from the block text.

* Math's hand-rolled table (math.stonybrook.edu/faculty): one
  paper-noise-styled div per person, name in <big>, everything else one
  text blob in the details td — ``title_strip_after`` cuts the rank ahead
  of the "Ph.D. in YYYY"/"Arrived at"/"Office:" tail, mailto on the
  listing, research via a bounded "Research Interests:" text regex.

* College of Business: the directory theme with an "All" tab and one tab
  per area; the title ladder keeps the professorial ranks. The card's mailto
  is not read (it leaves the number out of a numbered address); the address
  comes from each person's page.

Single source ("sbu_faculty"); department rides each record, ids namespaced
by department short-code.

Deferred (from the 2026-07-18 recon):
* Renaissance School of Medicine + School of Dental Medicine — large
  clinical schools with per-dept subsites, not probed (big med = defer).
* Schools of Nursing / Health Professions / Social Welfare — /commcms slugs
  404; directories live in a separate health-sciences IA, not located.
* Pharmacological Sciences — guessed slugs 404 (likely under RSOM).
* School of Communication and Journalism — fac-staff stub has zero
  server-rendered faculty; /commcms/journalism/people/faculty returns 500.
* Music — bare link list (~137 mixed faculty/staff links, no titles);
  Art — one-off tab markup with name+title+email concatenated; Theatre
  Arts / Africana Studies / Asian & Asian American Studies / Hispanic — no
  parseable directory found (403/404/prose only).
* Chemistry non-core sections — faculty_sections/<Group> URL scheme exists
  but other group names not enumerated; Core Faculty (37) verified.
* Laufer Center — laufercenter.stonybrook.edu 403s curl.
* BME program faculty (program.php, joint appointments) — core.php only.
"""

from __future__ import annotations

from .. import faculty_graph

# ---- New OmniUpdate "dept-faculty-directory" theme -------------------------
_DEPTDIR_SELECTORS = {
    "card": "article.dept-faculty-directory__card",
    "name": "span.dept-faculty-directory__name",
    "link": "a.dept-faculty-directory__profile-link",
    "title": "p.dept-faculty-directory__title",
    "email": "a.dept-faculty-directory__contact-link--email",
}

# Titled ladder gate for role-mixed grids: keep professorial ranks, lecturers
# and chairs; drop emeriti/adjunct/visiting/affiliates/instructional staff.
# Staff and student cards fail the require side (admin/coordinator/PhD titles).
_LADDER = {
    "require": r"\bprofessor\b|\blecturer\b|\bchair\b",
    "drop": r"emerit|adjunct|visiting|affiliat|in memoriam|instructional",
}

# Rosters that are already faculty-only (role-scoped page/tab/section): keep
# everyone except emeriti/adjunct stragglers.
_LADDER_LIGHT = {"drop": r"emerit|adjunct|visiting|affiliat|in memoriam"}

# Shared mailto profile pass for families whose listing has no email (a
# handful of profile fetches per dept; OFE_ENRICH_PROFILES-gated).
_MAILTO_ENRICH = {
    "email_selector": "a[href^='mailto:']",
    "email_drop": r"^[^@]*$|info@|department@|admin@|office@|collegeofbusiness@",
    "throttle": 0.2,
}


def _deptdir(short: str, name: str, majors: list[str], url: str, *,
             section: dict | None = None, research: bool = False,
             ladder: dict = _LADDER, enrich: bool | dict = False,
             selectors: dict | None = None) -> dict:
    """A department on the new dept-faculty-directory theme.

    ``enrich`` turns on the mailto profile pass for the three depts whose
    LISTING cards omit the contact link (English, Biochem, Neurobiology) —
    their profile pages publish a clean personal mailto (verified live). A
    dict is the unit's own pass (WGSS reads it on every run). ``selectors``
    are the unit's own, over the theme's.
    """
    sel = {**_DEPTDIR_SELECTORS, **(selectors or {})}
    if research:
        # Physics/EcoEvo/English/Anthropology fill the __department tag with a
        # research-group/areas line (elsewhere it's the unit name — skipped).
        sel["research"] = "p.dept-faculty-directory__department"
    scrape: dict = {"url": url, "selectors": sel, "ladder_filter": ladder}
    if section:
        scrape["section_filter"] = {"heading": "h3", **section}
    if enrich:
        scrape["profile_enrich"] = enrich if isinstance(enrich, dict) else _MAILTO_ENRICH
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url, "scrape": scrape}


# ---- Legacy commcms "person-wrapper" family --------------------------------
_COMMCMS_SELECTORS = {
    "card": "div.person-wrapper",
    "name": ".data p strong",
    "title": "td.item-title",
    "email": ".data a[href^='mailto:']",
}


def _commcms(short: str, name: str, majors: list[str], url: str,
             **scrape_extra) -> dict:
    """A core-faculty page on the legacy commcms person-wrapper markup.

    No link selector by default: records key on the listing mailto and point
    at the directory.
    """
    sel = {**_COMMCMS_SELECTORS, **scrape_extra.pop("selectors", {})}
    scrape = {"url": url, "selectors": sel, "ladder_filter": _LADDER_LIGHT,
              **scrape_extra}
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url, "scrape": scrape}


# ---- "dept-people-profile" theme (BME, Technology and Society) --------------
_PEOPLE_SELECTORS = {
    "card": "div.dept-people-profile-card",
    "name": "p.dept-people-profile-card-name",
    "title": "p.dept-people-profile-card-title",
    "email": "p.dept-people-profile-card-email a[href^='mailto:']",
}


def _people(short: str, name: str, majors: list[str], url: str, *,
            selectors: dict | None = None) -> dict:
    """A faculty page on the dept-people-profile cards.

    No link selector: the cards link lab sites and LinkedIn, not a profile, so
    records point at the directory.
    """
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url,
            "scrape": {"url": url, "selectors": {**_PEOPLE_SELECTORS, **(selectors or {})},
                       "ladder_filter": _LADDER_LIGHT}}


# ---- commcms "bio-list" family (polisci) ------------------------------------
# Rank lives in span.title or the first span.summary-1; the grouped selector
# returns whichever comes first in the card.
_BIO_SELECTORS = {
    "card": "li.equal-height-col",
    "name": "a.name",
    "name_strip": r"^\s*Dr\.?\s+",
    "link": "a.name",
    "title": ".bio span.title, .bio span.summary-1",
}


def _bio(short: str, name: str, majors: list[str], url: str, *,
         research: bool = True, listing_email: bool = False) -> dict:
    """A department on the commcms bio-list markup."""
    sel = dict(_BIO_SELECTORS)
    if research:
        sel["research"] = ".bio .summary-2"
    if listing_email:
        # PolSci's summary-2 is office + mailto, not research.
        sel["email"] = ".bio .summary-2 a[href^='mailto:']"
    scrape: dict = {"url": url, "selectors": sel, "ladder_filter": _LADDER_LIGHT}
    if not listing_email:
        scrape["profile_enrich"] = _MAILTO_ENRICH
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url, "scrape": scrape}


# ---- SoMAS "div.person" family ---------------------------------------------
# Marine Sciences wraps the name in .peoplename, Atmospheric Sciences in
# .peoplephoto, and Sustainability in a CLASSLESS div — but the name link is
# always the strong-wrapped researchconnect (Elsevier Pure) anchor.
_SOMAS_SELECTORS = {
    "card": "div.person",
    "name": ".peoplename, .peoplephoto, strong a[href*='researchconnect']",
    "link": ".peoplename a, .peoplephoto a, strong a[href*='researchconnect']",
    "title": ".jobtitle",
    "email": ".peopleemail a[href^='mailto:']",
    "research": ".research em",
}


def _somas(short: str, name: str, majors: list[str], slug: str) -> dict:
    """A SoMAS division people page (profile links = researchconnect Pure)."""
    url = f"https://www.stonybrook.edu/{slug}/people.html"
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url,
            "scrape": {"url": url, "selectors": _SOMAS_SELECTORS,
                       "ladder_filter": {
                           "require": r"\bprofessor\b|\blecturer\b|\bchair\b",
                           "drop": r"emerit|adjunct|visiting|scientist",
                       }}}


_CS_URL = "https://www.cs.stonybrook.edu/people/faculty"
_ECE_URL = "https://www.stonybrook.edu/electrical/faculty/faculty-directory.html"
_CHEM_URL = ("https://www.stonybrook.edu/commcms/chemistry/people/"
             "faculty_sections/Core%20Faculty")
_CIV_URL = "https://www.stonybrook.edu/civileng/faculty/core-faculty.html"
_ECON_URL = "https://www.stonybrook.edu/commcms/economics/people/faculty.php"
_MATH_URL = "https://www.math.stonybrook.edu/faculty"
_BUS_URL = ("https://www.stonybrook.edu/business/faculty-research/"
            "faculty-directory/index.html")

SCHOOL: dict = {
    "school_slug": "sbu",
    "source": "sbu_faculty",
    "organization": "Stony Brook University",
    "location": "Stony Brook, NY",
    "id_prefix": "sbu",
    "audience": "unknown",
    "work_auth_notes": (
        "External campus (Stony Brook University) — work authorization depends "
        "on the arrangement; ask the professor."
    ),
    "departments": [
        # ---- College of Engineering and Applied Sciences --------------------
        {
            "short": "CS", "name": "Department of Computer Science",
            "majors": ["Computer Science"],
            "directory_url": _CS_URL,
            # The 2026-11 page drops the initial this row was stored under.
            "id_names": {"Annie Liu": "Y. Annie Liu"},
            # Rank, address and interests are the roster card's words; its
            # link goes to a personal site the department does not write.
            "cite_directory": True,
            "scrape": {
                "url": _CS_URL,
                # One panel per faculty type, named by its tab: core + research
                # kept; affiliated/emeritus/memoriam panels are never read.
                "selectors": {**_DEPTDIR_SELECTORS,
                              "research_re": r"Interests:</strong>([^<]+)"},
                "section_filter": {"tabs": True,
                                   "include": r"^(?:core|research) faculty$"},
                "ladder_filter": _LADDER_LIGHT,
            },
        },
        {
            **_deptdir("ECE", "Department of Electrical and Computer Engineering",
                       ["Electrical Engineering", "Computer Engineering"], _ECE_URL,
                       section={"include": r"^(?:core|research)\s+faculty$"},
                       ladder=_LADDER_LIGHT),
            # Stored with the middle initials the 2026-11 directory omits.
            "id_names": {"Petar Djuric": "Petar M. Djuric",
                         "Thomas Robertazzi": "Thomas G. Robertazzi"},
        },
        _deptdir("AMS", "Department of Applied Mathematics and Statistics",
                 ["Applied Mathematics and Statistics", "Mathematics"],
                 "https://www.stonybrook.edu/ams/faculty/index.html",
                 ladder=_LADDER_LIGHT),
        _people("BME", "Department of Biomedical Engineering",
                ["Biomedical Engineering"],
                "https://www.stonybrook.edu/bme/faculty/"),
        {
            **_deptdir("MSCE", "Department of Materials Science and Chemical Engineering",
                       ["Materials Science", "Chemical and Molecular Engineering"],
                       "https://www.stonybrook.edu/matsci-chemeng/faculty/",
                       ladder=_LADDER_LIGHT,
                       # A professor Chemistry holds, listed here too: the
                       # card's mailto is the address the Chemistry row stores
                       # (2026-11-27 page). With that row's page as its link
                       # the card is left to it.
                       selectors={"reviewed_profile_links": {
                           ("https://www.stonybrook.edu/matsci-chemeng/faculty/esther_takeuchi.html",
                            "Esther Takeuchi"):
                               "https://www.stonybrook.edu/commcms/chemistry/people/"
                               "faculty_profiles/Takeuchi_Esther.php",
                       }}),
            # The 2026-11 directory spells these six names another way.
            "id_names": {"T. Venkatesh": "T.Venkatesh",
                         "Jonathan Sokolov": "Jon Sokolov",
                         "Yu-Chen Karen Chen-Wiegart": "Karen Chen-Wiegart",
                         "Anatoly Frenkel": "Anatoly I. Frenkel",
                         "Tadanori Koga": "Tad Koga",
                         "Rina Tannenbaum": "Rina (Irena) Tannenbaum"},
        },
        {
            **_deptdir("ME", "Department of Mechanical Engineering",
                       ["Mechanical Engineering"],
                       "https://www.stonybrook.edu/mechanical-engineering/people/faculty.html",
                       # Staff share the teaching group, so a rank is required.
                       section={"include": r"^(?:tenure-line|research) faculty$"
                                           r"|^teaching faculty"},
                       ladder={**_LADDER_LIGHT,
                               "require": r"\bprofessor\b|\blecturer\b"},
                       # Two cards give the address as @stonybrook.com. A card
                       # read without an address keeps the stored one.
                       selectors={"email": _DEPTDIR_SELECTORS["email"] + "[href$='.edu' i]"}),
            "id_names": {"Jeff Ge": "Q. Jeffrey Ge",
                         'P. Scott "Scott" Carney': "P. Scott Carney",
                         "Karina Torres-Castro": "Karina Torres Castro"},
        },
        {
            "short": "CIV", "name": "Department of Civil Engineering",
            "majors": ["Civil Engineering"],
            "directory_url": _CIV_URL,
            "scrape": {
                "url": _CIV_URL,
                "selectors": {
                    "card": "main.sbu-dept-main div[style*='flex: 1 1 260px']",
                    "name": "h3 a", "link": "h3 a", "title": "p",
                },
                "ladder_filter": _LADDER_LIGHT,
                "profile_enrich": _MAILTO_ENRICH,
            },
        },
        {
            **_people("EST", "Department of Technology and Society",
                      ["Technological Systems Management"],
                      "https://www.stonybrook.edu/dtas/faculty/",
                      # The card's line gives the degree and where it is
                      # from before the topics ("PhD, <university>; ...").
                      selectors={"name_strip": r",\s*PhD$",
                                 "research_re": (r'dept-people-profile-card-desc"[^>]*>\s*'
                                                 r"(?:Ph\.?D\b[^;<]*;)?(.*?)</p>")}),
            # Two lost a middle initial; the third surname is spelled the
            # other way round on the 2026-11 page.
            "id_names": {"Elizabeth Hewitt": "Elizabeth L. Hewitt",
                         "Kevin Moriarty": "Kevin M. Moriarty",
                         "Daniene Bryne": "Daniene Byrne"},
        },
        # ---- College of Arts and Sciences -----------------------------------
        {
            **_deptdir("PHY", "Department of Physics and Astronomy",
                       ["Physics", "Astronomy"],
                       "https://www.stonybrook.edu/physics/people/faculty.html",
                       section={"include": (r"^(?:assistant|associate|distinguished)\s+"
                                            r"professors$|^professors$|^lecturers$")},
                       research=True, ladder=_LADDER_LIGHT),
            "id_names": {"JoAnne Hewett": "JoAnne Hewitt",
                         "Chang Kee Jung": "Chang Jung"},
        },
        {
            "short": "CHEM", "name": "Department of Chemistry",
            "majors": ["Chemistry"],
            "directory_url": _CHEM_URL,
            "scrape": {
                "url": _CHEM_URL,
                "selectors": {
                    "card": ".layout-col.col-3",
                    "name": "a[href*='/people/faculty_profiles/']",
                    "link": "a[href*='/people/faculty_profiles/']",
                    "title": "span[style*='font-size']",
                },
                "ladder_filter": _LADDER_LIGHT,
                "profile_enrich": _MAILTO_ENRICH,
            },
        },
        {
            "short": "MATH", "name": "Department of Mathematics",
            "majors": ["Mathematics"],
            "directory_url": _MATH_URL,
            "scrape": {
                "url": _MATH_URL,
                "selectors": {
                    "card": "div[style*='paper-noise']",
                    "name": "big",
                    "link": "a[href*='/~']",
                    # The details td is one text blob starting with the rank —
                    # cut it ahead of the degree/arrival/contact tail.
                    "title": "td:nth-of-type(2)",
                    "title_strip_after": (r"\s*(?:(?:Ph|Ed|Sc)\.?\s?\.?\s?D|"
                                          r"D\.?\s?Phil|M\.A\.|B\.S\.|M\.S\.|"
                                          r"Arrived at|Office:|Email:|Phone:|"
                                          r"Mathematics Genealogy|Zoom)"),
                    "email": "a[href^='mailto:']",
                    "research_re_text": (r"Research Interests:\s*(.+?)"
                                         r"(?:\s*(?:PhD Students|Awards|"
                                         r"Address|Website)\s*:|$)"),
                },
                # "Milnor Lecturer, Institute for Mathematical Sciences" =
                # rotating IMS visitor positions, not permanent faculty.
                "ladder_filter": {
                    "require": r"\bprofessor\b|\blecturer\b",
                    "drop": (r"emerit|visiting|adjunct|postdoc|student"
                             r"|institute for mathematical"),
                },
            },
        },
        _deptdir("PSY", "Department of Psychology",
                 ["Psychology"],
                 "https://www.stonybrook.edu/psychology/people/faculty.html",
                 # Area grids (+ Lecturers) are faculty-only; cards carry no
                 # title element, so the section headings do all the gating.
                 section={"include": (r"^(?:clinical|integrative|cognitive|"
                                      r"social|lecturers)\b")},
                 ladder=_LADDER_LIGHT),
        _deptdir("ANTH", "Department of Anthropology", ["Anthropology"],
                 "https://www.stonybrook.edu/anthropology/faculty-and-staff/",
                 research=True),
        _deptdir("BCB", "Department of Biochemistry and Cell Biology",
                 ["Biochemistry", "Biology"],
                 "https://www.stonybrook.edu/biochem/people.html",
                 enrich=True,
                 # Faculty grids are heading-less; the student/postdoc grids
                 # DO carry group-title headings — excluded belt-and-suspenders
                 # on top of the professorial require gate.
                 section={"exclude": r"phd|master|postdoc|student"}),
        _deptdir("NEU", "Department of Neurobiology and Behavior",
                 ["Biology", "Neuroscience"],
                 "https://www.stonybrook.edu/neurobiology/people/faculty-directory.html",
                 enrich=True),
        {
            "short": "ECON", "name": "Department of Economics",
            "majors": ["Economics"],
            "directory_url": _ECON_URL,
            "scrape": {
                "url": _ECON_URL,
                # One <p> per person holding the _bios/ link; rank + labelled
                # research line extracted from the block text.
                "selectors": {
                    "card": "p",
                    "name": "a[href*='/people/_bios/']",
                    "link": "a[href*='/people/_bios/']",
                    "title_re": (r"\b((?:(?:Distinguished|Associate|Assistant|"
                                 r"Visiting|Adjunct|Research|Teaching)\s+)?"
                                 r"(?:Professor|Lecturer))\b"),
                    "research_re_text": r"Research Interests:\s*(.+)$",
                },
                "ladder_filter": _LADDER_LIGHT,
                "profile_enrich": _MAILTO_ENRICH,
            },
        },
        _deptdir("SOC", "Department of Sociology", ["Sociology"],
                 "https://www.stonybrook.edu/sociology/people/",
                 section={"include": r"^department leadership$|^faculty$"}),
        _deptdir("ENGL", "Department of English", ["English"],
                 "https://www.stonybrook.edu/english/people/",
                 research=True, enrich=True),
        _deptdir("HIST", "Department of History", ["History"],
                 "https://www.stonybrook.edu/history/people/",
                 section={"include": r"^department leadership$|^faculty$"}),
        _deptdir("PHIL", "Department of Philosophy", ["Philosophy"],
                 "https://www.stonybrook.edu/philosophy/people/",
                 section={"include": r"^faculty$|^leadership team$"}),
        _commcms("LIN", "Department of Linguistics", ["Linguistics"],
                 "https://linguistics.stonybrook.edu/people/faculty.php",
                 selectors={
                     # Rank/degree/research are nested views-field divs; the
                     # first inner div is the rank. The research line has no
                     # stable element (spans wrap arbitrary lines, incl. role
                     # lines) — not extracted, records land emailed but broad.
                     "title": ("td.item-title div.views-field-value-5 "
                               "div.views-field-value-5"),
                     "link": ".data a[href*='/faculty/']",
                 }),
        {
            **_deptdir("GEO", "Department of Geosciences", ["Geosciences"],
                       "https://www.stonybrook.edu/geosciences/people/faculty.html",
                       section={"include": r"^department faculty$"}),
            # The personal pages retain the initials omitted on the current cards.
            "profile_id_names": {
                "stonybrook.edu/geosciences/people/faculty_profiles/deanne-rogers.html":
                    ("Deanne Rogers", "A. Deanne Rogers"),
                "stonybrook.edu/geosciences/people/faculty_profiles/troy-rasbury.html":
                    ("Troy Rasbury", "E. Troy Rasbury"),
            },
        },
        _bio("POL", "Department of Political Science", ["Political Science"],
             "https://www.stonybrook.edu/commcms/polisci/people/faculty.php",
             research=False, listing_email=True),
        _deptdir("WGSS", "Department of Women's, Gender, and Sexuality Studies",
                 ["Women's, Gender, and Sexuality Studies"],
                 "https://www.stonybrook.edu/wgss/people/",
                 # The Faculty tab only; the cards carry no address. The tab
                 # also lists people Sociology, History and English hold, so
                 # the profile's address is read on every run, from the
                 # department's own pages only: it leaves each of them to
                 # that department's row.
                 section={"tabs": True, "include": r"^faculty$"},
                 ladder=_LADDER_LIGHT,
                 enrich={**_MAILTO_ENRICH, "always": True,
                         "profile_url_re": r"^https://www\.stonybrook\.edu/wgss/"},
                 # Five of them, four Sociology's and one History's: each
                 # one's profile here prints the address the other row stores
                 # (read 2026-12-03 and 2026-12-07). With that row's page as
                 # its link the card is left to it even in a run that cannot
                 # fetch the profile.
                 selectors={"reviewed_profile_links": {
                     ("https://www.stonybrook.edu/wgss/people/Angela-Jones.html", "Angela Jones"):
                         "https://www.stonybrook.edu/commcms/wgss/people/angelajones",
                     ("https://www.stonybrook.edu/wgss/people/Victoria-Hesford.html", "Victoria Hesford"):
                         "https://www.stonybrook.edu/commcms/wgss/people/victoriahesford.php",
                     ("https://www.stonybrook.edu/wgss/people/Manisha-Desai.html", "Manisha Desai"):
                         "https://www.stonybrook.edu/sociology/people/manisha-desai.html",
                     ("https://www.stonybrook.edu/wgss/people/Nancy-Hiemstra.html", "Nancy Hiemstra"):
                         "https://www.stonybrook.edu/commcms/wgss/people/nancyhiemstra",
                     ("https://www.stonybrook.edu/wgss/people/Cristina-Khan.html", "Cristina Khan"):
                         "https://www.stonybrook.edu/commcms/wgss/people/cristinakhan",
                 }}),
        # ---- School of Marine and Atmospheric Sciences ----------------------
        _somas("MAR", "Marine Sciences Division (SoMAS)",
               ["Marine Sciences", "Marine Vertebrate Biology"],
               "marine-sciences"),
        _somas("ATM", "Atmospheric Sciences Division (SoMAS)",
               ["Atmospheric and Oceanic Sciences"], "atmospheric-sciences"),
        _somas("SUS", "Sustainability Studies Division (SoMAS)",
               ["Sustainability Studies", "Coastal Environmental Studies"],
               "sustainability-studies"),
        # ---- Ecology and Evolution (after the units its Program Faculty --------
        # belong to, so Anthropology and the SoMAS divisions read their own
        # people first; read first, EEB would take those cards from them).
        # It moved to the dept-people-profile theme in 2026-10: one tabbed page
        # whose Faculty tab holds the titled "Department Faculty" and "Program
        # Faculty" groups. The emeritus, student and postdoc tabs carry no
        # group title, so only cards in a titled panel are read and the staff
        # groups are left out by title. A card's profile is its "View Profile"
        # link; the other links are lab sites.
        {
            "short": "EEB", "name": "Department of Ecology and Evolution",
            "majors": ["Biology", "Ecology and Evolution"],
            "directory_url": "https://www.stonybrook.edu/ecoevo/people/faculty/",
            "scrape": {
                "url": "https://www.stonybrook.edu/ecoevo/people/faculty/",
                "selectors": {
                    "card": "div.dtib-panel:has(h2.dept-people-profile-group-title) "
                            "div.dept-people-profile-card",
                    "name": "p.dept-people-profile-card-name",
                    "link": "a.dept-people-profile-card-link:-soup-contains('View Profile')",
                    "title": "p.dept-people-profile-card-title",
                    "email": "p.dept-people-profile-card-email a[href^='mailto:']",
                    "research": "p.dept-people-profile-card-desc",
                },
                "ladder_filter": _LADDER_LIGHT,
                "section_filter": {"heading": "h2",
                                   "exclude": r"administration|staff|student|emerit|postdoc"},
            },
            # Stored before the page wrote the surname with its cedilla.
            "id_names": {"H. Resit Akçakaya": "H. Resit Akcakaya"},
        },
        # ---- College of Business --------------------------------------------
        {
            "short": "BUS", "name": "College of Business",
            "majors": ["Business Management", "Accounting", "Finance"],
            "directory_url": _BUS_URL,
            # The second was stored under the given name the address now carries.
            "id_names": {"Wencui (Wen) Han": "Wencui Han", "Qian Feng": "Cecilia Feng"},
            "scrape": {
                "url": _BUS_URL,
                # The "All" tab lists everyone once; the area tabs repeat them.
                # The card's mailto is not read: for two people with a
                # numbered address it leaves the number out, and their own
                # page prints the numbered one. Each address is read from
                # the person's page, on every run.
                "selectors": {
                    **{k: v for k, v in _DEPTDIR_SELECTORS.items() if k != "email"},
                    # Four professors Economics and Political Science hold,
                    # listed here too: each card's mailto was the address the
                    # other department's row stores (2026-11-27 page). With
                    # that row's page as its link the card is left to it.
                    "reviewed_profile_links": {
                        ("https://www.stonybrook.edu/business/faculty-research/faculty-directory/sandro-brusco.html",
                         "Sandro Brusco"):
                            "https://www.stonybrook.edu/commcms/economics/people/_bios/BRUSCO.php",
                        ("https://www.stonybrook.edu/business/faculty-research/faculty-directory/yair-tauman.html",
                         "Yair Tauman"):
                            "https://www.stonybrook.edu/commcms/economics/people/_bios/TAUMAN.php",
                        ("https://www.stonybrook.edu/business/faculty-research/faculty-directory/andrew-delton.html",
                         "Andrew Delton"):
                            "https://www.stonybrook.edu/commcms/polisci/people/_faculty/Delton_Andrew.php",
                        ("https://www.stonybrook.edu/business/faculty-research/faculty-directory/danling-jiang.html",
                         "Danling Jiang"):
                            "https://www.stonybrook.edu/commcms/business/about/_faculty/profile/DanJiang",
                    },
                },
                "section_filter": {"tabs": True, "include": r"^all$"},
                "ladder_filter": {
                    "require": r"\bprofessor\b",
                    "drop": r"adjunct|emerit|visiting|lecturer|student",
                },
                "profile_enrich": {**_MAILTO_ENRICH, "always": True,
                                   "profile_url_re": r"^https://www\.stonybrook\.edu/business/"},
            },
        },
    ],
}


def fetch_and_normalize(deep: bool = True,
                        unit_ledger: dict | None = None) -> list[dict]:
    """Wrapper bound to SCHOOL so refresh_all can call it like a collector."""
    return faculty_graph.fetch_and_normalize(SCHOOL, deep=deep,
                                            unit_ledger=unit_ledger)


def merge_into_processed(opps: list[dict]):
    return faculty_graph.merge_into_processed(opps)
