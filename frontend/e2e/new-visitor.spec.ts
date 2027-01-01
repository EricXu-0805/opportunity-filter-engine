import { expect, test, type Page } from '@playwright/test';
import { dictionaries } from '../src/i18n/dictionaries';
import { STORAGE_KEYS } from '../src/lib/storage-keys';
import { chooseYear, openOptional } from './home-form';

/**
 * A browser that has never been here, from landing to a list of matches.
 *
 * Every other spec starts from a storageState that has already answered the
 * school question (global-setup). That is how a start screen whose only button
 * never worked once reached production unseen, so this spec opts out.
 *
 * NOT `storageState: undefined`: Playwright reads that as "unspecified" and
 * falls back to the project default. An explicitly EMPTY state is the only way
 * to get a fresh browser.
 */
test.use({ storageState: { cookies: [], origins: [] } });

const PHONE = { width: 390, height: 844 };
const confirmedSchool = (page: Page) => page.evaluate((key) => Object.entries(localStorage)
  .filter(([name]) => name.includes(key))
  .map(([, value]) => JSON.parse(value))
  .find((value) => value?.slug)?.slug ?? null, STORAGE_KEYS.SCHOOL_CONFIRMED);

for (const locale of ['en', 'zh'] as const) {
  const t = dictionaries[locale];
  test(`${locale}: a first visit sets college, major, year and two topics, and sees matches with nothing in the way`, async ({ page, context, baseURL }) => {
    test.setTimeout(120_000); // one real ranking and four page loads
    const errors: string[] = []; page.on('pageerror', (error) => errors.push(error.message));
    await context.addCookies([{ name: STORAGE_KEYS.LOCALE, value: locale, url: baseURL! }]);
    await page.goto('/');

    await expect(page.locator('#college')).toBeEnabled({ timeout: 30_000 });
    await expect(page.getByRole('dialog')).toHaveCount(0);
    await expect(page.getByTestId('school-prefilled')).toHaveText(t.home.form.schoolPrefilled);
    const generate = page.getByTestId('generate-matches');
    await expect(generate).toBeDisabled();
    await expect(page.locator('#match-validation')).toHaveText(t.home.validation.requiredFields);

    await page.selectOption('#college', 'Grainger College of Engineering');
    await page.selectOption('#major', 'Computer Engineering');
    await chooseYear(page, 'Sophomore');
    // Research areas are optional: the button does not wait for them.
    await expect(generate).toBeEnabled();
    const topics = page.getByRole('group', { name: t.home.form.interestSuggestLabel });
    await topics.getByRole('button', { name: locale === 'zh' ? '计算机视觉' : 'Computer Vision', exact: true }).click();
    await topics.getByRole('button', { name: locale === 'zh' ? '机器人' : 'Robotics', exact: true }).click();
    await expect(page.locator('#research_interests')).toHaveValue('Computer Vision, Robotics');
    await expect(topics.locator('[aria-pressed="true"]')).toHaveCount(2);

    await generate.click();
    await page.waitForURL('**/results*', { timeout: 30_000 });
    await expect(page.locator('[id^="match-card-"]').first()).toBeVisible({ timeout: 60_000 });
    // Generate confirmed the school on the form, so no page asks again.
    expect(await confirmedSchool(page)).toBe('uiuc');
    await page.goto('/favorites');
    await page.waitForLoadState('networkidle');
    await expect(page.getByText(t.schoolConfirm.title)).toHaveCount(0);
    await page.goto('/');
    await expect(page.locator('#major')).toHaveValue('Computer Engineering', { timeout: 30_000 });
    await expect(page.getByTestId('school-prefilled')).toBeEmpty();
    expect(errors).toEqual([]);
  });
}

test('a first visit to another page is asked for the school once', async ({ page }) => {
  await page.goto('/favorites');
  const question = page.getByRole('dialog');
  await expect(question).toContainText(dictionaries.en.schoolConfirm.title, { timeout: 20_000 });
  await page.getByText(dictionaries.en.schoolConfirm.confirm, { exact: true }).click();
  await expect(question).toHaveCount(0, { timeout: 15_000 });
  await page.reload();
  await page.waitForLoadState('networkidle');
  await expect(page.getByText(dictionaries.en.schoolConfirm.title)).toHaveCount(0);
});

