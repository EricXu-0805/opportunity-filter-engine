import { describe, it, expect } from 'vitest';
import { unstable_getResponseFromNextConfig as respond, getRedirectUrl } from 'next/experimental/testing/server';
import nextConfig from '../../next.config.js';
import sitemap from './sitemap';
import robots from './robots';
import { SITE_URL } from '@/lib/site';

describe('SITE_URL', () => {
  it('is an absolute https origin with no trailing slash', () => {
    expect(SITE_URL).toMatch(/^https:\/\/[^/]+$/);
  });
});

describe('the first address of the site', () => {
  const at = (host: string, path: string) =>
    respond({ url: `https://${host}${path}`, headers: { host }, nextConfig });

  it.each(['/', '/results?tab=starred', '/opportunities/faculty-cs-1', '/apiary'])('sends %s to joinalab.com', async (path) => {
    const response = await at('opportunity-filter-engine.vercel.app', path);
    expect(response.status).toBe(307);
    expect(getRedirectUrl(response)).toBe(`https://joinalab.com${path}`);
  });

  it.each([
    ['opportunity-filter-engine.vercel.app', '/api/health'],
    ['opportunity-filter-engine.vercel.app', '/_next/static/chunks/main.js'],
    ['opportunity-filter-engine-git-feat-x-team.vercel.app', '/results'],
    ['joinalab.com', '/results'],
    ['localhost', '/results'],
  ])('leaves %s%s alone', async (host, path) => {
    expect(getRedirectUrl(await at(host, path))).toBeNull();
  });
});

describe('sitemap', () => {
  it('lists public content routes as absolute URLs under SITE_URL', () => {
    const urls = sitemap().map((e) => e.url);
    expect(urls).toContain(SITE_URL); // home
    expect(urls).toContain(`${SITE_URL}/privacy`);
    expect(urls).toContain(`${SITE_URL}/terms`);
    expect(urls.every((u) => u.startsWith(SITE_URL))).toBe(true);
  });

  it('excludes per-user and admin pages', () => {
    const urls = sitemap().map((e) => e.url);
    for (const p of ['/account', '/dashboard', '/favorites', '/tracker', '/admin', '/results']) {
      expect(urls.some((u) => u.endsWith(p))).toBe(false);
    }
  });

  it('does not advertise hidden MTP product routes', () => {
    // The sitemap builds its list from RELEASE_SCOPE for a reason: a crawler
    // pointed at a route the release gate 404s is the one place a closed
    // feature leaks to strangers who never touched the UI.
    const urls = sitemap().map((e) => e.url);
    expect(urls).not.toContain(`${SITE_URL}/fellowships`);
    expect(urls).not.toContain(`${SITE_URL}/roadmap`);
    expect(urls).not.toContain(`${SITE_URL}/pricing`);
    expect(urls.some((u) => u.includes('/order'))).toBe(false);
  });
});

describe('robots', () => {
  it('allows crawling, disallows admin + api, and points at the sitemap', () => {
    const r = robots();
    expect(r.sitemap).toBe(`${SITE_URL}/sitemap.xml`);
    const rule = Array.isArray(r.rules) ? r.rules[0] : r.rules!;
    expect(rule.allow).toBe('/');
    expect(rule.disallow).toEqual(expect.arrayContaining(['/admin', '/api']));
  });
});
