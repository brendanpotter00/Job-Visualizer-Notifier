import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import type { ReactNode } from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Provider } from 'react-redux';
import { configureStore } from '@reduxjs/toolkit';
import { adminApi } from '../../../features/admin/adminApi';
import { AdminUsersPage } from '../../../pages/AdminUsersPage/AdminUsersPage';

/**
 * The "Email clicks" section of Admin · Users, driven through the page and the
 * real `getEmailDigestStats` endpoint; `fetch` is the seam.
 */

// Node's `Request` needs absolute URLs; RTK Query passes relative ones.
const OriginalRequest = globalThis.Request;
class TestRequest extends OriginalRequest {
  constructor(input: RequestInfo | URL, init?: RequestInit) {
    if (typeof input === 'string' && input.startsWith('/')) {
      super(`http://localhost${input}`, init);
    } else {
      super(input, init);
    }
  }
}
globalThis.Request = TestRequest as unknown as typeof Request;

vi.mock('../../../features/auth/useCurrentUser', () => ({
  useCurrentUser: () => ({
    user: { id: 'caller-id', isAdmin: true },
    setUser: vi.fn(),
    loading: false,
    error: null,
    reload: vi.fn(),
  }),
}));

/** What the clicks chart was handed on its last render, and which lines it drew. */
const chart = vi.hoisted(() => ({
  data: null as unknown[] | null,
  lines: [] as { dataKey: string; name: string }[],
}));

// jsdom cannot measure Recharts; the line chart is stubbed so its series can be read.
vi.mock('recharts', () => ({
  AreaChart: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  Area: () => null,
  BarChart: ({ children }: { children: ReactNode }) => <div>{children}</div>,
  Bar: () => null,
  LineChart: ({ data, children }: { data: unknown[]; children: ReactNode }) => {
    chart.data = data;
    chart.lines = [];
    return <div data-testid="email-clicks-chart">{children}</div>;
  },
  Line: ({ dataKey, name }: { dataKey: string; name: string }) => {
    chart.lines.push({ dataKey, name });
    return null;
  },
  XAxis: () => null,
  YAxis: () => null,
  CartesianGrid: () => null,
  Tooltip: () => null,
  Legend: () => null,
  ResponsiveContainer: ({ children }: { children: ReactNode }) => <div>{children}</div>,
}));

