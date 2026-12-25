import { readdirSync, readFileSync } from 'node:fs';
import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { input, scope, tombstone, wire } from './application-material.test-utils';
import type { RequestFailure } from './error-reporting';
import { TARGET_RESUME_EXPORT_HEADERS as EXPORT, TARGET_RESUME_EXPORT_MIME, TARGET_RESUME_EXPORT_TEMPLATE,
  type TargetResumeExportRequest } from './target-resume-export-protocol';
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

  it.each(['MATCH_BUSY', 'request_lane_full', 'export_overloaded', 'material_busy', 'material_not_configured', 'PAYMENT_NOT_OPEN'])(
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
    const words = 'busy|overloaded|lane_full|not.configured|payment_not_open|disabled|paused';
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
  const target = async (signal?: AbortSignal) => (await import('./writing-target')).readWritingTarget('a-1', { signal });
  const materials = async (signal?: AbortSignal) => {
    const { setupOwner, scope } = await import('./application-material.test-utils');
    return (await import('./application-material-api')).getApplicationMaterials(scope, { owner: await setupOwner(), signal });
  };
  const exported = async (signal?: AbortSignal) => {
    const { setupOwner } = await import('./application-material.test-utils');
    return (await import('./target-resume-export-api')).fetchTargetResumeExport(
      { format: 'pdf', request_id: 'r', document_signature: 'd', export_signature: 'e', projection: { locale: 'en' } } as TargetResumeExportRequest,
      { owner: await setupOwner(), signal });
  };

  const imports = async (signal?: AbortSignal) => {
    const { setupOwner } = await import('./application-material.test-utils');
    return (await import('./private-import-target-api')).listPrivateImportTargets({ owner: await setupOwner(), signal });
  };
  const stats = async () => (await import('./api')).getStats();
  const dropped = async () => new Response(new ReadableStream({
    start(body) { body.enqueue(new TextEncoder().encode('data: {"stage":"drafting"}\n\n')); },
    pull(body) { body.error(new TypeError('network error')); },
  }), { headers: { 'content-type': 'text/event-stream' } });

  const hang = (signal?: AbortSignal) => new Promise<Response>((_resolve, reject) => {
    signal?.addEventListener('abort', () => reject(signal.reason));
  });
  /** The first part of an answer, then whatever `then` does. */
  const partly = (headers: Record<string, string>, then: (body: ReadableStreamDefaultController) => void, status = 200): Respond => async (signal) =>
    new Response(new ReadableStream({
      start(body) {
        body.enqueue(new TextEncoder().encode('{"a":'));
        signal?.addEventListener('abort', () => body.error(signal.reason));
      },
      pull: then,
    }), { headers, status });
  const JSON_HEADERS = { 'content-type': 'application/json' };
  const PDF_HEADERS = { 'content-type': TARGET_RESUME_EXPORT_MIME.pdf, [EXPORT.request]: 'r', [EXPORT.document]: 'd',
    [EXPORT.projection]: 'e', [EXPORT.template]: TARGET_RESUME_EXPORT_TEMPLATE };

  type Respond = (signal?: AbortSignal) => Promise<Response>;
  /** Starts something that makes a request and fails, waits until it has, and gives the reports. */
  async function reportsOf(respond: Respond, start: (visitor: AbortSignal) => () => unknown, { leaves = false, elapse = 200_000 } = {}) {
    const { requestFailureOf } = await load();
    const send = vi.fn((_url: string, init?: RequestInit) => respond(init?.signal ?? undefined));
    vi.stubGlobal('fetch', send);
    const realTimeout = globalThis.setTimeout;
    const pause = (ms: number) => act(() => new Promise<void>((resolve) => { realTimeout(resolve, ms); }));
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const visitor = new AbortController();
    const outcome = start(visitor.signal);
    for (let i = 0; i < 400 && !send.mock.calls.length; i += 1) await pause(5);
    expect(send).toHaveBeenCalled();
    await pause(30); // a body arrives in real time
    if (leaves) visitor.abort();
    // The longest deadline is the email's 195 s; a lost connection waits another second.
    await act(() => vi.advanceTimersByTimeAsync(elapse));
    await pause(5);
    await act(() => vi.advanceTimersByTimeAsync(1_000));
    expect(await outcome()).toBe('failed');
    return capture.mock.calls.map(([error]) => requestFailureOf(error))
      .map((failure) => failure && [failure.url.split('?')[0], failure.status, failure.code]);
  }
  const calling = (run: (signal?: AbortSignal) => Promise<unknown>) => (visitor: AbortSignal) => {
    const outcome = run(visitor).then(() => 'answered', () => 'failed');
    return () => outcome;
  };

  it.each<[string, () => Promise<unknown>, Respond, string, number, string]>([
    ['an email stream that ends early', email, stream('data: {"stage":"drafting"}\n\n'), '/api/cold-email/stream', 0, 'invalid_response'],
    ['an email answer that is a web page', email, stream('<html>', 'text/html'), '/api/cold-email/stream', 0, 'invalid_response'],
    ['an email stream that loses its connection', email, dropped, '/api/cold-email/stream', 0, 'network_error'],
    ['an email that takes too long', email, hang, '/api/cold-email/stream', 408, 'timeout'],
    ['a chat stream that ends before any data', chat, stream(''), '/api/opportunities/a-1/chat', 0, 'STREAM_INTERRUPTED'],
    ['an answer that is cut off', stats, stream('{"cut', 'application/json'), '/api/opportunities/stats/summary', 0, 'INVALID_RESPONSE'],
  ])('reports %s, once', async (_name, run, respond, path, status, code) => {
    expect(await reportsOf(respond, calling(run))).toEqual([[path, status, code]]);
  });

  describe.each<[string, (signal?: AbortSignal) => Promise<unknown>, string, Record<string, string>]>([
    ['a résumé export', exported, '/api/resume/full-target/export', PDF_HEADERS],
    ['an opportunity check', target, '/api/opportunities/a-1', JSON_HEADERS],
    ['a material list', materials, '/api/application-materials', JSON_HEADERS],
    ['a private import list', imports, '/api/private-import-targets', JSON_HEADERS],
  ])('%s', (_name, run, path, headers) => {
    it.each<[string, Respond, number, string]>([
      ['is refused by the gateway', badGateway, 502, 'HTTP_502'],
      ['loses its connection', lost, 0, 'NETWORK_ERROR'],
      ['gets no answer in time', hang, 408, 'REQUEST_TIMEOUT'],
      ['gets the headers and no more in time', partly(headers, () => {}), 408, 'REQUEST_TIMEOUT'],
      ['fails, and its answer never ends', partly(JSON_HEADERS, () => {}, 503), 503, 'HTTP_503'],
      ['breaks off after the headers', partly(headers, (body) => body.error(new TypeError('network error'))), 0, 'INVALID_RESPONSE'],
      ['is answered with a web page', stream('<html>', 'text/html'), 0, 'INVALID_RESPONSE'],
    ])('is reported once when it %s', async (_what, respond, status, code) => {
      expect(await reportsOf(respond, calling(run))).toEqual([[path, status, code]]);
    });

    it.each<[string, Respond, boolean]>([
      ['the server is busy', async () => answer(503, { code: 'material_busy' }), false],
      ['it is turned away with a web page', async () => new Response('<html>', { status: 403, headers: { 'content-type': 'text/html' } }), false],
      ['the visitor leaves before an answer', hang, true],
      ['the visitor leaves while it is read', partly(headers, () => {}), true],
    ])('is not reported when %s', async (_what, respond, leaves) => {
      expect(await reportsOf(respond, calling(run), { leaves })).toEqual([]);
    });
  });

  // What still hangs is the visitor's own machine: a file that cannot be read, a lock that another tab holds.
  it.each<[string, Respond, () => Promise<unknown>]>([
    ['file is read', async () => Response.json({ version: 1, record: wire() }), async () => {
      const { file, setupOwner } = await import('./application-material.test-utils');
      const stuck = Object.assign(file(), { arrayBuffer: () => new Promise<never>(() => {}) });
      return (await import('./application-material-api')).uploadApplicationMaterial({ scope, input: input() }, stuck, { owner: await setupOwner() });
    }],
    ['deletion is noted', async () => {
      vi.spyOn(navigator.locks, 'request').mockReturnValue(new Promise<never>(() => {}));
      return Response.json({ version: 1, record: wire(tombstone) });
    }, async () => {
      const { setupOwner } = await import('./application-material.test-utils');
      return (await import('./application-material-api')).deleteApplicationMaterial(scope, input(), { owner: await setupOwner() });
    }],
  ])('does not blame a material request that was answered before the %s', async (_what, respond, run) => {
    expect(await reportsOf(respond, calling(run))).toEqual([]);
  });

  // Any other abort reads as the visitor's, so a deadline without timeOut goes unreported.
  it('every deadline on a request calls timeOut', () => {
    const root = `${process.cwd()}/src`;
    const callback = (rest: string) => {
      let depth = 1; let end = 0;
      for (; depth && end < rest.length; end += 1) depth += rest[end] === '(' ? 1 : rest[end] === ')' ? -1 : 0;
      return rest.slice(0, end);
    };
    const silent = readdirSync(root, { recursive: true, encoding: 'utf8' })
      .filter((file) => /\.tsx?$/.test(file) && !/\.test\.|test-utils/.test(file))
      .filter((file) => readFileSync(`${root}/${file}`, 'utf8').split('setTimeout(').slice(1).some((rest) => callback(rest).includes('.abort()')));
    expect(silent.sort()).toEqual([
      'lib/api-server.ts', // on the server
      'lib/api.ts', // reports its own; nobody waits for the call that wakes the backend
      'lib/cold-email-draft.ts', 'lib/custom-imports.ts', // these wait for a lock
      'lib/pdf-resources.ts', // static files
    ]);
  });

  // These screens give up before the reader under them does.
  const SAVED = 'private-import:deadbeef-aaaa-4bbb-8ccc-ddddeeeeffff';
  it.each([
    ['an opportunity', async () => (await import('./use-writing-target')).useWritingTarget, 'a-1', '/api/opportunities/a-1'],
    ['a saved import for an email', async () => (await import('./use-private-email-target')).usePrivateEmailTarget, SAVED, '/api/private-import-targets/'],
    ['a saved import for a résumé', async () => (await import('./use-private-resume-target')).usePrivateResumeTarget, SAVED, '/api/private-import-targets/'],
  ] as const)('reports a screen that gives up on %s', async (_name, read, id, path) => {
    const reports = await reportsOf(hang, () => {
      let status = () => 'not mounted';
      void (async () => {
        const { setupOwner } = await import('./application-material.test-utils'); await setupOwner();
        const use: (enabled: boolean, target: string) => { status: string } = await read();
        const { result } = renderHook(() => use(true, id));
        status = () => result.current.status;
      })();
      return () => status();
    }, { elapse: 16_000 });
    expect(reports).toEqual([[expect.stringContaining(path), 408, 'REQUEST_TIMEOUT']]);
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

describe('timeOut', () => {
  const never = new Promise<never>(() => {});
  const [SIGNUP, REFRESH] = ['https://db.test/auth/v1/signup', 'https://db.test/auth/v1/token?grant_type=refresh_token'];
  const FILES = 'https://db.test/storage/v1/object/attachments';
  type Reporting = typeof import('./error-reporting');
  const reports = ({ requestFailureOf }: Reporting) => capture.mock.calls
    .map(([error]) => requestFailureOf(error)).map((failure) => failure && [failure.url, failure.status]);
  const lost = async (): Promise<Response> => { throw new TypeError('Failed to fetch'); };
  const later = (outcome: () => Promise<Response>) => () => new Promise((resolve) => { setTimeout(resolve, 100); }).then(outcome);
  const pass = (ms: number) => { const now = Date.now() + ms; vi.spyOn(Date, 'now').mockReturnValue(now); };
  /** What is reported when the deadline of a signal passes, after `start` has used it. */
  async function reportsOf(start: (controller: AbortController, reporting: Reporting) => unknown) {
    const reporting = await load();
    const controller = new AbortController();
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    await start(controller, reporting);
    reporting.timeOut(controller);
    await vi.advanceTimersByTimeAsync(1_500); // a lost connection waits a second
    vi.useRealTimers();
    await new Promise((resolve) => { setTimeout(resolve, 20); });
    return reports(reporting);
  }
  /** Requests that take no signal, one after the other; the last may still be open. */
  const requests = (url: string, ...answers: (() => Promise<Response>)[]) => async (_controller: AbortController, { reportedFetch }: Reporting) => {
    for (const respond of answers) {
      vi.stubGlobal('fetch', vi.fn(respond));
      const request = reportedFetch(url, { method: 'POST' }, (status) => status === 0 && url === REFRESH).catch(() => {});
      await Promise.race([request, Promise.resolve().then(() => new Promise((resolve) => { setImmediate(resolve); }))]);
    }
  };

  it.each<[string, string, (() => Promise<Response>)[], number[]]>([
    ['a sign-in that hangs', SIGNUP, [() => never], [408]],
    ['a sign-in that is refused after it', SIGNUP, [later(async () => answer(504))], [408]],
    ['an upload that loses its connection after it', FILES, [later(lost)], [408]],
    ['a refresh that keeps losing its connection', REFRESH, [lost, lost], [408]],
    ['a refresh that had failed before it', REFRESH, [async () => answer(503)], [503]],
    ['a refresh that had failed before it and hangs now', REFRESH, [async () => answer(503), () => never], [503]],
    ['a second sign-in that hangs, after one that was refused', SIGNUP, [async () => answer(503), () => never], [503, 408]],
  ])('reports %s', async (_what, url, answers, statuses) => {
    expect(await reportsOf(requests(url, ...answers))).toEqual(statuses.map((status) => [url, status]));
  });

  it.each<[string, string, () => Promise<Response>, unknown[]]>([
    ['another request was answered since', 'https://db.test/rest/v1/favorites', async () => answer(200), []],
    ['a sign-in failed before it', SIGNUP, async () => answer(503), [[SIGNUP, 503]]],
  ])('reports a refresh that hangs when %s', async (_when, url, respond, before) => {
    expect(await reportsOf(async (controller, reporting) => {
      if (before.length) await requests(url, respond)(controller, reporting);
      await requests(REFRESH, () => never)(controller, reporting);
      if (!before.length) await requests(url, respond)(controller, reporting);
    })).toEqual([...before, [REFRESH, 408]]);
  });

  it.each<[string, [string, () => Promise<Response>][], unknown[]]>([
    ['an upload that hangs, though a refresh was answered since', [[FILES, () => never], [REFRESH, async () => answer(200)]], [[FILES, 408]]],
    ['an upload that hangs, though a sign-in was refused since', [[FILES, () => never], [SIGNUP, async () => answer(429)]], [[FILES, 408]]],
    ['an upload that hangs, though a sign-in lost its connection since', [[FILES, () => never], [SIGNUP, lost]], [[FILES, 408], [SIGNUP, 0]]],
    ['the later of two that hang', [[SIGNUP, () => never], [FILES, () => never]], [[FILES, 408]]],
    ['a sign-in that hangs, not the refresh that fails meanwhile', [[REFRESH, later(lost)], [SIGNUP, () => never]], [[SIGNUP, 408]]],
    ['a refresh that failed, though a sign-in was answered since', [[REFRESH, lost], [SIGNUP, async () => answer(200)]], [[REFRESH, 408]]],
  ])('is about %s', async (_what, started, expected) => {
    expect(await reportsOf(async (controller, reporting) => {
      for (const [url, respond] of started) await requests(url, respond)(controller, reporting);
      await vi.advanceTimersByTimeAsync(200);
    })).toEqual(expected);
  });

  it.each([['hangs', () => never], ['has failed', lost]])('is about an upload and a refresh that %s once each, however many deadlines pass', async (_how, respond) => {
    expect(await reportsOf(async (controller, reporting) => {
      await requests(REFRESH, respond)(controller, reporting);
      await requests(FILES, () => never)(controller, reporting);
      reporting.timeOut(new AbortController());
      reporting.timeOut(new AbortController());
    })).toEqual([[FILES, 408], [REFRESH, 408]]);
  });

  it('is about a refresh once, whatever was answered between its tries', async () => {
    const signIn = requests(SIGNUP, async () => answer(200));
    expect(await reportsOf(async (controller, reporting) => {
      await requests(REFRESH, later(lost))(controller, reporting);
      await signIn(controller, reporting);
      reporting.timeOut(new AbortController());
      await vi.advanceTimersByTimeAsync(200);
      await signIn(controller, reporting);
      await requests(REFRESH, async () => answer(503))(controller, reporting);
    })).toEqual([[REFRESH, 408]]);
  });

  it.each([
    ['the same request 30 seconds later', 30_000, [503]],
    ['another one an hour later', 3_600_000, [503, 408]],
  ])('takes a refresh for %s', async (_what, afterwards, statuses) => {
    expect(await reportsOf(async (controller, reporting) => {
      await requests(REFRESH, async () => answer(503))(controller, reporting);
      pass(afterwards);
      await requests(REFRESH, () => never)(controller, reporting);
    })).toEqual(statuses.map((status) => [REFRESH, status]));
  });

  it('counts the minute from the end of a try, however long it hung', async () => {
    expect(await reportsOf(async (controller, reporting) => {
      await requests(REFRESH, async () => answer(503))(controller, reporting);
      await requests(REFRESH, later(lost))(controller, reporting);
      pass(120_000);
      await vi.advanceTimersByTimeAsync(200);
      await requests(REFRESH, async () => answer(504))(controller, reporting);
    })).toEqual([[REFRESH, 503]]);
  });

  it.each<[string, string, (() => Promise<Response>)[], unknown[]]>([
    ['leaves a refresh to be reported', REFRESH, [lost, async () => answer(503)], [[REFRESH, 503]]],
    ['is the last word on an upload', FILES, [later(lost)], []],
  ])('%s when it passed offline', async (_what, url, [first, ...next], expected) => {
    expect(await reportsOf(async (controller, reporting) => {
      const online = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
      await requests(url, first)(controller, reporting);
      reporting.timeOut(new AbortController());
      online.mockReturnValue(true);
      await vi.advanceTimersByTimeAsync(200);
      await requests(url, ...next)(controller, reporting);
    })).toEqual(expected);
  });

  it('is about sign-in again after one that was about something else', async () => {
    expect(await reportsOf(async (controller, reporting) => {
      const earlier = new AbortController();
      vi.stubGlobal('fetch', vi.fn(() => never));
      void reporting.reportedFetch('/api/x', { signal: earlier.signal });
      reporting.timeOut(earlier);
      await requests(SIGNUP, () => never)(controller, reporting);
    })).toEqual([['/api/x', 408], [SIGNUP, 408]]);
  });

  it.each<[string, (controller: AbortController, reporting: Reporting) => unknown]>([
    ['nothing is open', () => {}],
    ['sign-in has answered', requests(SIGNUP, async () => answer(200))],
    ['sign-in has refused', requests(SIGNUP, async () => answer(429))],
    ['a refresh has answered after one that failed', requests(REFRESH, lost, async () => answer(200))],
    ['a refresh failed an hour ago, and a sign-in has answered since', async (controller, reporting) => {
      await requests(REFRESH, lost)(controller, reporting);
      pass(3_600_000);
      await requests(SIGNUP, async () => answer(200))(controller, reporting);
    }],
    ['a request is open that no deadline waits for', requests('https://db.test/rest/v1/favorites', () => never)],
    ['the visitor has left', async (controller, reporting) => { await requests(SIGNUP, () => never)(controller, reporting); controller.abort(); }],
    ['the visitor is offline', async (controller, reporting) => {
      vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false);
      await requests(SIGNUP, () => never)(controller, reporting);
    }],
  ])('reports nothing when %s', async (_when, start) => {
    expect(await reportsOf(start)).toEqual([]);
  });

  it.each<[string, () => Promise<Response>, number]>([
    ['hangs', () => never, 408],
    ['was answered with a 500', async () => answer(500), 500],
    ['lost its connection', lost, 0],
    ['was cut off', async () => new Response('{"a":'), 0],
  ])('is about the request on its own signal when that %s, and about no other', async (_how, respond, status) => {
    expect(await reportsOf(async (controller, reporting) => {
      const { signal } = controller;
      await requests(SIGNUP, () => never)(controller, reporting);
      vi.stubGlobal('fetch', vi.fn(respond));
      const read = reporting.reportedFetch('/api/x', { signal }).then((response) => response.json());
      const failed = read.catch((error: unknown) => reporting.reportUnfinished(signal, error));
      if (status !== 408) await failed;
    })).toEqual([['/api/x', status]]);
  });

  it('does not blame the request that was answered before the one that hangs, or before a lock', async () => {
    const reporting = await load();
    vi.stubGlobal('fetch', vi.fn(async () => answer(200)));
    const { setupOwner } = await import('./application-material.test-utils');
    const { ATTACHMENT_REQUEST_TIMEOUT_MS, runAttachmentRequest } = await import('./attachment-request');
    const { awaitProfileRead } = await import('./profile-read-abort');
    const token = await setupOwner();
    const controller = new AbortController();
    const { signal } = controller;
    await awaitProfileRead(reporting.reportedFetch('/profiles', { signal }), signal);
    const locked = awaitProfileRead(never, signal);
    reporting.timeOut(controller);
    await expect(locked).rejects.toThrow();

    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    const deleted = runAttachmentRequest(token, {}, async ({ signal: attachment, wait }) => {
      await wait(reporting.reportedFetch('/list', { signal: attachment }));
      vi.stubGlobal('fetch', vi.fn(() => never));
      await wait(reporting.reportedFetch(FILES, { method: 'DELETE' }));
    });
    const [, reason] = await Promise.all([vi.advanceTimersByTimeAsync(ATTACHMENT_REQUEST_TIMEOUT_MS), deleted.catch((error: unknown) => error)]);
    expect(reason).toMatchObject({ code: 'timeout' });
    vi.useRealTimers();
    await vi.waitFor(() => expect(reports(reporting)).toEqual([[FILES, 408]]));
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

  it('reports a failed write, and a read once it has no attempts left', async () => {
    const { send, failures } = await client();
    vi.stubGlobal('fetch', vi.fn(async () => answer(503)));
    const last = { 'X-Retry-Count': '3' };
    for (const [path, method, headers] of [
      ['/rest/v1/favorites?device_id=eq.1', 'GET', {}], ['/rest/v1/favorites?select=id', 'HEAD', {}],
      ['/rest/v1/saved_searches', 'GET', last], ['/rest/v1/analytics_events', 'POST', {}],
    ] as const) await send(base + path, { method, headers });
    await new Promise((resolve) => { setTimeout(resolve, 20); });
    expect(capture).not.toHaveBeenCalled();
    const reported = [
      ['/rest/v1/favorites', 'GET', last], ['/rest/v1/profiles', 'HEAD', last], ['/rest/v1/favorites', 'POST', {}], ['/rest/v1/saved_searches', 'POST', {}],
      ['/rest/v1/rpc/read_renovation', 'POST', {}], ['/storage/v1/object/attachments/a.pdf', 'GET', {}],
    ] as const;
    for (const [path, method, headers] of reported) await send(base + path, { method, headers });
    await vi.waitFor(() => expect(capture).toHaveBeenCalledTimes(reported.length));
    expect(failures().map((failure) => [failure?.url, failure?.method, failure?.status])).toEqual(
      reported.map(([path, method]) => [base + path, method, 503]));
  });

  it('reports a read that our deadline cut short once, however many attempts it took', async () => {
    const { send, failures } = await client();
    const { timeOut } = await import('./error-reporting');
    vi.stubGlobal('fetch', vi.fn((_url: string, init: RequestInit) => new Promise((_resolve, reject) => {
      if (init.signal?.aborted) reject(init.signal.reason);
      init.signal?.addEventListener('abort', () => reject(init.signal?.reason));
    })).mockImplementationOnce(async () => answer(503)));
    const controller = new AbortController();
    const attempt = (count: string) => send(`${base}/rest/v1/profiles`, { method: 'GET', signal: controller.signal, headers: { 'X-Retry-Count': count } });
    await attempt('0');
    const second = attempt('1');
    timeOut(controller);
    await expect(second).rejects.toThrow();
    for (const count of ['2', '3']) await expect(attempt(count)).rejects.toThrow();
    expect(failures()).toMatchObject([{ url: `${base}/rest/v1/profiles`, status: 408, code: 'REQUEST_TIMEOUT' }]);
  });

  // PostgREST answers both with a 5xx, but after a refusal the page says what is wrong.
  it('leaves out what our own SQL refuses, and names a fault by its code', async () => {
    const { send, failures } = await client();
    const respond = async (status: number, code: string, message: string) => {
      vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ code, message, details: null, hint: null }), { status })));
      await send(`${base}/rest/v1/rpc/append_outcome_note`, { method: 'POST' });
    };
    const migrations = `${process.cwd()}/../supabase/migrations`;
    const refusals = readdirSync(migrations).flatMap((file) => [...readFileSync(`${migrations}/${file}`, 'utf8')
      .matchAll(/RAISE EXCEPTION ([^;]*)ERRCODE ?= ?'(P0002|40\d{3}|5\d{4})'([^;]*);/g)])
      .map(([, before, code, after]) => [code, /'(\w+)'/.exec(before + after)?.[1].replace(/^_/, 'contact_')]);
    expect(refusals.map(([, message]) => message)).toEqual(expect.arrayContaining(
      ['private_target_unavailable', 'target_resume_quota_exceeded', 'tracker_attachment_changed', 'contact_material_not_found']));
    for (const [code, message] of refusals) await respond(500, code!, message!);
    await respond(500, 'DatabaseError', 'database error, code: 40001'); // what Storage makes of tracker_attachment_changed
    await respond(500, '57014', 'canceling statement due to statement timeout');
    await respond(503, 'PGRST002', 'Could not query the database for the schema cache. Retrying.');
    await respond(500, 'DatabaseError', 'database error, code: 53300');
    await vi.waitFor(() => expect(failures().map((failure) => failure?.code)).toEqual(['57014', 'PGRST002', 'DatabaseError']));
  });

  // Without a session the pages show "Couldn't load" and send none of their reads.
  it('reports a failed sign-in or session refresh, but not a connection lost during a refresh', async () => {
    const { send, failures } = await client();
    const [signup, refresh] = [`${base}/auth/v1/signup`, `${base}/auth/v1/token?grant_type=refresh_token`];
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
    await expect(send(refresh, { method: 'POST' })).rejects.toThrow();
    for (const [status, url] of [[503, signup], [429, `${base}/auth/v1/otp`], [503, refresh]] as const) {
      vi.stubGlobal('fetch', vi.fn(async () => answer(status)));
      await send(url, { method: 'POST' });
    }
    vi.stubGlobal('fetch', vi.fn(async () => { throw new TypeError('Failed to fetch'); }));
    await expect(send(signup, { method: 'POST' })).rejects.toThrow();
    await vi.waitFor(() => expect(capture).toHaveBeenCalledTimes(3), 3000);
    expect(failures()).toMatchObject([
      { method: 'POST', url: signup, status: 503 }, { url: refresh, status: 503 }, { url: signup, status: 0 },
    ]);
  });
});
