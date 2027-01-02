/*
 * Tail4: results/page.tsx -> MatchList caller-wiring. Everything MatchList
 * itself does with ownerReady/identityGeneration/ownerScopeKey (threading
 * to MatchCard, keying the Tailor subtree, gating the CTA) is already
 * proven with REAL MatchList+MatchCard in MatchList.test.tsx. What no test
 * currently covers is the ONE hop upstream of that: does page.tsx actually
 * read useResultsInteractions()'s return and forward the SAME three values
 * into <MatchList>'s props — the "page.tsx computes it right, MatchList
 * never receives it" class of regression (e.g. a merge dropping a prop, or
 * wiring the wrong local variable into the right prop name, which tsc
 * cannot catch since it only checks the prop's TYPE, not its origin).
 *
 * MatchList itself is therefore a SENTINEL here (mirrors how
 * OpportunityDetail.test.tsx mocks TailorModal directly, and
 * favorites/page.test.tsx mocks OpportunityCard+TailorModal, to isolate
 * the ONE hop each page owns) — real MatchList/MatchCard are exercised in
 * their own test file, not re-tested here.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';

vi.mock('@/i18n/client', () => {
  // Production keeps t stable within a locale; a fresh function on every
  // render would repeatedly restart the results request during an error.
  const t = (key: string) => key;
  return { useT: () => ({ t, locale: 'en' }) };
});

// The address the page is opened at. Reset in beforeEach.
const arrival = vi.hoisted(() => ({ params: new URLSearchParams('') }));
const routerRef = { replace: vi.fn(), refresh: vi.fn(), push: vi.fn() };
vi.mock('next/navigation', () => ({
  useRouter: () => routerRef,
  useSearchParams: () => arrival.params,
}));

vi.mock('@/lib/auth-modal-context', () => ({
  useAuthModal: () => ({ openModal: vi.fn(), closeModal: vi.fn() }),
}));

vi.mock('@/lib/supabase', () => ({
  getAuthState: vi.fn().mockResolvedValue({ user: null, isAnonymous: true, email: null, session: null }),
  getStorageStatus: vi.fn().mockReturnValue({ status: 'synced', error: null }),
  onStorageStatusChange: () => () => {},
}));

const TEST_OPPORTUNITY = vi.hoisted(() => ({
  id: 'opp-wiring-1',
  title: 'Wiring Test Lab',
  organization: 'Test University',
  opportunity_type: 'research',
  // A confirmed listing, with the wire kind the server sends beside it. An
  // unreviewed source_type is no longer actionable, so the page would refuse
  // this row and the wiring assertions would never see a rendered card.
  source_type: 'campus_program',
  record_kind: 'listing',
  // Live rows carry a truth; a page missing one is refused whole.
  target_truth: {
    listing_state: 'open',
    reference_only: false,
    actionable: true,
    accepting_state: 'accepting',
    reason_code: null,
    verified_at: null,
    expires_at: null,
  },
  paid: 'unknown',
  location: '',
  on_campus: true,
  description_clean: '',
  keywords: [],
  eligibility: {
    international_friendly: 'unknown',
    preferred_year: [],
    majors: [],
    skills_required: [],
    citizenship_required: false,
  },
  application: {
    application_effort: 'unknown',
    requires_resume: 'unknown',
    contact_method: 'website',
  },
  metadata: { is_active: true, confidence_score: 1 },
}));

// Overridden per-test by the deadline-facet block below; the default response
// carries no deadline_facets, which is also the shape an older backend sends.
const mockGetMatchView = vi.fn();
vi.mock('@/lib/api', () => ({
  getMatchView: (...args: unknown[]) => mockGetMatchView(...args),
  // The real class: loadEmailMatches throws one when a page fails validation,
  // and a stub would let a broken throw path pass unnoticed.
  ApiError: class ApiError extends Error {
    constructor(
      public status: number,
      public code: string,
      message: string,
      public retryable: boolean,
    ) {
      super(message);
    }
  },
}));

const MATCH_VIEW_RESPONSE = {
    total: 1, high_priority: 1, good_match: 0, reach: 0, low_fit: 0,
    results: [{
      opportunity_id: TEST_OPPORTUNITY.id,
      eligibility_score: 80, readiness_score: 80, upside_score: 80, final_score: 80,
      bucket: 'high_priority', reasons_fit: [], reasons_gap: [], next_steps: [],
      opportunity: TEST_OPPORTUNITY,
    }],
    returned_count: 1, has_more: false, next_cursor: null,
    // The wire the backend emits; a version nothing serves would make the
    // page refuse this fixture before any of the wiring below is reached.
    contract_version: 'match-view-v3-faculty-trust',
    target_truth_contract: 'target-truth-v2',
    view_start: 0, filtered_total: 1,
    view_counts: { all: 1, high_priority: 1, good_match: 0, reach: 0, starred: 0 },
    view_id: 'view-wiring-1',
    result_set_id: 'set-wiring-1',
};

vi.mock('@/lib/saved-searches', () => ({
  confirmedAccountEmail: vi.fn().mockReturnValue(null),
  listSavedSearchDigests: vi.fn().mockResolvedValue(null),
  saveSearch: vi.fn(),
  setSavedSearchDigest: vi.fn(),
}));

vi.mock('@/lib/match-feedback', () => ({
  getMatchFeedback: vi.fn().mockResolvedValue(new Map()),
  setMatchFeedback: vi.fn(),
}));

vi.mock('./use-highlight-set', () => ({
  useHighlightSet: () => new Set(),
}));

vi.mock('./use-saved-search-ack', () => ({
  useSavedSearchAck: () => {},
}));

const TEST_PROFILE = {
  institution: 'UIUC',
  college: 'Grainger',
  major: 'CS',
  grade: 'Sophomore',
  is_international: false,
  research_interests: 'machine learning',
  skills: [],
};

// Mutable so a test can walk the real sequence of an identity switch: the
// transition clears the accepted profile (no request can start while it is
// null), then the next account's profile is accepted and the data hook
// re-requests. Reset in beforeEach.
const acceptedProfile = vi.hoisted(() => ({ current: null as unknown, cleared: false }));
// The page edits the profile in two places and asks for them in this order on
// every render: search at other schools, then the topics.
const profileEdit = vi.hoisted(() => ({
  // The page's own hook, over an account that answers when a test says so.
  real: false, commit: vi.fn(),
  saved: [] as unknown[], applied: [] as Array<(() => void) | undefined>, retry: vi.fn(), calls: 0,
  state: [{ busy: false, failed: false }, { busy: false, failed: false }],
}));
vi.mock('@/lib/profile-sync', async (original) => ({
  ...await original<typeof import('@/lib/profile-sync')>(), commitProfileAction: profileEdit.commit,
}));
vi.mock('./use-results-profile-view', async (original) => {
  const actual = await original<typeof import('./use-results-profile-view')>();
  return {
    useAcceptedProfileView: () => ({
      accepted: acceptedProfile.cleared
        ? { profile: null, view: null }
        : { profile: acceptedProfile.current ?? TEST_PROFILE, view: { token: captureOwnerToken() } },
      accept: vi.fn(),
      clear: () => { acceptedProfile.cleared = true; },
    }),
    useResultsProfileEdit: (...args: Parameters<typeof actual.useResultsProfileEdit>) => (profileEdit.real
      ? actual.useResultsProfileEdit(...args)
      : {
        ...profileEdit.state[profileEdit.calls++ % 2], retry: profileEdit.retry, clear: vi.fn(),
        save: (changes: unknown) => { profileEdit.saved.push(changes); profileEdit.applied.push(args[1]); },
      }),
  };
});

vi.mock('./use-results-keyboard-nav', () => ({
  useResultsKeyboardNav: () => ({ focusedIdx: -1, setFocusedIdx: vi.fn() }),
}));

// What this browser keeps of the switch for AI ordering.
const aiSwitch = vi.hoisted(() => ({
  key: 'ofe_semantic_rerank_opt_in_v1', stored: null as unknown, full: false, readers: new Set<() => void>(),
}));
vi.mock('@/lib/use-local-storage-json', async () => {
  const { useSyncExternalStore } = await import('react');
  const subscribe = (reader: () => void) => {
    aiSwitch.readers.add(reader);
    return () => { aiSwitch.readers.delete(reader); };
  };
  return {
    useHasLocalStorageKey: () => true,
    // page.tsx calls this twice with different shapes: bare (rawStoredProfile,
    // fine as null) and with a transformer (presets, needs its EMPTY-array
    // shape — parsePresetsArray's own contract — not a bare null ResultsSearch
    // can't call .length on).
    useLocalStorageJSON: (key: string, transform?: (raw: unknown) => unknown) => {
      const stored = useSyncExternalStore(subscribe, () => aiSwitch.stored);
      return transform ? transform(null) : key === aiSwitch.key ? stored : null;
    },
    writeLocalStorageJSON: (key: string, value: unknown) => {
      if (aiSwitch.full) return false;
      if (key === aiSwitch.key) {
        aiSwitch.stored = value;
        aiSwitch.readers.forEach((tell) => tell());
      }
      return true;
    },
  };
});

// The one hook whose return this test controls directly — mirrors
// OpportunityDetail.test.tsx mocking use-opportunity-detail and
// favorites/page.test.tsx mocking use-favorites-data for the identical
// reason: isolate the SINGLE hop this file owns.
const mockUseResultsInteractions = vi.fn();
vi.mock('./use-results-interactions', () => ({
  useResultsInteractions: (...args: unknown[]) => mockUseResultsInteractions(...args),
}));

let lastMatchListProps: Record<string, unknown> | null = null;
vi.mock('./MatchList', () => ({
  MatchList: (props: Record<string, unknown>) => {
    lastMatchListProps = props;
    return <div data-testid="mock-match-list" />;
  },
}));

import ResultsPage from './page';
import { ApiError } from '@/lib/api';
import { getMatchFeedback, setMatchFeedback } from '@/lib/match-feedback';
import { RESULT_SESSION_PARAM, RESULT_SESSION_PREFIX, resultRequestKey, writeResultSession } from '@/lib/result-session';
import { getAuthState } from '@/lib/supabase';
import { SCHOOL_FRESHNESS_SCHEMA, loadSchoolFreshness, resetSchoolFreshnessForTests } from '@/lib/school-freshness';
import { OwnerMismatchError, advanceOwnerEpoch, captureOwnerToken, enterLocalOnlyMode } from '@/lib/identity-owner';

function baseInteractions(overrides: Record<string, unknown> = {}) {
  return {
    favs: new Set<string>(),
    interactions: new Map(),
    ownerReady: true,
    identityGeneration: 0,
    ownerScopeKey: 'results-page-test-uid',
    favoritesLoadError: false,
    retryFavoritesLoad: vi.fn(),
    interactionsLoading: false,
    interactionsError: false,
    favSaveErrors: new Map(),
    trackSaveErrors: new Map(),
    pendingFavIds: new Set<string>(),
    pendingTrackIds: new Set<string>(),
    handleToggleFav: vi.fn(),
    handleTrackInteraction: vi.fn(),
    retryFavSave: vi.fn(),
    retryTrackSave: vi.fn(),
    retryInteractionsLoad: vi.fn(),
    ...overrides,
  };
}

beforeEach(() => {
  advanceOwnerEpoch(null); expect(enterLocalOnlyMode()).toBe(true);
  lastMatchListProps = null;
  acceptedProfile.current = null;
  acceptedProfile.cleared = false;
  aiSwitch.stored = null;
  aiSwitch.full = false;
  profileEdit.real = false;
  profileEdit.commit.mockReset();
  profileEdit.saved = [];
  profileEdit.applied = [];
  profileEdit.retry.mockReset();
  profileEdit.calls = 0;
  profileEdit.state = [{ busy: false, failed: false }, { busy: false, failed: false }];
  arrival.params = new URLSearchParams('');
  // Calls from an earlier test must not satisfy this test's waitFor: a
  // "was called" that is already true lets a deferred mock go unconsumed and
  // the assertion that follows pass for nothing.
  vi.mocked(getMatchFeedback).mockReset().mockResolvedValue(new Map());
  vi.mocked(setMatchFeedback).mockReset().mockResolvedValue(true);
  mockUseResultsInteractions.mockReset();
  mockUseResultsInteractions.mockReturnValue(baseInteractions());
  mockGetMatchView.mockReset();
  mockGetMatchView.mockResolvedValue(MATCH_VIEW_RESPONSE);
  Element.prototype.scrollIntoView = vi.fn();
});

describe('ResultsPage -> MatchList: ownerReady/identityGeneration/ownerScopeKey caller-wiring (Tail4)', () => {
  it('forwards the EXACT values useResultsInteractions returns into MatchList props, not some other/stale local', async () => {
    mockUseResultsInteractions.mockReturnValue(baseInteractions({
      ownerReady: true,
      identityGeneration: 3,
      ownerScopeKey: 'wiring-test-uid-a',
    }));

    render(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());

    expect(lastMatchListProps?.ownerReady).toBe(true);
    expect(lastMatchListProps?.identityGeneration).toBe(3);
    expect(lastMatchListProps?.ownerScopeKey).toBe('wiring-test-uid-a');
  });

  it('a live identityGeneration bump (simulating a real identity switch) reaches MatchList as a NEW prop value on re-render, not a stale one held from mount', async () => {
    mockUseResultsInteractions.mockReturnValue(baseInteractions({
      identityGeneration: 1,
      ownerScopeKey: 'wiring-test-uid-b1',
    }));
    const { rerender } = render(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());
    expect(lastMatchListProps?.identityGeneration).toBe(1);

    mockUseResultsInteractions.mockReturnValue(baseInteractions({
      identityGeneration: 2,
      ownerScopeKey: 'wiring-test-uid-b2',
    }));
    rerender(<ResultsPage />);

    await waitFor(() => expect(lastMatchListProps?.identityGeneration).toBe(2));
    expect(lastMatchListProps?.ownerScopeKey).toBe('wiring-test-uid-b2');
  });

  it('ownerReady=false (blocked, mid-transition) reaches MatchList as false — the page must not default it to true when a real value exists', async () => {
    mockUseResultsInteractions.mockReturnValue(baseInteractions({ ownerReady: false }));

    render(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());

    expect(lastMatchListProps?.ownerReady).toBe(false);
  });
});

describe('ResultsPage — the match-accuracy thumbs belong to one account', () => {
  const ctx = { bucket: 'reach', finalScore: 42 };
  type FeedbackProps = { feedback: Map<string, string>; onFeedback: (id: string, v: 'up' | 'down' | null, c: typeof ctx) => void };
  const props = () => lastMatchListProps as unknown as FeedbackProps;

  it('an identity switch clears U1\'s verdicts in the transition itself and re-asks the server for U2\'s', async () => {
    // Before: the Map, the fetched-id memory and the mutation counters all
    // outlived the account. U2 saw U1's thumbs, and hydration skipped U2's
    // cards as "already asked about".
    vi.mocked(setMatchFeedback).mockResolvedValue(true);
    const { rerender } = render(<ResultsPage />);
    await waitFor(() => expect(getMatchFeedback).toHaveBeenCalled());
    expect(getMatchFeedback).toHaveBeenCalledWith(['opp-wiring-1']);
    act(() => props().onFeedback('opp-wiring-1', 'up', ctx));
    await waitFor(() => expect(props().feedback.get('opp-wiring-1')).toBe('up'));
    const hydrations = vi.mocked(getMatchFeedback).mock.calls.length;

    // The hook reports a real switch by calling the page's transition
    // handler synchronously, then re-rendering with a bumped generation. The
    // list comes back once U2's profile is accepted and the data hook
    // re-requests (that the list leaves in the transition is pinned below).
    const onIdentityChange = mockUseResultsInteractions.mock.calls.at(-1)?.[0] as () => void;
    act(() => onIdentityChange());

    acceptedProfile.current = { ...TEST_PROFILE, major: 'U2 major' };
    acceptedProfile.cleared = false;
    mockUseResultsInteractions.mockReturnValue(baseInteractions({ identityGeneration: 1, ownerScopeKey: 'u2' }));
    rerender(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());
    expect(props().feedback.size).toBe(0);
    await waitFor(() => expect(vi.mocked(getMatchFeedback).mock.calls.length).toBe(hydrations + 1));
    expect(vi.mocked(getMatchFeedback).mock.calls.at(-1)?.[0]).toEqual(['opp-wiring-1']);
  });

  it('U1\'s hydration response arriving after the switch does not paint into U2\'s cleared map', async () => {
    // The effect's `cancelled` flag flips in its cleanup, one task after the
    // auth callback that cleared the map. A response in that gap used to land.
    let resolveHydration: (d: Map<string, 'up' | 'down'>) => void = () => {};
    vi.mocked(getMatchFeedback).mockImplementationOnce(() => new Promise((r) => { resolveHydration = r; }));
    const { rerender } = render(<ResultsPage />);
    await waitFor(() => expect(getMatchFeedback).toHaveBeenCalled());

    const onIdentityChange = mockUseResultsInteractions.mock.calls.at(-1)?.[0] as () => void;
    act(() => onIdentityChange());
    // U1's late response lands in the gap: after the transition cleared the
    // map, before U2's profile is accepted and U2's own request replaces the
    // list (which is when the effect's cleanup would finally have run).
    resolveHydration(new Map([['opp-wiring-1', 'up']]));
    await new Promise((r) => setTimeout(r, 20));

    acceptedProfile.current = { ...TEST_PROFILE, major: 'U2 major' };
    acceptedProfile.cleared = false;
    mockUseResultsInteractions.mockReturnValue(baseInteractions({ identityGeneration: 1, ownerScopeKey: 'u2' }));
    rerender(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());

    expect(props().feedback.has('opp-wiring-1')).toBe(false);
  });

  it('a verdict refused for the SAME account is taken back instead of standing as a saved thumb', async () => {
    vi.mocked(setMatchFeedback).mockRejectedValue(new OwnerMismatchError());
    render(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());
    act(() => props().onFeedback('opp-wiring-1', 'down', ctx));
    await waitFor(() => expect(props().feedback.has('opp-wiring-1')).toBe(false));
    expect(setMatchFeedback).toHaveBeenCalledWith('opp-wiring-1', 'down', ctx, expect.anything());
  });

  it('a refusal that arrives after a newer click on the same card leaves the newer verdict alone', async () => {
    let rejectFirst: (e: unknown) => void = () => {};
    vi.mocked(setMatchFeedback)
      .mockImplementationOnce(() => new Promise((_r, rej) => { rejectFirst = rej; }))
      .mockResolvedValue(true);
    render(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());
    act(() => props().onFeedback('opp-wiring-1', 'down', ctx));
    act(() => props().onFeedback('opp-wiring-1', 'up', ctx));
    await waitFor(() => expect(props().feedback.get('opp-wiring-1')).toBe('up'));
    rejectFirst(new OwnerMismatchError());
    await new Promise((r) => setTimeout(r, 20));
    expect(props().feedback.get('opp-wiring-1')).toBe('up');
  });
});

describe('ResultsPage — what an identity switch must take off the screen in the transition itself', () => {
  const onIdentityChange = () => mockUseResultsInteractions.mock.calls.at(-1)?.[0] as () => void;

  it('the ranked list: U1\'s rows do not stay up as U2\'s fresh-looking list while U2\'s profile is re-accepted', async () => {
    // Before: only the email modal, profile view, cross-school failure and
    // page number were cleared. The data hook nulls `data` when a NEW request
    // starts, and none starts while the profile is null — so the old list,
    // with its scores and per-profile explanations, stayed rendered.
    render(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());

    act(() => onIdentityChange()());

    expect(screen.queryByTestId('mock-match-list')).toBeNull();
  });

  it('the Save-search dialog: a name and digest e-mail U1 was typing cannot be submitted onto U2\'s new row', async () => {
    vi.mocked(getAuthState).mockResolvedValue({ user: { id: 'u1' }, isAnonymous: false, email: 'u1@x.edu', session: {} } as never);
    try {
      render(<ResultsPage />);
      // The save control appears once there is something to save.
      fireEvent.change(await screen.findByPlaceholderText('results.search.placeholder'), { target: { value: 'imaging' } });
      fireEvent.click(await screen.findByTitle('results.saveSearchTitle'));
      expect(await screen.findByRole('dialog')).toBeInTheDocument();

      act(() => onIdentityChange()());

      expect(screen.queryByRole('dialog')).toBeNull();
    } finally {
      vi.mocked(getAuthState).mockResolvedValue({ user: null, isAnonymous: true, email: null, session: null } as never);
    }
  });
});

/*
 * The deadline facet is the one control on this rail that could only ever
 * return an empty page. Measured on the published corpus 2026-08-14: 789 of
 * 132,524 records carry a deadline and 786 of those are already past, so
 * "within 7 / 14 / 30 days" matched exactly zero records each. The chips now
 * render from server-side counts, and this covers the hop page.tsx owns —
 * response field in, option list out.
 */
