import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Provider } from 'react-redux';
import { configureStore } from '@reduxjs/toolkit';
import { adminApi } from '../../../features/admin/adminApi';
import { jobsApi } from '../../../features/jobs/jobsApi';
import { AdminEnrichmentPage } from '../../../pages/AdminEnrichmentPage/AdminEnrichmentPage';
import { useIsMobile } from '../../../hooks/useIsMobile';

// Phones get a stacked list instead of the table; flipped per test below.
vi.mock('../../../hooks/useIsMobile');

// Node's built-in `Request` requires absolute URLs; RTK Query passes relative
// URLs. Shim the global to resolve them against a test origin — same approach
// as AdminLocationNormalizationPage.test.tsx.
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

function makeStore() {
  return configureStore({
    reducer: {
      [adminApi.reducerPath]: adminApi.reducer,
      [jobsApi.reducerPath]: jobsApi.reducer,
    },
    middleware: (getDefaultMiddleware) =>
      getDefaultMiddleware({
        thunk: {
          extraArgument: { getTokenOrNull: () => Promise.resolve('test-token') },
        },
      })
        .concat(adminApi.middleware)
        .concat(jobsApi.middleware),
  });
}

function renderPage() {
  return render(
    <Provider store={makeStore()}>
      <AdminEnrichmentPage />
    </Provider>
  );
}

/** Role queries scoped to the open Correct dialog (the table behind it is big). */
function inDialog() {
  return within(screen.getByRole('dialog'));
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json' },
  });
}

const SUMMARY_BODY = {
  openTotal: 51604,
  labelled: 10605,
  lowConfidence: 2988,
  threshold: 0.7,
  categories: [
    {
      slug: 'business_ops',
      labelled: 4383,
      lowConfidence: 1266,
      subcategories: [
        { slug: 'sales', labelled: 1856, lowConfidence: 601 },
        { slug: 'accounting', labelled: 402, lowConfidence: 155 },
      ],
      noSubcategory: { labelled: 1033, lowConfidence: 556 },
    },
    {
      slug: 'software_engineering',
      labelled: 3049,
      lowConfidence: 642,
      subcategories: [{ slug: 'backend', labelled: 900, lowConfidence: 80 }],
      noSubcategory: { labelled: 300, lowConfidence: 200 },
    },
    { slug: 'growth', labelled: 234, lowConfidence: 62, subcategories: [], noSubcategory: null },
    {
      slug: 'product_manager',
      labelled: 301,
      lowConfidence: 130,
      subcategories: [],
      noSubcategory: null,
    },
  ],
};

const GROWTH_ROW = {
  sourceId: 'greenhouse_api',
  jobListingId: 'j-1',
  title: 'Growth Marketing Lead',
  company: 'acme',
  url: 'https://example.com/j-1',
  category: 'growth',
  level: 'mid',
  subcategories: null,
  subcategoryConfidence: null,
  tags: ['sql', 'ab-testing'],
  classifyConfidence: 0.31,
  categoryConfidence: 0.98,
  levelConfidence: 0.31,
  classifyReasoning: 'decider r3: category growth 0.98; level mid 0.31; subcategories none',
  enrichedAt: '2026-11-29T03:00:00Z',
  shownSubcategory: null,
  shownSubcategoryConfidence: null,
  humanCorrectedAt: null,
  firstSeenAt: '2026-11-12T16:10:31Z',
};

// Both probabilities are high but the score is 0.5: the job had no description,
// so the labeller capped it. New labels are capped only when the title states no
// level; stored ones like this keep the old cap.
const SWE_ROW = {
  sourceId: 'greenhouse_api',
  jobListingId: 'j-2',
  title: 'Senior Platform Engineer',
  company: 'acme',
  url: 'https://example.com/j-2',
  category: 'software_engineering',
  level: 'senior',
  subcategories: ['backend', 'full_stack'],
  subcategoryConfidence: 0.8,
  tags: [],
  classifyConfidence: 0.5,
  categoryConfidence: 0.97,
  levelConfidence: 0.93,
  classifyReasoning:
    'decider r3: category software_engineering 0.97; level senior 0.93; subcategories backend 0.80, full_stack 0.40',
  enrichedAt: '2026-11-29T03:00:00Z',
  shownSubcategory: 'backend',
  shownSubcategoryConfidence: 0.8,
  humanCorrectedAt: null,
  firstSeenAt: '2026-11-20T00:00:00Z',
};

const JOBS_BODY = { rows: [GROWTH_ROW, SWE_ROW], total: 2, limit: 25, offset: 0, threshold: 0.7 };

