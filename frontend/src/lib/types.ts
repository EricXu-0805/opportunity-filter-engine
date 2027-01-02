import type { EmailTargetConditions } from './email-target-conditions';
import type { MatchReasonKey } from './match-reasons';
import type { ResearchContext } from './research-context';

// ── Filter values shared across surfaces ─────────────────────────────
/**
 * The deadline facet's accepted values.
 *
 * Declared once because it had three independent copies (results filters,
 * saved searches, filter presets) plus a fourth in Python
 * (src/saved_searches/filter.py, which the digest cron evaluates
 * server-side). Adding 'rolling' to one of them is how a saved search ends up
 * matching every record: that Python matcher falls through to `return True`
 * for a value it does not recognise.
 */
export type DeadlineFilterValue = '' | 'rolling' | '7' | '14' | '30' | 'passed';

// ── Skill Proficiency ────────────────────────────────────────────────
export type SkillLevel = 'beginner' | 'experienced' | 'expert';

/** Where a skill came from, when the student did not choose it themselves.
 *  Absent means they typed it. */
export type SkillSource = 'resume' | 'github' | 'shared';

export interface SkillWithLevel {
  name: string;
  level: SkillLevel;
  /** Set only on imports. Its absence is what makes `level` the student's own
   *  word, which is what lets an outward claim of experience rest on it. */
  source?: SkillSource;
  /** The student has since set this level themselves. */
  confirmed?: boolean;
  /** The resume line this skill was found on. Shown when asking the student to
   *  confirm, so a spurious match — "Relevant coursework: Introduction to
   *  Python" — is visible rather than silently becoming a claim. */
  evidence?: string;
  /** Independent repository evidence for a skill still attributed to the résumé. */
  github_receipt?: { account: string; evidence: string };
}

// ── Courses (checklist M13) ──────────────────────────────────────────
/** What may be said of a course. `unknown` is a course not marked, including
 *  every course stored before statuses existed: it may be named, never said
 *  to be taken. lib/course-status.ts holds the rules. */
export type CourseStatus = 'completed' | 'in_progress' | 'planned' | 'unknown';

/** Read from the résumé, or added on the form. */
export type CourseSource = 'resume' | 'manual';

/** A course as the profile stores it, with a status only once the student
 *  sets one. A résumé course without one is sent as not marked; the form may
 *  suggest a status from the current résumé text, which is never stored. Nor
 *  is the résumé line it was found on; the form finds that in the text. */
export interface StoredCourse {
  name: string;
  source: CourseSource;
  status?: CourseStatus;
}

/** A course as it is read and sent: always exactly one status. */
export interface CourseEntry {
  name: string;
  status: CourseStatus;
  source: CourseSource;
}

// ── Student-confirmed experience evidence ──────────────────────────
export type ExperienceSource =
  | { kind: 'manual' }
  | {
    kind: 'resume';
    /** SHA-256 of the full exact UTF-8 resume text, lowercase hexadecimal. */
    signature: string;
    quote: string;
    /** Unicode codepoint offsets, with end exclusive (not UTF-16 offsets). */
    start: number;
    end: number;
  };

export interface GitHubPullSource {
  kind: 'github';
  repository: string;
  head_repository: string | null;
  number: number;
  author: string;
  title: string;
}

export interface ExperienceEntry {
  id: string;
  revision: number;
  status: 'candidate' | 'confirmed' | 'rejected' | 'withdrawn';
  text: string;
  source: ExperienceSource | GitHubPullSource;
}

// ── Complete résumé master (source-preserving; independent of AI budgets) ──
export interface ResumeFact {
  id: string;
  revision: number;
  status: 'candidate' | 'confirmed' | 'rejected' | 'withdrawn';
  value: string; // exact full text; dates/authors remain strings, no inferred parsing
  source: ExperienceSource;
}
export interface ResumeExperienceRef { id: string; revision: number }
export interface ResumeRawRange { start: number; end: number }
export interface ResumeBasics {
  name?: ResumeFact;
  email?: ResumeFact;
  phone?: ResumeFact;
  location?: ResumeFact;
  links: Array<{ id: string; label: string; url: ResumeFact }>;
}
export interface ResumeEducationItem {
  id: string;
  school?: ResumeFact;
  degree?: ResumeFact;
  field?: ResumeFact;
  start?: ResumeFact;
  end?: ResumeFact;
  details: ResumeExperienceRef[];
}
export interface ResumeActivityItem {
  id: string;
  kind: 'employment' | 'research' | 'project' | 'volunteer' | 'other';
  title?: ResumeFact;
  organization?: ResumeFact;
  location?: ResumeFact;
  start?: ResumeFact;
  end?: ResumeFact;
  url?: ResumeFact;
  details: ResumeExperienceRef[];
}
/** Stable public identifiers the student explicitly associated with this work. */
export interface StudentAuthorship {
  scholar_id: string;
  author_id: string;
  work_id: string;
  orcid?: string;
  /** Existing confirmed citation matched by this DOI or work URL, preserving its original facts. */
  linked_by?: string;
}
export interface ResumePublicationItem {
  student_authorship?: StudentAuthorship;
  id: string;
  title?: ResumeFact;
  authors?: ResumeFact;
  venue?: ResumeFact;
  date?: ResumeFact;
  publication_status?: ResumeFact;
  url?: ResumeFact;
  doi?: ResumeFact;
  details: ResumeExperienceRef[];
}
export type ResumeMasterSectionKind = 'basics' | 'education' | 'activities' | 'publications' | 'skills' | 'other';
export interface ResumeMasterV1 {
  version: 1;
  id: string;
  revision: number;
  source_signature: string | null;
  basics: ResumeBasics;
  education: ResumeEducationItem[];
  activities: ResumeActivityItem[];
  publications: ResumePublicationItem[];
  skills: ResumeFact[]; // exact display text; never updates ProfileData.skills or its levels
  other_sections: Array<{ id: string; heading: string; items: ResumeFact[] }>;
  section_order: string[]; // exactly ['basics','education','activities','publications','skills', ...other section IDs], reorderable
  unmapped_ranges: ResumeRawRange[]; // sorted nonoverlapping; requires source_signature when nonempty
}

