/** One writing window's side of the ledger: what it says, which id it sends, and when it sends nothing. */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';

const mocks = vi.hoisted(() => ({ read: vi.fn(), open: vi.fn(), auth: null as ((state: { user: { id: string } | null; isAnonymous: boolean }) => void) | null }));
vi.mock('./api', () => ({ getAiUsage: () => mocks.read() }));
vi.mock('./supabase', () => ({ onAuthChange: (cb: typeof mocks.auth) => { mocks.auth = cb; return () => { mocks.auth = null; }; } }));
vi.mock('./auth-modal-context', () => ({ useAuthModal: () => ({ open: false, openModal: mocks.open }) }));

import type { AiAction, AiReceipt, AiUsage } from './ai-usage';
import { refreshAiUsage, useAiWriting, type AiCall } from './use-ai-usage';

const usage = (over: Partial<AiUsage> = {}): AiUsage => ({
  gift: { email: 3, resume: 1, resetsAt: '2027-02-01T00:00:00+00:00' }, package: { email: 0, resume: 0, nextExpiresAt: null },
  balanceCents: 0, includedEdits: 3, prices: { email: 80, resume: 80, edit: 10 }, actions: [], readAt: Date.now(), ...over,
});
const gift = (email: number, resume = 1) => ({ email, resume, resetsAt: '2027-02-01T00:00:00+00:00' });
const row = (over: Partial<AiAction>): AiAction => ({ id: crypto.randomUUID(), kind: 'email', parentId: null, opportunityId: 'opp', state: 'charged',
  source: 'gift', cents: 0, createdAt: new Date().toISOString(), settledAt: new Date().toISOString(), editsUsed: 0, ...over });
const refusal = (code: string, status = 409) => Object.assign(new Error(code), { code, status });

let n = 0;
async function open(kind: 'email' | 'resume' = 'email', opportunityId = `opp-${n += 1}`, locale: 'en' | 'zh' = 'en') {
  const view = renderHook(({ slot }: { slot: string }) => useAiWriting({ active: true, kind, opportunityId, locale, slot }),
    { initialProps: { slot: 'warm' } });
  await act(async () => {});
  return { ...view, id: opportunityId, ai: () => view.result.current };
}
type View = Awaited<ReturnType<typeof open>>;
async function begin(view: View, options?: Parameters<ReturnType<typeof useAiWriting>['begin']>[0]) {
  let call: AiCall | null = null;
  await act(async () => { call = await view.ai().begin(options); });
  return call as AiCall | null;
}
const receive = (call: AiCall, receipt: Partial<AiReceipt>) =>
  act(async () => { call.usage!.onReceipt({ actionId: call.usage!.actionId, outcome: 'charged', source: 'gift', cents: 0, ...receipt }); call.done(); });
const fail = async (call: AiCall, error: unknown) => {
  let text: string | null = null;
  await act(async () => { text = await call.failed(error); });
  return text;
};

beforeEach(async () => {
  mocks.read.mockReset(); mocks.open.mockReset();
  mocks.read.mockResolvedValue('off');
  await refreshAiUsage();
});

describe('while the ledger is off or cannot be reached before it was ever on', () => {
  it.each([['off', () => Promise.resolve('off')], ['failing', () => Promise.reject(refusal('HTTP_404', 404))]])('%s: nothing is shown and the call leaves at once, with no action', async (_name, read) => {
    mocks.read.mockImplementation(read);
    const view = await open();
    expect(view.ai().enabled).toBe(false);
    const call = view.ai().begin();
    expect(call).not.toBeInstanceOf(Promise);
    expect((call as AiCall).usage).toBeUndefined();
    expect(view.ai().signInFirst()).toBe(false);
  });
  it('switched on while the page was open: the refusal asks for another try instead of reading as a failure', async () => {
    const view = await open();
    const call = view.ai().begin() as AiCall;
    mocks.read.mockResolvedValue(usage());
    expect(await fail(call, refusal('SIGN_IN_REQUIRED', 401))).toBe('Nothing was used. Try again.');
    expect(view.ai().draftLine()).toContain('Uses 1 of your 3 free emails');
  });
});

