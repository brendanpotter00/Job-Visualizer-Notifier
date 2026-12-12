# Database Schema

This document describes the PostgreSQL schema for the Job-Visualizer-Notifier backend.

**Source of truth:** `src/backend/api/db_models.py` (SQLAlchemy declarative models). The
schema is applied/evolved exclusively through **Alembic** migrations under
`src/backend/alembic/versions/`. The ORM models here are *not* used for application
queries — the app issues raw `psycopg2` SQL via `scripts/shared/database.py`; the models
exist so Alembic autogenerate can diff model metadata against the live database. A parity
test keeps `db_models.py` and the migration chain in agreement.

Table names are **bare** (no `_{env}` suffix) across every environment. Test isolation is
done with per-worker Postgres *schemas* (`PYTEST_SCHEMA=test_<hex>` + `SET search_path`),
not table renaming.

## Entity-relationship diagram

```mermaid
erDiagram
    users ||--o{ user_enabled_companies : "enables (CASCADE)"
    users ||--o| user_saved_filters : "has saved filters (CASCADE)"
    users ||--o{ user_keyword_lists : "owns keyword lists (CASCADE)"
    users ||--o| admins : "is admin (CASCADE)"
    users ||--o{ admins : "granted_by (SET NULL)"
    users ||--o{ feature_upvotes : "casts (CASCADE)"
    features ||--o{ feature_upvotes : "receives (CASCADE)"
    companies ||..o{ user_enabled_companies : "referenced by id (soft link, no FK)"
    companies ||..o{ job_listings : "company name (soft link, no FK)"
    companies ||..o{ scrape_runs : "company name (soft link, no FK)"
    job_listings ||--|| job_freshness : "freshness sidecar (composite FK, CASCADE)"
    company_categories ||--o{ company_category_members : "has members (CASCADE)"
    companies ||..o{ company_category_members : "referenced by id (soft link, no FK)"
    users ||--o{ job_apply_clicks : "clicks (CASCADE)"
    users ||--o{ email_digest_sends : "is emailed (CASCADE)"
    email_digest_sends ||--o{ email_digest_send_jobs : "lists (CASCADE)"
    email_digest_sends ||--o{ job_apply_clicks : "email_send_id (SET NULL)"
    job_listings ||..o{ email_digest_send_jobs : "(source_id, job_id) soft link, no FK"

    users {
        text id PK
        text auth0_id UK "indexed"
        text email "UNIQUE users_email_key, indexed"
        text display_name
        text given_name
        text family_name
        text picture_url
        text created_at "legacy Text-typed"
        text updated_at "legacy Text-typed"
        timestamptz company_enroll_watermark "NOT NULL default now()"
        boolean auto_enroll_new_companies "NOT NULL default true"
        int visit_count "NOT NULL default 0"
        timestamptz last_visit_at "nullable"
        boolean is_internal "NOT NULL default false"
        timestamptz onboarding_completed_at "nullable, no default"
        boolean email_verified "nullable — NULL = not seen yet"
        boolean daily_updates_enabled "NOT NULL default true"
        timestamptz daily_updates_changed_at "nullable, no default"
    }

    user_enabled_companies {
        text user_id PK "FK -> users.id CASCADE, indexed"
        text company_id PK "soft link -> companies.id"
        timestamptz created_at "NOT NULL default now()"
    }

    user_saved_filters {
        text user_id PK "FK -> users.id CASCADE"
        text recent_time_window "NOT NULL default '3h', TimeWindow Literal"
        text trend_time_window "NOT NULL default '7d', TimeWindow Literal"
        jsonb locations "NOT NULL default [] — canonical location strings"
        jsonb company_category "NOT NULL default [] — company-category slugs (Recent only)"
        text recent_active_keyword_list_id "nullable, soft link (may be 'builtin-swe')"
        text trend_active_keyword_list_id "nullable, soft link (may be 'builtin-swe')"
        timestamptz created_at "NOT NULL default now()"
        timestamptz updated_at "NOT NULL default now()"
    }

    user_keyword_lists {
        text id PK "uuid4 hex"
        text user_id FK "-> users.id CASCADE, indexed"
        text name "unique per user, case-insensitive"
        jsonb tags "NOT NULL default [] — {text, mode} objects"
        integer position "NOT NULL default 0"
        timestamptz created_at "NOT NULL default now()"
        timestamptz updated_at "NOT NULL default now()"
    }

    companies {
        text id PK
        text display_name
        text ats
        text board_token
        boolean enabled "NOT NULL default true"
        jsonb provider_config "NOT NULL default {} — per-ATS config"
        timestamptz created_at "NOT NULL default now()"
    }

    admins {
        text user_id PK "FK -> users.id CASCADE"
        timestamptz created_at "NOT NULL default now()"
        text granted_by FK "-> users.id SET NULL, nullable"
    }

    features {
        text id PK
        text title
        text description
        timestamptz created_at "NOT NULL default now()"
        timestamptz completed_at "nullable — NULL=open candidate, non-null=shipped (ship date)"
    }

    feature_upvotes {
        text feature_id PK "FK -> features.id CASCADE, indexed"
        text user_id PK "FK -> users.id CASCADE, indexed"
        timestamptz created_at "NOT NULL default now()"
    }

    job_listings {
        text source_id PK "composite PK (source_id, id)"
        text id PK
        text title
        text company "indexed, soft link"
        text location
        text url
        jsonb details "default {}"
        timestamptz posted_on
        timestamptz created_at
        timestamptz closed_on
        text status "default 'OPEN', indexed"
        boolean has_matched "default false"
        jsonb ai_metadata "default {}"
        timestamptz first_seen_at
        boolean details_scraped "default false"
    }

    job_freshness {
        text source_id PK "composite PK + composite FK to job_listings, CASCADE"
        text id PK
        timestamptz last_seen_at "re-stamped every scrape; NOT indexed (rev a1f7c9d2e8b4)"
        integer consecutive_misses "default 0"
    }

    scrape_runs {
        text run_id PK
        text company "soft link"
        text started_at
        text completed_at
        text mode
        integer jobs_seen "default 0"
        integer new_jobs "default 0"
        integer closed_jobs "default 0"
        integer details_fetched "default 0"
        integer error_count "default 0"
        boolean skipped_update "nullable, no default (NULL = pre-column row)"
        text guard_reason "nullable: NULL | empty_scrape | partial_scrape"
    }

    job_apply_clicks {
        bigint id PK
        timestamptz clicked_at "NOT NULL default now()"
        text user_id FK "-> users.id CASCADE"
        text session_id "nullable"
        text source_id "soft link"
        text job_id "soft link"
        integer job_age_seconds "nullable"
        text surface "recent|company|company_bucket|my_company|landing|email"
        bigint email_send_id FK "-> email_digest_sends.id SET NULL, nullable"
        boolean suspected_bot "NOT NULL default false"
    }

    email_digest_runs {
        date run_date PK "America/Chicago day"
        timestamptz started_at "NOT NULL default now()"
        timestamptz finished_at "nullable"
        text status "CHECK running|done|failed, default running"
        integer eligible "NOT NULL default 0"
        integer sent "NOT NULL default 0"
        integer skipped_below_min "NOT NULL default 0"
        integer failed "NOT NULL default 0"
        integer dropped_by_confidence "NOT NULL default 0"
    }

    email_digest_sends {
        bigint id PK
        text user_id FK "-> users.id CASCADE"
        date run_date "UNIQUE (user_id, run_date) WHERE NOT test_mode"
        timestamptz sent_at "NOT NULL default now()"
        text to_email
        integer job_count
        text resend_message_id UK "nullable"
        text status "CHECK sent|failed|bounced|complained|delivered"
        text error "nullable"
        boolean test_mode "NOT NULL default false"
    }

    email_digest_send_jobs {
        bigint send_id PK "FK -> email_digest_sends.id CASCADE"
        text source_id PK "indexed with job_id"
        text job_id PK
        integer position
    }

    email_suppressions {
        text email PK "CHECK email = lower(email)"
        text reason "CHECK bounce|complaint"
        timestamptz created_at "NOT NULL default now()"
        text source_event_id "nullable"
    }

    resend_events {
        text svix_id PK
        text type
        timestamptz received_at "NOT NULL default now()"
    }

    worker_heartbeats {
        integer id PK "autoincrement"
        timestamptz at "NOT NULL default now(), indexed"
        text lane "NOT NULL default 'bulk' — 'bulk' | 'interactive'"
    }
```

