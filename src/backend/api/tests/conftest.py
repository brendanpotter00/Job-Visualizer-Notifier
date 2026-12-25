"""Test fixtures for FastAPI backend tests.

Uses a real PostgreSQL database with test-isolated schemas (test_<hex>)
that are created before each test module and dropped after. Under pytest-xdist
each worker also gets a database of its own — see ``_use_worker_database``.
"""

import json
import logging
import os
import uuid

import psycopg2
import psycopg2.extensions
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg2 import sql
from psycopg2.extras import RealDictCursor

logger = logging.getLogger(__name__)

# Default test database URL (same as docker-compose)
_DEFAULT_TEST_DB_URL = "postgresql://postgres:postgres@localhost:5432/jobscraper"


def _use_worker_database() -> None:
    """Point this pytest-xdist worker at a database of its own.

    Per-module schemas isolate the TABLES, but some state is per DATABASE and was
    only safe while one process ran the whole suite:

    - ``CREATE EXTENSION IF NOT EXISTS pg_trgm`` (the ``before_create`` hook in
      ``db_models``) is not safe against a concurrent creator — two workers
      bootstrapping at once fail with a unique violation on ``pg_extension``.
    - Procrastinate's ``procrastinate_jobs`` / ``procrastinate_events`` live in
      ``public`` for the tests that go through the real app, so one module's jobs
      show up in another module's counts.

    A database per worker makes each worker a serial run over its share of the files
    — though not in name order, so a file must not rely on what another file left in
    the database. It runs at import, before anything imports ``api``: the Procrastinate
    app builds its connector from ``DATABASE_URL`` at import time, so that is pointed
    at the worker database too. (CI leaves ``DATABASE_URL`` unset, and the Settings
    default is the same URL as its ``TEST_DATABASE_URL``, so a serial CI run already
    had the two equal.)
    Dropped and recreated every run, so a worker always starts from an empty
    database, as CI does. A no-op without xdist, and on a second import of this
    module in the same worker.

    The drop is deliberately NOT ``WITH (FORCE)``. A session still on this database
    belongs to another live ``-n`` run against the same ``TEST_DATABASE_URL`` (a
    second worktree, say), and forcing the drop would kill that run mid-suite and
    then hand it the database this run recreates. Sessions of a run that has just
    exited are fine: ``DROP DATABASE`` waits a few seconds for them to go.
    """
    worker = os.environ.get("PYTEST_XDIST_WORKER")
    if not worker or os.environ.get("_PYTEST_WORKER_DATABASE") == worker:
        return

    from psycopg2 import errors as pg_errors
    from sqlalchemy.engine import make_url

    base = make_url(os.environ.get("TEST_DATABASE_URL", _DEFAULT_TEST_DB_URL))
    name = f"{base.database}_{worker}"
    admin = psycopg2.connect(base.render_as_string(hide_password=False))
    try:
        admin.autocommit = True
        with admin.cursor() as cur:
            try:
                cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
            except pg_errors.ObjectInUse as exc:
                raise RuntimeError(
                    f"Database {name!r} is in use, most likely by another `pytest -n` run "
                    "against the same TEST_DATABASE_URL. Let it finish, or point this run "
                    "at a different database."
                ) from exc
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    finally:
        admin.close()

    url = base.set(database=name).render_as_string(hide_password=False)
    os.environ["TEST_DATABASE_URL"] = url
    os.environ["DATABASE_URL"] = url
    os.environ["_PYTEST_WORKER_DATABASE"] = worker


_use_worker_database()

TEST_DB_URL = os.environ.get("TEST_DATABASE_URL", _DEFAULT_TEST_DB_URL)

# ``api.config.settings`` reads DATABASE_URL once, at import, and the task code
# (enrich_pending, the fan-outs) connects through it. Point it at the test
# database before anything imports ``api``, serial runs included — otherwise a
# run with only TEST_DATABASE_URL set writes to whatever DATABASE_URL (or .env)
# names, e.g. the local dev database.
os.environ["DATABASE_URL"] = TEST_DB_URL


