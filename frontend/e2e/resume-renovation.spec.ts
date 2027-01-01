import { ACTIONABLE_LISTING_ID as KNOWN_ID } from './actionable-listing.cjs';
import { test, expect, type Page, type Route } from '@playwright/test';
import { createHash } from 'node:crypto';
import { PUBLIC_RELEASE_CACHE_VERSION } from '../src/lib/release-scope';
import { STORAGE_KEYS } from '../src/lib/storage-keys';
import type { TargetResumeV1 } from '../src/lib/target-resume';
import type { TargetResumeAiEvidence, TargetResumeAiRequest, TargetResumeAiResponse } from '../src/lib/target-resume-ai-protocol';
import { openOptional } from './home-form';

/**
 * Résumé renovation — the acceptance run, in a real browser.
 *
 * tests/test_resume_renovation.py proves the staged routes and
 * ResumeRenovationModal.test.tsx proves the component's logic. This proves the
 * shipped thing: the release switch really opens the door, the production React
 * build mounts the modal, and the one product invariant a student's trust rests
 * on survives the whole chain — **their own sentence is always still there.**
 *
 * Only the renovate call is stubbed, and only at its outermost edge, so the run
 * does not depend on an LLM being configured or on which bullets a model
 * happens to foreground. Everything between the click and that edge is shipped
 * code: the release gate, the real /api/tailor/structure, the modal, the
 * variant chain, and the rollback pointer.
 */

const OWN_WORDS = 'Built a Python script that parsed 3,000 rows of lab sensor data';
// A rewrite that keeps the line's facts: it adds no claim the student did not write.
const REWRITTEN = 'Parsed 3,000 rows of lab sensor data with a Python script I built';

const PROFILE = {
  name: 'Alex Chen',
  institution: 'UIUC',
  college: 'Grainger College of Engineering',
  major: 'Computer Science',
  grade: 'Sophomore',
  is_international: false,
  research_interests: 'machine learning',
  skills: ['Python'],
  coursework: ['CS 225'],
  resume_text: [
    'EXPERIENCE',
    `- ${OWN_WORDS}`,
    '- Teaching assistant for CS 225; ran weekly office hours for 25 students',
  ].join('\n'),
};

/** Answer /api/tailor/renovate as a server whose model foregrounded the first
 *  bullet and left the second alone, echoing the section ids /tailor/structure
 *  just produced. By default the answer is a reviewed one (w14 rules, a
 *  declared move): the browser shows renovation wording only from such a
 *  response. `reviewed: false` answers as a pre-review (w13) server does, with
 *  no rules stamp and no declared move. */
async function stubRenovate(page: Page, { reviewed = true } = {}) {
  await page.route('**/api/tailor/renovate', async (route: Route) => {
    const body = route.request().postDataJSON() as {
      opportunity_id: string; expected_target_version: string;
      sections: { id: string; heading: string; kind: string;
                  bullets: { id: string; text: string }[] }[];
    };
    const sections = body.sections.map((section) => ({
      id: section.id,
      heading: section.heading,
      kind: section.kind,
      bullets: section.bullets.map((bullet, index) => ({
        id: bullet.id,
        base_text: bullet.text,
        action: index === 0 ? 'foreground' : 'keep',
        variants: index === 0
          ? [{ source: 'macro', text: REWRITTEN, source_evidence: OWN_WORDS, ...(reviewed ? { ops: ['lead_with'], links: [], alternative: null } : {}) }]
          : [],
        current: index === 0 ? 0 : -1,
      })),
    }));
    await route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({
        sections, method: 'ai', warnings: [], opportunity_id: body.opportunity_id, target_version: body.expected_target_version,
        ...(reviewed ? { pipeline_version: 'w14.1', generated_at: new Date().toISOString() } : {}),
      }),
    });
  });
}