> **"Soft link" (dotted lines)** means the column holds another table's key value but is
> *not* a declared foreign key — there is no referential-integrity constraint or cascade.
> `user_enabled_companies.company_id`, `job_listings.company`, and `scrape_runs.company`
> are all plain `Text` matched by convention, so a company id can appear in these tables
> without (or after) a corresponding `companies` row. The
> `user_saved_filters.recent_active_keyword_list_id` / `trend_active_keyword_list_id`
> pointers are likewise plain `Text` (not FKs) because they may hold the synthetic
> built-in id `'builtin-swe'`, which has no `user_keyword_lists` row; the service layer
> enforces ownership and NULLs a pointer when its list is deleted.

## Tables

### `users`
Authenticated accounts (Auth0 / Google One Tap). One row per person.

| Column | Type | Notes |
| --- | --- | --- |
| `id` | text PK | Internal user id. |
| `auth0_id` | text | `UNIQUE` (`users_auth0_id_key`, from column-level `unique=True`) — its backing index serves equality lookups. Issuer subject. (The standalone `idx_users_auth0_id` was a duplicate, dropped in rev `a1f7c9d2e8b4`.) |
| `email` | text | `UNIQUE users_email_key` — its backing index serves equality lookups. (The standalone `idx_users_email` was a duplicate, dropped in rev `a1f7c9d2e8b4`.) |
| `display_name`, `given_name`, `family_name`, `picture_url` | text | Profile fields, nullable. |
| `created_at`, `updated_at` | **text** | Legacy string timestamps. Intentionally *not* `timestamptz`. |
| `company_enroll_watermark` | timestamptz | "I've decided about every company that existed as of this time." Companies created after it auto-enroll on read; bumped to `now()` on every save. `NOT NULL DEFAULT now()`. |
| `auto_enroll_new_companies` | boolean | Global per-user opt-out for auto-enroll. `NOT NULL DEFAULT true`. |
| `visit_count` | integer | Page-load count for the admin roster's "most frequent users" view; incremented once per full load via `POST /api/users/visit`. `NOT NULL DEFAULT 0`. |
| `last_visit_at` | timestamptz | Most recent page-load time; `NULL` until the user's first visit after this feature shipped. |
| `is_internal` | boolean | Accounts the `metrics` views skip. Only the owner's account is flagged (rev `bcbc67dbd87e`); the `nonadmin@nonadmin.com` prod test account is deliberately counted. `NOT NULL DEFAULT false`. |
| `onboarding_completed_at` | timestamptz | When the account answered or skipped the first-sign-in questions. `NULL` = not yet, and the SPA's `OnboardingGate` opens the questions only then. Nullable with **no default** (a `now()` default would stamp every new account at insert). Rev `ef0f7d8c8e11` backfilled every row that existed then; stamped once by `POST /api/users/onboarding` (`WHERE onboarding_completed_at IS NULL`), never cleared. |
| `email_verified` | boolean | The token's `email_verified` claim, stored by `get_or_create_user` on every sign-in (rev `8ff1b6f1018e`). `NULL` = not seen yet. A token **without** the claim leaves the stored value alone, so a known value is never overwritten with `NULL`. The email digest also counts `google|` / `google-oauth2|` subjects as verified. Nullable, no default. |
| `daily_updates_enabled` | boolean | The "Daily job updates" setting (email digest). On by default, including for every account that existed when it shipped (D5). The email's unsubscribe link and the Recent Jobs toggle turn it off; the toggle turns it back on. `NOT NULL DEFAULT true`. |
| `daily_updates_changed_at` | timestamptz | When `daily_updates_enabled` last actually changed, written in the same `UPDATE` by its only two writers (`user_service.set_daily_updates_enabled`, the toggle, and `email_links.unsubscribe_user`, the unsubscribe link), both of which skip a write of the same value. `NULL` = never changed since rev `8ac3f8bf0a74` added it. Nullable with **no default** (a default would stamp every new account as changed). |

