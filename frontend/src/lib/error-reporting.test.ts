import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { RequestFailure } from './error-reporting';
import type { TargetResumeExportRequest } from './target-resume-export-protocol';
import type { ProfileData } from './types';

const { capture, startClient } = vi.hoisted(() => {
  const captureMock = vi.fn();
  return { capture: captureMock, startClient: vi.fn(() => captureMock) };
});
vi.mock('./error-reporting-client', () => ({ startClient }));

const DSN = 'https://k@o1.ingest.us.sentry.io/1';
const PROFILE: ProfileData = {
  institution: 'UIUC', college: 'Engineering', major: 'CS', grade: 'Junior',
  is_international: false, research_interests: 'sensors', skills: [], coursework: [],
};

async function load(dsn: string = DSN) {
  vi.resetModules();
  vi.stubEnv('NEXT_PUBLIC_SENTRY_DSN', dsn);
  return import('./error-reporting');
}
const settle = () => vi.waitFor(() => expect(startClient).toHaveBeenCalled());
const answer = (status: number, detail?: unknown) =>
  new Response(JSON.stringify({ detail }), { status, headers: { 'content-type': 'application/json' } });

beforeEach(() => { capture.mockReset(); startClient.mockReset(); startClient.mockReturnValue(capture); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllEnvs(); vi.unstubAllGlobals(); vi.restoreAllMocks(); });

describe('the switch', () => {
  it('does nothing at all without a DSN', async () => {
    const listen = vi.spyOn(window, 'addEventListener');
    const reporting = await load('');
    reporting.startErrorReporting();
    reporting.reportError(new Error('x'));
    reporting.reportRequestFailure(new Error('x'), { method: 'GET', url: '/api/x', status: 500, code: 'X' });
    await new Promise((resolve) => { setTimeout(resolve, 20); });
    expect(listen).not.toHaveBeenCalled();
    expect(startClient).not.toHaveBeenCalled();
  });

  it('keeps errors thrown before the SDK is ready, then hands over the listening', async () => {
    const drop = vi.spyOn(window, 'removeEventListener');
    vi.spyOn(document, 'readyState', 'get').mockReturnValue('loading');
    (await load()).startErrorReporting();
    expect(startClient).not.toHaveBeenCalled();
    const early = new Error('early');
    window.dispatchEvent(new ErrorEvent('error', { error: early }));
    await settle();
    expect(startClient).toHaveBeenCalledWith(DSN);
    expect(capture.mock.calls).toEqual([[early, false]]);
    expect(drop.mock.calls.map(([type]) => type)).toEqual(['error', 'unhandledrejection']);
  });

  it('stays silent when the SDK does not start or throws', async () => {
    startClient.mockImplementation(() => { throw new Error('blocked'); });
    const broken = await load();
    expect(() => broken.reportError(new Error('a'))).not.toThrow();
    await settle();

    startClient.mockReset(); startClient.mockReturnValue(capture);
    capture.mockImplementation(() => { throw new Error('sdk'); });
    const throwing = await load();
    throwing.reportError(new Error('a'));
    await settle();
    expect(() => throwing.reportError(new Error('b'))).not.toThrow();
  });
});

describe('isFault', () => {
  const fault = async (failure: Partial<RequestFailure>) =>
    (await load()).isFault({ status: 503, code: 'HTTP_503', ...failure });

  it.each([[0, true], [408, true], [500, true], [502, true], [504, true], [400, false], [401, false], [404, false], [429, false], [200, false]])(
    'status %i -> %s', async (status, expected) => { expect(await fault({ status })).toBe(expected); });

  it('leaves out a visitor who is offline', async () => {
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    expect(await fault({ status: 0 })).toBe(false);
  });

  it.each(['MATCH_BUSY', 'request_lane_full', 'export_overloaded', 'material_busy', 'material_not_configured'])(
    'leaves out the 503 code %s', async (code) => { expect(await fault({ code })).toBe(false); });
  it.each(['MATCH_DATA_UNAVAILABLE', 'private_target_unavailable', 'material_unavailable', 'HTTP_503'])(
    'reports the 503 code %s', async (code) => { expect(await fault({ code })).toBe(true); });
  it.each([
    ['import_url', 'URL import is busy', false], ['import_url', 'URL import timed out', true],
    ['roadmap', 'Roadmap service is busy', false], ['roadmap', 'Roadmap service timed out', true],
    ['cold_email', 'Email variants timed out', true], ['push', 'Push not configured', false],
  ])('%s says "%s": fault %s', async (route, detail, expected) => {
    expect(readFileSync(`${process.cwd()}/../backend/routes/${route}.py`, 'utf8')).toContain(detail);
    expect(await fault({ detail })).toBe(expected);
  });

  it('uses the words the backend uses', async () => {
    const words = 'busy|overloaded|lane_full|not.configured|disabled|paused';
    expect(readFileSync(`${process.cwd()}/src/lib/error-reporting.ts`, 'utf8')).toContain(`/${words}/i`);
    expect(readFileSync(`${process.cwd()}/../backend/lib/observability.py`, 'utf8')).toContain(`r"${words}"`);
  });
});

