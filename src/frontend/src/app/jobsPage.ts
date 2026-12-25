import { lazy } from 'react';
import { ROUTES } from '../config/routes';

const importPage = () =>
  import('../pages/RecentJobPostingsPage/RecentJobPostingsPage').then((m) => ({
    default: m.RecentJobPostingsPage,
  }));

let request: ReturnType<typeof importPage> | undefined;
const loadPage = () => (request ??= importPage());

// On a direct visit, fetch the page while the app is still starting. `lazy` below reports a failure
// when the page renders, so the empty catch only stops it from being reported here as well.
if (window.location.pathname === ROUTES.RECENT_JOBS) loadPage().catch(() => {});

export const RecentJobPostingsPage = lazy(loadPage);

/** Calls back once the page's file is in. Never calls if it fails, or if nobody has asked for it yet. */
export function onJobsPageLoaded(callback: () => void) {
  request?.then(callback, () => {});
}
