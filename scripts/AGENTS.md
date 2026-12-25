# AGENTS.md

Multi-Company Job Scraper - A Python-based web scraping framework that extracts job listings from multiple company career sites. Currently supports **Google Careers** (Playwright browser automation), **Apple Jobs** (hybrid HTML + API approach), **Microsoft Careers** (Eightfold ATS JSON APIs), **Amazon Jobs** (public JSON search endpoint, no detail fetch), **TikTok Jobs** (public JSON search endpoint, POST, no detail fetch), and **Meta Jobs** (Playwright GraphQL response sniffing, no pagination, no detail fetch). Designed to feed structured job data into the Job Visualizer application with support for incremental scraping, database persistence, and comprehensive error handling.

## Commands

```bash
# Basic Usage (Google - JSON Mode)
python scripts/run_scraper.py                    # Quick scrape (list data only)
python scripts/run_scraper.py --detail-scrape    # Full scrape with job details (slower)
python scripts/run_scraper.py --resume           # Resume interrupted scrape from checkpoint

# Apple Scraper
python scripts/run_scraper.py --company apple                           # Apple scrape (list data only)
python scripts/run_scraper.py --company apple --detail-scrape           # Apple with job details

# Microsoft Scraper
python scripts/run_scraper.py --company microsoft                       # Microsoft scrape (list data only)
python scripts/run_scraper.py --company microsoft --detail-scrape       # Microsoft with job details

# Amazon Scraper
python scripts/run_scraper.py --company amazon                          # Amazon scrape
python scripts/run_scraper.py --company amazon --max-jobs 10 -v         # Quick smoke test

# TikTok Scraper
python scripts/run_scraper.py --company tiktok                          # TikTok scrape
python scripts/run_scraper.py --company tiktok --max-jobs 10 -v         # Quick smoke test

# Meta Scraper
python scripts/run_scraper.py --company meta                            # Meta scrape
python scripts/run_scraper.py --company meta --max-jobs 10 -v           # Quick smoke test

python scripts/run_scraper.py --company all                             # Run all scrapers

# Database Mode (PostgreSQL)
python scripts/run_scraper.py --company google --db-url postgresql://user:pass@host/db
python scripts/run_scraper.py --company apple --db-url postgresql://user:pass@host/db
python scripts/run_scraper.py --company google --db-url postgresql://user:pass@host/db --incremental

# Testing & Development
python scripts/run_scraper.py --max-jobs 10 -v   # Test scrape with verbose logging
python scripts/run_scraper.py --no-headless      # Run with visible browser
python scripts/run_scraper.py -o custom.json     # Custom output location

# Running Tests
pytest                                           # Run all tests
pytest tests/unit                                # Unit tests only
pytest tests/integration                         # Integration tests only
pytest -v --tb=short                            # Verbose with short tracebacks

# Dependencies
pip install -r scripts/requirements.txt          # Install Python dependencies
pip install -r scripts/requirements-dev.txt      # Install dev dependencies (testing)
.venv/bin/playwright install chromium            # Install browser binaries
```

## CLI Options

```
--company {google,apple,microsoft,amazon,tiktok,meta,all}  # Which scraper to run (default: google)
--db-url URL                  # PostgreSQL connection URL
--incremental                 # Run incremental mode (requires --db-url)
--detail-scrape               # Scrape individual job detail pages
--max-jobs N                  # Limit jobs scraped (useful for testing)
--resume                      # Resume from checkpoint (JSON mode only)
--no-headless                 # Show browser window (debugging)
-v, --verbose                 # Verbose logging output
-o, --output PATH             # Custom JSON output path
```

## Architecture Quick Reference

**Core Components:**
- `run_scraper.py` - Entry point with multi-company support (JSON/Database modes)

**Google-Specific:**
- `google_jobs_scraper/scraper.py` - Playwright browser automation (extends BaseScraper)
- `google_jobs_scraper/parser.py` - HTML parsing and data extraction functions
- `google_jobs_scraper/models.py` - Pydantic models (JobListing/GoogleJob, ScraperOutput, CheckpointData)
- `google_jobs_scraper/config.py` - Search queries, filters, rate limits, retry policies
- `google_jobs_scraper/utils.py` - Rate limiting, checkpoints, retry decorators, logging
- `google_jobs_scraper/main.py` - CLI orchestration with async execution (JSON mode)

