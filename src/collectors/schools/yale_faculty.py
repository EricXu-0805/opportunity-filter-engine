"""Yale University faculty config (via the faculty_graph engine).

Yale department sites span three server-rendered YaleSites templates, all
scrapeable with one selector set each (verified live 2026-07-17; the reference
cards 2026-12-14):

  * **OLD** (Drupal 7 ``view-people`` striped table): rows are
    ``table.views-table tr`` with the name link (``a.username`` →
    ``/people/<slug>``), the rank, the public ``mailto:`` and the office all
    inside the ``views-field-name`` cell, plus a per-dept research column
    (``views-field-field-field-of-study`` and friends). Physics, English,
    History, EEB, MB&B and most other legacy A&S sites.
  * **NEW teaser** (YaleSites Drupal 10 ``node-teaser--person`` article cards,
    paginated ``?page=N``): Economics only so far.
  * **REF** (YaleSites "reference card" collection): ``li.reference-card``
    with heading-link, subheading rank and a ``mailto:`` contact link; a card
    that leads with an office ("Chair of …") writes the rank in the snippet
    under it. Physics, Classics and Spanish & Portuguese moved here from the
    OLD table. Spanish & Portuguese has one page for everyone
    (``/all-of-us``, students and staff included); the rank gate keeps those
    who teach. The eighteen sites that used "directory listing cards"
    (``li.directory-listing-card``) moved here by 2026-12-02, most of them
    splitting ``/people`` into a page per group; each is read at the page
    that lists the people it held (read 2026-12-23).

These sites' robots.txt disallows ``/*?page=``, so a listing is read at its
first page only. Where the people view itself has a second page (MCDB's
primary faculty, Early Modern Studies) the unit is marked partial and
retires nobody.

Mixed listings (``/people`` pages that interleave staff and students with
faculty) are gated by ``field_filter`` on the cell/subheading text — a card
must carry a professor/lecturer/lector rank to land — with emeriti excluded.
``title_re`` recovers the display rank from the OLD template's unstructured
name cell (falls back to "Professor"; the gated profile pass refines).

SEAS (engineering.yale.edu, concrete5 "Worx" theme) is a Vue directory over a
POST JSON endpoint — the ``ajax {type: "worx"}`` block hits it directly, one
department term id per SEAS department (ids from the page's inline
``departmentsList``), titled records included.

Single source ("yale_faculty"); department rides each record's ``department``,
ids namespaced by short-code. Audience "unknown".

Deferred (tracked for a later pass): School of Public Health + School of
Nursing + Jackson School (client-rendered directories, no public JSON found),
School of the Environment (JS directory), School of Architecture (names are
bare text nodes between divs — no selectable name element) and Divinity
(/faculty is a nav page of reference-cards, no people listing), Yale School
of Medicine (clinical scale, like other schools' deferred medical tails), and
the Law School.
"""

from __future__ import annotations

from .. import faculty_graph

# Keep ladder + teaching faculty (Yale language departments appoint "Lectors");
# drop emeriti wherever they share a listing.
_KEEP = r"professor|lecturer|lector|instructor"
_DROP = r"emerit"

# OLD YaleSites (Drupal 7) striped people table. The name cell holds name +
# rank + email as <br>-separated text, so the rank is regex-recovered and the
# field_filter drops the staff/student rows of mixed /people listings.
_OLD_SELECTORS = {
    "card": ".view-people table.views-table tr",
    "name": "td.views-field-name a.username",
    "link": "td.views-field-name a.username",
    "email": "a[href^='mailto:']",
    "research": "td[class*='field-of-study']",
    "title_re": (
        r"\b((?:[A-Z][A-Za-z.'’&-]+\s+){0,5}"
        r"(?:Professor|Lecturer|Lector|Instructor)"
        r"(?:\s+(?:of|in)\s+[A-Za-z,&\- ]{3,60})?)"
    ),
}

# NEW YaleSites teaser cards (Economics), paginated.
_NEW_SELECTORS = {
    "card": "article.node-teaser--person",
    "name": ".node-teaser__heading a",
    "link": ".node-teaser__heading a",
    "title": ".node-teaser__professional-title",
}