describe('ResultsPage -> FilterRail: deadline chips render on evidence', () => {
  async function deadlineValues() {
    render(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: /results\.filtersMobileExpandAria/ }));
    const selects = screen.getAllByRole('combobox');
    const rail = selects.find((element) =>
      Array.from(element.querySelectorAll('option')).some(
        (option) => option.getAttribute('value') === 'rolling',
      ),
    );
    expect(rail).toBeDefined();
    return Array.from(rail!.querySelectorAll('option')).map((o) => o.getAttribute('value'));
  }

  it('offers only the two values the corpus can answer when nothing has a live date', async () => {
    mockGetMatchView.mockResolvedValue({
      ...MATCH_VIEW_RESPONSE,
      deadline_facets: { '7': 0, '14': 0, '30': 0, passed: 0 },
    });
    expect(await deadlineValues()).toEqual(['', 'rolling']);
  });

  it('offers exactly the windows the server counted rows for', async () => {
    mockGetMatchView.mockResolvedValue({
      ...MATCH_VIEW_RESPONSE,
      deadline_facets: { '7': 0, '14': 0, '30': 2, passed: 786 },
    });
    expect(await deadlineValues()).toEqual(['', 'rolling', '30', 'passed']);
  });

  it('hides the chips when the backend sends no counts at all', async () => {
    // An older deployment, or a cache entry minted before the field existed.
    // No evidence is not evidence of rows.
    expect(await deadlineValues()).toEqual(['', 'rolling']);
  });
});


