/*
 * /auth/callback tests — focused on R68's idempotency guard.
 *
 * The PKCE code_verifier is single-use: a successful first
 * exchangeCodeForSession() consumes and clears it. Re-landing on
 * /auth/callback with the same `?code=` (reload, back/forward, re-click
 * email link) then fires the wrong error: "PKCE code verifier not found
 * in storage" — even though the user IS signed in. These tests verify
 * that the page short-circuits to success on a permanent preflight
 * session and never even calls exchangeCodeForSession in that case.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

const mockGetAuthState = vi.fn();
const mockGetDataInventory = vi.fn();
const mockRedeemMerge = vi.fn();
const mockExchangeCodeForSession = vi.fn();
const mockVerifyOtp = vi.fn();
const mockRefreshSession = vi.fn();
const mockOAuthExisting = vi.fn();
const mockHydrateProfile = vi.fn();
const mockForgetMergedGuestRevision = vi.fn();
const mockFindLatestProfileArchive = vi.fn();
const mockSynchronizePushOwner = vi.fn();
const mockClearGrant = vi.fn();
const mockCarryDraft = vi.fn();
const replaceSpy = vi.fn();
const searchRef = { current: '?code=stub-code' };

vi.mock('@/lib/supabase', () => ({
  findLatestProfileArchive: (token: unknown) => mockFindLatestProfileArchive(token),
  getAuthState: () => mockGetAuthState(),
  getDataInventory: () => mockGetDataInventory(),
  clearMergeGrantSlot: () => mockClearGrant(),
  redeemPendingMerge: () => mockRedeemMerge(),
  signInExistingOAuth: (provider: string, redirect: string) => mockOAuthExisting(provider, redirect),
  supabase: {
    auth: {
      exchangeCodeForSession: (code: string) => mockExchangeCodeForSession(code),
      verifyOtp: (opts: { token_hash: string; type: string }) => mockVerifyOtp(opts),
      refreshSession: () => mockRefreshSession(),
    },
  },
}));

// Mocked (not the real profile-sync module) purely so the
// syncLocalIdentityOwner-boolean test below can OBSERVE whether it was
// called; every other test's default resolved value keeps prior assertions
// about the claim/clear decision (which is syncLocalIdentityOwner's job,
// not hydrateProfile's) unaffected.
vi.mock('@/lib/ai-sign-in-draft', () => ({ carryAiSignInDraft: (claimed: boolean) => mockCarryDraft(claimed) }));

vi.mock('@/lib/push', () => ({ synchronizePushOwner: () => mockSynchronizePushOwner() }));

vi.mock('@/lib/profile-sync', () => ({
  hydrateProfile: () => mockHydrateProfile(),
  forgetMergedGuestRevision: (token: unknown) => mockForgetMergedGuestRevision(token),
}));

// Cache URLSearchParams + stable t so every render returns the SAME
// reference. Otherwise `useEffect([params, t])` re-fires on every
// render, exhausting `mockResolvedValueOnce` queues and surfacing
// `Cannot read properties of undefined` after the queue runs out.
let cachedParams: URLSearchParams | null = null;
let cachedParamsKey: string | null = null;
const stableT = (key: string, vars?: Record<string, string | number>) => {
  if (vars && Object.keys(vars).length) {
    return `${key}:${Object.values(vars).join(',')}`;
  }
  return key;
};
const stableTApi = { t: stableT };

// One router for the life of the file, as Next gives a page: the countdown's
// effect depends on it, and with a new object on every render it starts over
// at each tick and never ends.
const router = { replace: replaceSpy, refresh: vi.fn(), push: vi.fn() };
vi.mock('next/navigation', () => ({
  useRouter: () => router,
  useSearchParams: () => {
    if (cachedParamsKey !== searchRef.current) {
      cachedParams = new URLSearchParams(searchRef.current);
      cachedParamsKey = searchRef.current;
    }
    return cachedParams!;
  },
}));

vi.mock('@/i18n/client', () => ({
  useT: () => stableTApi,
}));

// `payments` as shipped (off) unless a test opens it.
const release = vi.hoisted(() => ({ payments: false }));
vi.mock('@/lib/release-scope', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/release-scope')>();
  return {
    ...actual,
    RELEASE_SCOPE: { ...actual.RELEASE_SCOPE, get payments() { return release.payments; } },
  };
});

import { STORAGE_KEYS } from '@/lib/storage-keys';
import { advanceOwnerEpoch, getLocalOwnerState, syncLocalIdentityOwner } from '@/lib/identity-owner';
import { readMergedGuestProfile } from '@/lib/merged-guest-profile';

import CallbackPage from './page';
/** The marker is a versioned record now — {v:2, uid, generation, phase} — so
 *  these assert who owns the browser, not the encoding. */
function markerUid(): string | null {
  const raw = localStorage.getItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER);
  if (!raw) return null;
  return raw.startsWith('{') ? (JSON.parse(raw) as { uid: string }).uid : raw;
}


afterEach(async () => {
  cleanup();
});

beforeEach(async () => {
  // resetAllMocks (not clearAllMocks) wipes BOTH calls and any
  // mockResolvedValueOnce queue + mockResolvedValue implementations
  // from prior tests. Without this, a default `mockResolvedValue`
  // set in one test leaks into the next test's queue fallback.
  vi.resetAllMocks();
  release.payments = false;
  searchRef.current = '?code=stub-code';
  cachedParams = null;
  cachedParamsKey = null;
  sessionStorage.clear();
  mockGetDataInventory.mockResolvedValue(null);
  mockRedeemMerge.mockResolvedValue({ kind: 'none' });
  mockHydrateProfile.mockResolvedValue(undefined);
  mockForgetMergedGuestRevision.mockResolvedValue(true);
  mockFindLatestProfileArchive.mockResolvedValue(null);
  mockSynchronizePushOwner.mockResolvedValue(undefined);
  // identity-owner's module-level owner state is a singleton shared across
  // every test in this file (no per-test module reset) — force it back to
  // a known null baseline so a prior test's real uid transition can't leak
  // into the next test's own advanceOwnerEpochIfUnchanged CAS.
  advanceOwnerEpoch(null);
});

