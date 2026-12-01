import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '../../../test/testUtils';
import {
  DailyUpdatesToggle,
  DAILY_UPDATES_HELPER,
} from '../../../components/recent-jobs-page/DailyUpdatesToggle';
import { saveSucceeded } from '../../../features/defaultSearch/defaultSearchSlice';

/**
 * The switch is driven through the page's real network calls: `fetch` is the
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

const findSwitch = () => screen.findByRole('switch', { name: 'Daily job updates' });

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

describe('DailyUpdatesToggle', () => {
  it('renders nothing and asks for nothing when signed out', () => {
    authState.isAuthenticated = false;
    serve();

    renderWithProviders(<DailyUpdatesToggle />);

    expect(screen.queryByRole('switch')).not.toBeInTheDocument();
    expect(screen.queryByText(DAILY_UPDATES_HELPER)).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('shows the saved setting from the server, with the helper text', async () => {
    serve({ get: () => Promise.resolve(json(OFF)) });

    renderWithProviders(<DailyUpdatesToggle />);

    const toggle = await findSwitch();
    expect(toggle).not.toBeChecked();
    expect(toggle).toHaveAccessibleDescription(DAILY_UPDATES_HELPER);
    expect(screen.getByText(DAILY_UPDATES_HELPER)).toBeInTheDocument();
    const [, init] = prefsCalls('GET')[0];
    expect(new Headers((init as RequestInit).headers).get('Authorization')).toBe(
      'Bearer test-token'
    );
  });

  it('shows the switch on when the server says it is on', async () => {
    serve();

    renderWithProviders(<DailyUpdatesToggle />);

    expect(await findSwitch()).toBeChecked();
  });

  it('flips at once, before the save answers, and keeps the saved value', async () => {
    let answer: (r: Response) => void = () => {};
    serve({ put: () => new Promise<Response>((resolve) => (answer = resolve)) });
    renderWithProviders(<DailyUpdatesToggle />);
    const toggle = await findSwitch();

    await userEvent.click(toggle);

    // Still in flight, already off.
    expect(toggle).not.toBeChecked();
    const [, init] = prefsCalls('PUT')[0];
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({ dailyUpdatesEnabled: false });

    await act(async () => answer(json(OFF)));

    expect(toggle).not.toBeChecked();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(prefsCalls('PUT')).toHaveLength(1);
  });

  it('ignores a second click while a save is in flight', async () => {
    let answer: (r: Response) => void = () => {};
    serve({ put: () => new Promise<Response>((resolve) => (answer = resolve)) });
    renderWithProviders(<DailyUpdatesToggle />);
    const toggle = await findSwitch();

    await userEvent.click(toggle);
    await userEvent.click(toggle);

    expect(prefsCalls('PUT')).toHaveLength(1);
    expect(toggle).not.toBeChecked();
    await act(async () => answer(json(OFF)));
  });

  it('puts the switch back and says so when the save fails', async () => {
    serve({ put: () => Promise.resolve(json({ detail: 'boom' }, 500)) });
    renderWithProviders(<DailyUpdatesToggle />);
    const toggle = await findSwitch();

    await userEvent.click(toggle);

    expect(await screen.findByRole('alert')).toHaveTextContent(
      "Couldn't turn daily job updates off. Try again."
    );
    expect(toggle).toBeChecked();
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
    renderWithProviders(<DailyUpdatesToggle />);
    const toggle = await findSwitch();

    await userEvent.click(toggle);
    expect(await screen.findByRole('alert')).toHaveTextContent(
      "Couldn't turn daily job updates on. Try again."
    );
    expect(toggle).not.toBeChecked();

    fail = false;
    await userEvent.click(toggle);

    await waitFor(() => expect(toggle).toBeChecked());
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

    renderWithProviders(<DailyUpdatesToggle />);

    await findSwitch();
    expect(screen.getByText(line)).toBeInTheDocument();
  });

  it('says nothing more for a reason the reader cannot fix here', async () => {
    serve({ get: () => Promise.resolve(json({ ...ON, eligibleReason: 'inactive' })) });

    renderWithProviders(<DailyUpdatesToggle />);

    await findSwitch();
    expect(screen.queryByText(/to get it\./)).not.toBeInTheDocument();
  });

  it('drops the missing line while the switch is off', async () => {
    serve({
      get: () => Promise.resolve(json({ ...ON, eligibleReason: 'no_saved_filters' })),
      put: () =>
        Promise.resolve(
          json({ dailyUpdatesEnabled: false, verified: true, eligibleReason: 'daily_updates_off' })
        ),
    });
    renderWithProviders(<DailyUpdatesToggle />);
    const toggle = await findSwitch();
    expect(screen.getByText('Save a default search to get it.')).toBeInTheDocument();

    await userEvent.click(toggle);

    expect(screen.queryByText('Save a default search to get it.')).not.toBeInTheDocument();
  });

  it('reads the setting again after a default search is saved', async () => {
    let reason: string | null = 'no_saved_filters';
    serve({ get: () => Promise.resolve(json({ ...ON, eligibleReason: reason })) });
    const { store } = renderWithProviders(<DailyUpdatesToggle />);
    await findSwitch();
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
    renderWithProviders(<DailyUpdatesToggle />);

    expect(await screen.findByRole('alert')).toHaveTextContent("Couldn't load daily job updates.");
    expect(screen.queryByRole('switch')).not.toBeInTheDocument();

    fail = false;
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }));

    expect(await findSwitch()).toBeChecked();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
