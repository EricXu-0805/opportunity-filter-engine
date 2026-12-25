/**
 * Error reports to Sentry, in builds that have NEXT_PUBLIC_SENTRY_DSN.
 *
 * Every page loads this file, so it holds only the switch, a queue for errors
 * thrown before the SDK is ready, and the rule for failed requests. The SDK and
 * the scrubber are in error-reporting-client.ts, a chunk of their own that a
 * build without the variable never downloads. Nothing here may throw into the
 * page or hold it up.
 */
const DSN = process.env.NEXT_PUBLIC_SENTRY_DSN;
const QUEUE_LIMIT = 10;

export type Capture = (error: unknown, handled: boolean) => void;

export interface RequestFailure {
  method: string;
  url: string;
  /** 0 for a connection that failed or an answer that made no sense, 408 for our own deadline. */
  status: number;
  code: string;
  /** Read to recognize a busy or switched-off answer; never sent. */
  detail?: unknown;
}

let capture: Capture | null = null;
let loading = false;
let queue: Parameters<Capture>[] = [];
const requestFailures = new WeakMap<object, RequestFailure>();
type Covered = Pick<RequestFailure, 'method' | 'url'> & { reported?: boolean };
/** The request each signal last covered. Gone when it is answered. */
const covered = new WeakMap<AbortSignal, Covered>();
/** Requests to sign-in and storage that took no signal and are still open, the latest last. */
const open = new Set<Covered>();
/** The last refresh of the session, until it is answered, and when its last try ended. */
let refresh: Covered | null = null;
let refreshTriedAt = 0;
/**
 * The refresh that auth-js will try again by itself, within 30 seconds of the
 * last try while the tab is visible. All its tries are one request here. After a
 * minute without one it is over, as when the session is gone or another tab has
 * renewed it.
 */
const waitingRefresh = () => (Date.now() - refreshTriedAt < 60_000 ? refresh : null);
let deadlineNamed = false;

const onError = (event: ErrorEvent) => { if (event.error) reportError(event.error, false); };
const onRejection = (event: PromiseRejectionEvent) => reportError(event.reason, false);

async function load(dsn: string): Promise<void> {
  if (loading) return;
  loading = true;
  try {
    capture = (await import('./error-reporting-client')).startClient(dsn);
    for (const report of queue) capture(...report);
  } catch {
    // Blocked or broken: the page goes on without reports.
  } finally {
    queue = [];
    window.removeEventListener('error', onError);
    window.removeEventListener('unhandledrejection', onRejection);
  }
}

export function startErrorReporting(): void {
  if (!DSN) return;
  window.addEventListener('error', onError);
  window.addEventListener('unhandledrejection', onRejection);
  // After the page's own scripts, unless an error needs it sooner.
  if (document.readyState === 'complete') void load(DSN);
  else window.addEventListener('load', () => void load(DSN), { once: true });
}

export function reportError(error: unknown, handled = true): void {
  if (!DSN || typeof window === 'undefined') return;
  try {
    if (capture) capture(error, handled);
    else if (queue.length < QUEUE_LIMIT) {
      queue.push([error, handled]);
      void load(DSN);
    }
  } catch { /* never the page's problem */ }
}

// The 503 answers that are a state and not a fault: a full queue, or a feature
// this deployment has switched off or has no key for. Same words as
// _EXPECTED_503 in backend/lib/observability.py; some routes have only the text.
const EXPECTED_503 = /busy|overloaded|lane_full|not.configured|payment_not_open|disabled|paused/i;

// PostgREST answers 500 to some refusals our own SQL raises, such as P0002 for a
// record that is gone. Ours have an identifier for a message; Postgres writes a
// sentence. Storage shows only the code of the one we raise there.
const SQL_REFUSAL = /^[a-z]+(?:_[a-z]+)+$|^database error, code: 40001$/;

export function isFault({ status, code, detail }: Pick<RequestFailure, 'status' | 'code' | 'detail'>): boolean {
  if (status !== 0 && status !== 408 && status < 500) return false;
  if (navigator.onLine === false) return false;
  return status !== 503 || !EXPECTED_503.test(typeof detail === 'string' ? detail : code);
}

export function requestFailureOf(error: unknown): RequestFailure | undefined {
  return typeof error === 'object' && error !== null ? requestFailures.get(error) : undefined;
}

