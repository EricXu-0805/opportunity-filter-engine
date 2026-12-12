"""University of Florida faculty config (via the faculty_graph engine).

UF's directories are all server-rendered or plain-JSON (no WAF, no JS walls)
across seven markup families, verified live 2026-07-17:

* WordPress "Connections Business Directory" grids on every Wertheim
  College of Engineering department site (CISE, ECE, MAE, BME, MSE, ChE,
  ESSIE). One page, whole roster, ``div.cn-list-item`` cards whose CLASS
  TOKENS carry the role taxonomy — the ladder gate is the card selector
  (keep ``.faculty`` / ``.primary-faculty``, drop emeritus/courtesy/adjunct/
  affiliate classes) plus a title require-gate for the strays (MAE lists
  Research Assistant Scientists under the faculty term). ECE and MSE embed a
  labelled "Research Interests" block in the excerpt (bounded ``research_re``
  so the Honors-and-Awards paragraph never leaks into keywords); BME's
  excerpt is a one-line research summary; CISE/ChE/ESSIE excerpts are bio
  prose — no research selector there (the OpenAlex pass fills topics).
  ESSIE's listing has no emails at all; the Connections profile page
  publishes a mailto (``.cn-entry``), so the env-gated enrich pass fills
  them (and CISE's few email-less cards) one profile at a time.

* Shared ``.faculty-listing-item`` WP theme (ISE, CLAS Chemistry, Law,
  Journalism, HHP). Name = the bio block's first ``<p>``, rank = second.
  Law's ladder gate is the card's ``data-emeritus="false"`` attribute (69 of
  143 cards are emeriti); JOU's is the ``faculty`` class token (78 of 187);
  ISE/Chem/HHP gate on the title (the HHP list mixes staff in).

* CLAS "ufclas-team" blocks (Statistics, Biology, Psychology, Astronomy,
  Geology, Political Science, Geography) — name/position/email all on the
  listing, profile link = first non-mailto anchor (dept /directory/ page or
  personal site). Position require-gate drops the Assistant Scientists the
  Astronomy roster mixes in (14 of 27 cards survive — the rest are
  scientists/postdocs, a legitimate drop). Geology's dept profile pages
  carry a labelled "Areas of Interest:" line → env-gated research enrich.

* Physics uses the named Faculty section of the CLAS team grid. Personal
  biographies and the exact card names retain the identifiers from its former
  surname-capitalized table. The title gate excludes research professorships.
* Plain HTML tables with per-dept column maps (Math, Anthropology, and IFAS
  Animal Sciences' emeritus tables). Math merges name+rank+
  (school, year)+areas into one cell: the name is the cell's anchor text,
  the rank comes from ``title_re``, the areas from a bounded ``research_re``
  after the credential parenthetical. Animal Sciences' ACTIVE faculty are
  NOT in its tables (those hold emeriti + staff) — they are h2-name cards
  (``div.inner-right-top``); the ``:has(h3, h4)`` card gate drops the
  Sustaining Courtesy Faculty blocks, which have no title element and would
  otherwise default to "Professor" and slip the ladder.

* Bespoke card grids: Economics ("mercury" team grid, plain-text email
  divs), English (``.card.news-card``, specialty area in ``.card-text`` used
  as the research tag — the rank isn't published, and emeriti live on a
  separate, unfetched page), DCP (MixItUp filter grid, ~89 of 104 cards
  survive the title gate), College of the Arts (profile cards, 10/page).
  The Arts college-wide /directory/ CANNOT be paginated: ``/page/N/``
  re-serves page 2 for every N≥3 and ``?paged=N`` 301s into the School of
  Art + Art History's own directory (the recon's "20 pages" was this
  misdirect). The real rosters are the three school directories
  (art-art-history 4 pages / music 5 / theatre-dance 4), each of whose
  ``?paged=N`` works — and because the engine's query paginator stops at
  the first page whose cards ALL fail the ladder gate (staff-heavy pages
  occur mid-run), each school is wired as one unit per page (+1 empty
  headroom page; an overshoot page has zero cards, which is safe). Each
  unit reads all of its school's pages (see ``_arts``).

* Warrington College of Business: one admin-ajax JSON call returns all 441
  records with ``isFaculty``/``emeritus`` flags, title, business email
  (194/195 faculty) and ``researchTags``. The feed has NO absolute profile
  URL; ``link_template`` builds ``/directory/<linkName>/`` from the bare slug.

* UF Health "Apollo" colleges (Pharmacy, Nursing, PHHP, Vet Med): the
  ``/wp-json/ufhealth/directory/v1/profiles/search`` API pages at a hard
  per_page=100 cap. Each college was wired as one json_dir entry per page
  (+1 empty headroom page), and ids still carry those units; the units now
  read the college in one walk and split it by the ids the corpus holds
  (see ``_apollo``). The feeds
  include staff and grad assistants ("GRADUATE AST-R") — strict title gate,
  and a row with no title is not published (``require_title``).
  The feeds' ``link`` field points at internal staging hosts
  (cop-main-a2-new.sites.medinfo.ufl.edu …); ``link_rewrite`` moves its
  ``/profile/<slug>/`` path to the college's public host (see ``_apollo``).
  PHHP is the exception: its Apollo feed has answered ``total: 0`` since
  2026-10-09 (the college page now embeds its roster as a JS array, only 10
  rows are server-rendered), so it reads the UF Health Directory's public
  ``webservices/v1.1`` JSON instead — see ``_phhp``.
  College of Education is the same shape: its own /faculty/query endpoint
  returns ``posts: null`` past the last page (an uncaught TypeError in
  json_dir), so COE is wired to the subsite's standard wp/v2/posts route
  instead (134 posts, all faculty profiles; ACF fields carry display_name/
  titles/email; overshoot pages 400 and are caught) — 2 live pages + 1
  headroom.

Single source ("uf_faculty"); department rides each record, ids namespaced
by department short-code.

Deferred (from the recon pass, with reasons):
* College of Medicine — the Apollo search API on med.ufl.edu returns no
  profiles; ~25 clinical dept subsites would each need probing.
* College of Dentistry — no Apollo API (non-JSON response); the rendered
  faculty table (246 rows) has no titles, so no ladder gate is possible
  without per-profile fetches to directory.ufhealth.org.
* Engineering Education (EED) — not probed by the recon (small dept; likely
  the Connections family — verify live before wiring).
* IFAS/CALS remaining depts (Entomology & Nematology, Horticultural
  Sciences, FSHN, Microbiology & Cell Science, Soil & Water, Wildlife
  Ecology, Agronomy, Food & Resource Economics, …) — per-dept TerminalFour
  sites with non-uniform URL schemes (guessed paths 404); each needs
  individual URL discovery like ABE/Animal Sciences.
* CLAS History and Sociology & Criminology — recon's guessed directory
  URLs 404; real paths still to be found.
* CLAS remaining humanities (Philosophy, Religion, Classics, Linguistics,
  LLC, Spanish & Portuguese, African American Studies, Women's Studies) —
  not probed; likely the ufclas-team family, verify each live.
* School of Natural Resources and Environment; Hamilton School — not probed.
* College of the Arts satellite units (Digital Worlds Institute, Center for
  Arts in Medicine) — outside the recon's scope (Music / Art + Art History /
  Theatre & Dance); wire their /directory/ pages after a live probe.
* Fisher School of Accounting — already covered inside the Warrington JSON
  (FSOA dept code); listed to avoid a double-count, not a gap.
"""

