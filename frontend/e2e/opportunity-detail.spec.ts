import { ACTIONABLE_LISTING_ID as KNOWN_ID } from './actionable-listing.cjs';
import { test, expect, type APIRequestContext, type Page } from '@playwright/test';
import { PUBLIC_RELEASE_CACHE_VERSION } from '../src/lib/release-scope';
import { chooseYear } from './home-form';


// Corpus ids a URL path has to escape. On 2026-10-02, 217 of 140,840 ids had
// a space, 81 of them an '&' too ('faculty-carle medicine-…' 90, 'faculty-art
// & design-…' 81, 'faculty-social work-…' 46). The page component gets that
// segment percent-encoded; the page encoded it again, the API was asked for
// '%2520', and the body said "Opportunity not found" under the record's own
// tab title. Scraped rows, not seeds: a professor who leaves stays as an
// inactive row that still resolves by id, but a re-keyed id would vanish.
// Pinned by test_e2e_escaped_detail_fixtures_present (backend DQ) so a data PR
// that drops one fails there; recordTitle() reports it here as a missing
// fixture rather than as this bug. Update both if these change.
const ESCAPED_IDS = ['faculty-social work-e62c849b', 'faculty-art & design-ba84594d'];

// A professor with an address on file, so the card has links above Share.
const FACULTY_ID = 'faculty-cs-dce9b068';

async function recordTitle(request: APIRequestContext, id: string): Promise<string> {
  const response = await request.get(
    `/api/opportunities/${encodeURIComponent(id)}?_release_scope=${encodeURIComponent(PUBLIC_RELEASE_CACHE_VERSION)}`,
  );
  expect(response.status(), `E2E fixture ${id} no longer resolves; pick another corpus id with a space or '&'`)
    .toBe(200);
  const { title } = await response.json() as { title?: unknown };
  expect(typeof title === 'string' && title.trim().length > 0, `${id} has no title to assert`).toBe(true);
  return title as string;
}

async function goToResults(page: Page) {
  await page.goto('/');
  await page.selectOption('#college', 'Grainger College of Engineering');
  await page.selectOption('#major', { index: 1 });
  await chooseYear(page);
  await page.getByRole('button', { name: /Generate Matches/i }).click();
  await page.waitForURL('**/results*');
  await expect(page.locator('[id^="match-card-"]').first()).toBeVisible({ timeout: 30_000 });
}

