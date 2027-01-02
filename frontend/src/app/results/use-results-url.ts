'use client';

import { useEffect } from 'react';
import type { ReadonlyURLSearchParams } from 'next/navigation';
import { resultSessionUrl } from '@/lib/result-session';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import { RESULT_TYPES } from '../home/types';
import { DEFAULT_FILTERS, type Filters, type SortKey, type Tab } from './types';

// Pure reader for the URL → initial-state hydration that runs once on mount
// of /results. Keys MUST stay in sync with the writer below AND with
// lib/saved-searches.ts:savedSearchToUrl — that helper builds the URL the
// /favorites "Apply saved search" link points back to.
//
// R69-A: default tab is 'high_priority' (was 'all'). Rationale: the "All" tab
// dilutes the user's high-signal matches with mid/low-fit results — first-time
// visitors saw Math fellowships before their top CS/CV picks. "High Priority"
// (bucket === 'high_priority') is what they actually came for. URL omit
// sentinel moves in lock-step: `?tab=high_priority` is omitted, every other
// tab (including the explicit 'all') round-trips through the URL so deep
// links, saved searches, and bookmarks stay deterministic.
export function readInitialFiltersFromUrl(
  searchParams: URLSearchParams | ReadonlyURLSearchParams,
): {
  activeTab: Tab;
  searchQuery: string;
  filters: Filters;
  sortBy: SortKey;
} {
  const allow = <T extends string>(
    raw: string | null,
    values: readonly T[],
    fallback: T,
  ): T => (raw !== null && values.includes(raw as T) ? raw as T : fallback);
  const topic = searchParams.get('topic')?.trim().slice(0, 100);
  const opportunityType = RESULT_TYPES.find(type => type === searchParams.get('type'));
  const rawMinScore = Number(searchParams.get('min') || 0);
  const minScore = Number.isFinite(rawMinScore)
    ? Math.min(100, Math.max(0, Math.trunc(rawMinScore)))
    : 0;

  return {
    activeTab: allow<Tab>(
      searchParams.get('tab'),
      ['all', 'high_priority', 'good_match', 'reach', 'starred'],
      'high_priority',
    ),
    searchQuery: (searchParams.get('q') || '').slice(0, 200),
    filters: {
      ...(opportunityType && { opportunityType }),
      ...(topic && { researchTopic: topic }),
      ...(searchParams.get('prof') === 'all' && { allProfessors: true }),
      paid: allow(searchParams.get('paid'), ['', 'yes', 'no'], ''),
      intl: allow(searchParams.get('intl'), ['', 'yes', 'no'], ''),
      source: (searchParams.get('source') || '').slice(0, 100),
      onCampus: allow(searchParams.get('loc'), ['', 'yes', 'no'], ''),
      deadline: allow(
        searchParams.get('dl'),
        ['', 'rolling', '7', '14', '30', 'passed'],
        '',
      ),
      minScore,
      scope: allow(searchParams.get('scope'), ['', 'campus', 'open'], ''),
    },
    sortBy: allow<SortKey>(
      searchParams.get('sort'),
      ['score', 'deadline', 'newest'],
      'score',
    ),
  };
}

// Which AI-refine state a page load should use, from the three inputs that can
// carry one. Pure, so the precedence is testable without a browser.
//
//   urlPin      — ?ai=1 / ?ai=0, or null when the URL says nothing. A share
//                 link has to reproduce what the sender saw.
//   prefExists  — TRI-state from useHasLocalStorageKey: `undefined` means local
//                 ownership is not confirmed yet, which is NOT "no preference".
//   prefValue   — the stored preference, JSON-decoded.
//
// Deterministic matching is the product default. AI refine is a paid,
// user-triggered enhancement: an absent or malformed preference must never be
// promoted into consent. The URL may carry an explicit choice for a shared
// result, and a stored `1` records the user's own prior opt-in.
//
// An UNREADABLE preference resolves to off, not on. Ownership is established
// asynchronously (supabase.ts's ensureAnonSession), so the first render
// genuinely cannot read it, and treating that as "nothing stored" would spend
// against a student who had already opted out.
export function resolveSemanticRerank(
  urlPin: boolean | null,
  prefExists: boolean | undefined,
  prefValue: string | null,
  enabled: boolean = RELEASE_SCOPE.matchAiRefine,
): boolean {
  if (!enabled) return false;
  if (urlPin !== null) return urlPin;
  if (prefExists === undefined) return false;
  if (!prefExists) return false;
  return prefValue === '1';
}

