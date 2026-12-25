import { test, expect, type Page } from '@playwright/test';

async function openMobileNavIfVisible(page: Page) {
  const toggle = page.getByTestId('mobile-nav-toggle');
  if (await toggle.isVisible()) {
    await toggle.click();
  }
}

test.describe('/resources page', () => {
  test('renders the main heading and both sections', async ({ page }) => {
    await page.goto('/resources');
    await expect(
      page.getByRole('heading', { level: 1 }),
    ).toBeVisible();
    await expect(page.locator('section[aria-labelledby="contact-tips-heading"]')).toBeVisible();
    await expect(page.locator('section[aria-labelledby="databases-heading"]')).toBeVisible();
  });

  test('shows 3 lab-type contact-tips cards (wet, dry, humanities)', async ({ page }) => {
    await page.goto('/resources');
    const section = page.locator('section[aria-labelledby="contact-tips-heading"]');
    const cards = section.locator('article[aria-labelledby^="tips-"]');
    await expect(cards).toHaveCount(3);
    await expect(section.locator('article[aria-labelledby="tips-wet-heading"]')).toBeVisible();
    await expect(section.locator('article[aria-labelledby="tips-dry-heading"]')).toBeVisible();
    await expect(section.locator('article[aria-labelledby="tips-humanities-heading"]')).toBeVisible();
  });

  test('shows at least 4 database link cards with external link semantics', async ({ page }) => {
    await page.goto('/resources');
    const section = page.locator('section[aria-labelledby="databases-heading"]');
    const externals = section.locator('a[target="_blank"]');
    await expect(externals.first()).toBeVisible();
    const count = await externals.count();
    expect(count).toBeGreaterThanOrEqual(4);
    for (let i = 0; i < count; i++) {
      const rel = await externals.nth(i).getAttribute('rel');
      expect(rel ?? '').toMatch(/noopener/);
      expect(rel ?? '').toMatch(/noreferrer/);
    }
  });

  test('navigates from /resources back to home via the header', async ({ page }) => {
    await page.goto('/resources');
    await openMobileNavIfVisible(page);
    await page.getByRole('link', { name: /Find Matches|^Match$/ }).first().click();
    await page.waitForURL('**/');
    await expect(page.getByRole('heading', { name: /Find Your Perfect/i })).toBeVisible();
  });
});

test.describe('hidden MTP release routes', () => {
  for (const path of ['/fellowships', '/roadmap', '/compare?ids=one,two']) {
    test(`${path} fails closed with 404`, async ({ page }) => {
      const response = await page.goto(path);
      expect(response?.status()).toBe(404);
    });
  }

  test('home and header do not advertise hidden product areas', async ({ page }) => {
    await page.goto('/');
    await expect(page.getByRole('link', { name: /^Fellowships$|^Funding$/ })).toHaveCount(0);
    await expect(page.getByRole('link', { name: /^Roadmap$/ })).toHaveCount(0);
    await expect(page.getByTestId('featured-fellowships')).toHaveCount(0);
    await expect(page.getByText(/^Fellowship$/)).toHaveCount(0);
  });
});

test.describe('still-dormant release routes', () => {
  // payments stays closed: the price and order pages are built and unreachable,
  // and no receiving account is confirmed for the QR channel.
  for (const path of [
    '/api/orders/not-an-order/mark-paid-claimed',
    '/api/orders/mine',
    '/api/admin/orders',
  ]) {
    test(`${path} still fails closed`, async ({ request }) => {
      const response = await request.fetch(path, { method: 'GET', failOnStatusCode: false });
      expect(response.status()).toBe(404);
    });
  }

  for (const path of ['/pricing', '/order', '/order?package=full_package']) {
    test(`${path} fails closed with 404`, async ({ page }) => {
      const response = await page.goto(path);
      expect(response?.status()).toBe(404);
    });
  }

  // A layout's notFound() answers 404 and still sends the page with it, in the
  // 404 body and in an RSC answer; a page's own notFound() still names the
  // page's script file, which for the order page holds the price list. A
  // closed page has to answer as an address that never existed does: no copy,
  // no title, and no script that such an address does not also name.
  const scriptsNamed = (body: string) => new Set(body.match(/_next\/static\/chunks\/[\w.~-]+\.js/g) ?? []);

  for (const segment of ['pricing', 'order']) {
    test(`/${segment} sends nothing of itself while closed`, async ({ request }) => {
      const missing = scriptsNamed(await (await request.get('/no-such-page-x81', { failOnStatusCode: false })).text());
      expect(missing.size).toBeGreaterThan(0);

      const held = encodeURIComponent(JSON.stringify(
        ['', { children: [segment, { children: ['__PAGE__', {}, null, 'refetch'] }] }],
      ));
      const asked: Record<string, string>[] = [
        {},
        { RSC: '1' },
        { RSC: '1', 'Next-Router-State-Tree': held },
        { RSC: '1', 'Next-Router-Prefetch': '1' },
        { RSC: '1', 'Next-Router-Prefetch': '1', 'Next-Router-State-Tree': held },
        { RSC: '1', 'Next-Router-Prefetch': '1', 'Next-Router-Segment-Prefetch': `/${segment}/__PAGE__` },
        { Purpose: 'prefetch' },
      ];
      for (const headers of asked) {
        const response = await request.get(`/${segment}`, { headers, failOnStatusCode: false });
        const kind = JSON.stringify(headers);
        expect(response.status(), kind).toBe(404);
        const body = await response.text();
        expect(body, kind).not.toMatch(/9\.90|49\.00|per lab|business days|Before you buy|Choose a package/);
        expect(body, kind).not.toMatch(/(Pricing|Order) · JoinALab/);
        expect(body, kind).not.toMatch(/order\?package=|amountCents/);
        expect([...scriptsNamed(body)].filter((script) => !missing.has(script)), kind).toEqual([]);
      }
    });
  }

  test('nothing on the home page or the account page leads to pricing', async ({ page }) => {
    await page.goto('/');
    await expect(page.locator('a[href^="/pricing"], a[href^="/order"]')).toHaveCount(0);
    // The account page loads first: look once the Plan card, where the link
    // would be, is on screen.
    await page.goto('/account');
    await expect(page.getByRole('heading', { name: 'Plan', exact: true })).toBeVisible();
    await expect(page.locator('a[href^="/pricing"], a[href^="/order"]')).toHaveCount(0);
  });
});

test.describe('cross-route navigation from header', () => {
  test('Resources remains reachable from the accepted header', async ({ page }) => {
    await page.goto('/');
    await openMobileNavIfVisible(page);
    await page.getByRole('link', { name: /^Resources$|^Tips$/ }).click();
    await page.waitForURL('**/resources');
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
  });
});
