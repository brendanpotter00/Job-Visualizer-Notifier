import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders, createTestStore } from '../../../test/testUtils';
import { GraphFilters } from '../../../components/companies-page/GraphFilters';
import { jobsApi } from '../../../features/jobs/jobsApi';
import { SubcategoryRevealProvider } from '../../../features/settings/subcategoryReveal';
import { ATSConstants } from '../../../api/types';
import type { Job } from '../../../types';

const { searchMock } = vi.hoisted(() => ({ searchMock: vi.fn() }));

// The Location control is the server-backed AsyncMultiSelectAutocomplete; keep
// the real `locationsApi` object (store wiring needs its reducer/middleware)
// but override the hook so option-selection tests don't depend on a real
// network round-trip.
vi.mock('../../../features/locations/locationsApi', async (importActual) => {
  const actual = await importActual<typeof import('../../../features/locations/locationsApi')>();
  return { ...actual, useSearchLocationsQuery: (...args: unknown[]) => searchMock(...args) };
});

beforeEach(() => {
  searchMock.mockReset();
  searchMock.mockReturnValue({ data: [], isFetching: false, isError: false, error: undefined });
});

const seededJobs: Job[] = [
  {
    id: 'j1',
    source: 'backend-scraper',
    company: 'spacex',
    title: 'Senior Software Engineer',
    createdAt: '2026-04-10T10:00:00Z',
    firstSeenAt: '2026-04-10T10:00:00Z',
    url: 'https://example.com/j1',
    location: 'Hawthorne, CA',
    locations: [
      {
        canonicalName: 'Hawthorne, CA, US',
        kind: 'city',
        city: 'Hawthorne',
        region: 'CA',
        country: 'US',
        remoteScope: null,
        isPrimary: true,
      },
    ],
    raw: {},
  },
  {
    id: 'j2',
    source: 'backend-scraper',
    company: 'spacex',
    title: 'Recruiter',
    createdAt: '2026-04-11T10:00:00Z',
    firstSeenAt: '2026-04-11T10:00:00Z',
    url: 'https://example.com/j2',
    location: 'Remote',
    locations: [
      {
        canonicalName: 'Remote (US)',
        kind: 'remote',
        city: null,
        region: null,
        country: 'US',
        remoteScope: 'us',
        isPrimary: true,
      },
    ],
    raw: {},
  },
];

async function seedStore(jobs: Job[] = seededJobs) {
  const store = createTestStore({
    app: {
      selectedCompanyId: 'spacex',
      selectedATS: ATSConstants.BackendScraper as const,
      isInitialized: true,
    },
  });
  // upsertQueryData dispatches a thunk that resolves on the next microtask;
  // await it so the cache entry is fulfilled before the component reads it.
  await store.dispatch(
    jobsApi.util.upsertQueryData(
      'getJobsForCompany',
      { companyId: 'spacex' },
      {
        jobs,
        metadata: {
          totalCount: jobs.length,
          fetchedAt: '2026-04-12T00:00:00Z',
        },
      }
    )
  );
  return store;
}