const FACETS_BODY = {
  categories: [
    { slug: 'software_engineering', label: 'Software Engineering', sortOrder: 0, parentSlug: null },
    { slug: 'growth', label: 'Growth', sortOrder: 4, parentSlug: null },
  ],
  levels: [
    { slug: 'new_grad', label: 'New Grad', sortOrder: 0, parentSlug: 'entry' },
    { slug: 'entry', label: 'Entry', sortOrder: 1, parentSlug: null },
    { slug: 'mid', label: 'Mid', sortOrder: 2, parentSlug: null },
  ],
  subcategories: [
    { slug: 'backend', label: 'Backend', sortOrder: 1, parentSlug: 'software_engineering' },
    { slug: 'frontend', label: 'Frontend', sortOrder: 6, parentSlug: 'software_engineering' },
    { slug: 'full_stack', label: 'Full Stack', sortOrder: 7, parentSlug: 'software_engineering' },
  ],
};

function urlOf(input: unknown): string {
  return input instanceof Request ? input.url : String(input);
}

function routedFetch(
  overrides: {
    summary?: unknown;
    summaryStatus?: number;
    jobs?: unknown;
    reenrichStatus?: number;
    facets?: unknown;
  } = {}
) {
  return (input: unknown) => {
    const url = urlOf(input);
    if (url.includes('/reenrich')) {
      const status = overrides.reenrichStatus ?? 200;
      return Promise.resolve(
        status >= 400
          ? jsonResponse({ detail: 'Re-enrich failed on the backend' }, status)
          : jsonResponse({})
      );
    }
    if (url.includes('/correct')) {
      return Promise.resolve(jsonResponse({}));
    }
    if (url.includes('/enrichment/summary')) {
      const status = overrides.summaryStatus ?? 200;
      return Promise.resolve(
        status >= 400
          ? jsonResponse({ detail: 'Summary query failed' }, status)
          : jsonResponse(overrides.summary ?? SUMMARY_BODY)
      );
    }
    if (isJobsList(url)) {
      return Promise.resolve(jsonResponse(overrides.jobs ?? JOBS_BODY));
    }
    if (url.includes('/jobs/facets')) {
      return Promise.resolve(jsonResponse(overrides.facets ?? FACETS_BODY));
    }
    return Promise.resolve(jsonResponse({}));
  };
}

/** The jobs LIST (`/enrichment/jobs?…`), not a job's correct/reenrich POST. */
function isJobsList(url: string): boolean {
  return new URL(url, 'http://localhost').pathname === '/api/admin/enrichment/jobs';
}

function jobsCalls(fetchMock: ReturnType<typeof vi.fn>): URL[] {
  return fetchMock.mock.calls
    .map((c) => urlOf(c[0]))
    .filter(isJobsList)
    .map((u) => new URL(u, 'http://localhost'));
}

function lastJobsCall(fetchMock: ReturnType<typeof vi.fn>): URL {
  const calls = jobsCalls(fetchMock);
  return calls[calls.length - 1];
}

