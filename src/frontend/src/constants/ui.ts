/**
 * Configuration constants for infinite scrolling functionality
 * Used by RecentJobsList component and useInfiniteScroll hook
 */
export const INFINITE_SCROLL_CONFIG = {
  /**
   * Initial number of jobs to display on page load
   * Higher value = faster initial perceived performance but longer first render
   */
  INITIAL_BATCH_SIZE: 50,

  /**
   * Number of jobs to load on each scroll trigger
   * Lower value = more frequent loading, higher value = less frequent scrolling
   */
  SUBSEQUENT_BATCH_SIZE: 25,

  /**
   * Root margin for IntersectionObserver (prefetch distance)
   * Triggers loading before sentinel becomes visible
   */
  SENTINEL_ROOT_MARGIN: '200px',

  /**
   * Threshold for IntersectionObserver
   * 0.1 = trigger when 10% of sentinel is visible
   */
  SENTINEL_THRESHOLD: 0.1,

  /**
   * Number of skeleton cards to show while loading next batch
   */
  SKELETON_COUNT: 3,

  /**
   * Scroll position (in pixels) after which BackToTopButton appears
   */
  BACK_TO_TOP_THRESHOLD: 500,

  /**
   * Debounce delay for scroll event listener (in milliseconds)
   */
  SCROLL_DEBOUNCE_MS: 100,
} as const;

/**
 * Configuration for the windowed (virtualized) rendering of the Recent Jobs
 * list and of long company job lists. On Recent Jobs it works WITH
 * `INFINITE_SCROLL_CONFIG`, not instead of it: infinite scroll still decides how
 * many jobs are *in* the list, while these values decide how many of them are
 * *mounted as DOM nodes* at any scroll depth.
 *
 * No value here is a rendered size, so none is a RESPONSIVE token: the
 * estimate is only the seed the virtualizer uses before an item has been
 * measured, and every mounted row is re-measured from its real box (via
 * `measureElement`) on mount and on resize. A phone's shorter cards therefore
 * self-correct within one frame instead of needing a mobile-specific number.
 */
export const VIRTUAL_LIST_CONFIG = {
  /**
   * Seed height, in px, for a not-yet-measured `JobListingCard`. Roughly a
   * desktop card (logo/title header + one chip row + enrichment chips + the
   * "Posted x ago" caption + card padding and bottom margin). Only affects
   * unvisited regions: the scrollbar length, and which job a restored scroll
   * offset lands on after the reader jumped over them.
   */
  ESTIMATED_CARD_HEIGHT: 200,

  /**
   * Rows rendered above and below the viewport. Keeps a buffer mounted so fast
   * scrolling never shows blank space, and gives keyboard `Tab` traversal some
   * runway past the visible edge before it runs out of mounted rows.
   */
  OVERSCAN: 6,

  /**
   * Company job lists up to this long mount every card, as they always have. A
   * short list is cheap to draw, and drawing all of it keeps the browser's
   * find-in-page and screen-reader heading navigation working on every job.
   * More than half of the boards fit under this.
   */
  VIRTUALIZE_ABOVE: 50,
} as const;

/**
 * Configuration for incremental (infinite-scroll) rendering of a grid of large
 * cards whose data is already in memory (the Company List grid).
 *
 * The data is fully loaded, so this is purely about how many cards we render at
 * once — not network loading. Batches are intentionally smaller than
 * INFINITE_SCROLL_CONFIG (which is tuned for compact job rows): these cards are
 * larger, and INITIAL_BATCH_SIZE: 50 would mount far more of them up front than
 * the first screen shows, defeating the purpose.
 */
export const CARD_GRID_INFINITE_SCROLL_CONFIG = {
  /**
   * Number of cards rendered on initial mount (and after the search query
   * changes).
   */
  INITIAL_BATCH_SIZE: 10,

  /**
   * Number of additional cards revealed each time the sentinel scrolls into
   * view.
   */
  SUBSEQUENT_BATCH_SIZE: 10,
} as const;

/**
 * Configuration for the SignInOverlay shown on job lists when signed out.
 * Purpose: limit visible jobs to encourage sign-up while still providing a preview.
 */
export const SIGN_IN_OVERLAY_CONFIG = {
  /**
   * Maximum number of jobs a signed-out visitor can see on any list before the
   * SignInOverlay takes over. Applies uniformly to the recent jobs page, the
   * companies page list, and the graph-bucket modal.
   */
  SIGNED_OUT_JOB_LIMIT: 12,

  /**
   * Height (in pixels) of the gradient fade that sits above the CTA.
   * The gradient transitions from transparent to the container background color
   * so the last visible jobs appear to fade into the page.
   */
  GRADIENT_HEIGHT: 120,
} as const;
