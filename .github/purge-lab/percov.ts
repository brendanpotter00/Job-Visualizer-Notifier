import { afterEach, beforeEach } from 'vitest';
import fs from 'node:fs';
// Scratch only: after each test, write which statements and branches of our source it ran.
type Cov = Record<string, { s: Record<string, number>; b: Record<string, number[]> }>;
const cov = () => (globalThis as unknown as { __VITEST_COVERAGE__?: Cov }).__VITEST_COVERAGE__ ?? {};
let before: Record<string, [Record<string, number>, Record<string, number[]>]> = {};
beforeEach(() => {
  before = {};
  for (const [f, c] of Object.entries(cov())) before[f] = [{ ...c.s }, Object.fromEntries(Object.entries(c.b).map(([k, v]) => [k, [...v]]))];
});
afterEach((ctx) => {
  const out: Record<string, [number[], string[]]> = {};
  for (const [f, c] of Object.entries(cov())) {
    const [s0, b0] = before[f] ?? [{}, {}];
    const s = Object.keys(c.s).filter((k) => c.s[k] > (s0[k] ?? 0)).map(Number);
    const b: string[] = [];
    for (const [k, v] of Object.entries(c.b)) v.forEach((n, i) => { if (n > (b0[k]?.[i] ?? 0)) b.push(`${k}.${i}`); });
    if (s.length || b.length) out[f.split('/src/frontend/')[1] ?? f] = [s, b];
  }
  const t = ctx.task; const names: string[] = []; let p = t.suite; while (p) { names.unshift(p.name); p = p.suite; }
  fs.appendFileSync(`${process.env.PERCOV_DIR}/${t.file.name.replace(/\//g, '__')}.jsonl`, JSON.stringify({ file: t.file.name, cls: names.filter(Boolean).join(' > '), name: t.name, line: t.location?.line, cov: out }) + '\n');
});
