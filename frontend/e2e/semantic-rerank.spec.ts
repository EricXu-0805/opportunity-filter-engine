import { test, expect, type Page } from '@playwright/test';
import { en } from '../src/i18n/dictionaries';
import { chooseYear } from './home-form';

const ORDER = en.results.built.order;
const AI_IN_ADDRESS = /[?&]ai=/;

async function firstList(page: Page) {
  await expect(page.locator('[id^="match-card-"]').first()).toBeVisible({ timeout: 30_000 });
}

async function goToResults(page: Page, interests: string) {
  await page.goto('/');
  await page.selectOption('#college', 'Grainger College of Engineering');
  await page.selectOption('#major', { index: 1 });
  await chooseYear(page);
  await page.locator('#research_interests').fill(interests);
  await page.getByRole('button', { name: /Generate Matches/i }).click();
  await page.waitForURL('**/results*');
  await firstList(page);
}

async function openOrderBasis(page: Page) {
  await page.getByRole('button', { name: en.results.built.title, exact: true }).click();
  return page.getByTestId('results-order-basis');
}

// A small model orders the list unless the student turned that off. No model
// answers in these runs, so an order it was asked for stays the rules' own.
test.describe('AI ordering of the results', () => {
  test('is on without being asked for, and the panel turns it off for good', async ({ page }) => {
    const asked: string[] = [];
    page.on('request', (request) => {
      if (/\/api\/matches(?:\/view)?\?/.test(request.url())) asked.push(new URL(request.url()).searchParams.get('llm') ?? '');
    });
    await goToResults(page, 'robotics');
    await expect.poll(() => asked).toContain('true');
    await expect(page).not.toHaveURL(AI_IN_ADDRESS);

    const basis = await openOrderBasis(page);
    await expect(basis).toContainText(ORDER['no-answer']);
    await basis.getByRole('button', { name: ORDER.turnOff }).click();
    await expect(basis).toContainText(ORDER.off);
    await expect(page).toHaveURL(/[?&]ai=0/);

    asked.length = 0;
    await page.goto('/results');
    await firstList(page);
    await expect(await openOrderBasis(page)).toContainText(ORDER.off);
    expect(asked).not.toContain('true');

    // A link from when the step was an option to ask for.
    await page.goto('/results?ai=1');
    await firstList(page);
    await expect(await openOrderBasis(page)).toContainText(ORDER['no-answer']);
    await expect(page).not.toHaveURL(AI_IN_ADDRESS);

    await page.getByRole('button', { name: ORDER.turnOff }).click();
    await expect(basis).toContainText(ORDER.off);
    await page.getByRole('button', { name: ORDER.turnOn }).click();
    await expect(basis).toContainText(ORDER['no-answer']);
    await expect(page).not.toHaveURL(AI_IN_ADDRESS);
  });

  test('asks nothing of the model for a student who gave no interests', async ({ page }) => {
    const asked: string[] = [];
    page.on('request', (request) => {
      if (/\/api\/matches(?:\/view)?\?/.test(request.url())) asked.push(new URL(request.url()).searchParams.get('llm') ?? '');
    });
    await goToResults(page, '');
    await expect(page.getByTestId('topic-picks')).toBeVisible();
    await expect(await openOrderBasis(page)).toContainText(ORDER.noInterests);
    expect(asked).not.toContain('true');
  });
});