// ── Frontend Profile (form state) ────────────────────────────────────
export interface ProfileData {
  institution: string;
  /**
   * Lowercase school slug from lib/schools.ts ('uiuc', 'ucb', …).
   * Optional for backward compatibility with stored profiles that
   * predate the switcher — readers default to 'uiuc' when absent.
   */
  home_school?: string;
  college: string;
  major: string;
  /**
   * Additional majors and minors beyond the primary `major` — double majors,
   * interdisciplinary combinations, minors. Optional for backward compatibility
   * with stored profiles that predate the field; maps to the backend request's
   * `secondary_interests` (extra major + keyword matching signal).
   */
  additional_majors?: string[];
  grade: string;
  is_international: boolean;
  research_interests: string;
  skills: SkillWithLevel[];
  resume_text?: string;
  /** SHA-256 of the extracted text when at least one PDF page had no readable text. */
  resume_incomplete_digest?: string | null;
  /** Missing in older profiles: no student-confirmed experience evidence. */
  experience_entries?: ExperienceEntry[];
  /** Missing/null means the student has not created a complete master yet. */
  resume_master?: ResumeMasterV1 | null;
  /** Course names only, written with `courses` for clients older than it. A
   *  name `courses` lacks is a résumé course not marked; a résumé course the
   *  student has not marked counts only while this list names it, since an
   *  older client's résumé removal or re-import writes only this list. */
  coursework?: string[];
  /** Each course as the student set it; read through lib/course-status.ts
   *  (courseEntries, courseRows), never directly. */
  courses?: StoredCourse[];
  search_weight?: number;
  /** "I'm still exploring" — widens matching for undecided students. */
  exploring?: boolean;
  /**
   * Opt-in to other schools' opportunities (default off — home school
   * first). National records and summer programs always show.
   */
  include_cross_school?: boolean;
  linkedin_url?: string;
  github_url?: string;
  /** The student's own public Google Scholar profile URL (e.g.
   * https://scholar.google.com/citations?user=…). Optional; like linkedin_url
   * it does not inform matching — it's surfaced in the cold-email signature. */
  scholar_url?: string;
  seeking_types?: string[];
  name?: string;
  experience_level?: string;
  /**
   * Account tier. 'org' is reserved at the type level only (no org tables
   * yet); readers default to 'personal' when absent.
   */
  account_type?: 'personal' | 'org';
}

// ── Backend Profile Request ──────────────────────────────────────────
export interface ProfileRequest {
  name: string;
  school: string;
  /** Lowercase school slug; drives the backend discovery-scope pre-filter. */
  home_school: string;
  year: string;
  major: string;
  college: string;
  secondary_interests: string[];
  international_student: boolean;
  seeking_type: string[];
  desired_fields: string[];
  /** `evidenced`: the skill's import kept the line or repo field that named it. */
  hard_skills: (Omit<SkillWithLevel, 'evidence'> & { evidenced?: true })[];
  /** Every course name in `courses`, for server code that reads names only
   *  (off, RELEASE_SCOPE.courseStatus: the stored names). */
  coursework: string[];
  /** Off: only when the profile stores a course list. */
  courses?: CourseEntry[];
  experience_level: string;
  resume_ready: boolean;
  can_cold_email: boolean;
  research_interests_text: string;
  linkedin_url: string;
  github_url: string;
  scholar_url: string;
  search_weight: number;  // 0-100: 0=pure interests, 100=pure experience
  exploring: boolean;     // widen matching for undecided students
  include_cross_school: boolean;  // opt-in to other schools' opportunities
}

// ── Opportunity (backend shape) ──────────────────────────────────────
/** A program's stated opening: `text` and `quote` are its page's words, `at` the campus midnight it begins. */
export interface ApplicationOpening {
  on: string;
  at: string;
  text: string;
  quote: string;
  source_url: string | null;
}

export interface OfficialTerm {
  text: string;
  source_url: string | null;
  /** The day we read the page (YYYY-MM-DD). */
  observed_at: string | null;
}

/**
 * Whether the server says this record can still be acted on, and why not.
 *
 * `evidence_source` / `evidence_key` / `evidence_value` are deliberately NOT
 * here: they name internal metadata paths, and a client that branched on them
 * would couple itself to one collector's schema. `verified_at` / `expires_at`
 * are state a student can read, so they do ship — either may be null, and
 * neither is ever synthesized.
 */