function json(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

const STATS_BODY = {
  totalUsers: 2,
  firstSignupAt: '2026-01-01T00:00:00Z',
  latestSignupAt: '2026-02-01T00:00:00Z',
  byProvider: { google: 2 },
};

const USERS_BODY = {
  users: [
    {
      id: 'u1',
      email: 'roster@example.com',
      displayName: 'Roster User',
      signupProvider: 'google',
      createdAt: '2026-01-01T00:00:00Z',
      visitCount: 3,
      lastVisitAt: '2026-11-30T00:00:00Z',
      isAdmin: false,
    },
  ],
};

const EMAIL_BODY = {
  days: 30,
  daily: [
    { date: '2026-11-28', sends: 3, clicks: 1, uniqueClickers: 1 },
    { date: '2026-11-29', sends: 0, clicks: 0, uniqueClickers: 0 },
    { date: '2026-11-30', sends: 5, clicks: 4, uniqueClickers: 2 },
  ],
  topUsers: [
    {
      userId: 'u-alice',
      email: 'alice@example.com',
      displayName: 'Alice',
      clicks: 3,
      sends: 4,
      lastClickAt: '2026-11-30T18:00:00Z',
    },
    {
      userId: 'u-bob',
      email: 'bob@example.com',
      displayName: null,
      clicks: 2,
      sends: 4,
      lastClickAt: null,
    },
  ],
  totals: { sends: 8, clicks: 5, uniqueClickers: 2, clicksAll: 7 },
};

let emailReply: () => Promise<Response>;
const emailUrls: string[] = [];

beforeEach(() => {
  chart.data = null;
  chart.lines = [];
  emailUrls.length = 0;
  emailReply = () => Promise.resolve(json(EMAIL_BODY));
  global.fetch = vi.fn((input: RequestInfo | URL) => {
    const url = input instanceof Request ? input.url : String(input);
    if (url.includes('/api/admin/email-digest/')) {
      emailUrls.push(url);
      return emailReply();
    }
    if (url.includes('/api/admin/users/stats')) return Promise.resolve(json(STATS_BODY));
    return Promise.resolve(json(USERS_BODY));
  }) as unknown as typeof fetch;
});

afterEach(() => {
  vi.restoreAllMocks();
});

function renderPage() {
  const store = configureStore({
    reducer: { [adminApi.reducerPath]: adminApi.reducer },
    middleware: (getDefaultMiddleware) =>
      getDefaultMiddleware({
        thunk: { extraArgument: { getTokenOrNull: () => Promise.resolve('test-token') } },
      }).concat(adminApi.middleware),
  });
  return render(
    <Provider store={store}>
      <AdminUsersPage />
    </Provider>
  );
}

/** The section's Paper, found from its heading. */
async function findSection() {
  const heading = await screen.findByRole('heading', { name: 'Email clicks' });
  return heading.parentElement as HTMLElement;
}

describe('AdminUsersPage — Email clicks', () => {
  it('asks for the last 30 days', async () => {
    renderPage();
    await findSection();

    expect(emailUrls).toHaveLength(1);
    expect(new URL(emailUrls[0]).pathname).toBe('/api/admin/email-digest/stats');
    expect(new URL(emailUrls[0]).searchParams.get('days')).toBe('30');
  });

  it('charts clicks per day with sends as a second line, oldest day first', async () => {
    renderPage();
    const section = await findSection();

    expect(within(section).getByTestId('email-clicks-chart')).toBeInTheDocument();
    expect(chart.lines).toEqual([
      { dataKey: 'clicks', name: 'Clicks' },
      { dataKey: 'sends', name: 'Emails sent' },
    ]);
    expect(
      (chart.data as { label: string; clicks: number; sends: number }[]).map(
        ({ label, clicks, sends }) => ({ label, clicks, sends })
      )
    ).toEqual([
      { label: 'Nov 28', clicks: 1, sends: 3 },
      { label: 'Nov 29', clicks: 0, sends: 0 },
      { label: 'Nov 30', clicks: 4, sends: 5 },
    ]);
  });

  it('sums up the window, naming the scanner clicks it leaves out', async () => {
    renderPage();
    const section = await findSection();

    expect(
      within(section).getByText(
        'Last 30 days: 5 clicks from 2 people on 8 emails. Not counted: 2 clicks from link scanners.'
      )
    ).toBeInTheDocument();
  });

  it('lists the top clickers by name, or by email when they have no name', async () => {
    renderPage();
    const section = await findSection();

    const table = within(section).getByRole('table', { name: 'Top clickers' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(2);

    const alice = within(rows[0]).getAllByRole('cell');
    expect(alice.map((c) => c.textContent)).toEqual([
      'Alice',
      '3',
      '4',
      expect.stringMatching(/^Nov 30, /),
    ]);
    const bob = within(rows[1]).getAllByRole('cell');
    expect(bob.map((c) => c.textContent)).toEqual(['bob@example.com', '2', '4', '—']);
  });

  it('says so when nobody clicked', async () => {
    emailReply = () =>
      Promise.resolve(
        json({
          ...EMAIL_BODY,
          topUsers: [],
          totals: { sends: 8, clicks: 0, uniqueClickers: 0, clicksAll: 0 },
        })
      );
    renderPage();
    const section = await findSection();

    expect(within(section).getByText('No clicks in the last 30 days')).toBeInTheDocument();
    expect(
      within(section).getByText('Last 30 days: 0 clicks from 0 people on 8 emails.')
    ).toBeInTheDocument();
  });

  it('shows its own skeleton while loading, with the rest of the page already up', async () => {
    emailReply = () => new Promise<Response>(() => {});
    renderPage();

    await screen.findByRole('heading', { name: /admin · users/i });
    expect(await screen.findByText('roster@example.com')).toBeInTheDocument();
    const loading = screen.getByRole('status', { name: 'Loading email clicks…' });
    expect(within(loading).getByText('Email clicks')).toBeInTheDocument();
    expect(within(loading).getByRole('columnheader', { name: 'Last click' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Email clicks' })).not.toBeInTheDocument();
  });

  it('shows an inline error under its title, keeps the page, and retries on its own', async () => {
    emailReply = () => Promise.resolve(json({ detail: 'digest stats down' }, 500));
    renderPage();

    const section = await findSection();
    expect(await within(section).findByText('digest stats down')).toBeInTheDocument();
    // The rest of the page is unaffected.
    expect(screen.getByText(/total users/i)).toBeInTheDocument();
    expect(screen.getByText('roster@example.com')).toBeInTheDocument();

    const callsBefore = emailUrls.length;
    emailReply = () => Promise.resolve(json(EMAIL_BODY));
    await userEvent.click(within(section).getByRole('button', { name: /retry/i }));

    await waitFor(() =>
      expect(screen.getByRole('table', { name: 'Top clickers' })).toBeInTheDocument()
    );
    expect(emailUrls.length).toBe(callsBefore + 1);
    expect(screen.queryByText('digest stats down')).not.toBeInTheDocument();
  });

  it('treats a wrong-shaped answer as an error, not an empty chart', async () => {
    // RTK Query logs the thrown guard; the test is about what the page shows.
    vi.spyOn(console, 'error').mockImplementation(() => {});
    emailReply = () => Promise.resolve(json({ days: 30 }));
    renderPage();

    const section = await findSection();
    expect(await within(section).findByText(/daily must be an array/)).toBeInTheDocument();
    expect(within(section).queryByTestId('email-clicks-chart')).not.toBeInTheDocument();
  });
});
