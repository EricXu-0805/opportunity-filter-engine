"""Texas A&M University faculty config (via the faculty_graph engine).

TAMU's directories fall into seven markup families, live-verified
2026-07-18 unless a family gives a later date (no Cloudflare challenges
anywhere at a polite throttle; two UA regimes — see the VMBS note):

* **Cascade profile JSON** (College of Engineering + College of Arts &
  Sciences): ONE college-wide feed at ``/profile-data.json`` — an array of
  ``{name, tag[], link, titles[], email}`` rendered client-side by
  cfprofiles.js, so the engine reads the feed directly (``json_dir``). The
  ``tag`` array mixes role tags (Faculty / Staff / Research Staff / Emeritus
  Faculty / Qatar Faculty / …) with department slugs, so each department entry
  filters on its slug AND requires the exact ``Faculty`` role tag (verified:
  Engineering 1582 people → 754 Faculty / 752 emailed; ArtSci 2989 → 1017 /
  1005 emailed; per-dept slug counts match the config's estimates exactly).
  Titles carry an "… Emeritus" tail on the few Faculty+Emeritus double-tags —
  the ladder drop catches them. Profile pages keep a CLEAN research list
  (Engineering ``#researchinterest li``, ArtSci ``#researchareas li``), wired
  as the gated per-profile enrichment pass.

* **AgriLife WordPress people listing** (14 College of Agriculture & Life
  Sciences dept subdomains): server-rendered ``.people-listing-item`` cards at
  ``/types/faculty/`` (the URL facet already excludes staff/grads/postdocs).
  Emails are Cloudflare-obfuscated cfemail hex on the card — the engine's
  decoder recovers them. ``page/N`` pagination links all render the IDENTICAL
  full list (verified soilcrop p1==p2), so one fetch suffices. Many titles are
  ``Rank<br>specialty-or-admin-role`` — the second line is often an ADMIN role
  ("Associate Department Head…"), so it is NOT harvested as research; a
  boundary split keeps just the rank. biochemistry.tamu.edu 403s the spoofed
  Chrome UA but 200s an honest curl UA (inverted WAF) — per-dept ``ua``.

* **TAMU Health person-wrapper** (Pharmacy all-staff page, Nursing
  faculty-only page): server-rendered ``.person-wrapper`` cards with name,
  multiple ``.title`` divs, plain mailto and a "…'s bio" profile link. Staff
  are dropped by a field filter over the card's full title set (a dean whose
  FIRST title is "Dean" but who is also a Professor stays — verified split:
  Pharmacy 57 keep / 63 staff drop).

* **VMBS directory** (4 School of Veterinary Medicine dept subdomains):
  server-rendered ``a.directory__listing`` cards at ``/people/faculty/``.
  INVERTED WAF: 403 to the spoofed Chrome UA, 200 to a plain curl UA — the
  scrape AND the profile-enrich pass both ride ``ua: curl``. Profile pages
  publish a mailto (@cvm.tamu.edu), wired as the gated email enrich.

* **Bush School directory** (INTA / POLS / PSAA; since 2026-11 the department
  faculty pages redirect away): ``div.linked-card--directory`` cards with name,
  profile link and full title, 12 a page behind a ``/page/N/`` path pager. No
  address on the listing.

* **Education & Human Development custom directory**
  (directory.education.tamu.edu): the ``et=f&number_per_page=all`` facet
  returns all 281 faculty in ONE server-rendered page — but listing names are
  ALL-CAPS ("ACOSTA, SANDRA"), so the config walks the per-person profile
  pages instead (``sitemap`` source with ``list_pages``): profiles carry the
  proper-cased ``.full_name``, the rank, and a plain mailto (verified on
  sacosta + jwahn). ~281 throttled profile fetches per refresh.

* **Linked-card directories with the rank on the profile** (Mays Business
  School, School of Architecture, School of Performance/Visualization/Fine
  Arts; their WordPress REST feeds list nobody any more): the Bush School's
  ``div.linked-card--directory`` cards behind the same ``/page/N/`` pager. A
  card prints one line of the person's title and no address; the profile
  prints the full title, a mailto and the person's own interest lists. Mays's
  faculty view lists 35 people, so its whole directory is read (577 cards on
  2026-12-17: faculty, staff and doctoral students) and the rank gate sorts
  it; Architecture is read as its three departments' faculty views; PVFA as
  its faculty view. The three hosts' robots.txt state ``Crawl-delay: 10``
  (``ucb_common.HOST_CRAWL_DELAY``), and at that pace a fetch per card would
  take two and a half hours: the 2026-12-22 refresh asked for a profile per
  card at about 75 requests a minute, and each host answered 429 within the
  minute. So a card's own line settles rank wherever it states one (384 of
  the 844 cards on 2026-12-17; 89 more carry a word the gate drops). A
  profile is read for rank only where the card prints an office alone, 45 a
  week, Mays's only for a person the corpus holds. A ranked card's profile
  is read once, for the address and interests, six people a unit each week
  (``rank_from_card``). About 100 requests a week, 18 minutes at the hosts'
  pace, and up to 30 more while profiles are still unread. Architecture's
  profiles print the address through Cloudflare's email protection, which
  is not decoded.
  The school lists its dean and two center directors outside those views;
  absence holds keep their rows.

Single source ("tamu_faculty"); department rides each record, ids namespaced
by department short-code.

Deferred units (and why):

* School of Law — ``law.tamu.edu/profile-data.json`` is MALFORMED (384 lines
  of unrendered ``${str.replaceAll…}`` template literals in sortname/firstname
  break strict JSON parsing; verified 2026-07-18) and the listing page is
  client-rendered from that same feed. Needs a bespoke sanitizer the engine
  doesn't have.
* School of Public Health + College of Dentistry — their
  ``/_json-data/json-profile-data.json`` is a dict KEYED BY PERSON SLUG with
  dict values (no list anywhere); the engine's ``json_dir`` consumes arrays or
  dict-with-list-values only, and the HTML directory pages are client-rendered
  from the same feed (verified: zero ``.person-wrapper`` cards). Engine
  limitation — needs a records-from-dict-values option. (SPH also publishes
  NO email anywhere; Dentistry profiles do carry mailto.)
* College of Medicine — ~9 heterogeneous per-dept layouts off the
  faculty-listings hub; the college JSON feed is a test stub. Needs bespoke
  configs per department.
* VLCS (Large Animal Clinical Sciences) — 403 (Chrome UA) and 404 on
  ``/people/faculty/`` (plain UA); no working listing found.
* TAMU Galveston + TAMU Qatar — separate branch campuses with their own
  OpenAlex IDs; Qatar people in the Engineering feed carry the "Qatar
  Faculty" tag (not "Faculty") and are excluded by the exact-tag gate.
* University Libraries faculty — low research-matching value.
* Mitchell Institute / Cyclotron / Hagler — member faculty already ride the
  college feeds (institute name appears as an extra tag).
* Bush School DC teaching site — small satellite roster.
"""