from __future__ import annotations

from urllib.parse import urljoin

from src.normalizers.deactivate_stale_faculty import canonical_profile_url

from .. import faculty_graph

# ---- Wertheim Engineering: Connections Business Directory grids ------------
# Role taxonomy rides the card CLASS tokens; gate there first, then by title
# (MAE files Research Assistant Scientists under the faculty term).
_CONN_CARD = ("div.cn-list-item.faculty"
              ":not(.emeritus):not(.courtesy):not(.adjunct):not(.affiliate)")
# BME and ChE tag ladder faculty "primary-faculty" instead of "faculty".
_CONN_PRIMARY_CARD = "div.cn-list-item.primary-faculty:not(.emeritus-faculty)"

_CONN_SEL = {
    "card": _CONN_CARD,
    # .fn text concatenates given+family with no space — take the two spans.
    "name": ".fn .given-name",
    "name_last": ".fn .family-name",
    "link": ".cn-gridder-detail-link a",
    "title": "span.title",
    # Titles run on ("…Professor\nDirector, …" / "…Professor; Director…") —
    # keep only the rank segment.
    "title_strip_after": r"[;\n]",
    "email": ".cn-email-address a[href^='mailto:']",
}

_CONN_LADDER = {"require": r"\bprofessor\b|\blecturer\b",
                "drop": r"emerit|courtesy|adjunct|visiting"}

# ECE/MSE excerpts label the interests; bound the capture at the paragraph end
# OR the "Honors and Awards" heading (some excerpts run both in one <p>) so
# award lines never leak into keywords ("2024 IEEE Fellow").
_CONN_RI_RE = (r"Research\s+Interests\s*:?\s*(?:</p>\s*<p[^>]*>)?"
               r"(.*?)(?:</p>|Honors\s+and\s+Awards)")

# Connections profile pages publish a mailto the ESSIE listing (and a few CISE
# cards) omit; env-gated, and only email-less records are fetched.
_CONN_ENRICH = {
    "email_selector": ".cn-entry a[href^='mailto:']",
    "email_drop": r"^[^@]*$",
    # Research lives under an h3/h4/h5 heading inside the cn-list-item card;
    # heading-level scoping excludes the nav dropdown "Faculty Research Areas"
    # links (those are <a>, not headings). Plural blocks are comma lists.
    "research_selector": (
        'div.cn-list-item :is(h3, h4, h5):-soup-contains("Research Areas") + p, '
        'div.cn-list-item :is(h3, h4, h5):-soup-contains("Research Interests") + p'
    ),
    # ESSIE profiles whose only research label is the singular "Primary Research
    # Area"; fires only when the CSS selector above yields nothing.
    "research_re": (
        r"Primary Research Area\s+([A-Z][^.]{2,60}?)\s+"
        r"(?:Research (?:Topic|Areas|Interests)|Other Research|Education|"
        r"Awards|Honors|Courses|Teaching|Publications)"
    ),
    "throttle": 0.3,
    "timeout": 8,
    "max_retries": 1,
}


def _conn(short: str, name: str, majors: list[str], url: str, *,
          card: str = _CONN_CARD, research: str | None = None,
          research_re: str | None = None) -> dict:
    """A Wertheim Engineering department on the Connections grid."""
    sel = dict(_CONN_SEL, card=card)
    if research:
        sel["research"] = research
    if research_re:
        sel["research_re"] = research_re
    return {"short": short, "name": name, "majors": majors, "directory_url": url,
            "scrape": {"url": url, "selectors": sel, "ladder_filter": _CONN_LADDER,
                       "profile_enrich": _CONN_ENRICH}}