describe('failed requests through api.ts', () => {
  beforeEach(() => {
    vi.doMock('./supabase', () => ({ getRevealAccessToken: async () => null, refreshRevealAccessToken: async () => null }));
  });
  afterEach(() => { vi.doUnmock('./supabase'); });

  async function call(respond: () => Promise<Response>, run: (api: typeof import('./api')) => Promise<unknown>) {
    const reporting = await load();
    vi.stubGlobal('fetch', vi.fn(respond));
    const error = await run(await import('./api')).then(() => undefined, (thrown: unknown) => thrown);
    return { failure: reporting.requestFailureOf(error), error, reporting };
  }

  it('reports the last failure once, with the route', async () => {
    const { failure, error } = await call(async () => answer(500, { code: 'BOOM', message: 'secret' }), (api) => api.getStats());
    await vi.waitFor(() => expect(capture).toHaveBeenCalledTimes(1));
    expect(capture).toHaveBeenCalledWith(error, true);
    expect(failure).toMatchObject({ method: 'GET', status: 500, code: 'BOOM' });
    expect(failure?.url).toMatch(/\/opportunities\/stats\/summary$/);
  });

  it.each([[1, 0], [3, 1]])('after %i failed attempts of a retried request there are %i reports', async (failing, reports) => {
    let calls = 0;
    await call(
      async () => {
        calls += 1;
        return calls <= failing
          ? new Response(JSON.stringify({ detail: { code: 'DOWN', retryable: true } }), { status: 503, headers: { 'content-type': 'application/json', 'retry-after': '0' } })
          : answer(200);
      },
      (api) => api.getMatches(PROFILE),
    );
    await new Promise((resolve) => { setTimeout(resolve, 20); });
    expect(calls).toBe(failing === 1 ? 2 : 3);
    expect(capture).toHaveBeenCalledTimes(reports);
  });

  it('reports the contact page deadline as our timeout, and nothing when the page cancels', async () => {
    const { requestFailureOf } = await load();
    const { getOpportunityById } = await import('./api');
    vi.stubGlobal('fetch', vi.fn(() => new Promise<Response>(() => {})));
    vi.useFakeTimers();
    const failure = (signal?: AbortSignal) => getOpportunityById('a-1', { signal }).catch(requestFailureOf);
    const timedOut = failure();
    await vi.advanceTimersByTimeAsync(31_000);
    expect(await timedOut).toMatchObject({ status: 408, code: 'CONTACT_REVEAL_TIMEOUT' });
    const controller = new AbortController();
    const cancelled = failure(controller.signal);
    controller.abort();
    expect(await cancelled).toBeUndefined();
  });

  it.each([404, 429])('does not report a %i', async (status) => {
    const { failure } = await call(async () => answer(status, 'no'), (api) => api.getStats());
    expect(failure).toBeUndefined();
  });

  it('waits before it reports a lost connection, and drops it when the network went away', async () => {
    const lost = async () => { throw new TypeError('Failed to fetch'); };
    vi.useFakeTimers();
    const first = await call(lost, (api) => api.getStats());
    expect(first.failure).toMatchObject({ status: 0, code: 'NETWORK_ERROR' });
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
    await vi.advanceTimersByTimeAsync(1500);
    expect(capture).not.toHaveBeenCalled();
    expect(startClient).not.toHaveBeenCalled();
    vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(true);
    await call(lost, (api) => api.getStats());
    await vi.advanceTimersByTimeAsync(1500);
    vi.useRealTimers();
    await vi.waitFor(() => expect(capture).toHaveBeenCalledTimes(1));
  });
});

