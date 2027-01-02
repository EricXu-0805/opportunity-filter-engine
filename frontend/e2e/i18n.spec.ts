import { test, expect, type Page } from '@playwright/test';
import { chooseYear } from './home-form';

async function expectMatchNav(page: Page, name: RegExp) {
  const link = page.getByRole('link', { name }).first();
  const menu = page.getByRole('button', { name: /Open menu|打开菜单/ });
  // A switch re-renders through a server refresh, so wait for the new locale's
  // link or the mobile menu instead of sampling visibility once.
  await expect(link.or(menu).filter({ visible: true }).first()).toBeVisible();
  if (!(await link.isVisible())) {
    // The same navigation is intentionally collapsed behind a menu on mobile.
    await menu.click();
  }
  await expect(link).toBeVisible();
}

test.describe('i18n: language switcher', () => {
  test('default English renders "Find Matches" and "Generate Matches"', async ({ page }) => {
    await page.goto('/');
    await expectMatchNav(page, /Find Matches|^Match$/);
    await expect(page.getByRole('button', { name: /Generate Matches/i })).toBeVisible();
  });

  test('switcher toggles page to Chinese', async ({ page }) => {
    await page.goto('/');
    const switcher = page.getByRole('button', { name: '切换到中文' });
    await switcher.click();
    await expectMatchNav(page, /匹配机会|^匹配$/);
    await expect(page.getByRole('button', { name: /生成匹配/ })).toBeVisible();
  });

  test('html lang attribute updates on switch', async ({ page }) => {
    await page.goto('/');
    expect(await page.locator('html').getAttribute('lang')).toBe('en');
    await page.getByRole('button', { name: '切换到中文' }).click();
    await expect(page.locator('html')).toHaveAttribute('lang', 'zh');
  });

  test('language preference persists across navigations via cookie', async ({ page }) => {
    await page.goto('/');
    await page.getByRole('button', { name: '切换到中文' }).click();
    await expectMatchNav(page, /匹配机会|^匹配$/);

    await page.goto('/about');
    await expectMatchNav(page, /匹配机会|^匹配$/);

    await page.goto('/dashboard');
    await expect(page.getByRole('heading', { name: '仪表盘' })).toBeVisible();
  });

  test('SSR respects cookie on first byte (no English flash)', async ({ page, context }) => {
    await context.addCookies([{
      name: 'ofe_lang',
      value: 'zh',
      url: page.url().startsWith('http') ? page.url() : 'http://127.0.0.1:3100',
    }]);
    const response = await page.goto('/');
    const html = await response!.text();
    expect(html).toContain('匹配机会');
    expect(html).toContain('生成匹配');
    // A page whose texts only the server looks up.
    expect(await (await page.goto('/about'))!.text()).toContain('连接学生');
  });

  test('first visit defaults to English even with a zh Accept-Language', async ({ browser }) => {
    // Intentional product behavior (see i18n/server.ts): no cookie → English;
    // Accept-Language is deliberately ignored — only an explicit switch flips it.
    const zhContext = await browser.newContext({ locale: 'zh-CN' });
    const page = await zhContext.newPage();
    const response = await page.goto('/');
    const html = await response!.text();
    expect(html).toContain('Generate Matches');
    expect(html).not.toContain('匹配机会');
    await zhContext.close();
  });

  test('switching back to English works', async ({ page }) => {
    await page.goto('/');
    await page.getByRole('button', { name: '切换到中文' }).click();
    await expect(page.getByRole('button', { name: /生成匹配/ })).toBeVisible();
    await page.getByRole('button', { name: /Switch to English/i }).click();
    await expect(page.getByRole('button', { name: /Generate Matches/i })).toBeVisible();
  });

  test('results page tabs and summary translate', async ({ page }) => {
    await page.goto('/');
    await page.getByRole('button', { name: '切换到中文' }).click();

    await page.selectOption('#college', 'Grainger College of Engineering');
    await page.selectOption('#major', { index: 1 });
    await chooseYear(page);
    await page.getByRole('button', { name: /生成匹配/ }).click();
    await page.waitForURL('**/results*');

    await expect(page.getByRole('heading', { name: '你的匹配' })).toBeVisible({ timeout: 15_000 });
    // The heading renders while matching is still in progress; tabs come with the results.
    await expect(page.locator('[id^="match-card-"]').first()).toBeVisible({ timeout: 30_000 });
    await expect(page.getByRole('tab', { name: /高优先级/ })).toBeVisible();
    await expect(page.getByRole('tab', { name: /匹配良好/ })).toBeVisible();

    // The address still names the tab and the visit in the other language.
    await page.getByRole('tab', { name: /全部/ }).click();
    await page.waitForURL(/tab=all&returnSession=/);
    await page.getByRole('button', { name: 'Switch to English' }).click();
    await expect(page.getByRole('heading', { name: 'Your Matches' })).toBeVisible();
    await expect(page).toHaveURL(/tab=all&returnSession=/);
  });
});

/** Keeps the file with the Chinese texts from the page, as a dropped line does. */
async function withoutChineseTexts(page: Page) {
  const texts = { refused: 0, served: false };
  await page.route('**/_next/static/chunks/*.js', async (route) => {
    const response = await route.fetch();
    const body = await response.text();
    if (texts.served || !body.includes('这个页面不存在。')) return route.fulfill({ response, body });
    texts.refused += 1;
    return route.abort();
  });
  return texts;
}

test.describe('the Chinese texts cannot be fetched', () => {
  test('a page opened in Chinese stays on screen and works', async ({ page, context, baseURL }) => {
    await context.addCookies([{ name: 'ofe_lang', value: 'zh', url: baseURL! }]);
    const texts = await withoutChineseTexts(page);
    await page.goto('/');
    // The loader asks for a file that failed once more, and the form is then
    // drawn with the texts that are here.
    await expect(page.getByRole('button', { name: /Generate Matches/i })).toBeVisible();
    expect(texts.refused).toBeGreaterThan(1);
    await page.getByRole('button', { name: 'Switch to English' }).click();
    await expect(page.locator('html')).toHaveAttribute('lang', 'en');
  });

  test('a switch keeps what was typed, and a later press gets Chinese', async ({ page }) => {
    await page.goto('/');
    await page.locator('#research_interests').fill('coral reefs');
    const texts = await withoutChineseTexts(page);
    await page.getByRole('button', { name: '切换到中文' }).click();
    await expect.poll(() => texts.refused).toBeGreaterThan(1);
    await expect(page.locator('html')).toHaveAttribute('lang', 'zh');
    await expect(page.locator('#research_interests')).toHaveValue('coral reefs');
    texts.served = true;
    await page.getByRole('button', { name: 'Switch to English' }).click();
    await expect(page.locator('html')).toHaveAttribute('lang', 'en');
    await page.getByRole('button', { name: '切换到中文' }).click();
    await expect(page.getByRole('button', { name: /生成匹配/ })).toBeVisible();
  });
});
