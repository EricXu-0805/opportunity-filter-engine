import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const mockOpenModal = vi.fn();
const mockGetAuthState = vi.fn();
const mockGetMyOrders = vi.fn();
const mockCreateOrder = vi.fn();
const mockClaimOrderPaid = vi.fn();
const mockCancelOrder = vi.fn();

type Auth = { user: { id: string } | null; isAnonymous: boolean; email: string | null };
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

vi.mock('@/i18n/client', async () => {
  const { translate } = await import('@/i18n/translate');
  return {
    useT: () => ({
      t: (key: string, vars?: Record<string, string | number>) => translate('en', key, vars),
      locale: 'en',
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
import OrderClient from './OrderClient';

const SIGNED_IN: Auth = { user: { id: 'uid-1' }, isAnonymous: false, email: 'student@example.edu' };
const GUEST: Auth = { user: { id: 'anon-1' }, isAnonymous: true, email: null };

function order(overrides: Record<string, unknown> = {}) {
  return {
    id: '11111111-2222-4333-8444-555555555555',
    package: 'single_email',
    amount_cents: 990,
    currency: 'usd',
    status: 'pending',
    channel: 'manual',
    note: 'the Okafor lab',
    created_at: '2026-12-25T00:00:00+00:00',
    paid_at: null,
    ...overrides,
  };
}

beforeEach(() => {
  search = '';
  release.conciergePayQr = true;
  authCallback = null;
  mockOpenModal.mockReset();
  mockGetAuthState.mockReset().mockResolvedValue(SIGNED_IN);
  mockGetMyOrders.mockReset().mockResolvedValue([]);
  mockCreateOrder.mockReset().mockResolvedValue(order());
  mockClaimOrderPaid.mockReset().mockResolvedValue({ id: order().id, status: 'awaiting_confirm' });
  mockCancelOrder.mockReset().mockResolvedValue({ id: order().id, status: 'cancelled' });
});

afterEach(cleanup);

describe('order page: who may order', () => {
  it('asks a guest to sign in and reads no orders', async () => {
    mockGetAuthState.mockResolvedValue(GUEST);
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Sign in' }));
    expect(mockOpenModal).toHaveBeenCalledTimes(1);
    expect(mockGetMyOrders).not.toHaveBeenCalled();
  });

  it('asks a visitor with no session to sign in', async () => {
    mockGetAuthState.mockResolvedValue({ user: null, isAnonymous: false, email: null });
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: 'Sign in to order' })).toBeInTheDocument();
    expect(mockGetMyOrders).not.toHaveBeenCalled();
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
    expect((screen.getByLabelText('Which professor or lab?') as HTMLTextAreaElement).value)
      .toMatch(/\/opportunities\/0088a9eb2812c2f4$/);
    expect(screen.getByRole('button', { name: 'Continue to payment · $49.00' })).toBeInTheDocument();
  });

  it('ignores a package or a lab id it does not know', async () => {
    search = 'package=free_lunch&opportunity=../../admin';
    render(<OrderClient />);
    expect(await screen.findByRole('radio', { name: /One lab/ })).toBeChecked();
    expect((screen.getByLabelText('Which professor or lab?') as HTMLTextAreaElement).value).toBe('');
  });

  it('shows delivery, cancelling, refunds and the Terms before the button', async () => {
    render(<OrderClient />);
    await screen.findByText('Choose a package');
    expect(screen.getByText(/within 3 business days after we confirm your payment/)).toBeInTheDocument();
    expect(screen.getByText(/cancel an order at any time before you pay/)).toBeInTheDocument();
    expect(screen.getByText(/within 7 days of paying and we refund the full amount/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Terms of Service' })).toHaveAttribute('href', '/terms');
  });

  it('opens no order until the student says which lab', async () => {
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('button', { name: 'Continue to payment · $9.90' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Tell us which professor or lab this is for.');
    expect(mockCreateOrder).not.toHaveBeenCalled();
  });

  it('sends the package id and the note, never an amount, then shows the order to pay', async () => {
    render(<OrderClient />);
    fireEvent.click(await screen.findByRole('radio', { name: /Five labs/ }));
    fireEvent.change(screen.getByLabelText('Which professor or lab?'), { target: { value: '  five labs  ' } });
    mockGetMyOrders.mockResolvedValueOnce([order({ package: 'full_package', amount_cents: 4900 })]);
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $49.00' }));

    expect(await screen.findByRole('heading', { name: 'Pay $49.00' })).toBeInTheDocument();
    expect(mockCreateOrder).toHaveBeenCalledTimes(1);
    expect(mockCreateOrder).toHaveBeenCalledWith('full_package', 'five labs');
  });

  it.each([
    ['OPEN_ORDER_EXISTS', 409, 'You already have an open order.'],
    ['EMAIL_NOT_CONFIRMED', 409, "Confirm your account's email address before ordering."],
    ['ORDER_LIMIT_REACHED', 429, 'Too many orders today. Please try again tomorrow.'],
    ['PAYMENT_NOT_OPEN', 503, 'Payment is not open yet.'],
    ['HTTP_502', 502, 'Something went wrong. Please try again.'],
  ])('words the server’s refusal %s', async (code, status, message) => {
    mockCreateOrder.mockRejectedValue(new ApiError(status, code, 'server text', false));
    render(<OrderClient />);
    fireEvent.change(await screen.findByLabelText('Which professor or lab?'), { target: { value: 'a lab' } });
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    expect(await screen.findByRole('alert')).toHaveTextContent(message);
    expect(screen.queryByText('server text')).toBeNull();
  });

  it('reads the orders again when the server says one is already open', async () => {
    mockCreateOrder.mockRejectedValue(new ApiError(409, 'OPEN_ORDER_EXISTS', 'x', false));
    render(<OrderClient />);
    fireEvent.change(await screen.findByLabelText('Which professor or lab?'), { target: { value: 'a lab' } });
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    fireEvent.click(screen.getByRole('button', { name: 'Continue to payment · $9.90' }));
    expect(await screen.findByRole('heading', { name: 'Pay $9.90' })).toBeInTheDocument();
  });

  it('offers no way to open an order while the payment channel is closed', async () => {
    release.conciergePayQr = false;
    render(<OrderClient />);
    await screen.findByText('Choose a package');
    expect(screen.getByText('Payment is not open yet.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Continue to payment/ })).toBeNull();
  });
});

describe('order page: an open order', () => {
  it('shows both codes, the amount and the order id for a pending order', async () => {
    mockGetMyOrders.mockResolvedValue([order()]);
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: 'Pay $9.90' })).toBeInTheDocument();
    expect(screen.getByRole('img', { name: 'WeChat Pay' })).toHaveAttribute('src', '/pay/wechat.png');
    expect(screen.getByRole('img', { name: 'Alipay' })).toHaveAttribute('src', '/pay/alipay.png');
    expect(screen.getByText(`Order: ${order().id}`)).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
  });

  it('claims payment for that order and then waits for confirmation', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    render(<OrderClient />);
    mockGetMyOrders.mockResolvedValueOnce([order({ status: 'awaiting_confirm' })]);
    fireEvent.click(await screen.findByRole('button', { name: 'I have paid' }));
    expect(await screen.findByRole('heading', { name: 'We are confirming your payment' })).toBeInTheDocument();
    expect(mockClaimOrderPaid).toHaveBeenCalledWith(order().id);
    expect(screen.queryByRole('button', { name: 'Cancel order' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'I have paid' })).toBeNull();
  });

  it('cancels a pending order and returns to choosing', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    render(<OrderClient />);
    mockGetMyOrders.mockResolvedValueOnce([order({ status: 'cancelled' })]);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    expect(await screen.findByText('Choose a package')).toBeInTheDocument();
    expect(mockCancelOrder).toHaveBeenCalledWith(order().id);
    expect(screen.getByText('Cancelled')).toBeInTheDocument();
  });

  it('says the order changed and shows its new state when the server refuses a stale action', async () => {
    mockGetMyOrders.mockResolvedValueOnce([order()]);
    mockCancelOrder.mockRejectedValue(new ApiError(409, 'HTTP_409', 'Order is paid, not pending', false));
    render(<OrderClient />);
    mockGetMyOrders.mockResolvedValueOnce([order({ status: 'paid', paid_at: '2026-12-25T02:00:00+00:00' })]);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel order' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('This order changed.');
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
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
    await act(async () => { release_({ id: order().id, status: 'awaiting_confirm' }); });
    expect(mockClaimOrderPaid).toHaveBeenCalledTimes(1);
    expect(mockCancelOrder).not.toHaveBeenCalled();
  });
});

describe('order page: after payment and on failure', () => {
  it('shows a confirmed payment, lists it, and lets the student order another', async () => {
    mockGetMyOrders.mockResolvedValue([order({ status: 'paid', paid_at: '2026-12-25T02:00:00+00:00' })]);
    render(<OrderClient />);
    expect(await screen.findByRole('heading', { name: 'Payment confirmed' })).toBeInTheDocument();
    expect(screen.getByText(/within 3 business days of this confirmation/)).toBeInTheDocument();
    expect(screen.getByText('Paid')).toBeInTheDocument();
    expect(screen.queryByText('Choose a package')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Order another' }));
    expect(screen.getByText('Choose a package')).toBeInTheDocument();
  });

  it('says so when the orders cannot be read, and reads them again on request', async () => {
    mockGetMyOrders.mockRejectedValueOnce(new ApiError(502, 'HTTP_502', 'x', true));
    render(<OrderClient />);
    expect(await screen.findByRole('alert')).toHaveTextContent('Your orders could not be loaded.');
    expect(screen.queryByText('Choose a package')).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(screen.getByText('Choose a package')).toBeInTheDocument());
  });
});
