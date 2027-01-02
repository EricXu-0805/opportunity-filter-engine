import { expect, type Page } from '@playwright/test';

const year = (page: Page, value: string) => page.locator(`input[name="grade"][value="${value}"]`);

/** Presses a year pill. The radio itself is visually hidden; its label is
 *  what a student presses. */
export async function chooseYear(page: Page, value = 'Freshman'): Promise<void> {
  // While the page streams in, a hidden copy of the form stands beside it.
  await expect(year(page, value)).toHaveCount(1);
  await page.locator('label').filter({ has: year(page, value) }).click();
  await expect(year(page, value)).toBeChecked();
}

export async function expectYear(page: Page, value: string): Promise<void> {
  if (value) await expect(year(page, value)).toBeChecked();
  else await expect(page.locator('input[name="grade"]:checked')).toHaveCount(0);
}

type OptionalRowId = 'majors' | 'focus' | 'name' | 'skills' | 'courses' | 'resume' | 'experience' | 'links' | 'master';

/** Opens closed rows of the home page's Optional card. Their fields are in the
 *  page either way; only an open row can be typed in. */
export async function openOptional(page: Page, ...ids: OptionalRowId[]): Promise<void> {
  for (const id of ids) {
    const row = page.getByTestId(`optional-${id}`);
    if (!await row.evaluate((node) => (node as HTMLDetailsElement).open)) {
      await row.locator('summary').first().click();
    }
    await expect(row).toHaveAttribute('open', '');
  }
}
