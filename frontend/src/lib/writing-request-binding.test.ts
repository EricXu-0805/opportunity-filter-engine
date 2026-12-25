import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ProfileData } from './types';
import { advanceOwnerEpoch, captureOwnerToken, syncLocalIdentityOwner } from './identity-owner';
const auth = vi.hoisted(() => ({ token: vi.fn(), refresh: vi.fn() }));
vi.mock('./supabase', () => ({ getRevealAccessToken: auth.token, refreshRevealAccessToken: auth.refresh }));
vi.mock('./analytics', () => ({ track: vi.fn() }));
import { cancelOrder, claimOrderPaid, createOrder, generateColdEmail, generateColdEmailStream, getEmailVariants, getMyOrders, refineEmail, renovateResume, optimizeBullet, WRITING_AUTH_TIMEOUT_MS } from './api';
const profile: ProfileData = { name: 'Student', institution: 'UIUC', college: 'Grainger', major: 'CS', grade: 'Sophomore',
  research_interests: 'robotics', is_international: false, skills: [], coursework: [] };
const TOKEN = 'wt1:' + 'b'.repeat(64);
const paths = ['email', 'stream', 'variants', 'refine', 'renovate', 'bullet'] as const;
type Path = typeof paths[number];
const fetchMock = vi.fn();
const json = (body: unknown) => new Response(JSON.stringify(body), { headers: { 'content-type': 'application/json' } });
function pending<T>() { let resolve!: (value: T) => void; const promise = new Promise<T>(done => { resolve = done; }); return { promise, resolve }; }
function call(path: Path, token?: string) {
  const options = { expectedTargetVersion: token };
  switch (path) {
    case 'email': return generateColdEmail(profile, 'target', { ...options, engine: 'ai' });
    case 'stream': return generateColdEmailStream(profile, 'target', options);
    case 'variants': return getEmailVariants(profile, 'target', undefined, options);
    case 'refine': return refineEmail('Original body', 'Clearer', profile, 'target', options);
    case 'renovate': return renovateResume(profile, 'target', [], options);
    case 'bullet': return optimizeBullet(profile, 'target', 'Current', 'Original', options);
  }
}
function reply(path: Path) {
  const data = { opportunity_id: 'target', target_version: TOKEN, subject: 'Subject', body: 'Draft', recipient_status: 'sign_in_required' };
  return path === 'stream' ? new Response(`data: ${JSON.stringify({ stage: 'done', ...data })}\n\n`, { headers: { 'content-type': 'text/event-stream' } }) : json(data);
}
beforeEach(async () => { localStorage.clear(); advanceOwnerEpoch('writing-request-A'); await syncLocalIdentityOwner('writing-request-A'); auth.token.mockReset().mockResolvedValue('token-A'); auth.refresh.mockReset().mockResolvedValue('refreshed'); fetchMock.mockReset(); vi.stubGlobal('fetch', fetchMock); });
afterEach(() => { vi.clearAllTimers(); vi.useRealTimers(); vi.unstubAllGlobals(); advanceOwnerEpoch(null); });

describe('server target token transport', () => {
  it('freezes stream profile arrays and evidence before waiting for credentials', async () => {
    const input = { ...profile, coursework: ['ECE 220'], additional_majors: ['Mathematics'],
      experience_entries: [{ id: 'entry', revision: 1, status: 'confirmed' as const, text: 'Recorded sensor readings.', source: { kind: 'manual' as const } }] };
    const token = pending<string>(); auth.token.mockReturnValue(token.promise); fetchMock.mockResolvedValue(reply('stream'));
    const outcome = generateColdEmailStream(input, 'target', { expectedTargetVersion: TOKEN });
    input.coursework.push('Later course'); input.additional_majors.push('Later major'); input.experience_entries[0].text = 'Changed later';
    token.resolve('same-token'); await outcome;
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toMatchObject({
      profile: { coursework: ['ECE 220'], secondary_interests: ['Mathematics'] },
      experience_evidence: { entries: [{ text: 'Recorded sensor readings.' }] },
    });
  });
  it.each(paths)('%s sends the server token unchanged', async path => {
    fetchMock.mockResolvedValue(reply(path));
    const data = await call(path, TOKEN);
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toMatchObject({ opportunity_id: 'target', expected_target_version: TOKEN });
    expect(data).toMatchObject({ opportunity_id: 'target', target_version: TOKEN });
    expect(fetchMock).toHaveBeenCalledOnce();
  });
  it.each(paths)('%s omits a legacy missing version but preserves an explicit invalid token for server rejection', async path => {
    fetchMock.mockImplementation(async () => reply(path));
    await call(path); await call(path, '');
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).not.toHaveProperty('expected_target_version');
    expect(JSON.parse(fetchMock.mock.calls[1][1].body)).toHaveProperty('expected_target_version', '');
  });
});