async function openRenovation(page: Page) {
  await page.addInitScript(
    ([key, value]) => { window.localStorage.setItem(key, value); },
    [STORAGE_KEYS.PROFILE, JSON.stringify(PROFILE)] as const,
  );
  await page.goto(`/opportunities/${KNOWN_ID}`);
  await page.getByRole('button', { name: 'Renovate resume' }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.getByRole('button', { name: 'Edit résumé bullets', exact: true }).click();
}

test.describe('Résumé renovation (real browser)', () => {
  // The detail route is one of the heaviest in the app and this file loads it
  // four times. Under `next dev` a cold compile alone can eat the default
  // budget, which is a property of the harness rather than of the feature.
  test.describe.configure({ timeout: 60_000 });

  test('the release switch actually opens the door', async ({ page }) => {
    // The whole point of the acceptance: with resumeRenovate closed the header
    // renders no opener at all, so this button existing IS the flip, observed
    // from outside the process that decides it.
    await page.addInitScript(
      ([key, value]) => { window.localStorage.setItem(key, value); },
      [STORAGE_KEYS.PROFILE, JSON.stringify(PROFILE)] as const,
    );
    await page.goto(`/opportunities/${KNOWN_ID}`);
    await expect(page.getByRole('button', { name: 'Renovate resume' })).toBeVisible();
  });

  test('renovating keeps the student\'s own sentence one click away', async ({ page }) => {
    await stubRenovate(page);
    let renovationRequests = 0;
    page.on('request', request => {
      if (request.method() === 'POST' && new URL(request.url()).pathname === '/api/tailor/renovate') renovationRequests += 1;
    });
    await openRenovation(page);

    // Independently read the SAME anonymous public projection used by SSR:
    // identical release-scope query, no SDK Authorization/reveal credentials.
    const targetResponse = await page.request.get(`/api/opportunities/${KNOWN_ID}?_release_scope=${encodeURIComponent(PUBLIC_RELEASE_CACHE_VERSION)}`);
    expect(targetResponse.ok()).toBe(true);
    const publicTarget = await targetResponse.json();
    expect(publicTarget.id).toBe(KNOWN_ID);
    expect(publicTarget.contact_email_status).not.toBe('revealed');
    expect(publicTarget.contact_email).toBeUndefined();
    // The footer's sighting day is not target content, so the signature leaves it out (M177).
    expect(publicTarget).toHaveProperty('last_seen_listed_at');
    const { last_seen_listed_at: _sightingDay, last_seen_listed_in: _sightingCatalog, ...targetContent } = publicTarget;
    const canonicalTarget = JSON.stringify(targetContent, (_key, value: unknown) => (
      value && typeof value === 'object' && !Array.isArray(value)
        ? Object.fromEntries(Object.entries(value).sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0))
        : value
    ));
    const expectedTargetSignature = `v1:sha256:${createHash('sha256').update(canonicalTarget, 'utf8').digest('hex')}`;
    const saved = page.waitForResponse(response => response.request().method() === 'POST'
      && new URL(response.url()).pathname === '/rest/v1/rpc/save_renovation_cas'
      && response.request().postDataJSON()?.p_opportunity_id === KNOWN_ID);
    await page.getByRole('button', { name: 'Renovate with AI' }).click();

    // The AI version is what the student is shown…
    await expect(page.getByText(REWRITTEN)).toBeVisible({ timeout: 30_000 });
    const saveResponse = await saved;
    expect(saveResponse.ok()).toBe(true);
    const savedRequest = saveResponse.request().postDataJSON();
    const savedPayload = savedRequest.p_payload;
    expect(await saveResponse.json()).toMatchObject({ status: 'saved', current: { revision: 1, payload: savedPayload } });
    expect(savedPayload.doc.target_sig).toMatch(/^v1:sha256:[a-f0-9]{64}$/);
    expect(savedPayload.doc.target_sig).toBe(expectedTargetSignature);
    await expect(page.getByRole('dialog').getByText('Saved', { exact: true })).toBeVisible();

    // One real loopback SDK save, followed by a real read on a new editor
    // lifetime. Neither persisted data nor app callbacks are replaced here.
    await page.getByRole('button', { name: 'Close renovation dialog', exact: true }).click();
    await expect(page.getByRole('dialog')).toHaveCount(0);
    const restored = page.waitForResponse(response => {
      const url = new URL(response.url());
      return response.request().method() === 'POST' && url.pathname === '/rest/v1/rpc/read_renovation'
        && response.request().postDataJSON()?.p_opportunity_id === KNOWN_ID
        && response.request().postDataJSON()?.p_expected_owner === savedRequest.p_expected_owner;
    });
    await page.getByRole('button', { name: 'Renovate resume', exact: true }).click();
    await page.getByRole('button', { name: 'Edit résumé bullets', exact: true }).click();
    const restoreResponse = await restored;
    expect(restoreResponse.ok()).toBe(true);
    const restoredBody = await restoreResponse.json();
    expect(restoredBody).toMatchObject({ status: 'found', current: { revision: 1 } });
    const restoredRow = restoredBody.current.payload;
    expect(restoredRow.base_snapshot).toEqual(savedPayload.base_snapshot);
    expect(restoredRow.doc).toEqual(savedPayload.doc);
    expect(restoredRow.doc.target_sig).toBe(expectedTargetSignature);
    await expect(page.getByText('Restored your saved renovation for this opportunity', { exact: true })).toBeVisible();
    await expect(page.getByText(REWRITTEN)).toBeVisible();
    await expect(page.getByRole('button', { name: 'Ask AI to re-optimize this bullet', exact: true }).first()).toBeEnabled();
    expect(renovationRequests).toBe(1);

    // …and one click puts their own words back. A rollback is a pointer move
    // over a chain that still holds base_text, so this can never be a second
    // generation that happens to look like the original.
    const secondSave = page.waitForResponse(response => new URL(response.url()).pathname === '/rest/v1/rpc/save_renovation_cas'
      && response.request().postDataJSON()?.p_expected_revision === 1);
    await page.getByRole('button', { name: 'Roll back to the previous version of this bullet' })
      .first().click();
    await expect(page.getByText(OWN_WORDS)).toBeVisible();
    await expect(page.getByText(REWRITTEN)).toHaveCount(0);
    expect(await (await secondSave).json()).toMatchObject({ status: 'saved', current: { revision: 2 } });
    await expect(page.getByRole('dialog').getByText('Saved', { exact: true })).toBeVisible();
    await page.getByRole('button', { name: 'Edit this bullet', exact: true }).first().click();
    const manual = 'My third saved edit 王 preserves the original sensor work.';
    await page.getByRole('textbox', { name: 'Edit this bullet', exact: true }).fill(manual);
    const thirdSave = page.waitForResponse(response => new URL(response.url()).pathname === '/rest/v1/rpc/save_renovation_cas'
      && response.request().postDataJSON()?.p_expected_revision === 2);
    await page.getByRole('button', { name: 'Save', exact: true }).click();
    const thirdReceipt = await (await thirdSave).json();
    expect(thirdReceipt).toMatchObject({ status: 'saved', current: { revision: 3 } });
    expect(thirdReceipt.current.payload.base_snapshot).toEqual(savedPayload.base_snapshot);
    expect(thirdReceipt.current.payload.doc.target_sig).toBe(expectedTargetSignature);
    await expect(page.getByRole('dialog').getByText('Saved', { exact: true })).toBeVisible();
    await page.getByRole('button', { name: 'Close renovation dialog', exact: true }).click();
    const finalRead = page.waitForResponse(response => new URL(response.url()).pathname === '/rest/v1/rpc/read_renovation'
      && response.request().postDataJSON()?.p_opportunity_id === KNOWN_ID);
    await page.getByRole('button', { name: 'Renovate resume', exact: true }).click();
    await page.getByRole('button', { name: 'Edit résumé bullets', exact: true }).click();
    expect(await (await finalRead).json()).toEqual({ status: 'found', current: thirdReceipt.current });
    await expect(page.getByText(manual, { exact: true })).toBeVisible();
    expect(thirdReceipt.current.payload.doc.sections.flatMap((section: { bullets: Array<{ base_text: string }> }) => section.bullets)
      .some((bullet: { base_text: string }) => bullet.base_text === OWN_WORDS)).toBe(true);
    expect(renovationRequests).toBe(1);
  });

  test('wording no review saw is never shown or saved; the student\'s own sentence stays', async ({ page }) => {
    await stubRenovate(page, { reviewed: false });
    await openRenovation(page);
    const saved = page.waitForResponse(response => new URL(response.url()).pathname === '/rest/v1/rpc/save_renovation_cas');
    await page.getByRole('button', { name: 'Renovate with AI' }).click();
    const payload = (await saved).request().postDataJSON().p_payload;
    await expect(page.getByRole('dialog').getByText('Saved', { exact: true })).toBeVisible();
    await expect(page.getByText(OWN_WORDS, { exact: true })).toBeVisible();
    await expect(page.getByTestId('renovation-kept-note')).toHaveCount(1);
    await expect(page.getByTestId('renovation-kept-note')).toContainText('Kept your wording');
    await expect(page.getByText(REWRITTEN)).toHaveCount(0);
    expect(JSON.stringify(payload)).not.toContain(REWRITTEN);
    // No step reaches the unreviewed wording: there is nothing to roll back from or forward to.
    for (const rollback of await page.getByRole('button', { name: 'Roll back to the previous version of this bullet', exact: true }).all()) await expect(rollback).toBeDisabled();
    await expect(page.getByRole('button', { name: 'Move forward to the next version of this bullet', exact: true })).toHaveCount(0);
  });

  test('cancelled exits retain unsaved bullet edits before an explicit switch', async ({ page }) => {
    await stubRenovate(page);
    await openRenovation(page);
    await page.getByRole('button', { name: 'Renovate with AI' }).click();
    await expect(page.getByText(REWRITTEN)).toBeVisible({ timeout: 30_000 });
    await page.getByRole('button', { name: 'Edit this bullet', exact: true }).first().click();
    const draft = page.getByRole('textbox', { name: 'Edit this bullet', exact: true });
    await draft.fill('Manual changes that have not been saved');
    let confirmations = 0;
    const cancelExit = async (dialog: import('@playwright/test').Dialog) => {
      expect(dialog.type()).toBe('confirm');
      confirmations += 1;
      await dialog.dismiss();
    };
    page.on('dialog', cancelExit);
    await draft.press('Escape');
    await expect(draft).toHaveValue('Manual changes that have not been saved');
    await page.getByRole('button', { name: 'Close renovation dialog', exact: true }).click();
    await expect(draft).toHaveValue('Manual changes that have not been saved');
    await page.getByRole('button', { name: 'Open full target résumé', exact: true }).click();
    await expect(draft).toHaveValue('Manual changes that have not been saved');
    expect(confirmations).toBe(3);
    page.off('dialog', cancelExit);
    page.once('dialog', async dialog => { await dialog.accept(); });
    await page.getByRole('button', { name: 'Open full target résumé', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Target résumé', exact: true })).toBeVisible();
    await expect(draft).toHaveCount(0);
  });

  test('an unavailable model leaves the résumé intact rather than empty', async ({ page }) => {
    // The degraded path a real student can hit — provider down, budget spent.
    // The contract is that renovation falls back to a passthrough document, so
    // what they see is still their own résumé, never a blank or an invention.
    await page.route('**/api/tailor/renovate', async (route: Route) => {
      const body = route.request().postDataJSON() as {
        opportunity_id: string; expected_target_version: string;
        sections: { id: string; heading: string; kind: string;
                    bullets: { id: string; text: string }[] }[];
      };
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          sections: body.sections.map((section) => ({
            id: section.id,
            heading: section.heading,
            kind: section.kind,
            bullets: section.bullets.map((bullet) => ({
              id: bullet.id, base_text: bullet.text,
              action: 'keep', variants: [], current: -1,
            })),
          })),
          opportunity_id: body.opportunity_id, target_version: body.expected_target_version,
          method: 'fallback',
          warnings: ['llm_not_configured'],
        }),
      });
    });
    await openRenovation(page);

    await page.getByRole('button', { name: 'Renovate with AI' }).click();

    await expect(page.getByText(OWN_WORDS)).toBeVisible({ timeout: 30_000 });
  });

  test('a student with no saved résumé is told what to do, not shown a broken pipeline',
    async ({ page }) => {
      const { resume_text: _dropped, ...noResume } = PROFILE;
      await page.addInitScript(
        ([key, value]) => { window.localStorage.setItem(key, value); },
        [STORAGE_KEYS.PROFILE, JSON.stringify(noResume)] as const,
      );
      await page.goto(`/opportunities/${KNOWN_ID}`);
      await page.getByRole('button', { name: 'Renovate resume' }).click();

      await page.getByRole('button', { name: 'Edit résumé bullets', exact: true }).click();
      await expect(page.getByText(/Save a résumé to your profile first/)).toBeVisible();
      await expect(page.getByRole('button', { name: 'Renovate with AI' })).toHaveCount(0);
    });
});