export interface PublicTargetTruth {
  listing_state: 'open' | 'closed' | 'unknown';
  reference_only: boolean;
  actionable: boolean;
  accepting_state: 'accepting' | 'not_accepting' | 'unknown';
  reason_code:
    | 'listing_closed'
    | 'reference_only'
    // The source profile says this person is not taking undergraduates. Kept
    // distinct from 'listing_closed' on purpose: no posting closed, and the
    // copy a student reads must not imply one did.
    | 'faculty_not_accepting'
    | 'inactive'
    // Nobody has confirmed what this record is. Not "it closed", and not a
    // payload we failed to parse — a readable payload about an unreviewed row.
    | 'record_kind_unverified'
    | null;
  verified_at: string | null;
  expires_at: string | null;
}

export interface OpportunityEligibility {
  min_gpa?: number | string | null;
  skills_preferred?: string[] | null;
  work_auth_notes?: string | null;
  first_time_researchers?: boolean | null;
  international_friendly: string; // "yes" | "no" | "unknown"
  preferred_year: string[];
  majors: string[];
  skills_required: string[];
  citizenship_required: boolean | null;
}

export interface OpportunityApplication {
  application_effort: string;
  requires_resume: string;
  requires_recommendation?: string;
  requires_cover_letter?: string;
  requires_transcript?: string | null;
  contact_method: string;
  application_url?: string | null;
}

// Pipeline-stamped provenance for recent_works: 'verified_author_id' when the
// works were fetched through a resolved OpenAlex author id, 'name_match' when
// only a name-based association exists. Publication trust boundary: the
// backend serves works ONLY with 'verified_author_id'; 'name_match' stays in
// the union for tolerance of stale cached payloads, and every render site
// fails closed — anything but 'verified_author_id' (including absent/null)
// must not be displayed as the professor's publications.
export type PublicationAttributionStatus = 'verified_author_id' | 'name_match';

export interface OpportunityMetadata {
  deactivation_reason?: string | null;
  is_active: boolean;
  confidence_score: number;
  // OpenAlex-harvested recent papers on faculty records (title + year only —
  // the harvest stores no URLs). Absent on non-faculty records and on faculty
  // without a confident OpenAlex match.
  recent_works?: { title: string; year?: number | null }[];
  publication_attribution_status?: PublicationAttributionStatus | null;
  // Where `keywords` came from. 'inferred' means the pipeline derived them
  // from a matched OpenAlex author record rather than reading them off the
  // professor's own page, and that match is wrong often enough that the UI
  // must not present them as something the professor said. ABSENT MEANS
  // STATED — every record that never went through enrichment carries nothing
  // here, so a render site must check for 'inferred', never for its absence.
  keywords_attribution?: 'inferred' | null;
  // Same contract for eligibility.skills_required: 'inferred' means the LLM
  // tagger wrote the list from page prose that names no skills. Absent means
  // stated.
  skills_attribution?: 'inferred' | null;
  majors_attribution?: 'inferred' | null;
  // 'configured': the list is a campus program spec's, typed into our config
  // and not stated on the page; absent on a list our keyword bank wrote.
  majors_basis?: 'configured' | null;

  paid_attribution?: 'inferred' | null;
  international_attribution?: 'inferred' | null;
  // 'no_sponsorship': the intl "no" is a Simplify listing's label "Does Not
  // Offer Sponsorship" and nothing else (M121). The badge names that label.
  international_basis?: 'no_sponsorship' | null;
  citizenship_attribution?: 'inferred' | null;
  preferred_year_attribution?: 'inferred' | null;
  preferred_year_basis?: 'configured' | null;
  // Where `location` came from. 'institution' means the collector wrote its
  // host school's city — where the school is, not where the work happens —
  // so no surface may print it as the opportunity's location. 'inferred'
  // means we read it off another record (the NSF awardee). Absent = stated.
  location_attribution?: 'institution' | 'inferred' | null;
  // M03 per-field source / inferred / unknown classification (detail payload
  // only). Read it through `readDetailFields` — never index it directly.
  detail_fields?: unknown;
  // Scraped deadline prose (e.g. "Rolling admissions"). The ONLY accepted
  // evidence of genuinely rolling admissions — `is_rolling` alone is a blanket
  // collector default and must never be presented as a scraped fact.
  deadline_note?: string;
  // Scraped faculty rank ("Senior Lecturer", "Assistant Professor", …).
  // Empty/absent = unknown; legacy records commonly carry "Professor".
  faculty_title?: string;
  // On an inactive record kept for saved lists: the id of the live record
  // consolidation judged to be the same person. Read it through
  // `inactiveAsDuplicate`.
  duplicate_of?: string | null;
}

// Multi-university discovery scope (PR #187 / #189). `school` is the
// lowercase host-school slug, null for national programs; `audience`
// says who may apply. Both optional: cached results predating #189
// simply lack them and render without scope chips.
export type OpportunityAudience = 'campus' | 'open' | 'unknown';
export type FacultyAvailabilityStatus =
  | 'unknown'
  | 'not_accepting_undergraduates'
  | 'research_inactive';

