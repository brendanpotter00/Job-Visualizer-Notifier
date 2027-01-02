// @vitest-environment node
import fs from 'node:fs';
import path from 'node:path';
import type { IndexHtmlTransformHook } from 'vite';
import { describe, expect, it } from 'vitest';
import { stripAnalytics } from '../../../stripAnalytics';

const indexHtml = fs.readFileSync(path.resolve(__dirname, '../../../index.html'), 'utf8');

function strip(html: string): unknown {
  const hook = stripAnalytics().transformIndexHtml as { handler: IndexHtmlTransformHook };
  return hook.handler.call({} as never, html, { path: '/', filename: 'index.html' });
}

/** Production's analytics tag sits in index.html, so a dev server would report visits too. */
describe('stripAnalytics', () => {
  it('removes the tag and nothing else', () => {
    expect(indexHtml).toContain('googletagmanager.com');
    const stripped = strip(indexHtml) as string;
    expect(stripped).not.toMatch(/googletagmanager|gtag\(/);
    expect(stripped).toContain('<div id="root">');
    expect(stripped).toContain('src="/src/main.tsx"');
  });

  it('runs in dev servers only, so the built page keeps the tag', () => {
    expect(stripAnalytics().apply).toBe('serve');
  });

  it('stops instead of letting a rewritten tag through', () => {
    expect(() => strip(indexHtml.replace(/<\/script>/, '</script><p>gap</p>'))).toThrow(/changed/);
  });
});