/** ?ai=1 / ?ai=0, or null when the URL expresses no opinion. */
export function readSemanticRerankUrlPin(
  searchParams: URLSearchParams | ReadonlyURLSearchParams,
  enabled: boolean = RELEASE_SCOPE.matchAiRefine,
): boolean | null {
  if (!enabled) return null;
  const p = searchParams.get('ai');
  if (p === '1') return true;
  if (p === '0') return false;
  return null;
}

export interface ResultsUrlState {
  activeTab: Tab;
  /** The student named this tab. High Priority is then written out: without it
   *  a reload opens the tab the list would choose, which is not High Priority
   *  while that tab is empty. */
  tabChosen?: boolean;
  debouncedQuery: string;
  filters: Filters;
  sortBy: SortKey;
  semanticRerank: boolean;
  semanticSettled: boolean;
}

/** Public filters only; no session, cursor, owner or viewed state is shareable. */
export function buildResultsUrl(state: ResultsUrlState): string {
  const { activeTab, tabChosen, debouncedQuery, filters, sortBy, semanticRerank, semanticSettled } = state;
  const params = new URLSearchParams();
  // R69-A: omit-sentinel is 'high_priority' (the new default). Every other
  // tab — including 'all' — must round-trip through the URL so /favorites
  // "Apply saved search" deep links land on the tab the user saved.
  if (tabChosen || activeTab !== 'high_priority') params.set('tab', activeTab);
  if (debouncedQuery) params.set('q', debouncedQuery);
  if (filters.paid) params.set('paid', filters.paid);
  if (filters.intl) params.set('intl', filters.intl);
  if (filters.source) params.set('source', filters.source);
  if (filters.opportunityType) params.set('type', filters.opportunityType);
  if (filters.researchTopic) params.set('topic', filters.researchTopic);
  if (filters.allProfessors) params.set('prof', 'all');
  if (filters.onCampus) params.set('loc', filters.onCampus);
  if (filters.deadline) params.set('dl', filters.deadline);
  if (filters.minScore > 0) params.set('min', String(filters.minScore));
  if (filters.scope) params.set('scope', filters.scope);
  if (sortBy !== 'score') params.set('sort', sortBy);
  // Only an accepted AI-refine release may serialize its state into a
  // shareable URL, and only once that state is real. Writing during the
  // unreadable window would stamp ?ai=0 into the address bar and turn a
  // transient "we cannot see the preference yet" into an explicit opt-out
  // that survives the next reload as a pin.
  if (RELEASE_SCOPE.matchAiRefine && semanticSettled) {
    params.set('ai', semanticRerank ? '1' : '0');
  }
  const qs = params.toString();
  return qs ? `/results?${qs}` : '/results';
}

export function useResultsUrlSync(state: ResultsUrlState & { sessionId?: string | null; enabled?: boolean }): void {
  const { activeTab, tabChosen, debouncedQuery, filters, sortBy, semanticRerank, semanticSettled, sessionId, enabled = true } = state;
  useEffect(() => {
    // A retained editor without a live profile may stay mounted, but its
    // outgoing Results state must not compete with the host's navigation.
    if (!enabled) return;
    const publicUrl = buildResultsUrl({ activeTab, tabChosen, debouncedQuery, filters, sortBy, semanticRerank, semanticSettled });
    const newUrl = sessionId ? resultSessionUrl(publicUrl, sessionId) : publicUrl;
    // Next owns fields in history.state; preserve them on filter-only changes.
    window.history.replaceState(window.history.state, '', newUrl);
  }, [activeTab, tabChosen, debouncedQuery, filters, sortBy, semanticRerank, semanticSettled, sessionId, enabled]);
}

export { DEFAULT_FILTERS };
