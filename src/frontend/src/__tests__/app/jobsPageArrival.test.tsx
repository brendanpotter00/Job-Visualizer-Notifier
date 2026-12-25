// When the jobs page shows, compared with when its file arrives.
//
// React keeps a skeleton up for at least 300 ms when the only news is that a lazy page has arrived. On a
// direct visit to /jobs the file is usually there long before that, and the first search waits for it.
//
// Oracle: the document, with the arrival of the page's file under the test's control. No test measures
// time. Those about the hold run React's clock backwards, so that it never ends: a page that shows was
// not held.
import { StrictMode } from 'react';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Provider } from 'react-redux';
import { ErrorBoundary } from '../../components/shared/ErrorBoundary';

const authState = { isAuthenticated: false };
const getToken = () => Promise.resolve('test-token');

vi.mock('../../features/auth/useAuth', () => ({
  useAuth: () => ({
    isEnabled: true,
    isAuthenticated: authState.isAuthenticated,
    isLoading: false,
    user: authState.isAuthenticated ? { sub: 'auth0|test' } : null,
    login: vi.fn(),
    logout: vi.fn(),
    getToken,
  }),
}));

vi.mock('@react-oauth/google', () => ({ useGoogleOneTapLogin: vi.fn() }));

vi.mock('../../pages/LandingPage/LandingPage', () => ({
  LandingPage: () => <p>Landing page body</p>,
}));

vi.mock('../../pages/WhyPage/WhyPage.tsx', () => ({ WhyPage: () => <p>Why page body</p> }));

const RETURNING_USER = {
  id: 'u-test',
  providerSubject: 'auth0|test',
  email: 'test@example.com',
  displayName: null,
  givenName: null,
  familyName: null,
  pictureUrl: null,
  createdAt: '2026-01-01T00:00:00Z',
  updatedAt: '2026-01-01T00:00:00Z',
  isAdmin: false,
  onboardingCompletedAt: '2026-01-01T00:05:00Z',
};

const FULL_APP_RENDER_TIMEOUT_MS = 45_000;

/** The jobs page's file: how often it was asked for, and the switches that settle it. */
let file: { requests: number; arrive: () => void; fail: () => void };
/** Lets `GET /api/users` answer, which ends the onboarding hold for a signed-in reader. */
let answerUsers: () => void;

/** Loads a fresh copy of the app, as a page load of `path` does, but does not render it yet. */
async function loadAppAt(path: string) {
  window.history.pushState({}, '', path);
  vi.resetModules();
  const arrival = new Promise<void>((resolve, reject) => {
    file = { requests: 0, arrive: resolve, fail: () => reject(new Error('file is gone')) };
  });
  arrival.catch(() => {}); // only the app's own handling of a failure counts
  vi.doMock('../../pages/RecentJobPostingsPage/RecentJobPostingsPage', async () => {
    file.requests += 1;
    await arrival;
    return { RecentJobPostingsPage: () => <p>Jobs page body</p> };
  });
  const { default: App } = await import('../../app/App');
  const { createTestStore } = await import('../../test/testUtils');
  const store = createTestStore();
  // The same nesting as main.tsx.
  return () =>
    render(
      <StrictMode>
        <ErrorBoundary>
          <Provider store={store}>
            <App />
          </Provider>
        </ErrorBoundary>
      </StrictMode>
    );
}

/** React measures its hold with `performance.now()`. Backwards, "300 ms later" never comes. */
function runClockBackwards() {
  let now = 1e9;
  vi.spyOn(performance, 'now').mockImplementation(() => (now -= 60_000));
}

const skeleton = () => screen.queryByRole('status', { name: 'Loading page…' });

beforeEach(() => {
  authState.isAuthenticated = false;
  window.localStorage.clear();
  const usersAnswer = new Promise<void>((resolve) => {
    answerUsers = resolve;
  });
  vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    if (input !== '/api/users') return Response.json({});
    await usersAnswer;
    return Response.json(RETURNING_USER);
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  window.history.pushState({}, '', '/');
});

describe('the jobs page, opened directly', () => {
  it(
    'shows as soon as its file is in, without waiting out the skeleton',
    async () => {
      const renderApp = await loadAppAt('/jobs');
      runClockBackwards();
      renderApp();
      expect(skeleton()).toBeInTheDocument();

      file.arrive();

      expect(await screen.findByText('Jobs page body')).toBeVisible();
      expect(skeleton()).not.toBeInTheDocument();
    },
    FULL_APP_RENDER_TIMEOUT_MS
  );

  it(
    'asks for its file before the app renders, and only once',
    async () => {
      const renderApp = await loadAppAt('/jobs');
      expect(file.requests).toBe(1);

      renderApp();
      file.arrive();

      expect(await screen.findByText('Jobs page body')).toBeVisible();
      expect(file.requests).toBe(1);
    },
    FULL_APP_RENDER_TIMEOUT_MS
  );

  it(
    'is not held either when its file came in during the onboarding hold',
    async () => {
      authState.isAuthenticated = true;
      const renderApp = await loadAppAt('/jobs');
      runClockBackwards();
      renderApp();
      file.arrive();
      expect(screen.getByRole('progressbar', { name: 'Loading' })).toBeInTheDocument();

      answerUsers();

      expect(await screen.findByText('Jobs page body')).toBeVisible();
    },
    FULL_APP_RENDER_TIMEOUT_MS
  );

  it.each([
    ['while the skeleton is up', false],
    ['before the app renders', true],
  ])(
    'ends at the error screen, reported once, when its file fails %s',
    async (_when, beforeRender) => {
      const unhandled = vi.fn();
      process.on('unhandledRejection', unhandled);
      const consoleError = vi.spyOn(console, 'error').mockImplementation(() => {});
      const renderApp = await loadAppAt('/jobs');
      if (beforeRender) {
        file.fail();
        await new Promise((resolve) => setTimeout(resolve));
      }
      renderApp();
      file.fail();

      expect(await screen.findByText('Something went wrong')).toBeVisible();
      const reports = consoleError.mock.calls.filter(
        ([message]) => message === 'Error caught by boundary:'
      );
      expect(reports).toHaveLength(1);
      expect(unhandled).not.toHaveBeenCalled();
      process.off('unhandledRejection', unhandled);
    },
    FULL_APP_RENDER_TIMEOUT_MS
  );
});

describe('the jobs page, reached from another page', () => {
  it(
    'is not downloaded until it is opened, and the old page stays until it is in',
    async () => {
      const renderApp = await loadAppAt('/why');
      renderApp();
      expect(await screen.findByText('Why page body')).toBeVisible();
      expect(file.requests).toBe(0);

      await userEvent.click(screen.getByText('Recent Job Postings'));
      await waitFor(() => expect(file.requests).toBe(1));
      expect(screen.getByText('Why page body')).toBeVisible();
      expect(skeleton()).not.toBeInTheDocument();

      file.arrive();

      expect(await screen.findByText('Jobs page body')).toBeVisible();
      expect(screen.queryByText('Why page body')).not.toBeInTheDocument();
    },
    FULL_APP_RENDER_TIMEOUT_MS
  );

  it(
    'is not downloaded by the landing page',
    async () => {
      const renderApp = await loadAppAt('/');
      renderApp();
      expect(await screen.findByText('Landing page body')).toBeVisible();
      expect(file.requests).toBe(0);
    },
    FULL_APP_RENDER_TIMEOUT_MS
  );
});
