// `./local smoke`: see smoke.spec.ts.
import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: __dirname,
  testMatch: 'smoke.spec.ts',
  outputDir: `${process.env.LOCAL_RUN_DIR}/smoke`,
  timeout: 45_000,
  // The first page after a start compiles the whole app.
  expect: { timeout: 20_000 },
  fullyParallel: true,
  workers: 3,
  reporter: 'list',
  use: {
    baseURL: `http://127.0.0.1:${process.env.LOCAL_FRONTEND_PORT}`,
    screenshot: 'only-on-failure',
  },
});
