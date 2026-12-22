import { headers } from 'next/headers';
import { cache } from 'react';
import { PUBLIC_RELEASE_CACHE_VERSION } from './release-scope';
import type { Opportunity } from './types';

export type SimilarOpportunity = Opportunity & { _similarity: number };

function serverApiBase(): string {
  const isProduction = process.env.VERCEL_ENV === 'production'
    || process.env.NODE_ENV === 'production';
  return process.env.BACKEND_URL
    || process.env.NEXT_PUBLIC_API_URL
    || (isProduction
      ? 'https://opportunity-filter-engine-api.onrender.com'
      : 'http://127.0.0.1:8000');
}

function releaseScopedUrl(url: string): string {
  const separator = url.includes('?') ? '&' : '?';
  return `${url}${separator}_release_scope=${encodeURIComponent(PUBLIC_RELEASE_CACHE_VERSION)}`;
}

/**
 * Fetch options for a response that carries a target truth.
 *
 * `next: { revalidate: 3600 }` stored the record in Next's Data Cache for an
 * hour. The record carries `target_truth`, so for that hour every server
 * surface reading it — the detail page, its metadata, the share image, the
 * compare view — kept answering "open, paid, due Friday" about a listing the
 * backend had already closed. The release-scope query only partitions the key
 * by deployment; it does nothing about a record that changed under a key that
 * did not.
 *
 * An hour is not a small window for this. It is longer than a student takes
 * to see a card, open the detail page, and click through to a dead form.
 *
 * Only the sitemap's id list is still cached — see fetchOpportunityIdsServer,
 * which reads ids and nothing a student can act on.
 */
const TRUTH_BEARING_FETCH = { cache: 'no-store' } as const;

/**
 * Names the visitor on a read this server makes for them. Without it every
 * server-rendered page reaches the backend from this server's own address and
 * all visitors share one rate limit. The backend believes the address only
 * beside the secret (`_visitor_address` in backend/main.py).
 */
async function visitorHeaders(): Promise<{ headers?: Record<string, string> }> {
  const secret = process.env.OFE_PROXY_SECRET;
  if (!secret) return {};
  const visitor = (await headers()).get('x-forwarded-for');
  if (!visitor) return {};
  return { headers: { 'x-ofe-proxy-secret': secret, 'x-forwarded-for': visitor } };
}

export async function fetchOpportunityServer(id: string): Promise<Opportunity | null> {
  const base = serverApiBase();
  const url = releaseScopedUrl(
    `${base.replace(/\/$/, '')}/api/opportunities/${encodeURIComponent(id)}`,
  );
  try {
    const res = await fetch(url, { ...TRUTH_BEARING_FETCH, ...(await visitorHeaders()) });
    if (!res.ok) return null;
    return (await res.json()) as Opportunity;
  } catch {
    return null;
  }
}

const DETAIL_TIMEOUT_MS = 8000;

/**
 * Detail-page-only classification of the same GET /api/opportunities/{id}.
 * `not-found` is reserved for an explicit backend 400/404 (a real "no such
 * record"); everything else transport can do wrong — timeout, network error,
 * 429/5xx, a non-JSON body, a body missing `id`, or an `id` that doesn't
 * match what was requested — comes back `unavailable` so infrastructure
 * failure never renders as a false 404.
 */
export type OpportunityDetailOutcome =
  | { status: 'ok'; opportunity: Opportunity }
  | { status: 'not-found' }
  | { status: 'unavailable' };

/**
 * The record id behind a page's `[id]` segment.
 *
 * Next 16 hands a page component `encodeURIComponent(segment)`, while
 * generateMetadata and route handlers get the decoded segment. The fetchers
 * below encode once more, so 'faculty-art & design-…' reached the API as
 * 'faculty-art%2520%2526%2520design-…' and an existing record rendered as not
 * found. On /private-imports/[id] every 'private-import:…' id arrived with its
 * ':' as '%3A' and failed the client's id check. Decode once; a string that is
 * not a valid escape sequence is kept.
 */
