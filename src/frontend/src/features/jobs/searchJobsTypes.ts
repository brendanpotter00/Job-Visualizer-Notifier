/**
 * Wire and cache types for `GET /api/jobs/search`.
 *
 * Kept out of `jobsApi.ts` so the endpoint definition there stays readable.
 */

import type { BackendJobListing } from '../../api/types.ts';
import type { Job } from '../../types';

/**
 * Header metrics, returned with page 1 only.
 *
 * `total` is `null` when the server DEFERS the exact filtered count, the expensive
 * half of a filtered page-1 search. Demo mode still sends a real number. The two
 * recency counts are always present and are scoped to the companies the reader
 * follows (the `companies` argument) and to NOTHING else.
 *
 * Nothing on screen renders these, but do not prune them: the validator requires
 * them, `total` feeds the list's `aria-setsize` via `resultTotal.ts`, and the
 * WebMCP `search_jobs` tool returns all three.
 */
export interface SearchJobsCounts {
  total: number | null;
  last24h: number;
  last3h: number;
}

/**
 * The response envelope AFTER `validateSearchJobsResponse` has normalized it —
 * job rows still untransformed, but the header metrics renamed.
 *
 * NOT byte-for-byte the wire shape: the endpoint sends the metrics as `meta`
 * (`{filteredTotal, countLast24h, countLast3h}` — see `JobSearchResponse` in
 * `api/models.py`), and the validator both renames the key to `counts` and maps
 * the three fields onto `SearchJobsCounts`. The rename happens in exactly one
 * place; nothing downstream of the validator ever sees `meta`.
 */
export interface SearchJobsResponseBody {
  jobs: BackendJobListing[];
  /**
   * `null` means END OF WALK — the only termination signal. Present iff the page
   * came back full, so a trailing exactly-full page costs one extra request that
   * returns an empty array.
   *
   * In the BODY rather than a header (`/api/jobs` uses `X-Next-Cursor`) because a
   * header has to survive three separate hops — the Vercel proxy's explicit
   * re-emit, FastAPI `expose_headers`, and `vercel.json`'s
   * `Access-Control-Expose-Headers` — and missing any one of them fails silently:
   * the page renders and the walk just stops.
   */
  nextCursor: string | null;
  /** Absent on cursor pages; the counts describe the filter set, not the page. */
  counts?: SearchJobsCounts;
}

/**
 * The arguments that identify one search — and therefore one RTK Query cache
 * entry. Every list is sorted and every empty list is `undefined` rather than
 * `[]`, so two filter states that mean the same thing serialize to the same key
 * (see `buildSearchJobsArgs`).
 */
export interface SearchJobsArgs {
  /** Company ids to include. Omitted = every company the user can see. */
  companies?: string[];
  /** Enrichment category slugs. Omitted = no category filter. */
  category?: string[];
  /**
   * Enrichment level slugs, sent UNEXPANDED. The server owns the
   * new_grad ⊂ entry hierarchy; expanding here too would mean two copies of the
   * taxonomy that can disagree.
   */
  level?: string[];
  /**
   * Subcategory slugs, sent UNEXPANDED — the same rule as `level` above and
   * for the same reason. The server owns the Frontend/Backend ⊃ Full Stack
   * widening (`services/job_search.py::expand_subcategories`); expanding here
   * too would mean two copies of the taxonomy that can disagree, and it would
   * persist the widened pair `['backend','full_stack']` into the user's saved
   * filters and into the chips they see.
   *
   * The recency counts in `meta` ignore this filter by design.
   */
  subcategory?: string[];
  /**
   * Company-category slugs (`company_category` on the wire). The server
   * resolves them to member company ids and ANDs that with `companies`. Like
   * `subcategory`, the recency counts ignore it.
   */
  companyCategory?: string[];
  /** Canonical location names; the server resolves them hierarchically. */
  locations?: string[];
  /** Keyword terms a job must match at least one of. */
  include?: string[];
  /** Keyword terms a job must match none of. */
  exclude?: string[];
  /**
   * Recency lower bound, inclusive, as an ISO instant with an offset.
   *
   * FROZEN for the lifetime of a walk. It participates in the server's cursor
   * fingerprint, so recomputing `now - 3h` on page 2 is a 422 — and even without
   * that, a changing value would mint a new cache entry and throw away every page
   * already fetched.
   */
  since: string;
  limit: number;
}

/** One fetched page, with rows already mapped to the app's `Job` model. */
export interface SearchJobsPage {
  jobs: Job[];
  nextCursor: string | null;
  counts?: SearchJobsCounts;
}

export interface SearchJobsBatchRequest {
  level?: readonly string[];
  companies?: readonly string[];
  category?: readonly string[];
  maxAgeHours: number;
  limit: number;
}

export interface SearchJobsBatchResult {
  jobs: Job[];
  asOf: number;
}
