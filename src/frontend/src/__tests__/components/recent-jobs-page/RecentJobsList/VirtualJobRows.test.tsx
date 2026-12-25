import { describe, it, expect, vi, beforeAll, afterAll, afterEach } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import { VirtualJobRows } from '../../../../components/recent-jobs-page/RecentJobsList/VirtualJobRows';
import { VIRTUAL_LIST_CONFIG } from '../../../../constants/ui';
import type { Job } from '../../../../types';

// Called once by each card each time it renders, so it counts card renders.
const cardRendered = vi.fn();
vi.mock('../../../../features/analytics/useTrackApplyClick', () => ({
  useTrackApplyClick: (job: Job, surface: string | undefined) => {
    cardRendered(job.id, surface);
    return () => {};
  },
}));

/**
 * jsdom performs no layout, so every element reports `offsetHeight: 0` and the
 * virtualizer would conclude that all rows fit on screen — rendering the whole
 * list and hiding the very regression these tests exist to catch. Pinning a
 * height makes the windowing math real: with jsdom's 768px viewport the range
 * is a handful of rows plus the overscan buffer, exactly as in a browser.
 */
const MOCK_CARD_HEIGHT = 200;
let cardHeight = MOCK_CARD_HEIGHT;
let originalOffsetHeight: PropertyDescriptor | undefined;

beforeAll(() => {
  originalOffsetHeight = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'offsetHeight');
  Object.defineProperty(HTMLElement.prototype, 'offsetHeight', {
    configurable: true,
    get: () => cardHeight,
  });
});