describe('ResultsPage — professors of another research area', () => {
  const lastView = () => mockGetMatchView.mock.calls.at(-1)?.[1];

  it('asks for on-topic professors, says how many it left out, and lists everyone on request', async () => {
    mockGetMatchView.mockResolvedValue({
      ...MATCH_VIEW_RESPONSE,
      view_counts: { ...MATCH_VIEW_RESPONSE.view_counts, off_topic_professors: 2288 },
    });
    render(<ResultsPage />);
    const line = await screen.findByTestId('off-topic-professors');
    expect(line).toHaveTextContent('results.offTopic.leftOut');
    expect(lastView()).toMatchObject({ professors: 'on_topic' });

    mockGetMatchView.mockResolvedValue(MATCH_VIEW_RESPONSE);
    fireEvent.click(within(line).getByRole('button', { name: 'results.offTopic.showAll' }));
    await waitFor(() => expect(lastView()).not.toHaveProperty('professors'));
    expect(screen.getByTestId('off-topic-professors')).toHaveTextContent('results.offTopic.allListed');

    fireEvent.click(screen.getByRole('button', { name: 'results.offTopic.showOnTopic' }));
    await waitFor(() => expect(lastView()).toMatchObject({ professors: 'on_topic' }));
  });

  it.each(['tab=starred', 'q=robotics&tab=all'])('says nothing where the choice changes nothing (%s)', async (query) => {
    arrival.params = new URLSearchParams(`${query}&prof=all`);
    render(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());
    expect(screen.queryByTestId('off-topic-professors')).toBeNull();
  });

  it('counts one professor in the singular', async () => {
    mockGetMatchView.mockResolvedValue({
      ...MATCH_VIEW_RESPONSE,
      view_counts: { ...MATCH_VIEW_RESPONSE.view_counts, off_topic_professors: 1 },
    });
    render(<ResultsPage />);
    expect(await screen.findByTestId('off-topic-professors')).toHaveTextContent('results.offTopic.leftOutOne');
  });

  it('says nothing when none was left out, or the backend does not count them', async () => {
    render(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());
    expect(screen.queryByTestId('off-topic-professors')).toBeNull();
  });
});


