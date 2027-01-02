"""Deactivate faculty records that disappear from their source directory.

Faculty records carry no deadline, so deactivate_past never touches them, and
the faculty merges are pure upserts — a professor removed from their department
directory would otherwise stay is_active=True forever. This pass closes that
gap conservatively, with three safety gates:

  * only sources whose collector reported success in the CURRENT refresh run
    are considered (quick mode leaves the deep-only faculty sources untouched);
  * deactivation is limited to a source that represents exactly one named
    academic unit. Aggregate multi-department sources need a per-unit
    raw/emitted/rejected ledger before absence can safely retire records;
  * a single-unit source whose scrape yielded fewer than MIN_SCRAPE_RATIO of
    its currently-active record count is skipped entirely with a warning — a
    partial/broken scrape must never mass-deactivate a department;
  * only records unseen for GRACE_DAYS (≈2 missed weekly deep runs) are
    deactivated, so a single flaky scrape cannot retire anyone.

Reactivation needs no code here: the faculty merges replace the stored
metadata with the freshly normalized record (is_active=True, fresh
last_seen_at), and uiuc_faculty's row dedup — which drops that fresh row
whenever a stored row is research-richer — carries the newest sighting onto
the survivor. Either way a professor who reappears goes live again.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import unicodedata
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs

from src.evidence import (
    DECEASED_REASON,
    NOT_A_PERSON_REASON,
    RETIRED_TITLE_REASON,
    STAFF_REASON,
    TRAINEE_REASON,
    is_deceased_listing,
    is_listed_staff,
    is_not_a_person,
    is_retired_title,
    is_trainee_title,
)

logger = logging.getLogger(__name__)

# Faculty collectors wired into refresh_all; all emit source_type='faculty_research'.
# MUST stay in lockstep with the deep faculty loop in refresh_all.py — a source
# wired there but absent here would never have its stale professors retired.
# test_refresh_all guards this invariant in both directions.
FACULTY_SOURCES = frozenset({
    "uiuc_faculty",
    "ucb_eecs_faculty",
    "ucb_stat_faculty",
    "ucb_chem_faculty",
    "ucb_cee_faculty",
    "ucb_anthro_faculty",
    "ucb_arch_faculty",
    "ucb_astro_faculty",
    "ucb_bioe_faculty",
    "ucb_cbe_faculty",
    "ucb_dcrp_faculty",
    "ucb_econ_faculty",
    "ucb_eps_faculty",
    "ucb_espm_faculty",
    "ucb_ib_faculty",
    "ucb_ieor_faculty",
    "ucb_larch_faculty",
    "ucb_law_faculty",
    "ucb_ling_faculty",
    "ucb_math_faculty",
    "ucb_mcb_faculty",
    "ucb_me_faculty",
    "ucb_mse_faculty",
    "ucb_datascience_faculty",
    "ucb_ne_faculty",
    "ucb_neuro_faculty",
    "ucb_nst_faculty",
    "ucb_physics_faculty",
    "ucb_pmb_faculty",
    "ucb_polisci_faculty",
    "ucb_psych_faculty",
    "ucb_soc_faculty",
    "ucb_education_faculty",
    "ucb_english_faculty",
    "ucb_extra_faculty",
    "ucb_geog_faculty",
    "ucb_haas_faculty",
    "ucb_history_faculty",
    "ucb_journalism_faculty",
    "ucb_philos_faculty",
    "ucb_socwel_faculty",
    "ucb_sph_faculty",
    # L&S humanities/language directories (Open-Berkeley person grids).
    "ucb_music_faculty",
    "ucb_complit_faculty",
    "ucb_german_faculty",
    "ucb_french_faculty",
    "ucb_slavic_faculty",
    "ucb_tdps_faculty",
    "ucb_rhetoric_faculty",
    "ucb_spanish_portuguese_faculty",
    "ucb_scandinavian_faculty",
    "ucb_filmmedia_faculty",
    "ucb_classics_faculty",
    "ucb_publicpolicy_faculty",
    # University of Michigan — curated faculty (single source across depts).
    "umich_faculty",
    # University of Washington — live-scraped faculty (single source across depts).
    "uw_faculty",
    # Georgia Tech — live-scraped faculty (single source across depts).
    "gatech_faculty",
    # Stanford — live-scraped faculty (single source across depts).
    "stanford_faculty",
    # UT Austin — live-scraped faculty (single source across depts).
    "utexas_faculty",
    # UW-Madison — live-scraped faculty (single source across depts).
    "wisc_faculty",
    # UCLA — WordPress-REST faculty (single source across depts).
    "ucla_faculty",
    # UChicago — live-scraped + curated-API faculty (single source across depts).
    "uchicago_faculty",
    # Princeton — live-scraped faculty (central-Drupal person-card grid).
    "princeton_faculty",
    # Brown — shared Drupal people-component theme (single source across depts).
    "brown_faculty",
    # Cornell — A&S person-card + Engineering ce-block (single source across depts).
    "cornell_faculty",
    # Rice — shared web-api2 profiles JSON API (single source across depts).
    "rice_faculty",
    # Vanderbilt — shared A&S striped-table multisite (single source across depts).
    "vanderbilt_faculty",
    # Dartmouth — A&S/Thayer/Tuck directories (single source across depts).
    "dartmouth_faculty",
    # Columbia — A&S + SEAS directories (single source across depts).
    "columbia_faculty",
    # MIT — per-dept subdomain directories (single source across depts).
    "mit_faculty",
    # Harvard — FAS HWP Drupal + WP one-offs + SEAS (single source across depts).
    "harvard_faculty",
    # Yale — three YaleSites generations + SEAS Worx API (single source across depts).
    "yale_faculty",
    # CMU — central-CMS filterable/profile templates (single source across depts).
    "cmu_faculty",
    # USC — Viterbi/Dornsife + professional-school directories (single source).
    "usc_faculty",
    # Minnesota — CSE/CLA/CBS + professional-college directories (single source).
    "umn_faculty",
    # UNC-Chapel Hill — A&S + Gillings + SOM basic science + professional schools.
    "unc_faculty",
    # Ohio State — Engineering/ASC + professional-college directories (single source).
    "osu_faculty",
    # Notre Dame — Engineering/Science/A&L + Mendoza directories (single source).
    "nd_faculty",
    # Rochester — Hajim/SAS + Simon/Warner directories (single source).
    "rochester_faculty",
    # Florida — Wertheim/CLAS + professional-college directories (single source).
    "uf_faculty",
    # UMass Amherst — CICS/Engineering + campus Drupal directories (single source).
    "umass_faculty",
    # Virginia Tech — Wave-2 batch (single source across depts).
    "vt_faculty",
    # Texas A&M — Wave-2 batch (single source across depts).
    "tamu_faculty",
    # Maryland — Wave-2 batch (single source across depts).
    "umd_faculty",
    # Northeastern — Wave-2 batch (single source across depts).
    "neu_faculty",
    # Stony Brook — Wave-2 batch (single source across depts).
    "sbu_faculty",
    # Boston University — Wave-2 batch (single source across depts).
    "bu_faculty",
    # WashU — Wave-2 batch (single source across depts).
    "washu_faculty",
    # Rutgers — Wave-2 batch (single source across depts).
    "rutgers_faculty",
    # NC State — Wave-2 batch (single source across depts).
    "ncsu_faculty",
    # Penn State — Wave-2 batch (single source across depts).
    "psu_faculty",
    # Wave-2 batch 2 (single source across depts each).
    "ucsc_faculty",
    "arizona_faculty",
    "ucr_faculty",
    "asu_faculty",
    "pitt_faculty",
    "msu_faculty",
    # Wave-4 batch 1 (single source across depts each).
    "buffalo_faculty",
    "fsu_faculty",
    "usf_faculty",
    "utk_faculty",
    "clemson_faculty",
    "colostate_faculty",
    "oregonstate_faculty",
    # Wave-5 batch 1 (single source across depts each).
    "stevens_faculty",
    "njit_faculty",
    "wpi_faculty",
    "uky_faculty",
    "lehigh_faculty",
    "syracuse_faculty",
    "cincinnati_faculty",
    "unl_faculty",
    "lsu_faculty",
    "utdallas_faculty",
    "drexel_faculty",
    # Wave-3 batch 1 (single source across depts each).
    "casewestern_faculty",
    "houston_faculty",
    "iastate_faculty",
    "indiana_faculty",
    "miami_faculty",
    "rpi_faculty",
    "ucd_faculty",
    "ucf_faculty",
    "uconn_faculty",
    "udel_faculty",
    "uiowa_faculty",
    "utah_faculty",
    # Georgia — statewide-Drupal views-row directories (single source).
    "uga_faculty",
    # UCSD — live-scraped faculty (single source across depts).
    "ucsd_faculty",
    # Purdue — server-rendered faculty (single source across depts).
    "purdue_faculty",
    # Duke — render-mode Pratt engineering faculty (single source across depts).
    "duke_faculty",
    # JHU — headless Krieger TablePress directory (single source across depts).
    "jhu_faculty",
    # Northwestern — shared Weinberg Cascade theme (single source across depts).
    "northwestern_faculty",
    # UC Irvine — live-scraped faculty (single source across depts).
    "uci_faculty",
    # UC Santa Barbara — live-scraped faculty (single source across depts).
    "ucsb_faculty",
    # CU Boulder — live-scraped faculty via CU Experts/VIVO (single source).
    "boulder_faculty",
    # UPenn — live-scraped faculty (single source across depts).
    "upenn_faculty",
    # Caltech — live-scraped faculty (single source across divisions).
    "caltech_faculty",
    # LAC ranks 11-25 (2026-07-23)
    "grinnell_faculty",
    "colby_faculty",
    "hamilton_faculty",
    "vassar_faculty",
    "smith_faculty",
    "wlu_faculty",
    "colgate_faculty",
    "wesleyan_faculty",
    "haverford_faculty",
    "bates_faculty",
    "barnard_faculty",
    "coloradocollege_faculty",
    "macalester_faculty",
    "kenyon_faculty",
    "brynmawr_faculty",
    # Top-10 liberal arts colleges (2026-07-21)
    "amherst_faculty",
    "swarthmore_faculty",
    "pomona_faculty",
    "wellesley_faculty",
    "bowdoin_faculty",
    "carleton_faculty",
    "cmc_faculty",
    "middlebury_faculty",
    "davidson_faculty",
    # Wave-3 batch 1 (2026-07-20)
    "bc_faculty",
    "emory_faculty",
    "georgetown_faculty",
    "nyu_faculty",
    "tufts_faculty",
    "uva_faculty",
})

GRACE_DAYS = 14
# A weekly directory should not lose more than a few percent of its active
# roster. The former 70% threshold could retire nearly one-third of a school
# after one broken endpoint. This ratio is only meaningful after the source is
# proven to contain one named unit; aggregate sources are held below.
MIN_SCRAPE_RATIO = 0.95
# A unit that resolved every row it read, and whose read accounts for fewer
# than half of the people it held active before the run, waits this long
# before an absent row retires. Accounted for: read here or by another unit
# this run, still shown by the page, or under a reviewed hold. A row that can
# never retire (no identity, no last-seen date) is weighed on neither side.
# A row minted this run, or retired earlier and read again this run, is not
# among the people held before it, so a page that respells every name and
# reads "in full" under new ids is a low read, and so is a first page that
# now shows other people than it did. A
# read that low has been a page that changed under the reader as often as a
# roster that shrank: Penn State IST began paging its directory (6 of 84 read,
# 78 retired a week later) and Case Western's rosters moved to a template
# whose profile links were new (2 of 29, 6 of 15), so no row was left unparsed
# and no stored link was left on the page. Eight weekly reads leave time to
# look (``low_reads`` in the run summary); a roster that did shrink still
# retires.
LOW_READ_RATIO = 0.5
LOW_READ_GRACE_DAYS = 56


def _seen_date(opp: dict) -> date | None:
    raw = (opp.get("metadata") or {}).get("last_seen_at")
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw).date()
    except (TypeError, ValueError):
        return None


def _unit_of(record: dict) -> str | None:
    unit = record.get("department")
    return unit.strip() if isinstance(unit, str) and unit.strip() else None


def _retire(opp: dict, today: date) -> None:
    meta = opp.setdefault("metadata", {})
    meta["is_active"] = False
    meta["deactivated_at"] = today.isoformat()
    meta["deactivation_reason"] = "absent_from_directory_rescrape"


# Why a published row kept for its id is inactive when the person is live in
# another row; ``duplicate_of`` beside it names that row.
DUPLICATE_REASON = "duplicate_of_live_record"


# ---------------------------------------------------------------------------
# Per-unit collection ledger
#
# The school-level ``fetched`` count cannot prove absence inside any one
# department, which is why every aggregate source has always been skipped.
# The ledger below is the missing proof, produced by the collector that did
# the scraping and consumed here at the retirement boundary.
#
# It is an EXTENSION of the existing ``stale_unit_ledger`` (UIUC's
# ``{unit: count}``), not a second provenance system: the same key, the same
# consumer, the same gates. A plain ``{unit: int}`` entry still means exactly
# what it meant before.
# ---------------------------------------------------------------------------

UNIT_LEDGER_VERSION = 1

# Only these statuses may contribute to retirement authority. Everything else
# — including anything unrecognised — fails closed.
_OK = "ok"
COMPLETE = "complete"

# Recorded so a reader can tell WHY a unit was not authorised, and so a new
# failure mode cannot quietly become authority by being unrecognised.
FETCH_FAILURE_STATUSES = frozenset({
    "http_404", "http_403", "http_5xx", "timeout", "connection_error",
    "render_unavailable", "error",
})
PARSE_FAILURE_STATUSES = frozenset({"zero_rows", "suspicious_zero", "error"})
COMPLETENESS_BLOCKING = frozenset({"partial", "unknown", "truncated", "deferred"})


# ---------------------------------------------------------------------------
# Stable identity
#
# The minted id is md5(dept_short + display_name), so ANY change to how a
# directory writes a name — a dropped middle initial, an added accent, a
# credential suffix — mints a different id and reads as one departure plus one
# arrival. That is not a hypothetical: Bowdoin EOS listed "Rachel J. Beane"
# and later "Rachel Beane", the count matched 6-of-6, and the old count-ratio
# gate proposed retiring a professor who was on the page it had just scraped.
#
# Identity therefore keys on what the SOURCE controls and a rename does not
# move: the canonical profile URL, then a verified email. Never the name.
# ---------------------------------------------------------------------------

_DIRECTORY_ID_PARAMS = {
    "campusdirectory.ucsc.edu/cd_detail": ("uid", "ambiguous_ucsc_directory_identity"),
    "kelley.iu.edu/faculty-research/faculty-directory/profile.html": ("id", "ambiguous_kelley_directory_identity"),
    "mediaschool.indiana.edu/people/profile.html": ("p", "ambiguous_media_school_directory_identity"),
}
_INDEX_SUFFIXES = ("/index.html", "/index.htm", "/index.php", "/index.aspx")


def canonical_profile_url(url: object) -> str | None:
    """A profile URL reduced to a comparable key, or None if it is not one."""
    if not isinstance(url, str) or not url.strip():
        return None
    raw = url.strip()
    if not raw.lower().startswith(("http://", "https://")):
        return None
    raw, _, query = raw.split("#", 1)[0].partition("?")
    lowered = raw.lower()
    scheme, _, rest = lowered.partition("://")
    if not rest:
        return None
    host, _, path = rest.partition("/")
    host = host.removeprefix("www.")
    path = "/" + path
    for suffix in _INDEX_SUFFIXES:
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    path = path.rstrip("/")
    if not path:
        # A bare host is the directory itself, not a person.
        return None
    key = f"{host}{path}"
    if key in _DIRECTORY_ID_PARAMS:
        param, _ = _DIRECTORY_ID_PARAMS[key]
        values = parse_qs(query, keep_blank_values=True).get(param, [])
        if len(values) != 1 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", values[0]):
            return None
        return f"{key}?{param}={values[0].lower()}"
    return key


def canonical_listing_urls(urls) -> frozenset[str]:
    """Listing page URLs reduced the way a row's own url is, so a raw config URL
    and a stored row's url compare the same way. Already-reduced values pass
    through unchanged."""
    return frozenset(canonical_profile_url(u) or u for u in urls or ()
                     if isinstance(u, str) and u.strip())


def identity_key(record: dict, listing_urls: frozenset[str] | set[str] | None = None
                 ) -> tuple[str, str] | None:
    """``(kind, value)`` identifying the person, or None when unresolvable.

    Precedence is by how strongly the SOURCE owns the value. A listing URL is
    explicitly rejected: several collectors fall back to the directory URL when
    a card has no profile link, and treating that as identity would collapse
    every such person in a unit into one. Such a row is the person on that page:
    their name together with their address, if any.
    """
    url = canonical_profile_url(record.get("url") or record.get("source_url"))
    listed_page = bool(url) and url in canonical_listing_urls(listing_urls)
    if url and not listed_page:
        return ("url", url)
    email = record.get("contact_email")
    email = email.strip().lower() if isinstance(email, str) and "@" in email else ""
    person = listed_name_key(record.get("pi_name")) if listed_page else None
    if person:
        return ("person", listed_token(
            "person", f"{record.get('school') or ''} {person} {email}"))
    if email:
        return ("email", email)
    return None


# A json_dir walk with a stated total records every row it read — staff and
# students as much as faculty. The rows travel in the unit ledger as digests
# under a key that lives only as long as the process: they match within the run
# and identify no one outside it. refresh_all drops them from the ledger once
# this pass has read them, so no digest reaches the committed summary.
_LISTED_KEY = secrets.token_bytes(16)


def listed_token(kind: str, value: str) -> str:
    """A run-keyed digest of one listed row's ``("email" | "url", value)``, or
    of what a list page shows: a name (``"name"``), or an address beside one
    word of the card that carries it (``"card"``)."""
    return hmac.new(_LISTED_KEY, f"{kind}:{value}".encode(),
                    hashlib.sha256).hexdigest()[:16]


_NAME_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv"})
_HONORIFICS = frozenset({"dr", "prof", "professor", "mr", "mrs", "ms", "mx"})


def _name_words(text: str) -> list[str]:
    folded = "".join(c for c in unicodedata.normalize("NFKD", text)
                     if not unicodedata.combining(c)).casefold()
    return [w for w in re.findall(r"[^\W\d_]+(?:['-][^\W\d_]+)*", folded)
            if w not in _NAME_SUFFIXES]


def _listed_name_words(name: object) -> list[str] | None:
    if not isinstance(name, str):
        return None
    for text in (name.rsplit(":", 1)[-1], name.split(":", 1)[0]):
        words = _name_words(text.split(",")[0])
        if len(words) >= 2:
            return words
    return None


def listed_name_key(name: object) -> str | None:
    """A name's surname and first initial, case- and accent-insensitive
    ("Thomas A Pearson" -> "pearson t"), or None without both. Only the part
    before a comma counts (", MD", ", Jr."), so "Pearson, Thomas" has none; a
    label before a colon is not the name ("Associated appointment, by
    courtesy: Jane Doe" is "doe j")."""
    words = _listed_name_words(name)
    return f"{words[-1]} {words[0][0]}" if words else None


def page_name_keys(text: str) -> set[str]:
    """Every name key a piece of page text could be showing: each phrase between
    separators read as "First ... Last" (an honorific dropped), each "Last,
    First" pair, and inside longer text ("Domnica Radulescu Headlines First
    ...") each two to four capitalised words in a row. Read twice: once with
    line breaks and brackets as separators, once with a line break as the space
    it renders as and a bracketed nickname inside the name ("Ellie\\n
    Pavlick", "Amritanshu (Amrit) Pandey"). Deliberately generous: a key here
    only ever keeps."""
    keys: set[str] = set()
    for raw in (re.split(r"[,;:|/()\[\]\n\t•·–—]+", text),
                re.split(r"[,;:|/\[\]•·–—]+", text)):
        parts = [_name_words(p) for p in raw]
        for i, words in enumerate(parts):
            if 2 <= len(words) <= 6:
                keys.add(f"{words[-1]} {words[0][0]}")
                if words[0] in _HONORIFICS and len(words) >= 3:
                    keys.add(f"{words[-1]} {words[1][0]}")
            if 1 <= len(words) <= 3 and i + 1 < len(parts) and parts[i + 1]:
                keys.add(f"{words[-1]} {parts[i + 1][0][0]}")
        for part in raw:
            run: list[str] = []
            for word in [*re.findall(r"[^\W\d_]+(?:['’-][^\W\d_]+)*", part), ""]:
                if word[:1].isupper():
                    run.extend(_name_words(word)[:1])
                    continue
                for a in range(len(run)):
                    for b in range(a + 1, min(a + 4, len(run))):
                        keys.add(f"{run[b]} {run[a][0]}")
                run = []
    return keys


def _listed_tokens_of(record: dict) -> set[str]:
    """The tokens a listed row would carry for this record: its profile link,
    and its address together with its name (see ``_unit_observation``)."""
    tokens = set()
    url = canonical_profile_url(record.get("url") or record.get("source_url"))
    if url:
        tokens.add(listed_token("url", url))
    email = record.get("contact_email")
    person = listed_name_key(record.get("pi_name"))
    if isinstance(email, str) and "@" in email and person:
        tokens.add(listed_token("email", f"{email.strip().lower()} {person}"))
    return tokens


def _shown_on_page(record: dict, ledger: dict, unit: str,
                   read: tuple[set, set]) -> bool:
    """Whether the page a list-page row came from still shows the person
    (``page_people`` in ``_unit_observation``): their address in a card that
    also shows their surname, or their name, that no row read this run accounts
    for (``read``). An address inside another person's card shows that person,
    not this one. A title gate that skips a listed "Director of Graduate
    Studies", or a card the selector does not match, leaves the person on the
    page and so keeps them. A row read this run accounts for the address it
    carries, and for the name only when it is the same person (the same first
    name, or the same address): one read under a new id is live in that row,
    and the stored copy is folded away as a tombstone. A namesake (Lisa beside
    Lee Sample) accounts for nothing. A page the run did not record is not
    evidence of absence."""
    url = canonical_profile_url(record.get("url") or record.get("source_url"))
    pages = [e.get("page_people") for key, e in ledger.items()
             if isinstance(e, dict) and (key == unit or url in (
                 e.get("listing_urls") or ()))]
    pages = [p for p in pages if isinstance(p, list | tuple)]
    if not pages:
        return True
    shown = set().union(*pages)
    mails, people = read
    email = record.get("contact_email")
    email = email.strip().lower() if isinstance(email, str) and "@" in email else ""
    words = _listed_name_words(record.get("pi_name"))
    if not words:
        return True
    if (email and email not in mails
            and listed_token("card", f"{email} {words[-1]}") in shown):
        return True
    person = f"{words[-1]} {words[0][0]}"
    if listed_token("name", person) not in shown:
        return False
    return ((person, "first", words[0]) not in people
            and (person, "mail", email) not in people)


def _read_on_pages(records: list[dict], ledger: dict, listing) -> tuple[set, set]:
    """Who the rows read this run are, wherever in the source they were read
    (units can split one page): their addresses, and each one's name key with
    their first name and with their address."""
    observed: set = set()
    for entry in ledger.values():
        observed |= _observed_identities(entry) or set()
    mails: set = set()
    people: set = set()
    for record in records:
        if identity_key(record, listing) not in observed:
            continue
        email = record.get("contact_email")
        email = email.strip().lower() if isinstance(email, str) and "@" in email else ""
        if email:
            mails.add(email)
        if words := _listed_name_words(record.get("pi_name")):
            person = f"{words[-1]} {words[0][0]}"
            people.add((person, "first", words[0]))
            if email:
                people.add((person, "mail", email))
    return mails, people


def _read_elsewhere(opp: dict, identity: tuple[str, str], unit: str,
                    active: list[dict], ledger: dict, listing) -> list[dict]:
    """The source's active rows for this person under the other units that
    read them this run. The identity alone is a surname and a first initial,
    which a namesake shares, so a row is this person's only with the same
    first name or the same address, as in ``_shown_on_page``."""
    readers = {key for key, entry in ledger.items()
               if key != unit and identity in (_observed_identities(entry) or ())}

    def mail(record: dict) -> str:
        email = record.get("contact_email")
        return email.strip().lower() if isinstance(email, str) and "@" in email else ""

    words = _listed_name_words(opp.get("pi_name")) or [""]

    def same_person(other: dict) -> bool:
        theirs = _listed_name_words(other.get("pi_name")) or [""]
        return bool(words[0] and words[0] == theirs[0]) or bool(mail(opp) and mail(opp) == mail(other))

    return [o for o in active
            if o is not opp and _unit_id_of(o) in readers
            and identity_key(o, listing) == identity and same_person(o)]


def _profile_move_successor(opp: dict, identity: tuple[str, str], unit: str,
                            active: list[dict], ledger: dict, listing) -> dict | None:
    """Require the old roster's document and one other unit's actual row."""
    old = ledger[unit]
    document = _observed_identities({"observed_identities": old.get("document_identities")})
    observed_ids = _observed_ids(old)
    if (not document or not document.intersection(_observed_identities(old) or ())
            or identity in document or observed_ids is None or opp.get("id") in observed_ids):
        return None
    if isinstance(old.get("page_people"), list | tuple) and _shown_on_page(opp, ledger, unit, (set(), set())):
        return None

    matches = _read_elsewhere(opp, identity, unit, active, ledger, listing)
    if len(matches) != 1:
        return None
    other = matches[0]
    source = ledger[_unit_id_of(other)]
    name = _listed_name_words(opp.get("pi_name"))
    if (not name or name != _listed_name_words(other.get("pi_name"))
            or not opp.get("school") or opp["school"] != other.get("school")
            or source.get("fetch_status") != "ok" or source.get("parse_status") != "ok"
            or source.get("roster_source_confirmed") is not True
            or source.get("validation_status") != "ok"
            or other.get("id") not in (_observed_ids(source) or ())):
        return None
    return other


def _identity_index(records, listing_urls=None) -> tuple[dict, list]:
    """``({identity: [records]}, [records with no identity])``."""
    index: dict[tuple[str, str], list] = {}
    unresolved: list = []
    for r in records:
        key = identity_key(r, listing_urls)
        if key is None:
            unresolved.append(r)
        else:
            index.setdefault(key, []).append(r)
    return index, unresolved


# Coverage buckets a unit must clear before absence may mean departure. These
# are about the ROSTER, not the corpus: every row the page showed must have
# been resolved to something. Parser loss must never hide inside an aggregate.
_COVERAGE_BLOCKING_FIELDS = (
    "unparsed_rows",
    "ambiguous_rows",
    "identity_match_failures",
    "parser_errors",
    "partial_render_rows",
)


def unit_identity_completeness(entry: dict) -> tuple[bool, str]:
    """``(complete, reason)`` for one unit's roster coverage. Fails closed.

    Requires the collector to have POSITIVELY reported its coverage. A unit
    that reports no coverage at all is unknown, not complete — which is what
    keeps every collector family that cannot yet report it from quietly
    becoming retirement authority.
    """
    # Resolving every card on a known partial directory still cannot establish departure.
    if entry.get("roster_is_partial"):
        return False, "known_partial_roster"
    coverage = entry.get("coverage")
    if not isinstance(coverage, dict):
        return False, "coverage_unreported"
    # Earlier ledgers collapsed distinct query-based directory IDs to the same URL.
    # Those observations cannot prove a particular person was absent.
    observed = _observed_identities(entry) or ()
    for path, (_, reason) in _DIRECTORY_ID_PARAMS.items():
        if ("url", path) in observed:
            return False, reason
    raw = coverage.get("raw_roster_rows")
    if not isinstance(raw, int):
        return False, "coverage_unreported"
    for field in _COVERAGE_BLOCKING_FIELDS:
        value = coverage.get(field)
        if not isinstance(value, int):
            return False, f"coverage_{field}_unreported"
        if value > 0:
            return False, f"blocked_{field}"
    parsed = coverage.get("parsed_faculty_rows")
    nonfac = coverage.get("classified_nonfaculty_rows")
    if not isinstance(parsed, int) or not isinstance(nonfac, int):
        return False, "coverage_unreported"
    # Every row the roster showed must be accounted for exactly.
    if parsed + nonfac != raw:
        return False, "coverage_rows_unaccounted"
    if raw == 0:
        # Some feeds can identify the people they returned but cannot enumerate
        # the full roster. A positive live count rules out an empty response.
        live = entry.get("live_roster_count")
        if type(live) is int and live > 0:
            return False, "count_is_not_authority"
        # An empty roster proves nothing; a unit that yielded no rows cannot
        # retire the people it used to hold.
        return False, "empty_roster"
    return True, "identity_complete"


def _reviewed_hold(entry: dict, record_id: object, today: date) -> dict | None:
    """The unit's reviewed hold on this id, while it has not lapsed.

    A department config's ``absence_holds`` keeps one stored id listed although
    the unit's roster omits the person: ``{id: {"evidence_url": the page that
    supports the appointment, "reviewed_on": the day someone read it,
    "lapses_on": the day the hold stops}}``, dates in ISO form. A hold missing
    any of the three, or past its lapse date, holds nobody, so the row is then
    judged like every other absent row of its unit.
    """
    holds = entry.get("absence_holds")
    hold = holds.get(record_id) if isinstance(holds, dict) else None
    if not isinstance(hold, dict) or not all(
            isinstance(hold.get(key), str) and hold[key]
            for key in ("evidence_url", "reviewed_on", "lapses_on")):
        return None
    try:
        lapses = date.fromisoformat(hold["lapses_on"])
    except ValueError:
        return None
    return hold if today < lapses else None


def _unit_id_of(record: dict) -> str | None:
    """The scrape unit that owns this record, from its own id.

    faculty_graph mints ``faculty-{id_prefix}-{short}-{namehash}`` where
    ``short`` is the config department — the thing that has one URL and one
    selector set, and therefore the only boundary at which absence can be
    observed. Reading it back off the id is deterministic lineage: no text
    similarity, no current-school guessing.

    Returns None when the id does not carry a unit, which is preserved as
    ``lineage_missing`` rather than assigned to a unit by resemblance.
    """
    rid = record.get("id")
    if not isinstance(rid, str) or not rid.startswith("faculty-"):
        return None
    parts = rid.split("-")
    # faculty, prefix, <short may contain dashes>, namehash
    if len(parts) < 4:
        return None
    if len(parts[-1]) != 8 or not all(c in "0123456789abcdef" for c in parts[-1]):
        return None
    short = "-".join(parts[2:-1])
    return short.lower() or None


def unit_retirement_authority(entry: object, baseline_active: int) -> tuple[bool, str]:
    """``(authorised, reason)`` for one unit ledger entry. Fails closed.

    A COUNT IS NOT AUTHORITY. ``observed_count >= ratio * baseline_count`` was
    the old rule and it is provably insufficient: Bowdoin EOS scored 6-of-6
    while missing a professor who was on the page, because the directory had
    stopped writing her middle initial and the name-derived id no longer
    matched. One departure masked by one arrival is invisible to any count.
    ``MIN_SCRAPE_RATIO`` survives only as a coarse health signal.

    Authority now requires the unit to prove it resolved its whole roster —
    every row mapped to a known entity, a new entity, or an explicit
    non-faculty classification, with no unparsed, ambiguous, errored or
    partially-rendered rows left over — and to have recorded the stable
    identities it saw. Only then can absence from that identity set mean
    departure.
    """
    if isinstance(entry, int):
        # The legacy per-unit count, and the single-named-unit source count.
        # Both still describe a scrape; neither can prove an individual is
        # absent rather than unparsed.
        return False, "count_is_not_authority"
    if not isinstance(entry, dict):
        return False, "unrecognised_ledger_entry"

    if not entry.get("unit_id"):
        return False, "unit_identity_unverified"
    if entry.get("fetch_status") != _OK:
        return False, f"fetch_{entry.get('fetch_status') or 'unknown'}"
    if entry.get("parse_status") != _OK:
        return False, f"parse_{entry.get('parse_status') or 'unknown'}"
    if entry.get("validation_status") != _OK:
        return False, f"validation_{entry.get('validation_status') or 'unknown'}"
    if entry.get("roster_source_confirmed") is not True:
        return False, "roster_source_unconfirmed"

    complete, reason = unit_identity_completeness(entry)
    if not complete:
        return False, reason

    if entry.get("shared_roster") is not None:
        # Decided for all the units reading the page (_weigh_shared_rosters).
        check = entry.get("shared_roster_check")
        if not isinstance(check, dict):
            return False, "shared_roster_unchecked"
        if check.get("withheld"):
            return False, str(check["withheld"])

    if not isinstance(entry.get("observed_identities"),
                      list | tuple | set | frozenset):
        return False, "observed_identities_missing"
    # The producer's own verdict must agree. Either side may veto; neither
    # alone may authorise.
    if entry.get("retirement_authorized") is not True:
        return False, "producer_withheld_authority"
    return True, "identity_complete_unit_observation"


def _observed_identities(entry: object) -> set | None:
    """The stable identities this unit observation resolved."""
    if not isinstance(entry, dict):
        return None
    ids = entry.get("observed_identities")
    if not isinstance(ids, list | tuple | set | frozenset):
        return None
    out = set()
    for i in ids:
        if isinstance(i, list | tuple) and len(i) == 2:
            out.add((str(i[0]), str(i[1])))
        elif isinstance(i, str):
            out.add(("url", i))
    return out


def observed_profile_pages(fetched_counts: dict) -> frozenset[str]:
    """The profile pages this run's unit ledgers observed as a person's
    identity, less every unit's own directory page (a linkless row's url).

    A ledgered source's row whose page is among them is kept by
    ``deactivate_stale_faculty`` whatever its date, as observed in its own unit
    or moved to another."""
    pages: set[str] = set()
    directories: set[str] = set()
    for entry_map in fetched_counts.values():
        if not isinstance(entry_map, dict):
            continue
        for entry in entry_map.values():
            pages |= {value for kind, value in _observed_identities(entry) or ()
                      if kind == "url"}
            if isinstance(entry, dict) and (
                    page := canonical_profile_url(entry.get("unit_url"))):
                directories.add(page)
    return frozenset(pages - directories)


def _observed_ids(entry: object) -> frozenset[str] | None:
    """The entity ids this unit observation actually saw, when it recorded them."""
    if not isinstance(entry, dict):
        return None
    ids = entry.get("observed_entity_ids")
    if not isinstance(ids, list | tuple | set | frozenset):
        return None
    return frozenset(str(i) for i in ids)


def _ledger_listing_urls(ledger: object) -> frozenset[str]:
    """The listing pages a source's units read (each unit records its own)."""
    urls: set[str] = set()
    if isinstance(ledger, dict):
        for entry in ledger.values():
            if isinstance(entry, dict) and isinstance(
                    entry.get("listing_urls"), list | tuple):
                urls.update(u for u in entry["listing_urls"] if isinstance(u, str))
    return frozenset(urls)


def finalize_unit_ledger(ledger: dict[str, dict], opps: list[dict],
                         source: str) -> dict[str, dict]:
    """Fill in the consumer-owned half of each unit observation, in place.

    The collector attests what it SAW and what it could not resolve.
    Completeness is decided here, at the retirement boundary, from the
    collector's own roster coverage — never from a count, and never by the
    scraper that would benefit from claiming it.

    A unit present in the corpus but absent from the ledger is never
    synthesised: the pass preserves those records as unproven.
    """
    baseline_ids: dict[str, set[str]] = {}
    baseline_identities: dict[str, set] = {}
    listing = _ledger_listing_urls(ledger)
    for opp in opps:
        if opp.get("source") != source:
            continue
        if opp.get("source_type") != "faculty_research":
            continue
        if (opp.get("metadata") or {}).get("is_active") is False:
            continue
        unit = _unit_id_of(opp)
        if not unit:
            continue
        baseline_ids.setdefault(unit, set()).add(str(opp.get("id")))
        ident = identity_key(opp, listing)
        if ident:
            baseline_identities.setdefault(unit, set()).add(ident)

    for unit_id, entry in ledger.items():
        if not isinstance(entry, dict):
            continue
        base_ids = baseline_ids.get(unit_id, set())
        entry["baseline_active_count"] = len(base_ids)
        entry["baseline_identity_count"] = len(
            baseline_identities.get(unit_id, set()))

        # Recorded for observability only. MIN_SCRAPE_RATIO is a coarse health
        # signal now; it authorises nothing.
        observed = entry.get("observed_count")
        if isinstance(observed, int) and base_ids:
            entry["count_ratio"] = round(observed / len(base_ids), 4)
            entry["count_ratio_healthy"] = (
                observed >= MIN_SCRAPE_RATIO * len(base_ids))

        seen = _observed_identities(entry)
        known = baseline_identities.get(unit_id, set())
        left_out = entry.pop("left_out_identities", None)
        if seen is not None:
            entry["matched_identity_count"] = len(seen & known)
            entry["new_identity_count"] = len(seen - known)

            # The check that catches a person the SELECTOR never matched.
            # Coverage counted from matched rows can only say "every row I
            # matched, I parsed"; it is blind to someone the selector skipped.
            # If the page itself still links a baseline identity we did not
            # observe, that is parser loss, and the unit must not retire
            # anyone. Wellesley Chemistry proposed retiring two professors
            # whose profile links were on the page it had just scraped.
            document = _observed_identities(
                {"observed_identities": entry.get("document_identities")})
            if document:
                missed = (known & document) - seen
                entry["missed_present_identities"] = sorted(
                    "/".join(m) for m in missed)[:20]
                if missed and isinstance(entry.get("coverage"), dict):
                    entry["coverage"]["identity_match_failures"] = (
                        entry["coverage"].get("identity_match_failures", 0)
                        + len(missed))
                # How many were missed, and which gate left each one's card
                # out where one did, for the run summary; the rest are cards
                # no selector matched or rows dropped after the page was
                # read. A record only: every one of them still blocks.
                if missed:
                    entry["missed_present_count"] = len(missed)
                if missed and isinstance(left_out, dict):
                    missed_urls = {url for kind, url in missed if kind == "url"}
                    explained = {
                        str(gate): sorted(missed_urls.intersection(urls))
                        for gate, urls in left_out.items()
                        if isinstance(urls, list | tuple)}
                    entry["missed_left_out"] = {
                        gate: urls for gate, urls in sorted(explained.items()) if urls}

        complete, reason = unit_identity_completeness(entry)
        if entry.get("fetch_status") != _OK or entry.get("parse_status") != _OK:
            entry["completeness_status"] = "unknown"
            entry["retirement_authorized"] = False
            entry.setdefault("failure_reason", "fetch_or_parse_failed")
            continue
        if seen is None:
            entry["completeness_status"] = "unknown"
            entry["retirement_authorized"] = False
            entry.setdefault("failure_reason", "observed_identities_missing")
            continue
        if not complete:
            entry["completeness_status"] = "partial"
            entry["retirement_authorized"] = False
            entry["failure_reason"] = entry.get("failure_reason") or reason
            continue
        entry["completeness_status"] = COMPLETE
        entry["retirement_authorized"] = True
    _weigh_shared_rosters(ledger)
    return ledger


# Units that split one page between them (Colby's 34 departments read one
# People Directory) only read what the page gave each of them: a page that lost
# one department's people, or the back half of its list, still reads whole to
# every other department. So they stand or fall together, and together must
# read at least this share of the people they hold active.
SHARED_ROSTER_MIN_RATIO = 0.9


def _weigh_shared_rosters(ledger: dict[str, dict]) -> None:
    """Withhold every unit reading a shared page unless all of them read it whole.

    Whole means every unit is complete on its own (it read at least one faculty
    row and the page had no row anyone failed to read) and together they read
    at least ``SHARED_ROSTER_MIN_RATIO`` of their stored active rows.
    """
    pages: dict[str, list[dict]] = {}
    for entry in ledger.values():
        if isinstance(entry, dict) and isinstance(entry.get("shared_roster"), str):
            pages.setdefault(entry["shared_roster"], []).append(entry)
    for page, entries in pages.items():
        incomplete = sorted(str(e.get("unit_id")) for e in entries
                            if e.get("completeness_status") != COMPLETE)
        observed = sum(n for e in entries if isinstance(n := e.get("observed_count"), int))
        baseline = sum(n for e in entries
                       if isinstance(n := e.get("baseline_active_count"), int))
        if incomplete:
            withheld = "shared_roster_unit_incomplete"
        elif observed < SHARED_ROSTER_MIN_RATIO * baseline:
            withheld = "shared_roster_short"
        else:
            withheld = None
        if withheld:
            logger.warning(
                "deactivate_stale_faculty: %d unit(s) reading %s retire nobody "
                "(%s): %d incomplete %s; %d rows read for %d stored active",
                len(entries), page, withheld, len(incomplete), incomplete[:10],
                observed, baseline,
            )
        for entry in entries:
            entry["shared_roster_check"] = {
                "units": len(entries),
                "incomplete_units": incomplete[:10],
                "observed_count": observed,
                "baseline_active_count": baseline,
                "withheld": withheld,
            }
            if withheld and entry.get("retirement_authorized") is True:
                entry["completeness_status"] = "partial"
                entry["retirement_authorized"] = False
                entry["failure_reason"] = withheld


def _bucket_for(reason: str) -> tuple[str, str]:
    """``(record_bucket, unit_bucket)`` for a withheld-authority reason.

    Parser loss, ambiguous identity and a failed fetch need different people on
    different days, so they are never pooled into one "preserved" number.
    """
    if reason in ("blocked_unparsed_rows", "coverage_rows_unaccounted"):
        return "records_preserved_partial", "units_blocked_unparsed_rows"
    if reason in ("blocked_ambiguous_rows", "blocked_identity_match_failures",
                  "observed_identities_missing"):
        return ("records_preserved_ambiguous_identity",
                "units_blocked_ambiguous_identity")
    if reason in ("blocked_parser_errors", "blocked_partial_render_rows",
                  "empty_roster") or reason.startswith(("fetch_", "parse_")):
        if reason.startswith("parse_suspicious_zero"):
            return ("records_preserved_suspicious_zero",
                    "units_blocked_partial_fetch")
        return "records_preserved_failed_source", "units_blocked_partial_fetch"
    if reason in ("unit_identity_unverified", "count_is_not_authority"):
        return ("records_preserved_missing_lineage",
                "units_blocked_missing_lineage")
    if reason.startswith("coverage_") or reason in (
            "roster_source_unconfirmed", "producer_withheld_authority",
            "unrecognised_ledger_entry"):
        return "records_preserved_failed_source", "units_blocked_missing_lineage"
    if reason == "known_partial_roster" or reason.startswith("shared_roster_"):
        return "records_preserved_partial", "units_blocked_partial_fetch"
    if reason in ("partial_scrape",) or reason.startswith("completeness_"):
        return "records_preserved_partial", "units_blocked_unparsed_rows"
    return "records_preserved_failed_source", "units_blocked_partial_fetch"


def deactivate_stale_faculty(
    opps: list[dict],
    fetched_counts: dict[str, int | dict[str, int] | dict[str, dict]],
    today: date | None = None,
    held_sources: set[str] | frozenset[str] | None = None,
    *,
    dry_run: bool = False,
    run_start_active_ids: set[str] | frozenset[str] | None = None,
) -> dict:
    """Mark faculty absent from their directory re-scrape as inactive (in place).

    ``fetched_counts`` maps each faculty source that completed successfully in
    the current refresh run to one of

      * an int — the whole scrape's record count, which authorizes retirement
        only for a source proven to be one named academic unit; or
      * ``{unit: count}`` — a per-unit count ledger, which authorizes
        retirement unit by unit under the ratio gate; or
      * ``{unit_id: observation}`` — the full per-unit collection ledger, where
        each observation carries its own fetch/parse/validation/completeness
        status and the ids it actually saw. This is the only shape that can
        distinguish "this professor is gone" from "this collector did not see
        this professor", because only it records WHY a unit yielded what it did.

    With the full ledger the unit is identified from the record's own id
    (``faculty-{prefix}-{short}-{hash}``), which is the scrape boundary — one
    URL, one selector set. A record whose id carries no unit is preserved as
    ``lineage_missing`` rather than attached to a unit by resemblance.

    Sources that did not run (or errored) must be omitted and are never
    touched. ``held_sources`` are computed and reported but never written.
    ``dry_run`` computes and reports everything and mutates nothing.
    ``run_start_active_ids`` are the ids of the rows the corpus held active
    before this run; without them every row counts as one (``LOW_READ_RATIO``).

    Returns counts for newly deactivated/kept/inactive records, the
    preservation buckets, and — for every proposed retirement — the evidence
    that authorised it. ``archived_moved`` names each list-page row archived
    under the row another unit read for the same person (``duplicate_of``).
    """
    held_sources = held_sources or frozenset()
    today = today or date.today()
    cutoff = today - timedelta(days=GRACE_DAYS)
    low_read_cutoff = today - timedelta(days=LOW_READ_GRACE_DAYS)
    counts: dict = {
        "newly_deactivated": 0,
        "kept_fresh": 0,
        "already_inactive": 0,
        "skipped_partial_scrape": [],
        "skipped_missing_unit_ledger": [],
        # Ids a held source would have retired. Evidence, not an action.
        "would_deactivate": [],
        # Dry-run / audit surface.
        "dry_run": bool(dry_run),
        "records_considered": 0,
        "records_retirement_authorized": 0,
        "records_preserved_partial": 0,
        "records_preserved_suspicious_zero": 0,
        "records_preserved_missing_lineage": 0,
        "records_preserved_failed_source": 0,
        "records_preserved_ambiguous_identity": 0,
        "records_preserved_moved_unit": 0,
        "moved": [],
        "records_archived_moved_unit": 0,
        "archived_moved": [],
        "unlisted_profile_ids": [],
        "records_preserved_still_listed": 0,
        # Absent rows kept by a department's reviewed hold, with its evidence.
        "reviewed_holds": [],
        # Holds past their lapse date, which keep nobody, and holds within
        # 30 days of it, each with its unit.
        "lapsed_holds": [],
        "holds_lapsing_soon": [],
        "units_examined": 0,
        "units_complete_by_identity": 0,
        "units_blocked_unparsed_rows": 0,
        "units_blocked_ambiguous_identity": 0,
        "units_blocked_partial_fetch": 0,
        "units_blocked_missing_lineage": 0,
        "proposals": [],
        "units_authorized": [],
        "units_withheld": [],
        # Authorized units whose read accounts for fewer than half of the
        # people they held active before the run (``LOW_READ_RATIO``), and the
        # rows each keeps for now. ``stored_count`` is those people (rows that
        # can never retire left out), ``observed_count`` everything the unit
        # read, new rows included, so the two do not add up.
        "low_reads": [],
    }

    for source, entry_map in sorted(fetched_counts.items()):
        for unit, entry in sorted(entry_map.items()) if isinstance(entry_map, dict) else ():
            holds = entry.get("absence_holds") if isinstance(entry, dict) else None
            for rid, hold in sorted(holds.items()) if isinstance(holds, dict) else ():
                try:
                    days_left = (date.fromisoformat(hold["lapses_on"]) - today).days
                except (KeyError, TypeError, ValueError):
                    continue
                if days_left <= 30:
                    counts["lapsed_holds" if days_left <= 0 else "holds_lapsing_soon"].append(
                        {"entity_id": rid, "unit": f"{source}/{unit}", **hold})

    # Every identity seen ANYWHERE in this run. A professor who moved
    # departments is absent from their old unit and present in a new one;
    # retiring them on the old unit's evidence alone would deactivate someone
    # the very same run just observed.
    observed_run_wide: set = set()
    for entry_map in fetched_counts.values():
        if not isinstance(entry_map, dict):
            continue
        for entry in entry_map.values():
            seen = _observed_identities(entry)
            if seen:
                observed_run_wide |= seen

    by_source: dict[str, list[dict]] = {}
    for opp in opps:
        if opp.get("source_type") != "faculty_research":
            continue
        source = opp.get("source")
        if source in fetched_counts:
            by_source.setdefault(source, []).append(opp)

    for source, records in sorted(by_source.items()):
        active = [
            o for o in records
            if (o.get("metadata") or {}).get("is_active") is not False
        ]
        counts["already_inactive"] += len(records) - len(active)
        held = source in held_sources
        ledger = fetched_counts[source]

        if isinstance(ledger, dict):
            rich = any(isinstance(v, dict) for v in ledger.values())
            listing = _ledger_listing_urls(ledger)
            read = _read_on_pages(active, ledger, listing)
            by_unit: dict[str | None, list[dict]] = {}
            for record in active:
                key = _unit_id_of(record) if rich else _unit_of(record)
                by_unit.setdefault(key, []).append(record)
            # A stored person the source's directory still lists, by profile
            # link or by an address only their own row carries, is not gone
            # however the title gate read the row (UF PHHP lists Thomas A
            # Pearson with no title). Only in a unit that records its listed
            # rows: another college's professor is not kept by a PHHP listing.
            # Unless a record this run observed carries that address or link:
            # then the person is live there, and the stored row is a superseded
            # copy for the tombstone pass to fold away.
            listed: set = set()
            listed_units: set = set()
            for unit_id, entry in ledger.items():
                if isinstance(entry, dict) and isinstance(
                        entry.get("listed_identities"), list):
                    listed.update(entry["listed_identities"])
                    listed_units.add(unit_id)
            if listed:
                observed_here: set = set()
                for entry in ledger.values():
                    observed_here |= _observed_identities(entry) or set()
                for record in active:
                    if identity_key(record, listing) in observed_here:
                        listed -= _listed_tokens_of(record)

            for unit, unit_records in sorted(
                by_unit.items(), key=lambda kv: (kv[0] is None, kv[0] or "")
            ):
                counts["records_considered"] += len(unit_records)
                counts["units_examined"] += 1
                label = f"{source}/{unit}" if unit else f"{source}/(unnamed)"
                if unit is None:
                    # No unit identity on the record: never proven scraped by
                    # anything, so nothing may retire it.
                    logger.warning(
                        "deactivate_stale_faculty: %s has no unit lineage — "
                        "preserving records", label,
                    )
                    counts["skipped_missing_unit_ledger"].append(label)
                    counts["records_preserved_missing_lineage"] += len(unit_records)
                    counts["units_blocked_missing_lineage"] += 1
                    counts["kept_fresh"] += len(unit_records)
                    continue
                if unit not in ledger:
                    logger.warning(
                        "deactivate_stale_faculty: %s has no per-unit scrape "
                        "record — preserving records", label,
                    )
                    counts["skipped_missing_unit_ledger"].append(label)
                    counts["records_preserved_failed_source"] += len(unit_records)
                    counts["units_blocked_partial_fetch"] += 1
                    counts["kept_fresh"] += len(unit_records)
                    continue

                entry = ledger[unit]
                authorized, reason = unit_retirement_authority(
                    entry, len(unit_records),
                )
                if not authorized:
                    logger.warning(
                        "deactivate_stale_faculty: %s not authorised (%s) — "
                        "preserving %d record(s)", label, reason, len(unit_records),
                    )
                    bucket, unit_bucket = _bucket_for(reason)
                    counts[bucket] += len(unit_records)
                    counts[unit_bucket] += 1
                    counts["kept_fresh"] += len(unit_records)
                    counts["units_withheld"].append(
                        {"unit": label, "reason": reason,
                         "records_preserved": len(unit_records)})
                    if reason == "partial_scrape":
                        counts["skipped_partial_scrape"].append(label)
                    continue

                counts["units_complete_by_identity"] += 1
                counts["units_authorized"].append(
                    {"unit": label, "reason": reason,
                     "records": len(unit_records)})
                low_read = None
                if entry.get("shared_roster") is None:
                    held_before = [
                        (opp, who) for opp in unit_records
                        if (run_start_active_ids is None
                            or opp.get("id") in run_start_active_ids)
                        and (who := identity_key(opp, listing)) is not None
                        and _seen_date(opp) is not None]
                    # The people no unit read this run, then (seldom reached)
                    # those nothing else accounts for either, by the tests the
                    # loop below applies to each row.
                    absent = [(opp, who) for opp, who in held_before
                              if who not in observed_run_wide]
                    if len(held_before) - len(absent) < LOW_READ_RATIO * len(held_before):
                        absent = [
                            (opp, who) for opp, who in absent
                            if not (unit in listed_units and listed & _listed_tokens_of(opp))
                            and not (who[0] == "person"
                                     and _shown_on_page(opp, ledger, unit, read))
                            and not _reviewed_hold(entry, opp.get("id"), today)]
                        if len(held_before) - len(absent) < LOW_READ_RATIO * len(held_before):
                            low_read = {"unit": label,
                                        "observed_count": entry.get("observed_count"),
                                        "stored_count": len(held_before),
                                        "absent_count": len(absent), "records_waiting": 0}
                            counts["low_reads"].append(low_read)
                seen_identities = _observed_identities(entry) or set()
                for opp in unit_records:
                    seen = _seen_date(opp)
                    identity = identity_key(opp, listing)
                    if identity is None:
                        # No stable identity: a rename or a relocated profile
                        # would be indistinguishable from a departure.
                        counts["records_preserved_ambiguous_identity"] += 1
                        counts["kept_fresh"] += 1
                        continue
                    if identity in seen_identities:
                        # Observed this run — under whatever name the directory
                        # is writing today.
                        counts["kept_fresh"] += 1
                        continue
                    if identity in observed_run_wide:
                        # Same person, different unit: a move, not a departure.
                        # A list-page row past the grace window whose own page
                        # no longer shows the person, read or not, is archived
                        # under the one row another unit read for them, and
                        # keeps its id. With no such single row it stays.
                        heirs = []
                        if (identity[0] == "person" and seen is not None
                                and seen < cutoff and not _shown_on_page(
                                    opp, ledger, unit, (set(), set()))):
                            heirs = _read_elsewhere(
                                opp, identity, unit, active, ledger, listing)
                        if identity[0] == "url" and seen is not None:
                            successor = _profile_move_successor(opp, identity, unit, active, ledger, listing)
                            if successor is not None:
                                if not held:
                                    counts["unlisted_profile_ids"].append(opp["id"])
                                if seen < cutoff:
                                    heirs = [successor]
                        if len(heirs) == 1:
                            counts["archived_moved"].append({
                                "entity_id": opp.get("id"),
                                "duplicate_of": heirs[0].get("id"),
                                "from_unit": unit,
                                "to_unit": _unit_id_of(heirs[0]),
                                "school": opp.get("school"),
                            })
                            if held or dry_run:
                                counts["would_deactivate"].append(opp.get("id"))
                                continue
                            opp.setdefault("metadata", {}).update(
                                is_active=False,
                                deactivated_at=today.isoformat(),
                                deactivation_reason=DUPLICATE_REASON,
                                duplicate_of=heirs[0].get("id"))
                            counts["records_archived_moved_unit"] += 1
                            continue
                        counts["records_preserved_moved_unit"] += 1
                        counts["moved"].append({
                            "entity_id": opp.get("id"),
                            "identity": list(identity),
                            "from_unit": unit,
                            "school": opp.get("school"),
                        })
                        counts["kept_fresh"] += 1
                        continue
                    if seen is None or seen >= cutoff:
                        counts["kept_fresh"] += 1
                        continue
                    if unit in listed_units and listed & _listed_tokens_of(opp):
                        counts["records_preserved_still_listed"] += 1
                        counts["kept_fresh"] += 1
                        continue
                    if identity[0] == "person" and _shown_on_page(opp, ledger, unit, read):
                        counts["records_preserved_still_listed"] += 1
                        counts["kept_fresh"] += 1
                        continue
                    hold = _reviewed_hold(entry, opp.get("id"), today)
                    if hold:
                        counts["reviewed_holds"].append({"entity_id": opp.get("id"), **hold})
                        counts["kept_fresh"] += 1
                        continue
                    if low_read is not None and seen >= low_read_cutoff:
                        low_read["records_waiting"] += 1
                        counts["kept_fresh"] += 1
                        continue
                    counts["records_retirement_authorized"] += 1
                    counts["proposals"].append({
                        "entity_id": opp.get("id"),
                        "school": opp.get("school"),
                        "source": source,
                        "unit_id": unit,
                        "unit_name": (entry.get("unit_name")
                                      if isinstance(entry, dict) else None),
                        "department": opp.get("department"),
                        "last_seen_at": (opp.get("metadata") or {}).get(
                            "last_seen_at"),
                        "baseline_active_count": (
                            entry.get("baseline_active_count")
                            if isinstance(entry, dict) else None),
                        "observed_count": (entry.get("observed_count")
                                           if isinstance(entry, dict) else entry),
                        "identity": list(identity),
                        "observed_identities_recorded": True,
                        "coverage": (entry.get("coverage")
                                     if isinstance(entry, dict) else None),
                        "run_id": (entry.get("run_id")
                                   if isinstance(entry, dict) else None),
                        "collector_version": (entry.get("collector_version")
                                              if isinstance(entry, dict) else None),
                        "reason": "absent_from_complete_unit_observation",
                        "authority": reason,
                    })
                    if held or dry_run:
                        counts["would_deactivate"].append(opp.get("id"))
                        continue
                    _retire(opp, today)
                    counts["newly_deactivated"] += 1
            continue

        # A school-wide collector can average 95% while one department is
        # completely absent (for example, 95 fresh people in department A and
        # all 5 people in department B missing). Until collectors publish a
        # trusted per-unit ledger, source-level fetched_counts cannot prove
        # absence for any individual department. Preserve the old records.
        counts["records_considered"] += len(active)
        units = {
            unit.strip()
            for record in active
            if isinstance((unit := record.get("department")), str)
            and unit.strip()
        }
        has_unnamed_unit = any(
            not isinstance(record.get("department"), str)
            or not record["department"].strip()
            for record in active
        )
        if has_unnamed_unit or len(units) != 1:
            logger.warning(
                "deactivate_stale_faculty: %s spans %d named unit(s)%s but "
                "has no trusted per-unit scrape ledger — preserving records",
                source,
                len(units),
                " plus unnamed records" if has_unnamed_unit else "",
            )
            counts["skipped_missing_unit_ledger"].append(source)
            counts["records_preserved_missing_lineage"] += len(active)
            continue

        if fetched_counts[source] < MIN_SCRAPE_RATIO * len(active):
            logger.warning(
                "deactivate_stale_faculty: %s scrape yielded %d records vs %d "
                "currently active (< %.0f%%) — likely partial scrape, skipping",
                source, fetched_counts[source], len(active),
                MIN_SCRAPE_RATIO * 100,
            )
            counts["skipped_partial_scrape"].append(source)
            counts["records_preserved_partial"] += len(active)
            continue

        for opp in active:
            seen = _seen_date(opp)
            # Missing/unparseable last_seen_at: staleness can't be established,
            # so keep the record rather than guess.
            if seen is not None and seen < cutoff:
                counts["records_retirement_authorized"] += 1
                counts["proposals"].append({
                    "entity_id": opp.get("id"),
                    "school": opp.get("school"),
                    "source": source,
                    "unit_id": next(iter(units)),
                    "unit_name": next(iter(units)),
                    "department": opp.get("department"),
                    "last_seen_at": (opp.get("metadata") or {}).get("last_seen_at"),
                    "baseline_active_count": len(active),
                    "observed_count": fetched_counts[source],
                    "observed_entity_ids_recorded": False,
                    "run_id": None,
                    "collector_version": None,
                    "reason": "absent_from_complete_unit_observation",
                    "authority": "single_named_unit_count_ratio",
                })
                if held or dry_run:
                    counts["would_deactivate"].append(opp.get("id"))
                    continue
                _retire(opp, today)
                counts["newly_deactivated"] += 1
            else:
                counts["kept_fresh"] += 1

    return counts


def deactivate_trainee_faculty(opps: list[dict], selected=None,
                               held: frozenset[str] = frozenset(),
                               today: date | None = None) -> dict:
    """Retire, in place, active faculty rows whose stated title is a graduate
    student's or a postdoc's own role (``evidence.is_trainee_title``).

    Runs on every refresh, after the merges and before any unit ledger counts
    active rows: a merge writes ``is_active`` back to True, and a trainee row
    still active at the baseline, whose card the collector now drops, would
    read as a person the page links and the scrape missed, which blocks every
    retirement in its unit. ``selected`` limits the pass to this run's schools;
    rows of a school in ``held`` are counted, not changed.
    """
    return _retire_stated(
        opps, lambda opp, meta: is_trainee_title(meta.get("faculty_title")),
        TRAINEE_REASON, selected, held, today)


def deactivate_staff_faculty(opps: list[dict], selected=None,
                             held: frozenset[str] = frozenset(),
                             today: date | None = None) -> dict:
    """Retire, in place, active faculty rows whose stated title is an office,
    advising or school job, in the units that list their staff
    (``evidence.is_listed_staff``).

    Runs where ``deactivate_trainee_faculty`` does, for its reason.
    """
    return _retire_stated(
        opps, lambda opp, meta: is_listed_staff(
            str(opp.get("id")).rpartition("-")[0], meta.get("faculty_title")),
        STAFF_REASON, selected, held, today)


def deactivate_deceased_faculty(opps: list[dict], selected=None,
                                held: frozenset[str] = frozenset(),
                                today: date | None = None) -> dict:
    """Retire, in place, active faculty rows whose name or title says the
    person has died (``evidence.is_deceased_listing``).

    Runs where ``deactivate_trainee_faculty`` does, for its reason: the
    collectors drop such a card, and the row stored for it must leave the
    baseline before a unit ledger counts it. The row keeps its id.
    """
    return _retire_stated(
        opps, lambda opp, meta: is_deceased_listing(opp.get("pi_name"), meta.get("faculty_title")),
        DECEASED_REASON, selected, held, today)


def deactivate_retired_title_faculty(opps: list[dict], selected=None,
                                     held: frozenset[str] = frozenset(),
                                     today: date | None = None) -> dict:
    """Retire, in place, active faculty rows whose stated title is an emeritus
    or retired one (``evidence.is_retired_title``).

    The collectors have always dropped a card titled "Emeritus", so no row was
    stored for one; a row stored under a spelling they did not read ("Professor
    Emerit") is retired here, as ``deactivate_trainee_faculty`` retires a
    trainee's, and keeps its id. The caller holds UIUC: its collector lists an
    emeritus title that sits beside a current role or an active lab.
    """
    return _retire_stated(
        opps, lambda opp, meta: is_retired_title(meta.get("faculty_title")),
        RETIRED_TITLE_REASON, selected, held, today)


def deactivate_not_a_person_faculty(opps: list[dict], selected=None,
                                    held: frozenset[str] = frozenset(),
                                    today: date | None = None) -> dict:
    """Retire, in place, active faculty rows whose name is an office's, a
    directory link's or another label of the page (``evidence.is_not_a_person``).

    The collectors leave such a card out, so the row stored for it leaves the
    baseline where ``deactivate_trainee_faculty`` runs, for its reason.
    """
    return _retire_stated(
        opps, lambda opp, meta: is_not_a_person(opp.get("pi_name")),
        NOT_A_PERSON_REASON, selected, held, today)


def _retire_stated(opps: list[dict], states, reason: str, selected,
                   held: frozenset[str], today: date | None) -> dict:
    stamp = (today or date.today()).isoformat()
    retired: dict[str, int] = {}
    kept: dict[str, int] = {}
    for opp in opps:
        if opp.get("source_type") != "faculty_research":
            continue
        school = opp.get("school")
        if selected is not None and not selected(school):
            continue
        meta = opp.get("metadata") or {}
        if meta.get("is_active") is False or not states(opp, meta):
            continue
        if school in held:
            kept[school] = kept.get(school, 0) + 1
            continue
        meta = opp.setdefault("metadata", {})
        meta["is_active"] = False
        meta["deactivated_at"] = stamp
        meta["deactivation_reason"] = reason
        retired[school] = retired.get(school, 0) + 1
    return {"deactivated": sum(retired.values()), "by_school": retired, "held": kept}
