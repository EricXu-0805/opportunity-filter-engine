"""Carnegie Mellon University faculty config (via the faculty_graph engine).

CMU's colleges run a handful of shared templates on the central www.cmu.edu
CMS plus a few departmental Drupal sites — all server-rendered, no WAF
(live-verified 2026-07-18):

  * **filterable cards** (central CMS "filterable directory"):
    ``div.filterable`` with ``h2 a`` name/profile link and the role taxonomy
    in a ``data-categories`` attribute. Statistics & Data Science, Philosophy,
    Social & Decision Sciences, Psychology (core-training-faculty via
    ``link_filter``), and BME (whose first ``<p>`` carries a real rank).
  * **MCS profile blocks** (math/chem/physics/bio): per-person ``div[id]``
    blocks — ``h2`` name, rank as loose text (``title_re``), inline
    ``mailto:`` Email button, relative ``.html`` profile link, and a
    "Research Areas:" line the keyword cleaner strips the label from.
  * **ECE bios grid**: ``div > h2 a[href*='bios/']`` cards with an ``h3``
    role line (administrative roles kept; special/adjunct/courtesy dropped).
  * **Engineering "bio" cards** (schema.org/Person markup): ``div.bio`` with
    ``p.bioname`` and the rank as the first ``ul.biometa li`` — MechE, ChemE,
    CEE, MSE, and EPP share it.
  * **SCS Drupal**: CSD's ``views-table`` rows ("Last, First" + rank text +
    inline ``mailto:``) and HCII's ``person-teaser`` cards (rank + email).
  * **SCS directory feed** (JSON, the whole school): LTI.

Single source ("cmu_faculty"); department rides each record's ``department``,
ids namespaced by short-code. Audience "unknown".

Deferred (tracked for a later pass): MLD + Robotics Institute + S3D
(client-rendered SCS directories), History/English (contact-block template
without profile links), Economics + Modern Languages (no static faculty
listing found), Heinz College and Tepper (JS directories), CFA schools
(Drama/Music/Art/Design/Architecture — nav-page or JS listings), INI.
"""

from __future__ import annotations

from .. import faculty_graph

_DROP = r"emerit"
# Loose-text rank recovery for blocks whose rank is not in its own element.
_TITLE_RE = (
    r"\b((?:University |Associate |Assistant |Visiting |Teaching |Special "
    r"|Adjunct |Research )*(?:Professor|Lecturer|Instructor)"
    r"(?:\s+(?:of|in)\s+[A-Za-z,&\- ]{3,50})?)"
)

# Central-CMS filterable directory cards (rank lives in data-categories only,
# so records default to "Professor" and the gated profile pass refines).
_FILTERABLE = {"card": "div.filterable", "name": "h2 a", "link": "h2 a"}


def _filt(short: str, name: str, majors: list[str], url: str, **extra) -> dict:
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url,
            "scrape": {"url": url, "selectors": _FILTERABLE, **extra}}


# MCS per-person profile blocks (math/chem/physics/bio). Math wraps each
# person in a div[id]; the other three use anonymous divs. Both legs require
# an inline mailto: so the site-header block (div#sitename, whose h2 is the
# college name) can never land as a phantom "Mellon College of Science" card.
# The second leg is a div whose own <p> holds the mailto: (divs up to sixteen
# deep, faculty_graph.at_each_depth).
_MCS_SELECTORS = {
    "card": ", ".join(["div[id]:has(> h2):has(a[href^='mailto:'])", *(
        f"{div}:has(> h2):has(a[href^='mailto:']:is({div} > p a))"
        for div in faculty_graph.at_each_depth("div", 16))]),
    "name": "h2",
    "link": "a[href$='.html']",
    "email": "a[href^='mailto:']",
    "research": "p:-soup-contains('Research Areas')",
    "title_re": _TITLE_RE,
}


def _mcs(short: str, name: str, majors: list[str], url: str) -> dict:
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url,
            "scrape": {"url": url, "selectors": _MCS_SELECTORS,
                       "ladder_filter": {"require": r"professor|lecturer|instructor",
                                         "drop": _DROP}}}