export interface Opportunity {
  /** Another live channel for this posting, used only for saved-search highlights. */
  alternate_listing_id?: string;
  target_conditions?: EmailTargetConditions;
  /** Validated source snapshot; available does not imply an opening or user reading. */
  research_context?: ResearchContext;
  lab_context?: import('./lab-context').LabContext;
  contact_instructions?: import('./contact-instructions').ContactInstructions;
  /** Opaque server receipt for the public writing snapshot; absent in legacy/list data. */
  writing_target_version?: string;
  /** Detail only: the day a faculty row was last seen listed (YYYY-MM-DD); null on other rows. */
  last_seen_listed_at?: string | null;
  /** Detail only: the course catalog edition ("2026-2027") that day's sighting came from, when it was a catalog's. */
  last_seen_listed_in?: string;
  /** Former faculty role with an identity-checked university citation, on archived details only. */
  historical_faculty_appointment?: { title: string; source_url: string };
  /** Detail-only link to the public, current faculty record for an archived duplicate. */
  current_faculty_id?: string;
  /** Independently confirmed appointment stored under this secondary faculty ID. */
  verified_secondary_appointment?: string;
  /** A department staff appointment confirmed by the named, still-matching university source. */
  verified_department_staff_role?: { en: string; zh: string };
  id: string;
  title: string;
  organization: string;
  department?: string;
  lab_or_program?: string;
  pi_name?: string | null;
  opportunity_type: string;
  paid: string;
  location: string;
  url?: string;
  source?: string;
  source_url?: string;
  archived_faculty_directory_url?: string;
  // The link a faculty row offers and what it is: the person's own page, or
  // the department directory they are listed on. Absent: the server did not say.
  faculty_page?: { kind: 'profile' | 'directory'; url: string } | null;
  source_type?: string;
  // Source-backed status for faculty contact profiles. It is distinct from a
  // current-opening claim and lets stale/favorite/detail surfaces suppress an
  // outreach CTA when the source explicitly says the contact is unavailable.
  faculty_availability_status?: FacultyAvailabilityStatus;
  school?: string | null;
  audience?: OpportunityAudience;
  on_campus: boolean | null;
  description_clean: string;
  description_raw?: string;
  reviewed_program_summary?: string;
  keywords: string[];
  deadline?: string;
  deadline_is_estimate?: boolean | null;
  // The opening date the program's own page states, when we read one there.
  // An older backend sends none.
  application_opens?: ApplicationOpening | null;
  application_closes_at?: string | null;
  // On a result card only: an undated summer program's deadline note says rolling.
  deadline_note_rolling?: boolean;
  // On a professor's result card only: the research areas their page lists,
  // in its words. Absent when it lists none; `keywords` may then be ours.
  research_areas?: string;
  // On a listing's result card only: the terms a page of the program states,
  // each with that page's words. Terms not here came from the source's list.
  official_terms?: Partial<Record<'international' | 'deadline' | 'pay', OfficialTerm>>;
  is_rolling?: boolean;
  compensation_details?: string;
  duration?: string | null;
  start_date?: string;
  posted_date?: string;
  remote_option?: string;
  eligibility: OpportunityEligibility;
  application: OpportunityApplication;
  metadata: OpportunityMetadata;
  // Server-stamped target truth. Optional and nullable in the type ONLY so a
  // stale cache entry, an explicit JSON null, or an in-flight deploy still
  // parses — absent, null and malformed all resolve to `unknown` at runtime,
  // which suspends actions. Never treated as "actionable".
  target_truth?: PublicTargetTruth | null;
  /**
   * The server's own normalization of `source_type`.
   *
   * Optional because an older backend does not send it, and absence is not
   * disagreement. Present, it must equal what this build derives from the
   * same field — `readTruth` refuses the whole payload otherwise, including
   * when the value is not one of these three, so a renamed source type cannot
   * become a listing on one side of a deploy and not the other.
   */
  record_kind?: 'listing' | 'faculty_contact' | 'unknown';
  // Match-card projection of metadata.recent_works (title/year only) — the
  // /matches card payload carries it top-level; the full record keeps the
  // complete list under metadata. The attribution status rides alongside
  // (null/absent = unverified).
  recent_works?: { title: string; year?: number | string | null }[];
  publication_attribution_status?: PublicationAttributionStatus | null;
  // Where `keywords` came from. 'inferred' means the pipeline derived them
  // from a matched OpenAlex author record rather than reading them off the
  // professor's own page, and that match is wrong often enough that the UI
  // must not present them as something the professor said. ABSENT MEANS
  // STATED — every record that never went through enrichment carries nothing
  // here, so a render site must check for 'inferred', never for its absence.
  keywords_attribution?: 'inferred' | null;
  // Same contract for eligibility.skills_required: 'inferred' means the LLM
  // tagger wrote the list from page prose that names no skills. Absent means
  // stated.
  skills_attribution?: 'inferred' | null;
  majors_attribution?: 'inferred' | null;
  // 'configured': the list is a campus program spec's, typed into our config
  // and not stated on the page; absent on a list our keyword bank wrote.
  majors_basis?: 'configured' | null;

