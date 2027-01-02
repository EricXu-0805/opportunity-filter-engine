/** One writing window's side of the ledger: what it says, which id it sends, and when it sends nothing. */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook, waitFor } from '@testing-library/react';

const mocks = vi.hoisted(() => ({ read: vi.fn(), open: vi.fn(), auth: null as ((state: { user: { id: string } | null; isAnonymous: boolean }) => void) | null }));
vi.mock('./api', () => ({ getAiUsage: () => mocks.read() }));
vi.mock('./supabase', () => ({ onAuthChange: (cb: typeof mocks.auth) => { mocks.auth = cb; return () => { mocks.auth = null; }; } }));
const modal = vi.hoisted(() => ({ open: false, phase: 'signin' }));
vi.mock('./auth-modal-context', () => ({ useAuthModal: () => ({ ...modal, openModal: mocks.open }) }));

import { applyReceipt, type AiAction, type AiReceipt, type AiUsage } from './ai-usage';
import { STORAGE_KEYS } from './storage-keys';
import { refreshAiUsage, useAiWriting, type AiCall } from './use-ai-usage';

const usage = (over: Partial<AiUsage> = {}): AiUsage => ({
  gift: { email: 3, resume: 1, resetsAt: '2027-02-01T00:00:00+00:00' }, package: { email: 0, resume: 0, nextExpiresAt: null },
  balanceCents: 0, includedEdits: 3, prices: { email: 80, resume: 80, edit: 10 }, freeRepeats: { email: 2, resume: 39, edit: 2 }, actions: [], ...over,
});
const gift = (email: number, resume = 1) => ({ email, resume, resetsAt: '2027-02-01T00:00:00+00:00' });
const row = (over: Partial<AiAction>): AiAction => ({ id: crypto.randomUUID(), kind: 'email', parentId: null, opportunityId: 'opp', state: 'charged',
  source: 'gift', cents: 0, createdAt: new Date().toISOString(), settledAt: new Date().toISOString(), editsUsed: 0, freeLeft: 2, freeUntil: null, ...over });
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
  mocks.read.mockReset(); mocks.open.mockReset(); localStorage.clear(); Object.assign(modal, { open: false, phase: 'signin' });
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
    expect(await fail(call, refusal('SIGN_IN_REQUIRED', 401))).toContain('Nothing has run yet. Click again to go ahead.');
    expect(view.ai().draftLine()).toBe('Nothing has run yet. Click again to go ahead. Uses 1 of your 3 free emails left this month.');
  });
  it('a first read that does not answer never holds a click back', async () => {
    let answer!: (value: 'off') => void;
    mocks.read.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    const view = await open();
    const call = view.ai().begin();
    // Every test shares the one read in flight.
    await act(async () => answer('off'));
    expect(call).not.toBeInstanceOf(Promise);
    expect((call as AiCall).usage).toBeUndefined();
  });
  it.each([undefined, 'shorter'])('on, but the first read failed: the server refuses the click that names no action, and the price is shown before the next (edit %s)', async (edit) => {
    const id = `opp-${n += 1}`;
    mocks.read.mockRejectedValue(refusal('HTTP_502', 502));
    const view = await open('email', id);
    const call = view.ai().begin({ edit }) as AiCall;
    expect(call.usage).toBeUndefined();
    mocks.read.mockResolvedValue(usage({ gift: gift(0), balanceCents: 240, actions: [row({ opportunityId: id, editsUsed: 3 })] }));
    const said = await fail(call, refusal('AI_ACTION_ID_REQUIRED'));
    expect(said).toBe(edit ? 'Nothing has run yet. Click again to go ahead. The 3 included edits are used. The next one uses $0.10 of your $2.40 balance.'
      : 'Nothing has run yet. Click again to go ahead. Uses $0.80 of your $2.40 balance.');
    expect(edit ? view.ai().editLine : view.ai().draftLine()).toBe(said);
    expect((await begin(view, { edit }))!.usage!.actionId).toMatch(/^[0-9a-f-]{36}$/);
  });
  it('on, and the draft is still being written elsewhere: says only that', async () => {
    const id = `opp-${n += 1}`;
    const view = await open('resume', id);
    const call = view.ai().begin() as AiCall;
    mocks.read.mockResolvedValue(usage({ gift: gift(3, 0), actions: [row({ kind: 'resume', opportunityId: id, state: 'held', settledAt: null, freeLeft: 0 })] }));
    const text = 'This one is still being written. Try again in a minute; it counts once.';
    expect(await fail(call, refusal('AI_ACTION_ID_REQUIRED'))).toBe(text);
    expect(view.ai().draftLine()).toBe(text);
  });
  it('on, and the allowance still cannot be read: nothing goes out until it can', async () => {
    mocks.read.mockRejectedValue(refusal('HTTP_502', 502));
    const view = await open();
    expect(await fail(view.ai().begin() as AiCall, refusal('AI_ACTION_ID_REQUIRED'))).toContain('could not be checked, so AI writing cannot run right now');
    expect(view.ai().draftLine()).toBe('Your AI allowance could not be checked, so AI writing cannot run right now. Try again shortly.');
    expect(await begin(view)).toBeNull();
  });
});

