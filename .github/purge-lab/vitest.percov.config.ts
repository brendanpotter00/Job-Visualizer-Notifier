import { mergeConfig } from 'vitest/config';
import base from './vitest.config';
export default mergeConfig(base, { test: { includeTaskLocation: true, setupFiles: ['./src/test/percov.ts'], testTimeout: 60000, coverage: { enabled: true, provider: 'istanbul', reporter: ['json-summary', 'json'], reportsDirectory: process.env.PERCOV_DIR + '/summary', thresholds: { lines: 0, functions: 0, branches: 0, statements: 0 }, include: ['src/**/*.{ts,tsx}'] } } });