describe('writing auth is bounded and never replays completed generation', () => {
  it.each(['email', 'variants'] as const)('%s keeps a locked recipient result without refresh or second POST', async path => {
    fetchMock.mockResolvedValue(reply(path));
    await expect(call(path, TOKEN)).resolves.toMatchObject({ recipient_status: 'sign_in_required' });
    expect(fetchMock).toHaveBeenCalledOnce(); expect(auth.refresh).not.toHaveBeenCalled();
  });
  it.each(['email', 'variants'] as const)('%s times out auth and does not POST after a late token', async path => {
    vi.useFakeTimers(); const deferred = pending<string>(); auth.token.mockReturnValue(deferred.promise);
    let error: unknown; void call(path, TOKEN).catch(value => { error = value; });
    await vi.advanceTimersByTimeAsync(WRITING_AUTH_TIMEOUT_MS);
    expect(error).toMatchObject({ code: 'WRITING_AUTH_TIMEOUT' }); expect(fetchMock).not.toHaveBeenCalled();
    deferred.resolve('late'); await vi.advanceTimersByTimeAsync(0); expect(fetchMock).not.toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
  });
  it.each(['email', 'variants'] as const)('%s never combines old profile with a new owner token', async path => {
    const deferred = pending<string>(); auth.token.mockReturnValue(deferred.promise);
    const result = call(path, TOKEN).catch(value => value); advanceOwnerEpoch('writing-request-B'); deferred.resolve('token-B');
    expect(await result).toMatchObject({ code: 'WRITING_OWNER_CHANGED' }); expect(fetchMock).not.toHaveBeenCalled();
  });
  it.each(['email', 'variants'] as const)('%s ignores a late response after switching away and back', async path => {
    const deferred = pending<Response>(); fetchMock.mockReturnValue(deferred.promise);
    const result = call(path, TOKEN).catch(value => value);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    advanceOwnerEpoch('writing-request-B'); advanceOwnerEpoch('writing-request-A'); deferred.resolve(reply(path));
    expect(await result).toMatchObject({ code: 'WRITING_OWNER_CHANGED' }); expect(fetchMock).toHaveBeenCalledOnce();
  });
  it('does not expose credential lookup errors or silently downgrade them to an anonymous POST', async () => {
    auth.token.mockRejectedValue(new Error('sensitive auth details'));
    const error = await call('email', TOKEN).catch(value => value);
    expect(error).toMatchObject({ code: 'WRITING_AUTH_UNAVAILABLE' });
    expect(error.message).not.toContain('sensitive'); expect(fetchMock).not.toHaveBeenCalled();
  });
});

async function rebuildSameOwner() {
  const original = captureOwnerToken();
  const marker = JSON.parse(localStorage.getItem('ofe_local_identity_owner')!);
  localStorage.setItem('ofe_local_identity_owner', JSON.stringify({ ...marker, generation: marker.generation + 1, phase: 'switching' }));
  await syncLocalIdentityOwner(original.uid!);
  expect(captureOwnerToken()).toMatchObject({ uid: original.uid, epoch: original.epoch, generation: original.generation + 1 });
}
describe('writing generation isolation for the same account', () => {
  it.each(['email', 'variants', 'stream'] as const)('%s does not adopt a generation established after the request started', async path => {
    advanceOwnerEpoch('unresolved-writing-owner');
    expect(captureOwnerToken().generation).toBeLessThan(0);
    const token = pending<string>(); auth.token.mockReturnValue(token.promise); fetchMock.mockResolvedValue(reply(path));
    const outcome = call(path, TOKEN).catch(error => error);
    await syncLocalIdentityOwner('unresolved-writing-owner'); token.resolve('newly-established-token');
    expect(await outcome).toMatchObject({ code: path === 'stream' ? 'cancelled' : 'WRITING_OWNER_CHANGED' });
    expect(fetchMock).not.toHaveBeenCalled();
  });
  it.each(['email', 'variants', 'stream'] as const)('%s cannot dispatch old material after the local generation is rebuilt during auth', async path => {
    const token = pending<string>(); auth.token.mockReturnValue(token.promise); fetchMock.mockResolvedValue(reply(path));
    const outcome = call(path, TOKEN).catch(error => error); await rebuildSameOwner(); token.resolve('same-account-token');
    expect(await outcome).toMatchObject({ code: path === 'stream' ? 'cancelled' : 'WRITING_OWNER_CHANGED' });
    expect(fetchMock).not.toHaveBeenCalled();
  });
  it.each(['email', 'variants', 'stream'] as const)('%s rejects an old result after the local generation is rebuilt during fetch', async path => {
    const response = pending<Response>(); fetchMock.mockReturnValue(response.promise);
    const outcome = call(path, TOKEN).catch(error => error);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce()); await rebuildSameOwner(); response.resolve(reply(path));
    expect(await outcome).toMatchObject({ code: path === 'stream' ? 'cancelled' : 'WRITING_OWNER_CHANGED' });
    expect(fetchMock).toHaveBeenCalledOnce();
  });
});

