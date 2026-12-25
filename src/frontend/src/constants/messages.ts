/**
 * User-facing message constants
 *
 * Centralizes all user-facing messages for easier maintenance,
 * consistency, and potential future i18n support.
 */

export const EMPTY_STATE_MESSAGES = {
  NO_JOBS_TITLE: 'No jobs found matching your filters',

  NO_JOBS_HINT: 'Try adjusting your filters or extending the time window',

  /**
   * Message shown when all jobs have been loaded in infinite scroll
   * @param count - Total number of jobs loaded
   */
  ALL_LOADED: (count: number) => `All ${count} jobs loaded`,

  /**
   * Retry label on the inline error shown when fetching the NEXT page fails.
   * The rows already loaded stay on screen behind it.
   */
  RETRY_NEXT_PAGE: 'Try again',
} as const;

export const ARIA_LABELS = {
  /**
   * Loading skeleton during infinite scroll
   */
  LOADING_MORE_JOBS: 'Loading more jobs',

  SCROLL_TO_TOP: 'Scroll to top',
} as const;

export const ERROR_MESSAGES = {
  LOAD_JOBS_FAILED: 'Failed to load job postings. Please try again later.',
} as const;

/**
 * Sign-in prompt overlay messages
 * Shown to signed-out users on job list views to encourage sign-up
 */
export const SIGN_IN_OVERLAY_MESSAGES = {
  TITLE: 'Sign in to view more jobs.',

  SUBTITLE: 'No spam emails and free.',

  BUTTON_TEXT: 'Sign In',

  ARIA_LABEL: 'Sign in prompt',
} as const;

/**
 * Sign-in prompt modal messages
 * Shown to signed-out users in modal contexts (e.g. feature voting) where
 * an inline overlay is not appropriate. Kept separate from
 * SIGN_IN_OVERLAY_MESSAGES so modal copy can differ without coupling.
 */
export const SIGN_IN_MODAL_MESSAGES = {
  TITLE: 'Sign in to vote',
  SUBTITLE: 'Your upvote helps prioritize what we build next.',
  BUTTON_TEXT: 'Sign In',
} as const;