@pytest.fixture(scope="module")
def db_conn():
    """PostgreSQL connection with per-module schema isolation.

    Creates `test_<hex>` schema, points `search_path` at it via
    `PYTEST_SCHEMA`, materializes the ORM schema with
    `Base.metadata.create_all`, stamps Alembic at head, and yields a psycopg2
    connection already pinned to the schema. Teardown drops the whole schema
    CASCADE — no per-table loop.
    """
    import secrets

    schema = "test_" + secrets.token_hex(4)

    prev_database_url = os.environ.get("DATABASE_URL")
    prev_pytest_schema = os.environ.get("PYTEST_SCHEMA")

    os.environ["DATABASE_URL"] = TEST_DB_URL
    os.environ["PYTEST_SCHEMA"] = schema

    # Create the schema on a one-off connection BEFORE Alembic runs.
    # Alembic's env.py also issues CREATE SCHEMA IF NOT EXISTS defensively,
    # but doing it here first makes the fixture self-contained and keeps
    # the Alembic hook idempotent.
    bootstrap_conn = psycopg2.connect(TEST_DB_URL)
    try:
        bootstrap_conn.autocommit = True
        with bootstrap_conn.cursor() as cur:
            cur.execute(f'CREATE SCHEMA IF NOT EXISTS "{schema}"')
    finally:
        bootstrap_conn.close()

    # create_all materializes every ORM table inside the per-worker schema;
    # search_path is pinned on each engine connection so DDL lands there, not
    # in public. Then stamp (not upgrade) — running upgrade on top of
    # create_all would re-execute each migration's create_table body and hit
    # DuplicateTable. Migrations are exercised end-to-end by
    # scripts/tests/integration/test_alembic_parity.py.
    from sqlalchemy import create_engine, event
    import api.db_models as _db_models
    from api.migrations import stamp_alembic_head

    engine = create_engine(TEST_DB_URL)

    @event.listens_for(engine, "connect")
    def _set_search_path(dbapi_conn, _conn_record):
        cur = dbapi_conn.cursor()
        try:
            cur.execute(f'SET search_path TO "{schema}", public')
        finally:
            cur.close()

    # checkfirst=False is critical: SQLAlchemy's default existence probe
    # sees `public.job_listings` in shared dev DBs and skips creation,
    # leaving the test schema empty. search_path pins where DDL LANDS, but
    # the probe query looks across all schemas. Skipping the probe forces
    # CREATE TABLE into the first schema in search_path — our test schema.
    _db_models.Base.metadata.create_all(engine, checkfirst=False)
    engine.dispose()

    stamp_alembic_head(TEST_DB_URL)

    # The connection returned here is what tests use. PYTEST_SCHEMA is
    # set, so our connection helpers pin search_path on open.
    conn = psycopg2.connect(TEST_DB_URL, cursor_factory=RealDictCursor)
    with conn.cursor() as cur:
        cur.execute(f'SET search_path TO "{schema}", public')
    conn.commit()

    try:
        yield conn
    finally:
        # Teardown: close the test connection BEFORE DROP SCHEMA — otherwise
        # the DROP blocks on the session's still-open reference to the schema.
        # Then DROP SCHEMA CASCADE takes every table, index, sequence in one
        # statement — no per-table loop, no partial-failure leaks.
        try:
            if not conn.closed:
                try:
                    conn.rollback()
                except Exception:
                    pass
                conn.close()
        finally:
            try:
                drop_conn = psycopg2.connect(TEST_DB_URL)
                drop_conn.autocommit = True
                try:
                    with drop_conn.cursor() as cur:
                        cur.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
                finally:
                    drop_conn.close()
            finally:
                # Restore env vars to pre-fixture state.
                if prev_pytest_schema is None:
                    os.environ.pop("PYTEST_SCHEMA", None)
                else:
                    os.environ["PYTEST_SCHEMA"] = prev_pytest_schema
                if prev_database_url is None:
                    os.environ.pop("DATABASE_URL", None)
                else:
                    os.environ["DATABASE_URL"] = prev_database_url


