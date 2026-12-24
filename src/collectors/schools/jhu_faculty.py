"""Johns Hopkins University faculty config (via the faculty_graph engine).

The Krieger School of Arts & Sciences serves its entire faculty from one
TablePress table (``#tablepress-54`` at
krieger.jhu.edu/people/faculty-directory/) — Name / Department / Title / public
email, ~836 rows, every row emailed. The engine's ``krieger_table`` source
(``faculty_graph._fetch_krieger_table``) asks the DataTables JS API for all
rows in a headless Chromium session, once, and slices the table per department.
Records land name + rank + email + dept (no research keywords on the table —
like Duke Trinity / UCSD bare link-lists). The site answers a plain request for
that page with 403 ``cf-mitigated: challenge``, so the table is not read:
each Krieger unit records a failed read and its stored rows stay as they are.

Whiting School of Engineering departments are NOT in that table — most run a
shared Cloudflare-walled WordPress ``.entity`` card theme (name + rank + public
email on the listing), wired via the ``_wse`` helper below; Biomedical
Engineering carries its own ``.zn-*`` theme inline. Carey Business School has no
scrapeable listing (JS grid behind Cloudflare) so it uses the ``sitemap`` source
(sitemap enumerates every profile; each was rendered for name + rank + email).
carey.jhu.edu answers a plain request 403 with ``cf-mitigated: challenge``
(read 2026-12-24), so the unit is not read while that holds.
School of Medicine + Bloomberg Public Health remain a follow-up.

Single source ("jhu_faculty"); department rides each record's ``department``,
ids namespaced by department short-code. Audience "unknown".
"""

from __future__ import annotations

from src.normalizers.jhu_som import normalize_som_seed_title

from .. import faculty_graph, jhu_neuroscience

# The KSAS directory mixes ladder faculty with lecturers, research scientists,
# and emeriti — keep any professorial rank (incl. Research/Teaching Professor),
# drop the rest.
_KT_LADDER = {"require": r"\bprof",
              "drop": (r"\bemerit|\blecturer|\badjunct|\bvisiting|\bstaff|scientist"
                       r"|scholar|instructor|postdoc|\bfellow")}


def _kt(short: str, name: str, majors: list[str], department: str) -> dict:
    """One KSAS department, sliced from the shared Krieger directory table by its
    exact Department-column string."""
    return {"short": short, "name": name, "majors": majors,
            "directory_url": faculty_graph._KRIEGER_URL,
            "krieger_table": {"department": department, "ladder_filter": _KT_LADDER}}


# Whiting School of Engineering department sites run a shared WordPress "entity"
# card theme: name + profile link in ``.entity_name a``, rank in ``.entity_title``,
# and a public ``mailto:`` on the listing itself — so a single render pass lands
# name + title + email (no per-profile enrichment). Each dept lives at
# engineering.jhu.edu/<slug>/faculty/ (Computer Science on its own cs.jhu.edu
# subdomain). ``render`` is there for the wall: engineering.jhu.edu answers a
# plain request with 403 ``cf-mitigated: challenge``, and the engine does not
# render a page its host refuses, so those units read nothing while that holds
# and their stored rows are kept. www.cs.jhu.edu served the plain request on
# 2026-12-24 and is read.
_WSE_SEL = {"card": ".entity", "name": ".entity_name a", "link": ".entity_name a",
            "title": ".entity_title", "email": "a[href^='mailto:']"}
_WSE_LADDER = {"require": r"\bprofessor\b",
               "drop": (r"\bemerit|\blecturer|\bresearch scientist|\bteaching prof"
                        r"|\badjunct|\bvisiting|\bstaff\b|\bpostdoc|\bfellow\b")}


