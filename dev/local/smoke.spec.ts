// `./local smoke`: does the local stack work at all? One visit as each kind of
// user, through the same page a person would use. What the features do in detail is
// for the sections in e2e/.
import { expect, test as base, type Page } from '@playwright/test';

const PAGES_MAY_LOAD_FROM = [
  '127.0.0.1',
  // The font the app uses.
  'api.fontshare.com',
  'cdn.fontshare.com',
  // Google's sign-in script. The library fetches it even with no client id, and then
  // has nothing to sign in to.
  'accounts.google.com',
];

// Every test also checks where its page sent requests: a local page view must not
// reach analytics, or the live site.
const test = base.extend<{ page: Page }>({
  page: async ({ page }, use) => {
    const elsewhere = new Set<string>();
    page.on('request', (request) => {
      const url = new URL(request.url());
      if (/^https?:$/.test(url.protocol) && !PAGES_MAY_LOAD_FROM.includes(url.hostname)) {
        elsewhere.add(url.origin);
      }
    });
    await use(page);
    expect([...elsewhere], 'requests that left this machine').toEqual([]);
  },
});

const heading = (page: Page, name: string) => page.getByRole('heading', { name, level: 1 });

async function signIn(page: Page, button: string): Promise<void> {
  await page.goto('/__local');
  await page.getByRole('button', { name: button }).click();
  await page.waitForURL((url) => url.pathname !== '/__local');
}

test('signed out: jobs are listed, and Sign In leads to the local accounts', async ({ page }) => {
  await page.goto('/jobs');
  await expect(heading(page, 'Recent Job Postings')).toBeVisible();
  await expect(page).toHaveTitle(/^\[local\] /);
  await expect(page.getByRole('link', { name: /apply|view/i }).first()).toBeVisible();

  await page.getByRole('button', { name: 'Sign In' }).first().click();
  await page.waitForURL('**/__local?to=*');
});

test('normal user: the account is known, admin pages are not', async ({ page }) => {
  await signIn(page, 'Normal user');
  await page.goto('/account');
  await expect(page.getByText('user@local.test')).toBeVisible();
  await page.goto('/admin/users');
  await page.waitForURL('**/jobs');
});

test('admin: the list of users', async ({ page }) => {
  await signIn(page, 'Admin');
  await page.goto('/admin/users');
  await expect(page.getByText('pro@local.test')).toBeVisible();
});

test('Pro user: the plan is active', async ({ page }) => {
  await signIn(page, 'Pro user');
  await page.goto('/pricing');
  await expect(page.getByRole('button', { name: /manage/i })).toBeVisible();
});

test('brand-new account: the first question of onboarding', async ({ page }) => {
  await signIn(page, 'Brand-new account');
  await expect(page.getByText('What roles are you looking for?')).toBeVisible();
});

test('an address vercel.json does not know is not found, whoever asks', async ({ request }) => {
  for (const path of ['/no-such-page', '/api/no-such-function']) {
    expect((await request.get(path)).status(), path).toBe(404);
  }
});