# YaleSites "reference card" collections. Heading text may append credentials
# ("First Last, Ph.D."); name_strip recovers the clean name. The snippet is
# the second title node: it holds the rank of a card whose subheading is an
# office ("Chair of Applied Physics"). A page can carry a second collection of
# the same cards for its news (French, 2026-12-23), and a one-card list that
# repeats the chair without an address above the people (Chemistry); the
# people are the grids whose source is profiles.
_REF_SELECTORS = {
    "card": ("div.card-collection[data-collection-source='profile'][data-collection-type='grid']"
             " li.reference-card"),
    "name": ".reference-card__heading-link",
    "link": ".reference-card__heading-link",
    "title": ".reference-card__subheading, .reference-card__snippet",
    "leadership_title_re": r"\b(?:chair|director)\b",
    "email": "a[href^='mailto:']",
    "name_strip": r",\s*(?:Ph\.?\s?D\.?|D\.?Phil\.?|M\.?D\.?|J\.?D\.?|Dr\.?\s?rer).*$",
}

_FIELD_OLD = {"selector": "td.views-field-name", "include": _KEEP, "exclude": _DROP}

# Profile-pass research capture for OLD (Drupal 7) profiles. The listing carries
# no research for most departments, but each /people/<slug> profile exposes the
# department's structured research field. Target ONLY the discrete labelled
# blocks — field-of-study ("Research Areas: …"), field-s-of-interest ("Fields of
# interest: …; …"), field-specialization ("Specialization: …") — whose text is a
# short comma/semicolon list of areas (the engine's label strip + downstream
# _RESEARCH_LABEL_RE clean the leading label). The universal field-bio block is
# deliberately EXCLUDED: it is a biography paragraph that comma-splits into
# sentence fragments. Bio-only departments simply no-op (no keywords, no noise).
_OLD_ENRICH = {
    "research_selector": (
        "div.field-name-field-field-of-study, "
        "div.field-name-field-field-s-of-interest, "
        "div.field-name-field-specialization, "
        "div.field-name-field-primary-field-of-interest"
    ),
    "throttle": 0.3,
    "timeout": 8,
    "max_retries": 1,
}

# YaleSites profiles publish research as either a "Research Interests" <ul> chip list
# or an "Areas of Interest" delimited <p>; env-gated research-only per-profile
# pass (chips win over the line when present).
_REF_ENRICH = {
    "research_items_selector": 'h2:-soup-contains("Research Interests") + ul li',
    "research_selector": 'h2:-soup-contains("Areas of Interest") + p',
    "throttle": 0.3, "timeout": 8, "max_retries": 1,
}


def _old(short: str, name: str, majors: list[str], host: str, path: str,
         filtered: bool = False) -> dict:
    """A department on the OLD (Drupal 7) people table. ``filtered`` gates a
    mixed all-people listing down to professor/lecturer/lector rows."""
    url = f"https://{host}.yale.edu/{path}"
    scrape = {"url": url, "selectors": _OLD_SELECTORS, "profile_enrich": _OLD_ENRICH}
    if filtered:
        scrape["field_filter"] = _FIELD_OLD
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url, "scrape": scrape}


def _ref(short: str, name: str, majors: list[str], host: str, path: str,
         id_names: dict | None = None, rank_required: bool = False,
         also: tuple[str, ...] = (), partial: bool = False,
         held_elsewhere: dict[str, str] | None = None,
         wrong_address: tuple[str, ...] = ()) -> dict:
    """A department on the reference-card template. The faculty pages list
    emeriti, so every card that states a rank goes through the rank gate; a
    card with an empty subheading is kept without a rank, as elsewhere, unless
    ``rank_required`` (a page that lists students and staff too).
    ``id_names`` maps a name the page now writes another way to the stored
    one, so the record keeps its id. ``also`` names sibling pages of the same
    site read into the unit; ``partial`` marks a listing whose later pages
    robots.txt keeps us from, so nobody is retired on its evidence.
    ``held_elsewhere`` leaves a card to the row another unit holds for that
    person (profile slug -> that row's id), and ``wrong_address`` names the
    profiles whose card links somebody else's address, which is not read."""
    url = f"https://{host}.yale.edu/{path}"
    scrape = {"url": url, "selectors": _REF_SELECTORS,
              "ladder_filter": {"require": _KEEP, "drop": _DROP,
                                **({"require_present": True} if rank_required else {})},
              "profile_enrich": _REF_ENRICH}
    if also:
        scrape["extra_urls"] = [f"https://{host}.yale.edu/{page}" for page in also]
    if held_elsewhere:
        scrape["held_elsewhere"] = held_elsewhere
        scrape["link_filter"] = rf"^(?!.*/(?:{'|'.join(held_elsewhere)})$)"
    if wrong_address:
        others = ", ".join(f"a[href$='/{slug}']" for slug in wrong_address)
        scrape["selectors"] = {**_REF_SELECTORS,
                               "email": f"li.reference-card:not(:has({others})) a[href^='mailto:']"}
    return {"short": short, "name": name, "majors": majors, "directory_url": url,
            "id_names": id_names or {}, "scrape": scrape,
            **({"roster_is_partial": True} if partial else {})}


