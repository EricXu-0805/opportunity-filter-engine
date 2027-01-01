import type { ResolvingMetadata } from 'next';
import { render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { STORAGE_KEYS } from '@/lib/storage-keys';

const cookie = vi.hoisted(() => ({ lang: undefined as string | undefined }));
vi.mock('next/headers', () => ({
  cookies: async () => ({
    get: (name: string) => (
      name === STORAGE_KEYS.LOCALE && cookie.lang ? { value: cookie.lang } : undefined
    ),
  }),
}));

const { notFound } = vi.hoisted(() => ({
  notFound: vi.fn(() => { throw new Error('NEXT_NOT_FOUND'); }),
}));
vi.mock('next/navigation', () => ({ notFound }));

// The shipped value is off, and closed the page renders nothing. On for the
// suites that are about what the page says.
const release = vi.hoisted(() => ({ payments: true }));
vi.mock('@/lib/release-scope', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/release-scope')>();
  return {
    ...actual,
    RELEASE_SCOPE: { ...actual.RELEASE_SCOPE, get payments() { return release.payments; } },
  };
});

import PricingPage, { generateMetadata } from './page';

const inherited = Promise.resolve({ openGraph: null, twitter: null }) as unknown as ResolvingMetadata;

beforeEach(() => {
  cookie.lang = undefined;
  release.payments = true;
  notFound.mockClear();
});

describe('pricing page while payments is closed', () => {
  beforeEach(() => { release.payments = false; });

  it('renders nothing of itself', async () => {
    await expect(PricingPage()).rejects.toThrow('NEXT_NOT_FOUND');
    expect(notFound).toHaveBeenCalledTimes(1);
  });

  it('names nothing in the head', async () => {
    expect(await generateMetadata({}, inherited)).toEqual({});
  });
});

describe('pricing page', () => {
  it('names itself to a crawler only when open', async () => {
    expect(await generateMetadata({}, inherited)).toMatchObject({
      title: 'Pricing',
      alternates: { canonical: '/pricing' },
    });
  });

  it('shows each package at its price, with the per-lab price and an order link', async () => {
    render(await PricingPage());

    const one = within(screen.getByTestId('package-single_email'));
    expect(one.getByRole('heading', { name: 'One lab' })).toBeInTheDocument();
    expect(one.getByText('$9.90')).toBeInTheDocument();
    expect(one.getByText('$9.90 per lab')).toBeInTheDocument();
    expect(one.getByRole('link', { name: 'Order' })).toHaveAttribute('href', '/order?package=single_email');

    const five = within(screen.getByTestId('package-full_package'));
    expect(five.getByRole('heading', { name: 'Five labs' })).toBeInTheDocument();
    expect(five.getByText('$49.00')).toBeInTheDocument();
    expect(five.getByText('$9.80 per lab')).toBeInTheDocument();
    expect(five.getByRole('link', { name: 'Order' })).toHaveAttribute('href', '/order?package=full_package');
  });

  // Terms section 7: the included service is shown before any purchase.
  it.each(['package-single_email', 'package-full_package'])(
    'lists the three things done for each lab on %s',
    async (card) => {
      render(await PricingPage());
      const lines = within(screen.getByTestId(card)).getAllByRole('listitem').map((li) => li.textContent);
      expect(lines).toEqual([
        'A person reads the lab',
        'Your résumé tailored to it',
        'An email drafted for you to send',
      ]);
    },
  );

  it('keeps matching free, says so first, and says who sends the email', async () => {
    render(await PricingPage());
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Matching is free.');
    expect(screen.getByText('$0')).toBeInTheDocument();
    expect(screen.getByText(/With an account, also some AI drafts each month that you edit yourself\./)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Find matches' })).toHaveAttribute('href', '/');
    expect(screen.getByText(/You send it from your own address\./)).toBeInTheDocument();
  });

  // Terms section 7: the fulfillment timeline, the cancellation terms and the
  // refund policy are shown before any purchase. The exact sentences: each is
  // a promise, and a reworded promise should be a deliberate change here.
  it('states delivery, cancelling, refunds, what is not promised and where to write', async () => {
    render(await PricingPage());
    const terms = within(screen.getByRole('region', { name: 'Before you buy' }));
    expect(terms.getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'Delivery: by email to the address on your account, within 3 business days after we confirm your payment.',
      'Cancelling: an order costs nothing until you pay. You can cancel it yourself until you tell us you have paid; after that, write to us.',
      'Refunds: write to us before delivery, or within 7 days after you receive the materials, and we refund the full amount.',
      'What we do not do: we do not send email as you, and we cannot promise that a professor replies.',
      'How to reach us: see the Terms of Service.',
    ]);
    expect(terms.getByRole('link', { name: 'Terms of Service' })).toHaveAttribute('href', '/terms');
  });

  it('reads in Chinese when the visitor chose Chinese, with the same prices and the same promises', async () => {
    cookie.lang = 'zh';
    render(await PricingPage());
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('匹配免费。');
    expect(screen.getByText(/邮件由你用自己的邮箱发出。/)).toBeInTheDocument();
    const five = within(screen.getByTestId('package-full_package'));
    expect(five.getByRole('heading', { name: '五个实验室' })).toBeInTheDocument();
    expect(five.getByText('$49.00')).toBeInTheDocument();
    expect(five.getByText('每个实验室 $9.80')).toBeInTheDocument();
    expect(five.getByRole('link', { name: '下单' })).toHaveAttribute('href', '/order?package=full_package');
    expect(five.getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      '由真人读这个实验室',
      '把你的简历改到贴合它',
      '写好一封由你发出的联系邮件',
    ]);
    const terms = within(screen.getByRole('region', { name: '付款前请看' }));
    expect(terms.getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      '交付：确认收款后 3 个工作日内，发到你账号的邮箱。',
      '取消：付款前订单不产生任何费用。在你点「我已付款」之前可以自己取消；之后要取消请联系我们。',
      '退款：交付前，或收到材料后 7 天内联系我们，全额退款。',
      '我们不做的事：不以你的名义发邮件，也不保证教授回复。',
      '联系方式见服务条款。',
    ]);
  });
});