# The former Physics table published different spellings. Bind each old ID
# to the reviewed individual page and its current card name in this unit.
_PHY_DIRECTORY = "https://phys.ufl.edu/people/faculty/"
_PHY_PROFILE_ID_NAMES = {
    f"phys.ufl.edu/directory/{slug}": (current, original)
    for slug, current, original in (
        ("jeff-andrews", "Jeff Andrews", "Jeff ANDREWS"),
        ("thomas-angelini", "Thomas Angelini", "Thomas ANGELINI"),
        ("imre-bartos", "Imre Bartos", "Imre BARTOS"),
        ("gabriel-birzu", "Gabriel Birzu", "Gabriel BIRZU"),
        ("amlan-biswas", "Amlan Biswas", "Amlan BISWAS"),
        ("laura-blecha", "Laura Blecha", "Laura BLECHA"),
        ("philip-chang", "Philip Chang", "Philip CHANG"),
        ("sudi-chen", "Sudi Chen", "Sudi CHEN"),
        ("jeff-dror", "Jeff Dror", "Jeff DROR"),
        ("yohei-ema", "Yohei Ema", "Yohei EMA"),
        ("paul-fulda", "Paul Fulda", "Paul FULDA"),
        ("ivan-furic", "Ivan Furic", "Ivan FURIC"),
        ("stephen-hagen", "Stephen Hagen", "Stephen HAGEN"),
        ("james-hamlin", "James Hamlin", "James HAMLIN"),
        ("selman-hershfield", "Selman Hershfield", "Selman HERSHFIELD"),
        ("peter-hirschfeld", "Peter Hirschfeld", "Peter HIRSCHFELD"),
        ("rachel-houtz", "Rachel Houtz", "Rachel HOUTZ"),
        ("kevin-ingersent", "Kevin Ingersent", "Kevin INGERSENT"),
        ("chunjing-jia", "Chunjing Jia", "Chunjing JIA"),
        ("sergey-klimenko", "Sergey Klimenko", "Sergey KLIMENKO"),
        ("ravin-kodikara", "Ravin Kodikara", "Ravin KODIKARA"),
        ("sujata-krishna", "Sujata Krishna", "Sujata KRISHNA"),
        ("andrey-korytov", "Andrey Korytov", "Andrey KORYTOV"),
        ("dominique-laroche", "Dominique Laroche", "Dominique LAROCHE"),
        ("yoonseok-lee", "Yoonseok Lee", "Yoonseok LEE"),
        ("nivarthana-yapa-mudiyanselage", "Nivarthana Yapa Mudiyanselage", "Nivarthana Yapa MUDIYANSELAGE"),
        ("dmitrii-maslov", "Dmitrii Maslov", "Dmitrii MASLOV"),
        ("mark-meisel", "Mark Meisel", "Mark MEISEL"),
        ("guido-mueller", "Guido Mueller", "Guido MUELLER"),
        ("khandker-muttalib", "Khandker Muttalib", "Khandker MUTTALIB"),
        ("haining-pan", "Haining Pan", "Haining PAN"),
        ("edwin-pedrozo-penafiel", "Edwin Pedrozo-Peñafiel", "Edwin PEDROZO-PENAFIEL"),
        ("saroj-pokharel", "Saroj Pokharel", "Saroj POKHAREL"),
        ("heather-ray", "Heather Ray", "Heather RAY"),
        ("tarek-saab", "Tarek Saab", "Tarek SAAB"),
        ("emrah-simsek", "Emrah Şimşek", "Emrah ŞIMŞEK"),
        ("christopher-stanton", "Christopher Stanton", "Christopher STANTON"),
        ("gregory-stewart", "Gregory Stewart", "Gregory STEWART"),
        ("neil-sullivan", "Neil Sullivan", "Neil SULLIVAN"),
        ("yuta-takahashi", "Yuta Takahashi", "Yuta TAKAHASHI"),
        ("yasumasa-takano", "Yasumasa Takano", "Yasumasa TAKANO"),
        ("david-tanner", "David Tanner", "David TANNER"),
        ("yuxuan-wang", "Yuxuan Wang", "Yuxuan WANG"),
        ("shawn-weatherford", "Shawn Weatherford", "Shawn WEATHERFORD"),
        ("clifford-m-will", "Clifford M. Will", "Clifford WILL"),
        ("richard-woodard", "Richard Woodard", "Richard WOODARD"),
        ("siyao-xu", "Siyao Xu", "Siyao XU"),
        ("bingkan-xue", "BingKan Xue", "BingKan XUE"),
        ("wei-xue", "Wei Xue", "Wei XUE"),
        ("john-yelton", "John Yelton", "John YELTON"),
        ("jiabin-yu", "Jiabin Yu", "Jiabin YU"),
        ("xiao-xiao-zhang", "Xiao-Xiao Zhang", "Xiao-Xiao ZHANG"),
    )
}


_PHY_CURRENT_NAMES = {current for current, _ in _PHY_PROFILE_ID_NAMES.values()}
_PHY_BIO_LINK = (
    ".ufclas-team-grid__bio a[href^='/directory/'], "
    ".ufclas-team-grid__bio a[href^='https://phys.ufl.edu/directory/']"
)


def _physics_rank(card) -> str | None:
    """Keep a previously identified person pending if the new card loses that identity."""
    rank = card.select_one(".ufclas-team-grid__position")
    name_node = card.select_one("h3.ufclas-team-grid__name")
    if not rank or not name_node:
        return None
    name = " ".join(name_node.get_text(" ", strip=True).split())
    link = card.select_one(_PHY_BIO_LINK)
    profile = urljoin(_PHY_DIRECTORY, link["href"]) if link else ""
    alias = _PHY_PROFILE_ID_NAMES.get(canonical_profile_url(profile))
    if (alias and alias[0] != name) or (not alias and name in _PHY_CURRENT_NAMES):
        return None
    return rank.get_text(" ", strip=True) or None


# ---- Shared ".faculty-listing-item" theme (ISE, Chem, Law, JOU, HHP) -------
_FL_SEL = {
    "card": ".faculty-listing-item",
    "name": ".faculty-listing-bio p:first-child",
    # These rosters list "First Last, <credentials>" (Ph.D., M.B.A, P.E., APR,
    # CSCS*D…) — the engine only strips KNOWN degree suffixes, so cut the whole
    # comma tail (names here are never "Last, First").
    "name_strip": r"\s*,.*$",
    "link": "a.faculty-listing-img",
    "title": ".faculty-listing-bio p:nth-of-type(2)",
    "email": "a.faculty-email[href^='mailto:']",
}

