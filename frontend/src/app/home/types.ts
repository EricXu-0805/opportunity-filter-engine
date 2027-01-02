import type { ProfileData } from '@/lib/types';
import type { useT } from '@/i18n/client';
import { RELEASE_SCOPE } from '@/lib/release-scope';

export type TFunc = ReturnType<typeof useT>['t'];

export const DEFAULT_PROFILE: ProfileData = {
  name: '',
  institution: 'UIUC - University of Illinois Urbana-Champaign',
  home_school: 'uiuc',
  college: '',
  major: '',
  additional_majors: [],
  grade: '',
  is_international: false,
  research_interests: '',
  skills: [],
  experience_entries: [],
  resume_master: null,
  search_weight: 50,
};

// Mirrors SEEKING_TYPES in backend/lib/release_scope.py — add to both or to
// neither. The public counts include only these types.
export const SEEKING_TYPES = [
  'research',
  'summer_program',
  'internship',
  ...(RELEASE_SCOPE.fellowships ? (['fellowship'] as const) : []),
] as const;
export type SeekingType = typeof SEEKING_TYPES[number];

/** What the results list can be narrowed to. A student looks for "research";
 *  the list tells its professors from its research postings. "research" still
 *  means both, for links and searches saved before. */
export const RESULT_TYPES = [...SEEKING_TYPES, 'professor', 'research_posting'] as const;
export type ResultType = typeof RESULT_TYPES[number];

/** Show the same defaults the API uses for older profiles without this field.
 *  An explicit [] is a deliberate empty selection and must remain empty. */
export function selectedSeekingTypes(profile: Pick<ProfileData, 'seeking_types'>): string[] {
  return profile.seeking_types ?? ['research', 'summer_program'];
}

/** What a brand-new guest profile reads as in EVERY field: DEFAULT_PROFILE,
 *  plus, for the optional fields it leaves unset, the value readers take when
 *  one is absent (buildProfileRequest in lib/api.ts, selectedSeekingTypes).
 *  Pinned against PROFILE_KEYS in profile-sync.contract.test.ts. */
export const FRESH_PROFILE = {
  ...DEFAULT_PROFILE,
  resume_text: '',
  resume_incomplete_digest: null,
  coursework: [],
  courses: [],
  exploring: false,
  include_cross_school: false,
  linkedin_url: '',
  github_url: '',
  scholar_url: '',
  seeking_types: selectedSeekingTypes({}),
  experience_level: 'beginner',
  account_type: 'personal',
} as Required<ProfileData>;

export function hasSelectedSeekingType(profile: Pick<ProfileData, 'seeking_types'>): boolean {
  const selected = selectedSeekingTypes(profile);
  return SEEKING_TYPES.some((type) => selected.includes(type));
}


// Outcomes of SAVING. Whether this identity's row has been READ at all is
// a separate axis — see HydrationState — because "we never loaded your
// profile, so nothing is being saved" and "your save failed" are different
// things to tell someone, with different fixes.
// 'cloud-failed' = the local copy is up to date but the cloud one is NOT.
// Distinct from 'error' (nothing landed anywhere) because the fix is
// different: the change is safe on this device and needs re-syncing, and
// until it does the next load can bring the old row back.
// 'conflict' = another device changed the same fields; NOTHING was written
//              remotely and the edit is still on screen, unsaved.
// 'stale'    = the row this edit belongs to no longer exists (deleted, or the
//              account was merged into another one). Nothing is retried —
//              recreating it would resurrect a dead identity's data.
// 'awaiting-required' = no row exists yet and none can be created until
//              college, major and grade are filled in. The edits are kept in
//              this browser's journal; nothing failed, so there is no Retry.
export type SaveStatus =
  | 'idle' | 'saving' | 'saved' | 'error'
  | 'device-only' | 'cloud-failed' | 'device-failed'
  | 'conflict' | 'stale' | 'awaiting-required'
  // The answer was about a question that another tab (or an earlier screen)
  // had already answered. Nothing was written or sent; what was kept is
  // shown instead. Distinct from 'cloud-failed', which says the network let
  // the user down.
  | 'conflict-stale'
  // The answer was about a question that no longer exists although nobody
  // answered it — the row came to agree, a load settled it. Nothing was
  // written or sent; the form shows the current version.
  | 'conflict-gone'
  // "Keep what I typed" in a tab that typed none of the question, whose
  // values other tabs typed differently: nothing was decided or sent, and
  // the question is still open.
  | 'conflict-several-typed'
  // A question holding an edit only a newer version of the page makes, open
  // in another tab. This build does not answer it: nothing is sent, the
  // fields stay as shown, and a reload lets the student answer.
  | 'conflict-newer-build';

// 'loading' → this identity's stored row has not come back yet
// 'ready'   → it has (a row, or a confirmed-absent one); edits persist
// 'failed'  → the read itself failed; nothing is persisted, and the row is
//             NOT assumed empty (see useProfileForm's hydration gate)
export type HydrationState = 'loading' | 'ready' | 'failed';

/** Freshness of an already loaded form; separate from its initial read and saves. */
export type HomeProfileRefreshStatus = 'ready' | 'checking' | 'failed' | 'deleted';
