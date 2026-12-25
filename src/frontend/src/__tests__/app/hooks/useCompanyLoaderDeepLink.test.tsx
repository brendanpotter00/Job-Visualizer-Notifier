import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest';
import { act, fireEvent, render, renderHook, waitFor } from '@testing-library/react';
import { Provider } from 'react-redux';
import { BrowserRouter, Link, Route, Routes } from 'react-router-dom';
import React from 'react';

/**
 * The `/companies` cold-load selection gate.
 *
 * `/companies` picks its company synchronously on mount, but a `?company=u-…`
 * cannot be validated until an AUTHENTICATED query resolves. Waiting for that
 * query on every load would slow the page down for everyone — including every
 * signed-out visitor — so the wait is scoped to the only case that needs it: a
 * raw `?company=` value shaped like a custom board id.
 *
 * T5 (a public deep link still resolves on the very first dispatch, with the
 * authed query deliberately left hanging) is the guard against that regression.
 * T9 is the other half: a custom deep link must NOT be answered with the default
 * company and must not have its URL rewritten while it waits.
 */

const { flagState } = vi.hoisted(() => ({ flagState: { isEnabled: true } }));
vi.mock('../../../config/customCompanies', () => ({
  CUSTOM_COMPANIES_CONFIG: {
    get isEnabled() {
      return flagState.isEnabled;
    },
    isDiscoveryProgressEnabled: false,
  },
}));

const { authState } = vi.hoisted(() => ({
  authState: { isAuthenticated: true, isLoading: false },
}));
vi.mock('../../../features/auth/useAuth', () => ({
  // `getTokenOrNull` imports this marker class from the same module, so the mock
  // has to export it too.
  NotAuthenticatedError: class NotAuthenticatedError extends Error {},
  useAuth: () => ({
    isEnabled: true,
    isAuthenticated: authState.isAuthenticated,
    isLoading: authState.isLoading,
    user: null,
    login: vi.fn(),
    logout: vi.fn(),
    getToken: vi.fn(),
  }),
}));

import { createTestStore } from '../../../test/testUtils';
import { setSelectedCompanyId } from '../../../features/app/appSlice';
import { registerTokenGetter } from '../../../features/features/getTokenOrNull';
import { useBrowserNavigation } from '../../../hooks/useBrowserNavigation';
import { useCompanyLoader } from '../../../hooks/useCompanyLoader';
import { useURLSync } from '../../../app/hooks';

// Node's `Request` (undici) requires absolute URLs; `fetchBaseQuery` builds
// relative ones from `baseUrl: '/api'`. Same shim the other API-slice tests use.
const OriginalRequest = globalThis.Request;
class TestRequest extends OriginalRequest {
  constructor(input: RequestInfo | URL, init?: RequestInit) {
    super(
      typeof input === 'string' && input.startsWith('/') ? `http://localhost${input}` : input,
      init
    );
  }
}
globalThis.Request = TestRequest as unknown as typeof Request;

const USER_COMPANIES_PATH = '/api/users/companies';

interface UserCompaniesGate {
  /** Resolve the pending `GET /api/users/companies` with these boards. */
  resolve: (ids: string[]) => void;
  /** Every path the app asked for, in order. */
  paths: string[];
  /** The company of every jobs request, public or private, in order. */
  jobsRequests: string[];
}

const isCustomId = (id: string) => id.startsWith('u-');

/** One open job, enough for the page to have something to draw. */
const jobRow = (company: string) => ({
  id: `${company}-1`,
  title: 'Software Engineer',
  company,
  location: 'Remote',
  url: `https://example.com/${company}/1`,
  sourceId: isCustomId(company) ? `custom:${company}` : 'greenhouse_api',
  details: '{}',
  createdAt: '2026-12-01T00:00:00Z',
  postedOn: '2026-12-01T00:00:00Z',
  closedOn: null,
  status: 'OPEN',
  hasMatched: false,
  aiMetadata: '{}',
  firstSeenAt: '2026-12-01T00:00:00Z',
  lastSeenAt: '2026-12-01T00:00:00Z',
  consecutiveMisses: 0,
  detailsScraped: true,
});