_LADDER = {"require": r"\bprofessor\b|\blecturer\b",
           "drop": r"emerit|adjunct|visiting|courtesy"}
# Law/JOU rosters are pre-gated by card attribute/class, but still mix in a
# few pure-staff roles (law-library heads, newsroom producers), and their
# endowed-chair titles ("Gerald A. Rosenthal Chair in Labor & Employment Law")
# carry no "professor" — so the require set adds chair/dean/scholar.
_LADDER_WIDE = {
    "require": r"\bprofessor\b|\blecturer\b|\bchair\b|\bdean\b|\bscholar\b",
    "drop": r"emerit|adjunct|visiting|courtesy",
}


def _fl(short: str, name: str, majors: list[str], url: str, *,
        card: str = ".faculty-listing-item", ladder: dict = _LADDER) -> dict:
    return {"short": short, "name": name, "majors": majors, "directory_url": url,
            "scrape": {"url": url, "selectors": dict(_FL_SEL, card=card),
                       "ladder_filter": ladder}}


# ---- CLAS "ufclas-team" blocks (list + cards variants, same field names) ---
_CLAS_SEL = {
    "card": ".ufclas-team-list__item, .ufclas-team-cards__item",
    "name": "[class$='__name']",
    # Geology/Geography/Psychology prefix names with "Dr." — strip it so
    # pi_name (and the cold-email greeting) stays a bare person name.
    "name_strip": r"^Dr\.\s+",
    "link": "a:not([href^='mailto:'])",
    "title": "[class$='__position']",
    "email": "[class$='__email'] a[href^='mailto:']",
}

_CLAS_LADDER = {
    "require": r"\bprofessor\b|\blecturer\b",
    "drop": r"emerit|scientist|postdoc|coordinator|advis[oe]r|manager"
            r"|visiting|adjunct|courtesy",
}


def _clas(short: str, name: str, majors: list[str], url: str,
          enrich: dict | None = None, *,
          research: str | None = None, research_items: str | None = None,
          research_re: str | None = None) -> dict:
    """A CLAS ufclas-team department. Most list-variant rosters publish the
    person's areas on the listing itself (zero extra fetch): STA/GLY carry a
    comma/semicolon ``.ufclas-team-list__summary`` (``research``), POS wraps each
    area in a ``<strong>`` inside that summary (``research_items`` chips, so the
    ``>`` breadcrumb separators never leak), and the cards-variant BIO roster
    labels a "Research Interests:" line inside each card (``research_re``)."""
    sel = _CLAS_SEL
    if research or research_items or research_re:
        sel = dict(_CLAS_SEL)
        if research:
            sel["research"] = research
        if research_items:
            sel["research_items"] = research_items
        if research_re:
            sel["research_re"] = research_re
    d = {"short": short, "name": name, "majors": majors, "directory_url": url,
         "scrape": {"url": url, "selectors": sel,
                    "ladder_filter": _CLAS_LADDER}}
    if enrich:
        d["scrape"]["profile_enrich"] = enrich
    return d


# Geology dept /directory/ profiles carry a labelled "Areas of Interest:" line
# (verified); bound the capture at the first period so the following "Professor
# and Chair Contact Information…" boilerplate never rides in.
_GLY_ENRICH = {"research_re": r"Areas of Interest:?\s*([^.]{4,220})",
               "throttle": 0.2}


# ---- UF Health Apollo colleges + Warrington/COE JSON feeds -----------------
def _apollo(short: str, college: str, majors: list[str], host: str,
            pages: int, directory_url: str,
            profile_base: str | None = None) -> list[dict]:
    """``pages`` units that read the college's feed in one walk.

    The units were once one per API page (the feed caps per_page at 100), so
    each stored id carries the page its person was first read from. Each unit
    now keeps the people the corpus holds under it, whatever page the feed puts
    them on today; a person new to the corpus goes to the first unit
    (``id_namespaces``). The feed states its row total and page count on every
    page and gives each row a ``profile_id``, so only a walk that read every
    row once lets a unit retire anyone. A unit that keeps none of the walk's
    rows, because every person stored under it has left (Pharmacy's fourth
    unit on 2026-11-02), reports no rows, and a unit with no rows retires no
    one: those people stay active until another rule retires them.

    The feed's ``link`` points at an internal staging host
    (``http://cop-main-a2-new.sites.medinfo.ufl.edu/blog/profile/<slug>/``);
    the public site serves the same ``/profile/<slug>/`` (checked 2026-10-09 on
    pharmacy, nursing and vetmed: the page names the person, an unknown slug
    404s), so ``link_rewrite`` moves it to ``profile_base``. Without one the
    link is dropped and records fall back to the college directory page."""
    link: dict = {"link_field": "__no_public_url_in_feed__"}
    if profile_base:
        link = {"link_field": "link",
                "link_rewrite": [r"^https?://[^/]+(?:/blog)?/profile/([^/?#]+)/?$",
                                 profile_base + r"/profile/\1/"]}
    units = [short if n == 1 else f"{short}{n}" for n in range(1, pages + 1)]
    return [
        {"short": unit, "name": college,
         "majors": majors, "directory_url": directory_url,
         "json_dir": {
             "url": (f"https://{host}/wp-json/ufhealth/directory/v1/profiles/"
                     "search?q=&per_page=100"),
             "paginate": {"param": "page", "max": 20,
                          "count_key": "pagination.total_pages"},
             "records_key": "profiles",
             "total_key": "pagination.total",
             "total_distinct_key": "profile_id",
             "id_namespaces": units,
             "name_fields": ["full_name"],
             "title_field": "title",
             "require_title": True,
             "email_field": "email",
             **link,
             "ladder_filter": _LADDER,
         }}
        for unit in units
    ]


