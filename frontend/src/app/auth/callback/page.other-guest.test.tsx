/*
 * Which guest a sign-in may speak for. The tabs here run the real
 * identity-owner, supabase and callback modules over one shared localStorage
 * and one shared session; only supabase-js is a stand-in, and its two merge
 * RPCs bind and replay a grant the way the migrations do.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';

interface Session { access_token: string; user: { id: string; is_anonymous: boolean; email: string | null } }
interface Grant { source: string; email: string | null; redeemedBy: string | null }
type Args = { p_token?: string; p_target_email?: string | null };
type Listener = (event: string, session: Session | null) => Promise<void>;

const browser = vi.hoisted(() => {
  process.env.NEXT_PUBLIC_SUPABASE_URL = 'https://test.supabase.co';
  process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY = 'test-anon-key';
  return {
    session: null as Session | null,
    opening: '',
    listeners: new Map<string, Listener[]>(),
    grants: new Map<string, Grant>(),
    refuse: null as string | null,
  };
});

vi.mock('@supabase/supabase-js', () => ({
  createClient: () => {
    const listeners: Listener[] = [];
    browser.listeners.set(browser.opening, listeners);
    return {
      auth: {
        getSession: async () => ({ data: { session: browser.session }, error: null }),
        signInWithOtp: async () => ({ data: {}, error: null }),
        signInWithOAuth: async () => ({ data: {}, error: null }),
        linkIdentity: async () => ({ data: {}, error: null }),
        updateUser: async () => ({ data: {}, error: null }),
        onAuthStateChange: (listener: Listener) => {
          listeners.push(listener);
          return { data: { subscription: { unsubscribe: () => {} } } };
        },
      },
      rpc: async (name: string, args: Args) => {
        const user = browser.session?.user;
        const raise = (message: string) => ({ data: null, error: { message } });
        if (!user || browser.refuse === name) return raise('upstream connect error');
        if (name === 'mint_merge_grant') {
          const token = `grant-${browser.grants.size + 1}`;
          browser.grants.set(token, { source: user.id, email: args.p_target_email ?? null, redeemedBy: null });
          return { data: token, error: null };
        }
        const grant = browser.grants.get(args.p_token ?? '');
        if (!grant) return raise('redeem_merge_grant: invalid grant');
        if (grant.redeemedBy !== null && grant.redeemedBy !== user.id) return raise('redeem_merge_grant: grant already used');
        if (grant.email !== null && grant.email !== user.email) return raise('redeem_merge_grant: grant not bound to this account');
        grant.redeemedBy = user.id;
        return { data: { merged: grant.source !== user.id, summary: { profile: 'adopted' } }, error: null };
      },
      from: () => { throw new Error('no tables here'); },
      storage: { from: vi.fn() },
    };
  },
}));
vi.mock('next/navigation', () => {
  const router = { replace: vi.fn(), push: vi.fn(), refresh: vi.fn() };
  const params = new URLSearchParams('?code=stub-code');
  return { useRouter: () => router, useSearchParams: () => params };
});
vi.mock('@/i18n/client', () => {
  const value = { t: (key: string) => key };
  return { useT: () => value };
});
vi.mock('@/lib/push', () => ({ synchronizePushOwner: async () => {} }));

const REDIRECT = 'http://localhost:3000/auth/callback';
const IMPORTS = 'ofe_custom_imports';
const GRANT = 'ofe_merge_grant';
const guest = (id: string): Session => ({ access_token: id, user: { id, is_anonymous: true, email: null } });
const account = (id: string): Session => ({ access_token: id, user: { id, is_anonymous: false, email: `${id}@example.edu` } });

/** A tab opens: its own copy of every module, hearing the shared session. */
async function openTab(name: string) {
  vi.resetModules();
  browser.opening = name;
  const owner = await import('@/lib/identity-owner');
  const auth = await import('@/lib/supabase');
  const { default: Callback } = await import('./page');
  auth.onAuthChange(() => {});
  const hears = async () => {
    await Promise.all((browser.listeners.get(name) ?? []).map((listener) => listener('SIGNED_IN', browser.session)));
  };
  return {
    auth,
    hears,
    /** The shared session becomes this one, and this tab is told. */
    becomes: async (session: Session) => { browser.session = session; await hears(); },
    owner: () => owner.getLocalOwnerState(),
    imports: () => owner.readUserScopedRaw(IMPORTS),
    keepImports: (value: string) => owner.writeUserScopedRaw(IMPORTS, value, owner.captureOwnerToken()),
    land: async (ending = 'successTitle') => {
      const page = render(<Callback />);
      await screen.findByText(`auth.callback.${ending}`);
      return page;
    },
  };
}

type Tab = Awaited<ReturnType<typeof openTab>>;
const existingSignIn = {
  email: (tab: Tab, to: string) => tab.auth.signInExistingEmail(`${to}@example.edu`, REDIRECT),
  OAuth: (tab: Tab) => tab.auth.signInExistingOAuth('google', REDIRECT),
};