def _db_now(conn):
    """The database's clock, for rows whose age SQL measures against ``now()``.

    Docker's clock can fall behind the Mac's after sleep, and rows dated from the
    test process then look too young or in the future.
    """
    cursor = conn.cursor()
    cursor.execute("SELECT clock_timestamp() AS now")
    now = cursor.fetchone()["now"]
    conn.commit()  # so the next query's now() is not frozen at this one's
    return now


def _make_job(overrides: dict | None = None) -> dict:
    """Build a complete job row dict with sensible defaults."""
    base = {
        "id": f"test-{uuid.uuid4().hex[:8]}",
        "title": "Software Engineer",
        "company": "google",
        "location": "Mountain View, CA",
        "url": "https://careers.google.com/jobs/123",
        "source_id": "google_scraper",
        "details": json.dumps({}),
        "created_at": "2025-01-10T10:00:00Z",
        "posted_on": None,
        "closed_on": None,
        "status": "OPEN",
        "has_matched": False,
        "ai_metadata": json.dumps({}),
        "first_seen_at": "2025-01-10T10:00:00Z",
        "last_seen_at": "2025-01-15T10:00:00Z",
        "consecutive_misses": 0,
        "details_scraped": False,
    }
    if overrides:
        base.update(overrides)
    # Mirror the write path (scripts.shared.database._build_job_values): the list
    # endpoint reads these two denormalized columns, NOT details->..., to avoid
    # detoasting the wide `details` JSONB (2026-07-13 /api/jobs outage). Derive
    # them from `details` unless a test set them explicitly, so any job seeded
    # with details.experience_level/is_remote_eligible behaves like a real
    # upsert. Deriving matters more than it looks: a fixture that hand-set
    # `details` only is how a missing denormalized column can stay invisible to
    # the whole test suite while production serves nothing.
    _details = base["details"]
    if isinstance(_details, str):
        _details = json.loads(_details)
    base.setdefault("experience_level", _details.get("experience_level"))
    base.setdefault("is_remote_eligible", _details.get("is_remote_eligible", False))
    return base


def _insert_job(conn, job: dict) -> None:
    """Insert a job row into the test table.

    Freshness (``last_seen_at`` / ``consecutive_misses``) lives in the
    ``job_freshness`` sidecar — the Unit-4 contract migration (18fe9c20a8fd)
    dropped both columns from ``job_listings``, so they are stripped out of the
    parent INSERT here. The ``AFTER INSERT`` trigger on ``job_listings``
    materializes the sidecar row seeded from ``first_seen_at`` with 0 misses, so
    after the insert we mirror this job dict's requested ``last_seen_at`` /
    ``consecutive_misses`` into the sidecar — the read paths (``get_jobs``,
    problem-jobs, etc.) join it, so it must hold the values the test asked for.
    """
    cursor = conn.cursor()
    listing = {k: v for k, v in job.items()
               if k not in ("last_seen_at", "consecutive_misses")}
    table = sql.Identifier("job_listings")
    cols = sql.SQL(", ").join(sql.Identifier(k) for k in listing.keys())
    placeholders = sql.SQL(", ").join(sql.Placeholder() for _ in listing)
    query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(table, cols, placeholders)
    cursor.execute(query, list(listing.values()))
    if {"id", "source_id", "last_seen_at"} <= set(job.keys()):
        cursor.execute(
            "UPDATE job_freshness SET last_seen_at = %s, consecutive_misses = %s "
            "WHERE source_id = %s AND id = %s",
            (job["last_seen_at"], job.get("consecutive_misses", 0),
             job["source_id"], job["id"]),
        )
    conn.commit()