describe('CallbackPage — R68 idempotency guard', () => {
  it('skips exchange when already signed in as a permanent user (reload after success)', async () => {
    mockGetAuthState.mockResolvedValue({
      session: { user: { id: 'p' } },
      user: { id: 'p' },
      isAnonymous: false,
      email: 'eric@illinois.edu',
    });

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
    });
    expect(mockExchangeCodeForSession).not.toHaveBeenCalled();
    expect(mockVerifyOtp).not.toHaveBeenCalled();
  });

  it('still performs the exchange when only an anonymous session is present', async () => {
    mockGetAuthState
      // preflight
      .mockResolvedValueOnce({
        session: { user: { id: 'a' } },
        user: { id: 'a' },
        isAnonymous: true,
        email: null,
      })
      // post-exchange auth state read
      .mockResolvedValueOnce({
        session: { user: { id: 'p' } },
        user: { id: 'p' },
        isAnonymous: false,
        email: 'eric@illinois.edu',
      });
    mockExchangeCodeForSession.mockResolvedValue({ error: null });

    render(<CallbackPage />);

    await waitFor(() => {
      expect(mockExchangeCodeForSession).toHaveBeenCalledWith('stub-code');
    });
    await waitFor(() => {
      expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
    });
  });

  it('recovers when the exchange returns a stale-verifier error but the session is now permanent', async () => {
    mockGetAuthState
      // preflight: still anon (no race yet)
      .mockResolvedValueOnce({
        session: { user: { id: 'a' } },
        user: { id: 'a' },
        isAnonymous: true,
        email: null,
      })
      // post-exchange recovery check: an out-of-band onAuthStateChange
      // upgraded the session between preflight and exchange.
      .mockResolvedValueOnce({
        session: { user: { id: 'p' } },
        user: { id: 'p' },
        isAnonymous: false,
        email: 'eric@illinois.edu',
      });
    mockExchangeCodeForSession.mockResolvedValue({
      error: { message: 'PKCE code verifier not found in storage' },
    });

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
    });
    // We did try the exchange — only the post-check rescued us.
    expect(mockExchangeCodeForSession).toHaveBeenCalled();
  });

  it('renders the Flow B merge line when a pending merge moved data', async () => {
    mockGetAuthState.mockResolvedValue({
      session: { user: { id: 'p' } },
      user: { id: 'p' },
      isAnonymous: false,
      email: 'eric@illinois.edu',
    });
    mockRedeemMerge.mockResolvedValue({
      kind: 'success',
      summary: {
        merged: true,
        favorites: 2,
        interactions: 1,
        savedSearches: 0,
        attachmentsNotMoved: 1,
      },
    });

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByTestId('callback-merge-line')).toBeInTheDocument();
    });
    // prefix + the two non-zero counts + the attachments caveat
    expect(screen.getByTestId('callback-merge-line').textContent).toContain('auth.callback.mergePrefix');
    expect(screen.getByTestId('callback-merge-line').textContent).toContain('auth.callback.invFavorites:2');
    expect(screen.getByTestId('callback-merge-line').textContent).toContain('auth.callback.mergeAttachmentsCaveat:1');
  });

  // push.ts leaves a guest's reminder subscription muted while the grant is
  // pending (SIGNED_IN fires before the redemption). Nothing else would look
  // at it again before the next page load.
  it('checks the reminder subscription again once the merge has answered, not before', async () => {
    mockGetAuthState.mockResolvedValue({
      session: { user: { id: 'p' } },
      user: { id: 'p' },
      isAnonymous: false,
      email: 'student@example.edu',
    });
    let answer!: (outcome: unknown) => void;
    mockRedeemMerge.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    mockSynchronizePushOwner.mockRejectedValue(new Error('push unavailable'));

    render(<CallbackPage />);

    await waitFor(() => expect(mockRedeemMerge).toHaveBeenCalled());
    expect(mockSynchronizePushOwner).not.toHaveBeenCalled();
    answer({ kind: 'success', summary: { merged: true, favorites: 0, interactions: 0, savedSearches: 0 } });
    await waitFor(() => expect(mockSynchronizePushOwner).toHaveBeenCalledOnce());
    // A push failure is not a sign-in failure.
    await waitFor(() => {
      expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
    });
  });

  it('clears the merge grant only once the guest\'s local data is the account\'s', async () => {
    // Until then the grant is what keeps another open tab from sweeping it.
    advanceOwnerEpoch('guest');
    await syncLocalIdentityOwner('guest');
    mockGetAuthState.mockResolvedValue({ session: { user: { id: 'p' } }, user: { id: 'p' }, isAnonymous: false, email: 'student@example.edu' });
    mockRedeemMerge.mockResolvedValue({ kind: 'success', summary: { merged: true, favorites: 0, interactions: 0, savedSearches: 0 } });
    const order: string[] = [];
    const uid = () => JSON.parse(localStorage.getItem('ofe_local_identity_owner') ?? '{}').uid;
    mockClearGrant.mockImplementation(() => { order.push(`clear while owned by ${uid()}`); });
    mockSynchronizePushOwner.mockImplementation(async () => { order.push('push'); });

    render(<CallbackPage />);

    await waitFor(() => expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument());
    expect(order).toEqual(['clear while owned by p', 'push']);
  });

  it('clears the merge grant when the claim throws', async () => {
    advanceOwnerEpoch('guest');
    await syncLocalIdentityOwner('guest');
    mockGetAuthState.mockResolvedValue({ session: { user: { id: 'p' } }, user: { id: 'p' }, isAnonymous: false, email: 'student@example.edu' });
    mockRedeemMerge.mockResolvedValue({ kind: 'success', summary: { merged: true, favorites: 0, interactions: 0, savedSearches: 0 } });
    const refused = vi.spyOn(navigator.locks, 'request').mockRejectedValue(new DOMException('refused', 'SecurityError'));
    const unhandled = vi.fn();
    process.on('unhandledRejection', unhandled);
    try {
      render(<CallbackPage />);
      await waitFor(() => expect(mockClearGrant).toHaveBeenCalledOnce());
      await new Promise((resolve) => setTimeout(resolve, 20));
    } finally { refused.mockRestore(); process.off('unhandledRejection', unhandled); }
  });

  it('shows NO merge line when there was no pending merge', async () => {
    mockGetAuthState.mockResolvedValue({
      session: { user: { id: 'p' } },
      user: { id: 'p' },
      isAnonymous: false,
      email: 'eric@illinois.edu',
    });
    mockRedeemMerge.mockResolvedValue({ kind: 'none' });

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('callback-merge-line')).not.toBeInTheDocument();
  });

  // W6 wiring: the callback page calls the REAL identity-owner module (only
  // @/lib/supabase is mocked here), so these two pin the claim/clear decision
  // it makes after redeeming (or failing to redeem) a Flow B merge grant.
  it('claims the guest\'s local data for the new uid after a successful merge', async () => {
    localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, 'anon-uid');
    localStorage.setItem(STORAGE_KEYS.CUSTOM_IMPORTS, '[{"id":"custom-1"}]');
    mockGetAuthState.mockResolvedValue({
      session: { user: { id: 'p' } },
      user: { id: 'p' },
      isAnonymous: false,
      email: 'eric@illinois.edu',
    });
    mockRedeemMerge.mockResolvedValue({
      kind: 'success',
      summary: {
        merged: true,
        favorites: 0,
        interactions: 0,
        savedSearches: 0,
        attachmentsNotMoved: 0,
      },
    });

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
    });
    expect(markerUid()).toBe('p');
    expect(localStorage.getItem(STORAGE_KEYS.CUSTOM_IMPORTS)).toBe('[{"id":"custom-1"}]');
  });

  describe('the profile the merge kept', () => {
    const signedIn = { session: { user: { id: 'p' } }, user: { id: 'p' }, isAnonymous: false, email: 'eric@illinois.edu' };
    const ARCHIVE = '6f1c2b9e-0d4a-4c1e-9a57-3f2d8e1b7c40';
    const merged = (profile: string) => ({
      kind: 'success',
      summary: { merged: true, favorites: 1, interactions: 0, savedSearches: 0, attachmentsNotMoved: 0, profile },
    });

    it.each(['kept_target_saved_other_as_version', 'kept_target'])(
      'forgets the guest revision for the new account before re-reading when the account kept its own profile (%s)',
      async (profile) => {
        localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, 'anon-uid');
        mockGetAuthState.mockResolvedValue(signedIn);
        mockRedeemMerge.mockResolvedValue(merged(profile));

        render(<CallbackPage />);

        await waitFor(() => {
          expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
        });
        expect(mockForgetMergedGuestRevision).toHaveBeenCalledTimes(1);
        expect(mockForgetMergedGuestRevision.mock.calls[0][0]).toMatchObject({ uid: 'p' });
        expect(mockForgetMergedGuestRevision.mock.invocationCallOrder[0])
          .toBeLessThan(mockHydrateProfile.mock.invocationCallOrder[0]);
      },
    );

    it.each([
      ['kept_target_saved_other_as_version', true],
      ['kept_target', false],
      ['adopted', false],
    ])('tells Home about an archived guest profile only when the merge saved one (%s)', async (profile, archived) => {
      localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, 'anon-uid');
      mockGetAuthState.mockResolvedValue(signedIn);
      mockRedeemMerge.mockResolvedValue(merged(profile));
      mockFindLatestProfileArchive.mockResolvedValue(ARCHIVE);

      render(<CallbackPage />);

      await waitFor(() => {
        expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
      });
      // Read as the account the browser now belongs to.
      expect(markerUid()).toBe('p');
      // The notice names the row this merge archived, read for this account
      // straight after the merge, before anything else reads the profile.
      expect(readMergedGuestProfile()).toBe(archived ? ARCHIVE : null);
      if (archived) {
        expect(mockFindLatestProfileArchive).toHaveBeenCalledOnce();
        expect(mockFindLatestProfileArchive.mock.calls[0][0]).toMatchObject({ uid: 'p' });
        expect(mockFindLatestProfileArchive.mock.invocationCallOrder[0])
          .toBeLessThan(mockHydrateProfile.mock.invocationCallOrder[0]);
      } else {
        expect(mockFindLatestProfileArchive).not.toHaveBeenCalled();
      }
    });

    it.each([
      ['the archive could not be found', () => mockFindLatestProfileArchive.mockResolvedValue(null)],
      ['the lookup failed', () => mockFindLatestProfileArchive.mockRejectedValue(new Error('offline'))],
    ])('offers no restore when %s, since no other row may stand in for it', async (_case, arrange) => {
      localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, 'anon-uid');
      mockGetAuthState.mockResolvedValue(signedIn);
      mockRedeemMerge.mockResolvedValue(merged('kept_target_saved_other_as_version'));
      arrange();

      render(<CallbackPage />);

      await waitFor(() => {
        expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
      });
      expect(readMergedGuestProfile()).toBeNull();
      expect(mockHydrateProfile).toHaveBeenCalled();
    });

    // What belongs to the claim follows the claim; what belongs to the merge
    // (the guest's archived profile is in the account's history) does not.
    it.each([
      ['the guest who signed in', 'anon-uid', true],
      ['an earlier guest', 'earlier-guest', false],
    ])('carries the draft and forgets the revision only if the browser\'s data was of %s', async (_whose, owner, claimed) => {
      localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, owner);
      localStorage.setItem(STORAGE_KEYS.CUSTOM_IMPORTS, '[{"id":"custom-1"}]');
      mockGetAuthState.mockResolvedValue(signedIn);
      mockRedeemMerge.mockResolvedValue({ ...merged('kept_target_saved_other_as_version'), guestUid: 'anon-uid' });
      mockFindLatestProfileArchive.mockResolvedValue(ARCHIVE);

      render(<CallbackPage />);

      await waitFor(() => {
        expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
      });
      expect(getLocalOwnerState()).toEqual({ uid: 'p', status: 'ready' });
      expect(localStorage.getItem(STORAGE_KEYS.CUSTOM_IMPORTS)).toBe(claimed ? '[{"id":"custom-1"}]' : null);
      expect(mockCarryDraft.mock.calls).toEqual([[claimed]]);
      expect(mockForgetMergedGuestRevision).toHaveBeenCalledTimes(claimed ? 1 : 0);
      expect(readMergedGuestProfile()).toBe(ARCHIVE);
      expect(screen.getByTestId('callback-merge-line')).toBeInTheDocument();
    });

    it('keeps the revision when the account adopted this browser\'s row', async () => {
      localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, 'anon-uid');
      mockGetAuthState.mockResolvedValue(signedIn);
      mockRedeemMerge.mockResolvedValue(merged('adopted'));

      render(<CallbackPage />);

      await waitFor(() => {
        expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
      });
      expect(mockHydrateProfile).toHaveBeenCalledTimes(1);
      expect(mockForgetMergedGuestRevision).not.toHaveBeenCalled();
    });

    it('keeps the revision when nothing was merged', async () => {
      mockGetAuthState.mockResolvedValue(signedIn);
      mockRedeemMerge.mockResolvedValue({
        kind: 'success',
        summary: { merged: false, favorites: 0, interactions: 0, savedSearches: 0, attachmentsNotMoved: 0 },
      });

      render(<CallbackPage />);

      await waitFor(() => {
        expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
      });
      expect(mockForgetMergedGuestRevision).not.toHaveBeenCalled();
    });
  });

  it('clears the previous identity\'s local data on a plain (non-merge) sign-in', async () => {
    localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, 'anon-uid');
    localStorage.setItem(STORAGE_KEYS.CUSTOM_IMPORTS, '[{"id":"custom-1"}]');
    mockGetAuthState.mockResolvedValue({
      session: { user: { id: 'p' } },
      user: { id: 'p' },
      isAnonymous: false,
      email: 'eric@illinois.edu',
    });
    mockRedeemMerge.mockResolvedValue({ kind: 'none' });

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
    });
    expect(markerUid()).toBe('p');
    expect(localStorage.getItem(STORAGE_KEYS.CUSTOM_IMPORTS)).toBeNull();
  });

  // B3-B7 hardening: a redemption outcome that could not be CONFIRMED
  // (network drop mid-RPC) must never be silently treated the same as
  // "nothing to merge" — the old code collapsed both into `null` and
  // always showed success.
  it('shows merge-failed (never a silent success) when redemption could not be confirmed, and Retry re-attempts with a fresh identity read', async () => {
    mockGetAuthState.mockResolvedValue({
      session: { user: { id: 'p' } },
      user: { id: 'p' },
      isAnonymous: false,
      email: 'eric@illinois.edu',
    });
    mockRedeemMerge.mockResolvedValueOnce({ kind: 'failed' });

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.mergeFailedTitle')).toBeInTheDocument();
    });
    expect(screen.queryByText('auth.callback.successTitle')).not.toBeInTheDocument();

    mockRedeemMerge.mockResolvedValueOnce({ kind: 'none' });
    fireEvent.click(screen.getByTestId('callback-merge-retry'));

    await waitFor(() => {
      expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
    });
    expect(mockRedeemMerge).toHaveBeenCalledTimes(2);
  });

  it('retrying after the user got signed out in between shows the generic error, not another silent success', async () => {
    mockGetAuthState.mockResolvedValueOnce({
      session: { user: { id: 'p' } },
      user: { id: 'p' },
      isAnonymous: false,
      email: 'eric@illinois.edu',
    });
    mockRedeemMerge.mockResolvedValueOnce({ kind: 'failed' });

    render(<CallbackPage />);
    await waitFor(() => {
      expect(screen.getByText('auth.callback.mergeFailedTitle')).toBeInTheDocument();
    });

    mockGetAuthState.mockResolvedValueOnce({
      session: null, user: null, isAnonymous: false, email: null,
    });
    fireEvent.click(screen.getByTestId('callback-merge-retry'));

    await waitFor(() => {
      expect(screen.getByText('auth.callback.errTitle')).toBeInTheDocument();
    });
    expect(screen.queryByText('auth.callback.successTitle')).not.toBeInTheDocument();
    // No second redeem attempt without a real identity to attach it to.
    expect(mockRedeemMerge).toHaveBeenCalledTimes(1);
  });

  it('does not call hydrateProfile when syncLocalIdentityOwner cannot verify local ownership after a merge, even though the account itself genuinely signed in', async () => {
    mockGetAuthState.mockResolvedValue({
      session: { user: { id: 'p' } },
      user: { id: 'p' },
      isAnonymous: false,
      email: 'eric@illinois.edu',
    });
    mockRedeemMerge.mockResolvedValue({
      kind: 'success',
      summary: { merged: true, favorites: 1, interactions: 0, savedSearches: 0, attachmentsNotMoved: 0 },
    });

    // Force syncLocalIdentityOwner to fail closed: the marker write can
    // never be confirmed (setItem throws), same fail-closed contract every
    // other write-verification in this session relies on.
    const original = window.localStorage;
    const store = new Map<string, string>();
    Object.defineProperty(window, 'localStorage', {
      value: {
        getItem: (k: string) => store.get(k) ?? null,
        setItem: () => { throw new Error('storage broken'); },
        removeItem: (k: string) => { store.delete(k); },
        clear: () => store.clear(),
        key: (i: number) => Array.from(store.keys())[i] ?? null,
        get length() { return store.size; },
      },
      configurable: true,
    });
    try {
      render(<CallbackPage />);
      // The ACCOUNT sign-in genuinely succeeded — the success screen still
      // shows. Only the local-cache claim is degraded.
      await waitFor(() => {
        expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
      });
    } finally {
      Object.defineProperty(window, 'localStorage', { value: original, configurable: true });
    }
    expect(mockHydrateProfile).not.toHaveBeenCalled();
  });

  it('a live identity event racing while the merge RPC is in flight is NOT clobbered by finishSignedIn\'s own stale uid resolution', async () => {
    let resolveRedeem!: (v: { kind: 'none' }) => void;
    mockRedeemMerge.mockReturnValueOnce(new Promise((r) => { resolveRedeem = r; }));
    mockGetAuthState.mockResolvedValue({
      session: { user: { id: 'p' } },
      user: { id: 'p' },
      isAnonymous: false,
      email: 'eric@illinois.edu',
    });

    render(<CallbackPage />);
    await waitFor(() => expect(mockRedeemMerge).toHaveBeenCalled());

    // A live event elsewhere advances the REAL shared owner to a DIFFERENT
    // uid while this page's own redeem RPC is still pending.
    await act(async () => {
      advanceOwnerEpoch('live-other-uid');
      await syncLocalIdentityOwner('live-other-uid');
    });

    resolveRedeem({ kind: 'none' });
    await waitFor(() => {
      expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
    });

    // finishSignedIn's own stale resolution ('p') must NOT have rolled the
    // shared owner back over the live event's — 'live-other-uid' is still
    // the confirmed, ready owner.
    expect(getLocalOwnerState()).toEqual({ uid: 'live-other-uid', status: 'ready' });
  });

  it('shows the error page when exchange fails AND no session is established', async () => {
    mockGetAuthState
      .mockResolvedValueOnce({
        session: null,
        user: null,
        isAnonymous: false,
        email: null,
      })
      .mockResolvedValueOnce({
        session: null,
        user: null,
        isAnonymous: false,
        email: null,
      });
    mockExchangeCodeForSession.mockResolvedValue({
      error: { message: 'PKCE code verifier not found in storage' },
    });

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.errTitle')).toBeInTheDocument();
    });
    expect(screen.getByText('PKCE code verifier not found in storage')).toBeInTheDocument();
  });

  describe('an anonymous guest adding an email (in-place conversion)', () => {
    // supabase-js updateUser({ email }) saves the session and drops the PKCE
    // verifier it just created; GoTrue confirms the change when the link is
    // opened, then redirects here with a code nobody can exchange.
    const guest = { session: { user: { id: 'a' } }, user: { id: 'a' }, isAnonymous: true, email: null };
    const converted = { session: { user: { id: 'a' } }, user: { id: 'a' }, isAnonymous: false, email: 'guest@illinois.edu' };
    const verifierMissing = { error: { message: 'PKCE code verifier not found in storage' } };

    it('finishes sign-in when a refresh shows this browser\'s own account is now permanent', async () => {
      mockGetAuthState
        .mockResolvedValueOnce(guest)
        .mockResolvedValueOnce(guest)
        .mockResolvedValueOnce(converted);
      mockExchangeCodeForSession.mockResolvedValue(verifierMissing);
      mockRefreshSession.mockResolvedValue({ data: { session: converted.session }, error: null });

      render(<CallbackPage />);

      await waitFor(() => {
        expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
      });
      expect(screen.getByText('auth.callback.signedInAs:guest@illinois.edu')).toBeInTheDocument();
      expect(mockRefreshSession).toHaveBeenCalledTimes(1);
      expect(markerUid()).toBe('a');
    });

    it('keeps the error when the refreshed session is still anonymous', async () => {
      mockGetAuthState.mockResolvedValue(guest);
      mockExchangeCodeForSession.mockResolvedValue(verifierMissing);
      mockRefreshSession.mockResolvedValue({ data: { session: guest.session }, error: null });

      render(<CallbackPage />);

      await waitFor(() => {
        expect(screen.getByText('auth.callback.errTitle')).toBeInTheDocument();
      });
      expect(screen.getByText('PKCE code verifier not found in storage')).toBeInTheDocument();
      expect(mockRefreshSession).toHaveBeenCalledTimes(1);
    });

    it('keeps the error when the refresh itself fails', async () => {
      mockGetAuthState.mockResolvedValue(guest);
      mockExchangeCodeForSession.mockResolvedValue(verifierMissing);
      mockRefreshSession.mockResolvedValue({ data: { session: null }, error: { message: 'Invalid Refresh Token' } });

      render(<CallbackPage />);

      await waitFor(() => {
        expect(screen.getByText('auth.callback.errTitle')).toBeInTheDocument();
      });
      expect(screen.getByText('PKCE code verifier not found in storage')).toBeInTheDocument();
      expect(mockGetAuthState).toHaveBeenCalledTimes(2);
    });

    it('does not refresh when this browser has no session to refresh', async () => {
      mockGetAuthState.mockResolvedValue({ session: null, user: null, isAnonymous: false, email: null });
      mockExchangeCodeForSession.mockResolvedValue(verifierMissing);

      render(<CallbackPage />);

      await waitFor(() => {
        expect(screen.getByText('auth.callback.errTitle')).toBeInTheDocument();
      });
      expect(mockRefreshSession).not.toHaveBeenCalled();
    });
  });

  it('takes the verifyOtp branch when token_hash + type are present (default email template)', async () => {
    searchRef.current = '?token_hash=abcdef&type=magiclink';
    mockGetAuthState
      .mockResolvedValueOnce({
        session: null,
        user: null,
        isAnonymous: false,
        email: null,
      })
      .mockResolvedValueOnce({
        session: { user: { id: 'p' } },
        user: { id: 'p' },
        isAnonymous: false,
        email: 'eric@illinois.edu',
      });
    mockVerifyOtp.mockResolvedValue({ error: null });

    render(<CallbackPage />);

    await waitFor(() => {
      expect(mockVerifyOtp).toHaveBeenCalledWith({
        token_hash: 'abcdef',
        type: 'magiclink',
      });
    });
    await waitFor(() => {
      expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
    });
    expect(mockExchangeCodeForSession).not.toHaveBeenCalled();
  });

  it('shows the missing-code error when neither shape is present in the URL', async () => {
    searchRef.current = '';
    mockGetAuthState.mockResolvedValueOnce({
      session: null,
      user: null,
      isAnonymous: false,
      email: null,
    });

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.errTitle')).toBeInTheDocument();
    });
    expect(screen.getByText('auth.callback.errMissingCode')).toBeInTheDocument();
  });
});

