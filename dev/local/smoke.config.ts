// `./local smoke`: see smoke.spec.ts. Also runs a developer's own check, which may
// be anywhere: `./local smoke FILE`.
import path from 'node:path';
import { defineConfig } from '@playwright/test';

const file = process.env.SMOKE_FILE ?? path.join(__dirname, 'smoke.spec.ts');

export default defineConfig({
  testDir: path.dirname(file),
  testMatch: path.basename(file),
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