def _insert_scrape_run(conn, run: dict) -> None:
    """Insert a scrape run row into the test table."""
    defaults = {
        "run_id": f"run-{uuid.uuid4().hex[:8]}",
        "company": "google",
        "started_at": "2025-01-15T10:00:00Z",
        "completed_at": None,
        "mode": "incremental",
        "jobs_seen": 0,
        "new_jobs": 0,
        "closed_jobs": 0,
        "details_fetched": 0,
        "error_count": 0,
    }
    defaults.update(run)
    cursor = conn.cursor()
    table = sql.Identifier("scrape_runs")
    cols = sql.SQL(", ").join(sql.Identifier(k) for k in defaults.keys())
    placeholders = sql.SQL(", ").join(sql.Placeholder() for _ in defaults)
    query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(table, cols, placeholders)
    cursor.execute(query, list(defaults.values()))
    conn.commit()


def _make_user(overrides: dict | None = None) -> dict:
    """Build a complete user row dict with sensible defaults."""
    base = {
        "id": uuid.uuid4().hex,
        "auth0_id": f"auth0|{uuid.uuid4().hex[:12]}",
        "email": "test@example.com",
        "display_name": None,
        "given_name": "Test",
        "family_name": "User",
        "picture_url": None,
        "created_at": "2025-01-10T10:00:00Z",
        "updated_at": "2025-01-10T10:00:00Z",
    }
    if overrides:
        base.update(overrides)
    return base


def _insert_user(conn, user: dict) -> None:
    """Insert a user row into the test table."""
    cursor = conn.cursor()
    table = sql.Identifier("users")
    cols = sql.SQL(", ").join(sql.Identifier(k) for k in user.keys())
    placeholders = sql.SQL(", ").join(sql.Placeholder() for _ in user)
    query = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(table, cols, placeholders)
    cursor.execute(query, list(user.values()))
    conn.commit()


# A table up to this size that has never been analyzed is emptied with DELETE.
# The planner prices a never-analyzed table as at least 10 pages (80 kB), so
# below that limit an emptied table and a truncated one get the same plan.
_DELETE_MAX_BYTES = 8 * 8192

# The tables ``TRUNCATE <names> CASCADE`` would empty (the named ones plus every
# table that reaches them through foreign keys), less those already pristine.
_TABLES_TO_EMPTY = """
WITH RECURSIVE doomed(oid) AS (
    SELECT quote_ident(name)::regclass::oid FROM unnest(%s::text[]) AS name
    UNION
    SELECT fk.conrelid
      FROM pg_constraint fk JOIN doomed ON fk.confrelid = doomed.oid
     WHERE fk.contype = 'f'
)
SELECT c.oid::regclass::text,
       pg_relation_size(c.oid) > %s OR c.reltuples >= 0 AS needs_truncate
  FROM pg_class c
 -- An array, not a join: a join sizes every relation in the database first.
 WHERE c.oid = ANY (ARRAY(SELECT oid FROM doomed))
   AND (pg_relation_size(c.oid) > 0 OR c.reltuples >= 0)
"""


def _empty_tables(conn, *names: str) -> None:
    """Empty ``names`` and everything that references them, then commit.

    Same result as ``TRUNCATE <names> CASCADE``, but much faster on a Postgres
    with default settings. TRUNCATE gives every table, index and TOAST table in
    the set a new file, used or not, and each checkpoint then has to fsync them
    all.

    Untouched tables are skipped and small ones get a DELETE. A table that grew
    or was analyzed still gets TRUNCATE, so its size and planner statistics are
    reset and a test that asserts a query plan sees what it always did.
    """
    with conn.cursor(cursor_factory=psycopg2.extensions.cursor) as cursor:
        cursor.execute(_TABLES_TO_EMPTY, (list(names), _DELETE_MAX_BYTES))
        rows = cursor.fetchall()
        truncate = [name for name, needs_truncate in rows if needs_truncate]
        delete = [name for name, needs_truncate in rows if not needs_truncate]
        if truncate:
            cursor.execute(f"TRUNCATE {', '.join(truncate)} CASCADE")
        if delete:
            # `replica` skips the foreign-key triggers, so order does not matter.
            # The set is closed under foreign keys: nothing is left dangling.
            # LOCAL: the setting ends with this transaction.
            cursor.execute(
                "SET LOCAL session_replication_role = replica; "
                + "; ".join(f"DELETE FROM {name}" for name in delete)
            )
    conn.commit()


