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

import { buildContentSecurityPolicy, config, isClosedPage, proxy } from './proxy';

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
    const sentTo = new URL(response.headers.get('x-middleware-rewrite') ?? '');
    // A folder whose name starts with `_` is private: no route has this path.
    expect(sentTo.pathname).toBe('/_closed');
    expect(response.headers.get('x-middleware-next')).toBeNull();
    // The 404 page it becomes is a rendered page like any other.
    expect(response.headers.get('Content-Security-Policy')).toContain("script-src 'self' 'nonce-");
  });

  it('is shown every kind of request for a closed page, and only while the page is closed', async () => {
    // The first matcher leaves prefetches out, so a closed page needs an entry
    // of its own or a prefetch would ask for it without this function. Once
    // the flag opens the entries go: the shipped flag and the matcher agree.
    const shipped = await vi.importActual<typeof import('@/lib/release-scope')>('@/lib/release-scope');
    const unconditional = config.matcher.filter((entry) => !('missing' in entry));
    expect(unconditional).toEqual(
      shipped.RELEASE_SCOPE.payments ? [] : CLOSED.map((page) => ({ source: `${page}/:path*` })),
    );
  });

  it('lets every other page through with its nonce', () => {
    const response = ask('/account');
    expect(response.headers.get('x-middleware-rewrite')).toBeNull();
    expect(response.headers.get('x-middleware-next')).toBe('1');
    expect(response.headers.get('Content-Security-Policy')).toContain("'strict-dynamic'");
  });

  it('serves the page, nonce and all, once payments is open', () => {
    release.payments = true;
    for (const page of CLOSED) {
      const response = ask(page);
      expect(response.headers.get('x-middleware-rewrite')).toBeNull();
      expect(response.headers.get('x-middleware-next')).toBe('1');
      expect(response.headers.get('Content-Security-Policy')).toContain("'strict-dynamic'");
    }
  });
});