# PHHP: the UF Health Directory's public API (documented at
# directory.ufhealth.org/api-documentation, no key for the public tier) lists a
# department's profiles at ``departments/deptid/<id>/profiles``. PHHP's people
# sit under three department roots (counts verified 2026-10-11): the college
# tree (33000000, 980 profiles incl. Clinical & Health Psychology, PT, OT, SLHS,
# HSA, EGH), Biostatistics (36010000, 103) and Epidemiology (36020000, 154) —
# the last two are PHHP-COM units outside the college tree. The only research
# text a profile carries as short source-stated terms is ``research_interests``
# (a list); ``research_summary`` is bio prose wrapped in <p>, so it is not read.
# The list is nested at data.results.profiles and pages with ``page=N``.
_PHHP_API = ("https://directory.ufhealth.org/webservices/v1.1/departments/"
             "deptid/{}/profiles?includeIndirect=1&pagesize=500"
             "&fields=slug,full_name,title,email,profile_url,research_interests")
# The old Apollo feed paged alphabetically (by first name) into PHHP / PHHP2 /
# PHHP3, and ids hash short+name. The college tree reuses those three shorts
# split at the same first-name boundaries (the 132 stored rows: PHHP runs
# "Adetola…" to "John Lednicky", PHHP2 "Jose F Colon-Burgos" to "Takis Benos",
# PHHP3 "Tanja Taivassalo" on) so a person still listed under the same name keeps
# their id (81 of the 132 on 2026-10-11). Biostatistics and Epidemiology are
# separate URLs, hence separate shorts (a short is one URL), so their people get
# new ids even where a stored row exists; that row is retired, and the tombstone
# pass folds it into the new row that carries its address. Every page states the
# tree's size at ``data.count`` (``total_key``), and every row has its own
# ``slug`` (``total_distinct_key``; the profile link is built from it, and rows
# with no title or email still carry one): a unit may retire only after reading
# that many different slugs. A page that fails to load, or a reorder between
# page requests that repeats one row and skips another, retires nobody. A stored
# person the directory still lists is kept even when the gate drops their row
# (Thomas A Pearson, listed under Epidemiology with no title).
_PHHP_PAGE1 = r"^(?:[A-I]|J(?:[^a-z]|[a-n]|o[a-h]))"  # "J. Glenn" sorts before "Ja"
_PHHP_PAGE3 = r"^(?:T[b-z]|Ta[n-z]|[U-Z])"
# Many PHHP titles are HR shorthand: "AST PROF", "CLIN ASO PROF", "RES AST PROF",
# "PROF, INTERIM CHAIR", "CHAIR & PROF". "PROF" counts only as a rank of its
# own: it starts the title or follows a separator (& , ; | /) or a rank word
# (AST, ASO, ASST, ASSOC, CLIN, RES, INSTR), and it ends the title or meets a
# separator. "PROF DEV COORD", "ASST TO PROF", "IT PROF'L", "VST PROF" and
# "PROF EMRT" stay out. The shorthand for courtesy is an upper-case "CO" word
# ("CO CLIN ASO PROF"), dropped like "courtesy", and so are ADJ, VIS, EMER and
# RETIRED, the shorthand for the ladder's other drops ("ADJ LECTURER", "PROF,
# RETIRED").
_PHHP_LADDER = {
    "require": _LADDER["require"]
    + r"|(?:^|[&,;|/]\s*|\b(?:ast|aso|asst|assoc|clin|res|instr)\s+)prof\b"
    r"(?=\s*(?:$|[,&;|/]))",
    "drop": _LADDER["drop"]
    + r"|(?-i:\bCO\s)|\badj\b|\bvis\b|\bemer\b|\bretired\b",
}
# json_dir lets a record with NO title through; "require" on the title field
# drops those (staff, students, grad assistants carry none or a non-faculty one).
_PHHP_FACULTY = {"field": "title", "include": _PHHP_LADDER["require"]}


def _phhp(short: str, deptid: str, *name_gates: dict) -> dict:
    return {
        "short": short, "name": "College of Public Health & Health Professions",
        "majors": ["Health Science", "Public Health",
                   "Communication Sciences and Disorders"],
        "directory_url": "https://phhp.ufl.edu/about/phhp-faculty-and-staff/",
        "json_dir": {
            "url": _PHHP_API.format(deptid),
            "paginate": {"param": "page", "max": 4},
            "records_key": "data.results.profiles",
            "total_key": "data.count",
            "total_distinct_key": "slug",
            "name_fields": ["full_name"],
            "title_field": "title",
            "email_field": "email",
            "link_field": "profile_url",
            "research_field": ["research_interests[]"],
            "field_filters": [_PHHP_FACULTY, *name_gates],
            "ladder_filter": _PHHP_LADDER,
        },
    }