### `user_visits`
Append-only log, one row per `POST /api/users/visit` (one full page load). `visited_at`
timestamptz `DEFAULT now()`; `session_id` text, nullable — the page load's PostHog
`$session_id` (NULL before rev `bcbc67dbd87e` and when the SPA has no PostHog). Indexed on
`(user_id, visited_at)`.

### `job_apply_clicks`
Append-only log, one row per Apply press by a **signed-in** user
(`POST /api/users/apply-click`; anonymous clicks are not logged). `user_id` FK -> `users.id`
`ON DELETE CASCADE`; `(source_id, job_id)` is the job key with deliberately NO FK (a click
outlives its listing); `job_age_seconds` is `now() - job_listings.first_seen_at`, computed
server-side at insert (NULL when the job is not found); `surface` is where the card was
(`recent | company | company_bucket | my_company | landing`), or `email` for a click on a
job link in the email digest — written only by the server's click redirect, never by the
SPA (`POST /api/users/apply-click` rejects it); `session_id` is the PostHog
`$session_id`. Indexed on `clicked_at` and `(user_id, clicked_at)`.
Rev `8ff1b6f1018e` added `email_send_id` (the digest an `email` click came from; FK ->
`email_digest_sends.id` `ON DELETE SET NULL`, NULL for on-site clicks) and
`suspected_bot` (`NOT NULL DEFAULT false`; a link scanner rather than a person, kept so the
metrics can count clicks with and without them).

