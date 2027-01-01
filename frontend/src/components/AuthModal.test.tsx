/*
 * AuthModal phase machine tests.
 *
 * We don't test the full signInOrLinkEmail branching here — that lives
 * in src/lib/supabase-auth.test.ts. These tests focus on the visual
 * phase transitions (signin → sent on successful submit, account →
 * signout-confirm on Sign-out click) and the gated rendering (modal
 * doesn't render at all when open=false).
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';

const mockSignIn = vi.fn();
const mockSignInExisting = vi.fn();
const mockSignOut = vi.fn();
const mockGetAuthState = vi.fn();
const mockOnAuthChange = vi.fn((_cb: (s: unknown) => void) => () => {});
const mockOAuth = vi.fn();
const mockOAuthExisting = vi.fn();

vi.mock('@/lib/supabase', () => ({
  getAuthState: (...args: unknown[]) => mockGetAuthState(...args),
  onAuthChange: (cb: (s: unknown) => void) => mockOnAuthChange(cb),
  signInOrLinkEmail: (email: string, redirect: string) => mockSignIn(email, redirect),
  signInExistingEmail: (email: string, redirect: string) => mockSignInExisting(email, redirect),
  signInWithOAuthProvider: (provider: string, redirect: string) => mockOAuth(provider, redirect),
  signInExistingOAuth: (provider: string, redirect: string) => mockOAuthExisting(provider, redirect),
  signOutOfAccount: (uid: string | null) => mockSignOut(uid),
}));

const mockReleasePush = vi.fn();
const mockSyncPush = vi.fn();
vi.mock('@/lib/push', () => ({
  withPushSessionLock: (work: () => Promise<unknown>) => work(),
  releasePushForSignOut: (uid: string | null) => mockReleasePush(uid),
  synchronizePushOwner: () => mockSyncPush(),
}));

// null renders keys; a locale renders that language's dictionary text.
let dictionaryLocale: 'en' | 'zh' | null = null;
vi.mock('@/i18n/client', async () => {
  const { translate } = await vi.importActual<typeof import('@/i18n/translate')>('@/i18n/translate');
  return {
    useT: () => ({
      locale: dictionaryLocale ?? 'en',
      t: (key: string, vars?: Record<string, string>) => {
        if (dictionaryLocale) return translate(dictionaryLocale, key as Parameters<typeof translate>[1], vars);
        if (vars?.email) return `${key}:${vars.email}`;
        return key;
      },
    }),
  };
});

// Closure-bound auth modal context state. Each test resets via
// vi.clearAllMocks + sets initial phase via the wrapper.
let modalState: { open: boolean; phase: string; reason?: string } = { open: true, phase: 'auto' };
const setPhaseMock = vi.fn((p: string) => { modalState = { ...modalState, phase: p }; });
const closeModalMock = vi.fn(() => { modalState = { ...modalState, open: false }; });

vi.mock('@/lib/auth-modal-context', () => ({
  useAuthModal: () => ({
    open: modalState.open,
    phase: modalState.phase,
    reason: modalState.reason ?? null,
    openModal: vi.fn(),
    closeModal: closeModalMock,
    setPhase: setPhaseMock,
  }),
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

import AuthModal from './AuthModal';
import { OwnerMismatchError } from '@/lib/identity-owner';
import { STORAGE_KEYS } from '@/lib/storage-keys';
import { translate } from '@/i18n/translate';

const ANON: unknown = {
  session: { user: { id: 'a', is_anonymous: true } },
  user: { id: 'a', is_anonymous: true },
  isAnonymous: true,
  email: null,
};

const PERMANENT: unknown = {
  session: { user: { id: 'p', is_anonymous: false, email: 'eric@illinois.edu' } },
  user: { id: 'p', is_anonymous: false },
  isAnonymous: false,
  email: 'eric@illinois.edu',
};

beforeEach(() => {
  modalState = { open: true, phase: 'auto' };
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
  vi.unstubAllEnvs();
  mockOnAuthChange.mockImplementation(() => () => {});
  dictionaryLocale = null;
});

describe('AuthModal — gating', () => {
  it('renders nothing when the provider says open=false', async () => {
    modalState = { open: false, phase: 'auto' };
    mockGetAuthState.mockResolvedValue(ANON);
    const { container } = render(<AuthModal />);
    expect(container.querySelector('[role="dialog"]')).toBeNull();
  });
});

describe('AuthModal — auto phase resolution', () => {
  it('resolves auto → signin when user is anonymous', async () => {
    mockGetAuthState.mockResolvedValue(ANON);
    render(<AuthModal />);
    await waitFor(() => {
      expect(screen.getByText('auth.modal.signin.headline')).toBeInTheDocument();
    });
  });

  it('resolves auto → account when user is permanent', async () => {
    mockGetAuthState.mockResolvedValue(PERMANENT);
    render(<AuthModal />);
    await waitFor(() => {
      expect(screen.getByText('auth.modal.account.title')).toBeInTheDocument();
    });
  });
});

describe('AuthModal — signin phase', () => {
  beforeEach(() => {
    mockGetAuthState.mockResolvedValue(ANON);
  });

  it('sends a real existing-account sign-in link for a forced formal-session sign-in', async () => {
    modalState = { open: true, phase: 'signin' };
    mockGetAuthState.mockResolvedValue(PERMANENT);
    mockSignInExisting.mockResolvedValue({ ok: true, mode: 'sign-in', message: 'check inbox' });
    render(<AuthModal />);
    await waitFor(() => expect(mockGetAuthState).toHaveBeenCalled());
    const input = screen.getByLabelText('auth.modal.signin.emailLabel');
    fireEvent.change(input, { target: { value: 'eric@illinois.edu' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => expect(mockSignInExisting).toHaveBeenCalledWith('eric@illinois.edu', expect.stringContaining('/auth/callback')));
    expect(mockSignIn).not.toHaveBeenCalled(); expect(setPhaseMock).toHaveBeenCalledWith('sent');
  });

  it('does not claim a link was sent when contact reauthentication fails', async () => {
    modalState = { open: true, phase: 'signin', reason: 'contact-reveal' };
    mockGetAuthState.mockReturnValue(new Promise(() => {}));
    mockSignInExisting.mockResolvedValue({ ok: false, reason: 'rate-limited', message: 'Please wait' });
    render(<AuthModal />);
    const input = screen.getByLabelText('auth.modal.signin.emailLabel');
    fireEvent.change(input, { target: { value: 'eric@illinois.edu' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => expect(mockSignInExisting).toHaveBeenCalled());
    expect(mockSignIn).not.toHaveBeenCalled(); expect(setPhaseMock).not.toHaveBeenCalledWith('sent');
  });

  it('uses the current auth state rather than the earlier modal snapshot for forced sign-in', async () => {
    modalState = { open: true, phase: 'signin' };
    mockGetAuthState.mockResolvedValueOnce(PERMANENT).mockResolvedValue(ANON);
    mockSignIn.mockResolvedValue({ ok: true, mode: 'link-anon', message: 'check inbox' });
    render(<AuthModal />);
    await waitFor(() => expect(mockGetAuthState).toHaveBeenCalledTimes(1));
    const input = screen.getByLabelText('auth.modal.signin.emailLabel');
    fireEvent.change(input, { target: { value: 'eric@illinois.edu' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => expect(mockSignIn).toHaveBeenCalled());
    expect(mockSignInExisting).not.toHaveBeenCalled();
  });

  it('restores the submit button after a rejected reauthentication request without claiming success', async () => {
    modalState = { open: true, phase: 'signin', reason: 'contact-reveal' };
    mockGetAuthState.mockResolvedValue(PERMANENT);
    mockSignInExisting.mockRejectedValueOnce(new Error('connection lost')).mockResolvedValue({ ok: true, mode: 'sign-in', message: 'check inbox' });
    render(<AuthModal />);
    const input = screen.getByLabelText('auth.modal.signin.emailLabel');
    fireEvent.change(input, { target: { value: 'eric@illinois.edu' } });
    fireEvent.submit(input.closest('form')!);
    expect(await screen.findByText('auth.modal.signin.sendUnconfirmed')).toBeInTheDocument();
    expect(screen.getByText('auth.modal.signin.submit')).not.toBeDisabled();
    expect(setPhaseMock).not.toHaveBeenCalledWith('sent');
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => expect(setPhaseMock).toHaveBeenCalledWith('sent'));
    expect(mockSignInExisting).toHaveBeenCalledTimes(2);
  });

  it('shows the form and a privacy line', async () => {
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    expect(screen.getByText('auth.modal.signin.trust')).toBeInTheDocument();
  });

  it.each([['ai-writing', 'sublineAi', 'subline'], ['header', 'subline', 'sublineAi']])('opened for %s, says why to sign in', async (reason, shown, other) => {
    modalState = { open: true, phase: 'signin', reason };
    render(<AuthModal />);
    expect(await screen.findByText(`auth.modal.signin.${shown}`)).toBeInTheDocument();
    expect(screen.queryByText(`auth.modal.signin.${other}`)).toBeNull();
  });

  it('transitions to the sent phase on successful submit', async () => {
    mockSignIn.mockResolvedValue({ ok: true, mode: 'link-anon', message: 'check inbox' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    const input = screen.getByLabelText('auth.modal.signin.emailLabel') as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'eric@illinois.edu' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => {
      expect(setPhaseMock).toHaveBeenCalledWith('sent');
    });
  });

  it('does NOT transition phase when sign-in returns ok:false', async () => {
    mockSignIn.mockResolvedValue({ ok: false, reason: 'email-taken', message: 'taken' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    const input = screen.getByLabelText('auth.modal.signin.emailLabel') as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'eric@illinois.edu' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => {
      expect(mockSignIn).toHaveBeenCalled();
    });
    // setPhase should NOT have been called with 'sent'
    const sentCalls = setPhaseMock.mock.calls.filter(c => c[0] === 'sent');
    expect(sentCalls).toHaveLength(0);
  });

  // R67 problem #2: when the user types an already-registered email,
  // signInOrLinkEmail returns `email-taken`. The modal must render an
  // in-place "Sign in with this email instead" button (not a dead-end
  // text message), and clicking it must call signInExistingEmail and
  // transition to 'sent' on success.
  it('renders Sign-in-existing button when outcome.reason is email-taken', async () => {
    mockSignIn.mockResolvedValue({ ok: false, reason: 'email-taken', message: 'taken' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    const input = screen.getByLabelText('auth.modal.signin.emailLabel') as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'eric@illinois.edu' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => {
      expect(screen.getByTestId('auth-modal-signin-existing')).toBeInTheDocument();
    });
    expect(screen.getByText('auth.modal.signin.emailTakenMsg')).toBeInTheDocument();
    expect(screen.queryByText('taken')).toBeNull();
  });

  // Signing a guest in to an account it already has merges its rows but not
  // its tracker files; the only notice used to come after the merge.
  it('says guest tracker files stay behind before offering the existing account', async () => {
    mockSignIn.mockResolvedValue({ ok: false, reason: 'email-taken', message: 'taken' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    const input = screen.getByLabelText('auth.modal.signin.emailLabel') as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'eric@illinois.edu' } });
    fireEvent.submit(input.closest('form')!);
    await screen.findByTestId('auth-modal-signin-existing');
    expect(screen.getByText('auth.modal.signin.guestFilesStay')).toBeInTheDocument();
  });

  // The contact-reveal sign-in on a detail page goes straight to the
  // existing-account link, so a guest never reaches the email-taken
  // recovery above, yet the same merge leaves its tracker files behind.
  async function settledAuth() {
    await waitFor(() => expect(mockGetAuthState).toHaveBeenCalled());
    await act(async () => { await Promise.resolve(); });
  }

  it('tells a guest before the contact sign-in that its tracker files stay behind', async () => {
    modalState = { open: true, phase: 'signin', reason: 'contact-reveal' };
    mockSignInExisting.mockResolvedValue({ ok: true, mode: 'sign-in', message: 'check inbox' });
    render(<AuthModal />);
    await settledAuth();
    expect(screen.getByText('auth.modal.signin.guestFilesStay')).toBeInTheDocument();
    const input = screen.getByLabelText('auth.modal.signin.emailLabel');
    fireEvent.change(input, { target: { value: 'eric@illinois.edu' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => expect(mockSignInExisting).toHaveBeenCalled());
    expect(mockSignIn).not.toHaveBeenCalled();
  });

  it.each([
    ['an account session on the contact sign-in', { open: true, phase: 'signin', reason: 'contact-reveal' }, PERMANENT],
    // The guest's own "Sign in to reveal" links this session, keeping its files.
    ['a guest on the contact sign-in that links the guest session', { open: true, phase: 'auto', reason: 'contact-reveal' }, ANON],
    ['a guest on a forced sign-in for something else', { open: true, phase: 'signin' }, ANON],
  ])('says nothing about tracker files up front for %s', async (_name, state, auth) => {
    modalState = state;
    mockGetAuthState.mockResolvedValue(auth);
    render(<AuthModal />);
    await settledAuth();
    expect(screen.getByLabelText('auth.modal.signin.emailLabel')).toBeInTheDocument();
    expect(screen.queryByText('auth.modal.signin.guestFilesStay')).toBeNull();
  });

  // Only a guest session has tracker files to leave behind. Before the sign-in
  // check answers, or when it fails, nothing says this visitor is a guest.
  it.each([
    ['before the sign-in check answers', () => mockGetAuthState.mockReturnValue(new Promise(() => {}))],
    ['when the sign-in check fails', () => mockGetAuthState.mockRejectedValue(new Error('auth down'))],
    ['with no session', () => mockGetAuthState.mockResolvedValue({ session: null, user: null, isAnonymous: false, email: null })],
  ])('says nothing about tracker files on the contact sign-in %s', async (name, arrange) => {
    modalState = { open: true, phase: 'signin', reason: 'contact-reveal' };
    arrange();
    render(<AuthModal />);
    await settledAuth();
    if (name === 'when the sign-in check fails') await screen.findByTestId('auth-state-error');
    expect(screen.getByLabelText('auth.modal.signin.emailLabel')).toBeInTheDocument();
    expect(screen.queryByText('auth.modal.signin.guestFilesStay')).toBeNull();
  });

  it('shows the tracker-file notice once when the guest contact sign-in meets an identity conflict', async () => {
    vi.stubEnv('NEXT_PUBLIC_AUTH_PROVIDERS', 'google');
    modalState = { open: true, phase: 'signin', reason: 'contact-reveal' };
    mockOAuth.mockResolvedValue({ ok: false, reason: 'identity-taken', message: 'raw lib message' });
    render(<AuthModal />);
    await settledAuth();
    fireEvent.click(screen.getByTestId('auth-provider-google'));
    await screen.findByTestId('auth-modal-oauth-signin-existing');
    expect(screen.getAllByText('auth.modal.signin.guestFilesStay')).toHaveLength(1);
  });

  it('does NOT render Sign-in-existing button for other error reasons', async () => {
    mockSignIn.mockResolvedValue({ ok: false, reason: 'rate-limited', message: 'wait' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    const input = screen.getByLabelText('auth.modal.signin.emailLabel') as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'eric@illinois.edu' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => {
      expect(mockSignIn).toHaveBeenCalled();
    });
    expect(screen.queryByTestId('auth-modal-signin-existing')).toBeNull();
    expect(screen.queryByText('auth.modal.signin.guestFilesStay')).toBeNull();
  });

  it('Sign-in-existing button calls signInExistingEmail and transitions to sent on ok', async () => {
    mockSignIn.mockResolvedValue({ ok: false, reason: 'email-taken', message: 'taken' });
    mockSignInExisting.mockResolvedValue({ ok: true, mode: 'sign-in', message: 'check inbox' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    const input = screen.getByLabelText('auth.modal.signin.emailLabel') as HTMLInputElement;
    fireEvent.change(input, { target: { value: 'eric@illinois.edu' } });
    fireEvent.submit(input.closest('form')!);
    const btn = await screen.findByTestId('auth-modal-signin-existing');
    btn.click();
    await waitFor(() => {
      expect(mockSignInExisting).toHaveBeenCalledWith(
        'eric@illinois.edu',
        expect.stringContaining('/auth/callback'),
      );
    });
    await waitFor(() => {
      expect(setPhaseMock).toHaveBeenCalledWith('sent');
    });
  });
});

describe('AuthModal — school detection chip', () => {
  beforeEach(() => {
    mockGetAuthState.mockResolvedValue(ANON);
  });

  async function typeEmail(value: string) {
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    const input = screen.getByLabelText('auth.modal.signin.emailLabel');
    fireEvent.change(input, { target: { value } });
  }

  it('shows the known-school chip (name + auto-set line) for a mapped domain', async () => {
    await typeEmail('eric@illinois.edu');
    expect(screen.getByTestId('school-chip')).toBeInTheDocument();
    expect(screen.getByText('University of Illinois Urbana-Champaign')).toBeInTheDocument();
    expect(screen.getByText('auth.modal.chip.known')).toBeInTheDocument();
    expect(screen.queryByTestId('edu-chip')).toBeNull();
  });

  it('matches subdomains of a mapped domain (cs.berkeley.edu)', async () => {
    await typeEmail('oski@cs.berkeley.edu');
    expect(screen.getByTestId('school-chip')).toBeInTheDocument();
    expect(screen.getByText('University of California, Berkeley')).toBeInTheDocument();
  });

  it('shows the neutral student-email chip for an unmapped .edu domain', async () => {
    await typeEmail('x@somewhere.edu');
    expect(screen.getByTestId('edu-chip')).toBeInTheDocument();
    expect(screen.getByText('auth.modal.chip.edu.title')).toBeInTheDocument();
    expect(screen.queryByTestId('school-chip')).toBeNull();
  });

  it('shows no chip for a non-.edu email', async () => {
    await typeEmail('eric@gmail.com');
    expect(screen.queryByTestId('school-chip')).toBeNull();
    expect(screen.queryByTestId('edu-chip')).toBeNull();
  });

  it('swaps chips live as the domain changes', async () => {
    await typeEmail('eric@illinois.edu');
    const input = screen.getByLabelText('auth.modal.signin.emailLabel');
    fireEvent.change(input, { target: { value: 'eric@somewhere.edu' } });
    expect(screen.queryByTestId('school-chip')).toBeNull();
    expect(screen.getByTestId('edu-chip')).toBeInTheDocument();
    fireEvent.change(input, { target: { value: 'eric@gmail.com' } });
    expect(screen.queryByTestId('edu-chip')).toBeNull();
  });
});

describe('AuthModal — OAuth provider gating', () => {
  beforeEach(() => {
    mockGetAuthState.mockResolvedValue(ANON);
  });

  it('renders no provider buttons (and no divider) when the env flag is absent', async () => {
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    expect(screen.queryByTestId('auth-provider-google')).toBeNull();
    expect(screen.queryByTestId('auth-provider-azure')).toBeNull();
    expect(screen.queryByText('auth.modal.divider')).toBeNull();
  });

  it('renders no provider buttons when the env flag is empty', async () => {
    vi.stubEnv('NEXT_PUBLIC_AUTH_PROVIDERS', '');
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    expect(screen.queryByTestId('auth-provider-google')).toBeNull();
    expect(screen.queryByTestId('auth-provider-azure')).toBeNull();
  });

  it('cannot expose Microsoft school auth through the env allowlist', async () => {
    vi.stubEnv('NEXT_PUBLIC_AUTH_PROVIDERS', 'google,azure');
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    expect(screen.getByTestId('auth-provider-google')).toBeInTheDocument();
    expect(screen.queryByTestId('auth-provider-azure')).toBeNull();
    expect(screen.getByText('auth.modal.divider')).toBeInTheDocument();
  });

  it('renders only Google with "google"', async () => {
    vi.stubEnv('NEXT_PUBLIC_AUTH_PROVIDERS', 'google');
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    expect(screen.getByTestId('auth-provider-google')).toBeInTheDocument();
    expect(screen.queryByTestId('auth-provider-azure')).toBeNull();
  });

  it('tolerates whitespace/case and ignores unknown provider names', async () => {
    vi.stubEnv('NEXT_PUBLIC_AUTH_PROVIDERS', ' Google , apple , AZURE ');
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    expect(screen.getByTestId('auth-provider-google')).toBeInTheDocument();
    expect(screen.queryByTestId('auth-provider-azure')).toBeNull();
  });
});

describe('AuthModal — OAuth click flow', () => {
  beforeEach(() => {
    mockGetAuthState.mockResolvedValue(ANON);
    vi.stubEnv('NEXT_PUBLIC_AUTH_PROVIDERS', 'google,azure');
  });

  it('Google button calls signInWithOAuthProvider with the callback redirect', async () => {
    mockOAuth.mockResolvedValue({ ok: true, mode: 'sign-in', message: 'redirecting' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    fireEvent.click(screen.getByTestId('auth-provider-google'));
    await waitFor(() => {
      expect(mockOAuth).toHaveBeenCalledWith('google', 'http://localhost:3000/auth/callback');
    });
  });

  it('surfaces the error message and re-enables the form when OAuth fails', async () => {
    mockOAuth.mockResolvedValue({ ok: false, reason: 'unknown', message: 'oauth exploded' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    fireEvent.click(screen.getByTestId('auth-provider-google'));
    await waitFor(() => {
      expect(screen.getByText('oauth exploded')).toBeInTheDocument();
    });
    expect(screen.getByTestId('auth-provider-google')).not.toBeDisabled();
  });

  it('does not transition to the sent phase on OAuth success (browser navigates instead)', async () => {
    mockOAuth.mockResolvedValue({ ok: true, mode: 'sign-in', message: 'redirecting' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    fireEvent.click(screen.getByTestId('auth-provider-google'));
    await waitFor(() => expect(mockOAuth).toHaveBeenCalled());
    expect(setPhaseMock).not.toHaveBeenCalledWith('sent');
  });
});

// Identity conflict: the user's Google/Microsoft identity already
// belongs to ANOTHER account, so it can't be linked to the anon user.
// Mirrors the email-taken fallback: a clear i18n message + an in-place
// "sign in to that account instead" button that forces the plain
// signInWithOAuth path via signInExistingOAuth.
describe('AuthModal — OAuth identity-taken fallback', () => {
  beforeEach(() => {
    mockGetAuthState.mockResolvedValue(ANON);
    vi.stubEnv('NEXT_PUBLIC_AUTH_PROVIDERS', 'google,azure');
  });

  it('renders the i18n conflict message + fallback button (not the raw lib message)', async () => {
    mockOAuth.mockResolvedValue({ ok: false, reason: 'identity-taken', message: 'raw lib message' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    fireEvent.click(screen.getByTestId('auth-provider-google'));
    await waitFor(() => {
      expect(screen.getByTestId('auth-modal-oauth-signin-existing')).toBeInTheDocument();
    });
    expect(screen.getByText('auth.modal.signin.identityTakenMsg')).toBeInTheDocument();
    expect(screen.getByText('auth.modal.signin.guestFilesStay')).toBeInTheDocument();
    expect(screen.queryByText('raw lib message')).toBeNull();
    // The email-taken button is a different recovery path — must not appear.
    expect(screen.queryByTestId('auth-modal-signin-existing')).toBeNull();
  });

  it('fallback button calls signInExistingOAuth with the same accepted provider that conflicted', async () => {
    mockOAuth.mockResolvedValue({ ok: false, reason: 'identity-taken', message: 'taken' });
    mockOAuthExisting.mockResolvedValue({ ok: true, mode: 'sign-in', message: 'redirecting' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    fireEvent.click(screen.getByTestId('auth-provider-google'));
    const btn = await screen.findByTestId('auth-modal-oauth-signin-existing');
    fireEvent.click(btn);
    await waitFor(() => {
      expect(mockOAuthExisting).toHaveBeenCalledWith('google', 'http://localhost:3000/auth/callback');
    });
  });

  it('does NOT render the OAuth fallback button for other error reasons', async () => {
    mockOAuth.mockResolvedValue({ ok: false, reason: 'unknown', message: 'oauth exploded' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    fireEvent.click(screen.getByTestId('auth-provider-google'));
    await waitFor(() => {
      expect(screen.getByText('oauth exploded')).toBeInTheDocument();
    });
    expect(screen.queryByTestId('auth-modal-oauth-signin-existing')).toBeNull();
  });
});

describe('AuthModal — chrome', () => {
  it('closes on Escape', async () => {
    mockGetAuthState.mockResolvedValue(ANON);
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(closeModalMock).toHaveBeenCalled();
  });
});

describe('AuthModal — account phase', () => {
  beforeEach(() => {
    mockGetAuthState.mockResolvedValue(PERMANENT);
  });

  it('shows the email and the Sign out button', async () => {
    render(<AuthModal />);
    await waitFor(() => {
      expect(screen.getByText('auth.modal.account.title')).toBeInTheDocument();
      expect(screen.getByText('eric@illinois.edu')).toBeInTheDocument();
      expect(screen.getByText('auth.modal.account.signOut')).toBeInTheDocument();
    });
  });

  it('moves to signout-confirm phase when Sign out is clicked', async () => {
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.account.signOut'));
    screen.getByText('auth.modal.account.signOut').click();
    expect(setPhaseMock).toHaveBeenCalledWith('signout-confirm');
  });
});

describe('AuthModal — signout-confirm phase', () => {
  beforeEach(() => {
    mockGetAuthState.mockResolvedValue(PERMANENT);
    modalState = { open: true, phase: 'signout-confirm' };
    mockReleasePush.mockResolvedValue({ outcome: 'server-row-removed' });
    mockSyncPush.mockResolvedValue(undefined);
    sessionStorage.clear();
  });

  it('shows both safety reassurance lines', async () => {
    render(<AuthModal />);
    await waitFor(() => {
      expect(screen.getByText('auth.modal.signOutConfirm.bodySafe')).toBeInTheDocument();
      expect(screen.getByText('auth.modal.signOutConfirm.bodyGuest')).toBeInTheDocument();
    });
  });

  it('cancel returns to the account phase, not closeModal', async () => {
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signOutConfirm.bodySafe'));
    screen.getByText('common.cancel').click();
    expect(setPhaseMock).toHaveBeenCalledWith('account');
    expect(closeModalMock).not.toHaveBeenCalled();
  });

  it('confirm calls signOut + closes the modal', async () => {
    mockSignOut.mockResolvedValue(true);
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signOutConfirm.confirm'));
    screen.getByText('auth.modal.signOutConfirm.confirm').click();
    await waitFor(() => {
      expect(mockSignOut).toHaveBeenCalled();
      expect(closeModalMock).toHaveBeenCalled();
    });
  });

  it('sets the just-signed-out flag on confirm', async () => {
    mockSignOut.mockResolvedValue(true);
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signOutConfirm.confirm'));
    screen.getByText('auth.modal.signOutConfirm.confirm').click();
    await waitFor(() => {
      expect(sessionStorage.getItem('ofe_just_signed_out')).toBe('1');
    });
  });

  // supabase-js keeps the account session when the logout request fails.
  // The modal used to close and set the just-signed-out flag anyway, with
  // the account still signed in on the device.
  it('a failed sign-out keeps the signed-in modal open, says so, and retries in place', async () => {
    mockSignOut.mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    render(<AuthModal />);
    fireEvent.click(await screen.findByText('auth.modal.signOutConfirm.confirm'));

    expect(await screen.findByRole('alert')).toHaveTextContent('auth.modal.signOutConfirm.failedStillSignedIn');
    expect(closeModalMock).not.toHaveBeenCalled();
    expect(sessionStorage.getItem('ofe_just_signed_out')).toBeNull();
    expect(screen.getByText('auth.modal.signOutConfirm.title:eric@illinois.edu')).toBeInTheDocument();

    fireEvent.click(screen.getByText('common.tryAgain'));
    await waitFor(() => expect(closeModalMock).toHaveBeenCalled());
    expect(sessionStorage.getItem('ofe_just_signed_out')).toBe('1');
    expect(mockSignOut).toHaveBeenCalledTimes(2);
  });

  it.each([
    ['en', "Sign-out didn't finish. You're still signed in on this device. Try again.", 'Try again'],
    ['zh', '退出没有完成，你在这台设备上仍处于登录状态。请再试一次。', '重试'],
  ] as const)('tells the user in %s that a failed sign-out left them signed in', async (locale, message, retry) => {
    dictionaryLocale = locale;
    mockSignOut.mockResolvedValueOnce(false);
    render(<AuthModal />);
    fireEvent.click(await screen.findByText(translate(locale, 'auth.modal.signOutConfirm.confirm')));

    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(screen.getByRole('button', { name: retry })).not.toBeDisabled();
    expect(closeModalMock).not.toHaveBeenCalled();
  });

  // The account session can be gone even though the flow failed: a re-anon
  // that throws after the logout, or supabase-js dropping an expired session
  // whose refresh is refused before it reports the error. Its SIGNED_OUT
  // reaches the modal, which then must not say the user is still signed in.
  it.each([
    ['resolves false', async (signedOut: () => void) => { signedOut(); return false; }],
    ['throws', async (signedOut: () => void) => { signedOut(); throw new Error('re-anon failed'); }],
  ])('does not claim the account is still signed in when its session went before the sign-out %s', async (_name, signOut) => {
    let notify!: (s: unknown) => void;
    mockOnAuthChange.mockImplementation(cb => { notify = cb; return () => {}; });
    mockSignOut.mockImplementationOnce(() => signOut(() => notify({ session: null, user: null, isAnonymous: false, email: null })));
    render(<AuthModal />);
    fireEvent.click(await screen.findByText('auth.modal.signOutConfirm.confirm'));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('auth.modal.signOutConfirm.failed');
    expect(alert).not.toHaveTextContent('failedStillSignedIn');
    expect(screen.getByText('common.tryAgain')).not.toBeDisabled();
  });

  it('treats a sign-out that throws as failed and leaves the button usable', async () => {
    mockSignOut.mockRejectedValueOnce(new Error('re-anon failed'));
    render(<AuthModal />);
    fireEvent.click(await screen.findByText('auth.modal.signOutConfirm.confirm'));

    expect(await screen.findByRole('alert')).toHaveTextContent('auth.modal.signOutConfirm.failedStillSignedIn');
    expect(screen.getByText('common.tryAgain')).not.toBeDisabled();
    expect(closeModalMock).not.toHaveBeenCalled();
    expect(sessionStorage.getItem('ofe_just_signed_out')).toBeNull();
  });

  it.each([
    ['Cancel', (view: ReturnType<typeof render>) => {
      fireEvent.click(screen.getByText('common.cancel'));
      view.rerender(<AuthModal />);
    }],
    ['closing the modal', (view: ReturnType<typeof render>) => {
      modalState = { ...modalState, open: false };
      view.rerender(<AuthModal />);
    }],
  ])('does not carry a failed sign-out\'s message past %s', async (_name, leave) => {
    mockSignOut.mockResolvedValue(false);
    const view = render(<AuthModal />);
    fireEvent.click(await screen.findByText('auth.modal.signOutConfirm.confirm'));
    await screen.findByRole('alert');
    leave(view);
    modalState = { open: true, phase: 'signout-confirm' };
    view.rerender(<AuthModal />);
    expect(await screen.findByText('auth.modal.signOutConfirm.confirm')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('restores the prepared push binding when sign-out fails', async () => {
    const restore = vi.fn(async () => {});
    mockReleasePush.mockResolvedValue({ outcome: 'server-row-removed', restore });
    mockSignOut.mockResolvedValue(false);
    render(<AuthModal />);
    fireEvent.click(await screen.findByText('auth.modal.signOutConfirm.confirm'));
    await waitFor(() => expect(restore).toHaveBeenCalledOnce());
    expect(closeModalMock).not.toHaveBeenCalled();
  });

  it.each(['browser-unsubscribed', 'no-subscription', 'endpoint-changed'])('describes a physically retired browser endpoint after failed sign-out only for %s as appropriate', async outcome => {
    mockReleasePush.mockResolvedValue({ outcome }); mockSignOut.mockResolvedValue(false);
    render(<AuthModal />);
    await waitFor(() => expect(mockGetAuthState).toHaveBeenCalled());
    fireEvent.click(await screen.findByText('auth.modal.signOutConfirm.confirm'));
    const alert = await screen.findByRole('alert');
    if (outcome === 'browser-unsubscribed') expect(alert).toHaveTextContent('auth.modal.signOutConfirm.notificationsRetired');
    else expect(alert).not.toHaveTextContent('auth.modal.signOutConfirm.notificationsRetired');
  });

  it.each(['endpoint-changed', 'no-subscription', 'muted', 'server-row-removed'])('keeps A’s sign-out bound to A when B signs in during push preparation (%s)', async outcome => {
    let finish!: (value: { outcome: string }) => void;
    mockReleasePush.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    mockSignOut.mockRejectedValueOnce(new OwnerMismatchError());
    render(<AuthModal />);
    await waitFor(() => expect(screen.getByText(/eric@illinois.edu/)).toBeInTheDocument());
    fireEvent.click(screen.getByText('auth.modal.signOutConfirm.confirm'));
    await waitFor(() => expect(mockReleasePush).toHaveBeenCalledWith('p'));
    const observe = mockOnAuthChange.mock.lastCall![0];
    act(() => observe({ user: { id: 'B' }, isAnonymous: false, email: 'b@example.com' }));
    await act(async () => finish({ outcome }));
    expect(mockSignOut).toHaveBeenCalledWith('p');
    expect(closeModalMock).toHaveBeenCalledOnce();
    expect(mockSyncPush).not.toHaveBeenCalled();
    expect(sessionStorage.getItem('ofe_just_signed_out')).toBeNull();
  });

  it('runs one sign-out at a time', async () => {
    let finish!: (ok: boolean) => void;
    mockSignOut.mockReturnValueOnce(new Promise<boolean>((resolve) => { finish = resolve; }));
    render(<AuthModal />);
    const confirm = await screen.findByText('auth.modal.signOutConfirm.confirm');
    fireEvent.click(confirm);
    fireEvent.click(confirm);
    await waitFor(() => expect(mockSignOut).toHaveBeenCalledTimes(1));
    expect(confirm).toBeDisabled();
    await act(async () => finish(true));
    expect(mockSignOut).toHaveBeenCalledTimes(1);
    expect(closeModalMock).toHaveBeenCalledTimes(1);
  });

  // Only the outgoing account's own session can delete its push row, so the
  // release has to run before the sign-out ends that session.
  it('releases this browser\'s push row while the account session still exists', async () => {
    const order: string[] = [];
    mockReleasePush.mockImplementation(async () => { order.push('release'); return { outcome: 'server-row-removed' }; });
    mockSignOut.mockImplementation(async () => { order.push('signOut'); return true; });
    render(<AuthModal />);
    fireEvent.click(await screen.findByText('auth.modal.signOutConfirm.confirm'));
    await waitFor(() => expect(closeModalMock).toHaveBeenCalled());
    expect(order).toEqual(['release', 'signOut']);
    expect(mockSyncPush).not.toHaveBeenCalled();
  });

  it('kills the browser endpoint when the row outlived the session that could delete it', async () => {
    const order: string[] = [];
    mockReleasePush.mockImplementation(async () => { order.push('release'); return { outcome: 'muted' }; });
    mockSignOut.mockImplementation(async () => { order.push('signOut'); return true; });
    mockSyncPush.mockImplementation(async () => { order.push('drop'); });
    render(<AuthModal />);
    fireEvent.click(await screen.findByText('auth.modal.signOutConfirm.confirm'));
    await waitFor(() => expect(closeModalMock).toHaveBeenCalled());
    expect(order).toEqual(['release', 'signOut', 'drop']);
  });

  // A browser that refuses service-worker access makes the release reject.
  // The account used to stay signed in with "Sign-out didn't finish".
  it('signs out when the reminder subscription could not be released, and retires what is left afterwards', async () => {
    const order: string[] = [];
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    mockReleasePush.mockRejectedValue(new Error('registration unreadable'));
    mockSignOut.mockImplementation(async () => { order.push('signOut'); return true; });
    mockSyncPush.mockImplementation(async () => { order.push('drop'); throw new Error('still unreadable'); });
    render(<AuthModal />);
    fireEvent.click(await screen.findByText('auth.modal.signOutConfirm.confirm'));
    await waitFor(() => expect(closeModalMock).toHaveBeenCalled());
    expect(order).toEqual(['signOut', 'drop']);
    expect(mockSignOut).toHaveBeenCalledWith('p');
    expect(screen.queryByRole('alert')).toBeNull();
    expect(sessionStorage.getItem('ofe_just_signed_out')).toBe('1');
    expect(warn.mock.calls.map(call => (call[1] as Error).message)).toEqual(['registration unreadable', 'still unreadable']);
    warn.mockRestore();
  });

  it('does not sign the new account out when the release finds that the account changed', async () => {
    mockReleasePush.mockRejectedValue(new OwnerMismatchError());
    render(<AuthModal />);
    fireEvent.click(await screen.findByText('auth.modal.signOutConfirm.confirm'));
    await waitFor(() => expect(closeModalMock).toHaveBeenCalled());
    expect(mockSignOut).not.toHaveBeenCalled();
    expect(sessionStorage.getItem('ofe_just_signed_out')).toBeNull();
  });

  it('leaves the endpoint working when the sign-out failed: the account still uses it', async () => {
    mockReleasePush.mockResolvedValue({ outcome: 'muted' });
    mockSignOut.mockResolvedValue(false);
    render(<AuthModal />);
    fireEvent.click(await screen.findByText('auth.modal.signOutConfirm.confirm'));
    await screen.findByRole('alert');
    expect(mockSyncPush).not.toHaveBeenCalled();
  });
});


function heldAuth<T = unknown>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

describe('AuthModal — auth snapshot recovery', () => {
  it('reports a failed strict auth read and recovers on explicit retry', async () => {
    mockGetAuthState.mockRejectedValueOnce(new Error('private SDK details')).mockResolvedValue(PERMANENT);
    render(<AuthModal />);
    expect(await screen.findByTestId('auth-state-error')).toHaveTextContent('auth.modal.signin.stateReadError');
    expect(screen.queryByText('private SDK details')).toBeNull();
    expect(mockGetAuthState).toHaveBeenCalledWith({ throwOnError: true });
    fireEvent.click(screen.getByTestId('auth-state-retry'));
    expect(await screen.findByText('auth.modal.account.title')).toBeInTheDocument();
    expect(screen.queryByTestId('auth-state-error')).toBeNull();
  });

  it.each(['success', 'failure'] as const)('a live auth event wins over late initial %s', async kind => {
    const initial = heldAuth(); let notify!: (value: unknown) => void;
    mockGetAuthState.mockReturnValue(initial.promise);
    mockOnAuthChange.mockImplementation(cb => { notify = cb; return () => {}; });
    render(<AuthModal />);
    act(() => notify(PERMANENT));
    expect(screen.getByText('auth.modal.account.title')).toBeInTheDocument();
    await act(async () => { if (kind === 'success') initial.resolve(ANON); else initial.reject(new Error('stale failure')); });
    expect(screen.getByText('auth.modal.account.title')).toBeInTheDocument();
    expect(screen.queryByTestId('auth-state-error')).toBeNull();
  });

  it('does not show the previous account snapshot while reopening', async () => {
    mockGetAuthState.mockResolvedValueOnce(PERMANENT);
    const view = render(<AuthModal />);
    expect(await screen.findByText('auth.modal.account.title')).toBeInTheDocument();
    modalState = { open: false, phase: 'auto' }; view.rerender(<AuthModal />);
    const next = heldAuth(); mockGetAuthState.mockReturnValue(next.promise);
    modalState = { open: true, phase: 'auto' }; view.rerender(<AuthModal />);
    expect(screen.queryByText('auth.modal.account.title')).toBeNull();
    expect(screen.queryByText('eric@illinois.edu')).toBeNull();
    await act(async () => next.resolve(ANON));
    expect(screen.getByText('auth.modal.signin.headline')).toBeInTheDocument();
  });

  it('ignores a rejected initial auth read after close and cleans up its subscription', async () => {
    const initial = heldAuth(); const stop = vi.fn();
    mockGetAuthState.mockReturnValueOnce(initial.promise).mockResolvedValue(PERMANENT);
    mockOnAuthChange.mockReturnValue(stop);
    const view = render(<AuthModal />);
    modalState = { open: false, phase: 'auto' }; view.rerender(<AuthModal />);
    expect(stop).toHaveBeenCalledTimes(1);
    await act(async () => initial.reject(new Error('closed modal failure')));
    modalState = { open: true, phase: 'auto' }; view.rerender(<AuthModal />);
    expect(await screen.findByText('auth.modal.account.title')).toBeInTheDocument();
    expect(screen.queryByTestId('auth-state-error')).toBeNull();
  });

  it('does not send an email when the forced sign-in current-session check fails', async () => {
    modalState = { open: true, phase: 'signin' };
    mockGetAuthState.mockResolvedValueOnce(PERMANENT).mockRejectedValue(new Error('auth check failed'));
    render(<AuthModal />);
    await waitFor(() => expect(mockGetAuthState).toHaveBeenCalledTimes(1));
    const input = screen.getByLabelText('auth.modal.signin.emailLabel');
    fireEvent.change(input, { target: { value: 'eric@illinois.edu' } }); fireEvent.submit(input.closest('form')!);
    expect(await screen.findByText('auth.modal.signin.sendUnconfirmed')).toBeInTheDocument();
    expect(mockSignIn).not.toHaveBeenCalled(); expect(mockSignInExisting).not.toHaveBeenCalled();
    expect(screen.getByText('auth.modal.signin.submit')).not.toBeDisabled();
    expect(setPhaseMock).not.toHaveBeenCalledWith('sent');
  });
});

// A sign-in leaves the page it starts on. Started on the order page, it keeps
// the package and the lab that page's address names, for /auth/callback to
// come back by; started anywhere else, it removes what an earlier one kept.
describe('AuthModal — the way back to the order page', () => {
  const KEY = STORAGE_KEYS.ORDER_RETURN;
  const CALLBACK = 'http://localhost:3000/auth/callback';
  const SENT = { ok: true, mode: 'sign-in', message: 'sent' };
  const earlier = () => JSON.stringify({ v: 1, package: 'single_email', opportunity: 'lab:old', at: Date.now() });
  const kept = () => {
    const raw = localStorage.getItem(KEY);
    return raw === null ? null : (JSON.parse(raw) as { package: unknown; opportunity: unknown });
  };
  /** What the device holds at the moment the sign-in itself is asked for. */
  const atTheCall = (mock: ReturnType<typeof vi.fn>, answer: unknown) => {
    const seen: Array<string | null> = [];
    mock.mockImplementation(async () => {
      seen.push(localStorage.getItem(KEY));
      return answer;
    });
    return seen;
  };

  async function byEmail() {
    const seen = atTheCall(mockSignIn, SENT);
    render(<AuthModal />);
    const input = await screen.findByLabelText('auth.modal.signin.emailLabel');
    fireEvent.change(input, { target: { value: 'student@example.edu' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => expect(mockSignIn).toHaveBeenCalledWith('student@example.edu', CALLBACK));
    return seen;
  }
  async function byEmailToAnExistingAccount() {
    mockSignIn.mockResolvedValue({ ok: false, reason: 'email-taken', message: 'taken' });
    const seen = atTheCall(mockSignInExisting, SENT);
    render(<AuthModal />);
    const input = await screen.findByLabelText('auth.modal.signin.emailLabel');
    fireEvent.change(input, { target: { value: 'student@example.edu' } });
    fireEvent.submit(input.closest('form')!);
    const existing = await screen.findByTestId('auth-modal-signin-existing');
    // This button is a start of its own: a sign-in started in another tab
    // since the first request has removed what that request kept.
    localStorage.removeItem(KEY);
    fireEvent.click(existing);
    await waitFor(() => expect(mockSignInExisting).toHaveBeenCalledWith('student@example.edu', CALLBACK));
    return seen;
  }
  async function byProvider() {
    const seen = atTheCall(mockOAuth, { ok: true, mode: 'sign-in', message: 'redirecting' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    fireEvent.click(screen.getByTestId('auth-provider-google'));
    await waitFor(() => expect(mockOAuth).toHaveBeenCalledWith('google', CALLBACK));
    return seen;
  }
  async function byProviderToAnExistingAccount() {
    mockOAuth.mockResolvedValue({ ok: false, reason: 'identity-taken', message: 'taken' });
    const seen = atTheCall(mockOAuthExisting, { ok: true, mode: 'sign-in', message: 'redirecting' });
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    fireEvent.click(screen.getByTestId('auth-provider-google'));
    const existing = await screen.findByTestId('auth-modal-oauth-signin-existing');
    localStorage.removeItem(KEY); // as above
    fireEvent.click(existing);
    await waitFor(() => expect(mockOAuthExisting).toHaveBeenCalledWith('google', CALLBACK));
    return seen;
  }
  async function bySigningInAgain() {
    modalState = { ...modalState, open: true, phase: 'signin' };
    mockGetAuthState.mockResolvedValue(PERMANENT);
    const seen = atTheCall(mockSignInExisting, SENT);
    render(<AuthModal />);
    await waitFor(() => expect(mockGetAuthState).toHaveBeenCalled());
    const input = screen.getByLabelText('auth.modal.signin.emailLabel');
    fireEvent.change(input, { target: { value: 'student@example.edu' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => expect(mockSignInExisting).toHaveBeenCalledWith('student@example.edu', CALLBACK));
    return seen;
  }
  const STARTS = [
    ['a link by email', byEmail],
    ['a link by email to an account that exists', byEmailToAnExistingAccount],
    ['a provider', byProvider],
    ['a provider, to an account that exists', byProviderToAnExistingAccount],
    ['signing in again under a session the server refused', bySigningInAgain],
  ] as const;

  beforeEach(() => {
    release.payments = true;
    mockGetAuthState.mockResolvedValue(ANON);
    vi.stubEnv('NEXT_PUBLIC_AUTH_PROVIDERS', 'google');
    window.history.replaceState(null, '', '/order?package=full_package&opportunity=lab:abc-1');
  });

  afterEach(() => {
    release.payments = false;
    window.history.replaceState(null, '', '/');
  });

  it.each(STARTS)('is kept before the sign-in is asked for: %s', async (_name, start) => {
    const seen = await start();
    expect(seen.map((raw) => raw && JSON.parse(raw))).toEqual([
      expect.objectContaining({ v: 1, package: 'full_package', opportunity: 'lab:abc-1' }),
    ]);
  });

  it.each(STARTS)('takes the place of what an earlier sign-in kept: %s', async (_name, start) => {
    localStorage.setItem(KEY, earlier());
    await start();
    expect(kept()).toMatchObject({ package: 'full_package', opportunity: 'lab:abc-1' });
  });

  it.each(STARTS)('the draft of an AI sign-in goes with that sign-in and with no other: %s', async (_name, start) => {
    for (const reason of ['ai-writing', 'header']) {
      modalState = { open: true, phase: 'auto', reason };
      localStorage.setItem(STORAGE_KEYS.AI_SIGN_IN_DRAFT, '{}');
      await start();
      expect(localStorage.getItem(STORAGE_KEYS.AI_SIGN_IN_DRAFT)).toBe(reason === 'ai-writing' ? '{}' : null);
      cleanup();
    }
  });

  it.each(STARTS)('is not kept, and an earlier one is removed, on any other page: %s', async (_name, start) => {
    window.history.replaceState(null, '', '/results?package=full_package');
    localStorage.setItem(KEY, earlier());
    const seen = await start();
    expect(seen).toEqual([null]);
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it.each(STARTS)('is not kept, and an earlier one is removed, while the order page is closed: %s', async (_name, start) => {
    release.payments = false;
    localStorage.setItem(KEY, earlier());
    const seen = await start();
    expect(seen).toEqual([null]);
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it('stays when the request for a link is refused', async () => {
    mockSignIn.mockResolvedValue({ ok: false, reason: 'rate-limited', message: 'wait' });
    render(<AuthModal />);
    const input = await screen.findByLabelText('auth.modal.signin.emailLabel');
    fireEvent.change(input, { target: { value: 'student@example.edu' } });
    fireEvent.submit(input.closest('form')!);
    await waitFor(() => expect(screen.getByText('wait')).toBeInTheDocument());
    expect(kept()).toMatchObject({ package: 'full_package', opportunity: 'lab:abc-1' });
  });

  // The other three starts, refused the same way.
  const REFUSED = { ok: false, reason: 'rate-limited', message: 'wait' };
  const HERE = { package: 'full_package', opportunity: 'lab:abc-1' };

  it('stays when the request for a link to an account that exists is refused', async () => {
    mockSignIn.mockResolvedValue({ ok: false, reason: 'email-taken', message: 'taken' });
    mockSignInExisting.mockResolvedValue(REFUSED);
    render(<AuthModal />);
    const input = await screen.findByLabelText('auth.modal.signin.emailLabel');
    fireEvent.change(input, { target: { value: 'student@example.edu' } });
    fireEvent.submit(input.closest('form')!);
    fireEvent.click(await screen.findByTestId('auth-modal-signin-existing'));
    await waitFor(() => expect(mockSignInExisting).toHaveBeenCalledTimes(1));
    await act(async () => {});
    expect(kept()).toMatchObject(HERE);
  });

  it('stays when the provider refuses the start', async () => {
    mockOAuth.mockResolvedValue(REFUSED);
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    fireEvent.click(screen.getByTestId('auth-provider-google'));
    await waitFor(() => expect(mockOAuth).toHaveBeenCalledTimes(1));
    await act(async () => {});
    expect(kept()).toMatchObject(HERE);
  });

  it('stays when the provider refuses the start to an account that exists', async () => {
    mockOAuth.mockResolvedValue({ ok: false, reason: 'identity-taken', message: 'taken' });
    mockOAuthExisting.mockResolvedValue(REFUSED);
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    fireEvent.click(screen.getByTestId('auth-provider-google'));
    fireEvent.click(await screen.findByTestId('auth-modal-oauth-signin-existing'));
    await waitFor(() => expect(mockOAuthExisting).toHaveBeenCalledTimes(1));
    await act(async () => {});
    expect(kept()).toMatchObject(HERE);
  });

  it('is not kept by opening the panel and closing it again', async () => {
    render(<AuthModal />);
    await waitFor(() => screen.getByText('auth.modal.signin.headline'));
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(closeModalMock).toHaveBeenCalled();
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it('removes, as a page loads, what no sign-in can use any more', () => {
    modalState = { open: false, phase: 'auto' };
    localStorage.setItem(KEY, JSON.stringify({ v: 1, package: 'full_package', opportunity: null, at: Date.now() - 3_600_001 }));
    render(<AuthModal />);
    expect(localStorage.getItem(KEY)).toBeNull();
  });

  it('leaves, as a page loads, what a sign-in in progress kept', () => {
    modalState = { open: false, phase: 'auto' };
    const fresh = earlier();
    localStorage.setItem(KEY, fresh);
    render(<AuthModal />);
    expect(localStorage.getItem(KEY)).toBe(fresh);
  });
});