def _clear_tables(conn) -> None:
    """Empty the test tables between tests."""
    _empty_tables(
        conn,
        "feature_upvotes",
        "features",
        # feedback FKs users with ON DELETE SET NULL, so a users CASCADE would
        # only null user_id rather than remove the row — truncate it explicitly.
        "feedback",
        "user_enabled_companies",
        # user_visits FKs users with ON DELETE CASCADE, so a users CASCADE would
        # already clear it; list it explicitly for clarity / future-proofing.
        "user_visits",
        # Same as user_visits: CASCADE from users would clear it already.
        "job_apply_clicks",
        # E7 custom-company tables. user_companies FKs users (CASCADE), the
        # other three are soft-linked (no FK) so they need explicit truncation.
        "user_companies",
        "company_scripts",
        "company_harvests",
        "company_add_attempts",
        "job_listings",
        # job_tags and job_locations carry NO foreign key to job_listings — the
        # parent's PK is the composite (source_id, id), which a single-column FK
        # cannot reference (see JobLocation's docstring). So the job_listings
        # CASCADE above does NOT reach them, and without listing them here their
        # rows survive into the next test and silently join onto a later job that
        # happens to reuse an id. locations is truncated for the same reason
        # (job_locations FKs *it*, not the reverse).
        "job_tags",
        "job_locations",
        "locations",
        # The Tier-1 alias cache. Same reasoning as job_locations above: nothing
        # else here reaches them, so without this an alias written by one test
        # stays cached for every later test in the module's schema. That leak is
        # what forced the scan_unnormalized tests to TRUNCATE these tables
        # themselves (#283) — a test asserting "this key is COLD" silently
        # depended on no earlier test having warmed it.
        "alias_locations",
        "location_aliases",
        "scrape_runs",
        "admins",
        "user_subscriptions",
        "stripe_events",
        # Email digest. The sends (and their jobs) CASCADE from users; the run
        # log, the suppression list and the webhook dedupe log have no FK to
        # anything truncated here, so they must be listed.
        "email_digest_send_jobs",
        "email_digest_sends",
        "email_digest_runs",
        "email_suppressions",
        "resend_events",
        "users",
        "companies",
        "worker_heartbeats",
        # The facet dimensions. Not truncating them made `seed_taxonomy`
        # ORDER-LEAKY: `_seed_taxonomy` is `ON CONFLICT DO NOTHING`, so once any
        # test in the session had opted into the fixture, its rows survived every
        # later truncation and a test that never asked for them still found
        # `enrichment_category`/`enrichment_level` FKs resolvable. Such a test
        # passes in a full run and fails alone, which is the worst way to learn
        # about a missing fixture. `job_listings` is truncated above and both are
        # in this same statement, so the FK from it is not an ordering problem.
        "job_categories",
        "job_levels",
        # Seeded from data/company_categories.json by the lifespan, never by
        # create_all, so tests seed them explicitly. Truncated for the same
        # order-leak reason as the facet dimensions above.
        "company_category_members",
        "company_categories",
    )


