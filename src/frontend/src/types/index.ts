/**
 * Core type definitions for the Job Posting Analytics application
 */

/**
 * ATS provider type
 */
export type ATSProvider = 'backend-scraper';

/**
 * A normalized canonical location tag attached to a job (city, region,
 * country, or remote). A job can carry several; the location filter treats
 * each as a tag so one "Austin, TX, US" option matches every job tagged with it.
 */
export interface JobLocation {
  /** Clean display label, e.g. "Austin, TX, US". */
  canonicalName: string;
  /** 'city' | 'region' | 'country' | 'remote'. */
  kind: string;
  city?: string | null;
  region?: string | null;
  /** Short country code, e.g. "US". */
  country?: string | null;
  remoteScope?: string | null;
  isPrimary: boolean;
}

/**
 * Normalized job posting model.
 * All ATS-specific data is transformed into this structure.
 */
export interface Job {
  /** Unique identifier (from ATS) */
  id: string;

  /** ATS source system */
  source: ATSProvider;

  /**
   * Backend `source_id` (e.g. `greenhouse_api`). With `id` it is the job's key,
   * `job_listings (source_id, id)`. Optional so hand-built fixtures stay valid;
   * every job from the backend carries it.
   */
  sourceId?: string;

  /** Company identifier (e.g., 'spacex', 'anthropic') */
  company: string;

  /** Job title */
  title: string;

  /** Team the role sits in (if available) */
  team?: string;

  /** Raw location string from the ATS/scraper (used for free-text search and display fallback). */
  location?: string;

  /** Normalized canonical location tags (multi-location aware); used by the location filter. */
  locations?: JobLocation[];

  /** Remote work indicator */
  isRemote?: boolean;

  /** Employment type (full-time, contract, intern, etc.) */
  employmentType?: string;

  /**
   * ATS-supplied posted date, falling back to `firstSeenAt` when the ATS gives
   * none (`postedOn || firstSeenAt`; see `backendScraperTransformer`). It is NOT a
   * reliable recency signal because companies reuse/repost old listings, so
   * `postedOn` can be years stale. Anything user-facing that ranks/filters/labels
   * by recency — time windows, "most recent" sort, activity-over-time buckets,
   * last-24h/3h counts, AND the "Posted X ago" card label — uses `firstSeenAt`
   * instead. `createdAt` now only backs the client-side `since` fetch filter
   * (backendScraperClient / baseClient).
   */
  createdAt: string;

  /**
   * When our scraper FIRST saw this listing (ISO 8601). Set once at discovery
   * and preserved across close→reopen, so it is the reliable "new to us" signal
   * and the canonical recency field for all filtering/sorting/bucketing. Mirrors
   * the backend `first_seen_at` column (see backend `docs/database-schema.md`).
   */
  firstSeenAt: string;

  /** Direct link to job posting */
  url: string;

  /** Tags, keywords, or job families from ATS */
  tags?: string[];

  /**
   * Enrichment facets from the backend Decider labeller (null/absent until a job
   * is enriched). `enrichmentTags` is deliberately separate from `tags`: the
   * latter is synthesized from ATS details (experience level / remote flag)
   * and already feeds free-text search.
   */
  category?: string | null;

  /** Level slug; filtering must honor the new_grad ⊂ entry hierarchy. */
  level?: string | null;

  /**
   * SWE subcategory slugs, ORDERED — index 0 is the primary specialty.
   *
   * TRI-STATE, and all three states are distinct:
   *   - `null` / absent  never evaluated (this is the backfill queue)
   *   - `[]`             evaluated, and no specialty applies (TERMINAL)
   *   - `['backend', …]` labelled, max 2, primary first
   *
   * Read it with `?.length`. The transformer writes `raw.subcategories ?? null`
   * and NEVER `?? []` — collapsing null into `[]` here would destroy the
   * distinction the server went to some trouble to ship.
   */
  subcategories?: string[] | null;

