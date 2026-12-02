import { describe, it, expect, vi, beforeEach } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import React from 'react';
import { Provider } from 'react-redux';
import { createTestStore } from '../../../test/testUtils';
import { setRecentJobsHydrated } from '../../../features/filters/slices/recentJobsFiltersSlice';

// --- The three inputs the gate reads: auth, the saved-filter queries, facets ---
const auth = { isAuthenticated: false, isLoading: false };
vi.mock('../../../features/auth/useAuth', () => ({
  useAuth: () => ({
    isEnabled: true,
    isAuthenticated: auth.isAuthenticated,
    isLoading: auth.isLoading,
    user: undefined,
    login: vi.fn(),
    logout: vi.fn(),
    getToken: vi.fn(),
  }),
}));

const savedFilters = { isError: false };
const keywordLists = { isError: false };
vi.mock('../../../features/savedFilters/savedFiltersApi', async (importOriginal) => {
  const actual =
    await importOriginal<typeof import('../../../features/savedFilters/savedFiltersApi')>();
  return {
    ...actual,
    useGetSavedFiltersQuery: () => savedFilters,
    useGetKeywordListsQuery: () => keywordLists,
  };
});

const facets = { isLoading: false };
vi.mock('../../../features/jobs/jobsApi', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../../features/jobs/jobsApi')>();
  return { ...actual, useGetFacetsQuery: () => facets };
});

import { useRecentJobsFiltersReady } from '../../../features/filters/useRecentJobsFiltersReady';

function renderGate() {
  const store = createTestStore();
  const wrapper = ({ children }: { children: React.ReactNode }) =>
    React.createElement(Provider, { store, children } as React.ComponentProps<typeof Provider>);
  return { store, ...renderHook(() => useRecentJobsFiltersReady(), { wrapper }) };
}

describe('useRecentJobsFiltersReady', () => {
  beforeEach(() => {
    auth.isAuthenticated = false;
    auth.isLoading = false;
    savedFilters.isError = false;
    keywordLists.isError = false;
    facets.isLoading = false;
  });

  it('is not ready while auth is still loading', () => {
    auth.isLoading = true;
    expect(renderGate().result.current).toBe(false);
  });

  it('signed out: ready once the facets have settled', () => {
    facets.isLoading = true;
    const { result, rerender } = renderGate();
    expect(result.current).toBe(false);

    facets.isLoading = false;
    rerender();
    expect(result.current).toBe(true);
  });

  it('signed in: waits for the saved filters to land on the slice, not just the facets', () => {
    auth.isAuthenticated = true;
    const { result, store } = renderGate();
    // Facets loaded, but the slice still holds the site defaults.
    expect(result.current).toBe(false);

    act(() => {
      store.dispatch(setRecentJobsHydrated(true));
    });
    expect(result.current).toBe(true);
  });

  it('signed in and hydrated, still waits for the facets', () => {
    auth.isAuthenticated = true;
    facets.isLoading = true;
    const { result, store } = renderGate();
    act(() => {
      store.dispatch(setRecentJobsHydrated(true));
    });
    expect(result.current).toBe(false);
  });

  it.each([
    ['saved filters', savedFilters],
    ['keyword lists', keywordLists],
  ])('a failed %s request releases the gate (no skeletons forever)', (_name, query) => {
    auth.isAuthenticated = true;
    query.isError = true;
    expect(renderGate().result.current).toBe(true);
  });
});
