import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ThemeProvider } from '@mui/material/styles';
import { theme } from '../../../config/theme';
import { renderWithProviders } from '../../../test/testUtils';
import { DailyMatchedJobsButton } from '../../../components/recent-jobs-page/DailyMatchedJobsButton';
import { saveSucceeded } from '../../../features/defaultSearch/defaultSearchSlice';

/**
 * The button is driven through the page's real network calls: `fetch` is the
 * seam, answering `GET`/`PUT /api/users/email-preferences` per test.
 */

const { authState, getToken } = vi.hoisted(() => ({
  authState: { isEnabled: true, isAuthenticated: true, isLoading: false },
  // Stable across renders, as the real `useAuth().getToken` is.
  getToken: async () => 'test-token',
}));

vi.mock('../../../features/auth/useAuth', async (importActual) => {
  const actual = await importActual<typeof import('../../../features/auth/useAuth')>();
  return {
    ...actual,
    useAuth: () => ({
      ...authState,
      user: undefined,
      login: vi.fn(),
      loginWithReturnTo: vi.fn(),
      signup: vi.fn(),
      logout: vi.fn(),
      getToken,
    }),
  };
});

const PREFS_URL = '/api/users/email-preferences';

interface Prefs {
  dailyUpdatesEnabled: boolean;
  verified: boolean;
  eligibleReason: string | null;
}

const ON: Prefs = { dailyUpdatesEnabled: true, verified: true, eligibleReason: null };
const OFF: Prefs = {
  dailyUpdatesEnabled: false,
  verified: true,
  eligibleReason: 'daily_updates_off',
};

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

let fetchMock: ReturnType<typeof vi.fn>;

/** Answers GETs with `get()` and PUTs with `put(body)`. */
function serve({
  get = () => Promise.resolve(json(ON)),
  put = (body: { dailyUpdatesEnabled: boolean }) =>
    Promise.resolve(
      json({
        dailyUpdatesEnabled: body.dailyUpdatesEnabled,
        verified: true,
        eligibleReason: body.dailyUpdatesEnabled ? null : 'daily_updates_off',
      })
    ),
}: {
  get?: () => Promise<Response>;
  put?: (body: { dailyUpdatesEnabled: boolean }) => Promise<Response>;
} = {}) {
  fetchMock.mockImplementation((url: string, init?: RequestInit) => {
    if (url !== PREFS_URL) throw new Error(`unexpected fetch ${url}`);
    if (init?.method === 'PUT') return put(JSON.parse(String(init.body)));
    return get();
  });
}

const prefsCalls = (method: 'GET' | 'PUT') =>
  fetchMock.mock.calls.filter(
    ([url, init]) =>
      url === PREFS_URL && ((init as RequestInit | undefined)?.method ?? 'GET') === method
  );

// Found only once it is visible: while the setting loads it is hidden.
const findButton = () => screen.findByRole('button', { name: 'Daily matched jobs' });