describe('drafts', () => {
  it('says what the next one uses, then counts from the answer and reads again', async () => {
    mocks.read.mockResolvedValue(usage());
    const view = await open();
    expect(view.ai().draftLine()).toBe('Uses 1 of your 3 free emails left this month.');
    const call = (await begin(view))!;
    const reads = mocks.read.mock.calls.length;
    let answer!: (value: AiUsage) => void;
    mocks.read.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    await receive(call, {});
    expect(view.ai().draftLine(true)).toBe('Used 1 free email. 2 left this month.');
    expect(mocks.read.mock.calls.length).toBeGreaterThan(reads);
    await act(async () => answer(usage({ gift: gift(1) })));
    // Another window used one meanwhile.
    expect(view.ai().draftLine(true)).toBe('Used 1 free email. 1 left this month.');
    mocks.read.mockResolvedValue(usage({ gift: gift(2) }));
    await act(async () => { await refreshAiUsage(); });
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
    const until = (hours: number) => ({ freeUntil: new Date(Date.now() + hours * 3600_000).toISOString() });
    mocks.read.mockResolvedValue(usage({ gift: gift(3, 0), actions: [row({ kind: 'resume', id: write.usage!.actionId, opportunityId: view.id, freeLeft: 38, ...until(24) })] }));
    await receive(write, {});
    const other = await open('resume', view.id);
    expect(other.ai().draftLine()).toMatch(/^Uses nothing more until .+: this résumé already counted\.$/);
    expect((await begin(other))!.usage!.actionId).toBe(write.usage!.actionId);
    // A day later, or 40 requests on, it is a new one, and no window says otherwise.
    mocks.read.mockResolvedValue(usage({ actions: [row({ kind: 'resume', id: write.usage!.actionId, opportunityId: view.id, freeLeft: 0, ...until(3) })] }));
    expect((await open('resume', view.id)).ai().draftLine()).toBe('Uses your last free résumé this month.');
    expect((await begin(other))!.usage!.actionId).not.toBe(write.usage!.actionId);
  });
  it('a later step that rewrote nothing does not read as still being written while the page reads again', async () => {
    mocks.read.mockResolvedValue(usage());
    const view = await open('resume');
    const call = (await begin(view))!;
    // The read after the first step meets the second one running, with the unit set aside.
    mocks.read.mockResolvedValue(usage({ gift: gift(3, 0), actions: [row({ kind: 'resume', id: call.usage!.actionId, opportunityId: view.id, state: 'held', settledAt: null, freeLeft: 0 })] }));
    await act(async () => call.usage!.onReceipt({ actionId: call.usage!.actionId, outcome: 'released', source: 'gift', cents: 0 }));
    let answer!: (value: AiUsage) => void;
    mocks.read.mockReturnValue(new Promise((resolve) => { answer = resolve; }));
    await receive(call, { outcome: 'released' });
    const before = view.ai().draftLine();
    await act(async () => answer(usage()));
    expect([before, view.ai().draftLine()]).toEqual(Array(2).fill('No line was rewritten, so nothing was used. Uses your last free résumé this month.'));
  });
  it.each([
    ['from the balance', { source: 'balance', cents: 80 }, { balanceCents: 80 }, { balanceCents: 160 }],
    ['from a package', { source: 'package' }, { package: { email: 0, resume: 1, nextExpiresAt: null } }, { package: { email: 0, resume: 2, nextExpiresAt: null } }],
  ] as const)('a released row read as held gives back what was set aside %s', (_name, over, held, back) => {
    const known = row({ kind: 'resume', state: 'held', settledAt: null, freeLeft: 0, ...over });
    const receipt: AiReceipt = { actionId: known.id, outcome: 'released', source: over.source, cents: 0 };
    const before = usage({ gift: gift(3, 0), ...held, actions: [known] });
    const after = { ...before, ...back, actions: [{ ...known, state: 'released' }] };
    expect(applyReceipt(before, receipt, { kind: 'resume', parentId: null, opportunityId: 'opp', freeLeft: 0 })).toEqual(after);
    // A second receipt for the same row gives nothing more.
    expect(applyReceipt(after as AiUsage, receipt, { kind: 'resume', parentId: null, opportunityId: 'opp', freeLeft: 0 })).toEqual(after);
  });
  it('a released edit read as held is off its draft again', () => {
    const draft = row({ editsUsed: 2 });
    const known = row({ kind: 'edit', parentId: draft.id, state: 'held', source: 'included', settledAt: null, freeLeft: 0 });
    const after = applyReceipt(usage({ gift: gift(2), actions: [known, draft] }), { actionId: known.id, outcome: 'released', source: 'included', cents: 0 },
      { kind: 'edit', parentId: draft.id, opportunityId: 'opp', freeLeft: 0 });
    expect([after.gift.email, after.actions.map(({ state, editsUsed }) => [state, editsUsed])]).toEqual([2, [['released', 0], ['charged', 1]]]);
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
    mocks.read.mockResolvedValue(usage({ gift: gift(0), balanceCents: 160 }));
    await receive(call, { source: 'balance', cents: 80 });
    expect(view.ai().draftLine(true)).toBe('Used $0.80. $1.60 left in your balance.');
  });
});

