import { readdirSync, readFileSync } from 'node:fs';
import type { ErrorEvent as SentryEvent, EventHint } from '@sentry/browser';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from './api';
import { reportRequestFailure } from './error-reporting';
import { createBeforeSend, redact, safePath, safeUrl, scrubEvent, startClient } from './error-reporting-client';

vi.mock('./error-reporting', async (load) => {
  const actual = await load<typeof import('./error-reporting')>();
  const failures = new WeakMap<object, unknown>();
  return {
    ...actual, // the real one records nothing without a DSN
    reportRequestFailure: (error: object, failure: unknown) => { failures.set(error, failure); },
    requestFailureOf: (error: object) => failures.get(error),
  };
});

const JWT = 'eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl';
const UUID = 'deadbeef-aaaa-4bbb-8ccc-ddddeeeeffff';

const event = (value: string, extra: Partial<SentryEvent> = {}): SentryEvent => ({
  type: undefined, exception: { values: [{ type: 'Error', value }] }, ...extra,
});
const value = (sent: SentryEvent | null) => sent?.exception?.values?.at(-1)?.value;

describe('redact', () => {
  it.each([
    ['no profile for ada@example.edu', 'no profile for [email]'],
    ['no profile for ada%40example.edu', 'no profile for [email]'],
    [`bad token ${JWT}`, 'bad token [token]'],
    ['key sk0123456789abcdefghijklmn', 'key [token]'],
    [`GET https://x.test/cb?code=abc#access_token=${JWT} failed`, 'GET https://x.test/cb failed'],
    ['at /results?q=neuro#top', 'at /results'],
    ['at /auth/callback?onlyavalue now', 'at /auth/callback now'],
    ["visit https://react.dev/errors/31?args[]=it's%20Jane%20(Doe) for", 'visit https://react.dev/errors/31 for'],
    ["no 李伟@illinois.edu, o'neil@illinois.edu or jane%2Bx%40illinois.edu", 'no [email], [email] or [email]'],
    ['refresh_token=v7qk3mpz2abc expired', 'refresh_token=[redacted] expired'],
    ['{"refresh_token":"v7qk3mpz2abc"}', '{"refresh_token":"[redacted]"}'],
    ['sent Authorization: Bearer abc.def.ghi', 'sent Authorization: [redacted] [token]'],
    [`#access_token=short&refresh_token=tiny`, ''],
    ['Unexpected token \'D\', "Dear "Ada", I"... is not valid JSON', 'Unexpected token \'D\', "[text]"... is not valid JSON'],
    ['cannot read "I study birds"', 'cannot read "[text]"'],
    ['Cannot read properties of undefined (reading "map")', 'Cannot read properties of undefined (reading "map")'],
  ])('%s', (text, expected) => { expect(redact(text)).toBe(expected); });

  it('is short, and never ends inside something it should have removed', () => {
    expect(redact('word '.repeat(500))).toHaveLength(300);
    const start = `"${'a '.repeat(980)}" `; // comes out as "[text]", so the cut end is still in the message
    expect(redact(`${start}${' '.repeat(1994 - start.length)}ada@example.edu`)).toBe('"[text]" '.padEnd(1994 - start.length + 9).slice(0, 300));
  });
});

