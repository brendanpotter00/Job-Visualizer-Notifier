import { it } from 'vitest';
import fs from 'node:fs';
// Scratch only: load every source file once and save where its counted statements are.
const mods = import.meta.glob(['../**/*.{ts,tsx}', '!../__tests__/**', '!../test/**', '!../main.tsx', '!../**/*.d.ts']);
it('dump', async () => {
  for (const load of Object.values(mods)) {
    try {
      await load();
    } catch {
      /* the counters are registered before the file's own code runs */
    }
  }
  const cov = (globalThis as unknown as { __VITEST_COVERAGE__: Record<string, { statementMap: unknown; inputSourceMap?: unknown }> }).__VITEST_COVERAGE__;
  const out: Record<string, unknown> = {};
  for (const [f, c] of Object.entries(cov)) out[f.split('/src/frontend/')[1] ?? f] = { map: c.statementMap, sm: c.inputSourceMap };
  fs.writeFileSync(process.env.STMTS!, JSON.stringify(out));
}, 600000);
