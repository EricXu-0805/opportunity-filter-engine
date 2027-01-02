# Matching Logic

> **Contract note (2026-09-05):** the authoritative implementation is
> `src/matcher/ranker.py` + the canonical pipeline in
> `backend/routes/matches.py` (`_get_or_compute_snapshot`). This document records
> the default configuration; tunable values live in `src/matcher/config.py`.
> A match score is a review-priority signal, not an admission/reply probability
> or a certification that every eligibility requirement has been checked.

## Overview

The matching engine combines eligibility/field signals, preparation, and
opportunity attributes. These layers overlap in meaning; they are not three
independently verified qualifications.

```
raw   = 0.45 × eligibility + 0.35 × readiness + 0.20 × upside   (+ small additive bonuses)
final = stretch(raw)  × post-stretch multipliers (topic mismatch, passed deadline,
                        grad-level reach, seasonal boost)
```

Weights blend with the user's `search_weight` slider and `exploring` flag
(`_compute_weights`). The E/R/U weights at slider 0, 50, and 100 are respectively
(.40, .25, .35), (.45, .35, .20), and (.40, .45, .15): neither endpoint is pure
interest or pure experience. After additive bonuses, raw is capped at 100 and
stretched as `0.55*x + 45/(1+exp(-0.07*(x-55)))`. Multipliers follow; final scores
are rounded to one decimal, and buckets use that rounded score.