export function decodeRouteId(raw: string): string {
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

// Metadata and the page share this read within one server render. The abort
// signal opts out of fetch's automatic deduplication, so use React's
// request-scoped cache; no-store still fetches current truth on the next request.
export const fetchOpportunityDetail = cache(async (id: string): Promise<OpportunityDetailOutcome> => {
  const base = serverApiBase();
  const url = releaseScopedUrl(
    `${base.replace(/\/$/, '')}/api/opportunities/${encodeURIComponent(id)}`,
  );
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), DETAIL_TIMEOUT_MS);
  try {
    const res = await fetch(url, {
      ...TRUTH_BEARING_FETCH,
      ...(await visitorHeaders()),
      signal: controller.signal,
    });
    if (res.status === 400 || res.status === 404) return { status: 'not-found' };
    if (!res.ok) return { status: 'unavailable' };
    let body: unknown;
    try {
      body = await res.json();
    } catch {
      return { status: 'unavailable' };
    }
    const opp = body as Partial<Opportunity> | null;
    if (!opp || typeof opp !== 'object' || typeof opp.id !== 'string' || opp.id.length === 0) {
      return { status: 'unavailable' };
    }
    if (opp.id !== id) return { status: 'unavailable' };
    return { status: 'ok', opportunity: opp as Opportunity };
  } catch {
    return { status: 'unavailable' };
  } finally {
    clearTimeout(timer);
  }
});

const SIMILAR_TIMEOUT_MS = 8000;

export async function fetchSimilarServer(id: string, limit = 5): Promise<SimilarOpportunity[]> {
  const base = serverApiBase();
  const url = releaseScopedUrl(
    `${base.replace(/\/$/, '')}/api/opportunities/${encodeURIComponent(id)}/similar?limit=${limit}`,
  );
  // The page renders this optional request inside its own Suspense boundary.
  // Bound its lifetime and leave that slot empty on failure; never cache truth.
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), SIMILAR_TIMEOUT_MS);
  try {
    const res = await fetch(url, {
      ...TRUTH_BEARING_FETCH,
      ...(await visitorHeaders()),
      signal: controller.signal,
    });
    if (!res.ok) return [];
    const body: unknown = await res.json();
    if (!body || typeof body !== 'object' || !('opportunities' in body)
      || !Array.isArray(body.opportunities)) return [];
    // An optional malformed response must not throw while rendering the page.
    // Eligibility/truth is still checked by the rail; these are its display fields.
    return body.opportunities.filter((row): row is SimilarOpportunity => {
      if (!row || typeof row !== 'object' || typeof row.id !== 'string' || row.id.length === 0
        || typeof row.title !== 'string'
        || (row.organization != null && typeof row.organization !== 'string')
        || typeof row.opportunity_type !== 'string') return false;
      try {
        // Lone Unicode surrogates cannot form the recommendation's link.
        encodeURIComponent(row.id);
        return true;
      } catch {
        return false;
      }
    });
  } catch {
    return [];
  } finally {
    clearTimeout(timer);
  }
}

/**
 * Ids for the sitemap, and nothing else.
 *
 * Deliberately still cached for an hour: the response is consumed as a list of
 * strings, none of which is a claim a student can act on. A URL appearing in
 * the sitemap an hour after the record closed costs a crawl of a page that
 * will itself say, live, that it is closed.
 */
export async function fetchOpportunityIdsServer(): Promise<string[]> {
  const base = serverApiBase();
  const url = releaseScopedUrl(
    `${base.replace(/\/$/, '')}/api/opportunities?limit=200`,
  );
  try {
    const res = await fetch(url, { next: { revalidate: 3600 } });
    if (!res.ok) return [];
    const body = (await res.json()) as { opportunities?: Array<{ id: string }> };
    return (body.opportunities ?? []).map(o => o.id).filter(Boolean);
  } catch {
    return [];
  }
}