from __future__ import annotations

from src.normalizers.deactivate_stale_faculty import canonical_profile_url

from .. import faculty_graph

# Retired / non-home ranks. The Cascade feeds' Faculty tag and the AgriLife /
# VMBS faculty URL facets already exclude staff and students, so the title
# gate's job is the emeritus/visiting/adjunct stragglers.
_DROP_RETIRED = {"drop": r"emerit|visiting|adjunct"}

_YI_ECE_PROFILE = {
    "name": "Su-in Yi", "names": ("Suin Yi", "Su-in Yi"),
    "profile": "engineering.tamu.edu/electrical/profiles/yi-suin.html",
    "email": "yisuin@tamu.edu",
}
_ENGINEERING_DIRECTORY = "https://engineering.tamu.edu/profile-data.json"

# Rosters that mix professorial faculty with staff/coordinators and only
# reveal the rank per profile: require a teaching rank outright.
_LADDER_STRICT = {"require": r"professor|lecturer|instructor",
                  "drop": r"emerit|visiting|adjunct"}

# Honest tool UA for the inverted-WAF hosts (vetmed dept subdomains +
# biochemistry.tamu.edu 403 the spoofed Chrome UA but pass curl).
_CURL_UA = "curl/8.7.1"


# ---- Cascade profile JSON (Engineering + Arts & Sciences) ------------------