  /** Free-form enrichment skill tags (lowercase slugs). */
  enrichmentTags?: string[];

  /** NULL | 'claimed' | 'done' | 'needs_human'. */
  enrichmentStatus?: string | null;

  /** Original ATS response for debugging */
  raw: unknown;
}

/**
 * Supported time window options
 */
export type TimeWindow =
  | '30m'
  | '1h'
  | '3h'
  | '6h'
  | '12h'
  | '24h'
  | '3d'
  | '7d'
  | '14d'
  | '30d'
  | '90d'
  | '180d'
  | 'all';

/**
 * Time window display configuration
 */
export interface TimeWindowConfig {
  value: TimeWindow;
  label: string;
  durationMs: number;
  bucketSizeMs: number;
}

/**
 * Time bucket for graph data
 */
export interface TimeBucket {
  /** Bucket start time (ISO 8601) */
  bucketStart: string;

  /** Bucket end time (ISO 8601) */
  bucketEnd: string;

  /** Number of jobs in bucket */
  count: number;

  /** Job IDs in this bucket */
  jobIds: string[];
}

/**
 * Backend scraper configuration - for companies scraped via Python scripts
 */
export interface BackendScraperConfig {
  type: 'backend-scraper';
  /** Company identifier used in backend API (e.g., 'google', 'apple') */
  companyId: string;
  /** Optional custom API base URL for proxying */
  apiBaseUrl?: string;
}

/**
 * Company configuration for multi-ATS support
 */
export interface Company {
  /** Unique company identifier */
  id: string;

  /** Display name */
  name: string;

  /** ATS provider */
  ats: ATSProvider;

  /** ATS-specific configuration */
  config: BackendScraperConfig;

  /** Optional URL to company's job postings website */
  jobsUrl?: string;

  /**
   * For companies whose `ats === 'backend-scraper'`, the ATS that originally
   * served their jobs before migration to the backend. Used to label migrated
   * providers (Ashby, Greenhouse, Lever, Gem, Eightfold, Workday) instead of
   * lumping them with the true Custom Web Scrapers (Google/Apple/Microsoft/Amazon).
   */
  sourceAts?: 'ashby' | 'eightfold' | 'gem' | 'greenhouse' | 'lever' | 'workday';

  /** Optional URL to find recruiters on LinkedIn */
  recruiterLinkedInUrl?: string;
}

/**
 * Search tag with include/exclude mode
 */
export type SearchTag = {
  text: string;
  mode: 'include' | 'exclude';
};

/**
 * A user-created (or built-in) named keyword list. Selecting a list on a filter
 * page replaces that page's `searchTags` with the list's `tags`.
 *
 * The built-in "Software Engineering (default)" list is synthesized by the
 * backend, returned last, carries `isBuiltin: true` (id `"builtin-swe"`), and is
 * read-only in the editor.
 */
export interface KeywordList {
  id: string;
  name: string;
  tags: SearchTag[];
  isBuiltin: boolean;
  position: number;
}

/**
 * Persisted, login-gated user saved filters that hydrate the filter slices on
 * sign-in. `recentTimeWindow`/`trendTimeWindow` are per-page defaults; `locations`
 * is a single shared default set applied to both pages. The two
 * `*ActiveKeywordListId` fields name the active keyword list per page (the
 * built-in id `"builtin-swe"`, a user list id, or `null` for no keyword filter).
 */