def _arts(short: str, name: str, majors: list[str], slug: str,
          pages: int, id_names: dict[str, str] | None = None) -> list[dict]:
    """A College of the Arts school directory: ``pages`` units that each read
    all of its pages.

    The units were once one per ``?paged=N`` page, so each stored id carries
    the page its person was first read from, and a person the directory moved
    to another page was minted again there. Each unit now keeps the people the
    corpus holds under it, whatever page lists them today; a person new to the
    corpus goes to the first unit (``id_namespaces``). An overshoot page
    renders zero cards, which parses to zero records safely."""
    base = f"https://arts.ufl.edu/programs-schools/{slug}/directory/"
    units = [short if n == 1 else f"{short}{n}" for n in range(1, pages + 1)]
    entries = []
    for unit in units:
        entries.append({
            "short": unit, "name": name,
            "majors": majors, "directory_url": base,
            **({"id_names": id_names} if id_names else {}),
            "scrape": {
                "url": base,
                "extra_urls": [f"{base}?paged={n}" for n in range(2, pages + 1)],
                "id_namespaces": units,
                "selectors": {
                    "card": "article.card-with-image",
                    "name": ".linked-title__link",
                    "link": ".linked-title__link",
                    "title": ".profile-card__titles",
                    "email": ".profile-card__contact-email a[href^='mailto:']",
                    # First unit-list item is the person's area/program
                    # ("Composition, Theory & Technology"); the second is the
                    # school name, which is furniture. A single-item list IS
                    # the bare school name — skip those cards entirely.
                    "research_items":
                        "li.unit-list__unit:first-of-type:not(:only-of-type)",
                },
                "ladder_filter": _LADDER,
            },
        })
    return entries


def _coe_page(n: int) -> dict:
    """College of Education via the /faculty/ subsite's standard wp/v2 route
    (the college's own /faculty/query endpoint returns ``posts: null`` past
    the last page, which json_dir cannot survive). ACF fields carry the
    person's display name, rank, and email; ``link`` is the public profile.
    Page 3 is headroom — wp/v2 400s past the last page, which is caught."""
    return {
        "short": "COE" if n == 1 else f"COE{n}",
        "name": "College of Education",
        "majors": ["Education Sciences", "Early Childhood Education"],
        "directory_url": "https://education.ufl.edu/faculty/",
        "json_dir": {
            "url": ("https://education.ufl.edu/faculty/wp-json/wp/v2/posts"
                    f"?per_page=100&page={n}"),
            "name_fields": ["acf.display_name"],
            "title_field": "acf.titles",
            "email_field": "acf.email",
            "link_field": "link",
            "ladder_filter": _LADDER,
        },
    }


