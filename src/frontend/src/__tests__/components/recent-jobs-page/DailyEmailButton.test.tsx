import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { act, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { ThemeProvider } from '@mui/material/styles';
import { theme } from '../../../config/theme';
import { renderWithProviders } from '../../../test/testUtils';
import {
  DailyEmailButton,
  DAILY_EMAIL_OFF_LABEL,
  DAILY_EMAIL_ON_LABEL,
} from '../../../components/recent-jobs-page/DailyEmailButton';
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
  available?: boolean;
}

/** `available`: the backend's flag gate for this reader (flag on, or a test recipient). */
const ON: Prefs = {
  dailyUpdatesEnabled: true,
  verified: true,
  eligibleReason: null,
  available: true,
};
const OFF: Prefs = {
  dailyUpdatesEnabled: false,
  verified: true,
  eligibleReason: 'daily_updates_off',
  available: true,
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
        available: true,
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

// Found only once it is visible: while the setting loads it is hidden. Its name
// is its visible label, which is the state.
const findButton = () =>
  screen.findByRole('button', { name: /^(Email me new matches|Emailing you daily)$/ });
const expectOn = (button: HTMLElement) => expect(button).toHaveAccessibleName(DAILY_EMAIL_ON_LABEL);
const expectOff = (button: HTMLElement) =>
  expect(button).toHaveAccessibleName(DAILY_EMAIL_OFF_LABEL);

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

describe('DailyEmailButton', () => {
  it('renders nothing and asks for nothing when signed out', () => {
    authState.isAuthenticated = false;
    serve();

    renderWithProviders(<DailyEmailButton />);

    expect(screen.queryByRole('button', { hidden: true })).not.toBeInTheDocument();
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it('shows the saved setting from the server: off says what a click does', async () => {
    serve({ get: () => Promise.resolve(json(OFF)) });

    renderWithProviders(<DailyEmailButton />);

    const toggle = await findButton();
    expectOff(toggle);
    expect(toggle).toBeEnabled();
    const [, init] = prefsCalls('GET')[0];
    expect(new Headers((init as RequestInit).headers).get('Authorization')).toBe(
      'Bearer test-token'
    );
  });

  it('says it is emailing you when the server says it is on', async () => {
    serve();

    renderWithProviders(<DailyEmailButton />);

    expectOn(await findButton());
  });

  it('is outlined; on, its text and outline turn green, never a solid fill', async () => {
    serve();
    renderWithProviders(
      <ThemeProvider theme={theme}>
        <DailyEmailButton />
      </ThemeProvider>
    );
    const button = await findButton();

    expect(button).toHaveClass('MuiButton-outlined');
    // `success.dark` (#2e7d32) text and outline on a light wash: not the solid
    // green of "Default search saved" beside it.
    const onStyle = getComputedStyle(button);
    expect(onStyle.color).toBe('rgb(46, 125, 50)');
    expect(onStyle.borderColor).toBe('rgb(46, 125, 50)');
    expect(onStyle.backgroundColor).not.toBe('rgb(46, 125, 50)');

    await userEvent.click(button);

    await waitFor(() => expectOff(button));
    expect(button).toHaveClass('MuiButton-outlined');
    expect(getComputedStyle(button).color).not.toBe('rgb(46, 125, 50)');
  });

  it('tells a screen reader the new state after a click', async () => {
    serve();
    renderWithProviders(<DailyEmailButton />);
    const button = await findButton();
    expect(screen.getByRole('status')).toBeEmptyDOMElement();

    await userEvent.click(button);
    await waitFor(() => expectOff(button));
    expect(screen.getByRole('status')).toHaveTextContent('Daily email off');

    await userEvent.click(button);
    await waitFor(() => expectOn(button));
    expect(screen.getByRole('status')).toHaveTextContent('Daily email on');
  });

  it('is invisible (its space kept) until the setting loads', async () => {
    let answer: (r: Response) => void = () => {};
    serve({ get: () => new Promise<Response>((resolve) => (answer = resolve)) });

    renderWithProviders(<DailyEmailButton />);

    const hidden = screen.getByRole('button', { hidden: true });
    expect(hidden).toHaveAccessibleName('');
    expect(hidden).not.toBeVisible();
    expect(hidden).toBeDisabled();
    await waitFor(() => expect(prefsCalls('GET')).toHaveLength(1));
    await act(async () => answer(json(ON)));
    expect(await findButton()).toBeVisible();
  });

  it('flips at once, before the save answers, and keeps the saved value', async () => {
    let answer: (r: Response) => void = () => {};
    serve({ put: () => new Promise<Response>((resolve) => (answer = resolve)) });
    renderWithProviders(<DailyEmailButton />);
    const toggle = await findButton();

    await userEvent.click(toggle);

    // Still in flight, already off.
    expectOff(toggle);
    const [, init] = prefsCalls('PUT')[0];
    expect(JSON.parse(String((init as RequestInit).body))).toEqual({ dailyUpdatesEnabled: false });

    await act(async () => answer(json(OFF)));

    expectOff(toggle);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(prefsCalls('PUT')).toHaveLength(1);
  });

  it('ignores a second click while a save is in flight', async () => {
    let answer: (r: Response) => void = () => {};
    serve({ put: () => new Promise<Response>((resolve) => (answer = resolve)) });
    renderWithProviders(<DailyEmailButton />);
    const toggle = await findButton();

    await userEvent.click(toggle);
    await userEvent.click(toggle);

    expect(prefsCalls('PUT')).toHaveLength(1);
    expectOff(toggle);
    await act(async () => answer(json(OFF)));
  });

  it('puts the button back and says so when the save fails', async () => {
    serve({ put: () => Promise.resolve(json({ detail: 'boom' }, 500)) });
    renderWithProviders(<DailyEmailButton />);
    const toggle = await findButton();

    await userEvent.click(toggle);

    expect(await screen.findByRole('alert')).toHaveTextContent(
      "Couldn't turn the daily email off. Try again."
    );
    expectOn(toggle);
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
                available: true,
              })
        ),
    });
    renderWithProviders(<DailyEmailButton />);
    const toggle = await findButton();

    await userEvent.click(toggle);
    expect(await screen.findByRole('alert')).toHaveTextContent(
      "Couldn't turn the daily email on. Try again."
    );
    expectOff(toggle);

    fail = false;
    await userEvent.click(toggle);

    await waitFor(() => expectOn(toggle));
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

    renderWithProviders(<DailyEmailButton />);

    await findButton();
    expect(screen.getByText(line)).toBeInTheDocument();
  });

  it('says nothing more for a reason the reader cannot fix here', async () => {
    serve({ get: () => Promise.resolve(json({ ...ON, eligibleReason: 'inactive' })) });

    renderWithProviders(<DailyEmailButton />);

    await findButton();
    expect(screen.queryByText(/to get it\./)).not.toBeInTheDocument();
  });

  it('drops the missing line while the email is off', async () => {
    serve({
      get: () => Promise.resolve(json({ ...ON, eligibleReason: 'no_saved_filters' })),
      put: () => Promise.resolve(json({ ...OFF })),
    });
    renderWithProviders(<DailyEmailButton />);
    const toggle = await findButton();
    expect(screen.getByText('Save a default search to get it.')).toBeInTheDocument();

    await userEvent.click(toggle);

    expect(screen.queryByText('Save a default search to get it.')).not.toBeInTheDocument();
  });

  it('reads the setting again after a default search is saved', async () => {
    let reason: string | null = 'no_saved_filters';
    serve({ get: () => Promise.resolve(json({ ...ON, eligibleReason: reason })) });
    const { store } = renderWithProviders(<DailyEmailButton />);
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

  it('renders nothing when the setting cannot be loaded (the flag is unknown)', async () => {
    serve({ get: () => Promise.resolve(json({ detail: 'down' }, 503)) });
    renderWithProviders(<DailyEmailButton />);

    await waitFor(() => expect(prefsCalls('GET')).toHaveLength(1));
    await waitFor(() =>
      // No button at all, not even the invisible one held while it loads.
      expect(screen.queryByRole('button', { hidden: true })).not.toBeInTheDocument()
    );
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Retry' })).not.toBeInTheDocument();
  });
});

describe('DailyEmailButton behind the feature flag', () => {
  it.each([
    ['the flag leaves this reader out', { ...ON, available: false }],
    [
      'an older backend leaves `available` out',
      { dailyUpdatesEnabled: true, verified: true, eligibleReason: null },
    ],
  ])('renders nothing when %s', async (_why, body) => {
    serve({ get: () => Promise.resolve(json(body)) });
    renderWithProviders(<DailyEmailButton />);

    await waitFor(() => expect(prefsCalls('GET')).toHaveLength(1));
    await waitFor(() =>
      // No button at all, not even the invisible one held while it loads.
      expect(screen.queryByRole('button', { hidden: true })).not.toBeInTheDocument()
    );
  });

  it('shows the button to a reader it is available to', async () => {
    serve({ get: () => Promise.resolve(json(ON)) });
    renderWithProviders(<DailyEmailButton />);

    expectOn(await findButton());
  });
});