**Apple-Specific:**
- `apple_jobs_scraper/scraper.py` - Hybrid HTML+API scraper (extends BaseScraper)
- `apple_jobs_scraper/parser.py` - HTML parsing for list/search result pages
- `apple_jobs_scraper/api_client.py` - JSON API client for job details
- `apple_jobs_scraper/config.py` - Apple-specific configuration (locations, keywords)

**Meta-Specific:**
- `meta_jobs_scraper/scraper.py` - Playwright GraphQL response sniffing (extends BaseScraper)
- `meta_jobs_scraper/parser.py` - GraphQL payload extraction and completeness guard
- `meta_jobs_scraper/config.py` - Meta-specific configuration (completeness ratio, US filters)

**Shared Modules:**
- `shared/base_scraper.py` - Abstract base class for all company scrapers
- `shared/database.py` - PostgreSQL database layer with CRUD operations
- `shared/incremental.py` - 5-phase incremental scraping algorithm
- `shared/models.py` - Database-aligned Pydantic models (JobListing, ScrapeRun)
- `shared/batch_writer.py` - Buffered batch writing utility
- `shared/utils.py` - Shared utilities (timestamps, whole-word title-keyword matching)
- `shared/constants.py` - Shared constants (table names, etc.)
- Schema is managed by Alembic in `src/backend/alembic/` (see `src/backend/AGENTS.md` § Schema migrations).

**Testing:**
- `tests/conftest.py` - Shared pytest fixtures
- `tests/unit/` - Unit tests
- `tests/integration/` - Integration tests
- `pytest.ini` - Test configuration

**Data Flow:**
User runs script → Parse CLI args → Select company scraper → Choose mode (JSON vs Database) → **JSON Mode:** Load checkpoint (if --resume) → For each search query: paginate through results → Extract job cards → Filter by keywords → Optional detail scraping → Save checkpoints → Deduplicate → Transform to Pydantic models → Write JSON → Delete checkpoint | **Database Mode:** Connect to DB → **Incremental:** 5-phase algorithm (quick scrape → compare with DB → fetch details for new jobs only → update existing → mark closed) | **Full:** Scrape all → Transform → Insert to DB

**Output Format:**
- **JSON Mode:** Scraped jobs written to `scripts/output/google_jobs.json` with metadata. Schema matches TypeScript `Job` interface from main app (id, source, company, title, location, createdAt, url + 15 extended fields). Compatible with Redux store ingestion.
- **Database Mode:** Jobs stored in the `job_listings` table (first_seen_at, details_scraped); per-job freshness tracking (last_seen_at, consecutive_misses) lives in the `job_freshness` sidecar table since `18fe9c20a8fd`. Scrape metadata in the `scrape_runs` table. Table names are the same across every environment; test isolation is handled via throwaway Postgres schemas (see `src/backend/AGENTS.md` § Schema migrations).

**Key Design Patterns:**
- Async context manager for browser lifecycle
- Pydantic validation for type safety
- Checkpoint system saves progress every 100 jobs (JSON mode)
- Exponential backoff retry logic (4-60s delays)
- Anti-detection measures (real user agent, random delays 2-5s)
- Abstract factory pattern (BaseScraper) for multi-company support
- PostgreSQL database layer
- 5-phase incremental algorithm minimizes scraping time
- Batch writing for database performance

## Job Lifecycle — which columns move, and when

Cross-cutting business logic you otherwise have to reassemble from `shared/database.py`, `shared/incremental.py`, the `job_freshness` trigger and the backend leaf tasks (`src/backend/api/tasks/job_board.py` for Greenhouse, Ashby, Lever and Gem; `fetch_{eightfold,workday,custom}_company.py`). All of them share the **one** write path in `shared/database.py`, so these rules hold for every company and every ATS.