export interface SavedFilters {
  recentTimeWindow: TimeWindow;
  trendTimeWindow: TimeWindow;
  locations: string[];
  /** Enrichment category facet slugs, shared by the Recent and Trend pages. */
  category: string[];
  /** Enrichment level facet slugs, shared by the Recent and Trend pages. */
  level: string[];
  /**
   * SWE subcategory facet slugs, shared by the Recent and Trend pages.
   *
   * REQUIRED, even though every stored row predates the feature and omits it:
   * `validateSavedFilters` normalizes a missing key to `[]` on the way out, so
   * by the time a `SavedFilters` value exists the field is always an array.
   * Making it optional instead would push a `?? []` into every consumer and
   * `draftFromServer`'s `[...p.subcategory]` would still be the one that
   * throws.
   *
   * NOTE the `[]` collision, which is real and deliberate: HERE `[]` means "no
   * filter selected, show EVERYTHING", while on a JOB
   * `enrichment_subcategories = '{}'` means "evaluated, and no specialty
   * applies". Same literal, opposite meanings, and the same Redux field name
   * flows through both.
   */
  subcategory: string[];
  /**
   * Company-category ("company type") slugs, Recent Jobs page only.
   *
   * OPTIONAL ON PURPOSE, and never normalized (unlike `subcategory`): ABSENT
   * means "this backend does not know the field". An older backend 422s an
   * unknown key on the PUT (`extra='forbid'`), so writers send it only when the
   * GET returned it. The newer backend always sends it, `[]` included, and
   * treats a PUT that omits it as "keep the stored value".
   */
  companyCategory?: string[];
  recentActiveKeywordListId: string | null;
  trendActiveKeywordListId: string | null;
}

/**
 * Graph filter state
 */
export interface GraphFilters {
  timeWindow: TimeWindow;
  searchTags?: SearchTag[];
  location?: string[];
  employmentType?: string;
  softwareOnly: boolean;
  /** Enrichment category slugs (multi-select OR; empty/undefined = All). Jobs not yet enriched (category null) are HIDDEN once this filter is active. */
  category?: string[];
  /** Enrichment level slugs (multi-select OR; 'entry' also matches new_grad). Jobs not yet enriched (level null) are HIDDEN once this filter is active. */
  level?: string[];
  /**
   * SWE subcategory slugs (multi-select OR; empty/undefined = All). SINGULAR,
   * matching `category`/`level` — the plural `subcategories` is the JOB-side
   * field. Jobs with a null or empty subcategory array are HIDDEN once this
   * filter is active, which on day 0 of the backfill is every SWE job — that is
   * what the reveal flag exists to hold back.
   *
   * Stored UNEXPANDED: selecting Frontend widens to Full Stack at query time
   * (server-side for the Recent page, `matchesSubcategory` for the client-side
   * Companies path), never here, or the widened pair would be persisted into
   * saved filters and chips.
   */
  subcategory?: string[];
}

/**
 * Structurally identical to `GraphFilters`. Retained only as generic
 * scaffolding for the `createFilterSlice` factory (its `'list'` slice name and
 * the `Filters` union) — no Redux slice consumes it. The
 * company page now uses a single `graphFilters` source that drives both the
 * graph and the list.
 */
export interface ListFilters {
  timeWindow: TimeWindow;
  searchTags?: SearchTag[];
  location?: string[];
  employmentType?: string;
  softwareOnly: boolean;
  /** Enrichment category slugs (multi-select OR; empty/undefined = All). Jobs not yet enriched (category null) are HIDDEN once this filter is active. */
  category?: string[];
  /** Enrichment level slugs (multi-select OR; 'entry' also matches new_grad). Jobs not yet enriched (level null) are HIDDEN once this filter is active. */
  level?: string[];
  /**
   * SWE subcategory slugs (multi-select OR; empty/undefined = All). SINGULAR,
   * matching `category`/`level` — the plural `subcategories` is the JOB-side
   * field. Jobs with a null or empty subcategory array are HIDDEN once this
   * filter is active, which on day 0 of the backfill is every SWE job — that is
   * what the reveal flag exists to hold back.
   *
   * Stored UNEXPANDED: selecting Frontend widens to Full Stack at query time
   * (server-side for the Recent page, `matchesSubcategory` for the client-side
   * Companies path), never here, or the widened pair would be persisted into
   * saved filters and chips.
   */
  subcategory?: string[];
}