async function firstGuest() {
  const tab = await openTab('home');
  await tab.becomes(guest('guest-1'));
  expect(tab.keepImports('GUEST 1')).toBe(true);
  return tab;
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  browser.session = null;
  browser.refuse = null;
  browser.listeners.clear();
  browser.grants.clear();
  vi.spyOn(console, 'warn').mockImplementation(() => {});
});

describe.each(['email', 'OAuth'] as const)('signing in to an existing account (%s)', (path) => {
  const start = existingSignIn[path];

  it('hands the guest\'s local data to the account, in this tab and the one left open', async () => {
    const home = await firstGuest();
    await start(home, 'account-p');
    const callback = await openTab('callback');
    browser.session = account('account-p');
    await home.hears();
    expect(home.owner()).toEqual({ uid: 'account-p', status: 'blocked' });
    await callback.land();
    expect(callback.imports()).toBe('GUEST 1');
    expect(localStorage.getItem(GRANT)).toBeNull();
    await home.hears();
    expect(home.imports()).toBe('GUEST 1');
  });

  it('still does after a merge that failed is retried', async () => {
    const home = await firstGuest();
    await start(home, 'account-p');
    const callback = await openTab('callback');
    browser.session = account('account-p');
    browser.refuse = 'redeem_merge_grant';
    await callback.land('mergeFailedTitle');
    expect(callback.owner().status).toBe('blocked');
    browser.refuse = null;
    fireEvent.click(screen.getByTestId('callback-merge-retry'));
    await screen.findByText('auth.callback.successTitle');
    expect(callback.imports()).toBe('GUEST 1');
  });

  it('still does when the tab closed after the merge and the page is opened again', async () => {
    const home = await firstGuest();
    await start(home, 'account-p');
    browser.session = account('account-p');
    expect((await (await openTab('closed')).auth.redeemPendingMerge()).kind).toBe('success');
    const callback = await openTab('callback');
    await callback.hears();
    await callback.land();
    expect(callback.imports()).toBe('GUEST 1');
  });

  it('gives the account a fresh start when the data is an earlier guest\'s, whose own merge failed', async () => {
    const home = await firstGuest();
    await start(home, 'account-p');
    browser.refuse = 'redeem_merge_grant';
    browser.session = account('account-p');
    (await (await openTab('died')).land('mergeFailedTitle')).unmount();
    browser.refuse = null;
    // That account's session is gone without a sign-out, and the browser has a new guest.
    const second = await openTab('second');
    await second.becomes(guest('guest-2'));
    expect(second.owner()).toEqual({ uid: 'guest-2', status: 'blocked' });
    await start(second, 'account-q');
    const callback = await openTab('callback');
    browser.session = account('account-q');
    await callback.hears();
    await callback.land();
    expect(callback.owner()).toEqual({ uid: 'account-q', status: 'ready' });
    expect(callback.imports()).toBeNull();
    expect(localStorage.getItem(GRANT)).toBeNull();
    // The tabs still open follow, and what they keep from here is the account's.
    await second.hears();
    expect(second.owner()).toEqual({ uid: 'account-q', status: 'ready' });
    expect(second.keepImports('ACCOUNT Q')).toBe(true);
    expect(callback.imports()).toBe('ACCOUNT Q');
  });
});

describe('a grant left by an earlier guest', () => {
  /** Guest 1 went to the provider and never came back; guest 2 is here now. */
  async function secondGuest() {
    await existingSignIn.OAuth(await firstGuest());
    const second = await openTab('second');
    await second.becomes(guest('guest-2'));
    return second;
  }

  it.each(['email', 'OAuth'] as const)('is not redeemed by a later sign-in whose own mint failed (%s)', async (path) => {
    const second = await secondGuest();
    browser.refuse = 'mint_merge_grant';
    await existingSignIn[path](second, 'account-q');
    const callback = await openTab('callback');
    browser.session = account('account-q');
    await callback.land();
    expect(callback.owner()).toEqual({ uid: 'account-q', status: 'ready' });
    expect(callback.imports()).toBeNull();
    expect(browser.grants.get('grant-1')?.redeemedBy).toBeNull();
  });

  it.each([
    ['an address', (tab: Tab) => tab.auth.signInOrLinkEmail('guest-2@example.edu', REDIRECT)],
    ['a provider', (tab: Tab) => tab.auth.signInWithOAuthProvider('google', REDIRECT)],
  ])('is not redeemed by a later guest who links %s instead', async (_what, link) => {
    const second = await secondGuest();
    await link(second);
    const callback = await openTab('callback');
    browser.session = account('guest-2');
    await callback.land();
    expect(callback.owner()).toEqual({ uid: 'guest-2', status: 'ready' });
    expect(callback.imports()).toBeNull();
    expect(browser.grants.get('grant-1')?.redeemedBy).toBeNull();
  });
});