| Step | Trigger | `job_listings` | `job_freshness` |
| --- | --- | --- | --- |
| **First seen** | id has no row → `INSERT` | `created_at` = scrape time; `first_seen_at` = the **effective posted date** (see below); `status='OPEN'` | AFTER INSERT trigger `job_freshness_sync` seeds `last_seen_at = now()`, `consecutive_misses = 0` |
| **Seen again** | id is in this run's results | content columns refreshed *only on paths that upsert the whole board* (the backend `fetch_*` tasks), and only when one of them differs: `upsert_jobs_batch` does not write a job that is stored exactly as the board shows it. `shared/incremental.py` upserts only `new_ids`, so a still-OPEN job's content is not rewritten. | `update_last_seen` → `last_seen_at = now`, `consecutive_misses = 0` |
| **Missed a run** | id was OPEN and is absent from this run. Not counted when a `fetch_eightfold_company` walk had pages that repeated jobs (`page_advance_ok` is `False`): the next clean walk decides. Also not counted when a `fetch_workday_company` read hits its 2,000-job cap | — | `increment_consecutive_misses` → `+1` |
| **Closed** | `consecutive_misses >= MISSED_RUN_THRESHOLD` (2; 3 on an auto-released run) | `mark_jobs_closed` → `status='CLOSED'`, `closed_on = now` | untouched — misses stay frozen at the closing value |
| **Reopened** | a CLOSED id reappears. It is not in `get_active_job_ids` (`status='OPEN'` only), so it lands in `new_ids` and goes through the **same** upsert a new job does — there is no separate reopen branch. | `_UPSERT_ON_CONFLICT` → `status='OPEN'`, `closed_on = NULL`, content columns refreshed | `_upsert_freshness` → `last_seen_at = now`, `consecutive_misses = 0` |

**A Workday run that Cloudflare blocks partway fails, but still stores the pages it got.** The jobs on them count as seen (new, seen again or reopened). The other jobs do not count as missed.

**`first_seen_at` is the effective posted date — not literally "when we first saw it".** It is seeded at INSERT from the board's own posting date when the board publishes a real one, and from first sight when it does not:

```
first_seen_at = the board's posted date, when the board gives us a real one
              = now()                    otherwise
```

| Column | Means | Read by |
| --- | --- | --- |
| **`first_seen_at`** | the **effective posted date** | everything a person sees, keyset pagination, the enrichment claim |
| **`created_at`** | **the true insert time** — the only column that still means "when this row entered the DB" | the audit trail: deploy correlation, onboarding-batch/bulk-insert forensics |
| **`posted_on`** | the **raw** board value, overwritten whenever the board's value changes | diagnostics only — never sort or filter by it |

**A board that gives a bucket instead of a date has given us no date.** Workday's `"Posted 30+ Days Ago"` is a bucket boundary, so `_parse_workday_date` returns `None` for it and the row falls back to first sight — while `"Posted Today"` / `"Yesterday"` / `"N Days Ago"` are real dates and are kept. Same rule on the custom/recipe path: a humanized string (`"about 12 hours"`) parses to `None` (`recipe_runner.py::_parse_date_value`). **Never synthesise a date from a bucket** — nothing downstream can tell a fabricated timestamp from a real one. Rationale, the measured per-board accuracy, and the per-source table: `docs/implementations/custom-company-sources/POSTED-DATE-PLAN.md`.

**"A real one" is parse-safety, not a staleness judgement.** `scripts/shared/posted_date.py` is the single parser: it rejects only what *cannot* be a date — unparseable values, and anything more than 7 days in the future — and returns `None`, never `now()`. There is deliberately **no age floor**: a board that stamps a 2009 date on a job it re-listed today is publishing a wrong date and we pass it straight through. Do not add one.

**The freshness trigger deliberately does NOT copy `first_seen_at`.** It seeds `last_seen_at = now()`, because `last_seen_at` is an observation — we did just see this job — while `first_seen_at` can be months old. Do not "restore" the older `NEW.first_seen_at` seed: it backdates freshness on every plain INSERT, and makes `last_seen_at` mean two different things depending on which write path created the row. (Even then it could not wrong-close anything: the close sweep is `consecutive_misses >= threshold` and **no time-based close exists**.)