beforeEach(() => {
  authState.isEnabled = true;
  authState.isAuthenticated = true;
  authState.isLoading = false;
  fetchMock = vi.fn();
  vi.stubGlobal('fetch', fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('DailyMatchedJobsButton', () => {
  it('renders nothing and asks for nothing when signed out', () => {
    authState.isAuthenticated = false;
    serve();

    renderWithProviders(<DailyMatchedJobsButton />);

    expect(screen.queryByRole('button', { hidden: true })).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('shows the saved setting from the server: off is not pressed', async () => {
    serve({ get: () => Promise.resolve(json(OFF)) });

    renderWithProviders(<DailyMatchedJobsButton />);

    const toggle = await findButton();
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    expect(toggle).toBeEnabled();
    const [, init] = prefsCalls('GET')[0];
    expect(new Headers((init as RequestInit).headers).get('Authorization')).toBe(
      'Bearer test-token'
    );
  });

  it('shows the button pressed when the server says it is on', async () => {
    serve();

    renderWithProviders(<DailyMatchedJobsButton />);

    expect(await findButton()).toHaveAttribute('aria-pressed', 'true');
  });

  it("keeps one label; on is the save button's solid green, off its solid black", async () => {
    serve();
    renderWithProviders(
      <ThemeProvider theme={theme}>
        <DailyMatchedJobsButton />
      </ThemeProvider>
    );
    const button = await findButton();

    expect(button).toHaveClass('MuiButton-contained');
    // `success.dark`, the "Default search saved" green (white text on it passes AA).
    expect(getComputedStyle(button).backgroundColor).toBe('rgb(46, 125, 50)');

    await userEvent.click(button);

    await waitFor(() => expect(button).toHaveAttribute('aria-pressed', 'false'));
    expect(button).toHaveAccessibleName('Daily matched jobs');
    expect(getComputedStyle(button).backgroundColor).not.toBe('rgb(46, 125, 50)');
  });

  it('is invisible (its space kept) until the setting loads', async () => {
    let answer: (r: Response) => void = () => {};
    serve({ get: () => new Promise<Response>((resolve) => (answer = resolve)) });

    renderWithProviders(<DailyMatchedJobsButton />);

    const hidden = screen.getByRole('button', { hidden: true });
    expect(hidden).not.toBeVisible();
    expect(hidden).toBeDisabled();
    await waitFor(() => expect(prefsCalls('GET')).toHaveLength(1));
    await act(async () => answer(json(ON)));
    expect(await findButton()).toBeVisible();
  });

  it('flips at once, before the save answers, and keeps the saved value', async () => {
    let answer: (r: Response) => void = () => {};
    serve({ put: () => new Promise<Response>((resolve) => (answer = resolve)) });
    renderWithProviders(<DailyMatchedJobsButton />);
    const toggle = await findButton();

    await userEvent.click(toggle);

    // Still in flight, already off.
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    const [, init] = prefsCalls('PUT')[0];
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({ dailyUpdatesEnabled: false });

    await act(async () => answer(json(OFF)));

    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(prefsCalls('PUT')).toHaveLength(1);
  });

  it('ignores a second click while a save is in flight', async () => {
    let answer: (r: Response) => void = () => {};
    serve({ put: () => new Promise<Response>((resolve) => (answer = resolve)) });
    renderWithProviders(<DailyMatchedJobsButton />);
    const toggle = await findButton();

    await userEvent.click(toggle);
    await userEvent.click(toggle);

    expect(prefsCalls('PUT')).toHaveLength(1);
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    await act(async () => answer(json(OFF)));
  });

  it('puts the button back and says so when the save fails', async () => {
    serve({ put: () => Promise.resolve(json({ detail: 'boom' }, 500)) });
    renderWithProviders(<DailyMatchedJobsButton />);
    const toggle = await findButton();

    await userEvent.click(toggle);

    expect(await screen.findByRole('alert')).toHaveTextContent(
      "Couldn't turn daily matched jobs off. Try again."
    );
    expect(toggle).toHaveAttribute('aria-pressed', 'true');
  });

  it('turning it back on re-subscribes and clears an earlier error', async () => {
    let fail = true;
    serve({
      get: () => Promise.resolve(json(OFF)),
      put: (body) =>
        Promise.resolve(
          fail
            ? json({ detail: 'boom' }, 500)
            : json({
                dailyUpdatesEnabled: body.dailyUpdatesEnabled,
                verified: true,
                eligibleReason: null,
              })
        ),
    });
    renderWithProviders(<DailyMatchedJobsButton />);
    const toggle = await findButton();

    await userEvent.click(toggle);
    expect(await screen.findByRole('alert')).toHaveTextContent(
      "Couldn't turn daily matched jobs on. Try again."
    );
    expect(toggle).toHaveAttribute('aria-pressed', 'false');

    fail = false;
    await userEvent.click(toggle);

    await waitFor(() => expect(toggle).toHaveAttribute('aria-pressed', 'true'));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(JSON.parse(String((prefsCalls('PUT')[1][1] as RequestInit).body))).toEqual({
      dailyUpdatesEnabled: true,
    });
  });

  it.each([
    ['no_saved_filters', 'Save a default search to get it.'],
    ['email_not_verified', 'Verify your email to get it.'],
  ])('names what is missing when the reason is %s', async (reason, line) => {
    serve({ get: () => Promise.resolve(json({ ...ON, eligibleReason: reason })) });

    renderWithProviders(<DailyMatchedJobsButton />);

    await findButton();
    expect(screen.getByText(line)).toBeInTheDocument();
  });

  it('says nothing more for a reason the reader cannot fix here', async () => {
    serve({ get: () => Promise.resolve(json({ ...ON, eligibleReason: 'inactive' })) });

    renderWithProviders(<DailyMatchedJobsButton />);

    await findButton();
    expect(screen.queryByText(/to get it\./)).not.toBeInTheDocument();
  });

  it('drops the missing line while the email is off', async () => {
    serve({
      get: () => Promise.resolve(json({ ...ON, eligibleReason: 'no_saved_filters' })),
      put: () =>
        Promise.resolve(
          json({ dailyUpdatesEnabled: false, verified: true, eligibleReason: 'daily_updates_off' })
        ),
    });
    renderWithProviders(<DailyMatchedJobsButton />);
    const toggle = await findButton();
    expect(screen.getByText('Save a default search to get it.')).toBeInTheDocument();

    await userEvent.click(toggle);

    expect(screen.queryByText('Save a default search to get it.')).not.toBeInTheDocument();
  });

  it('reads the setting again after a default search is saved', async () => {
    let reason: string | null = 'no_saved_filters';
    serve({ get: () => Promise.resolve(json({ ...ON, eligibleReason: reason })) });
    const { store } = renderWithProviders(<DailyMatchedJobsButton />);
    await findButton();
    expect(screen.getByText('Save a default search to get it.')).toBeInTheDocument();

    reason = null;
    act(() => {
      store.dispatch(saveSucceeded('saved-search-key'));
    });

    await waitFor(() =>
      expect(screen.queryByText('Save a default search to get it.')).not.toBeInTheDocument()
    );
    expect(prefsCalls('GET')).toHaveLength(2);
  });

  it('says so with a retry when the setting cannot be loaded', async () => {
    let fail = true;
    serve({
      get: () => Promise.resolve(fail ? json({ detail: 'down' }, 503) : json(ON)),
    });
    renderWithProviders(<DailyMatchedJobsButton />);

    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't load daily matched jobs.");
    expect(screen.queryByRole('button', { name: 'Daily matched jobs' })).not.toBeInTheDocument();

    fail = false;
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }));

    expect(await findButton()).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