describe('drafts', () => {
  it('says what the next one uses, then counts from the answer without reading again', async () => {
    mocks.read.mockResolvedValue(usage());
    const view = await open();
    expect(view.ai().draftLine()).toBe('Uses 1 of your 3 free emails left this month.');
    const call = (await begin(view))!;
    const reads = mocks.read.mock.calls.length;
    await receive(call, {});
    expect(view.ai().draftLine(true)).toBe('Used 1 free email. 2 left this month.');
    expect(mocks.read).toHaveBeenCalledTimes(reads);
    // The count of this draft does not stay beside another tone.
    view.rerender({ slot: 'lively' });
    expect(view.ai().draftLine()).toBe('Uses 1 of your 2 free emails left this month.');
  });
  it('a template or an unchanged résumé used nothing', async () => {
    mocks.read.mockResolvedValue(usage());
    const email = await open();
    await receive((await begin(email))!, { outcome: 'released' });
    expect(email.ai().draftLine()).toBe('No AI draft this time, so nothing was used. Uses 1 of your 3 free emails left this month.');
    const resume = await open('resume');
    await receive((await begin(resume))!, { outcome: 'released' });
    expect(resume.ai().draftLine()).toContain('No line was rewritten, so nothing was used.');
  });
  it('asking again after a lost answer repeats the id; a shown draft and another tone take a new one', async () => {
    mocks.read.mockResolvedValue(usage());
    const view = await open();
    const first = (await begin(view))!;
    expect(await fail(first, Object.assign(new Error('x'), { code: 'timeout' }))).toBeNull();
    expect(view.ai().draftLine()).toBe('No answer arrived. Try again: it will not count twice.');
    const again = (await begin(view))!;
    expect(again.usage!.actionId).toBe(first.usage!.actionId);
    await receive(again, {});
    const next = (await begin(view))!;
    expect(next.usage!.actionId).not.toBe(first.usage!.actionId);
    view.rerender({ slot: 'lively' });
    expect((await begin(view))!.usage!.actionId).not.toBe(next.usage!.actionId);
  });
  it('every step of one résumé shares an id, and so does working on it again within a day', async () => {
    mocks.read.mockResolvedValue(usage());
    const view = await open('resume');
    const read = (await begin(view, { quiet: true }))!;
    await receive(read, { outcome: 'released' });
    const write = (await begin(view))!;
    expect(write.usage!.actionId).toBe(read.usage!.actionId);
    await receive(write, {});
    mocks.read.mockResolvedValue(usage({ gift: gift(3, 0), actions: [row({ kind: 'resume', id: write.usage!.actionId, opportunityId: view.id })] }));
    const other = await open('resume', view.id);
    expect(other.ai().draftLine()).toMatch(/^Uses nothing more until .+: this résumé already counted\.$/);
    expect((await begin(other))!.usage!.actionId).toBe(write.usage!.actionId);
    // A day later it is a new one.
    mocks.read.mockResolvedValue(usage({ actions: [row({ kind: 'resume', id: write.usage!.actionId, opportunityId: view.id, settledAt: new Date(Date.now() - 25 * 3600_000).toISOString() })] }));
    expect((await begin(other))!.usage!.actionId).not.toBe(write.usage!.actionId);
  });
  it('a later step that got no answer is not read as an unchanged résumé', async () => {
    mocks.read.mockResolvedValue(usage());
    const view = await open('resume');
    const call = (await begin(view))!;
    act(() => call.usage!.onReceipt({ actionId: call.usage!.actionId, outcome: 'released', source: 'gift', cents: 0 }));
    await fail(call, refusal('NETWORK_ERROR', 0));
    expect(view.ai().draftLine()).toBe('No answer arrived. Try again: it will not count twice.');
  });
  it('used up: nothing is sent, and the line gives the day the free ones return', async () => {
    mocks.read.mockResolvedValue(usage({ gift: gift(0) }));
    const view = await open();
    expect(await begin(view)).toBeNull();
    expect(view.ai().draftLine()).toBe('Your free emails for this month are used. They return on February 1. You can still write and edit by hand.');
  });
  it('a price that was not on the page before the click stops the click', async () => {
    mocks.read.mockResolvedValue(usage({ gift: gift(1), balanceCents: 240 }));
    const view = await open();
    mocks.read.mockResolvedValue(usage({ gift: gift(0), balanceCents: 240 }));
    expect(await begin(view)).toBeNull();
    expect(view.ai().draftLine()).toBe('Nothing has run yet. Click again to go ahead. Uses $0.80 of your $2.40 balance.');
    const call = (await begin(view))!;
    await receive(call, { source: 'balance', cents: 80 });
    expect(view.ai().draftLine(true)).toBe('Used $0.80. $1.60 left in your balance.');
  });
});

