import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ACTOR_SESSION_KEY,
  adminFetch,
  DEFAULT_ACTOR,
  getAdminActor,
  setAdminActor,
} from './admin-api';

const fetchMock = vi.fn();

function headersOf(callIndex = 0): Record<string, string> {
  return fetchMock.mock.calls[callIndex][1].headers as Record<string, string>;
}

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockResolvedValue({
    ok: true,
    status: 200,
    json: async () => ({ ok: true }),
  });
  vi.stubGlobal('fetch', fetchMock);
});

describe('adminFetch', () => {
  it('sends the admin token and never caches', async () => {
    await adminFetch('/admin/feedback', 'tok');
    expect(headersOf()['X-Admin-Token']).toBe('tok');
    expect(fetchMock.mock.calls[0][1].cache).toBe('no-store');
  });

  it('does not attach an actor label to reads', async () => {
    await adminFetch('/admin/ops/incidents', 'tok');
    expect(headersOf()['X-Admin-Actor']).toBeUndefined();
  });

  it('attaches the actor label to writes', async () => {
    await adminFetch('/admin/feedback/t1', 'tok', { method: 'PATCH', body: '{}' });
    expect(headersOf()['X-Admin-Actor']).toBe(DEFAULT_ACTOR);
  });

  it('uses the operator-typed label once one is stored', async () => {
    setAdminActor('ana');
    await adminFetch('/admin/ops/incidents/i1/retry', 'tok', { method: 'POST' });
    expect(headersOf()['X-Admin-Actor']).toBe('ana');
  });

  it('returns the response body as an error on a non-2xx', async () => {
    fetchMock.mockResolvedValue({
      ok: false,
      status: 400,
      text: async () => 'resolution required',
    });
    const res = await adminFetch('/admin/feedback/t1', 'tok', { method: 'PATCH' });
    expect(res).toEqual({ status: 400, error: 'resolution required' });
  });
});

describe('adminFetch: the reason shown for a refusal', () => {
  const refused = (status: number, body: unknown) => {
    fetchMock.mockResolvedValue({ ok: false, status, text: async () => JSON.stringify(body) });
    return adminFetch('/admin/orders/o1/confirm', 'tok', { method: 'POST' });
  };

  it('shows the words of a refusal whose detail is text', async () => {
    expect(await refused(502, { detail: 'Order storage unreachable' }))
      .toEqual({ status: 502, error: 'Order storage unreachable' });
  });

  it('shows the words of a refusal whose detail carries a code beside them', async () => {
    // What the order routes answer: the confirm of an order while the payment channel is closed.
    expect(await refused(503, { detail: { code: 'PAYMENT_NOT_OPEN', message: 'Payment is not open yet', retryable: false } }))
      .toEqual({ status: 503, error: 'Payment is not open yet' });
  });

  it.each([
    ['no words', { detail: { code: 'PAYMENT_NOT_OPEN' } }],
    ['words that are not text', { detail: { message: { nested: 'x' } } }],
    ['a list, as a request the server could not read gets', { detail: [{ loc: ['body'], msg: 'Field required' }] }],
    ['nothing', { detail: null }],
    ['only spaces', { detail: { message: '   ' } }],
  ])('falls back to the status for a detail with %s', async (_what, body) => {
    expect(await refused(503, body)).toEqual({ status: 503, error: 'HTTP 503' });
  });

  it('caps the words of either kind at 120 characters, on one line', async () => {
    const long = `line one\n${'x'.repeat(200)}`;
    const asText = await refused(503, { detail: long });
    const asObject = await refused(503, { detail: { message: long } });
    expect(asObject).toEqual(asText);
    expect(asObject.error).toHaveLength(120);
    expect(asObject.error?.startsWith('line one xxx')).toBe(true);
  });
});

describe('admin actor label', () => {
  it('defaults to the shared placeholder when nothing is stored', () => {
    expect(getAdminActor()).toBe(DEFAULT_ACTOR);
  });

  it('trims and persists the label per tab', () => {
    expect(setAdminActor('  ana  ')).toBe('ana');
    expect(sessionStorage.getItem(ACTOR_SESSION_KEY)).toBe('ana');
    expect(getAdminActor()).toBe('ana');
  });

  it('falls back to the default rather than storing a blank actor', () => {
    expect(setAdminActor('   ')).toBe(DEFAULT_ACTOR);
    expect(getAdminActor()).toBe(DEFAULT_ACTOR);
  });
});