describe('refusals', () => {
  it.each([
    ['AI_ACTION_IN_PROGRESS', 'This one is still being written. Try again in a minute; it counts once.', true],
    ['AI_ACTION_FINISHED', 'That draft is finished. Generate again to start a new one.', false],
    ['AI_ACTION_CONFLICT', 'That draft could not be continued, and nothing was used. Generate again to start a new one.', false],
    ['AI_LEDGER_UNAVAILABLE', 'Your AI allowance could not be checked, so AI writing cannot run right now. Try again shortly.', true],
    ['SIGN_IN_UNCHECKED', 'Your AI allowance could not be checked, so AI writing cannot run right now. Try again shortly.', true],
  ])('%s', async (code, text, same) => {
    mocks.read.mockResolvedValue(usage());
    const view = await open();
    const call = (await begin(view))!;
    expect(await fail(call, refusal(code))).toBe(text);
    expect(view.ai().draftLine()).toContain(text);
    expect((await begin(view))!.usage!.actionId === call.usage!.actionId).toBe(same);
  });
  it.each([
    ['en', 'Too many résumés today ended without a rewritten line. You can start another after Jan 2, 6:00 PM.', 'This draft is too short for an AI edit. Generate a new email instead'],
    ['zh', '今天有多份简历都没有改写出内容，1月2日 18:00 后可以再开始新的一份。', '这份草稿太短，还不能用 AI 修改。请重新生成一封邮件'],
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

      const id = `opp-${n += 1}`;
      mocks.read.mockResolvedValue(usage({ actions: [row({ opportunityId: id })] }));
      const email = await open('email', id, locale);
      const text = await fail((await begin(email, { edit: 'longer' }))!, refusal('AI_EDIT_NEEDS_DRAFT', 422));
      expect(text).toContain(short);
      expect(email.ai().editLine).toContain(short);
      for (const line of [said, text]) expect(line).not.toMatch(/try again|再试|重试/i);
    } finally { vi.unstubAllEnvs(); vi.restoreAllMocks(); }
  });
  it('a failure the server names used nothing and leaves the page its own message', async () => {
    mocks.read.mockResolvedValue(usage());
    const view = await open();
    expect(await fail((await begin(view))!, refusal('REQUEST_LANE_FULL', 503))).toBeNull();
    expect(view.ai().draftLine()).toBe('Nothing was used. Uses 1 of your 3 free emails left this month.');
  });
  it.each([refusal('HTTP_500', 500), refusal('HTTP_520', 520), refusal('HTTP_524', 524), refusal('http_error', 520)])('an error that is not our server\'s own may have lost the answer ($message $status)', async (error) => {
    mocks.read.mockResolvedValue(usage());
    const view = await open();
    expect(await fail((await begin(view))!, error)).toBeNull();
    expect(view.ai().draftLine()).toBe('No answer arrived. Try again: it will not count twice.');
  });
  it('the allowance ran out in another window', async () => {
    mocks.read.mockResolvedValue(usage({ gift: gift(1) }));
    const view = await open();
    const call = (await begin(view))!;
    mocks.read.mockResolvedValue(usage({ gift: gift(0) }));
    expect(await fail(call, refusal('AI_ALLOWANCE_USED', 402))).toContain('They return on February 1.');
  });
  it('a free one is not used by a click on a line that said nothing more would be', async () => {
    const id = `opp-${n += 1}`;
    const counted = row({ kind: 'resume', opportunityId: id, freeLeft: 1, freeUntil: new Date(Date.now() + 3_600_000).toISOString() });
    mocks.read.mockResolvedValue(usage({ actions: [counted] }));
    const view = await open('resume', id);
    expect(view.ai().draftLine()).toContain('Uses nothing more until');
    mocks.read.mockResolvedValue(usage({ actions: [{ ...counted, freeLeft: 0 }] }));
    expect(await begin(view)).toBeNull();
    expect(view.ai().draftLine()).toContain('Nothing has run yet. Click again to go ahead. Uses your last free résumé');
    expect((await begin(view))!.usage!.actionId).not.toBe(counted.id);
  });
  it('a finished id is not sent again while the allowance cannot be read', async () => {
    const id = `opp-${n += 1}`;
    const counted = row({ kind: 'resume', opportunityId: id, freeLeft: 1, freeUntil: new Date(Date.now() + 3_600_000).toISOString() });
    mocks.read.mockResolvedValue(usage({ actions: [counted] }));
    const view = await open('resume', id);
    const call = (await begin(view))!;
    expect(call.usage!.actionId).toBe(counted.id);
    mocks.read.mockRejectedValue(refusal('HTTP_502', 502));
    await fail(call, refusal('AI_ACTION_FINISHED'));
    expect(view.ai().draftLine()).not.toContain('Uses nothing more');
    expect((await begin(view))!.usage!.actionId).not.toBe(counted.id);
  });
  it('the ledger cannot be reached: nothing is sent until it can', async () => {
    mocks.read.mockRejectedValue(refusal('AI_LEDGER_UNAVAILABLE', 503));
    const view = await open();
    expect(view.ai().enabled).toBe(true);
    expect(await begin(view)).toBeNull();
    expect(view.ai().draftLine()).toContain('Try again shortly.');
    mocks.read.mockResolvedValue(usage());
    expect(await begin(view)).toBeNull();
    expect(view.ai().draftLine()).toBe('Nothing has run yet. Click again to go ahead. Uses 1 of your 3 free emails left this month.');
    expect(await begin(view)).not.toBeNull();
  });
});