function installFetch(): UserCompaniesGate {
  const paths: string[] = [];
  const jobsRequests: string[] = [];
  let release: ((ids: string[]) => void) | null = null;
  const pending = new Promise<string[]>((res) => {
    release = res;
  });

  globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
    const href = typeof input === 'string' ? input : input instanceof URL ? input.href : input.url;
    const [path, query] = href.replace('http://localhost', '').split('?');
    paths.push(path);
    const jobsCompany =
      path === '/api/jobs'
        ? new URLSearchParams(query).get('company')
        : path.match(/^\/api\/users\/companies\/([^/]+)\/jobs$/)?.[1];
    if (jobsCompany) {
      jobsRequests.push(jobsCompany);
      return new Response(JSON.stringify([jobRow(jobsCompany)]), {
        status: 200,
        headers: { 'content-type': 'application/json' },
      });
    }
    if (path === USER_COMPANIES_PATH) {
      const ids = await pending;
      return new Response(
        JSON.stringify({
          companies: ids.map((id) => ({
            id,
            displayName: id.toUpperCase(),
            ats: 'greenhouse',
            boardToken: id,
            sourceId: `custom:${id}`,
            healthState: 'healthy',
            openJobCount: 1,
            lastSuccessAt: null,
            trackingStartedAt: null,
          })),
        }),
        { status: 200, headers: { 'content-type': 'application/json' } }
      );
    }
    return new Response('[]', { status: 200, headers: { 'content-type': 'application/json' } });
  }) as unknown as typeof fetch;

  return { resolve: (ids) => release?.(ids), paths, jobsRequests };
}

/** Mounts the same two hooks the real page mounts: selection + URL sync. */
function mountCompaniesPage(store: ReturnType<typeof createTestStore>) {
  const wrapper = ({ children }: { children: React.ReactNode }) => (
    <Provider store={store}>
      <BrowserRouter>{children}</BrowserRouter>
    </Provider>
  );
  return renderHook(
    () => {
      useURLSync();
      return useCompanyLoader();
    },
    { wrapper }
  );
}

const selected = (store: ReturnType<typeof createTestStore>) =>
  store.getState().app.selectedCompanyId;

beforeEach(() => {
  authState.isAuthenticated = true;
  authState.isLoading = false;
  flagState.isEnabled = true;
  // A custom board's jobs are only ever requested with a token.
  registerTokenGetter(async () => 'token');
});

afterEach(() => {
  vi.restoreAllMocks();
  registerTokenGetter(null);
  window.history.pushState({}, '', '/');
});

describe('T5 — a public deep link never waits on the authed query', () => {
  it('selects the company on the FIRST dispatch, with `getUserCompanies` still in flight', () => {
    const gate = installFetch(); // deliberately never resolved
    window.history.pushState({}, '', '/companies?company=figma');
    const store = createTestStore();

    mountCompaniesPage(store);

    // No `await`, no `waitFor`: if this needed another tick the assertion fails.
    expect(selected(store)).toBe('figma');
    expect(gate.paths).not.toContain(USER_COMPANIES_PATH);
  });

  it('does the same for a signed-out visitor', () => {
    authState.isAuthenticated = false;
    installFetch();
    window.history.pushState({}, '', '/companies?company=anthropic');
    const store = createTestStore();

    mountCompaniesPage(store);

    expect(selected(store)).toBe('anthropic');
  });

  it('still falls back to the default for an unknown public id', () => {
    installFetch();
    window.history.pushState({}, '', '/companies?company=does-not-exist');
    const store = createTestStore();

    mountCompaniesPage(store);

    expect(selected(store)).toBe('spacex');
  });
});