describe('ResultsPage — an empty High Priority list', () => {
  const lastTab = () => mockGetMatchView.mock.calls.at(-1)?.[1].tab;
  const counted = (high_priority: number, good_match: number, reach = 3) => mockGetMatchView.mockResolvedValue({
    ...MATCH_VIEW_RESPONSE,
    view_counts: { ...MATCH_VIEW_RESPONSE.view_counts, high_priority, good_match, reach },
  });

  it('opens on Good Match when High Priority holds nothing', async () => {
    counted(0, 7);
    render(<ResultsPage />);
    await waitFor(() => expect(lastTab()).toBe('good_match'));
  });

  it('opens on Reach when Good Match holds nothing either', async () => {
    counted(0, 0);
    render(<ResultsPage />);
    await waitFor(() => expect(lastTab()).toBe('reach'));
  });

  it('decides again for the next account', async () => {
    counted(0, 7);
    const { rerender } = render(<ResultsPage />);
    await waitFor(() => expect(lastTab()).toBe('good_match'));
    const onIdentityChange = mockUseResultsInteractions.mock.calls.at(-1)?.[0] as () => void;
    act(() => onIdentityChange());
    mockGetMatchView.mockClear();
    counted(9, 7);
    acceptedProfile.current = { ...TEST_PROFILE, major: 'U2 major' };
    acceptedProfile.cleared = false;
    mockUseResultsInteractions.mockReturnValue(baseInteractions({ identityGeneration: 1, ownerScopeKey: 'u2' }));
    rerender(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());
    expect(mockGetMatchView.mock.calls.map(call => call[1].tab)).toEqual(['high_priority']);
  });

  it.each([
    ['it has rows', 1, 7, 3],
    ['no label has any', 0, 0, 0],
  ])('stays on High Priority when %s', async (_label, high, good, reach) => {
    counted(high, good, reach);
    render(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());
    expect(new Set(mockGetMatchView.mock.calls.map(call => call[1].tab))).toEqual(new Set(['high_priority']));
  });
});


