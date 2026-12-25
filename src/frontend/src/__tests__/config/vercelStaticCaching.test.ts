import { existsSync, readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, it, expect } from 'vitest';

interface Route {
  handle?: string;
  src?: string;
  status?: number;
  headers?: Record<string, string>;
}

const REPO_ROOT = resolve(__dirname, '../../../../..');

const vercelConfig = JSON.parse(readFileSync(resolve(REPO_ROOT, 'vercel.json'), 'utf8')) as {
  routes: Route[];
};

const hitMarker = vercelConfig.routes.findIndex((route) => route.handle === 'hit');
const everyRequest = vercelConfig.routes.slice(0, hitMarker);
const foundFilesOnly = vercelConfig.routes.slice(hitMarker + 1);

const DEFAULT = 'public, max-age=0, must-revalidate';

function matching(routes: Route[], path: string): Route[] {
  return routes.filter((route) => new RegExp(`^${route.src}$`).test(path));
}

/** Vercel applies the rules after `handle: hit` only when the path is a file in the deployment. */
function browserCaching(path: string, { exists }: { exists: boolean }): string {
  const routes = [
    ...matching(everyRequest, path),
    ...(exists ? matching(foundFilesOnly, path) : []),
  ];
  const values = routes.flatMap((route) => route.headers?.['Cache-Control'] ?? []);
  return values.pop() ?? DEFAULT;
}

describe('vercel.json static file caching', () => {
  it.each([
    '/assets/index-DnJ9wICn.js',
    '/assets/index-DnJ9wICn.js.map',
    '/assets/AdminLocationNormalizationPage-D1dltsH-.js',
    '/assets/SignInOverlay-BgKLdX--.js',
    '/assets/EmptyJobListState-DlTi7_ms.js',
  ])('keeps the hashed build file %s for a year', (path) => {
    expect(browserCaching(path, { exists: true })).toBe('public, max-age=31536000, immutable');
  });

  it.each(['/assets/index-DnJ9wICn.js', '/logos/icons/google.png'])(
    'never lets a browser keep the 404 for a missing %s',
    (path) => {
      expect(browserCaching(path, { exists: false })).toBe(DEFAULT);
    }
  );

  it('rechecks a logo after three days, because corrected art keeps the same name', () => {
    expect(browserCaching('/logos/icons/google.png', { exists: true })).toBe(
      'public, max-age=259200'
    );
  });

  it.each([
    '/',
    '/index.html',
    '/jobs',
    '/404.html',
    '/robots.txt',
    '/sitemap.xml',
    '/assets/logo.png',
    '/api/jobs/search',
    '/ingest/static/array.js',
  ])('leaves %s on the platform default', (path) => {
    expect(browserCaching(path, { exists: true })).toBe(DEFAULT);
  });

  it('has no unhashed files copied into /assets/', () => {
    expect(existsSync(resolve(REPO_ROOT, 'src/frontend/public/assets'))).toBe(false);
  });
});

describe('vercel.json route phases', () => {
  // Vercel appends `redirects` and `headers` after `routes`, so they would land
  // behind `handle: hit` and silently stop applying to anything but static files.
  it.each(['redirects', 'headers'])('keeps %s inside routes, ahead of the hit marker', (key) => {
    expect(vercelConfig).not.toHaveProperty(key);
  });

  it.each([
    ['/landing', '/'],
    ['/recent-jobs', '/jobs'],
  ])('redirects %s to %s permanently', (path, location) => {
    expect(matching(everyRequest, path)).toMatchObject([
      { status: 308, headers: { Location: location } },
    ]);
  });

  it('sends the CORS headers on every /api response, errors included', () => {
    const [route] = matching(everyRequest, '/api/jobs/search');
    expect(route.headers).toMatchObject({
      'Access-Control-Allow-Origin': 'https://job-visualizer-notifier.vercel.app',
      'Access-Control-Expose-Headers': 'X-Next-Cursor',
    });
  });
});