# College of Engineering shared "bio" card grid (schema.org/Person).
_ENG_SELECTORS = {
    "card": "div.bio",
    "name": "p.bioname",
    "link": "a[href*='bios/']",
    "title": "ul.biometa li",
}


def _eng(short: str, name: str, majors: list[str], url: str,
         enrich: dict | None = None, selectors: dict = _ENG_SELECTORS) -> dict:
    scrape = {"url": url, "selectors": selectors,
              "ladder_filter": {"require": r"professor|lecturer|instructor",
                                "drop": _DROP}}
    if enrich:
        scrape["profile_enrich"] = enrich
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url, "scrape": scrape}


# ---- Per-profile research enrichment (gated by OFE_ENRICH_PROFILES) ---------
# Research-only: the listings already land name/rank/email; these follow each
# faculty's own bio page to recover the research areas the directory cards omit.
# Three markup families across CMU's colleges.

# College of Engineering shared "bio" pages (MechE/ChemE/CEE/MSE) — tagged list.
_ENG_ENRICH = {
    "throttle": 0.3, "timeout": 8, "max_retries": 1,
    "research_items_selector": "ul.facultyBioInterests li",
}

# School of Computer Science profile pages (CSD/HCII) — taxonomy list/links.
_SCS_ENRICH = {
    "throttle": 0.3, "timeout": 8, "max_retries": 1,
    "research_items_selector": (
        "ul.research-areas li, "
        "h2:-soup-contains('Research Areas') + div a, "
        "h2:-soup-contains('Research Areas') + div li"),
}

# Dietrich central-CMS + BME (SDS/PHIL tagged list; PSY/SDSC/BME prose).
_CMS_ENRICH = {
    "throttle": 0.3, "timeout": 8, "max_retries": 1,
    "research_items_selector": (
        "div.content h2:-soup-contains('Areas of Research') + ul li, "
        "div.content h2:-soup-contains('Research') + ul li"),
    # Only labelled topic-list headings — a bare "Research" heading fronts a
    # biography paragraph on some Dietrich depts (SDSC), which comma-splits into
    # sentence-fragment junk, so it is deliberately excluded.
    "research_selector": (
        "div.content h2:-soup-contains('Areas of Expertise') + p, "
        "div.content h2:-soup-contains('Specific Research Interests') + p"),
}


