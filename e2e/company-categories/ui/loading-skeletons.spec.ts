// CC-U6 / CC-U7 — /jobs while its requests are still in flight.
//
// The filters show skeletons until auth, the reader's saved filters and the
// facets have settled, and the list shows job-card skeletons until page one
// lands. Every request is HELD (not throttled), so each stage is on screen for
// as long as the test needs, and released one at a time.
//
// The oracle for "nothing jumps" is the list's top edge: it must not move when
// the real filters replace their skeleton, nor when the first real card
// replaces the first skeleton card.
import { expect, test } from '@playwright/test';
import type { BrowserContext, Locator, Page } from '@playwright/test';
import { CORPUS } from './corpus';
import { RECENT_JOBS, companyTypeField, expectJobs, jobList, openContext, reseed, shot } from './helpers';

const FILTERS_LOADING = 'Loading filters';
const JOBS_LOADING = 'Loading jobs';

test.beforeEach(() => {
  reseed();
});

/** Hold every request `match` accepts until the returned function is called. */
async function hold(context: BrowserContext, match: (url: URL) => boolean): Promise<() => void> {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => (release = resolve));
  await context.route(match, async (route) => {
    await gate;
    // The page may have closed while the request was held.
    await route.continue().catch(() => {});
  });
  return release;
}

async function topOf(locator: Locator): Promise<number> {
  const box = await locator.boundingBox();
  expect(box, 'the element is laid out').not.toBeNull();
  return box!.y;
}

async function heldPage(context: BrowserContext) {
  const releaseSaved = await hold(context, (u) => u.pathname.startsWith('/api/users/saved-filters'));
  const releaseFacets = await hold(context, (u) => u.pathname === '/api/jobs/facets');
  const releaseSearch = await hold(context, (u) => u.pathname === '/api/jobs/search');
  const page = await context.newPage();
  await page.goto(RECENT_JOBS);
  await expect(page.getByRole('heading', { level: 1, name: 'Recent Job Postings' })).toBeVisible();
  return { page, releaseSaved, releaseFacets, releaseSearch };
}

function firstSkeletonCard(page: Page): Locator {
  return page.getByTestId('job-card-skeleton').first();
}

for (const variant of [
  { id: 'CC-U6', what: 'desktop', phone: false },
  { id: 'CC-U7', what: 'phone (375px)', phone: true },
]) {
  test.describe(`${variant.id} loading skeletons`, () => {
    test(`${variant.id} ${variant.what}: skeletons hold every place until its data lands, and nothing moves`, async ({
      browser,
    }) => {
      const context = await openContext(browser, { phone: variant.phone });
      const { page, releaseSaved, releaseFacets, releaseSearch } = await heldPage(context);

      // Stage 1: everything held. Filter skeleton, no controls, card skeletons.
      await expect(page.getByRole('status', { name: FILTERS_LOADING })).toBeVisible();
      await expect(companyTypeField(page)).toHaveCount(0);
      await expect(page.getByRole('combobox', { name: 'Keywords' })).toHaveCount(0);
      await expect(page.getByRole('status', { name: JOBS_LOADING })).toBeVisible();
      await expect(page.getByTestId('job-card-skeleton')).toHaveCount(3);
      const listTop = await topOf(firstSkeletonCard(page));
      await shot(page, variant.id, '01-all-held');

      // Stage 2: the saved filters land; the facets are still out, so the
      // filters stay skeletons (the user chose to wait for the facets too).
      releaseSaved();
      await page.waitForTimeout(300);
      await expect(page.getByRole('status', { name: FILTERS_LOADING })).toBeVisible();
      await expect(companyTypeField(page)).toHaveCount(0);

      // Stage 3: the facets land. Real controls, same list position.
      releaseFacets();
      await expect(companyTypeField(page)).toHaveText('All');
      await expect(page.getByRole('combobox', { name: 'Keywords' })).toBeVisible();
      await expect(page.getByRole('status', { name: FILTERS_LOADING })).toHaveCount(0);
      await expect(page.getByRole('status', { name: JOBS_LOADING })).toBeVisible();
      expect(
        Math.abs((await topOf(firstSkeletonCard(page))) - listTop),
        'the list does not move when the real filters replace their skeleton',
      ).toBeLessThanOrEqual(1);
      await shot(page, variant.id, '02-filters-in-jobs-held');

      // Stage 4: page one lands. The first card sits where its skeleton was.
      releaseSearch();
      await expectJobs(page, CORPUS.expected.all, `${variant.id} after page one`);
      await expect(page.getByTestId('job-card-skeleton')).toHaveCount(0);
      const firstCard = jobList(page).locator('.MuiCard-root').first();
      expect(
        Math.abs((await topOf(firstCard)) - listTop),
        'the first card takes the first skeleton card’s place',
      ).toBeLessThanOrEqual(1);
      await shot(page, variant.id, '03-loaded');

      await context.close();
    });
  });
}

test.describe('CC-U8 reduced motion', () => {
  test('CC-U8 with prefers-reduced-motion the skeletons do not pulse', async ({ browser }) => {
    const context = await openContext(browser);
    const { page } = await heldPage(context);
    await page.emulateMedia({ reducedMotion: 'reduce' });
    await page.reload();

    const bones = page.locator('.MuiSkeleton-root');
    await expect(page.getByRole('status', { name: FILTERS_LOADING })).toBeVisible();
    expect(await bones.count()).toBeGreaterThan(0);
    await expect(page.locator('.MuiSkeleton-pulse')).toHaveCount(0);
    for (const animation of await bones.evaluateAll((els) =>
      els.map((el) => getComputedStyle(el).animationName),
    )) {
      expect(animation).toBe('none');
    }

    // And the default, for contrast: they do pulse.
    await page.emulateMedia({ reducedMotion: 'no-preference' });
    await expect(page.locator('.MuiSkeleton-pulse').first()).toBeVisible();

    await context.close();
  });
});