describe('safePath', () => {
  it.each([
    ['/results', '/results'],
    ['/opportunities/ucf-bb280a4bdb80', '/opportunities/ucf-bb280a4bdb80'],
    [`/opportunities/private-import:${UUID}`, '/opportunities/[id]'],
    ['/opportunities/custom-1700000000-abc', '/opportunities/[id]'],
    ['/opportunities/ada@example.edu', '/opportunities/[email]'],
    [`/private-imports/private-import:${UUID}`, '/private-imports/[id]'],
    ['/api/resume/github/ada/repo', '/api/resume/github/[id]/[id]'],
    [`/api/application-materials/${UUID}/file`, '/api/application-materials/[id]/file'],
    ['/api/contact-materials', '/api/contact-materials'],
    ['/api/orders/mine', '/api/orders/mine'],
    [`/api/orders/${UUID}/mark-paid-claimed`, '/api/orders/[id]/mark-paid-claimed'],
    [`/api/orders/${UUID}/cancel`, '/api/orders/[id]/cancel'],
    ['/api/resume/full-target/export', '/api/resume/full-target/export'],
    ['/rest/v1/favorites', '/rest/v1/favorites'],
    [`/storage/v1/object/${UUID}/resume.pdf`, '/storage/v1/object/[id]/[id]'],
    ['/_next/static/chunks/ab12.js', '/_next/static/chunks/ab12.js'],
  ])('%s', (path, expected) => { expect(safePath(path)).toBe(expected); });

  // A route missing from the list would be reported as [id].
  it('knows every page and every api.ts route', () => {
    const pages = readdirSync(`${process.cwd()}/src/app`, { recursive: true, encoding: 'utf8' })
      .filter((file) => file.endsWith('page.tsx')).map((file) => `/${file.replace(/\/?page\.tsx$/, '')}`);
    const source = readFileSync(`${process.cwd()}/src/lib/api.ts`, 'utf8');
    const routes = [...source.matchAll(/(?:request\w*(?:<[^(]*>)?\(\s*|\$\{API_BASE\})[`']?(\/[\w/-]+)/g)].map(([, path]) => path);
    expect(pages.length).toBeGreaterThan(15);
    expect(routes.length).toBeGreaterThan(15);
    for (const path of [...pages, ...routes]) {
      const own = path.replace(/\/\[[^\]]+\]/g, '').replace(/\/$/, '');
      expect(safePath(own)).toBe(own);
    }
  });
});

it('safeUrl cuts the query and the fragment, and everything of a data URL', () => {
  expect(safeUrl(`https://joinalab.com/auth/callback?code=x#access_token=${JWT}`)).toBe('https://joinalab.com/auth/callback');
  expect(safeUrl('/tracker?email=a@b.co')).toBe(`${window.location.origin}/tracker`);
  expect(safeUrl('data:text/plain,secret')).toBe('data:');
  expect(safeUrl(undefined)).toBeUndefined();
});

describe('scrubEvent', () => {
  it('sends the fields on the privacy page and no others', () => {
    const sent = scrubEvent(event('x', {
      user: { id: UUID, email: 'ada@example.edu' }, extra: { __serialized__: { a: 'secret' } },
      contexts: { culture: { timezone: 'America/Chicago' } }, server_name: 'host', transaction: '/x?secret',
      request: { url: 'https://joinalab.com/results?q=secret', data: 'secret', cookies: { a: 'secret' }, query_string: 'secret', headers: { 'User-Agent': 'UA', Referer: 'https://x.test/?secret', Cookie: 'secret' } },
      breadcrumbs: [
        { category: 'console', message: 'secret' }, { category: 'ui.click', message: 'secret' },
        { category: 'fetch', data: { method: 'POST', url: '/api/matches?secret', status_code: 200, request_body_size: 9, body: 'secret' } },
        { category: 'navigation', data: { from: '/auth/callback?code=secret', to: '/results#secret' } },
      ],
    }), { originalException: new Error('x') });
    expect(JSON.stringify(sent)).not.toMatch(/secret|ada@|Chicago|Referer|deadbeef/);
    expect(sent?.request).toEqual({ url: 'https://joinalab.com/results', headers: { 'User-Agent': 'UA' } });
    expect(sent?.breadcrumbs?.map((crumb) => crumb.category)).toEqual(['fetch']);
    expect(Object.keys(sent ?? {})).not.toEqual(expect.arrayContaining(['user']));
    for (const key of ['user', 'extra', 'contexts', 'server_name', 'transaction']) expect(sent).not.toHaveProperty(key);
  });

  it('names a failed request by method, route, status and code, never by the server text', () => {
    const error = new ApiError(500, 'BOOM', 'server said ada', false);
    reportRequestFailure(error, { method: 'POST', url: `/api/resume/github/ada?x=1`, status: 500, code: 'BOOM' });
    const sent = scrubEvent({ ...event('server said ada'), exception: { values: [{ type: 'ApiError', value: 'server said ada' }] } }, { originalException: error });
    expect(value(sent)).toBe('POST /api/resume/github/[id] 500 BOOM');
    expect(sent?.tags).toEqual({ method: 'POST', route: '/api/resume/github/[id]', status: '500', code: 'BOOM' });
    expect(sent?.fingerprint).toEqual(['request', 'POST', '/api/resume/github/[id]', '500']);
    expect(JSON.stringify(sent)).not.toContain('ada');
  });

  it('hides the server text of an ApiError that caused another error', () => {
    const sent = scrubEvent({ type: undefined, exception: { values: [{ type: 'ApiError', value: 'server said ada' }, { type: 'Error', value: 'load failed' }] } }, { originalException: new Error('load failed') });
    expect(sent?.exception?.values?.map((entry) => entry.value)).toEqual(['Request failed', 'load failed']);
  });

  it.each(['no profile for Ada', 'ada@example.edu'])('replaces a code that is not a code: %s', (code) => {
    const error = new Error('x');
    reportRequestFailure(error, { method: 'GET', url: '/api/matches', status: 500, code });
    expect(scrubEvent(event('x'), { originalException: error })?.tags?.code).toBe('other');
  });

  it('drops an ApiError that is an answer, and an abort', () => {
    const drop = (originalException: unknown) => scrubEvent(event('x'), { originalException });
    expect(drop(new ApiError(404, 'HTTP_404', 'x', false))).toBeNull();
    expect(drop(new ApiError(429, 'HTTP_429', 'x', true))).toBeNull();
    expect(drop(new DOMException('x', 'AbortError'))).toBeNull();
    expect(drop(new ApiError(500, 'HTTP_500', 'x', false))).not.toBeNull();
  });

  it('keeps the digest and drops extension frames', () => {
    const frames = [{ filename: 'chrome-extension://abc/in.js' }, { filename: 'https://joinalab.com/_next/static/a.js?dpl=1', lineno: 3 }];
    const sent = scrubEvent({ type: undefined, exception: { values: [{ type: 'Error', value: 'x', stacktrace: { frames } }] } },
      { originalException: Object.assign(new Error('x'), { digest: '3555487742@E394' }) });
    expect(sent?.tags).toEqual({ digest: '3555487742@E394' });
    expect(sent?.exception?.values?.[0].stacktrace?.frames).toEqual([expect.objectContaining({ filename: 'https://joinalab.com/_next/static/a.js', lineno: 3 })]);
  });
});

describe('createBeforeSend', () => {
  const hint: EventHint = {};
  it('remembers over a reload, and works without storage', () => {
    expect(createBeforeSend()(event('a'), hint)).not.toBeNull();
    const reloaded = createBeforeSend();
    expect(reloaded(event('a'), hint)).toBeNull();
    expect(reloaded(event('b'), hint)).not.toBeNull();

    vi.spyOn(sessionStorage, 'getItem').mockImplementation(() => { throw new Error('denied'); });
    vi.spyOn(sessionStorage, 'setItem').mockImplementation(() => { throw new Error('denied'); });
    const denied = createBeforeSend();
    expect(denied(event('a'), hint)).not.toBeNull();
    expect(denied(event('a'), hint)).toBeNull();
  });

  it('sends one error once and ten errors at most', () => {
    const beforeSend = createBeforeSend();
    expect(beforeSend(event('a'), hint)).not.toBeNull();
    expect(beforeSend(event('a'), hint)).toBeNull();
    const letters = [...'bcdefghijklmnop'];
    expect(letters.filter((letter) => beforeSend(event(letter), hint))).toHaveLength(9);
  });

  it('tells two routes apart and drops what it cannot scrub', () => {
    const beforeSend = createBeforeSend();
    const failed = (url: string) => {
      const error = new Error('HTTP_500');
      reportRequestFailure(error, { method: 'GET', url, status: 500, code: 'HTTP_500' });
      return beforeSend(event('HTTP_500'), { originalException: error });
    };
    expect(failed('/api/matches')).not.toBeNull();
    expect(failed('/api/roadmap')).not.toBeNull();
    expect(failed('/api/roadmap')).toBeNull();
    const broken = event('b');
    Object.defineProperty(broken, 'request', { get() { throw new Error('no'); } });
    expect(beforeSend(broken, hint)).toBeNull();
  });
});

describe('the envelope', () => {
  const sent: string[] = [];
  let capture: ReturnType<typeof startClient>;
  beforeEach(() => {
    sent.length = 0;
    vi.stubGlobal('fetch', vi.fn(async (_url: string, init: RequestInit) => { sent.push(String(init.body)); return new Response('{}'); }));
    capture = startClient('https://k@o1.ingest.us.sentry.io/1');
  });
  afterEach(() => { vi.unstubAllGlobals(); });
  const flush = () => new Promise((resolve) => { setTimeout(resolve, 30); });

  it('holds one event, says never to infer the IP, and has no trace or user', async () => {
    capture(new Error('for ada@example.edu'), true);
    await flush();
    expect(sent).toHaveLength(1);
    const [header, item, body] = sent[0].split('\n').map((line) => JSON.parse(line));
    expect(item.type).toBe('event');
    expect(header).not.toHaveProperty('trace');
    expect(body.sdk.settings).toEqual({ infer_ip: 'never' });
    expect(value(body)).toBe('for [email]');
    for (const key of ['user', 'extra', 'contexts']) expect(body).not.toHaveProperty(key);
  });

  it('carries the failed request it was captured with', async () => {
    const error = new ApiError(500, 'BOOM', 'server said ada', false);
    reportRequestFailure(error, { method: 'GET', url: '/api/matches', status: 500, code: 'BOOM' });
    capture(error, true);
    capture(new ApiError(404, 'HTTP_404', 'server said ada', false), false);
    await flush();
    expect(sent).toHaveLength(1);
    expect(JSON.parse(sent[0].split('\n')[2])).toMatchObject({ tags: { route: '/api/matches', status: '500' } });
  });

  it('sends nothing for ResizeObserver noise or an error inside an extension', async () => {
    capture(new Error('ResizeObserver loop limit exceeded'), false);
    const extension = new Error('ext');
    extension.stack = 'Error: ext\n    at f (chrome-extension://abcdef/inject.js:1:2)';
    capture(extension, false);
    await flush();
    expect(sent).toEqual([]);
  });
});