  paid_attribution?: 'inferred' | null;
  // 'inferred': compensation_details is a campus program spec's prose that the
  // page text the row carries does not state. Absent = stated.
  compensation_attribution?: 'inferred' | null;
  international_attribution?: 'inferred' | null;
  // 'no_sponsorship': the intl "no" is a Simplify listing's label "Does Not
  // Offer Sponsorship" and nothing else (M121). The badge names that label.
  international_basis?: 'no_sponsorship' | null;
  citizenship_attribution?: 'inferred' | null;
  preferred_year_attribution?: 'inferred' | null;
  preferred_year_basis?: 'configured' | null;
  // 'inferred': metadata.deadline_note is a campus program spec's note that
  // the page text the row carries does not state. Absent = no flag.
  deadline_note_attribution?: 'inferred' | null;
  // Where `location` came from. 'institution' means the collector wrote its
  // host school's city — where the school is, not where the work happens —
  // so no surface may print it as the opportunity's location. 'inferred'
  // means we read it off another record (the NSF awardee). Absent = stated.
  location_attribution?: 'institution' | 'inferred' | null;
  // M03 per-field source / inferred / unknown classification (detail payload
  // only). Read it through `readDetailFields` — never index it directly.
  detail_fields?: unknown;
  // Detail payload only: a professor's page states nothing narrower than a
  // broad field ("Mathematics"). Absent on an older API, and on a list row.
  research_text_is_generic?: boolean;
  // The parts the server wrote a professor's description from. Checked where
  // it is read (lib/faculty-profile-copy.ts, the similar rail).
  faculty_profile_summary?: unknown;
  // Match-card projection of metadata.faculty_title (scraped rank). Absent or
  // empty = unknown rank; gates "Professor" framing on card CTAs.
  faculty_title?: string;
  // Record-scoped follow/tracking id (W8) — present on faculty detail
  // payloads only; the key for professor_follows and /professors/updates.
  professor_id?: string;
  // W10b auth-gated contact reveal. Only the signed-in detail response includes
  // contact_email ONLY when status is 'revealed'; 'sign_in_required' means a
  // verified address exists behind the sign-in gate; 'unavailable' means no
  // verified-provenance address is available. Faculty cards carry only anonymous status.
  contact_email?: string;
  contact_email_status?: ContactEmailStatus;
}

/**
 * W10b contact bar (mirrors backend.lib.contact_visibility): a professor's
 * address is offered only when it is real harvested data AND the session is a
 * signed-in account. A stale token degrades to 'sign_in_required' — the same
 * shape as anonymous — never an error.
 */
export type ContactEmailStatus = 'revealed' | 'sign_in_required' | 'unavailable';

// ── Match Results ────────────────────────────────────────────────────
export type MatchBucket = 'high_priority' | 'good_match' | 'reach' | 'low_fit';

export interface MatchResult {
  experience_basis?: { entry_id: string; revision: number; method: string; target_source: 'stated_requirement' | 'research_area' } | null;
  opportunity_id: string;
  eligibility_score: number;
  readiness_score: number;
  upside_score: number;
  final_score: number;
  bucket: MatchBucket;
  reasons_fit: string[];
  reasons_gap: string[];
  // Each reason line's template key and params, index-aligned with the lists
  // above (null where no template wrote the line) — what a zh card renders
  // from (M107). Absent from an older backend: the lines then show as served.
  reasons_fit_keys?: (MatchReasonKey | null)[] | null;
  reasons_gap_keys?: (MatchReasonKey | null)[] | null;
  next_steps: string[];
  next_step_keys?: (MatchReasonKey | null)[] | null;
  // Canonical unknown-semantics trace: dotted "profile.*" / "opportunity.*"
  // names of inputs whose missing/unknown state made this decision less
  // certain. Backend-computed; surfaces may render "verify" hints from these
  // but must never reinterpret an unknown as eligible/ineligible.
  unknowns?: string[];
  // The small model put this professor among the first, from their topics and
  // papers. The page may share no word with what the student typed.
  model_placed?: boolean;
  opportunity: Opportunity;
}

export interface MatchesResponse {
  // The pageable universe: unique visible (non-low_fit) results. Invariant:
  // total == high_priority + good_match + reach. low_fit is counted but never
  // included in `results`.
  total: number;
  high_priority: number;
  good_match: number;
  reach: number;
  low_fit: number;
  results: MatchResult[];
  // Visible results that topically match the student's stated interests OR
  // major-derived field. Optional: absent on older backends (degrade to the
  // plain total). `thin_inventory` true → few records match the field.
  field_relevant_count?: number;
  thin_inventory?: boolean;
  // Version of the matching logic + tunables that produced this response.
  // Cache keys include it so two matcher generations can never coexist.
  matcher_version?: string;
  // Server attestation of the mode this result set was actually produced in.
  // Absent or false means no model touched this order, whatever the request
  // asked for — surfaces that claim AI must read this, never the switch,
  // because every degrade still returns a complete rule ranking.
  ai_refined?: boolean;
  // The topic words a model added to what the student typed.
  interest_topics?: string[];
  // Bounded, generation-safe paging metadata.
  returned_count?: number;
  has_more?: boolean;
  next_cursor?: string | null;
  result_set_id?: string;
  contract_version?: string;
  // Present when the backend promises every row carries a complete
  // `target_truth` and that historical records were already filtered out.
  // Separate from `contract_version` so the promise can ship while the wire
  // version stays put across a split frontend/backend deploy — and readable on
  // an empty page, which has no rows to inspect. Absent = no such promise.
  target_truth_contract?: string;
  view_start?: number;
  // Exact server-side view metadata. Present on /matches/view.
  filtered_total?: number;
  view_counts?: {
    all: number;
    high_priority: number;
    good_match: number;
    reach: number;
    starred: number;
    /** Sent only when the request asked for on-topic professors: how many the
     *  list left out under the other filters. */
    off_topic_professors?: number;
    /** How many of each kind the other filters leave, whatever the tab and the
     *  chosen type. An older backend sends none of them. */
    professors?: number;
    professors_on_topic?: number;
    summer_programs?: number;
    internships?: number;
    research_postings?: number;
    other_kinds?: number;
    /** International students only: the programs listed for U.S. citizens and
     *  permanent residents that `intl: 'no'` adds under the other filters. */
    citizens_only?: number;
  };
  source_facets?: Array<{ source: string; count: number }>;
  scope_available?: boolean;
  applied_opportunity_type?: string;
  applied_research_topic?: string;
  /** How many records each deadline chip would return, counted server-side
   *  over the whole snapshot against the caller's `today`. Absent from an
   *  older backend; the rail then hides the chips rather than assuming. */
  deadline_facets?: Record<string, number>;
  view_id?: string;
}

