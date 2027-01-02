import { test, expect, type Page, type Route } from '@playwright/test';
import { en, zh } from '../src/i18n/dictionaries';
import { STORAGE_KEYS } from '../src/lib/storage-keys';
import { ACTIONABLE_LISTING_ID as ID } from './actionable-listing.cjs';
import { account, ledger, mailbox, mailedLink, PROFILE, prepare, signedIn } from './ai-usage-fixture';

/**
 * AI writing with the usage ledger on and off, in a real browser: what a
 * student is told before and after each click, and what each request carries.
 * English at desktop width, Chinese at 375 px.
 */
test.use({ timezoneId: 'America/Chicago' });
// A page may still be reading when a test is done.
test.afterEach(({ page }) => page.context().unrouteAll({ behavior: 'ignoreErrors' }));

async function setup(page: Page, project: string) {
  const locale = project === 'mobile-chrome' ? 'zh' as const : 'en' as const;
  if (locale === 'zh') await page.setViewportSize({ width: 375, height: 740 });
  await prepare(page, locale);
  const copy = locale === 'zh' ? zh : en;
  const line = page.getByTestId('cold-email-ai-usage'), edits = page.getByTestId('cold-email-edit-usage');
  return {
    locale, copy, line, edits,
    say: (text: string, vars: Record<string, string | number> = {}) => text.replace(/\{(\w+)\}/g, (_all, key: string) => String(vars[key])),
    generate: page.getByRole('button', { name: copy.coldEmail.generateAiDraft, exact: true }),
    resets: locale === 'zh' ? '2月1日' : 'February 1',
    openEmail: async () => {
      await page.goto('/favorites');
      await page.getByRole('button', { name: locale === 'zh' ? '起草邮件' : 'Draft email', exact: true }).click();
      await expect(page.locator('#cold-email-body')).toHaveValue(/Ledger student/);
    },
    ask: async (text: string) => {
      await page.getByRole('textbox', { name: copy.coldEmail.requestLabel, exact: true }).fill(text);
      await page.getByRole('button', { name: copy.coldEmail.submitRequest, exact: true }).click();
    },
  };
}
const wide = (page: Page) => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);

test('off: nothing about usage is on a page or in a request', async ({ page, request }, info) => {
  const ui = await setup(page, info.project.name);
  const state = await ledger(page, { on: false });
  // The real backend's own answer with the switch off.
  await page.context().unroute('**/api/ai-usage');
  const read = page.waitForResponse('**/api/ai-usage').then((response) => response.json());
  await signedIn(page, (await account(request)).session);
  await ui.openEmail();
  expect(await read).toEqual({ enabled: false });
  await ui.generate.click();
  await expect(page.locator('#cold-email-body')).toHaveValue(/^AI draft/);
  await ui.ask('Shorter');
  await expect.poll(() => state.calls.length).toBe(2);
  await expect(ui.line).toHaveCount(0);
  await expect(ui.edits).toHaveCount(0);
  for (const call of state.calls) {
    expect(call.body).not.toHaveProperty('action_id');
    expect(call.body).not.toHaveProperty('parent_action_id');
  }
  expect(state.calls[1]).toMatchObject({ path: '/api/cold-email/refine', authorization: null });
  await page.goto('/account');
  await expect(page.getByRole('heading', { name: ui.copy.account.planTitle })).toBeVisible();
  await expect(page.getByTestId('ai-usage-card')).toHaveCount(0);
  await page.goto('/dashboard');
  await expect(page.getByTestId('corpus-freshness')).toBeVisible();
  await expect(page.getByTestId('dashboard-ai-usage')).toHaveCount(0);
});

test('off: a slow answer about usage does not hold a click back', async ({ page, request }, info) => {
  const ui = await setup(page, info.project.name);
  const state = await ledger(page, { on: false });
  let asked = 0;
  await page.context().route('**/api/ai-usage', () => { asked += 1; });
  await signedIn(page, (await account(request)).session);
  await ui.openEmail();
  await expect.poll(() => asked).toBeGreaterThan(0);
  await ui.generate.click();
  await expect.poll(() => state.calls.length, { timeout: 3_000 }).toBe(1);
  expect(state.calls[0].body).not.toHaveProperty('action_id');
  await expect(page.locator('#cold-email-body')).toHaveValue(/^AI draft/);
});

