import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mockOpenModal = vi.fn();
const mockGetAuthState = vi.fn();
const mockGetMyOrders = vi.fn();
const mockCreateOrder = vi.fn();
const mockClaimOrderPaid = vi.fn();
const mockCancelOrder = vi.fn();

type Auth = {
  user: { id: string } | null;
  isAnonymous: boolean;
  email: string | null;
  session?: { access_token: string } | null;
};
let authCallback: ((state: Auth) => void) | null = null;
let search = '';

vi.mock('@/lib/supabase', () => ({
  getAuthState: () => mockGetAuthState(),
  onAuthChange: (cb: typeof authCallback) => {
    authCallback = cb;
    return () => { authCallback = null; };
  },
}));

vi.mock('@/lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/api')>();
  return {
    ApiError: actual.ApiError,
    getMyOrders: () => mockGetMyOrders(),
    createOrder: (...args: unknown[]) => mockCreateOrder(...args),
    claimOrderPaid: (...args: unknown[]) => mockClaimOrderPaid(...args),
    cancelOrder: (...args: unknown[]) => mockCancelOrder(...args),
  };
});

vi.mock('@/lib/auth-modal-context', () => ({
  useAuthModal: () => ({ openModal: mockOpenModal, closeModal: vi.fn() }),
}));

vi.mock('next/navigation', () => ({
  useSearchParams: () => new URLSearchParams(search),
}));

const language = vi.hoisted(() => ({ locale: 'en' as 'en' | 'zh' }));
vi.mock('@/i18n/client', async () => {
  const { translate } = await import('@/i18n/translate');
  return {
    useT: () => ({
      t: (key: string, vars?: Record<string, string | number>) => translate(language.locale, key, vars),
      locale: language.locale,
    }),
  };
});

// The shipped value is off. On for the suites that are about paying.
const release = vi.hoisted(() => ({ conciergePayQr: true }));
vi.mock('@/lib/release-scope', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/release-scope')>();
  return {
    ...actual,
    RELEASE_SCOPE: { ...actual.RELEASE_SCOPE, get conciergePayQr() { return release.conciergePayQr; } },
  };
});

import { ApiError } from '@/lib/api';
import OrderClient, { MAX_ORDER_NOTE_CHARACTERS } from './OrderClient';

const SIGNED_IN: Auth = {
  user: { id: 'uid-1' }, isAnonymous: false, email: 'student@example.edu', session: { access_token: 'token-1' },
};
const GUEST: Auth = { user: { id: 'anon-1' }, isAnonymous: true, email: null, session: { access_token: 'token-guest' } };
/** The same account with another session: signed in again, or the token renewed. */
const signedInAgain = (token: string): Auth => ({ ...SIGNED_IN, session: { access_token: token } });
const USED_LINK = 'ofe_order_used_link';
const ID = '11111111-2222-4333-8444-555555555555';
const OTHER_ID = '99999999-2222-4333-8444-555555555555';

function order(overrides: Record<string, unknown> = {}) {
  return {
    id: ID,
    package: 'single_email',
    amount_cents: 990,
    currency: 'usd',
    status: 'pending',
    channel: 'manual',
    note: 'the Okafor lab',
    created_at: '2026-12-25T12:00:00+00:00',
    paid_at: null,
    ...overrides,
  };
}

const noteField = () => screen.getByLabelText('Which professor or lab?') as HTMLTextAreaElement;

/**
 * The router owns the address, and `search` is its view of it. Next wraps
 * replaceState and pushState: a call the page makes itself is either lost on
 * the router's next update or is a navigation of the router's, which takes
 * the place of one the student has just started. So the page makes none, and
 * every test here ends by checking that.
 */
const nativeReplaceState = window.history.replaceState.bind(window.history);
const nativePushState = window.history.pushState.bind(window.history);
const addressCalls: string[] = [];
/** Where the test itself last put the address bar. */
let address = '/order';
const addressNow = () => window.location.pathname + window.location.search + window.location.hash;

/** The student arrives by a link: the router's view of it and the address bar agree. */
function arriveBy(query: string) {
  search = query;
  address = query ? `/order?${query}` : '/order';
  nativeReplaceState(null, '', address);
}
/** The same address again, in the same tab: what a reload or Back gives the page. */
function reload() {
  cleanup();
  render(<OrderClient />);
}
/**
 * The browser's own name for this visit (the Navigation API's entry key): a
 * reload and Back keep it, following a link makes another. null is a browser
 * that names none, which is what jsdom is.
 */
const visitMoves = new EventTarget();
function visit(key: string | null) {
  if (key === null) delete (window as { navigation?: unknown }).navigation;
  else {
    Object.defineProperty(window, 'navigation', {
      configurable: true,
      value: {
        currentEntry: { key },
        addEventListener: visitMoves.addEventListener.bind(visitMoves),
        removeEventListener: visitMoves.removeEventListener.bind(visitMoves),
      },
    });
  }
}
/**
 * A move inside the page that the browser files as another entry: the skip
 * link, a menu's fragment link, Back from one. The page stays as it is.
 */
function moveTo(key: string, to: string) {
  address = to;
  nativeReplaceState(null, '', to);
  visit(key);
  act(() => { visitMoves.dispatchEvent(new Event('currententrychange')); });
}
const kept = () => JSON.parse(window.sessionStorage.getItem(USED_LINK) ?? 'null');
const PAID = { status: 'paid', paid_at: '2026-12-26T12:00:00+00:00' };
const alerts = () => screen.queryAllByRole('alert').map((node) => node.textContent);

beforeEach(() => {
  addressCalls.length = 0;
  window.history.replaceState = (_data, _unused, url) => { addressCalls.push(`replaceState ${String(url)}`); };
  window.history.pushState = (_data, _unused, url) => { addressCalls.push(`pushState ${String(url)}`); };
  arriveBy('');
  visit(null);
  language.locale = 'en';
  release.conciergePayQr = true;
  authCallback = null;
  mockOpenModal.mockReset();
  mockGetAuthState.mockReset().mockResolvedValue(SIGNED_IN);
  mockGetMyOrders.mockReset().mockResolvedValue([]);
  mockCreateOrder.mockReset().mockResolvedValue(order());
  mockClaimOrderPaid.mockReset().mockResolvedValue({ id: ID, status: 'awaiting_confirm' });
  mockCancelOrder.mockReset().mockResolvedValue({ id: ID, status: 'cancelled' });
});

afterEach(() => {
  cleanup();
  visit(null);
  window.history.replaceState = nativeReplaceState;
  window.history.pushState = nativePushState;
  expect(addressCalls).toEqual([]);
  // Nor by a way around the two recorders.
  expect(addressNow()).toBe(address);
});

describe('order page: who may order', () => {
  it('asks a guest to sign in and reads no orders', async () => {
    mockGetAuthState.mockResolvedValue(GUEST);
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Sign in' }));
    expect(mockOpenModal).toHaveBeenCalledTimes(1);
    expect(mockGetMyOrders).not.toHaveBeenCalled();
    // The way back after the sign-in is the sign-in panel's to keep, as the
    // sign-in starts. This page keeps nothing for it.
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it('asks a visitor with no session to sign in', async () => {
    mockGetAuthState.mockResolvedValue({ user: null, isAnonymous: false, email: null });
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: 'Sign in to order' })).toBeInTheDocument();
    expect(mockGetMyOrders).not.toHaveBeenCalled();
  });

  it('believes a live sign-in over an older snapshot that arrives after it', async () => {
    let deliver: (state: Auth) => void = () => {};
    mockGetAuthState.mockReturnValue(new Promise<Auth>((resolve) => { deliver = resolve; }));
    render(<OrderClient />);
    act(() => { authCallback?.(SIGNED_IN); });
    expect(await screen.findByText('Choose a package')).toBeInTheDocument();
    await act(async () => { deliver(GUEST); });
    expect(screen.getByText('Choose a package')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Sign in to order' })).toBeNull();
  });

  it('drops one account’s order from the screen when another signs in', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: 'Pay $9.90' })).toBeInTheDocument();

    mockGetMyOrders.mockResolvedValueOnce([]);
    act(() => { authCallback?.({ user: { id: 'uid-2' }, isAnonymous: false, email: 'other@example.edu' }); });
    expect(await screen.findByText('Choose a package')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Pay $9.90' })).toBeNull();
    expect(mockGetMyOrders).toHaveBeenCalledTimes(2);
  });

  it('drops what one account typed when another signs in', async () => {
    render(<OrderClient />);
    fireEvent.change(await screen.findByLabelText('Which professor or lab?'), { target: { value: 'my lab' } });
    act(() => { authCallback?.({ user: { id: 'uid-2' }, isAnonymous: false, email: 'other@example.edu' }); });
    await waitFor(() => expect(mockGetMyOrders).toHaveBeenCalledTimes(2));
    expect(noteField().value).toBe('');
  });

  it('shows the sign-in card again after signing out', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    act(() => { authCallback?.({ user: null, isAnonymous: false, email: null }); });
    expect(await screen.findByRole('heading', { name: 'Sign in to order' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Pay $9.90' })).toBeNull();
  });
});

