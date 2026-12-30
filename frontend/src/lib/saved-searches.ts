import { getDeviceId, supabase, type AuthState } from './supabase';
import { isOwnerTokenValid, OwnerMismatchError, type OwnerToken } from './identity-owner';
import type { SeekingType } from '@/app/home/types';
import type { DeadlineFilterValue } from './types';

const API_BASE = process.env.NEXT_PUBLIC_API_URL || '/api';
const OPPORTUNITY_BATCH_LIMIT = 200;

export interface SavedSearchFilters {
  opportunityType?: SeekingType;
  researchTopic?: string;
  paid: '' | 'yes' | 'no';
  intl: '' | 'yes' | 'no';
  source: string;
  onCampus: '' | 'yes' | 'no';
  deadline: DeadlineFilterValue;
  minScore: number;
  // Optional: rows saved before the discovery-scope facet shipped lack it.
  // The nightly refresh (src/saved_searches/filter.py) applies it with the
  // match view's own rule; minScore it leaves to the view when results open.
  scope?: '' | 'campus' | 'open';
  // The nightly refresh leaves this one to the view as well.
  allProfessors?: boolean;
}

export type SortBy = 'score' | 'deadline' | 'newest';

export interface SavedSearch {
  id: string;
  name: string;
  query: string;
  filters: SavedSearchFilters;
  sort_by: SortBy;
  tab: string;
  created_at: string;
  updated_at: string;
  last_run_at: string | null;
  last_result_ids: string[];
  new_match_ids: string[];
}

export interface SavedSearchInput {
  name: string;
  query?: string;
  filters: SavedSearchFilters;
  sort_by?: SortBy;
  tab?: string;
}

interface SavedSearchRow {
  id: string;
  name: string;
  query: string;
  filters_json: SavedSearchFilters;
  sort_by: SortBy;
  tab: string;
  created_at: string;
  updated_at: string;
  last_run_at: string | null;
  last_result_ids: string[] | null;
  new_match_ids: string[] | null;
}

function rowToSearch(r: SavedSearchRow): SavedSearch {
  return {
    id: r.id,
    name: r.name,
    query: r.query,
    filters: r.filters_json,
    sort_by: r.sort_by,
    tab: r.tab,
    created_at: r.created_at,
    updated_at: r.updated_at,
    last_run_at: r.last_run_at ?? null,
    last_result_ids: r.last_result_ids ?? [],
    new_match_ids: r.new_match_ids ?? [],
  };
}

/**
 * Project cron-produced match ids through the current public opportunity
 * boundary before they drive badges or `?highlight=`.  A stale row written
 * while Fellowships were public must not advertise a hidden match until the
 * next successful cron cleanup.  On any validation failure, keep the user's
 * saved searches but fail closed on the transient "new" claims.
 */
async function projectVisibleNewMatchIds(
  searches: SavedSearch[],
): Promise<SavedSearch[]> {
  const ids = Array.from(new Set(
    searches.flatMap((search) => search.new_match_ids)
      .filter((id): id is string => typeof id === 'string' && id.length > 0),
  ));
  if (ids.length === 0) return searches;

  try {
    const visible = new Set<string>();
    for (let start = 0; start < ids.length; start += OPPORTUNITY_BATCH_LIMIT) {
      const chunk = ids.slice(start, start + OPPORTUNITY_BATCH_LIMIT);
      const response = await fetch(`${API_BASE}/opportunities/batch`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ids: chunk }),
      });
      if (!response.ok) throw new Error(`visibility check failed: ${response.status}`);
      const payload = await response.json() as { opportunities?: Array<{ id?: unknown }> };
      if (!Array.isArray(payload.opportunities)) {
        throw new Error('visibility check returned an invalid payload');
      }
      for (const opportunity of payload.opportunities) {
        if (typeof opportunity?.id === 'string') visible.add(opportunity.id);
      }
    }
    return searches.map((search) => ({
      ...search,
      new_match_ids: search.new_match_ids.filter((id) => visible.has(id)),
    }));
  } catch {
    return searches.map((search) => ({ ...search, new_match_ids: [] }));
  }
}

export async function listSavedSearches(): Promise<SavedSearch[]> {
  const deviceId = await getDeviceId();
  if (!deviceId) return [];

  const { data, error } = await supabase
    .from('saved_searches')
    .select('id, name, query, filters_json, sort_by, tab, created_at, updated_at, last_run_at, last_result_ids, new_match_ids')
    .eq('device_id', deviceId)
    .order('updated_at', { ascending: false });

  if (error && !error.message?.toLowerCase().includes('does not exist')) {
    // Thrown, not []: an empty list here reads as "you have no saved
    // searches" while every one of them is still stored.
    console.warn('[ofe] listSavedSearches failed:', error.message);
    throw new Error(error.message);
  }
  if (error || !data) return [];

  return projectVisibleNewMatchIds((data as SavedSearchRow[]).map(rowToSearch));
}

