import { randomUUID } from 'node:crypto';
import { expect, type APIRequestContext, type Page, type Route } from '@playwright/test';
import { STORAGE_KEYS } from '../src/lib/storage-keys';
import { ACTIONABLE_LISTING_ID as ID } from './actionable-listing.cjs';
import { contactReceiptForRequest } from './email-contact-receipt';

// The usage ledger as backend/lib/ai_ledger.py answers it, in this process, over
// the real pages, sign-in and account stub. Every writing answer is made here:
// no request of these specs can reach a provider.
export const STUB = `http://127.0.0.1:${Number(process.env.E2E_SUPABASE_PORT ?? 54321)}`;
const TARGET_VERSION = `wt1:${'d'.repeat(64)}`;
export const OWN_LINE = 'Built a Python script that parsed 3,000 rows of lab sensor data';
export const PROFILE = {
  name: 'Ledger student', institution: 'UIUC', home_school: 'uiuc', college: 'Grainger College of Engineering', major: 'Computer Science',
  grade: 'Sophomore', is_international: false, research_interests: 'sensors', seeking_types: ['research'], skills: [], coursework: [],
  resume_text: `EXPERIENCE\n- ${OWN_LINE}\n- Ran weekly office hours for 25 students`,
};

interface Row { action_id: string; kind: 'email' | 'resume' | 'edit'; parent_action_id: string | null; opportunity_id: string | null;
  state: 'held' | 'charged' | 'released'; source: 'gift' | 'balance' | 'included'; cents: number; created_at: string; settled_at: string | null }
export interface Ledger { on: boolean; emails: number; resumes: number; balance: number; rows: Row[];
  /** What the next writing call is refused with, once. */
  refuse: { status: number; code: string } | null; rewrites: boolean;
  calls: { path: string; body: Record<string, unknown>; authorization: string | null }[] }

/** The claims decide, as the real server's sign-in check does; null for a guest. */
function accountOf(route: Route): string | null {
  const token = (route.request().headers().authorization ?? '').slice(7).split('.')[1];
  if (!token) return null;
  const claims = JSON.parse(Buffer.from(token, 'base64url').toString()) as { sub: string; is_anonymous: boolean };
  return claims.is_anonymous ? null : claims.sub;
}