describe('ResultsPage — the small model\'s order', () => {
  type View = { tab: string; search_query: string; opportunity_type?: string; favorite_ids: string[] };
  // `ids` are the rows, in order.
  const list = (ids: string, high_priority: number, good_match: number, ai_refined = false) => ({
    ...MATCH_VIEW_RESPONSE, result_set_id: ids, ai_refined,
    results: ids.split(' ').map((id) => ({
      ...MATCH_VIEW_RESPONSE.results[0], opportunity_id: id, opportunity: { ...TEST_OPPORTUNITY, id },
    })),
    returned_count: ids.split(' ').length, filtered_total: ids.split(' ').length,
    view_counts: { ...MATCH_VIEW_RESPONSE.view_counts, high_priority, good_match, summer_programs: 1 },
  });
  const shownIds = () => (lastMatchListProps?.matches as Array<{ opportunity_id: string }>).map((row) => row.opportunity_id).join(' ');
  const lastView = () => mockGetMatchView.mock.calls.at(-1)?.[1] as View;
  const openTab = () => screen.getByRole('tab', { selected: true }).textContent;
  const showIt = () => screen.findByRole('button', { name: /results\.order\.show/ });
  const reading = () => waitFor(
    () => expect(screen.getByTestId('results-order-status')).toHaveTextContent('results.order.reading'), { timeout: 4000 });
  // The rules answer at once. A request for the model's order waits until the
  // model has answered, and is then answered like any other.
  const server = (rules: (view: View) => unknown, model: (view: View) => unknown) => {
    let answered = false;
    const waiting: Array<() => void> = [];
    mockGetMatchView.mockImplementation((_profile, view: View, options: { llm: boolean }) => {
      if (!options.llm) return Promise.resolve(rules(view));
      return answered ? Promise.resolve(model(view)) : new Promise((resolve) => { waiting.push(() => resolve(model(view))); });
    });
    return () => act(async () => { answered = true; waiting.forEach((answer) => answer()); });
  };

  it('waits behind a button once the student uses the quick list, and comes when they press it', async () => {
    const modelAnswers = server(() => list('rules', 1, 0), () => list('model', 1, 0, true));
    render(<ResultsPage />);
    await reading();
    fireEvent.pointerDown(window);
    await modelAnswers();
    const button = await showIt();
    expect(shownIds()).toBe('rules');
    fireEvent.click(button);
    await waitFor(() => expect(shownIds()).toBe('model'));
    expect(screen.queryByRole('button', { name: /results\.order\.show/ })).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('tabpanel'));
  });

  it.each(['has answered', 'is still reading'])('leaves the rows in place when the student stars one and the model %s', async (when) => {
    const modelAnswers = server(() => list('r1 r2 r3', 3, 0), () => list('m1 m2 r1', 3, 0, true));
    const { rerender } = render(<ResultsPage />);
    await reading();
    fireEvent.pointerDown(window);
    if (when === 'has answered') await modelAnswers();
    mockUseResultsInteractions.mockReturnValue(baseInteractions({ favs: new Set(['r2']) }));
    rerender(<ResultsPage />);
    await waitFor(() => expect(lastView().favorite_ids).toEqual(['r2']));
    await modelAnswers();
    await showIt();
    expect(shownIds()).toBe('r1 r2 r3');
  });

  it('opens on High Priority after all when the model finds professors for it', async () => {
    const modelAnswers = server(() => list('rules', 0, 7), () => list('model', 5, 7, true));
    render(<ResultsPage />);
    await waitFor(() => expect(lastView().tab).toBe('good_match'), { timeout: 4000 });
    await reading();
    await modelAnswers();
    await waitFor(() => expect(lastView().tab).toBe('high_priority'));
    await waitFor(() => expect(openTab()).toContain('results.tabs.highPriority'));
  });

  it('opens on High Priority when the student asks for an order that waited through a star', async () => {
    const modelAnswers = server(() => list('g1 g2', 0, 2), (view) => list(view.tab === 'good_match' ? 'm1 m2' : 'h1', 5, 2, true));
    const { rerender } = render(<ResultsPage />);
    await waitFor(() => expect(lastView().tab).toBe('good_match'), { timeout: 4000 });
    await reading();
    fireEvent.pointerDown(window);
    await modelAnswers();
    await showIt();
    // The list is asked for again under the star, and the model's with the button.
    mockUseResultsInteractions.mockReturnValue(baseInteractions({ favs: new Set(['g2']) }));
    rerender(<ResultsPage />);
    await waitFor(() => expect(lastView().favorite_ids).toEqual(['g2']));
    fireEvent.click(await showIt());
    await waitFor(() => expect(shownIds()).toBe('h1'));
    expect(openTab()).toContain('results.tabs.highPriority');
  });

  it.each([['opened by itself', true, 'results.tabs.highPriority'], ['a student named', undefined, 'results.tabs.goodMatch']])(
    'comes back to a tab that %s, and the order that waits opens accordingly', async (_what, opened, tab) => {
      const modelAnswers = server(() => list('g1 g2', 0, 2), (view) => list(view.tab === 'good_match' ? 'm1 m2' : 'h1', 5, 2, true));
      // The first visit, for the key of its request.
      const first = render(<ResultsPage />);
      await waitFor(() => expect(lastView().tab).toBe('good_match'), { timeout: 4000 });
      await reading();
      first.unmount();
      const [profile, view] = mockGetMatchView.mock.calls.at(-1)!;
      const ticket = writeResultSession({
        requestKey: resultRequestKey(profile, true, view), page: 1, cursors: [[1, null]], rules: true, ...(opened && { opened }),
        returnUrl: '/results?tab=good_match', showDismissed: false, anchorId: null, anchorOffset: null, scrollY: 0, viewedIds: [],
      })!;
      arrival.params = new URLSearchParams(`tab=good_match&${RESULT_SESSION_PARAM}=${ticket.id}`);
      mockGetMatchView.mockClear();
      render(<ResultsPage />);
      await screen.findByTestId('mock-match-list');
      // The tab is the one of the visit from the first request on.
      expect(new Set(mockGetMatchView.mock.calls.map((call) => call[1].tab))).toEqual(new Set(['good_match']));
      expect(openTab()).toContain('results.tabs.goodMatch');
      await modelAnswers();
      fireEvent.click(await showIt());
      await waitFor(() => expect(shownIds()).toBe(opened ? 'h1' : 'm1 m2'));
      expect(openTab()).toContain(tab);
    });

  it('keeps for the way back whether the student chose the tab', async () => {
    mockGetMatchView.mockImplementation(() => Promise.resolve(list('g1 g2', 0, 2)));
    render(<ResultsPage />);
    await waitFor(() => expect(lastView().tab).toBe('good_match'), { timeout: 4000 });
    const ticket = () => {
      const keys = Array.from({ length: sessionStorage.length }, (_, index) => sessionStorage.key(index)!);
      const saved = keys.filter((key) => key.startsWith(RESULT_SESSION_PREFIX)).map((key) => JSON.parse(sessionStorage.getItem(key)!));
      return (saved.at(-1) ?? {}) as { requestKey?: string; opened?: true };
    };
    await waitFor(() => expect(ticket()).toMatchObject({ requestKey: expect.stringContaining('good_match'), opened: true }));
    fireEvent.click(screen.getByRole('tab', { name: /results\.tabs\.reach/ }));
    await waitFor(() => expect(ticket().requestKey).toContain('"reach"'));
    expect(ticket()).not.toHaveProperty('opened');
  });

  it('opens on High Priority when the student turns the AI order on and it has professors for it', async () => {
    aiSwitch.stored = '0';
    await server(() => list('g1 g2', 0, 2), (view) => list(view.tab === 'good_match' ? 'm1 m2' : 'h1', 5, 2, true))();
    render(<ResultsPage />);
    await waitFor(() => expect(lastView().tab).toBe('good_match'), { timeout: 4000 });
    fireEvent.click(await screen.findByRole('button', { name: 'results.built.title' }));
    fireEvent.click(screen.getByRole('button', { name: 'results.built.order.turnOn' }));
    await waitFor(() => expect(shownIds()).toBe('h1'), { timeout: 4000 });
    expect(openTab()).toContain('results.tabs.highPriority');
  });

  it.each([
    ['used the list', () => fireEvent.pointerDown(window), () => true],
    ['searched in it',
      () => fireEvent.change(document.getElementById('results-search-input')!, { target: { value: 'chen' } }),
      () => lastView().search_query === 'chen'],
  ])('stays on the tab it opened on for a student who %s', async (_what, act_, asked) => {
    const modelAnswers = server(() => list('g1 g2', 0, 2), (view) => list(view.tab === 'good_match' ? 'g1 g2' : 'h1', 4, 2, true));
    render(<ResultsPage />);
    await waitFor(() => expect(lastView().tab).toBe('good_match'), { timeout: 4000 });
    await reading();
    act_();
    await waitFor(() => expect(asked()).toBe(true));
    await modelAnswers();
    await waitFor(() => expect(screen.getByTestId('results-order-status')).not.toHaveTextContent('results.order.reading'));
    await act(async () => {});
    expect(openTab()).toContain('results.tabs.goodMatch');
    expect(shownIds()).toBe('g1 g2');
  });

  it('stays on that tab when a type is chosen while the new order waits', async () => {
    const modelAnswers = server(() => list('g1 g2', 0, 2), () => list('g2 g1', 4, 2, true));
    render(<ResultsPage />);
    await waitFor(() => expect(lastView().tab).toBe('good_match'), { timeout: 4000 });
    await reading();
    fireEvent.pointerDown(window);
    await modelAnswers();
    await showIt();
    fireEvent.click(screen.getByRole('button', { name: 'results.kinds.summer_program' }));
    await waitFor(() => expect(lastView().opportunity_type).toBe('summer_program'));
    await screen.findByTestId('mock-match-list');
    expect(openTab()).toContain('results.tabs.goodMatch');
  });

  it('hands the list the topics that the model added', async () => {
    mockGetMatchView.mockResolvedValue({ ...list('model', 1, 0, true), interest_topics: ['robot learning'] });
    render(<ResultsPage />);
    await screen.findByTestId('mock-match-list');
    expect(lastMatchListProps?.addedTopics).toEqual(['robot learning']);
  });

  it.each([['the browser keeps the choice', false], ['the browser has no room for it', true]])('is off for this visit once switched off, where %s', async (_what, full) => {
    aiSwitch.full = full;
    render(<ResultsPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'results.built.title' }));
    mockGetMatchView.mockClear();
    fireEvent.click(screen.getByRole('button', { name: 'results.built.order.turnOff' }));
    expect(await screen.findByRole('button', { name: 'results.built.order.turnOn' })).toBeInTheDocument();
    expect(await screen.findByTestId('mock-match-list')).toBeInTheDocument();
    expect(mockGetMatchView.mock.calls.map((call) => call[2].llm)).toEqual([false]);
  });

  it('gives the keyboard back to its switch when the list has loaded without it', async () => {
    render(<ResultsPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'results.built.title' }));
    const turnOff = screen.getByRole('button', { name: 'results.built.order.turnOff' });
    turnOff.focus();
    fireEvent.click(turnOff);
    expect(turnOff).not.toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'results.built.order.turnOn' })).toHaveFocus();
    expect(mockGetMatchView.mock.calls.at(-1)?.[2]).toMatchObject({ llm: false });
  });
});