describe('GraphFilters', () => {
  it('renders the merged KeywordFilterInput, TimeWindowSelect and Location', async () => {
    const store = await seedStore();
    renderWithProviders(<GraphFilters />, { store });

    expect(screen.getByRole('combobox', { name: 'Keywords' })).toBeInTheDocument();
    expect(screen.getAllByText('Time Window').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Location').length).toBeGreaterThan(0);
  });

  /**
   * Pins the "Job title" -> "Job Category" rename. The old label was wrong on
   * its face and gets worse as these values subdivide; the data model stays
   * `category` everywhere underneath, so nothing but this assertion catches a
   * silent revert of the copy.
   */
  it('labels the category facet "Job Category", not "Job title"', async () => {
    const store = await seedStore();
    renderWithProviders(<GraphFilters />, { store });

    expect(screen.getByRole('combobox', { name: 'Job Category' })).toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: 'Job title' })).not.toBeInTheDocument();
  });

  it('renders Location control unconditionally, even when no job has location data', async () => {
    const jobsNoLocation: Job[] = [
      {
        id: 'x1',
        source: 'backend-scraper',
        company: 'spacex',
        title: 'Engineer',
        createdAt: '2026-04-10T10:00:00Z',
        firstSeenAt: '2026-04-10T10:00:00Z',
        url: 'https://example.com/x1',
        raw: {},
      },
    ];
    const store = await seedStore(jobsNoLocation);
    renderWithProviders(<GraphFilters />, { store });

    // Location is the server-backed AsyncMultiSelectAutocomplete: it doesn't
    // depend on any locally-derived "available locations" set, so it always
    // renders.
    expect(screen.getByPlaceholderText('Search location...')).toBeInTheDocument();
  });

  it('dispatches setGraphTimeWindow when TimeWindow option selected', async () => {
    const store = await seedStore();
    const user = userEvent.setup();
    renderWithProviders(<GraphFilters />, { store });

    // Resolve the TimeWindowSelect by its accessible name rather than by
    // current textContent — the latter flakes the instant the default changes.
    const timeWindowCombo = screen.getByRole('combobox', { name: 'Time Window' });
    await user.click(timeWindowCombo);
    const listbox = await screen.findByRole('listbox');
    await user.click(within(listbox).getByRole('option', { name: '7 days' }));
    expect(store.getState().graphFilters.filters.timeWindow).toBe('7d');
  });

  it('dispatches addGraphSearchTag on Enter in search input', async () => {
    const store = await seedStore();
    const user = userEvent.setup();
    renderWithProviders(<GraphFilters />, { store });

    const input = screen.getByRole('combobox', { name: 'Keywords' });
    await user.click(input);
    await user.type(input, 'senior{enter}');

    const tags = store.getState().graphFilters.filters.searchTags;
    expect(tags).toEqual([{ text: 'senior', mode: 'include' }]);
  });

  it('dispatches removeGraphSearchTag when chip removed via Backspace', async () => {
    const store = createTestStore({
      app: {
        selectedCompanyId: 'spacex',
        selectedATS: ATSConstants.BackendScraper as const,
        isInitialized: true,
      },
      graphFilters: {
        filters: {
          timeWindow: '30d',
          searchTags: [{ text: 'senior', mode: 'include' }],
          softwareOnly: false,
        },
      },
    });
    await store.dispatch(
      jobsApi.util.upsertQueryData(
        'getJobsForCompany',
        { companyId: 'spacex' },
        {
          jobs: seededJobs,
          metadata: { totalCount: seededJobs.length, fetchedAt: '2026-04-12T00:00:00Z' },
        }
      )
    );
    const user = userEvent.setup();
    renderWithProviders(<GraphFilters />, { store });

    const input = screen.getByRole('combobox', { name: 'Keywords' });
    await user.click(input);
    await user.keyboard('{Backspace}');

    const tags = store.getState().graphFilters.filters.searchTags;
    expect(tags === undefined || tags.length === 0).toBe(true);
  });

  it('dispatches toggleGraphSearchTagMode when chip clicked', async () => {
    const store = createTestStore({
      app: {
        selectedCompanyId: 'spacex',
        selectedATS: ATSConstants.BackendScraper as const,
        isInitialized: true,
      },
      graphFilters: {
        filters: {
          timeWindow: '30d',
          searchTags: [{ text: 'senior', mode: 'include' }],
          softwareOnly: false,
        },
      },
    });
    await store.dispatch(
      jobsApi.util.upsertQueryData(
        'getJobsForCompany',
        { companyId: 'spacex' },
        {
          jobs: seededJobs,
          metadata: { totalCount: seededJobs.length, fetchedAt: '2026-04-12T00:00:00Z' },
        }
      )
    );
    const user = userEvent.setup();
    renderWithProviders(<GraphFilters />, { store });

    await user.click(screen.getByText('senior'));
    const tags = store.getState().graphFilters.filters.searchTags;
    expect(tags?.[0].mode).toBe('exclude');
  });

  it('dispatches addGraphLocation when location option selected', async () => {
    // The Location control sources its options from the server-backed search
    // hook, not from loaded jobs — mock it with a couple of canned rows.
    searchMock.mockReturnValue({
      data: [
        {
          id: 1,
          canonicalName: 'Hawthorne, CA, US',
          kind: 'city',
          city: 'Hawthorne',
          region: 'CA',
          country: 'US',
          remoteScope: null,
        },
        {
          id: 2,
          canonicalName: 'Remote (US)',
          kind: 'remote',
          city: null,
          region: null,
          country: 'US',
          remoteScope: 'us',
        },
      ],
      isFetching: false,
      isError: false,
      error: undefined,
    });
    const store = await seedStore();
    const user = userEvent.setup();
    renderWithProviders(<GraphFilters />, { store });

    // Find the Location autocomplete by its (async) text-input placeholder.
    const locationInput = screen.getByPlaceholderText('Search location...');
    await user.click(locationInput);
    const listbox = await screen.findByRole('listbox');
    const options = within(listbox).getAllByRole('option');
    const firstOption = options[0];
    expect(firstOption).toBeDefined();
    const chosenLocation = firstOption.textContent ?? '';
    await user.click(firstOption);

    expect(store.getState().graphFilters.filters.location).toContain(chosenLocation);
  });

  it('clears searchTags via the merged control\'s "None" option', async () => {
    // Seed with hand-added tags; opening the merged Keywords control lists the
    // presets plus a "None" row. With no keyword lists loaded in the test store,
    // selecting "None" clears the slice's tags.
    const store = createTestStore({
      app: {
        selectedCompanyId: 'spacex',
        selectedATS: ATSConstants.BackendScraper as const,
        isInitialized: true,
      },
      graphFilters: {
        filters: {
          timeWindow: '30d',
          searchTags: [{ text: 'senior', mode: 'include' }],
          softwareOnly: false,
        },
        hydrated: false,
      },
    });
    await store.dispatch(
      jobsApi.util.upsertQueryData(
        'getJobsForCompany',
        { companyId: 'spacex' },
        {
          jobs: seededJobs,
          metadata: { totalCount: seededJobs.length, fetchedAt: '2026-04-12T00:00:00Z' },
        }
      )
    );
    const user = userEvent.setup();
    renderWithProviders(<GraphFilters />, { store });

    await user.click(screen.getByRole('combobox', { name: 'Keywords' }));
    const listbox = await screen.findByRole('listbox');
    await user.click(within(listbox).getByRole('option', { name: 'None' }));

    const tags = store.getState().graphFilters.filters.searchTags;
    expect(tags === undefined || tags.length === 0).toBe(true);
  });
});

