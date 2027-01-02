# Backend API (FastAPI)

Python FastAPI web API that serves job data from PostgreSQL and runs automated scrapers.

## Commands

```bash
# From project root
./local up                                       # Install, build a database, start (docs/LOCAL-SETUP.md)
source .venv/bin/activate

# By hand, against a database of your own
PYTHONPATH=. uvicorn src.backend.api.main:app --host 0.0.0.0 --port 8000 --reload

# Testing (from src/backend/), against a database from `eval "$(./local env)"`
cd src/backend && pytest                                 # Run all backend tests
cd src/backend && pytest -v                              # Verbose output
cd src/backend && pytest api/tests/test_jobs_router.py   # Single file
cd src/backend && pytest -n 4 --dist loadfile            # Parallel, as each CI shard runs it (pytest-xdist)

# Type checking (from src/backend/) — run before committing; CI gates on it
cd src/backend && mypy                                   # Static type check (config in pyproject.toml)
```

## Tests run in parallel in CI

CI splits the test files over three jobs, and each job runs its share with **pytest-xdist**
(`pytest -n 4 --dist loadfile`). Two things make that safe, and new tests must not break either:

- **A file never splits across workers** (`loadfile`), so a module-scoped fixture — every
  `db_conn` schema — stays in one process.
- **Each worker has its own database**, `<TEST_DATABASE_URL's db>_gw<N>`, dropped and
  recreated at the start of every run (`_use_worker_database` in `api/tests/conftest.py`).
  `DATABASE_URL` is pointed at it too, because the Procrastinate app builds its connector
  from it at import time. This is what makes per-DATABASE state safe: the
  `CREATE EXTENSION pg_trgm` bootstrap races between concurrent sessions, and Procrastinate's
  tables in `public` would otherwise mix jobs from different modules into one count.
  Two `-n` runs at once against the same `TEST_DATABASE_URL` (two worktrees) want the
  same `_gw<N>` databases: the second one stops at startup with "is in use" rather than
  dropping them out from under the first. Give one of them a different database.

Do not make a test depend on what ANOTHER file left in the database — under xdist that
file may have run in a different worker, or not yet. (The `/health/worker` tests once read
Procrastinate tables that only an earlier module had created in `public`; a test that needs
those tables takes the `procrastinate_schema` fixture.) Plain `pytest` (no `-n`) still uses
`TEST_DATABASE_URL` directly, and points `DATABASE_URL` at it too.

## Type checking