// M37: complete master editing uses the real browser/profile coordinator and
// loopback Supabase stub. No model, email or hosted storage is involved.
test.describe('Complete résumé master', () => {
  test.describe.configure({ timeout: 60_000 });
  const source = 'Alex 王\nEducation: Example University, 2026–expected\n' + '完整原文🧪 '.repeat(500);
  const confirmedDetail = 'Built and documented a reproducible instrument. ' + '实验记录🧪 '.repeat(400);
  async function openMaster(page: Page) {
    await page.addInitScript(({ profileKey, localeKey, data }) => {
      if (!localStorage.getItem('master-browser-seeded')) {
        localStorage.setItem(profileKey, JSON.stringify(data));
        localStorage.setItem(localeKey, 'en');
        localStorage.setItem('master-browser-seeded', '1');
      }
    }, { profileKey: STORAGE_KEYS.PROFILE, localeKey: STORAGE_KEYS.LOCALE, data: {
      ...PROFILE, search_weight: 50, skills: [], resume_text: source,
      experience_entries: [
        { id: 'confirmed-project', revision: 3, status: 'confirmed', text: confirmedDetail, source: { kind: 'manual' } },
        { id: 'candidate-project', revision: 1, status: 'candidate', text: 'Unconfirmed experience must not appear', source: { kind: 'manual' } },
      ],
    } });
    await page.goto('/');
    await openOptional(page, 'master');
    const card = page.locator('#resume-master');
    await card.getByText('Open full résumé editor', { exact: true }).click();
    await expect(card.getByRole('textbox', { name: 'Full name', exact: true })).toBeEnabled();
    return card;
  }

  test('edits exact identity, education and publication fields, then restores them after saving', async ({ page }, testInfo) => {
    const errors: string[] = []; page.on('pageerror', e => errors.push(e.message));
    const card = await openMaster(page);
    const fillConfirmed = async (label: string, value: string) => {
      await card.getByRole('textbox', { name: label, exact: true }).fill(value);
      await card.getByRole('button', { name: `Confirm ${label}`, exact: true }).click();
    };
    await expect(card.getByRole('textbox', { name: 'Full name', exact: true })).toHaveValue('');
    await fillConfirmed('Full name', 'Alex 王');
    await fillConfirmed('Email', 'synthetic-student@example.edu');
    await card.getByRole('button', { name: 'Add education', exact: true }).click();
    await fillConfirmed('School', 'Example University');
    await fillConfirmed('Degree', 'B.S. (in progress)');
    await fillConfirmed('End date / expected date', 'Expected 2027');
    await card.getByRole('button', { name: 'Add publication', exact: true }).click();
    await fillConfirmed('Publication title', 'Instrument study');
    await fillConfirmed('Authors in exact order', 'J. Lee; Alex 王; M. Doe');
    await fillConfirmed('Publication status', 'Submitted, not accepted');
    await card.getByRole('button', { name: 'Add experience or project', exact: true }).click();
    await fillConfirmed('Role / project title', 'Instrument project');
    const activity = card.getByRole('group', { name: 'Activity 1', exact: true });
    await activity.getByRole('checkbox').check();
    const preview = card.getByRole('region', { name: 'Résumé preview' });
    await expect(preview).toContainText(confirmedDetail);
    await expect(preview).not.toContainText('Unconfirmed experience must not appear');
    await expect(preview).toContainText('Expected 2027');
    const saved = page.waitForResponse(r => r.url().includes('/rest/v1/rpc/commit_profile_patch_cas')
      && r.request().postDataJSON()?.p_patch?.resume_master?.basics?.name?.value === 'Alex 王');
    await card.getByRole('button', { name: 'Apply changes', exact: true }).click();
    const receipt = await (await saved).json();
    expect(['applied', 'unchanged']).toContain(receipt.status);
    expect(receipt.profile.resume_master.publications[0].authors.value).toBe('J. Lee; Alex 王; M. Doe');
    expect(receipt.profile.resume_text).toBe(source);
    expect(receipt.profile.experience_entries[0].text).toBe(confirmedDetail);
    await page.reload();
    await openOptional(page, 'master');
    await card.getByText('Open full résumé editor', { exact: true }).click();
    await expect(card.getByRole('textbox', { name: 'Full name', exact: true })).toHaveValue('Alex 王');
    await expect(card.getByRole('textbox', { name: 'Authors in exact order', exact: true })).toHaveValue('J. Lee; Alex 王; M. Doe');
    await expect(preview).toContainText(confirmedDetail);
    await expect(preview).toContainText('Submitted, not accepted');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 2)).toBe(true);
    await preview.screenshot({ path: testInfo.outputPath('complete-master-preview.png') });
    expect(errors).toEqual([]);
  });

  test('keeps source and long text intact; unfinished fields do not crash or enter the preview', async ({ page }) => {
    const errors: string[] = []; page.on('pageerror', e => errors.push(e.message));
    const card = await openMaster(page);
    await card.getByText('View complete current résumé source', { exact: true }).click();
    expect(await card.locator('pre').textContent()).toBe(source);
    await card.getByRole('button', { name: 'Add link', exact: true }).click();
    await expect(card.getByRole('button', { name: 'Apply changes', exact: true })).toBeVisible();
    await card.getByRole('button', { name: 'Remove link', exact: true }).click();
    await card.getByRole('button', { name: 'Add another section', exact: true }).click();
    await card.getByRole('textbox', { name: 'Section heading', exact: true }).fill('Additional contributions');
    await card.getByRole('button', { name: 'Add detail', exact: true }).click();
    const long = '完整内容🧪'.repeat(1201);
    await card.getByRole('textbox', { name: 'Additional detail 1', exact: true }).fill(long);
    const preview = card.getByRole('region', { name: 'Résumé preview' });
    await expect(preview).not.toContainText(long);
    await card.getByRole('button', { name: 'Confirm Additional detail 1', exact: true }).click();
    await expect(preview).toContainText(long);
    const saved = page.waitForResponse(r => r.url().includes('/rest/v1/rpc/commit_profile_patch_cas')
      && r.request().postDataJSON()?.p_patch?.resume_master?.other_sections?.[0]?.items?.[0]?.value === long);
    await card.getByRole('button', { name: 'Apply changes', exact: true }).click();
    expect((await (await saved).json()).profile.resume_master.other_sections[0].items[0].value).toBe(long);
    await page.reload();
    await openOptional(page, 'master');
    await card.getByText('Open full résumé editor', { exact: true }).click();
    await expect(card.getByRole('textbox', { name: 'Additional detail 1', exact: true })).toHaveValue(long);
    await expect(preview).toContainText(long);
    await card.getByRole('textbox', { name: 'Additional detail 1', exact: true }).fill(`${long} edited`);
    await expect(preview).not.toContainText(long);
    expect(errors).toEqual([]);
  });
});

