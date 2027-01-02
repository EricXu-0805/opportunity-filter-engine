'use client';

import { useCallback, useEffect, useLayoutEffect, useMemo, useReducer, useRef, useState, Suspense } from 'react';
import dynamic from 'next/dynamic';
import { useRouter, useSearchParams } from 'next/navigation';
import { AlertCircle, ArrowLeft } from 'lucide-react';

import StorageStatusBanner from '@/components/StorageStatusBanner';
import { KeyboardHelpDialog } from '@/components/KeyboardHelpDialog';
import { useDebounce } from '@/lib/use-debounce';
import { useLoadingNarrative } from '@/lib/use-loading-narrative';
import {
  useHasLocalStorageKey,
  useLocalStorageJSON,
  writeLocalStorageJSON,
} from '@/lib/use-local-storage-json';
import { captureOwnerToken, isOwnerTokenValid, isTokenOwnerStillCurrent, OwnerMismatchError, type OwnerToken } from '@/lib/identity-owner';

import type { Opportunity, ProfileData } from '@/lib/types';
import { downloadCSV } from '@/lib/csv-export';
import { matchesToCSV, modelReads } from '@/lib/match-utils';
import { targetPosture } from '@/lib/target-truth';
import {
  ApiError,
  getMatchView,
  type MatchViewRequestState,
} from '@/lib/api';
import { isTrustedMatchViewPage } from '@/lib/match-cache';
import {
  parsePresetsArray,
  removePreset,
  savePresets,
  upsertPreset,
  type FilterPreset,
} from '@/lib/filter-presets';
import {
  confirmedAccountEmail,
  listSavedSearchDigests,
  saveSearch,
  setSavedSearchDigest,
  type SavedSearchDigest,
} from '@/lib/saved-searches';
import {
  getMatchFeedback,
  setMatchFeedback,
  type MatchFeedbackContext,
  type MatchVerdict,
} from '@/lib/match-feedback';
import { mergeHydratedFeedback } from './feedback-hydration';
import { homeSchoolOf } from '@/lib/discovery-scope';
import { useSchoolFreshness } from '@/lib/school-freshness';
import { bySlug } from '@/lib/schools';
import type { MatchResult } from '@/lib/types';
import { STORAGE_KEYS } from '@/lib/storage-keys';
import { RELEASE_SCOPE } from '@/lib/release-scope';
import { RESULT_TYPES, selectedSeekingTypes, type ResultType } from '@/app/home/types';
import {
  getAuthState,
  type InteractionType,
} from '@/lib/supabase';
import { useAuthModal } from '@/lib/auth-modal-context';
import { useT } from '@/i18n/client';

import { EmptyState } from './EmptyState';
import { favoriteExportView, favoriteRowsForTab } from './export-view';
import { suggestInterests } from '@/lib/interest-suggestions';
import { FilterRail, FilterToolbar } from './FilterRail';
import { HowListIsBuilt } from './HowListIsBuilt';
import { MatchList } from './MatchList';
import { ResultsHeader } from './ResultsHeader';
import { ResultsSearch } from './ResultsSearch';
import { ResultsTabs } from './ResultsTabs';
import { ProfileCompletenessHint } from './ProfileCompletenessHint';
import { SaveSearchDialog } from './SaveSearchDialog';
import { SkeletonCard } from './SkeletonCard';
import { TopicPicks } from './TopicPicks';
import { TypePills } from './TypePills';
import {
  DEFAULT_FILTERS,
  migrateProfile,
  sourceLabel,
  deadlineFilterLabel,
  type Filters,
  type LegacyProfileShape,
  type SortKey,
  type Tab,
  noMatchCarriesADeadline,
} from './types';
import {
  buildResultsUrl,
  readInitialFiltersFromUrl,
  readSemanticRerankUrlPin,
  resolveSemanticRerank,
  useResultsUrlSync,
} from './use-results-url';
import { useHighlightSet } from './use-highlight-set';
import { useSavedSearchAck } from './use-saved-search-ack';
import { useResultsData } from './use-results-data';
import { useResultsSession } from './use-results-session';
import { useResultModalHistory, type ModalCloseRequest } from './use-result-modal-history';
import { resultRequestKey, type ResultCursorState, RESULT_SESSION_PARAM } from '@/lib/result-session';
import { useProfileRefresh } from '@/lib/use-profile-refresh';
import ProfileRefreshBanner from '@/components/ProfileRefreshBanner';
import { useAcceptedProfileView, useResultsProfileEdit } from './use-results-profile-view';
import { useResultsInteractions } from './use-results-interactions';
import { useResultsKeyboardNav } from './use-results-keyboard-nav';

const ColdEmailModal = dynamic(() => import('@/components/CheckedColdEmailModal'), {
  ssr: false,
});

const ResumeWorkspaceModal = dynamic(() => import('@/components/ResumeWorkspaceModal'), { ssr: false });

interface WritingSession {
  kind: 'email' | 'resume';
  opportunity: Opportunity;
  profile: ProfileData;
  owner: OwnerToken;
  ownerScopeKey: string | null;
  identityGeneration: number;
}

const PAGE_SIZE = 50;
const PILL_ORDER: ResultType[] = ['research', 'professor', 'summer_program', 'internship', 'research_posting'];
const EMPTY_VIEW_COUNTS: Record<Tab, number> = {
  all: 0,
  high_priority: 0,
  good_match: 0,
  reach: 0,
  starred: 0,
};

function localIsoDate(now = new Date()): string {
  const year = now.getFullYear();
  const month = String(now.getMonth() + 1).padStart(2, '0');
  const day = String(now.getDate()).padStart(2, '0');
  return `${year}-${month}-${day}`;
}

export default function ResultsPage() {
  return (
    <Suspense fallback={<ResultsLoading />}>
      <ResultsContent />
    </Suspense>
  );
}

function ResultsLoading() {
  return (
    <div className="max-w-5xl mx-auto px-4 sm:px-6 lg:px-8 pt-4 pb-10">
      <div className="mb-4">
        <div className="skeleton h-9 w-64 mb-2" />
        <div className="skeleton h-5 w-48" />
      </div>
      <div className="grid grid-cols-1 gap-2">
        {Array.from({ length: 6 }).map((_, i) => (
          <SkeletonCard key={i} />
        ))}
      </div>
    </div>
  );
}