_WORX_ENDPOINT = ("https://engineering.yale.edu/research-and-faculty/"
                  "faculty-directory/load_faculty/172")


def _seas(short: str, name: str, majors: list[str], dept_id: int) -> dict:
    """A SEAS department served by the shared Worx load_faculty endpoint."""
    return {"short": short, "name": name, "majors": majors,
            "directory_url": "https://seas.yale.edu/faculty-research/faculty-directory",
            "ajax": {"type": "worx", "endpoint": _WORX_ENDPOINT,
                     "department": dept_id,
                     "referer": "https://seas.yale.edu/faculty-research/faculty-directory",
                     "ladder_filter": {"require": _KEEP, "drop": _DROP}},
            # The engineering.yale.edu profile page's only mailto: is the
            # person's own address (verified on /faculty-directory/james-aspnes).
            "profile_enrich": {"email_selector": "a[href^='mailto:']",
                               "throttle": 0.5}}


SCHOOL: dict = {
    "school_slug": "yale",
    "source": "yale_faculty",
    "organization": "Yale University",
    "location": "New Haven, CT",
    "id_prefix": "yale",
    "audience": "unknown",
    "work_auth_notes": (
        "External campus (Yale University) — work authorization depends on "
        "the arrangement; ask the professor."
    ),
    "departments": [
        # ---- FAS sciences -------------------------------------------------
        _ref("PHYS", "Department of Physics", ["Physics", "Applied Physics"],
             "physics", "people/faculty",
             id_names={"Paul Tipton": "Paul L. Tipton",
                       "A. Douglas Stone": "A Douglas Stone"}),
        _old("ASTR", "Department of Astronomy", ["Astronomy", "Astrophysics"],
             "astronomy", "people/faculty"),
        _old("EEB", "Department of Ecology & Evolutionary Biology",
             ["Ecology & Evolutionary Biology", "Biology"], "eeb", "people/faculty"),
        _old("MBB", "Department of Molecular Biophysics & Biochemistry",
             ["Molecular Biophysics & Biochemistry", "Biochemistry"],
             "mbb", "people/faculty"),
        # The primary-faculty view has a second page behind ?page=.
        _ref("MCDB", "Department of Molecular, Cellular & Developmental Biology",
             ["Molecular, Cellular & Developmental Biology", "Biology"],
             "mcdb", "people/faculty", partial=True),
        # /people lists everyone on one page, and sixteen graduate students
        # whose cards state no line were stored from it as faculty. While the
        # unit reads that page they stay shown on it and nobody can retire, so
        # it reads the faculty page. That page leaves out five lecturers and a
        # visiting professor whom /people lists with their rank (read
        # 2026-12-23): they are held until the unit reads /people again.
        {**_ref("CHEM", "Department of Chemistry", ["Chemistry"], "chem", "people/faculty"),
         "absence_holds": {
             f"faculty-yale-chem-{tail}": {
                 "evidence_url": "https://chem.yale.edu/people",
                 "reviewed_on": "2026-12-23", "lapses_on": "2027-03-31"}
             for tail in ("16c42cd8", "4577dbed", "9021ed57", "b8c5ce0e", "d17f2090", "e3973d05")}},
        _ref("EPS", "Department of Earth & Planetary Sciences",
             ["Earth & Planetary Sciences", "Geology"], "earth", "faculty"),
        _ref("MATH", "Department of Mathematics", ["Mathematics"],
             "math", "people/faculty"),
        _ref("SDS", "Department of Statistics & Data Science",
             ["Statistics & Data Science", "Data Science"],
             "statistics", "people/faculty"),
        _old("PSYC", "Department of Psychology",
             ["Psychology", "Neuroscience"], "psychology", "people/all",
             filtered=True),
        _ref("CGSC", "Cognitive Science Program", ["Cognitive Science"],
             "cogsci", "people/faculty"),
        # ---- FAS social sciences -----------------------------------------
        # economics.yale.edu/people/faculty is the EGC shared view and its
        # pager meta-refreshes to egc.yale.edu — scrape the canonical host, whose
        # ?page=N pagination actually works (43 faculty over 3 pages).
        {"short": "ECON", "name": "Department of Economics", "majors": ["Economics"],
         "directory_url": "https://egc.yale.edu/people/faculty",
         "scrape": {"url": "https://egc.yale.edu/people/faculty",
                    "selectors": _NEW_SELECTORS,
                    "paginate": {"param": "page", "start": 1, "max": 8}}},
        _old("PLSC", "Department of Political Science", ["Political Science"],
             "politicalscience", "people", filtered=True),
        _ref("SOCY", "Department of Sociology", ["Sociology"], "sociology", "faculty"),
        _old("ANTH", "Department of Anthropology", ["Anthropology"],
             "anthropology", "people", filtered=True),
        _old("HIST", "Department of History", ["History"],
             "history", "people", filtered=True),
        _old("HSHM", "Program in the History of Science, Medicine & Public Health",
             ["History of Science, Medicine & Public Health"], "hshm", "people/faculty"),
        _old("ERM", "Program in Ethnicity, Race & Migration",
             ["Ethnicity, Race & Migration"], "erm", "people/faculty"),
        _old("AFAM", "Department of African American Studies",
             ["African American Studies"], "afamstudies", "people", filtered=True),
        _old("AMST", "Department of American Studies", ["American Studies"],
             "americanstudies", "people", filtered=True),
        _old("WGSS", "Program in Women's, Gender & Sexuality Studies",
             ["Women's, Gender & Sexuality Studies"], "wgss", "people/faculty"),
        _old("ARCG", "Council on Archaeological Studies", ["Archaeological Studies"],
             "archaeology", "people/faculty"),
        # ---- FAS humanities ----------------------------------------------
        _old("ENGL", "Department of English", ["English"],
             "english", "people/faculty", filtered=True),
        _ref("PHIL", "Department of Philosophy", ["Philosophy"], "philosophy", "faculty"),
        _ref("CLSS", "Department of Classics", ["Classics"],
             "classics", "people/faculty",
             id_names={"Christina S. Kraus": "Christina Kraus"}),
        _ref("CPLT", "Department of Comparative Literature",
             ["Comparative Literature"], "complit", "people/faculty"),
        # /people pages through everyone ten at a time. The pager under
        # /people/professors belongs to the news below the cards.
        _ref("FREN", "Department of French", ["French"], "french", "people/professors",
             also=("people/instructional-faculty",)),
        _ref("ITAL", "Department of Italian Studies", ["Italian"],
             "italian", "people/faculty"),
        _ref("SPAN", "Department of Spanish & Portuguese", ["Spanish", "Portuguese"],
             "span-port", "all-of-us", rank_required=True,
             id_names={"Alex Gil": "Alexander Gil Fuentes",
                       "Aníbal González-Pérez": "Anibal González-Pérez",
                       "Noelia Sánchez Walker": "Noelia Sánchez-Walker"}),
        _old("GMAN", "Department of Germanic Languages & Literatures",
             ["German Studies"], "german", "people/faculty"),
        _ref("SLAV", "Department of Slavic Languages & Literatures",
             ["Russian", "Slavic Studies"], "slavic", "directory/faculty"),
        _old("EALL", "Department of East Asian Languages & Literatures",
             ["East Asian Languages & Literatures", "East Asian Studies"],
             "eall", "people/faculty"),
        _old("NELC", "Department of Near Eastern Languages & Civilizations",
             ["Near Eastern Languages & Civilizations"], "nelc", "people/faculty"),
        _ref("LING", "Department of Linguistics", ["Linguistics"],
             "ling", "people/linguistics-faculty"),
        _ref("RLST", "Department of Religious Studies", ["Religious Studies"],
             "religiousstudies", "people/core-faculty"),
        _ref("JDST", "Program in Judaic Studies", ["Jewish Studies"],
             "jewishstudies", "people/faculty"),
        _old("HSAR", "Department of the History of Art", ["History of Art"],
             "arthistory", "people/faculty"),
        _old("FILM", "Program in Film & Media Studies", ["Film & Media Studies"],
             "filmstudies", "people/faculty"),
        _old("MUS", "Department of Music (FAS)", ["Music"],
             "yalemusic", "people", filtered=True),
        _ref("TAPS", "Program in Theater, Dance & Performance Studies",
             ["Theater & Performance Studies"], "tdps", "faculty"),
        # Postdoctoral associates and staff share the page.
        _ref("HUMS", "Program in Humanities", ["Humanities"], "humanities", "faculty",
             rank_required=True),
        # Everyone on one listing, sixteen to a page; only the first is read.
        _ref("EMST", "Program in Early Modern Studies", ["Early Modern Studies"],
             "earlymodern", "people", rank_required=True, partial=True),
        # Two cards on the core page link another professor's address (read
        # 2027-01-02): Classics holds the one, and the other keeps the stored
        # address. Three people we hold are on the affiliated page.
        _ref("MDVL", "Program in Medieval Studies", ["Medieval Studies"],
             "medieval", "people/core-faculty", rank_required=True,
             also=("people/affiliated-faculty",),
             id_names={"AZ (A. Zayaruznaya)": "AZ Zayaruznaya",
                      "Nina Glibetić": "Nina Glibetic",
                      "Örgü Dalgiç": "Orgu Dalgic"},
             held_elsewhere={"john-noel-dillon": "faculty-yale-clss-4a0748be"},
             wrong_address=("justin-willson",)),
        # ---- SEAS (Worx JSON endpoint, one department term id each) -------
        _seas("CPSC", "Department of Computer Science", ["Computer Science"], 297),
        _seas("ECE", "Department of Electrical & Computer Engineering",
              ["Electrical Engineering", "Computer Engineering"], 300),
        _seas("BENG", "Department of Biomedical Engineering",
              ["Biomedical Engineering"], 295),
        _seas("CEE", "Department of Chemical & Environmental Engineering",
              ["Chemical Engineering", "Environmental Engineering"], 296),
        _seas("MECH", "Department of Mechanical Engineering",
              ["Mechanical Engineering"], 299),
        _seas("MSE", "Department of Materials Science", ["Materials Science"], 396),
        _seas("APHY", "Department of Applied Physics", ["Applied Physics"], 287),
        _seas("ACM", "Program in Applied & Computational Mathematics",
              ["Applied Mathematics", "Computational Mathematics"], 408),
        # ---- Professional schools with open server-rendered directories ---
        {"short": "SOM", "name": "Yale School of Management",
         "majors": ["Management", "Economics", "Finance"],
         "directory_url": "https://som.yale.edu/faculty-research/faculty-directory",
         "scrape": {"url": "https://som.yale.edu/faculty-research/faculty-directory",
                    "selectors": {"card": "article.node-teaser--faculty",
                                  "name": ".node-teaser__heading a",
                                  "link": ".node-teaser__heading a",
                                  "title": ".node-teaser__professional-title"},
                    "paginate": {"param": "page", "start": 1, "max": 8},
                    "ladder_filter": {"require": _KEEP, "drop": _DROP}}},
        {"short": "YSM", "name": "Yale School of Music",
         "majors": ["Music", "Performance"],
         "directory_url": "https://music.yale.edu/faculty",
         "scrape": {"url": "https://music.yale.edu/faculty",
                    "selectors": {"card": "article.node--type-person",
                                  "name": "h2",
                                  "link": "a[href*='/people/']",
                                  "title": ".title-affiliations"},
                    "ladder_filter": {"require": r"professor|lecturer|lector|instructor|artist",
                                      "drop": _DROP}}},
    ],
}


def fetch_and_normalize(deep: bool = True,
                        unit_ledger: dict | None = None) -> list[dict]:
    """Wrapper bound to SCHOOL so refresh_all can call it like a collector."""
    return faculty_graph.fetch_and_normalize(SCHOOL, deep=deep,
                                            unit_ledger=unit_ledger)


def merge_into_processed(opps: list[dict]):
    return faculty_graph.merge_into_processed(opps)
