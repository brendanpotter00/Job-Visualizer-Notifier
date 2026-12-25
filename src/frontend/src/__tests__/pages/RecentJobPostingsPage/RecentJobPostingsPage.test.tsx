import { describe, it, expect, vi, beforeEach } from 'vitest';
import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { renderWithProviders } from '../../../test/testUtils';
import { RecentJobPostingsPage } from '../../../pages/RecentJobPostingsPage/RecentJobPostingsPage';
import { useRecentJobsSearch } from '../../../features/jobs/hooks/useRecentJobsSearch';
import type { RecentJobsSearch } from '../../../features/jobs/hooks/useRecentJobsSearch';
import { resolveResultTotal } from '../../../features/jobs/resultTotal';
import type { Job } from '../../../types';

/**
 * The page is now a shell over ONE `useRecentJobsSearch()` call: it picks between
 * "awaiting deploy", "initial error", and "data", and hands the whole search
 * object to the list. So the hook is the seam these tests mock — every branch is
 * a different return value from it, and nothing here touches the network.
 */
vi.mock('../../../features/jobs/hooks/useRecentJobsSearch', () => ({
  useRecentJobsSearch: vi.fn(),
}));

// Children with their own test files are stubbed so assertions stay pinned to
// the page shell. Nothing is left unstubbed on purpose any more: the metric row
// used to be, so the counts wiring could be proved here, and it no longer exists.
vi.mock('../../../components/recent-jobs-page/RecentJobsFilters', () => ({
  RecentJobsFilters: () => <div data-testid="recent-jobs-filters" />,
}));

/** The `search` object the list stub was handed on its last render. */
let listSearchProp: RecentJobsSearch | null = null;

vi.mock('../../../components/recent-jobs-page/RecentJobsList/RecentJobsList', () => ({
  RecentJobsList: ({ search }: { search: RecentJobsSearch }) => {
    listSearchProp = search;
    return <div data-testid="recent-jobs-list" data-job-count={String(search.jobs.length)} />;
  },
}));

const retry = vi.fn();
const fetchNextPage = vi.fn();

function makeJob(id: string): Job {
  const seen = new Date().toISOString();
  return {
    id,
    source: 'backend-scraper',
    company: 'spacex',
    title: 'Software Engineer',
    location: 'Hawthorne, CA',
    createdAt: seen,
    firstSeenAt: seen,
    url: `https://example.com/job/${id}`,
    raw: {},
  };
}

/** A healthy, idle search result; each test overrides only what it is about. */
function mockSearch(overrides: Partial<RecentJobsSearch> = {}): RecentJobsSearch {
  const base: RecentJobsSearch = {
    jobs: [],
    counts: null,
    displayedJobs: [],
    resultTotal: { kind: 'unknown' },
    isInitialLoading: false,
    isRefreshing: false,
    isFetchingNextPage: false,
    hasNextPage: false,
    fetchNextPage,
    error: null,
    errorScope: null,
    isAwaitingDeploy: false,
    retry,
    ...overrides,
  };
  // Derived by the hook, never stated by its callers — so the mock derives them
  // too rather than letting a test hand the page a combination the hook cannot
  // produce. The signed-out cap does not apply here: this suite renders the page
  // signed in, and a test that needs a capped view states `displayedJobs`.
  const displayedJobs = overrides.displayedJobs ?? base.jobs;
  const result: RecentJobsSearch = {
    ...base,
    displayedJobs,
    resultTotal:
      overrides.resultTotal ??
      resolveResultTotal(base.counts, displayedJobs.length, !base.hasNextPage),
  };
  vi.mocked(useRecentJobsSearch).mockReturnValue(result);
  return result;
}

