import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  normalizeProfileForRelease,
  PUBLIC_RELEASE_CACHE_VERSION,
  RELEASE_SCOPE,
} from './release-scope';

describe('MVP public release scope', () => {
  it('is exactly the accepted table, so a flip is never a side effect', () => {
    // The three still-closed switches are closed for reasons outside this
    // codebase, not because the feature is unfinished:
    //   microsoftSchoolAuth — Azure publisher verification needs a verified
    //     legal entity, and without it students see an "unverified publisher"
    //     consent screen. Google sign-in is live.
    //   payments / conciergePayQr — the price and order pages are built and
    //     closed by the owner's decision; the QR channel also needs a
    //     confirmed receiving account, and public/pay/*.png are not on main.
    expect(RELEASE_SCOPE).toEqual({
      matchAiRefine: false,
      crossSchoolMatching: true,
      compare: false,
      resumeRenovate: true,
      fellowships: false,
      roadmap: false,
      askAi: false,
      professorSignals: false,
      microsoftSchoolAuth: false,
      payments: false,
      conciergePayQr: false,
      courseStatus: true,
      conciergeRequests: false,
    });
  });

  it('cannot be mutated at runtime', () => {
    expect(Object.isFrozen(RELEASE_SCOPE)).toBe(true);
  });

  it('does not publish real payment codes before the commercial contract is accepted', () => {
    expect(existsSync(resolve('public/pay/wechat.png'))).toBe(false);
    expect(existsSync(resolve('public/pay/alipay.png'))).toBe(false);
  });

  // The price and order pages are built and closed (2026-12-25). pricing.ts is
  // the browser's only copy of the prices and api.ts holds the only order
  // calls; both may be used by the two pages the payments guard closes and by
  // nothing else, so no accepted page can show a price or open an order.
  it('uses the prices and the order calls only inside the pricing and order pages', () => {
    const sources = (readdirSync(resolve('src'), { recursive: true }) as string[])
      .map((path) => `src/${path.split('\\').join('/')}`)
      .filter((path) => /\.tsx?$/.test(path) && !/\.test\.tsx?$/.test(path));
    const using = (pattern: RegExp) => sources
      .filter((path) => pattern.test(readFileSync(resolve(path), 'utf8')))
      .sort();

    expect(using(/from '(@\/lib|\.)\/pricing'/)).toEqual([
      'src/app/order/OrderClient.tsx',
      'src/app/pricing/page.tsx',
    ]);
    expect(using(/\b(createOrder|getMyOrders|claimOrderPaid|cancelOrder)\b/)).toEqual([
      'src/app/order/OrderClient.tsx',
      'src/lib/api.ts',
    ]);
    expect(using(/['"`]\/pay\//)).toEqual(['src/app/order/OrderClient.tsx']);
    expect(using(/from\('orders'\)/)).toEqual([]);
  });

  it('keeps packages and order capabilities out of the accepted client source', () => {
    const publicClientSource = [
      'src/app/account/page.tsx',
      'src/lib/supabase.ts',
      'src/i18n/dictionaries.ts',
    ].map((path) => readFileSync(resolve(path), 'utf8')).join('\n');

    expect(publicClientSource).not.toContain('/pay/wechat.png');
    expect(publicClientSource).not.toContain('/pay/alipay.png');
    expect(publicClientSource).not.toContain("from('orders')");
    expect(publicClientSource).not.toContain('amountCents: 990');
    expect(publicClientSource).not.toContain('amountCents: 4900');
  });

  it('strips hidden fellowships while preserving accepted cross-school matching', () => {
    // The enforced boundary is the server's, not this one: a client that never
    // ran this still cannot smuggle a hidden preference past
    // matches._normalized_profile (tests/test_release_scope.py). This function
    // only keeps a stale local profile from re-showing a selector.
    expect(
      normalizeProfileForRelease({
        seeking_types: ['research', 'fellowship', ' Fellowship ', 'FELLOWSHIP'],
        include_cross_school: true,
        major: 'Computer Science',
      }),
    ).toEqual({
      seeking_types: ['research'],
      include_cross_school: true,
      major: 'Computer Science',
    });
  });

  it('pins a new public cache namespace for the closed capability surface', () => {
    expect(PUBLIC_RELEASE_CACHE_VERSION).toBe(
      'mvp-core-close-v1-contact-trust-v1-faculty-trust-v1-target-truth-v2',
    );
  });
});