def _cascade(short: str, name: str, majors: list[str], tag: str, base: str,
             research_items: str) -> dict:
    """One department slice of a college-wide ``/profile-data.json`` feed."""
    return {
        "short": short, "name": name, "majors": majors,
        "directory_url": f"{base}/profile-data.json",
        "json_dir": {
            "url": f"{base}/profile-data.json",
            "name_fields": ["name"],
            # tag[] holds role tags AND dept slugs: membership on the dept slug
            # + exact "Faculty" role (a person tagged only "Emeritus Faculty" /
            # "Qatar Faculty" / "Staff" never matches the exact string).
            "filter_field": "tag", "filter_value": tag,
            "status_field": "tag", "status_value": "Faculty",
            "title_field": "titles",  # list; joined — ladder gate sees all roles
            "email_field": "email",
            "link_field": "link", "link_base": base,
            "ladder_filter": _DROP_RETIRED,
        },
        # Profiles keep a clean bulleted research list; the outer wrapper <li>
        # of the nested list concatenates every item and self-drops on the
        # items-cleaner's length gate, so the bare "li" selector is safe.
        "profile_enrich": {"research_items_selector": research_items,
                           "throttle": 0.2},
    }


def _eng(short: str, name: str, majors: list[str], tag: str) -> dict:
    return _cascade(short, name, majors, tag, "https://engineering.tamu.edu",
                    "#researchinterest li")


def _artsci(short: str, name: str, majors: list[str], tag: str) -> dict:
    return _cascade(short, name, majors, tag, "https://artsci.tamu.edu",
                    "#researchareas li")


# ---- AgriLife WordPress people listing -------------------------------------

# Many titles are "Rank<br>specialty-or-admin-line"; get_text merges the lines,
# so split right after the rank word when the next word is capitalized (the
# merged second line), but never before "Emeritus" — the ladder drop needs it.
_AGRILIFE_SELECTORS = {
    "card": ".people-listing-item",
    "name": ".people-name a",
    "link": ".people-name a",
    "title": ".people-title",
    "title_strip_after": r"(?:(?<=Professor)|(?<=Lecturer)|(?<=Instructor))\s+(?!Emeritus)(?=[A-Z])",
    # cfemail hex on the card anchor's inner span (engine decoder), or a plain
    # mailto on the depts outside the Cloudflare-fronted network (biochemistry).
    "email": ".people-email a",
}


def _agrilife(short: str, name: str, majors: list[str], host: str,
              ua: str | None = None) -> dict:
    url = f"https://{host}/types/faculty/"
    scrape: dict = {"url": url, "selectors": _AGRILIFE_SELECTORS,
                    "ladder_filter": _DROP_RETIRED}
    if ua:
        scrape["ua"] = ua
    # The listing card carries no research; each profile publishes a clean
    # "Areas of Expertise" <h2> + <ul><li> chip list (distinct from the prose
    # "Professional Summary" we avoid). Env-gated research-only pass — the card
    # already supplies name/title/email, so this fetch fills only keywords.
    enrich: dict = {
        "research_items_selector": 'h2:-soup-contains("Areas of Expertise") + ul li',
        "throttle": 0.2,
    }
    if ua:
        enrich["ua"] = ua
    scrape["profile_enrich"] = enrich
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url, "scrape": scrape}


# ---- TAMU Health person-wrapper (Pharmacy, Nursing) ------------------------

# A card carries SEVERAL .title divs ("Dean", then "… Professor of
# Pharmaceutical Sciences"): the title selector picks the first professorial
# one, and the field filter over the whole card body drops pure-staff cards
# (directors/coordinators/research scientists) that have none.
_HEALTH_SELECTORS = {
    "card": ".person-wrapper",
    "name": ".font-size-1_75",
    "link": "a.bio",
    "title": (".title:-soup-contains('Professor'), "
              ".title:-soup-contains('Lecturer'), "
              ".title:-soup-contains('Instructor')"),
    "email": ".email a[href^='mailto:']",
}

_HEALTH_FIELD_FILTER = {"selector": ".person-info",
                        "include": r"professor|lecturer|instructor"}


def _health(short: str, name: str, majors: list[str], url: str) -> dict:
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url,
            "scrape": {"url": url, "selectors": _HEALTH_SELECTORS,
                       "field_filter": _HEALTH_FIELD_FILTER,
                       "ladder_filter": _DROP_RETIRED,
                       # Profiles carry a clean "Research Interests" <h2> +
                       # <ul><li> chip list; env-gated research-only pass.
                       "profile_enrich": {
                           "research_items_selector":
                               'h2:-soup-contains("Research Interests") + ul li',
                           "throttle": 0.2,
                       }}}