SCHOOL: dict = {
    "school_slug": "uf",
    "source": "uf_faculty",
    "organization": "University of Florida",
    "location": "Gainesville, FL",
    "id_prefix": "uf",
    "audience": "unknown",
    "work_auth_notes": (
        "External campus (University of Florida) — work authorization depends "
        "on the arrangement; ask the professor."
    ),
    "departments": [
        # ---- Herbert Wertheim College of Engineering ----------------------
        _conn("CISE", "Computer & Information Science & Engineering",
              ["Computer Science"], "https://www.cise.ufl.edu/people/faculty/"),
        _conn("ECE", "Electrical & Computer Engineering",
              ["Electrical Engineering", "Computer Engineering"],
              "https://www.ece.ufl.edu/people/faculty/",
              research_re=_CONN_RI_RE),
        _conn("MAE", "Mechanical & Aerospace Engineering",
              ["Mechanical Engineering", "Aerospace Engineering"],
              "https://mae.ufl.edu/people/faculty/"),
        _conn("BME", "J. Crayton Pruitt Family Biomedical Engineering",
              ["Biomedical Engineering"],
              "https://www.bme.ufl.edu/people/faculty/",
              card=_CONN_PRIMARY_CARD, research=".cn-excerpt"),
        _conn("MSE", "Materials Science & Engineering",
              ["Materials Science and Engineering", "Nuclear Engineering"],
              "https://mse.ufl.edu/faculty/", research_re=_CONN_RI_RE),
        _conn("CHE", "Chemical Engineering", ["Chemical Engineering"],
              "https://www.che.ufl.edu/people/faculty/",
              card=_CONN_PRIMARY_CARD),
        _conn("ESSIE", "Engineering School of Sustainable Infrastructure & Environment",
              ["Civil Engineering", "Environmental Engineering"],
              "https://www.essie.ufl.edu/people/faculty/"),
        _fl("ISE", "Industrial & Systems Engineering",
            ["Industrial and Systems Engineering"],
            "https://www.ise.ufl.edu/people/faculty/"),
        # ABE (IFAS TerminalFour): /people/faculty/ 403s — only /people/ works
        # (staff mixed in, title-gated). A card's icon row links its
        # /people/faculty/<slug>/ profile where one exists (41 of 67
        # professors on 2026-10-09); the rest point at the roster page.
        {
            "short": "ABE", "name": "Agricultural & Biological Engineering",
            "majors": ["Agricultural and Biological Engineering",
                       "Biological Engineering"],
            "directory_url": "https://abe.ufl.edu/people/",
            "scrape": {
                "url": "https://abe.ufl.edu/people/",
                "selectors": {"card": ".card-skinny", "name": "h3.card-title",
                              # Some names carry ", P.E." (First Last format).
                              "name_strip": r"\s*,.*$",
                              "title": "p.card-text strong",
                              "email": "a[href^='mailto:']",
                              "link": "a[href*='/people/faculty/']"},
                "ladder_filter": _LADDER,
            },
        },
        # ---- College of Liberal Arts and Sciences -------------------------
        {
            "short": "PHY", "name": "Department of Physics", "majors": ["Physics"],
            "directory_url": _PHY_DIRECTORY,
            "profile_id_names": _PHY_PROFILE_ID_NAMES,
            "scrape": {
                "url": _PHY_DIRECTORY,
                "selectors": {
                    "card": "article.ufclas-team-grid__item",
                    "name": "h3.ufclas-team-grid__name",
                    "directory_rank": _physics_rank,
                    "link": _PHY_BIO_LINK,
                    "email": ".ufclas-team-grid__email a[href^='mailto:']",
                },
                "section_filter": {"heading": "h2", "include": "^Faculty$"},
                "ladder_filter": {
                    "require": r"\bprofessor\b|\blecturer\b",
                    "drop": r"emerit|scientist|affiliate|research professor",
                },
            },
        },
        _fl("CHM", "Department of Chemistry", ["Chemistry"],
            "https://www.chem.ufl.edu/people/faculty/"),
        # Math table merges name+rank+(school, year)+areas into one cell: the
        # name is the cell's anchor, the rank comes from title_re, the areas
        # from the line after the credential parenthetical.
        {
            "short": "MATH", "name": "Department of Mathematics",
            "majors": ["Mathematics"],
            "directory_url": "https://math.ufl.edu/people/faculty/",
            "scrape": {
                "url": "https://math.ufl.edu/people/faculty/",
                "selectors": {
                    "card": "table tr",
                    "name": "td.column-2 a",
                    "link": "td.column-2 a",
                    "title_re": (r"\b((?:(?:Assistant|Associate|Distinguished|"
                                 r"Graduate|Visiting|Emeritus|Instructional|"
                                 r"Research)\s+)*(?:Professor|Lecturer|"
                                 r"Instructor)(?:\s+Emeritus)?)"),
                    "research_re": r"\([^()]*\d{4}\)\s*<br/?>\s*([^<]{3,150})",
                    "email": "td.column-3",
                },
                "name_flip": True,
                "ladder_filter": {"require": r"\bprofessor\b|\blecturer\b",
                                  "drop": r"emerit"},
            },
        },
        _clas("STA", "Department of Statistics", ["Statistics"],
              "https://stat.ufl.edu/people/faculty/",
              research=".ufclas-team-list__summary"),
        # Biology is the cards variant: each card labels a "Research Interests:"
        # line (comma list) — bounded so the trailing "Pronouns:/Profile:" spans
        # never ride in.
        _clas("BIO", "Department of Biology", ["Biology"],
              "https://biology.ufl.edu/people/faculty/",
              research_re=r"Research Interests:\s*</strong>\s*([^<]+)"),
        _clas("PSY", "Department of Psychology", ["Psychology"],
              "https://psych.ufl.edu/people/faculty/"),
        _clas("AST", "Department of Astronomy", ["Astronomy", "Physics"],
              "https://astro.ufl.edu/people/faculty/"),
        # Geology's list summary ("Areas of Interest: …") is cleaner and cheaper
        # than the per-profile pass; keep the enrich as a fallback for the ~11
        # cards with no summary.
        _clas("GLY", "Department of Geological Sciences",
              ["Geology", "Environmental Science"],
              "https://geology.ufl.edu/people/faculty/", enrich=_GLY_ENRICH,
              research=".ufclas-team-list__summary"),
        # Political Science wraps each area in a <strong> (with a ">" breadcrumb
        # span between) — take the strongs as atomic chips.
        _clas("POS", "Department of Political Science", ["Political Science"],
              "https://polisci.ufl.edu/people/faculty/",
              research_items=".ufclas-team-list__summary strong"),
        _clas("GEO", "Department of Geography", ["Geography"],
              "https://geog.ufl.edu/people/faculty/"),
        # Economics uses the team-grid cards; some positions read
        # "Professor - <areas>", so the areas are split off the rank.
        {
            "short": "ECO", "name": "Department of Economics", "majors": ["Economics"],
            "directory_url": "https://economics.clas.ufl.edu/people/faculty/",
            "scrape": {
                "url": "https://economics.clas.ufl.edu/people/faculty/",
                "selectors": {"card": "article.ufclas-team-grid__item",
                              "name": "h3.ufclas-team-grid__name",
                              "link": ".ufclas-team-grid__image a",
                              "title": ".ufclas-team-grid__position",
                              "title_strip_after": r"\s+-\s+",
                              "research_re": r"ufclas-team-grid__position\">[^<]*?\s-\s+([^<]+)<",
                              "email": ".ufclas-team-grid__email a[href^='mailto:']"},
                "ladder_filter": _CLAS_LADDER,
            },
        },
        # Anthropology uses the team-grid cards (no subfield on them).
        {
            "short": "ANT", "name": "Department of Anthropology",
            "majors": ["Anthropology"],
            "directory_url": "https://anthro.ufl.edu/people/faculty/",
            # The cards print fuller or shorter names than the table did.
            "id_names": {
                "Daniel Contreras": "Dan Contreras", "James M. Davidson": "James Davidson",
                "Katherine Grillo": "Kate Grillo", "Jeffrey C. Johnson": "Jeff Johnson",
                "Marit Tolo Østebø": "Marit Østebø", "Whit Schroder": "Whittaker Schroder",
                "Rick Stepp": "John Richard Stepp", "Adrienne E. Strong": "Adrienne Strong",
                "Catherine M. Tucker": "Catherine May Tucker",
            },
            "scrape": {
                "url": "https://anthro.ufl.edu/people/faculty/",
                "selectors": {"card": "article.ufclas-team-grid__item",
                              "name": "h3.ufclas-team-grid__name",
                              "link": ".ufclas-team-grid__image a",
                              "title": ".ufclas-team-grid__position",
                              # One card's address ends ".efu". A card read
                              # without an address keeps the stored one.
                              "email": ".ufclas-team-grid__email a[href^='mailto:'][href$='.edu' i]"},
                "ladder_filter": {"require": r"\bprofessor\b|\blecturer\b",
                                  "drop": r"emerit"},
            },
        },
        # English uses the UF faculty card but publishes the specialty in the
        # second paragraph. The active roster has a separate emeriti directory.
        {
            "short": "ENG", "name": "Department of English",
            "majors": ["English", "Creative Writing"],
            "directory_url": "https://english.ufl.edu/faculty-listing/",
            "scrape": {
                "url": "https://english.ufl.edu/faculty-listing/",
                "selectors": {"card": ".faculty-listing-item",
                              "name": ".faculty-listing-bio p:first-child",
                              "link": ".faculty-listing-bio > a[href]",
                              "research": ".faculty-listing-bio p:nth-of-type(2)"},
            },
        },
        # ---- Professional colleges ----------------------------------------
        _fl("LAW", "Levin College of Law", ["Political Science", "Criminology"],
            "https://www.law.ufl.edu/faculty/",
            card=".faculty-listing-item[data-emeritus='false']",
            ladder=_LADDER_WIDE),
        _fl("JOU", "College of Journalism and Communications",
            ["Journalism", "Advertising", "Public Relations",
             "Media Production, Management, and Technology"],
            "https://www.jou.ufl.edu/directory/",
            card=".faculty-listing-item.faculty", ladder=_LADDER_WIDE),
        # DCP MixItUp grid (all depts incl. Rinker Construction).
        {
            "short": "DCP", "name": "College of Design, Construction and Planning",
            "majors": ["Architecture", "Interior Design", "Landscape Architecture",
                       "Sustainability and the Built Environment",
                       "Construction Management", "Urban and Regional Planning"],
            "directory_url": "https://dcp.ufl.edu/faculty/",
            "scrape": {
                "url": "https://dcp.ufl.edu/faculty/",
                "selectors": {"card": "div.mix", "name": ".name-header",
                              "link": "a[href*='/faculties/']",
                              "title": ".fc-title",
                              "email": "a[href^='mailto:']"},
                "ladder_filter": _LADDER,
            },
        },
        _fl("HHP", "College of Health & Human Performance",
            ["Applied Physiology and Kinesiology", "Health Education and Behavior",
             "Sport Management", "Tourism, Hospitality and Event Management"],
            "https://hhp.ufl.edu/directory/"),
        # Warrington: one JSON call, whole college (FSOA/FIRE/ISOM/MKG/MGT…).
        {
            "short": "WCB", "name": "Warrington College of Business",
            "majors": ["Finance", "Marketing", "Management",
                       "Information Systems", "Accounting"],
            "directory_url": "https://warrington.ufl.edu/directory/",
            "json_dir": {
                "url": ("https://warrington.ufl.edu/wp-admin/admin-ajax.php"
                        "?action=wcb_directory_list_profiles"),
                "name_fields": ["FIRST_NAME_DISPLAY", "LAST_NAME_DISPLAY"],
                "title_field": "title",
                "email_field": "ufBusinessEmail",
                # linkName is a bare slug; the directory links each card to
                # /directory/<linkName>/ (rendered 2026-10-09; an unknown slug
                # 404s).
                "link_field": "__no_public_url_in_feed__",
                "link_template": "https://warrington.ufl.edu/directory/{linkName}/",
                "research_field": "researchTags",
                "field_filters": [
                    {"field": "isFaculty", "include": r"^1$"},
                    {"field": "emeritus", "exclude": r"^1$"},
                ],
                "ladder_filter": _LADDER,
            },
        },
        _coe_page(1), _coe_page(2), _coe_page(3),
        *_apollo("COP", "College of Pharmacy",
                 ["Pharmaceutical Sciences", "Chemistry", "Biology"],
                 "pharmacy.ufl.edu", 5,
                 "https://pharmacy.ufl.edu/the-college/faculty-staff/faculty-directory/",
                 profile_base="https://pharmacy.ufl.edu"),
        *_apollo("NUR", "College of Nursing", ["Nursing"],
                 "nursing.ufl.edu", 3,
                 "https://nursing.ufl.edu/faculty/faculty-directory/",
                 profile_base="https://nursing.ufl.edu"),
        _phhp("PHHP", "33000000", {"field": "full_name", "include": _PHHP_PAGE1}),
        _phhp("PHHP2", "33000000", {"field": "full_name", "exclude": _PHHP_PAGE1},
              {"field": "full_name", "exclude": _PHHP_PAGE3}),
        _phhp("PHHP3", "33000000", {"field": "full_name", "include": _PHHP_PAGE3}),
        _phhp("PHHP4", "36010000"),  # Biostatistics
        _phhp("PHHP5", "36020000"),  # Epidemiology
        *_apollo("CVM", "College of Veterinary Medicine",
                 ["Animal Sciences", "Biology", "Microbiology and Cell Science"],
                 "vetmed.ufl.edu", 4,
                 "https://www.vetmed.ufl.edu/about-the-college/directory/",
                 profile_base="https://www.vetmed.ufl.edu"),
        # ---- College of the Arts (three school directories; the college-wide
        # /directory/ can't be paginated — see module docstring).
        # One card dropped its middle name between 2026-11-20 and 11-27; the
        # profile link and address on it are unchanged.
        *_arts("ART", "School of Art + Art History",
               ["Art", "Art History", "Graphic Design"],
               "school-of-art-art-history", 5,
               id_names={"Sean Miller": "Sean Owen Miller"}),
        *_arts("MUS", "School of Music", ["Music"], "school-of-music", 6),
        *_arts("THD", "School of Theatre + Dance", ["Theatre", "Dance"],
               "school-of-theatre-dance", 5),
        # ---- IFAS Animal Sciences: active faculty are h2-name cards; the
        # tables on the same page hold ONLY emeriti/staff/students and are
        # never selected. :has(h3, h4) drops the Sustaining Courtesy Faculty
        # cards (no title element → would default to "Professor").
        {
            "short": "ANS", "name": "Department of Animal Sciences",
            "majors": ["Animal Sciences"],
            "directory_url": "https://animal.ifas.ufl.edu/people/",
            "scrape": {
                "url": "https://animal.ifas.ufl.edu/people/",
                "selectors": {"card": "div.inner-right-top:has(h3, h4)",
                              "name": "h2", "title": "h3, h4",
                              "email": "a[href^='mailto:']"},
                "ladder_filter": {"require": r"\bprofessor\b|\blecturer\b",
                                  "drop": r"emerit|courtesy|scientist"},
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
