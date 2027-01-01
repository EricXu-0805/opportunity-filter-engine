/* @vitest-environment jsdom */
// The page owns writing buffers independently of the result cards. These
// sentinel editors test mount identity, profile/target forwarding and action
// eligibility; the real editors' async/provider guards have their own tests.
import { describe, expect, it, vi, beforeEach } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';

import { useLayoutEffect, useState } from 'react';
import { advanceOwnerEpoch, captureOwnerToken, syncLocalIdentityOwner } from '@/lib/identity-owner';
import { resultRequestKey } from '@/lib/result-session';
import type { Opportunity, ProfileData } from '@/lib/types';

const { getMatchView, generateColdEmail } = vi.hoisted(() => ({
  getMatchView: vi.fn(),
  generateColdEmail: vi.fn(),
}));

vi.mock('@/lib/api', () => ({
  getMatchView,
  generateColdEmail,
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

vi.mock('@/i18n/client', () => ({ useT: () => ({ t: (key: string) => key }) }));
vi.mock('next/navigation', () => {
  const router = { push: () => {}, replace: (url: string) => profileFeed.replace(url) };
  const params = new URLSearchParams();
  return { useRouter: () => router, useSearchParams: () => params };
});
vi.mock('@/lib/auth-modal-context', () => ({ useAuthModal: () => ({ open: () => {} }) }));
vi.mock('@/lib/supabase', () => ({
  getAuthState: vi.fn().mockResolvedValue({
    user: null, isAnonymous: true, email: null, session: null,
  }),
  getStorageStatus: vi.fn().mockReturnValue({ status: 'synced', error: null }),
  onStorageStatusChange: () => () => {},
}));
vi.mock('@/lib/saved-searches', () => ({
  listSavedSearchDigests: vi.fn().mockResolvedValue(null),
  saveSearch: vi.fn(),
  setSavedSearchDigest: vi.fn(),
}));
vi.mock('@/lib/match-feedback', () => ({
  getMatchFeedback: vi.fn().mockResolvedValue(new Map()),
  setMatchFeedback: vi.fn(),
}));
vi.mock('./use-highlight-set', () => ({ useHighlightSet: () => new Set() }));
vi.mock('./use-saved-search-ack', () => ({ useSavedSearchAck: () => {} }));

// `data` is driven directly. The real loader refuses a whole page containing a
// closed row — correctly — so a non-actionable row can never arrive through
// it, and the interesting states here would be unreachable. What is being
// tested is the page's own guard on the state it holds: an id captured at
// click time, still held after the results underneath it changed.
const feed = vi.hoisted(() => ({ current: null as unknown, loading: false, error: null as string | null, holdValidation: false }));
vi.mock('./use-results-data', () => ({
  useResultsData: (...args: Parameters<typeof import('./use-results-data').useResultsData>) => {
    const [profile, semantic, view, page, , , , navigation] = args;
    useLayoutEffect(() => {
      if (profile && feed.current && !feed.loading && !feed.error && !feed.holdValidation) {
        navigation?.onValidated({ requestKey: resultRequestKey(profile, semantic, view), page, cursors: [[1, null]] }, captureOwnerToken());
      }
    }, [profile, semantic, view, page, navigation]);
    return {
    data: feed.current,
    setData: vi.fn(),
    loading: feed.loading,
    error: feed.error,
    showSlowHint: false,
    paginationReady: true,
    refining: false,
    refined: false,
    refineFailed: false,
  }; },
}));

const TEST_PROFILE = {
  institution: 'UIUC', college: 'Grainger', major: 'CS', grade: 'Sophomore',
  is_international: false, research_interests: 'machine learning', skills: [],
};
const profileFeed = vi.hoisted(() => ({ current: undefined as ProfileData | null | undefined, present: true, replace: vi.fn() }));
vi.mock('./use-results-profile-view', () => ({
  useAcceptedProfileView: () => ({
    accepted: { profile: profileFeed.current === undefined ? TEST_PROFILE : profileFeed.current, view: { token: captureOwnerToken() } }, accept: vi.fn(), clear: vi.fn(),
  }),
  useResultsProfileEdit: () => ({ busy: false, failed: false, save: vi.fn(), retry: vi.fn(), clear: vi.fn() }),
}));
vi.mock('./use-results-keyboard-nav', () => ({
  useResultsKeyboardNav: () => ({ focusedIdx: -1, setFocusedIdx: vi.fn() }),
}));
vi.mock('@/lib/use-local-storage-json', () => ({
  useHasLocalStorageKey: () => profileFeed.present,
  useLocalStorageJSON: (_key: string, transform?: (raw: unknown) => unknown) =>
    transform ? transform(null) : null,
  writeLocalStorageJSON: vi.fn().mockReturnValue(true),
}));
const ownerFeed = vi.hoisted(() => ({ uid: 'owner-1', generation: 1, ready: true, retire: null as (() => void) | null }));
vi.mock('./use-results-interactions', () => ({
  useResultsInteractions: (retire: () => void) => { ownerFeed.retire = retire; return ({
    favs: new Set(), interactions: new Map(), feedback: new Map(),
    ownerReady: ownerFeed.ready, ownerScopeKey: ownerFeed.uid, identityGeneration: ownerFeed.generation,
    favPending: new Set(), trackPending: new Set(),
    favSaveErrors: new Set(), trackSaveErrors: new Set(),
    toggleFavorite: vi.fn(), trackInteraction: vi.fn(),
    retryFavSave: vi.fn(), retryTrackSave: vi.fn(), submitFeedback: vi.fn(),
  }); },
}));

const modalHistory = vi.hoisted(() => ({ real: false, request: null as (() => boolean) | null, close: null as (() => void) | null }));
vi.mock('./use-result-modal-history', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./use-result-modal-history')>();
  return {
    useResultModalHistory: (...args: Parameters<typeof actual.useResultModalHistory>) => {
      modalHistory.request = args[3] ?? null; modalHistory.close = args[1];
      // Selected before mount; this regression needs the actual history lifecycle.
      if (modalHistory.real) actual.useResultModalHistory(...args);
    },
  };
});

vi.mock('@/components/CheckedColdEmailModal', () => ({
  default: function EmailEditor({ isOpen, opportunityId, profile, targetReady, reminderTarget, profileAvailable, onClose, profileRefresh }: {
    isOpen: boolean; opportunityId: string; profile: ProfileData; targetReady: boolean; reminderTarget?: Opportunity; profileAvailable?: boolean; onClose: () => void; profileRefresh?: { status: string };
  }) {
    const [text, setText] = useState('Original email');
    return isOpen ? <div role="dialog" data-testid="cold-email-modal" data-refresh={profileRefresh?.status}>
      <span data-testid="profile-available">{String(profileAvailable)}</span><button onClick={onClose}>Close email</button><span>target:{opportunityId}</span><span data-testid="editor-profile">{profile.research_interests}</span>
      <textarea aria-label="Email text" value={text} onChange={(event) => setText(event.target.value)} />
      <button type="button" disabled={!targetReady} onClick={() => generateColdEmail(opportunityId)}>Generate</button>
      <span data-testid="reminder-target">{reminderTarget?.id ?? 'unavailable'}</span>
    </div> : null;
  },
}));
vi.mock('@/components/ResumeWorkspaceModal', () => ({
  default: function ResumeEditor({ isOpen, opportunity, profile, targetReady, onClose, onCloseRequestChange, profileAvailable }: {
    isOpen: boolean; opportunity: Opportunity; profile: ProfileData; targetReady: boolean; profileAvailable?: boolean;
    onClose: () => void; onCloseRequestChange: (request: (() => boolean) | null) => void;
  }) {
    const [text, setText] = useState('Original résumé');
    const [confirmClose, setConfirmClose] = useState(false);
    useLayoutEffect(() => {
      onCloseRequestChange(() => { setConfirmClose(true); return false; });
      return () => onCloseRequestChange(null);
    }, [onCloseRequestChange]);
    return isOpen ? <div role="dialog" data-testid="resume-modal">
      <span data-testid="profile-available">{String(profileAvailable)}</span><span>target:{opportunity.id}</span><span data-testid="target-description">{opportunity.description_clean}</span>
      <span data-testid="editor-profile">{profile.research_interests}</span>
      <textarea aria-label="Résumé text" value={text} onChange={(event) => setText(event.target.value)} />
      <input aria-label="Include degree" type="checkbox" defaultChecked />
      <button type="button" disabled={!targetReady}>Adapt résumé</button>
      {confirmClose && <><button onClick={() => setConfirmClose(false)}>Keep editing</button><button onClick={onClose}>Discard</button></>}
    </div> : null;
  },
}));

const captured = vi.hoisted(() => ({
  draft: null as null | ((id: string) => void), resume: null as null | ((id: string) => void),
  draftReady: undefined as boolean | undefined,
}));
vi.mock('./MatchList', () => ({
  MatchList: (props: { onDraftEmail: (id: string) => void; onOpenResume: (id: string) => void; draftEmailReady: boolean }) => {
    captured.draft = props.onDraftEmail; captured.resume = props.onOpenResume; captured.draftReady = props.draftEmailReady;
    return <div data-testid="mock-match-list" />;
  },
}));
vi.mock('./ResultsHeader', () => ({ ResultsHeader: () => null }));

const ACTIONABLE_TRUTH = {
  listing_state: 'open',
  reference_only: false,
  actionable: true,
  accepting_state: 'accepting',
  reason_code: null,
  verified_at: null,
  expires_at: null,
} as const;

const CLOSED_TRUTH = {
  listing_state: 'closed',
  reference_only: false,
  actionable: false,
  accepting_state: 'not_accepting',
  reason_code: 'listing_closed',
  verified_at: null,
  expires_at: null,
} as const;

function result(id: string, truth: unknown) {
  return {
    opportunity_id: id,
    eligibility_score: 80, readiness_score: 80, upside_score: 80, final_score: 80,
    bucket: 'high_priority', reasons_fit: [], reasons_gap: [], next_steps: [],
    opportunity: {
      id, title: id, organization: 'Test University',
      opportunity_type: 'research', source_type: 'campus_program',
      target_truth: truth, paid: 'unknown', location: '',
      description_clean: '', keywords: [],
      eligibility: {
        international_friendly: 'unknown', preferred_year: [],
        majors: [], skills_required: [], citizenship_required: null,
      },
      application: {
        application_effort: 'unknown', requires_resume: 'unknown', contact_method: 'website',
      },
      metadata: { is_active: true, confidence_score: 1 },
    },
  };
}

function response(results: unknown[]) {
  return {
    total: results.length, high_priority: results.length, good_match: 0, reach: 0, low_fit: 0,
    results,
    returned_count: results.length, has_more: false, next_cursor: null,
    contract_version: 'match-view-v3-faculty-trust',
    target_truth_contract: 'target-truth-v2',
    view_start: 0, filtered_total: results.length,
    view_counts: {
      all: results.length, high_priority: results.length,
      good_match: 0, reach: 0, starred: 0,
    },
    view_id: 'view-1', result_set_id: 'set-1',
  };
}

/** Mount once. Every later step reuses THIS instance — see `refeed`. */
async function mountResults() {
  const { default: ResultsPage } = await import('./page');
  const view = render(<ResultsPage />);
  await waitFor(() => expect(captured.draft).not.toBeNull());
  return { view, ResultsPage };
}

/**
 * Swap the results underneath the SAME mounted page.
 *
 * Deliberately not a remount with a new key: unmounting destroys the dialog
 * whatever the guard does, so a test written that way passes with the guard
 * deleted. The refresh being modelled here does not remount anything — the
 * hook returns a new `data` and the page re-renders around it.
 */
async function refeed(
  view: Awaited<ReturnType<typeof mountResults>>['view'],
  ResultsPage: React.ComponentType,
  next: unknown,
) {
  feed.current = next;
  view.rerender(<ResultsPage />);
  await waitFor(() => expect(captured.draft).not.toBeNull());
}

async function openDialogFor(id: string) {
  const mounted = await mountResults();
  act(() => captured.draft!(id));
  await waitFor(() => {
    expect(screen.getByTestId('cold-email-modal')).toBeInTheDocument();
  });
  return mounted;
}

beforeEach(async () => {
  vi.clearAllMocks();
  modalHistory.real = false; profileFeed.replace.mockReset();
  window.history.replaceState({ __NA: true }, '', '/results');
  captured.draft = null; captured.resume = null; captured.draftReady = undefined;
  feed.current = null; feed.loading = false; feed.error = null; feed.holdValidation = false;
  profileFeed.current = undefined; profileFeed.present = true;
  ownerFeed.uid = 'owner-1'; ownerFeed.generation = 1; ownerFeed.ready = true;
  window.localStorage.clear();
  advanceOwnerEpoch('owner-1'); await syncLocalIdentityOwner('owner-1');
});

describe('Results keeps writing buffers while current target actions fail closed', () => {
  it('opens for a current actionable target and Generate works', async () => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    await openDialogFor('a');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    expect(generateColdEmail).toHaveBeenCalledWith('a');
    expect(screen.getByTestId('reminder-target')).toHaveTextContent('a');
  });

  it('reopens a retained canonical target offline and leaves the action pause to the forwarded refresh status', async () => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    await openDialogFor('a');
    const online = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    try {
      act(() => window.dispatchEvent(new Event('offline')));
      expect(screen.getByTestId('cold-email-modal')).toHaveAttribute('data-refresh', 'offline');
      fireEvent.click(screen.getByRole('button', { name: 'Close email' }));
      act(() => captured.draft!('a'));
      expect(await screen.findByTestId('cold-email-modal')).toHaveAttribute('data-refresh', 'offline');
      // Offline is not a closed or missing row: the page keeps the target
      // ready and pauses actions only through the forwarded status. The real
      // editor's sourceReady reads it via profileRefreshReady, which refuses
      // 'offline' (ProfileRefreshBanner.test.tsx); this sentinel does not, so
      // a click here would prove nothing about the provider.
      expect(screen.getByTestId('reminder-target')).toHaveTextContent('a');
      expect(screen.getByRole('button', { name: 'Generate' })).toBeEnabled();
    } finally { online.mockRestore(); }
  });

  it.each(['closed', 'missing', 'unready'] as const)('refuses both editors at entry when target/owner is %s', async (mode) => {
    feed.current = response([result('a', mode === 'closed' ? CLOSED_TRUTH : ACTIONABLE_TRUTH)]);
    ownerFeed.ready = mode !== 'unready';
    await mountResults();
    const id = mode === 'missing' ? 'never-existed' : 'a';
    act(() => { captured.draft!(id); captured.resume!(id); });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(generateColdEmail).not.toHaveBeenCalled();
  });

  it.each(['missing', 'closed', 'loading', 'error'] as const)('keeps the email edit but disables Generate and reminders while %s', async (mode) => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    const { view, ResultsPage } = await openDialogFor('a');
    const input = screen.getByRole('textbox', { name: 'Email text' });
    fireEvent.change(input, { target: { value: 'My unsaved email' } });
    feed.loading = mode === 'loading'; feed.error = mode === 'error' ? 'read failed' : null;
    const next = mode === 'closed' ? response([result('a', CLOSED_TRUTH)])
      : mode === 'missing' ? response([]) : mode === 'loading' ? null : feed.current;
    await refeed(view, ResultsPage, next);
    expect(screen.getByRole('textbox', { name: 'Email text' })).toBe(input);
    expect(input).toHaveValue('My unsaved email');
    expect(screen.getByRole('button', { name: 'Generate' })).toBeDisabled();
    expect(screen.getByTestId('reminder-target')).toHaveTextContent('unavailable');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    expect(generateColdEmail).not.toHaveBeenCalled();
  });

  it('restores actions only from a current same-id actionable row, preserving email edits', async () => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    const { view, ResultsPage } = await openDialogFor('a');
    fireEvent.change(screen.getByRole('textbox', { name: 'Email text' }), { target: { value: 'Keep my email' } });
    await refeed(view, ResultsPage, null);
    await refeed(view, ResultsPage, response([result('b', ACTIONABLE_TRUTH)]));
    expect(screen.getByRole('button', { name: 'Generate' })).toBeDisabled();
    await refeed(view, ResultsPage, response([result('a', CLOSED_TRUTH)]));
    expect(screen.getByRole('button', { name: 'Generate' })).toBeDisabled();
    await refeed(view, ResultsPage, response([result('a', ACTIONABLE_TRUTH)]));
    expect(screen.getByRole('button', { name: 'Generate' })).toBeEnabled();
    expect(screen.getByRole('textbox', { name: 'Email text' })).toHaveValue('Keep my email');
    fireEvent.click(screen.getByRole('button', { name: 'Generate' }));
    expect(generateColdEmail).toHaveBeenCalledTimes(1);
  });

  it('keeps the same résumé editor through rematch, missing rows and errors, and passes new profile/target content', async () => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    const { view, ResultsPage } = await mountResults();
    act(() => captured.resume!('a'));
    const input = await screen.findByRole('textbox', { name: 'Résumé text' });
    fireEvent.change(input, { target: { value: 'Unsubmitted résumé edit' } });
    fireEvent.click(screen.getByRole('checkbox', { name: 'Include degree' }));
    profileFeed.current = { ...TEST_PROFILE, research_interests: 'New confirmed interests' };
    feed.loading = true;
    await refeed(view, ResultsPage, null);
    expect(screen.queryByTestId('mock-match-list')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Adapt résumé' })).toBeDisabled();
    expect(screen.getByTestId('editor-profile')).toHaveTextContent('New confirmed interests');
    feed.loading = false;
    await refeed(view, ResultsPage, response([]));
    expect(screen.getByRole('textbox', { name: 'Résumé text' })).toBe(input);
    expect(input).toHaveValue('Unsubmitted résumé edit');
    expect(screen.getByRole('checkbox')).not.toBeChecked();
    feed.error = 'read failed';
    await refeed(view, ResultsPage, null);
    expect(input).toBeInTheDocument();
    feed.error = null;
    const refreshed = result('a', ACTIONABLE_TRUTH);
    refreshed.opportunity.description_clean = 'Updated target requirements';
    await refeed(view, ResultsPage, response([refreshed]));
    expect(screen.getByTestId('target-description')).toHaveTextContent('Updated target requirements');
    expect(screen.getByRole('button', { name: 'Adapt résumé' })).toBeEnabled();
    expect(input).toHaveValue('Unsubmitted résumé edit');
    expect(screen.getByRole('checkbox')).not.toBeChecked();
  });

  it('preserves the editor when the same owner profile is temporarily unavailable, without enabling actions', async () => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    const { view, ResultsPage } = await openDialogFor('a');
    const input = screen.getByRole('textbox', { name: 'Email text' });
    fireEvent.change(input, { target: { value: 'My retained email' } });
    profileFeed.current = null;
    await refeed(view, ResultsPage, feed.current);
    expect(screen.getByRole('textbox', { name: 'Email text' })).toBe(input);
    expect(input).toHaveValue('My retained email');
    expect(screen.getByRole('button', { name: 'Generate' })).toBeDisabled();
  });

  it.each(['email', 'resume'] as const)('retires the private %s buffer on an owner-generation transition even if the uid is unchanged', async (kind) => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    const { view, ResultsPage } = await mountResults();
    act(() => (kind === 'email' ? captured.draft : captured.resume)!('a'));
    await screen.findByRole('dialog');
    advanceOwnerEpoch(null); advanceOwnerEpoch('owner-1');
    await syncLocalIdentityOwner('owner-1');
    await refeed(view, ResultsPage, feed.current);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('revokes an open résumé immediately on the identity-change callback', async () => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    await mountResults();
    act(() => captured.resume!('a'));
    await screen.findByRole('dialog');
    act(() => ownerFeed.retire!());
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('keeps the résumé dirty-close guard connected while the list is absent', async () => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    const { view, ResultsPage } = await mountResults();
    act(() => captured.resume!('a'));
    const input = await screen.findByRole('textbox', { name: 'Résumé text' });
    fireEvent.change(input, { target: { value: 'Unsaved protected edit' } });
    await refeed(view, ResultsPage, null);
    act(() => { expect(modalHistory.request!()).toBe(false); });
    fireEvent.click(screen.getByRole('button', { name: 'Keep editing' }));
    expect(input).toHaveValue('Unsaved protected edit');
    act(() => { expect(modalHistory.request!()).toBe(false); });
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('does not silently retarget or replace an already open editor', async () => {
    feed.current = response([result('a', ACTIONABLE_TRUTH), result('b', ACTIONABLE_TRUTH)]);
    await openDialogFor('a');
    fireEvent.change(screen.getByRole('textbox', { name: 'Email text' }), { target: { value: 'My target A email' } });
    act(() => { captured.resume!('b'); captured.draft!('b'); });
    expect(screen.getAllByRole('dialog')).toHaveLength(1);
    expect(screen.getByTestId('cold-email-modal')).toHaveTextContent('target:a');
    expect(screen.getByRole('textbox', { name: 'Email text' })).toHaveValue('My target A email');
  });
});


describe('Results pre-action target binding', () => {
  it('withdraws the old target before the loading effect when a new profile has not validated a match page', async () => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    const { view, ResultsPage } = await openDialogFor('a');
    expect(screen.getByRole('button', { name: 'Generate' })).toBeEnabled();
    feed.holdValidation = true;
    profileFeed.current = { ...TEST_PROFILE, major: 'Physics' } as ProfileData;
    view.rerender(<ResultsPage />);
    // The old response is deliberately still present and loading is false.
    expect(screen.getByRole('button', { name: 'Generate' })).toBeDisabled();
    expect(screen.getByTestId('editor-profile')).toHaveTextContent('machine learning');
    feed.holdValidation = false; view.rerender(<ResultsPage />);
    expect(screen.getByRole('button', { name: 'Generate' })).toBeEnabled();
  });
});