# ---- VMBS directory (vet-school dept subdomains; curl UA required) ---------

_VMBS_SELECTORS = {
    "card": "a.directory__listing",
    "name": ".listing__info .name",
    "link": ":self",
    "title": ".listing__info .title",
}


def _vmbs(short: str, name: str, majors: list[str], host: str) -> dict:
    url = f"https://{host}/people/faculty/"
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url,
            "scrape": {"url": url, "selectors": _VMBS_SELECTORS,
                       "ua": _CURL_UA,
                       "ladder_filter": _LADDER_STRICT,
                       # Profiles publish the @cvm.tamu.edu mailto the listing
                       # omits; same inverted WAF as the listing → curl UA.
                       "profile_enrich": {
                           "email_selector": "a[href^='mailto:']",
                           "email_drop": r"^[^@]*$",
                           "ua": _CURL_UA,
                           "throttle": 0.2,
                       }}}


# ---- Bush School directory ---------------------------------------------------

_BUSH_SELECTORS = {
    "card": "div.linked-card--directory",
    "name": "a.linked-card__link",
    "link": "a.linked-card__link",
    "title": "span.linked-card__title",
    # A professor of the practice Geography also holds: the directory profile
    # prints the address the Geography row stores (read 2026-12-03). With the
    # Geography page as the card's link the row is left to the stored one.
    "reviewed_profile_links": {
        ("https://bush.tamu.edu/directory/elizabeth-sherman/", "Elizabeth Sherman"):
            "https://artsci.tamu.edu/geography/contact/profiles/elizabeth-sherman.html",
    },
}

# Bush lists professors of the practice and senior fellows who teach; keep
# fellow-titled faculty. The faculty view titles a professor who holds an
# office by the office alone ("Associate Dean for Research", "Director of
# ..."), so a dean or director card there is a professor, not staff.
_BUSH_LADDER = {"require": r"professor|lecturer|\bfellow\b|\bdean\b|\bdirector\b",
                "drop": r"emerit|visiting"}


def _bush(short: str, name: str, majors: list[str], team: str) -> dict:
    # The department's faculty view of the school directory, as the school's
    # own menu links it; 12 cards a page.
    url = ("https://bush.tamu.edu/directory/?filter%5Blocation%5D=&filter%5Bteam%5D="
           f"{team}&filter%5Bresearch_affiliation%5D=&filter%5Brole%5D=faculty&s=")
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url,
            "scrape": {"url": url, "selectors": _BUSH_SELECTORS,
                       "ladder_filter": _BUSH_LADDER,
                       "paginate": {"mode": "path", "param": "page", "start": 2, "max": 12}}}


# ---- Linked-card directories whose profile carries the rank -----------------

_CARD_SELECTORS = {k: _BUSH_SELECTORS[k] for k in ("card", "name", "link", "title")}

# The person's own lists on the profile: the "Areas of Expertise" tags (one tag
# is printed bare, several as a list), and the items under a "Research
# Interests" or "Scholarly Interests" heading.
_EXPERTISE = 'span.profile-preview__label:-soup-contains("Areas of Expertise")'
_INTERESTS_HEADING = 'h2:-soup-contains("Research Interests", "Scholarly Interests")'
_OWN_INTERESTS = f"div.section-intro:has({_INTERESTS_HEADING}) + div :is(h3, li)"
_CARD_INTERESTS = f"{_EXPERTISE} + a.tag, {_EXPERTISE} + ul.tag-collection a.tag, {_OWN_INTERESTS}"

# Mays tags its people from one school-wide list of thirty specialties and
# course prefixes (ACCT, BUAD, ...). A specialty stands in where the profile
# has no interests section of the person's own; a prefix never does.
_MAYS_SPECIALTY = "a.tag:not({})".format(", ".join(
    f'[href$="/academic-specialty/{prefix}/"]'
    for prefix in ("acct", "bsb", "buad", "finc", "mgmt", "misy", "mktg", "mre", "scmt")))
_NO_OWN_INTERESTS = f"main:not(:has({_INTERESTS_HEADING}))"
_MAYS_INTERESTS = (f"{_NO_OWN_INTERESTS} {_EXPERTISE} + {_MAYS_SPECIALTY}, "
                   f"{_NO_OWN_INTERESTS} {_EXPERTISE} + ul.tag-collection {_MAYS_SPECIALTY}, {_OWN_INTERESTS}")