// ── Cold Email ───────────────────────────────────────────────────────
/**
 * Mirrors `backend.schemas.ColdEmailResponse`. `method` reflects which
 * generator ultimately produced the email: ``"ai"`` when an LLM provider
 * was configured AND returned a usable draft, ``"template"`` otherwise
 * (either no provider configured or the LLM call failed and we fell back).
 *
 * `lab_type` is the detected wet/dry/humanities classification used by
 * the backend to pick a tone-appropriate system prompt or template ask.
 * Mirrors `src/recommender/cold_email.py:_detect_lab_type`. The frontend
 * surfaces this as a badge in `ColdEmailModal` and uses it to look up
 * the right `EmailTipsPanel` content (Skills to Highlight / Common
 * Mistakes).
 */
export type LabType = 'wet' | 'dry' | 'humanities';

/** Voice overlay for the AI engine — mirrors `ColdEmailRequest.style`. */
export type EmailStyle = 'professional' | 'warm' | 'friendly' | 'lively';

export type ColdEmailFallbackReason =
  | 'not_configured'
  | 'unavailable'
  | 'invalid_output'
  | 'fabrication'
  | 'insufficient_evidence';

export interface ExperienceUsage {
  version: 1;
  eligible_count: number;
  selected: Array<{
    id: string;
    revision: number;
    excerpt: string;
    source: { kind: 'manual' } | { kind: 'resume'; signature: string; start: number; end: number } | GitHubPullSource;
    context?: { master_id: string; master_revision: number; section: 'activities' | 'education' | 'publications'; id: string; kind?: string; fields: Record<string, ResumeFact> } | null;
  }>;
  excluded: Array<{
    id: string;
    revision: number;
    reason: 'candidate' | 'rejected' | 'withdrawn' | 'source_signature_mismatch' | 'source_quote_mismatch' | 'activity_reference_mismatch' | 'activity_ambiguous';
  }>;
  needs_review: boolean;
  notices: string[];
}

export type EmailContactPurpose = 'first_contact' | 'referral' | 'follow_up';

/** User-confirmed message context, separate from profile facts and delivery status. */
export interface EmailContactContext {
  version: 1;
  purpose: EmailContactPurpose;
  referral?: { referrer_name: string; referral_note: string; confirmed: true };
  follow_up?: {
    sent_confirmed: true;
    previous_message: string;
    sent_on?: string;
    reply_status: 'unknown' | 'no_reply' | 'received';
    reply_text?: string;
  };
  availability?: { text: string; confirmed: true };
  /** User attestation only; the server checks the current target's verified publication list. */
  paper_reading?: {
    title: string;
    year?: number | null;
    work_id?: string;
    snapshot_version?: string;
    level: 'title_only' | 'abstract' | 'full_text';
    confirmed: true;
  };
}

export interface EmailContactContextReceipt {
  version: 1;
  purpose: EmailContactPurpose;
  /** SHA-256 of canonical normalized context, lowercase hex without a prefix. */
  context_sig: string;
}

export interface ColdEmailResponse {
  target_conditions?: EmailTargetConditions;
  contact_context_receipt?: EmailContactContextReceipt;
  /** Server receipt for the exact public target used by this writing action. */
  opportunity_id?: string | null;
  target_version?: string | null;
  experience_usage?: ExperienceUsage;
  subject: string;
  body: string;
  recipient_email: string;
  mailto_link: string;
  /** W10b: recipient_email is non-empty only when 'revealed'. Optional so
   *  cached pre-W10b responses still typecheck (treated as 'revealed' when an
   *  address is present). */
  recipient_status?: ContactEmailStatus;
  method: 'template' | 'ai';
  lab_type?: LabType | null;
  /** The voice overlay applied (null on the template path). */
  style?: EmailStyle | null;
  /** Suggested default tone for this lab_type (UI badges it). */
  recommended_style?: EmailStyle | null;
  /** R72-A: why the template was served when AI was requested (null on success). */
  fallback_reason?: ColdEmailFallbackReason | null;
  /** Evidence honesty: 'no_target_data' when the posting carries no research
   *  signal at all, so the draft is necessarily generic and must not be
   *  presented as tailored. Optional so cached older responses typecheck
   *  (absent ⇒ treated as 'specific'). */
  grounding?: 'specific' | 'no_target_data';
  /** W12 draft provenance: when/what produced this draft and how current the
   *  source record was. Optional so pre-W12 responses still typecheck. */
  generated_at?: string | null;
  corpus_version?: string | null;
  pipeline_version?: string | null;
  source_freshness?: 'fresh' | 'stale' | 'inactive' | 'unknown' | null;
}

export type ColdEmailEngine = 'template' | 'ai';