# Mirrors the post-migration state of the seeded facet dimensions: the
# CATEGORY_SEED / LEVEL_SEED of ``0fa33aca5bda`` plus the ``intern`` level added
# by ``0b61e444ea25`` (rank 0, renumbering the rest +1) and the ``design``
# category added by ``3aefc179b7a2``.
#
# Needed because ``db_conn`` materializes the schema with ``create_all`` and then
# *stamps* Alembic — migration ``upgrade()`` bodies never run, so these rows do
# not exist in tests. ``job_listings.enrichment_category`` / ``enrichment_level``
# are real FKs to them, so any test writing a facet must seed first.
_CATEGORY_SEED = [
    ("software_engineering", "Software Engineering", 0),
    ("hardware_engineer", "Hardware Engineer", 1),
    ("product_manager", "Product Manager", 2),
    # `project_manager` (3) was retired by `retire_project_manager_category`;
    # `add_design_category` put `design` in its slot.
    ("design", "Design", 3),
    ("data_scientist", "Data Scientist", 4),
    ("growth", "Growth", 5),
    ("business_ops", "Business Ops", 6),
]
# Parents first: ``new_grad`` carries a self-FK to ``entry``.
_LEVEL_SEED = [
    ("intern", "Intern", 0, None),
    ("entry", "Entry", 2, None),
    ("mid", "Mid", 3, None),
    ("senior", "Senior", 4, None),
    ("senior_plus", "Staff / Principal", 5, None),
    ("manager", "Manager", 6, None),
    ("new_grad", "New Grad", 1, "entry"),
]


def _seed_taxonomy(conn) -> None:
    """Seed job_categories / job_levels so enrichment FKs resolve."""
    cursor = conn.cursor()
    cursor.executemany(
        "INSERT INTO job_categories (slug, label, sort_order) VALUES (%s, %s, %s)"
        " ON CONFLICT (slug) DO NOTHING",
        _CATEGORY_SEED,
    )
    cursor.executemany(
        "INSERT INTO job_levels (slug, label, rank, parent_slug) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (slug) DO NOTHING",
        _LEVEL_SEED,
    )
    conn.commit()


@pytest.fixture
def seed_taxonomy(db_conn, clean_tables):
    """Opt-in fixture seeding the facet dimensions.

    Depends on ``clean_tables`` so it runs AFTER job_listings is truncated —
    seeding a FK target before its children are gone is fine, but the ordering
    makes the dependency explicit for any future truncation of the dimensions.
    """
    _seed_taxonomy(db_conn)
    return None


def _insert_location(conn, **cols) -> int:
    """Insert one ``locations`` row from keyword columns; return its id.

    ``kind`` and ``canonical_name`` are required by the schema; ``city`` /
    ``region`` / ``country`` / ``remote_scope`` are optional and default to NULL,
    which is meaningful (a country row has no city, a remote row has no city).
    """
    keys = list(cols)
    stmt = sql.SQL("INSERT INTO {} ({}) VALUES ({}) RETURNING id").format(
        sql.Identifier("locations"),
        sql.SQL(", ").join(sql.Identifier(k) for k in keys),
        sql.SQL(", ").join(sql.Placeholder() for _ in keys),
    )
    cursor = conn.cursor()
    cursor.execute(stmt, [cols[k] for k in keys])
    location_id = cursor.fetchone()["id"]
    conn.commit()
    return int(location_id)


def _link_job_location(conn, job_id: str, location_id: int, is_primary: bool = True) -> None:
    """Attach a canonical location to a job (``job_locations`` is keyed by job id
    alone — no source_id column, see db_models.JobLocation)."""
    cursor = conn.cursor()
    cursor.execute(
        sql.SQL(
            "INSERT INTO {} (job_listing_id, normalized_location_id, is_primary)"
            " VALUES (%s, %s, %s)"
        ).format(sql.Identifier("job_locations")),
        (job_id, location_id, is_primary),
    )
    conn.commit()


def _insert_job_tag(conn, source_id: str, job_id: str, tag: str) -> None:
    """Store one retired keyword tag, to prove nothing reads it."""
    cursor = conn.cursor()
    cursor.execute(
        sql.SQL(
            "INSERT INTO {} (source_id, job_listing_id, tag) VALUES (%s, %s, %s)"
        ).format(sql.Identifier("job_tags")),
        (source_id, job_id, tag),
    )
    conn.commit()