# Computer Science is the ONE Whiting department whose profiles publish research
# areas, and it publishes them as discrete chips:
#
#   <div class="entity_meta_detail research_areas">
#     <span class="entity_meta_detail_label">Research Areas</span>
#     <span class="entity_meta_detail_item">Machine learning</span>
#     <span class="entity_meta_detail_item">Statistical signal processing</span>
#
# The other WSE profile pages carry only awards and news — no research section
# to select — so this is deliberately not on the shared helper. Rendered, like
# the CS listing, which www.cs.jhu.edu serves to a plain request (2026-12-24).
_WSE_CS_ENRICH = {
    "research_items_selector": ".entity_meta_detail.research_areas .entity_meta_detail_item",
    "render": True,
    "throttle": 0.3,
}


def _wse(short: str, name: str, majors: list[str], url: str,
         enrich: dict | None = None) -> dict:
    """One Whiting dept, scraped from its ``.entity`` faculty listing (render)."""
    scrape = {"url": url, "render": True, "selectors": _WSE_SEL,
              "ladder_filter": _WSE_LADDER}
    if enrich:
        scrape["profile_enrich"] = enrich
    return {"short": short, "name": name, "majors": majors, "directory_url": url,
            "scrape": scrape}


# School of Medicine departments, read off the seed's "School of Medicine — X"
# (X is the appointment in the harvested title, "Assistant Professor of X").
# Checked against the structured ``academic_appointment`` of 30 live profiles
# (2026-10-09): "Professor of Clinical X" is a member of department X (8/8), and
# "of Pediatric Surgery" / "of Cardiac Surgery" are divisions of Surgery (4/4).
# "Dental and Oral Medicine" is a division of Otolaryngology (2/2) and is left
# to the umbrella rather than guessed. The harvest cut each title at a length
# limit, running some into the next profile heading ("… Find a Clinical Trial",
# "… Additional Academic Titles") and some into biography prose about other
# institutions ("of Surgery, Georgetown University"); only the headings are
# accepted after a name, so the prose cases stay "School of Medicine". The cut
# keeps at most five words after "Professor of", so it can leave just a
# heading's first word ("… Lab", "… Research") or a name without its last word
# ("Art as Applied to").
# A second appointment after the department files under the first-listed one,
# as Feinberg's do: a second "Professor of", an "and of" / "and Associate", a
# second department ("and Medicine", ", Computer Science,"), or just its first
# word ("… Sciences Clinical"). A bare comma is not enough: biographies run on
# with ", Georgetown University" and stay under the umbrella.
# Biophysics and Biophysical Chemistry (10 professors) is a department too, but
# its name reads as Physics in the OpenAlex author gate (``openalex_enrich.
# _DEPT_FIELDS``: "physic"), a family with no biomedical field at all, and the
# research refresh rechecks every stored author against that family. It stays
# under the umbrella, which the gate reads as medicine.
_SOM_DEPARTMENTS = {
    "prefix": "School of Medicine — ",
    "strip": r"^Clinical\s+",
    "names": [
        "Anesthesiology and Critical Care Medicine", "Art as Applied to Medicine",
        "Biomedical Engineering", "Cell Biology", "Dermatology", "Emergency Medicine",
        "Functional Anatomy and Evolution", "Genetic Medicine",
        "Gynecology and Obstetrics", "History of Medicine", "Medicine",
        "Molecular and Comparative Pathobiology", "Molecular Biology and Genetics",
        "Neurological Surgery", "Neurology", "Neuroscience", "Oncology",
        "Ophthalmology", "Orthopaedic Surgery",
        "Otolaryngology-Head and Neck Surgery", "Pathology", "Pediatrics",
        "Physical Medicine and Rehabilitation",
        "Physiology, Pharmacology and Therapeutics",
        "Plastic and Reconstructive Surgery", "Psychiatry and Behavioral Sciences",
        "Radiation Oncology and Molecular Radiation Sciences",
        "Radiology and Radiological Science", "Surgery", "Urology",
    ],
    "aliases": {
        # Truncated by the harvest's title cut.
        "Anesthesiology and Critical Care":
            "Anesthesiology and Critical Care Medicine",
        "Radiation Oncology and Molecular Radiation":
            "Radiation Oncology and Molecular Radiation Sciences",
        "Radiation Oncology and Molecular":
            "Radiation Oncology and Molecular Radiation Sciences",
        "Art as Applied to": "Art as Applied to Medicine",
        "Pediatric Surgery": "Surgery",
        "Cardiac Surgery": "Surgery",
    },
    "boundary": (r"\s*$|\s+(?:Additional|Find|Centers|LinkedIn|Lab Website"
                 r"|Selected Publications|Recent|Honors|PubMed|Pure|X Profile"
                 r"|Research Summary)\b|\s+(?:Lab|Research|Clinical)\s*$"
                 r"|,\s+(?:(?:Associate|Assistant)\s+)?Professor\s+of\b"
                 r"|\s+and\s+(?:of\b|(?:Associate|Assistant)\s*$)"
                 r"|(?:,|\s+and)\s+(?:Medicine|Computer Science)(?:,|\s*$)"),
}


