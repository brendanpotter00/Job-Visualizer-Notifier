import { useDispatch, useSelector } from 'react-redux';
import type { TypedUseSelectorHook } from 'react-redux';
import type { RootState, AppDispatch } from './store';
import { useEffect, useRef } from 'react';
import { useLocation } from 'react-router-dom';
import { getRawCompanyParam, updateURLWithCompany } from '../lib/url';
import { ROUTES } from '../config/routes';

/**
 * Typed useDispatch hook
 */
export const useAppDispatch: () => AppDispatch = useDispatch;

/**
 * Typed useSelector hook
 */
export const useAppSelector: TypedUseSelectorHook<RootState> = useSelector;

/**
 * Custom hook to synchronize selected company to URL
 *
 * Adds a history entry when the selected company changes in Redux state and
 * the URL does not name it yet.
 * Only runs on the Companies page to prevent company query params
 * from appearing on other pages.
 */
export function useURLSync(): void {
  const location = useLocation();
  const selectedCompanyId = useAppSelector((state) => state.app.selectedCompanyId);
  const lastSyncedId = useRef(selectedCompanyId);

  // Only run on Companies page
  const isCompaniesPage = location.pathname === ROUTES.COMPANIES;

  useEffect(() => {
    if (!isCompaniesPage) return;

    // Only a CHANGE of company belongs in the URL. Arriving on the page is not
    // one: the store still names the last company, and the URL is about to win.
    if (lastSyncedId.current === selectedCompanyId) return;
    lastSyncedId.current = selectedCompanyId;

    // The change came from the URL itself (a link, Back or Forward). Pushing it
    // again would cost the user an extra Back press and wipe out Forward.
    if (getRawCompanyParam() === selectedCompanyId) return;

    updateURLWithCompany(selectedCompanyId);
  }, [selectedCompanyId, isCompaniesPage]);
}

// Re-export custom hooks for convenience
export { useCompanyLoader } from '../hooks/useCompanyLoader';
export { useBrowserNavigation } from '../hooks/useBrowserNavigation';