**`first_seen_at` and `created_at` NEVER change after the insert.** Both are deliberately absent from `_UPSERT_ON_CONFLICT` (`shared/database.py`), and the only trigger on `job_listings` is AFTER **INSERT**. A job that closes and comes back keeps its **original** date. Note that `batch_writer.py` *does* stamp a `first_seen_at` on every buffered job — Postgres discards it on conflict, which is a common source of confusion. **The quiet way to break all of this is to add `first_seen_at` to `_UPSERT_ON_CONFLICT`'s SET list:** it compiles, most tests still pass, and it silently imports every board's date drift (Workday re-stamps its relative dates daily) while destroying the reopen guarantee.

That immutability is load-bearing, not incidental: keyset pagination (`ORDER BY first_seen_at DESC, source_id DESC, id DESC`) and the enrichment claim (`src/backend/api/services/enrichment_claim.py`) both sort on it, and a value that moved mid-walk would reshuffle pages and silently skip rows. See commit `8e71fad` (#215) and `src/backend/api/pagination.py`.

**A reopen leaves no per-row trace.** `closed_on` is set back to `NULL` and `consecutive_misses` back to `0`, so nothing on the row records that it was ever closed. Reopens are only countable in aggregate: `sum(scrape_runs.closed_jobs) - count(*) WHERE status='CLOSED'` (19,607 on prod as of 2026-08-25 — 25% of rows; Apple 79%, Microsoft 86%). Making a reopen *visible* anywhere would require a new column; it cannot be recovered from stored data.

**One more thing that surprises people:** a tripped safety guard is a complete no-op against `job_listings` — no ingest, no `last_seen_at` refresh, no miss increment, no close — and `consecutive_misses` persists across the freeze. See the constant block in `shared/incremental.py`.

## Apple Scraper Details

The Apple scraper uses a **hybrid approach**:

1. **HTML Parsing for List Pages:** Navigates search results pages using Playwright, extracts job cards from HTML
2. **JSON API for Job Details:** Fetches structured job data from Apple's internal API endpoints

**Key Differences from Google Scraper:**
- **Location-based filtering:** Apple's site doesn't support keyword search - filters by location instead
- **Job ID format:** Includes location suffix for uniqueness (e.g., `200554363-united-states`)
- **Salary extraction:** Available from API response when provided by Apple
- **No checkpoints:** Designed for database mode (incremental scraping handles resume)

**Apple Configuration (`apple_jobs_scraper/config.py`):**
- `LOCATION_FILTER` - Target location (default: "United States")
- `INCLUDE_TITLE_KEYWORDS` / `EXCLUDE_TITLE_KEYWORDS` - Job title filters
- `MAX_PAGES` - Safety cap only (300). Real termination is the Next-button probe.
- Rate limits and timeouts

**Apple pagination contract (do NOT select the Next control by text).** Apple's
"Next" button is an icon-only chevron with EMPTY text content; its label lives in
`aria-label="Next Page"`, and on the last page it carries BOTH `disabled=""` and
`aria-disabled="true"`. `parser.check_has_next_page` selects
`button[aria-label="Next Page"]` and treats either disabled encoding as "stop".
A text-content selector (`button:has-text("Next Page")`) matches nothing and
silently single-pages the whole board — the 2026-08-28 incident
(`docs/incidents/2026-08-28-apple-pagination-single-page.md`). `scrape_query`
also reads Apple's advertised page count (`parser.get_total_pages` ←
`.rc-pagination-total-pages`) and **raises `JobSearchError`** if the walk ends far
short of it (the tiktok/amazon "an incomplete run raises, it never returns short"
contract — a truncated list returned as success can be reaped by the close phase
once it slips past the partial_scrape guard). The
markup is pinned by `tests/unit/test_apple_pagination_markup.py` (per-PR) and
`tests/e2e/test_apple_pagination_markup_e2e.py` (real DOM, `-m e2e`).

**Apple's zero-results flake: retry the page, never abandon the walk.** Apple's
search backend intermittently answers the unchanged US query with its
zero-results template (HTTP 200, `totalRecords: 0`, `#search-no-search-results`)
and the next request gets the real page. It ran at ~1 page in 10 from
2026-09-22. `parser.extract_job_cards_from_list` waits for the list OR that
block and raises `ZeroResultsPageError` for it. `scraper._load_page_cards`
tries the SAME page up to `PAGE_MAX_ATTEMPTS` (5) times in total, with growing
backoff between attempts and a fresh page for each retry. It never skips to the next page, and it raises
`JobSearchError` if every attempt fails. A walk is ~228 pages, so any
fail-on-first-bad-page logic has `(1-p)^228` odds of finishing, which is
effectively zero at p = 10%. That's why this took Apple fully dark
(`docs/incidents/2026-09-22-apple-zero-results-flake.md`). The
`Completed Apple scrape: N jobs collected (K page retries)` log line is the
early warning if the flake rate climbs.

