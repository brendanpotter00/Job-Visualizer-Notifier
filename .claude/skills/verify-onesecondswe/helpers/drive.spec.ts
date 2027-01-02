// A worked example to copy: tools act, and the page and the database say whether it
// worked.
import { mkdirSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import { expect, signIn, test, type Page } from '../../../../e2e/pages/ui/visitor';

const EVIDENCE = path.resolve(__dirname, '../artifacts');

function save(name: string, text: string): void {
  mkdirSync(EVIDENCE, { recursive: true });
  writeFileSync(path.join(EVIDENCE, name), text);
}

/** Use a tool the way an agent does. Returns its `structuredContent`. */
async function call<T>(page: Page, name: string, args: Record<string, unknown> = {}): Promise<T> {
  await page.waitForFunction(() => typeof window.__webmcp__?.call === 'function');
  return page.evaluate(([tool, input]) => window.__webmcp__!.call(tool, input), [name, args] as const) as T;
}

test('filtering the feed by company', async ({ page }) => {
  await page.goto('/jobs');
  await expect(page.getByRole('heading', { level: 3 }).first()).toBeVisible();

  const { jobs, meta } = await call<{
    jobs: { company: string }[];
    meta: { serverReturned: number };
  }>(page, 'search_jobs', { company: ['apple'], timeWindow: 'all', limit: 50 });
  expect(meta.serverReturned).toBeGreaterThan(0);
  expect(new Set(jobs.map((job) => job.company))).toEqual(new Set(['apple']));

  // Not the number of cards: the list only holds the ones near the screen.
  await call(page, 'apply_feed_filters', { include: ['apple'] });
  await expect(page.getByText('Apple', { exact: true }).first()).toBeVisible();

  save('feed.json', JSON.stringify(meta, null, 2));
  save('feed.aria.txt', await page.locator('main').first().ariaSnapshot());
  await page.screenshot({ path: path.join(EVIDENCE, 'feed.png') });
});

test('choosing companies, signed in', async ({ page }) => {
  await signIn(page, 'user');
  const chosen = await call<{ companyIds: string[] }>(page, 'set_enabled_companies', {
    companyIds: ['apple', 'spacex'],
    autoEnroll: true,
  });
  expect(chosen.companyIds.sort()).toEqual(['apple', 'spacex']);
  await page.goto('/saved-filters');
  await expect(page.getByRole('heading', { name: 'Saved companies 2 selected' }).first()).toBeVisible();
});
