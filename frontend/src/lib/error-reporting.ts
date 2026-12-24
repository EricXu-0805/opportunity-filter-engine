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
/** The request a signal last covered, until a failure of it is reported. */
const covered = new WeakMap<AbortSignal, Pick<RequestFailure, 'method' | 'url'>>();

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
const EXPECTED_503 = /busy|overloaded|lane_full|not.configured|disabled|paused/i;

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

/**
 * Abort for a deadline of ours. Every other abort is the visitor's, so this is
 * what makes reportedFetch report the request it cuts short.
 */
export function timeOut(controller: AbortController): void {
  controller.abort(new DOMException('', 'TimeoutError'));
}

/**
 * Report what goes wrong after reportedFetch has handed over the headers: the
 * answer broke off or made no sense, or our deadline passed while it was read.
 */
export function reportUnfinished(signal: AbortSignal, error: unknown, status = 0, code = 'INVALID_RESPONSE'): void {
  const request = covered.get(signal);
  if (!request) return;
  covered.delete(signal);
  reportRequestFailure(error, { ...request, status, code });
}

/** fetch, for requests that do not go through api.ts: also reports a failed connection, a 5xx or a timeOut. */
export async function reportedFetch(
  input: RequestInfo | URL,
  init?: RequestInit,
  willRetry: (status: number) => boolean = () => false,
): Promise<Response> {
  const request = { method: init?.method ?? 'GET', url: input instanceof Request ? input.url : String(input) };
  const signal = init?.signal;
  if (DSN && signal) {
    covered.set(signal, request);
    signal.addEventListener('abort', () => {
      if (signal.reason?.name === 'TimeoutError') reportUnfinished(signal, new Error('REQUEST_TIMEOUT'), 408, 'REQUEST_TIMEOUT');
    }, { once: true });
  }
  let response: Response;
  try {
    response = await fetch(input, init);
  } catch (error) {
    if (!signal?.aborted && !willRetry(0)) {
      if (signal) covered.delete(signal);
      reportRequestFailure(error, { ...request, status: 0, code: 'NETWORK_ERROR' });
    }
    throw error;
  }
  if (DSN && !response.ok && !willRetry(response.status)) {
    // A refusal is a finished answer, whatever its body says.
    if (signal) covered.delete(signal);
    if (response.status >= 500) void readDetail(response).then((detail) => {
      const code = detail && typeof detail === 'object' && 'code' in detail && typeof detail.code === 'string'
        ? detail.code : `HTTP_${response.status}`;
      reportRequestFailure(new Error(code), { ...request, status: response.status, code, detail });
    });
  }
  return response;
}

async function readDetail(response: Response): Promise<unknown> {
  try { return (await response.clone().json())?.detail; } catch { return undefined; }
}