// The four order calls go out under the identity they started with, like a
// draft: what each one sends is all the server has to go on.
describe('order calls', () => {
  const ORDER_ID = '11111111-2222-4333-8444-555555555555';
  const row = { id: ORDER_ID, package: 'single_email', amount_cents: 990, currency: 'usd', status: 'pending',
    channel: 'manual', note: 'a lab', created_at: '2026-12-25T12:00:00+00:00', paid_at: null };
  const sent = () => {
    const [url, init] = fetchMock.mock.calls[0];
    return { path: new URL(String(url), 'https://api.invalid').pathname.replace(/^.*(?=\/orders)/, ''), init };
  };

  it('reads the account’s own orders with its token and no body', async () => {
    fetchMock.mockResolvedValue(json({ orders: [row] }));
    await expect(getMyOrders()).resolves.toEqual([row]);
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(sent().path).toBe('/orders/mine');
    expect(sent().init).toMatchObject({ method: 'GET', cache: 'no-store', headers: { Authorization: 'Bearer token-A' } });
    expect(sent().init.body).toBeUndefined();
  });

  it.each([{}, { orders: null }, { orders: { id: ORDER_ID } }])('reads %j as no orders', async (body) => {
    fetchMock.mockResolvedValue(json(body));
    await expect(getMyOrders()).resolves.toEqual([]);
  });

  it('opens an order with the package id and the note, and nothing that sets a price', async () => {
    fetchMock.mockResolvedValue(json(row));
    await expect(createOrder('single_email', 'a lab')).resolves.toEqual(row);
    expect(sent().path).toBe('/orders');
    expect(sent().init).toMatchObject({ method: 'POST', headers: { Authorization: 'Bearer token-A' } });
    expect(JSON.parse(sent().init.body)).toEqual({ package: 'single_email', note: 'a lab' });
  });

  it.each([
    ['claims payment', claimOrderPaid, 'mark-paid-claimed', 'awaiting_confirm'],
    ['cancels', cancelOrder, 'cancel', 'cancelled'],
  ] as const)('%s for the order named, with the token and no body', async (_name, call, action, status) => {
    fetchMock.mockResolvedValue(json({ id: ORDER_ID, status }));
    await expect(call(ORDER_ID)).resolves.toEqual({ id: ORDER_ID, status });
    expect(fetchMock).toHaveBeenCalledOnce();
    expect(sent().path).toBe(`/orders/${ORDER_ID}/${action}`);
    expect(sent().init).toMatchObject({ method: 'POST', headers: { Authorization: 'Bearer token-A' } });
    expect(sent().init.body).toBeUndefined();
  });

  it.each([claimOrderPaid, cancelOrder])('keeps an order id inside its path segment', async (call) => {
    fetchMock.mockResolvedValue(json({ id: ORDER_ID, status: 'pending' }));
    await call('../admin/orders?x=1');
    expect(String(fetchMock.mock.calls[0][0])).toContain('/orders/..%2Fadmin%2Forders%3Fx%3D1/');
  });

  it.each([
    ['read', () => getMyOrders()],
    ['create', () => createOrder('single_email', 'a lab')],
    ['claim', () => claimOrderPaid(ORDER_ID)],
    ['cancel', () => cancelOrder(ORDER_ID)],
  ] as const)('%s is not sent for one account with another account’s token', async (_name, call) => {
    const deferred = pending<string>(); auth.token.mockReturnValue(deferred.promise);
    const result = call().catch((value: unknown) => value);
    advanceOwnerEpoch('writing-request-B'); deferred.resolve('token-B');
    expect(await result).toMatchObject({ code: 'WRITING_OWNER_CHANGED' });
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('does not hand one account an answer that arrives after another signed in', async () => {
    const deferred = pending<Response>(); fetchMock.mockReturnValue(deferred.promise);
    const result = getMyOrders().catch((value: unknown) => value);
    await vi.waitFor(() => expect(fetchMock).toHaveBeenCalledOnce());
    advanceOwnerEpoch('writing-request-B'); deferred.resolve(json({ orders: [row] }));
    expect(await result).toMatchObject({ code: 'WRITING_OWNER_CHANGED' });
  });

  it('carries the server’s refusal code to the page', async () => {
    fetchMock.mockResolvedValue(new Response(
      JSON.stringify({ detail: { code: 'OPEN_ORDER_EXISTS', message: 'You already have an open order', retryable: false } }),
      { status: 409, headers: { 'content-type': 'application/json' } },
    ));
    await expect(createOrder('single_email', 'a lab')).rejects.toMatchObject({ status: 409, code: 'OPEN_ORDER_EXISTS' });
    expect(fetchMock).toHaveBeenCalledOnce();
  });
});