describe('order page: choosing a package', () => {
  it('starts on the package named in the link and on the lab the student came from', async () => {
    search = 'package=full_package&opportunity=0088a9eb2812c2f4';
    render(<OrderClient />);
    expect(await screen.findByRole('radio', { name: /Five labs/ })).toBeChecked();
    expect(noteField().value).toMatch(/\/opportunities\/0088a9eb2812c2f4$/);
    expect(screen.getByRole('button', { name: 'Continue to payment · $49.00' })).toBeInTheDocument();
  });

  it.each([
    '../../admin', 'a b', 'id?x=1', 'id#frag', '<script>', 'x'.repeat(81), '',
  ])('ignores a package it does not know and the lab id %j', async (opportunity) => {
    search = `package=free_lunch&opportunity=${encodeURIComponent(opportunity)}`;
    render(<OrderClient />);
    expect(await screen.findByRole('radio', { name: /One lab/ })).toBeChecked();
    expect(noteField().value).toBe('');
  });

  // Terms section 7: price, included service, fulfillment timeline,
  // cancellation terms and refund policy, shown before the step that opens
  // an order.
  it('shows what is included, delivery, cancelling, refunds and the Terms above the button', async () => {
    render(<OrderClient />);
    const button = await screen.findByRole('button', { name: 'Continue to payment · $9.90' });
    const before = [
      screen.getByText('A person reads the lab'),
      screen.getByText('Your résumé tailored to it'),
      screen.getByText('An email drafted for you to send'),
      screen.getByText('Delivery: by email to the address on your account, within 3 business days after we confirm your payment.'),
      screen.getByText('Cancelling: an order costs nothing until you pay. You can cancel it yourself until you tell us you have paid; after that, write to us.'),
      screen.getByText('Refunds: write to us before delivery, or within 7 days after you receive the materials, and we refund the full amount.'),
      screen.getByText('What we do not do: we do not send email as you, and we cannot promise that a professor replies.'),
      screen.getByRole('link', { name: 'Terms of Service' }),
    ];
    for (const node of before) {
      expect(button.compareDocumentPosition(node) & Node.DOCUMENT_POSITION_PRECEDING).toBeTruthy();
    }
    expect(screen.getByRole('link', { name: 'Terms of Service' })).toHaveAttribute('href', '/terms');
    expect(screen.getByText(/By continuing you agree to the/).textContent)
      .toBe('By continuing you agree to the Terms of Service.');
  });

  it.each([
    '', '   ', '\n\t ',
    // Nothing a person can read: a zero-width space, punctuation, a control character.
    '\u200b', '...', '\u0007',
  ])('opens no order for the note %j and takes the student to the field', async (blank) => {
    render(<OrderClient />);
    fireEvent.change(await screen.findByLabelText('Which professor or lab?'), { target: { value: blank } });
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Tell us which professor or lab this is for.');
    expect(mockCreateOrder).not.toHaveBeenCalled();
    expect(noteField()).toHaveFocus();
    expect(noteField()).toHaveAttribute('aria-invalid', 'true');
    expect(noteField().getAttribute('aria-describedby')).toContain('order-note-error');

    fireEvent.change(noteField(), { target: { value: 'a lab' } });
    expect(screen.queryByRole('alert')).toBeNull();
    expect(noteField()).not.toHaveAttribute('aria-invalid');
  });

  it('marks the note as required and holds it to the server’s length', async () => {
    render(<OrderClient />);
    await screen.findByText('Choose a package');
    expect(noteField()).toHaveAttribute('aria-required', 'true');
    expect(noteField()).toHaveAttribute('maxlength', String(MAX_ORDER_NOTE_CHARACTERS));
    expect(MAX_ORDER_NOTE_CHARACTERS).toBe(1000);
  });

  it('sends the package id and the note, never an amount, then takes the student to the order to pay', async () => {
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('radio', { name: /Five labs/ }));
    fireEvent.change(noteField(), { target: { value: '  five labs  ' } });
    mockGetMyOrders.mockResolvedValueOnce([order({ package: 'full_package', amount_cents: 4900 })]);
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $49.00' }));

    const heading = await screen.findByRole('heading', { name: 'Pay $49.00' });
    expect(mockCreateOrder).toHaveBeenCalledTimes(1);
    expect(mockCreateOrder).toHaveBeenCalledWith('full_package', 'five labs');
    await waitFor(() => expect(heading).toHaveFocus());
  });

  it.each([
    ['OPEN_ORDER_EXISTS', 409, 'You already have an open order.'],
    ['EMAIL_NOT_CONFIRMED', 409, "Confirm your account's email address before ordering."],
    ['ORDER_LIMIT_REACHED', 429, 'Too many orders today. Please try again tomorrow.'],
    ['PAYMENT_NOT_OPEN', 503, 'Payment is not open yet.'],
    ['NOTE_REQUIRED', 400, 'Tell us which professor or lab this is for.'],
    ['SIGN_IN_REQUIRED', 401, 'Your sign-in has expired. Sign in again to continue.'],
    ['SIGN_IN_UNCHECKED', 503, 'Something went wrong. Please try again.'],
    ['HTTP_502', 502, 'Something went wrong. Please try again.'],
  ])('words the server’s refusal %s, keeps what was typed and takes the student to the message', async (code, status, message) => {
    mockCreateOrder.mockRejectedValue(new ApiError(status, code, 'server text', false));
    render(<OrderClient />);
    fireEvent.change(await screen.findByLabelText('Which professor or lab?'), { target: { value: 'a lab' } });
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(message);
    await waitFor(() => expect(alert).toHaveFocus());
    expect(screen.queryByText('server text')).toBeNull();
    expect(noteField().value).toBe('a lab');
  });

  it('reads the orders again when the server says one is already open', async () => {
    mockCreateOrder.mockRejectedValue(new ApiError(409, 'OPEN_ORDER_EXISTS', 'x', false));
    render(<OrderClient />);
    fireEvent.change(await screen.findByLabelText('Which professor or lab?'), { target: { value: 'a lab' } });
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    expect(await screen.findByRole('heading', { name: 'Pay $9.90' })).toBeInTheDocument();
  });

  it('does not call an identity change in this browser a changed order', async () => {
    mockCreateOrder.mockRejectedValue(new ApiError(409, 'WRITING_OWNER_CHANGED', 'x', false));
    render(<OrderClient />);
    fireEvent.change(await screen.findByLabelText('Which professor or lab?'), { target: { value: 'a lab' } });
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Something went wrong. Please try again.');
    expect(mockGetMyOrders).toHaveBeenCalledTimes(1);
  });

  it('takes a refusal off the screen once the next try goes through', async () => {
    mockCreateOrder.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    render(<OrderClient />);
    fireEvent.change(await screen.findByLabelText('Which professor or lab?'), { target: { value: 'a lab' } });
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Something went wrong.');

    mockGetMyOrders.mockResolvedValueOnce([order()]);
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    expect(await screen.findByRole('heading', { name: 'Pay $9.90' })).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('offers no way to open an order while the payment channel is closed', async () => {
    release.conciergePayQr = false;
    render(<OrderClient />);
    await screen.findByText('Choose a package');
    expect(screen.getByText('Payment is not open yet.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Continue to payment/ })).toBeNull();
    // Nothing to continue with, so nothing to agree to by continuing.
    expect(screen.queryByText(/By continuing you agree/)).toBeNull();
  });

  it('turns a pasted manual line break into a line and drops what the server refuses', async () => {
    render(<OrderClient />);
    await screen.findByText('Choose a package');
    // A vertical tab is what a word processor's manual line break pastes as.
    fireEvent.change(noteField(), { target: { value: '  Lab one\u000BLab two\u000CLab\u0007 three\u007F\n' } });
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    await waitFor(() => expect(mockCreateOrder).toHaveBeenCalledWith('single_email', 'Lab one\nLab two\nLab three'));
  });

  it('uses a link once: after the order it opened is paid, a reload shows the payment and not the form', async () => {
    arriveBy('package=full_package&opportunity=abc123');
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Continue to payment · $49.00' }));
    mockGetMyOrders.mockResolvedValue([order({ package: 'full_package', amount_cents: 4900 })]);
    await screen.findByRole('heading', { name: 'Pay $49.00' });

    // The operator confirms; the student reloads.
    mockGetMyOrders.mockResolvedValue([order({ package: 'full_package', amount_cents: 4900, ...PAID })]);
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
    // Asked for, the form still starts where the link pointed.
    fireEvent.click(screen.getByRole('button', { name: 'Order another' }));
    expect(screen.getByRole('radio', { name: /Five labs/ })).toBeChecked();
  });

  it('opens the form for a link that led this tab to another order than the one now paid', async () => {
    arriveBy('package=full_package');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });

    // That order was cancelled; a later one, ordered elsewhere, is paid.
    mockGetMyOrders.mockResolvedValue([order({ id: OTHER_ID, ...PAID }), order({ status: 'cancelled' })]);
    reload();
    expect(await screen.findByRole('radio', { name: /Five labs/ })).toBeChecked();
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
  });

  it('opens the form for another link than the one this tab used', async () => {
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });

    cleanup();
    arriveBy('package=full_package');
    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    render(<OrderClient />);
    expect(await screen.findByRole('radio', { name: /Five labs/ })).toBeChecked();
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
  });

  it('keeps only the link and the order number the page prints', async () => {
    arriveBy('package=full_package&opportunity=abc123');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    expect(JSON.parse(window.sessionStorage.getItem(USED_LINK) ?? 'null')).toEqual({
      links: ['package=full_package&opportunity=abc123'], order: '11111111',
    });
    expect(window.localStorage.length).toBe(0);
  });

  it('keeps nothing for a student who arrived without a link', async () => {
    arriveBy('utm_source=newsletter');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    expect(window.sessionStorage.getItem(USED_LINK)).toBeNull();
  });

  it.each([
    'not json', '[]', 'null', '7', '"package=full_package"',
    '{"links":["package=full_package"]}', '{"links":["package=full_package"],"order":11111111}',
    '{"links":["package=single_email"],"order":"11111111"}',
    '{"links":"package=full_package","order":"11111111"}', '{"links":[["package=full_package"]],"order":"11111111"}',
    '{"links":[],"order":"11111111"}', '{"order":"11111111"}',
  ])('opens the form the link asks for when what the tab kept is %j', async (held) => {
    window.sessionStorage.setItem(USED_LINK, held);
    visit('first');
    arriveBy('package=full_package');
    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    render(<OrderClient />);
    expect(await screen.findByRole('radio', { name: /Five labs/ })).toBeChecked();
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
    // Nor is it taken for an order to keep under the next entry.
    moveTo('second', '/order?package=full_package#main-content');
    expect(window.sessionStorage.getItem(USED_LINK)).toBe(held);
  });

  it('writes back only the links and the names of visits that are text', async () => {
    window.sessionStorage.setItem(USED_LINK, JSON.stringify({
      links: [7, 'package=full_package', null, ['package=single_email']], order: '11111111', visits: [3, 'zero', {}],
    }));
    visit('first');
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    expect(kept()).toEqual({
      links: ['package=full_package', 'package=single_email'], order: '11111111', visits: ['zero', 'first'],
    });
  });

  it('works in a browser that refuses to keep anything', async () => {
    vi.spyOn(window.sessionStorage, 'getItem').mockImplementation(() => { throw new Error('denied'); });
    vi.spyOn(window.sessionStorage, 'setItem').mockImplementation(() => { throw new Error('denied'); });
    arriveBy('package=full_package&opportunity=abc123');
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Continue to payment · $49.00' }));
    mockGetMyOrders.mockResolvedValue([order({ package: 'full_package', amount_cents: 4900 })]);
    expect(await screen.findByRole('heading', { name: 'Pay $49.00' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
    expect(alerts()).toEqual([]);
  });

  it('opens the form when the same link is followed again, and the payment on a reload or Back', async () => {
    visit('first');
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();

    // The pricing page makes the same link every time. Pressed again, it is another visit.
    visit('second');
    reload();
    expect(await screen.findByText('Choose a package')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();

    // Back, to the visit that led to the order.
    visit('first');
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
  });

  it('keeps the visit beside the link in a browser that names its visits', async () => {
    visit('first');
    arriveBy('package=full_package');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    expect(kept()).toEqual({ links: ['package=full_package'], order: '11111111', visits: ['first'] });
  });

  it('shows the payment on a reload after a link inside the page gave the visit another name', async () => {
    visit('first');
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    const readsBefore = mockGetMyOrders.mock.calls.length;

    // The skip link: the same page, another entry in the browser's history.
    moveTo('second', '/order?package=single_email#main-content');
    expect(kept()).toEqual({ links: ['package=single_email'], order: '11111111', visits: ['first', 'second'] });
    expect(mockGetMyOrders).toHaveBeenCalledTimes(readsBefore);

    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();

    // Back, to the entry without the fragment.
    visit('first');
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
  });

  it('shows the payment on Back to the first of two visits that found the same order open', async () => {
    visit('first');
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });

    // The pricing page, the same package again: the order is still open.
    visit('third');
    reload();
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    expect(kept()).toEqual({ links: ['package=single_email'], order: '11111111', visits: ['first', 'third'] });

    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    visit('first');
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    visit('third');
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    // A visit that never saw the order: the link is followed to order again.
    visit('fourth');
    reload();
    expect(await screen.findByText('Choose a package')).toBeInTheDocument();
  });

  it('names a visit once, however often the student comes back to it', async () => {
    visit('first');
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    moveTo('second', '/order?package=single_email#main-content');
    moveTo('first', '/order?package=single_email');
    // The entry the student is on is the newest: the last to be forgotten.
    expect(kept().visits).toEqual(['second', 'first']);
    moveTo('second', '/order?package=single_email#main-content');
    reload();
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    expect(kept()).toEqual({ links: ['package=single_email'], order: '11111111', visits: ['first', 'second'] });
  });

  it('starts the visits over for another order by the same link', async () => {
    visit('first');
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });

    visit('second');
    mockGetMyOrders.mockResolvedValue([order({ id: OTHER_ID })]);
    reload();
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    expect(kept()).toEqual({ links: ['package=single_email'], order: '99999999', visits: ['second'] });
  });

  it('holds the eight newest visits, and the form is what an older one shows', async () => {
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order()]);
    visit('v0');
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    for (let n = 1; n <= 8; n += 1) moveTo(`v${n}`, `/order?package=single_email#f${n}`);
    expect(kept().visits).toEqual(['v1', 'v2', 'v3', 'v4', 'v5', 'v6', 'v7', 'v8']);

    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    visit('v1');
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    visit('v0');
    reload();
    expect(await screen.findByText('Choose a package')).toBeInTheDocument();
  });

  it.each([
    ['another page', '/pricing'],
    ['another page that is sent the same package', '/pricing?package=single_email'],
    ['another package', '/order?package=full_package'],
    ['the order page without the link', '/order'],
    ['another lab', '/order?package=single_email&opportunity=abc123'],
    ['a page under this one', '/order/x?package=single_email'],
    ['a page whose address starts like this one', '/orders?package=single_email'],
  ])('does not name a visit that is to %s', async (_what, address) => {
    visit('first');
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    // The router's move, seen before this page is taken down.
    moveTo('second', address);
    expect(kept()).toEqual({ links: ['package=single_email'], order: '11111111', visits: ['first'] });
  });

  it('names a visit to this page by the same link with something more in the query', async () => {
    visit('first');
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    moveTo('second', '/order?utm_source=mail&package=single_email');
    expect(kept()).toEqual({ links: ['package=single_email'], order: '11111111', visits: ['first', 'second'] });
  });

  it('is listening for a move before any read has answered', async () => {
    // Put up with the page, not after the answer: a move that follows the
    // answer at once is heard.
    const heard = vi.spyOn(visitMoves, 'addEventListener');
    visit('first');
    arriveBy('package=single_email');
    mockGetMyOrders.mockReturnValue(new Promise(() => {}));
    render(<OrderClient />);
    await waitFor(() => expect(mockGetMyOrders).toHaveBeenCalledTimes(1));
    expect(heard.mock.calls.map(([name]) => name)).toEqual(['currententrychange']);
    // And there is nothing to keep yet.
    moveTo('second', '/order?package=single_email#main-content');
    expect(kept()).toBeNull();
  });

  it('keeps nothing for a read that answers after the router has left for another page', async () => {
    visit('first');
    arriveBy('package=single_email');
    let answer: (rows: unknown[]) => void = () => {};
    mockGetMyOrders.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    render(<OrderClient />);
    await waitFor(() => expect(mockGetMyOrders).toHaveBeenCalledTimes(1));
    // The router's pushState to the next page comes before this page is taken down.
    address = '/pricing';
    nativeReplaceState(null, '', address);
    visit('second');
    await act(async () => { answer([order()]); });
    expect(kept()).toBeNull();
  });

  it('keeps nothing for that read when the page has drawn itself again since the router left', async () => {
    visit('first');
    arriveBy('package=single_email');
    let answer: (rows: unknown[]) => void = () => {};
    mockGetMyOrders.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    const { rerender } = render(<OrderClient />);
    await waitFor(() => expect(mockGetMyOrders).toHaveBeenCalledTimes(1));
    // The next page is sent the same package: only where this page was put up tells them apart.
    address = '/pricing?package=single_email';
    nativeReplaceState(null, '', address);
    visit('second');
    rerender(<OrderClient />);
    await act(async () => { answer([order()]); });
    expect(kept()).toBeNull();
  });

  it('keeps the entries of one order under every link that led to it', async () => {
    // The pricing page has a link for each package. One order is open; the
    // student follows the other link and is shown that order again.
    visit('first');
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    visit('third');
    arriveBy('package=full_package');
    reload();
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    expect(kept()).toEqual({
      links: ['package=single_email', 'package=full_package'], order: '11111111', visits: ['first', 'third'],
    });

    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    visit('first');
    arriveBy('package=single_email');
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    visit('third');
    arriveBy('package=full_package');
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    // Either link followed again is a student who came to order again.
    visit('fifth');
    reload();
    expect(await screen.findByText('Choose a package')).toBeInTheDocument();
    // And a link that never led to the order is the form on any entry.
    visit('first');
    arriveBy('opportunity=abc123');
    reload();
    expect(await screen.findByText('Choose a package')).toBeInTheDocument();
  });

  it('keeps every link that led to the order in a browser that names no visits', async () => {
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    arriveBy('package=full_package');
    reload();
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    expect(kept()).toEqual({ links: ['package=single_email', 'package=full_package'], order: '11111111' });
    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    arriveBy('package=single_email');
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
  });

  it('names a link once, and holds the eight newest', async () => {
    mockGetMyOrders.mockResolvedValue([order()]);
    arriveBy('opportunity=lab0');
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    for (let n = 1; n <= 8; n += 1) {
      arriveBy(`opportunity=lab${n}`);
      reload();
      await screen.findByRole('heading', { name: 'Pay $9.90' });
    }
    arriveBy('opportunity=lab3');
    reload();
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    expect(kept().links).toEqual([1, 2, 4, 5, 6, 7, 8, 3].map((n) => `opportunity=lab${n}`));
  });

  it('leaves the kept visits as they are when the browser has no name for this one', async () => {
    window.sessionStorage.setItem(USED_LINK, JSON.stringify({
      links: ['package=single_email'], order: '11111111', visits: ['first'],
    }));
    visit(null);
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    expect(kept()).toEqual({ links: ['package=single_email'], order: '11111111', visits: ['first'] });
  });

  it('names no visit before the link has led to an order, and none after the page is gone', async () => {
    visit('first');
    arriveBy('package=single_email');
    render(<OrderClient />);
    await screen.findByText('Choose a package');
    moveTo('second', '/order?package=single_email#main-content');
    expect(kept()).toBeNull();

    cleanup();
    visit('first');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    cleanup();
    moveTo('third', '/order?package=single_email#main-content');
    expect(kept()).toEqual({ links: ['package=single_email'], order: '11111111', visits: ['first'] });
  });

  it('opens the form for visits kept by name when the browser now names none', async () => {
    // One tab does not change browsers. What the rule gives is still fixed: no name is not a kept name.
    window.sessionStorage.setItem(USED_LINK, JSON.stringify({
      links: ['package=full_package'], order: '11111111', visits: ['first', ''],
    }));
    visit(null);
    arriveBy('package=full_package');
    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    render(<OrderClient />);
    expect(await screen.findByText('Choose a package')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
  });

  it('reads only the names in a kept list, and writes only those back', async () => {
    window.sessionStorage.setItem(USED_LINK, JSON.stringify({
      links: ['package=full_package'], order: '11111111', visits: [7, 'first', null, { key: 'second' }],
    }));
    visit('second');
    arriveBy('package=full_package');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    expect(kept()).toEqual({ links: ['package=full_package'], order: '11111111', visits: ['first', 'second'] });
  });

  it.each([7, null, 'first', {}])('takes kept visits that are not a list for none kept, %j', async (visits) => {
    window.sessionStorage.setItem(USED_LINK, JSON.stringify({
      links: ['package=full_package'], order: '11111111', visits,
    }));
    visit('second');
    arriveBy('package=full_package');
    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
  });

  it('knows a link by its package and its lab, in whatever order and company they arrive', async () => {
    arriveBy('utm_source=newsletter&opportunity=abc123&package=full_package');
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    // Only what the page reads is kept: the rest of the query is not its to hold.
    expect(JSON.parse(window.sessionStorage.getItem(USED_LINK) ?? 'null')).toEqual({
      links: ['package=full_package&opportunity=abc123'], order: '11111111',
    });

    cleanup();
    arriveBy('package=full_package&opportunity=abc123');
    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
  });

  it('takes a link that names only a lab for a student who came to order', async () => {
    arriveBy('opportunity=abc123');
    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    render(<OrderClient />);
    expect(await screen.findByText('Choose a package')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
  });

  it('shows the payment for the order it just opened when that order is first read back paid', async () => {
    arriveBy('package=full_package&opportunity=abc123');
    mockCreateOrder.mockResolvedValue(order({ package: 'full_package', amount_cents: 4900 }));
    render(<OrderClient />);
    const submit = await screen.findByRole('button', { name: 'Continue to payment · $49.00' });
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    fireEvent.click(submit);
    await waitFor(() => expect(alerts()).toEqual(['This page could not be refreshed and may be out of date.Try again']));
    // Paid and confirmed before the page reads again.
    mockGetMyOrders.mockResolvedValue([order({ package: 'full_package', amount_cents: 4900, ...PAID })]);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
  });

  it.each([null, {}, { id: 5 }, { id: null }, { id: '' }])(
    'reads what the server holds when an accepted order is answered without its id, %j',
    async (answer) => {
      arriveBy('package=single_email&opportunity=abc123');
      mockCreateOrder.mockResolvedValue(answer);
      render(<OrderClient />);
      const submit = await screen.findByRole('button', { name: 'Continue to payment · $9.90' });
      mockGetMyOrders.mockResolvedValue([order()]);
      fireEvent.click(submit);
      expect(await screen.findByRole('heading', { name: 'Pay $9.90' })).toBeInTheDocument();
      expect(alerts()).toEqual([]);
      expect(mockCreateOrder).toHaveBeenCalledTimes(1);
      expect(mockGetMyOrders).toHaveBeenCalledTimes(2);
    },
  );

  it('keeps no order for an accepted order answered with an empty id', async () => {
    arriveBy('package=single_email&opportunity=abc123');
    mockCreateOrder.mockResolvedValue({ id: '' });
    render(<OrderClient />);
    const submit = await screen.findByRole('button', { name: 'Continue to payment · $9.90' });
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    fireEvent.click(submit);
    await waitFor(() => expect(alerts()).toHaveLength(1));
    expect(kept()).toBeNull();
  });

  it('keeps nothing when the order is accepted after the page is gone', async () => {
    arriveBy('package=single_email&opportunity=abc123');
    let answer: (row: unknown) => void = () => {};
    mockCreateOrder.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Continue to payment · $9.90' }));
    await waitFor(() => expect(mockCreateOrder).toHaveBeenCalledTimes(1));
    cleanup();
    await act(async () => { answer(order()); });
    expect(window.sessionStorage.getItem(USED_LINK)).toBeNull();
    expect(mockGetMyOrders).toHaveBeenCalledTimes(1);
  });

  it('keeps nothing when the read answers after the page is gone', async () => {
    arriveBy('package=full_package');
    let answer: (rows: unknown[]) => void = () => {};
    mockGetMyOrders.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    render(<OrderClient />);
    await waitFor(() => expect(mockGetMyOrders).toHaveBeenCalledTimes(1));
    cleanup();
    await act(async () => { answer([order()]); });
    expect(window.sessionStorage.getItem(USED_LINK)).toBeNull();
  });

  it('forgets the link for good: the same account signing in again sees its order, not the form', async () => {
    arriveBy('package=full_package&opportunity=abc123');
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Continue to payment · $49.00' }));
    mockGetMyOrders.mockResolvedValue([order({ package: 'full_package', amount_cents: 4900 })]);
    await screen.findByRole('heading', { name: 'Pay $49.00' });

    // The session is lost and the same account signs in: the flow starts over
    // from what the router holds.
    act(() => authCallback?.(GUEST));
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'Pay $49.00' })).toBeNull());
    mockGetMyOrders.mockResolvedValue([
      order({ package: 'full_package', amount_cents: 4900, status: 'paid', paid_at: '2026-12-26T12:00:00+00:00' }),
    ]);
    act(() => authCallback?.(SIGNED_IN));
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
  });

  it.each(['7', '\u0663', '\u2460'])('takes a note that is only a number, %j', async (digits) => {
    render(<OrderClient />);
    fireEvent.change(await screen.findByLabelText('Which professor or lab?'), { target: { value: digits } });
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    await waitFor(() => expect(mockCreateOrder).toHaveBeenCalledWith('single_email', digits));
  });

  it('stays on the form when the order just opened is not in the list that comes back', async () => {
    const earlier = order({ id: OTHER_ID, ...PAID });
    mockGetMyOrders.mockResolvedValue([earlier]);
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Order another' }));
    fireEvent.change(await screen.findByLabelText('Which professor or lab?'), { target: { value: 'the Okafor lab' } });
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    await waitFor(() => expect(mockGetMyOrders).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Continue to payment · $9.90' })).toBeEnabled());
    // The payment on record is for the earlier order: nothing says this one is paid.
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
  });

  it('goes back to what the account holds, not to the form, when the server says an order is already open', async () => {
    arriveBy('package=full_package&opportunity=abc123');
    const earlier = order({ id: OTHER_ID, status: 'paid', paid_at: '2026-11-02T12:00:00+00:00' });
    mockGetMyOrders.mockResolvedValueOnce([earlier]);
    mockCreateOrder.mockRejectedValue(new ApiError(409, 'OPEN_ORDER_EXISTS', 'x', false));
    render(<OrderClient />);
    const submit = await screen.findByRole('button', { name: 'Continue to payment · $49.00' });
    // Opened in another tab, and confirmed there before this page reads again.
    mockGetMyOrders.mockResolvedValue([order(PAID), earlier]);
    fireEvent.click(submit);
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
    expect(alerts()).toEqual(['You already have an open order.']);
  });

  it('stays on the form when that refusal cannot be read back', async () => {
    arriveBy('package=full_package&opportunity=abc123');
    mockGetMyOrders.mockResolvedValueOnce([order(PAID)]);
    mockCreateOrder.mockRejectedValue(new ApiError(409, 'OPEN_ORDER_EXISTS', 'x', false));
    render(<OrderClient />);
    const submit = await screen.findByRole('button', { name: 'Continue to payment · $49.00' });
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    fireEvent.click(submit);
    await waitFor(() => expect(alerts()).toHaveLength(2));
    // The payment on record is for an earlier order: it is not what this press was about.
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
    expect(screen.getByText('Choose a package')).toBeInTheDocument();
  });

  it('lets the form go once that refusal is read back, when it takes a "Try again" to read it', async () => {
    arriveBy('package=full_package&opportunity=abc123');
    const earlier = order({ id: OTHER_ID, status: 'paid', paid_at: '2026-11-02T12:00:00+00:00' });
    mockGetMyOrders.mockResolvedValueOnce([earlier]);
    mockCreateOrder.mockRejectedValue(new ApiError(409, 'OPEN_ORDER_EXISTS', 'x', false));
    render(<OrderClient />);
    const submit = await screen.findByRole('button', { name: 'Continue to payment · $49.00' });
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    fireEvent.click(submit);
    await waitFor(() => expect(alerts()).toHaveLength(2));
    // Opened in another tab, and confirmed there by the time of the retry.
    mockGetMyOrders.mockResolvedValue([order(PAID), earlier]);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
  });

  it('lets the form go after "Order another" too, when the server says an order is already open', async () => {
    const earlier = order({ id: OTHER_ID, status: 'paid', paid_at: '2026-11-02T12:00:00+00:00' });
    mockGetMyOrders.mockResolvedValueOnce([earlier]);
    mockCreateOrder.mockRejectedValue(new ApiError(409, 'OPEN_ORDER_EXISTS', 'x', false));
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Order another' }));
    fireEvent.change(noteField(), { target: { value: 'the Okafor lab' } });
    mockGetMyOrders.mockResolvedValue([order(PAID), earlier]);
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    await waitFor(() => expect(alerts()).toEqual(['You already have an open order.']));
    expect(screen.getByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
  });

  it('uses a refusal once: the next form is held to the usual rule', async () => {
    const earlier = order({ id: OTHER_ID, status: 'paid', paid_at: '2026-11-02T12:00:00+00:00' });
    mockGetMyOrders.mockResolvedValue([earlier]);
    mockCreateOrder.mockRejectedValueOnce(new ApiError(409, 'OPEN_ORDER_EXISTS', 'x', false));
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Order another' }));
    fireEvent.change(noteField(), { target: { value: 'the Okafor lab' } });
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    await waitFor(() => expect(alerts()).toEqual(['You already have an open order.']));
    await screen.findByRole('heading', { name: 'Payment confirmed' });

    // Asked for again, and accepted; the list that comes back does not have the order yet.
    fireEvent.click(screen.getByRole('button', { name: 'Order another' }));
    fireEvent.change(noteField(), { target: { value: 'the Okafor lab' } });
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    await waitFor(() => expect(mockGetMyOrders).toHaveBeenCalledTimes(3));
    await act(async () => {});
    expect(screen.getByText('Choose a package')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
  });

  it.each([
    ['the page is waiting for a read', true],
    ['the payment channel is closed', false],
  ])('opens no order for a form submitted without its button while %s', async (_why, channelOpen) => {
    release.conciergePayQr = channelOpen;
    render(<OrderClient />);
    await screen.findByText('Choose a package');
    fireEvent.change(noteField(), { target: { value: 'the Okafor lab' } });
    if (channelOpen) {
      mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
      fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
      await waitFor(() => expect(alerts()).toHaveLength(1));
    }
    const before = mockCreateOrder.mock.calls.length;
    // Enter in a field submits a form whose button is disabled or absent in some browsers.
    // Left to the browser, the submit loads the page again and drops the note.
    expect(fireEvent.submit(noteField().closest('form') as HTMLFormElement)).toBe(false);
    await act(async () => {});
    expect(mockCreateOrder).toHaveBeenCalledTimes(before);
  });

  it.each([
    ['arrived by a link', 'package=full_package&opportunity=abc123', 'Continue to payment · $49.00'],
    ['pressed "Order another"', '', 'Continue to payment · $9.90'],
  ])('does not say "Payment confirmed" when the order just opened cannot be read back (%s)', async (_how, query, label) => {
    arriveBy(query);
    mockGetMyOrders.mockResolvedValueOnce([order({ id: OTHER_ID, ...PAID })]);
    render(<OrderClient />);
    if (!query) fireEvent.click(await screen.findByRole('button', { name: 'Order another' }));
    fireEvent.change(await screen.findByLabelText('Which professor or lab?'), { target: { value: 'the Okafor lab' } });
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    fireEvent.click(screen.getByRole('button', { name: label }));
    await waitFor(() => expect(alerts()).toEqual(['This page could not be refreshed and may be out of date.Try again']));
    expect(mockCreateOrder).toHaveBeenCalledTimes(1);
    // The payment on record is for the earlier order. This one is not paid.
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
    expect(screen.getByRole('button', { name: label })).toBeDisabled();

    mockGetMyOrders.mockResolvedValue([order(), order({ id: OTHER_ID, ...PAID })]);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('heading', { name: 'Pay $9.90' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
  });
});

describe('order page: an open order', () => {
  it('shows both codes, the amount and the order number to quote for a pending order', async () => {
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: 'Pay $9.90' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'Payment code for WeChat Pay' })).toHaveAttribute('src', '/pay/wechat.png');
    expect(screen.getByRole('img', { name: 'Payment code for Alipay' })).toHaveAttribute('src', '/pay/alipay.png');
    expect(screen.getByText('Order number: 11111111')).toBeInTheDocument();
    expect(screen.getByText(/Put the order number in the payment note/)).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
  });

  it('claims payment for that order, then waits for confirmation and says where to write', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    render(<OrderClient />);
    mockGetMyOrders.mockResolvedValueOnce([order({ status: 'awaiting_confirm' })]);
    fireEvent.click(await screen.findByRole('button', { name: 'I have paid' }));
    const heading = await screen.findByRole('heading', { name: 'We are confirming your payment' });
    await waitFor(() => expect(heading).toHaveFocus());
    expect(mockClaimOrderPaid).toHaveBeenCalledWith(ID);
    expect(screen.getByText(/this page says so and the 3 business days for delivery begin/)).toBeInTheDocument();
    expect(screen.getByText(/Pressed "I have paid" by mistake/).textContent)
      .toBe('Pressed "I have paid" by mistake, or need to change the order? Write to us: see the Terms of Service.');
    expect(screen.getByRole('link', { name: 'Terms of Service' })).toHaveAttribute('href', '/terms');
    expect(screen.queryByRole('button', { name: 'Cancel order' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'I have paid' })).toBeNull();
  });

  it('cancels a pending order and returns to choosing', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    render(<OrderClient />);
    mockGetMyOrders.mockResolvedValueOnce([order({ status: 'cancelled' })]);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    const heading = await screen.findByRole('heading', { name: 'Choose a package' });
    await waitFor(() => expect(heading).toHaveFocus());
    expect(mockCancelOrder).toHaveBeenCalledWith(ID);
    expect(screen.getByText('Cancelled')).toBeInTheDocument();
  });

  it('says the order changed and shows its new state when the server refuses a stale action', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    mockCancelOrder.mockRejectedValue(new ApiError(409, 'HTTP_409', 'Order is paid, not pending', false));
    render(<OrderClient />);
    mockGetMyOrders.mockResolvedValueOnce([order({ status: 'paid', paid_at: '2026-12-25T12:00:00+00:00' })]);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(alerts()).toEqual(['This order changed while the page was open.']);

    // The message is about that action: it does not follow the student on.
    fireEvent.click(screen.getByRole('button', { name: 'Order another' }));
    expect(screen.getByText('Choose a package')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('shows the confirmed payment after a refusal even to a student who arrived to order', async () => {
    search = 'package=full_package';
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    mockCancelOrder.mockRejectedValue(new ApiError(409, 'HTTP_409', 'Order is paid, not pending', false));
    render(<OrderClient />);
    mockGetMyOrders.mockResolvedValueOnce([order({ status: 'paid', paid_at: '2026-12-25T12:00:00+00:00' })]);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
  });

  it('keeps the form, and reads nothing again, when the refusal is about the account’s address', async () => {
    search = 'package=full_package';
    mockGetMyOrders.mockResolvedValue([order({ status: 'paid', paid_at: '2026-11-02T12:00:00+00:00' })]);
    mockCreateOrder.mockRejectedValue(new ApiError(409, 'EMAIL_NOT_CONFIRMED', 'x', false));
    render(<OrderClient />);
    fireEvent.change(await screen.findByLabelText('Which professor or lab?'), { target: { value: 'a lab' } });
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $49.00' }));
    expect(await screen.findByRole('alert')).toHaveTextContent("Confirm your account's email address before ordering.");
    expect(screen.getByText('Choose a package')).toBeInTheDocument();
    expect(mockGetMyOrders).toHaveBeenCalledTimes(1);
  });

  it('tells a student whose session ended during an action to sign in again', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    render(<OrderClient />);
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    await waitFor(() => expect(alerts()).toEqual([
      'Your sign-in has expired. Sign in again to continue.Sign inTry again',
    ]));
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(mockOpenModal).toHaveBeenCalledTimes(1);
    // The browser still holds a session: without this the panel says "signed in".
    expect(mockOpenModal).toHaveBeenCalledWith({ phase: 'signin' });
  });

  it('says so, and lets nothing be pressed, when an accepted action cannot be read back', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    render(<OrderClient />);
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));

    await waitFor(() => expect(alerts()).toEqual(['This page could not be refreshed and may be out of date.Try again']));
    expect(mockCancelOrder).toHaveBeenCalledTimes(1);
    // The order on screen is cancelled on the server: no button acts on it.
    expect(screen.getByRole('button', { name: 'I have paid' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Cancel order' })).toBeDisabled();

    mockGetMyOrders.mockResolvedValueOnce([order({ status: 'cancelled' })]);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    const heading = await screen.findByRole('heading', { name: 'Choose a package' });
    expect(screen.queryByRole('alert')).toBeNull();
    // The banner the button sat in is gone: focus goes to the card that came.
    await waitFor(() => expect(heading).toHaveFocus());
  });

  it('locks the form too when the order it opened cannot be read back', async () => {
    render(<OrderClient />);
    await screen.findByText('Choose a package');
    fireEvent.change(noteField(), { target: { value: 'the Okafor lab' } });
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    await waitFor(() => expect(alerts()).toEqual(['This page could not be refreshed and may be out of date.Try again']));
    // An order is open on the server: a second press would be refused.
    expect(screen.getByRole('button', { name: 'Continue to payment · $9.90' })).toBeDisabled();
  });

  it('locks the second unpaid order’s cancel button as well', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order(), order({ id: OTHER_ID })]);
    render(<OrderClient />);
    const [first] = await screen.findAllByRole('button', { name: 'Cancel order' });
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    fireEvent.click(first);
    await waitFor(() => expect(alerts()).toEqual(['This page could not be refreshed and may be out of date.Try again']));
    const cancels = screen.getAllByRole('button', { name: 'Cancel order' });
    expect(cancels).toHaveLength(2);
    for (const button of cancels) expect(button).toBeDisabled();
  });

  it('offers sign-in beside the message when the server refuses an action for the session', async () => {
    mockGetMyOrders.mockResolvedValue([order()]);
    mockCancelOrder.mockRejectedValue(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    await waitFor(() => expect(alerts()).toEqual(['Your sign-in has expired. Sign in again to continue.Sign in']));
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(mockOpenModal).toHaveBeenCalledTimes(1);
    expect(mockOpenModal).toHaveBeenCalledWith({ phase: 'signin' });
  });

  it('drops the sign-in message once the account has a new session, and keeps the order', async () => {
    mockGetMyOrders.mockResolvedValue([order()]);
    mockCancelOrder.mockRejectedValueOnce(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    await waitFor(() => expect(alerts()).toEqual(['Your sign-in has expired. Sign in again to continue.Sign in']));
    // The same account signs in again, in this tab or another.
    act(() => authCallback?.(signedInAgain('token-2')));
    await waitFor(() => expect(alerts()).toEqual([]));
    // The button that was refused is still there to press.
    fireEvent.click(screen.getByRole('button', { name: 'Cancel order' }));
    await waitFor(() => expect(mockCancelOrder).toHaveBeenCalledTimes(2));
    // Nothing had to be read again for that.
    expect(mockGetMyOrders).toHaveBeenCalledTimes(2);
  });

  it('keeps the sign-in message when the tab comes back with the session it already had', async () => {
    mockGetMyOrders.mockResolvedValue([order()]);
    mockCancelOrder.mockRejectedValueOnce(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    await waitFor(() => expect(alerts()).toEqual(['Your sign-in has expired. Sign in again to continue.Sign in']));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveFocus());
    // What the auth library sends each time the tab is looked at again.
    act(() => authCallback?.({ ...SIGNED_IN }));
    act(() => authCallback?.({ ...SIGNED_IN }));
    expect(alerts()).toEqual(['Your sign-in has expired. Sign in again to continue.Sign in']);
    expect(screen.getByRole('alert')).toHaveFocus();
    expect(mockGetMyOrders).toHaveBeenCalledTimes(1);
  });

  it('knows the session by the live event when the snapshot taken at load arrives after it', async () => {
    let deliver: (state: Auth) => void = () => {};
    mockGetAuthState.mockReturnValue(new Promise<Auth>((resolve) => { deliver = resolve; }));
    mockGetMyOrders.mockResolvedValue([order()]);
    mockCancelOrder.mockRejectedValueOnce(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    render(<OrderClient />);
    act(() => authCallback?.(signedInAgain('token-2')));
    await act(async () => { deliver(SIGNED_IN); });
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    await waitFor(() => expect(alerts()).toHaveLength(1));
    // The session is still the live one, not the older snapshot's.
    act(() => authCallback?.(signedInAgain('token-2')));
    expect(alerts()).toEqual(['Your sign-in has expired. Sign in again to continue.Sign in']);
  });

  it('keeps a message that is not about the session when the session changes', async () => {
    mockGetMyOrders.mockResolvedValue([order()]);
    mockCancelOrder.mockRejectedValueOnce(new ApiError(500, 'HTTP_500', 'x', true));
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    await waitFor(() => expect(alerts()).toHaveLength(1));
    const shown = alerts();
    act(() => authCallback?.(signedInAgain('token-2')));
    expect(alerts()).toEqual(shown);
  });

  it('reads again by itself when the session that a reread was refused is replaced', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    render(<OrderClient />);
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    await waitFor(() => expect(alerts()).toEqual([
      'Your sign-in has expired. Sign in again to continue.Sign inTry again',
    ]));
    // The same session again: nothing to read with.
    act(() => authCallback?.({ ...SIGNED_IN }));
    expect(mockGetMyOrders).toHaveBeenCalledTimes(2);

    mockGetMyOrders.mockResolvedValue([order({ status: 'cancelled' })]);
    act(() => authCallback?.(signedInAgain('token-2')));
    expect(await screen.findByRole('heading', { name: 'Choose a package' })).toBeInTheDocument();
    expect(alerts()).toEqual([]);
    expect(mockGetMyOrders).toHaveBeenCalledTimes(3);
  });

  it('shows the newest read when an older one answers after it', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    render(<OrderClient />);
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    const retry = await screen.findByRole('button', { name: 'Try again' });

    let older: (rows: unknown[]) => void = () => {};
    mockGetMyOrders.mockReturnValueOnce(new Promise((resolve) => { older = resolve; }));
    mockGetMyOrders.mockResolvedValueOnce([order({ status: 'cancelled' })]);
    fireEvent.click(retry);
    fireEvent.click(retry);
    expect(await screen.findByRole('heading', { name: 'Choose a package' })).toBeInTheDocument();
    // Held back on the way: the order as it was before it was cancelled.
    await act(async () => { older([order()]); });
    expect(screen.getByRole('heading', { name: 'Choose a package' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Pay $9.90' })).toBeNull();
  });

  it('does not claim the list is current when a refusal cannot be read back either', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    mockCancelOrder.mockRejectedValue(new ApiError(409, 'HTTP_409', 'x', false));
    render(<OrderClient />);
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    await waitFor(() => expect(alerts()).toEqual([
      'This page could not be refreshed and may be out of date.Try again',
      'This order changed while the page was open.',
    ]));
  });

  it('shows no codes and no claim button for a pending order while the channel is closed', async () => {
    release.conciergePayQr = false;
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: 'Pay $9.90' })).toBeInTheDocument();
    expect(screen.queryByRole('img')).toBeNull();
    expect(screen.queryByRole('button', { name: 'I have paid' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Cancel order' })).toBeInTheDocument();
  });

  it('does not send a second request while one is in flight', async () => {
    mockGetMyOrders.mockResolvedValue([order()]);
    let release_: (value: unknown) => void = () => {};
    mockClaimOrderPaid.mockReturnValue(new Promise((resolve) => { release_ = resolve; }));
    render(<OrderClient />);
    const button = await screen.findByRole('button', { name: 'I have paid' });
    fireEvent.click(button);
    fireEvent.click(button);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel order' }));
    await act(async () => { release_({ id: ID, status: 'awaiting_confirm' }); });
    expect(mockClaimOrderPaid).toHaveBeenCalledTimes(1);
    expect(mockCancelOrder).not.toHaveBeenCalled();
  });

  // Two requests at once can leave two unpaid orders (the server says so).
  it('asks for one payment and lets the second unpaid order be cancelled', async () => {
    mockGetMyOrders.mockResolvedValue([order({ id: OTHER_ID }), order()]);
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: 'Pay $9.90' })).toBeInTheDocument();
    expect(screen.getByText('Order number: 99999999')).toBeInTheDocument();

    const second = screen.getByText(/Order number: 11111111/).closest('li') as HTMLElement;
    expect(within(second).getByText('Not paid')).toBeInTheDocument();
    fireEvent.click(within(second).getByRole('button', { name: 'Cancel order' }));
    await waitFor(() => expect(mockCancelOrder).toHaveBeenCalledWith(ID));
    expect(mockCancelOrder).toHaveBeenCalledTimes(1);
  });

  it('asks for the unpaid order, not for nothing, when a newer one is already paid', async () => {
    mockGetMyOrders.mockResolvedValue([
      order({ id: OTHER_ID, status: 'paid', paid_at: '2026-12-25T12:00:00+00:00' }), order(),
    ]);
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: 'Pay $9.90' })).toBeInTheDocument();
    expect(screen.getByText('Order number: 11111111')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
    expect(screen.queryByText('Choose a package')).toBeNull();
  });

  it('shows what the server holds after an action, even to a student who arrived to order', async () => {
    search = 'package=full_package';
    const newerPaid = order({ id: OTHER_ID, status: 'paid', paid_at: '2026-12-25T12:00:00+00:00' });
    mockGetMyOrders.mockResolvedValueOnce([newerPaid, order()]);
    render(<OrderClient />);
    mockGetMyOrders.mockResolvedValueOnce([newerPaid, order({ status: 'cancelled' })]);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
  });

  it('puts the order being confirmed ahead of a newer unpaid one', async () => {
    mockGetMyOrders.mockResolvedValue([order({ id: OTHER_ID }), order({ status: 'awaiting_confirm' })]);
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: 'We are confirming your payment' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Pay $9.90' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'I have paid' })).toBeNull();
    const unpaid = screen.getByText(/Order number: 99999999/).closest('li') as HTMLElement;
    expect(within(unpaid).getByRole('button', { name: 'Cancel order' })).toBeInTheDocument();
  });
});

