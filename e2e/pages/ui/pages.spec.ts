// Does every page work, and does it show what is in the database? On the jobs of the
// live site, after this branch's migrations. What one feature does in detail is for
// that feature's own section.
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { REPO, python, signIn, type Visitor } from './visitor';

interface Visit {
  as?: Visitor;
  open?: string;
  lands?: string;
}

// From the app's own list, so a page added next month is visited without an edit here.
const routes = [
  ...readFileSync(path.join(REPO, 'src/frontend/src/config/routes.ts'), 'utf-8').matchAll(
    /^ {2}[A-Z_]+: '(\/[^']*)',$/gm
  ),
].map((match) => match[1]);

// Everything else is opened as the normal user and stays where it is.
const SPECIAL: Record<string, Visit> = {
  '/': { as: 'nobody' },
  '/add-companies/:id': { open: '/add-companies/u-pages' },
  '/my-companies': { lands: '/add-companies' },
};

interface Facts {
  newest: { title: string; company: string }[];
  company: { id: string; name: string; open: number };
  companies: string[];
  emails: string[];
}
const facts = (): Facts => python('facts.py');

// They take a key of their own instead: another program calls them.
const NOT_FOR_PEOPLE = ['/api/jobs-qa/scraper-health', '/api/jobs-qa/custom-company-integrity'];

/** What went wrong on the page since this was called. */
function problems(page: Page): string[] {
  const found: string[] = [];
  page.on('pageerror', (error) => found.push(`error: ${error.message}`));
  page.on('response', (response) => {
    const { pathname } = new URL(response.url());
    if (pathname.startsWith('/api/') && response.status() >= 400) {
      found.push(`${response.status()} from ${pathname}`);
    }
  });
  return found;
}

test('the list of routes was understood', () => {
  expect(routes.length).toBeGreaterThan(15);
  expect(routes).toContain('/jobs');
});

for (const route of routes) {
  const visit: Visit = { as: /^\/(admin|qa)/.test(route) ? 'admin' : 'user', open: route, ...SPECIAL[route] };

  test(`${route} opens`, async ({ page }) => {
    await signIn(page, visit.as!);
    const found = problems(page);
    await page.goto(visit.open!);
    await expect(page.getByRole('heading', { level: 1 }).first()).toBeVisible();
    await page.waitForLoadState('networkidle');

    expect(found).toEqual([]);
    await expect(page.getByText('Something went wrong')).toHaveCount(0);
    expect(new URL(page.url()).pathname).toBe(visit.lands ?? visit.open);
  });
}

test('the feed shows the newest jobs, newest first', async ({ page }) => {
  await signIn(page, 'pro');
  await page.goto('/jobs');
  const cards = page.locator('[data-index]');
  for (const [index, job] of facts().newest.entries()) {
    await expect(cards.nth(index)).toContainText(job.title);
    await expect(cards.nth(index)).toContainText(job.company);
  }
});

test('a company page counts every open job of that company', async ({ page }) => {
  const { company } = facts();
  await signIn(page, 'pro');
  await page.goto(`/companies?company=${company.id}`);
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(company.name);
  await expect(page.getByText(`${company.open} jobs found`)).toBeVisible();
});

test('the company list has every company, in order', async ({ page }) => {
  const names = facts().companies.sort((a, b) => a.localeCompare(b, undefined, { sensitivity: 'base' }));
  const answer = await page.request.get('/api/companies');
  const { companies } = (await answer.json()) as { companies: { displayName: string }[] };
  expect(companies.map((company) => company.displayName).sort()).toEqual([...names].sort());

  await page.goto('/curated-companies');
  // The name is the logo's alternative text. The rest loads on scrolling.
  for (const [index, name] of names.slice(0, 6).entries()) {
    await expect(page.getByRole('heading', { level: 3 }).nth(index)).toHaveAccessibleName(name);
  }
});

test('the admin page of users lists every account', async ({ page }) => {
  await signIn(page, 'admin');
  // Before the page: other cases make accounts at the same time.
  const { emails } = facts();
  await page.goto('/admin/users');
  for (const email of emails) await expect(page.getByText(email)).toBeVisible();
});

test('no admin route answers an ordinary user, or nobody', async ({ request }) => {
  const backend = process.env.E2E_BACKEND_URL!;
  // As the proxies in api/ do. Without it every route is a 401, whatever the caller may do.
  const proxy = { 'X-Internal-Key': process.env.INTERNAL_API_KEY! };
  const { token } = await (await request.get('/api/__local/token/user')).json();
  const { paths } = await (await request.get(`${backend}/openapi.json`)).json();
  const routes = Object.keys(paths)
    .filter((route) => /^\/api\/(admin|jobs-qa)\//.test(route) && !NOT_FOR_PEOPLE.includes(route))
    .flatMap((route) => Object.keys(paths[route]).map((method) => ({ route, method })));
  expect(routes.length).toBeGreaterThan(30);

  const open: string[] = [];
  for (const { route, method } of routes) {
    const url = backend + route.replace(/\{[^}]+\}/g, '1');
    for (const [who, headers, refusal] of [
      ['a user', { ...proxy, Authorization: `Bearer ${token}` }, 403],
      ['nobody', proxy, 401],
    ] as const) {
      const status = (await request.fetch(url, { method, headers })).status();
      if (status !== refusal) open.push(`${method} ${route} answers ${who} with ${status}`);
    }
  }
  expect(open).toEqual([]);
});

test('every place the sign-up questions offer finds jobs', async ({ page }) => {
  await signIn(page, 'new');
  await page.goto('/jobs');
  const questions = page.getByRole('dialog');
  await questions.getByRole('button', { name: 'Continue' }).click();
  await questions.getByRole('button', { name: 'Continue' }).click();
  await expect(questions.getByRole('heading', { level: 1 })).toHaveText('Where do you want to work?');
  const places = questions.getByRole('checkbox');
  const offered = await places.count();
  for (let index = 0; index < offered; index++) await places.nth(index).check();
  await questions.getByRole('button', { name: 'Continue' }).click();
  const answer = page.waitForResponse('**/api/users/onboarding');
  await questions.getByRole('button', { name: 'Show my jobs' }).click();

  // A name that no job has is saved without complaint, and then the list stays empty.
  const saved: string[] = (await (await answer).json()).savedFilters.locations;
  expect(saved).toHaveLength(offered);
  for (const place of saved) {
    const found = await page.request.get('/api/jobs/search', { params: { location: place, limit: 1 } });
    expect((await found.json()).jobs, place).toHaveLength(1);
  }
});

test('a private board shows its own jobs to the person who added it', async ({ page }) => {
  await signIn(page, 'user');
  await page.goto('/add-companies/u-pages');
  await expect(page.getByText('Private Role One')).toBeVisible();
  await expect(page.getByText('Private Role Two')).toBeVisible();
});

test('the tools an agent drives the page with are all there', async ({ page }) => {
  await page.goto('/');
  await page.waitForFunction(() => typeof window.__webmcp__?.list === 'function');
  const tools = await page.evaluate(() => window.__webmcp__!.list());
  expect(tools.map((tool) => tool.name).sort()).toEqual([
    'apply_feed_filters',
    'get_company_hiring_trend',
    'get_job',
    'list_companies',
    'list_filter_options',
    'open_job',
    'request_sign_in',
    'reset_feed_filters',
    'save_filter_defaults',
    'search_jobs',
    'search_locations',
    'set_enabled_companies',
    'submit_feedback',
    'upvote_feature',
  ]);
  for (const tool of tools) expect(tool.inputSchema, tool.name).toBeTruthy();
});