test('on, but the page could not learn it: the first click charges nothing and brings the price', async ({ page, request }, info) => {
  const ui = await setup(page, info.project.name);
  const { aiUsage } = ui.copy;
  const state = await ledger(page, { emails: 0, balance: 240 });
  const down = (route: Route) => route.fulfill({ status: 502, body: 'bad gateway' });
  const read = page.waitForResponse('**/api/ai-usage');
  await page.context().route('**/api/ai-usage', down);
  await signedIn(page, (await account(request)).session);
  await ui.openEmail();
  await read;
  await expect(ui.line).toHaveCount(0);
  await page.context().unroute('**/api/ai-usage', down);
  await ui.generate.click();
  await expect(ui.line).toHaveText(`${aiUsage.changed} ${ui.say(aiUsage.balance, { price: '$0.80', balance: '$2.40' })}`);
  expect(state.calls.map(({ body }) => 'action_id' in body)).toEqual([false]);
  expect([state.balance, state.rows.length]).toEqual([240, 0]);
  await expect(page.getByTestId('cold-email-chat-history')).not.toContainText(ui.copy.coldEmail.aiFailed);
  await ui.generate.click();
  await expect(ui.line).toHaveText(ui.say(aiUsage.usedBalance, { price: '$0.80', balance: '$1.60' }));
  expect([state.balance, state.rows.length]).toEqual([160, 1]);
});

test('on: the last free e-mail, still being written when its window is opened again, reads as that and not as used up', async ({ page, request }, info) => {
  const ui = await setup(page, info.project.name);
  const { aiUsage } = ui.copy;
  const state = await ledger(page, { emails: 1 });
  let id = '';
  const writing = (route: Route) => { id = (route.request().postDataJSON() as { action_id: string }).action_id; };
  await page.context().route('**/api/cold-email/stream', writing);
  await signedIn(page, (await account(request)).session);
  await ui.openEmail();
  await ui.generate.click();
  await expect.poll(() => id).not.toBe('');
  // What a hold does to the summary.
  state.emails = 0;
  state.rows = [{ action_id: id, kind: 'email', parent_action_id: null, opportunity_id: ID, state: 'held', source: 'gift', cents: 0, created_at: new Date().toISOString(), settled_at: null }];
  await page.keyboard.press('Escape');
  await expect(page.locator('#cold-email-body')).toHaveCount(0);
  await page.context().unroute('**/api/cold-email/stream', writing);
  await page.getByRole('button', { name: ui.locale === 'zh' ? '起草邮件' : 'Draft email', exact: true }).click();
  await expect(ui.line).toHaveText(aiUsage.inProgress);
  await ui.generate.click();
  await expect.poll(() => state.calls.length).toBe(1);
  await expect(ui.line).toHaveText(aiUsage.inProgress);
  state.rows = state.rows.map((row) => ({ ...row, state: 'charged', settled_at: new Date().toISOString() }));
  await ui.generate.click();
  await expect(page.locator('#cold-email-body')).toHaveValue(/^AI draft/);
  expect(state.calls.map(({ body }) => body.action_id)).toEqual([id, id]);
  expect(await wide(page)).toBe(0);
});

