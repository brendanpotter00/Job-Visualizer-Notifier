import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders, createTestStore } from '../../../test/testUtils';
import { RecentJobsFilters } from '../../../components/recent-jobs-page/RecentJobsFilters';
import { jobsApi } from '../../../features/jobs/jobsApi';
import { savedFiltersApi } from '../../../features/savedFilters/savedFiltersApi';
import {
  recentJobsInitialFilters,
  setRecentJobsHydrated,
} from '../../../features/filters/slices/recentJobsFiltersSlice';
import { SubcategoryRevealProvider } from '../../../features/settings/subcategoryReveal';
import { COMPANY_CATEGORIES } from '../../../config/companyCategories';
import {
  FALLBACK_CATEGORIES,
  FALLBACK_LEVELS,
  FALLBACK_SUBCATEGORIES,
} from '../../../constants/enrichment';

const { searchMock } = vi.hoisted(() => ({ searchMock: vi.fn() }));

// Whether the component sees a signed-in user. Mutable so a single mock can
// serve both the anonymous default (what every test below assumed before custom
// companies existed) and the signed-in case.
const { authState } = vi.hoisted(() => ({ authState: { isAuthenticated: false } }));
// One function for every render, as the real `useAuth().getToken` is: the
// daily email button reads its setting with it, keyed on its identity.
const { getTokenMock } = vi.hoisted(() => ({ getTokenMock: vi.fn(async () => 'token') }));

// The custom-companies feature flag, read once at module load — a getter keeps
// it flippable per test.
const { flagState } = vi.hoisted(() => ({ flagState: { isEnabled: true } }));
vi.mock('../../../config/customCompanies', () => ({
  CUSTOM_COMPANIES_CONFIG: {
    get isEnabled() {
      return flagState.isEnabled;
    },
    isDiscoveryProgressEnabled: false,
  },
}));

// Only `useAuth` is overridden — `NotAuthenticatedError` from the same module is
// what `getTokenOrNull` narrows on, so the real exports have to survive.
vi.mock('../../../features/auth/useAuth', async (importActual) => {
  const actual = await importActual<typeof import('../../../features/auth/useAuth')>();
  return {
    ...actual,
    useAuth: () => ({
      isEnabled: true,
      isAuthenticated: authState.isAuthenticated,
      isLoading: false,
      user: null,
      login: vi.fn(),
      logout: vi.fn(),
      getToken: getTokenMock,
    }),
  };
});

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
  authState.isAuthenticated = false;
  flagState.isEnabled = true;
});

/**
 * A store whose facets have already loaded. The filters show skeletons until
 * the facets settle (`useRecentJobsFiltersReady`), so a test that renders and
 * reaches for a control straight away needs them in the cache first. The
 * bundled options keep these tests on the options they always saw.
 */
async function createFiltersStore(preloaded?: Parameters<typeof createTestStore>[0]) {
  const store = createTestStore(preloaded);
  await store.dispatch(
    jobsApi.util.upsertQueryData('getFacets', undefined, {
      categories: FALLBACK_CATEGORIES,
      levels: FALLBACK_LEVELS,
      subcategories: [],
    })
  );
  return store;
}

interface PreloadedOverrides {
  searchTags?: { text: string; mode: 'include' | 'exclude' }[];
  location?: string[];
  softwareOnly?: boolean;
  category?: string[];
  subcategory?: string[];
  companyCategory?: string[];
}

async function seedRecentStore(overrides: PreloadedOverrides = {}) {
  return createFiltersStore({
    recentJobsFilters: {
      filters: {
        // Pin a non-default window so the reset test proves the slice's own
        // default ('all' — see `recentJobsFiltersSlice.ts`) is what gets restored,
        // not what was preloaded.
        timeWindow: '30d',
        softwareOnly: false,
        ...overrides,
      },
    },
  });
}

