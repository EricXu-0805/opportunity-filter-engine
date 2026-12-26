import { NextRequest } from 'next/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';

// The shipped value is off. On for the cases about a page that has opened.
const release = vi.hoisted(() => ({ payments: false }));
vi.mock('@/lib/release-scope', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/lib/release-scope')>();
  return {
    ...actual,
    RELEASE_SCOPE: { ...actual.RELEASE_SCOPE, get payments() { return release.payments; } },
  };
});

import { buildContentSecurityPolicy, closedPages, config, isClosedPage, proxy } from './proxy';

const NONCE = 'a3f9c2e02b414d6c8f0e5a7d9b1c3e5f';

function directives(csp: string): Map<string, string> {
  return new Map(
    csp.split(';').map((d) => {
      const trimmed = d.trim();
      const space = trimmed.indexOf(' ');
      return space === -1 ? [trimmed, ''] : [trimmed.slice(0, space), trimmed.slice(space + 1)];
    }),
  );
}

describe('buildContentSecurityPolicy', () => {
  it('requires the per-request nonce with strict-dynamic for scripts', () => {
    const csp = buildContentSecurityPolicy(NONCE, { isDevelopment: false });
    const scriptSrc = directives(csp).get('script-src');
    expect(scriptSrc).toContain(`'nonce-${NONCE}'`);
    expect(scriptSrc).toContain("'strict-dynamic'");
    expect(scriptSrc).not.toContain("'unsafe-inline'");
    expect(scriptSrc).not.toContain("'unsafe-eval'");
  });

  it('keeps style-src on unsafe-inline with NO nonce (a nonce would disable it and break next/font)', () => {
    const csp = buildContentSecurityPolicy(NONCE, { isDevelopment: false });
    const styleSrc = directives(csp).get('style-src');
    expect(styleSrc).toBe("'self' 'unsafe-inline'");
  });

  it('derives Supabase HTTPS + WSS origins from NEXT_PUBLIC_SUPABASE_URL', () => {
    const csp = buildContentSecurityPolicy(NONCE, {
      isDevelopment: false,
      supabaseUrl: 'https://example-project.supabase.co',
    });
    const connectSrc = directives(csp).get('connect-src');
    expect(connectSrc).toContain('https://example-project.supabase.co');
    expect(connectSrc).toContain('wss://example-project.supabase.co');
  });

  it('includes the backend origin only when NEXT_PUBLIC_API_URL is absolute', () => {
    const absolute = buildContentSecurityPolicy(NONCE, {
      isDevelopment: false,
      apiUrl: 'https://api.example.com/api',
    });
    expect(directives(absolute).get('connect-src')).toContain('https://api.example.com');

    const relative = buildContentSecurityPolicy(NONCE, {
      isDevelopment: false,
      apiUrl: '/api',
    });
    expect(directives(relative).get('connect-src')).toBe("'self'");
  });

  it('allows the Sentry host only when a DSN is set', () => {
    const connectSrc = (sentryDsn?: string) =>
      directives(buildContentSecurityPolicy(NONCE, { isDevelopment: false, sentryDsn })).get('connect-src');
    expect(connectSrc('https://k@o1.ingest.us.sentry.io/1')).toBe("'self' https://o1.ingest.us.sentry.io");
    expect(connectSrc()).toBe("'self'");
  });

  it('omits origins gracefully when env vars are unset', () => {
    const csp = buildContentSecurityPolicy(NONCE, {
      isDevelopment: false,
      supabaseUrl: undefined,
      apiUrl: undefined,
    });
    expect(csp).not.toContain('undefined');
    expect(csp).not.toContain('null');
    expect(directives(csp).get('connect-src')).toBe("'self'");
  });

  it('locks down framing and object embedding', () => {
    const d = directives(buildContentSecurityPolicy(NONCE, { isDevelopment: false }));
    expect(d.get('frame-ancestors')).toBe("'none'");
    expect(d.get('frame-src')).toBe("'none'");
    expect(d.get('object-src')).toBe("'none'");
    expect(d.get('base-uri')).toBe("'self'");
    expect(d.has('upgrade-insecure-requests')).toBe(true);
  });

  it('adds dev-only relaxations without leaking them into production', () => {
    const dev = buildContentSecurityPolicy(NONCE, { isDevelopment: true });
    expect(directives(dev).get('script-src')).toContain("'unsafe-eval'");
    expect(directives(dev).get('connect-src')).toContain('ws://localhost:*');
    expect(directives(dev).has('upgrade-insecure-requests')).toBe(false);

    const prod = buildContentSecurityPolicy(NONCE, { isDevelopment: false });
    expect(prod).not.toContain("'unsafe-eval'");
    expect(prod).not.toContain('ws://localhost');
  });
});

const CLOSED = ['/order', '/pricing'];

function ask(path: string, headers: Record<string, string> = {}) {
  return proxy(new NextRequest(`https://joinalab.test${path}`, { headers }));
}

/**
 * The nonce goes two ways: to the browser in the response's policy, and to
 * the renderer in the request headers this function forwards. A page whose
 * scripts carry no nonce, or another one, is a page the browser blocks.
 */