// linkIdentity conflict: GoTrue detects "this OAuth identity already
// belongs to ANOTHER user" only after the provider consent, so the
// failure lands on /auth/callback as error query params with
// error_code=identity_already_exists — not as a rejected linkIdentity()
// call in the modal. The callback must show the dedicated recovery
// screen (sign in to the existing account via plain OAuth) instead of
// the generic magic-link error copy.
describe('CallbackPage — linkIdentity conflict (identity_already_exists)', () => {
  const CONFLICT_QS =
    '?error=server_error&error_code=identity_already_exists' +
    '&error_description=Identity+is+already+linked+to+another+user';

  it('shows the identity-conflict screen instead of the generic error', async () => {
    searchRef.current = CONFLICT_QS;

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.identityTakenTitle')).toBeInTheDocument();
    });
    expect(screen.queryByText('auth.callback.errTitle')).toBeNull();
    expect(mockExchangeCodeForSession).not.toHaveBeenCalled();
    expect(mockVerifyOtp).not.toHaveBeenCalled();
  });

  it('offers plain sign-in with the provider stashed before the link redirect', async () => {
    sessionStorage.setItem('ofe_oauth_link_provider', 'google');
    searchRef.current = CONFLICT_QS;
    mockOAuthExisting.mockResolvedValue({ ok: true, mode: 'sign-in', message: 'redirecting' });

    render(<CallbackPage />);

    const btn = await screen.findByTestId('callback-oauth-signin-existing');
    fireEvent.click(btn);
    await waitFor(() => {
      expect(mockOAuthExisting).toHaveBeenCalledWith('google', 'http://localhost:3000/auth/callback');
    });
  });

  it('hides the sign-in CTA when no provider was stashed (still shows the explanation)', async () => {
    searchRef.current = CONFLICT_QS;

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.identityTakenTitle')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('callback-oauth-signin-existing')).toBeNull();
  });

  it('discards a stale azure stash and cannot offer Microsoft OAuth recovery', async () => {
    sessionStorage.setItem('ofe_oauth_link_provider', 'azure');
    searchRef.current = CONFLICT_QS;

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.identityTakenTitle')).toBeInTheDocument();
    });
    expect(sessionStorage.getItem('ofe_oauth_link_provider')).toBeNull();
    expect(screen.queryByTestId('callback-oauth-signin-existing')).toBeNull();
    expect(mockOAuthExisting).not.toHaveBeenCalled();
  });

  it('ignores a hand-written provider=azure callback parameter', async () => {
    searchRef.current = `${CONFLICT_QS}&provider=azure`;

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.identityTakenTitle')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('callback-oauth-signin-existing')).toBeNull();
    expect(mockOAuthExisting).not.toHaveBeenCalled();
  });

  it('keeps the generic error screen for non-conflict OAuth errors (behavior pin)', async () => {
    searchRef.current = '?error=access_denied&error_description=User+denied+access';

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.errTitle')).toBeInTheDocument();
    });
    expect(screen.getByText('User denied access')).toBeInTheDocument();
    expect(screen.queryByTestId('callback-oauth-signin-existing')).toBeNull();
  });
});

