/** What the writing calls send and read with the usage ledger on and off, at the wire. */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./analytics', () => ({ track: vi.fn(), trackOnce: vi.fn() }));
const token = vi.hoisted(() => ({ value: 'account-token' as string | null }));
vi.mock('./supabase', async (load) => ({ ...await load<typeof import('./supabase')>(), getRevealAccessToken: async () => token.value }));

import {
  extractResumeBullets, generateColdEmail, generateColdEmailStream, getAiUsage, optimizeBullet, refineEmail, renovateResume,
  structureResume, tailorResume,
} from './api';
import { answerMayBeLost } from './ai-usage';
import type { AiReceipt, AiUsageRequest } from './ai-usage';
import type { ProfileData } from './types';

const profile = { institution: 'UIUC', college: 'Grainger', major: 'CS', grade: 'Sophomore', is_international: false,
  research_interests: 'ml', skills: [], coursework: [] } as unknown as ProfileData;
const ACTION = '11111111-1111-4111-8111-111111111111', PARENT = '22222222-2222-4222-8222-222222222222';
const fetchMock = vi.fn();
const json = (status: number, body: unknown) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const sent = () => {
  const [url, init] = fetchMock.mock.calls.at(-1) as [string, RequestInit];
  return { url, body: init.body ? JSON.parse(String(init.body)) as Record<string, unknown> : null,
    authorization: new Headers(init.headers).get('authorization') };
};
const RECEIPT = { action_id: ACTION, outcome: 'charged', source: 'gift', cents: 0 };

beforeEach(() => { token.value = 'account-token'; fetchMock.mockReset(); vi.stubGlobal('fetch', fetchMock); });
afterEach(() => { vi.unstubAllGlobals(); });

type Call = (usage?: AiUsageRequest) => Promise<unknown>;
const draft: Record<string, Call> = {
  '/cold-email': (usage) => generateColdEmail(profile, 'opp', { engine: 'ai', ...(usage ? { usage } : {}) }),
  '/tailor': (usage) => tailorResume(profile, 'opp', ['line'], usage ? { usage } : {}),
  '/tailor/structure': (usage) => structureResume('text', usage ? { usage } : {}),
  '/tailor/renovate': (usage) => renovateResume(profile, 'opp', [], usage ? { usage } : {}),
  '/tailor/extract-bullets': (usage) => extractResumeBullets('text', usage ? { usage } : {}),
};
const edit: Record<string, Call> = {
  '/cold-email/refine': (usage) => refineEmail('body', 'shorter', profile, 'opp', usage ? { usage } : {}),
  '/tailor/bullet': (usage) => optimizeBullet(profile, 'opp', 'now', 'base', usage ? { usage } : {}),
};

describe('writing calls and the usage ledger', () => {
  it.each(Object.entries({ ...draft, ...edit }))('%s without the ledger has no action and leaves the answer alone', async (path, call) => {
    fetchMock.mockResolvedValue(json(200, { method: 'ai', ai_usage: RECEIPT }));
    expect(await call()).toEqual({ method: 'ai', ai_usage: RECEIPT });
    expect(sent().url).toMatch(new RegExp(`${path}$`));
    expect(Object.keys(sent().body!)).not.toEqual(expect.arrayContaining(['action_id']));
    expect(Object.keys(sent().body!)).not.toEqual(expect.arrayContaining(['parent_action_id']));
    // Only the e-mail draft has ever sent the session.
    expect(sent().authorization).toBe(path === '/cold-email' ? 'Bearer account-token' : null);
  });

  it.each(Object.entries({ ...draft, ...edit }))('%s with the ledger names the action and the account and hands over the receipt', async (path, call) => {
    fetchMock.mockResolvedValue(json(200, { method: 'ai', ai_usage: RECEIPT }));
    const receipts: AiReceipt[] = [];
    const parent = path in edit ? { parentActionId: PARENT } : {};
    expect(await call({ actionId: ACTION, ...parent, onReceipt: (receipt) => receipts.push(receipt) })).toEqual({ method: 'ai' });
    expect(sent().body).toMatchObject({ action_id: ACTION, ...(path in edit ? { parent_action_id: PARENT } : {}) });
    expect(sent().authorization).toBe('Bearer account-token');
    expect(receipts).toEqual([{ actionId: ACTION, outcome: 'charged', source: 'gift', cents: 0 }]);
  });

  it('the stream carries the action and reads the receipt from its last frame', async () => {
    fetchMock.mockResolvedValue(new Response(`data: ${JSON.stringify({ stage: 'done', subject: 's', body: 'b', ai_usage: RECEIPT })}\n\n`,
      { headers: { 'content-type': 'text/event-stream' } }));
    const receipts: AiReceipt[] = [];
    const answer = await generateColdEmailStream(profile, 'opp', { usage: { actionId: ACTION, onReceipt: (receipt) => receipts.push(receipt) } });
    expect(answer).not.toHaveProperty('ai_usage');
    expect(sent().body).toMatchObject({ action_id: ACTION });
    expect(receipts).toHaveLength(1);
  });

  it.each([[401, 'SIGN_IN_REQUIRED'], [402, 'AI_ALLOWANCE_USED'], [409, 'AI_ACTION_IN_PROGRESS'], [409, 'AI_ACTION_FINISHED'],
    [409, 'AI_ACTION_CONFLICT'], [409, 'AI_ACTION_ID_REQUIRED'], [503, 'SIGN_IN_UNCHECKED'], [503, 'AI_LEDGER_UNAVAILABLE']])('the stream keeps the refusal %i %s', async (status, code) => {
    fetchMock.mockResolvedValue(json(status, { detail: { code, message: 'x', retryable: false } }));
    await expect(generateColdEmailStream(profile, 'opp', {})).rejects.toMatchObject({ code, status });
  });

  it.each([[json(503, { detail: { code: 'REQUEST_LANE_FULL' } }), false], [json(503, { detail: 'busy' }), true],
    [new Response('<html>', { status: 524 }), true]])('a stream that failed: only an error with a code of ours says nothing was used', async (response, lost) => {
    fetchMock.mockResolvedValue(response);
    const error = await generateColdEmailStream(profile, 'opp', {}).catch((caught: unknown) => caught);
    expect(answerMayBeLost(error)).toBe(lost);
  });

  it('reads the allowance, the switched-off answer, and nothing from any other shape', async () => {
    const on = { enabled: true, gift: { emails: 2, resumes: 1, resets_at: '2027-02-01T00:00:00+00:00' },
      package: { emails: 0, resumes: 0, next_expires_at: null }, balance_cents: 240, included_edits: 3,
      prices_cents: { email: 80, resume: 80, edit: 10 }, free_repeats: { email: 2, resume: 39, edit: 2 }, actions: [{ action_id: ACTION, kind: 'email', parent_action_id: null,
        opportunity_id: 'opp', state: 'charged', source: 'gift', cents: 0, created_at: '2027-01-01T00:00:00Z', settled_at: null, included_edits_used: 1,
        free_requests_left: 2, free_until: null }, { bad: true }] };
    fetchMock.mockResolvedValueOnce(json(200, { enabled: false }));
    expect(await getAiUsage()).toBe('off');
    fetchMock.mockResolvedValueOnce(json(200, on));
    expect(await getAiUsage()).toMatchObject({ gift: { email: 2, resume: 1 }, balanceCents: 240, freeRepeats: { email: 2 }, actions: [{ id: ACTION, editsUsed: 1, freeLeft: 2, freeUntil: null }] });
    fetchMock.mockResolvedValueOnce(json(200, { ...on, gift: {} }));
    expect(await getAiUsage()).toBeNull();
  });
});