/** Total number of new (unseen) matches across all of this device's saved
 *  searches — drives the app-wide "new matches" badge in the header. The cron
 *  populates each search's new_match_ids; viewing a search clears it. */
export async function getTotalNewMatchCount(): Promise<number> {
  const searches = await listSavedSearches();
  return searches.reduce((sum, s) => sum + (s.new_match_ids?.length ?? 0), 0);
}

export async function saveSearch(input: SavedSearchInput, token: OwnerToken): Promise<SavedSearch | null> {
  const deviceId = await getDeviceId();
  // An INSERT keyed by whatever device_id resolves: the one writer in this
  // module that RLS cannot protect, because the row does not exist yet.
  if (!isOwnerTokenValid(token, deviceId)) throw new OwnerMismatchError();
  if (!deviceId) return null;

  const trimmedName = input.name.trim();
  if (!trimmedName) return null;

  const row = {
    device_id: deviceId,
    name: trimmedName.slice(0, 80),
    query: input.query ?? '',
    filters_json: input.filters,
    sort_by: input.sort_by ?? 'score',
    tab: input.tab ?? 'all',
  };

  const { data, error } = await supabase
    .from('saved_searches')
    .insert(row)
    .select('id, name, query, filters_json, sort_by, tab, created_at, updated_at, last_run_at, last_result_ids, new_match_ids')
    .single();

  if (error || !data) {
    console.warn('[ofe] saveSearch failed:', error?.message);
    return null;
  }

  return rowToSearch(data as SavedSearchRow);
}

export async function updateSavedSearch(
  id: string,
  patch: Partial<SavedSearchInput>,
): Promise<boolean> {
  const deviceId = await getDeviceId();
  if (!deviceId) return false;

  const row: Record<string, unknown> = { updated_at: new Date().toISOString() };
  if (patch.name !== undefined) {
    const trimmed = patch.name.trim();
    if (!trimmed) return false;
    row.name = trimmed.slice(0, 80);
  }
  if (patch.query !== undefined) row.query = patch.query;
  if (patch.filters !== undefined) row.filters_json = patch.filters;
  if (patch.sort_by !== undefined) row.sort_by = patch.sort_by;
  if (patch.tab !== undefined) row.tab = patch.tab;

  const { error } = await supabase
    .from('saved_searches')
    .update(row)
    .eq('device_id', deviceId)
    .eq('id', id);

  if (error) {
    console.warn('[ofe] updateSavedSearch failed:', error.message);
    return false;
  }
  return true;
}

export async function removeSavedSearch(id: string): Promise<boolean> {
  const deviceId = await getDeviceId();
  if (!deviceId) return false;

  const { error } = await supabase
    .from('saved_searches')
    .delete()
    .eq('device_id', deviceId)
    .eq('id', id);

  if (error) {
    console.warn('[ofe] removeSavedSearch failed:', error.message);
    return false;
  }
  return true;
}

export interface SavedSearchDigest {
  email: string;
  optIn: boolean;
  /** When the cron last sent this search's digest (last_digest_sent_at). */
  lastSentAt?: string | null;
  /** When the email's unsubscribe link turned it off (digest_unsubscribed_at);
   *  cleared when the student turns it on again. */
  unsubscribedAt?: string | null;
}

// Mirrors backend/routes/email.py's _EMAIL_RE so an opt-in the digest cron
// would later reject as invalid is caught at the form instead.
const DIGEST_EMAIL_RE = /^[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}$/;

export function isValidDigestEmail(value: string): boolean {
  const v = value.trim();
  return v.length > 0 && v.length <= 254 && DIGEST_EMAIL_RE.test(v);
}

/** The address a weekly digest can go to: the signed-in account's confirmed
 *  email. Null for a guest, a signed-out visitor, or an address the account
 *  has not confirmed; the digest cron sends to nothing else (push.py
 *  _account_email). */
export function confirmedAccountEmail(auth: AuthState): string | null {
  if (auth.isAnonymous || !auth.user || !auth.email) return null;
  if (!(auth.user.email_confirmed_at || auth.user.confirmed_at)) return null;
  return isValidDigestEmail(auth.email) ? auth.email.trim().toLowerCase() : null;
}

/** True when the cron would send this row's digest: opted in, and stored for
 *  the account's confirmed address (compared case-insensitively, as the cron
 *  does). */
export function digestWillSend(
  digest: SavedSearchDigest | undefined,
  accountEmail: string | null,
): boolean {
  return !!digest?.optIn
    && !!accountEmail
    && digest.email.trim().toLowerCase() === accountEmail.trim().toLowerCase();
}

/** Digest columns are read separately from listSavedSearches so an
 *  unapplied migration 013 degrades to "digest UI hidden" instead of
 *  breaking the whole saved-searches list (same missing-relation
 *  degradation as lib/match-feedback.ts). Returns null when the columns
 *  don't exist yet (or the user is signed out) — callers hide the digest
 *  UI on null. */