describe('T9 — a custom deep link waits, and its URL survives the wait', () => {
  it('holds the selection while the owned-company list is in flight', async () => {
    const gate = installFetch();
    window.history.pushState({}, '', '/companies?company=u-abc123');
    const store = createTestStore();

    mountCompaniesPage(store);

    // Held: still the store's default, and — the part that actually breaks the
    // deep link — the URL has NOT been rewritten to `?company=spacex`.
    expect(window.location.search).toBe('?company=u-abc123');

    gate.resolve(['u-abc123']);
    await waitFor(() => expect(selected(store)).toBe('u-abc123'));
    expect(window.location.search).toBe('?company=u-abc123');
  });

  it('falls back to the default once the list proves the id is not theirs', async () => {
    const gate = installFetch();
    window.history.pushState({}, '', '/companies?company=u-notmine');
    const store = createTestStore();

    mountCompaniesPage(store);
    gate.resolve(['u-abc123']);

    await waitFor(() => expect(selected(store)).toBe('spacex'));
  });

  it('does not wait — and issues no authed request — when signed out', () => {
    authState.isAuthenticated = false;
    const gate = installFetch();
    window.history.pushState({}, '', '/companies?company=u-abc123');
    const store = createTestStore();

    mountCompaniesPage(store);

    expect(selected(store)).toBe('spacex');
    expect(gate.paths).not.toContain(USER_COMPANIES_PATH);
  });

  it('does not wait — and issues no authed request — with the flag off', () => {
    flagState.isEnabled = false;
    const gate = installFetch();
    window.history.pushState({}, '', '/companies?company=u-abc123');
    const store = createTestStore();

    mountCompaniesPage(store);

    expect(selected(store)).toBe('spacex');
    expect(gate.paths).not.toContain(USER_COMPANIES_PATH);
  });

  it('reports the gate window as loading rather than an empty board', () => {
    installFetch();
    window.history.pushState({}, '', '/companies?company=u-abc123');
    const store = createTestStore();

    const { result } = mountCompaniesPage(store);

    expect(result.current.isLoading).toBe(true);
    expect(result.current.jobs).toEqual([]);
  });
});

/**
 * The page wired up the way `App` wires it: the URL hooks live at the root and
 * outlive the page, while the loader mounts and unmounts with its route.
 */
function renderRoutes(store: ReturnType<typeof createTestStore>) {
  /** What the page would have drawn on each render that was not a loading state. */
  const drawn: { company: string; jobs: string[] }[] = [];

  function CompaniesRoute() {
    const { isLoading, jobs } = useCompanyLoader();
    if (!isLoading) {
      drawn.push({ company: selected(store), jobs: jobs.map((job) => job.company) });
    }
    return null;
  }

  function Root() {
    useURLSync();
    useBrowserNavigation();
    return (
      <>
        <Link to="/curated-companies">/curated-companies</Link>
        <Link to="/companies?company=anthropic">/companies?company=anthropic</Link>
        <Routes>
          <Route path="/companies" element={<CompaniesRoute />} />
          <Route path="*" element={null} />
        </Routes>
      </>
    );
  }

  const ui = () => (
    <Provider store={store}>
      <BrowserRouter>
        <Root />
      </BrowserRouter>
    </Provider>
  );
  const { getByText, rerender } = render(ui());
  return {
    drawn,
    rerender: () => rerender(ui()),
    /** Follow an in-app link. */
    follow: (to: string) => act(async () => void fireEvent.click(getByText(to))),
    /** Pick a company in the selector. */
    pick: (id: string) => act(async () => void store.dispatch(setSelectedCompanyId(id))),
    /** Press Back or Forward and let the resulting `popstate` settle. */
    press: (button: 'back' | 'forward') =>
      act(async () => {
        const settled = new Promise((resolve) =>
          window.addEventListener('popstate', resolve, { once: true })
        );
        window.history[button]();
        await settled;
      }),
  };
}

const currentUrl = () => window.location.pathname + window.location.search;

