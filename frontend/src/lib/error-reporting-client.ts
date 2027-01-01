import {
  BrowserClient,
  breadcrumbsIntegration,
  defaultStackParser,
  eventFiltersIntegration,
  getCurrentScope,
  globalHandlersIntegration,
  httpContextIntegration,
  linkedErrorsIntegration,
  makeFetchTransport,
  type Breadcrumb,
  type ErrorEvent,
  type EventHint,
  type Exception,
  type ExhaustiveDataCollection,
  type StackFrame,
} from '@sentry/browser';
import { isFault, requestFailureOf, type Capture, type RequestFailure } from './error-reporting';

/**
 * What leaves the browser. The privacy page (section 5) lists it, so a field
 * added here has to be added there. Events are rebuilt from the fields named
 * below rather than cleaned, so a field the SDK starts to send is not sent.
 */
const MAX_EVENTS = 10;
const SENT_KEY = 'ofe_reported_errors';
const MAX_MESSAGE = 300;

const EXTENSION = /^(chrome|moz|ms-browser|safari|safari-web)-extension:|^webkit-masked-url:/;
const EMAIL = /[\p{L}\p{M}\p{N}_.+%'-]+(?:@|%40)[\p{L}\p{M}\p{N}-]+(?:\.[\p{L}\p{M}\p{N}-]+)+/giu;
const JWT = /\beyJ[\w-]+(?:\.[\w-]+)*/g;

const hideSecrets = (text: string) => text.replace(EMAIL, '[email]').replace(JWT, '[token]');

export function redact(text: string): string {
  // A cut can leave half an address or token that no rule below recognizes.
  const start = text.length > 2000 ? text.slice(0, 2000).replace(/\S*$/, '') : text;
  return hideSecrets(start
    // JSON.parse quotes the text it could not read, which can be a profile.
    .replace(/"[\s\S]*"(?=(?:\.\.\.)? is not valid JSON)/, '"[text]"')
    .replace(/"([^"]*)"/g, (quoted, inner: string) => (/^[\w.$-]{0,40}$/.test(inner) ? quoted : '"[text]"'))
    // To the next space or double quote: an encoded query can hold ' ( and ).
    .replace(/(\/[^\s?#"'<>()]*)[?#][^\s"<>]*/g, '$1')
    .replace(/[?#&][\w.-]+=[^\s"<>&]*/g, ''))
    .replace(/(\bbearer )[\w.~+/=-]+/gi, '$1[token]')
    .replace(/((?:token|secret|password|api[_-]?key|authorization|cookie)["']?\s*[:=]\s*["']?)[^\s"',;&}]+/gi, '$1[redacted]')
    .replace(/[\w+/=-]{40,}|[\w-]{24,}/g, (run) => (/\d/.test(run) ? '[token]' : run))
    .slice(0, MAX_MESSAGE);
}

// The path segments that are ours. Any other one is an id, a GitHub username or
// a file name, so a route missing here loses detail and gives nothing away.
const PATH_WORDS = new Set((
  'about account admin auth callback sign-in compare dashboard favorites fellowships import opportunities order '
  + 'pricing privacy private-imports resources results roadmap terms tracker '
  + 'api batch bullet chat cold-email coverage email email-context explain extract-bullets freshness full-target '
  + 'gaps github health import-text import-url matches models private-import-targets professors pull push refine '
  + 'renovate resolved responsiveness resume resume-context selection-plan send-favorites send-matches similar '
  + 'stats status stream structure suggestions summary tailor upcoming updates validate vapid-public-key variants view '
  + 'application-materials contact-materials export file '
  + 'orders mine mark-paid-claimed cancel ai-usage '
  + 'v1 token user otp verify signup logout authorize storage object'
).split(' '));

export function safePath(path: string): string {
  if (path.startsWith('/_next/') || /^\/rest\/v1\/(?:rpc\/)?\w+$/.test(path)) return path;
  // A catalog record is public, and its id is what reproduces a broken page.
  const record = /^\/opportunities\/(?!private|custom)[^/]+$/i.exec(path);
  if (record) return hideSecrets(path);
  return path.split('/').map((part) => (part === '' || PATH_WORDS.has(part) ? part : '[id]')).join('/');
}

export function safeUrl(raw: unknown): string | undefined {
  if (typeof raw !== 'string') return undefined;
  try {
    const url = new URL(raw, window.location.origin);
    return /^https?:$/.test(url.protocol) ? url.origin + safePath(url.pathname) : url.protocol;
  } catch {
    return undefined;
  }
}

/** Codes and digests are short fixed words; anything else is not one. */
const label = (value: unknown, shape = /^\w{1,40}$/) => (shape.test(String(value)) ? String(value) : 'other');

function safeFrame({ filename, function: name, lineno, colno, in_app }: StackFrame): StackFrame {
  return {
    filename: filename && /^<\w+>$|^\[native code\]$/.test(filename) ? filename : safeUrl(filename),
    function: name && redact(name),
    lineno, colno, in_app,
  };
}

function safeException({ type, value, mechanism, stacktrace }: Exception): Exception {
  const frames = stacktrace?.frames?.filter(({ filename }) => !EXTENSION.test(filename ?? '')).map(safeFrame);
  return {
    type: type && redact(type),
    // An ApiError can carry the response's own message.
    value: type === 'ApiError' ? 'Request failed' : value && redact(value),
    ...(mechanism ? { mechanism: { type: mechanism.type, handled: mechanism.handled } } : {}),
    ...(frames?.length ? { stacktrace: { frames } } : {}),
  };
}

function safeBreadcrumb({ category, timestamp, level, data }: Breadcrumb): Breadcrumb[] {
  if (category !== 'fetch' && category !== 'xhr') return [];
  return [{
    type: 'http', category, timestamp, level,
    data: { method: data?.method, url: safeUrl(data?.url), status_code: data?.status_code },
  }];
}

/** The event to send, or null for one that is not a fault of ours. */
export function scrubEvent(event: ErrorEvent, hint: EventHint): ErrorEvent | null {
  const original = (hint.originalException ?? {}) as Partial<RequestFailure> & { name?: string; digest?: unknown };
  const failure = requestFailureOf(original);
  const isApiError = original.name === 'ApiError';
  if (!event.exception?.values?.length || original.name === 'AbortError') return null;
  if (isApiError && !failure && !isFault(original as RequestFailure)) return null;

  const values = event.exception.values.map(safeException);
  const tags: Record<string, string> = {};
  let fingerprint: string[] | undefined;
  if (typeof original.digest === 'string') tags.digest = label(original.digest, /^[\w@.;:-]{1,80}$/);
  if (failure) {
    tags.method = label(failure.method);
    tags.route = new URL(safeUrl(failure.url) ?? '/', window.location.origin).pathname;
    tags.status = String(failure.status);
    tags.code = label(failure.code);
    fingerprint = ['request', tags.method, tags.route, tags.status];
    values[values.length - 1].value = `${tags.method} ${tags.route} ${tags.status} ${tags.code}`;
  } else if (isApiError) {
    values[values.length - 1].value = `${original.status} ${label(original.code)}`;
  }
  const userAgent = event.request?.headers?.['User-Agent'];
  return {
    type: undefined,
    event_id: event.event_id,
    timestamp: event.timestamp,
    platform: event.platform,
    level: event.level,
    release: event.release,
    environment: event.environment,
    request: { url: safeUrl(event.request?.url), ...(userAgent ? { headers: { 'User-Agent': userAgent } } : {}) },
    exception: { values },
    breadcrumbs: event.breadcrumbs?.flatMap(safeBreadcrumb),
    tags,
    fingerprint,
  };
}

function readSent(): Set<string> {
  try { return new Set(JSON.parse(sessionStorage.getItem(SENT_KEY) ?? '[]')); } catch { return new Set(); }
}

/** Scrubs, then keeps a tab to MAX_EVENTS different errors, reloads included. Drops what it cannot scrub. */
export function createBeforeSend(): (event: ErrorEvent, hint: EventHint) => ErrorEvent | null {
  const sent = readSent();
  return (event, hint) => {
    try {
      const safe = scrubEvent(event, hint);
      if (!safe) return null;
      const { type, value, stacktrace } = safe.exception!.values!.at(-1)!;
      const key = JSON.stringify(safe.fingerprint ?? [type, value, stacktrace?.frames?.at(-1)]);
      if (sent.has(key) || sent.size >= MAX_EVENTS) return null;
      sent.add(key);
      try { sessionStorage.setItem(SENT_KEY, JSON.stringify([...sent])); } catch { /* private mode */ }
      return safe;
    } catch {
      return null;
    }
  };
}

export function startClient(dsn: string): Capture {
  const client = new BrowserClient({
    dsn,
    release: process.env.NEXT_PUBLIC_RELEASE_SHA || undefined,
    environment: process.env.NEXT_PUBLIC_RELEASE_ENV || 'development',
    // The SDK collects every category that is not turned off here. A release that
    // adds one fails the type check until it is decided on.
    dataCollection: {
      userInfo: false,
      cookies: false,
      httpHeaders: { request: { allow: ['user-agent'] }, response: false },
      httpBodies: [],
      urlQueryParams: false,
      graphQL: { document: false, variables: false },
      genAI: { inputs: false, outputs: false },
      mcp: { inputs: false, outputs: false },
      databaseQueryData: false,
      queues: false,
      stackFrameVariables: false,
      frameContextLines: 0,
    } satisfies ExhaustiveDataCollection,
    sendClientReports: false,
    // The default writes the host name into the error the page itself catches.
    enhanceFetchErrorMessages: false,
    maxBreadcrumbs: 30,
    stackParser: defaultStackParser,
    transport: makeFetchTransport,
    integrations: [
      eventFiltersIntegration({ ignoreErrors: [/ResizeObserver loop/], denyUrls: [EXTENSION] }),
      globalHandlersIntegration(),
      linkedErrorsIntegration(),
      httpContextIntegration(),
      breadcrumbsIntegration({ dom: false, history: false, sentry: false }),
      {
        name: 'DropInternal',
        // The SDK reports a failure inside itself as an event that skips beforeSend.
        processEvent: (event, hint) => ((hint.data as { __sentry__?: boolean } | undefined)?.__sentry__ ? null : event),
      },
    ],
    beforeSend: createBeforeSend(),
  });
  getCurrentScope().setClient(client);
  client.init();
  return (error, handled) => {
    client.captureException(error, { originalException: error, mechanism: { handled, type: 'generic' } }, getCurrentScope());
  };
}
