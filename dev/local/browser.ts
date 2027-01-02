// What `./local smoke` and a developer's own check share.
import { expect, test as base, type Page } from '@playwright/test';

export { expect };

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
export const test = base.extend<{ page: Page }>({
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

export const heading = (page: Page, name: string) => page.getByRole('heading', { name, level: 1 });

/** `button` is its text on the sign-in page, for example 'Normal user'. */
export async function signIn(page: Page, button: string): Promise<void> {
  await page.goto('/__local');
  await page.getByRole('button', { name: button }).click();
  await page.waitForURL((url) => url.pathname !== '/__local');
}