describe('ResultsPage — a student who gave no interests', () => {
  const blank = { ...TEST_PROFILE, research_interests: '' };
  const picks = () => screen.queryByTestId('topic-picks');
  const pick = (topic: string) => within(picks()!).getByRole('button', { name: topic });

  it.each([
    ['high_priority', 4, 'tab=reach'], ['good_match', 0, 'tab=reach'],
    // The first list opened on Good Match by itself.
    ['high_priority', 4, ''],
  ])('is asked for topics over the list, and the new list opens like a first one (%s, %i, %s)', async (opensOn, high_priority, query) => {
    acceptedProfile.current = blank;
    arrival.params = new URLSearchParams(query);
    mockGetMatchView.mockResolvedValue({
      ...MATCH_VIEW_RESPONSE, view_counts: { ...MATCH_VIEW_RESPONSE.view_counts, high_priority: 0, good_match: 7 },
    });
    const { rerender } = render(<ResultsPage />);
    await waitFor(() => expect(mockGetMatchView.mock.calls.at(-1)?.[1].tab).toBe(query ? 'reach' : 'good_match'));
    await screen.findByTestId('mock-match-list');
    // One thing asked at a time.
    expect(screen.queryByText(/results\.completeness\.summary/)).toBeNull();
    fireEvent.click(pick('Robotics'));
    fireEvent.click(pick('results.picks.apply'));
    expect(profileEdit.saved).toEqual([{ research_interests: 'Robotics' }]);
    mockGetMatchView.mockClear().mockResolvedValue({
      ...MATCH_VIEW_RESPONSE, view_counts: { ...MATCH_VIEW_RESPONSE.view_counts, high_priority, good_match: 7 },
    });
    acceptedProfile.current = { ...blank, research_interests: 'Robotics' };
    rerender(<ResultsPage />);
    await waitFor(() => expect(mockGetMatchView.mock.calls.at(-1)?.[1].tab).toBe(opensOn));
    await screen.findByTestId('mock-match-list');
    expect(picks()).toBeNull();
    expect(document.activeElement).toBe(screen.getByRole('tabpanel'));
  });

  it.each([
    ['gave interests', { ...TEST_PROFILE }, ''],
    ['wants a wide mix', { ...blank, exploring: true }, ''],
    ['is looking for a name', blank, 'q=chen'],
    ['looks at the starred rows', blank, 'tab=starred'],
  ])('is not asked when the student %s', async (_what, profile, query) => {
    acceptedProfile.current = profile;
    arrival.params = new URLSearchParams(query);
    render(<ResultsPage />);
    await screen.findByTestId('mock-match-list');
    expect(picks()).toBeNull();
  });

  it('is not told that AI re-orders the list, which reads their words', () => {
    mockGetMatchView.mockReturnValue(new Promise(() => {}));
    const firstSteps = [blank, TEST_PROFILE].map((profile) => {
      acceptedProfile.current = profile;
      const { unmount } = render(<ResultsPage />);
      const step = screen.getByRole('progressbar').getAttribute('aria-valuenow');
      unmount();
      return step;
    });
    expect(firstSteps).toEqual(['15', '12']);
  });

  it('is not asked again on the second page', async () => {
    acceptedProfile.current = blank;
    render(<ResultsPage />);
    await screen.findByTestId('mock-match-list');
    expect(picks()).not.toBeNull();
    act(() => (lastMatchListProps?.onPageChange as (page: number) => void)(2));
    expect(picks()).toBeNull();
  });

  it('is asked again when the account refused the topics, and can send the same ones or others', async () => {
    // This browser has them already.
    acceptedProfile.current = { ...blank, research_interests: 'Robotics' };
    profileEdit.state[1].failed = true;
    const { rerender } = render(<ResultsPage />);
    await screen.findByTestId('mock-match-list');
    expect(within(picks()!).getByRole('alert')).toHaveTextContent('results.picks.failed');
    fireEvent.click(pick('Robotics'));
    fireEvent.click(pick('results.picks.apply'));
    expect(profileEdit.retry).toHaveBeenCalledTimes(1);
    fireEvent.change(within(picks()!).getByRole('textbox'), { target: { value: 'soft robots' } });
    rerender(<ResultsPage />);
    fireEvent.click(pick('results.picks.apply'));
    expect(profileEdit.saved).toEqual([{ research_interests: 'soft robots' }]);
  });

  it('does not hand what one account picked to the next', async () => {
    acceptedProfile.current = blank;
    const { rerender } = render(<ResultsPage />);
    await screen.findByTestId('mock-match-list');
    fireEvent.click(pick('Robotics'));
    expect(pick('Robotics')).toHaveAttribute('aria-pressed', 'true');
    act(() => mockUseResultsInteractions.mock.calls.at(-1)?.[0]());
    acceptedProfile.cleared = false;
    mockUseResultsInteractions.mockReturnValue(baseInteractions({ identityGeneration: 1, ownerScopeKey: 'next-uid' }));
    rerender(<ResultsPage />);
    await screen.findByTestId('mock-match-list');
    expect(pick('Robotics')).toHaveAttribute('aria-pressed', 'false');
  });

  /** The account answers `commit` when told to. This browser has the edit
   *  before that, and the list goes by it. */
  const account = () => {
    const answers: Array<(status: string) => void> = [];
    profileEdit.real = true;
    profileEdit.commit.mockImplementation(() => new Promise((resolve) => {
      answers.push((status) => resolve({ durable: true, result: { status } }));
    }));
    return (status: string) => act(async () => { answers.shift()!(status); });
  };

  it.each([
    ['is confirmed', ['saved']],
    ['is refused once and then confirmed', ['conflict', 'saved']],
  ])('keeps the new list when it is here before the save %s', async (_what, statuses) => {
    const answers = account();
    acceptedProfile.current = blank;
    const { rerender } = render(<ResultsPage />);
    await screen.findByTestId('mock-match-list');
    fireEvent.click(pick('Robotics'));
    fireEvent.click(pick('results.picks.apply'));
    mockGetMatchView.mockClear();
    acceptedProfile.current = { ...blank, research_interests: 'Robotics' };
    rerender(<ResultsPage />);
    await screen.findByTestId('mock-match-list');
    const asked = mockGetMatchView.mock.calls.length;
    for (const status of statuses) {
      if (status === 'saved' && picks()) {
        act(() => pick('results.picks.apply').focus());
        fireEvent.click(pick('results.picks.apply'));
        // A browser takes the focus from a button that is switched off.
        act(() => (document.activeElement as HTMLElement).blur());
      }
      await answers(status);
      if (status === 'saved') expect(document.activeElement).toBe(screen.getByRole('tabpanel'));
      expect(screen.getByTestId('mock-match-list')).toBeInTheDocument();
      expect(picks() === null).toBe(status === 'saved');
      expect(screen.queryByRole('link', { name: 'results.picks.review' }) !== null).toBe(status === 'conflict');
    }
    expect(mockGetMatchView).toHaveBeenCalledTimes(asked);
  });

  it('keeps the list of every school when it is here before the save is confirmed', async () => {
    const answers = account();
    mockGetMatchView.mockResolvedValue({ ...MATCH_VIEW_RESPONSE, filtered_total: 60, has_more: true, next_cursor: 'page-2' });
    const { rerender } = render(<ResultsPage />);
    await screen.findByTestId('mock-match-list');
    act(() => (lastMatchListProps?.onPageChange as (page: number) => void)(2));
    await waitFor(() => expect(mockGetMatchView.mock.calls.at(-1)?.[2].cursor).toBe('page-2'));
    await screen.findByTestId('mock-match-list');
    fireEvent.click(screen.getByRole('button', { name: /results\.filtersMobileExpandAria/ }));
    fireEvent.click(screen.getByRole('button', { name: 'results.filters.crossSchool' }));
    mockGetMatchView.mockClear();
    acceptedProfile.current = { ...TEST_PROFILE, include_cross_school: true };
    rerender(<ResultsPage />);
    await screen.findByTestId('mock-match-list');
    await answers('saved');
    expect(screen.getByTestId('mock-match-list')).toBeInTheDocument();
    expect(lastMatchListProps?.page).toBe(1);
    expect(screen.queryByTestId('results-return-reset')).toBeNull();
  });

  it.each([['the topics', 1], ['the schools', 0]])('saves one change to the profile at a time: %s', async (_what, saving) => {
    acceptedProfile.current = blank;
    const { rerender } = render(<ResultsPage />);
    await screen.findByTestId('mock-match-list');
    fireEvent.click(pick('Robotics'));
    fireEvent.click(screen.getByRole('button', { name: /results\.filtersMobileExpandAria/ }));
    const schools = screen.getByRole('button', { name: 'results.filters.crossSchool' });
    expect(schools).toBeEnabled();
    expect(pick('results.picks.apply')).toBeEnabled();
    profileEdit.state[saving].busy = true;
    rerender(<ResultsPage />);
    expect(schools).toBeDisabled();
    expect(pick(saving ? 'results.picks.applying' : 'results.picks.apply')).toBeDisabled();
  });
});