### Email digest tables
A daily email of new jobs matching a user's saved filters, at most once a day at 5pm
America/Chicago (rev `8ff1b6f1018e`; plan `docs/implementations/emailDigest/PLAN.md`).
Status and reason enums are CHECK constraints.
- `email_digest_runs` — one row per Chicago day (`run_date` PK). The run inserts today's
  row first, so a second trigger the same day is a no-op. `status` `running | done |
  failed`; counters `eligible`, `sent`, `skipped_below_min`, `failed`,
  `dropped_by_confidence` (jobs the confidence bar removed, for tuning it).
- `email_digest_sends` — one email to one user (or one failed attempt). `user_id` FK ->
  `users.id` `ON DELETE CASCADE`; `run_date`, `sent_at`, `to_email` (as sent), `job_count`,
  `resend_message_id` (UNIQUE, the webhook's lookup key; NULL if Resend never answered),
  `status` `sent | failed | bounced | complained | delivered` (the webhook moves `sent`
  on), `error`, `test_mode` (an admin send-test). **One real digest per user per day**: the
  partial unique index `uq_email_digest_sends_user_run_date` on `(user_id, run_date)
  WHERE NOT test_mode`, so test sends are exempt. An upsert against it must repeat the
  predicate: `ON CONFLICT (user_id, run_date) WHERE NOT test_mode`.
- `email_digest_send_jobs` — the jobs in a send, PK `(send_id, source_id, job_id)`,
  `position` (0-based order in the email). FK -> `email_digest_sends.id` `ON DELETE
  CASCADE`; `(source_id, job_id)` is a soft link to `job_listings` and is indexed
  (`idx_email_digest_send_jobs_job`) for "never send this user the same job twice".
- `email_suppressions` — addresses that bounced or complained, never emailed again. `email`
  PK, held lower-cased by a CHECK; `reason` `bounce | complaint`; `source_event_id` (the
  webhook event). Keyed by address, not user, so it outlives the account.
- `resend_events` — dedupe log for the Resend (Svix) webhook, `svix_id` PK; insert with
  `ON CONFLICT DO NOTHING`, like `stripe_events`.

### `metrics` schema (views)
Read-only views holding the USER-METRICS.md definitions, so a read-only SQL client gets each
North Star number with one `SELECT` (rev `bcbc67dbd87e`; views store no data). All skip
`users.is_internal`; cohorts are signups from 2026-06-25 (`created_at::timestamptz`); weeks
are Monday-start UTC.
- `metrics.signup_retention` — one row per cohort user: `back_day3plus` / `back_day7plus`
  (a visit on day 3-30 / 7-30), `weeks_returned` (weeks 1-8 with a visit), `came_back_after_14d`,
  and `had_14d_gap` (its denominator).
- `metrics.north_star_weekly` — one row per `cohort_week`: `signups`, `mature` (whole week is
  31+ days old), `weeks_returned_mature` (week 8 has ended), the fractions, `avg_weeks_returned`.
- `metrics.apply_clicks_weekly` — one row per week: `clicks`, `sessions` (distinct non-null
  session ids across `user_visits` and `job_apply_clicks`), `clicks_per_session`. Email
  digest clicks count; since rev `8ac3f8bf0a74`, `suspected_bot` clicks add neither a click
  nor a session.
- `metrics.email_clicks_daily` (rev `8ff1b6f1018e`) — one row per **America/Chicago** `day`
  with an email send or an email click (a day with only one of the two still appears):
  `sends` (digests that went out, i.e. not `failed`), `clicks` and `unique_clickers`
  (`surface = 'email'`, suspected bots left out), `clicks_all` (bots kept). Skips internal
  accounts like the others, and also admin test sends and the clicks on them. Mirrored in
  `db_models.py` (a DDL hook on `job_apply_clicks`) so create_all-built test schemas have it.

### `user_enabled_companies`
Join table — which companies a user has explicitly enabled in their feed. Composite PK
`(user_id, company_id)`. **Semantics:** *zero rows = "see all companies"* (implicit); ≥1 row
= explicit allow-list. `company_id` is a soft link to `companies.id`.

### `user_saved_filters`
Scalar per-user saved filters — one row per user, PK `user_id` → `users.id` (CASCADE).
`recent_time_window` / `trend_time_window` are plain `Text` validated to the `TimeWindow`
Literal at the Pydantic boundary (same pattern as `job_listings.status`), defaulting to
`'3h'` / `'7d'`. `locations` is a JSONB array of canonical location strings shared by the
Recent and Trend pages. `recent_active_keyword_list_id` / `trend_active_keyword_list_id`
are nullable `Text` soft links to `user_keyword_lists.id` (or the synthetic `'builtin-swe'`).
`company_category` is a JSONB array of `company_categories.slug` values for the Recent page
only (`[]` = no filter). Unlike every other column here, the PUT and the onboarding POST
**keep** it when the key is absent; `[]` clears it.

### `user_keyword_lists`
Reusable named keyword lists — many per user. `id` is an app-generated uuid4 hex; `user_id`
→ `users.id` (CASCADE), indexed (`idx_user_keyword_lists_user_id`). `tags` is a JSONB array
of `{text, mode}` objects (`mode` ∈ `include`/`exclude`), shape/caps validated by Pydantic on
write. `name` is unique per user **case-insensitively** via the functional unique index
`uq_user_keyword_lists_user_name` on `(user_id, lower(name))`. The built-in "Software
Engineering" list (`builtin-swe`) is synthesized server-side and is NOT stored here, but its
name is reserved against this index.

### `companies`
The tracked-company catalogue. `ats` names the provider (greenhouse, ashby, lever, gem,
eightfold, workday, script — `script` covers the five Python-scraped boards: Amazon, Apple,
Google, Microsoft, TikTok). `provider_config` JSONB carries per-ATS settings (Eightfold:
`{tenant_host, domain}`; Workday: `{base_url, tenant_slug, career_site_slug, default_facets?}`).
`created_at` is what the auto-enroll watermark compares against.
`enabled = FALSE` is the soft-deactivation switch: the row and all of its historical
`job_listings` / `scrape_runs` are preserved, but the company is skipped by the worker
fan-out, omitted from `GET /api/companies`, excluded from auto-enroll, and — since the
2026-07-30 Unity retirement — its jobs are filtered out of the public `GET /api/jobs`
read paths (`services/database.py::_HIDDEN_COMPANY_PREDICATE`). The `/api/jobs-qa/stats`
and `/api/jobs-qa/scrape-runs` diagnostics deliberately still see it. Note the QA page's
Jobs table reads the public `/api/jobs`, so it does **not** — an operator sees a
deactivated company counted in the stats card but absent from the table below it.
`enabled = FALSE` is now a temporary switch only. **Retiring** a company (dead board)
deletes the row and everything keyed on it instead — nothing has a foreign key onto
`companies.id`, so the retire migration deletes each dependent table by hand. See
`purge_company()` in migration `87e18dac1a0d` and the scraper-health-watch skill §7.3a.

### `admins`
Admin grants. PK `user_id` → `users.id` (CASCADE). `granted_by` → `users.id` (SET NULL) so
deleting the granter keeps the grant.

### `features` / `feature_upvotes`
Feature-request voting. `features.completed_at` is nullable: `NULL` marks an open
candidate users can still vote on; a non-null timestamp marks a shipped feature and
doubles as the ship date the frontend's "Shipped" section sorts by (most-recent first).
The startup seed reconcile (`features_seed.py`) stamps it idempotently for already-shipped
features. `feature_upvotes` is a join table with composite PK `(feature_id, user_id)`,
both FKs CASCADE.

### `job_listings`
Scraped postings. Composite PK `(source_id, id)` — `source_id` namespaces ids per scraper.
`status` (`OPEN`/`CLOSED`) plus `first_seen_at` here and `last_seen_at`/`consecutive_misses`
on the `job_freshness` sidecar drive the open→closed lifecycle. Indexed on `status`,
`company`, a partial `(first_seen_at)` for the enrichment claim, a partial `(id)` for the
open-only location search, and `idx_job_listings_problem_jobs` — a partial on
`(normalization_status)` whose predicate mirrors the admin problem-jobs filter exactly
(`normalization_status = 'failed' AND location IS NOT NULL AND btrim(location) <> ''`),
which is what makes the planner willing to use it. Of the 6,709 `failed` rows in prod only
182 have a non-blank location, so the full predicate indexes 37x fewer entries than the
equality alone. Finally `idx_job_listings_open_first_seen_keyset` — a partial on
`(first_seen_at, source_id, id)` `WHERE status = 'OPEN'` — backs keyset pagination on
`/api/jobs`: its column order is exactly the paged ORDER BY tuple, so Postgres serves the
all-DESC ordering with a **backward** index scan (no Sort node) and takes the
`(first_seen_at, source_id, id) < (…)` row-value cursor as an `Index Cond` rather than a
filter. Any request not filtering to `OPEN` (including one that omits `status`) falls off
it and sorts instead.

**Subcategory columns (`enrichment_subcategories`, `enrichment_subcategory_source`):**
`enrichment_subcategories` is an ORDERED `TEXT[]` (index 0 = primary), max 2 entries, and
it is **TRI-STATE** — all three states are load-bearing and none may be collapsed:
`NULL` = never evaluated (this is what the backfill queue selects on), `'{}'` = evaluated
and no specialty applies (TERMINAL, never re-queued), a non-empty array = labelled.
Indexed by `idx_job_listings_open_subcategories_gin`, a PARTIAL GIN `WHERE status = 'OPEN'`
— every subcategory read is scoped to OPEN, and the CLOSED rows are most of the table.
⚠ **The array has NO FOREIGN KEY** — Postgres cannot FK-check array elements. The
compensating controls are `TestTaxonomyParity` / `test_taxonomy_artifact.py` and the admin
health snapshot's `subcategory_unknown_slugs` counter, **which must be permanently 0** —
including during the Phase-1 window, when `job_subcategories` is still empty and the counter
reads against `enrichment_writer.SUBCATEGORY_SLUGS` instead (`enrichment_monitor.py`).
`enrichment_subcategory_source` (`rule | classify | backfill | judge | human`, see
`enrichment_writer.SUBCATEGORY_SOURCES`) exists so a bad automated run can be reversed in a
SCOPED way — NULLing every row whose source is `'backfill'` — without destroying the human
labels the eval gate is built on.

**Recency fields — which to trust (READ THIS before sorting/filtering by "recency"):**
- **`first_seen_at`** — **the effective posted date**, not literally "when we first saw it":
  seeded at INSERT from the board's own posting date when the board publishes a real one,
  and from first sight when it does not. Set once and **preserved across close→reopen**
  (`upsert_job` ON CONFLICT keeps it; `database.py`). This is **the** recency field — order by
  it for "freshest first" (the keyset ordering below; the enrichment claim,
  `services/enrichment_claim.py`, orders `first_seen_at DESC`). The full rule — including why a relative bucket like
  Workday's `"Posted 30+ Days Ago"` counts as no date at all — is in
  **`scripts/AGENTS.md` § Job Lifecycle**.
- **`last_seen_at`** (on **`job_freshness`**, NOT `job_listings` — see below) — last scrape
  that still saw the job; **bumped to now() on every pass a job is still OPEN**, and drives
  close-detection (`consecutive_misses`). It signals "still actively listed," NOT freshness:
  it clusters at ~now across the whole open backlog, so it **cannot rank a job posted today
  above one open for months**. Good for "is it live," bad for prioritizing new work.
- **`posted_on`** — the **raw** ATS-supplied value, kept for diagnostics: it is the only place
  the board's own claim survives verbatim. **Still do not sort, filter or paginate on it.** It
  is mutable — it IS in `_UPSERT_ON_CONFLICT`, so every scrape re-stamps it and any cursor into
  an ordering keyed on it is invalidated by the next cycle. It is NULL wherever the board
  publishes nothing or only a bucket. And boards reuse/repost listings, so ~8.6% of OPEN rows
  carry a `posted_on` >180 days (some >16 years) before we first saw them. Its **credible**
  values already reach the product through `first_seen_at` — read that instead.
- **`created_at`** — DB row-insert time (`server_default now()`), and **the only column that
  still means that**: because `first_seen_at` now carries the board's date, a row inserted today
  can have a `first_seen_at` months old. Use `created_at`, never `first_seen_at`, for
  insert-time forensics — deploy correlation, spotting an onboarding batch. Not a user-facing
  recency signal. The frontend does not surface this column directly: the normalized
  `Job.createdAt` is built as `posted_on || first_seen_at` and used ONLY for the "Posted X ago"
  display label. Every frontend recency operation — the time-window filter, the "most recent"
  sort, the activity-over-time graph buckets, and the last-24h/3h counts — keys off `first_seen_at`
  (see `src/frontend/src/features/filters/utils/jobFilteringUtils.ts`, `lib/timeBucketing.ts`,
  `lib/date.ts`, and `Job.firstSeenAt` in `src/frontend/src/types/index.ts`). The backend
  `/api/jobs` list has **two orderings, and which one you get depends on the request**:
  the legacy shape (neither `?since=` nor `?cursor=`) is ordered by `last_seen_at DESC`
  ("still live"), while any keyset-paged request is ordered by the
  `(first_seen_at DESC, source_id DESC, id DESC)` tuple ("new to us", plus a unique
  tiebreak). The keyset path deliberately does NOT key off `last_seen_at`: it is re-stamped
  on every OPEN row every cycle, so a cursor into that ordering would be invalidated by the
  next scrape mid-walk. Cursors are only valid against the `first_seen_at` ordering.

### `job_freshness`
High-churn freshness sidecar for `job_listings`, keyed on the same composite
`(source_id, id)` and carrying a real composite FK `ON DELETE CASCADE`. Holds
`last_seen_at` + `consecutive_misses`, which the scraper re-stamps on every OPEN row every
hourly cycle. They used to live on `job_listings` itself; because `last_seen_at` is indexed,
each of those ~182 M updates was a non-HOT update that bloated both the wide 600 MB parent
and its index (46.8 MB / 691.8 B-per-row for 67.6k rows) until `/api/jobs` blew past the
30 s statement timeout. Moving them onto this ~50 B/row table keeps the churn off the
parent; the Unit 4 contract migration (`18fe9c20a8fd`) then dropped the parent copies and
`idx_job_listings_last_seen` entirely. An `AFTER INSERT` trigger on `job_listings` seeds a
freshness row (from `first_seen_at` + `0`) for every new listing regardless of insert path,
so the read-side INNER JOIN in `/api/jobs` is lossless and the two tables cannot drift.
The sidecar's own `idx_job_freshness_last_seen` was later dropped too (rev `a1f7c9d2e8b4`,
Wave-1 perf): the re-stamp was still non-HOT here for the same reason, an ~8 MB heap carried
a ~62 MB / ~30x bloated index on no hot read path, and dropping it makes the re-stamp HOT.
Full story: `docs/incidents/2026-07-13-api-jobs-outage.md`,
`src/backend/docs/job-listings-bloat.md`.