describe('RecentJobsFilters', () => {
  it('renders the merged KeywordFilterInput, TimeWindowSelect, Location, and no Reset Filters', async () => {
    const store = await seedRecentStore();
    renderWithProviders(<RecentJobsFilters />, { store });

    expect(screen.getByRole('combobox', { name: 'Keywords' })).toBeInTheDocument();
    expect(screen.getAllByText('Time Window').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Location').length).toBeGreaterThan(0);
    // "Reset to default search" replaced it.
    expect(screen.queryByRole('button', { name: /reset filters/i })).not.toBeInTheDocument();
  });

  it('puts Save default search first and Reset to default search right after it, in one row', async () => {
    const store = await seedRecentStore();
    renderWithProviders(<RecentJobsFilters />, { store });

    // Signed out, and the preloaded 30-day window differs from the site default.
    const save = screen.getByRole('button', { name: 'Save default search' });
    const reset = screen.getByRole('button', { name: 'Reset to default search' });
    expect(reset.parentElement).toBe(save.parentElement);
    expect(save.compareDocumentPosition(reset) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(save).toBeEnabled();
  });

  it('shows no Reset to default search on the site defaults (signed out)', async () => {
    const store = await createFiltersStore();
    renderWithProviders(<RecentJobsFilters />, { store });

    expect(screen.getByRole('button', { name: 'Save default search' })).toBeDisabled();
    expect(
      screen.queryByRole('button', { name: 'Reset to default search' })
    ).not.toBeInTheDocument();
  });

  it('signed in, the default-search row has three buttons, the daily email last', async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) =>
      input === '/api/users/email-preferences'
        ? Promise.resolve(
            new Response(
              JSON.stringify({
                dailyUpdatesEnabled: true,
                verified: true,
                eligibleReason: null,
                available: true,
              }),
              { status: 200, headers: { 'content-type': 'application/json' } }
            )
          )
        : new Promise<Response>(() => {})
    );
    vi.stubGlobal('fetch', fetchMock);
    try {
      const signedOut = renderWithProviders(<RecentJobsFilters />, {
        store: await createFiltersStore(),
      });
      expect(
        screen.queryByRole('button', { name: 'Email me new matches' })
      ).not.toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Emailing you daily' })).not.toBeInTheDocument();
      signedOut.unmount();

      authState.isAuthenticated = true;
      // The save buttons read the saved default from the cache, not the network.
      const store = await createFiltersStore({
        recentJobsFilters: {
          filters: recentJobsInitialFilters,
          hydrated: true,
          userModified: false,
        },
      });
      await store.dispatch(
        savedFiltersApi.util.upsertQueryData('getSavedFilters', undefined, {
          recentTimeWindow: '7d',
          trendTimeWindow: '90d',
          locations: [],
          category: [],
          level: [],
          subcategory: [],
          recentActiveKeywordListId: null,
          trendActiveKeywordListId: null,
        })
      );
      await store.dispatch(savedFiltersApi.util.upsertQueryData('getKeywordLists', undefined, []));
      renderWithProviders(<RecentJobsFilters />, { store });

      // The server says the email is on.
      const daily = await screen.findByRole('button', { name: 'Emailing you daily' });
      const save = screen.getByRole('button', { name: 'Update default search' });
      const reset = screen.getByRole('button', { name: 'Reset to default search' });
      // One row, in order: save, reset, daily.
      expect(daily.parentElement).toBe(save.parentElement);
      expect(reset.parentElement).toBe(save.parentElement);
      expect(save.compareDocumentPosition(reset) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      expect(reset.compareDocumentPosition(daily) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('renders no Company control', async () => {
    const store = await seedRecentStore();
    renderWithProviders(<RecentJobsFilters />, { store });

    expect(screen.queryByRole('combobox', { name: 'Company' })).not.toBeInTheDocument();
    expect(screen.queryByPlaceholderText('Select company...')).not.toBeInTheDocument();
    expect(screen.queryByText('Company')).not.toBeInTheDocument();
  });

  /**
   * Pins the "Job title" -> "Job Category" rename. The old label was wrong on
   * its face and gets worse as these values subdivide; the data model stays
   * `category` everywhere underneath, so nothing but this assertion catches a
   * silent revert of the copy.
   */
  it('labels the category facet "Job Category", not "Job title"', async () => {
    const store = await seedRecentStore();
    renderWithProviders(<RecentJobsFilters />, { store });

    expect(screen.getByRole('combobox', { name: 'Job Category' })).toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: 'Job title' })).not.toBeInTheDocument();
  });

  it('dispatches setRecentJobsTimeWindow when TimeWindow option selected', async () => {
    const store = await seedRecentStore();
    const user = userEvent.setup();
    renderWithProviders(<RecentJobsFilters />, { store });

    // Resolve the TimeWindowSelect by its accessible name rather than by
    // current textContent — the latter flakes the instant the default changes.
    const timeWindowCombo = screen.getByRole('combobox', { name: 'Time Window' });
    await user.click(timeWindowCombo);
    const listbox = await screen.findByRole('listbox');
    await user.click(within(listbox).getByRole('option', { name: '7 days' }));
    expect(store.getState().recentJobsFilters.filters.timeWindow).toBe('7d');
  });

  it('dispatches addRecentJobsSearchTag on Enter in search input', async () => {
    const store = await seedRecentStore();
    const user = userEvent.setup();
    renderWithProviders(<RecentJobsFilters />, { store });

    const input = screen.getByRole('combobox', { name: 'Keywords' });
    await user.click(input);
    await user.type(input, 'senior{enter}');

    const tags = store.getState().recentJobsFilters.filters.searchTags;
    expect(tags).toEqual([{ text: 'senior', mode: 'include' }]);
  });

  it('dispatches removeRecentJobsSearchTag when chip removed via Backspace', async () => {
    const store = await seedRecentStore({
      searchTags: [{ text: 'senior', mode: 'include' }],
    });
    const user = userEvent.setup();
    renderWithProviders(<RecentJobsFilters />, { store });

    const input = screen.getByRole('combobox', { name: 'Keywords' });
    await user.click(input);
    await user.keyboard('{Backspace}');

    const tags = store.getState().recentJobsFilters.filters.searchTags;
    expect(tags === undefined || tags.length === 0).toBe(true);
  });

  it('dispatches toggleRecentJobsSearchTagMode when chip clicked', async () => {
    const store = await seedRecentStore({
      searchTags: [{ text: 'senior', mode: 'include' }],
    });
    const user = userEvent.setup();
    renderWithProviders(<RecentJobsFilters />, { store });

    await user.click(screen.getByText('senior'));
    const tags = store.getState().recentJobsFilters.filters.searchTags;
    expect(tags?.[0].mode).toBe('exclude');
  });

  it('dispatches addRecentJobsLocation when location option selected', async () => {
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
    const store = await seedRecentStore();
    const user = userEvent.setup();
    renderWithProviders(<RecentJobsFilters />, { store });

    const locationInput = screen.getByPlaceholderText('Search location...');
    await user.click(locationInput);
    const listbox = await screen.findByRole('listbox');
    const firstOption = within(listbox).getAllByRole('option')[0];
    expect(firstOption).toBeDefined();
    const chosenLocation = firstOption.textContent ?? '';
    await user.click(firstOption);

    expect(store.getState().recentJobsFilters.filters.location).toContain(chosenLocation);
  });

  it('clears searchTags via the merged control\'s "None" option', async () => {
    // Seed hand-added tags; opening the merged Keywords control offers a "None"
    // row. With no keyword lists loaded, selecting it clears the slice's tags.
    const store = await seedRecentStore({
      searchTags: [{ text: 'senior', mode: 'include' }],
    });
    const user = userEvent.setup();
    renderWithProviders(<RecentJobsFilters />, { store });

    await user.click(screen.getByRole('combobox', { name: 'Keywords' }));
    const listbox = await screen.findByRole('listbox');
    await user.click(within(listbox).getByRole('option', { name: 'None' }));

    const tags = store.getState().recentJobsFilters.filters.searchTags;
    expect(tags === undefined || tags.length === 0).toBe(true);
  });

  it('Reset to default search (signed out) restores the site defaults', async () => {
    const store = await seedRecentStore({
      searchTags: [{ text: 'senior', mode: 'include' }],
      location: ['SF'],
    });
    const user = userEvent.setup();
    renderWithProviders(<RecentJobsFilters />, { store });

    await user.click(screen.getByRole('button', { name: 'Reset to default search' }));

    const filters = store.getState().recentJobsFilters.filters;
    // After reset, the slice's initial state should be restored (timeWindow='all',
    // all other fields undefined/false).
    expect(filters.timeWindow).toBe('all');
    expect(filters.searchTags).toBeUndefined();
    expect(filters.location).toBeUndefined();
  });

  it('dispatches removeRecentJobsLocation when a selected location chip is removed', async () => {
    const store = await seedRecentStore({ location: ['Hawthorne, CA'] });
    const user = userEvent.setup();
    renderWithProviders(<RecentJobsFilters />, { store });

    const locChip = screen.getByText('Hawthorne, CA').closest('.MuiChip-root') as HTMLElement;
    expect(locChip).not.toBeNull();
    const deleteBtn = within(locChip).getByTestId('CancelIcon');
    await user.click(deleteBtn);

    const loc = store.getState().recentJobsFilters.filters.location;
    expect(loc === undefined || loc.length === 0).toBe(true);
  });

  it('preserves graphFilters slice when dispatching a recent-only action (filter independence)', async () => {
    const store = await seedRecentStore();
    const graphBefore = store.getState().graphFilters;
    const user = userEvent.setup();
    renderWithProviders(<RecentJobsFilters />, { store });

    const timeWindowCombo = screen.getByRole('combobox', { name: 'Time Window' });
    await user.click(timeWindowCombo);
    const listbox = await screen.findByRole('listbox');
    await user.click(within(listbox).getByRole('option', { name: '7 days' }));

    // An action on recentJobsFilters should NOT touch the graph slice.
    expect(store.getState().graphFilters).toBe(graphBefore);
  });
});

/**
 * The subcategory tree, on the bar that is SERVER-filtered.
 *
 * The facets-seeding idiom is NEW in this file: #252's rewrite removed the
 * `upsertQueryData` call it used to carry (the endpoint it seeded, `getAllJobs`,
 * no longer exists). The reveal flag is seeded the same way, and the component
 * is rendered INSIDE `<SubcategoryRevealProvider>` — matching how `App.tsx`
 * mounts it. `renderWithProviders` takes NO `wrapper` option (its
 * `CustomRenderOptions` is `Omit<RenderOptions, 'wrapper'>`), so the provider
 * wraps the ELEMENT, not the options.
 */
describe('RecentJobsFilters — the subcategory tree', () => {
  const FACETS = {
    categories: [
      { slug: 'software_engineering', label: 'Software Engineering', sortOrder: 0 },
      { slug: 'growth', label: 'Growth', sortOrder: 1 },
    ],
    levels: [{ slug: 'senior', label: 'Senior', sortOrder: 0, parentSlug: null }],
    subcategories: [
      { slug: 'backend', label: 'Backend', sortOrder: 1, parentSlug: 'software_engineering' },
      { slug: 'frontend', label: 'Frontend', sortOrder: 6, parentSlug: 'software_engineering' },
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
        <RecentJobsFilters />
      </SubcategoryRevealProvider>,
      { store }
    );
  }

  it('(a) exposes the control as a combobox named "Job Category"', async () => {
    const store = await seedRecentStore();
    await seedFacetsAndFlag(store, { reveal: true });
    renderBar(store);

    expect(screen.getByRole('combobox', { name: 'Job Category' })).toBeInTheDocument();
  });

  it('(b) hides the SWE specialties until Software Engineering is ticked', async () => {
    const store = await seedRecentStore();
    await seedFacetsAndFlag(store, { reveal: true });
    const user = userEvent.setup();
    renderBar(store);

    await user.click(screen.getByRole('combobox', { name: 'Job Category' }));
    const listbox = await screen.findByRole('listbox');
    expect(within(listbox).queryByRole('option', { name: /Backend/ })).toBeNull();

    // The row says what ticking it reveals, and its chevron is a cue, not a button.
    const swe = within(listbox).getByRole('option', {
      name: 'Software Engineering, 2 specialties',
    });
    expect(within(swe).getByTestId('facet-tree-chevron')).toBeInTheDocument();
    expect(within(swe).queryByRole('button')).toBeNull();
    // Growth has no children, so it gets no chevron.
    const growth = within(listbox).getByRole('option', { name: 'Growth' });
    expect(within(growth).queryByTestId('facet-tree-chevron')).toBeNull();

    await user.click(swe);
    expect(within(listbox).getByRole('option', { name: /Backend/ })).toBeInTheDocument();
    expect(within(listbox).getByRole('option', { name: /Frontend/ })).toBeInTheDocument();
  });

  it('(c) ticking SWE and then a specialty dispatches BOTH setters onto the slice', async () => {
    const store = await seedRecentStore();
    await seedFacetsAndFlag(store, { reveal: true });
    const user = userEvent.setup();
    renderBar(store);

    await user.click(screen.getByRole('combobox', { name: 'Job Category' }));
    const listbox = await screen.findByRole('listbox');
    await user.click(within(listbox).getByRole('option', { name: /Software Engineering/ }));
    await user.click(within(listbox).getByRole('option', { name: /Backend/ }));

    const filters = store.getState().recentJobsFilters.filters;
    expect(filters.subcategory).toEqual(['backend']);
    expect(filters.category).toEqual(['software_engineering']);
  });

  it('(c2) unticking SWE clears its specialties off the slice in ONE click', async () => {
    const store = await seedRecentStore({
      category: ['software_engineering'],
      subcategory: ['backend'],
    });
    await seedFacetsAndFlag(store, { reveal: true });
    const user = userEvent.setup();
    renderBar(store);

    await user.click(screen.getByRole('combobox', { name: 'Job Category' }));
    const listbox = await screen.findByRole('listbox');
    // Opened with SWE already ticked: its specialties are on screen straight away.
    expect(within(listbox).getByRole('option', { name: /Backend/ })).toBeInTheDocument();

    await user.click(within(listbox).getByRole('option', { name: /Software Engineering/ }));

    const filters = store.getState().recentJobsFilters.filters;
    expect(filters.category).toBeUndefined();
    expect(filters.subcategory).toBeUndefined();
    expect(within(listbox).queryByRole('option', { name: /Backend/ })).toBeNull();
  });

  it('(d) shows NO chevron with the flag off', async () => {
    const store = await seedRecentStore();
    await seedFacetsAndFlag(store, { reveal: false });
    const user = userEvent.setup();
    renderBar(store);

    await user.click(screen.getByRole('combobox', { name: 'Job Category' }));
    const listbox = await screen.findByRole('listbox');

    expect(within(listbox).queryByTestId('facet-tree-chevron')).toBeNull();
    expect(within(listbox).queryByRole('button')).toBeNull();
    // Ticking SWE reveals nothing: with the flag off there is nothing to reveal.
    await user.click(within(listbox).getByRole('option', { name: 'Software Engineering' }));
    expect(within(listbox).queryByRole('option', { name: /Backend/ })).toBeNull();
  });

  it('(e) offers Design with its two specialties, right after Product Manager', async () => {
    // The whole catalog, as the backend serves it (the fallback constants are
    // pinned to taxonomy.json, which is pinned to get_facets).
    const store = await seedRecentStore();
    await store.dispatch(
      jobsApi.util.upsertQueryData('getFacets', undefined, {
        categories: FALLBACK_CATEGORIES,
        levels: FALLBACK_LEVELS,
        subcategories: FALLBACK_SUBCATEGORIES,
      })
    );
    await store.dispatch(
      jobsApi.util.upsertQueryData('getPublicSettings', undefined, {
        sweSubcategoriesEnabled: true,
      })
    );
    const user = userEvent.setup();
    renderBar(store);

    await user.click(screen.getByRole('combobox', { name: 'Job Category' }));
    const listbox = await screen.findByRole('listbox');
    expect(within(listbox).queryByRole('option', { name: 'Product & UI Design' })).toBeNull();

    const design = within(listbox).getByRole('option', { name: 'Design, 2 specialties' });
    expect(within(design).getByTestId('facet-tree-chevron')).toBeInTheDocument();
    await user.click(design);

    const rows = within(listbox)
      .getAllByRole('option')
      .map((row) => row.textContent ?? '');
    const at = rows.indexOf('Design, 2 specialties');
    expect(rows[at - 1]).toBe('Product Manager');
    expect(rows.slice(at + 1, at + 4)).toEqual([
      'Product & UI Design',
      'UX Research',
      'Data Scientist',
    ]);

    await user.click(within(listbox).getByRole('option', { name: 'UX Research' }));
    const filters = store.getState().recentJobsFilters.filters;
    expect(filters.category).toEqual(['design']);
    expect(filters.subcategory).toEqual(['ux_research']);
  });

  it('shows NO chevron when the flag is ON but the facets catalog is empty', async () => {
    // The warm-cache case the `?? []` gate exists for: a facets response seeded
    // before the dimension was published, plus a freshly flipped flag, must not
    // render a parent that expands into nothing.
    const store = await seedRecentStore();
    await store.dispatch(
      jobsApi.util.upsertQueryData('getFacets', undefined, {
        categories: FACETS.categories,
        levels: FACETS.levels,
        subcategories: [],
      })
    );
    await store.dispatch(
      jobsApi.util.upsertQueryData('getPublicSettings', undefined, {
        sweSubcategoriesEnabled: true,
      })
    );
    const user = userEvent.setup();
    renderBar(store);

    await user.click(screen.getByRole('combobox', { name: 'Job Category' }));
    const listbox = await screen.findByRole('listbox');

    expect(within(listbox).queryByTestId('facet-tree-chevron')).toBeNull();
    expect(within(listbox).queryByRole('button')).toBeNull();
  });
});

/**
 * The Company type dropdown: a checkbox multi-select like Level. Options come
 * from facets when the backend sends them, else from the bundled data (an
 * older backend during the deploy window, or a stale facets cache).
 */
describe('RecentJobsFilters — Company type', () => {
  const BASE_FACETS = {
    categories: [{ slug: 'software_engineering', label: 'Software Engineering', sortOrder: 0 }],
    levels: [{ slug: 'senior', label: 'Senior', sortOrder: 0, parentSlug: null }],
    subcategories: [],
  };

  async function openCompanyType(store: ReturnType<typeof createTestStore>) {
    const user = userEvent.setup();
    renderWithProviders(<RecentJobsFilters />, { store });
    await user.click(screen.getByRole('combobox', { name: 'Company type' }));
    const listbox = await screen.findByRole('listbox');
    return { user, listbox };
  }

  it('renders as a combobox named "Company type" that reads "All" when empty', async () => {
    const store = await seedRecentStore();
    renderWithProviders(<RecentJobsFilters />, { store });
    const combo = screen.getByRole('combobox', { name: 'Company type' });
    expect(combo).toHaveTextContent('All');
  });

  it('sits after Level and before Location', async () => {
    const store = await seedRecentStore();
    renderWithProviders(<RecentJobsFilters />, { store });
    const level = screen.getByRole('combobox', { name: 'Level' });
    const companyType = screen.getByRole('combobox', { name: 'Company type' });
    const location = screen.getByRole('combobox', { name: 'Location' });
    expect(
      level.compareDocumentPosition(companyType) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
    expect(
      companyType.compareDocumentPosition(location) & Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy();
  });

  it('uses the facets list when the backend sends one', async () => {
    const store = await seedRecentStore();
    await store.dispatch(
      jobsApi.util.upsertQueryData('getFacets', undefined, {
        ...BASE_FACETS,
        companyCategories: [
          { slug: 'fintech', label: 'Fintech & Trading', sortOrder: 0, parentSlug: null },
          { slug: 'big_tech', label: 'Big Tech', sortOrder: 1, parentSlug: null },
        ],
      })
    );
    const { listbox } = await openCompanyType(store);
    const options = within(listbox).getAllByRole('option');
    expect(options.map((o) => o.textContent)).toEqual(['Fintech & Trading', 'Big Tech']);
  });

  it.each([
    ['missing', undefined],
    ['empty', []],
  ])('falls back to the bundled list when the facets key is %s', async (_label, value) => {
    const store = await seedRecentStore();
    await store.dispatch(
      jobsApi.util.upsertQueryData('getFacets', undefined, {
        ...BASE_FACETS,
        companyCategories: value,
      })
    );
    const { listbox } = await openCompanyType(store);
    const options = within(listbox).getAllByRole('option');
    expect(options.map((o) => o.textContent)).toEqual(COMPANY_CATEGORIES.map((c) => c.label));
  });

  it('takes several picks as checkboxes and writes them to the slice', async () => {
    const store = await seedRecentStore();
    const { user, listbox } = await openCompanyType(store);
    await user.click(within(listbox).getByRole('option', { name: 'Big Tech' }));
    await user.click(within(listbox).getByRole('option', { name: 'AI Labs' }));

    expect(store.getState().recentJobsFilters.filters.companyCategory).toEqual([
      'big_tech',
      'ai_labs',
    ]);
    const bigTech = within(listbox).getByRole('option', { name: 'Big Tech' });
    expect(within(bigTech).getByRole('checkbox')).toBeChecked();

    // Unticking both is the "All" state.
    await user.click(within(listbox).getByRole('option', { name: 'Big Tech' }));
    await user.click(within(listbox).getByRole('option', { name: 'AI Labs' }));
    expect(store.getState().recentJobsFilters.filters.companyCategory).toBeUndefined();
  });

  it('shows each selected label as a chip when closed', async () => {
    const store = await seedRecentStore({ companyCategory: ['big_tech', 'fintech'] });
    renderWithProviders(<RecentJobsFilters />, { store });
    const chips = within(screen.getByRole('combobox', { name: 'Company type' })).getAllByRole(
      'button'
    );
    expect(chips.map((chip) => chip.textContent)).toEqual(['Big Tech', 'Fintech & Trading']);
  });

  // Five controls need about 964px in one row. Without wrap, every width from
  // 600px to about 1280px scrolled the whole page sideways. jsdom has no layout,
  // so this pins the style; the e2e CC-U1 case checks the real widths.
  it('lets the control row wrap instead of overflowing', async () => {
    const store = await seedRecentStore();
    renderWithProviders(<RecentJobsFilters />, { store });
    const row = screen.getByTestId('recent-jobs-filter-row');
    expect(row).toContainElement(screen.getByRole('combobox', { name: 'Company type' }));
    expect(row).toContainElement(screen.getByRole('combobox', { name: 'Location' }));
    expect(getComputedStyle(row).flexWrap).toBe('wrap');
  });

  it('is cleared by Reset to default search (signed out: the site defaults)', async () => {
    const store = await seedRecentStore({ companyCategory: ['big_tech'] });
    const user = userEvent.setup();
    renderWithProviders(<RecentJobsFilters />, { store });

    await user.click(screen.getByRole('button', { name: 'Reset to default search' }));

    expect(store.getState().recentJobsFilters.filters.companyCategory).toBeUndefined();
    expect(screen.getByRole('combobox', { name: 'Company type' })).toHaveTextContent('All');
  });
});

/**
 * Skeletons while the filters load. Every control would otherwise show a guess:
 * the bundled facet options before the real ones, and, signed in, the site
 * defaults before the reader's saved filters land (then a jump).
 */
describe('RecentJobsFilters — loading skeletons', () => {
  const FILTERS_LOADING = 'Loading filters';

  function deferredFacets() {
    let resolve!: () => void;
    const fetchMock = vi.fn((input: RequestInfo | URL) =>
      input === '/api/jobs/facets'
        ? new Promise<Response>((r) => {
            resolve = () =>
              r(
                new Response(
                  JSON.stringify({ categories: FALLBACK_CATEGORIES, levels: FALLBACK_LEVELS }),
                  { status: 200, headers: { 'content-type': 'application/json' } }
                )
              );
          })
        : new Promise<Response>(() => {})
    );
    vi.stubGlobal('fetch', fetchMock);
    return { release: () => resolve() };
  }

  it('shows the skeleton while the facets are pending, then the real controls', async () => {
    const facets = deferredFacets();
    try {
      renderWithProviders(<RecentJobsFilters />, { store: createTestStore() });

      expect(screen.getByRole('status', { name: FILTERS_LOADING })).toBeInTheDocument();
      expect(screen.getByTestId('recent-jobs-filters-skeleton')).toBeInTheDocument();
      // Nothing to read or click yet: no control is mounted behind it.
      expect(screen.queryByRole('combobox', { name: 'Keywords' })).not.toBeInTheDocument();
      expect(screen.queryByRole('combobox', { name: 'Job Category' })).not.toBeInTheDocument();
      // The button row is not part of the skeleton.
      expect(screen.getByRole('button', { name: 'Save default search' })).toBeInTheDocument();

      act(() => facets.release());

      expect(await screen.findByRole('combobox', { name: 'Keywords' })).toBeInTheDocument();
      for (const name of ['Job Category', 'Level', 'Company type']) {
        expect(screen.getByRole('combobox', { name })).toBeInTheDocument();
      }
      expect(screen.queryByRole('status', { name: FILTERS_LOADING })).not.toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('signed in: keeps the skeleton until the saved filters land, even with facets loaded', async () => {
    authState.isAuthenticated = true;
    // The saved-filter requests stay in flight; hydration is dispatched by hand.
    vi.stubGlobal(
      'fetch',
      vi.fn(() => new Promise<Response>(() => {}))
    );
    try {
      const store = await createFiltersStore();
      renderWithProviders(<RecentJobsFilters />, { store });

      expect(screen.getByRole('status', { name: FILTERS_LOADING })).toBeInTheDocument();
      expect(screen.queryByRole('combobox', { name: 'Level' })).not.toBeInTheDocument();

      act(() => {
        store.dispatch(setRecentJobsHydrated(true));
      });

      expect(await screen.findByRole('combobox', { name: 'Level' })).toBeInTheDocument();
      expect(screen.queryByRole('status', { name: FILTERS_LOADING })).not.toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it('a failed facets request still shows the controls, on the bundled options', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('nope', { status: 500 }))
    );
    try {
      renderWithProviders(<RecentJobsFilters />, { store: createTestStore() });
      expect(screen.getByRole('status', { name: FILTERS_LOADING })).toBeInTheDocument();

      expect(await screen.findByRole('combobox', { name: 'Company type' })).toHaveTextContent(
        'All'
      );
      expect(screen.queryByRole('status', { name: FILTERS_LOADING })).not.toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it.each([
    [false, true],
    [true, false],
  ])('reduced motion %s: pulse animation %s', (reduce, pulses) => {
    vi.stubGlobal(
      'matchMedia',
      vi.fn().mockImplementation((query: string) => ({
        matches: reduce && query === '(prefers-reduced-motion: reduce)',
        media: query,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      }))
    );
    deferredFacets();
    try {
      renderWithProviders(<RecentJobsFilters />, { store: createTestStore() });
      const bones = within(screen.getByTestId('recent-jobs-filters-skeleton')).getAllByText(
        (_text, el) => el?.classList.contains('MuiSkeleton-root') ?? false
      );
      // One keyword input plus the five controls of the filter row.
      expect(bones).toHaveLength(6);
      for (const bone of bones) {
        expect(bone.classList.contains('MuiSkeleton-pulse')).toBe(pulses);
      }
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
