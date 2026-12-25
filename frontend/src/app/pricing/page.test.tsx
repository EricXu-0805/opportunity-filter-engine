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

import PricingPage from './page';

describe('pricing page', () => {
  beforeEach(() => { cookie.lang = undefined; });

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

  it('keeps matching free and says so first', async () => {
    render(await PricingPage());
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Matching is free.');
    expect(screen.getByText('$0')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Find matches' })).toHaveAttribute('href', '/');
  });

  // Terms section 7: the included service, the fulfillment timeline, the
  // cancellation terms and the refund policy are shown before any purchase.
  it('states delivery, cancelling, refunds and what is not promised', async () => {
    render(await PricingPage());
    const terms = within(screen.getByRole('region', { name: 'Before you buy' }));
    expect(terms.getByText(/within 3 business days after we confirm your payment/)).toBeInTheDocument();
    expect(terms.getByText(/cancel an order at any time before you pay/)).toBeInTheDocument();
    expect(terms.getByText(/within 7 days of paying and we refund the full amount/)).toBeInTheDocument();
    expect(terms.getByText(/we do not send email as you/)).toBeInTheDocument();
    expect(terms.getByRole('link', { name: 'Terms of Service' })).toHaveAttribute('href', '/terms');
  });

  it('reads in Chinese when the visitor chose Chinese, with the same prices', async () => {
    cookie.lang = 'zh';
    render(await PricingPage());
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('匹配免费。');
    const five = within(screen.getByTestId('package-full_package'));
    expect(five.getByRole('heading', { name: '五个实验室' })).toBeInTheDocument();
    expect(five.getByText('$49.00')).toBeInTheDocument();
    expect(five.getByText('每个实验室 $9.80')).toBeInTheDocument();
    expect(five.getByRole('link', { name: '下单' })).toHaveAttribute('href', '/order?package=full_package');
    const terms = within(screen.getByRole('region', { name: '付款前请看' }));
    expect(terms.getByText(/3 个工作日内/)).toBeInTheDocument();
    expect(terms.getByText(/付款后 7 天内提出，全额退款/)).toBeInTheDocument();
  });
});