test('on: an e-mail, its three edits, the end of the allowance, and the account page', async ({ page, request }, info) => {
  const ui = await setup(page, info.project.name);
  const { aiUsage } = ui.copy;
  const state = await ledger(page, { emails: 2 });
  await signedIn(page, (await account(request)).session);
  await ui.openEmail();
  await expect(ui.line).toHaveText(ui.say(aiUsage.email.gift, { n: 2 }));
  await expect(ui.edits).toHaveText(aiUsage.edit.noDraft);
  await ui.generate.click();
  await expect(ui.line).toHaveText(ui.say(aiUsage.email.used, { n: 1 }));
  for (const [index, left] of [2, 1, 0].entries()) {
    await ui.ask(`Edit ${index}`);
    await expect(ui.edits).toHaveText(left ? ui.say(aiUsage.edit.left, { n: left, total: 3 }) : ui.say(aiUsage.edit.usedOtherTone, { total: 3 }));
  }
  const draft = state.calls[0];
  expect(draft.authorization).toMatch(/^Bearer /);
  expect(state.calls.slice(1).map(({ body }) => body.parent_action_id)).toEqual(Array(3).fill(draft.body.action_id));
  expect(new Set(state.calls.map(({ body }) => body.action_id)).size).toBe(4);
  await ui.ask('A fourth edit');
  await expect(page.getByTestId('cold-email-chat-history')).toContainText(ui.say(aiUsage.edit.usedOtherTone, { total: 3 }));
  expect(state.calls).toHaveLength(4);

  // Another tone is another e-mail, and the last one.
  await page.getByRole('button', { name: ui.copy.coldEmail.tone.lively, exact: true }).click();
  await expect(ui.line).toHaveText(aiUsage.email.giftLast);
  await expect(ui.edits).toHaveText(ui.say(aiUsage.edit.usedNewDraft, { total: 3 }));
  await ui.generate.click();
  await expect(ui.line).toHaveText(ui.say(aiUsage.email.usedLast, { date: ui.resets }));
  await page.getByRole('button', { name: ui.copy.coldEmail.tone.friendly, exact: true }).click();
  await expect(ui.line).toHaveText(ui.say(aiUsage.email.usedUp, { date: ui.resets }));
  await ui.generate.click();
  await expect(ui.generate).toBeEnabled();
  expect(state.calls).toHaveLength(5);
  await expect(page.getByTestId('cold-email-chat-history')).not.toContainText(ui.copy.coldEmail.aiFailed);
  expect(await wide(page)).toBe(0);

  await page.goto('/account');
  const card = page.getByTestId('ai-usage-card');
  await expect(card).toContainText(ui.say(aiUsage.account.resets, { date: ui.resets }));
  await card.getByText(ui.say(aiUsage.account.history, { n: 5 })).click();
  await expect(card.getByRole('listitem')).toHaveCount(5);
  await expect(card.getByRole('listitem').first()).toContainText(aiUsage.account.source.gift.email);
  expect(await wide(page)).toBe(0);
  await page.goto('/dashboard');
  await expect(page.getByTestId('dashboard-ai-usage')).toContainText(ui.say(aiUsage.dashboard, { emails: 0, resumes: 1 }));
  await page.getByTestId('dashboard-ai-usage').getByRole('link').click();
  await expect(page).toHaveURL(/\/account$/);
});

test('on: with the edits used up, the same tone takes a new draft once the window is opened again', async ({ page, request }, info) => {
  const ui = await setup(page, info.project.name);
  const { aiUsage } = ui.copy;
  const state = await ledger(page, { emails: 2 });
  await signedIn(page, (await account(request)).session);
  await ui.openEmail();
  await expect(ui.line).toHaveText(ui.say(aiUsage.email.gift, { n: 2 }));
  await ui.generate.click();
  // Said once the draft is in the editor.
  await expect(ui.line).toHaveText(ui.say(aiUsage.email.used, { n: 1 }));
  for (const left of [2, 1]) {
    await ui.ask(`Edit, ${left} left`);
    await expect(ui.edits).toHaveText(ui.say(aiUsage.edit.left, { n: left, total: 3 }));
  }
  await ui.ask('The last edit');
  await expect(ui.edits).toHaveText(ui.say(aiUsage.edit.usedOtherTone, { total: 3 }));
  await page.keyboard.press('Escape');
  await expect(page.locator('#cold-email-body')).toHaveCount(0);
  await page.getByRole('button', { name: ui.locale === 'zh' ? '起草邮件' : 'Draft email', exact: true }).click();
  await expect(ui.line).toHaveText(aiUsage.email.giftLast);
  await ui.generate.click();
  await expect(ui.edits).toHaveText(ui.say(aiUsage.edit.left, { n: 3, total: 3 }));
  expect(state.calls).toHaveLength(5);
});

