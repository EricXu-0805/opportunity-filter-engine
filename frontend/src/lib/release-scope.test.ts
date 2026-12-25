import { existsSync, readdirSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { formatPrice, PACKAGES } from './pricing';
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

  // The price and order pages are built and closed (2026-12-25). Each of the
  // two pages refuses for itself while `payments` is off. What keeps an
  // accepted page from showing a price or opening an order is that nothing
  // outside those two route folders reaches their modules, the prices, the
  // order calls, the order API or the payment codes, however it is spelled.
  it('reaches the prices, the order calls and the two pages only from the pricing and order routes', () => {
    const sources = (readdirSync(resolve('src'), { recursive: true }) as string[])
      .map((path) => `src/${path.split('\\').join('/')}`)
      .filter((path) => /\.tsx?$/.test(path) && !/\.test\.tsx?$/.test(path));
    const using = (pattern: RegExp) => sources
      .filter((path) => pattern.test(readFileSync(resolve(path), 'utf8')))
      .sort();
    const outside = (paths: string[]) => paths.filter((path) => !/^src\/app\/(order|pricing)\//.test(path));
    // Any quoted module specifier (`from '…'`, `import('…')`, `require('…')`,
    // `export … from "…"`), with any quote and any relative depth. It starts
    // with `@` or `.`, which a route such as '/pricing' does not.
    const specifier = (tail: string) => new RegExp(`['"\`][@.][^'"\`\\n]*${tail}(\\.tsx?)?['"\`]`);

    // The route modules themselves: no accepted file imports or re-exports them.
    expect(outside(using(specifier('/(order|pricing)/(OrderClient|page|layout)')))).toEqual([]);
    expect(outside(using(/\bOrderClient\b/))).toEqual([]);
    // The prices.
    expect(using(specifier('/pricing'))).toEqual([
      'src/app/order/OrderClient.tsx',
      'src/app/pricing/page.tsx',
    ]);
    // The order calls, by name and by the API path they send.
    expect(using(/\b(createOrder|getMyOrders|claimOrderPaid|cancelOrder)\b/)).toEqual([
      'src/app/order/OrderClient.tsx',
      'src/lib/api.ts',
    ]);
    expect(using(/['"`]\/orders\b/)).toEqual(['src/lib/api.ts']);
    // The operator's view of orders is its own closed surface.
    expect(using(/\/admin\/orders/)).toEqual(['src/app/admin/use-admin-data.ts']);
    // The payment codes: the order page shows them, release-scope.ts only
    // says in a comment that the two files are not on main.
    expect(using(/\/pay\//)).toEqual(['src/app/order/OrderClient.tsx', 'src/lib/release-scope.ts']);
    expect(using(/from\(\s*['"`]orders['"`]\s*\)/)).toEqual([]);
    // The two addresses, as a link or a route would spell them: the pages
    // themselves, the account page's gated link, the gated sitemap entry, the
    // proxy's list of closed pages, and the module that builds the way back to
    // the order page after a sign-in, which answers nothing while `payments`
    // is off (order-return.closed.test.ts holds that against the real
    // switch). No accepted page links there.
    expect(using(/['"`]\/(order|pricing)(?=['"`?\/#])/)).toEqual([
      'src/app/account/page.tsx',
      'src/app/order/OrderClient.tsx',
      'src/app/pricing/page.tsx',
      'src/app/sitemap.ts',
      'src/lib/order-return.ts',
      'src/proxy.ts',
    ]);
    // That module is the one file on the list that accepted code imports:
    // the sign-in panel, the page a sign-in lands on, and sign-out. A new
    // importer is a new way for the address to reach a page.
    expect(using(specifier('/order-return'))).toEqual([
      'src/app/auth/callback/page.tsx',
      'src/components/AuthModal.tsx',
      'src/lib/supabase.ts',
    ]);
    // The proxy answers both closed addresses by a call (`closedPages`). The
    // framework runs it; no file of the app imports it.
    expect(using(specifier('/proxy'))).toEqual([]);
  });

  it('spells the order API in api.ts as the four own-order calls and nothing else', () => {
    const api = readFileSync(resolve('src/lib/api.ts'), 'utf8');
    expect(api.match(/['"`]\/orders[^'"`]*['"`]/g)).toEqual([
      "'/orders/mine'",
      "'/orders'",
      '`/orders/${encodeURIComponent(orderId)}/mark-paid-claimed`',
      '`/orders/${encodeURIComponent(orderId)}/cancel`',
    ]);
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
    // The copy ships to every page. No figure rides along in it: the pages
    // print each price from the list.
    for (const { amountCents } of PACKAGES) {
      expect(publicClientSource).not.toContain(formatPrice(amountCents).slice(1));
    }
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