describe('order page: after payment and on failure', () => {
  it('shows a confirmed payment with its date, lists it, and lets the student order another', async () => {
    mockGetMyOrders.mockResolvedValue([order({ status: 'paid', paid_at: '2026-12-25T12:00:00+00:00' })]);
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.getByText(
      'Confirmed on Dec 25, 2026. We email the materials to the address on your account within 3 business days of that date.',
    )).toBeInTheDocument();
    expect(screen.getByText('Paid')).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Order another' }));
    const heading = screen.getByRole('heading', { name: 'Choose a package' });
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
    // The card the button sat in is gone: focus goes to the form that came.
    await waitFor(() => expect(heading).toHaveFocus());
  });

  it('shows the confirmed payment on reload to a student whose link found an order already open', async () => {
    // From the pricing page, with an order still being confirmed.
    arriveBy('package=single_email');
    mockGetMyOrders.mockResolvedValue([order({ status: 'awaiting_confirm' })]);
    render(<OrderClient />);
    await screen.findByRole('heading', { name: 'We are confirming your payment' });

    // The link had nothing to start. The operator confirms; the student reloads.
    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
  });

  it('opens the form again on reload for a student whose last order was finished before the link', async () => {
    arriveBy('package=full_package');
    mockGetMyOrders.mockResolvedValue([order({ status: 'paid', paid_at: '2026-11-02T12:00:00+00:00' })]);
    render(<OrderClient />);
    await screen.findByRole('radio', { name: /Five labs/ });
    reload();
    expect(await screen.findByRole('radio', { name: /Five labs/ })).toBeChecked();
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
  });

  it('does not say payment is confirmed about an earlier order once a newer one is cancelled', async () => {
    mockGetMyOrders.mockResolvedValue([
      order({ id: OTHER_ID, status: 'cancelled', created_at: '2026-12-25T12:00:00+00:00' }),
      order({ status: 'paid', created_at: '2026-11-01T12:00:00+00:00', paid_at: '2026-11-02T12:00:00+00:00' }),
    ]);
    render(<OrderClient />);
    expect(await screen.findByText('Choose a package')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
    expect(screen.getByText('Paid')).toBeInTheDocument();
    expect(screen.getByText('Cancelled')).toBeInTheDocument();
  });

  it('goes straight to the package a returning student chose on the pricing page', async () => {
    search = 'package=full_package';
    mockGetMyOrders.mockResolvedValue([order({ status: 'paid', paid_at: '2026-11-02T12:00:00+00:00' })]);
    render(<OrderClient />);
    expect(await screen.findByRole('radio', { name: /Five labs/ })).toBeChecked();
    expect(screen.queryByRole('heading', { name: 'Payment confirmed' })).toBeNull();
  });

  it('says so when the orders cannot be read, and reads them again on request', async () => {
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    render(<OrderClient />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Your orders could not be loaded.');
    expect(screen.queryByText('Choose a package')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Sign in' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(screen.getByText('Choose a package')).toBeInTheDocument());
  });

  it('offers to sign in again when the server no longer accepts the session', async () => {
    mockGetMyOrders.mockRejectedValue(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    render(<OrderClient />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Your sign-in has expired. Sign in again to continue.');
    fireEvent.click(screen.getByRole('button', { name: 'Sign in' }));
    expect(mockOpenModal).toHaveBeenCalledTimes(1);
    expect(mockOpenModal).toHaveBeenCalledWith({ phase: 'signin' });
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
  });

  it('reads the orders by itself once the account has a session the server accepts', async () => {
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    render(<OrderClient />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Your sign-in has expired. Sign in again to continue.');
    // The tab is looked at again with the same session: still refused, not asked again.
    act(() => authCallback?.({ ...SIGNED_IN }));
    expect(mockGetMyOrders).toHaveBeenCalledTimes(1);

    mockGetMyOrders.mockResolvedValue([order()]);
    act(() => authCallback?.(signedInAgain('token-2')));
    expect(await screen.findByRole('heading', { name: 'Pay $9.90' })).toBeInTheDocument();
    expect(alerts()).toEqual([]);
    expect(mockGetMyOrders).toHaveBeenCalledTimes(2);
  });

  it('reads nothing again for a new session when the read failed for another reason', async () => {
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    render(<OrderClient />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Your orders could not be loaded.');
    act(() => authCallback?.(signedInAgain('token-2')));
    expect(mockGetMyOrders).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('alert')).toHaveTextContent('Your orders could not be loaded.');
  });

  it('reads again when the refusal arrives after the session that replaces the refused one', async () => {
    let refuse: (reason: unknown) => void = () => {};
    mockGetMyOrders.mockReturnValueOnce(new Promise((_resolve, reject) => { refuse = reject; }));
    render(<OrderClient />);
    await waitFor(() => expect(mockGetMyOrders).toHaveBeenCalledTimes(1));
    // The account signs in again while the read made with the old session is still out.
    act(() => authCallback?.(signedInAgain('token-2')));
    mockGetMyOrders.mockResolvedValue([order()]);
    await act(async () => { refuse(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false)); });
    expect(await screen.findByRole('heading', { name: 'Pay $9.90' })).toBeInTheDocument();
    expect(alerts()).toEqual([]);
    expect(mockGetMyOrders).toHaveBeenCalledTimes(2);
  });

  it('reads once for a session, not again each time that session is refused', async () => {
    mockGetMyOrders.mockRejectedValue(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    render(<OrderClient />);
    await screen.findByRole('alert');
    act(() => authCallback?.(signedInAgain('token-2')));
    await waitFor(() => expect(mockGetMyOrders).toHaveBeenCalledTimes(2));
    await act(async () => {});
    expect(mockGetMyOrders).toHaveBeenCalledTimes(2);
    expect(screen.getByRole('alert')).toHaveTextContent('Your sign-in has expired. Sign in again to continue.');
  });

  it('leaves focus where the student put it when a new session is what reads the orders', async () => {
    mockGetMyOrders.mockRejectedValue(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    render(<OrderClient />);
    // A retry that is refused too; then the student moves on, out of the card.
    fireEvent.click(await screen.findByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(mockGetMyOrders).toHaveBeenCalledTimes(2));
    const elsewhere = screen.getByRole('link', { name: 'See what each package includes' });
    elsewhere.focus();
    mockGetMyOrders.mockResolvedValue([order()]);
    act(() => authCallback?.(signedInAgain('token-2')));
    await screen.findByRole('heading', { name: 'Pay $9.90' });
    await act(async () => {});
    expect(elsewhere).toHaveFocus();
  });

  it('takes focus to the card that comes when the one it was in goes with the new session', async () => {
    mockGetMyOrders.mockRejectedValue(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    render(<OrderClient />);
    // Back from the sign-in panel, focus is on the button that opened it.
    (await screen.findByRole('button', { name: 'Sign in' })).focus();
    mockGetMyOrders.mockResolvedValue([order()]);
    act(() => authCallback?.(signedInAgain('token-2')));
    const heading = await screen.findByRole('heading', { name: 'Pay $9.90' });
    await waitFor(() => expect(heading).toHaveFocus());
  });

  it('takes focus to the card when the notice it was in goes with the new session', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    render(<OrderClient />);
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    await waitFor(() => expect(alerts()).toHaveLength(1));
    // Back from the sign-in panel, focus is on the notice's button.
    screen.getByRole('button', { name: 'Sign in' }).focus();
    mockGetMyOrders.mockResolvedValue([order({ status: 'cancelled' })]);
    act(() => authCallback?.(signedInAgain('token-2')));
    const heading = await screen.findByRole('heading', { name: 'Choose a package' });
    await waitFor(() => expect(heading).toHaveFocus());
  });

  it('takes focus to the card when the sign-in message that held it goes', async () => {
    mockGetMyOrders.mockResolvedValue([order()]);
    mockCancelOrder.mockRejectedValueOnce(new ApiError(401, 'SIGN_IN_REQUIRED', 'x', false));
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    await waitFor(() => expect(screen.getByRole('alert')).toHaveFocus());
    act(() => authCallback?.(signedInAgain('token-2')));
    await waitFor(() => expect(alerts()).toEqual([]));
    expect(screen.getByRole('heading', { name: 'Pay $9.90' })).toHaveFocus();
  });

  it('uses up the link, and moves focus, when a retry is what finds the open order', async () => {
    arriveBy('package=single_email');
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    render(<OrderClient />);
    await screen.findByRole('alert');
    mockGetMyOrders.mockResolvedValue([order({ status: 'awaiting_confirm' })]);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    const heading = await screen.findByRole('heading', { name: 'We are confirming your payment' });
    // The card the button sat in is gone: focus goes to the card that came.
    await waitFor(() => expect(heading).toHaveFocus());

    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
  });

  it.each([
    ['pending', 'Pay $9.90'], ['awaiting_confirm', 'We are confirming your payment'],
  ])('uses up the link when it finds an order that is %s', async (status, title) => {
    arriveBy('package=full_package');
    mockGetMyOrders.mockResolvedValue([order({ status })]);
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: title })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();

    mockGetMyOrders.mockResolvedValue([order(PAID)]);
    reload();
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
  });

  it('reads once more when the identity was still settling at the first read', async () => {
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(409, 'WRITING_OWNER_CHANGED', 'x', false));
    render(<OrderClient />);
    expect(await screen.findByText('Choose a package')).toBeInTheDocument();
    expect(mockGetMyOrders).toHaveBeenCalledTimes(2);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('gives up after the one extra read', async () => {
    mockGetMyOrders.mockRejectedValue(new ApiError(409, 'WRITING_OWNER_CHANGED', 'x', false));
    render(<OrderClient />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Your orders could not be loaded.');
    expect(mockGetMyOrders).toHaveBeenCalledTimes(2);
  });

  it('prints a status or a package it does not know as the server sent it, not as a copy key', async () => {
    mockGetMyOrders.mockResolvedValue([
      order({ status: 'disputed', package: 'ten_labs', amount_cents: 9000 }),
    ]);
    render(<OrderClient />);
    expect(await screen.findByText('disputed')).toBeInTheDocument();
    expect(screen.getByText('ten_labs · $90.00')).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('order.status');
  });
});

describe('order page in Chinese', () => {
  beforeEach(() => { language.locale = 'zh'; });

  it('says the same things before the button', async () => {
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: '选择套餐' })).toBeInTheDocument();
    for (const line of [
      '由真人读这个实验室',
      '把你的简历改到贴合它',
      '写好一封由你发出的联系邮件',
      '交付：确认收款后 3 个工作日内，发到你账号的邮箱。',
      '取消：付款前订单不产生任何费用。在你点「我已付款」之前可以自己取消；之后要取消请联系我们。',
      '退款：交付前，或收到材料后 7 天内联系我们，全额退款。',
      '我们不做的事：不以你的名义发邮件，也不保证教授回复。',
    ]) {
      expect(screen.getByText(line)).toBeInTheDocument();
    }
    expect(screen.getByText(/继续即表示你同意/).textContent).toBe('继续即表示你同意服务条款。');
    expect(screen.getByRole('button', { name: '去付款 · $9.90' })).toBeInTheDocument();
  });

  it('asks for the order number in the payment note and names each code', async () => {
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: '支付 $9.90' })).toBeInTheDocument();
    expect(screen.getByText('订单号：11111111')).toBeInTheDocument();
    expect(screen.getByText('扫任一二维码，支付上面的金额，并在付款备注里填写订单号，然后点「我已付款」。')).toBeInTheDocument();
    expect(screen.getByRole('img', { name: '微信支付收款码' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: '支付宝收款码' })).toBeInTheDocument();
  });

  it('dates a confirmed payment and says where to write while one is being confirmed', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order({ status: 'paid', paid_at: '2026-12-25T12:00:00+00:00' })]);
    const first = render(<OrderClient />);
    expect(await screen.findByText(
      '2026年12月25日 已确认收款。材料会在这之后 3 个工作日内发到你账号的邮箱。',
    )).toBeInTheDocument();
    first.unmount();

    mockGetMyOrders.mockResolvedValueOnce([order({ status: 'awaiting_confirm' })]);
    render(<OrderClient />);
    expect(await screen.findByText('确认收款后，这个页面会显示出来，3 个工作日的交付时间从那时算起。')).toBeInTheDocument();
    expect(screen.getByText(/误点了「我已付款」/).textContent)
      .toBe('误点了「我已付款」，或者想改订单？请联系我们，联系方式见服务条款。');
  });
});