test('on: a template and every refusal say what happened, and none reads as an AI failure', async ({ page, request }, info) => {
  const ui = await setup(page, info.project.name);
  const { aiUsage } = ui.copy;
  const state = await ledger(page, { rewrites: false });
  await signedIn(page, (await account(request)).session);
  await ui.openEmail();
  await ui.generate.click();
  await expect(ui.line).toContainText(aiUsage.email.nothing);
  await expect(ui.line).toContainText(ui.say(aiUsage.email.gift, { n: 3 }));
  for (const [status, code, text] of [[409, 'AI_ACTION_IN_PROGRESS', aiUsage.inProgress], [503, 'AI_LEDGER_UNAVAILABLE', aiUsage.unavailable],
    [503, 'SIGN_IN_UNCHECKED', aiUsage.unavailable], [409, 'AI_ACTION_FINISHED', aiUsage.finished], [409, 'AI_ACTION_CONFLICT', aiUsage.conflict]] as const) {
    const sent = state.calls.length;
    state.refuse = { status, code };
    await ui.generate.click();
    await expect.poll(() => state.calls.length).toBe(sent + 1);
    await expect(ui.line).toContainText(text);
  }
  const ids = state.calls.slice(1).map(({ body }) => body.action_id);
  // The same draft until the server will not take its id again.
  expect(new Set(ids.slice(0, 4)).size).toBe(1);
  expect(ids[4]).not.toBe(ids[3]);
  await expect(page.getByTestId('cold-email-chat-history')).not.toContainText(ui.copy.coldEmail.aiFailed);
});

test('on: a draft too short to edit and the daily résumé limit say what to do instead of trying again', async ({ page, request }, info) => {
  const ui = await setup(page, info.project.name);
  const { aiUsage, renovate } = ui.copy;
  const state = await ledger(page);
  await signedIn(page, (await account(request)).session);
  await ui.openEmail();
  await ui.generate.click();
  await expect(page.locator('#cold-email-body')).toHaveValue(/^AI draft/);
  await page.locator('#cold-email-body').fill('Dear Professor,');
  await ui.ask('Write the rest');
  await expect(page.getByTestId('cold-email-chat-history')).toContainText(aiUsage.edit.needsDraft);
  await expect(page.getByTestId('cold-email-chat-history')).not.toContainText(ui.copy.coldEmail.editFailed);
  await expect(ui.edits).toContainText(ui.say(aiUsage.edit.left, { n: 3, total: 3 }));

  await page.goto(`/opportunities/${ID}`);
  await page.getByRole('button', { name: ui.copy.card.renovateResume, exact: true }).click();
  await page.getByRole('button', { name: ui.locale === 'zh' ? '编辑经历条目' : 'Edit résumé bullets' }).click();
  const line = page.getByTestId('renovate-ai-usage');
  await expect(line).toHaveText(aiUsage.resume.giftLast);
  state.refuse = { status: 429, code: 'AI_STEPS_LIMIT' };
  await page.getByRole('button', { name: renovate.start }).click();
  // Midnight UTC, in the student's own time.
  await expect(line).toContainText(aiUsage.resume.stepsLimit.split('{time}')[0]);
  await expect(line).toContainText(ui.locale === 'zh' ? '18:00' : '6:00 PM');
});

test('on: a price is on the page before it is charged', async ({ page, request }, info) => {
  const ui = await setup(page, info.project.name);
  const { aiUsage } = ui.copy;
  const state = await ledger(page, { emails: 1, balance: 240 });
  await signedIn(page, (await account(request)).session);
  await ui.openEmail();
  await expect(ui.line).toHaveText(aiUsage.email.giftLast);
  state.emails = 0; // used in another window meanwhile
  await ui.generate.click();
  await expect(ui.line).toHaveText(`${aiUsage.changed} ${ui.say(aiUsage.balance, { price: '$0.80', balance: '$2.40' })}`);
  expect(state.calls).toHaveLength(0);
  await ui.generate.click();
  await expect(ui.line).toHaveText(ui.say(aiUsage.usedBalance, { price: '$0.80', balance: '$1.60' }));
});