export async function ledger(page: Page, start: Partial<Ledger> = {}): Promise<Ledger> {
  const state: Ledger = { on: true, emails: 3, resumes: 1, balance: 0, rows: [], refuse: null, rewrites: true, calls: [], ...start };
  const refusal = (route: Route, status: number, code: string) => route.fulfill({ status, json: { detail: { code, message: code, retryable: status === 503 } } });
  const context = page.context();
  await context.route('**/api/ai-usage', (route) => {
    if (!state.on) return route.fulfill({ json: { enabled: false } });
    if (!accountOf(route)) return refusal(route, 401, 'SIGN_IN_REQUIRED');
    return route.fulfill({ json: { enabled: true, gift: { emails: state.emails, resumes: state.resumes, resets_at: '2027-02-01T00:00:00+00:00' },
      package: { emails: 0, resumes: 0, next_expires_at: null }, balance_cents: state.balance, included_edits: 3,
      prices_cents: { email: 80, resume: 80, edit: 10 }, free_repeats: { email: 2, resume: 39, edit: 2 }, actions: state.rows.map((row) => ({ ...row,
        free_requests_left: row.state !== 'charged' ? 0 : row.kind === 'resume' ? 38 : 2, free_until: row.kind === 'resume' && row.settled_at ? new Date(Date.parse(row.settled_at) + 86_400_000).toISOString() : null,
        included_edits_used: state.rows.filter((item) => item.parent_action_id === row.action_id && item.source === 'included' && item.state === 'charged').length })) } });
  });
  /** Hold and settle in one step. Null once the request has been refused. */
  const settle = async (route: Route, kind: Row['kind'], earned: boolean) => {
    const body = route.request().postDataJSON() as Record<string, string>;
    state.calls.push({ path: new URL(route.request().url()).pathname, body, authorization: route.request().headers().authorization ?? null });
    if (!state.on) return {};
    if (state.refuse) { const { status, code } = state.refuse; state.refuse = null; await refusal(route, status, code); return null; }
    if (!accountOf(route)) { await refusal(route, 401, 'SIGN_IN_REQUIRED'); return null; }
    if (!body.action_id) { await refusal(route, 409, 'AI_ACTION_ID_REQUIRED'); return null; }
    if (state.rows.some((row) => row.action_id === body.action_id && row.state === 'held')) { await refusal(route, 409, 'AI_ACTION_IN_PROGRESS'); return null; }
    const done = state.rows.find((row) => row.action_id === body.action_id && row.state === 'charged');
    if (done) return { ai_usage: { action_id: done.action_id, outcome: 'free', source: done.source, cents: 0 } };
    const parent = body.parent_action_id ?? null;
    // As the server counts words for a draft in a language written with spaces.
    if (kind === 'edit' && body.current_body !== undefined && body.current_body.split(/\s+/).length < 15) { await refusal(route, 422, 'AI_EDIT_NEEDS_DRAFT'); return null; }
    if (kind === 'edit' && !state.rows.some((row) => row.action_id === parent && row.state === 'charged')) { await refusal(route, 402, 'AI_EDIT_PARENT_REQUIRED'); return null; }
    const price = kind === 'edit' ? 10 : 80;
    const free = kind === 'edit' ? state.rows.filter((row) => row.parent_action_id === parent && row.state === 'charged').length < 3
      : kind === 'email' ? state.emails > 0 : state.resumes > 0;
    if (!free && state.balance < price) { await refusal(route, 402, 'AI_ALLOWANCE_USED'); return null; }
    const source = !free ? 'balance' : kind === 'edit' ? 'included' : 'gift';
    if (earned && source === 'gift') { if (kind === 'email') state.emails -= 1; else state.resumes -= 1; }
    if (earned && source === 'balance') state.balance -= price;
    const cents = source === 'balance' ? price : 0, now = new Date().toISOString();
    state.rows = [{ action_id: body.action_id, kind, parent_action_id: parent, opportunity_id: body.opportunity_id ?? null,
      state: earned ? 'charged' : 'released', source, cents, created_at: now, settled_at: now }, ...state.rows.filter((row) => row.action_id !== body.action_id)];
    return { ai_usage: { action_id: body.action_id, outcome: earned ? 'charged' : 'released', source, cents: earned ? cents : 0 } };
  };
  await context.route(`**/api/opportunities/${ID}**`, async (route) => {
    const response = await route.fetch({ maxRetries: 0 });
    const value = await response.json() as Record<string, unknown>;
    if (value.id === ID) Object.assign(value, { writing_target_version: TARGET_VERSION, contact_instructions: { version: 1, status: 'unknown', email_policy: 'unknown', rules: [] } });
    return route.fulfill({ response, json: value });
  });
  await context.route('**/api/cold-email**', async (route) => {
    const path = new URL(route.request().url()).pathname, body = route.request().postDataJSON() as Record<string, string>;
    const draft = { opportunity_id: ID, target_version: body.expected_target_version, contact_context_receipt: contactReceiptForRequest(body),
      subject: 'Undergraduate interest in your sensor work', body: 'Dear Professor,\n\nI am a sophomore at UIUC and I parse sensor data in Python.\n\nLedger student',
      recipient_email: '', recipient_status: 'unavailable', mailto_link: '', method: 'template', pipeline_version: 'ledger', corpus_version: 'ledger' };
    if (path.endsWith('/variants')) return route.fulfill({ json: { ...draft, variants: [{ ...draft, id: 'balanced', label: 'Balanced' }] } });
    const receipt = await settle(route, path.endsWith('/refine') ? 'edit' : 'email', state.rewrites);
    if (!receipt) return;
    if (path.endsWith('/refine')) return route.fulfill({ json: { ...draft, method: 'llm', body: `${body.current_body} Edited.`, ...receipt } });
    if (!path.endsWith('/stream')) throw new Error(`Unexpected writing request ${path}`);
    const written = state.rewrites ? { method: 'ai', subject: 'AI subject', body: `AI draft in a ${body.style} tone. ${'I read your recent work on sensors and would like to help. '.repeat(4)}` } : { fallback_reason: 'fabrication' };
    return route.fulfill({ contentType: 'text/event-stream', body: `data: ${JSON.stringify({ ...draft, ...written, stage: 'done', ...receipt })}\n\n` });
  });
  await context.route('**/api/tailor/structure', async (route) => {
    const receipt = await settle(route, 'resume', false);
    if (receipt) await route.fulfill({ json: { sections: [{ id: 's1', heading: 'Experience', kind: 'experience', bullets: [{ id: 'b1', text: OWN_LINE }] }], method: 'ai', warnings: [], ...receipt } });
  });
  await context.route('**/api/tailor/renovate', async (route) => {
    const body = route.request().postDataJSON() as { opportunity_id: string; expected_target_version: string };
    const receipt = await settle(route, 'resume', state.rewrites);
    if (receipt) await route.fulfill({ json: { opportunity_id: body.opportunity_id, target_version: body.expected_target_version, pipeline_version: 'w14.1', generated_at: new Date().toISOString(),
      method: 'ai', warnings: [], ...receipt, sections: [{ id: 's1', heading: 'Experience', kind: 'experience', bullets: [{ id: 'b1', base_text: OWN_LINE, action: 'keep',
        variants: state.rewrites ? [{ source: 'macro', text: 'Parsed 3,000 rows of lab sensor data with a Python script I built', source_evidence: OWN_LINE, ops: ['lead_with'], links: [], alternative: null }] : [],
        current: state.rewrites ? 0 : -1 }] }] } });
  });
  return state;
}

