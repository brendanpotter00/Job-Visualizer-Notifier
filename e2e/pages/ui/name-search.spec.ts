// A company name reaches the search exactly as it was typed, and the answer is shown.
//
// `e2e/company-name-search` judges the answers, but sends the names itself, so it cannot
// see what the page sends. It matters: "Atlassian careers" finds the right page and
// "atlassian careers" does not. The answers come from a recorded run, so this is free.
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { expect, test, type Page } from '@playwright/test';
import { REPO, signIn } from './visitor';

const RECORDING = path.join(REPO, 'e2e/company-name-search/recorded/20260905T021303Z.json');

interface Case {
  key: string;
  input: string;
  attempts: { body: object | null }[];
}
const { cases } = JSON.parse(readFileSync(RECORDING, 'utf-8')) as { cases: Case[] };

async function search(page: Page, key: string): Promise<void> {
  const { input, attempts } = cases.find((one) => one.key === key)!;
  const sent: string[] = [];
  await page.route('**/api/companies/search-by-name', async (route) => {
    sent.push((route.request().postDataJSON() as { name: string }).name);
    await route.fulfill({ json: attempts.find(({ body }) => body)!.body });
  });
  await page.goto('/add-companies');
  const box = page.getByLabel(/company name or careers page link/i);
  await box.fill(input);
  await box.press('Enter');
  await expect.poll(() => sent).toEqual([input]);
}

let added: number;

test.beforeEach(async ({ page }) => {
  added = 0;
  await page.route('**/api/users/companies', (route) => {
    if (route.request().method() !== 'POST') return route.fallback();
    added += 1;
    return route.abort();
  });
  await signIn(page, 'pro');
});

test.afterEach(() => {
  expect(added, 'companies the page added by itself').toBe(0);
});

test('a company we already track', async ({ page }) => {
  await search(page, 'databricks');
  const notice = page.getByTestId('already-public');
  await expect(notice).toContainText(/already track/i);
  await expect(notice).toContainText('Databricks');
});

test('a company with no job board offers nothing', async ({ page }) => {
  await search(page, 'facebook');
  const answer = page.getByTestId('careers-page-answer');
  await expect(answer).toHaveAttribute('aria-label', 'No job board found');
  await expect(answer).toContainText('Facebook');
  await expect(answer.getByTestId('careers-page-url')).toHaveCount(0);
});