function escapeRegExp(s: string): string {
  return s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

test.describe('Opportunity detail page', () => {
  test('the original Siebel directory opens as a reference with its school source', async ({ page }) => {
    const response = await page.goto('/opportunities/uiuc-siebel-ugresearch');
    expect(response?.status()).toBe(200);
    await expect(page.getByRole('heading', { name: 'Siebel School — Undergraduate Research Opportunities' })).toBeVisible();
    await expect(page.locator('a[href="https://siebelschool.illinois.edu/research/undergraduate-research"]:visible').first()).toBeVisible();
    await expect(page.getByRole('button', { name: 'Draft email', exact: true })).toHaveCount(0);
    await expect(page.getByRole('link', { name: 'Apply now', exact: true })).toHaveCount(0);
  });

  test('renders full page SSR with title and meta', async ({ page }) => {
    const response = await page.goto(`/opportunities/${KNOWN_ID}`);
    expect(response?.status()).toBe(200);

    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();

    const title = await page.title();
    expect(title).toContain('JoinALab');

    const ogTitle = await page.locator('meta[property="og:title"]').getAttribute('content');
    expect(ogTitle).toBeTruthy();
    expect(ogTitle!.length).toBeGreaterThan(0);
  });

  test('publishes no opportunity JSON-LD until source-backed schema prerequisites exist', async ({ page }) => {
    // The real sink, in a real browser: whatever the builder returns, THIS is
    // what a crawler receives. The page used to ship a JobPosting asserting an
    // employment classification, a USD/HOUR salary and a US address that no
    // record supported, so structured data is off entirely until an explicit
    // employment classification, a structured numeric amount/currency/unit and
    // a source-backed organization/address/country exist.
    const response = await page.goto(`/opportunities/${KNOWN_ID}`);

    // The page must genuinely render. A 404 or an empty shell would satisfy
    // the count assertion below for entirely the wrong reason.
    expect(response?.status()).toBe(200);
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();

    // Not "the @type is no longer JobPosting" — that would still pass if the
    // page emitted some other invented schema type. No opportunity JSON-LD
    // block of any kind, so the payload is never parsed at all.
    await expect(page.locator('script[type="application/ld+json"]')).toHaveCount(0);
  });

  test('shows apply/share/star action buttons', async ({ page }) => {
    await page.goto(`/opportunities/${KNOWN_ID}`);

    const applyButton = page.getByRole('link', { name: /Apply now/i });
    if (await applyButton.count() > 0) {
      await expect(applyButton).toBeVisible();
      await expect(applyButton).toHaveAttribute('target', '_blank');
      await expect(applyButton).toHaveAttribute('rel', /noopener/);
    }

    await expect(page.getByRole('button', { name: /Share/i })).toBeVisible();
    await expect(page.getByRole('button', { name: /favorite|favorites/i })).toBeVisible();
  });

  for (const [name, width, height] of [['desktop', 1366, 900], ['short laptop', 1280, 640], ['phone', 390, 844]] as const) {
    test(`the main button and the star stay in reach all the way down (${name})`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.goto(`/opportunities/${KNOWN_ID}`);
      const main = page.getByRole('link', { name: 'Open listing page', exact: true });
      await expect(main).toHaveCount(1);
      await expect(page.getByRole('button', { name: /favorites/i })).toHaveCount(1);
      const missed = await main.evaluate(async (button) => {
        const out: number[] = [];
        const end = document.documentElement.scrollHeight;
        for (let y = 0; ; y += 150) {
          window.scrollTo({ top: y, behavior: 'instant' });
          await new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          const r = button.getBoundingClientRect();
          const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
          if (r.top < 0 || r.bottom > innerHeight || !button.contains(hit)) out.push(scrollY);
          if (y >= end) return out;
        }
      });
      expect(missed).toEqual([]);
      const wide = await page.evaluate(() => document.documentElement.scrollWidth);
      expect(wide).toBeLessThanOrEqual(width);
    });
  }

  test('a visitor without an account is asked to sign in to keep a record, never told an account is not ready', async ({ page }) => {
    await page.goto(`/opportunities/${KNOWN_ID}`);
    const prompt = page.getByRole('button', { name: 'Sign in to keep a record', exact: true });
    await expect(prompt).toBeVisible();
    await expect(page.getByText(/account is not ready/i)).toHaveCount(0);
    await prompt.click();
    await expect(page.getByRole('dialog')).toBeVisible();
  });

  for (const [name, width, height] of [['phone', 390, 844], ['short laptop', 1280, 640]] as const) {
    test(`"View records" in the tracker lands on the records (${name})`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await page.goto(`/opportunities/${KNOWN_ID}`);
      const applied = page.getByRole('button', { name: 'Applied', exact: true });
      await applied.click();
      await expect(applied).toHaveAttribute('aria-pressed', 'true');
      await page.goto('/tracker');
      await page.getByRole('link', { name: 'View records', exact: true }).first().click();
      await page.waitForURL(`**/opportunities/${KNOWN_ID}#tracker-records`);
      const toggle = page.locator('#tracker-records').getByRole('button', { name: /^Records, notes & reminders/ });
      await expect(toggle).toHaveAttribute('aria-expanded', 'true');
      // Nothing above it may push it away later, so it has to hold for a while.
      const inView = () => toggle.evaluate((button) => {
        const r = button.getBoundingClientRect();
        return r.top >= 0 && r.bottom <= innerHeight && button.contains(document.elementFromPoint(r.left + 30, r.top + r.height / 2));
      });
      await expect.poll(inView).toBe(true);
      await page.waitForTimeout(1500);
      expect(await inView()).toBe(true);
      // It lets go as soon as the student scrolls.
      await page.mouse.move(width / 3, height / 2);
      await page.mouse.wheel(0, -5000);
      await expect.poll(() => page.evaluate(() => scrollY)).toBe(0);
      await page.waitForTimeout(500);
      expect(await page.evaluate(() => scrollY)).toBe(0);
    });
  }

  for (const id of [KNOWN_ID, FACULTY_ID]) {
    for (const [width, height] of [[1366, 900], [1280, 640]] as const) {
      test(`tabbing into the next step card from the end of the page never hides the focus (${id}, ${width}x${height})`, async ({ page }) => {
        await page.setViewportSize({ width, height });
        await page.goto(`/opportunities/${id}`);
        const card = page.getByTestId('next-step');
        await expect(card.getByRole('button', { name: 'Applied', exact: true })).toBeEnabled();
        const similar = page.locator('section[aria-labelledby="similar-heading"]').getByRole('link').last();
        await similar.scrollIntoViewIfNeeded();
        await page.evaluate(() => window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'instant' }));
        await similar.focus();
        const hidden: string[] = [];
        for (let i = 0; i < 20; i += 1) {
          await page.keyboard.press('Tab');
          await page.evaluate(() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done))));
          const seen = await card.evaluate((node) => {
            const at = document.activeElement!;
            if (!node.contains(at)) return null;
            const r = at.getBoundingClientRect();
            const shows = [r.top + 3, r.bottom - 3].every((y) => at.contains(document.elementFromPoint(r.left + r.width / 2, y)));
            return { name: at.textContent, shows };
          });
          if (!seen) break;
          if (!seen.shows) hidden.push(seen.name ?? '');
        }
        expect(hidden).toEqual([]);
      });
    }
  }

  test('what was not found is one line, and opens into the list', async ({ page }) => {
    await page.goto(`/opportunities/${KNOWN_ID}`);
    const toggle = page.getByRole('button', { name: /^Show the \d+$/ });
    await expect(toggle).toHaveAttribute('aria-expanded', 'false');
    await expect(page.getByTestId('facts-missing-list')).toBeHidden();
    await toggle.press('Enter');
    await expect(page.getByTestId('facts-missing-list')).toBeVisible();
    await expect(page.getByRole('button', { name: /^Hide the \d+$/ })).toHaveAttribute('aria-expanded', 'true');
  });

  test('star toggle works', async ({ page }) => {
    await page.goto(`/opportunities/${KNOWN_ID}`);
    const star = page.getByRole('button', { name: /Add to favorites/i });
    await star.click();
    await expect(page.getByRole('button', { name: /Remove from favorites/i })).toBeVisible();
  });

  test('a status can be set, changed, and only removed on purpose', async ({ page }) => {
    await page.goto(`/opportunities/${KNOWN_ID}`);
    const applied = page.getByRole('button', { name: 'Applied' });
    // detail.interactions.replied reads "Got reply", not "Replied".
    const replied = page.getByRole('button', { name: 'Got reply' });

    await applied.click();
    await expect(applied).toHaveAttribute('aria-pressed', 'true');

    // Re-clicking the highlighted pill used to delete the whole tracker row —
    // status, notes, reminder and the confirmed-contact timestamp — because it
    // reads as an on-toggle. It is a no-op now; removal is its own confirmed
    // control, as it already was on the results and tracker surfaces.
    await applied.click();
    await expect(applied).toHaveAttribute('aria-pressed', 'true');

    await replied.click();
    await expect(replied).toHaveAttribute('aria-pressed', 'true');
    await expect(applied).toHaveAttribute('aria-pressed', 'false');

    await page.getByRole('button', { name: /Remove from Tracker/i }).click();
    // Scoped to the confirm dialog: "Remove" is a label elsewhere too.
    const confirm = page.getByRole('dialog', { name: /Remove from Tracker/i });
    await confirm.getByRole('button', { name: /^Remove$/ }).click();
    await expect(replied).toHaveAttribute('aria-pressed', 'false');
  });

  test('shows not-found UI (and noindex) for an unknown id — the route\'s loading.tsx streams a shell, so the top-level nav status is not a reliable signal here', async ({ page }) => {
    // Per Next.js's own loading.js docs: once a route has a loading
    // boundary, the initial shell streams with its headers (status 200)
    // already committed before the async Server Component resolves —
    // notFound() deep inside it can still swap in the not-found UI and an
    // injected robots=noindex meta, but cannot retroactively change the
    // status code already sent. Accept either status; the honest,
    // framework-accurate contract is the rendered UI + noindex.
    const response = await page.goto('/opportunities/this-does-not-exist-abc123');
    expect([200, 404]).toContain(response?.status());
    await expect(page.getByRole('heading', { name: /Opportunity not found/i })).toBeVisible();
    await expect(page.getByRole('link', { name: /Browse matches/i })).toBeVisible();
    // The page can carry more than one robots meta tag (e.g. a root-layout
    // default alongside the not-found-injected one) — assert at least one
    // is the noindex Next injects, not that it's the only tag present.
    const noindexCount = await page.locator('meta[name="robots"][content*="noindex" i]').count();
    expect(noindexCount).toBeGreaterThan(0);
  });

  test('Back to matches link navigates toward results', async ({ page }) => {
    await page.goto(`/opportunities/${KNOWN_ID}`);
    const backLink = page.getByRole('link', { name: /Back to matches/i });
    await expect(backLink).toHaveAttribute('href', '/results');
  });
});