def _insert_company(conn, company_id: str, *, enabled: bool = True) -> None:
    """Seed a ``companies`` row so the hidden-company anti-join has something to
    find. Absent a row the anti-join is a no-op and the job stays visible."""
    cursor = conn.cursor()
    cursor.execute(
        sql.SQL(
            "INSERT INTO {} (id, display_name, ats, board_token, enabled)"
            " VALUES (%s, %s, %s, %s, %s)"
        ).format(sql.Identifier("companies")),
        (company_id, company_id.title(), "greenhouse", company_id, enabled),
    )
    conn.commit()


def _insert_admin(conn, user_id: str) -> None:
    """Grant admin status to an existing user row."""
    cursor = conn.cursor()
    cursor.execute(
        sql.SQL("INSERT INTO {} (user_id) VALUES (%s)").format(sql.Identifier("admins")),
        (user_id,),
    )
    conn.commit()


def _insert_user_visit(conn, user_id: str, visited_at: str) -> None:
    """Insert one user_visits row at a specific timestamp (test seeding)."""
    cursor = conn.cursor()
    cursor.execute(
        sql.SQL("INSERT INTO {} (user_id, visited_at) VALUES (%s, %s)").format(
            sql.Identifier("user_visits")
        ),
        (user_id, visited_at),
    )
    conn.commit()


@pytest.fixture(autouse=True)
def clean_tables(request):
    """Empty the tables before each test that uses the database.

    A test uses it by asking for ``db_conn``, directly or through another fixture
    (``client``, ``seed_taxonomy``, ...). A file where no test does never builds a
    schema at all.
    """
    if "db_conn" in request.fixturenames:
        _clear_tables(request.getfixturevalue("db_conn"))


@pytest.fixture(autouse=True)
def reset_workday_rate_limit(monkeypatch):
    """Isolate the Workday client's process-wide 429 cooldown between tests,
    and drop its inter-page delay so multi-page fixtures don't sleep."""
    from api.services import workday_client

    workday_client._cooldown_until.clear()
    monkeypatch.setattr(workday_client, "WORKDAY_INTER_PAGE_DELAY_SECONDS", 0.0)
    yield
    workday_client._cooldown_until.clear()


@pytest.fixture(autouse=True)
def disable_db_watchdog():
    """Keep lifespan-driven tests from starting real watchdogs.

    Both default on_fatal hooks call os._exit against settings.database_url
    (db_watchdog: exit 70; worker_watchdog: exit 75) — with aggressive
    .env-supplied intervals either could hard-kill the pytest process.
    """
    from api.config import settings

    prev_db = settings.db_watchdog_enabled
    prev_worker = settings.worker_watchdog_enabled
    settings.db_watchdog_enabled = False
    settings.worker_watchdog_enabled = False
    yield
    settings.db_watchdog_enabled = prev_db
    settings.worker_watchdog_enabled = prev_worker