describe('ResultsPage — High Priority when the student asks for it', () => {
  const lastTab = () => mockGetMatchView.mock.calls.at(-1)?.[1].tab;

  it('writes the chosen tab into the address, so a reload of an empty High Priority stays there', async () => {
    mockGetMatchView.mockResolvedValue({
      ...MATCH_VIEW_RESPONSE,
      view_counts: { ...MATCH_VIEW_RESPONSE.view_counts, high_priority: 0, good_match: 7 },
    });
    render(<ResultsPage />);
    await waitFor(() => expect(lastTab()).toBe('good_match'));
    await screen.findByTestId('mock-match-list');
    fireEvent.click(screen.getByRole('tab', { name: /results\.tabs\.highPriority/ }));
    await waitFor(() => expect(lastTab()).toBe('high_priority'));
    await waitFor(() => expect(window.location.search).toContain('tab=high_priority'));
  });

  it('opens an address that names High Priority on it, empty or not', async () => {
    arrival.params = new URLSearchParams('tab=high_priority');
    mockGetMatchView.mockResolvedValue({
      ...MATCH_VIEW_RESPONSE,
      view_counts: { ...MATCH_VIEW_RESPONSE.view_counts, high_priority: 0, good_match: 7 },
    });
    render(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());
    expect(mockGetMatchView.mock.calls.map(call => call[1].tab)).not.toContain('good_match');
  });
});

