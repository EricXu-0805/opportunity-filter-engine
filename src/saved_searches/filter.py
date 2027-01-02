"""The saved-search refresh's filter: the match view's predicates, in Python.

Used by the cron route (backend/routes/saved_searches.py) to compute,
server-side, the set of opportunities currently matching each saved
search's filters_json. The match-set is diff'd against the prior cron
run to populate saved_searches.new_match_ids.

The results page filters on the server: POST /matches/view applies
``_apply_match_view_rows`` in backend/routes/matches.py. This module follows
that function across these dimensions:
  - filters.paid in {'', 'yes', 'no'}
  - filters.intl in {'', 'yes', 'no'}
  - filters.source in {'', '<source-name>'}
  - filters.onCampus in {'', 'yes', 'no'}
  - filters.deadline in {'', 'rolling', '7', '14', '30', 'passed'}
  - filters.scope in {'', 'campus', 'open'}, through the view's own
    ``_in_view_scope`` and view rows, against the student's home school
  - query text search across title/organization/keywords/description,
    read as the card serves them (after the public contact boundary), with
    web addresses in the description left out as the results page does;
    whole terms only, without the view's accent folding, title-word match
    and match of every word apart (see ``_matches_query``)
  - filters.opportunityType, by the view's own types

filters.intl 'no' ("include programs for U.S. citizens only") adds nothing
here: the route leaves those records out of an international student's refresh
(hard_exclusion), so the email never counts a program they may not apply to.

Not applied: filters.minScore, nor the results page's low-fit cut (it leaves
out records the ranking puts in its low_fit bucket), nor its narrowing to
professors of the student's area (filters.allProfessors). All read the match
view's ranking of the profile the browser sends, with or without the AI pass,
and repeating it here would mean a full ranking per saved search on the API's
one match thread. The route excludes what the student's stored profile rules
out (hard_exclusion), and the match view applies them when the results open;
the New badge and the digest say so for the minimum score.

Filter input shape (from saved_searches.filters_json):
  {
    "paid": "" | "yes" | "no",
    "intl": "" | "yes" | "no",
    "source": str,
    "onCampus": "" | "yes" | "no",
    "deadline": "" | "rolling" | "7" | "14" | "30" | "passed",
    "scope": "" | "campus" | "open"   (absent on rows saved before it),
    "minScore": int   (not applied here),
    "allProfessors": true   (not applied here; absent unless chosen)
  }
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from datetime import date, datetime

from backend.lib.opportunity_detail import pay_is_inferred
from backend.lib.public_projection import redact_embedded_emails
from backend.routes.matches import (
    _has_research_topic,
    _in_view_scope,
    _match_view_row,
    without_inner_name_matches,
)
from src import reviewed_program_pairs as program_pairs
from src.evidence import faculty_contact_claims_unverified, record_kind, stated_listing_deadline
from src.matcher.ranker import _normalize_type_key, _word_re, expand_search_aliases, without_web_addresses


def days_until(deadline: str | None) -> int | None:
    """Return calendar days from today until ``deadline`` (YYYY-MM-DD).

    Returns ``None`` when the input is missing, empty, or unparseable.
    Negative values indicate the deadline is in the past. Matches the
    frontend's daysUntil() in lib/match-utils.ts so cron-side filtering
    agrees with what the user sees on /results.
    """
    if not deadline:
        return None
    try:
        dl = datetime.strptime(deadline[:10], "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None
    return (dl - date.today()).days


def _matches_paid(opp_paid: str | None, want: str) -> bool:
    if not want:
        return True
    if want == "yes":
        return opp_paid in ("yes", "stipend")
    if want == "no":
        return opp_paid in ("no", "unknown") or opp_paid is None
    return True


def _matches_intl(eligibility: dict, want: str) -> bool:
    if not want:
        return True
    if want == "yes":
        return eligibility.get("international_friendly") == "yes"
    return True


def _matches_type(opp: dict, want: object) -> bool:
    """The results page's type pills (`_in_view_type` in the match view): a
    professor's profile and a posted research opening both carry the type
    "research", and a search saved on "research" keeps reading both."""
    is_person = record_kind(opp) == "faculty_contact"
    if want == "professor":
        return is_person
    raw_type = opp.get("opportunity_type")
    if not isinstance(raw_type, str):
        return False
    if want == "research_posting":
        return not is_person and _normalize_type_key(raw_type) == "research"
    return _normalize_type_key(raw_type) == want


def _matches_source(opp_source: str | None, want: str) -> bool:
    return not want or opp_source == want


def _matches_on_campus(opp_on_campus: bool | None, want: str) -> bool:
    if not want:
        return True
    if want == "yes":
        return opp_on_campus is True
    if want == "no":
        return opp_on_campus is False
    return True


def _matches_deadline(opp: dict, want: str) -> bool:
    if not want:
        return True
    if record_kind(opp) != "listing":
        return False
    # 'rolling' reads a different field, so it takes the whole record. Note the
    # fallthrough below returns True for an unrecognised value: before this
    # branch existed, a saved search carrying deadline='rolling' matched every
    # record instead of the rolling ones. Any future value must land here too.
    if want == "rolling":
        return opp.get("is_rolling") is True
    stated = stated_listing_deadline(opp)
    d = (stated - date.today()).days if stated is not None else None
    if want == "passed":
        return d is not None and d < 0
    try:
        cutoff = int(want)
    except ValueError:
        return True
    return d is not None and 0 <= d <= cutoff


def queued_deadline_supported(opp: dict | None, deadline_filter: str | None) -> bool:
    """Keep a historical hit if its stated date aged out, or its shard is missing.

    An estimated or unstated date could never have justified a calendar-window
    match. This also cleans up queues built with the former raw-date filter.
    """
    if opp is None or deadline_filter not in ("7", "14", "30", "passed"):
        return True
    return stated_listing_deadline(opp) is not None


def _matches_scope(
    opp: dict, want: str, home_school: str | None, view_rows: Mapping | None,
) -> bool:
    """The match view's scope rule over the view's own row for ``opp``.

    The row, not the record: a faculty profile's card says audience
    'unknown' and an unreviewed record's card carries no audience, whatever
    the stored record holds. ``view_rows`` maps an id to its row as the view
    keys them; a record it lacks gets its row built here.
    """
    if not _scope_applies(want, home_school):
        return True
    row = view_rows.get(opp.get("id")) if view_rows is not None else None
    if row is None:
        row = _match_view_row(opp)
    return _in_view_scope(row, want, home_school)


def _scope_applies(want: str, home_school: str | None) -> bool:
    """Whether scope ``want`` filters anything for ``home_school``.

    None means no stored profile: the campus scope is then left unapplied,
    as the route's exclusions are, rather than applied to a guessed school.
    """
    return bool(want) and not (want == "campus" and home_school is None)


def out_of_scope_ids(
    ids: Iterable[str],
    filters: dict,
    *,
    home_school: str | None,
    view_rows: Mapping | None,
) -> set[str]:
    """Of ``ids``, those whose view row tonight is outside filters.scope.

    For a queue built before the refresh read the scope. An id with no row
    in ``view_rows`` is not in tonight's records, so it is unknown rather
    than out of scope and is not returned.
    """
    scope = filters.get("scope") or ""
    if view_rows is None or not _scope_applies(scope, home_school):
        return set()
    return {
        oid for oid in ids
        if oid in view_rows and not _in_view_scope(view_rows[oid], scope, home_school)
    }


_WORD_BOUNDARY_TERM_MAX_LEN = 3


def _served_query_fields(opp: dict) -> tuple:
    """The fields a query reads, as the record's card serves them.

    The card passes each of them through the public contact boundary, so the
    query reads what that boundary returns rather than the stored text. The
    description's web addresses are left out, as on the results page (M104).
    """
    fields = [
        opp.get("title") or "",
        opp.get("organization") or "",
        opp.get("department") or "",
        opp.get("description_clean") or opp.get("description_raw") or "",
    ]
    fields.extend(kw for kw in opp.get("keywords") or [] if isinstance(kw, str))
    served = [redact_embedded_emails(field) for field in fields]
    served[3] = without_web_addresses(served[3])
    return tuple(served)


def _query_fields(opp: dict, served: dict | None) -> tuple:
    """``_served_query_fields(opp)``, kept in ``served`` across calls if given.

    The cron checks every saved search against the same records, and the
    boundary costs about 7 s over the committed corpus, so it keeps one
    ``served`` for the whole run: each record is read through it at most once.
    """
    if served is None:
        return _served_query_fields(opp)
    entry = served.get(id(opp))
    # The record is kept with its fields, so an id reused by another object
    # can never answer for it.
    if entry is None or entry[0] is not opp:
        entry = served[id(opp)] = (opp, _served_query_fields(opp))
    return entry[1]


def _matches_query(opp: dict, query_lower: str, served: dict | None = None) -> bool:
    if not query_lower:
        return True
    haystacks = [field.lower() for field in _query_fields(opp, served)]
    terms = expand_search_aliases(query_lower)
    if record_kind(opp) == "faculty_contact":
        # As on the results page: a name answers what it begins with, so a
        # saved "riss" is the program and not everyone named Morrissey.
        haystacks = without_inner_name_matches(haystacks[0], haystacks, terms)
    # A term short enough to live inside ordinary English must match a whole
    # word. Every faculty description ends "...opportunities are currently
    # available", which contains av-AI-lable, re-SE-arch and depart-ME-nt, so
    # a saved search for "ai" was mailing the student 92% of the corpus. Same
    # rule and same threshold as the /matches/view predicate's whole-term
    # match.
    #
    # The view also folds accents, reads a term's words in any order in the
    # title (search_title_words) and finds a row that shows every word in
    # different places. This does none of the three: last_result_ids does
    # not say which rule built it, so the first refresh under a wider rule
    # would report every record the rule added as new (up to 185 for one
    # query, measured 2026-12-30). A saved search therefore reports a subset
    # of what its results page lists.
    #
    # Aliases come from the same place the route gets them. The results page
    # tells the student their search is "(also matching: machine learning)",
    # and this digest was then mailing them the bare token: a saved "nlp"
    # matched 37 records here against 324 on the site.
    for term in terms:
        if len(term) <= _WORD_BOUNDARY_TERM_MAX_LEN:
            pattern = _word_re(term)
            if any(pattern.search(h) for h in haystacks):
                return True
        elif any(term in h for h in haystacks):
            return True
    return False


def match_filter(opp: dict, filters: dict) -> bool:
    """True if a single opportunity passes the filter dict.

    Defensive against missing / non-dict eligibility on the opp side —
    real opportunities.json data is well-formed but cron should never
    crash on a single malformed row.
    """
    topic = filters.get("researchTopic")
    if topic:
        if not isinstance(topic, str):
            return False
        normalized = topic.strip().casefold()
        if normalized and not _has_research_topic(opp.get("keywords"), normalized):
            return False
    wanted_type = filters.get("opportunityType")
    if wanted_type and not _matches_type(opp, wanted_type):
        return False
    is_faculty_contact = faculty_contact_claims_unverified(opp)
    eligibility = opp.get("eligibility") or {}
    if not isinstance(eligibility, dict):
        eligibility = {}
    paid = opp.get("paid")
    if filters.get("paid") and (
        is_faculty_contact or opp.get("paid_attribution") == "inferred" or pay_is_inferred(opp, paid)
    ):
        paid = "unknown"
    return (
        _matches_paid(paid, filters.get("paid", ""))
        and _matches_intl(
            {"international_friendly": "unknown"}
            if is_faculty_contact
            else eligibility,
            filters.get("intl", ""),
        )
        and _matches_source(opp.get("source"), filters.get("source", ""))
        and _matches_on_campus(
            None if is_faculty_contact else opp.get("on_campus"),
            filters.get("onCampus", ""),
        )
        and _matches_deadline(opp, filters.get("deadline", ""))
    )


def filter_opportunities(
    opportunities: Iterable[dict],
    filters: dict,
    query: str = "",
    *,
    served: dict | None = None,
    home_school: str | None = "uiuc",
    view_rows: Mapping | None = None,
    excluded_ids: set[str] | None = None,
    preferred_ids: Collection[str] = (),
) -> list[dict]:
    """Return opportunities matching ``filters`` + ``query`` text search.

    Order is preserved from the input iterable. The cron only cares about
    the set of matched IDs, but downstream callers may want the full row
    (e.g. a future "show me what's in this saved search right now" route).
    ``served``: an empty dict shared by calls over the same records, so each
    record's served fields are read once (see ``_query_fields``).
    ``home_school``: the student's school, as the match view reads it, for
    filters.scope (None: unknown, see ``_scope_applies``); ``view_rows``: the
    match view's rows by id, if built.
    """
    q = (query or "").strip().lower()
    scope = filters.get("scope") or ""
    selected = []
    candidates = {}
    matched_members = set()
    for opportunity in opportunities:
        oid = opportunity.get("id")
        if excluded_ids and oid in excluded_ids:
            continue
        if oid in program_pairs.ALL_IDS:
            candidates[oid] = opportunity
        if (match_filter(opportunity, filters) and _matches_scope(opportunity, scope, home_school, view_rows)
                and _matches_query(opportunity, q, served)):
            selected.append(opportunity)
            if oid in program_pairs.ALL_IDS:
                matched_members.add(oid)
    hidden = {
        oid for pair in program_pairs.verified_pairs(candidates) for oid in pair.redundant_ids(matched_members, preferred_ids)
    }
    if hidden:
        return [o for o in selected if o.get("id") not in hidden]
    return selected


def matching_ids(
    opportunities: Iterable[dict],
    filters: dict,
    query: str = "",
    *,
    served: dict | None = None,
    home_school: str | None = "uiuc",
    view_rows: Mapping | None = None,
    excluded_ids: set[str] | None = None,
    preferred_ids: Collection[str] = (),
) -> list[str]:
    """Same as filter_opportunities but returns just the opportunity IDs.

    Stable insertion order. Used by the cron to compute the result set
    that gets diff'd against last_result_ids.
    """
    return [
        str(o["id"])
        for o in filter_opportunities(
            opportunities, filters, query,
            served=served, home_school=home_school, view_rows=view_rows,
            excluded_ids=excluded_ids, preferred_ids=preferred_ids,
        )
        if o.get("id")
    ]