describe('the jobs request waits for the company the URL names', () => {
  it('a deep link asks for its own company and nothing else', async () => {
    const { jobsRequests } = installFetch();
    window.history.pushState({}, '', '/companies?company=figma');

    const { drawn } = renderRoutes(createTestStore());

    await waitFor(() => expect(drawn).not.toEqual([]));
    expect(jobsRequests).toEqual(['figma']);
    expect(drawn).toEqual(drawn.map(() => ({ company: 'figma', jobs: ['figma'] })));
  });

  it.each(['/companies', '/companies?company=does-not-exist'])(
    '%s loads SpaceX, once',
    async (url) => {
      const { jobsRequests } = installFetch();
      window.history.pushState({}, '', url);

      const { drawn } = renderRoutes(createTestStore());

      await waitFor(() => expect(drawn).not.toEqual([]));
      expect(jobsRequests).toEqual(['spacex']);
      expect(drawn).toEqual(drawn.map(() => ({ company: 'spacex', jobs: ['spacex'] })));
    }
  );

  it('a custom board never asks for SpaceX, during the wait or after it', async () => {
    const { jobsRequests, resolve } = installFetch();
    window.history.pushState({}, '', '/companies?company=u-abc123');

    const { drawn } = renderRoutes(createTestStore());
    expect(jobsRequests).toEqual([]);

    await act(async () => resolve(['u-abc123']));
    await waitFor(() => expect(drawn).not.toEqual([]));
    expect(jobsRequests).toEqual(['u-abc123']);
    expect(drawn).toEqual(drawn.map(() => ({ company: 'u-abc123', jobs: ['u-abc123'] })));
  });

  it('opens the custom board when the visitor signs in without leaving the page', async () => {
    authState.isAuthenticated = false;
    const { jobsRequests, resolve } = installFetch();
    window.history.pushState({}, '', '/companies?company=u-abc123');
    const store = createTestStore();
    const { rerender } = renderRoutes(store);
    await waitFor(() => expect(jobsRequests).toEqual(['spacex']));

    authState.isAuthenticated = true;
    rerender();
    await act(async () => resolve(['u-abc123']));

    await waitFor(() => expect(jobsRequests).toEqual(['spacex', 'u-abc123']));
    expect(selected(store)).toBe('u-abc123');
  });

  it('coming back through a link to another company loads that company, once', async () => {
    const { jobsRequests } = installFetch();
    window.history.pushState({}, '', '/companies?company=figma');
    const { drawn, follow } = renderRoutes(createTestStore());
    await waitFor(() => expect(drawn).not.toEqual([]));

    await follow('/curated-companies');
    drawn.length = 0;
    await follow('/companies?company=anthropic');

    await waitFor(() => expect(drawn).not.toEqual([]));
    expect(jobsRequests).toEqual(['figma', 'anthropic']);
    // Figma's jobs are still cached, so drawing them here for one render is the
    // easy mistake: the store names Figma until the link's company is applied.
    expect(drawn).toEqual(drawn.map(() => ({ company: 'anthropic', jobs: ['anthropic'] })));
  });
});

describe('browser history', () => {
  it('a deep link adds no entry', async () => {
    const { jobsRequests } = installFetch();
    window.history.pushState({}, '', '/companies?company=figma');
    const before = window.history.length;

    renderRoutes(createTestStore());

    await waitFor(() => expect(jobsRequests).toContain('figma'));
    expect(window.history.length).toBe(before);
    expect(currentUrl()).toBe('/companies?company=figma');
  });

  it('a link back to the page with another company adds only its own entry', async () => {
    installFetch();
    window.history.pushState({}, '', '/companies?company=figma');
    const { follow, press } = renderRoutes(createTestStore());
    await follow('/curated-companies');
    const before = window.history.length;

    await follow('/companies?company=anthropic');
    expect(window.history.length).toBe(before + 1);
    expect(currentUrl()).toBe('/companies?company=anthropic');

    await press('back');
    expect(currentUrl()).toBe('/curated-companies');
  });

  it('picking a company loads it and adds one entry', async () => {
    const { jobsRequests } = installFetch();
    window.history.pushState({}, '', '/companies?company=figma');
    const { pick } = renderRoutes(createTestStore());
    await waitFor(() => expect(jobsRequests).toEqual(['figma']));
    const before = window.history.length;

    await pick('anthropic');

    await waitFor(() => expect(jobsRequests).toEqual(['figma', 'anthropic']));
    expect(window.history.length).toBe(before + 1);
    expect(currentUrl()).toBe('/companies?company=anthropic');
  });

  it('Back and Forward move between the companies picked', async () => {
    installFetch();
    window.history.pushState({}, '', '/companies?company=figma');
    const store = createTestStore();
    const { pick, press } = renderRoutes(store);
    await pick('anthropic');

    await press('back');
    expect([selected(store), currentUrl()]).toEqual(['figma', '/companies?company=figma']);

    await press('forward');
    expect([selected(store), currentUrl()]).toEqual(['anthropic', '/companies?company=anthropic']);
  });
});