// Complete target drafts use the real modal, source binding, Supabase client and
// owner lifecycle. The loopback storage server stands in for hosted persistence;
// SQL tests separately prove CAS/RLS/merge semantics against PostgreSQL.
test.describe('Complete target résumé', () => {
  test.describe.configure({ timeout: 90_000 });
  const raw = 'Full original résumé source 王🧪\n' + 'Source material beyond old truncation limits. '.repeat(250);
  const fullDetail = 'Complete project evidence 王🧪 '.repeat(120);
  const longField = 'L'.repeat(6_004) + '终';
  const fact = (id: string, value: string) => ({ id, revision: 1, status: 'confirmed', value, source: { kind: 'manual' } });
  const master = {
    version: 1, id: 'target-browser-master', revision: 7, source_signature: null,
    basics: { name: fact('name', 'Alex 王'), email: fact('email', 'synthetic-student@example.edu'), links: [] },
    education: [{ id: 'education-1', school: fact('school', 'Example University'), degree: fact('degree', 'B.S. (in progress)'), end: fact('end', 'Expected 2027'), details: [] }],
    activities: [{ id: 'project-1', kind: 'project', title: fact('project-title', 'Instrument project'), details: [{ id: 'project-evidence', revision: 2 }] }],
    publications: [{ id: 'publication-1', title: fact('paper-title', 'Instrument study'), authors: fact('authors', 'J. Lee; Alex 王; M. Doe'), publication_status: fact('paper-status', 'Submitted, not accepted'), details: [] }],
    skills: [fact('python', 'Python')],
    other_sections: [{ id: 'extended', heading: 'Extended note', items: [fact('long-note', longField)] }],
    section_order: ['basics', 'education', 'activities', 'publications', 'skills', 'extended'], unmapped_ranges: [],
  };
  function targetProfile() {
    return {
      ...PROFILE, search_weight: 50, resume_text: raw, resume_master: structuredClone(master),
      experience_entries: [
        { id: 'project-evidence', revision: 2, status: 'confirmed', text: fullDetail, source: { kind: 'manual' } },
        { id: 'not-confirmed', revision: 1, status: 'candidate', text: 'UNCONFIRMED MUST NOT APPEAR IN DRAFT', source: { kind: 'manual' } },
      ],
    };
  }
  function aiProfile() {
    const data = targetProfile();
    const extra = Array.from({ length: 14 }, (_, index) => ({
      id: `ai-detail-${index + 1}`, revision: 1, status: 'confirmed',
      text: `Documented instrument procedure ${index + 1}. I assisted; I did not lead the project. 尾部依据 ${index + 1}。`,
      source: { kind: 'manual' },
    }));
    data.experience_entries.push(...extra);
    data.resume_master.activities.push({ id: 'project-2', kind: 'project',
      title: fact('project-two-title', 'Independent instrumentation notes'),
      details: extra.map(entry => ({ id: entry.id, revision: entry.revision })),
    });
    return data;
  }
  async function seed(page: Page, data = targetProfile()) {
    await page.addInitScript(({ profileKey, localeKey, data }) => {
      if (!localStorage.getItem('target-browser-seeded')) {
        localStorage.setItem(profileKey, JSON.stringify(data));
        localStorage.setItem(localeKey, 'en');
        localStorage.setItem('target-browser-seeded', '1');
      }
    }, { profileKey: STORAGE_KEYS.PROFILE, localeKey: STORAGE_KEYS.LOCALE, data });
  }
  async function open(page: Page) {
    await page.goto(`/opportunities/${KNOWN_ID}`);
    await page.getByRole('button', { name: 'Renovate resume', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Target résumé' })).toBeVisible();
  }
  async function create(page: Page, data = targetProfile()) {
    await seed(page, data); await open(page);
    await page.getByRole('button', { name: 'Create from confirmed master', exact: true }).click();
    await expect(page.getByRole('textbox', { name: 'Edit Full name', exact: true })).toHaveValue('Alex 王');
  }
  async function save(page: Page, expectedRevision: number) {
    return test.step(`Save from expected revision ${expectedRevision}`, async () => {
      const button = page.getByRole('button', { name: 'Save target draft', exact: true });
      await expect(button).toBeEnabled();
      const [response] = await Promise.all([
        page.waitForResponse(r => r.url().includes('/rest/v1/rpc/commit_target_resume_with_provenance_cas')
          && r.request().postDataJSON()?.p_expected_revision === expectedRevision, { timeout: 15_000 }),
        button.click(),
      ]);
      return response.json();
    });
  }
  async function unchangedMaster(page: Page, expected = targetProfile()) {
    const saved = await page.evaluate(key => JSON.parse(localStorage.getItem(key) ?? '{}'), STORAGE_KEYS.PROFILE);
    expect(saved.resume_text).toBe(expected.resume_text);
    expect(saved.resume_master).toEqual(expected.resume_master);
    expect(saved.experience_entries).toEqual(expected.experience_entries);
  }

  async function prepareSupplement(page: Page) {
    await seed(page); await page.goto('/');
    await openOptional(page, 'master');
    const card = page.locator('#resume-master');
    await card.getByText('Open full résumé editor', { exact: true }).click();
    const name = card.getByRole('textbox', { name: 'Full name', exact: true });
    await expect(name).toBeEnabled();
    // Make an explicit, real profile action so the sidebar accepts a confirmed
    // cloud baseline instead of inventing a revision for a local-only seed.
    await name.fill('Alex 王 (reviewing)');
    await card.getByRole('button', { name: 'Confirm Full name', exact: true }).click();
    await name.fill('Alex 王');
    await card.getByRole('button', { name: 'Confirm Full name', exact: true }).click();
    const saved = page.waitForResponse(r => r.url().includes('/rest/v1/rpc/commit_profile_patch_cas')
      && r.request().postDataJSON()?.p_patch?.resume_master?.basics?.name?.value === 'Alex 王');
    await card.getByRole('button', { name: 'Apply changes', exact: true }).click();
    const receipt = await (await saved).json(); expect(['applied', 'unchanged']).toContain(receipt.status);
    await open(page);
    await page.getByRole('button', { name: 'Create from confirmed master', exact: true }).click();
    await expect(page.getByRole('textbox', { name: 'Edit Full name', exact: true })).toHaveValue('Alex 王');
    expect((await save(page, 0)).status).toBe('saved');
    await page.getByRole('button', { name: 'Add experience details', exact: true }).click();
    const panel = page.getByRole('region', { name: 'Add experience details', exact: true });
    await expect(panel.getByRole('combobox')).toBeEnabled();
    await panel.getByRole('combobox').selectOption('project-1');
    return panel;
  }
  async function fillSupplement(page: Page, task: string, role = 'I measured 12 samples; the team designed the study.') {
    const panel = page.getByRole('region', { name: 'Add experience details', exact: true });
    await panel.getByRole('textbox', { name: 'What was the task?', exact: true }).fill(task);
    await panel.getByRole('textbox', { name: 'What did you personally do?', exact: true }).fill(role);
    await panel.getByRole('checkbox', { name: 'Include task', exact: true }).check();
    await panel.getByRole('checkbox', { name: 'Include my role', exact: true }).check();
    return panel;
  }
  async function confirmSupplement(page: Page) {
    const panel = page.getByRole('region', { name: 'Add experience details', exact: true });
    await panel.getByRole('checkbox', { name: 'I confirm the selected information is accurate.', exact: true }).check();
    await panel.getByRole('button', { name: 'Confirm and add to my master résumé', exact: true }).click();
    await expect(panel.getByText('Added to your master résumé. The current target draft is unchanged. Rebuild it only when you choose.', { exact: true })).toBeVisible();
  }

  // Replace only the new model HTTP boundary. These cases verify browser
  // binding/review/persistence, not a real model's semantic grounding quality.
  const AI_URL = '**/api/tailor/full-target/suggestions';
  const aiPanel = (page: Page) => page.getByRole('region', { name: 'AI adaptation suggestions', exact: true });
  const draftLines = (draft: TargetResumeV1) => draft.document.sections.flatMap(section => section.blocks.flatMap(block =>
    block.lines.map(line => ({ section, block, line }))));
  const aiUnits = (draft: TargetResumeV1) => draftLines(draft).filter(unit => unit.section.kind !== 'basics');
  function targetEvidence(draft: TargetResumeV1): TargetResumeAiEvidence {
    const description = Array.from(draft.target_snapshot.description);
    if (description.length) return { field: 'description', requirement_index: null, start: 0,
      end: Math.min(description.length, 80), quote: description.slice(0, 80).join('') };
    const index = draft.target_snapshot.requirements.findIndex(value => value.length > 0);
    expect(index, 'the real target must supply an exact supporting quote').toBeGreaterThanOrEqual(0);
    const requirement = Array.from(draft.target_snapshot.requirements[index]);
    return { field: 'requirement', requirement_index: index, start: 0,
      end: Math.min(requirement.length, 80), quote: requirement.slice(0, 80).join('') };
  }
  function aiReply(request: TargetResumeAiRequest, structureOnly = false): TargetResumeAiResponse {
    const units = aiUnits(request.draft);
    const selected = new Set(request.selected_unit_ids);
    return {
      ...(request.support_groups === undefined ? {} : {support_groups:request.support_groups}), version: 1, pipeline_version: 'full-target-v6', request_id: request.request_id,
      document_id: request.draft.id, opportunity_id: request.draft.opportunity_id,
      document_signature: request.document_signature, base: structuredClone(request.draft.base),
      manifest: { unit_ids: units.map(unit => unit.line.id),
        protected_unit_count: draftLines(request.draft).filter(unit => unit.section.kind === 'basics').length },
      method: 'ai', logical_calls: structureOnly ? 1 : 2, provider_attempts_upper_bound: structureOnly ? 2 : 4,
      receipts: units.filter(unit => selected.has(unit.line.id)).map(({ section, block, line }) => {
        // The whole line linked to the quoted requirement: advice, never a claimed match.
        const target = targetEvidence(request.draft);
        const links = line.original.trim() ? [{ id: 'L1', relation: 'broader' as const, entailed: false, target_evidence: target,
          source_evidence: { unit_id: line.id, start: 0, end: Array.from(line.original).length, quote: line.original }, written_as: null }] : [];
        const rewritten = !structureOnly && line.evidence.kind === 'experience';
        return {
          unit_id: line.id, section_id: section.id, block_id: block.id,
          evidence: { ...line.evidence }, before_text: line.text,
          status: structureOnly && line.evidence.kind === 'experience' ? 'unchanged' as const : 'suggested' as const,
          reason_code: structureOnly && line.evidence.kind === 'experience' ? 'no_safe_change' as const : null,
          suggestion: { priority: section.kind === 'other' && links.length ? 'high' as const : block.id === 'project-2' ? 'normal' as const : 'low' as const,
            reason: 'Review this complete item alongside the quoted target requirement.',
            target_evidence: links.map(link => link.target_evidence), links, ops: rewritten ? ['verb_first' as const] : [],
            proposed_text: rewritten ? `${line.text}\nReviewed wording.` : null, alternative_text: null },
        };
      }),
    };
  }
  async function captureAi(page: Page, answer: (request: TargetResumeAiRequest, index: number, route: Route) => Promise<void>) {
    const requests: TargetResumeAiRequest[] = [];
    await page.route(AI_URL, async route => {
      expect(route.request().method()).toBe('POST');
      const request = route.request().postDataJSON() as TargetResumeAiRequest;
      requests.push(request); await answer(request, requests.length - 1, route);
    });
    return requests;
  }
  const fulfillAi = (route: Route, reply: TargetResumeAiResponse) => route.fulfill({
    status: 200, contentType: 'application/json', body: JSON.stringify(reply),
  });
  function targetWrites(page: Page) {
    const writes: unknown[] = [];
    page.on('request', request => {
      if (request.url().includes('/rest/v1/rpc/commit_target_resume_with_provenance_cas')) writes.push(request.postDataJSON());
    });
    return writes;
  }
  async function expectDraftText(page: Page, draft: TargetResumeV1) {
    for (const { line } of draftLines(draft)) {
      await expect(page.locator(`textarea[id$="-${line.id}"]`)).toHaveValue(line.text);
    }
  }

  test('AI sees every batch and the long tail, but only an explicitly selected rewrite changes the independent draft', async ({ page }, testInfo) => {
    const data = aiProfile();
    const requests = await captureAi(page, async (request, _index, route) => { await fulfillAi(route, aiReply(request)); });
    await create(page, data); const writes = targetWrites(page);
    const before = await page.getByRole('region', { name: 'Current target draft preview' }).textContent();
    await aiPanel(page).getByRole('button', { name: 'Generate AI suggestions', exact: true }).click();
    await expect(aiPanel(page).getByRole('checkbox', { name: /^Use rewrite:/ })).toHaveCount(15);
    await expect(aiPanel(page).getByRole('checkbox', { name: 'Use suggested section and block order', exact: true })).toBeEnabled();
    const firstRewrite = aiPanel(page).getByRole('article', { name: /^AI rewrite / }).first();
    await firstRewrite.scrollIntoViewIfNeeded();
    await expect(firstRewrite).toBeInViewport();
    const widths = await aiPanel(page).evaluate(panel => ({
      viewport: window.innerWidth,
      document: document.documentElement.scrollWidth,
      panelContent: panel.scrollWidth,
      panelAvailable: panel.clientWidth,
      left: panel.getBoundingClientRect().left,
      right: panel.getBoundingClientRect().right,
    }));
    expect(widths.document).toBeLessThanOrEqual(widths.viewport + 1);
    expect(widths.panelContent).toBeLessThanOrEqual(widths.panelAvailable + 1);
    expect(widths.left).toBeGreaterThanOrEqual(-1);
    expect(widths.right).toBeLessThanOrEqual(widths.viewport + 1);
    await page.screenshot({ path: testInfo.outputPath('ai-target-resume-first-rewrite.png'), fullPage: false });
    const draft = requests[0].draft;
    const expected = aiUnits(draft);
    expect(expected.length).toBeGreaterThan(24);
    expect(requests.length).toBeGreaterThan(1);
    const sent = requests.flatMap(request => request.selected_unit_ids);
    expect([...sent].sort()).toEqual(expected.map(unit => unit.line.id).sort());
    expect(new Set(sent).size).toBe(sent.length);
    expect(expected.find(unit => unit.line.evidence.id === 'long-note')!.line.text).toBe(longField);
    expect(expected.some(unit => unit.line.text.endsWith('尾部依据 14。'))).toBe(true);
    expect(expected.some(unit => unit.line.evidence.id === 'not-confirmed')).toBe(false);
    expect(requests.every(request => request.draft.base_snapshot.resume_text === raw)).toBe(true);
    await expectDraftText(page, draft); expect(writes).toHaveLength(0);
    expect(await page.getByRole('region', { name: 'Current target draft preview' }).textContent()).toBe(before);
    const picked = expected.find(unit => unit.line.evidence.id === 'ai-detail-14')!;
    const suggestion = aiPanel(page).getByRole('article', { name: `AI rewrite ${picked.line.id}`, exact: true });
    await expect(suggestion).toContainText(picked.line.text);
    expect(await suggestion.locator('blockquote').textContent()).toBe(`Opportunity citation: ${targetEvidence(draft).quote}`);
    await aiPanel(page).getByRole('checkbox', { name: `Use rewrite: ${picked.line.id}`, exact: true }).check();
    await expect(aiPanel(page).getByRole('checkbox', { name: 'Use suggested section and block order', exact: true })).not.toBeChecked();
    await aiPanel(page).getByText('Preview complete résumé before applying', { exact: true }).click();
    await expect(aiPanel(page).getByRole('region', { name: 'Before AI changes', exact: true })).not.toContainText('Reviewed wording.');
    await expect(aiPanel(page).getByRole('region', { name: 'After selected AI changes', exact: true })).toContainText(`${picked.line.text}\nReviewed wording.`);
    await aiPanel(page).getByRole('button', { name: 'Apply selected suggestions', exact: true }).click();
    const desired = structuredClone(draft);
    draftLines(desired).find(unit => unit.line.id === picked.line.id)!.line.text += '\nReviewed wording.';
    await expectDraftText(page, desired); expect(writes).toHaveLength(0);
    const receipt = await save(page, 0);
    expect(receipt.doc).toEqual(desired); expect(writes).toHaveLength(1);
    await unchangedMaster(page, data);
    await page.getByRole('button', { name: 'Close target résumé', exact: true }).click();
    await page.reload(); await page.getByRole('button', { name: 'Renovate resume', exact: true }).click();
    await expectDraftText(page, desired); await unchangedMaster(page, data);
  });

  test('AI responses cannot overwrite a later manual edit or bind to a changed master', async ({ page, context }) => {
    const held: Array<{ release: () => void; settled: Promise<void> }> = [];
    const requests = await captureAi(page, async (request, _index, route) => {
      let release!: () => void; const gate = new Promise<void>(resolve => { release = resolve; });
      let done!: () => void; const settled = new Promise<void>(resolve => { done = resolve; });
      held.push({ release, settled });
      await gate;
      try { await fulfillAi(route, aiReply(request)); }
      catch (error) { if (!route.request().failure()) throw error; }
      finally { done(); }
    });
    await create(page); const writes = targetWrites(page);
    try {
      await aiPanel(page).getByRole('button', { name: 'Generate AI suggestions', exact: true }).click();
      await expect.poll(() => held.length).toBe(1);
      await page.getByRole('textbox', { name: 'Edit Full name', exact: true }).fill('My later manual name');
      held[0].release(); await held[0].settled;
      await expect(aiPanel(page).getByRole('checkbox', { name: /^Use rewrite:/ })).toHaveCount(0);
      await expect(page.getByRole('textbox', { name: 'Edit Full name', exact: true })).toHaveValue('My later manual name');
      await expect(aiPanel(page).getByRole('button', { name: 'Generate AI suggestions', exact: true })).toBeEnabled();
      await aiPanel(page).getByRole('button', { name: 'Generate AI suggestions', exact: true }).click();
      await expect.poll(() => held.length).toBe(2);
      const other = await context.newPage();
      try {
        await other.goto('/'); await openOptional(other, 'master'); const masterCard = other.locator('#resume-master');
        await masterCard.getByText('Open full résumé editor', { exact: true }).click();
        await masterCard.getByRole('textbox', { name: 'Full name', exact: true }).fill('Changed source master name');
        await masterCard.getByRole('button', { name: 'Confirm Full name', exact: true }).click();
        const saved = other.waitForResponse(response => response.url().includes('/rest/v1/rpc/commit_profile_patch_cas')
          && response.request().postDataJSON()?.p_patch?.resume_master?.basics?.name?.value === 'Changed source master name');
        await masterCard.getByRole('button', { name: 'Apply changes', exact: true }).click();
        expect(['applied', 'unchanged']).toContain((await (await saved).json()).status);
        await page.bringToFront();
        await expect(page.getByText(/This draft was created from different profile or target materials/)).toBeVisible();
        held[1].release(); await held[1].settled;
        await expect(aiPanel(page).getByRole('checkbox', { name: /^Use rewrite:/ })).toHaveCount(0);
        await expect(page.getByRole('textbox', { name: 'Edit Full name', exact: true })).toHaveValue('My later manual name');
        expect(requests).toHaveLength(2); expect(writes).toHaveLength(0);
      } finally { await other.close(); }
    } finally { for (const request of held) request.release(); }
  });

  test('AI failures and incomplete budget receipts preserve the draft and only continue after an explicit request', async ({ page }) => {
    let stage: 'error' | 'partial' | 'complete' = 'error';
    let unresolved: string[] = [];
    const requests = await captureAi(page, async (request, _index, route) => {
      if (stage === 'error') { await route.fulfill({ status: 503, contentType: 'application/json', body: '{}' }); return; }
      const reply = aiReply(request);
      if (stage === 'partial') {
        const missing = reply.receipts.at(-1)!;
        const budget = reply.receipts.at(-2)!;
        unresolved = [missing.unit_id, budget.unit_id];
        // The server accounts for a missing model result explicitly; an
        // omitted wire receipt would invalidate the entire batch instead.
        missing.status = 'skipped'; missing.reason_code = 'missing_result'; missing.suggestion = null;
        budget.status = 'skipped'; budget.reason_code = 'budget_exhausted'; budget.suggestion = null;
        reply.method = 'partial';
      }
      await fulfillAi(route, reply);
    });
    await create(page, aiProfile()); const writes = targetWrites(page);
    await aiPanel(page).getByRole('button', { name: 'Generate AI suggestions', exact: true }).click();
    const resume = aiPanel(page).getByRole('button', { name: 'Continue remaining suggestions', exact: true });
    await expect(resume).toBeEnabled(); expect(requests).toHaveLength(1);
    await expectDraftText(page, requests[0].draft); expect(writes).toHaveLength(0);
    stage = 'partial'; await resume.click();
    await expect.poll(() => requests.length).toBe(2);
    await expect(resume).toBeEnabled(); expect(requests).toHaveLength(2);
    await expectDraftText(page, requests[0].draft); expect(writes).toHaveLength(0);
    const successful = new Set(requests[1].selected_unit_ids.filter(id => !unresolved.includes(id)));
    stage = 'complete'; await resume.click();
    await expect(aiPanel(page).getByRole('checkbox', { name: 'Use suggested section and block order', exact: true })).toBeEnabled();
    await expect(aiPanel(page).getByRole('checkbox', { name: /^Use rewrite:/ })).toHaveCount(15);
    const continued = requests.slice(2).flatMap(request => request.selected_unit_ids);
    expect(continued).toEqual(expect.arrayContaining(unresolved));
    expect(continued.some(id => successful.has(id))).toBe(false);
    expect(new Set(continued).size).toBe(continued.length);
    expect(new Set([...successful, ...continued])).toEqual(new Set(aiUnits(requests[0].draft).map(unit => unit.line.id)));
    await expectDraftText(page, requests[0].draft); expect(writes).toHaveLength(0);
  });

  test('AI structure selection is independent of rewriting and preserves protected facts, source snapshots and inclusion choices', async ({ page }) => {
    const requests = await captureAi(page, async (request, _index, route) => { await fulfillAi(route, aiReply(request, true)); });
    const data = aiProfile(); await create(page, data);
    await page.getByRole('checkbox', { name: 'Include field: Degree', exact: true }).uncheck();
    await page.getByTestId('target-block-project-1').getByRole('checkbox', { name: /^Include whole block/ }).uncheck();
    const writes = targetWrites(page);
    await aiPanel(page).getByRole('button', { name: 'Generate AI suggestions', exact: true }).click();
    await expect.poll(() => requests.flatMap(request => request.selected_unit_ids).length).toBeGreaterThan(24);
    const order = aiPanel(page).getByRole('checkbox', { name: 'Use suggested section and block order', exact: true });
    await expect(order).toBeEnabled(); await expect(order).not.toBeChecked();
    await expect(aiPanel(page).getByRole('checkbox', { name: /^Use rewrite:/ })).toHaveCount(0);
    const before = requests[0].draft;
    await expectDraftText(page, before); expect(writes).toHaveLength(0);
    await order.check();
    await aiPanel(page).getByRole('button', { name: 'Apply selected suggestions', exact: true }).click();
    await expectDraftText(page, before); expect(writes).toHaveLength(0);
    const receipt = await save(page, 0); const after = receipt.doc as TargetResumeV1;
    expect(after.base).toEqual(before.base); expect(after.base_snapshot).toEqual(before.base_snapshot);
    expect(after.target_snapshot).toEqual(before.target_snapshot);
    expect(after.document.sections.map(section => section.id)).not.toEqual(before.document.sections.map(section => section.id));
    const byId = (draft: TargetResumeV1) => Object.fromEntries(draftLines(draft).map(unit => [unit.line.id, unit.line]));
    expect(byId(after)).toEqual(byId(before));
    const flags = (draft: TargetResumeV1) => Object.fromEntries(draft.document.sections.flatMap(section => [
      [section.id, section.included], ...section.blocks.map(block => [block.id, block.included]),
    ]));
    expect(flags(after)).toEqual(flags(before));
    expect(after.document.sections.find(section => section.id === 'activities')!.blocks.map(block => block.id)).toEqual(['project-2', 'project-1']);
    await unchangedMaster(page, data);
  });

  test('confirms supplemental facts once while preserving the current target until an explicit rebuild', async ({ page }, testInfo) => {
    const panel = await prepareSupplement(page);
    const writes: Array<Record<string, unknown>> = [];
    const providerRequests: string[] = [];
    page.on('request', r => {
      if (r.url().includes('/rest/v1/rpc/commit_profile_patch_cas')) writes.push(r.postDataJSON());
      if (r.url().includes('/api/tailor/')) providerRequests.push(r.url());
    });
    await page.getByRole('textbox', { name: 'Edit Full name', exact: true }).fill('Target-only manual name');
    await page.getByRole('checkbox', { name: 'Include field: Degree', exact: true }).uncheck();
    const task = 'Compare the instrument readings 王🧪; no claim of improved accuracy.';
    const role = 'I measured 12 samples; the team designed the study.';
    await fillSupplement(page, task, role);
    await expect(panel.getByRole('region', { name: 'Information to confirm' })).toHaveText(/Task: Compare the instrument readings/);
    expect(writes).toHaveLength(0);
    await expect(panel.getByRole('button', { name: 'Confirm and add to my master résumé', exact: true })).toBeDisabled();
    await page.getByRole('button', { name: 'Add experience details', exact: true }).click();
    await page.getByRole('button', { name: 'Close target résumé', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Target résumé', exact: true }).getByRole('alert')).toContainText('unsaved edits, suggestions or answers');
    await page.getByRole('button', { name: 'Keep editing', exact: true }).click();
    await page.getByRole('button', { name: 'Add experience details', exact: true }).click();
    await expect(panel.getByRole('textbox', { name: 'What was the task?', exact: true })).toHaveValue(task);
    await confirmSupplement(page);
    await expect(panel.getByRole('checkbox', { name: 'I confirm the selected information is accurate.', exact: true })).toBeChecked();
    await expect(panel.getByRole('button', { name: 'Added to master résumé', exact: true })).toBeDisabled();
    expect(writes).toHaveLength(1);
    const patch = writes[0].p_patch as { resume_text: string; experience_entries: { id: string; text: string; status: string; source: {kind:string}; revision: number }[]; resume_master: typeof master };
    expect(patch.resume_text).toBe(raw);
    expect(patch.experience_entries[0].text).toBe(fullDetail);
    const added = patch.experience_entries.filter(e => !['project-evidence', 'not-confirmed'].includes(e.id));
    expect(added).toHaveLength(1);
    expect(added[0]).toMatchObject({ text: `Task: ${task}\nMy role: ${role}`, status: 'confirmed', source: {kind:'manual'}, revision: 1 });
    expect(patch.resume_master.activities[0].details).toContainEqual({ id: added[0].id, revision: 1 });
    await expect(page.getByRole('textbox', { name: 'Edit Full name', exact: true })).toHaveValue('Target-only manual name');
    await expect(page.getByRole('checkbox', { name: 'Include field: Degree', exact: true })).not.toBeChecked();
    await expect(page.getByRole('region', { name: 'Current target draft preview' })).not.toContainText(task);
    await page.getByRole('button', { name: 'Rebuild from current confirmed master', exact: true }).click();
    await expect(page.getByRole('dialog', { name: 'Target résumé', exact: true }).getByRole('alert')).toContainText('Existing edits will not carry over');
    await page.getByRole('button', { name: 'Keep editing', exact: true }).click();
    await expect(page.getByRole('textbox', { name: 'Edit Full name', exact: true })).toHaveValue('Target-only manual name');
    await page.screenshot({ path: testInfo.outputPath('supplement-confirmed.png'), fullPage: false });
    await page.getByRole('button', { name: 'Rebuild from current confirmed master', exact: true }).click();
    await page.getByRole('button', { name: 'Create new draft', exact: true }).click();
    await expect(page.getByRole('region', { name: 'Current target draft preview' })).toContainText(task);
    await expect(page.getByRole('textbox', { name: 'Edit Full name', exact: true })).toHaveValue('Alex 王');
    expect(providerRequests).toEqual([]);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 2)).toBe(true);
  });

  test('retries an uncertain supplement save without adding a second entry', async ({ page }) => {
    const panel = await prepareSupplement(page);
    const task = 'Record a result without inventing a percentage.';
    await fillSupplement(page, task);
    let loseFirstReceipt = true;
    const sent: Array<{p_patch:{experience_entries:Array<{id:string;text:string}>}}> = [];
    await page.route('**/rest/v1/rpc/commit_profile_patch_cas', async route => {
      sent.push(route.request().postDataJSON());
      if (loseFirstReceipt) {
        loseFirstReceipt = false;
        await route.fetch(); // The loopback server commits, but this response is lost.
        await route.abort('failed');
      } else await route.continue();
    });
    await panel.getByRole('checkbox', { name: 'I confirm the selected information is accurate.', exact: true }).check();
    await panel.getByRole('button', { name: 'Confirm and add to my master résumé', exact: true }).click();
    await expect(panel.getByRole('button', { name: 'Retry cloud save', exact: true })).toBeVisible({ timeout: 15_000 });
    await expect(panel.getByRole('textbox', { name: 'What was the task?', exact: true })).toHaveValue(task);
    await panel.getByRole('button', { name: 'Retry cloud save', exact: true }).click();
    await expect(panel.getByText(/Added to your master résumé/)).toBeVisible();
    expect(sent.length).toBeGreaterThanOrEqual(2);
    const additions = sent.map(request => request.p_patch.experience_entries.filter(e => e.text.includes(task)));
    expect(additions.every(list => list.length === 1)).toBe(true);
    expect(new Set(additions.map(list => list[0].id)).size).toBe(1);
  });

  test('requires review after another tab changes the master and preserves unconfirmed answers', async ({ page, context }) => {
    const firstPanel = await prepareSupplement(page);
    await fillSupplement(page, 'First tab personal details');
    const second = await context.newPage(); await open(second);
    await second.getByRole('button', { name: 'Add experience details', exact: true }).click();
    const secondPanel = second.getByRole('region', { name: 'Add experience details', exact: true });
    await expect(secondPanel.getByRole('combobox')).toBeEnabled();
    await secondPanel.getByRole('combobox').selectOption('project-1');
    await fillSupplement(second, 'Second tab confirmed details'); await confirmSupplement(second);
    await page.bringToFront();
    await expect(firstPanel.getByText(/Your profile or target changed/)).toBeVisible();
    await expect(firstPanel.getByRole('textbox', { name: 'What was the task?', exact: true })).toHaveValue('First tab personal details');
    await expect(firstPanel.getByRole('button', { name: 'Confirm and add to my master résumé', exact: true })).toBeDisabled();
    await firstPanel.getByRole('button', { name: 'Review current materials', exact: true }).click();
    await expect(firstPanel.getByRole('combobox')).toBeEnabled();
    await confirmSupplement(page);
    const stored = await page.evaluate(key => JSON.parse(localStorage.getItem(key) ?? '{}'), STORAGE_KEYS.PROFILE);
    expect(stored.experience_entries.filter((e:{text:string}) => e.text.includes('First tab personal details'))).toHaveLength(1);
    expect(stored.experience_entries.filter((e:{text:string}) => e.text.includes('Second tab confirmed details'))).toHaveLength(1);
    await second.close();
  });

  test('keeps full confirmed content, saves independent edits and reloads them without changing the master', async ({ page }, testInfo) => {
    const errors: string[] = []; page.on('pageerror', e => errors.push(e.message));
    await create(page);
    const preview = page.getByRole('region', { name: 'Current target draft preview' });
    await expect(preview).toContainText(fullDetail);
    await expect(preview).toContainText('J. Lee; Alex 王; M. Doe');
    await expect(preview).toContainText('Submitted, not accepted');
    await expect(preview).not.toContainText('UNCONFIRMED MUST NOT APPEAR IN DRAFT');
    await expect(page.getByRole('textbox', { name: 'Edit Extended note', exact: true })).toHaveValue(longField);
    const name = page.getByRole('textbox', { name: 'Edit Full name', exact: true });
    await name.fill('Alex 王'); await name.press('End'); await name.pressSequentially(' — targeted');
    await expect(name).toHaveValue('Alex 王 — targeted');
    await expect(name).toBeFocused();
    const receipt = await save(page, 0);
    expect(receipt.status).toBe('saved'); expect(receipt.revision).toBe(1);
    expect(receipt.doc.base_snapshot.resume_text).toBe(raw);
    expect(receipt.doc.base_snapshot.resume_master).toEqual(master);
    await expect(page.getByText('Saved version 1', { exact: true })).toBeVisible();
    await unchangedMaster(page);
    await page.getByRole('button', { name: 'Close target résumé', exact: true }).click();
    await page.reload();
    await page.getByRole('button', { name: 'Renovate resume', exact: true }).click();
    await expect(name).toHaveValue('Alex 王 — targeted');
    await expect(page.getByRole('textbox', { name: 'Edit Extended note', exact: true })).toHaveValue(longField);
    await expect(preview).toContainText(fullDetail);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth + 2)).toBe(true);
    await preview.screenshot({ path: testInfo.outputPath('full-target-preview.png') });
    await page.getByRole('button', { name: 'Save target draft', exact: true }).scrollIntoViewIfNeeded();
    await page.screenshot({ path: testInfo.outputPath('full-target-workspace.png'), fullPage: false });
    await unchangedMaster(page); expect(errors).toEqual([]);
  });

  test('restores a full historical version as a new save', async ({ page }) => {
    await create(page); expect((await save(page, 0)).revision).toBe(1);
    await page.getByRole('textbox', { name: 'Edit Full name', exact: true }).fill('Manual version two');
    expect((await save(page, 1)).revision).toBe(2);
    await page.getByText('Version history', { exact: true }).click();
    await page.getByRole('button', { name: 'Load latest 20 versions', exact: true }).click();
    await page.getByRole('button', { name: /^View version 1 ·/ }).click();
    const old = page.getByRole('region', { name: 'Selected historical version preview' });
    await expect(old).toContainText('Alex 王'); await expect(old).toContainText(longField);
    const response = page.waitForResponse(r => r.url().includes('/rest/v1/rpc/commit_target_resume_with_provenance_cas')
      && r.request().postDataJSON()?.p_expected_revision === 2);
    await page.getByRole('button', { name: 'Restore selected version as a new save', exact: true }).click();
    const receipt = await (await response).json();
    expect(receipt.status).toBe('saved'); expect(receipt.revision).toBe(3);
    await expect(page.getByRole('textbox', { name: 'Edit Full name', exact: true })).toHaveValue('Alex 王');
    await page.getByRole('button', { name: 'Load latest 20 versions', exact: true }).click();
    await expect(page.getByRole('button', { name: /^View version 1 ·/ })).toBeVisible();
    await expect(page.getByRole('button', { name: /^View version 2 ·/ })).toBeVisible();
    await expect(page.getByRole('button', { name: /^View version 3 ·/ })).toBeVisible();
    await unchangedMaster(page);
  });

  test('keeps edits when another tab saves first', async ({ page, context }) => {
    let targetReads = 0;
    context.on('request', request => {
      if (request.method() === 'GET' && request.url().includes('/rest/v1/target_resumes?')) targetReads += 1;
    });
    await create(page); expect((await save(page, 0)).revision).toBe(1);
    const other = await context.newPage();
    await test.step('Open saved target in second tab', async () => { await open(other); });
    await expect(other.getByRole('textbox', { name: 'Edit Full name', exact: true })).toHaveValue('Alex 王');
    await test.step('Edit first tab', async () => {
      await page.getByRole('textbox', { name: 'Edit Full name', exact: true }).fill('First tab accepted');
      await expect(page.getByRole('textbox', { name: 'Edit Full name', exact: true })).toHaveValue('First tab accepted');
    });
    expect((await save(page, 1)).revision).toBe(2);
    await other.getByRole('textbox', { name: 'Edit Full name', exact: true }).fill('Second tab unsaved');
    expect((await save(other, 1)).status).toBe('conflict');
    await expect(other.getByText(/A newer server version exists/)).toBeVisible();
    await expect(other.getByRole('textbox', { name: 'Edit Full name', exact: true })).toHaveValue('Second tab unsaved');
    await other.getByRole('button', { name: 'Discard local edits and load server version', exact: true }).click();
    await expect(other.getByRole('textbox', { name: 'Edit Full name', exact: true })).toHaveValue('First tab accepted');
    await unchangedMaster(page);
    // Two opening reads and one explicit conflict reload should remain bounded.
    // The former same-owner marker loop made over 10,000 reads in 90 seconds.
    expect(targetReads).toBeLessThanOrEqual(6);
    await other.close();
  });

  test('read failure pauses creation and retry loads safely', async ({ page }) => {
    await seed(page);
    let fail = true;
    await page.route('**/rest/v1/target_resumes?*', async route => {
      if (fail) await route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ message: 'synthetic unavailable' }) });
      else await route.continue();
    });
    await open(page);
    // The client retries GET 503 after 1s, 2s and 4s before surfacing failure.
    await expect(page.getByText(/The saved résumé could not be read/)).toBeVisible({ timeout: 15_000 });
    await expect(page.getByRole('button', { name: 'Create from confirmed master', exact: true })).toHaveCount(0);
    fail = false;
    await page.getByRole('button', { name: 'Retry reading saved résumé', exact: true }).click();
    await page.getByRole('button', { name: 'Create from confirmed master', exact: true }).click();
    await expect(page.getByRole('textbox', { name: 'Edit Full name', exact: true })).toHaveValue('Alex 王');
  });
});