describe('ResultsPage — filters that arrive in the address', () => {
  it('counts them on the closed Filters button, and the panel opens with them set', async () => {
    arrival.params = new URLSearchParams('tab=all&paid=yes&type=summer_program');
    render(<ResultsPage />);
    await screen.findByTestId('mock-match-list');
    expect(mockGetMatchView.mock.calls.at(-1)?.[1]).toMatchObject({ paid: 'yes', opportunity_type: 'summer_program' });
    expect(screen.getByRole('button', { name: 'results.kinds.summer_program' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('combobox', { name: 'results.filters.paidAria' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: /results\.filtersMobileExpandAria \(results\.filtersMobileActive\)/ }));
    expect(screen.getByRole('combobox', { name: 'results.filters.paidAria' })).toHaveValue('yes');
  });

  it('asks for the programs for U.S. citizens only when an international student says to show them', async () => {
    acceptedProfile.current = { ...TEST_PROFILE, is_international: true };
    mockGetMatchView.mockResolvedValue({
      ...MATCH_VIEW_RESPONSE, view_counts: { ...MATCH_VIEW_RESPONSE.view_counts, citizens_only: 249 },
    });
    render(<ResultsPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'results.built.title' }));
    const showThem = screen.getByRole('button', { name: 'results.built.showCitizens' });
    showThem.focus();
    fireEvent.click(showThem);
    await waitFor(() => expect(mockGetMatchView.mock.calls.at(-1)?.[1]).toMatchObject({ intl: 'no' }));
    await waitFor(() => expect(window.location.search).toContain('intl=no'));
    // The note goes away while the list loads; the keyboard comes back to it.
    const hideThem = await screen.findByRole('button', { name: 'results.built.hideCitizens' });
    expect(showThem).not.toBeInTheDocument();
    expect(hideThem).toHaveFocus();
  });

  it('says that a search matched in another tab, and opens it', async () => {
    mockGetMatchView.mockResolvedValue({
      ...MATCH_VIEW_RESPONSE, results: [], filtered_total: 0,
      view_counts: { all: 1, high_priority: 0, good_match: 0, reach: 1, starred: 0 },
    });
    arrival.params = new URLSearchParams('tab=high_priority&q=Ada+Sample');
    render(<ResultsPage />);
    expect(await screen.findByText('results.empty.elsewhereOne')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'results.empty.showElsewhere' }));
    await waitFor(() => expect(mockGetMatchView.mock.calls.at(-1)?.[1]).toMatchObject({ tab: 'all' }));
  });
});

describe('ResultsPage — recover from an old explicit empty type selection', () => {
  it('offers profile editing instead of reload, without filling defaults or changing the stored profile', async () => {
    const emptyProfile = { ...TEST_PROFILE, seeking_types: [] };
    acceptedProfile.current = emptyProfile;
    const before = JSON.stringify(emptyProfile);
    routerRef.push.mockClear();
    mockGetMatchView.mockRejectedValue(new ApiError(422, 'MATCH_TYPE_REQUIRED', 'Select at least one opportunity type.', false));
    render(<ResultsPage />);
    const action = await screen.findByRole('button', { name: 'results.chooseOpportunityTypes' });
    expect(screen.getByText('home.validation.seekingRequired')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'common.retry' })).not.toBeInTheDocument();
    expect(screen.queryByText('MATCH_TYPE_REQUIRED')).not.toBeInTheDocument();
    expect(mockGetMatchView.mock.calls[0][0].seeking_types).toEqual([]);
    fireEvent.click(action);
    expect(routerRef.push).toHaveBeenCalledWith('/');
    expect(JSON.stringify(acceptedProfile.current)).toBe(before);
  });

  it.each([
    [422, 'OTHER_VALIDATION', 'Check the supplied value.'],
    [503, 'MATCH_BUSY', 'Matching is busy. Please retry shortly.'],
  ])('retains ordinary error and retry for %s / %s', async (status, code, message) => {
    mockGetMatchView.mockRejectedValue(new ApiError(status as number, code as string, message as string, status === 503));
    render(<ResultsPage />);
    expect(await screen.findByText(message as string)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'common.retry' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'results.chooseOpportunityTypes' })).not.toBeInTheDocument();
  });
});


describe('ResultsPage — when the schools on screen were last checked (checklist M10)', () => {
  const FRESHNESS = {
    schema: SCHOOL_FRESHNESS_SCHEMA,
    schools: {
      uiuc: { last_checked_at: '2026-10-12T12:00:00+00:00', status: 'partly_unchecked' },
      swarthmore: { last_checked_at: '2026-09-05T12:00:00+00:00', status: 'stale' },
    },
  };

  beforeEach(() => resetSchoolFreshnessForTests());
  afterEach(() => {
    vi.unstubAllGlobals();
    resetSchoolFreshnessForTests();
  });

  it('says when the home school was last checked, and names a stale school among the results', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => FRESHNESS }) as unknown as Response));
    // Already asked for on the profile page, as for a student arriving from it.
    await loadSchoolFreshness();
    mockGetMatchView.mockResolvedValue({
      ...MATCH_VIEW_RESPONSE,
      results: [{ ...MATCH_VIEW_RESPONSE.results[0], opportunity: { ...TEST_OPPORTUNITY, school: 'swarthmore' } }],
    });
    render(<ResultsPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'results.built.title' }));
    const block = await screen.findByTestId('results-school-freshness');
    expect(block).toHaveTextContent('schoolFreshness.resultsLastChecked');
    expect(block).toHaveTextContent('schoolFreshness.partlyUnchecked');
    expect(block).toHaveTextContent('schoolFreshness.resultsOtherStaleOne');
  });

  it('shows the results and no freshness line when the read fails', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => ({ ok: false, json: async () => null }) as unknown as Response));
    render(<ResultsPage />);
    await waitFor(() => expect(screen.getByTestId('mock-match-list')).toBeInTheDocument());
    await waitFor(() => expect(fetch).toHaveBeenCalledWith('/api/opportunities/freshness?schema=school-freshness-v2'));
    await act(async () => {});
    fireEvent.click(screen.getByRole('button', { name: 'results.built.title' }));
    expect(screen.queryByTestId('results-school-freshness')).toBeNull();
  });
});

it('keeps keyboard focus on the chosen category while its new server response is pending', async () => {
  render(<ResultsPage />);
  await screen.findByTestId('mock-match-list');
  let finish!: (view: typeof MATCH_VIEW_RESPONSE) => void;
  mockGetMatchView.mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
  const current = screen.getByRole('tab', { selected: true });
  current.focus();
  fireEvent.keyDown(current, { key: 'Home' });

  await waitFor(() => expect(screen.queryByTestId('mock-match-list')).not.toBeInTheDocument());
  const all = screen.getByRole('tab', { name: /results\.tabs\.all/ });
  expect(all).toHaveFocus();
  expect(all).toHaveAttribute('aria-selected', 'true');
  expect(all).not.toHaveAttribute('aria-controls');

  await act(async () => { finish(MATCH_VIEW_RESPONSE); });
  await screen.findByTestId('mock-match-list');
  expect(all).toHaveFocus();
  expect(screen.getByRole('tabpanel')).toHaveAttribute('aria-labelledby', all.id);
});