test.describe('Detail pages whose id has to be escaped in the URL', () => {
  for (const id of ESCAPED_IDS) {
    test(`${id} opens its record, not "Opportunity not found"`, async ({ page, request }) => {
      const title = await recordTitle(request, id);

      const response = await page.goto(`/opportunities/${encodeURIComponent(id)}`);
      expect(response?.status()).toBe(200);

      await expect(page.getByRole('heading', { level: 1 })).toHaveText(title);
      await expect(page).toHaveTitle(new RegExp(escapeRegExp(title)));
      await expect(page.getByRole('link', { name: /Back to matches/i })).toBeVisible();
      await expect(page.getByRole('heading', { name: /Opportunity not found/i })).toHaveCount(0);
    });
  }

  test('their share cards are the records, not the not-found card', async ({ request }) => {
    // Every image here answers 200, so status alone cannot tell a record card
    // from the fallback. The fallback is the same bytes for any unknown id,
    // which is what makes "differs from it" a real check.
    const fallback = await (await request.get('/api/og/opportunity/u1-missing-fixture-a')).body();
    const fallbackAgain = await (await request.get('/api/og/opportunity/u1-missing-fixture-b')).body();
    expect(fallbackAgain.equals(fallback)).toBe(true);

    for (const id of ESCAPED_IDS) {
      await recordTitle(request, id);
      const card = await request.get(`/api/og/opportunity/${encodeURIComponent(id)}`);
      expect(card.status()).toBe(200);
      expect(card.headers()['content-type']).toContain('image/png');
      expect((await card.body()).equals(fallback), `${id} rendered the not-found card`).toBe(false);
    }
  });
});