SCHOOL: dict = {
    "school_slug": "cmu",
    "source": "cmu_faculty",
    "organization": "Carnegie Mellon University",
    "location": "Pittsburgh, PA",
    "id_prefix": "cmu",
    "audience": "unknown",
    "work_auth_notes": (
        "External campus (Carnegie Mellon University) — work authorization "
        "depends on the arrangement; ask the professor."
    ),
    "departments": [
        # ---- School of Computer Science ------------------------------------
        {"short": "CSD", "name": "Computer Science Department",
         "majors": ["Computer Science"],
         "directory_url": "https://csd.cmu.edu/people/faculty",
         "scrape": {"url": "https://csd.cmu.edu/people/faculty",
                    "selectors": {"card": "table tr",
                                  "name": "td.views-field-field-first-name a",
                                  "link": "td.views-field-field-first-name a",
                                  "email": "a[href^='mailto:']",
                                  "title_re": _TITLE_RE},
                    "name_flip": True,
                    "profile_enrich": _SCS_ENRICH,
                    "paginate": {"param": "page", "start": 1, "max": 8}}},
        {"short": "HCII", "name": "Human-Computer Interaction Institute",
         "majors": ["Human-Computer Interaction", "Computer Science"],
         "directory_url": "https://hcii.cmu.edu/people/faculty",
         "scrape": {"url": "https://hcii.cmu.edu/people/faculty",
                    "selectors": {"card": ".person-teaser",
                                  "name": ".faculty-content-heading h2 a",
                                  "link": ".faculty-content-heading h2 a",
                                  "title": "h3.faculty-content-heading-position",
                                  "email": "a[href^='mailto:']"},
                    "profile_enrich": _SCS_ENRICH}},
        # The institute's list is filled in by a script from two feeds: its own
        # index, which carries no names, and the School of Computer Science
        # directory read here, which gives name, rank, address and departments.
        {
            "short": "LTI", "name": "Language Technologies Institute",
            "majors": ["Language Technologies", "Computer Science",
                       "Natural Language Processing"],
            "directory_url": "https://lti.cmu.edu/people/faculty/",
            "json_dir": {
                "url": "https://www.cs.cmu.edu/directory/api/v1/all.json",
                "records_key": "data",
                "name_fields": ["n"], "title_field": "titl", "email_field": "em",
                "link_template": "https://www.cs.cmu.edu/directory/{id}",
                "filter_field": "dept", "filter_value": "Language Technologies Institute",
                "status_field": "aff", "status_value": "Faculty",
                "field_filters": [
                    # The first department is the home one; these three keep their people here.
                    {"field": "dept", "exclude": r"^\['(?:Computer Science Department|"
                     r"Human-Computer Interaction Institute|Psychology)'"},
                    # In memoriam (reviewed_faculty_profiles), still a professor in this feed.
                    {"field": "id", "exclude": r"^ah1z$"},
                ],
                "ladder_filter": {"drop": r"emerit|visit|special faculty"},
            },
            # The directory prints full names; these rows keep their stored ids.
            "id_names": {
                "Ralf D Brown": "Ralf Brown", "Robert E Frederking": "Robert Frederking",
                "Lorraine S Levin": "Lori Levin", "David R. Mortensen": "David Mortensen",
                "Eric H Nyberg III": "Eric Nyberg", "Bhiksha Raj Ramakrishnan": "Bhiksha Raj",
                "Carolyn P Rose": "Carolyn P. Rosé", "Alexander I Rudnicky": "Alexander Rudnicky",
                "Michael Ian Shamos": "Michael Shamos", "Eric Poe Xing": "Eric P. Xing",
                "William W Cohen": "William Cohen", "Matthew Robert Gormley": "Matt Gormley",
                "Tom M Mitchell": "Tom Mitchell", "Norman M Sadeh": "Norman Sadeh",
                "Richard M Stern Jr.": "Richard Stern",
            },
        },
        # ---- College of Engineering ----------------------------------------
        {"short": "ECE", "name": "Department of Electrical & Computer Engineering",
         "majors": ["Electrical Engineering", "Computer Engineering"],
         "directory_url": "https://www.ece.cmu.edu/directory/faculty.html",
         "scrape": {"url": "https://www.ece.cmu.edu/directory/faculty.html",
                    # The div whose own h2 holds the bio link (divs up to
                    # sixteen deep).
                    "selectors": {"card": ", ".join(
                                      f"{div}:has(a[href*='bios/']:is({div} > h2 a))"
                                      for div in faculty_graph.at_each_depth("div", 16)),
                                  "name": "h2 a", "link": "h2 a",
                                  "title": "h3"},
                    "ladder_filter": {"drop": r"emerit|adjunct|courtesy|special faculty"}}},
        _eng("MECHE", "Department of Mechanical Engineering",
             ["Mechanical Engineering"],
             "https://www.meche.engineering.cmu.edu/directory/index.html",
             enrich=_ENG_ENRICH),
        _eng("CHEME", "Department of Chemical Engineering",
             ["Chemical Engineering"],
             "https://www.cheme.engineering.cmu.edu/directory/index.html",
             enrich=_ENG_ENRICH),
        _eng("CEE", "Department of Civil & Environmental Engineering",
             ["Civil Engineering", "Environmental Engineering"],
             "https://www.cee.engineering.cmu.edu/directory/index.html",
             enrich=_ENG_ENRICH),
        _eng("MSE", "Department of Materials Science & Engineering",
             ["Materials Science & Engineering"],
             "https://www.materials.cmu.edu/directory/index.html",
             enrich=_ENG_ENRICH),
        _eng("EPP", "Department of Engineering & Public Policy",
             ["Engineering & Public Policy"],
             "https://www.cmu.edu/epp/people/faculty/index.html"),
        # BME's directory also lists other departments' professors as courtesy
        # faculty. The card's address is not read: BME comes before the Mellon
        # College units, so an archived courtesy row carrying it would be the
        # one emitted and the home department's live row would go unread.
        {
            **_eng("BME", "Department of Biomedical Engineering",
                   ["Biomedical Engineering"],
                   "https://bme.engineering.cmu.edu/directory/index.html",
                   enrich=_ENG_ENRICH,
                   # A courtesy card titled in Psychology for a person that
                   # department holds: with the Psychology page as its link
                   # the row is left to the stored one.
                   selectors={**_ENG_SELECTORS, "reviewed_profile_links": {
                       ("https://bme.engineering.cmu.edu/directory/bios/tsay-jonathan.html",
                        "Jonathan Tsay"):
                           "https://www.cmu.edu/dietrich/psychology/directory/core-training-faculty/jonathan-tsay.html",
                   }}),
            # The college directory drops the middle initials and nicknames
            # the department page printed; these rows keep their stored ids.
            "id_names": {
                "Phil Campbell": "Phil G. Campbell", "Steven Chase": "Steven M. Chase",
                "Tzahi Cohen-Karni": "Tzahi (Itzhaq) Cohen-Karni", "Keith Cook": "Keith E. Cook",
                "Adam Feinberg": "Adam W. Feinberg", "Michelle Li": "Michelle M. Li",
                "Tagbo H.R. Niepa": "Tagbo Herman Roland Niepa", "Xi Ren": "Xi (Charlie) Ren",
                "Matt Smith": "Matthew A. Smith", "Newell Washburn": "Newell R. Washburn",
                "Conrad Zapanta": "Conrad M. Zapanta", "Gary Fedder": "Gary K. Fedder",
                "Philip LeDuc": "Philip R. LeDuc", "Burak Ozdoganlar": "O. Burak Ozdoganlar",
                "Cameron Riviere": "Cameron N. Riviere", "James Schneider": "James W. Schneider",
                "Stefanie Sydlik": "Stefanie A. Sydlik", "Rebecca Taylor": "Rebecca E. Taylor",
                "Fatma Zeynep Temel": "Zeynep Temel", "Robert Tilton": "Robert D. Tilton",
                "Douglas Weber": "Douglas J. Weber", "Kathryn Whitehead": "Kathryn A. Whitehead",
                "Jessica Zhang": "Yongjie Jessica Zhang", "Sang Chalacheva": "P. Sang Chalacheva",
            },
        },
        # ---- Mellon College of Science --------------------------------------
        _mcs("MATH", "Department of Mathematical Sciences", ["Mathematics"],
             "https://www.cmu.edu/math/people/faculty/index.html"),
        _mcs("CHEM", "Department of Chemistry", ["Chemistry"],
             "https://www.cmu.edu/chemistry/people/faculty/index.html"),
        _mcs("PHYS", "Department of Physics", ["Physics"],
             "https://www.cmu.edu/physics/people/faculty/index.html"),
        _mcs("BIO", "Department of Biological Sciences", ["Biological Sciences"],
             "https://www.cmu.edu/bio/people/faculty/index.html"),
        # ---- Dietrich College ------------------------------------------------
        _filt("SDS", "Department of Statistics & Data Science",
              ["Statistics & Data Science", "Data Science"],
              "https://www.cmu.edu/dietrich/statistics-datascience/people/faculty/index.html",
              profile_enrich=_CMS_ENRICH),
        _filt("PSY", "Department of Psychology", ["Psychology", "Neuroscience"],
              "https://www.cmu.edu/dietrich/psychology/directory/index.html",
              link_filter=r"core-training-faculty/", profile_enrich=_CMS_ENRICH),
        _filt("PHIL", "Department of Philosophy", ["Philosophy", "Logic"],
              "https://www.cmu.edu/dietrich/philosophy/people/faculty/index.html",
              profile_enrich=_CMS_ENRICH),
        _filt("SDSC", "Department of Social & Decision Sciences",
              ["Social & Decision Sciences", "Behavioral Economics"],
              "https://www.cmu.edu/dietrich/sds/people/faculty/index.html",
              profile_enrich=_CMS_ENRICH),
    ],
}


def fetch_and_normalize(deep: bool = True,
                        unit_ledger: dict | None = None) -> list[dict]:
    """Wrapper bound to SCHOOL so refresh_all can call it like a collector."""
    return faculty_graph.fetch_and_normalize(SCHOOL, deep=deep,
                                            unit_ledger=unit_ledger)


def merge_into_processed(opps: list[dict]):
    return faculty_graph.merge_into_processed(opps)