def _carded(short: str, name: str, majors: list[str], url: str, pages: int,
            ladder: dict = _LADDER_STRICT, interests: str = _CARD_INTERESTS,
            known_only: bool = False) -> dict:
    """A directory of linked cards on a host that asks for ten seconds between
    requests (``ucb_common.HOST_CRAWL_DELAY``).

    A card prints one line of the person's title, for an office holder the
    office alone; the profile prints all of it, and the address and interests
    the card leaves out. A card that states a rank is judged by it. One that
    prints an office alone is judged by the profile's title, read each week
    (under ``known_only`` for a person the corpus holds, and no one else); a
    card left without a rank on either page is not a faculty row. The address
    and interests wait for the one read of the profile that ``rank_from_card``
    allows, six people a unit each week.
    """
    return {"short": short, "name": name, "majors": majors,
            "directory_url": url,
            "scrape": {"url": url, "selectors": _CARD_SELECTORS,
                       "paginate": {"mode": "path", "param": "page", "start": 2, "max": pages},
                       "profile_enrich": {
                           "always": True,
                           "rank_from_card": 6,
                           "known_only": known_only,
                           "title_selector": "span.info__title",
                           "email_selector": "ul.info__contact li.email a[href^='mailto:']",
                           "research_items_selector": interests,
                           "ladder_recheck": {**ladder, "require_present": True},
                       }}}


def _arch(short: str, name: str, majors: list[str], team: str) -> dict:
    # The department's faculty view of the School of Architecture directory.
    return _carded(short, name, majors,
                   f"https://www.arch.tamu.edu/directory/?filter%5Bteam%5D={team}"
                   "&filter%5Brole%5D=faculty&s=", 12)


# A professor the school lists outside the department's faculty view: its
# dean, and the directors of two of its centers. The absence hold's evidence
# is the person's own profile, which names the appointment, read 2026-12-17.
# To be read again before it lapses.
def _off_the_view(short: str, people: dict[str, str]) -> dict:
    return {f"faculty-tamu-{short.lower()}-{tail}": {
                "evidence_url": f"https://www.arch.tamu.edu/directory/{slug}/",
                "reviewed_on": "2026-12-17", "lapses_on": "2027-06-15"}
            for tail, slug in people.items()}