// The cards' Draft Email used to stay live while openWritingSession was still
// refusing, so a click in that window opened nothing and was simply lost. The
// list is now told whether a click would open a draft, from the same checks.
describe('Results offers Draft Email only when a click opens a draft', () => {
  it.each(['owner unready', 'match page not validated'] as const)('%s: the cards are told not ready, and a click opens nothing', async (mode) => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    if (mode === 'owner unready') ownerFeed.ready = false;
    else feed.holdValidation = true;
    await mountResults();
    // The list is on screen with its rows: this is the window a student can click in.
    expect(screen.getByTestId('mock-match-list')).toBeInTheDocument();
    expect(captured.draftReady).toBe(false);
    act(() => captured.draft!('a'));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('turns ready together with the page, and the click then opens the draft', async () => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    ownerFeed.ready = false;
    const { view, ResultsPage } = await mountResults();
    expect(captured.draftReady).toBe(false);
    ownerFeed.ready = true;
    view.rerender(<ResultsPage />);
    await waitFor(() => expect(captured.draftReady).toBe(true));
    act(() => captured.draft!('a'));
    expect(await screen.findByTestId('cold-email-modal')).toBeInTheDocument();
  });

  it('withdraws readiness when a new profile has not yet validated a match page', async () => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    const { view, ResultsPage } = await mountResults();
    await waitFor(() => expect(captured.draftReady).toBe(true));
    feed.holdValidation = true;
    profileFeed.current = { ...TEST_PROFILE, major: 'Physics' } as ProfileData;
    view.rerender(<ResultsPage />);
    // The old rows are still present and loading is false, but a click would be refused.
    expect(captured.draftReady).toBe(false);
    act(() => captured.draft!('a'));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});

describe('Results whole-profile deletion while writing', () => {
  it.each(['email', 'resume'] as const)('exits %s to Home without a delayed modal Back restoring Results', async (kind) => {
    modalHistory.real = true;
    const queuedBack: (() => void)[] = [];
    vi.spyOn(window.history, 'back').mockImplementation(() => {
      // history.back is asynchronous in browsers. Deliver its popstate after
      // the host's router.replace to reproduce the competing navigation.
      queuedBack.push(() => {
        window.history.replaceState({ __NA: true }, '', '/results?tab=all&returnSession=old');
        window.dispatchEvent(new PopStateEvent('popstate', { state: window.history.state }));
      });
    });
    profileFeed.replace.mockImplementation((url: string) => {
      window.history.replaceState({ __NA: true, page: 'home' }, '', url);
    });
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    const { view, ResultsPage } = await mountResults();
    act(() => (kind === 'email' ? captured.draft : captured.resume)!('a'));
    const input = await screen.findByRole('textbox', { name: kind === 'email' ? 'Email text' : 'Résumé text' });
    fireEvent.change(input, { target: { value: 'Exact unsaved writing' } });
    expect(window.history.state.__ofeResultsModal).toEqual(expect.any(String));
    profileFeed.current = null; profileFeed.present = false;
    view.rerender(<ResultsPage />);
    expect(screen.getByRole('textbox')).toBe(input);
    expect(profileFeed.replace).not.toHaveBeenCalled();
    if (kind === 'email') fireEvent.click(screen.getByRole('button', { name: 'Close email' }));
    else {
      act(() => { modalHistory.request!(); });
      fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    }
    await waitFor(() => expect(profileFeed.replace).toHaveBeenCalledWith('/'));
    act(() => queuedBack.forEach((pop) => pop()));
    // A late filters/session effect while the outgoing page remains mounted
    // also has no authority to replace the destination with its old URL.
    view.rerender(<ResultsPage />);
    expect(window.location.pathname).toBe('/');
    expect(queuedBack).toHaveLength(0);
    expect(window.history.state.__ofeResultsModal).toBeUndefined();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(generateColdEmail).not.toHaveBeenCalled();
  });

  it.each(['email', 'resume'] as const)('keeps the current owner %s buffer after actual profile absence, with no redirect or usable old source', async (kind) => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    const { view, ResultsPage } = await mountResults();
    act(() => (kind === 'email' ? captured.draft : captured.resume)!('a'));
    const input = await screen.findByRole('textbox', { name: kind === 'email' ? 'Email text' : 'Résumé text' });
    fireEvent.change(input, { target: { value: 'Manual unsaved writing' } });
    profileFeed.current = null; profileFeed.present = false;
    view.rerender(<ResultsPage />);
    expect(screen.getByRole('textbox')).toBe(input);
    expect(input).toHaveValue('Manual unsaved writing');
    expect(screen.getByTestId('profile-available')).toHaveTextContent('false');
    expect(screen.getByRole('button', { name: kind === 'email' ? 'Generate' : 'Adapt résumé' })).toBeDisabled();
    expect(profileFeed.replace).not.toHaveBeenCalled();
    expect(generateColdEmail).not.toHaveBeenCalled();
    // Closing releases the retained session; the ordinary absent-profile path resumes.
    if (kind === 'email') fireEvent.click(screen.getByRole('button', { name: 'Close email' }));
    else { act(() => { modalHistory.request!(); }); fireEvent.click(screen.getByRole('button', { name: 'Discard' })); }
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await waitFor(() => expect(profileFeed.replace).toHaveBeenCalledWith('/'));
    act(() => { captured.draft!('a'); captured.resume!('a'); });
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('does not mistake a still-accepted old view for a live profile once the storage key is gone', async () => {
    feed.current = response([result('a', ACTIONABLE_TRUTH)]);
    const { view, ResultsPage } = await openDialogFor('a');
    profileFeed.present = false; // The view-accepting effect has not committed null yet.
    view.rerender(<ResultsPage />);
    expect(screen.getByRole('button', { name: 'Generate' })).toBeDisabled();
    expect(screen.getByTestId('profile-available')).toHaveTextContent('false');
    expect(profileFeed.replace).not.toHaveBeenCalled();
  });

  it('still redirects a cold visit without a profile or writing session', async () => {
    profileFeed.present = false; profileFeed.current = null;
    const { default: ResultsPage } = await import('./page');
    render(<ResultsPage />);
    await waitFor(() => expect(profileFeed.replace).toHaveBeenCalledWith('/'));
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });
});
