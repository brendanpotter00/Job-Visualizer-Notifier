import { useEffect, useCallback, useState } from 'react';
import { useLocation } from 'react-router-dom';
import { useAppDispatch, useAppSelector } from '../app/hooks';
import { setSelectedCompanyId } from '../features/app/appSlice';
import { useGetJobsForCompanyQuery } from '../features/jobs/jobsApi';
import { getInitialCompanyId, getRawCompanyParam } from '../lib/url';
import { ROUTES } from '../config/routes';
import { extractErrorMessage } from '../lib/errors';
import { useAuth } from '../features/auth/useAuth';
import { CUSTOM_COMPANIES_CONFIG } from '../config/customCompanies';
import { useGetUserCompaniesQuery } from '../features/userCompanies/userCompaniesApi';
import { selectUserCompanyIdSet } from '../features/userCompanies/effectiveCompanies';
import { isCustomCompanyId } from '../features/userCompanies/customJobsClient';

/** RTK Query's numeric HTTP status, when the error carries one. */
function statusOf(error: unknown): number | undefined {
  if (typeof error !== 'object' || error === null || !('status' in error)) return undefined;
  const status = (error as { status: unknown }).status;
  return typeof status === 'number' ? status : undefined;
}

/**
 * Custom hook for managing company selection initialization and job loading
 *
 * Responsibilities:
 * - Initialize selected company from URL on each arrival (Companies page only)
 * - Load jobs once that company is selected, and whenever the selection changes
 *   after that (Companies page only)
 * - Provide retry functionality for failed requests
 *
 * Note: This hook only runs on the Companies page to prevent
 * unnecessary API calls on other pages. Uses RTK Query for automatic
 * caching and request deduplication.
 *
 * @returns Object containing loading state, error message, retry handler, jobs, and metadata
 */
export function useCompanyLoader() {
  const location = useLocation();
  const dispatch = useAppDispatch();
  const selectedCompanyId = useAppSelector((state) => state.app.selectedCompanyId);

  // Only run on Companies page
  const isCompaniesPage = location.pathname === ROUTES.COMPANIES;

  const { isAuthenticated, isLoading: authLoading } = useAuth();
  // The subscription that puts the caller's own boards in the store, so
  // `/companies` has them even for a user who never opens `/add-companies`.
  // BOTH skips are load-bearing, for the reasons documented at
  // `RecentJobsFilters.tsx`: signed out the endpoint is authed and would 401 on
  // every anonymous load, and flag-off means the feature makes no network calls.
  const ownedCompanies = useGetUserCompaniesQuery(undefined, {
    skip: !isAuthenticated || !CUSTOM_COMPANIES_CONFIG.isEnabled,
  });
  const userCompanyIds = useAppSelector(selectUserCompanyIdSet);

  // THE COLD-LOAD GATE, and the reason it keys off the RAW parameter.
  //
  // `?company=u-abc123` cannot be validated until an authenticated query
  // resolves, so the initial selection has to wait for it — otherwise
  // `getInitialCompanyId` answers `spacex`, `useURLSync` rewrites the URL, and
  // the deep link is destroyed before it could ever work. But making EVERY
  // visitor wait on an authed query before `/companies` picks a company would
  // slow down the page for everyone, including signed-out ones. So the wait is
  // scoped to the only case that needs it: a `?company=` value that is shaped
  // like a custom board id. Public deep links never wait on the owned list.
  const rawCompanyParam = isCompaniesPage ? getRawCompanyParam() : null;
  const needsOwnedIds =
    CUSTOM_COMPANIES_CONFIG.isEnabled &&
    rawCompanyParam !== null &&
    isCustomCompanyId(rawCompanyParam);
  const ownedIdsReady =
    !needsOwnedIds ||
    (!authLoading && (!isAuthenticated || ownedCompanies.isSuccess || ownedCompanies.isError));

  // WHICH COMPANY THIS VISIT OPENS ON, and why the jobs query waits for it.
  //
  // On arrival the store still names the last company shown (SpaceX on a fresh
  // load) and only learns the URL's company from the effect below. A query that
  // runs before then downloads the wrong company's whole job list.
  //
  //   undefined  the URL has not been read yet
  //   an id      read, and on its way into the store
  //   null       in the store; from here on the selection is the user's
  //
  // The URL is read ONCE per arrival. Reading it again when the selection or the
  // owned ids change would overwrite whatever the user has since selected.
  const canReadUrl = isCompaniesPage && ownedIdsReady;
  const [arrivingId, setArrivingId] = useState<string | null>();
  if (!canReadUrl) {
    if (arrivingId !== undefined) setArrivingId(undefined);
  } else if (arrivingId === undefined) {
    setArrivingId(getInitialCompanyId(userCompanyIds));
  } else if (arrivingId === selectedCompanyId) {
    setArrivingId(null);
  }
  useEffect(() => {
    if (arrivingId) dispatch(setSelectedCompanyId(arrivingId));
  }, [arrivingId, dispatch]);
  const hasArrived = arrivingId === null;

  // RTK Query hook - automatically fetches on mount and when companyId changes
  const { data, isLoading, error, refetch } = useGetJobsForCompanyQuery(
    { companyId: selectedCompanyId },
    { skip: !hasArrived }
  );

  // Memoized retry handler
  const handleRetry = useCallback(() => {
    refetch();
  }, [refetch]);

  return {
    // Waiting for the company is a load, not an empty page: without this the
    // chart would render zero jobs, or the last company's, for a beat.
    isLoading: isLoading || (isCompaniesPage && !hasArrived),
    error: error ? extractErrorMessage(error, 'Unknown error') : undefined,
    /** HTTP status behind `error`, so the page can tell 401/403 from a failure. */
    errorStatus: statusOf(error),
    handleRetry,
    jobs: data?.jobs || [],
    metadata: data?.metadata,
  };
}
