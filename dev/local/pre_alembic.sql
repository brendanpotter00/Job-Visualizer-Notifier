-- The tables production already had when Alembic took over (April 2026).
--
-- The first Alembic revision is an empty "baseline": it assumes these four
-- tables exist, so `alembic upgrade head` cannot start from an empty database.
-- This is the state the five hand-written migrations before it ended in
-- (`git show 5feeb12f^:scripts/shared/migrations/`), under the names the tables
-- have today: they carried an environment suffix then, but the second revision
-- was later edited to expect the bare names, and the revision that drops the
-- suffix skips tables that do not have one.
--
-- It is history: a schema change goes into a migration, never in here. It is
-- also not part of the migrations on purpose. Production must keep refusing to
-- start on an empty database, because that means a wrong DATABASE_URL.

CREATE TABLE job_listings (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    company TEXT NOT NULL,
    location TEXT,
    url TEXT NOT NULL,
    source_id TEXT NOT NULL,
    details JSONB DEFAULT '{}'::jsonb,
    posted_on TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL,
    closed_on TIMESTAMPTZ,
    status TEXT NOT NULL DEFAULT 'OPEN',
    has_matched BOOLEAN DEFAULT FALSE,
    ai_metadata JSONB DEFAULT '{}'::jsonb,
    first_seen_at TIMESTAMPTZ NOT NULL,
    last_seen_at TIMESTAMPTZ NOT NULL,
    consecutive_misses INTEGER DEFAULT 0,
    details_scraped BOOLEAN DEFAULT FALSE
);
CREATE INDEX idx_job_listings_status ON job_listings (status);
CREATE INDEX idx_job_listings_company ON job_listings (company);
CREATE INDEX idx_job_listings_last_seen ON job_listings (last_seen_at);

CREATE TABLE scrape_runs (
    run_id TEXT PRIMARY KEY,
    company TEXT NOT NULL,
    started_at TEXT NOT NULL,
    completed_at TEXT,
    mode TEXT NOT NULL,
    jobs_seen INTEGER DEFAULT 0,
    new_jobs INTEGER DEFAULT 0,
    closed_jobs INTEGER DEFAULT 0,
    details_fetched INTEGER DEFAULT 0,
    error_count INTEGER DEFAULT 0
);

CREATE TABLE users (
    id TEXT PRIMARY KEY,
    auth0_id TEXT NOT NULL UNIQUE,
    email TEXT NOT NULL,
    display_name TEXT,
    given_name TEXT,
    family_name TEXT,
    picture_url TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    CONSTRAINT users_email_key UNIQUE (email)
);
CREATE INDEX idx_users_auth0_id ON users (auth0_id);
CREATE INDEX idx_users_email ON users (email);

CREATE TABLE user_enabled_companies (
    user_id TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    company_id TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (user_id, company_id)
);
CREATE INDEX idx_user_enabled_companies_user_id ON user_enabled_companies (user_id);