function expectTheNonceToReachThePage(response: Response) {
  const nonce = response.headers.get('x-middleware-request-x-nonce') ?? '';
  expect(nonce).toMatch(/^[0-9a-f]{32}$/);
  const told = response.headers.get('Content-Security-Policy') ?? '';
  // The whole policy, and nothing before or after it: of two script-src in
  // one header the browser obeys the first.
  expect(told).toBe(buildContentSecurityPolicy(nonce));
  expect(told).toContain(`'nonce-${nonce}'`);
  expect(told).toContain("'strict-dynamic'");
  expect(response.headers.get('x-middleware-request-content-security-policy')).toBe(told);
  return nonce;
}

describe('closed pages', () => {
  beforeEach(() => {
    release.payments = false;
  });

  it.each([
    '/order', '/order/', '/order/anything', '/order/a/b',
    '/pricing', '/pricing/', '/pricing/x',
    // The router decodes a path before it looks for the page.
    '/%6Frder', '/%70ricing', '/pricing%2Fx', '/order%2F',
    // The spellings a host that routes by file uses for a page's data.
    '/order.segments/_tree.segment', '/pricing.segments/__PAGE__.segment',
    '/order.rsc', '/pricing.json',
  ])('%s is a closed page', (path) => {
    expect(isClosedPage(path)).toBe(true);
  });

  it.each([
    '/', '/account', '/orders', '/ordering', '/pricing-guide', '/order-history',
    '/api/orders/mine', '/terms', '/opportunities/order', '/%',
    '/orders.segments/_tree.segment', '/opportunities/order.rsc',
  ])('%s is not', (path) => {
    expect(isClosedPage(path)).toBe(false);
  });

  it('names no page once payments is open', () => {
    release.payments = true;
    for (const page of CLOSED) expect(isClosedPage(page)).toBe(false);
  });

  it.each(CLOSED)('sends a request for %s to an address nothing answers', (page) => {
    const response = ask(`${page}?package=full_package`);
    // This site, that path, and nothing of the request's query.
    expect(response.headers.get('x-middleware-rewrite')).toBe('https://joinalab.test/_closed');
    expect(response.headers.get('x-middleware-next')).toBeNull();
    // The 404 page it becomes is a rendered page like any other.
    expectTheNonceToReachThePage(response);
  });

  it.each([
    // Shaped like ours: a check of the shape alone would let it through.
    ['/account', '0123456789abcdef0123456789abcdef'],
    ['/order', '0123456789abcdef0123456789abcdef'],
    // And not: a check that refuses only what looks like ours would let this one through.
    ['/account', 'chosen-by-the-client'],
    ['/order', 'chosen-by-the-client'],
  ])('puts its own nonce and policy over ones the client sent with %s (%s)', (path, sent) => {
    // Kept, they would name the scripts the page may run.
    const response = ask(path, {
      'x-nonce': sent,
      'Content-Security-Policy': "script-src 'unsafe-inline' *",
    });
    expectTheNonceToReachThePage(response);
    expect(response.headers.get('x-middleware-request-x-nonce')).not.toBe(sent);
    expect(response.headers.get('Content-Security-Policy')).not.toContain(sent);
  });

  it.each(['/account', '/order'])('makes a nonce for each request to %s, whatever the client sent', (path) => {
    const sent = { 'x-nonce': '0123456789abcdef0123456789abcdef' };
    const first = expectTheNonceToReachThePage(ask(path, sent));
    const second = expectTheNonceToReachThePage(ask(path, sent));
    expect(second).not.toBe(first);
    expect([first, second]).not.toContain([...sent['x-nonce']].reverse().join(''));
  });

  it.each([
    '/order/', '/order/x', '/%6Frder', '/pricing%2Fx',
    '/order.segments/_tree.segment', '/pricing.json',
  ])('sends %s there too', (path) => {
    expect(ask(path).headers.get('x-middleware-rewrite')).toBe('https://joinalab.test/_closed');
  });

  it('is shown every kind of request for a closed page, and only while the page is closed', async () => {
    // The first matcher leaves prefetches out, so a closed page needs an entry
    // of its own or a prefetch would ask for it without this function. Once
    // the flag opens the entries go: the shipped flag and the matcher agree.
    const shipped = await vi.importActual<typeof import('@/lib/release-scope')>('@/lib/release-scope');
    release.payments = shipped.RELEASE_SCOPE.payments;
    const unconditional = config.matcher.filter((entry) => !('missing' in entry));
    // Against the list the function itself uses: a page added there without
    // an entry here would be refused, except when it is prefetched.
    expect(unconditional).toEqual(closedPages().map((page) => ({ source: `${page}/:path*` })));
    release.payments = false;
    expect(closedPages()).toEqual(CLOSED);
  });

  it('lets every other page through with its nonce', () => {
    const response = ask('/account');
    expect(response.headers.get('x-middleware-rewrite')).toBeNull();
    expect(response.headers.get('x-middleware-next')).toBe('1');
    expectTheNonceToReachThePage(response);
  });

  it('serves the page, nonce and all, once payments is open', () => {
    release.payments = true;
    for (const page of CLOSED) {
      const response = ask(page);
      expect(response.headers.get('x-middleware-rewrite')).toBeNull();
      expect(response.headers.get('x-middleware-next')).toBe('1');
      expectTheNonceToReachThePage(response);
    }
  });
});