test('a first visit to the sign-in page is not asked for the school underneath the sign-in dialog', async ({ page }) => {
  await page.goto('/auth/sign-in');
  const email = page.getByRole('dialog').getByLabel('Email', { exact: true });
  await expect(email).toBeVisible({ timeout: 20_000 });
  await page.waitForLoadState('networkidle');
  await page.waitForTimeout(1_000); // the question follows a profile read
  await expect(page.getByRole('dialog')).toHaveCount(1);
  await expect(page.getByText(dictionaries.en.schoolConfirm.title)).toHaveCount(0);
});

for (const id of ['resume-master', 'experience-library', 'student_name']) {
  test(`a link to /#${id} opens its row below the header`, async ({ page }) => {
    await page.goto(`/#${id}`);
    await expect(page.locator('#college')).toBeEnabled({ timeout: 30_000 });
    await expect.poll(async () => {
      const top = (await page.locator(`#${id}`).boundingBox())?.y ?? -1;
      return top >= 48 && top <= 260;
    }).toBe(true);
  });
}

for (const [name, viewport] of [['desktop', { width: 1366, height: 900 }], ['phone', PHONE], ['small phone', { width: 320, height: 568 }]] as const) {
  test(`${name}: Generate is on screen at every scroll position and covers nothing at the end of the page`, async ({ page }) => {
    await page.setViewportSize(viewport);
    await page.goto('/');
    await expect(page.locator('#college')).toBeEnabled({ timeout: 30_000 });
    const height = await page.evaluate(() => document.documentElement.scrollHeight);
    for (let y = 0; y < height; y += Math.round(viewport.height / 2)) {
      await page.evaluate((top) => window.scrollTo({ top, behavior: 'instant' }), y);
      await expect(page.getByTestId('generate-matches')).toBeInViewport({ ratio: 1 });
    }
    await page.evaluate(() => window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'instant' }));
    const bar = (await page.getByTestId('generate-bar').boundingBox())!;
    const footer = (await page.locator('footer').last().boundingBox())!;
    expect(footer.y + footer.height).toBeLessThanOrEqual(bar.y + 1);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(viewport.width);
  });
}

test('phone: school, major and year are all on the first screen', async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto('/');
  await expect(page.locator('#college')).toBeEnabled({ timeout: 30_000 });
  const bar = (await page.getByTestId('generate-bar').boundingBox())!;
  const years = (await page.getByTestId('year-pills').boundingBox())!;
  expect(years.y + years.height).toBeLessThanOrEqual(bar.y);
  // Phone controls are at least 44 px high.
  const low = await page.locator('main').evaluate((main) => [...main.querySelectorAll('button, select, summary, label:has(input)')]
    .filter((node) => node.checkVisibility())
    .filter((node) => node.getBoundingClientRect().height < 44)
    .map((node) => `${node.tagName} ${node.textContent?.trim().slice(0, 30)} ${node.getBoundingClientRect().height}`));
  expect(low).toEqual([]);
});

test('phone: tabbing backwards never stops with a control under the header', async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto('/');
  await expect(page.locator('#college')).toBeEnabled({ timeout: 30_000 });
  await page.getByTestId('home-save-cta-button').focus();
  for (let step = 0; step < 30; step += 1) {
    await page.keyboard.press('Shift+Tab');
    await expect.poll(() => page.evaluate(() => {
      const header = document.querySelector('header')!.getBoundingClientRect().bottom;
      const at = document.activeElement!.getBoundingClientRect();
      return at.top >= header ? 'clear' : `${document.activeElement!.textContent?.slice(0, 30)} at ${at.top}`;
    })).toBe('clear');
  }
});

test('phone: the bar does not cover the field being typed in when the keyboard takes half the screen', async ({ page }) => {
  await page.setViewportSize(PHONE);
  await page.goto('/');
  await expect(page.locator('#college')).toBeEnabled({ timeout: 30_000 });
  await openOptional(page, 'name', 'links');
  for (const field of ['#research_interests', '#student_name', '#github_url']) {
    await page.setViewportSize(PHONE);
    await page.locator(field).focus();
    await page.evaluate((selector) => {
      const box = document.querySelector(selector)!.getBoundingClientRect();
      window.scrollBy({ top: box.bottom - (innerHeight - 110), behavior: 'instant' });
    }, field);
    await page.setViewportSize({ width: PHONE.width, height: 480 });
    await expect.poll(async () => {
      const bar = (await page.getByTestId('generate-bar').boundingBox())!;
      const box = (await page.locator(field).boundingBox())!;
      return box.y >= 0 && box.y + box.height <= bar.y;
    }, { message: field }).toBe(true);
  }
});
