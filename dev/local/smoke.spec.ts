// `./local smoke`: does the local stack work at all? One visit as each kind of
// user, through the same page a person would use, and whether the admin API refuses
// everybody else. It says nothing about a feature: for that, see example.spec.ts.
import { expect, heading, signIn, test } from './browser';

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

// Reported by key to a scheduled job, which cannot sign in. See jobs_qa.py.
const NO_ADMIN_NEEDED = ['/api/jobs-qa/scraper-health', '/api/jobs-qa/custom-company-integrity'];

// From the backend's own list, so that a new route is covered the day it is added.
// Straight to the backend, with the key its proxy would add: an admin page that sends
// people away proves nothing about the data behind it.
for (const [who, status] of [
  ['signed out', 401],
  ['a normal user', 403],
] as const) {
  test(`admin API: refuses ${who} on every route`, async ({ request }) => {
    const backend = process.env.LOCAL_BACKEND_URL;
    const headers: Record<string, string> = {
      'X-Internal-Key': process.env.INTERNAL_API_KEY ?? '',
    };
    if (status === 403) {
      const answer = await request.get(`${backend}/api/__local/token/user`, { headers });
      headers.Authorization = `Bearer ${((await answer.json()) as { token: string }).token}`;
    }
    const { paths } = (await (await request.get(`${backend}/openapi.json`)).json()) as {
      paths: Record<string, Record<string, unknown>>;
    };
    const routes = Object.entries(paths)
      .filter(([path]) => /^\/api\/(admin|jobs-qa)\//.test(path) && !NO_ADMIN_NEEDED.includes(path))
      .flatMap(([path, methods]) => Object.keys(methods).map((method) => ({ method, path })));
    expect(routes.length).toBeGreaterThan(20);
    for (const { method, path } of routes) {
      const answer = await request.fetch(backend + path.replace(/\{.*?\}/g, '1'), {
        method,
        headers,
      });
      expect.soft(answer.status(), `${method.toUpperCase()} ${path}`).toBe(status);
    }
  });
}