SCHOOL: dict = {
    "school_slug": "tamu",
    "source": "tamu_faculty",
    "organization": "Texas A&M University",
    "location": "College Station, TX",
    "id_prefix": "tamu",
    "audience": "unknown",
    "work_auth_notes": (
        "External campus (Texas A&M University) — work authorization depends "
        "on the arrangement; ask the professor."
    ),
    "departments": [
        # ---- College of Engineering (Cascade JSON; est 754 Faculty) --------
        _eng("CSCE", "Department of Computer Science and Engineering",
             ["Computer Science", "Computer Engineering"], "csce"),
        _eng("ECE", "Department of Electrical and Computer Engineering",
             ["Electrical Engineering", "Computer Engineering"], "electrical") | {
            # Both name-derived IDs were published. The source's numeric ID is its array index.
            "reserved_profile_identity": _YI_ECE_PROFILE,
        },
        _eng("ME", "J. Mike Walker '66 Department of Mechanical Engineering",
             ["Mechanical Engineering"], "mechanical"),
        _eng("BME", "Department of Biomedical Engineering",
             ["Biomedical Engineering"], "biomedical") | {
            "profile_id_names": {"engineering.tamu.edu/biomedical/profiles/reynolds-jeffery.html": ("Jeff Reynolds", "Jeffery Reynolds")},
        },
        _eng("CHEN", "Artie McFerrin Department of Chemical Engineering",
             ["Chemical Engineering"], "chemical"),
        _eng("CVEN", "Zachry Department of Civil and Environmental Engineering",
             ["Civil Engineering", "Environmental Engineering"], "civil"),
        _eng("AERO", "Department of Aerospace Engineering",
             ["Aerospace Engineering"], "aerospace"),
        _eng("ISEN", "Wm Michael Barnes '64 Department of Industrial and Systems Engineering",
             ["Industrial Engineering"], "industrial"),
        _eng("PETE", "Harold Vance Department of Petroleum Engineering",
             ["Petroleum Engineering"], "petroleum"),
        _eng("MSEN", "Department of Materials Science and Engineering",
             ["Materials Science and Engineering"], "materials"),
        _eng("NUEN", "Department of Nuclear Engineering",
             ["Nuclear Engineering"], "nuclear"),
        _eng("OCEN", "Department of Ocean Engineering",
             ["Ocean Engineering"], "ocean"),
        _eng("ETID", "Department of Engineering Technology and Industrial Distribution",
             ["Engineering Technology", "Industrial Distribution"], "etid"),
        # The feed has tagged this department's people "itde" since 2026-08.
        _eng("MTDE", "Department of Multidisciplinary Engineering",
             ["Multidisciplinary Engineering"], "itde"),
        # ---- College of Arts and Sciences (Cascade JSON; est 1017 Faculty) --
        _artsci("MATH", "Department of Mathematics", ["Mathematics"], "mathematics"),
        _artsci("PHYS", "Department of Physics and Astronomy",
                ["Physics", "Astronomy"], "physics-astronomy"),
        _artsci("BIOL", "Department of Biology", ["Biology"], "biology"),
        _artsci("CHEM", "Department of Chemistry", ["Chemistry"], "chemistry"),
        _artsci("STAT", "Department of Statistics", ["Statistics"], "statistics"),
        _artsci("PSYC", "Department of Psychological and Brain Sciences",
                ["Psychology", "Neuroscience"], "psychological"),
        _artsci("ECON", "Department of Economics", ["Economics"], "economics"),
        _artsci("ENGL", "Department of English", ["English"], "english"),
        _artsci("HIST", "Department of History", ["History"], "history"),
        _artsci("SOCI", "Department of Sociology", ["Sociology"], "sociology"),
        _artsci("ANTH", "Department of Anthropology", ["Anthropology"], "anthropology"),
        _artsci("COMM", "Department of Communication and Journalism",
                ["Communication", "Journalism"], "comm-journalism"),
        _artsci("OCNG", "Department of Oceanography", ["Oceanography"], "oceanography"),
        _artsci("GEOL", "Department of Geology and Geophysics",
                ["Geology", "Geophysics"], "geology-geophysics"),
        _artsci("ATMO", "Department of Atmospheric Sciences",
                ["Meteorology", "Atmospheric Sciences"], "atmos-science"),
        _artsci("GEOG", "Department of Geography", ["Geography"], "geography"),
        _artsci("GLAC", "Department of Global Languages and Cultures",
                ["Spanish", "French", "German Studies", "Linguistics"],
                "global-lang-cultures"),
        _artsci("PHIL", "Department of Philosophy and Humanities",
                ["Philosophy"], "philosophy-humanities"),
        # ---- College of Agriculture and Life Sciences (AgriLife WP) --------
        _agrilife("ANSC", "Department of Animal Science",
                  ["Animal Science"], "animalscience.tamu.edu"),
        _agrilife("AGEC", "Department of Agricultural Economics",
                  ["Agricultural Economics"], "agecon.tamu.edu"),
        _agrilife("ENTO", "Department of Entomology",
                  ["Entomology"], "entomology.tamu.edu"),
        _agrilife("BCBP", "Department of Biochemistry and Biophysics",
                  ["Biochemistry", "Biophysics"], "biochemistry.tamu.edu",
                  ua=_CURL_UA),
        _agrilife("SCSC", "Department of Soil and Crop Sciences",
                  ["Plant and Environmental Soil Science", "Agronomy"],
                  "soilcrop.tamu.edu"),
        _agrilife("HORT", "Department of Horticultural Sciences",
                  ["Horticulture"], "hortsciences.tamu.edu"),
        _agrilife("POSC", "Department of Poultry Science",
                  ["Poultry Science"], "poultry.tamu.edu"),
        _agrilife("RWFM", "Department of Rangeland, Wildlife and Fisheries Management",
                  ["Rangeland, Wildlife and Fisheries Management", "Ecology"],
                  "rwfm.tamu.edu"),
        _agrilife("NUTR", "Department of Nutrition", ["Nutrition"], "nutrition.tamu.edu"),
        _agrilife("BAEN", "Department of Biological and Agricultural Engineering",
                  ["Biological and Agricultural Engineering"], "baen.tamu.edu"),
        _agrilife("ECCB", "Department of Ecology and Conservation Biology",
                  ["Ecology and Conservation Biology"], "eccb.tamu.edu"),
        _agrilife("ALEC", "Department of Agricultural Leadership, Education and Communications",
                  ["Agricultural Communications"], "alec.tamu.edu"),
        _agrilife("PLPM", "Department of Plant Pathology and Microbiology",
                  ["Plant Pathology", "Microbiology"], "plantpathology.tamu.edu"),
        _agrilife("FSTC", "Department of Food Science and Technology",
                  ["Food Science and Technology"], "foodscience.tamu.edu"),
        # ---- Texas A&M Health (server-rendered person-wrapper pages) -------
        _health("PHAR", "Irma Lerma Rangel College of Pharmacy",
                ["Pharmacy (PharmD track)", "Pharmaceutical Sciences"],
                "https://pharmacy.tamu.edu/directory/index.html"),
        _health("NURS", "College of Nursing", ["Nursing (BSN)"],
                "https://nursing.tamu.edu/faculty-staff/faculty/index.html"),
        # ---- School of Veterinary Medicine and Biomedical Sciences ---------
        _vmbs("VIBS", "Department of Veterinary Integrative Biosciences",
              ["Biomedical Sciences"], "vibs.tamu.edu"),
        _vmbs("VTPP", "Department of Veterinary Physiology and Pharmacology",
              ["Biomedical Sciences"], "vtpp.tamu.edu"),
        _vmbs("VTPB", "Department of Veterinary Pathobiology",
              ["Biomedical Sciences", "Microbiology"], "vtpb.tamu.edu"),
        _vmbs("VSCS", "Department of Small Animal Clinical Sciences",
              ["Biomedical Sciences"], "vscs.tamu.edu"),
        # ---- Bush School of Government and Public Service -------------------
        # The directory writes most names without the middle initial (or its
        # full stop) the department pages had; id_names keeps the stored ids.
        {
            **_bush("INTA", "Department of International Affairs",
                    ["International Studies", "Political Science"], "international-affairs"),
            "id_names": {
                "David Bearce": "David H. Bearce", "Andrew Natsios": "Andrew S. Natsios",
                "Gary Brown": "Gary D. Brown", "Robert Carley": "Robert F. Carley",
                "Maddalena Cerrato": "Maddalena A. Cerrato", "Richard Golsan": "Richard J. Golsan",
                "Ben Helms": "Benjamin Helms", "Michael Howell": "Michael W. Howell",
                "Steven M Oberhelman": "Steven M. Oberhelman",
                "Gabriela Maria Thornton": "Gabriela Marin Thornton",
                "Gregory Vogle": "Greg Vogle", "John Hennessey-Niland": "John T. Hennessey-Niland",
                "Tatiana Zarate Barrera": "Tatiana Zarate-Barrera",
            },
        },
        {
            **_bush("POLS", "Department of Political Science", ["Political Science"],
                    "political-science"),
            "id_names": {
                "Jon Bond": "Jon R. Bond", "Brian Crisp": "Brian F. Crisp",
                "Thomas Flaherty": "Thomas M. Flaherty", "Matthew Haydon": "Matt Haydon",
                "Phaik Lim": "P. See Lim", "Cary Nederman": "Cary J. Nederman",
                "John Robertson": "John D. Robertson", "James Rogers": "James R. Rogers",
                "Diego Von Vacano": "Diego von Vacano",
                "Christine Lipsmeyer": "Christine S. Lipsmeyer",
            },
        },
        {
            **_bush("PSAA", "Department of Public Service and Administration",
                    ["Political Science", "Public Administration"],
                    "public-service-and-administration"),
            "id_names": {
                "Frank B Ashley III": "Frank B. Ashley III", "William A Brown": "William A. Brown",
                "Danny W Davis": "Danny W. Davis", "Heng Qu": "Ellie Heng Qu",
                "Robbie Robichau": "Robbie Waters Robichau",
            },
        },
        # ---- School of Education and Human Development ----------------------
        {
            # Listing names are ALL-CAPS; profile pages carry the proper-cased
            # .full_name + rank + mailto, so walk the faculty facet's /view/
            # links (281) through the sitemap source's list_pages harvest.
            "short": "SEHD", "name": "School of Education and Human Development",
            "majors": ["Interdisciplinary Studies (Teaching)", "Kinesiology",
                       "Sport Management", "Human Resource Development",
                       "Educational Psychology"],
            "directory_url": "https://directory.education.tamu.edu/?page=1&number_per_page=all&d=&et=f",
            "sitemap": {
                "list_pages": ["https://directory.education.tamu.edu/?page=1&number_per_page=all&d=&et=f"],
                "include": r"directory\.education\.tamu\.edu/view/",
                "selectors": {
                    "name": ".full_name",
                    "title": "div[style*='font-size: 120%']",
                    "email": "a[href^='mailto:']",
                },
                "ladder_filter": _LADDER_STRICT,
                "cap": 400,
                "throttle": 0.2,
            },
        },
        # ---- Mays Business School --------------------------------------------
        # The school's whole directory, staff and doctoral students included:
        # its faculty view lists 35 people. A card's rank sorts them, and of
        # the 351 cards without one only a stored person's profile is read.
        {
            **_carded("MAYS", "Mays Business School",
                      ["Accounting", "Finance", "Marketing", "Management",
                       "Management Information Systems", "Supply Chain Management"],
                      "https://mays.tamu.edu/directory/", 30, interests=_MAYS_INTERESTS, known_only=True),
            "id_names": {
                "Alina Andrei": "Alina Georgiana Andrei",
                "Brad Hepfer": "Bradford Hepfer",
                "Camille Hailey": "Camille E. Hailey",
                "Eric Lee": "Eric Y. Lee",
                "Heather Graham": "Heather Woodcock",
                "Hwagyun (Hagen) Kim": "Hwagyun “Hagen” Kim",
                "Jane Iverson": "Jane Iversen",
                "Stephen J. Anderson": "Stephen Anderson",
                "Yan (Lucy) Liu": "Yan “Lucy” Liu",
            },
        },
        # ---- School of Architecture (one faculty view per department) -------
        {
            **_arch("ARCH", "Department of Architecture",
                    ["Architecture", "Environmental Design"], "architecture"),
            "id_names": {
                "Juan-Carlos Baltazar": "Juan Carlos Baltazar",
            },
            "absence_holds": _off_the_view("ARCH", {
                "3f605e92": "gregory-anthony-luhan",
                "c6427802": "a-ray-pentecost",
            }),
        },
        {
            **_arch("COSC", "Department of Construction Science",
                    ["Construction Science"], "construction-science"),
            "id_names": {
                "Edelmiro F Escamilla Jr.": "Edelmiro F. Escamilla, Jr.",
                "Leland H. H. Rocchio": "Leland H. Rocchio",
            },
        },
        {
            **_arch("LAUP", "Department of Landscape Architecture and Urban Planning",
                    ["Landscape Architecture", "Urban and Regional Planning"],
                    "landscape-architecture-and-urban-planning"),
            "absence_holds": _off_the_view("LAUP", {
                "a0126611": "lingqian-ivy-hu",
            }),
        },
        # ---- School of Performance, Visualization and Fine Arts -------------
        {
            **_carded("PVFA", "School of Performance, Visualization and Fine Arts",
                      ["Visualization", "Performance Studies", "Music", "Dance Science"],
                      "https://pvfa.tamu.edu/directory/?filter%5Brole%5D=faculty&s=", 16,
                      # This faculty view titles one professor by offices alone,
                      # on the card and on the profile: the academic director
                      # of a doctoral program.
                      ladder={**_LADDER_STRICT,
                              "require": _LADDER_STRICT["require"] + r"|\bacademic\s+program\s+director\b"}),
            "id_names": {
                "Mario L. S. Barbosa": "Mario Barbosa",
                "William Klugh Connor III": "William Klugh Connor",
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
    # A temporarily missing Cascade link still gives an observation by the
    # verified email, but the college JSON feed is never the person's profile.
    directory = canonical_profile_url(_ENGINEERING_DIRECTORY)
    missing = next((row for row in opps if row["id"] == "faculty-tamu-ece-44b0285f"
                    and row.get("contact_email") == _YI_ECE_PROFILE["email"]
                    and canonical_profile_url(row.get("url")) in (None, directory)), None)
    if missing is None:
        return faculty_graph.merge_into_processed(opps)
    missing["url"] = missing["source_url"] = "https://" + _YI_ECE_PROFILE["profile"]

    def keep_previous_profile(previous: dict, incoming: dict) -> None:
        url = previous.get("url")
        if incoming is missing and canonical_profile_url(url) not in (None, directory):
            incoming["url"] = incoming["source_url"] = url

    return faculty_graph.merge_into_processed(opps, prepare_update=keep_previous_profile)