export interface EmailVariant {
  target_conditions?: EmailTargetConditions;
  contact_context_receipt?: EmailContactContextReceipt;
  experience_usage?: ExperienceUsage;
  id: string;
  label: string;
  subject: string;
  body: string;
  recipient_email: string;
  mailto_link: string;
  lab_type?: LabType | null;
  // FE-5: provenance for the AI variant — when the backend degraded to the
  // template ('AI' pill clicked but method !== 'ai'), this lets the UI surface a
  // durable "template, not AI" badge instead of only a transient chat bubble.
  method?: 'template' | 'ai';
  fallback_reason?: ColdEmailFallbackReason | null;
}

export interface EmailVariantsResponse {
  target_conditions?: EmailTargetConditions;
  contact_context_receipt?: EmailContactContextReceipt;
  /** Server receipt for the exact public target used by this writing action. */
  opportunity_id?: string | null;
  target_version?: string | null;
  experience_usage?: ExperienceUsage;
  variants: EmailVariant[];
  lab_type?: LabType | null;
  /** W10b: one status for the whole response — it is a property of the
   *  opportunity + session, not of a variant. */
  recipient_status?: ContactEmailStatus;
  recommended_style?: EmailStyle | null;
  /** Same evidence-honesty answer as ColdEmailResponse.grounding. */
  grounding?: 'specific' | 'no_target_data';
  /** W12 draft provenance (same contract as ColdEmailResponse). */
  generated_at?: string | null;
  corpus_version?: string | null;
  pipeline_version?: string | null;
  source_freshness?: 'fresh' | 'stale' | 'inactive' | 'unknown' | null;
}

// ── Tailor (resume bullet rewriter, R71) ─────────────────────────────
/**
 * Mirrors `backend.schemas.TailoredBullet`. `source_evidence` is a short
 * quote from the original bullet / profile field / opportunity description
 * that the model used as grounding — never an invented citation.
 *
 * When `method === "fallback"`, `source_evidence` is hard-coded to
 * "original" so the UI can render a different chip ("Original — AI
 * unavailable") versus the AI variant.
 *
 * `source_index` (R71-E) points back into the request's
 * `original_bullets`, letting the modal render each tailored bullet
 * next to its source for side-by-side comparison even when some
 * bullets were dropped by the anti-fabrication validator.
 */
export type RewriteOp = 'lead_with' | 'relabel' | 'verb_first' | 'personal_first' | 'tighten';
/**
 * Mirrors `backend.schemas.EvidenceLink`: a phrase of the student's line tied
 * to a literal quote of the opportunity, both with server offsets. `entailed`
 * is true only when the faithfulness review confirmed the phrase names the
 * quoted thing; otherwise the quote is the opportunity's own words, nothing more.
 */
export interface EvidenceLink {
  id: string;
  relation: 'same' | 'broader';
  entailed: boolean;
  target_evidence: { quote: string; start: number; end: number; field?: string };
  source_evidence: { quote: string; start: number; end: number; unit_id?: string };
  written_as: string | null;
}
export interface TailoredBullet {
  text: string;
  source_evidence: string;
  source_index: number;
  /** w14.0: every submitted bullet comes back once, in order. "rewritten" is a
   * reviewed rewrite; "kept" is the bullet as written, with reason_code. Older
   * responses omit these fields. */
  status?: 'rewritten' | 'kept';
  reason_code?: string | null;
  ops?: RewriteOp[];
  links?: EvidenceLink[];
  /** The rewrite with the posting's terms taken back out, when that passed too. */
  alternative?: string | null;
}

/**
 * Mirrors `backend.schemas.TailorResponse`. The route NEVER raises 5xx
 * for LLM problems — every failure mode degrades to `method: "fallback"`
 * with a non-empty `warnings` list:
 *   - `no_bullets_provided`       — caller sent an empty list
 *   - `llm_not_configured`        — no API key on the server
 *   - `llm_failed_or_invalid_json` — provider failed or returned non-JSON
 *   - `bullet_<i>_rejected_fabrication: foo,bar` — anti-fabrication
 *     validator caught the model inventing tokens not in profile/opp
 *   - `all_bullets_rejected`      — every bullet was flagged → passthrough
 */
export interface TailorResponse {
  /** Exact server snapshot used for this result, separate from code pipeline rules. */
  target_version?: string | null;
  tailored_bullets: TailoredBullet[];
  method: 'ai' | 'fallback';
  warnings: string[];
  /** W13 target binding echo + provenance (mirrors ColdEmailResponse). */
  opportunity_id?: string | null;
  generated_at?: string | null;
  pipeline_version?: string | null;
}

// ── Resume renovation (per-opportunity whole-résumé rework) ──────────
// Mirrors backend.schemas: /tailor/structure emits ResumeSection[]
// (structural ids + verbatim bullet text); /tailor/renovate emits
// RenovatedSection[] whose bullets carry a VARIANT CHAIN:
//   base_text  — the student's own words, the rollback floor;
//   variants   — appended reframings (macro plan / ai re-optimize / user
//                edit), each with its provenance;
//   current    — index into variants, -1 == show base_text. Rollback is a
//                pure pointer move client-side (no LLM → cannot fabricate).
export interface ResumeBulletInput {
  id: string;
  text: string;
}

export interface ResumeSectionInput {
  id: string;
  heading: string;
  kind: string;
  bullets: ResumeBulletInput[];
}

/** Character offsets are Unicode code points, not JavaScript string offsets. */
export interface ResumeProcessingCoverage {
  input_characters: number;
  chunks: Array<{
    start: number;
    end: number;
    method: 'ai' | 'heuristic';
    reason?: string | null;
  }>;
  ai_chunks: number;
  heuristic_chunks: number;
}

