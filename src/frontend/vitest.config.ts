import { statSync } from 'node:fs';
import { defineConfig } from 'vitest/config';
import { BaseSequencer, type TestSpecification } from 'vitest/node';
import react from '@vitejs/plugin-react';

/**
 * Deals the test files out to CI's `--shard` jobs: biggest file first, each to
 * the shard with the least so far. Vitest's own split goes by a hash of the
 * path, which put four of the slowest files in one shard and made it take
 * twice as long as the others. File size is a rough stand-in for run time, but
 * it needs no recorded timings to keep up to date. Every shard computes the
 * same deal, so each file runs in exactly one.
 */
class SizeBalancedSequencer extends BaseSequencer {
  override async shard(files: TestSpecification[]): Promise<TestSpecification[]> {
    const { index, count } = this.ctx.config.shard!;
    const shards = Array.from({ length: count }, () => ({
      size: 0,
      files: [] as TestSpecification[],
    }));
    const biggestFirst = files
      .map((file) => ({ file, size: statSync(file.moduleId).size }))
      .sort((a, b) => b.size - a.size || (a.file.moduleId < b.file.moduleId ? -1 : 1));
    for (const { file, size } of biggestFirst) {
      const smallest = shards.reduce((min, shard) => (shard.size < min.size ? shard : min));
      smallest.size += size;
      smallest.files.push(file);
    }
    return shards[index - 1].files;
  }
}

export default defineConfig({
  plugins: [react()],
  test: {
    globals: true,
    environment: 'jsdom',
    setupFiles: './src/test/setup.ts',
    // Default Vitest timeout is 5s, which is too tight for userEvent-heavy
    // tests (e.g. EnabledCompaniesSection) that routinely run 4-5s and flake
    // out under parallel CPU contention. 15s is comfortably above the real
    // runtime for every test in the suite while still catching genuine hangs.
    testTimeout: 15000,
    // Worker threads start faster than the default child processes; across the
    // 230 jsdom files that cut ~15% off the suite's wall time. Measured
    // `deps.optimizer` too — it made the suite slower, so it stays off.
    pool: 'threads',
    sequence: { sequencer: SizeBalancedSequencer },
    coverage: {
      provider: 'v8',
      reporter: ['text', 'json', 'html'],
      exclude: [
        'node_modules/',
        'src/test/',
        '**/*.d.ts',
        '**/*.config.*',
        '**/dist/**',
      ],
      thresholds: {
        lines: 80,
        functions: 80,
        branches: 80,
        statements: 80,
      },
    },
  },
});
