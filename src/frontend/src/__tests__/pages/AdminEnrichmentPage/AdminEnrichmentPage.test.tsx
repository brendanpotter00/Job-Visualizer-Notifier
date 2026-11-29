import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Provider } from 'react-redux';
import { configureStore } from '@reduxjs/toolkit';
import { adminApi } from '../../../features/admin/adminApi';
import { jobsApi } from '../../../features/jobs/jobsApi';
import { AdminEnrichmentPage } from '../../../pages/AdminEnrichmentPage/AdminEnrichmentPage';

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
    { slug: 'business_ops', labelled: 4383, lowConfidence: 1266 },
    { slug: 'software_engineering', labelled: 3049, lowConfidence: 642 },
    { slug: 'growth', labelled: 234, lowConfidence: 62 },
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
};

// Both probabilities are high but the score is 0.5: the job had no description,
// so the labeller capped it.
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
};

const LOW_BODY = { rows: [GROWTH_ROW, SWE_ROW], total: 2, limit: 25, offset: 0, threshold: 0.7 };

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
    low?: unknown;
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
    if (url.includes('/enrichment/low-confidence')) {
      return Promise.resolve(jsonResponse(overrides.low ?? LOW_BODY));
    }
    if (url.includes('/jobs/facets')) {
      return Promise.resolve(jsonResponse(overrides.facets ?? FACETS_BODY));
    }
    return Promise.resolve(jsonResponse({}));
  };
}

function lowConfidenceCalls(fetchMock: ReturnType<typeof vi.fn>): URL[] {
  return fetchMock.mock.calls
    .map((c) => urlOf(c[0]))
    .filter((u) => u.includes('/enrichment/low-confidence'))
    .map((u) => new URL(u, 'http://localhost'));
}

describe('AdminEnrichmentPage', () => {
  let fetchMock: ReturnType<typeof vi.fn>;

  beforeEach(() => {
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
      const calls = lowConfidenceCalls(fetchMock);
      const last = calls[calls.length - 1];
      expect(last.searchParams.get('category')).toBe('growth');
      expect(last.searchParams.get('offset')).toBe('0');
    });
    expect(within(group).getByRole('button', { name: /Growth/ })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
    expect(screen.getByText('62 in Growth, least sure first.')).toBeInTheDocument();
  });

  it('asks for no category when "All categories" is selected', async () => {
    renderPage();
    await screen.findByText('Growth Marketing Lead');

    const first = lowConfidenceCalls(fetchMock)[0];
    expect(first.searchParams.has('category')).toBe(false);
    expect(first.searchParams.get('limit')).toBe('25');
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

  it('says so when a category has nothing below the threshold', async () => {
    fetchMock.mockImplementation(
      routedFetch({ low: { rows: [], total: 0, limit: 25, offset: 0, threshold: 0.7 } })
    );
    renderPage();

    expect(await screen.findByText('No labels below 0.7.')).toBeInTheDocument();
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
      if (url.includes('/enrichment/low-confidence')) {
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
    expect(screen.queryByText(/No labels below/)).not.toBeInTheDocument();
    const calls = lowConfidenceCalls(fetchMock);
    expect(calls[calls.length - 1].searchParams.get('offset')).toBe('0');
  });

  // ── The Correct dialog ───────────────────────────────────────────────────

  async function openCorrect(user: ReturnType<typeof userEvent.setup>, title: string) {
    const row = (await screen.findByText(title)).closest('tr')!;
    await user.click(within(row).getByRole('button', { name: 'Correct' }));
    expect(await screen.findByText('Correct labels')).toBeInTheDocument();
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

    await openCorrect(user, 'Growth Marketing Lead');
    expect(screen.queryByRole('combobox', { name: /subcategories/i })).not.toBeInTheDocument();
    await user.click(inDialog().getByRole('button', { name: 'Cancel' }));

    await openCorrect(user, 'Senior Platform Engineer');
    expect(inDialog().getByRole('combobox', { name: /subcategories/i })).toBeInTheDocument();
  });

  it('offers subcategory options from LIVE facets, not a fallback constant', async () => {
    const user = userEvent.setup();
    renderPage();
    await openCorrect(user, 'Senior Platform Engineer');

    await user.click(inDialog().getByRole('combobox', { name: /subcategories/i }));
    const options = await screen.findAllByRole('option');
    expect(options.map((o) => o.textContent)).toEqual(['Backend', 'Frontend', 'Full Stack']);
  });

  it('posts the ORDERED subcategory array for a SWE row', async () => {
    const user = userEvent.setup();
    renderPage();
    await openCorrect(user, 'Senior Platform Engineer');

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
    ...LOW_BODY,
    rows: [{ ...SWE_ROW, subcategories: null, subcategoryConfidence: null }],
    total: 1,
  };

  it('⚠ OMITS the key on a SWE row whose array is null and the picker untouched', async () => {
    const user = userEvent.setup();
    fetchMock.mockImplementation(routedFetch({ low: SWE_NULL_LOW }));
    renderPage();
    await openCorrect(user, 'Senior Platform Engineer');
    expect(inDialog().getByRole('combobox', { name: /subcategories/i })).toBeInTheDocument();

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
    fetchMock.mockImplementation(routedFetch({ low: SWE_NULL_LOW }));
    renderPage();
    await openCorrect(user, 'Senior Platform Engineer');

    await user.click(inDialog().getByRole('combobox', { name: /subcategories/i }));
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

    await user.click(inDialog().getByRole('combobox', { name: /subcategories/i }));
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

    await user.click(inDialog().getByRole('combobox', { name: /subcategories/i }));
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
    await user.click(inDialog().getByRole('combobox', { name: /subcategories/i }));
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
});