/**
 * Recent jobs filter state (for all-companies view)
 * Subset of GraphFilters/ListFilters
 */
export interface RecentJobsFilters {
  timeWindow: TimeWindow;
  searchTags?: SearchTag[];
  location?: string[];
  /** @deprecated Dead: no UI control renders it and the scraper never sets it. */
  employmentType?: string;
  softwareOnly: boolean;
  /** Enrichment category slugs (multi-select OR; empty/undefined = All). Jobs not yet enriched (category null) are HIDDEN once this filter is active. */
  category?: string[];
  /** Enrichment level slugs (multi-select OR; 'entry' also matches new_grad). Jobs not yet enriched (level null) are HIDDEN once this filter is active. */
  level?: string[];
  /**
   * SWE subcategory slugs (multi-select OR; empty/undefined = All). SINGULAR,
   * matching `category`/`level` — the plural `subcategories` is the JOB-side
   * field. Jobs with a null or empty subcategory array are HIDDEN once this
   * filter is active, which on day 0 of the backfill is every SWE job — that is
   * what the reveal flag exists to hold back.
   *
   * Stored UNEXPANDED: selecting Frontend widens to Full Stack at query time
   * (server-side for the Recent page, `matchesSubcategory` for the client-side
   * Companies path), never here, or the widened pair would be persisted into
   * saved filters and chips.
   */
  subcategory?: string[];
  /**
   * Company-category ("company type") slugs (multi-select OR; empty/undefined =
   * All). Recent page only: the trend page is one company. The server resolves
   * them to member company ids; a job at a private (custom) board is hidden
   * while this is active, because categories describe the public roster only.
   */
  companyCategory?: string[];
}
/**
 * One dropdown option from GET /api/jobs/facets
 * (job_categories / job_levels / job_subcategories).
 *
 * `parentSlug` carries TWO different meanings depending on the dimension it
 * came from, and they must not be confused:
 *   - on `job_levels` it is a FILTER-EXPANSION edge (new_grad ⊂ entry), which
 *     is what the client-side level expansion is built from;
 *   - on `job_subcategories` it is a GROUPING edge (every subcategory's parent
 *     is `software_engineering`) and it must NEVER be fed into the
 *     level-expansion builder — doing so would silently expand a category
 *     selection into seventeen subcategories.
 * `job_categories` rows carry `parentSlug: null`.
 */
export interface FacetOption {
  slug: string;
  label: string;
  sortOrder: number;
  parentSlug?: string | null;
}

/** GET /api/jobs/facets response. */
export interface JobFacets {
  categories: FacetOption[];
  levels: FacetOption[];
  /**
   * SWE subcategories. OPTIONAL on the wire — a backend that has not shipped
   * the dimension yet simply omits the key, and that is a supported response,
   * not an error. `getFacets` NORMALIZES it to `[]`, so the query RESULT always
   * carries the key even when the response did not.
   */
  subcategories?: FacetOption[];
  /**
   * Company categories ("company types"), in display order. OPTIONAL on the
   * wire: an older backend omits it. `getFacets` passes it through only when it
   * is an array; consumers go through `companyCategoryOptions`, which falls back
   * to the bundled list when it is missing or empty.
   */
  companyCategories?: FacetOption[];
}

/**
 * GET /api/jobs/settings response — the unauthenticated, public read of the
 * admin-controlled reveal switches.
 *
 * Deliberately a separate endpoint from `/api/jobs/facets`: that response is
 * cached for an hour with no `providesTags`, so a flag riding it would be
 * invisible for up to an hour after a flip and could not be tag-invalidated.
 * This one is cached for 60 seconds instead.
 *
 * `sweSubcategoriesEnabled` is a UI REVEAL switch only — the backend does not
 * gate `?subcategory=` on it. Flipping it off hides the control; it does not
 * make a stored selection stop filtering.
 */
export interface PublicSettings {
  sweSubcategoriesEnabled: boolean;
}