describe('failures the backend cannot see', () => {
  const OWNER = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa';
  const lost = async (): Promise<Response> => { throw new TypeError('Failed to fetch'); };
  const badGateway = async () => new Response('<html>Bad gateway</html>', { status: 502 });
  const stream = (text: string, type = 'text/event-stream') => async () => new Response(text, { headers: { 'content-type': type } });
  beforeEach(() => {
    vi.doMock('./supabase', () => ({
      getRevealAccessToken: async () => null, refreshRevealAccessToken: async () => null,
      getAuthState: async () => ({ user: { id: OWNER }, session: { user: { id: OWNER }, access_token: 't' }, isAnonymous: false }),
    }));
  });
  afterEach(() => { vi.doUnmock('./supabase'); });
  const email = async () => (await import('./api')).generateColdEmailStream(PROFILE, 'a-1');
  const chat = async () => (await import('./api')).chatWithOpportunity('a-1', 'hi', [], null, undefined, () => {});
  const target = async () => (await import('./writing-target')).readWritingTarget('a-1');
  const materials = async () => {
    const { setupOwner, scope } = await import('./application-material.test-utils');
    return (await import('./application-material-api')).getApplicationMaterials(scope, { owner: await setupOwner() });
  };
  const exported = async () => {
    const { setupOwner } = await import('./application-material.test-utils');
    return (await import('./target-resume-export-api')).fetchTargetResumeExport(
      { format: 'pdf' } as TargetResumeExportRequest, { owner: await setupOwner() });
  };

  const imports = async () => {
    const { setupOwner } = await import('./application-material.test-utils');
    return (await import('./private-import-target-api')).listPrivateImportTargets({ owner: await setupOwner() });
  };
  const stats = async () => (await import('./api')).getStats();
  const dropped = async () => new Response(new ReadableStream({
    start(body) { body.enqueue(new TextEncoder().encode('data: {"stage":"drafting"}\n\n')); },
    pull(body) { body.error(new TypeError('network error')); },
  }), { headers: { 'content-type': 'text/event-stream' } });

  it.each<[string, () => Promise<unknown>, () => Promise<Response>, string, number, string]>([
    ['an email stream that ends early', email, stream('data: {"stage":"drafting"}\n\n'), '/api/cold-email/stream', 0, 'invalid_response'],
    ['an email answer that is a web page', email, stream('<html>', 'text/html'), '/api/cold-email/stream', 0, 'invalid_response'],
    ['an email stream that loses its connection', email, dropped, '/api/cold-email/stream', 0, 'network_error'],
    ['a chat stream that ends before any data', chat, stream(''), '/api/opportunities/a-1/chat', 0, 'STREAM_INTERRUPTED'],
    ['a résumé export the gateway refused', exported, badGateway, '/api/resume/full-target/export', 502, 'HTTP_502'],
    ['a résumé export that lost its connection', exported, lost, '/api/resume/full-target/export', 0, 'NETWORK_ERROR'],
    ['an opportunity check the gateway refused', target, badGateway, '/api/opportunities/a-1', 502, 'HTTP_502'],
    ['an opportunity check that lost its connection', target, lost, '/api/opportunities/a-1', 0, 'NETWORK_ERROR'],
    ['a material list the gateway refused', materials, badGateway, '/api/application-materials', 502, 'HTTP_502'],
    ['a material list that lost its connection', materials, lost, '/api/application-materials', 0, 'NETWORK_ERROR'],
    ['a private import list the gateway refused', imports, badGateway, '/api/private-import-targets', 502, 'HTTP_502'],
    ['an answer that is cut off', stats, stream('{"cut', 'application/json'), '/api/opportunities/stats/summary', 0, 'INVALID_RESPONSE'],
  ])('reports %s, once', async (_name, run, respond, path, status, code) => {
    const { requestFailureOf } = await load();
    vi.stubGlobal('fetch', vi.fn(respond));
    await expect(run()).rejects.toThrow();
    await vi.waitFor(() => expect(capture).toHaveBeenCalledTimes(1), 3000);
    const failure = requestFailureOf(capture.mock.calls[0][0]);
    expect(failure).toMatchObject({ status, code });
    expect(failure?.url.split('?')[0]).toBe(path);
  });

  it.each<[string, () => Promise<unknown>, string, string]>([
    ['an email', email, '/api/cold-email/stream', 'timeout'],
    ['a résumé export', exported, '/api/resume/full-target/export', 'REQUEST_TIMEOUT'],
    ['an opportunity check', target, '/api/opportunities/a-1', 'REQUEST_TIMEOUT'],
    ['a material list', materials, '/api/application-materials', 'REQUEST_TIMEOUT'],
    ['a private import list', imports, '/api/private-import-targets', 'REQUEST_TIMEOUT'],
  ])('reports the deadline we put on %s, once', async (_name, run, path, code) => {
    const { requestFailureOf } = await load();
    const hang = vi.fn((_url: string, init: RequestInit) => new Promise((_resolve, reject) => {
      init.signal?.addEventListener('abort', () => reject(init.signal?.reason));
    }));
    vi.stubGlobal('fetch', hang);
    const realTimeout = globalThis.setTimeout;
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    try {
      const outcome = run().then(() => 'answered', () => 'failed');
      while (!hang.mock.calls.length) await new Promise((resolve) => { realTimeout(resolve, 5); });
      await vi.advanceTimersByTimeAsync(200_000); // the longest is the email's 195 s
      expect(await outcome).toBe('failed');
    } finally { vi.useRealTimers(); }
    expect(capture).toHaveBeenCalledTimes(1);
    const failure = requestFailureOf(capture.mock.calls[0][0]);
    expect(failure).toMatchObject({ status: 408, code });
    expect(failure?.url.split('?')[0]).toBe(path);
  });
});