/**
 * The subcategory tree, on the one page that is still genuinely CLIENT-filtered.
 *
 * This file already used `upsertQueryData` — but for `getJobsForCompany`, not
 * for facets, so seeding the catalog is a new idiom here too. The reveal flag
 * is seeded the same way and the component is rendered inside
 * `<SubcategoryRevealProvider>`, matching `App.tsx`.
 */
describe('GraphFilters — the subcategory tree', () => {
  const FACETS = {
    categories: [
      { slug: 'software_engineering', label: 'Software Engineering', sortOrder: 0 },
      { slug: 'growth', label: 'Growth', sortOrder: 1 },
    ],
    levels: [{ slug: 'senior', label: 'Senior', sortOrder: 0, parentSlug: null }],
    subcategories: [
      { slug: 'backend', label: 'Backend', sortOrder: 1, parentSlug: 'software_engineering' },
    ],
  };

  async function seedFacetsAndFlag(
    store: ReturnType<typeof createTestStore>,
    { reveal }: { reveal: boolean }
  ) {
    await store.dispatch(jobsApi.util.upsertQueryData('getFacets', undefined, FACETS));
    await store.dispatch(
      jobsApi.util.upsertQueryData('getPublicSettings', undefined, {
        sweSubcategoriesEnabled: reveal,
      })
    );
  }

  function renderBar(store: ReturnType<typeof createTestStore>) {
    return renderWithProviders(
      <SubcategoryRevealProvider>
        <GraphFilters />
      </SubcategoryRevealProvider>,
      { store }
    );
  }

  it('(a) exposes the control as a combobox named "Job Category"', async () => {
    const store = await seedStore();
    await seedFacetsAndFlag(store, { reveal: true });
    renderBar(store);

    expect(screen.getByRole('combobox', { name: 'Job Category' })).toBeInTheDocument();
  });

  it('(b) hides the SWE specialties until Software Engineering is ticked', async () => {
    const store = await seedStore();
    await seedFacetsAndFlag(store, { reveal: true });
    const user = userEvent.setup();
    renderBar(store);

    await user.click(screen.getByRole('combobox', { name: 'Job Category' }));
    const listbox = await screen.findByRole('listbox');
    expect(within(listbox).queryByRole('option', { name: /Backend/ })).toBeNull();

    const swe = within(listbox).getByRole('option', {
      name: /^Software Engineering ?, 1 specialty$/,
    });
    // The chevron is a cue, not a button.
    expect(within(swe).getByTestId('facet-tree-chevron')).toBeInTheDocument();
    expect(within(swe).queryByRole('button')).toBeNull();

    await user.click(swe);
    expect(within(listbox).getByRole('option', { name: /Backend/ })).toBeInTheDocument();
  });

  it('(c) ticking SWE and then a specialty dispatches BOTH setters onto the GRAPH slice', async () => {
    const store = await seedStore();
    await seedFacetsAndFlag(store, { reveal: true });
    const user = userEvent.setup();
    renderBar(store);

    await user.click(screen.getByRole('combobox', { name: 'Job Category' }));
    const listbox = await screen.findByRole('listbox');
    await user.click(within(listbox).getByRole('option', { name: /Software Engineering/ }));
    await user.click(within(listbox).getByRole('option', { name: /Backend/ }));

    const filters = store.getState().graphFilters.filters;
    expect(filters.subcategory).toEqual(['backend']);
    expect(filters.category).toEqual(['software_engineering']);
  });

  it('(c2) unticking SWE clears its specialty off the GRAPH slice in one click', async () => {
    const store = await seedStore();
    await seedFacetsAndFlag(store, { reveal: true });
    const user = userEvent.setup();
    renderBar(store);

    await user.click(screen.getByRole('combobox', { name: 'Job Category' }));
    const listbox = await screen.findByRole('listbox');
    await user.click(within(listbox).getByRole('option', { name: /Software Engineering/ }));
    await user.click(within(listbox).getByRole('option', { name: /Backend/ }));
    await user.click(within(listbox).getByRole('option', { name: /Software Engineering/ }));

    const filters = store.getState().graphFilters.filters;
    expect(filters.category).toBeUndefined();
    expect(filters.subcategory).toBeUndefined();
    expect(within(listbox).queryByRole('option', { name: /Backend/ })).toBeNull();
  });

  it('(d) shows NO chevron with the flag off', async () => {
    const store = await seedStore();
    await seedFacetsAndFlag(store, { reveal: false });
    const user = userEvent.setup();
    renderBar(store);

    await user.click(screen.getByRole('combobox', { name: 'Job Category' }));
    const listbox = await screen.findByRole('listbox');

    expect(within(listbox).queryByTestId('facet-tree-chevron')).toBeNull();
    expect(within(listbox).queryByRole('button')).toBeNull();
  });
});
