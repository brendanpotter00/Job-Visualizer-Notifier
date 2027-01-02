// Every page of the app on the jobs of the live site, plus `./local smoke`.
import path from 'node:path';
import { devices } from '@playwright/test';
import { baseConfig } from '../shared/playwright/playwright.config';

const ui = path.join(process.env.E2E_ARTIFACTS_DIR ?? path.join(__dirname, 'artifacts/local'), 'ui');
const use = { ...devices['Desktop Chrome'] };

export default {
  ...baseConfig(path.join(__dirname, 'ui'), ui),
  timeout: 60_000,
  // The first page after a start compiles the whole app.
  expect: { timeout: 20_000 },
  fullyParallel: true,
  workers: 3,
  projects: [
    { name: 'smoke', testDir: path.join(__dirname, '../../dev/local'), testMatch: 'smoke.spec.ts', use },
    { name: 'pages', use },
  ],
};