describe('a guest', () => {
  it('is sent to sign in before anything is asked for, and the line changes once they have', async () => {
    mocks.read.mockRejectedValue(refusal('SIGN_IN_REQUIRED', 401));
    const view = await open();
    expect(view.ai().draftLine()).toBe('Sign in to use AI writing. If you have written anything here, copy it first; we try to bring it along.');
    // Signing in alone brings no edits: they belong to an AI draft.
    expect(view.ai().editLine).toBe('AI edits come with AI drafts made in your account. Sign in first; if you have written anything here, copy it before that. Editing by hand is always free.');
    act(() => { expect(view.ai().signInFirst()).toBe(true); });
    expect(mocks.open).toHaveBeenCalledWith({ reason: 'ai-writing', phase: 'signin' });
    act(() => mocks.auth!({ user: { id: 'u' }, isAnonymous: true }));
    mocks.read.mockResolvedValue(usage());
    act(() => mocks.auth!({ user: { id: 'u' }, isAnonymous: false }));
    await waitFor(() => expect(view.ai().draftLine()).toContain('Uses 1 of your 3'));
  });
  it('is told to save first where a sign-in brings along only what was saved', async () => {
    mocks.read.mockRejectedValue(refusal('SIGN_IN_REQUIRED', 401));
    const view = renderHook(() => useAiWriting({ active: true, kind: 'resume', opportunityId: 'opp-save', locale: 'en', guestLine: 'guestSave' }));
    await act(async () => {});
    expect(view.result.current.draftLine()).toBe('Sign in to use AI writing. Save this draft first so it comes with you.');
  });
});