describe('refusals', () => {
  it.each([
    ['AI_ACTION_IN_PROGRESS', 'This one is still being written. Try again in a minute; it counts once.', true],
    ['AI_ACTION_FINISHED', 'That draft is finished. Generate again to start a new one.', false],
    ['AI_ACTION_CONFLICT', 'That draft could not be continued, and nothing was used. Generate again to start a new one.', false],
    ['AI_LEDGER_UNAVAILABLE', 'Your AI allowance could not be checked, so nothing ran. Try again shortly.', true],
    ['SIGN_IN_UNCHECKED', 'Your AI allowance could not be checked, so nothing ran. Try again shortly.', true],
  ])('%s', async (code, text, same) => {
    mocks.read.mockResolvedValue(usage());
    const view = await open();
    const call = (await begin(view))!;
    expect(await fail(call, refusal(code))).toBe(text);
    expect(view.ai().draftLine()).toContain(text);
    expect((await begin(view))!.usage!.actionId === call.usage!.actionId).toBe(same);
  });
  it.each([
    ['en', 'Too many tries today ended without a rewritten line. You can continue after Jan 2, 6:00 PM.', 'This draft is too short for an AI edit. Generate a new email instead'],
    ['zh', '今天多次处理都没有改写出内容，1月2日 18:00 后可以继续。', '这份草稿太短，还不能用 AI 修改。请重新生成一封邮件'],
  ] as const)('the daily résumé limit and a text too short to edit (%s) say what to do, and never to try again', async (locale, limit, short) => {
    vi.stubEnv('TZ', 'America/Chicago');
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse('2027-01-02T15:00:00Z'));
    try {
      const resume = await open('resume', undefined, locale);
      mocks.read.mockResolvedValue(usage());
      await act(() => refreshAiUsage());
      const call = (await begin(resume))!;
      const said = await fail(call, refusal('AI_STEPS_LIMIT', 429));
      expect(said).toContain(limit);
      expect(resume.ai().draftLine()).toBe(said);
      // The limit may be this action's own, so the next day's request is a new one.
      expect((await begin(resume))!.usage!.actionId).not.toBe(call.usage!.actionId);

      const id = `opp-${n += 1}`;
      mocks.read.mockResolvedValue(usage({ actions: [row({ opportunityId: id })] }));
      const email = await open('email', id, locale);
      const text = await fail((await begin(email, { edit: 'longer' }))!, refusal('AI_EDIT_NEEDS_DRAFT', 422));
      expect(text).toContain(short);
      expect(email.ai().editLine).toContain(short);
      for (const line of [said, text]) expect(line).not.toMatch(/try again|再试|重试/i);
    } finally { vi.unstubAllEnvs(); vi.restoreAllMocks(); }
  });
  it('a failure on the server used nothing and leaves the page its own message', async () => {
    mocks.read.mockResolvedValue(usage());
    const view = await open();
    expect(await fail((await begin(view))!, refusal('HTTP_500', 500))).toBeNull();
    expect(view.ai().draftLine()).toBe('Nothing was used. Uses 1 of your 3 free emails left this month.');
  });
  it('the allowance ran out in another window', async () => {
    mocks.read.mockResolvedValue(usage({ gift: gift(1) }));
    const view = await open();
    const call = (await begin(view))!;
    mocks.read.mockResolvedValue(usage({ gift: gift(0) }));
    expect(await fail(call, refusal('AI_ALLOWANCE_USED', 402))).toContain('They return on February 1.');
  });
  it('the ledger cannot be reached: nothing is sent until it can', async () => {
    mocks.read.mockRejectedValue(refusal('AI_LEDGER_UNAVAILABLE', 503));
    const view = await open();
    expect(view.ai().enabled).toBe(true);
    expect(await begin(view)).toBeNull();
    expect(view.ai().draftLine()).toContain('Try again shortly.');
    mocks.read.mockResolvedValue(usage());
    expect(await begin(view)).not.toBeNull();
  });
});

