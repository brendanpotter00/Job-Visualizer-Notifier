// @vitest-environment node
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { describe, expect, it, vi } from 'vitest';
import type { ViteDevServer } from 'vite';
import {
  resolve,
  vercelFunctions,
  type VercelConfig,
} from '../../../../../dev/local/vercel_functions';

const repo = path.resolve(__dirname, '../../../../..');
const config = JSON.parse(fs.readFileSync(path.join(repo, 'vercel.json'), 'utf8')) as VercelConfig;
const functions = fs
  .readdirSync(path.join(repo, 'api'))
  .filter((file) => file.endsWith('.ts'))
  .map((file) => file.slice(0, -'.ts'.length));
const at = (pathname: string) => resolve(pathname, config, functions);

/** The local dev servers route requests by vercel.json, the way the live site does. */
describe('vercel.json in a local dev server', () => {
  it('sends an API path to its function, with the rest of the path', () => {
    expect(at('/api/jobs/search')).toEqual({
      kind: 'function',
      name: 'jobs',
      query: { path: 'search' },
    });
  });

  it('serves a function at its own file name', () => {
    expect(at('/api/companies')).toEqual({ kind: 'function', name: 'companies', query: {} });
  });

  it('decodes a path once, so an id with a slash or a percent survives', () => {
    expect(at('/api/jobs/workday_api/a%2Fb%2525')).toMatchObject({
      query: { path: 'workday_api/a/b%25' },
    });
  });

  it('keeps links from emails on this machine', () => {
    expect(at('/c/some-token')).toEqual({ kind: 'backend', path: '/api/email/c/some-token' });
    expect(at('/u/some-token')).toEqual({ kind: 'backend', path: '/api/email/u/some-token' });
  });

  it('never follows a rewrite to somebody else', () => {
    expect(at('/ingest/decide')).toEqual({ kind: 'elsewhere' });
    expect(at('/ingest/static/array.js')).toEqual({ kind: 'elsewhere' });
  });

  it('resolves every rewrite to something local', () => {
    const functionNames = new Set(functions);
    for (const { source } of config.rewrites) {
      const target = at(source.replace(/:[a-z]+(\(.*?\))?/g, 'x').replace('(.*)', 'x'));
      expect(target.kind, source).not.toBe('missing');
      if (target.kind === 'function') expect(functionNames).toContain(target.name);
    }
  });

  it('serves the app for its pages and nothing for a path the live site does not know', () => {
    expect(at('/')).toEqual({ kind: 'page' });
    expect(at('/jobs')).toEqual({ kind: 'page' });
    expect(at('/no-such-page')).toEqual({ kind: 'missing' });
    expect(at('/api/no-such-function')).toEqual({ kind: 'missing' });
  });

  it('answers a redirect with its own status', () => {
    expect(at('/recent-jobs')).toMatchObject({ kind: 'redirect', status: 308 });
  });

  it('follows an edit of vercel.json without a restart', () => {
    const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'vercel-json-'));
    fs.mkdirSync(path.join(folder, 'api'));
    const redirectTo = (location: string) =>
      fs.writeFileSync(
        path.join(folder, 'vercel.json'),
        JSON.stringify({
          rewrites: [],
          routes: [{ src: '/old', status: 308, headers: { Location: location } }],
        })
      );
    redirectTo('/before');

    const use = vi.fn();
    const plugin = vercelFunctions({ repo: folder, backend: 'http://127.0.0.1:9' });
    const configure = plugin.configureServer as (server: ViteDevServer) => void;
    vi.stubEnv('LOCAL_BACKEND_URL', '');
    configure({ middlewares: { use } } as unknown as ViteDevServer);
    const visit = () => {
      const res = { writeHead: vi.fn().mockReturnThis(), end: vi.fn() };
      use.mock.calls[0][0]({ url: '/old' }, res, vi.fn());
      return res.writeHead.mock.calls[0][1];
    };

    expect(visit()).toEqual({ Location: '/before' });
    redirectTo('/after');
    expect(visit()).toEqual({ Location: '/after' });

    vi.unstubAllEnvs();
    fs.rmSync(folder, { recursive: true });
  });
});