function ResultsContent() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const { t, locale } = useT();
  // Asked for on arrival, not when the list paints: the line is shown with a
  // page of results only if the answer is already here (ResultsSchoolFreshness).
  const schoolFreshness = useSchoolFreshness();
  // R66: openAuthModal is renamed locally to avoid shadowing the email
  // modal's own "open" state names elsewhere in this large component.
  const { openModal: openAuthModal } = useAuthModal();

  const rawStoredProfile = useLocalStorageJSON<LegacyProfileShape>(STORAGE_KEYS.PROFILE);
  // The document this page renders AND the snapshot a write from it carries,
  // as ONE value committed in one step (see use-results-profile-view).
  const {
    accepted: { profile, view },
    accept: acceptProfileView,
    acceptHydration,
    clear: clearProfileView,
  } = useAcceptedProfileView();
  const hasStoredProfile = useHasLocalStorageKey(STORAGE_KEYS.PROFILE);
  // The key can disappear before the accepting effect publishes a null view.
  // Never use that one-render-old view as current material or for a new action.
  const profileAvailable = hasStoredProfile !== false && profile !== null;

  const initialUrl = useMemo(() => readInitialFiltersFromUrl(searchParams), [searchParams]);
  // The tab somebody named, in the address or by hand, and failing that the
  // one the first list settles on (see below handleTabChange).
  const [chosenTab, setActiveTab] = useState<Tab | null>(() => (searchParams.get('tab') === null ? null : initialUrl.activeTab));
  const [openingTab, setOpeningTab] = useState<Tab | null>(null);
  // It was settled on the rules' list, and the model's may have more to open on.
  const [openingMayChange, setOpeningMayChange] = useState(false);
  const activeTab = chosenTab ?? openingTab ?? 'high_priority';
  const [searchQuery, setSearchQuery] = useState(initialUrl.searchQuery);
  const debouncedQuery = useDebounce(searchQuery, 250);
  const [filters, setFilters] = useState<Filters>(initialUrl.filters);
  const [sortBy, setSortBy] = useState<SortKey>(initialUrl.sortBy);
  // Derived, not pinned in state. The stored preference is unreadable on the
  // first render — a useState initializer would freeze that "unreadable" into
  // an off for the whole visit, and the on-by-default would never reach anyone.
  // These two hooks resettle right after it (and when the toggle below writes),
  // so the value follows.
  const [semanticUrlPin, setSemanticUrlPin] = useState<boolean | null>(() =>
    readSemanticRerankUrlPin(searchParams),
  );
  const semanticPrefExists = useHasLocalStorageKey(STORAGE_KEYS.SEMANTIC_RERANK);
  const semanticPrefValue = useLocalStorageJSON<string>(STORAGE_KEYS.SEMANTIC_RERANK);
  const semanticRerank = useMemo(
    () => resolveSemanticRerank(semanticUrlPin, semanticPrefExists, semanticPrefValue),
    [semanticUrlPin, semanticPrefExists, semanticPrefValue],
  );
  // A browser that refuses storage answers `undefined` forever (Safari private
  // mode, a blocked third-party context), so waiting on it unconditionally
  // would spin a skeleton for the whole visit. Bound the wait and proceed with
  // whatever is known — resolveSemanticRerank reads an unknown preference as
  // off, so the student gets the deterministic list rather than a spinner.
  const [semanticSettleTimedOut, setSemanticSettleTimedOut] = useState(false);
  useEffect(() => {
    if (semanticPrefExists !== undefined) return;
    const timer = setTimeout(() => setSemanticSettleTimedOut(true), 1500);
    return () => clearTimeout(timer);
  }, [semanticPrefExists]);
  const semanticSettled = semanticUrlPin !== null
    || semanticPrefExists !== undefined
    || semanticSettleTimedOut;
  const urlState = { activeTab, tabChosen: chosenTab !== null, debouncedQuery, filters, sortBy, semanticRerank, semanticSettled };
  const [arrivalSessionId] = useState(() => searchParams.get(RESULT_SESSION_PARAM));

  const highlightSet = useHighlightSet(searchParams);
  useSavedSearchAck(searchParams, highlightSet);

  const [showDismissed, setShowDismissed] = useState(false);
  const [page, setPage] = useState(1);
  const presets = useLocalStorageJSON<unknown, FilterPreset[]>(
    STORAGE_KEYS.FILTER_PRESETS,
    parsePresetsArray,
  );
  const [activePresetId, setActivePresetId] = useState<string | null>(null);

  // The editor belongs to an owner and a target, not a result row. A rematch
  // can remove every card without discarding the student's unsaved writing.
  const [writingSession, setWritingSession] = useState<WritingSession | null>(null);
  const resumeCloseRequest = useRef<ModalCloseRequest | null>(null);
  const registerResumeCloseRequest = useCallback((request: ModalCloseRequest | null) => {
    resumeCloseRequest.current = request;
  }, []);
  const closeWritingSession = useCallback(() => setWritingSession(null), []);

  // Close (never leave open) the recipient modal on a REAL identity switch —
  // it can trigger a write, and a U1-opened modal must not be left able to
  // present or confirm-send against U2's identity. Also resets pagination:
  // the private filter set (favorite_ids/dismissed_ids, below) is about to
  // change out from under whatever page the user was on.
  // The controls that edit the profile are declared below (they need the data
  // hook's setter), but the identity transition has to reach them. Held in a
  // ref rather than reordered: the transition can only fire after mount, so
  // the effect that fills this has always run by then.
  const clearProfileEditsRef = useRef<() => void>(() => {});
  // Same shape for the match-accuracy thumbs, declared further down.
  const clearFeedbackRef = useRef<() => void>(() => {});
  // And for the ranked list itself. The data hook nulls it only when a NEW
  // request starts, and no request starts while the profile is being
  // re-accepted for the next account — so U1's rows, scores and per-profile
  // explanations stayed on U2's screen for that whole window, remounted to
  // look like U2's fresh list.
  const clearDataRef = useRef<() => void>(() => {});
  const clearResultSessionRef = useRef<() => void>(() => {});
  // A dialog U1 was filling in must not survive into U2's session: the name
  // and digest e-mail typed by one account would be filed onto a row the
  // INSERT creates for the other. Same treatment as the e-mail modal.
  const [saveDialogOpen, setSaveDialogOpen] = useState(false);
  const handleIdentityChange = useCallback(() => {
    setWritingSession(null);
    setSaveDialogOpen(false);
    // SYNCHRONOUSLY, in the transition itself — not in a passive effect keyed
    // on identityGeneration, which runs after paint and would leave U1's
    // document on screen and its view actionable for a full render.
    clearProfileView();
    clearProfileEditsRef.current();
    clearFeedbackRef.current();
    clearDataRef.current();
    clearResultSessionRef.current();
    setOpeningTab(null);
    setPage(1);
  }, [clearProfileView]);
  const {
    favs,
    interactions,
    noteContactConfirmed,
    ownerReady,
    identityGeneration,
    ownerScopeKey,
    favoritesLoadError,
    retryFavoritesLoad,
    interactionsLoading,
    interactionsError,
    favSaveErrors,
    trackSaveErrors,
    pendingFavIds,
    pendingTrackIds,
    handleToggleFav: handleToggleFavRaw,
    handleTrackInteraction: handleTrackInteractionRaw,
    retryFavSave,
    retryTrackSave,
    retryInteractionsLoad,
  } = useResultsInteractions(handleIdentityChange);
  const profileRefresh = useProfileRefresh(ownerReady, acceptHydration);

  // Page-level wrappers: preserve the pre-extraction "jump back to page 1"
  // semantics on every favorite/status mutation attempt — the filtered list
  // (favorite_ids/dismissed_ids feed matchView below) can shrink out from
  // under a later page. Reset happens synchronously at click time, same as
  // before, not gated on whether the hook's own guards let the write proceed.
  const handleToggleFav = useCallback((oppId: string) => {
    setPage(1);
    return handleToggleFavRaw(oppId);
  }, [handleToggleFavRaw]);
  const handleTrackInteraction = useCallback((oppId: string, type: InteractionType) => {
    setPage(1);
    return handleTrackInteractionRaw(oppId, type);
  }, [handleTrackInteractionRaw]);

  useEffect(() => {
    // Re-accepted only when this page genuinely gets a new snapshot: its
    // stored profile changed, or the identity did.
    acceptProfileView();
  }, [rawStoredProfile, identityGeneration, acceptProfileView]);

  const homeSchool = homeSchoolOf(profile);
  const viewToday = useMemo(() => localIsoDate(), []);
  const favoriteIds = useMemo(() => [...favs].sort(), [favs]);
  const dismissedIds = useMemo(
    () => [...interactions.entries()]
      .filter(([, value]) => value === 'dismissed')
      .map(([id]) => id)
      .sort(),
    [interactions],
  );
  const matchView = useMemo<MatchViewRequestState>(() => ({
    tab: activeTab,
    search_query: debouncedQuery,
    paid: filters.paid,
    intl: filters.intl,
    source: filters.source,
    ...(filters.opportunityType && { opportunity_type: filters.opportunityType }),
    ...(filters.researchTopic && { research_topic: filters.researchTopic }),
    ...(!filters.allProfessors && { professors: 'on_topic' as const }),
    on_campus: filters.onCampus,
    deadline: filters.deadline,
    min_score: filters.minScore,
    scope: filters.scope,
    sort_by: sortBy,
    show_dismissed: showDismissed,
    favorite_ids: favoriteIds,
    dismissed_ids: dismissedIds,
    today: viewToday,
  }), [
    activeTab,
    debouncedQuery,
    filters,
    sortBy,
    showDismissed,
    favoriteIds,
    dismissedIds,
    viewToday,
  ]);
  // Back to a list that had opened on this tab by itself: the address names the
  // tab, and the student did not.
  const onOpenedByItself = useCallback(() => {
    setActiveTab(null);
    setOpeningTab(initialUrl.activeTab);
    setOpeningMayChange(true);
  }, [initialUrl.activeTab]);
  const resultSession = useResultsSession({
    openedByItself: chosenTab === null, onOpenedByItself,
    arrivalId: arrivalSessionId, profile: profileAvailable ? profile : null, semantic: semanticRerank, view: matchView,
    ready: ownerReady && !interactionsLoading && !interactionsError && !favoritesLoadError && semanticSettled,
    failed: interactionsError || favoritesLoadError,
    publicUrl: buildResultsUrl(urlState), page, setPage, setShowDismissed,
  });
  useLayoutEffect(() => { clearResultSessionRef.current = resultSession.resetForIdentity; }, [resultSession.resetForIdentity]);
  useResultsUrlSync({ ...urlState, sessionId: resultSession.sessionId, enabled: profileAvailable, locale });
  const writingOwnerCurrent = !!writingSession
    && writingSession.ownerScopeKey === ownerScopeKey
    && writingSession.identityGeneration === identityGeneration
    && isOwnerTokenValid(writingSession.owner, writingSession.owner.uid)
    && writingSession.owner.generation === captureOwnerToken().generation;
  const requestWritingClose = useCallback(() => {
    if (writingSession?.kind === 'resume' && resumeCloseRequest.current) {
      return resumeCloseRequest.current();
    }
    closeWritingSession();
    return true;
  }, [writingSession?.kind, closeWritingSession]);
  useResultModalHistory(writingOwnerCurrent, closeWritingSession, ownerScopeKey, requestWritingClose, {
    returnToResultsOnClose: profileAvailable,
  });

  const [validatedWritingView, setValidatedWritingView] = useState<{ key: string; page: number; owner: ReturnType<typeof captureOwnerToken> } | null>(null);
  const onResultValidated = resultSession.onValidated;
  const acceptResultPage = useCallback((state: ResultCursorState, origin: ReturnType<typeof captureOwnerToken>) => {
    if (!isOwnerTokenValid(origin, origin.uid)) return;
    onResultValidated(state, origin);
    setValidatedWritingView((previous) => previous?.key === state.requestKey && previous.page === state.page && isOwnerTokenValid(previous.owner, previous.owner.uid)
      ? previous : { key: state.requestKey, page: state.page, owner: origin });
  }, [onResultValidated]);
  const writingRequestKey = profileAvailable && profile ? resultRequestKey(profile, semanticRerank, matchView) : '';
  const writingViewCurrent = validatedWritingView?.key === writingRequestKey && validatedWritingView?.page === page
    && isOwnerTokenValid(validatedWritingView.owner, validatedWritingView.owner.uid);
  const {
    data,
    setData,
    loading,
    error,
    errorCode,
    showSlowHint,
    showCrossSchoolHint,
    paginationReady,
    refining,
    refinedWaiting,
    showRefined,
    refined,
  } = useResultsData(
    profileAvailable ? profile : null,
    semanticRerank,
    matchView,
    page,
    t,
    semanticSettled && resultSession.settled,
    // A dead cursor is dropped by the hook; returning to page 1 is the page's
    // own job, since it owns `page`.
    resultSession.cursorExpired,
    { owner: view?.token ?? null, restore: resultSession.restore, onValidated: acceptResultPage },
  );

  // Examples for the input. A student may enter any tag in the full results.
  const topicSuggestions = useMemo(() => {
    const labels = new Map<string, string>();
    const keywords = (data?.results ?? []).flatMap(row => row.opportunity?.keywords ?? []);
    for (const value of [...keywords, ...suggestInterests(profile?.major, profile?.college)]) {
      if (typeof value !== 'string') continue;
      const label = value.trim();
      if (label && label !== '[email redacted]' && label.length <= 100 && !labels.has(label.toLowerCase())) {
        labels.set(label.toLowerCase(), label);
      }
    }
    return [...labels.values()];
  }, [data?.results, profile?.major, profile?.college]);

  // Counted facets cover the complete snapshot, including later pages.
  const sourceOptions = useMemo<Array<[string, string]>>(() => [
    ['', t('results.filters.sourceAll')],
    ...(data?.source_facets ?? []).map(
      ({ source }) => [source, sourceLabel(source, t)] as [string, string],
    ),
  ], [data?.source_facets, t]);

  // Same rule as sourceOptions, applied to the one facet that was ignoring it.
  // The undated chip selects on `is_rolling`; every other value reads
  // `deadline`, which 786 of 789 records had already let expire — so on
  // 2026-08-14 the three day-windows returned zero rows each and "passed"
  // returned 786. Render each chip only when the server counted something it
  // would return.
  //
  // Its LABEL says "No deadline listed", not "Rolling — apply anytime", and
  // that is not cosmetic. `is_rolling` is a blanket collector default written
  // whenever a scrape found no date (campus_graph.py, simplify_internships.py
  // and ucb_campus.py all set the literal True): 6,690 non-faculty records
  // carry it and 58 have the scraped `deadline_note` evidence that
  // noDeadlineKind requires before any surface may say "rolling". Two testers
  // walking production picked the chip and were shown programs whose own
  // pages publish a deadline — Northwestern SynBREU, whose cohort was already
  // formed, and UIUC PRIMO. What the chip actually selects is records we
  // found no deadline for, and now that is what it says.
  const deadlineOptions = useMemo<Array<[string, string]>>(() => {
    const facets = data?.deadline_facets ?? {};
    const options: Array<[string, string]> = [
      ['', deadlineFilterLabel('', t)],
      ['rolling', deadlineFilterLabel('rolling', t)],
      ...(['7', '14', '30', 'passed'] as const)
        .filter((value) => (facets[value] ?? 0) > 0)
        .map((value) => [value, deadlineFilterLabel(value, t)] as [string, string]),
    ];
    // A value can outlive its rows — shared URLs and saved presets both carry
    // one. Dropping it from the list would leave the select showing a filter
    // the person cannot see or clear, and an empty page with no explanation.
    if (filters.deadline && !options.some(([value]) => value === filters.deadline)) {
      options.push([filters.deadline, deadlineFilterLabel(filters.deadline, t)]);
    }
    return options;
  }, [data?.deadline_facets, filters.deadline, t]);

  const homeSchoolEntry = bySlug(homeSchool);
  const hasCampusCoverage = homeSchoolEntry?.coverage.campusOpportunities !== 'pending';
  const scopeOptions = useMemo<Array<[string, string]>>(() => {
    if (!data?.scope_available) return [];
    return [
      ['', t('results.filters.scopeAll')],
      ...(hasCampusCoverage
        ? [['campus', t('results.filters.scopeMySchool')] as [string, string]]
        : []),
      ['open', t('results.filters.scopeOpen')],
    ];
  }, [data?.scope_available, t, hasCampusCoverage]);
  // A control that replaces the list leaves the page with it. The list asks
  // for the keyboard focus when it is back.
  const panelFocus = useRef(false);
  const resultsPanelRef = useRef<HTMLDivElement | null>(null);
  const attachResultsPanel = useCallback((panel: HTMLDivElement | null) => {
    // A list that is replaced at once, for the tab it opens on, hands it on.
    if (!panel && resultsPanelRef.current === document.activeElement) panelFocus.current = true;
    resultsPanelRef.current = panel;
    if (!panel || !panelFocus.current) return;
    panelFocus.current = false;
    if (document.activeElement === document.body) panel.focus({ preventScroll: true });
  }, []);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [notesOpen, setNotesOpen] = useState(false);
  // The notes leave the page while the list they describe loads, and took the
  // keyboard focus with them. The button pressed in them asks for it back when
  // it returns.
  const pressedNote = useRef<'citizens' | 'ai' | null>(null);
  const focusPressedNote = useCallback((note: 'citizens' | 'ai', button: HTMLButtonElement | null) => {
    if (!button || pressedNote.current !== note) return;
    pressedNote.current = null;
    if (document.activeElement === document.body) button.focus({ preventScroll: true });
  }, []);
  const citizensButtonRef = useCallback((button: HTMLButtonElement | null) => focusPressedNote('citizens', button), [focusPressedNote]);
  const aiButtonRef = useCallback((button: HTMLButtonElement | null) => focusPressedNote('ai', button), [focusPressedNote]);

  // Match-accuracy thumbs (Phase 9.6). Optimistic like favorites; the card
  // passes bucket + final_score along so the persisted row stays
  // interpretable after the scorer's weights change.
  const [feedback, setFeedback] = useState<Map<string, MatchVerdict>>(new Map());
  // Per-id mutation counters: a hydration response that raced a user's click
  // (fetch started before the click, resolved after) must not clobber the
  // newer verdict — mergeHydratedFeedback only applies ids whose version is
  // unchanged since the request was issued.
  const feedbackMutationVersions = useRef<Map<string, number>>(new Map());
  const handleFeedback = useCallback((
    oppId: string,
    verdict: MatchVerdict | null,
    context: MatchFeedbackContext,
  ) => {
    const token = captureOwnerToken();
    const version = (feedbackMutationVersions.current.get(oppId) ?? 0) + 1;
    feedbackMutationVersions.current.set(oppId, version);
    setFeedback(prev => {
      const next = new Map(prev);
      if (verdict) next.set(oppId, verdict);
      else next.delete(oppId);
      return next;
    });
    setMatchFeedback(oppId, verdict, context, token).catch((err: unknown) => {
      // Refused for the SAME account (this browser's storage is not confirmed
      // for it): the optimistic thumb describes a row that was never written.
      // Take it back unless a newer click on this card has since landed.
      // After a switch there is nothing to take back — the whole map was
      // cleared for the next account in the transition itself.
      if (!(err instanceof OwnerMismatchError) || !isTokenOwnerStillCurrent(token)) return;
      if (feedbackMutationVersions.current.get(oppId) !== version) return;
      setFeedback(prev => {
        const next = new Map(prev);
        next.delete(oppId);
        return next;
      });
    });
  }, []);

  useEffect(() => {
    if (hasStoredProfile === false && !writingOwnerCurrent) router.replace('/');
  }, [hasStoredProfile, writingOwnerCurrent, router]);

  const toggleSemantic = useCallback((next: boolean) => {
    // Release the arrival URL's pin: a student who followed a ?ai=0 share link
    // and then switched the AI step on means it for this visit. Where the
    // browser cannot keep the choice, it holds for this visit too.
    const kept = writeLocalStorageJSON(STORAGE_KEYS.SEMANTIC_RERANK, next ? '1' : '0', captureOwnerToken());
    setSemanticUrlPin(kept ? null : next);
    setPage(1);
  }, []);

  // Cross-school opt-in is a PROFILE field (the backend's scope filter reads
  // it), not a client-side facet: persist it like other profile edits
  // (localStorage + Supabase). writeLocalStorageJSON dispatches the synthetic
  // storage event that updates this page's own profile snapshot, and
  // useResultsData re-ranks under the new hashProfile key.
  //
  // Displayed FROM the same tuple the click writes against, so the value on
  // screen and the value in the payload cannot disagree.
  const includeCrossSchool = profile?.include_cross_school ?? false;
  const {
    busy: crossSchoolBusy,
    failed: crossSchoolFailed,
    save: saveCrossSchool,
    retry: retryCrossSchool,
    clear: clearCrossSchoolEdit,
  } = useResultsProfileEdit(view);
  // Topics for a student who gave none. What is picked outlives a change of tab.
  const [topicText, setTopicText] = useState('');
  const onTopicsSaved = useCallback(() => {
    setTopicText('');
    // The card leaves with the keyboard focus, and a second try brings no new
    // list to take it.
    if (document.activeElement === document.body) resultsPanelRef.current?.focus({ preventScroll: true });
  }, []);
  const {
    busy: topicsBusy,
    failed: topicsFailed,
    conflict: topicsConflict,
    save: saveTopics,
    retry: retryTopics,
    clear: clearTopicsEdit,
  } = useResultsProfileEdit(view, onTopicsSaved);
  // An edit made here changes the list as soon as this browser has it. The
  // account confirms it later, when the new list can be on screen already, so
  // the page gets ready for the list now and not then. New topics are a new
  // list, which opens as the first one did.
  const [sentEdit, setSentEdit] = useState<Partial<ProfileData> | null>(null);
  if (sentEdit && profile && (Object.keys(sentEdit) as Array<keyof ProfileData>).every((key) => profile[key] === sentEdit[key])) {
    setSentEdit(null);
    setData(null);
    setPage(1);
    if (sentEdit.research_interests) {
      setActiveTab(null);
      setOpeningTab(null);
    }
  }
  useEffect(() => {
    clearProfileEditsRef.current = () => {
      clearCrossSchoolEdit();
      clearTopicsEdit();
      setTopicText('');
      setSentEdit(null);
    };
  }, [clearCrossSchoolEdit, clearTopicsEdit]);
  useEffect(() => {
    clearDataRef.current = () => setData(null);
  }, [setData]);

  const paginated = useMemo(() => data?.results ?? [], [data?.results]);
  const shownSchools = useMemo(
    () => [...new Set(paginated.flatMap((match) => match.opportunity.school || []))],
    [paginated],
  );
  const filteredTotal = data?.filtered_total ?? 0;
  const totalPages = Math.ceil(filteredTotal / PAGE_SIZE);
  const effectivePage = Math.min(Math.max(1, page), Math.max(1, totalPages));
  const offTopicProfessors = data?.view_counts?.off_topic_professors ?? 0;
  const counts: Record<Tab, number> = data?.view_counts
    ? { ...EMPTY_VIEW_COUNTS, ...data.view_counts }
    : EMPTY_VIEW_COUNTS;
  // "All" holds the three tiers, so an empty tier can say that another has the match.
  const elsewhere = filteredTotal === 0 && activeTab !== 'all' && activeTab !== 'starred' ? counts.all : 0;

  // Hydrate saved verdicts for the cards currently on screen. Fetching per
  // visible page (instead of all 600+ result ids at once) keeps the
  // PostgREST `in=(...)` URL bounded; feedbackFetchedRef dedupes so paging
  // back and forth doesn't refetch ids we've already asked about.
  const feedbackFetchedRef = useRef<Set<string>>(new Set());
  // Bumped in the transition itself. The effect's own `cancelled` flag flips
  // only in its cleanup, i.e. after React commits the re-render — one task
  // later than the auth callback that cleared the map — so a U1 hydration
  // response landing in that gap would paint U1's verdicts into U2's map.
  const feedbackHydrationGenRef = useRef(0);
  useEffect(() => {
    clearFeedbackRef.current = () => {
      // U1's thumbs are U1's; the next account starts with none and asks the
      // server for its own. Fetched-id memory goes too, or the hydration
      // below would consider U2's cards already answered.
      setFeedback(new Map());
      feedbackFetchedRef.current.clear();
      feedbackMutationVersions.current.clear();
      feedbackHydrationGenRef.current += 1;
    };
  }, []);
  useEffect(() => {
    const ids = paginated
      .map(m => m.opportunity.id)
      .filter(id => !feedbackFetchedRef.current.has(id));
    if (ids.length === 0) return;
    const requestedVersions = new Map(
      ids.map(id => [id, feedbackMutationVersions.current.get(id) ?? 0]),
    );
    ids.forEach(id => feedbackFetchedRef.current.add(id));
    const generation = feedbackHydrationGenRef.current;
    let cancelled = false;
    getMatchFeedback(ids)
      .then((d) => {
        if (cancelled || generation !== feedbackHydrationGenRef.current || d.size === 0) return;
        setFeedback(prev => mergeHydratedFeedback(
          prev, d, requestedVersions, feedbackMutationVersions.current,
        ));
      })
      .catch(() => {});
    return () => { cancelled = true; };
    // identityGeneration: re-hydrate for the next account after the
    // transition cleared the fetched-id memory; the page's ids are unchanged.
  }, [paginated, identityGeneration]);

  const dismissedCount = useMemo(
    () => Array.from(interactions.values()).filter(v => v === 'dismissed').length,
    [interactions],
  );

  // Tab badges are complete-snapshot counts returned by /matches/view. They
  // remain exact even though this render holds only one bounded card page.

  const loadingPhase = useLoadingNarrative({
    loading,
    semanticRerank: semanticRerank && !!profile && modelReads(profile),
    opportunityCount: data?.total ?? 0,
    t,
  });

  const activeFilterCount =
    (filters.paid ? 1 : 0) +
    // 'no' adds programs only to an international student's list. Nobody else
    // has any hidden, so a link that carries it changes nothing for them.
    (filters.intl === 'yes' || (filters.intl === 'no' && profile?.is_international) ? 1 : 0) +
    (filters.source ? 1 : 0) +
    (filters.opportunityType ? 1 : 0) +
    (filters.researchTopic ? 1 : 0) +
    (filters.onCampus ? 1 : 0) +
    (filters.deadline ? 1 : 0) +
    (filters.minScore > 0 ? 1 : 0) +
    (filters.scope ? 1 : 0);

  // Not of a student who wants a wide mix, or while one looks for a name. This
  // browser can have topics that the account refused: then it asks again.
  const asksForTopics = !!profile && (topicsFailed || !profile.research_interests?.trim()) && !profile.exploring
    && activeTab !== 'starred' && page === 1 && !debouncedQuery;
  const selectedTypes = profile ? selectedSeekingTypes(profile) : [];
  const pillTypes = RESULT_TYPES.filter((type) => {
    if (type === filters.opportunityType) return true;
    if (type === 'professor') return selectedTypes.includes('research');
    if (type === 'research_posting') return (data?.view_counts?.research_postings ?? 0) > 0;
    // "research" is professors and postings together, for older links.
    return type !== 'research' && selectedTypes.includes(type);
  }).sort((a, b) => PILL_ORDER.indexOf(a) - PILL_ORDER.indexOf(b));

  const handleTabChange = useCallback((next: Tab) => {
    setPage(1);
    setActiveTab(next);
  }, []);
  // High Priority can be empty for a student who gave no interests, and Good
  // Match too where the school has no one in their field. The first list then
  // opens on the next label that has rows, once, and only if nobody named a
  // tab: the address did not, and no filter or search is what emptied it.
  if (chosenTab === null && data !== null && !loading
    && (openingTab === null || (openingMayChange && refined))) {
    const narrowed = !!debouncedQuery || activeFilterCount > 0;
    const first = narrowed
      ? openingTab
      : (['high_priority', 'good_match', 'reach'] as const).find((label) => counts[label] > 0);
    setOpeningTab(first ?? 'high_priority');
    setOpeningMayChange(!refined);
  }
  const handleSearchQueryChange = useCallback((next: string) => {
    setPage(1);
    setSearchQuery(next);
  }, []);
  const handleFiltersChange = useCallback((next: Filters) => {
    setPage(1);
    setFilters(next);
  }, []);
  const handleSortChange = useCallback((next: SortKey) => {
    setPage(1);
    setSortBy(next);
  }, []);
  const handleShowDismissedChange = useCallback((next: boolean) => {
    setPage(1);
    setShowDismissed(next);
  }, []);

  // Every page-level check openWritingSession makes before it opens an editor.
  // The cards disable Draft email and Renovate resume on this same value, so
  // neither click is live while it would be dropped. An open editor is not part
  // of it: its dialog already covers the list.
  const writingEntryReady = ownerReady && profileAvailable && !!profile
    && writingViewCurrent && !loading && !error;
  const openWritingSession = useCallback((kind: WritingSession['kind'], opportunityId: string) => {
    // Do not retarget an existing editor behind its unsaved-changes guard.
    // (`!profile` repeats a writingEntryReady check only to narrow the type.)
    if (writingOwnerCurrent || !writingEntryReady || !profile) return;
    const match = data?.results.find((m) => m.opportunity.id === opportunityId);
    if (!match || targetPosture(match.opportunity) !== 'actionable') return;
    setWritingSession({ kind, opportunity: match.opportunity, profile,
      owner: captureOwnerToken(), ownerScopeKey, identityGeneration });
  }, [writingOwnerCurrent, writingEntryReady, profile, data, ownerScopeKey, identityGeneration]);
  const openEmailModal = useCallback((id: string) => openWritingSession('email', id), [openWritingSession]);
  const openResumeModal = useCallback((id: string) => openWritingSession('resume', id), [openWritingSession]);

  // Keep the editing buffer mounted while separately withdrawing target
  // actions. Absence from this filtered page means unknown, not closed. Only
  // a current same-id actionable row can re-enable actions after a rematch.
  const currentWritingTarget = writingSession
    ? data?.results.find((m) => m.opportunity.id === writingSession.opportunity.id)?.opportunity
    : undefined;
  const writingTargetReady = writingOwnerCurrent && ownerReady && profileAvailable
    && writingViewCurrent && !loading && !error && !!currentWritingTarget
    && targetPosture(currentWritingTarget) === 'actionable';

  const [helpOpen, setHelpOpen] = useState(false);
  const [digestAvailable, setDigestAvailable] = useState(false);
  const [saveDialogAccountEmail, setSaveDialogAccountEmail] = useState<string | null>(null);
  const openHelp = useCallback(() => setHelpOpen(true), [setHelpOpen]);

  const { focusedIdx, setFocusedIdx } = useResultsKeyboardNav({
    paginated,
    suspended: writingOwnerCurrent,
    emailModalOpen: writingOwnerCurrent && writingSession?.kind === 'email',
    onCloseEmailModal: closeWritingSession,
    onToggleFavorite: handleToggleFav,
    onOpenHelp: openHelp,
  });

  // Reset keyboard-nav focus when filters change so j/k starts from the top
  // of the newly-filtered list. key-remount would lose the search box focus
  // mid-typing, so we accept the cascading render here.
  useEffect(() => { setFocusedIdx(-1); }, [activeTab, debouncedQuery, filters, sortBy, page, setFocusedIdx]);

  const handleSavePreset = useCallback(() => {
    const name = window.prompt(t('results.presets.namePrompt'), '')?.trim();
    if (!name) return;
    const preset: FilterPreset = {
      id: `p_${Date.now().toString(36)}`,
      name: name.slice(0, 50),
      filters: { ...filters },
      sortBy,
      tab: activeTab,
    };
    if (savePresets(upsertPreset(presets, preset), captureOwnerToken())) {
      setActivePresetId(preset.id);
    } else {
      window.alert(t('results.presets.saveError'));
    }
  }, [filters, sortBy, activeTab, presets, t]);

  const handleSaveSearchToAccount = useCallback(async () => {
    // R66: the "Save to account" button used to silently save under
    // the anonymous UUID, which is what made the CTA "lie" — it
    // claimed to save to an account that didn't exist. Now we gate
    // the actual save behind real account state: anon users get the
    // sign-in modal, permanent users proceed straight to the save.
    const authState = await getAuthState();
    if (!authState.user || authState.isAnonymous) {
      openAuthModal({ reason: 'save-search' });
      return;
    }
    // Probe whether migration 013's digest columns exist — null hides the
    // digest opt-in inside the dialog (graceful pre-migration degradation).
    const digests = await listSavedSearchDigests();
    setDigestAvailable(digests !== null);
    setSaveDialogAccountEmail(confirmedAccountEmail(authState));
    setSaveDialogOpen(true);
  }, [openAuthModal]);

  const closeSaveDialog = useCallback(() => setSaveDialogOpen(false), []);

  const handleSaveSearchSubmit = useCallback(async (
    input: { name: string; digest: SavedSearchDigest | null },
  ) => {
    // Bound to the account that submitted the dialog: the INSERT resolves
    // the session afterwards and would otherwise file U1's search under U2.
    const token = captureOwnerToken();
    setSaveDialogOpen(false);
    let saved: Awaited<ReturnType<typeof saveSearch>>;
    try {
      saved = await saveSearch({
        name: input.name,
        query: debouncedQuery,
        filters: { ...filters },
        sort_by: sortBy,
        tab: activeTab,
      }, token);
    } catch (err) {
      if (!(err instanceof OwnerMismatchError)) throw err;
      // Silent only when the screen now belongs to someone else; a refusal
      // for the same account is a failed save like any other.
      if (!isTokenOwnerStillCurrent(token)) return;
      saved = null;
    }
    if (!isTokenOwnerStillCurrent(token)) return;
    if (!saved) {
      window.alert(t('results.saveSearchError'));
      return;
    }
    if (input.digest?.optIn) {
      // Digest persistence is additive — a failure here must not unwind
      // the already-successful save, so it only logs via the helper.
      await setSavedSearchDigest(saved.id, input.digest);
    }
  }, [filters, sortBy, activeTab, debouncedQuery, t]);

  const handleApplyPreset = useCallback((preset: FilterPreset) => {
    // Merge over defaults: presets saved before newer filter keys (e.g.
    // scope) existed must not leave those keys undefined in state.
    setFilters({ ...DEFAULT_FILTERS, ...preset.filters });
    setSortBy(preset.sortBy);
    setActiveTab(preset.tab as Tab);
    setActivePresetId(preset.id);
    setPage(1);
  }, []);

  const handleDeletePreset = useCallback((id: string) => {
    if (savePresets(removePreset(presets, id), captureOwnerToken())) {
      if (activePresetId === id) setActivePresetId(null);
    } else {
      window.alert(t('results.presets.deleteError'));
    }
  }, [presets, activePresetId, t]);

  const fetchCompleteView = useCallback(async (
    requestedView: MatchViewRequestState,
  ) => {
    if (!profile) return [];
    const rows: MatchResult[] = [];
    const ids = new Set<string>();
    const cursors = new Set<string>();
    let cursor: string | null = null;
    let resultSetId: string | undefined;
    let viewId: string | undefined;
    for (let pageIndex = 0; pageIndex < 100; pageIndex += 1) {
      const response = await getMatchView(profile, requestedView, {
        cursor,
        pageSize: 100,
        llm: refined,
      });
      // Every page, before its rows join the accumulator. The export is the
      // furthest a row travels from this session — a spreadsheet is read
      // months later with none of the page's context — and it used to check
      // only generation/duplicates, so a closed row or one with no truth could
      // still reach a Deadline or a URL column.
      if (!isTrustedMatchViewPage(response)) {
        throw new Error('untrusted match view page');
      }
      if (
        (resultSetId && response.result_set_id !== resultSetId)
        || (viewId && response.view_id !== viewId)
      ) {
        throw new Error('match view generation changed');
      }
      resultSetId = response.result_set_id;
      viewId = response.view_id;
      for (const result of response.results) {
        if (ids.has(result.opportunity_id)) {
          throw new Error('duplicate result in match view');
        }
        ids.add(result.opportunity_id);
        rows.push(result);
      }
      if (!response.has_more) {
        if (rows.length !== response.filtered_total) {
          throw new Error('incomplete match view');
        }
        return rows;
      }
      if (!response.next_cursor || cursors.has(response.next_cursor)) {
        throw new Error('invalid match view cursor');
      }
      cursors.add(response.next_cursor);
      cursor = response.next_cursor;
    }
    throw new Error('match view exceeded page safety limit');
  }, [profile, refined]);

  const loadEmailMatches = useCallback(async () => {
    if (!profile) return [];
    const response = await getMatchView(profile, matchView, { pageSize: 50, llm: refined });
    // This is a second, independent fetch — it does not pass through
    // useResultsData's validation — so it repeats the same three checks here.
    // Without them a page that the results view would refuse can still be
    // mailed, and during the Vercel-first window those rows reach an old
    // backend through the legacy bridge fields, which renders whatever it is
    // handed. All-or-nothing: never quietly mail a shorter digest than the one
    // the user asked for.
    if (!isTrustedMatchViewPage(response)) {
      throw new ApiError(
        502,
        'MATCH_CONTRACT_MISMATCH',
        'Match results need to be refreshed. Please retry.',
        true,
      );
    }
    return response.results;
  }, [profile, matchView, refined]);

  const handleExport = useCallback(async () => {
    // Several pages of network round-trips: the file must not be built and
    // offered to whoever is signed in when they finish.
    const token = captureOwnerToken();
    try {
      // Ask the server for the filtered favorites directly. Broad profiles can
      // span 50+ pages, while the canonical bucket carried by each favorite
      // lets us reconstruct starred ∩ active-tab exactly without scanning the
      // complete bucket (and colliding with the view rate limit).
      const rows = await fetchCompleteView(favoriteExportView(matchView));
      if (!isTokenOwnerStillCurrent(token)) return;
      const exportRows = favoriteRowsForTab(rows, activeTab);
      if (exportRows.length === 0) {
        // A bucket can contain matches while none of its matches are saved.
        window.alert(t('results.exportNothingInView'));
        return;
      }
      downloadCSV(
        `opportunities-${new Date().toISOString().slice(0, 10)}.csv`,
        matchesToCSV(exportRows),
      );
    } catch {
      window.alert(t('results.loadFailed'));
    }
  }, [activeTab, matchView, fetchCompleteView, t]);

  const handleClearAll = useCallback(() => {
    setPage(1);
    setFilters(DEFAULT_FILTERS);
    setSearchQuery('');
  }, []);

  // R69-A: cold-visit pre-check. The router.replace('/') effect above
  // is reactive — between the first render and the effect firing, the
  // skeleton row + loading narrative ("Reading your profile...") paints
  // for ~1 frame, which feels like a glitch to a user who never had a
  // profile. Returning null here suppresses that flash; the effect still
  // performs the actual navigation. hasStoredProfile is undefined while
  // localStorage probes; we only skip rendering once it's been confirmed
  // absent (=== false), so users with profiles never hit this branch.
  if (hasStoredProfile === false && !writingOwnerCurrent) return null;

  return (
    <div className="max-w-5xl mx-auto px-4 sm:px-6 lg:px-8 pt-4 pb-10">
      <button
        type="button"
        onClick={() => router.push('/')}
        className="tap-area inline-flex items-center gap-2 text-sm text-gray-600 hover:text-gray-700 mb-1 transition-colors"
      >
        <ArrowLeft className="w-4 h-4" />
        {t('results.backToProfile')}
      </button>

      <StorageStatusBanner />
      <ProfileRefreshBanner locale={locale} refresh={profileRefresh} />

      {/*
        Favorite/status SAVE failures are per-opportunity now (favSaveErrors/
        trackSaveErrors — see use-results-interactions.ts) and render at the
        corresponding card via MatchList/MatchCard, not here — a single
        page-level slot used to let one id's error silently overwrite
        another's. LOAD failures (favorites, interactions) are still
        page-level: they aren't about any one card, they mean the whole
        list's saved state couldn't be confirmed at all.
      */}
      {(favoritesLoadError || interactionsError) && (
        <div className="mb-4 px-3 py-2 rounded-lg bg-red-50 border border-red-200" role="alert">
          <p className="flex items-center gap-2 text-[13px] text-red-700">
            {interactionsError ? t('results.interactionsLoadError') : t('results.favoritesLoadError')}
            <button
              type="button"
              onClick={interactionsError ? retryInteractionsLoad : retryFavoritesLoad}
              className="font-semibold text-indigo-600 hover:text-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 rounded"
            >
              {t('common.retry')}
            </button>
          </p>
        </div>
      )}

      {profileAvailable && <>
      <ResultsHeader
        loading={loading}
        showSlowHint={showSlowHint}
        showCrossSchoolHint={showCrossSchoolHint}
        refining={refining}
        refinedWaiting={refinedWaiting}
        data={data}
        filteredTotal={filteredTotal}
        counts={counts}
        favs={favs}
        activeTab={activeTab}
        onOpenHelp={openHelp}
        onExport={handleExport}
        loadEmailMatches={loadEmailMatches}
        loadingMessage={loadingPhase.message}
        notesId="results-how-built"
        notesOpen={notesOpen}
        onNotesOpenChange={setNotesOpen}
        notes={data && profile && (
          <HowListIsBuilt
            id="results-how-built"
            data={data}
            profile={profile}
            homeSchool={homeSchool}
            shownSchools={shownSchools}
            schoolFreshness={schoolFreshness}
            citizensShown={filters.intl === 'no'}
            onCitizensShownChange={(next) => {
              pressedNote.current = 'citizens';
              handleFiltersChange({ ...filters, intl: next ? 'no' : '' });
            }}
            citizensButtonRef={citizensButtonRef}
            order={refined ? 'model' : refinedWaiting ? 'waiting' : refining ? 'reading' : semanticRerank ? 'no-answer' : 'off'}
            onAiChange={(next) => {
              pressedNote.current = 'ai';
              toggleSemantic(next);
            }}
            aiButtonRef={aiButtonRef}
            onEditProfile={() => router.push('/')}
            t={t}
            locale={locale}
          />
        )}
        locale={locale}
        t={t}
      />

      <div className="mb-2 space-y-1.5 lg:flex lg:flex-wrap lg:items-center lg:gap-x-4 lg:gap-y-1.5 lg:space-y-0">
        <ResultsTabs activeTab={activeTab} onChange={handleTabChange}
          counts={!loading && data ? counts : null} t={t} hasPanel={!loading && !error && !!data} />
        <TypePills
          value={filters.opportunityType}
          types={pillTypes}
          onChange={(type) => handleFiltersChange({ ...filters, opportunityType: type })}
          t={t}
        />
      </div>

      {!error && (loading || !data) && (
        <div className="mb-3 space-y-2">
          <div className="skeleton h-11 rounded-xl" />
          <div className="skeleton h-5 w-2/3 rounded" />
        </div>
      )}

      {!loading && data && (
        <div className="mb-4 space-y-2 sm:mb-3">
          <ResultsSearch
            searchQuery={searchQuery}
            onSearchQueryChange={handleSearchQueryChange}
            debouncedQuery={debouncedQuery}
            presets={presets}
            activePresetId={activePresetId}
            activeFilterCount={activeFilterCount}
            filteredCount={filteredTotal}
            elsewhere={elsewhere}
            onApplyPreset={handleApplyPreset}
            onDeletePreset={handleDeletePreset}
            onSavePreset={handleSavePreset}
            onSaveSearch={handleSaveSearchToAccount}
            onClearFilters={() => handleFiltersChange(DEFAULT_FILTERS)}
            toolbar={(
              <FilterToolbar
                sortBy={sortBy}
                onSortByChange={handleSortChange}
                open={filtersOpen}
                onOpenChange={setFiltersOpen}
                activeCount={activeFilterCount - (filters.opportunityType ? 1 : 0)}
                t={t}
              />
            )}
            t={t}
          />
          {filtersOpen && <FilterRail
            filters={filters}
            onFiltersChange={handleFiltersChange}
            international={!!profile?.is_international}
            showDismissed={showDismissed}
            onShowDismissedChange={handleShowDismissedChange}
            dismissedCount={dismissedCount}
            sourceOptions={sourceOptions}
            topicSuggestions={topicSuggestions}
            deadlineOptions={deadlineOptions}
            scopeOptions={scopeOptions}
            includeCrossSchool={includeCrossSchool}
            crossSchoolDisabled={!view || crossSchoolBusy || topicsBusy}
            crossSchoolFailed={crossSchoolFailed}
            onCrossSchoolRetry={retryCrossSchool}
            onIncludeCrossSchoolChange={(next) => {
              setSentEdit({ include_cross_school: next });
              saveCrossSchool({ include_cross_school: next });
            }}
            t={t}
          />}
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          {(filters.allProfessors ? activeTab !== 'starred' && !debouncedQuery : offTopicProfessors > 0) && (
            <p className="text-[13px] text-gray-700" data-testid="off-topic-professors">
              {filters.allProfessors
                ? t('results.offTopic.allListed')
                : t(offTopicProfessors === 1 ? 'results.offTopic.leftOutOne' : 'results.offTopic.leftOut', { count: offTopicProfessors.toLocaleString(locale) })}{' '}
              <button
                type="button"
                className="tap-area font-medium text-indigo-600 underline hover:text-indigo-700"
                onClick={() => handleFiltersChange({ ...filters, allProfessors: !filters.allProfessors || undefined })}
              >
                {t(filters.allProfessors ? 'results.offTopic.showOnTopic' : 'results.offTopic.showAll')}
              </button>
            </p>
          )}
          {profile && !asksForTopics && <ProfileCompletenessHint profile={profile} onEdit={() => router.push('/')} t={t} />}
          </div>
        </div>
      )}

      {loading && !error && (
        <div className="grid grid-cols-1 gap-2">
          {Array.from({ length: 6 }).map((_, i) => (
            <SkeletonCard key={i} />
          ))}
        </div>
      )}

      {resultSession.resetNotice && (
        <p role="status" data-testid="results-return-reset" className="mb-4 rounded-xl bg-amber-50 p-3 text-sm text-amber-800">
          {t('results.returnReset')}
        </p>
      )}
      {error && (
        <div className="flex flex-col items-center justify-center py-20 gap-4">
          <AlertCircle className="w-10 h-10 text-red-500" />
          <p className="text-gray-700 font-medium">{error}</p>
          <button
            type="button"
            onClick={() => {
              if (errorCode === 'MATCH_TYPE_REQUIRED' || errorCode === 'PROFILE_INPUT_LIMIT_EXCEEDED' || errorCode === 'PROFILE_INPUT_INVALID') router.push('/');
              else window.location.reload();
            }}
            className="text-sm text-indigo-600 underline hover:text-indigo-700"
          >
            {t(errorCode === 'MATCH_TYPE_REQUIRED' ? 'results.chooseOpportunityTypes' : errorCode === 'PROFILE_INPUT_LIMIT_EXCEEDED' || errorCode === 'PROFILE_INPUT_INVALID' ? 'profileInput.editProfile' : 'common.retry')}
          </button>
        </div>
      )}

      {refinedWaiting && (
        <div className="pointer-events-none fixed inset-x-0 top-14 z-30 flex justify-center px-4">
          <button
            type="button"
            onClick={() => {
              panelFocus.current = true;
              showRefined();
              setPage(1);
              resultsPanelRef.current?.focus({ preventScroll: true });
              window.scrollTo({ top: 0 });
            }}
            className="pointer-events-auto inline-flex min-h-11 items-center gap-2 rounded-full bg-indigo-600 px-4 text-[13px] text-white shadow-lg hover:bg-indigo-700 focus:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 focus-visible:ring-offset-2 sm:min-h-9"
          >
            {t('results.order.waiting')}
            <span className="font-semibold underline underline-offset-2">{t('results.order.show')}</span>
          </button>
        </div>
      )}

      {asksForTopics && !loading && !error && data && (
        <TopicPicks major={profile?.major} college={profile?.college} text={topicText} onTextChange={setTopicText}
          busy={topicsBusy} failed={topicsFailed} conflict={topicsConflict} disabled={!view || crossSchoolBusy}
          onApply={(interests) => {
            // The list goes by these already.
            if (topicsFailed && interests === profile?.research_interests?.trim()) return retryTopics();
            panelFocus.current = true;
            setSentEdit({ research_interests: interests });
            saveTopics({ research_interests: interests });
          }} locale={locale} t={t} />
      )}

      {!loading && !error && data && (
        <div id="match-category-results" ref={attachResultsPanel} tabIndex={-1} role="tabpanel" aria-labelledby={`match-category-tab-${activeTab}`} className="space-y-3 focus:outline-none">
          {filteredTotal === 0 ? (
            <EmptyState
              hasFilters={activeFilterCount > 0 || !!debouncedQuery.trim()}
              deadlineFilterFoundNothing={
                noMatchCarriesADeadline(filters.deadline, data.deadline_facets)
              }
              tab={activeTab}
              elsewhere={elsewhere}
              onShowElsewhere={() => handleTabChange('all')}
              onClearFilters={handleClearAll}
              onShowRolling={() => setFilters({ ...filters, deadline: 'rolling' })}
              t={t}
            />
          ) : (
            <MatchList
              returnUrl={buildResultsUrl(urlState)}
              sessionId={resultSession.sessionId}
              viewedIds={resultSession.viewedIds}
              onViewOpportunity={resultSession.rememberOpportunity}
              matches={paginated}
              addedTopics={data.interest_topics}
              profile={profile}
              highlightSet={highlightSet}
              focusedIdx={focusedIdx}
              favs={favs}
              interactions={interactions}
              ownerReady={ownerReady}
              identityGeneration={identityGeneration}
              ownerScopeKey={ownerScopeKey}
              pendingFavIds={pendingFavIds}
              pendingTrackIds={pendingTrackIds}
              favSaveErrors={favSaveErrors}
              trackSaveErrors={trackSaveErrors}
              interactionsUnready={interactionsLoading || interactionsError}
              feedback={feedback}
              draftEmailReady={writingEntryReady}
              onDraftEmail={openEmailModal}
              onOpenResume={openResumeModal}
              onToggleFavorite={handleToggleFav}
              onTrackInteraction={handleTrackInteraction}
              onRetryFavSave={retryFavSave}
              onRetryTrackSave={retryTrackSave}
              onFeedback={handleFeedback}
              showTier={activeTab === 'all' || activeTab === 'starred'}
              positionOffset={data.view_start ?? (effectivePage - 1) * PAGE_SIZE}
              page={effectivePage}
              totalPages={totalPages}
              paginationReady={paginationReady}
              onPageChange={setPage}
              t={t}
            />
          )}
        </div>
      )}

      {loading && !error && (
        <div
          className="fixed top-12 left-0 right-0 z-40"
          role="progressbar"
          aria-valuemin={0}
          aria-valuemax={100}
          aria-valuenow={loadingPhase.percent}
          aria-label={loadingPhase.message || t('common.loading')}
        >
          <div className="h-[2px] bg-black/[0.03]">
            <div
              className="h-full bg-indigo-500 rounded-r-full transition-[width] duration-700 ease-out"
              style={{ width: `${loadingPhase.percent}%` }}
            />
          </div>
        </div>
      )}

      </>}

      {writingSession && writingOwnerCurrent && (writingSession.kind === 'email' ? (
        <ColdEmailModal
          isOpen
          onClose={closeWritingSession}
          profile={profileAvailable && profile ? profile : writingSession.profile}
          profileAvailable={profileAvailable}
          opportunityId={writingSession.opportunity.id}
          opportunityTitle={(currentWritingTarget ?? writingSession.opportunity).title ?? t('results.opportunityFallback')}
          opportunitySchool={(currentWritingTarget ?? writingSession.opportunity).school ?? null}
          targetReady={writingTargetReady}
          targetChecking={loading || (!error && profileAvailable && !writingViewCurrent)}
          profileRefresh={profileRefresh}
          target={currentWritingTarget ?? writingSession.opportunity}
          reminderTarget={writingTargetReady ? currentWritingTarget : undefined}
          onContactConfirmed={(record) => {
            noteContactConfirmed(writingSession.opportunity.id, record?.type ?? null);
          }}
        />
      ) : (
        <ResumeWorkspaceModal
          isOpen
          onClose={closeWritingSession}
          onCloseRequestChange={registerResumeCloseRequest}
          profile={profileAvailable && profile ? profile : writingSession.profile}
          profileAvailable={profileAvailable}
          opportunity={currentWritingTarget ?? writingSession.opportunity}
          targetReady={writingTargetReady}
          targetChecking={loading || (!error && profileAvailable && !writingViewCurrent)}
          profileRefresh={profileRefresh}
        />
      ))}

      {helpOpen && <KeyboardHelpDialog onClose={() => setHelpOpen(false)} t={t} />}

      {saveDialogOpen && (
        <SaveSearchDialog
          digestAvailable={digestAvailable}
          accountEmail={saveDialogAccountEmail}
          onCancel={closeSaveDialog}
          onSave={handleSaveSearchSubmit}
          t={t}
        />
      )}

    </div>
  );
}