/** Report the failure a visitor is left with, once a request has no attempts left. */
export function reportRequestFailure(error: unknown, failure: RequestFailure): void {
  if (!DSN || typeof window === 'undefined') return;
  if (typeof error !== 'object' || error === null || !isFault(failure)) return;
  requestFailures.set(error, failure);
  if (failure.status !== 0) { reportError(error); return; }
  // Leaving the page and losing the network both fail a request before the
  // browser says why. The timer dies with the page, and by then onLine is right.
  setTimeout(() => { if (navigator.onLine !== false) reportError(error); }, 1000);
}

/** One report for a request, however it goes on to fail. */
function reportOnce(request: Covered, error: unknown, status: number, code: string): void {
  if (request.reported) return;
  request.reported = true;
  reportRequestFailure(error, { ...request, status, code });
}

/**
 * Abort for a deadline of ours. Every other abort is the visitor's, so this is
 * what makes reportedFetch report the request it cuts short. Sign-in, and most
 * calls to storage, take no signal and are not cut short: the deadline is about
 * the latest of those that is open and not reported yet, or else about a refresh
 * between two tries. A deadline that passes with neither, as when another tab
 * holds a lock, is not reported.
 */
export function timeOut(controller: AbortController): void {
  if (controller.signal.aborted) return;
  deadlineNamed = false;
  controller.abort(new DOMException('', 'TimeoutError'));
  const last = [...open].filter(({ reported }) => !reported).pop() ?? waitingRefresh();
  // Offline nothing is sent, and a refresh can still fail once the visitor is back.
  if (deadlineNamed || !last || (last === refresh && navigator.onLine === false)) return;
  reportOnce(last, new Error('REQUEST_TIMEOUT'), 408, 'REQUEST_TIMEOUT');
}

/** What this signal covered was read to its end, so a later deadline is not about it. */
export function answered(signal: AbortSignal): void {
  covered.delete(signal);
}

/** Report an answer that broke off or made no sense after reportedFetch handed over its headers. */
export function reportUnfinished(signal: AbortSignal, error: unknown): void {
  const request = covered.get(signal);
  if (request) reportOnce(request, error, 0, 'INVALID_RESPONSE');
}

/** fetch, for requests that do not go through api.ts: also reports a failed connection, a 5xx or a timeOut. */
export async function reportedFetch(
  input: RequestInfo | URL,
  init?: RequestInit,
  willRetry: (status: number) => boolean = () => false,
): Promise<Response> {
  let request: Covered = { method: init?.method ?? 'GET', url: input instanceof Request ? input.url : String(input) };
  const signal = init?.signal;
  if (DSN && signal) {
    covered.set(signal, request);
    signal.addEventListener('abort', () => {
      const last = covered.get(signal);
      if (signal.reason?.name !== 'TimeoutError' || !last) return;
      deadlineNamed = true;
      reportOnce(last, new Error('REQUEST_TIMEOUT'), 408, 'REQUEST_TIMEOUT');
    }, { once: true });
  } else if (DSN && /\/(?:auth|storage)\/v1\//.test(request.url)) {
    if (request.url.includes('refresh_token')) {
      request = waitingRefresh() ?? request;
      refresh = request;
    }
    open.add(request);
  }
  let response: Response;
  try {
    response = await fetch(input, init);
  } catch (error) {
    if (!signal?.aborted && !willRetry(0)) reportOnce(request, error, 0, 'NETWORK_ERROR');
    throw error;
  } finally {
    open.delete(request);
    if (refresh === request) refreshTriedAt = Date.now();
  }
  if (response.status < 500) {
    if (refresh === request) refresh = null;
    // A refusal is a finished answer, whatever its body says.
    if (signal && !response.ok) answered(signal);
    return response;
  }
  if (!DSN || request.reported || willRetry(response.status)) return response;
  request.reported = true;
  void readBody(response).then((body) => {
    if (SQL_REFUSAL.test(String(body.message))) return;
    const { detail } = body;
    // FastAPI puts the code in `detail`, PostgREST at the top.
    const { code: named } = (detail && typeof detail === 'object' ? detail : body) as { code?: unknown };
    const code = typeof named === 'string' ? named : `HTTP_${response.status}`;
    reportRequestFailure(new Error(code), { ...request, status: response.status, code, detail });
  });
  return response;
}

async function readBody(response: Response): Promise<Record<string, unknown>> {
  try { return (await response.clone().json()) ?? {}; } catch { return {}; }
}