// email_exists conflict: a guest's anonymous session tries to link an
// OAuth identity whose EMAIL already belongs to an existing email-based
// account (GoTrue rejects with error_code=email_exists, "A user with
// this email address has already been registered"). Same recovery as
// identity_already_exists — but only when an OAuth provider was stashed
// before the redirect, because email_exists can also arise outside the
// OAuth flow, where the identity-conflict copy would mislead.
describe('CallbackPage — linkIdentity conflict (email_exists)', () => {
  const EMAIL_EXISTS_QS =
    '?error=invalid_request&error_code=email_exists' +
    '&error_description=A+user+with+this+email+address+has+already+been+registered';

  it('shows the identity-conflict screen with the sign-in CTA when a provider was stashed', async () => {
    sessionStorage.setItem('ofe_oauth_link_provider', 'google');
    searchRef.current = EMAIL_EXISTS_QS;
    mockOAuthExisting.mockResolvedValue({ ok: true, mode: 'sign-in', message: 'redirecting' });

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.identityTakenTitle')).toBeInTheDocument();
    });
    expect(screen.queryByText('auth.callback.errTitle')).toBeNull();
    // Said before the merge, not only in its summary afterwards.
    expect(screen.getByText('auth.modal.signin.guestFilesStay')).toBeInTheDocument();

    const btn = screen.getByTestId('callback-oauth-signin-existing');
    fireEvent.click(btn);
    await waitFor(() => {
      expect(mockOAuthExisting).toHaveBeenCalledWith('google', 'http://localhost:3000/auth/callback');
    });
  });

  it('keeps the generic error screen when no provider was stashed (non-OAuth email_exists)', async () => {
    searchRef.current = EMAIL_EXISTS_QS;

    render(<CallbackPage />);

    await waitFor(() => {
      expect(screen.getByText('auth.callback.errTitle')).toBeInTheDocument();
    });
    expect(screen.queryByText('auth.callback.identityTakenTitle')).toBeNull();
    expect(screen.queryByTestId('callback-oauth-signin-existing')).toBeNull();
  });
});

