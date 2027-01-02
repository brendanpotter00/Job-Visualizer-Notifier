import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { expect, test, type Page } from '@playwright/test';

// For specs outside e2e/, which cannot find Playwright by themselves.
export { expect, test, type Page };

export const REPO = path.resolve(__dirname, '../../..');

export type Visitor = 'nobody' | 'user' | 'admin' | 'pro' | 'new';

/** As somebody who visits the local app: dev/local/accounts.py. */
export async function signIn(page: Page, visitor: Visitor): Promise<void> {
  if (visitor === 'nobody') return;
  await page.goto(`/__local?as=${visitor}&to=/account`);
  await page.waitForURL((url) => url.pathname === '/account');
  if (visitor === 'new') return; // It has a made-up address, and gets questions first.
  await expect(page.getByText(`${visitor}@local.test`)).toBeVisible();
}

/** The JSON that one of this section's Python files prints. */
export function python<T>(file: string, ...args: string[]): T {
  const script = path.join(REPO, 'e2e/pages', file);
  return JSON.parse(
    execFileSync(path.join(REPO, '.venv/bin/python'), [script, ...args], { encoding: 'utf-8' })
  ) as T;
}