export interface StructureResumeResponse {
  sections: ResumeSectionInput[];
  method: 'ai' | 'heuristic' | 'mixed';
  warnings: string[];
  processing?: ResumeProcessingCoverage;
}

export type RenovatedVariantSource = 'macro' | 'ai' | 'user';

export interface RenovatedVariant {
  source: RenovatedVariantSource;
  text: string;
  source_evidence: string;
  ops?: RewriteOp[];
  links?: EvidenceLink[];
  alternative?: string | null;
  /** The tailor rules (w14+) whose faithfulness review accepted this rewrite; absent on a
   * student's edit and on wording saved before the review existed. */
  reviewed?: string;
}

export type RenovationAction = 'foreground' | 'keep' | 'demote';

export interface RenovatedBullet {
  id: string;
  base_text: string;
  variants: RenovatedVariant[];
  current: number;
  action: RenovationAction | string;
  /** Why a foregrounded bullet stayed as written (a TailoredBullet reason_code). */
  note?: string | null;
}

export interface RenovatedSection {
  id: string;
  heading: string;
  kind: string;
  bullets: RenovatedBullet[];
}

export interface RenovateResponse {
  /** Server receipt for the exact public target used by this writing action. */
  opportunity_id?: string | null;
  target_version?: string | null;
  sections: RenovatedSection[];
  method: 'ai' | 'fallback';
  warnings: string[];
  /** The tailor rules the server ran (w14+ reviews every rewrite). */
  pipeline_version?: string | null;
}

export interface BulletOptimizeResponse {
  /** Server receipt for the exact public target used by this writing action. */
  opportunity_id?: string | null;
  target_version?: string | null;
  /** The tailor rules the server ran (w14+ reviews every rewrite). */
  pipeline_version?: string | null;
  text: string;
  source_evidence: string;
  changed: boolean;
  warnings: string[];
  status?: 'rewritten' | 'kept';
  reason_code?: string | null;
  ops?: RewriteOp[];
  links?: EvidenceLink[];
  alternative?: string | null;
}

/** The working document the modal edits and supabase persists (doc jsonb). */
export interface RenovationDoc {
  processing?: ResumeProcessingCoverage;
  sections: RenovatedSection[];
  method: 'ai' | 'fallback';
  warnings: string[];
  /** W13 staleness signal: fingerprint of profile.resume_text at save time.
   *  Absent on legacy docs — no staleness claim is made for them (unknown
   *  is not stale, and not fresh). */
  resume_sig?: string;
  /** Digest of the full profile used for this draft; absent on older drafts. */
  profile_sig?: string;
  /** SHA-256 of the exact provided public target payload (detail or match-card projection); older drafts are unbound. */
  target_sig?: string;
}

// ── Resume ───────────────────────────────────────────────────────────
/** One extracted skill and the resume line it was found on.
 *
 *  The extractor is a bare presence test over a fixed list, so a hit says only
 *  that the word appears — "Relevant coursework: Introduction to Python" and
 *  "hoping to learn PyTorch" both match. Carrying the line is what lets the
 *  form show the student WHERE it came from, so a spurious match is visible
 *  rather than silently becoming a skill on their profile. */
export interface ResumeSkillEvidence {
  skill: string;
  line: string;
}

export interface ResumeParseResponse {
  error_code?: 'text_too_long' | 'no_readable_text' | 'pdf_resources_unavailable';
  pages_without_text?: number[];
  incomplete_source_digest?: string;
  extracted_skills: string[];
  skill_evidence: ResumeSkillEvidence[];
  extracted_coursework: string[];
  raw_text: string;
  success: boolean;
  message: string;
  /** Labeled "Areas of Interest" line from the resume; seeds the interests box when empty. */
  suggested_interests?: string;
}

// ── Stats / Dashboard ────────────────────────────────────────────────
export interface StatsResponse {
  total: number;
  active: number;
  /** Active faculty contact profiles, deliberately separate from openings. */
  faculty_contact_total?: number;
  paid_total: number;
  international_friendly_total: number;
  by_type: Record<string, number>;
  by_source: Record<string, number>;
  by_paid: Record<string, number>;
  by_international: Record<string, number>;
  last_updated_at?: string | null;
}

// ── Opportunities list ───────────────────────────────────────────────
export interface OpportunitiesResponse {
  opportunities: Opportunity[];
  total: number;
}

// ── Professor updates (W8) ───────────────────────────────────────────
export type ProfessorChangeType =
  | 'research_focus'
  | 'department_or_lab'
  | 'project_availability'
  | 'public_source';

export interface ProfessorUpdateEvent {
  event_id: string;
  professor_id: string;
  professor_name: string;
  school: string;
  verified_at: string;
  source_url: string;
  change_types: ProfessorChangeType[];
  project_became_available: boolean;
}

export interface ProfessorUpdatesResponse {
  /** false only when the tracking artifact is absent/unreadable server-side. */
  available: boolean;
  /**
   * Artifact-level release marker (schema v2 + freshness >= 95% + zero
   * fully-stale schools + error-free producing refresh run). Informational —
   * events are still individually evidence-validated server-side either way.
   * Optional so responses from a pre-v2 backend still type-check.
   */
  release_ready?: boolean;
  events: ProfessorUpdateEvent[];
  requested: number;
  has_more: boolean;
}