export async function listSavedSearchDigests(): Promise<Map<string, SavedSearchDigest> | null> {
  const deviceId = await getDeviceId();
  if (!deviceId) return null;

  const { data, error } = await supabase
    .from('saved_searches')
    .select('id, digest_email, digest_opt_in, last_digest_sent_at, digest_unsubscribed_at')
    .eq('device_id', deviceId);

  if (error || !data) {
    if (error && !error.message?.toLowerCase().includes('does not exist')) {
      console.warn('[ofe] listSavedSearchDigests failed:', error.message);
    }
    return null;
  }

  return new Map(
    (data as Array<{
      id: string;
      digest_email: string | null;
      digest_opt_in: boolean | null;
      last_digest_sent_at?: string | null;
      digest_unsubscribed_at?: string | null;
    }>).map((r) => [r.id, {
      email: r.digest_email ?? '',
      optIn: !!r.digest_opt_in,
      lastSentAt: r.last_digest_sent_at ?? null,
      unsubscribedAt: r.digest_unsubscribed_at ?? null,
    }]),
  );
}

export async function setSavedSearchDigest(
  id: string,
  digest: SavedSearchDigest,
): Promise<boolean> {
  const deviceId = await getDeviceId();
  if (!deviceId) return false;

  const email = digest.email.trim().toLowerCase();
  // Opt-in is only ever stored alongside a valid address — the form
  // validates first, this is the belt-and-suspenders for direct callers.
  const optIn = digest.optIn && isValidDigestEmail(email);

  const row: Record<string, unknown> = {
    digest_email: email || null,
    digest_opt_in: optIn,
  };
  if (optIn) {
    // Re-opting-in is an explicit user action: clear the unsubscribe stamp
    // so the cron's digest_unsubscribed_at=is.null filter picks the row up.
    row.digest_unsubscribed_at = null;
  }

  const { error } = await supabase
    .from('saved_searches')
    .update(row)
    .eq('device_id', deviceId)
    .eq('id', id);

  if (error) {
    if (!error.message?.toLowerCase().includes('does not exist')) {
      console.warn('[ofe] setSavedSearchDigest failed:', error.message);
    }
    return false;
  }
  return true;
}

export async function markSavedSearchSeen(id: string): Promise<boolean> {
  if (!id) return false;
  const deviceId = await getDeviceId();
  if (!deviceId) return false;

  const { error } = await supabase
    .from('saved_searches')
    .update({ new_match_ids: [] })
    .eq('device_id', deviceId)
    .eq('id', id);

  if (error) {
    console.warn('[ofe] markSavedSearchSeen failed:', error.message);
    return false;
  }
  return true;
}

// URL serialisation for the "Apply saved search" flow: produces a /results
// URL whose query string matches the params /results writes back to history
// when filters change. Keep keys in sync with the writer in
// app/results/use-results-url.ts (type/topic/paid/intl/source/loc/dl/min/scope/prof/sort/q/tab) —
// any drift here means saved searches won't roundtrip cleanly through the
// existing URL-driven state init.
//
// opts.highlight and opts.savedSearchId are both intentionally excluded
// from /results' URL writer (see useResultsUrlSync) so they self-clear on
// the first filter change. /results reads each once at mount via
// useHighlightSet and useSavedSearchAck respectively.
export function savedSearchToUrl(
  s: {
    query: string;
    filters: SavedSearchFilters;
    sort_by: SortBy;
    tab: string;
  },
  opts?: { highlight?: string[]; savedSearchId?: string },
): string {
  const params = new URLSearchParams();
  // R69-A: omit-sentinel moved from 'all' → 'high_priority' in lock-step with
  // app/results/use-results-url.ts. Saved searches with tab='all' (the historic
  // implicit default, still the default for `saveSearch()` input) now emit
  // ?tab=all so the reader stays on 'all' instead of falling through to the
  // new 'high_priority' default.
  if (s.tab && s.tab !== 'high_priority') params.set('tab', s.tab);
  if (s.query) params.set('q', s.query);
  if (s.filters.paid) params.set('paid', s.filters.paid);
  if (s.filters.intl) params.set('intl', s.filters.intl);
  if (s.filters.source) params.set('source', s.filters.source);
  if (s.filters.opportunityType) params.set('type', s.filters.opportunityType);
  if (s.filters.researchTopic) params.set('topic', s.filters.researchTopic);
  if (s.filters.allProfessors) params.set('prof', 'all');
  if (s.filters.onCampus) params.set('loc', s.filters.onCampus);
  if (s.filters.deadline) params.set('dl', s.filters.deadline);
  if (s.filters.minScore > 0) params.set('min', String(s.filters.minScore));
  if (s.filters.scope) params.set('scope', s.filters.scope);
  if (s.sort_by && s.sort_by !== 'score') params.set('sort', s.sort_by);
  if (opts?.highlight && opts.highlight.length > 0) {
    params.set('highlight', opts.highlight.join(','));
  }
  if (opts?.savedSearchId) {
    params.set('savedSearchId', opts.savedSearchId);
  }
  const qs = params.toString();
  return qs ? `/results?${qs}` : '/results';
}