@pytest.fixture(scope="module")
def test_app(db_conn):
    """FastAPI test app with database connection wired up (no auto-scraper)."""
    from api.routers import (
        admin,
        billing,
        companies,
        email,
        features,
        feedback,
        jobs,
        jobs_qa,
        jobs_search,
        user_companies,
        users,
    )
    from api.dependencies import get_db
    from api.auth.dependencies import (
        get_current_user,
        get_optional_user,
        require_admin,
    )

    app = FastAPI()
    app.include_router(jobs.router, prefix="/api/jobs")
    # Same prefix as production (api/main.py). No conflict with the jobs router's
    # /{source_id}/{job_id}: that route needs two path segments, this one has one.
    app.include_router(jobs_search.router, prefix="/api/jobs/search")
    app.include_router(jobs_qa.router, prefix="/api/jobs-qa")
    app.include_router(users.router, prefix="/api/users")
    app.include_router(user_companies.router, prefix="/api/users/companies")
    app.include_router(features.router, prefix="/api/features")
    app.include_router(companies.router, prefix="/api/companies")
    app.include_router(feedback.router, prefix="/api/feedback")
    app.include_router(admin.router, prefix="/api/admin")
    app.include_router(billing.router, prefix="/api/billing")
    app.include_router(email.router, prefix="/api/email")

    @app.get("/health")
    def health():
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse("OK")

    # Register the worker-freshness endpoint by reusing the real one so the
    # production logic is what tests exercise. response_model=None mirrors the
    # production decorator: health_worker returns dict | JSONResponse, a union
    # FastAPI can't build a response model from.
    from api.main import health_worker as _health_worker
    app.add_api_route(
        "/health/worker", _health_worker, methods=["GET"], response_model=None
    )

    # Override the get_db dependency to use the test connection
    def override_get_db():
        yield db_conn

    app.dependency_overrides[get_db] = override_get_db
    _test_claims = {
        "sub": "auth0|test_user_123",
        "email": "test@example.com",
        "given_name": "Test",
        "family_name": "User",
        "picture": "https://example.com/photo.jpg",
    }
    app.dependency_overrides[get_current_user] = lambda: _test_claims
    # Default test user is admin so existing jobs_qa/router tests don't need
    # to set up an admin grant per test. Tests that exercise the admin gate
    # (test_admin_router) pop this override and verify 403 / 401 paths.
    app.dependency_overrides[require_admin] = lambda: _test_claims

    # Provide a minimal config for trigger-scrape
    from api.config import Settings
    app.state.config = Settings(
        database_url=TEST_DB_URL,
        scraper_scripts_path="/nonexistent/scripts",
    )

    return app


@pytest.fixture(scope="module")
def client(test_app):
    """FastAPI TestClient."""
    return TestClient(test_app)


@pytest.fixture
def procrastinate_schema(db_conn):
    """Materialize Procrastinate's own tables inside the per-module test schema.

    Applied from the installed package's ``schema.sql`` with plain psycopg2 rather
    than through ``procrastinate_app`` — DELIBERATELY. That app's connector is built
    at IMPORT time from ``settings.database_url``, so anything that touches it reads
    and writes the developer's REAL local database no matter what ``TEST_DATABASE_URL``
    says (the trap ``test_worker_lanes.py`` documents). Tests that only need the
    ``procrastinate_jobs`` / ``procrastinate_events`` TABLES — the queued-job cancel
    and the wedged-row reconciler — must never open the broker at all, so they get the
    schema this way and stay entirely inside ``db_conn``.

    THE EXISTENCE PROBE IS SCHEMA-QUALIFIED, and that is load-bearing.
    ``to_regclass('procrastinate_jobs')`` resolves through the whole search_path, and
    ``test_procrastinate_bootstrap`` leaves a copy of Procrastinate's schema in
    ``public`` (its ``PGOPTIONS`` search_path pin does not reach the connector's pool).
    An unqualified probe therefore says "already installed" and this fixture creates
    nothing — so the test then reads and WRITES the shared ``public`` tables that other
    modules depend on. Asking about ``"<schema>".procrastinate_jobs`` keeps every job
    row this fixture's tests create inside the schema that gets dropped at teardown.

    ``search_path`` is already pinned with the test schema FIRST, so every CREATE lands
    there and the fixture's teardown is the module fixture's ``DROP SCHEMA … CASCADE``.
    """
    import pathlib

    import procrastinate as _procrastinate

    schema = os.environ["PYTEST_SCHEMA"]
    cur = db_conn.cursor()
    cur.execute("SELECT to_regclass(%s) AS t", (f'"{schema}".procrastinate_jobs',))
    row = cur.fetchone()
    if (row["t"] if row else None) is None:
        sql_path = pathlib.Path(_procrastinate.__file__).parent / "sql" / "schema.sql"
        cur.execute(sql_path.read_text())
    db_conn.commit()
    return db_conn