describe('a guest', () => {
  it('is sent to sign in before anything is asked for, and the line changes once they have', async () => {
    mocks.read.mockRejectedValue(refusal('SIGN_IN_REQUIRED', 401));
    const view = await open();
    expect(view.ai().draftLine()).toBe('Sign in to use AI writing. Your draft stays here.');
    act(() => { expect(view.ai().signInFirst()).toBe(true); });
    expect(mocks.open).toHaveBeenCalledWith({ reason: 'ai-writing', phase: 'signin' });
    act(() => mocks.auth!({ user: { id: 'u' }, isAnonymous: true }));
    mocks.read.mockResolvedValue(usage());
    act(() => mocks.auth!({ user: { id: 'u' }, isAnonymous: false }));
    await waitFor(() => expect(view.ai().draftLine()).toContain('Uses 1 of your 3'));
  });
});

describe('edits', () => {
  it('belong to the latest counted draft, count down from the answer, and stop after the included ones', async () => {
    const view0 = `opp-${n += 1}`;
    const parent = row({ opportunityId: view0 });
    mocks.read.mockResolvedValue(usage({ gift: gift(0), actions: [parent] }));
    const view = await open('email', view0);
    expect(view.ai().editLine).toBe('3 of 3 included edits left. Editing by hand is always free.');
    const first = (await begin(view, { edit: 'shorter' }))!;
    expect(first.usage).toMatchObject({ parentActionId: parent.id });
    await receive(first, { source: 'included' });
    expect(view.ai().editLine).toMatch(/^2 of 3/);
    mocks.read.mockResolvedValue(usage({ gift: gift(0), actions: [{ ...parent, editsUsed: 1 }] }));
    await receive((await begin(view, { edit: 'warmer' }))!, { source: 'included', outcome: 'released' });
    expect(view.ai().editLine).toBe('That edit did not count. 2 of 3 included edits left. Editing by hand is always free.');
    mocks.read.mockResolvedValue(usage({ gift: gift(0), actions: [{ ...parent, editsUsed: 3 }] }));
    const refused = vi.fn();
    expect(await begin(view, { edit: 'again', onRefused: refused })).toBeNull();
    expect(refused).toHaveBeenCalledWith('The 3 included edits are used. Free drafts return on February 1. Editing by hand is always free.');
  });
  it('without a counted draft nothing is sent', async () => {
    mocks.read.mockResolvedValue(usage());
    const view = await open();
    const refused = vi.fn();
    expect(await begin(view, { edit: 'shorter', onRefused: refused })).toBeNull();
    expect(refused).toHaveBeenCalledWith('AI edits come with an AI draft. Generate one first. Editing by hand is always free.');
  });
});