test.describe('Detail page linked from MatchCard', () => {
  test('clicking match title goes to detail page', async ({ page }) => {
    await goToResults(page);

    const firstCard = page.locator('[id^="match-card-"]').first();
    const titleLink = firstCard.locator('h3 a').first();
    const href = await titleLink.getAttribute('href');
    expect(href).toMatch(/^\/opportunities\//);

    await titleLink.click();
    await expect(page).toHaveURL(/\/opportunities\//);
    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
  });
});

test.describe('Target-A journey: Match -> Detail -> Shortlist -> reopen -> reload', () => {
  test('the same opportunity id is preserved through Match, star, favorites reopen, and reload', async ({ page }) => {
    // 1. Deterministic Match result A — the real product flow: submit the
    // default profile and take the first ranked card exactly as rendered,
    // capturing its own href/title rather than assuming any fixed id.
    await goToResults(page);
    const firstCard = page.locator('[id^="match-card-"]').first();
    const titleLink = firstCard.locator('h3 a').first();
    // The card renders before the guest's return session is saved. Capture
    // the complete result link so the click and assertion use the same visit.
    await expect(titleLink).toHaveAttribute('href', /[?&]returnSession=[^&#]+/);
    const hrefA = await titleLink.getAttribute('href');
    expect(hrefA).toMatch(/^\/opportunities\//);
    const titleA = await titleLink.innerText();
    const urlPatternA = new RegExp(`${escapeRegExp(hrefA!)}$`);
    const canonicalPathA = new URL(hrefA!, page.url()).pathname;
    const canonicalUrlPatternA = new RegExp(`${escapeRegExp(canonicalPathA)}$`);

    // 2. Open Detail A.
    await titleLink.click();
    await expect(page).toHaveURL(urlPatternA);
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(titleA);

    // 3. Shortlist A.
    const star = page.getByRole('button', { name: /Add to favorites/i });
    await star.click();
    const savedStar = page.getByRole('button', { name: /Remove from favorites/i });
    await expect(savedStar).toBeVisible();
    // The label changes optimistically. Wait for the real persistence attempt
    // before a full navigation can abort it and reload an empty shortlist.
    await expect(savedStar).toBeEnabled();
    await expect(savedStar).toHaveAttribute('aria-busy', 'false');

    // 4. Favorites must keep A's exact identity without carrying the results
    // session's private return query. Match -> Detail above still checks the
    // original query in full; shortlist navigation uses the canonical path.
    await page.goto('/favorites');
    const cardLink = page.getByRole('link', { name: titleA });
    await expect(cardLink).toBeVisible({ timeout: 15_000 });
    await expect(cardLink).toHaveAttribute('href', canonicalPathA);
    await expect(cardLink).not.toHaveAttribute('href', /[?#]/);
    await cardLink.click();
    await expect(page).toHaveURL(canonicalUrlPatternA);
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(titleA);
    await expect(page.getByRole('button', { name: /Remove from favorites/i })).toBeVisible();

    // 5. Reload and still see A — on the detail page itself...
    await page.reload();
    await expect(page).toHaveURL(canonicalUrlPatternA);
    await expect(page.getByRole('heading', { level: 1 })).toHaveText(titleA);
    await expect(page.getByRole('button', { name: /Remove from favorites/i })).toBeVisible();

    // ...and on the shortlist it was reopened from.
    await page.goto('/favorites');
    await page.reload();
    const reloadedLink = page.getByRole('link', { name: titleA });
    await expect(reloadedLink).toBeVisible({ timeout: 15_000 });
    await expect(reloadedLink).toHaveAttribute('href', canonicalPathA);
    await expect(reloadedLink).not.toHaveAttribute('href', /[?#]/);
  });
});