### `job_categories` / `job_levels` / `job_subcategories`
The three seeded facet dimensions behind `GET /api/jobs/facets`. Tiny, and they exist so
labels, ordering and hierarchy stay DATA-driven — a taxonomy change ships as a migration,
not a frontend redeploy.

- **`job_categories`** — `slug` PK, `label`, `sort_order`. Seven rows (`design` added by `3aefc179b7a2`).
  `job_listings.enrichment_category` is a real FK onto it. `project_manager` was retired by
  `retire_project_manager_category`: it had been seeded here and listed in
  `enrichment_writer.CATEGORY_SLUGS` while being ABSENT from the enricher's own
  `taxonomy.CATEGORIES` for months — an orphan nothing caught, because every guard was
  intra-repo.
- **`job_levels`** — `slug` PK, `label`, `rank`, `parent_slug` (self-FK). `parent_slug`
  here is a **FILTER-EXPANSION** edge: `new_grad -> entry`, which is what makes
  "entry ⊇ new_grad" derivable from data on both sides.
- **`job_subcategories`** — `slug` PK, `label`, `parent_slug` (FK → `job_categories.slug`,
  NOT NULL: the category the row belongs to), `sort_order` (one dense order, grouped by
  category). 42 rows: Software Engineering 19, Hardware 8, Design 2, Growth 4, Business
  Ops 9 (`3aefc179b7a2`, which added `design` with `product_design` and `ux_research`;
  must equal `enrichment_writer.SUBCATEGORIES_BY_CATEGORY`).
  ⚠ **`parent_slug` here is a GROUPING edge, not an expansion edge**, and must never be fed
  into the level-expansion builder — doing so would turn one category selection into all
  of its subcategories. Deliberately unindexed (42 rows). Seeding it is what makes the
  public dropdown options appear, so a seed is a user-visible publish.