afterEach(() => {
  cardHeight = MOCK_CARD_HEIGHT;
  window.scrollY = 0;
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

afterAll(() => {
  if (originalOffsetHeight) {
    Object.defineProperty(HTMLElement.prototype, 'offsetHeight', originalOffsetHeight);
  } else {
    Reflect.deleteProperty(HTMLElement.prototype, 'offsetHeight');
  }
});

function createMockJobs(count: number): Job[] {
  return Array.from({ length: count }, (_, i) => {
    const createdAt = new Date(Date.now() - i * 1000).toISOString();
    return {
      id: `job-${i}`,
      title: `Software Engineer ${i}`,
      // A REAL first-party id, not a synthetic one. `JobListingCard` resolves an
      // unrecognized id against the signed-in user's own boards, which needs a
      // Redux Provider — a dependency this list test has no reason to take on,
      // and which production never hits here (the Recent Jobs feed only fans out
      // over `COMPANIES`).
      company: 'spacex',
      location: 'Remote',
      employmentType: 'Full-time',
      createdAt,
      firstSeenAt: createdAt,
      url: `https://example.com/job-${i}`,
      team: 'Backend',
      tags: [],
      isRemote: true,
      source: 'backend-scraper' as const,
      raw: {},
    };
  });
}

function scrollTo(y: number) {
  act(() => {
    window.scrollY = y;
    window.dispatchEvent(new Event('scroll'));
  });
}

function mountedRowCount() {
  return screen.queryAllByRole('listitem').length;
}

/**
 * These tests hand the virtualizer the FULL array — no upstream slice — so the
 * mounted count is bounded by the virtualizer alone. (An earlier version passed
 * a pre-sliced 50-row window, which made "bounded" true no matter what the
 * component did.)
 */
describe('VirtualJobRows', () => {
  it('mounts only a viewport-sized window of a 29,000-row list', () => {
    const jobs = createMockJobs(29000);

    render(<VirtualJobRows jobs={jobs} totalCount={jobs.length} surface="recent" />);

    expect(mountedRowCount()).toBeGreaterThan(0);
    expect(mountedRowCount()).toBeLessThanOrEqual(60);
  });

  it('renders a spacer tall enough for every row, not just the mounted ones', () => {
    const { container } = render(
      <VirtualJobRows jobs={createMockJobs(1000)} totalCount={1000} surface="recent" />
    );

    const list = container.querySelector('[role="list"]') as HTMLElement;
    // 1000 rows * 200px, give or take rows still on the estimate. The height
    // arrives through an emotion class, so read the resolved value.
    const height = parseInt(window.getComputedStyle(list).height, 10);
    expect(height).toBeGreaterThan(150000);
  });

  it('advertises the FULL list length to assistive tech, not the rows loaded so far', () => {
    // The caller has walked 50 keyset rows of a 4,000-row filtered result set
    // (`RecentJobsList` passes the server's own `counts.total`). Announcing the
    // 50 instead would tell a screen-reader user they are at the end of the list
    // while 3,950 matching rows are still one scroll away.
    render(<VirtualJobRows jobs={createMockJobs(50)} totalCount={4000} surface="recent" />);

    const rows = screen.getAllByRole('listitem');
    expect(rows[0]).toHaveAttribute('aria-setsize', '4000');
    expect(rows[0]).toHaveAttribute('aria-posinset', '1');
    expect(rows[1]).toHaveAttribute('aria-posinset', '2');
  });

  it('announces an UNKNOWN total as -1 rather than as the rows in hand', () => {
    // `totalCount: null` is "page 1 has not landed, or its failure nulled the
    // counts" — nothing has measured the result set. -1 is ARIA's own value for
    // "the total number of items is unknown"; a plausible number would be a claim
    // no part of the system made.
    render(<VirtualJobRows jobs={createMockJobs(50)} totalCount={null} surface="recent" />);

    const rows = screen.getAllByRole('listitem');
    expect(rows[0]).toHaveAttribute('aria-setsize', '-1');
    expect(rows[0]).not.toHaveAttribute('aria-setsize', '50');
    // Position within the loaded rows is still real and still announced.
    expect(rows[0]).toHaveAttribute('aria-posinset', '1');
  });

  it('survives the row set shrinking underneath it', () => {
    // On a filter change RTK Query swaps `data` to the NEW filter set's pages,
    // which is routinely shorter than what was on screen — page 1 of a narrower
    // search replacing five loaded pages of a wider one. So the list genuinely
    // gets SHORTER between renders while the virtual items computed from the
    // previous render still carry the old, larger indices. See the guard's own
    // note in `VirtualJobRows.tsx`; deleting it renders `undefined.id` and throws.
    const { rerender, container } = render(
      <VirtualJobRows jobs={createMockJobs(1000)} totalCount={1000} surface="recent" />
    );
    expect(mountedRowCount()).toBeGreaterThan(0);

    expect(() =>
      rerender(<VirtualJobRows jobs={createMockJobs(3)} totalCount={3} surface="recent" />)
    ).not.toThrow();

    expect(mountedRowCount()).toBe(3);
    expect(container.querySelector('[role="list"]')).toHaveAttribute('data-client-window', '3');
  });

  it('scrolling draws only the cards that come into range, not the ones already there', () => {
    render(<VirtualJobRows jobs={createMockJobs(500)} totalCount={500} surface="recent" />);
    const before = new Set(screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent));
    cardRendered.mockClear();

    scrollTo(5 * MOCK_CARD_HEIGHT);

    const after = screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent);
    const arrived = after.filter((title) => !before.has(title));
    expect(arrived.length).toBeGreaterThan(0);
    expect(cardRendered).toHaveBeenCalledTimes(arrived.length);
  });

  it('shows the same jobs when it remounts at the same scroll offset (the Back button)', () => {
    // jsdom has no ResizeObserver, which is how cards that scroll into view get
    // measured, and it reports every element at the top. Stand in for both.
    let pending: Array<() => void> = [];
    vi.stubGlobal(
      'ResizeObserver',
      class {
        callback: (entries: Array<{ target: Element }>) => void;
        constructor(callback: (entries: Array<{ target: Element }>) => void) {
          this.callback = callback;
        }
        observe(target: Element) {
          pending.push(() => this.callback([{ target }]));
        }
        unobserve() {}
        disconnect() {}
      }
    );
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(
      () => ({ top: -window.scrollY }) as DOMRect
    );
    const measure = () =>
      act(() => {
        const due = pending;
        pending = [];
        due.forEach((report) => report());
      });

    // Taller than the estimate: with estimates alone, the same offset falls on a later job.
    cardHeight = VIRTUAL_LIST_CONFIG.ESTIMATED_CARD_HEIGHT + 40;
    const jobs = createMockJobs(500).map((job) => ({ ...job, id: `back-${job.id}` }));
    const list = <VirtualJobRows jobs={jobs} totalCount={500} surface="recent" />;
    const titles = () => screen.getAllByRole('heading', { level: 3 }).map((h) => h.textContent);

    const { unmount } = render(list);
    for (let y = 0; y <= 20000; y += 1000) {
      scrollTo(y);
      measure();
    }
    const before = titles();
    // 20,000px of 240px cards: the first one on screen is row 83.
    expect(before).toContain('Software Engineer 83');
    unmount();
    render(list);
    measure();

    expect(titles()).toEqual(before);
  });

  it('hands its surface to every card, for the apply-click log', () => {
    cardRendered.mockClear();
    render(<VirtualJobRows jobs={createMockJobs(100)} totalCount={100} surface="company" />);

    expect(new Set(cardRendered.mock.calls.map(([, surface]) => surface))).toEqual(
      new Set(['company'])
    );
  });

  it('renders nothing but an empty list container for an empty array', () => {
    const { container } = render(<VirtualJobRows jobs={[]} totalCount={0} surface="recent" />);

    expect(container.querySelector('[role="list"]')).toBeInTheDocument();
    expect(mountedRowCount()).toBe(0);
  });
});