describe('RecentJobPostingsPage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    listSearchProp = null;
  });

  describe('awaiting the backend deploy', () => {
    it('renders the waiting copy instead of an error banner', () => {
      // Frontend and backend deploy independently; a 404 in that window is a wait,
      // not a failure, and must never read as one.
      mockSearch({ isAwaitingDeploy: true, isInitialLoading: true });
      renderWithProviders(<RecentJobPostingsPage />, { initialEntries: ['/'] });

      expect(screen.getByRole('progressbar', { name: /Finishing an update/i })).toBeInTheDocument();
      expect(screen.queryByRole('alert')).not.toBeInTheDocument();
      expect(screen.queryByTestId('recent-jobs-list')).not.toBeInTheDocument();
    });

    it('still suppresses the banner if an error survives alongside the grace window', () => {
      // The hook nulls `error` while the grace window is open, but the page must
      // not depend on that: `isAwaitingDeploy` alone decides this branch, so a
      // regression upstream degrades to "still loading", never to a false outage.
      mockSearch({ isAwaitingDeploy: true, error: 'Not Found', errorScope: 'initial' });
      renderWithProviders(<RecentJobPostingsPage />, { initialEntries: ['/'] });

      expect(screen.getByRole('progressbar', { name: /Finishing an update/i })).toBeInTheDocument();
      expect(screen.queryByRole('alert')).not.toBeInTheDocument();
      expect(screen.queryByText('Not Found')).not.toBeInTheDocument();
    });
  });

  describe('initial error', () => {
    it('renders the decoded message as a real error, not an empty result', () => {
      // "No jobs found" for what is actually an outage sends the reader off to
      // change filters that were never the problem (2026-08-10 follow-up), so the
      // list — which owns the empty state — must not render at all here.
      mockSearch({ error: 'boom', errorScope: 'initial', jobs: [] });
      renderWithProviders(<RecentJobPostingsPage />, { initialEntries: ['/'] });

      expect(screen.getByRole('alert')).toHaveTextContent('boom');
      // Nothing above the banner may claim a result. This used to be about the
      // metric row rendering an em-dash rather than a confident 0 next to a
      // message that says the request was REJECTED; with the row gone the
      // requirement survives as "no number at all".
      expect(screen.queryByText('0')).not.toBeInTheDocument();
      // The list owns the empty state, so it must not render — that is the whole
      // point of surfacing an error instead.
      expect(screen.queryByTestId('recent-jobs-list')).not.toBeInTheDocument();
      // The FILTERS, however, stay. They are persisted across reloads, so when
      // the request failed because of the filter set itself (too many companies,
      // too many keywords, a rejected value), unmounting them would leave the
      // reader with a Retry that reissues the same rejected request forever and
      // no way to widen out of it.
      expect(screen.getByTestId('recent-jobs-filters')).toBeInTheDocument();
    });

    it('retries through the hook when the banner’s Retry is pressed', async () => {
      mockSearch({ error: 'boom', errorScope: 'initial' });
      renderWithProviders(<RecentJobPostingsPage />, { initialEntries: ['/'] });

      await userEvent.click(screen.getByRole('button', { name: /retry/i }));

      expect(retry).toHaveBeenCalledTimes(1);
    });

    it('keeps the rows and skips the banner when a LATER page fails', () => {
      // A next-page failure is the list's business: it shows an inline retry under
      // the rows already loaded. Swapping the whole page for a banner would throw
      // away everything the reader had scrolled through.
      mockSearch({ jobs: [makeJob('1')], error: 'boom', errorScope: 'nextPage' });
      renderWithProviders(<RecentJobPostingsPage />, { initialEntries: ['/'] });

      expect(screen.getByTestId('recent-jobs-list')).toBeInTheDocument();
      expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    });
  });

  describe('data', () => {
    it('renders the heading, metrics, filters, and list', () => {
      mockSearch({
        jobs: [makeJob('1'), makeJob('2')],
        counts: { total: 2, last24h: 2, last3h: 1 },
      });
      renderWithProviders(<RecentJobPostingsPage />, { initialEntries: ['/'] });

      expect(
        screen.getByRole('heading', { name: /Recent Job Postings/i, level: 1 })
      ).toBeInTheDocument();
      // The company caption under the title is gone, in every variant.
      expect(screen.queryByText(/Showing jobs from/i)).not.toBeInTheDocument();
      expect(screen.getByTestId('recent-jobs-filters')).toBeInTheDocument();
      expect(screen.getByTestId('recent-jobs-list')).toHaveAttribute('data-job-count', '2');
    });
  });

});