### `company_categories` / `company_category_members`
The company types behind the Recent page's "Company type" filter (Big Tech, YC Alumni, ...).
**Seeded on every boot** from `api/data/company_categories.json` by
`services/company_categories.py` (the migration ships them empty). The frontend imports the
same file, so it is the one source of truth.

- **`company_categories`** — `slug` PK, `label`, `definition` (the membership rule),
  `sort_order` (the category's index in the file = display order). Ten rows.
- **`company_category_members`** — PK `(category_slug, company_id)`. `category_slug` →
  `company_categories.slug` (CASCADE). `company_id` is a soft link to `companies.id` (no FK).
  `position` is the company's index in that category's `companyIds` (0 = most recognizable,
  the landing logo order). A company can be in several categories. About 470 rows, no extra
  index. `/api/jobs/search?company_category=` resolves slugs to these ids, then filters
  `job_listings.company = ANY(...)`.

### `app_settings`
Key/value runtime settings. `key` TEXT PK, `value` JSONB NOT NULL, `updated_at` TIMESTAMPTZ
NOT NULL DEFAULT now(), `updated_by` TEXT NULL (admin email from the JWT claim). No indexes.

**NO SEED ROW — absent means the code default.** That is the design, not an omission: a
fresh database, a flag an admin deleted and a rolled-back migration then behave
IDENTICALLY, and no reader has to treat "missing row" as an anomaly. The legal keys are an
allowlist in `services/app_settings.py`, never in the DDL, so adding a setting is not a
migration.

### `scrape_runs`
One row per scrape execution — bookkeeping/metrics (`jobs_seen`, `new_jobs`, `closed_jobs`,
`details_fetched`, `error_count`). `started_at`/`completed_at` are legacy `Text`.

### `worker_heartbeats`
Liveness ticks written every 5 min; `MAX(at)` backs `/health/worker`. A cleanup task
prunes rows older than 24h. Indexed on `at`, and on `(lane, at)` for the per-lane probe.

`lane` names which Procrastinate worker wrote the tick — `bulk` or `interactive` (see
`_BULK_QUEUES` / `_INTERACTIVE_QUEUES` in `api/main.py`). Each lane's heartbeat task rides
a queue only that lane drains, so a fresh row proves *that* worker is dequeuing.
`/health/worker` 503s if either lane goes stale; without the tag, one dead worker would
hide behind the other's ticks.

## Notes on conventions

- **Timestamp split:** newer tables use `timestamptz` (`TIMESTAMP(timezone=True)`); the
  oldest columns (`users.created_at/updated_at`, `scrape_runs.started_at/completed_at`) are
  `Text`. Don't copy the legacy `Text` pattern for new columns.
- **Migrations:** edit `db_models.py`, then `alembic revision --autogenerate`, then review.
  Collapse multiple `op.add_column` calls into a single `ALTER TABLE` (combined-ALTER rule —
  see `docs/incidents/2026-04-18-migration-filled-postgres-volume/`). Never hand-edit a
  frozen revision; data migrations are the one documented exception to autogenerate-only.
