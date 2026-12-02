import { useAppSelector } from '../../app/hooks';
import { useAuth } from '../auth/useAuth';
import { useGetFacetsQuery } from '../jobs/jobsApi';
import { useGetKeywordListsQuery, useGetSavedFiltersQuery } from '../savedFilters/savedFiltersApi';
import { selectRecentJobsFiltersHydrated } from './selectors/recentJobsSelectors';

/**
 * Whether the Recent page's filter controls can show real values yet.
 *
 * Until then the page shows skeletons in their place, because every control
 * would otherwise show a guess:
 *
 * - **Auth.** Before it resolves, nobody knows whose filters these are.
 * - **The reader's saved filters.** Signed in, the slice holds the site
 *   defaults ("All", "All time") until `useHydrateSavedFilters` writes the
 *   saved ones, so the controls would show the defaults and then jump. This is
 *   the same gate `useRecentJobsSearch` waits on before its first request:
 *   the slice's `hydrated` flag, or either request failing (a 500 must not
 *   leave the reader on skeletons for good; the filters then keep the defaults).
 * - **The facets** (`GET /api/jobs/facets`), the Job Category, Level and
 *   Company type options. Settled means loaded OR failed: a failure falls back
 *   to the bundled options, as it always has.
 *
 * The RTK Query hooks dedupe against the subscriptions already mounted
 * app-wide, so this issues no requests of its own.
 */
export function useRecentJobsFiltersReady(): boolean {
  const { isAuthenticated, isLoading: authLoading } = useAuth();
  const hydrated = useAppSelector(selectRecentJobsFiltersHydrated);
  const savedFilters = useGetSavedFiltersQuery(undefined, { skip: !isAuthenticated });
  const keywordLists = useGetKeywordListsQuery(undefined, { skip: !isAuthenticated });
  const { isLoading: facetsLoading } = useGetFacetsQuery();

  const savedFiltersReady =
    !isAuthenticated || hydrated || savedFilters.isError || keywordLists.isError;
  return !authLoading && savedFiltersReady && !facetsLoading;
}