Only the rules score. A small model can add topic words to what the student typed,
which the rules then score in the student's own major like typed ones and elsewhere
more strictly, and put the first professors in order, which changes no score ("The
small model", below).

## Score 1: Eligibility (weight: 0.45)

**Question:** Can this student reasonably apply?

| Factor | Weight | Logic |
|--------|--------|-------|
| Year match | 28.5% | Known fit 100, adjacent undergraduate year 50, mismatch 0, unknown 40; inferred year lists are unknown |
| Major/field match | 24% | Exact 100, related 70, absent 30; a list that welcomes every major (`all`, `All majors`, `any department`, alone or beside named majors) 100 for every student, unless it is a faculty department label or a list we derived; faculty department labels only earn positive fit, not a mismatch penalty |
| International eligibility | 19% | Known friendly 100, restricted 0, unknown 60 (72 for internships); non-international profile defaults to 100 |
| Skill overlap | 14.25% | Required-skill weighted coverage: expert 1, experienced .75, beginner .5; no overlap 10, usually no requirements 35 |
| Opportunity type | 14.25% | Exact 100; research/summer 70, summer/internship 60, research/internship 50; unrelated 30, no preference 60 |

Selected opportunity types are an unordered set. Aliases and duplicates do not
change the score: when no exact type matches, use the strongest applicable
affinity, regardless of the order the student selected the types.

**Hard filters:** target truth excludes closed/reference/inactive/unreviewed
records and faculty explicitly not accepting undergraduates. School scope
excludes other-school campus-only listings and non-summer cross-school records
when cross-school matching is off. Explicit citizenship restrictions exclude an
international student when their exclusion preference is on. A nonpreferred
opportunity type is excluded only when its major list also has no direct
or related match. Year mismatch and a past date alone are soft penalties, not
hard exclusions. GPA is not evaluated; it is surfaced as unknown.

## Score 2: Readiness (weight: 0.35)

**Question:** Is this student ready to apply right now?

| Factor | Weight | Logic |
|--------|--------|-------|
| Resume available | 25% | Ready 100; absent and required 30, otherwise 60 |
| Relevant coursework | 20% | No courses 30; otherwise count score max(30,12×unique courses), capped at 70, plus up to 30 for relevant course signals. A course marked planned does not count; completed, in-progress and unmarked courses (every legacy `coursework` string with a letter or digit) do |
| Prior experience | 20% | strong=100, some=70, beginner=40, none=20. One confirmed work reference can add 20 points to this component, capped at 100. |
| Cold email capability | 15% | 100 if yes, 40 if no (limits outreach options) |
| Application effort | 20% | Low 90, medium/unknown 60, high 30; faculty application requirements are neutralized |

The results view and its explanation use the same confirmed work reference. An independently confirmed entry or owner-reviewed GitHub contribution qualifies when it describes a completed action using a method named in the posting's stated required skills or the source's research topics. The first matching entry supplies its ID and revision. The browser shows the full current entry and its GitHub source when available. Removing or withdrawing it recomputes the scores. Matching currently covers a bounded vocabulary of named tools and laboratory methods. Skills, eligibility, and the student's self-reported experience level keep their original values.

Current browser inputs set resume readiness from the presence of resume text and
set cold-email capability to true. These are not a full-resume quality assessment
or evidence of a student's willingness to contact someone. Skill provenance and
confirmation reach the API but do not yet change numerical skill coverage.

**Key insight:** Readiness is NOT a disqualifier — a low readiness score means "this student would benefit from preparation tips alongside the recommendation."

## Score 3: Upside (weight: 0.20)

**Question:** Is this opportunity worth prioritizing?

| Record | Pay | First experience | Campus | Institution | Mentoring | Pathway | Interest keywords |
|---|---:|---:|---:|---:|---:|---:|---:|
| Faculty contact | 10% | 10% | 10% | 10% | 0% | 0% | 60% |
| Other, with required skills | 15% | 15% | 10% | 10% | 15% | 15% | 20% |
| Other, without required skills | 10% | 10% | 10% | 10% | 15% | 10% | 35% |

Pay yes/stipend/unknown/no scores 100/80/40/25. Explicit first-experience welcome
scores 100, otherwise 40. Campus is 80, at the student's own school 90, otherwise
50. Institution is normally 60, registered school 90, recognized organization
95. Mentoring/pathway use bounded source-text signals. Faculty safety projection
holds pay/first-experience/campus at 40/40/50; directory metadata is not an offer.

Interest keywords start at 25, rise to 75/100 for one/two matched desired fields,
and may be raised by corpus-fitted TF-IDF to `min(100,15+400*cosine)`. Implicit
major keywords provide a capped steer when no explicit interest is given, on a
row that names a topic of its own and not only its field. Interest text does not
establish research experience.

**How the interests box is read** (`_ProfileInterests`). Initialisms are read as
words too (`_INTEREST_INITIALISMS`: ML, NLP, HCI, ...; "AR" only in a text that
says "VR" or "XR" too), since most pages write the words. CV, CS, RL, DL, HPC and
XR mean something else in other fields, so they are read that way only for a
student in a computing, mathematics or machine-building field, or beside another
computing word (`_means_computing`). "Math" is read as "mathematics". The reasons
still name what was typed. A chosen field also meets its own singular or plural
("lasers" and "laser physics"), unless it stands for another subject there
("language" and "programming languages", `_TWO_SUBJECTS`).

A text with no word to compare a page with counts as blank: "not sure yet",
"N/A", "C++", "something in science", a script nothing here can read. The major's
own name is a topic like any other, since a school can file the field under
another name (artificial intelligence at Carnegie Mellon) and half of a joint
major says which half. Where the text is the whole name, or short for it ("econ",
"chem eng"; `only_major`), the department of that name counts beside it: most of
its pages list narrower areas than "physics". One broad word ("systems",
"theory") is looked for as typed in keywords and areas, and read beside the
major's topics for summer programs.

**A blank box** leaves the major. A row that wants the student's major, or a
professor whose field is in the same group of `MAJOR_GROUPS`, gets
`EMPTY_INTEREST_MAJOR_BONUS` (6). One that names that major and not only its group
(finance and economics are one group) gets `OWN_MAJOR_BONUS` (2.5) more, and the
department that carries the major's name gets it twice. Names are compared without
"Department of", whoever it is named after ("Elmore Family School of"), a closing
"Program", "Department" or brackets, "&", commas, slashes and dashes (`_major_name`),
and a department without the school written before it ("School of Medicine —
Neurology", `_department_name`). Half of `OWN_MAJOR_BONUS` goes to a part of the name:
the student's major and the department's own name also name each field they join, where
that field is all of the other's name (`_joined_names`): "Dance" and "Department of
Theatre and Dance", "Business: Marketing" and "Department of Marketing". The majors a
source lists for a professor are compared whole. The closing noun of a joint name is no
field by itself (`_SHARED_NOUNS`): "Natural Resource Ecology and Management" is not
management. The own
department also counts as part of the student's college when the college's word
list leaves it out (`_college_affinity`).

**A joint major outside `MAJOR_GROUPS`** counts as each field it joins, whatever
the box says: "Electrical Engineering and Computer Sciences", "Statistics and
Machine Learning", "Business: Finance, Investment, and Banking" (`_major_fields`).
One inside it counts as the group it is filed under: "Computer Science +
Economics" as computer science.

## Recommendation Buckets

Buckets are assigned by **one** algorithm — `_assign_buckets` in
`src/matcher/ranker.py`. Each opportunity type (the normalised
`opportunity_type` the type filter reads) is banded on its own results, so `n`
and `s` below are that type's count and scores. A row's visibility and label
therefore never depend on which other types the student selected: a selection
of several types serves exactly the union of its single-type lists, each row
labelled as its own type labels it, except for the shared shortlist below.

- **≥ 10 results of a type (the normal case):** percentile banding with a strict
  top-N cap. With zero-based descending score array `s` and positive N, the
  type's high cutoff is `max(70,s[min(N-1,n-1)])`; p70 is `s[floor(.3*n)]` and
  p40 is `s[floor(.6*n)]`. Good cutoff is `min(high,max(62,p70))`, reach is
  `min(good,max(42,p40))`; everything below is `low_fit`.
  This keeps cutoffs ordered even when a small universe puts its percentiles
  above the Nth score. Bands may have equal cutoffs or no members.
  A score of 75 can therefore legitimately land in `good_match` when the
  type's distribution is strong — the flat table alone is NOT the contract.
- **< 10 results of a type:** flat floors from `BUCKET_THRESHOLDS` — 70.0 /
  62.0 / 42.0 (env-overridable `OFE_BUCKET_HIGH/GOOD/REACH`; an override
  changes `MATCHER_VERSION`, see below).
- **A summer program about the student's topic** is labelled by the flat floors
  alone. The percentile cutoffs keep the many programs that fit everyone's terms
  from filling a label; they also hid a chemistry REU from a chemistry student.
  One about something else is a `reach` row at most, and so is a project posting
  or an office's page.
- **High Priority is one shortlist for the whole selection** (owner's decision,
  2027-01-01). A type nominates the rows that clear its good cutoff and may be
  shortlisted; outside research they must score at least 70 too. A professor's
  page states no terms, so one who works on exactly what the student typed can
  score in the 60s, where a program open to their year and major scores in the
  70s. A row may not be shortlisted when
  - it is not about the student's topic (`on_topic`). A professor is on topic when
    their keywords align with the text (see "Topic alignment") and a keyword, a
    listed area or the department's name meets the text or a chosen field. From 70
    up one word in common is enough; below it both words of one thing the student
    listed are needed, or its only word ("forest biology" does not meet
    "reproductive biology"). A keyword that holds a chosen field, or that one
    holds ("robotics" in "soft robotics"), is enough at any score. A summer
    program is on topic when its TF-IDF similarity to the text, without the words
    every program's page prints ("students", "college", "experience"), is at
    least `PROGRAM_TOPIC_SIM` (.10). A project posting or an office's page, a
    research row without a professor, can meet the text either way.
    With a blank box, a research row must be of the major's group or list one of
    its topics, and a program must reach `PROGRAM_MAJOR_SIM` (.05) against those
    topics. Where nothing is known about the major but its name, a program that
    does not print it has to be open to every major. An explorer is not asked, nor
    is an internship; or
  - it is a summer program whose source states no deadline (see "Unknown
    semantics" below).

  `high_priority` is the first `HIGH_PRIORITY_TARGET_COUNT` (20) nominees when the
  types take turns: three research rows, then one row of each other type
  (`RESEARCH_ROWS_PER_OTHER`, `_take_turns`; see "Ordering & pagination"). Every
  other nominee is a `good_match`.
- **The student's own department follows when too few rows are about what they
  typed** (`_list_own_major`): fewer than 15 research rows, three in four of the
  first 20, labelled `high_priority` or `good_match` and about it, or naming topics
  whose text is close to it (`OWN_MAJOR_TEXT_SIM`). The professors of the major are
  then `good_match` at any score, and the view does not leave them out: the department
  of the major's name first, then who names the major, then its group, each with the
  pages that name a topic first. Between the major's own departments and its group come
  the professors elsewhere who scored a `good_match` on a word in common: chemists with
  "chemical biology" for a biology student who typed "marine biology". A department with
  a joint name stands among those, by score, and so does a professor of the group with a
  word in common. Last are the professors elsewhere whose department's name alone has
  the word. Not for an explorer, for one who typed nothing, or for one who does not seek
  research.

  Why the own department goes first: read by a small model for what was typed, 12 of
  100 of its professors in such lists were on the topic and 13 in another field
  altogether (1,712 professors, 148 lists). Of the 577 elsewhere with a word in common
  it was 11 and 62, and nothing we could measure told the 11 from the 62.

  In 331 of the 4,920 pairs of school and major with a professor of the major, none of
  them is in a department of the major's own name or lists the major (biology at Michigan
  State, whose department is "Integrative Biology"), so who has a word in common comes
  first there. Judged by the words on their pages, 3.9 of the first 20 were on the topic
  in the lists this changes, against 3.3, for an interest inside the major, and 5.9
  against 4.5 for one outside it.
- `OFE_RESEARCH_ROWS_PER_OTHER=0` switches off the turns, the topic question and
  the last rule: one score order, and 70 for a High Priority place of any type.

`low_fit` results are counted but never returned by `/matches`. (A row scored only when
it is shown, see below, is a `reach` row at any score.)

**A list over every school** (`include_cross_school`) meets about 130,000 professors of
other schools, and scoring them all kept the one ranking worker for about 20 s on the
server. `rank_visible_universe` scores those of the student's major or a related one and
those with a word of the student's on their page (`_nothing_in_common`). The others, 61
to 99 of 100, are `reach` rows marked `unscored`: last in the list, counted as the
lowest scores of their type, and left out by `professors: "on_topic"`. In 16 lists put
beside the full ranking, `high_priority` was the same, and `good_match` kept its order
and lost 34 rows to these, the first at place 7,283. In 40 lists 1,329 of 3.9 million
had been a `good_match`, none on the topic. `reach` takes a share of the rows, so with
these at its foot it takes in more of the scored ones: up to 9,699 that had been
`low_fit`, the best at 54 points. Whatever shows one, a page or an explanation, scores it
first (`score_unscored`) and gives the numbers a full ranking would. A lowest score
chosen on the results page (`min_score`) leaves them out; whom a search finds is scored
first and held to it (`_score_found`). Everyone is scored for an explorer, for a student
who named neither a topic nor a major, and where `min_match_threshold` is above the 25
every profile comes with.

For 100 equal scores of 75 that may all be shortlisted, exactly 20 are high and 80 are good. Reordering the
source corpus cannot change those 20 ids. Semantic reranking reapplies
the same per-type bands and cap after updating scores; the histogram-based
public path keeps one histogram per type and orders its retained rows the same
way before choosing the boundary.

Lists and view pagination share a canonical snapshot. The internal explain and
compare implementations read its buckets too; their release gates still control
whether those user-facing features are available.

## Canonical result contract

One canonical conclusion per (profile, opportunity, corpus generation,
matcher version, llm flag). Enforced by the snapshot pipeline in
`backend/routes/matches.py`:

- `POST /matches` and `/matches/view` normally use `rank_visible_universe`, whose
  histogram represents all hard/minimum-filter survivors, including low-fit
  scores. Its retained rows use the same bucket policy as `rank_all`. With
  `llm=true` and `match_ai_refine` open, a small model takes part (see "The small
  model"). Pages and view counts describe the snapshot that came out.
- `POST /matches/{id}/explain` reads the SAME snapshot entry — identical
  `final_score`, `bucket`, `reasons_*`, `unknowns`. An opportunity the list
  excluded returns `in_results: false` + a reason-coded `excluded_reason`
  (from the shared `hard_exclusion` filter) and an informational standalone
  score, with the exclusion stated as the first gap reason.
- Result fields: `opportunity_id, eligibility/readiness/upside/final_score,
  bucket, reasons_fit, reasons_gap, next_steps, unknowns`; the
  response carries `matcher_version` and the count invariant
  `total == high_priority + good_match + reach` (the pageable universe).
- `reasons_fit_keys` / `reasons_gap_keys` (M107, /matches, /matches/view and
  explain): one `{key, params}` per reason line, index-aligned, null where no
  template wrote the line or the line is longer than 2,000 characters (a long
  profile entry echoed whole). They are matched
  from the served English lines (`src/matcher/reason_keys.py`), which stay the
  reasons; the zh interface renders from them (`frontend/src/lib/match-reasons.ts`)
  and shows the English line for a null, unknown or misaligned key.

**Matcher versioning:** `src/matcher/config.py::MATCHER_VERSION` =
hand-bumped base + a fingerprint hash over every tunable (weights, bucket
thresholds, penalties …), so env-knob drift changes
the served version automatically. It participates in the server snapshot key,
the explain-prose cache key, and the frontend's localStorage/sessionStorage
match caches — two matcher generations can never render together.

## Unknown semantics (canonical policy)

Missing/unknown data is scored with a documented NEUTRAL value — never
silently converted to eligible or ineligible — and traced in `unknowns`:

| Input unknown/missing | Policy |
|---|---|
| student `year` | neutral 40 (year layer) + "add your class year" gap |
| opportunity `preferred_year` empty/`unknown` | neutral 40, no fabricated targeting gap |
| opportunity `majors` empty (open posting) | 30, and NO "Prefers …" gap |
| `international_friendly` unknown (F-1 student) | verify-don't-rule-out: 60 (72 for internships) + verify reason; never a hard exclusion unless `citizenship_required` is explicit |
| `paid` null / missing / unrecognized | all collapse to `unknown` → 40; UI renders "Not disclosed", never "Unpaid" |
| research topic unknown | multiplier 1.0; heuristic absence of meaningful keyword overlap can apply .8 when sufficient explicit interests exist (see Topic alignment) |
| `start_date` of an `nsf_reu` row | the day the award began, which pays for several summers: never read as a program that has started |
| `deadline` missing, invalid, estimated, or inference-stamped | no expiry/urgency conclusion, no seasonal boost, and no deadline penalty until an estimate is four weeks old (below); traced as `opportunity.deadline` unknown. A summer program in this state is never `high_priority`: it is a `good_match` at best, its score unchanged, and its card says the date is to be checked, or that admission is rolling when its deadline note says so |
| `min_gpa` present on the record | NOT evaluated (the product doesn't collect student GPA) — surfaced as `profile.gpa` in `unknowns` |

`eligibility: null`, `metadata: null`, `application: null`, and null list
fields are treated as absent, never as crashes.

An estimated/inferred date can remain source context, but its next step says to
verify the deadline rather than to apply by that date. From four weeks to half a
year after an estimated date (`_ESTIMATE_GONE_BY`) the row takes the same .7
penalty as a stated date that has passed, and its card says that the estimated
deadline has passed. A valid, non-inferred past
listing deadline still receives the existing .7 penalty and verification gap;
an explicit closed status still excludes the record. Future stated dates retain
the existing near-deadline reason and seasonal lift. Metadata `expires_at` is not
currently an automatic expiry gate; this patch does not introduce a new TTL policy.

## Topic alignment

`/matches/view` with `professors: "on_topic"` leaves out the professors who carry
the gap below, unless a topic word of their keywords or of the area list on their
page (`metadata.research_areas_raw`), or a pair of words that names a field only
together ("information theory"), meets the student's text or chosen fields. That
second look is loose and never scored: a professor ranked too low is still
listed, one left out is not seen. `view_counts.off_topic_professors` says how many
the tab on screen would show without the option. A typed search or a star names a
professor, so neither is narrowed. The default lists everyone.

`_topic_alignment_penalty` multiplies a research row's stretched score by
`TOPIC_MISMATCH_PENALTY` (.8) and adds the gap "Research area looks different
from your stated interests". It applies only when the student's free text has
at least two interest words and the profile is not exploring.

1. A row with no specific keyword (none, or only a department field such as
   "computer science") is the unknown case: `TOPIC_UNKNOWN_PENALTY` (1.0).
2. A keyword aligns when it equals an interest word, or its skill-synonym form
   does ("nlp" and "natural language processing"), or it appears in the text,
   or it shares one meaningful word with it. A word is compared by its stem:
   plurals in -s are folded, and so are robot/robotic/robotics, genome/
   genomic/genomics, adolescent/adolescence and electrochemistry/
   electrochemical (any compound; "chemical" alone stays apart). Of the plurals
   in -ies only
   batteries, galaxies, injuries and documentaries are (`_IES_TOPICS`):
   "families" and "communities" are everyday words, and "securities" is not
   "security". "AI", "A.I." and "artificial intelligence" are one term; a
   student who writes "AI" does not meet "artificial" or "intelligence"
   alone. A broad word (`_LOW_SIGNAL_ALIGN_TOKENS`: data, science, systems,
   ...) is never the shared word; a keyword that is itself one still aligns
   when the student wrote that word.
3. Otherwise the row is a mismatch.

Not read for alignment: the quick-pick interest fields (`desired_fields`),
the row's department, and the areas its page lists
(`metadata.research_areas_raw`). That field also holds sentences, school names
and contact lines, and three ways of reading only the areas in it each let
unrelated rows through.

## The small model

The rules compare words. Asked for with `llm=true` while `match_ai_refine` is
open, a small model (`backend/lib/match_ai.py`) does two things around one rule
ranking (`_compute_refined_snapshot`):

1. `interest_topics`: the topic phrases professors use for what the student typed,
   in English whatever language it was in. "Teaching machines to see" gains
   "computer vision". The ranker reads them beside the typed text (`added_topics`), so
   scores move and rows about something else leave the list. On a row of the student's
   own major each of their words counts like a typed one. Two medical schools file every
   department under the same ten majors; there the own major is the one the department's
   name has. On any other row (`_keep_added_topics_whole`):
   - a phrase counts where one area of the page has all its words. One that says no more
     than a word the student typed is looked for as written: "sustainable design" is not
     every page with "sustainable";
   - a word alone counts if the student typed it, or if two of the phrases have it and few
     pages do (`_says_little_alone`): "migration" does, and "cell" of "place cells" and
     "grid cells" does not. The name of a field does however many pages have it, and a few
     words that name no topic do not however few have them (`_NO_TOPIC_ALONE`): "user" of
     "user studies" and "user research";
   - a professor whose page names none of the phrases is compared with the typed text
     alone.

   Read word by word, "spatial memory" brought an architect of spatial design to a student
   of the hippocampus. A program is compared with the longer text, and with the typed
   one too when that names at most four topic words; the closer counts. Twenty phrases
   beside "soft robotics" had made a robotics program look like one about something
   else. Where the rules cannot read the typed text the phrases count as typed. A reason
   that rests on one says "Matches topics AI added to your interests", or that those
   topics align with the professor's; the search reads the topics of such a line and not
   our words around them. The response names them all in `interest_topics`.
2. `order_professors`: of the first 60 research rows in the list that name a
   topic, an area or a paper, up to 20: first those whose own research is on what
   the student typed or a part of it, then those close enough that the student
   would also want to work there, each best first. Who shares only the broad field
   is left out. `with_model_order` puts the 20 in front of the research rows and
   gives them the High Priority places research takes, whatever label they had; a
   professor who held one and was not placed becomes a Good Match. Programs keep
   taking turns, at other places where High Priority became longer or shorter, and
   nobody's score changes.

The model reads the year, the major and the interests box, and of a professor the
department, keywords, areas and verified paper titles that the detail page shows. It
is not sent the name of either, a skill, a course or a résumé. An email address in the
three fields is taken out, and a box that spells one out is not sent at all; a phone
number, a link or a name typed into the box goes with the text. The model writes no
sentence that is shown.

A job the model does not do leaves the order as it was: switched off
(`OFE_MATCH_TOPICS=0`, `OFE_MATCH_ORDER=0`), no provider, slow, unreadable, over the
day's calls (`OFE_MATCH_AI_PER_DAY`, 1,500 for everyone together;
`OFE_MATCH_AI_PER_VISITOR_DAY`, 100 for one address), a box over 4,000 characters, or an
explorer. Neither runs where the box is empty or says no more than the major ("not sure
yet"); only a text in another script, which the rules cannot read, is sent to find out.
`ai_refined` says whether either job changed this list, not whether one was asked for,
and `model_placed` on a row that the second job put it there. An answer is kept until
the process restarts, so the same student meeting the same professors is one call. With
`OFE_RESEARCH_ROWS_PER_OTHER=0` a list is in score order and only the first job runs.
A request waits 45 s for this list and is then served the rules' own. These
rankings take one place in the ranking queue at a time, and wait for it when the queue is
full.

Measured on 158 made-up students at 67 schools (first 20 rows, judged by topic patterns
and corrected by hand): 11.4 fit and 1.9 are unrelated by the rules, 13.3 and 1.5 with
both jobs; 25 students have no High Priority row by the rules, 6 with both. 65 students
get more rows that fit and 25 fewer. Where the model names few professors, a word the
student typed still counts alone: "migration" in a text about birds also meets human
migration. Three ways of joining the two orders behind the named professors came out the
same on average. Of 12 students who include other schools, 15.7 rows fit by the rules,
16.3 in the model's order and 18.6 with both jobs (phrases read word by word).
Two larger models, not told which list was which, scored 12 of the 158, drawn at random
outside UIUC: 5.4 fit and 3.4 are unrelated by the rules, 6.0 and 2.6 with both jobs; 6
students were better off, 4 the same and 2 worse. In one of the two, "cognitive
behavioral therapy" brought every cognitive psychologist to a student of teenage
depression, and the clinical ones fell out of the 60 the second job reads.

## Results search

`POST /matches/view` filters the snapshot by `search_query`
(`_apply_match_view_rows`). The query is lower-cased, loses its diacritics
(`fold_search_text`, as does the text it is compared with) and then has its
spaces collapsed, so a query of combining marks and spaces folds to no term
and is read only as typed. It expands through `SEARCH_ALIASES` ("ml" also
matches "machine learning"). A row matches a term when:

- the whole term is in its title, organization, department, a keyword, the
  description (web addresses left out) or an undated fit reason. A term of
  three characters or fewer must be a whole word; a longer one may be part of
  a word; or
- every word of the term is a whole word of the title, in any order, split on
  spaces, commas and hyphens (`search_title_words`): "Adve, Sarita" finds
  "Sarita V Adve". A word typed twice has to be there twice: "Wei Wei" is not
  "Wei He", and "Tong Zhang" is not "Tongxiao Zhang". On a faculty row a
  leading "Prof.", "Professor" or "Dr." is dropped first; or
- the query has several different words and the row shows each of them somewhere in
  its title, organization, department, keywords or stated research areas
  (`_every_word_matcher`): "robotics stanford". The rest of the description is not
  read for this, and "and", "of" and the like are left aside. A word is read from its
  start, and as a whole word in a person's name and, once another word of the query
  is in the name, in their university's: "John Smith" is not every Smith at Johns
  Hopkins.

On a faculty row a word of the name that holds a term anywhere but at its start is
left out of everything that is searched (`without_inner_name_matches`): "RISS" is a
program and not everyone named Morrissey, and "morris" still finds Morrissey.

Folding alone would lose rows: a keyword stored with two spaces is found by
two spaces, and a short term can end at a combining mark ("go" in a "Gökçe"
stored as letters and marks). So the first rule is also applied to the query
as typed, and without the spaces around it, against the text in lower case
and not folded (`search_texts`), so folding loses no row.

The saved-search refresh (`src/saved_searches/filter.py`) uses the first rule
and the one on names, on the query without the spaces around it and without the folding. Its
stored baseline (`last_result_ids`) does not record which rule built it, so a
wider rule there would report every record the rule adds as a new match. The
page reads the query that way too, so a saved search reports a subset of what
its results page lists.

## Filters by type and citizenship

`opportunity_type` takes the record's own types and two that split "research":
`professor` (a faculty profile) and `research_posting` (a posted opening).
"research" reads both, as saved searches do.

An international student's ranking leaves out programs listed for U.S. citizens and
permanent residents only. The same job ranks those apart (`_rank_citizens_only`),
never as High Priority. `view_counts.citizens_only` says how many there are under the
other filters, and `intl: "no"` lists them: they take their turns among the student's
own rows, which keep their labels and scores. One with a star is listed under Starred
either way. Saved-search emails never count them.

## Ordering & pagination

- Canonical order: `(-final_score, -evidence_rank, -text_sim, -major_tie,
  not names_topic, opportunity_id)` — `canonical_sort_key` in the ranker. The unique id
  tie-break makes it a total order; the semantic rerank re-sorts with the same key.
  Evidence rank is 2 for bound email, 1 for a legacy email/nonempty application
  URL, and 0 for no actionable channel. This is not a live URL or mailbox check.
  `text_sim` is the similarity of a research row's text to the student's words
  that the upside score reads: a page with two topics in common and one with five
  can score the same. It is left out for a page that names no topic, whose own
  sentence is close to "research" or "computer science". `major_tie` puts the department of the student's major before
  those of its group, which score the same. `names_topic` puts a page that names a
  topic before one that names only its field. `OFE_RESEARCH_ROWS_PER_OTHER=0` leaves
  all three out.
- Served order (`served_order`): High Priority, Good Match, Reach; inside each,
  three research rows, then one row of each other type, until none is left. A
  type that runs out leaves its turns to the rest. Each type's rows are taken in
  canonical order, except that summer programs go closest to the student's
  topics first, professors the small model placed go first in its order,
  professors with one area that holds all of something the student typed go
  before those with a part of it ("signal processing" for "neural signal
  processing", `part_topic`), professors listed for the major come after both, and
  professors the on-topic view leaves out after all of them. Two kinds of rows
  take no turn and come last in their label: programs, postings and offices'
  pages about something else, and the second department's row of a professor
  listed already. Explore mode subsequently interleaves within buckets,
  preserving membership.
- `/matches` pages slice one snapshot → repeated/overlapping page requests
  within the snapshot TTL are duplicate-free and omission-free by
  construction.
- **Accepted: one 409 for a ranking in flight at server midnight.** The ranker
  reads the server's calendar (`date.today()`; UTC on Render, so 00:00 UTC is
  19:00 CDT / 18:00 CST) once per record, for deadline countdowns, passed
  deadlines, program start dates, the season and contact stamps. A ranking
  running across midnight reads both days, so its list can differ from the
  lists ranked before and after, and its result-set id then matches no other
  ranking. Its snapshot also records the earlier day (`_ranked_with`), so after
  midnight no worker serves it. The next page request with its cursor gets
  `409 MATCH_CURSOR_EXPIRED`, and the results page drops the cursor and reloads
  page 1 once (`frontend/src/app/results/use-results-data.ts`). The window is
  one ranking's duration, the recovery is automatic, and closing it would mean
  passing the day `_ranked_with` read into every calendar read in the ranker.
  A list whose rows change at midnight (a deadline passing) also refuses its
  older cursors then; that is the designed fail-closed behaviour, not this case.
- The corpus itself is deduplicated by id (first occurrence wins) and
  id-sorted at load (`backend/data_loader._canonicalize_corpus`), so
  `/opportunities` offset paging is deterministic across refreshes;
  `/opportunities/upcoming` sorts `(deadline, id)`; `/similar` sorts
  `(-similarity, id)`.
- Inactive records are excluded from every discovery surface (`/matches`,
  `/opportunities`, `/upcoming`, `/similar`, `/coverage`); direct id fetch and
  `/batch` still resolve them so saved links keep working.

## Explanation Generation

Every recommendation must include:

```markdown
## Undergraduate Research Assistant – Data Systems Lab
**Match Score: 83/100** 🟢 Best Match

### Why it fits
- Accepts undergraduate students including freshmen
- Python and data analysis align with your skills
- At your university; verify the actual employment and funding requirements

### Potential gaps
- No prior research experience on your profile
- Resume may need a research-focused version

### Recommended next steps
1. Apply within 3 days (deadline: April 15)
2. Prepare a one-page research resume highlighting projects
3. Send a brief cold email to Prof. Smith expressing interest

### Application effort: Medium
```

**V1 implementation:** Template-based string generation using rule outputs.

**V2 upgrade:** LLM-generated explanations using profile + opportunity as context.

## Matching Pipeline

```
Input: (student_profile, list[opportunity])
  │
  ├─ Step 1: Pre-filter
  │   Remove expired, citizenship-blocked, wrong type
  │
  ├─ Step 2: Eligibility scoring
  │   For each remaining opportunity
  │
  ├─ Step 3: Readiness scoring
  │   For each remaining opportunity
  │
  ├─ Step 4: Upside scoring
  │   For each remaining opportunity
  │
  ├─ Step 5: Combine scores
  │   final = 0.45*elig + 0.35*ready + 0.20*upside
  │
  ├─ Step 6: Bucket assignment (_assign_buckets, per-type percentiles + top-N cap)
  │   High Priority / Good Match / Reach / Low Fit
  │
  ├─ Step 7: Served order (served_order): the types take turns inside each label
  │
  └─ Step 8: Generate explanations
      Template-based (V1) or LLM-based (V2)

Output: ranked list with scores, buckets, and explanations
```

## Weight Tuning

V1 weights are starting values. After testing with 3-5 real profiles, adjust based on:

- Do "High Priority" results feel obviously right?
- Are "Reach" results aspirational but not delusional?
- Are international eligibility issues correctly surfaced?

Log all profile → result mappings to build a feedback dataset for future tuning.