describe('reportedFetch', () => {
  it('returns the response unread and reports a 5xx by its code', async () => {
    const reporting = await load();
    vi.stubGlobal('fetch', vi.fn(async () => answer(503, { code: 'private_target_unavailable' })));
    const response = await reporting.reportedFetch('/api/private-import-targets', { method: 'POST' });
    expect(await response.json()).toEqual({ detail: { code: 'private_target_unavailable' } });
    await vi.waitFor(() => expect(capture).toHaveBeenCalledTimes(1));
    expect(reporting.requestFailureOf(capture.mock.calls[0][0])).toMatchObject({ method: 'POST', status: 503, code: 'private_target_unavailable' });
  });

  it('is quiet about an abort, and about an attempt that will be repeated', async () => {
    const reporting = await load();
    const controller = new AbortController();
    vi.stubGlobal('fetch', vi.fn(async () => { throw new DOMException('gone', 'AbortError'); }));
    controller.abort();
    const error: unknown = await reporting.reportedFetch('/x', { signal: controller.signal }).catch((thrown: unknown) => thrown);
    expect(reporting.requestFailureOf(error)).toBeUndefined();
    vi.stubGlobal('fetch', vi.fn(async () => answer(503)));
    await reporting.reportedFetch('/x', undefined, () => true);
    await new Promise((resolve) => { setTimeout(resolve, 20); });
    expect(capture).not.toHaveBeenCalled();
  });
});

describe('Supabase requests', () => {
  const base = 'https://db.test';
  async function client() {
    const reporting = await load();
    const createClient = vi.fn((..._args: unknown[]) => ({ auth: { onAuthStateChange: vi.fn(), getSession: vi.fn(async () => ({ data: { session: null } })) } }));
    vi.doMock('@supabase/supabase-js', () => ({ createClient }));
    await import('./supabase');
    const { fetch: send } = (createClient.mock.calls[0][2] as { global: { fetch: typeof fetch } }).global;
    return { send, failures: () => capture.mock.calls.map(([error]) => reporting.requestFailureOf(error)) };
  }
  afterEach(() => { vi.doUnmock('@supabase/supabase-js'); });

  it('reports the last failed read of a page, and no write, retry or saved search', async () => {
    const { send, failures } = await client();
    vi.stubGlobal('fetch', vi.fn(async () => answer(503)));
    await send(`${base}/rest/v1/favorites?device_id=eq.1`, { method: 'GET' });
    await send(`${base}/rest/v1/favorites`, { method: 'POST' });
    await send(`${base}/rest/v1/saved_searches`, { method: 'GET' });
    await send(`${base}/auth/v1/user`, { method: 'GET' });
    await send(`${base}/rest/v1/favorites`, { method: 'GET', headers: { 'X-Retry-Count': '3' } });
    await vi.waitFor(() => expect(capture).toHaveBeenCalledTimes(1));
    expect(failures()).toMatchObject([{ url: `${base}/rest/v1/favorites`, status: 503 }]);
  });

  // Without a session the pages show "Couldn't load" and send none of their reads.
  it('reports a failed sign-in or session refresh, but not a connection lost during a refresh', async () => {
    const { send, failures } = await client();
    const [signup, refresh] = [`${base}/auth/v1/signup`, `${base}/auth/v1/token?grant_type=refresh_token`];
    for (const [status, url] of [[503, signup], [429, `${base}/auth/v1/otp`], [503, refresh]] as const) {
      vi.stubGlobal('fetch', vi.fn(async () => answer(status)));
      await send(url, { method: 'POST' });
    }
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
    await expect(send(refresh, { method: 'POST' })).rejects.toThrow();
    await expect(send(signup, { method: 'POST' })).rejects.toThrow();
    await vi.waitFor(() => expect(capture).toHaveBeenCalledTimes(3), 3000);
    expect(failures()).toMatchObject([
      { method: 'POST', url: signup, status: 503 }, { url: refresh, status: 503 }, { url: signup, status: 0 },
    ]);
  });
});
