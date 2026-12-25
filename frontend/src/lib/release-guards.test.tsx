import { beforeEach, describe, expect, it, vi } from 'vitest';

const { notFound } = vi.hoisted(() => ({
  notFound: vi.fn(() => {
    throw new Error('NEXT_NOT_FOUND');
  }),
}));

vi.mock('next/navigation', () => ({ notFound }));

import type { ResolvingMetadata } from 'next';
import ComparePage from '@/app/compare/page';
import FellowshipsReleaseGuard from '@/app/fellowships/layout';
import OrderReleaseGuard from '@/app/order/layout';
import OrderPage, { generateMetadata as orderMetadata } from '@/app/order/page';
import PricingReleaseGuard from '@/app/pricing/layout';
import PricingPage, { generateMetadata as pricingMetadata } from '@/app/pricing/page';
import RoadmapReleaseGuard from '@/app/roadmap/layout';

describe('hidden MTP route guards return 404 before rendering', () => {
  beforeEach(() => {
    notFound.mockClear();
  });

  it('refuses Fellowships', () => {
    let error: unknown;
    try {
      FellowshipsReleaseGuard({ children: <div>rendered</div> });
    } catch (caught) {
      error = caught;
    }
    expect(error).toMatchObject({ message: 'NEXT_NOT_FOUND' });
    expect(notFound).toHaveBeenCalledTimes(1);
  });

  it('refuses Roadmap', () => {
    let error: unknown;
    try {
      RoadmapReleaseGuard({ children: <div>rendered</div> });
    } catch (caught) {
      error = caught;
    }
    expect(error).toMatchObject({ message: 'NEXT_NOT_FOUND' });
    expect(notFound).toHaveBeenCalledTimes(1);
  });

  it.each([
    ['Pricing', PricingReleaseGuard],
    ['Order', OrderReleaseGuard],
  ])('refuses %s while payments is closed', (_name, Guard) => {
    let error: unknown;
    try {
      Guard({ children: <div>rendered</div> });
    } catch (caught) {
      error = caught;
    }
    expect(error).toMatchObject({ message: 'NEXT_NOT_FOUND' });
    expect(notFound).toHaveBeenCalledTimes(1);
  });

  // A layout's notFound() sets the status and leaves the page and its head in
  // the response (and in an RSC answer), so each page refuses for itself.
  it('refuses the Pricing page itself, before it reads the visitor\'s language', async () => {
    await expect(PricingPage()).rejects.toMatchObject({ message: 'NEXT_NOT_FOUND' });
    expect(notFound).toHaveBeenCalledTimes(1);
  });

  it('refuses the Order page itself', () => {
    expect(() => OrderPage()).toThrow('NEXT_NOT_FOUND');
    expect(notFound).toHaveBeenCalledTimes(1);
  });

  it('gives the closed pages no title, description or canonical address', async () => {
    const inherited = Promise.resolve({ openGraph: null, twitter: null }) as unknown as ResolvingMetadata;
    expect(await pricingMetadata({}, inherited)).toEqual({});
    expect(orderMetadata()).toEqual({});
  });

  it('refuses Compare before it reads its ids', async () => {
    let error: unknown;
    try {
      await ComparePage({ searchParams: Promise.resolve({ ids: '' }) });
    } catch (caught) {
      error = caught;
    }
    expect(error).toMatchObject({ message: 'NEXT_NOT_FOUND' });
    expect(notFound).toHaveBeenCalledTimes(1);
  });
});