describe('CallbackPage — where a sign-in ends', () => {
  const KEY = STORAGE_KEYS.ORDER_RETURN;
  const ORDER = '/order?package=full_package&opportunity=lab%3Aabc-1';
  const account = {
    session: { user: { id: 'p' } },
    user: { id: 'p' },
    isAnonymous: false,
    email: 'student@example.edu',
  };
  const keep = (over: Record<string, unknown> = {}) => localStorage.setItem(
    KEY,
    JSON.stringify({ v: 1, package: 'full_package', opportunity: 'lab:abc-1', at: Date.now(), ...over }),
  );
  const succeeded = () => waitFor(() => {
    expect(screen.getByText('auth.callback.successTitle')).toBeInTheDocument();
  });
  /** The 2.5 s on the success screen, without waiting for them. */
  async function afterTheDwell() {
    const clock = performance.now.bind(performance);
    vi.spyOn(performance, 'now').mockImplementation(() => clock() + 3000);
    await waitFor(() => expect(replaceSpy).toHaveBeenCalled());
  }
  function expectHome() {
    expect(screen.getByText('auth.callback.autoRedirect:3')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'auth.callback.goHomeNow' })).toHaveAttribute('href', '/');
    expect(screen.queryByText(/auth\.callback\.(autoRedirectOrder|goToOrderNow)/)).toBeNull();
  }
  function expectOrderPage(address = ORDER) {
    expect(screen.getByText('auth.callback.autoRedirectOrder:3')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'auth.callback.goToOrderNow' })).toHaveAttribute('href', address);
    expect(screen.queryByText(/auth\.callback\.(autoRedirect:|goHomeNow)/)).toBeNull();
  }

  beforeEach(() => {
    mockGetAuthState.mockResolvedValue(account);
  });

  it('goes home when the sign-in has nowhere to go back to', async () => {
    release.payments = true;
    render(<CallbackPage />);
    await succeeded();
    expectHome();
    await afterTheDwell();
    expect(replaceSpy.mock.calls).toEqual([['/']]);
  });

  it('goes to the order page, with the package and the lab the sign-in started from', async () => {
    release.payments = true;
    keep();
    render(<CallbackPage />);
    await succeeded();
    expectOrderPage();
    expect(localStorage.getItem(KEY)).toBeNull();
    await afterTheDwell();
    expect(replaceSpy.mock.calls).toEqual([[ORDER]]);
  });

  it('goes to the order page alone when no link was kept', async () => {
    release.payments = true;
    keep({ package: null, opportunity: null });
    render(<CallbackPage />);
    await succeeded();
    expectOrderPage('/order');
  });

  it('goes home, and removes what was kept, while the order page is closed', async () => {
    keep();
    render(<CallbackPage />);
    await succeeded();
    expectHome();
    expect(localStorage.getItem(KEY)).toBeNull();
    await afterTheDwell();
    expect(replaceSpy.mock.calls).toEqual([['/']]);
  });

  it('goes home on what was kept more than an hour ago', async () => {
    release.payments = true;
    keep({ at: Date.now() - 3_600_001 });
    render(<CallbackPage />);
    await succeeded();
    expectHome();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it.each([
    ['an address', '"https://elsewhere.invalid/order"'],
    ['an address under another name', JSON.stringify({ v: 1, path: '//elsewhere.invalid', at: 0 })],
    ['a package that climbs out', JSON.stringify({ v: 1, package: '../../admin', opportunity: null, at: Date.now() })],
    ['a lab that carries a parameter', JSON.stringify({ v: 1, package: null, opportunity: 'x&next=//elsewhere.invalid', at: Date.now() })],
  ])('cannot be sent anywhere by what was kept when that is %s', async (_name, value) => {
    release.payments = true;
    localStorage.setItem(KEY, value);
    render(<CallbackPage />);
    await succeeded();
    expectHome();
    await afterTheDwell();
    expect(replaceSpy.mock.calls).toEqual([['/']]);
  });

  it('takes no destination from its own address', async () => {
    release.payments = true;
    searchRef.current = '?code=stub-code&next=%2Forder%3Fpackage%3Dfull_package&package=full_package'
      + '&redirect_to=https%3A%2F%2Felsewhere.invalid&returnTo=%2F%2Felsewhere.invalid';
    render(<CallbackPage />);
    await succeeded();
    expectHome();
    await afterTheDwell();
    expect(replaceSpy.mock.calls).toEqual([['/']]);
  });

  it('uses what was kept for one sign-in only', async () => {
    release.payments = true;
    keep();
    render(<CallbackPage />);
    await succeeded();
    expectOrderPage();
    cleanup();
    render(<CallbackPage />);
    await succeeded();
    expectHome();
  });

  it('keeps its first answer when the same page reaches success a second time', async () => {
    release.payments = true;
    keep();
    const reads = vi.spyOn(window.localStorage, 'getItem');
    const { rerender } = render(<CallbackPage />);
    await succeeded();
    expectOrderPage();
    const before = reads.mock.calls.filter(([key]) => key === KEY).length;
    // The auth library takes `code` out of the address once it has used it.
    mockGetAuthState.mockClear();
    searchRef.current = '';
    rerender(<CallbackPage />);
    await waitFor(() => expect(mockGetAuthState).toHaveBeenCalled());
    await waitFor(() => expect(mockGetDataInventory).toHaveBeenCalledTimes(2));
    expectOrderPage();
    expect(reads.mock.calls.filter(([key]) => key === KEY).length).toBe(before);
    expect(before).toBe(1);
  });

  it('goes to the order page for a guest who added an email', async () => {
    release.payments = true;
    keep();
    const guest = { session: { user: { id: 'a' } }, user: { id: 'a' }, isAnonymous: true, email: null };
    const converted = { ...guest, isAnonymous: false, email: 'student@example.edu' };
    mockGetAuthState.mockReset();
    mockGetAuthState.mockResolvedValueOnce(guest).mockResolvedValueOnce(guest).mockResolvedValueOnce(converted);
    mockExchangeCodeForSession.mockResolvedValue({ error: { message: 'PKCE code verifier not found in storage' } });
    mockRefreshSession.mockResolvedValue({ data: { session: converted.session }, error: null });
    render(<CallbackPage />);
    await succeeded();
    expectOrderPage();
  });

  it('goes to the order page after a sign-in that clears the previous identity\'s local data', async () => {
    release.payments = true;
    keep();
    localStorage.setItem(STORAGE_KEYS.LOCAL_IDENTITY_OWNER, 'anon-uid');
    localStorage.setItem(STORAGE_KEYS.CUSTOM_IMPORTS, '[{"id":"custom-1"}]');
    render(<CallbackPage />);
    await succeeded();
    expect(markerUid()).toBe('p');
    expect(localStorage.getItem(STORAGE_KEYS.CUSTOM_IMPORTS)).toBeNull();
    expectOrderPage();
  });

  it('keeps it through the screen for an identity that belongs to another account', async () => {
    release.payments = true;
    keep();
    const before = localStorage.getItem(KEY);
    sessionStorage.setItem('ofe_oauth_link_provider', 'google');
    searchRef.current = '?error=server_error&error_code=identity_already_exists&error_description=Identity+is+already+linked+to+another+user';
    mockOAuthExisting.mockResolvedValue({ ok: true });
    render(<CallbackPage />);
    const button = await screen.findByTestId('callback-oauth-signin-existing');
    expect(localStorage.getItem(KEY)).toBe(before);
    fireEvent.click(button);
    await waitFor(() => expect(mockOAuthExisting).toHaveBeenCalledWith('google', 'http://localhost:3000/auth/callback'));
    expect(localStorage.getItem(KEY)).toBe(before);
    expect(replaceSpy).not.toHaveBeenCalled();
  });

  it('keeps it while a merge could not be confirmed, and uses it after Retry', async () => {
    release.payments = true;
    keep();
    const before = localStorage.getItem(KEY);
    mockRedeemMerge.mockReset();
    mockRedeemMerge.mockResolvedValueOnce({ kind: 'failed' }).mockResolvedValue({ kind: 'none' });
    render(<CallbackPage />);
    await waitFor(() => expect(screen.getByText('auth.callback.mergeFailedTitle')).toBeInTheDocument());
    expect(localStorage.getItem(KEY)).toBe(before);
    fireEvent.click(screen.getByTestId('callback-merge-retry'));
    await succeeded();
    expectOrderPage();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it('leaves the error screen as it is, and what was kept with it', async () => {
    release.payments = true;
    keep();
    const before = localStorage.getItem(KEY);
    mockGetAuthState.mockReset();
    mockGetAuthState.mockResolvedValue({ session: null, user: null, isAnonymous: false, email: null });
    mockExchangeCodeForSession.mockResolvedValue({ error: { message: 'PKCE code verifier not found in storage' } });
    render(<CallbackPage />);
    await waitFor(() => expect(screen.getByText('auth.callback.errTitle')).toBeInTheDocument());
    expect(screen.getAllByRole('link').map((link) => link.getAttribute('href')).sort()).toEqual(['/', '/auth/sign-in']);
    expect(localStorage.getItem(KEY)).toBe(before);
    expect(replaceSpy).not.toHaveBeenCalled();
  });

  it('leaves what was kept for a visitor who leaves before the page reaches success', async () => {
    release.payments = true;
    keep();
    const before = localStorage.getItem(KEY);
    let answer!: (value: null) => void;
    mockGetDataInventory.mockImplementation(() => new Promise((resolve) => { answer = resolve; }));
    const { unmount } = render(<CallbackPage />);
    await waitFor(() => expect(mockGetDataInventory).toHaveBeenCalledTimes(1));
    unmount();
    await act(async () => { answer(null); });
    expect(localStorage.getItem(KEY)).toBe(before);
  });

  it('goes home when what was kept cannot be removed', async () => {
    release.payments = true;
    keep();
    const remove = window.localStorage.removeItem.bind(window.localStorage);
    vi.spyOn(window.localStorage, 'removeItem').mockImplementation((key: string) => {
      if (key === KEY) throw new DOMException('denied', 'SecurityError');
      remove(key);
    });
    render(<CallbackPage />);
    await succeeded();
    expectHome();
  });
});