for (const existing of [false, true]) {
  test(`on: a guest signs in from the AI button ${existing ? 'to an account they already have' : 'with a new address'} and keeps the draft`, async ({ page, request }, info) => {
    const ui = await setup(page, info.project.name);
    const { aiUsage, auth } = ui.copy;
    const state = await ledger(page);
    const email = existing ? (await account(request)).email : mailbox();
    await page.addInitScript(([key, value]) => { if (!localStorage.getItem('seeded')) { localStorage.setItem('seeded', '1'); localStorage.setItem(key, value); } }, [STORAGE_KEYS.PROFILE, JSON.stringify(PROFILE)] as const);
    const open = async () => {
      await page.goto(`/opportunities/${ID}`);
      await page.getByRole('button', { name: ui.copy.detail.draftEmail, exact: true }).first().click();
    };
    await open();
    await expect(page.locator('#cold-email-body')).toHaveValue(/Ledger student/);
    await expect(ui.line).toHaveText(aiUsage.guest);
    await expect(ui.edits).toHaveText(aiUsage.edit.guest);
    await page.locator('#cold-email-body').fill('Written before signing in.');
    await ui.generate.click();
    const signIn = page.locator('[role=dialog][aria-labelledby=auth-modal-title]');
    await expect(signIn).toBeVisible();
    // Escape closes the sign-in alone and gives the focus back.
    await page.keyboard.press('Escape');
    await expect(signIn).toHaveCount(0);
    await expect(ui.generate).toBeFocused();
    await expect(page.locator('#cold-email-body')).toHaveValue('Written before signing in.');
    expect(state.calls).toHaveLength(0);

    await ui.generate.click();
    await signIn.getByRole('textbox').fill(email);
    await signIn.getByRole('button', { name: auth.modal.signin.submit }).click();
    if (existing) await signIn.getByRole('button', { name: auth.modal.signin.signInExistingCta }).click();
    const mail = await page.context().newPage();
    await mail.goto(await mailedLink(request, email));
    await expect(mail.getByRole('heading', { level: 1 })).toBeVisible();
    await expect.poll(() => mail.evaluate(() => JSON.parse(localStorage.getItem('ofe_auth') ?? '{}').user?.is_anonymous)).toBe(false);
    if (existing) {
      // An account without a school is asked for one, at a moment of its own.
      const school = page.locator('[role=dialog][aria-labelledby=university-switcher-title]');
      await page.addLocatorHandler(school, () => school.getByRole('button', { name: ui.copy.universitySwitcher.closeAria, exact: true }).click());
      // Shown once everything of the guest's has moved.
      await expect(mail.getByRole('heading', { level: 1, name: auth.callback.successTitle })).toBeVisible();
      await open();
    } else {
      await page.bringToFront();
      if (await signIn.count()) await page.keyboard.press('Escape');
    }
    await expect(page.locator('#cold-email-body')).toHaveValue('Written before signing in.');
    await expect(ui.line).toHaveText(ui.say(aiUsage.email.gift, { n: 3 }));
  });
}

test('on: both steps of one résumé share an id, and an unchanged résumé uses nothing', async ({ page, request }, info) => {
  const ui = await setup(page, info.project.name);
  const { aiUsage, renovate } = ui.copy;
  const state = await ledger(page, { rewrites: false });
  await signedIn(page, (await account(request)).session);
  await page.goto(`/opportunities/${ID}`);
  await page.getByRole('button', { name: ui.copy.card.renovateResume, exact: true }).click();
  await page.getByRole('button', { name: ui.locale === 'zh' ? '编辑经历条目' : 'Edit résumé bullets' }).click();
  const line = page.getByTestId('renovate-ai-usage');
  await expect(page.getByRole('button', { name: renovate.start })).toBeVisible({ timeout: 20_000 });
  await expect(line).toHaveText(aiUsage.resume.giftLast);
  await page.getByRole('button', { name: renovate.start }).click();
  await expect(line).toContainText(aiUsage.resume.nothing);
  state.rewrites = true;
  await page.getByRole('button', { name: renovate.rerun }).click();
  await expect(line).toHaveText(ui.say(aiUsage.resume.usedLast, { date: ui.resets }));
  await expect(page.getByTestId('renovate-edit-usage')).toHaveText(ui.say(aiUsage.edit.left, { n: 3, total: 3 }));
  expect(state.calls.map(({ path }) => path.split('/').pop())).toEqual(['structure', 'renovate', 'structure', 'renovate']);
  expect(new Set(state.calls.map(({ body }) => body.action_id)).size).toBe(1);
  expect(await wide(page)).toBe(0);
});
