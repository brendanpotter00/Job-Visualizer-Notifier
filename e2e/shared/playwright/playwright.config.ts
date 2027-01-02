// Base Playwright config (PLAN.md §1). Section configs (e.g.
// add-companies/playwright.config.ts) import and extend this — nothing here
// names a board, a company, or a page.
import { defineConfig, devices } from '@playwright/test';

// Set by e2e/run.sh. By hand: eval "$(./local env --section NAME)".
const baseURL = process.env.E2E_FRONTEND_URL;
if (!baseURL) throw new Error('E2E_FRONTEND_URL is not set: start this with e2e/run.sh');

// For one step. Long, because only a broken page should reach it: the first page after a
// start compiles the whole app, and the machine may be busy.
const STEP_TIMEOUT_MS = 120_000;

/**
 * Trace/video/screenshot policy: retain evidence ONLY on failure (PLAN.md
 * §10 — "a green run leaves summary.md and the two stack logs and nothing
 * else"). A passing suite must not accumulate megabytes of traces nobody
 * reads.
 */
export function baseConfig(testDir: string, outputDir: string) {
  return defineConfig({
    testDir,
    outputDir,
    timeout: 5 * 60_000,
    expect: { timeout: STEP_TIMEOUT_MS },
    fullyParallel: false,
    forbidOnly: !!process.env.CI,
    retries: 0,
    // With everything broken, each case would wait out the limit above.
    maxFailures: 3,
    workers: 1,
    reporter: [['list'], ['json', { outputFile: `${outputDir}/playwright-report.json` }]],
    use: {
      baseURL,
      trace: 'retain-on-failure',
      screenshot: 'only-on-failure',
      video: 'off',
      actionTimeout: STEP_TIMEOUT_MS,
      navigationTimeout: STEP_TIMEOUT_MS,
    },
    projects: [
      {
        name: 'chromium',
        use: { ...devices['Desktop Chrome'] },
      },
    ],
  });
}
