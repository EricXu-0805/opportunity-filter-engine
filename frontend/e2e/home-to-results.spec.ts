import { test, expect } from '@playwright/test';
import { en } from '../src/i18n/dictionaries';
import { chooseYear } from './home-form';

test.describe('Home → Results core flow', () => {
  test('loads home, shows opportunity count', async ({ page }) => {
    await page.goto('/');
    await expect(page.getByRole('heading', { name: /Find Your Perfect/i })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'Database coverage', exact: true })).toBeVisible();
    for (const label of ['Projects & postings', 'Professor profiles']) {
      const count = page.locator('dl > div').filter({ has: page.getByText(label, { exact: true }) });
      await expect(count.locator('dt')).toHaveText(label);
      await expect(count.locator('dd')).toHaveText(/^\d[\d,]*$/);
    }
  });

  test('disables Generate Matches until required fields filled', async ({ page }) => {
    await page.goto('/');
    const button = page.getByRole('button', { name: /Generate Matches/i });
    await expect(button).toBeDisabled();

    await page.selectOption('#college', 'Grainger College of Engineering');
    await page.selectOption('#major', { index: 1 });
    await chooseYear(page);

    await expect(button).toBeEnabled();
  });

  test('generates matches and lands on /results', async ({ page, isMobile }) => {
    test.slow();
    await page.goto('/', { waitUntil: 'networkidle' });
    await page.selectOption('#college', 'Grainger College of Engineering');
    await page.selectOption('#major', { index: 1 });
    await chooseYear(page);

    await page.getByRole('button', { name: /Generate Matches/i }).click();
    await page.waitForURL('**/results*', { timeout: 30_000 });
    await expect(page.getByRole('heading', { name: /Your Matches/i })).toBeVisible();
    await expect(page.locator('[id^="match-card-"]').first()).toBeVisible({ timeout: 60_000 });
    // The title, tabs, search and filters leave room for the first results,
    // and so do the topics this student is offered for having given none.
    const rows = page.locator('[id^="match-card-"]');
    await expect(rows.first()).toBeInViewport({ ratio: 1 });
    if (!isMobile && await rows.count() > 1) await expect(rows.nth(1)).toBeInViewport({ ratio: 1 });
    await page.getByRole('button', { name: en.results.built.title, exact: true }).click();
    await expect(page.getByTestId('results-order-basis')).toContainText(en.results.built.order.meaning);
  });
});
