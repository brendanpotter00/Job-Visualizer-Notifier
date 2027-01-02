// A starting point for a quick check of your own, against the running app:
//
//   cp dev/local/example.spec.ts dev/local/mine.spec.ts     (git ignores mine*.spec.ts)
//   ./local smoke dev/local/mine.spec.ts
//
// A feature that deserves a lasting check gets one in e2e/ instead.
import { expect, heading, signIn, test } from './browser';

test('a filter is still there after a reload', async ({ page }) => {
  await signIn(page, 'Normal user');
  await page.goto('/jobs?category=software_engineering');
  await expect(heading(page, 'Recent Job Postings')).toBeVisible();

  await page.reload();
  await expect(page).toHaveURL(/category=software_engineering/);
  await page.screenshot({ path: `${process.env.LOCAL_RUN_DIR}/mine.png` });
});