describe('AdminEnrichmentPage', () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    vi.mocked(useIsMobile).mockReturnValue(false);
    fetchMock = vi.fn(routedFetch());
    global.fetch = fetchMock as unknown as typeof fetch;
  });

  afterEach(() => {
    vi.clearAllMocks();
  });

  it('renders one page skeleton while the counts are pending', () => {
    fetchMock.mockImplementation((input: unknown) =>
      urlOf(input).includes('/enrichment/summary') ? new Promise(() => {}) : routedFetch()(input)
    );
    renderPage();

    expect(screen.getByRole('status', { name: 'Loading enrichment…' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 1 })).not.toBeInTheDocument();
  });

  it('shows how many open jobs the current model has labelled', async () => {
    renderPage();

    expect(
      await screen.findByRole('heading', { level: 1, name: 'Admin · Enrichment' })
    ).toBeInTheDocument();
    expect(screen.getByRole('region', { name: '10,605' })).toBeInTheDocument();
    expect(
      screen.getByText('of 51,604 open jobs are labelled by the current model.')
    ).toBeInTheDocument();
  });

  it('lists every category with its labelled and low-confidence counts', async () => {
    renderPage();

    const group = await screen.findByRole('group', { name: 'Filter the list by category' });
    const all = within(group).getByRole('button', { name: /All categories/ });
    expect(all).toHaveAttribute('aria-pressed', 'true');
    expect(all).toHaveTextContent('2,988');

    const ops = within(group).getByRole('button', { name: /Business Ops/ });
    expect(ops).toHaveAttribute('aria-pressed', 'false');
    expect(ops).toHaveTextContent('4,383');
    expect(ops).toHaveTextContent('1,266');
  });

  it('has no warning banners', async () => {
    renderPage();
    await screen.findByText('Growth Marketing Lead');

    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('filters the list when a category is picked, starting from page 1', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText('Growth Marketing Lead');

    const group = screen.getByRole('group', { name: 'Filter the list by category' });
    await user.click(within(group).getByRole('button', { name: /Growth/ }));

    await waitFor(() => {
      const last = lastJobsCall(fetchMock);
      expect(last.searchParams.get('category')).toBe('growth');
      expect(last.searchParams.get('offset')).toBe('0');
    });
    expect(within(group).getByRole('button', { name: /Growth/ })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
    expect(screen.getByText('234 in Growth, least sure first.')).toBeInTheDocument();
  });

  it('lists every labelled job by default: all categories, switch off, least sure first', async () => {
    renderPage();
    await screen.findByText('Growth Marketing Lead');

    const first = jobsCalls(fetchMock)[0];
    expect(Object.fromEntries(first.searchParams)).toEqual({
      limit: '25',
      offset: '0',
      lowOnly: 'false',
      sort: 'score',
      dir: 'asc',
    });
    expect(screen.getByRole('switch', { name: 'Below 0.7 only' })).not.toBeChecked();
    expect(screen.getByText('10,605 in all categories, least sure first.')).toBeInTheDocument();
  });

  // ── Drill-down ───────────────────────────────────────────────────────────

  it('opens a category’s subcategories, with a "No subcategory" row, under it', async () => {
    const user = userEvent.setup();
    renderPage();
    const group = await screen.findByRole('group', { name: 'Filter the list by category' });
    const ops = within(group).getByRole('button', { name: /^Business Ops/ });
    expect(ops).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('group', { name: 'Business Ops subcategories' })).toBeNull();

    await user.click(ops);

    expect(ops).toHaveAttribute('aria-expanded', 'true');
    const subs = screen.getByRole('group', { name: 'Business Ops subcategories' });
    const rows = within(subs).getAllByRole('button');
    expect(rows.map((r) => r.textContent)).toEqual([
      'Sales1,856601',
      'Accounting402155',
      'No subcategory1,033556',
    ]);
    for (const row of rows) expect(row).toHaveAttribute('aria-pressed', 'false');
  });

  it('does not expand a category that has no subcategories', async () => {
    const user = userEvent.setup();
    renderPage();
    const group = await screen.findByRole('group', { name: 'Filter the list by category' });
    const pm = within(group).getByRole('button', { name: /Product Manager/ });
    expect(pm).not.toHaveAttribute('aria-expanded');

    await user.click(pm);

    expect(pm).toHaveAttribute('aria-pressed', 'true');
    expect(screen.queryByRole('group', { name: /subcategories$/ })).toBeNull();
  });

  it('picking a subcategory lists its jobs from page 1 and keeps the group open', async () => {
    const user = userEvent.setup();
    renderPage();
    const group = await screen.findByRole('group', { name: 'Filter the list by category' });
    await user.click(within(group).getByRole('button', { name: /^Business Ops/ }));
    const subs = screen.getByRole('group', { name: 'Business Ops subcategories' });
    const accounting = within(subs).getByRole('button', { name: /^Accounting/ });

    await user.click(accounting);

    await waitFor(() => {
      const last = lastJobsCall(fetchMock);
      expect(last.searchParams.get('category')).toBe('business_ops');
      expect(last.searchParams.get('subcategory')).toBe('accounting');
      expect(last.searchParams.has('noSubcategory')).toBe(false);
      expect(last.searchParams.get('offset')).toBe('0');
    });
    expect(accounting).toHaveAttribute('aria-pressed', 'true');
    expect(within(group).getByRole('button', { name: /^Business Ops/ })).toHaveAttribute(
      'aria-pressed',
      'false'
    );
    expect(
      screen.getByText('402 in Business Ops · Accounting, least sure first.')
    ).toBeInTheDocument();
  });

  it('the "No subcategory" row asks for the category’s jobs without one', async () => {
    const user = userEvent.setup();
    renderPage();
    const group = await screen.findByRole('group', { name: 'Filter the list by category' });
    await user.click(within(group).getByRole('button', { name: /^Business Ops/ }));
    await user.click(
      within(screen.getByRole('group', { name: 'Business Ops subcategories' })).getByRole(
        'button',
        { name: /No subcategory/ }
      )
    );

    await waitFor(() => {
      const last = lastJobsCall(fetchMock);
      expect(last.searchParams.get('category')).toBe('business_ops');
      expect(last.searchParams.get('noSubcategory')).toBe('true');
      expect(last.searchParams.has('subcategory')).toBe(false);
    });
    expect(
      screen.getByText('1,033 in Business Ops with no subcategory, least sure first.')
    ).toBeInTheDocument();
  });

  it('closes the group when another category is picked', async () => {
    const user = userEvent.setup();
    renderPage();
    const group = await screen.findByRole('group', { name: 'Filter the list by category' });
    await user.click(within(group).getByRole('button', { name: /^Business Ops/ }));
    expect(screen.getByRole('group', { name: 'Business Ops subcategories' })).toBeInTheDocument();

    await user.click(within(group).getByRole('button', { name: /^Software Engineering/ }));

    await waitFor(() =>
      expect(screen.queryByRole('group', { name: 'Business Ops subcategories' })).toBeNull()
    );
    expect(
      screen.getByRole('group', { name: 'Software Engineering subcategories' })
    ).toBeInTheDocument();
  });

  // ── Switch and sort ──────────────────────────────────────────────────────

  it('the "Below 0.7 only" switch narrows to low-confidence rows from page 1', async () => {
    const user = userEvent.setup();
    renderPage();
    const group = await screen.findByRole('group', { name: 'Filter the list by category' });
    await user.click(within(group).getByRole('button', { name: /^Business Ops/ }));
    await user.click(
      within(screen.getByRole('group', { name: 'Business Ops subcategories' })).getByRole(
        'button',
        { name: /^Accounting/ }
      )
    );

    await user.click(screen.getByRole('switch', { name: 'Below 0.7 only' }));

    await waitFor(() => {
      const last = lastJobsCall(fetchMock);
      expect(last.searchParams.get('lowOnly')).toBe('true');
      expect(last.searchParams.get('subcategory')).toBe('accounting');
      expect(last.searchParams.get('offset')).toBe('0');
    });
    expect(
      screen.getByText('155 below 0.7 in Business Ops · Accounting, least sure first.')
    ).toBeInTheDocument();
  });

  it.each([
    ['Score', { sort: 'score', dir: 'desc' }, 'most sure first'],
    ['Subcategory', { sort: 'subcategory', dir: 'asc' }, 'subcategory least sure first'],
    ['Posted', { sort: 'posted', dir: 'desc' }, 'newest posted first'],
  ])('clicking the %s header sorts by it', async (header, expected, phrase) => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText('Growth Marketing Lead');

    await user.click(screen.getByRole('button', { name: header }));

    await waitFor(() => {
      const last = lastJobsCall(fetchMock);
      expect(last.searchParams.get('sort')).toBe(expected.sort);
      expect(last.searchParams.get('dir')).toBe(expected.dir);
    });
    expect(screen.getByRole('columnheader', { name: header })).toHaveAttribute(
      'aria-sort',
      expected.dir === 'asc' ? 'ascending' : 'descending'
    );
    expect(screen.getByText(`10,605 in all categories, ${phrase}.`)).toBeInTheDocument();
  });

  it('a second click on the sorted header flips its direction', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText('Growth Marketing Lead');

    await user.click(screen.getByRole('button', { name: 'Posted' }));
    await screen.findByText(/newest posted first/);
    await user.click(screen.getByRole('button', { name: 'Posted' }));

    await waitFor(() => expect(lastJobsCall(fetchMock).searchParams.get('dir')).toBe('asc'));
    expect(screen.getByText(/oldest posted first/)).toBeInTheDocument();
  });

  it('changing the sort goes back to page 1, and the sort survives a new selection', async () => {
    const user = userEvent.setup();
    fetchMock.mockImplementation(routedFetch({ jobs: { ...JOBS_BODY, total: 60 } }));
    renderPage();
    await screen.findByText('Growth Marketing Lead');

    await user.click(screen.getByRole('button', { name: /next page/i }));
    await waitFor(() => expect(lastJobsCall(fetchMock).searchParams.get('offset')).toBe('25'));

    await user.click(screen.getByRole('button', { name: 'Posted' }));
    await waitFor(() => {
      const last = lastJobsCall(fetchMock);
      expect(last.searchParams.get('sort')).toBe('posted');
      expect(last.searchParams.get('offset')).toBe('0');
    });

    const group = screen.getByRole('group', { name: 'Filter the list by category' });
    await user.click(within(group).getByRole('button', { name: /Growth/ }));
    await waitFor(() => {
      const last = lastJobsCall(fetchMock);
      expect(last.searchParams.get('category')).toBe('growth');
      expect(last.searchParams.get('sort')).toBe('posted');
      expect(last.searchParams.get('dir')).toBe('desc');
    });
  });

  it('shows the subcategory with its own confidence, and the posted date', async () => {
    renderPage();

    const sweRow = (await screen.findByText('Senior Platform Engineer')).closest('tr')!;
    const cells = within(sweRow).getAllByRole('cell');
    expect(cells[3]).toHaveTextContent('Backend0.80');
    expect(cells[4]).toHaveTextContent('Nov 20, 2026');

    const growthRow = screen.getByText('Growth Marketing Lead').closest('tr')!;
    expect(within(growthRow).getAllByRole('cell')[3]).toHaveTextContent('—');
  });

  it('says when a row was corrected by hand', async () => {
    fetchMock.mockImplementation(
      routedFetch({
        jobs: {
          ...JOBS_BODY,
          rows: [{ ...GROWTH_ROW, humanCorrectedAt: '2026-11-28T10:00:00Z' }],
          total: 1,
        },
      })
    );
    renderPage();

    expect(await screen.findByText(/acme, corrected by hand/)).toBeInTheDocument();
  });

  it('shows each label with its probability, and flags a title-only label', async () => {
    renderPage();

    const growthRow = (await screen.findByText('Growth Marketing Lead')).closest('tr')!;
    expect(within(growthRow).getByText('0.31', { selector: 'td' })).toBeInTheDocument();
    expect(within(growthRow).getByText('Mid')).toBeInTheDocument();
    expect(within(growthRow).getByText('0.98')).toBeInTheDocument();
    expect(within(growthRow).queryByText(/labelled from the title/)).not.toBeInTheDocument();

    const sweRow = screen.getByText('Senior Platform Engineer').closest('tr')!;
    expect(
      within(sweRow).getByText(/no description \(labelled from the title\)/)
    ).toBeInTheDocument();
  });

  it('says so when a selection has no jobs, with or without the switch', async () => {
    const user = userEvent.setup();
    fetchMock.mockImplementation(
      routedFetch({ jobs: { rows: [], total: 0, limit: 25, offset: 0, threshold: 0.7 } })
    );
    renderPage();

    expect(await screen.findByText('No labelled jobs.')).toBeInTheDocument();
    await user.click(screen.getByRole('switch', { name: 'Below 0.7 only' }));
    expect(await screen.findByText('No labels below 0.7.')).toBeInTheDocument();
    const group = screen.getByRole('group', { name: 'Filter the list by category' });
    await user.click(within(group).getByRole('button', { name: /Growth/ }));
    expect(await screen.findByText('No labels below 0.7 in Growth.')).toBeInTheDocument();
  });

  it('shows a retryable error when the counts fail to load', async () => {
    fetchMock.mockImplementation(routedFetch({ summaryStatus: 500 }));
    renderPage();

    expect(await screen.findByText(/Summary query failed/)).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /retry/i })).toBeInTheDocument();
  });

  it('Re-label POSTs the job back to the labeller and confirms it', async () => {
    const user = userEvent.setup();
    renderPage();

    const row = (await screen.findByText('Growth Marketing Lead')).closest('tr')!;
    await user.click(within(row).getByRole('button', { name: 'Re-label' }));

    await waitFor(() => {
      const call = fetchMock.mock.calls.find((c) => {
        const req = c[0];
        return (
          req instanceof Request &&
          req.url.endsWith('/api/admin/enrichment/jobs/greenhouse_api/j-1/reenrich') &&
          req.method === 'POST'
        );
      });
      expect(call).toBeDefined();
    });
    expect(await screen.findByText(/back to the labeller/)).toBeInTheDocument();
  });

  it('surfaces a failed Re-label instead of failing silently', async () => {
    const user = userEvent.setup();
    fetchMock.mockImplementation(routedFetch({ reenrichStatus: 500 }));
    renderPage();

    const row = (await screen.findByText('Growth Marketing Lead')).closest('tr')!;
    await user.click(within(row).getByRole('button', { name: 'Re-label' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent(/Re-enrich failed on the backend/);
  });

  it('steps back a page when fixing the last row on the last page empties it', async () => {
    const user = userEvent.setup();
    let relabelled = false;
    fetchMock.mockImplementation((input: unknown) => {
      const url = urlOf(input);
      if (url.includes('/reenrich')) {
        relabelled = true;
        return Promise.resolve(jsonResponse({}));
      }
      if (isJobsList(url)) {
        const offset = new URL(url, 'http://localhost').searchParams.get('offset');
        if (offset === '25') {
          return Promise.resolve(
            jsonResponse(
              relabelled
                ? { rows: [], total: 25, limit: 25, offset: 25, threshold: 0.7 }
                : { rows: [SWE_ROW], total: 26, limit: 25, offset: 25, threshold: 0.7 }
            )
          );
        }
        return Promise.resolve(
          jsonResponse({
            rows: [GROWTH_ROW],
            total: relabelled ? 25 : 26,
            limit: 25,
            offset: 0,
            threshold: 0.7,
          })
        );
      }
      return routedFetch()(input);
    });
    renderPage();

    await screen.findByText('Growth Marketing Lead');
    await user.click(screen.getByRole('button', { name: /next page/i }));
    const row = (await screen.findByText('Senior Platform Engineer')).closest('tr')!;
    await user.click(within(row).getByRole('button', { name: 'Re-label' }));

    expect(await screen.findByText('Growth Marketing Lead')).toBeInTheDocument();
    expect(screen.queryByText(/No labelled jobs/)).not.toBeInTheDocument();
    expect(lastJobsCall(fetchMock).searchParams.get('offset')).toBe('0');
  });

  // ── The Correct dialog ───────────────────────────────────────────────────

  async function openCorrect(user: ReturnType<typeof userEvent.setup>, title: string) {
    const row = (await screen.findByText(title)).closest('tr')!;
    await user.click(within(row).getByRole('button', { name: 'Correct' }));
    expect(await screen.findByText('Correct labels')).toBeInTheDocument();
  }

  /** The dialog loads its options when it opens, so this field shows up a moment later. */
  function findSubcategories() {
    return inDialog().findByRole('combobox', { name: /subcategories/i });
  }

  async function postedCorrectionBody(jobId: string): Promise<Record<string, unknown>> {
    let call: unknown[] | undefined;
    await waitFor(() => {
      call = fetchMock.mock.calls.find((c) => {
        const req = c[0];
        return (
          req instanceof Request &&
          req.url.includes(`/enrichment/jobs/greenhouse_api/${jobId}/correct`) &&
          req.method === 'POST'
        );
      });
      expect(call).toBeDefined();
    });
    return (await (call![0] as Request).clone().json()) as Record<string, unknown>;
  }

  it('opens Correct pre-filled with the model reasoning', async () => {
    const user = userEvent.setup();
    renderPage();
    await openCorrect(user, 'Growth Marketing Lead');

    expect(inDialog().getByText(/category growth 0\.98; level mid 0\.31/)).toBeInTheDocument();
    expect(inDialog().getByRole('combobox', { name: 'Category' })).toHaveTextContent('Growth');
    expect(inDialog().getByRole('combobox', { name: 'Level' })).toHaveTextContent('Mid');
  });

  it('normalizes tags and nullifies cleared fields in the correction POST body', async () => {
    const user = userEvent.setup();
    renderPage();
    await openCorrect(user, 'Growth Marketing Lead');

    await user.type(inDialog().getByRole('combobox', { name: 'Tags' }), '  DevOps  {Enter}');
    await user.click(inDialog().getByRole('combobox', { name: 'Level' }));
    await user.click(
      within(await screen.findByRole('listbox')).getByRole('option', { name: 'All' })
    );
    await user.click(inDialog().getByRole('button', { name: 'Save correction' }));

    const body = (await postedCorrectionBody('j-1')) as {
      category: string | null;
      level: string | null;
      tags: string[];
      note: string | null;
    };
    expect(body.tags).toEqual(expect.arrayContaining(['devops', 'sql', 'ab-testing']));
    expect(body.level).toBeNull();
    expect(body.category).toBe('growth');
    expect(body.note).toBeNull();
  });

  it('shows the subcategory control only for a category whose facets have children', async () => {
    const user = userEvent.setup();
    renderPage();

    // This one first: once its field is there, the options have loaded for both rows.
    await openCorrect(user, 'Senior Platform Engineer');
    expect(await findSubcategories()).toBeInTheDocument();
    await user.click(inDialog().getByRole('button', { name: 'Cancel' }));

    await openCorrect(user, 'Growth Marketing Lead');
    expect(screen.queryByRole('combobox', { name: /subcategories/i })).not.toBeInTheDocument();
  });

  it('offers subcategory options from LIVE facets, not a fallback constant', async () => {
    const user = userEvent.setup();
    renderPage();
    await openCorrect(user, 'Senior Platform Engineer');

    await user.click(await findSubcategories());
    const options = await screen.findAllByRole('option');
    expect(options.map((o) => o.textContent)).toEqual(['Backend', 'Frontend', 'Full Stack']);
  });

  it('posts the ORDERED subcategory array for a SWE row', async () => {
    const user = userEvent.setup();
    renderPage();
    await openCorrect(user, 'Senior Platform Engineer');
    await findSubcategories();

    await user.click(inDialog().getByRole('button', { name: 'Save correction' }));

    const body = await postedCorrectionBody('j-2');
    expect(body.subcategories).toEqual(['backend', 'full_stack']);
  });

  it('⚠ changing category to non-SWE CLEARS the control and OMITS the key', async () => {
    // Leaving the selection behind would post subcategories under a category
    // that cannot carry them (a 409); sending `[]` would be an instruction from
    // a dialog that stopped showing the control.
    const user = userEvent.setup();
    renderPage();
    await openCorrect(user, 'Senior Platform Engineer');
    await findSubcategories();

    await user.click(inDialog().getByRole('combobox', { name: 'Category' }));
    await user.click(
      within(await screen.findByRole('listbox')).getByRole('option', { name: 'Growth' })
    );
    expect(screen.queryByRole('combobox', { name: /subcategories/i })).not.toBeInTheDocument();
    await user.click(inDialog().getByRole('button', { name: 'Save correction' }));

    const body = await postedCorrectionBody('j-2');
    expect('subcategories' in body).toBe(false);
  });

  // ⚠ `null` (never evaluated) must not collapse into `[]` (evaluated, nothing
  // applies): `[]` + source='human' permanently ejects the row from the
  // subcategory backfill queue.
  const SWE_NULL_LOW = {
    ...JOBS_BODY,
    rows: [
      {
        ...SWE_ROW,
        subcategories: null,
        subcategoryConfidence: null,
        shownSubcategory: null,
        shownSubcategoryConfidence: null,
      },
    ],
    total: 1,
  };

  it('⚠ OMITS the key on a SWE row whose array is null and the picker untouched', async () => {
    const user = userEvent.setup();
    fetchMock.mockImplementation(routedFetch({ jobs: SWE_NULL_LOW }));
    renderPage();
    await openCorrect(user, 'Senior Platform Engineer');
    expect(await findSubcategories()).toBeInTheDocument();

    await user.click(inDialog().getByRole('combobox', { name: 'Level' }));
    await user.click(
      within(await screen.findByRole('listbox')).getByRole('option', { name: 'Mid' })
    );
    await user.click(inDialog().getByRole('button', { name: 'Save correction' }));

    const body = await postedCorrectionBody('j-2');
    expect(body.level).toBe('mid');
    expect('subcategories' in body).toBe(false);
  });

  it('SENDS the key on a null-array SWE row once the picker is touched', async () => {
    const user = userEvent.setup();
    fetchMock.mockImplementation(routedFetch({ jobs: SWE_NULL_LOW }));
    renderPage();
    await openCorrect(user, 'Senior Platform Engineer');

    await user.click(await findSubcategories());
    const options = await screen.findAllByRole('option');
    await user.click(options.find((o) => o.textContent === 'Backend')!);
    await user.click(inDialog().getByRole('button', { name: 'Save correction' }));

    const body = await postedCorrectionBody('j-2');
    expect(body.subcategories).toEqual(['backend']);
  });

  it('CLEARING an existing selection to [] is an explicit terminal decision', async () => {
    const user = userEvent.setup();
    renderPage();
    await openCorrect(user, 'Senior Platform Engineer');

    await user.click(await findSubcategories());
    const options = await screen.findAllByRole('option');
    await user.click(options.find((o) => o.textContent === 'Backend')!);
    await user.click(
      (await screen.findAllByRole('option')).find((o) => o.textContent === 'Full Stack')!
    );
    await user.keyboard('{Escape}');
    await user.click(inDialog().getByRole('button', { name: 'Save correction' }));

    const body = await postedCorrectionBody('j-2');
    expect(body.subcategories).toEqual([]);
  });

  // Every category with subcategories gets the picker, offering ITS slugs only.
  const FACETS_WITH_GROWTH = {
    ...FACETS_BODY,
    subcategories: [
      ...FACETS_BODY.subcategories,
      {
        slug: 'brand_content_comms',
        label: 'Brand, Content & Comms',
        sortOrder: 27,
        parentSlug: 'growth',
      },
      {
        slug: 'product_marketing',
        label: 'Product Marketing',
        sortOrder: 30,
        parentSlug: 'growth',
      },
    ],
  };

  it('offers a non-SWE row its own category’s subcategories and posts them', async () => {
    const user = userEvent.setup();
    fetchMock.mockImplementation(routedFetch({ facets: FACETS_WITH_GROWTH }));
    renderPage();
    await openCorrect(user, 'Growth Marketing Lead');

    await user.click(await findSubcategories());
    const options = await screen.findAllByRole('option');
    expect(options.map((o) => o.textContent)).toEqual([
      'Brand, Content & Comms',
      'Product Marketing',
    ]);
    await user.click(options.find((o) => o.textContent === 'Product Marketing')!);
    await user.keyboard('{Escape}');
    await user.click(inDialog().getByRole('button', { name: 'Save correction' }));

    const body = await postedCorrectionBody('j-1');
    expect(body.subcategories).toEqual(['product_marketing']);
  });

  it('⚠ a re-categorised row shows the NEW category’s options and omits the key untouched', async () => {
    // The old SWE selection cannot follow the row into Growth (the backend
    // 409s another category's slug), and `[]` would assert "no Growth
    // specialty" nobody decided. Omitted, the backend re-queues the array.
    const user = userEvent.setup();
    fetchMock.mockImplementation(routedFetch({ facets: FACETS_WITH_GROWTH }));
    renderPage();
    await openCorrect(user, 'Senior Platform Engineer');

    await user.click(inDialog().getByRole('combobox', { name: 'Category' }));
    await user.click(
      within(await screen.findByRole('listbox')).getByRole('option', { name: 'Growth' })
    );
    await user.click(await findSubcategories());
    const options = await screen.findAllByRole('option');
    expect(options.map((o) => o.textContent)).toEqual([
      'Brand, Content & Comms',
      'Product Marketing',
    ]);
    await user.keyboard('{Escape}');
    await user.click(inDialog().getByRole('button', { name: 'Save correction' }));

    const body = await postedCorrectionBody('j-2');
    expect(body.category).toBe('growth');
    expect('subcategories' in body).toBe(false);
  });
  // ── Phones ───────────────────────────────────────────────────────────────

  describe('on a phone', () => {
    beforeEach(() => vi.mocked(useIsMobile).mockReturnValue(true));

    function jobItem(title: string): HTMLElement {
      return screen.getByText(title).closest('li')!;
    }

    it('stacks each job as a list entry instead of a table', async () => {
      renderPage();
      const list = await screen.findByRole('list', { name: 'Labelled jobs' });

      expect(screen.queryByRole('table')).toBeNull();
      expect(within(list).getAllByRole('listitem')).toHaveLength(2);
      const swe = jobItem('Senior Platform Engineer');
      expect(within(swe).getByRole('link', { name: 'Senior Platform Engineer' })).toHaveAttribute(
        'href',
        'https://example.com/j-2'
      );
      expect(swe).toHaveTextContent(
        'acme, no description (labelled from the title) · Posted Nov 20, 2026'
      );
      expect(swe).toHaveTextContent('Score0.50');
      expect(swe).toHaveTextContent('Software Engineering0.97');
      expect(swe).toHaveTextContent('Senior0.93');
      expect(swe).toHaveTextContent('Backend0.80');
      expect(within(swe).getByRole('button', { name: 'Correct' })).toBeInTheDocument();
      expect(within(swe).getByRole('button', { name: 'Re-label' })).toBeInTheDocument();
    });

    it('sorts from the sort menu, since there are no headers', async () => {
      const user = userEvent.setup();
      renderPage();
      await screen.findByRole('list', { name: 'Labelled jobs' });
      expect(screen.queryByRole('button', { name: 'Posted' })).toBeNull();

      const options = [
        ['Most sure first', 'score', 'desc'],
        ['Subcategory: least sure', 'subcategory', 'asc'],
        ['Subcategory: most sure', 'subcategory', 'desc'],
        ['Newest posted', 'posted', 'desc'],
        ['Oldest posted', 'posted', 'asc'],
      ] as const;
      for (const [label, sort, dir] of options) {
        await user.click(screen.getByRole('combobox', { name: 'Sort' }));
        await user.click(
          within(await screen.findByRole('listbox')).getByRole('option', { name: label })
        );
        await waitFor(() => {
          const last = lastJobsCall(fetchMock);
          expect(last.searchParams.get('sort')).toBe(sort);
          expect(last.searchParams.get('dir')).toBe(dir);
          expect(last.searchParams.get('offset')).toBe('0');
        });
      }

      // Back to the default: answered from the cache, so check the screen.
      await user.click(screen.getByRole('combobox', { name: 'Sort' }));
      await user.click(
        within(await screen.findByRole('listbox')).getByRole('option', { name: 'Least sure first' })
      );
      expect(
        await screen.findByText('10,605 in all categories, least sure first.')
      ).toBeInTheDocument();
    });

    it('keeps Correct and Re-label working from a list entry', async () => {
      const user = userEvent.setup();
      renderPage();
      await screen.findByRole('list', { name: 'Labelled jobs' });

      await user.click(
        within(jobItem('Growth Marketing Lead')).getByRole('button', { name: 'Re-label' })
      );
      expect(await screen.findByText(/back to the labeller/)).toBeInTheDocument();

      await user.click(
        within(jobItem('Senior Platform Engineer')).getByRole('button', { name: 'Correct' })
      );
      expect(await screen.findByText('Correct labels')).toBeInTheDocument();
      await findSubcategories();
      await user.click(inDialog().getByRole('button', { name: 'Save correction' }));
      const body = await postedCorrectionBody('j-2');
      expect(body.subcategories).toEqual(['backend', 'full_stack']);
    });

    it('drops the page-size picker so the pager fits', async () => {
      fetchMock.mockImplementation(routedFetch({ jobs: { ...JOBS_BODY, total: 60 } }));
      renderPage();
      await screen.findByRole('list', { name: 'Labelled jobs' });

      expect(screen.queryByRole('combobox', { name: /rows per page/i })).toBeNull();
      expect(screen.getByRole('button', { name: /next page/i })).toBeInTheDocument();
    });
  });
});