## Microsoft Scraper Details

The Microsoft scraper uses **Eightfold ATS JSON APIs**:

1. **API-First Approach:** Uses `/api/pcsx/search` for job listings and `/api/pcsx/position_details` for job details
2. **HTML Fallback:** Falls back to HTML parsing if API is unavailable
3. **Keyword Search:** Microsoft's site supports keyword search (e.g., "software engineer")

**Key Differences from Other Scrapers:**
- **Eightfold Platform:** Microsoft uses Eightfold ATS (like many enterprise companies)
- **Position IDs:** Large numeric IDs (e.g., `1970393556642428`)
- **Job Numbers:** Internal reference numbers (e.g., `200016306`)
- **Pagination:** Uses `start` parameter (0, 10, 20...) with 10 jobs per page

**Microsoft Configuration (`microsoft_jobs_scraper/config.py`):**
- `DOMAIN` - Microsoft domain for API calls (`microsoft.com`)
- `LOCATION_FILTER` - Target location (default: "United States")
- `SEARCH_QUERIES` - Search keywords (default: `["software engineer"]`)
- `INCLUDE_TITLE_KEYWORDS` / `EXCLUDE_TITLE_KEYWORDS` - Job title filters
- `JOBS_PER_PAGE` - 10 (Microsoft's pagination size)
- `MAX_PAGES` - Maximum pages to scrape (500)
- `PAGE_MAX_ATTEMPTS` - Tries per page (3). A page that fails them all raises
  `JobSearchError`; it is never skipped, because a short list closes live jobs
- Rate limits and timeouts

## Amazon Scraper Details

The Amazon scraper is **API-only** — no HTML parsing and no detail-fetch phase:

1. **Single JSON endpoint:** `GET https://www.amazon.jobs/en/search.json` with
   `offset` / `result_limit` / `sort=recent` / `country=USA` / `base_query`
2. **Descriptions arrive inline:** the list row carries `description`,
   `basic_qualifications`, and `preferred_qualifications`, so
   `scrape_job_details_streaming` is a deliberate **pass-through**

**Key Differences from Other Scrapers:**
- **No detail fetch.** Overriding the streaming method is mandatory, not an
  optimization — the BaseScraper default would open a page and sleep 2-5s per
  job (45-110 min for a ~1,300 job board, past `SCRAPER_TIMEOUT_MINUTES`).
- **Requisition id, not the GUID.** Key on `id_icims`; the `id` field is a GUID
  that never appears in the canonical URL.
- **`result_limit` is hard-capped at 100.** Asking for 200 returns
  `{"error": "...", "jobs": null}` — note `jobs` is `null`, not `[]`.
- **`posted_date` is date-only English** ("August  8, 2026", with a double
  space), normalised to a 10-char `YYYY-MM-DD`. Note that `posted_on` is a
  `timestamptz`, so Postgres casts that to UTC midnight on write — the bare
  date is the honest encoding of a date-only source, not a way to avoid the
  timezone skew. Recency UI reads `firstSeenAt`, so impact is minimal.
- **Same-origin navigation is required.** search.json sends no
  `Access-Control-Allow-Origin`, so the in-page `fetch()` is blocked unless the
  page is already on an amazon.jobs origin (`_establish_session`).
- **The session page is search.json, not an HTML page.** Since 2026-12-08,
  amazon.jobs answers HTML navigations (`Accept: text/html`) with a 301 to
  atoz.amazon, which is off-origin. `SESSION_PATH` therefore opens search.json
  itself, which is not redirected. `_establish_session` raises
  `JobSearchError` if the page still lands off www.amazon.jobs, so a future
  redirect fails with a clear message instead of 3x "TypeError: Failed to
  fetch". Plain curl does not see the redirect; check with
  `curl -sI -H 'Accept: text/html' <url>`. See
  `docs/incidents/2026-12-08-amazon-atoz-redirect.md`.
- **Control bytes.** Amazon intermittently embeds raw `\x01` in description
  HTML, which V8's `JSON.parse` rejects. `_FETCH_JS` parses `r.text()` and only
  sanitises on failure, so healthy payloads are never mutated.

**Amazon Configuration (`amazon_jobs_scraper/config.py`):**
- `SEARCH_QUERIES` - `["software engineer"]` (server-side `base_query`)
- `COUNTRY` - `USA`
- `INCLUDE_TITLE_KEYWORDS` / `EXCLUDE_TITLE_KEYWORDS` - title filters. EXCLUDE is
  matched on **word boundaries** and only against the **role segment** (text
  before the first comma). As a bare substring "HR" matches "T-h-r-eat"; matched
  against the whole title, "recruiting" in a *team* name killed a real
  "Principal Engineer, … Global Specialty Recruiting Team" req. An empty
  EXCLUDE list means "exclude nothing" (an unguarded empty alternation would
  reject the whole board).
- `JOBS_PER_PAGE` - 100 (API hard cap)
- `MAX_PAGES` - 50 safety bound (live `hits` was 1303)

## TikTok Scraper Details

The TikTok scraper is **API-only** — no HTML parsing and no detail-fetch phase:

1. **Single JSON endpoint:** `POST https://api.lifeattiktok.com/api/v1/public/supplier/search/job/posts`
2. **Descriptions arrive inline:** the row carries plain-text `description` and
   `requirement`, so `scrape_job_details_streaming` is a **pass-through**

**Key Differences from Other Scrapers:**
- **POST, not GET.** Pagination and keyword live in a JSON body, not the query string.
- **`website-path: tiktok` header is REQUIRED** — without it the edge returns HTTP 400.
- **HTTP 200 can still be an error.** The envelope carries `code`; a non-zero
  value raises rather than returning partial results, because swallowing it
  would let the incremental lifecycle close the whole company during an outage.
- **No posted date exists.** Nothing in the payload carries one, so `posted_on`
  is always `None` and `first_seen_at` is the only honest signal.
- **Location is filtered client-side.** `location_code_list` takes *city* codes
  (`CT_163`); passing a country code (`CN_6` = USA) silently returns zero
  results, so the US filter matches on the flattened `city_info` string instead.
- **Same-origin navigation is required.** The API sends no
  `Access-Control-Allow-Origin`, so the in-page `fetch()` only works once the
  page is on lifeattiktok.com (`_establish_session`).
- **Descriptions are plain text** — no HTML stripping, unlike Amazon.
- **An incomplete run raises, it never returns short.** Exhausting the retry
  budget or the page budget raises `JobSearchError` and discards what was
  collected. A truncated list is indistinguishable from "these jobs are gone"
  to the incremental lifecycle, and losing one TikTok page is only ~13% of the
  kept board — inside the `partial_scrape` guard's ~85% blind spot, so it would
  reach close-detection. Same reasoning as Amazon; see
  `docs/incidents/2026-03-29-mass-job-closure.md`.

**TikTok Configuration (`tiktok_jobs_scraper/config.py`):**
- `SEARCH_QUERIES` - `["software engineer"]` (~716 of a ~3,900 global catalogue)
- `LOCATION_FILTER` - `"United States"`, applied client-side
- `INCLUDE_TITLE_KEYWORDS` / `EXCLUDE_TITLE_KEYWORDS` - title filters; EXCLUDE is
  matched on **word boundaries** ("HR" as a substring matches "T-h-r-eat")
- `JOBS_PER_PAGE` - 100
- `MAX_PAGES` - 50 safety bound (hitting it raises rather than truncating)

## Meta Scraper Details

The Meta scraper uses **Playwright GraphQL response sniffing** — no pagination API and no detail-fetch phase:

1. **Single GraphQL POST:** Navigates `https://www.metacareers.com/jobsearch` (a client-side SPA), attaches a response handler that intercepts every `/graphql` POST, and mines the response whose `data` subtree contains `all_jobs` / `featured_jobs`. The whole US catalogue (~890 jobs) arrives in one shot — there is no `offset`/`cursor` parameter to drive.
2. **Descriptions are NOT inline:** `scrape_job_details_streaming` is a pass-through; `posted_on` is always `None` (no date in the payload, same as TikTok).

**Key Differences from Other Scrapers:**
- **No pagination.** The entire catalogue is returned in a single GraphQL response; asking for another page is not possible.
- **Anchor on leaf arrays, not wrapper names.** Meta has already renamed its GraphQL operation/container once (silently zeroing the sibling adapter for 41 days). The parser walks `data` for any dict containing `all_jobs` or `featured_jobs`, so it survives a `..._v3` wrapper rename.
- **Client-side US + title filtering.** `metacareers.com/jobsearch` returns the global catalogue (~890 jobs); narrowing to US roles is done by tokenising the `City, ST` location format and matching against US state/territory codes, spelled-out state names, and `US`/`USA` country tokens — NOT a substring match on "United States" (which matches zero Meta rows).
- **An empty or short capture RAISES, never returns short.** Parsing fewer than 90% of the advertised `job_count` raises `MetaCaptureError` and discards the result — same class of bug as the 2026-03-29 mass-closure incident.
- **Same-origin navigation is required** for GraphQL interception (cross-origin response bodies are blocked by the browser sandbox).

**Meta Configuration (`meta_jobs_scraper/config.py`):**
- `LIST_URL` - `https://www.metacareers.com/jobsearch`
- `FILTER_US_ONLY` - `True`; set `False` to keep the global catalogue
- `MIN_COMPLETENESS_RATIO` - `0.9` (90% of advertised `job_count` must parse)
- `INCLUDE_TITLE_KEYWORDS` / `EXCLUDE_TITLE_KEYWORDS` - title filters; EXCLUDE matched on word boundaries
- `RESPONSE_WAIT_S` / `PAGE_TIMEOUT_MS` - timeouts for the SPA hydration

## Common Tasks

**Running Google Scraper (JSON Mode):**
```bash
python scripts/run_scraper.py --detail-scrape -o output/google_jobs.json
```

**Running Apple Scraper (Database Mode):**
```bash
python scripts/run_scraper.py --company apple \
  --db-url "postgresql://postgres:postgres@localhost:5432/jobscraper"
```

**Running All Scrapers:**
```bash
python scripts/run_scraper.py --company all \
  --db-url "postgresql://postgres:postgres@localhost:5432/jobscraper" --incremental
```

**Running Incremental Database Scrape (PostgreSQL):**
```bash
# First run: Full scrape to populate database
python scripts/run_scraper.py --company google \
  --db-url "postgresql://user:pass@host/db" --detail-scrape

# Subsequent runs: Fast incremental updates (only new jobs)
python scripts/run_scraper.py --company google \
  --db-url "postgresql://user:pass@host/db" --incremental
```

**Testing Changes:**
```bash
python scripts/run_scraper.py --max-jobs 5 --no-headless -v
python scripts/run_scraper.py --company apple --max-jobs 5 -v
```

**Running Tests:**
```bash
pytest                    # All tests
pytest tests/unit         # Unit tests only
pytest tests/integration  # Integration tests only
pytest -v                 # Verbose output
```

**Resuming Failed Scrape (JSON Mode):**
If scraping is interrupted, checkpoint is automatically saved. Resume with:
```bash
python scripts/run_scraper.py --resume
```

**Adding Search Queries (Google):**
Edit `google_jobs_scraper/config.py` and add to `SEARCH_QUERIES` list. Currently only "software engineer" is active. Available but commented out: software developer, frontend engineer, backend engineer, data scientist, etc.

**Modifying Filters:**
Edit company-specific `config.py`:
- `INCLUDE_TITLE_KEYWORDS` - Jobs must match at least one keyword
- `EXCLUDE_TITLE_KEYWORDS` - Jobs matching these are filtered out
- `LOCATION_FILTER` - Location filter (US-only for Google, configurable for Apple)

Every scraper lists `intern` in `INCLUDE_TITLE_KEYWORDS` and matches its INCLUDE list through `shared.utils.title_matches_keyword`. Most keywords match as case-insensitive substrings (e.g. `software`, `ML`, `iOS`), but whole-word keywords like `intern` (see `_WHOLE_WORD_KEYWORD_PATTERNS`) match only as whole words — so `intern` matches "Software Engineering Intern"/"Internship" but not "Internet"/"International"/"Internal", and `HR` matches "HR Systems" but not "Chrome"/"Threat". Google, Apple and Microsoft match EXCLUDE through the same helper; Amazon, TikTok and Meta keep their own word-boundary EXCLUDE regex. `intern` admits interns of every discipline (e.g. "Finance Intern") unless the EXCLUDE list drops them; Apple and Meta have no server-side keyword search, so their title filter is the only narrowing.

**Adding a New Company Scraper:**
1. Create new directory: `scripts/<company>_jobs_scraper/`
2. Implement scraper extending `BaseScraper` from `shared/base_scraper.py`
3. Create `parser.py`, `config.py`, and optionally `api_client.py`
4. Add company to `run_scraper.py` CLI choices and scraper factory
5. Add a `SourceId.<COMPANY> = "<id>_scraper"` member in `shared/constants.py`
6. **Register the company's careers hosts** in `SCRIPT_COMPANY_CAREERS_HOSTS`
   (same file, right below `SourceId`). Without it, a user who pastes the new
   company's careers URL into Add Companies triggers a one-time discovery — a
   Claude call and a headless Chromium session — that builds a private duplicate
   of the board you just published. A guard test
   (`src/backend/api/tests/test_careers_host_match.py`) fails if a `*_scraper`
   `SourceId` has no entry, so this cannot be forgotten silently. Full rules:
   `.claude/skills/add-company/SKILL.md` § Step 7.
7. Add unit and integration tests

## Critical Gotchas

1. **Playwright Installation Required**: Must run `.venv/bin/playwright install chromium` after pip install - browser binaries are separate from Python package
2. **Detail Scraping is Slow**: `--detail-scrape` makes individual requests for each job - expect 15-30 min for 500 jobs vs 2-3 min without
3. **Checkpoints Auto-Delete on Success** (JSON mode): `.checkpoint.json` only persists if scrape is interrupted - deleted automatically on completion
4. **Location Filtering is Restrictive**: Currently hardcoded to US-only jobs for both scrapers
5. **Google DOM Changes Break Parsers**: Google scraper relies on specific CSS selectors, plus the job page's embedded `ds:N` data for location - if Google redesigns careers site, update `google_jobs_scraper/parser.py`
6. **Apple Uses Location-Based Filtering**: Apple doesn't support keyword search - it filters by location only, then applies title keyword filters client-side
7. **Rate Limiting is Conservative**: 2-5s delays prevent rate limiting but slow scraping - adjust `config.py` at your own risk
8. **Run from Project Root**: Always execute as `python scripts/run_scraper.py` not `cd scripts && python run_scraper.py` - path setup depends on project root
9. **Database Mode Requires --db-url**: Incremental mode requires database connection - use `--db-url postgresql://user:pass@host/db`
10. **Tables are env-agnostic**: All environments (local, prod, test schemas) share bare names — `job_listings`, `scrape_runs`, `users`, `user_enabled_companies`. There is no `--env` flag and no `SCRAPER_ENVIRONMENT`. Test isolation uses throwaway Postgres schemas via `PYTEST_SCHEMA` + `search_path`; see `src/backend/AGENTS.md` § Schema migrations.
11. **Incremental Mode Needs Initial Full Scrape**: First run should be without `--incremental` to populate database, subsequent runs use `--incremental`
12. **Apple Job IDs Include Location**: Apple job IDs have location suffix for uniqueness - this is intentional to distinguish same role in different locations
13. **Microsoft Uses Eightfold APIs**: Microsoft scraper primarily uses JSON APIs (`/api/pcsx/*`) with HTML fallback - if APIs change, check Eightfold documentation
14. **Microsoft Position IDs are Large Numbers**: Microsoft uses 16-digit numeric position IDs - ensure database columns can handle large integers or store as strings

## See Also

- **ARCHITECTURE.md** - Detailed architecture documentation with workflow diagrams
- **README.md** - User-facing documentation
- **Root AGENTS.md** - Parent project documentation
- **TypeScript Job Model**: `src/frontend/src/types/index.ts` - Data model that scraper output aligns with