/** A browser of this language that may reach the loopback servers only. */
export async function prepare(page: Page, locale: 'en' | 'zh'): Promise<void> {
  await page.context().route((url) => !['127.0.0.1', 'localhost'].includes(url.hostname), (route) => route.abort('blockedbyclient'));
  await page.context().addCookies([{ name: STORAGE_KEYS.LOCALE, value: locale, url: `http://127.0.0.1:${Number(process.env.E2E_PORT ?? 3100)}` }]);
  await page.addInitScript(([key, value]) => { localStorage.setItem(key, value); }, [STORAGE_KEYS.LOCALE, locale] as const);
}

export const mailbox = () => `ledger-${randomUUID().slice(0, 8)}@example.test`;

/** An account with a confirmed address, a saved profile and this opportunity among its favorites. */
export async function account(http: APIRequestContext, email = mailbox()) {
  const signup = await http.post(`${STUB}/auth/v1/signup`, { data: { email } });
  expect(signup.status()).toBe(200);
  const session = await signup.json() as { access_token: string; user: { id: string } };
  const headers = { Authorization: `Bearer ${session.access_token}` };
  const saved = await http.post(`${STUB}/rest/v1/rpc/commit_profile_patch_cas`, { headers, data: { p_expected_device_id: session.user.id, p_expected_revision: 0, p_patch: PROFILE } });
  expect(await saved.json()).toMatchObject({ status: 'applied' });
  await http.post(`${STUB}/rest/v1/favorites`, { headers, data: { device_id: session.user.id, opportunity_id: ID } });
  return { email, session };
}

export async function signedIn(page: Page, session: unknown): Promise<void> {
  await page.addInitScript((value) => { if (!localStorage.getItem('ofe_auth')) localStorage.setItem('ofe_auth', value); }, JSON.stringify(session));
}

/** The newest link the stub mailed to this address. */
export async function mailedLink(http: APIRequestContext, email: string): Promise<string> {
  let link = '';
  await expect.poll(async () => {
    const mail = await (await http.get(`${STUB}/__e2e/outbox?email=${encodeURIComponent(email)}`)).json() as { link: string }[];
    link = mail.at(-1)?.link ?? '';
    return link;
  }).not.toBe('');
  return link;
}
