// The address of the live view reaches the frame whole.
//
// `e2e/live-view` scripts the list of companies itself, so it cannot see an address that
// the backend cut short. That happened: 400 of 479 characters were stored, the frame was
// on screen for 98.7% of the session, and it was dead all that time
// (docs/incidents/2026-09-05-live-view-truncated-url-and-flashing-frame.md). So here the
// row goes in through the product's own writers, the real backend answers, and the
// stand-in paints "disconnected" for an address that lost a character, as the real one did.
import { expect, test } from '@playwright/test';
import {
  STANDIN_ORIGIN,
  VENDOR_ALIVE_TEXT,
  serveVendorLikeStandIn,
} from '../../live-view/standin';
import { python, signIn } from './visitor';

// As long as Browserbase's real ones. What counts is at the very end.
const LENGTH = 479;
const START = `${STANDIN_ORIGIN}/devtools-fullscreen/inspector.html?debug=true&wss=`;
const ADDRESS = `${START.padEnd(LENGTH - 'END'.length, 'S')}END`;

test('the live view gets the whole address, and its frame is alive', async ({ page }) => {
  await serveVendorLikeStandIn(page, new URL(ADDRESS).searchParams.get('wss')!);
  await signIn(page, 'pro');
  const { company } = python<{ company: string }>('seed_live_view.py', ADDRESS);

  const answered = page.waitForResponse(
    (response) => new URL(response.url()).pathname === '/api/users/companies' && response.ok()
  );
  await page.goto('/add-companies');
  const { companies } = (await (await answered).json()) as {
    companies: { id: string; discovery?: { liveViewUrl?: string } }[];
  };
  expect(companies.find(({ id }) => id === company)?.discovery?.liveViewUrl).toBe(ADDRESS);

  const frame = page.getByTestId('discovery-live-view');
  await expect(frame).toHaveAttribute('src', `${ADDRESS}&navbar=false`);
  await expect(frame.contentFrame().locator('#paint')).toHaveText(VENDOR_ALIVE_TEXT);
});