Static type checking is enforced by **mypy** (config in `src/backend/pyproject.toml`)
and runs in CI as its own job, "Backend types" — a type error fails the build, so `mypy` must be
clean before committing (mirrors the frontend's "Zero TypeScript Errors Required").

- **Baseline** (over `api/`): `disallow_untyped_defs` + `disallow_incomplete_defs` +
  `check_untyped_defs` + `warn_return_any` + `warn_redundant_casts` +
  `warn_unused_ignores` + `no_implicit_optional`. Every function in the production code
  has typed params and a return type; DB rows that cross into routers are carried as `TypedDict`
  (e.g. `UserRow`) via `typing.cast(...)` so a `db_models` column rename surfaces as a
  mypy error at the read site, not a runtime `KeyError`.
- **psycopg2 is intentionally untyped** (`ignore_missing_imports`): the code uses
  `RealDictCursor` (dict rows) and the published tuple-row stubs would fight that. The
  `conn: Connection` annotations are convention; data-shape safety lives in the
  Pydantic models / `TypedDict`s, not the driver.
- **Ratchet (not yet checked, tighten later)**: `api/tests/` and `api/eval/` are
  excluded (see the `exclude` in `[tool.mypy]`). Enable them module-by-module in a
  follow-up. New production code under `api/` is checked from day one.

## Prerequisites

- PostgreSQL; `./local up` starts it and builds the database. An empty one cannot be migrated by the backend alone: the chain starts from the tables in `dev/local/pre_alembic.sql`. Key tables include `job_listings`, `scrape_runs`, `users`, `user_enabled_companies`, `user_saved_filters`, `user_keyword_lists`, `admins`, `features`, `feature_upvotes`, `companies`, `locations`, `job_locations`, `job_enrichment`, `job_categories`, `job_levels`, `job_subcategories`, `company_categories`, `company_category_members`, `app_settings`, `feedback`, `worker_heartbeats`, the email digest's `email_digest_runs` / `email_digest_sends` / `email_digest_send_jobs` / `email_suppressions` / `resend_events`, and others — see `src/backend/docs/database-schema.md` for the full schema.
- Python 3.13+ with dependencies from `src/backend/api/requirements.txt`

## Configuration

All configuration via environment variables:

| Env Var | Description | Default |
|---------|-------------|---------|
| `DATABASE_URL` | PostgreSQL connection URL | `postgresql://postgres:postgres@localhost:5432/jobscraper` |
| `SCRAPER_INTERVAL_HOURS` | Hours between auto-scrape cycles | `1` |
| `SCRAPER_COMPANIES` | Comma-separated company list | `apple,google,microsoft,amazon,tiktok,meta` |
| `SCRAPER_DETAIL_SCRAPE` | Fetch job detail pages | `true` |
| `SCRAPER_TIMEOUT_MINUTES` | Max time per scrape | `90` |
| `SCRAPER_SCRIPTS_PATH` | Path to Python scripts | `../../scripts` (local) / `/app/scripts` (Docker) |
| `SCRAPER_PYTHON_PATH` | Python interpreter path | `python3` |
| `DB_POOL_MIN` | Database connections kept open in the pool. A returned connection above this number is closed, so a burst larger than it reconnects (about 440 ms each in prod) | `8` |
| `DB_POOL_MAX` | Maximum database connections in pool | `15` |
| `DB_POOL_TIMEOUT` | Database pool connection timeout (seconds) | `5` |
| `PORT` | Server port | `8080` |
| `CORS_ORIGINS` | Comma-separated allowed origins | `http://localhost:3000,http://localhost:5173,http://localhost:8000` |
| `AUTH0_DOMAIN` | Auth0 tenant domain (e.g., `myapp.us.auth0.com`) | *(required for auth)* |
| `AUTH0_AUDIENCE` | Auth0 API audience identifier | *(required for auth)* |
| `GOOGLE_CLIENT_ID` | Google OAuth client ID for One Tap validation | *(optional)* |
| `WORKDAY_PROXY_URL` | Residential proxy for the Workday pods in `WORKDAY_PROXY_PODS` (`http://user:pass@host:port`, a secret: never logged). Unset = all Workday traffic direct. See Workday egress | *(optional)* |
| `WORKDAY_PROXY_PODS` | Comma-separated Workday pod hosts that go through `WORKDAY_PROXY_URL`; other pods stay direct | `wd1.myworkdayjobs.com,wd5.myworkdayjobs.com` |
| `INTERNAL_API_KEY` | Shared secret for X-Internal-Key middleware (server-to-server auth); unset = allow all requests, log warning | *(optional)* |
| `ANTHROPIC_API_KEY` | Anthropic API key for Claude Haiku Tier-2 location normalization and eval runs | *(required for normalization)* |
| `ENRICHMENT_CLAIM_TTL_MINUTES` | Stale-claim reclaim window in minutes: a claimed row not written in time goes back to the queue (must exceed one Decider run, 5 minutes at most). Also the relabel tier's lease: a stale-label row leased but not relabelled in time is eligible again | `240` |
| `ENRICHMENT_REQUIRE_JUDGE_PASS` | If true, hold judge-flagged rows as `needs_human` instead of publishing `done` | `false` |
| `ENRICHMENT_CLAIM_WITHOUT_DESCRIPTION` | If true, allow claiming description-less rows (e.g. Workday/Eightfold) | `false` |
| `ENRICHMENT_CUSTOM_SHARE_PCT` | Share of each claim batch reserved for custom (user-added) companies; `0` disables custom claiming | `10` |
| `ENRICHMENT_CUSTOM_PER_COMPANY_CAP` | Per-custom-company eligibility window: only a company's newest N *unclaimed* OPEN rows compete for the custom slice | `500` |
| `ENRICHMENT_BACKEND_BATCH` | Jobs the backend Decider task claims per run (one run a minute, ~0.45s and ~$0.00007 per job). The spend cap | `200` |
| `PERPLEXITY_API_KEY` | Perplexity key for the backend Decider task (`tasks/enrich_pending.py`): every minute, claim a batch (`services/enrichment_claim.py`), label each job with one Perplexity Decider call, write with `apply_result()`, record one tick. Set = the task runs; unset = logged once, nothing claimed. Sent only in the `Authorization` header, never logged | *(optional)* |
| `POSTHOG_PROJECT_TOKEN` | PostHog analytics API key — if unset, all analytics is disabled (`get_posthog()` returns `None`) | *(optional)* |
| `POSTHOG_HOST` | PostHog ingestion host (US cloud endpoint) | `https://us.i.posthog.com` |
| `FEEDBACK_RATE_LIMIT_MAX` | Max feedback submissions per client IP per window | `5` |
| `FEEDBACK_RATE_LIMIT_WINDOW_SECONDS` | Rate-limit sliding window duration (seconds) | `60` |
| `RESOLVE_RATE_LIMIT_MAX` / `..._WINDOW_SECONDS` | Burst limit on `POST /api/companies/resolve`, per authenticated user | `10` / `60` |
| `USER_COMPANY_ADD_RATE_LIMIT_MAX` / `..._WINDOW_SECONDS` | Burst limit on `POST /api/users/companies`, per authenticated user. In-memory, so it resets on deploy — a burst smoother, not the spend guard | `10` / `60` |
| `USER_COMPANY_RENAME_RATE_LIMIT_MAX` / `..._WINDOW_SECONDS` | Burst limit on `PATCH /api/users/companies/{id}` (the rename), per authenticated user. Its OWN bucket, an order of magnitude looser than the add pair: a rename is one UPDATE — no browser, no outbound request, no LLM — so it charges neither the add burst limiter nor the monthly cap (fixing a typo must not cost one of twenty adds) | `30` / `60` |
| `CUSTOM_COMPANY_MONTHLY_ADD_LIMIT` | **The spend guard.** URLs one user may submit to `POST /api/users/companies` per UTC calendar month (resets on the 1st). Every submission counts — success, refusal, already-published — and deleting a company does **not** refund a slot. Counted off the append-only `company_add_attempts` audit (`services/add_quota.py`), which is what makes "no refund" real. **The number is the number of adds allowed — `0` allows NONE** (a per-user kill switch; it is not an "unlimited" sentinel, and it boots with a WARNING). **Fail-closed both ways**: a typo'd env var NAME is dropped by `extra="ignore"` and this 20 stands, and a typo'd VALUE landing on `0` blocks adds instead of granting unbounded spend. Local dev uses a large number (10000), never 0. **Admins are exempt** — the cap never refuses a caller with a row in `admins` (the same grant `require_admin` reads), their adds are still recorded, the 10/60s burst limiter still applies, and `GET /api/users/companies` omits the `quota` block so the counter agrees with what is enforced. The lookup fails CLOSED: an error means "not an admin" and the cap applies | `20` |
| `COMPANY_NAME_SEARCH_ENABLED` | Accept a typed company **name** in the add box, not only a URL. Off (default) → `POST /api/companies/search-by-name` returns **503** and the box stays URL-only. On → one Browserbase **Search** call per attempt (~$0.007; the plan includes 1,000 free), then free deterministic scoring of all 25 results via `resolve_ats_url` — no model call, no browser. Needs `BROWSERBASE_API_KEY`. **Independent of `CAPTURE_USE_BROWSERBASE`**: that buys Browsers for discovery, this buys the Search API — different products, separately priced. Pair with the build-time `VITE_COMPANY_NAME_SEARCH_ENABLED`, backend first | `false` |
| `BROWSERBASE_API_KEY` / `BROWSERBASE_PROJECT_ID` | Browserbase credentials. Read by discovery's optional hosted-browser path (`CAPTURE_USE_BROWSERBASE`) and by name search (`COMPANY_NAME_SEARCH_ENABLED`, which needs only the key) | *(optional)* |
| `STRIPE_SECRET_KEY` / `STRIPE_WEBHOOK_SECRET` / `STRIPE_PRICE_ID_PRO` | Stripe billing (`services/billing_service.py`). All optional: with any unset, Checkout/Portal/webhook answer **503** and `GET /api/billing/subscription` reports `billingEnabled: false` (the page disables Upgrade). `sk_test_…` locally, live keys only in Railway prod at launch. The webhook secret is per endpoint — `stripe listen` prints a local one, the Dashboard endpoint has its own; a mismatch 400s every event | *(optional)* |
| `PUBLIC_APP_URL` | Frontend origin for Stripe's `success_url` / `cancel_url` / Portal `return_url` (no trailing slash; the Vercel origin, never Railway). **Required for billing** — `billing_configured()` checks it, so keys without it disable billing rather than send paying users to localhost. Local: `http://localhost:3000` | *(none)* |
| `EMAIL_DIGEST_TEST_RECIPIENTS` | Comma-separated addresses the owner's prod simulate CLI (`python -m api.cli.email_digest_simulate`) may act on; it refuses every other account. It does NOT limit the daily run, which goes to everyone eligible (the launch flag `EMAIL_DIGEST_ENABLED` was removed on 2026-12-02). Trimmed and compared lower-cased (`settings.email_digest_test_recipient_set`). Set in Railway only; never commit a real address | `""` |
| `RESEND_API_KEY` | Resend API key. Unset: the digest sends nothing (`settings.email_sending_configured`, the `billing_configured()` pattern) | *(optional)* |
| `RESEND_WEBHOOK_SECRET` | Svix signing secret of the Resend webhook. Unset: the webhook answers 503 (`settings.email_webhook_configured`) | *(optional)* |
| `EMAIL_FROM` | The digest's From address | `onesecondswe <jobs@onesecondswe.dev>` |
| `EMAIL_LINK_SECRET` | HMAC key for the click (`/c/<token>`) and unsubscribe (`/u/<token>`) tokens. Unset: sending refuses to run (also part of `email_sending_configured`) | *(optional)* |
| `EMAIL_DIGEST_MIN_CONFIDENCE` | D2: a job is listed only if its category / level confidence is at least this (0-1). A job with no description can reach it only when its title states a level (`services/decider/labels.py` clamps the others to 0.5) | `0.9` |
| `EMAIL_DIGEST_MIN_SUBCATEGORY_CONFIDENCE` | D2: when the user filters by subcategory, a job is listed only if the confidence of its main (first) subcategory is at least this (0-1), or NULL. A job can also match through its second subcategory, whose own confidence is not stored or checked (accepted 2026-12-25, so some weaker matches get through). `0.9` restores the single bar used until 2026-12-25 | `0.6` |
| `EMAIL_DIGEST_MIN_JOBS` | D3: send only when at least this many jobs clear the bar (one or more) | `1` |
| `EMAIL_DIGEST_MAX_JOBS` | Jobs listed per email; the rest are behind "See all your matches" | `10` |
| `EMAIL_DIGEST_MAX_SENDS_PER_RUN` | **The digest's named cost cap**: emails one run may send, keeping a run under Resend's free 100 a day. `0` sends nothing | `90` |
| `PUBLIC_SITE_URL` | Base URL for every link in the email (a trailing slash is stripped). Not `PUBLIC_APP_URL`, which is billing's. An invalid click token redirects here, and the unsubscribe pages link to `<PUBLIC_SITE_URL>/jobs` | `https://onesecondswe.dev` |
| `EMAIL_LINK_RATE_LIMIT_MAX` / `..._WINDOW_SECONDS` | Per-client-IP sliding window on the email's public links, one bucket each for the click redirect and the unsubscribe POST. In-memory, like the feedback limiter. **An over-limit click still redirects**; it only skips logging the click. An over-limit unsubscribe POST gets a 429 page | `120` / `60` |
| `DEV_RESET_ENABLED` | **LOCAL DEVELOPMENT ONLY. Never set this in Railway.** Registers `GET/POST /api/users/dev-reset` (`routers/dev_reset.py`), which deletes every `visibility='user'` company the caller owns and everything it owns — jobs, freshness/location/tag/enrichment sidecars, `company_scripts`, `company_harvests`, `scrape_runs`, `user_companies`, and the `company_add_attempts` audit (so the 20/month quota is refunded too). It exists because the add flow is only testable once per board: after the first add the endpoint answers "you already track this". **Off means the router is NOT registered** — the path 404s like one that was never written, rather than 403ing and advertising itself. **The flag is not the real guard**: the endpoint independently re-derives at call time that `DATABASE_URL` parses to a **loopback** host (`services/dev_reset.assert_local_database` — parsed with libpq's own `parse_dsn`, not substring-matched and not `urlsplit` alone, because a DSN's `?host=`/`?hostaddr=` parameter overrides the URL authority and would otherwise read as "localhost" while connecting to production; fail-closed on anything unparseable) **and** asks the live connection where it actually is (`assert_local_connection` — `conn.info.host` plus `SELECT inet_server_addr()`), 403ing otherwise, so setting this on the wrong machine still deletes nothing. It is also **never proxied** — absent from every `PROXIED_ROUTES` in `api/*.ts` and pinned in `NOT_PROXIED` by `src/backend/api/tests/test_proxy_path_allowlists.py`, so the QA page calls the backend origin directly. Scoped to the caller by default (`?scope=mine`); **`?scope=all` clears every user's and requires an `admins` grant** (two of its DELETEs have no WHERE clause). CLI equivalent: `scripts/one_off/dev_reset_custom_companies.py` | `false` |

**Table names are env-agnostic.** All environments share bare names (`job_listings`, `scrape_runs`, `users`, `user_enabled_companies`). Test isolation uses throwaway Postgres **schemas** via `PYTEST_SCHEMA=test_<hex>` + `SET search_path`; inside the schema the table names are the same as prod. See `docs/implementations/envAgnosticTables/PLAN.md`.

## API Endpoints

**Jobs Router (`/api/jobs`):**
- `GET /api/jobs` - List jobs (params: company, companies, status, category, level, limit, offset, **since**, **cursor**)
- `GET /api/jobs/{id}` - Get single job by ID

**Keyset pagination on `GET /api/jobs`** (ticket 1.3; closes the 2026-05-17 postmortem's
"push the time/recency filter into SQL so the result set bounds itself"):

- **Two modes, selected by parameter presence.** Passing **neither** `since` nor `cursor`
  is byte-identical to the pre-keyset behaviour — same SQL, `ORDER BY f.last_seen_at DESC`,
  same bare-array body, **no** `X-Next-Cursor` header. Passing **either** switches to
  `ORDER BY first_seen_at DESC, source_id DESC, id DESC` with a row-value boundary
  predicate. Locked by `api/tests/test_jobs_keyset_pagination.py`.
- **`?since=`** — ISO-8601 **with a UTC offset** (`Z` or `±HH:MM`); naive values are a 422,
  never assumed-UTC. **Inclusive**: `first_seen_at >= since`. No server default; which window
  the Recent page opens on is the frontend's business.
- **`?cursor=`** — opaque `base64url("<first_seen_at ISO-8601 UTC>|<source_id>|<id>")`,
  minted by the server, echoed back verbatim by the client. Codec + validation live in
  `api/pagination.py`. Malformed input is a **422 with a specific reason** — never a
  silently-ignored parameter, which would restart the walk at page 1 with no signal.
- **`X-Next-Cursor` response header** — the next page's token. Present **iff** the page came
  back full (`len(page) == limit`); its **absence is the only end-of-walk signal**. The body
  stays a bare JSON array in both modes, so cursor support is purely additive for every
  existing consumer. A trailing exactly-full page costs one extra round trip returning `[]`.
- **Sort key rationale:** `first_seen_at` is IMMUTABLE (unlike `last_seen_at`, re-stamped on
  every OPEN row every scrape cycle), and `(source_id, id)` is the composite PK, so the tuple
  is unique. Both properties are load-bearing — without the first, a concurrent scrape
  reshuffles the ordering mid-walk; without the second, rows sharing a `first_seen_at` page
  non-deterministically. The UI no longer sorts at all — it renders the rows in the order
  this endpoint returns them (`selectRecentJobsSorted` was deleted with the client-side
  walk), so this ORDER BY *is* the Recent page's ordering, not a mirror of one.
- **Header delivery is THREE hops, all wired here:** `api/jobs.ts` (the Vercel proxy)
  re-emits it explicitly — `forwardResponse` copies status + body only — `CORSMiddleware`
  in `main.py` lists it in `expose_headers` for callers hitting the backend directly, and
  `vercel.json`'s `/api/(.*)` block adds `Access-Control-Expose-Headers: X-Next-Cursor` for
  cross-origin callers of the proxy. Adding a response header to this endpoint without doing
  all three means it silently never reaches the client. Note `api/jobs.ts` forwards
  `since`/`cursor` on **presence** (`!== undefined`), not truthiness — dropping an empty
  `?cursor=` would turn the backend's 422 into a silent page-1 restart.
- **`offset` is a 422 in keyset mode.** Both answer "where does this page start?", and
  `get_jobs` applies both — the cursor seeks to the boundary and `OFFSET n` then discards
  the first `n` rows past it, a 200 with silent row loss. `offset=0` is fine (default,
  no-op); the legacy path still supports `offset` normally.
- **A cursor is only meaningful under the filter set it was minted with.** Changing
  `companies`/`status`/`category`/`level`/`since` mid-walk is not an error and corrupts
  nothing (the cursor names a filter-independent sort position), but the resulting pages are
  relative to the *new* filters, so the walk stops being a complete enumeration of either
  set. Treat a filter change as a new walk and drop the cursor.
- **Index:** `idx_job_listings_open_first_seen_keyset` on `(first_seen_at, source_id, id)`,
  partial `WHERE status = 'OPEN'` (migration `08765ce81d35`). Plain ASC columns served by a
  BACKWARD index scan; verified by EXPLAIN at prod scale to have **no Sort node** and to take
  the cursor tuple as an `Index Cond`, not a `Filter`. Any request that does **not** filter
  to `status=OPEN` — including one that **omits `status` entirely**, not just
  `status=CLOSED` — falls off the partial index and sorts. Correct, just unindexed, and no
  real caller does it.

**QA Router (`/api/jobs-qa`):**
- `GET /api/jobs-qa/stats` - Job statistics (params: company; returns total, open, closed, by company)
- `GET /api/jobs-qa/scrape-runs` - Scrape run history (params: company, limit; `skippedUpdate` is tri-state — `true`/`false` from the writer, `null` for rows written before the column existed)
- `GET /api/jobs-qa/scraper-health` - Stale-scraper report (params: `thresholdHours`, default 24). Enabled companies whose newest `job_freshness.last_seen_at` (the sidecar is the only freshness store since `18fe9c20a8fd`) is older than the threshold (a company with no job rows at all counts as stale). Internal-key auth only — **not** `require_admin` — so the daily `.github/workflows/scraper-health.yml` Action can call it with one header. Because internal-key is its ONLY gate and the public Vercel proxy holds that key unconditionally, the path is NOT in `PROXIED_PATHS` in `api/jobs-qa.ts` (an allowlist — only `scrape-runs` and `trigger-scrape` are forwarded) and 404s from the internet; reach it by calling Railway directly. `TestProxyAllowlistInvariant` asserts both directions: every allowlisted path carries `require_admin`, and every route lacking it is absent from the allowlist. Always 200; the caller decides red/green. Deliberately NOT folded into `/health/worker` (that is Railway's `healthcheckPath`; a stale company would restart-loop the container).
- `POST /api/jobs-qa/trigger-scrape` - Manually trigger scraper (params: company; default: google)

**Users Router (`/api/users`):**
- `GET /api/users` - Get or create authenticated user's profile (requires Bearer token). Every endpoint that upserts the caller's row (`get_or_create_user`) also stores the token's `email_verified` claim in `users.email_verified`; a token without the claim leaves the stored value alone. The call whose INSERT creates the row mirrors `user_signed_up` to PostHog (best-effort, inside `get_or_create_user`), so each account sends it once whichever endpoint gets there first
- `PUT /api/users` - Update display name (requires Bearer token)
- `POST /api/users/visit` - Record one full-page-load visit (204; upserts the row then increments `visit_count` + stamps `last_visit_at`; requires Bearer token). Optional body `{"sessionId"}` (the PostHog session) is stored on the `user_visits` row; the visit is mirrored to PostHog as `user_visited` (best-effort)
- `POST /api/users/onboarding` - Save the first-sign-in answers and stamp `users.onboarding_completed_at` (body `category`, `subcategory`, `level`, `locations`, optional `companyCategory` (step 4), `skipped`, optional `step` 1-4 and `sessionId`; `extra='forbid'`, lists bounded like the saved-filters PUT). One transaction: `UPDATE users … WHERE onboarding_completed_at IS NULL` plus an UPSERT of those five `user_saved_filters` columns; an omitted `companyCategory` keeps the stored value (same exception as the saved-filters PUT); a NEW row gets Recent `'all'` / Trend `'90d'` explicitly (the column defaults are `'3h'`/`'7d'`). `subcategory` slug is stored only when its own category is among `category` (onboarding's UI offers Software Engineering's only). **Idempotent**: once stamped, a second call writes nothing and returns the stored stamp + saved filters. Skip keeps the answers given. Returns `{onboardingCompletedAt, savedFilters}`. Mirrors PostHog `onboarding_completed` / `onboarding_skipped` (with answer counts, `company_category_count` included; `step` on skip) only from the call that set the stamp. `GET`/`PUT /api/users` return `onboardingCompletedAt` (`null` = show the questions)
- `POST /api/users/apply-click` - Log one Apply press by a signed-in user (204; body `sourceId`, `jobId`, `surface`, optional `sessionId`; `extra='forbid'`). `surface` is one of the SPA's (`SpaApplyClickSurface`); `email` is a 422, because email clicks are written only by the server's click redirect and a client posting one would inflate the digest's click metrics. Writes `job_apply_clicks` with `job_age_seconds` computed server-side from `job_listings.first_seen_at`, then mirrors PostHog `job_apply_clicked` (best-effort). Feeds `metrics.apply_clicks_weekly` and the PostHog "North Star" dashboard
- `GET /api/users/enabled-companies` - List user's enabled companies (requires Bearer token)
- `GET /api/users/email-preferences` - The caller's daily email digest setting (requires Bearer token): `{dailyUpdatesEnabled, verified, eligibleReason}`. `eligibleReason` is `null` when every D1 rule holds, else the FIRST failing code in this order: `daily_updates_off`, `email_not_verified`, `no_saved_filters`, `inactive`, `suppressed`. It comes from `email_digest_selection.get_eligibility`, the rules the 5pm run applies, and leaves out job counts (nothing the reader can act on). `verified` is the stored `email_verified` claim or a Google subject. Keyed by the token's email claim like `/enabled-companies`; reads only and never creates the row, so a caller with no row gets 404
- `PUT /api/users/email-preferences` - Body `{"dailyUpdatesEnabled": bool}` (`StrictBool`, `extra='forbid'`: a string, a number or an unknown key is a 422). Writes `users.daily_updates_enabled`, the column the email's unsubscribe link turns off, so `true` re-subscribes; `updated_at` and `daily_updates_changed_at` move only on a change. Only a real change is mirrored to PostHog, as `email_unsubscribed` / `email_resubscribed` with `source: "toggle"` and the token's subject as `distinct_id` (best-effort, captured once the write has committed; a PostHog error never changes the answer); saving the same value captures nothing. Answers like the GET; 404 with no row
- `PUT /api/users/enabled-companies` - Update user's enabled companies (requires Bearer token)

**Saved Filters Router (`/api/users/saved-filters`):** all routes require a Bearer token. The scalar body carries `category`, `level` and `subcategory` — SINGULAR on a saved FILTER, where the plural `subcategories` is the JOB-side field, and the two must not be mixed. ⚠ **The `[]` collision:** `user_saved_filters.subcategory = []` means "no filter selected, show EVERYTHING", while `job_listings.enrichment_subcategories = '{}'` means "evaluated, and no specialty applies" and is TERMINAL. Same literal, opposite meanings, and the same Redux field name flows through both. The PUT is FULL-REPLACE against an `extra='forbid'` model: omitting `subcategory` clears it, and an unknown key 422s the whole object — which is why the column must exist server-side BEFORE the SPA sends the field (Railway first, Vercel second). **One exception: `companyCategory`** (company-category slugs, Recent page only). Omitted or `null` KEEPS the stored value; `[]` clears it. Old SPA tabs, the default-search save and WebMCP calls send PUTs without it and must not wipe it. The GET always emits it (`[]` by default), and the SPA reads its presence as "this backend knows the field" before sending it, so a new SPA against an old backend never 422s.
- `GET /api/users/saved-filters` - Scalar saved filters (per-page time windows, shared locations, active keyword-list pointers); never 404s — returns server defaults (`recent=all`, `trend=90d`, no locations) when the user has no row
- `PUT /api/users/saved-filters` - Full-replace (upsert) the scalar saved filters; 409 if an active keyword-list pointer is unknown or not owned
- `GET /api/users/saved-filters/keyword-lists` - List the user's named keyword lists by position, with the read-only built-in "Software Engineering" list (`builtin-swe`) synthesized last
- `POST /api/users/saved-filters/keyword-lists` - Create a keyword list (201); 409 on duplicate/reserved name, 422 at the per-user list cap
- `PATCH /api/users/saved-filters/keyword-lists/{list_id}` - Rename / replace tags / reorder (partial); 404 if not owned, 409 on name collision, 422 on the built-in id
- `DELETE /api/users/saved-filters/keyword-lists/{list_id}` - Delete a list (204; NULLs any active pointer referencing it); 404 if not owned, 422 on the built-in id
- `GET /api/users/saved-filters/locations/search` - Substring autocomplete over canonical location names (params: `q`, `limit`, `openOnly`)

**Jobs facets:** `GET /api/jobs/facets` - enrichment dropdown catalog with THREE dimensions (categories + levels + subcategories, each carrying labels/order/parent) from the seeded tables. All three row shapes match because the categories query selects `NULL AS parent_slug`, so `FacetOption` needs no per-dimension variant. The `subcategories` array carries 42 seeded rows across five categories (Software Engineering 19, Hardware 8, Design 2, Growth 4, Business Ops 9; Product Manager and Data Scientist have none), one dense `sortOrder` grouped by category; the client still normalizes a MISSING key to `[]`, so an older backend renders exactly today's flat dropdown. A fourth key, **`companyCategories`**, carries the company types (Big Tech, YC Alumni, ...) in display order with `parentSlug: null`. It comes from `company_categories` (seeded on boot from `api/data/company_categories.json`, not part of `taxonomy.json`), and a missing table or failed read gives `[]`, not a 500. All four lists come from ONE `UNION ALL` statement (`enrichment_monitor.get_facets`); if it fails, a warning is logged and the lists are read one by one. The SPA falls back to its bundled copy of the same JSON when the key is missing or empty.

⚠ **`parentSlug` carries TWO different meanings and they must never be confused.** On `levels` it is a FILTER-EXPANSION edge (`new_grad` sits under `entry`, so selecting Entry also matches New Grad) — that is what the client's level-expansion builder consumes. On `subcategories` it is a GROUPING edge only (the category the row belongs to), naming which parent the option renders under. Feeding the subcategory edges into the level-expansion builder would turn one category selection into all of its subcategories, silently, with a 200. The subcategory FILTER expansion is a separate, static map (`enrichment_writer.SUBCATEGORY_FILTER_EXPANSION`) precisely because `full_stack` has two expansion parents that one self-FK column cannot express.

**Public settings:** `GET /api/jobs/settings` - unauthenticated read of the client-visible feature flags (`sweSubcategoriesEnabled`). It **fails CLOSED**: any read failure returns `false`, because hidden-when-broken costs a feature that is not visible yet while failing open reveals a filter that returns nothing. The CLIENT fails closed too — a non-2xx, a non-object body, a missing key and a non-boolean value all resolve to `false` as DATA, never as an RTK error, so a 404 during a Vercel-ahead-of-Railway window looks exactly like "the flag is off". **It is a UI REVEAL switch only: the backend does NOT gate `?subcategory=` on it**, so flipping it off hides the control without stopping a value a user already saved from filtering. Deliberately NOT a field on `/api/jobs/facets` — that query has no `providesTags` and `keepUnusedDataFor: 3600`, and since the SPA sets no `refetchOnFocus`, a SUBSCRIBED facets entry never refetches for the life of the tab.

**Jobs Search Router (`/api/jobs/search`)** — the Recent Jobs page's read path. Where
`GET /api/jobs` is a windowed dump the client filters, this applies the user's whole
filter set in SQL and pages the *result*. Router `routers/jobs_search.py`, SQL
`services/job_search.py`. The catalog lookups (locations, company type) and the
`SearchFilters` mapping are ONE function, `job_search.resolve_search_filters`, shared
with the email digest (`services/email_digest_selection.py`) so the email lists exactly
what the Recent page would show the same user; change the filter mapping there, never in
a copy.

- **Params:** `status` (default `OPEN`, unlike `/api/jobs` which has none), `since`
  (inclusive, tz-aware ISO), `cursor`, `limit` (default 100, max 500), plus six
  **repeatable** multi-value filters: `category`, `level`, `company`, `location`,
  `include`, `exclude`. Repeated (`?category=a&category=b`) rather than CSV because
  canonical location names and keywords legitimately contain commas.
- **Optionally authenticated, and the token changes which rows come back.** The
  only public read path that is viewer-scoped. A Bearer token is resolved through
  `get_optional_user_lenient`, so a missing / expired / unverifiable one degrades
  the caller to anonymous rather than 401-ing the feed. A resolved caller's OWN
  `visibility='user'` boards are added to the result — `_resolve_owned_source_ids`
  reads `user_companies` server-side and nothing on the request reaches that set,
  so it can only ever widen the read by rows the caller provably owns
  (`database._OWNED_USER_COMPANY_PREDICATE`). The page query and the recency tiles
  take the SAME scope; a mismatch would publish the *size* of a private board
  above a list that hides it. Anonymous emits the blanket guard, byte-identical.
  `api/jobs.ts` forwards `Authorization` only when the caller sent one, and edge-
  caches `facets` only — never `search`.

  (inclusive, tz-aware ISO), `cursor`, `limit` (default 100, max 500), plus seven
  **repeatable** multi-value filters: `category`, `subcategory`, `level`, `company`,
  `location`, `include`, `exclude`. Repeated (`?category=a&category=b`) rather than
  CSV because canonical location names and keywords legitimately contain commas.
- **`?subcategory=` in full**, because every clause of it is load-bearing:
  - **Repeatable, OR within the dimension, and a slug narrows only ITS category.**
    Each slug belongs to one category (`enrichment_writer.SUBCATEGORY_PARENT_BY_SLUG`).
    A selected category that none of the selected slugs belong to keeps all its
    rows: `?category=product_manager&category=software_engineering&subcategory=backend`
    returns every PM job plus the Backend (and Full Stack) SWE jobs, and
    `?category=software_engineering&category=business_ops&subcategory=sales` returns
    every SWE job plus the Sales jobs. The SQL is `(enrichment_category = ANY(<kept
    whole>) OR enrichment_subcategories && …)`, used only when some selected category
    is kept whole; with no category, or every selected category narrowed, it is the
    plain overlap. An unknown slug belongs to no category, so beside a category it
    narrows nothing. The client matcher (`matchesSubcategory`) applies the same rule,
    and the committed oracle (`fixtures/subcategory_filter_oracle.json`) pins both.
  - **HIDES NULL AND EMPTY ARRAYS.** The predicate is `enrichment_subcategories &&
    %s::text[]`, and `NULL && x` is NULL while `'{}' && x` is false. So an active
    filter excludes BOTH the rows nobody has evaluated yet AND the rows evaluated to
    "no specialty applies". Mid-backfill that is most SWE rows; on day 0 it is all
    of them. **This is why the reveal flag exists.**
  - **`frontend` and `backend` each also match `full_stack`; `full_stack` alone
    stays EXACT.** One-way, keyed on the SELECTED slug, same direction as
    `entry ⊃ new_grad`.
  - **50-value cap** (400 past it), not the 20 of `category`/`level`: the tree offers
    42 specialties, so it matches the 50 `models.py` allows in a SAVED filter.
  - **A well-formed but UNKNOWN slug matches nothing rather than erroring.**
    Validating against the live taxonomy would make a taxonomy migration a breaking
    API change for anyone holding a bookmarked URL.
  - **It joins the cursor fingerprint ONLY when present.** An absent key leaves the
    canonical form byte-identical to the pre-subcategory build, so every cursor
    minted before the deploy stays valid. A key that were always present — even as
    `[]` — would 409 every in-flight walk once, on deploy day, for every reader.
- **`?company_category=`** (the Recent page's "Company type"): repeatable slug from
  facets' `companyCategories`, OR within the dimension, AND with every other one
  (`company` included). The router resolves the slugs to member company ids
  (`services/company_categories.resolve_company_category_members`), then filters
  `job_listings.company = ANY(...)`. Rules:
  - `\A[a-z_]{1,40}\Z` (422 otherwise), 20-value cap (400), deduped.
  - An unknown slug, or a category with no members, matches NOTHING. The SQL
    guard is `is not None`, never truthiness: `[]` is an active filter.
  - Joins the cursor fingerprint only when present, as both the slugs and the
    resolved ids. A membership change mid-walk (a reseed on deploy) is a 409.
  - The recency tiles ignore it. Private custom boards are in no category, so an
    active filter hides them.
  - No new index: prod EXPLAIN is the keyset `Index Scan Backward` with company
    as a `Filter`, no Sort.
- **SOLE-EXPANDER SPLIT.** The `full_stack` widening runs in exactly one place per
  path. For `/api/jobs/search` that place is `services/job_search.py::expand_subcategories`
  and **the client sends its selection UNEXPANDED**. For the client-side path — the
  Companies trend page and demo mode, i.e. `filterJobsByFilters` — it is
  `matchesSubcategory`. Expanding on both sides would put two copies of the taxonomy
  in play and would persist the widened pair `['backend','full_stack']` into the
  user's saved filters and into the chips they see.
- **Response is an ENVELOPE**, not a bare array: `{jobs, nextCursor, meta}`.
  `nextCursor` present iff the page came back full; **its absence is the only
  end-of-walk signal**. In the body deliberately — `/api/jobs` uses `X-Next-Cursor`
  only because it could not break an existing body contract, and that header needs
  all three delivery hops wired or it vanishes silently. `meta`
  (`filteredTotal`, `countLast24h`, `countLast3h`) rides page 1 only. `filteredTotal`
  honours the whole filter set; the two recency counts are scoped to the caller's
  `company` list and to **nothing else** — they deliberately ignore `category`,
  `level`, `include`/`exclude`, `location`, `since` and `status`, because "Past 24
  Hours" answers "how busy are the boards I follow", not "how many rows match my
  current chips". Dropping the company scope would inflate them ~40x for a reader
  following 3 of 133 boards; adding any other dimension would change what the tile
  means while it still looks like the same number.
- **Cursors are filter-bound.** A search cursor embeds an 8-hex fingerprint of the
  filter set AND of the reader's visibility scope (`compute_filter_fingerprint` in
  `pagination.py`); replaying one under different filters — or as a different
  viewer, which a session expiring mid-walk does unprompted — is a **409**, not a
  silently-incoherent walk. `limit` is excluded
  from the fingerprint, so changing page size mid-walk stays legal — but `since` is
  included, so **a client must freeze its window bound and replay it verbatim**.
- **409 vs 422 on `cursor` is a contract, not a detail.** `409` = the token decoded
  perfectly but names a different query (fingerprint moved, or `_SEARCH_CURSOR_VERSION`
  did) — the fix is mechanical and belongs to the CLIENT: drop the cursor, re-request
  page 1. `422` = the token is malformed and nothing downstream can repair it. The
  frontend needs the split: it renders 400/422 `detail` to the reader verbatim, and
  "restart the walk from page 1" is not a sentence a reader can act on — while its
  next-page Retry replays the same rejected cursor. `useRecentJobsSearch` keys its
  restart on the 409 (`STALE_CURSOR_STATUS`). Raised as `StaleCursorError`, a subclass
  of `InvalidCursorError` so `/api/jobs` (no fingerprint, never raises it) is unchanged.
- **Filter semantics** are a port of the frontend matcher this replaced. Dimensions
  AND, values within a dimension OR. An active `category`/`level` filter **hides
  unenriched (NULL) rows** — ~65% of OPEN rows. `entry` expands to
  `{entry, new_grad}`. Keyword terms match title / raw location / company
  (`matchesSearchTags` on the client does not search company). `department` is NOT
  searched: E7 Phase 3 (#248) deleted the field from the frontend model, so
  matching the `experience_level` column it used to map to would make the endpoint
  WIDER than the page it replaces. `team` is not searched
  because no transformer ever populates it — there is nothing to match.
  Locations resolve hierarchically against the `locations` catalog, including the
  synthesized `United States` and `<State>, US` options that have no catalog row.
- **Keyword terms match WHOLE words, never substrings.** The server compiles each
  term with `_keyword_regex` into a `~*` regex with `\y` boundaries; the client
  (`compileKeyword`) builds the same thing. Both follow these rules:
  - **Strict, no stemming.** `intern` does not match "International",
    "Internal" or "Internship". `engineer` does not match "Engineering" or
    "Engineers", so the built-in Software Engineering list matches fewer rows than
    it did as a substring. That was a deliberate owner decision (2026-11-25).
  - **A multi-word term is an adjacent phrase.** Its words are joined by any run
    of spaces or tabs, never by the newline that separates `search_text`'s
    fields.
  - **A boundary is only required on a side whose edge is a letter or digit.**
    `C++` matches "C++ Developer" but not "ObjC++"; `.NET` matches "ASP.NET".
  - **"Word character" means the DB locale's.** That is libc `en_US.utf8`, so
    accented letters count. The client mirrors it with `[\p{L}\p{Nd}_]`.
  - **A blank (whitespace-only) term is a 422.**
- **Keyword tags were removed on purpose (owner decision, 2026-12-25). Don't bring
  them back or improve them.** Labelling used to store free-form skill tags per job
  in `job_tags`, and keyword search matched them. Nothing writes, reads, searches or
  shows them now, and migration `8d7dbb735baa` took them out of `search_text`. The
  `job_tags` table, its old rows and its indexes are still there only because
  dropping them deletes production data, which needs the owner's separate yes.
  (Readers' saved keywords, `user_keyword_lists.tags`, are a different thing and stay.)
- **Index:** `idx_job_listings_open_category_keyset` on
  `(enrichment_category, first_seen_at, source_id, id)` partial `WHERE status='OPEN'`
  (migration `4b5d40dbc774`) — equality column leading, sort tuple trailing, so a
  category filter is an ordered seek instead of a scan that discards ~99% of the
  corpus. Four columns, not five: wedging `enrichment_level` in would order entries
  by level within a category and destroy the ordering for the common category-only
  query.


**Job enrichment** (labelling) runs in the backend Decider task, not behind an endpoint: the task (`tasks/enrich_pending.py`) claims with `services/enrichment_claim.py` (new jobs first; any spare room in the batch goes to the **relabel tier**, `claim_relabel_batch`: OPEN `'done'` rows with stale labels, not human-corrected and without human subcategories. Stale means `job_enrichment.taxonomy_version` is not `pplx-…` (a retired laptop model's labels) or starts with a prefix in `RELABEL_STALE_DECIDER_PREFIXES` (an old Decider rubric; today `r3` and `r5`). That list is kept by hand, so a rubric edit never starts a paid relabel by itself: add the old rubric's prefix when its labels should be replaced. Order: rows that carried a retired subcategory (`RELABEL_FIRST_RETIRED_SUBCATEGORIES`, today `finance_accounting`; cleared by the migration, or still held because the old container wrote it during the deploy) first, then retired-model rows, then old-rubric rows. It LEASES them with `enrichment_claimed_at` only, keeping `enrichment_status='done'`, so every read path keeps serving the old labels until `apply_result` overwrites them; a failed or crashed lease expires after `ENRICHMENT_CLAIM_TTL_MINUTES`. It stops by itself when none are left (re-checked hourly per process), and the tick's `knobs.relabel_claimed`/`relabel_written` and notes show its share; title-priority order — entry-level/intern, then software-engineering (which includes the "Member of Technical Staff"/MTS house title and the MTS/SMTS/LMTS/PMTS acronyms), then everything else, newest `first_seen_at` within each tier; the batch is **split** — `ENRICHMENT_CUSTOM_SHARE_PCT` of it is reserved for custom companies, dealt round-robin across them, and each slice absorbs the other's unused budget), labels each job with one Perplexity Decider call (`services/decider/`), writes with `services/enrichment_writer.apply_result()` and records one tick per run in `enrichment_ticks` (`enrichment_monitor.record_tick()`). Rubric quality is measured by the human-run golden-set eval `api/eval/decider_eval.py` (the `decider-review` skill). The laptop enricher and its `/api/internal/enrichment/*` routes were removed in November 2026.

**Two enrichment write-path contracts — worth stating once, plainly:**

1. **`apply_result()` is FULL-REPLACE, EXCEPT subcategories.**
   Its `job_enrichment` upsert overwrites the whole audit row from the payload, so
   every result has to carry `clean_description`. The exception: a result that
   OMITS the `subcategories` key leaves both columns untouched (`_UNSET`) as long
   as the stored slugs belong to the row's category; `null` means "never
   evaluated" and clears them. Decider results always carry `subcategories`.
   Subcategories are validated PER CATEGORY
   against `enrichment_writer.SUBCATEGORIES_BY_CATEGORY` (the one map; another
   category's slug is dropped with a warning).
2. **`job_listings.enrichment_subcategories` has NO FOREIGN KEY.** Postgres cannot
   FK-check array elements. `TestTaxonomyParity` (plus `test_taxonomy_artifact.py`)
   is the enforcement.

**Admin Enrichment (`/api/admin/enrichment/*`, requires admin):** `GET /summary` (OPEN jobs labelled by the backend Decider — `taxonomy_version LIKE 'pplx-%'`, `enrichment_status='done'`, category set — plus how many are low confidence, `classify_confidence < 0.7` and not human-corrected; overall, per category, and per subcategory with a `noSubcategory` bucket, a two-slug job counting under both), `GET /jobs` (paginated labelled jobs in one selection: `category`, its `subcategory` or `noSubcategory`; `lowOnly`; `sort` = `score` | `subcategory` | `posted` with `dir`, allowlisted, NULLS LAST, PK tail; with a subcategory picked, the shown and sorted confidence is THAT slug's probability parsed from `classify_reasoning` in SQL; `categoryConfidence`/`levelConfidence` are parsed too; the page is picked in a narrow subquery before the company join, which took OFFSET 23,000 from ~400 ms to ~100 ms on prod), `POST /jobs/{source_id}/{job_id}/correct` (publish human labels + lock row; sets `human_decision='corrected'`; subcategories validated against the corrected category's own slugs, and re-categorising without the key re-queues the array — the table in `apply_correction`), `POST /jobs/{source_id}/{job_id}/reenrich` (reset + unlock; clears `human_decision`), `POST /enrichment/subcategories/reset` (SCOPED source-keyed rollback — `dryRun` defaults to TRUE, and `source='human'` is never matched implicitly). Backing SQL in `services/enrichment_monitor.py`. `job_enrichment.human_decision` (`NULL` | `corrected` | `confirmed_correct`, the last from the retired Confirm button) is the human verdict — distinct from the judge's `judged`/`judge_passed`.

**Admin settings (`/api/admin/settings`, requires admin):** `GET /settings` (every allowlisted runtime setting, with defaults MATERIALIZED for keys that have no row), `PUT /settings/{key}`. The allowlist lives in `services/app_settings.py`, never in the DDL. `app_settings` has **no seed row** — absent means the code default, so a fresh DB, a deleted flag and a rolled-back migration behave identically.

**Admin Router (`/api/admin`):**
- `GET /api/admin/users` - List all users with admin flag (requires admin)
- `GET /api/admin/users/stats` - User statistics (requires admin)
- `GET /api/admin/users/{user_id}/visits` - Per-user visit history (requires admin)
- `GET /api/admin/feedback` - List user feedback submissions (requires admin)
- `POST /api/admin/users/{user_id}/admin` - Grant admin to user (requires admin)
- `DELETE /api/admin/users/{user_id}/admin` - Revoke admin from user (requires admin)
- `POST /api/admin/jobs/{job_id}/normalize` - Re-normalize a single job's location via Claude Haiku (requires admin)
- `PUT /api/admin/locations/aliases/{raw_text}` - Create or update a location alias (requires admin)
- `GET /api/admin/locations/aliases` - List all location aliases (requires admin)
- `GET /api/admin/locations/health` - Location normalization health overview (requires admin)
- `GET /api/admin/locations/integrity` - Location integrity check (requires admin)
- `GET /api/admin/locations/reverse` - Reverse-lookup canonical → raw texts (requires admin)
- `GET /api/admin/locations/alias-originals` - Raw texts that alias to a canonical (requires admin)
- `GET /api/admin/locations/problem-jobs` - Jobs with problematic location data (requires admin)
- `POST /api/admin/locations/re-normalize-all` - Break-glass: reset all normalization_status to NULL and re-queue (requires admin)
- `GET /api/admin/email-digest/stats?days=30` - Email clicks for Admin · Users (requires admin; `days` 1-365, default 30): `{days, daily: [{date, sends, clicks, uniqueClickers}], topUsers: [{userId, email, displayName, clicks, sends, lastClickAt}], totals: {sends, clicks, uniqueClickers, clicksAll}}`. `daily` is one row per America/Chicago date, today included, oldest first, zero-filled over `metrics.email_clicks_daily` (which has rows only for days with a send or a click). `clicks` and `uniqueClickers` leave out suspected bots, `clicksAll` keeps them; `totals.uniqueClickers` is distinct people over the window, not a sum of days. `topUsers` is the 10 people with the most non-bot email clicks (ties: latest click first), with their real sends in the window. Internal accounts, admin test sends and the clicks on them are left out everywhere, as in the view. `services/email_digest_stats.py`; reads only
- `GET /api/admin/email-digest/preview?user_id=` - Dry run of one user's digest (requires admin): the D1 verdict with every failing reason, their Recent search, the newest `EMAIL_DIGEST_MAX_JOBS` jobs before (`matched`) and after (`cleared`) the confidence bar (`minConfidence`, `minSubcategoryConfidence`) with whole-window counts, the subject/preheader it would use, `alreadySentToday`, and `wouldSend` (eligible AND enough jobs AND no real digest yet today). Reads only, rolled back; 404 for an unknown user
- `POST /api/admin/email-digest/send-test` - Send the CALLING admin their own digest now (requires admin). The recipient is the caller's stored `users.email`, found by the token's email claim; the request carries no address or user id (any body is ignored). Their saved filters, the last 24 hours, one job is enough, subject `[TEST] …`, recorded with `test_mode = true` (exempt from the one-a-day index, never moves the window or blocks a job from the real digest). Refused for a suppressed address (409); 503 without `RESEND_API_KEY` / `EMAIL_LINK_SECRET`. No new job → 200 with `sent: false`, nothing recorded
- `POST /api/admin/email-digest/run-now` - Run today's digest now, exactly as the 5pm task does (requires admin): the send cap, idempotent per America/Chicago day. If today's run exists (done, running or failed) it sends nothing and returns that run's counts with `skipReason: "already_ran"`; a run-now before 5pm means the 5pm task finds today done. Runs inline on the request's connection (about 0.6 s per email), so a large run can outlast the Vercel proxy's timeout while still finishing on Railway; 503 unconfigured

**Billing Router (`/api/billing`)** — Stripe, $6/month Pro. Runbook: `docs/implementations/pricingStripe/SETUP.md`.
- `GET /api/billing/subscription` - Caller's `plan` (billing) + `isPro` (entitlement) + `hasSubscription` + `billingEnabled`. DB read only (requires Bearer token)
- `POST /api/billing/checkout-session` - Hosted Checkout URL; creates the caller's one Stripe customer + `user_subscriptions` row on first use. **409** if a live subscription exists in the DB or in Stripe (the row only learns of a payment from its webhook). Under a per-customer advisory lock it expires the customer's other open sessions, so an old tab can never become a second subscription. 503 unconfigured, 502 Stripe error
- `POST /api/billing/portal-session` - Customer Portal URL; 404 if the caller never started Checkout
- `POST /api/billing/webhook` - **Stripe → Railway directly**: exempt from X-Internal-Key, absent from `api/billing.ts`; the Stripe-Signature over the raw body is its only auth, verified before a DB connection is taken (400 if bad). **Only the webhook grants Pro.** Each event takes a per-subscription `pg_advisory_xact_lock`, re-reads the subscription from Stripe, and dedupes on `stripe_events.event_id` in the same transaction: a replay is a 200 no-op, a failed sync a 500 Stripe retries. Unknown event types → 200
- **Entitlement:** `services/entitlements.is_pro()` — active/trialing, or past_due within `PAST_DUE_GRACE` (3 days from the failure event's Stripe time); admins always
- **Tables:** `user_subscriptions` (1:1 with users, FK **RESTRICT** — cancel in Stripe before deleting a user) and append-only `stripe_events`. `set_updated_at()` is the shared `updated_at` trigger function

**Email Router (`/api/email`)** — the email digest's public endpoints (`routers/email.py`, PLAN §6–§7 in `docs/implementations/emailDigest/`). **No Vercel function proxies them**: `vercel.json` has external rewrites `/c/:token` and `/u/:token` → Railway `/api/email/{c,u}/:token`, and Resend calls the webhook on Railway directly. A rewrite cannot add `X-Internal-Key`, so `auth/internal_key.py` exempts the PREFIXES `/api/email/c/` and `/api/email/u/` plus the exact path `/api/email/webhook`; the token or the Svix signature is their only auth.
- **Tokens** (`services/email_tokens.py`): `base64url(json) + "." + base64url(HMAC-SHA256(EMAIL_LINK_SECRET, payload segment))`, compared with `hmac.compare_digest`, no expiry, never an email address. Click `{"t":"c","s":send_id,"src","j","u":job_url}`, unsubscribe `{"t":"u","uid":user_id}`. `mint_click_token` / `mint_unsubscribe_token` raise `EmailLinkSecretMissing` without the secret; `verify_click_token` / `verify_unsubscribe_token` return `None` for anything we did not sign (and for every token while the secret is unset). A click target must be an `http(s)://` URL even when signed
- `GET|HEAD /api/email/c/{token}` - **Always a 302**: a valid token to the job URL it signs, **even when the job is CLOSED or gone** (D6); anything else to `PUBLIC_SITE_URL`, never to an unsigned URL (no open redirect). `Cache-Control: no-store`. A GET logs the click in a `BackgroundTask` AFTER the response, on its own pooled connection (`dependencies.pooled_connection`), so a slow or down DB never delays the reader: one `job_apply_clicks` row (`surface='email'`, `email_send_id`, `user_id` from the send, `job_age_seconds` as `record_apply_click` computes it, `suspected_bot` = scanner/empty user agent OR clicked < 10 s after `sent_at`) via `services/email_links.record_email_click`, then PostHog `job_apply_clicked` with `surface`, `email_send_id`, `suspected_bot` (`posthog_client.capture_user_event`, the helper the on-site events use). A send that no longer exists (its user deleted) logs nothing — `job_apply_clicks.user_id` is NOT NULL — and a vanished job logs with a NULL age. A logging failure is `logger.exception`'d and never changes the redirect. HEAD logs nothing; an over-limit IP skips the log but still redirects
- `GET /api/email/u/{token}` - A tiny HTML confirm page ("Turn off daily job updates?") whose button POSTs back to the same path through a RELATIVE form action, so it works at both `/u/<token>` on the site and `/api/email/u/<token>` on Railway. **A GET never changes state** (link scanners open links). 400 page for a bad token. No framing, no referrer, `noindex`
- `POST /api/email/u/{token}` - Sets `users.daily_updates_enabled = false` (the same setting the Recent Jobs toggle writes), stamping `daily_updates_changed_at`, and returns a 200 "You're unsubscribed" page linking to `<PUBLIC_SITE_URL>/jobs`. The page's button and RFC 8058 one-click (`List-Unsubscribe=One-Click`) behave the same; the body (first 1 KB, read by the `_unsubscribe_source` dependency) only labels the PostHog event. A POST that actually turned updates off captures `email_unsubscribed` with `source` `link` (the button's empty form) or `one_click` (a body naming `List-Unsubscribe` / `One-Click`, urlencoded or multipart), `distinct_id` = the account's `users.auth0_id` (best-effort, after the commit). Idempotent: a repeat, or an unknown user, gets the 200 and captures nothing. Bad token → 400 page, no write; DB failure → 500 page; over the per-IP limit → 429 page
- `POST /api/email/webhook` - **Resend → Railway directly** (the Stripe webhook's pattern): 503 without a usable `RESEND_WEBHOOK_SECRET`, 413 past 1 MB, then the Svix signature (`svix-id` / `svix-timestamp` / `svix-signature`, 5-minute tolerance) is verified with the `svix` package BEFORE a DB connection is taken (400 if bad). `services/resend_webhook.apply_delivery` then records `resend_events` (`ON CONFLICT DO NOTHING` on the svix id) and applies the effect in ONE transaction: `email.bounced` (hard unless `data.bounce.type` says Temporary/Transient/soft) and `email.complained` upsert every lower-cased `data.to` address into `email_suppressions` (a complaint outranks a bounce) and set the send's status, matched on `resend_message_id = data.email_id`; `email.delivered` sets `delivered`. Statuses only move forward (`sent` → `delivered` → `bounced` → `complained`; `failed` is never touched). A replay or any other type → 200 no-op; a failure → 500 and the event stays unrecorded so Resend's retry applies it

**The daily email digest (sending side)** — `tasks/send_email_digest.py` → `services/email_digest_service.py` (PLAN §3, §5). Who and which jobs come from `services/email_digest_selection.py`; this side records, renders and sends.
- **The window overlaps on purpose:** a user's window opens at their last delivered digest's `sent_at` (or 24 h ago), but the `created_at` filter reaches `WINDOW_OVERLAP` (2 h) further back. `job_listings.created_at` is stamped in Python when a scraper transforms a job, BEFORE its upsert commits, and `sent_at` is stamped after the selection ran, so without the overlap a job stamped before the send but committed after the selection would be invisible that day and "too old" every day after. The never-resend `NOT EXISTS` keeps the overlap from repeating a job an earlier digest listed.
- **The confidence bar's subcategory check** follows the search's own rule (`job_search.subcategory_whole_categories`): a selected category none of the chosen slugs belong to stays whole and its rows skip the subcategory confidence; every narrowed category (Software Engineering or not) is checked.
- **When:** Procrastinate cron is UTC-only, so the task fires at `0 22,23 * * *` and `run_scheduled_digest` acts only on the tick whose SCHEDULED time is 17:00 America/Chicago (22:00 UTC under CDT, 23:00 UTC under CST): one real run a day with nothing to change at daylight saving. The run is dated by that Chicago date (`email_digest_runs.run_date`).
- **Never twice a day:** every path (both ticks, a retry, admin run-now) first claims the day's `email_digest_runs` row with `INSERT … ON CONFLICT (run_date) DO NOTHING RETURNING`; no row, no run. The task has a `queueing_lock` (`email_digest`) but deliberately no Procrastinate `lock`: a worker killed mid-run leaves its job `doing` forever, and a `doing` job holding a `lock` would stop every later digest. A run that dies half way stays `running` and is not resumed (at most one email a day beats completeness). The queue rides the bulk lane; no lane or concurrency was added.
- **Guards before the claim:** no `RESEND_API_KEY` / `EMAIL_LINK_SECRET` → log and return; `EMAIL_DIGEST_MAX_SENDS_PER_RUN=0` (the kill switch) → log and return. Neither writes a run row, so fixing the config and pressing run-now works the same day.
- **Per user** (own `try`; a failure is `logger.exception`'d and counted, the run goes on), in a per-day hash rotation so a binding cap does not always skip the same people: their window, candidates, the bar; under `EMAIL_DIGEST_MIN_JOBS` → `skipped_below_min`; else the newest `EMAIL_DIGEST_MAX_JOBS` are recorded, rendered and sent, then PostHog `email_digest_sent` (`distinct_id` = `users.auth0_id`, the normalized sub; `job_count`, `run_date`, `test_mode`, `email_send_id`). The cap counts every Resend CALL, failed ones too, because it is a cost cap. Finally the run row gets `eligible`, `sent`, `skipped_below_min`, `failed`, `dropped_by_confidence` and `done` (or `failed` if the run itself broke).
- **Record first, then send (`deliver_digest`):** the `email_digest_sends` row and its `email_digest_send_jobs` go in ONE transaction BEFORE the email, as `status='failed'` with a "pending" error, and flip to `sent` + `resend_message_id` once Resend accepts. The row is the day's claim (the partial unique index refuses a second real one), and click tokens need its id. A Resend error overwrites the placeholder; a crash leaves "failed", which is true as far as we know. The one gap, Resend accepted but the flip to `sent` failed, is logged with Resend's id and can only repeat a job in a later digest, never send a second email that day. The Resend `Idempotency-Key` is `email-digest-<send id>`.
- **Rendering:** `services/email_digest_render.py` + `api/templates/email_digest.html` / `email_digest_job.html` (`string.Template`; every value HTML-escaped before substitution). Subject `"{n} new jobs · posted {age}"` (`n` counts every job that cleared the bar; `age` is the newest listed job's `posted_at` said like its row's "2h ago"). The preheader is only the companies ("OpenAI, Reddit, Slack and 2 more"), followed by invisible filler (`PREHEADER_PADDING`) so the inbox preview does not run on into the body. Logos come from `<PUBLIC_SITE_URL>/logos/icons/<id>.png` only for ids in `api/data/email_logo_icons.json`, else an initial-letter box; the backend image has no `src/frontend`, so regenerate that manifest with `python tools/generate_email_logo_manifest.py` after adding a logo (`test_email_logo_manifest.py` fails until you do).
- **Sender:** `services/email_sender.py` is the only Resend caller (`ResendEmailSender`, 15 s timeout). Code takes an `EmailSender`, and the admin endpoints get it from the `get_email_sender` dependency, so tests inject a fake. Sends are spaced 0.6 s apart (Resend's default 2 requests/s).
- **Metrics:** `metrics.email_clicks_daily` (one row per America/Chicago day with a send or a click: `sends`, `clicks`, `unique_clickers`, `clicks_all`) is created in the digest's migration and mirrored in `db_models.py` as a DDL hook on `job_apply_clicks`, so create_all-built test schemas have it; keep the two copies identical. `sends` = not `failed`, not `test_mode`; `clicks` = `surface='email'` and not `suspected_bot`; internal accounts and clicks on admin test sends are skipped. The admin stats endpoint reads it, and its own top-users query repeats the same exclusions (`email_digest_stats._COUNTED_EMAIL_CLICKS`). `metrics.apply_clicks_weekly` (North Star) counts email clicks as apply clicks (owner's call) but, since rev `8ac3f8bf0a74`, not `suspected_bot` rows: they add neither a click nor a session. That view is migration-only (not mirrored in `db_models.py`).
- **Testing it:** `./local run digest` sends today's digest to disk and says for each account why it got one or not; read the mail at `/__local/outbox`. `e2e/run.sh email-digest` (run from the repo root; `tools/email_digest_e2e.py`) is the local end-to-end run (`docs/implementations/emailDigest/E2E.md`); `api/tests/test_email_digest_e2e.py` is the CI journey. `api/cli/email_digest_simulate.py` is the owner's production check (`python -m api.cli.email_digest_simulate simulate --date … [--send]`, `resubscribe`): it records sends as `test_mode`, refuses any address not in `EMAIL_DIGEST_TEST_RECIPIENTS` (the daily run goes to everyone eligible; this CLI never does), and passes `window_end` so a past 5pm lists only that window's jobs. Runbook: `docs/implementations/emailDigest/PROD-CHECK.md` and the `email-digest-prod-check` skill. The toggle and the CLI share `user_service.change_daily_updates` (write, stamp, PostHog event).

**Features Router (`/api/features`):**
- `GET /api/features` - List all features with upvote counts, current user's vote state, and `completedAt` (null = open candidate, set = shipped) (optional auth)
- `POST /api/features/{feature_id}/upvote` - Add upvote for a feature (requires Bearer token)
- `DELETE /api/features/{feature_id}/upvote` - Remove upvote for a feature (requires Bearer token)

**Feedback Router (`/api/feedback`):**
- `POST /api/feedback` - Submit user feedback (public; optional Bearer token — stores anonymous if token missing/invalid)

**Companies Router (`/api/companies`):**
- `GET /api/companies` - List all enabled companies with directory profiles (public, no auth; alphabetical order)

**Locations Router (`/api/locations`):**
- `GET /api/locations/search` - Substring autocomplete over canonical location names (params: `q`, `limit`, `openOnly`; public, internal-key auth; feeds Location filter dropdowns on Recent Jobs and company hiring-trend pages)

**Health:**
- `GET /health` - Health check (returns "OK" 200, or "UNAVAILABLE" 503 if pool is down)
- `GET /health/worker` - Procrastinate worker liveness probe; checks `procrastinate_events` freshness (newest row by id, `scheduled` rows left out), combined `worker_heartbeats` freshness, **and each lane's own heartbeat freshness** (`lanes` + `stale_lanes` in the payload name which worker is dead); returns 200 OK or 503; used as Railway's `healthcheckPath` and called every 30 s, so keep its queries off full-table scans

## Key Files

```
src/backend/api/
├── main.py              # FastAPI app, lifespan, health check
├── config.py            # Pydantic BaseSettings (env vars)
├── dependencies.py      # Connection pool + get_db FastAPI dependency (get_db_awake for routes with async def code that queries)
├── models.py            # Response models with camelCase aliases
├── requirements.txt     # Python dependencies
├── auth/
│   ├── dependencies.py  # FastAPI auth dependencies (get_current_user, get_optional_user)
│   ├── jwt.py           # JWT validation dispatcher (Auth0 + Google issuer routing)
│   ├── google_jwt.py    # Google One Tap token validation via Google JWKS
│   ├── internal_key.py  # X-Internal-Key middleware (server-to-server auth for proxied routes); exempts the health checks, the two webhooks and the /api/email/{c,u}/ link prefixes
│   └── claims.py        # Typed claim helpers extracted from validated JWT payloads
├── routers/
│   ├── jobs.py                  # Jobs list and detail endpoints
│   ├── jobs_qa.py               # Stats, scrape runs, trigger scrape
│   ├── users.py                 # User profile, visit/apply-click/onboarding, enabled-companies and email-preferences endpoints (auth required)
│   ├── user_companies.py        # Private custom-company CRUD (GET/POST/DELETE/PATCH /api/users/companies; auth required)
│   ├── saved_filters.py         # Saved-filters, keyword-list CRUD, location search (auth required)
│   ├── features.py              # Feature voting endpoints (list, upvote, remove upvote)
│   ├── admin.py                 # Admin-only endpoints: user management, enrichment oversight, location normalization, and feedback
│   ├── feedback.py              # Public user-feedback submission (POST /api/feedback; optional auth)
│   ├── companies.py             # Public curated-companies directory (GET /api/companies; no auth)
│   ├── locations.py             # Public canonical-location search (GET /api/locations/search; internal-key auth)
│   ├── jobs_search.py           # Server-side filtered job search (GET /api/jobs/search; optional auth)
│   ├── dev_reset.py             # Dev-only reset endpoint (registered only when DEV_RESET_ENABLED=true)
│   └── email.py                 # Email digest public endpoints: click redirect, unsubscribe page/POST, Resend webhook (no internal key)
├── services/
│   ├── database.py      # API query functions (reuses scripts/shared/database.py)
│   ├── db_rows.py       # TypedDict definitions for raw DB row shapes
│   ├── user_service.py  # User CRUD operations (get_or_create, update, record_visit)
│   ├── user_preferences_service.py  # Enabled-companies CRUD
│   ├── saved_filters_service.py     # Saved-filters + keyword-list CRUD, built-in SWE list, location search
│   ├── admin_service.py # Admin grant/revoke and is_admin check
│   ├── features_service.py  # Feature list and upvote logic
│   ├── features_seed.py # Seed starter features + reconcile shipped (completed_at) status
│   ├── feedback_service.py  # User feedback submission persistence
│   ├── companies_service.py # Curated-companies directory queries
│   ├── companies_seed.py    # Seed/reconcile the companies table from static config
│   ├── company_categories.py # Seed company_categories + members from data/company_categories.json on boot; facets + search-filter reads
│   ├── enrichment_claim.py      # The enrichment claim tasks/enrich_pending.py uses
│   ├── enrichment_monitor.py    # Admin enrichment queries (labelled summary, labelled-jobs listing, correct/re-enrich)
│   ├── decider/                 # Perplexity Decider labelling (description clean, rubric, client, labels); rubric in api/data/decider_rubric.json
│   ├── enrichment_writer.py     # Write-back path for enrichment results and corrections
│   ├── app_settings.py      # Allowlisted runtime settings (key/value, JSONB) + the public flag read
│   ├── llm_client.py        # Shared Anthropic API client wrapper
│   ├── location_normalization.py  # Tier-1/Tier-2 normalization pipeline entry point
│   ├── location_canonicalize.py   # Claude Haiku prompt + schema for Tier-2 canonicalization
│   ├── location_admin.py          # Admin location alias CRUD and health/integrity queries
│   ├── location_monitor.py        # Location normalization health/integrity monitoring queries
│   ├── posthog_client.py    # Module-level singleton initialized at startup; get_posthog() returns None when token is unset (analytics-off graceful degradation); capture_user_event() is the never-raising server-side mirror for a known user
│   ├── rate_limit.py        # In-process sliding-window limiters for public/burst endpoints (feedback, resolve, company add/rename, email links)
│   ├── email_tokens.py      # Signed click / unsubscribe tokens for the email digest (HMAC over EMAIL_LINK_SECRET)
│   ├── email_links.py       # Email click logging (record_email_click, bot heuristics) and unsubscribe_user
│   ├── resend_webhook.py    # Resend webhook: Svix verification + dedupe/suppression/status effects
│   ├── email_digest_selection.py # Email digest: D1 eligibility, the Recent page's search built from saved filters, candidate jobs (created_at window with a 2 h overlap, never resent, confidence bar) and the admin dry-run preview. Read-only
│   ├── email_digest_service.py   # Email digest sending: the daily run (run claim, per-user deliver, send cap, counts), the 5pm America/Chicago gate (run_scheduled_digest), the admin send-test
│   ├── email_digest_render.py    # Email digest rendering: subject, preheader, HTML (api/templates/email_digest*.html, string.Template, every value escaped), plain text, List-Unsubscribe headers, logo-or-initial
│   ├── email_sender.py           # The one door to Resend: EmailSender protocol + ResendEmailSender; injected so tests use a fake
│   ├── email_digest_stats.py     # Email digest click metrics for Admin · Users (GET /api/admin/email-digest/stats): metrics.email_clicks_daily zero-filled per Chicago day, top clickers. Read-only
│   ├── scraper_lock.py  # asyncio.Lock singleton shared by runner + auto-scraper
│   ├── scraper_runner.py # Async subprocess runner for scrapers
│   ├── scraper_health.py    # Stale-scraper report query (used by GET /api/jobs-qa/scraper-health)
│   ├── auto_scraper.py  # Background scheduled scraping (Google/Apple/Microsoft/Amazon/TikTok)
│   ├── db_watchdog.py       # Daemon thread probing the DB; exits process after ~5-6 min unreachability so Railway restarts
│   ├── worker_watchdog.py   # Daemon thread exiting when worker heartbeat goes stale while DB is reachable (wedged executor)
│   ├── ashby_client.py      # Ashby ATS HTTP client
│   ├── eightfold_client.py  # Eightfold ATS HTTP client (SSRF allowlist lives here)
│   ├── gem_client.py        # Gem ATS HTTP client
│   ├── greenhouse_client.py # Greenhouse ATS HTTP client
│   ├── lever_client.py      # Lever ATS HTTP client
│   └── workday_client.py    # Workday ATS HTTP client
└── tasks/
    ├── procrastinate_app.py         # Procrastinate App instance (explicit pool sizing — two workers each pin a LISTEN connection) + schema setup + CUSTOM_ATS_FIRST_FETCH_QUEUE
    ├── heartbeat.py                 # Per-lane heartbeat tasks (bulk + interactive) backing /health/worker
    ├── job_board.py                 # The one fetch → guard → store → record path, and the one fan-out, for Greenhouse, Ashby, Lever and Gem
    ├── {greenhouse,ashby,lever,gem}_board.py  # One board each: its `JobBoard` record + its two Procrastinate tasks. A new board of this kind is one such file, its line in `tasks/__init__.py` and its queue in `_BULK_QUEUES` (`main.py`)
    ├── enqueue_{eightfold,workday}_fan_out.py  # Fan-out tasks for the two ATSs with their own handling
    ├── enqueue_recipe_fan_out.py    # 7th fan-out: */30 over `ats='recipe'` PUBLISHED boards; defers `fetch_custom_company` on `recipe_fetch` with `visibility='public'`
    ├── fetch_{eightfold,workday,custom}_company.py  # Leaf tasks with their own handling (custom covers custom/recipe boards)
    ├── claim_custom_companies.py    # Periodic task (*/15 min): claim due custom companies and defer fetch_custom_company, with jitter and a global concurrency ceiling
    ├── discover_custom_company.py   # One-time capture task: run discovery for a non-ATS careers URL (browser + Claude Haiku → accept or refuse)
    ├── normalize_location.py        # Leaf task: normalize one job's free-text location via Claude Haiku
    ├── scan_unnormalized.py         # Periodic safety-net task: find NULL-status jobs and defer normalize_location
    ├── send_email_digest.py         # Daily email digest: cron `0 22,23 * * *` UTC, acts only on the tick that is 17:00 in Chicago; `email_digest` queue (bulk lane), queueing lock only
    └── enrich_pending.py            # Periodic (every minute, one run at a time): label claimed jobs with Perplexity Decider; runs when PERPLEXITY_API_KEY is set
```

## Evals

`api/eval/` holds an **on-demand, human-run, never-CI** golden-set eval that scores
the **real** Claude Haiku output of Tier-2 location normalization against a curated
+ prod-sampled set — it catches *quality* regressions that the (LLM-mocking) unit
tests cannot. It needs `ANTHROPIC_API_KEY` and spends real money (~a few cents/run).

```bash
# from repo root (so .env.local is auto-loaded)
PYTHONPATH=. python -m src.backend.api.eval.eval_locations --set all
```

Run it before merging any change to the location-normalization logic (prompt,
model, schema, `CanonicalLocation`/`LocationSpec`, the `anthropic` SDK pin) and
before a `re-normalize-all` backfill. The **pure scorer** (`api/eval/scoring.py`)
is unit-tested in the normal suite (`api/tests/test_eval_scoring.py`). Full how/when:
**`api/eval/README.md`**.

The same dir holds the **Decider eval** (`api/eval/decider_eval.py`): it scores the
backend Decider labeller (the rubric in `api/data/decider_rubric.json`) against an
Opus-labelled golden set in `api/eval/decider/`. `run` spends real Perplexity money
(about $0.02 per tune split); `score`/`compare`/`review-*` are free. Its tests
(`api/tests/test_decider_eval.py`) replay recorded responses. Workflow: the
`decider-review` skill.

A read-only, on-demand **prod monitor** (`api/eval/monitor_prod.py`) verifies the
*live* normalization pipeline (deployment, backlog drain, integrity invariants,
queue health) — run it with a read-only `MONITOR_DATABASE_URL` (no Anthropic key
needed); full runbook in **`src/backend/docs/location-normalization-monitoring.md`**.
The same CLI also carries an unrelated **group S** (storage/churn): `last_seen_at`
index bloat, HOT/write-amplification counters, and the `job_listings ⟕ job_freshness`
anti-join invariants the `/api/jobs` INNER JOIN depends on — runbook in
**`src/backend/docs/job-listings-bloat.md`**.

## Architecture

- **Database**: Connection pool managed by `dependencies.py`; table naming reused from `scripts/shared/database.py`
- **Response serialization**: Pydantic models with `alias_generator=to_camel` produce camelCase JSON matching frontend expectations
- **Background workers**: Three tasks run in the FastAPI lifespan context — **two Procrastinate workers on disjoint queue sets**, plus the auto-scraper:
  1. **Bulk Procrastinate worker** (`_BULK_QUEUES` in `main.py`, concurrency 5) — the six public ATS fan-outs + per-company fetches, the `*/15` custom-company claim tick and the recurring custom re-harvests it defers (`custom_ats_fetch`, one per board per `companies.cadence_hours` — **1 h**, matching the `*/30` public crons as closely as the INTEGER column allows; it was 24 h while a harvest still meant a browser session), the `*/30` PUBLISHED recipe-board fan-out and its per-company harvests (`recipe_fetch` — its own queue, so curated boards never spend the custom claim's per-tick ceiling of 3), `heartbeat`, `normalize`, `enrichment` (the backend Decider task, runs when PERPLEXITY_API_KEY is set), and the daily email digest (`email_digest`, one job a day: it borrows one of the five slots for about a minute and adds no lane or concurrency). Scheduled, unattended, tens of thousands of jobs.
  2. **Interactive Procrastinate worker** (`_INTERACTIVE_QUEUES`, concurrency 6) — a **reserved lane** for work a human is watching a spinner for: `custom_discovery` (a pasted URL + its five-step checklist), `custom_ats_first_fetch` (the add-time first harvest, which closes the checklist's last step), and `interactive_heartbeat`. It exists because these used to share one worker with the bulk queues, so a fan-out tick holding all five slots left a user's discovery job sitting in `todo` (2026-08-26). Splitting by queue rather than by `priority` is deliberate — priority only decides who goes next when a slot frees, and the problem was that no slot ever freed.
  - Both are supervised with auto-restart, and both pass **`install_signal_handlers=False`**. This is load-bearing: Procrastinate's default installs `loop.add_signal_handler(SIGTERM, worker.stop)`, which clobbers the `signal.signal(SIGTERM, server.handle_exit)` uvicorn set in `Server.capture_signals()`. One SIGTERM then stops only the worker — `run_worker_async` returns *normally*, so nothing is logged — and uvicorn keeps serving with no worker while still holding the port. That is exactly what happened on 2026-08-26 (14h of no jobs drained; the operator's replacement uvicorn died on "address already in use"). A normal return from `run_worker_async` is now logged as an error and restarted, never returned from.
  - **Observability:** each lane has its own heartbeat queue, so `worker_heartbeats.lane` tells you *which* worker died and `/health/worker` 503s on either lane going stale. A single undifferentiated heartbeat would let one dead lane hide behind the survivor's ticks.
  3. **Auto-scraper loop** (`services/auto_scraper.py`) — asyncio task that periodically spawns subprocesses for the script-ats scrapers (Google, Apple, Microsoft, Amazon, TikTok).
- **Scraper subprocess**: Runs `scripts/run_scraper.py` via `asyncio.create_subprocess_exec`
- **Job lifecycle (first seen → missed → closed → reopened)**: every leaf task (`tasks/job_board.py` and `tasks/fetch_*_company.py`) writes through `scripts/shared/database.py`, so the lifecycle rules are shared with the script scrapers and documented once in **`scripts/AGENTS.md` § Job Lifecycle**. Read it before assuming anything about `first_seen_at`, `closed_on` or `consecutive_misses` — in particular, `first_seen_at` is stamped once at INSERT and is **never** updated when a closed job reopens, which is what makes it a safe keyset sort key (`api/pagination.py`). **What it now holds is the effective posted date, not "when we first saw it"** — seeded at INSERT from the board's own posting date when the board publishes a real one, from first sight otherwise; `created_at` is the true insert time and `posted_on` the raw board value. A board that publishes a bucket (`"Posted 30+ Days Ago"`) has published no date, and we never synthesise one.
- **Two liveness watchdogs, partitioning the failure space** (both daemon threads that `os._exit` so Railway `ON_FAILURE` restarts the container; `/health/worker` is Railway's `healthcheckPath`: it gates deploy cutover, and since 2026-12-17 Railway also calls it every 30 s and restarts a replica that repeatedly fails, see `railway.toml`):
  - **DB watchdog** (`services/db_watchdog.py`, exit 70): probes the DB on fresh connections with hard wall-clock deadlines; exits after ~5-6 sustained minutes of **DB unreachability** (see the 2026-08-10 incident doc).
  - **Worker watchdog** (`services/worker_watchdog.py`, exit 75): reads `MAX(worker_heartbeats.at)` and exits when the worker heartbeat is stale past ~15 min **while the DB is reachable** — i.e. the executor is **wedged** but the DB is fine (the 2026-08-29 incident: `run_worker_async` hung mid-drain after a transient DB blip and never returned; nothing restarted it for 61h). Keys on `worker_heartbeats`, NOT `procrastinate_events`, because the periodic deferrer keeps writing events even with a dead executor. An unreachable DB is inconclusive here and left to the DB watchdog. Tunable via `WORKER_WATCHDOG_*` env vars; disabled under pytest by a conftest fixture.
    ⚠️ **It reads `MAX(at)` across ALL lanes, so it restarts on BOTH lanes dying, not one.**
    A single dead lane keeps `MAX(at)` fresh from its survivor and this watchdog stays
    quiet. `/health/worker` still 503s on it (that probe is per-lane), so the restart
    for one dead lane comes from Railway's continuous healthcheck, not from here.

### Workday egress

- **Direct from Railway unless the proxy is set.** `workday_client.workday_http_client()` (shared by
  `fetch_workday_company` and the Workday branch of `fetch_custom_company`) is a plain
  httpx client with one change: its TLS context uses OpenSSL's `DEFAULT` cipher list
  (`_tls_context()`). Python's stock cipher string gives httpx a rare TLS fingerprint,
  and Workday's Cloudflare challenges it (`429` + `cf-mitigated: challenge`) from
  Railway's IP. With `DEFAULT` ciphers, all 16 tenants scraped direct until the
  2026-12-01 recurrence below
  (`docs/incidents/2026-11-16-workday-cloudflare-challenge.md`). Certificate checks are
  unchanged and the User-Agent still names us. **Do not swap it for a plain
  `httpx.AsyncClient()`.**
- **Challenge is not a rate limit.** A Cloudflare challenge is a `cf-mitigated` header
  at any non-2xx status, or a Cloudflare challenge body (`_diag_blocker`) on a 403/429.
  It never trips the per-pod cooldown. A real 429 — no challenge marker, **including
  Cloudflare's own 1015 rate limit** — keeps the retry-then-cooldown path. A 52x
  `cf-error-details` page stays a plain HTTP error.
- **A challenge gets a bounded in-place retry.** Since 2026-12-01 challenges on the
  wd1/wd5 pods are random per request (page 1 passed ~18% of the time, later pages
  ~80%), so failing on the first one meant big tenants never finished. The same page
  is retried on the same client after a 5-20s jittered sleep (proxied pods differ, below): up to 6 tries for page 1,
  3 for later pages, and at most 240s of sleep per run
  (`WORKDAY_CHALLENGE_SLEEP_BUDGET_SECONDS`, sized to keep the run inside the 600s
  timeout). Only then does it raise `WorkdayBlockedError` (a `WorkdayRateLimitedError`,
  so Procrastinate never re-runs it), and the run fails (next bullet).
  Each retry logs `workday_challenge_retry`, and each challenged run logs one
  `workday_challenge_summary` line (challenges, retries, recovered, exhausted, sleep).
  No shared cookie jar and no browser impersonation. See
  `docs/incidents/2026-12-01-workday-cloudflare-recurrence.md`.
- **A blocked run stores the pages it got.** `_store_blocked_read` upserts the jobs from
  the pages before the refused one. It closes nothing, counts no misses, skips the guard
  and sends Workday nothing more. The run always ends with the original
  `WorkdayBlockedError`, even if storing fails: Procrastinate would re-run a storing error,
  and each re-run reads the whole board again through the paid proxy. Its `scrape_runs`
  row keeps `jobs_seen = 0` and `new_jobs = 0`, which is how the guard's release count and
  the health watch know a failed fetch. The number stored is only in the log
  (`read blocked; stored N job(s)`). Only `fetch_workday_company` does this, not the
  Workday branch of `fetch_custom_company`.
- **Cadence is `*/30`**, like the other fan-outs.
- **Task timeout is 600s** (`_TASK_TIMEOUT_S`): the biggest tenants already took
  111–120s. A timeout is not re-run by Procrastinate; the next tick retries.
- **Optional residential proxy for wd1/wd5.** The retry rescued the small tenants but
  not the 7 big ones (12-12). When `WORKDAY_PROXY_URL` is set, tenants on the pods in
  `WORKDAY_PROXY_PODS` (default `wd1.myworkdayjobs.com,wd5.myworkdayjobs.com`, the
  pods Cloudflare challenges) go through it; every other pod stays direct. It is one
  client with httpx `mounts` (`all://*.<pod>`), so callers are unchanged. Unset = all
  direct, exactly as before.
  - Every transport keeps `_tls_context()`: stock ciphers were challenged through a
    proxy too (11-17).
  - A challenge retry on a proxied pod goes out on a **new client** (new CONNECT
    tunnel, so a new exit IP from a rotating proxy), and the client that passes
    carries the next pages (`_PageClient`): an exit IP that just passed was
    challenged on the next page 13% of the time, one just challenged 64%
    (12-15 logs). Direct pods retry on the shared client.
  - Proxied pages get 12 tries with 0.5-2s sleeps (`WORKDAY_CHALLENGE_PROXY_*`):
    a retry on a new IP passed only 33% of the time, so 3 tries lost the big
    boards and longer sleeps did not help. No retry starts later than 420s into
    a run (`WORKDAY_CHALLENGE_RETRY_WINDOW_SECONDS`), keeping the run inside the
    600s timeout.
  - A proxied page also retries a **bad exit** that is not a challenge: a
    transport error (`ConnectError`, the proxy's 502, "Server disconnected", a
    timeout) or a plain 403 page. Same fresh client, same 12 tries; the summary
    line counts them as `bad_exits`. Out of tries, the last one surfaces as
    before (the transport error, or an `HTTPStatusError` for the 403). Direct pods
    never retry them (12-16: ~60 transport errors in 6h of backend logs).
  - No fallback to direct: a broken proxy fails the run (an `httpx.HTTPError`).
  - The URL is a `SecretStr`. Logs and errors carry the proxy host only, and
    `egress=proxy|direct` on the retry, summary and blocked lines.
  - Cost: wd1+wd5 hold ~65% of Workday rows, so roughly 5-10 GB/month at `*/30`
    (the 11-16 plan's 7-15 GB for all tenants). Setting it is Brendan's call; it
    needs a paid plan (DataImpulse was used in November).
  - Move a pod in or out by editing `WORKDAY_PROXY_PODS` in Railway; no deploy.
- **A job in several places costs one extra read, once.** The list says only
  "3 Locations" for these, so `read_locations` gets the job's own page (~5 KB
  gzipped, through the same proxy and retries) for a new or reopened job, a changed
  count, or a read that failed before. `details.locations_text` keeps the list's text, and
  `_keep_stored_locations` uses it to tell which jobs are already read. Reads
  start after the main work has committed and get their own 60s; the rest wait for
  the next run. Unlike a list page, a read that fails does not fail the run. Each run with reads logs one
  `workday_location_reads` line (wanted, read, kb) and sets
  `scrape_runs.details_fetched`. Only `fetch_workday_company` does this, not the
  Workday branch of `fetch_custom_company`.
- If challenges come back elsewhere, test the client and the IP separately before
  changing anything (see the incident doc's follow-ups).

### Schema migrations

Schema is managed by **Alembic** (not the old `scripts/shared/migrations/` runner, which was removed in the Alembic migration PR). Source of truth is `src/backend/api/db_models.py` (SQLAlchemy declarative models). Revision files live in `src/backend/alembic/versions/`, one per schema change, anchored by the empty baseline revision `91337142414f`.

**`src/backend/taxonomy.json`** is the ONE taxonomy artifact the backend and the frontend's fallback-parity test (`enrichmentFallbackParity.test.ts`) both read. It is GENERATED from the migration seeds (categories: the base seed minus `REMOVED_CATEGORIES` plus `ADDED_CATEGORIES`; subcategories: the newest seed's `SUBCATEGORY_ROWS`, `3aefc179b7a2`) + `services/enrichment_writer.py` (`python tools/generate_taxonomy_artifact.py`), never hand-typed, and `api/tests/test_taxonomy_artifact.py` asserts four-way equality across the artifact, the code constants, the migration seeds and `get_facets`. It exists because every other taxonomy guard is intra-repo — which is exactly how `job_categories` (7 rows) and the enricher's `taxonomy.CATEGORIES` (6) drifted apart for months with both suites green.

For a human-readable overview of every table — an ER diagram plus per-column notes and conventions — see **`src/backend/docs/database-schema.md`** (point-in-time snapshot of `db_models.py`; refresh it when the schema changes).

- FastAPI's lifespan hook runs `apply_alembic_migrations(settings.database_url)` from `src/backend/api/migrations.py` on every startup. Dev and prod use the same code path. `SCRAPER_ENVIRONMENT` is not read anywhere.
- After migrations and the pool, the lifespan runs three soft-fail seeds, in order: `features_seed.seed_starter_features`, `companies_seed.seed_company_profiles` (`data/company_profiles.json`), then `company_categories.seed_company_categories` (`data/company_categories.json`, idempotent: upsert categories and members, delete what the file dropped). A failed seed is logged and boot continues on the last-good rows. After a deploy that changes the categories file, `SELECT count(*) FROM company_category_members` should equal the file's membership count (472 at launch).
- Tables are bare across all envs (`job_listings`, `scrape_runs`, `users`, `user_enabled_companies`). The Alembic tracker is the default `alembic_version`; `src/backend/alembic/env.py` does NOT pass `version_table=`.
- To add a schema change: edit `db_models.py`, then run this from the repo root:

  ```bash
  ./local up && ./local down              # your own local database at the current head, servers stopped
  eval "$(./local env)"
  PYTHONPATH=src/backend:. .venv/bin/alembic revision --autogenerate -m "add saved jobs"
  ```

  Keep the servers down until you have reviewed the file: a running backend restarts on any save under `src/backend/api` or `scripts`, and that runs every new migration. So does `./local run scraper`. The database container keeps running after `./local down`, so Alembic still works. Then `./local up` runs the migration; after that, `.venv/bin/alembic check` (same `PYTHONPATH`) says whether models and migrations agree. Autogenerate leaves out the `procrastinate_*` tables: the job queue library owns them, and dropping them in production deletes every queued job. `api/tests/test_migrations_leave_job_queue_alone.py` fails if a migration touches them.
- Review the generated file per the combined-ALTER-TABLE rule in `docs/implementations/alembicMigration/DEPLOY.md`. Never hand-write a revision file — always autogenerate. Data migrations are the exception; `docs/location-backfill.md` is an example that moves stored locations.
- Tests bootstrap the schema via `Base.metadata.create_all` + `stamp_alembic_head(db_url)` inside a throwaway Postgres schema (`PYTEST_SCHEMA=test_<hex>` + `SET search_path`): one per test module in `src/backend/api/tests/conftest.py::db_conn`, one per run in `scripts/tests/conftest.py::postgres_db`. Tables are emptied before each test that uses the database; teardown is `DROP SCHEMA … CASCADE`.

See `docs/implementations/envAgnosticTables/DEPLOY.md` for the env-suffix removal runbook (rename migration, Railway env-var cleanup, rollback with `-x env=prod`). The prior `docs/implementations/alembicMigration/DEPLOY.md` is historical — its `alembic_version_<env>` and `SCRAPER_ENVIRONMENT` references no longer match the live code. See `docs/incidents/2026-04-18-migration-filled-postgres-volume/` for why combined ALTER TABLE is load-bearing.

## Deployment

Production backend is deployed on **Railway** (auto-deploys from GitHub). Railway uses the Dockerfile at `src/backend/Dockerfile`.

Key production env vars to set in Railway:
- `DATABASE_URL` — PostgreSQL connection string (provided by Railway if using their Postgres plugin)
- `CORS_ORIGINS` — must include the production frontend domain

**Merge-train deploy-skip trap (bit us 2026-08-05):** Railway's watch paths are
configured in the dashboard (not `railway.toml`), and queued deployments are
deduped to the newest commit. Merging a backend PR followed quickly by
non-backend merges (docs/skills/frontend) can leave the backend commit's
deployment SKIPPED — superseded by a newer commit that matches no watch path, so
the *whole* queue skips and prod silently keeps running the old code (observed
with #232 stacked under #235/#238: `alembic_version` stayed at the previous
head). After any merge train, check the newest deployment's status (`railway`
MCP `list_deployments` or the dashboard) and confirm `alembic_version` moved if
migrations were involved; re-trigger with the dashboard's Deploy button or a
commit touching `src/backend/**`.

## Docker

```bash
# Build (from project root)
docker build -f src/backend/Dockerfile -t jobs-api .

# Run
docker run -p 8080:8080 -e DATABASE_URL=postgresql://... jobs-api
```

Single-stage Python 3.13-slim image with Playwright browser dependencies.