describe('the draft a sign-in from the AI button may carry', () => {
  const marker = () => localStorage.getItem(STORAGE_KEYS.AI_SIGN_IN_DRAFT);
  it.each([['dismissed', 'signin', false], ['closed once the link is in the mail', 'sent', true]])('%s', async (_name, phase, kept) => {
    mocks.read.mockRejectedValue(refusal('SIGN_IN_REQUIRED', 401));
    const view = await open();
    act(() => { view.ai().signInFirst(); });
    Object.assign(modal, { open: true }); view.rerender({ slot: 'warm' });
    expect(marker()).not.toBeNull();
    Object.assign(modal, { phase }); view.rerender({ slot: 'warm' });
    Object.assign(modal, { open: false }); view.rerender({ slot: 'warm' });
    expect(marker() !== null).toBe(kept);
  });
});

describe('an action whose answer was lost', () => {
  const held = 'This one is still being written. Try again in a minute; it counts once.';
  const promised = 'No answer arrived. Try again: it will not count twice.';
  const timeout = () => Object.assign(new Error('x'), { code: 'timeout' });
  it.each([['email', 'lost'], ['email', 'stopped'], ['resume', 'lost'], ['resume', 'stopped']] as const)('the last %s, %s and still held: says so and lets the same id go out again', async (kind, how) => {
    mocks.read.mockResolvedValue(usage({ gift: gift(1, 1) }));
    const view = await open(kind);
    const call = (await begin(view))!;
    mocks.read.mockResolvedValue(usage({ gift: gift(0, 0), actions: [row({ id: call.usage!.actionId, kind, state: 'held', settledAt: null, freeLeft: 0, opportunityId: view.id })] }));
    if (how === 'lost') await fail(call, refusal('REQUEST_TIMEOUT', 408)); else await act(async () => call.stopped());
    expect(view.ai().draftLine()).toBe(held);
    expect((await begin(view))!.usage!.actionId).toBe(call.usage!.actionId);
    expect((await open(kind, view.id)).ai().draftLine()).toBe(held);
  });
  it('a résumé held for this opportunity by another window is the one that goes on', async () => {
    const id = `opp-${n += 1}`, other = row({ kind: 'resume', state: 'held', freeLeft: 0, opportunityId: id });
    mocks.read.mockResolvedValue(usage({ gift: gift(3, 0), actions: [other] }));
    const view = await open('resume', id);
    expect([view.ai().draftLine(), view.ai().quietLine]).toEqual([held, held]);
    expect((await begin(view))!.usage!.actionId).toBe(other.id);
  });
  it('the last included edit, held and then counted, can be asked for again', async () => {
    const id = `opp-${n += 1}`, parent = row({ opportunityId: id, editsUsed: 2 });
    mocks.read.mockResolvedValue(usage({ gift: gift(0), actions: [parent] }));
    const view = await open('email', id);
    const call = (await begin(view, { edit: 'shorter' }))!;
    for (const [state, freeLeft, text] of [['held', 0, held], ['charged', 2, promised]] as const) {
      mocks.read.mockResolvedValue(usage({ gift: gift(0), actions: [row({ id: call.usage!.actionId, kind: 'edit', parentId: parent.id, state, freeLeft, source: 'included' }), { ...parent, editsUsed: 3 }] }));
      await fail(call, timeout());
      expect(view.ai().editLine).toBe(text);
      expect((await begin(view, { edit: 'shorter' }))!.usage!.actionId).toBe(call.usage!.actionId);
    }
    const refused = vi.fn();
    expect(await begin(view, { edit: 'warmer', onRefused: refused })).toBeNull();
  });
  it('a repeat is promised only while the server has a free one left', async () => {
    mocks.read.mockResolvedValue(usage());
    const view = await open();
    const call = (await begin(view))!;
    const charged = (freeLeft: number) => mocks.read.mockResolvedValue(usage({ gift: gift(2), actions: [row({ id: call.usage!.actionId, opportunityId: view.id, freeLeft })] }));
    charged(2);
    await fail(call, timeout());
    expect(view.ai().draftLine()).toBe(promised);
    const again = (await begin(view))!;
    charged(1);
    await fail(again, refusal('MODEL_FAILED', 500));
    expect(view.ai().draftLine()).toBe('Nothing was used. Uses nothing more: this email already counted.');
    const last = (await begin(view))!;
    expect(last.usage!.actionId).toBe(call.usage!.actionId);
    charged(0);
    await fail(last, timeout());
    expect(view.ai().draftLine()).toBe('No answer arrived, and this one may have counted. Trying again can count as a new one. Uses 1 of your 2 free emails left this month.');
    expect((await begin(view))!.usage!.actionId).not.toBe(call.usage!.actionId);
  });
  it('when the server cannot be asked, the page goes by its own count of tries', async () => {
    mocks.read.mockResolvedValue(usage());
    const view = await open();
    for (const text of [promised, promised, 'No answer arrived, and this one may have counted.']) {
      mocks.read.mockResolvedValue(usage());
      const call = (await begin(view))!;
      mocks.read.mockRejectedValue(refusal('NETWORK_ERROR', 0));
      await fail(call, timeout());
      expect(view.ai().draftLine()).toContain(text);
    }
  });
  it.each([['package', 0, { package: { email: 0, resume: 3, nextExpiresAt: null } }, { package: { email: 0, resume: 2, nextExpiresAt: null } }, 'Used 1 résumé from your package. 2 left.'],
    ['balance', 80, { balanceCents: 240 }, { balanceCents: 160 }, 'Used $0.80. $1.60 left in your balance.']] as const)('read again while it was held, the %s is not taken off twice', async (source, cents, before, after, text) => {
    mocks.read.mockResolvedValue(usage({ gift: gift(0, 0), ...before }));
    const view = await open('resume');
    const call = (await begin(view))!;
    mocks.read.mockResolvedValue(usage({ gift: gift(0, 0), ...after, actions: [row({ id: call.usage!.actionId, kind: 'resume', state: 'held', source, cents, freeLeft: 0, opportunityId: view.id })] }));
    await act(async () => { await refreshAiUsage(); });
    mocks.read.mockRejectedValue(refusal('NETWORK_ERROR', 0));
    await receive(call, { source, cents });
    expect(view.ai().draftLine()).toBe(text);
    // And the next step goes on under the same id, though nothing could be read since.
    expect((await begin(view))!.usage!.actionId).toBe(call.usage!.actionId);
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
    mocks.read.mockResolvedValue(usage({ gift: gift(0), actions: [{ ...parent, editsUsed: 1 }] }));
    await receive(first, { source: 'included' });
    expect(view.ai().editLine).toMatch(/^2 of 3/);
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
    expect(refused).toHaveBeenCalledWith('To use AI edits here, generate a new AI draft. Editing by hand is always free.');
  });
  // The button of a tone that has its AI draft shows that draft and makes no new one, until the window is opened again.
  it.each([['used up', 3, 'The 3 included edits are used. For 3 more, generate a new AI draft in a tone you have not used yet, or close and reopen this window to use this one again. Editing by hand is always free.'],
    ['never counted', null, 'To use AI edits here, generate a new AI draft in a tone you have not used yet, or close and reopen this window to use this one again. Editing by hand is always free.'],
  ] as const)('edits %s in a tone that already has its draft: points to an unused tone or a reopened window', async (_name, editsUsed, text) => {
    const id = `opp-${n += 1}`, refused = vi.fn();
    mocks.read.mockResolvedValue(usage({ actions: editsUsed === null ? [] : [row({ opportunityId: id, editsUsed })] }));
    const view = renderHook(({ slotTaken }) => useAiWriting({ active: true, kind: 'email', opportunityId: id, locale: 'en', slot: 'warm', slotTaken }), { initialProps: { slotTaken: true } });
    await act(async () => {});
    expect(view.result.current.editLine).toBe(text);
    await act(async () => { expect(await view.result.current.begin({ edit: 'shorter', onRefused: refused })).toBeNull(); });
    expect(refused).toHaveBeenCalledWith(text);
    view.rerender({ slotTaken: false });
    expect(view.result.current.editLine).not.toContain('reopen');
  });
  it.each(['email', 'resume'] as const)('without a counted %s and with none left, never asks for a new one', async (kind) => {
    mocks.read.mockResolvedValue(usage({ gift: gift(0, 0) }));
    const view = await open(kind);
    const refused = vi.fn();
    expect(await begin(view, { edit: 'shorter', onRefused: refused })).toBeNull();
    expect(refused).toHaveBeenCalledWith(view.ai().editLine);
    expect(view.ai().editLine).toContain(`Your free ${kind === 'email' ? 'emails' : 'résumés'} for this month are used. They return on February 1.`);
  });
});
