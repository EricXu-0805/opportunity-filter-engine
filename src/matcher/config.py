"""Tunable knobs for the matching algorithm.

Centralized so they can be A/B tested or overridden via env without
touching `ranker.py`. Any value here that gets re-tuned should be
captured in a CHANGELOG entry along with offline-eval delta numbers
once we add the eval harness.

Convention: 0-100 scoring everywhere; 0.0-1.0 only for layer weights.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class LayerWeights:
    eligibility: float
    readiness: float
    upside: float


WEIGHTS_DEFAULT = LayerWeights(
    eligibility=_env_float("OFE_W_ELIG", 0.45),
    readiness=_env_float("OFE_W_READY", 0.35),
    upside=_env_float("OFE_W_UPSIDE", 0.20),
)

BUCKET_THRESHOLDS: tuple[tuple[float, str], ...] = (
    (_env_float("OFE_BUCKET_HIGH", 70.0), "high_priority"),
    (_env_float("OFE_BUCKET_GOOD", 62.0), "good_match"),
    (_env_float("OFE_BUCKET_REACH", 42.0), "reach"),
    (0.0, "low_fit"),
)

# high_priority is a focused "review these first" shortlist: at most N results
# that ALSO clear a floor, OFE_BUCKET_HIGH, or OFE_BUCKET_GOOD for a professor
# on the student's topic. A flat absolute floor alone produced wildly
# uneven counts (5 for one profile, 80 for another) because score distributions
# differ per profile; capping at a target count normalizes it while the floor
# keeps the bucket from promoting weak matches on sparse queries (RANK-6).
HIGH_PRIORITY_TARGET_COUNT = int(_env_float("OFE_HIGH_PRIORITY_TARGET", 20))

# A list of several types takes this many research rows, then one row of each
# other type, inside every label (ranker._take_turns), and a High Priority
# place asks that the row be about the student's topic. 0 switches both off:
# one score order, and the absolute High floor for every type.
RESEARCH_ROWS_PER_OTHER = int(_env_float("OFE_RESEARCH_ROWS_PER_OTHER", 3))

# How similar (TF-IDF cosine) a summer program's text must be to the student's
# topics before it may take a High Priority place. Set on 461 pairs of a sample
# student and a program, scored without seeing the rank (2027-01-01): of the
# five closest dated programs per student, 0.10 kept 18 that fit, 1 near and 3
# unrelated (3 unscored); 0.06 kept 24, 8 and 13 (8 unscored). A student who
# named no topic is compared on the topics of the major, a longer text whose
# cosines run lower.
PROGRAM_TOPIC_SIM = _env_float("OFE_PROGRAM_TOPIC_SIM", 0.10)
PROGRAM_MAJOR_SIM = _env_float("OFE_PROGRAM_MAJOR_SIM", 0.05)
# How similar the text of a professor who names topics must be to what the
# student typed to count as meeting it where no topic of theirs does: under it
# the student's own department goes first. Of 0.10, 0.15 and 0.20 the middle one
# gave 158 judged sample students the most rows that fit (2027-01-02).
OWN_MAJOR_TEXT_SIM = _env_float("OFE_OWN_MAJOR_TEXT_SIM", 0.15)

PROFICIENCY_WEIGHTS: dict[str, float] = {
    "expert": 1.0,
    "experienced": 0.75,
    "beginner": 0.5,
}

INTL_UNKNOWN_SCORE = _env_float("OFE_INTL_UNKNOWN", 60.0)
# Internships whose sponsorship field is blank still mostly allow CPT/OPT, so a
# flat 60 over-deters F-1 students from their primary audience. Score "unknown"
# internships higher than research/other postings — verify-don't-rule-out.
INTL_UNKNOWN_INTERNSHIP_SCORE = _env_float("OFE_INTL_UNKNOWN_INTERNSHIP", 72.0)
# A Simplify internship labelled "Does Not Offer Sponsorship" (M121) is listed
# for an international student, not excluded: CPT/OPT may still cover it. The
# label still says something against the student that a blank field does not,
# so it scores below an unknown internship, at the "verify" level, and far
# above the 0 of a stated citizenship rule.
INTL_NO_SPONSORSHIP_INTERNSHIP_SCORE = _env_float("OFE_INTL_NO_SPONSORSHIP_INTERNSHIP", 60.0)

# The score for a student who left the coursework field blank. It is a
# neutral prior, and _coursework_score floors the count component at it so
# that stating a fact can never rank below stating nothing.
COURSEWORK_UNKNOWN = _env_float("OFE_COURSE_UNKNOWN", 30.0)
COURSEWORK_PER_COURSE = _env_float("OFE_COURSE_PER", 12.0)
COURSEWORK_MAX_FROM_COUNT = _env_float("OFE_COURSE_MAX_COUNT", 70.0)
COURSEWORK_RELEVANCE_BONUS = _env_float("OFE_COURSE_RELEVANCE", 30.0)

# Peak size of the coursework lift at the far right of the search-focus slider,
# on the scale of the other additive bonuses (stated interests 8, own college 4,
# own school 4). It is applied to the RELEVANCE half of the coursework score
# only — the count half is the same number against every professor in a list, so
# weighting it would move the level and order nothing.
COURSEWORK_FOCUS_BONUS = _env_float("OFE_COURSE_FOCUS_BONUS", 8.0)

INTEREST_BONUS_CAP = _env_float("OFE_INTEREST_BONUS_CAP", 8.0)
# With no stated interests the interest bonus is structurally 0 and the major
# is the student's only topical signal — yet major-DIRECT matches (a CogSci
# freshman's own CogSci faculty) trailed off-field national programs by ~3 pts
# (2026-07 audit). Below INTEREST_BONUS_CAP (interests LEAD when present),
# above college/home affinity (4.0).
EMPTY_INTEREST_MAJOR_BONUS = _env_float("OFE_EMPTY_INTEREST_MAJOR_BONUS", 6.0)
# On top of it when the row names the student's major itself, not only its
# group; twice for the department of that name. More than the keyword score of
# one topic of the group, which a neighbouring department's page has as often.
OWN_MAJOR_BONUS = _env_float("OFE_OWN_MAJOR_BONUS", 2.5)
INTEREST_BONUS_PER_HIT = _env_float("OFE_INTEREST_BONUS_PER_HIT", 3.0)

DEADLINE_PASSED_PENALTY = _env_float("OFE_DEADLINE_PENALTY", 0.7)

GRAD_LEVEL_PENALTY = _env_float("OFE_GRAD_LEVEL_PENALTY", 0.65)

# Research-topic alignment: when a student names specific research interests,
# a research posting whose curated areas *contradict* them is demoted. "Unknown"
# (we have no specific area for the lab — true for ~73% of faculty rows that
# carry only a broad department field) defaults to a no-op 1.0: a missing
# enrichment is a data gap, not evidence of poor fit, so penalizing it would
# systematically steer research-seekers away from research. Only a *confirmed*
# mismatch (the lab has specific keywords, none align) is penalized.
TOPIC_UNKNOWN_PENALTY = _env_float("OFE_TOPIC_UNKNOWN_PEN", 1.0)
TOPIC_MISMATCH_PENALTY = _env_float("OFE_TOPIC_MISMATCH_PEN", 0.80)

# "I'm still exploring" mode (profile.exploring=True): a student who hasn't
# settled on a direction. The matcher then WIDENS rather than narrows —
#   * cross/same-domain major mismatches lift to a single floor (a "wrong" major
#     is breadth, not poor fit),
#   * the topic-alignment penalty is suppressed (don't steer an explorer away
#     from areas they haven't ruled out),
#   * readiness (resume/skills) is de-emphasized (early-stage students shouldn't
#     rank on application-readiness),
#   * the top buckets are diversity-sampled so the explorer sees breadth across
#     research areas / opportunity types instead of one lab cluster.
EXPLORE_MAJOR_MISMATCH_FLOOR = _env_float("OFE_EXPLORE_MAJOR_FLOOR", 25.0)
EXPLORE_READINESS_DROP = _env_float("OFE_EXPLORE_READINESS_DROP", 0.10)

STRETCH_SIGMOID_K = _env_float("OFE_STRETCH_K", 0.07)
STRETCH_MIDPOINT = _env_float("OFE_STRETCH_MID", 55.0)
STRETCH_BLEND = _env_float("OFE_STRETCH_BLEND", 0.45)

SEMANTIC_RERANK_TOPK = int(_env_float("OFE_SEMANTIC_TOPK", 200))
SEMANTIC_RERANK_WEIGHT = _env_float("OFE_SEMANTIC_W", 0.5)
SEMANTIC_RERANK_FALLBACK_CAP = _env_float("OFE_SEMANTIC_FALLBACK_CAP", 0.2)

# Seasonal boost: summer research / REU postings are most actionable in the
# spring-into-summer window when their cycles are open, so they get a small
# multiplicative lift during those months. Applied AFTER the stretch transform
# (like the deadline/grad multipliers) and gated to opportunity_type
# 'summer_program' so it never perturbs the score of a non-seasonal posting.
# Months are 1-12; default Feb-July covers the apply-now-for-summer window.
SEASONAL_BOOST_ENABLED = os.environ.get("OFE_SEASONAL_BOOST", "1") not in ("0", "false", "False")
SEASONAL_BOOST_FACTOR = _env_float("OFE_SEASONAL_FACTOR", 1.10)
SEASONAL_BOOST_MONTHS: frozenset[int] = frozenset(
    int(m) for m in os.environ.get("OFE_SEASONAL_MONTHS", "2,3,4,5,6,7").split(",") if m.strip()
)

# Upside keyword_score maps a raw similarity via 15 + sim * SCALE. The base
# upside layer is corpus-fitted TF-IDF, whose cosines top out ~0.16, so it needs
# a large multiplier to reach usable scores. (Embeddings power semantic_rerank,
# which blends cosine*100 directly and does not use this scale.)
SIMILARITY_SCALE_TFIDF = _env_float("OFE_SIM_SCALE_TFIDF", 400.0)

TFIDF_MAX_FEATURES = 5000

# Major→topic implicit keyword bridge. A student who hasn't written explicit
# research interests still steers ranking through field-typical keywords derived
# from their major. CAPPED well below an explicit-interest match (which reaches
# 75-100 in keyword_score) so the implicit signal only reorders the 25.0 baseline
# tier — it can never outrank a real stated interest. This is the numeric
# "explicit interests LEAD, major DRIVES" guarantee.
IMPLICIT_MAJOR_KEYWORD_CEILING = _env_float("OFE_IMPLICIT_MAJOR_CEIL", 55.0)
IMPLICIT_MAJOR_PER_HIT = _env_float("OFE_IMPLICIT_MAJOR_PER_HIT", 10.0)

# Major's share of the eligibility layer. Raised from the original 0.20 so the
# student's major actually steers ranking (it was too weak to reorder), but kept
# moderate so it MODULATES rather than OVERRIDES an explicit stated interest — a
# vet major who writes "computer vision" must still see CV work near the top.
# The remaining (1 - this) is split across year/intl/skill/type in the original
# 30:20:15:15 proportion, so the eligibility layer always sums to 1.0.
ELIG_MAJOR_WEIGHT = _env_float("OFE_ELIG_MAJOR_W", 0.24)

# College→department affinity: a small additive nudge (pre-stretch, like the
# interest bonus) when the opportunity's department matches the student's college.
# Strictly below INTEREST_BONUS_CAP (8.0) so college stays a tiebreaker, not a
# driver. Missing department → no bonus, never a penalty.
COLLEGE_AFFINITY_MAX = _env_float("OFE_COLLEGE_AFFINITY_MAX", 4.0)

# Home-school priority: when the cross-school toggle (include_cross_school) is
# on, the student's own school gets a small additive nudge (pre-stretch, like
# the college affinity) so 本校 wins ties against an equally-scored cross-school
# record — but stays far too small to outrank a clearly better topical match
# elsewhere (interests LEAD is the product law).
HOME_SCHOOL_AFFINITY_MAX = _env_float("OFE_HOME_SCHOOL_AFFINITY_MAX", 4.0)

# Thin-inventory honesty: when a profile has fewer than this many topically
# relevant visible results, the client shows "few matches in your field" instead
# of implying the padded generic total is all field-relevant.
THIN_INVENTORY_FLOOR = int(_env_float("OFE_THIN_INVENTORY_FLOOR", 8))

# Internal responsiveness signals (红黑榜 v1, aggregated + anonymous): an
# opportunity where >= RESPONSIVENESS_MIN_N distinct devices made contact AND
# at least one reached got-reply/interviewing earns a small additive bonus.
# On by default since 2026-07 (Eric's call): the MIN_N gate already suppresses
# thin data, so the bonus self-activates once real volume arrives. 2.0 sits
# below college/home affinity (4.0) and the 3.0 clamp, so responsiveness breaks
# ties but can never outrank topical fit (interests LEAD is the product law).
RESPONSIVENESS_MIN_N = 3
RESPONSIVENESS_BONUS = _env_float("OFE_RESPONSIVENESS_BONUS", 2.0)

# ── Matcher version ──────────────────────────────────────────────────────────
# One authoritative version string for the whole matching decision (scoring,
# bucketing, reasons, unknown semantics, the small model's order). Served on every match
# response and folded into every match cache key (server snapshots, the
# frontend localStorage cache, the explain caches) so results computed under
# different logic can never silently coexist.
#
# Bump _MATCHER_VERSION_BASE whenever matching LOGIC changes (new formula,
# new bucket algorithm, new unknown policy). The fingerprint suffix covers
# CONFIG drift automatically: every tunable above is hashed, so an env-var
# override (OFE_BUCKET_HIGH=75, a different topic penalty, …) yields a
# distinct version without anyone remembering to bump — two processes with
# different knobs can no longer emit identical-looking results.
# 4: truthfulness W11 — the actionability tie-break now uses the shared
# harvested-provenance email bar (a synthesized address no longer counts).
# 5: the LLM rerank blends on a shared scale. The model's 0..100 verdict is
# mapped onto the candidate slice's own rule-score band before blending, so it
# reorders that slice instead of ejecting members of it past records it was
# never shown. A formula change, not a knob change — the fingerprint below
# would not have caught it on its own.
# 6: a faculty record's `majors` is the department the professor sits in, not a
# requirement anyone stated, so missing it no longer costs anything; and an
# unrecognised field name is scored as unknown rather than as a cross-domain
# clash. Both were charging a penalty for a fact the source never carried.
# 7: target truth — a record that states its listing is closed, or that it is
# published as reference material, leaves the candidate universe entirely.
# Removing 861 phantom rows also moves the percentile bucket cutoffs, so every
# cached ranking from version 6 describes a universe that no longer exists.
# 8: records whose source_type was never reviewed are no longer actionable, so
# they leave the ranked universe entirely. The fingerprint below cannot see
# this — the change is in `target_truth`, not in a weight — so the base is what
# has to move, or a cached v7 conclusion would keep serving the 26 rows this
# removed.
# 9: answering the coursework question can no longer score below leaving it
# blank. The no-answer prior (30) used to outrank one course (12) and two
# courses (24), so honest partial answers were penalised; the count
# component is now floored at that prior. The fingerprint DOES move here
# too (COURSEWORK_UNKNOWN joined the hashed knobs), but the base moves as
# well because the change is a formula, not a value: a deployment that
# happened to keep the same numbers would still be scoring differently.
# 10: coursework relevance matches a field, not a substring. "CS" used to count
# as relevant to economics, genomics, statistics and American politics because
# its two letters are inside them — 14.5% of the corpus lit up for a CS
# student. No hashed knob moved, so only the base can retire the cached
# conclusions that rule produced.
# 11: college affinity matches a department, not a substring of one. "art" is
# inside "department", so a Fine & Applied Arts student collected the bonus on
# 86,425 of 129,328 faculty records - mathematics, English and psychology at the
# head of the list. No hashed knob moves for this either.
# 12: the search-focus slider leans on coursework instead of on a constant. Its
# right-hand half used to raise the readiness layer's weight from 0.35 to 0.45,
# and four fifths of that layer is the same number against every faculty record
# in a list — measured spread 0.23-0.88 points against 5.3-15.2 for the other
# two layers, and removing the layer outright left 21 to 25 of the visible top
# 25 in place. So pushing the slider toward "Coursework" bought a louder
# constant and quieter interest matching. Readiness now stops at its midpoint
# weight, eligibility takes what it was given, and coursework relevance earns an
# additive lift of its own.
# 13: the mentor and pathway keyword scans anchor their stems on the left.
# They stay substring scans so inflections still count ("mentored", "teaching",
# "publications"), but a stem inside an unrelated word no longer does:
# "synthesis" was scoring as thesis on 399 of the 453 records matching it, and
# "machine learning" drew a mentorship point on 1,160 records for naming the
# lab's own research topic. A formula change the fingerprint cannot see.
# 14: estimated/inferred deadlines cannot drive urgency or seasonal scoring;
# selected opportunity types are a set; the high-priority shortlist has a
# strict canonical top-N cap (including ties), with ordered lower-band cutoffs.
# No layer weights changed, so the manual base retires the old conclusions.
# 15: selected types are hard result-universe boundaries. Major affinity and
# unknown record types can no longer admit an opportunity the user did not
# select; invalidate snapshots and explanations built with that old filter.
# 16: inferred major and skill labels, and optional skills, are positive-only
# relevance signals. They cannot manufacture missing qualifications or score
# below unknown requirements. Retire cached scores and gap explanations.
# 17: buckets are cut per opportunity type. The Reach cut was the p40 of every
# selected type at once, so ticking Research revealed 200 summer programs that
# Summer alone hid. Each type now takes its cutoffs from its own scores and only
# the 20-place High Priority shortlist is shared, so snapshots, cursors and
# cached lists cut from the mixed distribution must not survive.
# 18: college affinity covers every college the profile form offers. It knew
# only UIUC's eleven names, so a student at any other school had no college
# signal; the 447 other catalog colleges now map to the fields their majors
# cover. Two UIUC stems stop reaching other fields' departments ("civil" inside
# "civilizations", "comparative" in comparative literature). The stems are a
# table, not a hashed knob, so only the base can retire the old lists.
# 19: a deadline the source stated closes the listing two UTC days after it
# passes. `target_truth` returns listing_closed, and hard_exclusion reads the
# truth first, so the record leaves the ranked universe instead of staying with
# the x0.7 haircut. Like 7 and 8, this is a truth change the fingerprint cannot
# see.
# 20: match reasons stop presenting a campus program spec's majors and class
# years as the program's terms, and a configured or keyword-scanned SRO pay
# value no longer earns the "Paid opportunity" / "Includes stipend" sentence.
# No score moves, but cached explanations would keep the old sentences, and the
# fingerprint hashes knobs, not sentences.
# 21: those majors and class years, where the page text says nothing of them,
# are a concern again, said as our listing's ("Our listing suggests Biology
# majors — not confirmed on the program page") instead of left out, and come
# after the other concerns score_eligibility gives. A graduate student is no longer told
# "For undergraduates" by a year list that names no year (a faculty row's
# ["unknown"]). Sentences and their order only, like 20.
# 22: a major list that welcomes every major (["all"], "All majors", "any
# department", alone or beside majors it names) is a full major fit for every
# student, as a direct match is, and says "Open to all majors" (as our
# listing's where the page text does not say so). It scored as a mismatch: 15
# for a History student, below the 30 a list naming no major gets. A formula
# change no hashed knob sees.
# 23: "Open to international students" and "Requires US citizenship or
# permanent residency" are said as our listing's (a program spec's configured
# answer) or our reading of the page (a scan) when the wire flags the value
# inferred, as the badges already do. Sentences only, like 20 and 21.
# 24: a course the student marked planned no longer counts as taken in the
# readiness coursework score or the search-focus coursework lift (checklist
# M13), and the interest-similarity reason with no lab keywords says "Your
# research interests align" instead of calling the interest text the
# student's "research background". A formula and a sentence no knob sees.
# 25: a Simplify internship our collector labels "Does Not Offer Sponsorship"
# (an international "no" with no citizenship rule) says "Employer does not
# offer visa sponsorship", as the collector states that label, instead of
# "Requires US citizenship or permanent residency" (checklist M110). A
# sentence only, like 23.
# 26: a skill list with no inference stamp is ours outside hand-curated rows,
# as the detail facts and the wire's skills_attribution already say (checklist
# M22). An NSF REU or campus program list is no longer graded as a requirement:
# no "Missing skills", no "n/m required", no score below unknown requirements,
# and an unstamped preferred list is "Skills mentioned in the description". A
# formula and sentences no hashed knob sees.
# 27: a Simplify internship whose one restriction is its label "Does Not Offer
# Sponsorship" is listed for an international student instead of excluded, with
# a gap line quoting the label and intl score INTL_NO_SPONSORSHIP_INTERNSHIP_SCORE
# instead of 0 (checklist M121). A filter and a sentence no hashed knob sees.
# 28: a faculty row's keywords that are only its department's field are ours
# (checklist M154), so no reason calls them the professor's work. Sentences no
# hashed knob sees; the similarity text still counts the keywords the faculty
# description stopped saying (`faculty_summary_inferred_keywords`).
# 29: when a row's keywords are ours (the detail page's rule,
# `keywords_are_source_topics`), "Matches your interests" says it matched them
# against topics we inferred, and when they carry an inference stamp the
# similarity line no longer gives the row a "focus area" (checklist M155).
# Sentences no hashed knob sees.
# 30: a "Matches your interests" line, plain or ending "based on topics we
# inferred", names at most eight of the chips it matched (`_LINE_TERMS`), the
# first in alphabetical order; the score still counts every match (checklist
# M172). Sentences no hashed knob sees.
# 31: a chip of more than 300 characters (`_TERM_MAX`) is a passage: it counts
# toward the score as before, but no "Matches your interests" line names it
# (checklist M172). Sentences no hashed knob sees.
# 32: when a row's keywords are ours by the rule of 29 and unstamped (a
# listing's tags), no line names them as the row's work or focus: the
# similarity line and the research-summary headline that would list them are
# not written (checklist M171). Sentences no hashed knob sees.
# 33: a pi_name the detail page removes (an inference stamp, or a page scan on
# a campus program row) names no one in a line: the lab label falls back to the
# lab or department, and the headline neither names it nor is gated on it
# (checklist M171). Sentences no hashed knob sees.
# 34: the TF-IDF vocabulary keeps at most its 5,000 most frequent terms, and
# terms tied at that cutoff are kept or left out together: when they do not all
# fit, none of them is kept (checklist M162). sklearn's max_features cut the
# tie with an unstable sort, so one unrelated word added to one record could
# swap tied terms in and out: 191 of 200 simulated one-word edits did on the
# 2026-11-02 corpus. A selection rule no hashed knob sees.
# 35: a faculty row whose description names no research areas of its own (no
# research text, no keywords that are the source's topics) gets no "focus
# area" line: its description is our template, so the similarity compared
# that, not anything the professor wrote (checklist M169). A sentence no
# hashed knob sees.
# 36: a keyword a collector writes on every row it emits (a campus row's
# source type, "undergraduate research" on a page the crawl discovered, the
# UIUC Siebel, OUR-program, URAP, DRP and URSA lists;
# `collector_constant_keywords`) is no interest match: no chip matches it, so
# it adds no interest score, no "Matches your interests" line and no field
# relevance (checklist M174). A match rule no hashed knob sees.
# 37: an OUR feed row's unstamped keywords are the feed's own category labels
# (`keywords_are_source_labels`), not topics we inferred: a chip they match
# gets the plain "Matches your interests" line, and no line names them as the
# row's work or rests a focus area on them (checklist M174). Sentences no
# hashed knob sees.
# 38: a listing whose keywords are ours (every collector but the SRO) gets no
# research headline at all, neither "This lab focuses on …" nor the research
# summary, whatever tags it has left (checklist M183). A sentence no hashed
# knob sees.
# 39: a chip of six words or more matches a keyword found inside it only when
# the keyword has two words or more, so "i want to study how neural circuits
# encode memory" no longer matches a row through "memory" (checklist M174). A
# match rule no hashed knob sees.
# 40: match reasons and explanation prompts use the detail page's PI rule
# for unstamped internship and campus records too (M203).
# 41: similarity reasons name whole interest terms and require a phrase in a long sentence.
# M17 adds confirmed, target-specific work to the readiness component.
# 43: a one-word keyword is named as the student's interest only when it is a
# whole item of their interest list; "circuits" out of "neural circuits" is
# not. A sentence no hashed knob sees.
# 44: a whole item is still one with a list number, bracket, conjunction or
# closing punctuation on it, and two one-word interests joined by "and", "&"
# or "/" are each named. The same kind of sentence.
# 45: a Simplify internship whose row stores no class years has its year layer
# scored against sophomore to senior again, our assumption for an internship
# posting, as it was while the collector wrote that list on every row.
# 46: a graduate student reads "Accepts masters students" (or phd) only where
# the class-year list names their own level or graduate students generally,
# not on every graduate-level list. The score is the same; a sentence no
# hashed knob sees.
# 47: the topic-alignment check joins robot/robotics, genome/genomics,
# battery/batteries and electrochemistry/electrochemical, and reads "AI" and
# "artificial intelligence" as one term, so rows lose the mismatch penalty. A
# summer program with no confirmed deadline (none, or only an estimate) is a
# Good Match at best, and the next dated program takes its High Priority
# place. The results search folds accents and finds a term's words in any
# order in a title. Rules no hashed knob sees.
# 48: a list takes three research rows, then one of each other type, inside
# every label, and a High Priority place asks that the row be about the
# student's topic; a professor qualifies for one from the Good floor. A summer
# program about the topic is labelled by the flat floors alone, and one about
# something else is a Reach row at most. A professor in two departments takes
# one place. Initialisms in the interests box are read as words, and a text with
# no word to compare a page with counts as blank. With a blank box the student's
# own department leads; the department of the major's name counts too where that
# name was typed, and where fewer than 15 research rows are about what was typed
# the professors of the major follow them. A joint major the table does not have
# counts as each field it joins. An NSF award's start date is not read as a
# program that has begun.
# 49: a major's name cut short ("econ") is read as the name, and a chosen plural
# ("languages", "cells") meets its singular again.
# 50: a small model's two jobs (backend/lib/match_ai.py) replace the LLM
# rerank. Topic phrases for what the student typed join the interests a list is
# ranked by, outside the student's own major only where a page has a phrase
# whole, and the professors the model places lead it at the rules' own scores.
# Nothing blends a model score into a rule score any more. By the rules alone, a
# professor with one area that holds all of something the student typed comes
# before one with a part of it.
# 51: equal scores go by how close a professor's text is to the student's words.
# A deadline that is only an estimate counts as passed from four weeks after it
# to half a year after it. The line on publications says what the page mentions.
# A department is the student's own under another of its names (accountancy for
# accounting) and as one of the fields a joint name joins.
# 52: a topic the small model added is read more narrowly outside the student's
# own major: a word that two of them have counts alone only where few pages have
# it, one that says no more than the typed word is looked for as written, and a
# professor whose page names none of them is compared with the typed text alone.
# A program is compared with the typed text too. A department named after someone
# is known by its field, and one that has the whole major goes before one that
# shares a part of it. "Literary" meets "literature", "wars" and "warfare" meet
# "war". A professor of another department who has only a word of what was typed
# waits behind the student's own, before the rest of its group.
# 53: in a list over every school, a professor elsewhere who is not of the
# student's major and has no word of theirs on the page is the last of the Reach
# rows, unscored until one is shown.
_MATCHER_VERSION_BASE = "53"


def _matcher_fingerprint() -> str:
    knobs = {
        "weights": (WEIGHTS_DEFAULT.eligibility, WEIGHTS_DEFAULT.readiness, WEIGHTS_DEFAULT.upside),
        "buckets": BUCKET_THRESHOLDS,
        "hp_target": HIGH_PRIORITY_TARGET_COUNT,
        "turns": RESEARCH_ROWS_PER_OTHER,
        "program_topic": (PROGRAM_TOPIC_SIM, PROGRAM_MAJOR_SIM),
        "own_major_text": OWN_MAJOR_TEXT_SIM,
        "intl_unknown": (INTL_UNKNOWN_SCORE, INTL_UNKNOWN_INTERNSHIP_SCORE),
        "intl_no_sponsorship": INTL_NO_SPONSORSHIP_INTERNSHIP_SCORE,
        "coursework": (COURSEWORK_UNKNOWN, COURSEWORK_PER_COURSE, COURSEWORK_MAX_FROM_COUNT,
                       COURSEWORK_RELEVANCE_BONUS),
        "bonuses": (INTEREST_BONUS_CAP, EMPTY_INTEREST_MAJOR_BONUS, OWN_MAJOR_BONUS, INTEREST_BONUS_PER_HIT,
                    COLLEGE_AFFINITY_MAX, HOME_SCHOOL_AFFINITY_MAX, RESPONSIVENESS_BONUS,
                    COURSEWORK_FOCUS_BONUS),
        "penalties": (DEADLINE_PASSED_PENALTY, GRAD_LEVEL_PENALTY,
                      TOPIC_UNKNOWN_PENALTY, TOPIC_MISMATCH_PENALTY),
        "explore": (EXPLORE_MAJOR_MISMATCH_FLOOR, EXPLORE_READINESS_DROP),
        "stretch": (STRETCH_SIGMOID_K, STRETCH_MIDPOINT, STRETCH_BLEND),
        "seasonal": (SEASONAL_BOOST_ENABLED, SEASONAL_BOOST_FACTOR, sorted(SEASONAL_BOOST_MONTHS)),
        "sim_scale": SIMILARITY_SCALE_TFIDF,
        "tfidf_max_features": TFIDF_MAX_FEATURES,
        "implicit_major": (IMPLICIT_MAJOR_KEYWORD_CEILING, IMPLICIT_MAJOR_PER_HIT),
        "elig_major_w": ELIG_MAJOR_WEIGHT,
    }
    payload = json.dumps(knobs, sort_keys=True, default=str).encode()
    return hashlib.sha256(payload).hexdigest()[:8]


MATCHER_VERSION = f"{_MATCHER_VERSION_BASE}.{_matcher_fingerprint()}"