SCHOOL: dict = {
    "school_slug": "jhu",
    "source": "jhu_faculty",
    "organization": "Johns Hopkins University",
    "location": "Baltimore, MD",
    "id_prefix": "jhu",
    "audience": "unknown",
    "work_auth_notes": (
        "External campus (Johns Hopkins University) — work authorization depends "
        "on the arrangement; ask the professor."
    ),
    "departments": [
        # --- Krieger School of Arts & Sciences (shared directory table) ---
        _kt("BIO", "Department of Biology", ["Biology"], "Biology"),
        _kt("CHEM", "Department of Chemistry", ["Chemistry"], "Chemistry"),
        _kt("PHYS", "Department of Physics and Astronomy",
            ["Physics", "Astronomy"], "Physics and Astronomy"),
        _kt("MATH", "Department of Mathematics",
            ["Mathematics", "Applied Mathematics"], "Mathematics"),
        _kt("BIOPHYS", "Thomas C. Jenkins Department of Biophysics",
            ["Biophysics"], "Biophysics"),
        _kt("COGSCI", "Department of Cognitive Science",
            ["Cognitive Science"], "Cognitive Science"),
        _kt("EPS", "Department of Earth and Planetary Sciences",
            ["Earth Sciences", "Planetary Science"], "Earth and Planetary Science"),
        _kt("ECON", "Department of Economics", ["Economics"], "Economics"),
        _kt("ENGL", "Department of English", ["English", "Literature"], "English"),
        _kt("HIST", "Department of History", ["History"], "History"),
        _kt("HART", "Department of History of Art",
            ["History of Art", "Art History"], "History of Art"),
        _kt("HOS", "Department of History of Science and Technology",
            ["History of Science"], "History of Science"),
        _kt("PHIL", "Department of Philosophy", ["Philosophy"], "Philosophy"),
        _kt("POLS", "Department of Political Science",
            ["Political Science"], "Political Science"),
        _kt("PBS", "Department of Psychological and Brain Sciences",
            ["Psychology", "Neuroscience"], "Psychological and Brain Sciences"),
        _kt("SOC", "Department of Sociology", ["Sociology"], "Sociology"),
        _kt("ANTH", "Department of Anthropology", ["Anthropology"], "Anthropology"),
        _kt("CLAS", "Department of Classics", ["Classics"], "Classics"),
        _kt("NES", "Department of Near Eastern Studies",
            ["Near Eastern Studies"], "Near Eastern Studies"),
        _kt("MLL", "Department of Modern Languages and Literatures",
            ["German", "French", "Italian", "Spanish"],
            "Modern Languages and Literatures"),
        _kt("WRIT", "The Writing Seminars",
            ["Creative Writing", "Writing Seminars"], "Writing Seminars"),
        _kt("NEURO", "Solomon H. Snyder Department of Neuroscience",
            ["Neuroscience"], "Neuroscience"),
        # --- Whiting School of Engineering (shared .entity theme, render) ---
        _wse("WSE-CS", "Department of Computer Science", ["Computer Science"],
             "https://www.cs.jhu.edu/faculty/", enrich=_WSE_CS_ENRICH),
        _wse("WSE-ECE", "Department of Electrical and Computer Engineering",
             ["Electrical Engineering", "Computer Engineering"],
             "https://engineering.jhu.edu/ece/faculty/"),
        _wse("WSE-MSE", "Department of Materials Science and Engineering",
             ["Materials Science"], "https://engineering.jhu.edu/materials/faculty/"),
        _wse("WSE-AMS", "Department of Applied Mathematics and Statistics",
             ["Applied Mathematics", "Statistics"],
             "https://engineering.jhu.edu/ams/faculty/"),
        _wse("WSE-CEE", "Department of Civil and Systems Engineering",
             ["Civil Engineering", "Systems Engineering"],
             "https://engineering.jhu.edu/civil/faculty/"),
        _wse("WSE-EHE", "Department of Environmental Health and Engineering",
             ["Environmental Engineering", "Environmental Health"],
             "https://engineering.jhu.edu/ehe/faculty/"),
        _wse("WSE-CHEMBE", "Department of Chemical and Biomolecular Engineering",
             ["Chemical Engineering", "Biomolecular Engineering"],
             "https://engineering.jhu.edu/chembe/faculty/"),
        _wse("WSE-ME", "Department of Mechanical Engineering",
             ["Mechanical Engineering"],
             "https://engineering.jhu.edu/mechanical-engineering/faculty/"),
        # Biomedical Engineering runs its own ``.zn-*`` theme on a more aggressively
        # Cloudflare-walled subdomain (bme.jhu.edu), so it is not read while the
        # host answers a plain request with the challenge; the longer render
        # settle is from when that was waited out. The roster pages 30 cards
        # at a time (``?pg=2``, ``?pg=3``: 30 + 30 + 6 on 2026-10-09); reading
        # page 1 alone kept 19 professors after the ladder and joint-appointment
        # de-dup. /faculty/ redirects to /people/faculty/, so the pager follows
        # the canonical path. ``max`` 4 is three follow-up renders (the empty
        # pg=4 ends the walk) and room for 120 cards. A follow-up that the site
        # refuses is not retried and the pages after it are not asked for; one
        # that does not load is retried within the render budget. Either way
        # the unit loses its retirement authority for that run, so the people
        # on that page are kept rather than retired (see the pager in
        # faculty_graph).
        {
            "short": "WSE-BME", "name": "Department of Biomedical Engineering",
            "majors": ["Biomedical Engineering"],
            "directory_url": "https://www.bme.jhu.edu/people/faculty/",
            "scrape": {
                "url": "https://www.bme.jhu.edu/people/faculty/",
                "render": True, "render_settle": 8000,
                "paginate": {"param": "pg", "start": 2, "max": 4},
                "selectors": {
                    "card": ".zn-faculty-profile", "name": "a.zn-faculty-link",
                    "link": "a.zn-faculty-link", "title": ".zn-position",
                    "email": "a.zn-faculty-email[href^='mailto:']",
                },
                "ladder_filter": _WSE_LADDER,
            },
        },
        # --- Carey Business School (sitemap-enumerated profiles) ---
        # The directory is a JS grid behind Cloudflare with no scrapeable listing,
        # but the sitemap enumerates every /faculty/faculty-directory/<slug> profile.
        # carey.jhu.edu answers a plain request with 403, so the unit is not read
        # while that holds (``render`` is from when a headless browser sat
        # through it). Profiles: h1 name, p.fac-subhead rank, public mailto.
        # Keeps professorial faculty (incl. Professor of Practice).
        {
            "short": "CAREY", "name": "Carey Business School",
            "majors": ["Business Administration", "Finance", "Marketing",
                       "Management", "Business Analytics", "Health Care Management"],
            "directory_url": "https://carey.jhu.edu/faculty/faculty-directory",
            "sitemap": {
                "sitemaps": ["https://carey.jhu.edu/sitemap.xml"],
                "include": r"/faculty/faculty-directory/[^/]+$",
                "render": True,
                "selectors": {"name": "h1", "title": "p.fac-subhead",
                              "email": "a[href^='mailto:']"},
                "ladder_filter": {"require": r"\bprofessor\b",
                                  "drop": r"\bemerit|\blecturer|\badjunct|\bvisiting|\bstaff\b"},
                "cap": 320,
            },
        },
        # --- School of Education (paginated card listing + profile_enrich) ---
        # /directory/ paginates at /directory/page/N/ (8 pages); each card has
        # name (h2.card_bio_name) + rank (p.card_bio_title) + profile link, so a
        # rendered paginated scrape lands name+rank and profile_enrich (render)
        # recovers the email the listing omits.
        {
            "short": "SOE", "name": "School of Education",
            "majors": ["Education", "Teaching", "Educational Leadership",
                       "Counseling", "Special Education"],
            "directory_url": "https://education.jhu.edu/directory/",
            "scrape": {
                "url": "https://education.jhu.edu/directory/",
                "render": True, "render_settle": 9000,
                "selectors": {"card": "div.card_bio_header", "name": "h2.card_bio_name",
                              "link": "a.card_bio_name_link", "title": "p.card_bio_title"},
                "paginate": {"mode": "path", "param": "page", "start": 2, "max": 8},
                "ladder_filter": {"require": r"\bprofessor\b",
                                  "drop": r"\bemerit|\blecturer|\badjunct|\bvisiting|\bstaff\b"},
                "profile_enrich": {"always": True, "render": True,
                                   "email_selector": "a[href^='mailto:']"},
            },
        },
        # --- Bloomberg School of Public Health (full harvest, static seed) ---
        # publichealth.jhu.edu is Cloudflare-Turnstile-walled; a one-time local
        # render harvest of all 2056 sitemap profiles (long settle clears Turnstile)
        # captured 1797 with name + rank + public email, committed as a static seed.
        # Loaded via json_dir file (no re-render each refresh); ladder keeps the
        # professoriate (drops the ~370 "Associate"-only staff, adjuncts, emeriti,
        # research associates, scientists) → ~648. Replaces the earlier capped-300
        # live sitemap source. Regenerate: scratchpad/harvest.py bsph.
        {
            "short": "BSPH", "name": "Bloomberg School of Public Health",
            "majors": ["Public Health", "Epidemiology", "Biostatistics",
                       "Environmental Health", "Health Policy", "Mental Health",
                       "International Health", "Molecular Microbiology"],
            "directory_url": "https://publichealth.jhu.edu/faculty/directory/list",
            "json_dir": {
                "file": "data/faculty_seeds/jhu_bsph.json",
                # The day the file was committed (#534), the only date the
                # harvest left.
                "harvested_on": "2026-07-10",
                "name_fields": ["name"], "title_field": "title",
                "email_field": "email", "link_field": "url",
                "ladder_filter": {"require": r"\bprofessor\b",
                                  "drop": (r"\bemerit|\badjunct|\bscientist|\bscholar"
                                           r"|research associate|\binstructor|\blecturer"
                                           r"|\bfellow\b")},
            },
            # Dept-level, because the roster is a json_dir seed with no scrape
            # block to hang the pass on — the engine supports exactly this
            # (faculty_graph: "a json_dir roster ... still have profile
            # endpoints to follow"). Each profile carries a Drupal field:
            #
            #   <div class="field-research-interests">
            #     <h2 class="field-label">Research Interests</h2>
            #     <div class="field-item">reproductive health; family planning; …</div>
            #
            # A text block rather than chips, which is usually the risky shape —
            # it is taken here because BSPH writes semicolon-delimited terms
            # rather than prose, so the derived-keyword split lands whole areas
            # instead of sentence fragments. Set to render; publichealth.jhu.edu
            # answers a plain request with 403, so the pass reads nothing while
            # that holds.
            "profile_enrich": {
                "research_selector": ".field-research-interests .field-item",
                "render": True,
                "throttle": 0.3,
            },
        },
        # --- School of Medicine (harvested academic professoriate, static seed) ---
        # profiles.hopkinsmedicine.org lists 8601 clinical providers (curl-able, no
        # Turnstile). A one-time local harvest kept the ~2905 with an academic
        # "Professor" title (dropping residents/fellows/clinical-instructors/DNPs)
        # and committed them to a seed JSON. Loaded via json_dir file (no re-render
        # each refresh). Each provider profile embeds the personal address in a
        # ``"provider_email":"…@jh.edu"`` JSON blob, re-harvested into the seed's
        # email field (2899/2905 emailed); specialty rides the title. See
        # scripts/harvest for regeneration. The seed's ``department`` is the
        # appointment named in that title ("… Professor of Pediatrics") —
        # see _SOM_DEPARTMENTS for how it becomes the record's department.
        {
            "short": "SOM", "name": "School of Medicine",
            "majors": ["Medicine", "Neuroscience", "Cell Biology", "Pharmacology",
                       "Physiology", "Biological Chemistry", "Immunology",
                       "Molecular Biology and Genetics", "Oncology", "Public Health"],
            "directory_url": "https://profiles.hopkinsmedicine.org/",
            "json_dir": {
                "file": "data/faculty_seeds/jhu_som.json",
                # The day every profile was read again for its address and the
                # file committed (#677). Names and titles are from the first
                # harvest, committed 2026-07-09 (#530).
                "harvested_on": "2026-07-26",
                "name_fields": ["name"], "title_field": "title",
                "email_field": "email", "link_field": "url",
                "department_field": "department",
                "department_units": _SOM_DEPARTMENTS,
            },
        },
        # --- School of Advanced International Studies (SAIS) ---
        # /faculty-directory is a Drupal Views listing (renders all ~144 in one
        # page): name + profile link in an ``a[href^=/users/]``, rank in ``dd.role``.
        # Email lives on the /users/ profile → profile_enrich (render, same CF).
        {
            "short": "SAIS", "name": "School of Advanced International Studies",
            "majors": ["International Relations", "International Economics",
                       "Strategic Studies", "International Development",
                       "Global Policy", "International Affairs"],
            "directory_url": "https://sais.jhu.edu/faculty-directory",
            "scrape": {
                "url": "https://sais.jhu.edu/faculty-directory",
                "render": True, "render_settle": 6000,
                "selectors": {"card": "li.faculty-info-right",
                              "name": "a[href^='/users/']",
                              "link": "a[href^='/users/']", "title": "dd.role"},
                "ladder_filter": {"require": r"\bprofessor\b",
                                  "drop": r"\bemerit|\badjunct|\bvisiting"},
                "profile_enrich": {"always": True, "render": True,
                                   "email_selector": "a[href^='mailto:']"},
            },
        },
    ],
}


def fetch_and_normalize(deep: bool = True,
                        unit_ledger: dict | None = None) -> list[dict]:
    """Wrapper bound to SCHOOL so refresh_all can call it like a collector."""
    records = faculty_graph.fetch_and_normalize(SCHOOL, deep=deep, unit_ledger=unit_ledger)
    for row in records:
        normalize_som_seed_title(row)
    if deep:
        observed = jhu_neuroscience.observe(records)
        if observed and unit_ledger is not None:
            # SOM is a file-backed unit. Its partial departmental sightings
            # never establish coverage of the medical school's whole roster.
            som = unit_ledger["som"]
            som["live_roster_count"] += observed
            som["retained_only_count"] -= observed
    return records


def merge_into_processed(opps: list[dict]):
    return faculty_graph.merge_into_processed(opps, prepare_update=jhu_neuroscience.preserve_observation)
