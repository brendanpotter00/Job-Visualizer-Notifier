"""
Database abstraction layer for job scrapers

PostgreSQL only. Uses bare table names (job_listings, scrape_runs, users)
across all environments after envAgnosticTables.
"""

import json
import logging
import os
import re
from datetime import datetime
from typing import Set, List, Optional, Dict, Any, Tuple
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode, quote

import psycopg2
from psycopg2.extras import RealDictCursor, execute_values

from .models import JobListing, ScrapeRun

logger = logging.getLogger(__name__)

# Type alias for database connections
Connection = psycopg2.extensions.connection

# Pattern matching Shared Contracts §Test schema isolation.
# Tight regex: prevents SQL injection via a crafted PYTEST_SCHEMA env var
# since the name is interpolated into a quoted identifier below.
_PYTEST_SCHEMA_RE = re.compile(r"^(?:public|test_[a-f0-9]{8,})$")

# libpq keepalive defaults. Without these, a half-open TCP (one side died
# without an RST — common with NAT/proxy timeouts on Railway internal
# network) blocks recv() forever. ~60s detection: idle 30s + 10s * 3 probes.
_LIBPQ_KEEPALIVE_PARAMS: Dict[str, str] = {
    "connect_timeout": "10",
    "keepalives": "1",
    "keepalives_idle": "30",
    "keepalives_interval": "10",
    "keepalives_count": "3",
}


def augment_db_url(
    db_url: str,
    application_name: str,
    statement_timeout_ms: Optional[int] = None,
) -> str:
    """Augment a Postgres URL with libpq keepalives, application_name, and
    optionally a session ``statement_timeout``.

    Returns a new URL with query-string params appended. Caller-supplied
    values in the input URL win — we only ``setdefault``.

    ``statement_timeout_ms`` is applied via libpq's ``options`` startup
    parameter (``-c statement_timeout=...``), which the server applies
    once per new connection. Use this on worker / per-request paths where
    a >N-second query is definitionally broken; leave it ``None`` on
    long-running scraper subprocess code paths.
    """
    parsed = urlparse(db_url)
    if parsed.scheme != "postgresql":
        raise ValueError(
            f"Unsupported database scheme: {parsed.scheme}. "
            "Only 'postgresql' is supported."
        )
    params = dict(parse_qsl(parsed.query, keep_blank_values=True))
    for k, v in _LIBPQ_KEEPALIVE_PARAMS.items():
        params.setdefault(k, v)
    params.setdefault("application_name", application_name)
    if statement_timeout_ms is not None:
        params.setdefault("options", f"-c statement_timeout={int(statement_timeout_ms)}")
    new_query = urlencode(params, quote_via=quote)
    return urlunparse(parsed._replace(query=new_query))

# Bare table names (post envAgnosticTables).
_JOBS_TABLE = "job_listings"
_RUNS_TABLE = "scrape_runs"

# Column list for job_listings table (used in INSERT statements)
# NOTE: experience_level / is_remote_eligible are denormalized
# copies of the two details JSONB sub-fields the API list path serves — written
# here so that path never has to detoast `details` (see the 2026-07-13
# /api/jobs outage and db_models.JobListing). This is the ONE write path for
# job_listings: every scraper and every backend fetch task funnels through
# insert_job / upsert_job / *_batch below, so a sub-field added here reaches all
# of them. Keep this list and the _build_job_values tuple in lockstep — the
# VALUES (%s, …) placeholders are derived from this list by _JOB_PLACEHOLDERS,
# so they cannot drift.
# There is deliberately no last_seen_at / consecutive_misses here: the Unit 4
# contract migration (18fe9c20a8fd) dropped both from job_listings. Freshness is
# written to the job_freshness sidecar — by the AFTER INSERT trigger for plain
# inserts, and by _upsert_freshness for the upsert paths.
_JOB_COLUMNS = """
    id, title, company, location, url, source_id,
    details, posted_on, created_at, closed_on, status,
    has_matched, ai_metadata,
    first_seen_at, details_scraped,
    experience_level, is_remote_eligible
""".strip()

# "%s, %s, …" with exactly one placeholder per column in _JOB_COLUMNS. Derived
# rather than written out: the two single-row INSERTs below used a hand-counted
# literal, which silently becomes a runtime "INSERT has more target columns than
# expressions" the moment a column is added and one of them is missed.
_JOB_PLACEHOLDERS = ", ".join(["%s"] * len(_JOB_COLUMNS.split(",")))

# The same placeholders with a type on every non-text column, for _UPSERT_CHANGED:
# there the rows are joined before they reach the INSERT, so Postgres cannot take
# the types from the target columns. A missing cast fails the statement.
_JOB_COLUMN_CASTS = {
    "details": "jsonb",
    "ai_metadata": "jsonb",
    "posted_on": "timestamptz",
    "created_at": "timestamptz",
    "closed_on": "timestamptz",
    "first_seen_at": "timestamptz",
    "has_matched": "boolean",
    "details_scraped": "boolean",
    "is_remote_eligible": "boolean",
}
_JOB_TYPED_ROW = "(" + ", ".join(
    f"%s::{_JOB_COLUMN_CASTS.get(name.strip(), 'text')}"
    for name in _JOB_COLUMNS.split(",")
) + ")"

# The columns a re-seen job takes from the board. One list feeds both the upsert's
# SET and the "did anything change" test in _UPSERT_CHANGED, so a column cannot be
# in one and missing from the other. ``details`` is last because comparing it reads
# the stored description out of TOAST.
_REFRESHED_COLUMNS = (
    "title", "location", "url", "posted_on", "details_scraped",
    "experience_level", "is_remote_eligible", "details",
)
_REFRESHED_SET = ",\n        ".join(
    f"{name} = EXCLUDED.{name}" for name in _REFRESHED_COLUMNS
)

# ON CONFLICT clause for upsert operations.
#
# Freshness (``last_seen_at`` / ``consecutive_misses``) is not updated here — the
# columns no longer exist on ``job_listings`` (dropped by the Unit 4 contract
# migration 18fe9c20a8fd); they live in the ``job_freshness`` sidecar. Re-stamping
# those two columns on ``job_listings`` every scrape cycle is exactly what bloated
# ``idx_job_listings_last_seen`` and took ``/api/jobs`` down; the sidecar owns them
# now. The re-seen freshness write is applied separately via ``_upsert_freshness``
# in the same transaction. We still
# reactivate here (``status='OPEN'``, ``closed_on=NULL``) because status is a
# ``job_listings`` column, and still refresh the content columns.
#
# ``normalization_status`` is reset to NULL when — and only when — the board
# changed the location text. The location tags on a job are derived from
# ``job_listings.location``, but nothing re-derived them when that text changed:
# ``scan_unnormalized`` only ever selects ``normalization_status IS NULL``, so a
# job normalized once kept those tags forever. A role reposted from "Remote" to
# "Washington DC" silently kept its Remote tags. Prod has 215 OPEN jobs that are
# 'done' yet whose current location has no alias row at all — the fingerprint of
# exactly this drift.
#
# Clearing the status hands the job back to the safety-net scan, which re-derives
# the tags on the next tick. Three details are deliberate:
#
# 1. The CASE, not an unconditional NULL. A job lands here for any change, a new
#    description most often, and ``upsert_job`` sends unchanged jobs here too.
#    Resetting for those would re-normalize locations that did not move.
#
# 2. ``IS DISTINCT FROM`` rather than ``<>``, so a NULL-to-value or
#    value-to-NULL transition also counts as a change (``<>`` with a NULL
#    operand yields NULL and the CASE would fall through).
#
# 3. The comparison is on the NORMALIZED form, not the raw bytes. The pipeline
#    keys its cache on ``normalize_string()``, which lowercases and collapses
#    whitespace runs -- so two spellings that differ only in case or spacing
#    resolve to the SAME alias and re-normalizing yields byte-identical tags.
#    Prod already carries such pairs: 'San Francisco' / 'San Francisco ',
#    'United States' / 'United States ' / 'united states', 'Remote (US)' /
#    'Remote  (US)'. Comparing raw bytes would flip normalization_status on
#    every scrape cycle for those jobs, re-deferring them forever. The cost is
#    not Haiku (they are Tier-1 hits) -- it is that they permanently occupy the
#    scan window, whose total capacity is SCAN_LIMIT * 12 ticks/hour, starving
#    the real backlog.
#
#    lower(btrim(regexp_replace(...))) covers the case and whitespace rules.
#    It does not replicate normalize_string's NFKC / unicode-dash folding, but
#    prod has zero rows where those matter, and a miss there is merely one
#    needless re-normalization, not a loop.
_UPSERT_ON_CONFLICT = rf"""
    ON CONFLICT (source_id, id) DO UPDATE SET
        {_REFRESHED_SET},
        status = 'OPEN',
        closed_on = NULL,
        normalization_status = CASE
            WHEN lower(btrim(regexp_replace({_JOBS_TABLE}.location, '\s+', ' ', 'g')))
                 IS DISTINCT FROM
                 lower(btrim(regexp_replace(EXCLUDED.location, '\s+', ' ', 'g')))
            THEN NULL
            ELSE {_JOBS_TABLE}.normalization_status
        END
""".strip()

# The batch upsert, minus the jobs that are already stored exactly as the board
# shows them. Nearly every job on a board is unchanged since the last tick, and
# rewriting it anyway cost a new row, a new copy of its description and new index
# entries, 48 times a day.
#
# The unchanged rows are dropped BEFORE the insert, not with a ``WHERE`` on
# ``DO UPDATE``: that one locks each row it then skips, and a lock dirties the page
# and logs it (2.6 times the WAL per tick, measured). A dropped row is only read.
#
# The rows that pass still go through _UPSERT_ON_CONFLICT, so a job that another
# writer inserts or changes in between is handled as before. ``IS DISTINCT FROM``
# counts a change to or from NULL. jsonb compares by value, so key order and
# ``1`` against ``1.0`` are not changes. ORDER BY gives every writer the same lock
# order, and matches the sort in upsert_jobs_batch ("C" is Python's string order).
_UPSERT_CHANGED = f"""
    INSERT INTO {_JOBS_TABLE} ({_JOB_COLUMNS})
    SELECT seen.*
      FROM (VALUES %s) AS seen ({_JOB_COLUMNS})
      LEFT JOIN {_JOBS_TABLE} stored
        ON stored.source_id = seen.source_id AND stored.id = seen.id
     WHERE stored.id IS NULL
        OR stored.status <> 'OPEN'
        OR stored.closed_on IS NOT NULL
        OR ({", ".join(f"stored.{name}" for name in _REFRESHED_COLUMNS)})
           IS DISTINCT FROM
           ({", ".join(f"seen.{name}" for name in _REFRESHED_COLUMNS)})
     ORDER BY seen.source_id COLLATE "C", seen.id COLLATE "C"
    {_UPSERT_ON_CONFLICT}
    RETURNING 1
""".strip()

# Sidecar (job_freshness) table + its re-seen upsert.
#
# The AFTER INSERT trigger on job_listings already materializes a freshness row
# for every *genuinely new* listing (seeded from now(), NOT first_seen_at — U2 made
# that a date that can be months old), so plain INSERT paths need no freshness write. The upsert
# paths, however, cover two cases the trigger does NOT fire for:
#   * an existing OPEN listing re-scraped, whether or not its job_listings row
#     needed a write — advance its last_seen_at and clear misses, and
#   * a previously-CLOSED listing reappearing and being reactivated by
#     ON CONFLICT DO UPDATE — same thing.
# So after upserting job_listings we upsert job_freshness in the SAME transaction
# (the composite FK requires the job_listings row to exist first). ON CONFLICT DO
# UPDATE makes this idempotent against the trigger's just-inserted row.
_FRESHNESS_TABLE = "job_freshness"

_FRESHNESS_UPSERT = f"""
    INSERT INTO {_FRESHNESS_TABLE} (source_id, id, last_seen_at, consecutive_misses)
    VALUES %s
    ON CONFLICT (source_id, id) DO UPDATE SET
        last_seen_at = EXCLUDED.last_seen_at,
        consecutive_misses = 0
""".strip()


def _upsert_freshness(cursor: Any, jobs: List[JobListing]) -> None:
    """Advance ``job_freshness`` for the re-seen/reactivated ``jobs``.

    MUST be called after the matching ``job_listings`` rows are written in the
    SAME transaction (the composite FK ``(source_id, id) -> job_listings``
    requires the parent rows to exist). Does not commit — the caller owns the
    transaction boundary so a listing and its freshness commit atomically.

    Re-seen means "seen in this scrape", so ``consecutive_misses`` is reset to 0
    on conflict; the INSERT branch (only reachable if the trigger's row is
    somehow absent) seeds 0 as well.
    """
    if not jobs:
        return
    freshness_values = [
        (job.source_id, job.id, job.last_seen_at, 0)
        for job in jobs
    ]
    execute_values(cursor, _FRESHNESS_UPSERT, freshness_values, page_size=100)


# --- Perf Wave 2 denormalization (primary_country + search_text) -------------
#
# ``job_listings.primary_country`` and ``job_listings.search_text`` are
# DENORMALIZED columns added by migration ``e3b1a4c9d7f2`` to fix the two slowest
# read endpoints (location search + keyword search). They are catalog-only /
# nullable, start NULL, and the ``/api/jobs/search`` predicates keep the ORIGINAL
# cross-table ``EXISTS`` / 4-way ``OR`` as a fallback for NULL rows — so a
# not-yet-populated value is never a WRONG answer (WAVE2-PLAN.md §0/§5), only a
# slower one. This module OWNS the two derivation expressions so every writer —
# the scrapers + backend worker here, and the enrichment / normalization writers
# in ``src/backend`` — computes them identically. The standalone backfill
# (``scripts/backfill_wave2_denorm.py``) carries an inline copy that MUST stay
# byte-identical to these; if they drift, a backfilled row and a freshly-written
# row can disagree.
#
# ``jl`` is the alias every consumer must give the ``job_listings`` UPDATE target
# — the expressions correlate their subqueries on ``jl.id`` / ``jl.source_id``.

# primary_country — the job's SINGLE distinct non-remote ISO country, or NULL when
# a scalar can't answer faithfully (0 non-remote countries, OR >=2 distinct ->
# NULL). NOT tied to ``is_primary``: a job whose primary tag is remote but which
# has a non-remote secondary tag still resolves to that country. ``upper()``
# matches the country-tier predicate's ``upper(l.country)``.
PRIMARY_COUNTRY_EXPR = """
(SELECT CASE WHEN count(DISTINCT upper(l.country)) = 1
             THEN max(upper(l.country)) END
   FROM job_locations j2
   JOIN locations l ON l.id = j2.normalized_location_id
  WHERE j2.job_listing_id = jl.id
    AND l.kind <> 'remote' AND l.country IS NOT NULL)
"""

# search_text — lower(title ‖ RAW location ‖ company ‖ tags), the same haystack the
# client ``matchesSearchTags`` builds, plus company. Always recomputed from scratch
# (never appended-to) so title/location edits and tag deletes can't leave stale
# text. Built with coalesce()s so it is NEVER NULL for a written row (which is what
# lets the keyword predicate's ``NOT (...)`` exclude terms behave).
#
# SEPARATOR IS ``chr(10)`` (a newline), NOT a space, and that is load-bearing for
# per-field keyword PARITY. The keyword filter ILIKE-matches a user term against
# this one string, while the fallback it replaces tests the four fields (and each
# tag) SEPARATELY. With a space separator a multi-word term could match ACROSS a
# boundary — ``include=backend engineer`` would hit a row whose title is ``Backend``
# and raw location ``Engineer`` (and ``exclude=backend engineer`` would then wrongly
# drop it), which the per-field fallback never does. ``routers/jobs_search.py``'s
# ``_validate_text_list`` REJECTS control characters (``[\x00-\x1f\x7f]``, newline
# included), so a user term can never contain this separator and therefore can never
# span two fields or two tags — single-word and within-field multi-word matches are
# unchanged, cross-boundary matches are impossible, restoring exact fast/fallback
# parity. (The tag ``string_agg`` uses the same newline so a term can't span two
# adjacent tags either, matching the fallback's per-tag ``EXISTS``.)
SEARCH_TEXT_EXPR = """
lower(
  coalesce(jl.title, '')    || chr(10) ||
  coalesce(jl.location, '') || chr(10) ||
  coalesce(jl.company, '')  || chr(10) ||
  coalesce((SELECT string_agg(t.tag, chr(10) ORDER BY t.tag)
              FROM job_tags t
             WHERE t.source_id = jl.source_id
               AND t.job_listing_id = jl.id), '')
)
"""

# Bulk recompute over a batch of upserted keys, joined via a VALUES list (robust
# against psycopg2's single-element-tuple ``IN`` pitfall, and paged like
# _upsert_freshness). The ``_IF_NULL`` variant only fills rows whose search_text
# is still NULL — used by the ON-CONFLICT-DO-NOTHING / plain-INSERT paths so a
# skipped duplicate row is never needlessly rewritten (the freshness-bloat lesson);
# the upsert paths use ``_IF_CHANGED``, because ON CONFLICT DO UPDATE may have just
# refreshed title/location, so a stale non-NULL search_text MUST be recomputed. It
# checks every seen job, not only the rewritten ones, so text left stale by a tag
# write elsewhere is still repaired on the next tick; it writes only what differs.
_SEARCH_TEXT_BATCH_UPDATE = (
    f"UPDATE {_JOBS_TABLE} jl "
    f"SET search_text = {SEARCH_TEXT_EXPR} "
    f"FROM (VALUES %s) AS v (source_id, id) "
    f"WHERE jl.source_id = v.source_id AND jl.id = v.id"
)
_SEARCH_TEXT_BATCH_UPDATE_IF_CHANGED = (
    _SEARCH_TEXT_BATCH_UPDATE
    + f" AND jl.search_text IS DISTINCT FROM {SEARCH_TEXT_EXPR}"
)
_SEARCH_TEXT_BATCH_UPDATE_IF_NULL = (
    _SEARCH_TEXT_BATCH_UPDATE + " AND jl.search_text IS NULL"
)


def _recompute_search_text(
    cursor: Any, jobs: List[JobListing], *, only_if_null: bool = False
) -> None:
    """Bring ``job_listings.search_text`` up to date for every job in ``jobs``.

    MUST be called after the matching ``job_listings`` rows are written in the
    SAME transaction (it reads title/location/company off those rows + their
    ``job_tags``). Does NOT commit — the caller owns the transaction boundary so
    the content and its derived search_text land atomically. ``primary_country``
    is deliberately NOT set here: it depends on normalized ``job_locations`` that
    the async normalization pipeline writes later, so the scrape path leaves it
    NULL and the §5 EXISTS fallback covers the row until normalization runs.

    Rows whose search_text is already right are not written. ``only_if_null``
    restricts the write further, to rows whose search_text is still NULL (the
    INSERT / DO-NOTHING paths, where an existing row's content — and thus its
    search_text — did not change).
    """
    if not jobs:
        return
    keys = [(job.source_id, job.id) for job in jobs]
    statement = (
        _SEARCH_TEXT_BATCH_UPDATE_IF_NULL
        if only_if_null
        else _SEARCH_TEXT_BATCH_UPDATE_IF_CHANGED
    )
    execute_values(cursor, statement, keys, page_size=100)


def recompute_search_text_for(cursor: Any, source_id: str, job_id: str) -> None:
    """Recompute ``search_text`` for ONE job, keyed on the composite
    ``(source_id, id)`` PK. No commit — the caller owns the transaction.

    Shared by the backend enrichment write-back / admin-correction paths, which
    mutate ``job_tags`` (search_text folds the tags in) and must keep the
    denormalized haystack in step in the same transaction as the tag write.
    """
    cursor.execute(
        f"UPDATE {_JOBS_TABLE} jl SET search_text = {SEARCH_TEXT_EXPR} "
        f"WHERE jl.source_id = %s AND jl.id = %s",
        (source_id, job_id),
    )


def recompute_primary_country_for(cursor: Any, job_id: str) -> None:
    """Recompute ``primary_country`` for ONE job, keyed on ``id`` ALONE. No commit.

    Keyed on ``id`` (not the composite PK) to match the location-normalization
    writers this is called from — that whole subsystem treats ``id`` as globally
    unique (``job_locations`` has no ``source_id`` column, and the derivation's
    own subquery joins on ``j2.job_listing_id = jl.id``). Recomputed wherever
    ``job_locations`` changes for the job (Tier-1 cache hit + Tier-2 LLM write).
    """
    cursor.execute(
        f"UPDATE {_JOBS_TABLE} jl SET primary_country = {PRIMARY_COUNTRY_EXPR} "
        f"WHERE jl.id = %s",
        (job_id,),
    )


def _build_job_values(job: JobListing) -> Tuple:
    """
    Build a tuple of values from a JobListing for database insertion.

    ``job.last_seen_at`` / ``job.consecutive_misses`` are intentionally NOT here:
    those columns no longer exist on ``job_listings``. They stay on the Pydantic
    model because ``_upsert_freshness`` reads ``job.last_seen_at`` to stamp the
    ``job_freshness`` sidecar.

    Args:
        job: JobListing model

    Returns:
        Tuple of values matching _JOB_COLUMNS order
    """
    return (
        job.id, job.title, job.company, job.location, job.url, job.source_id,
        json.dumps(job.details), job.posted_on, job.created_at, job.closed_on, job.status,
        job.has_matched, json.dumps(job.ai_metadata),
        job.first_seen_at, job.details_scraped,
        job.details.get("experience_level"), job.details.get("is_remote_eligible", False)
    )


def _build_id_placeholders(ids: List[str]) -> str:
    """
    Build SQL placeholders for a list of IDs.

    Args:
        ids: List of IDs

    Returns:
        Comma-separated %s placeholders (e.g., "%s,%s,%s")
    """
    return ','.join(['%s' for _ in ids])


def get_connection(
    db_url: str,
    *,
    application_name: str = "jobscraper",
    statement_timeout_ms: Optional[int] = None,
) -> Connection:
    """
    Create a PostgreSQL database connection from a URL

    Args:
        db_url: Database URL (postgresql://user:pass@host:port/dbname)
        application_name: libpq application_name, surfaced in
            ``pg_stat_activity``. Use a path-specific value (e.g.,
            ``"task_fetch_workday"``) so connection leaks can be attributed.
        statement_timeout_ms: optional session ``statement_timeout`` (ms)
            applied via libpq ``options``. Leave ``None`` for long-running
            scraper subprocesses; pass a concrete value (e.g. 60_000) on
            worker task paths where a >N-second query is broken.

    Returns:
        PostgreSQL connection object

    Notes:
        Always sets libpq keepalives + ``connect_timeout`` via
        :func:`augment_db_url`, so a half-open TCP socket can never block
        ``recv()`` forever.

        If PYTEST_SCHEMA is set (pytest-driven isolation), the returned
        connection has search_path pinned to that schema. Unset in prod
        and normal local dev — behavior is identical to not having the
        feature then. Per-connection, not session-global — each call to
        get_connection gets a fresh SET.
    """
    augmented_url = augment_db_url(
        db_url,
        application_name=application_name,
        statement_timeout_ms=statement_timeout_ms,
    )
    parsed = urlparse(augmented_url)
    logger.info(f"Connecting to PostgreSQL database: {parsed.hostname}")
    conn = psycopg2.connect(augmented_url, cursor_factory=RealDictCursor)

    pytest_schema = os.environ.get("PYTEST_SCHEMA")
    if pytest_schema is not None:
        if not _PYTEST_SCHEMA_RE.match(pytest_schema):
            conn.close()
            raise ValueError(
                f"PYTEST_SCHEMA={pytest_schema!r} does not match expected "
                f"pattern 'test_<hex>' or 'public'. Refusing to interpolate "
                f"into SQL."
            )
        cursor = conn.cursor()
        try:
            cursor.execute(f'CREATE SCHEMA IF NOT EXISTS "{pytest_schema}"')
            cursor.execute(f'SET search_path TO "{pytest_schema}", public')
            conn.commit()
        finally:
            cursor.close()

    return conn


def get_active_job_ids(
    conn: Connection, source_id: str, company: str
) -> Set[str]:
    """
    Get set of all active (OPEN) job IDs for a company within one source.

    Scoping by ``source_id`` matches the composite ``(source_id, id)`` PK
    on ``job_listings`` — without it, a future multi-source-per-company
    setup (e.g. Greenhouse + an additional ATS for the same company) would
    silently merge id spaces and break the consecutive-misses lifecycle.

    Args:
        conn: Database connection
        source_id: Source namespace (e.g., ``"greenhouse_api"``,
            ``"google_scraper"``). Must be a non-empty string; an empty
            string would silently build ``WHERE source_id = ''`` and return
            no rows, masking a misconfigured caller.
        company: Company name (e.g., "google")

    Returns:
        Set of job IDs that are currently marked as OPEN for the given
        ``(source_id, company)`` pair.
    """
    if not source_id:
        raise ValueError(
            "get_active_job_ids requires a non-empty source_id"
        )
    cursor = conn.cursor()

    cursor.execute(
        f"SELECT id FROM {_JOBS_TABLE} "
        f"WHERE source_id = %s AND company = %s AND status = 'OPEN'",
        (source_id, company)
    )

    rows = cursor.fetchall()
    return {row['id'] for row in rows}


def get_stored_locations(
    conn: Connection, source_id: str, job_ids: List[str]
) -> Dict[str, Dict[str, Any]]:
    """Location fields of the given jobs that are already stored, by job id.

    Used by the Workday task to keep a multi-place job's location across runs.

    Returns:
        ``{id: {id, status, location, locations_text}}``, open and closed rows.
        ``locations_text`` is ``details->>'locations_text'``. Ids with no row
        are absent.
    """
    if not source_id:
        raise ValueError("get_stored_locations requires a non-empty source_id")
    cursor = conn.cursor()
    cursor.execute(
        f"SELECT id, status, location, details->>'locations_text' AS locations_text "
        f"FROM {_JOBS_TABLE} WHERE source_id = %s AND id = ANY(%s)",
        (source_id, job_ids),
    )
    return {row['id']: dict(row) for row in cursor.fetchall()}


def count_active_jobs(
    conn: Connection, source_id: str, company: str
) -> int:
    """
    Count active (OPEN) jobs for a company within one source.

    Args:
        conn: Database connection
        source_id: Source namespace (e.g., ``"greenhouse_api"``). Must be a
            non-empty string; an empty string would silently return 0 and
            mask a misconfigured caller.
        company: Company name (e.g., "stripe")

    Returns:
        Number of jobs currently marked as OPEN for the given
        ``(source_id, company)`` pair.
    """
    if not source_id:
        raise ValueError(
            "count_active_jobs requires a non-empty source_id"
        )
    cursor = conn.cursor()

    cursor.execute(
        f"SELECT COUNT(*) AS n FROM {_JOBS_TABLE} "
        f"WHERE source_id = %s AND company = %s AND status = 'OPEN'",
        (source_id, company)
    )

    row = cursor.fetchone()
    return int(row['n']) if row else 0


def list_enabled_companies(conn: Connection, ats: str) -> List[Dict[str, Any]]:
    """
    List all enabled companies for a given ATS.

    Used by the periodic fan-out tasks (Greenhouse / Ashby / Workday / Gem /
    Lever, plus ``recipe`` — the PUBLISHED recipe-engine boards fanned out by
    ``tasks/enqueue_recipe_fan_out``) to discover which companies to defer
    per-company fetch tasks for.

    Args:
        conn: Database connection
        ats: ATS name to filter by (e.g., "greenhouse", "workday")

    Returns:
        List of dicts with keys ``id``, ``board_token``, and
        ``provider_config`` (a ``dict``; psycopg2 deserializes JSONB
        automatically), ordered deterministically by ``id``. Empty list if
        no rows match.

        ``provider_config`` is ``{}`` for ATS providers that don't need
        per-row config (Greenhouse/Ashby/Gem/Lever); Workday rows carry
        ``{base_url, tenant_slug, career_site_slug, default_facets?}``.
        Callers that don't read ``provider_config`` simply ignore the key.
    """
    cursor = conn.cursor()

    cursor.execute(
        "SELECT id, board_token, provider_config FROM companies "
        # Custom-source leak fix (E7): the six public ATS fan-outs must only pick
        # up curated ``visibility='public'`` companies. A private custom company
        # (visibility='user') shares the same ``ats`` value as a public one, so
        # without this filter it would ride the public greenhouse/workday/... cron
        # instead of its own dedicated custom_ats_fetch queue.
        "WHERE ats = %s AND enabled = true AND visibility = 'public' "
        "ORDER BY id",
        (ats,),
    )

    return [dict(row) for row in cursor.fetchall()]


def list_enabled_eightfold_companies(conn: Connection) -> List[Dict[str, Any]]:
    """List all enabled Eightfold companies with their ``provider_config``.

    Used by the Eightfold periodic fan-out task to discover which companies
    to defer per-company fetch tasks for. Distinct helper (not a flag on
    ``list_enabled_companies``) because Eightfold-row callers always need
    the ``provider_config`` JSONB blob too, and the existing helper's
    return shape is ``[{id, board_token}]`` — extending it would change
    the existing Greenhouse + Ashby callers' return shape and bloat their
    deferral payload.

    Returns
    -------
    list[dict]
        One dict per enabled Eightfold company, with keys ``id``,
        ``board_token``, and ``provider_config`` (the JSONB blob,
        deserialized by psycopg2 to a dict). Ordered by ``id``.
    """
    cursor = conn.cursor()
    cursor.execute(
        "SELECT id, board_token, provider_config FROM companies "
        # E7 leak fix, same reasoning as list_enabled_companies: the public
        # Eightfold fan-out must skip private custom companies.
        "WHERE ats = 'eightfold' AND enabled = true AND visibility = 'public' "
        "ORDER BY id"
    )
    return [dict(row) for row in cursor.fetchall()]


def get_job_by_id(
    conn: Connection, source_id: str, job_id: str
) -> Optional[Dict[str, Any]]:
    """
    Retrieve a job by composite (source_id, id) key.

    Args:
        conn: Database connection
        source_id: Source namespace (e.g., "greenhouse_api", "google_scraper").
            Must be non-empty; an empty value would silently 404 every lookup
            with no signal at the call site.
        job_id: Job id within that source

    Returns:
        Job data as dict, or None if not found
    """
    if not source_id:
        raise ValueError(
            "get_job_by_id requires a non-empty source_id"
        )
    cursor = conn.cursor()

    # Freshness (last_seen_at / consecutive_misses) lives in the job_freshness
    # sidecar; join it so this reader returns the authoritative values. The
    # job_listings columns are gone (Unit 4 contract migration 18fe9c20a8fd), so
    # the appended f.* columns are now the only source of these two keys.
    cursor.execute(
        f"SELECT {_JOBS_TABLE}.*, f.last_seen_at, f.consecutive_misses "
        f"FROM {_JOBS_TABLE} "
        f"JOIN {_FRESHNESS_TABLE} f "
        f"  ON f.source_id = {_JOBS_TABLE}.source_id AND f.id = {_JOBS_TABLE}.id "
        f"WHERE {_JOBS_TABLE}.source_id = %s AND {_JOBS_TABLE}.id = %s",
        (source_id, job_id),
    )
    row = cursor.fetchone()

    if row:
        return dict(row)
    return None


def insert_job(conn: Connection, job: JobListing) -> None:
    """
    Insert a new job into the database

    Args:
        conn: Database connection
        job: JobListing model
    """
    cursor = conn.cursor()

    cursor.execute(
        f"INSERT INTO {_JOBS_TABLE} ({_JOB_COLUMNS}) VALUES ({_JOB_PLACEHOLDERS})",
        _build_job_values(job)
    )

    # Populate the denormalized search_text for the just-inserted row in the same
    # transaction (only_if_null: this is a brand-new row, so search_text is NULL).
    # primary_country stays NULL here — see _recompute_search_text.
    _recompute_search_text(cursor, [job], only_if_null=True)

    conn.commit()
    logger.debug(f"Inserted job: {job.id} - {job.title}")


def upsert_job(conn: Connection, job: JobListing) -> bool:
    """
    Insert a new job or update an existing one (e.g., reactivate a closed job)

    Uses PostgreSQL's ON CONFLICT to atomically handle both cases.
    On conflict: updates mutable fields and reactivates the job (status='OPEN').
    Preserves: first_seen_at, created_at (original discovery metadata).

    Args:
        conn: Database connection
        job: JobListing model

    Returns:
        True if a new job was inserted, False if an existing job was updated
    """
    cursor = conn.cursor()

    cursor.execute(
        f"""
        INSERT INTO {_JOBS_TABLE} ({_JOB_COLUMNS})
        VALUES ({_JOB_PLACEHOLDERS})
        {_UPSERT_ON_CONFLICT}
        RETURNING (xmax = 0) AS inserted
        """,
        _build_job_values(job)
    )

    result = cursor.fetchone()
    was_inserted = result['inserted'] if result else True

    # Keep the sidecar fresh in the same transaction. For a brand-new insert the
    # AFTER INSERT trigger already created the freshness row (from now(), per U2);
    # this upsert then advances it to the scrape's last_seen_at. For a re-seen /
    # reactivated row the trigger does not fire, so this is the only freshness write.
    _upsert_freshness(cursor, [job])

    # Refresh the denormalized search_text in the same transaction. Not only_if_null:
    # the ON CONFLICT DO UPDATE above may have just refreshed title/location, so a
    # stale non-NULL search_text must be recomputed.
    _recompute_search_text(cursor, [job])

    conn.commit()

    if was_inserted:
        logger.debug(f"Inserted new job: {job.id} - {job.title}")
    else:
        logger.info(f"Reactivated job: {job.id} - {job.title}")

    return was_inserted


def upsert_jobs_batch(conn: Connection, jobs: List[JobListing]) -> int:
    """
    Batch upsert multiple jobs in a single transaction.

    More efficient than calling upsert_job() in a loop - uses execute_values
    for bulk operations (10-50x faster for large batches).

    Only jobs that are new, changed or not OPEN are written to ``job_listings``
    (see _UPSERT_CHANGED). Every job's freshness is stamped either way, because
    closing jobs depends on it.

    Args:
        conn: Database connection
        jobs: List of JobListing models

    Returns:
        Number of jobs in the batch. All of them are stored and current afterwards,
        including those that needed no write.
    """
    if not jobs:
        return 0

    # Defense-in-depth dedup: Postgres' ON CONFLICT (source_id, id) DO UPDATE
    # cannot affect the same composite-key row twice in one statement and
    # raises SQLSTATE 21000 (cardinality_violation) if asked to. If the
    # caller's transformer didn't already dedup, drop later occurrences here
    # so the whole batch lands. WARN — the upstream transformer should also
    # dedup so the source-side anomaly is visible at its origin. See
    # `docs/incidents/2026-05-20-eightfold-upsert-cardinality-violation.md`.
    seen_keys: Set[Tuple[str, str]] = set()
    filtered_jobs: List[JobListing] = []
    for job in jobs:
        key = (job.source_id, job.id)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        filtered_jobs.append(job)
    if len(filtered_jobs) < len(jobs):
        logger.warning(
            "upsert_jobs_batch deduped %d duplicate (source_id, id) key(s) "
            "(source_ids=%s) — upstream transformer should dedup",
            len(jobs) - len(filtered_jobs),
            sorted({job.source_id for job in jobs}),
        )
    # One order for every writer, so two runs of the same board that list its jobs
    # differently wait for each other's row locks instead of deadlocking.
    jobs = sorted(filtered_jobs, key=lambda job: (job.source_id, job.id))

    cursor = conn.cursor()
    values = [_build_job_values(job) for job in jobs]

    written = execute_values(
        cursor, _UPSERT_CHANGED, values, template=_JOB_TYPED_ROW, page_size=100, fetch=True
    )

    # NOTE: do NOT inspect `cursor.rowcount` here. `psycopg2.extras.execute_values`
    # runs one `cur.execute()` per page (default page_size=100) and overwrites
    # rowcount per page — its docstring states explicitly: "After the execution
    # of the function the `cursor.rowcount` property will not contain a total
    # result." Greenhouse boards routinely have >100 jobs, so for any batch
    # crossing a page boundary `cursor.rowcount` reflects only the LAST page.
    # A divergence check built on it fires spuriously and can't reliably detect
    # the "wrong source_id" failure mode anyway — `ON CONFLICT (source_id, id)
    # DO UPDATE` will count a mis-routed insert OR a mis-routed update normally.
    # The right defense against per-row source_id misfiling is the per-row
    # `_build_job_values(job)` construction itself, which reads source_id
    # straight off the JobListing.

    # Advance the sidecar for every seen job, written or not, in the same
    # transaction (the job_listings rows satisfy the composite FK). New rows already
    # got a trigger-seeded freshness row; re-seen / reactivated rows get theirs here.
    _upsert_freshness(cursor, jobs)

    # Refresh the denormalized search_text in the same transaction. Not only_if_null:
    # ON CONFLICT DO UPDATE may have refreshed title/location, so a stale non-NULL
    # search_text must be recomputed.
    _recompute_search_text(cursor, jobs)

    conn.commit()
    source_ids = sorted({job.source_id for job in jobs})
    logger.info(
        "upsert_jobs_batch: upserted %d jobs, %d new or changed (source_ids=%s)",
        len(jobs), len(written), source_ids,
    )
    return len(jobs)


def insert_jobs_batch(conn: Connection, jobs: List[JobListing]) -> int:
    """
    Batch insert multiple jobs in a single transaction.

    Skips jobs that already exist (ON CONFLICT DO NOTHING).
    More efficient than calling insert_job() in a loop.

    Args:
        conn: Database connection
        jobs: List of JobListing models

    Returns:
        Number of jobs actually inserted (excludes duplicates skipped by ON CONFLICT)
    """
    if not jobs:
        return 0

    cursor = conn.cursor()
    values = [_build_job_values(job) for job in jobs]

    execute_values(
        cursor,
        f"INSERT INTO {_JOBS_TABLE} ({_JOB_COLUMNS}) VALUES %s ON CONFLICT (source_id, id) DO NOTHING",
        values,
        page_size=100
    )

    # Read rowcount BEFORE the recompute below overwrites it (the recompute runs
    # its own UPDATE). ON CONFLICT DO NOTHING leaves this as the count of rows
    # actually inserted.
    actual_inserted = cursor.rowcount

    # Populate search_text for the newly-inserted rows in the same transaction.
    # only_if_null: DO NOTHING skipped the existing duplicates, whose content (and
    # thus search_text) did not change — so we must not rewrite them, only fill
    # the NULL search_text on the brand-new rows.
    _recompute_search_text(cursor, jobs, only_if_null=True)

    conn.commit()
    logger.info(f"Batch inserted {actual_inserted}/{len(jobs)} jobs (skipped {len(jobs) - actual_inserted} duplicates)")
    return actual_inserted


def update_last_seen(
    conn: Connection, source_id: str, job_ids: List[str], timestamp: str
) -> None:
    """
    Update last_seen_at timestamp for jobs and reset consecutive_misses to 0

    Args:
        conn: Database connection
        source_id: Source namespace; ``job_ids`` must all belong to this
            source. Must be non-empty; an empty value would silently no-op
            every row.
        job_ids: List of job IDs to update
        timestamp: ISO 8601 timestamp
    """
    if not source_id:
        raise ValueError(
            "update_last_seen requires a non-empty source_id"
        )
    if not job_ids:
        return

    cursor = conn.cursor()
    placeholders = _build_id_placeholders(job_ids)

    # Freshness lives in the job_freshness sidecar now, not on job_listings.
    # Every OPEN listing has a freshness row (AFTER INSERT trigger + backfill),
    # so this UPDATE matches the same rows the old job_listings UPDATE did.
    cursor.execute(
        f"UPDATE {_FRESHNESS_TABLE} SET last_seen_at = %s, consecutive_misses = 0 "
        f"WHERE source_id = %s AND id IN ({placeholders})",
        [timestamp, source_id] + job_ids
    )

    affected = cursor.rowcount
    conn.commit()
    if affected != len(job_ids):
        logger.warning(
            "update_last_seen affected %d/%d rows for source_id=%s — "
            "%d ids did not match the composite (source_id, id) key",
            affected, len(job_ids), source_id, len(job_ids) - affected,
        )
    else:
        logger.info(
            "Updated last_seen for %d/%d jobs (source_id=%s)",
            affected, len(job_ids), source_id,
        )


def increment_consecutive_misses(
    conn: Connection, source_id: str, job_ids: List[str]
) -> None:
    """
    Increment consecutive_misses counter for jobs

    Args:
        conn: Database connection
        source_id: Source namespace; ``job_ids`` must all belong to this
            source. Must be non-empty; an empty value would silently no-op.
        job_ids: List of job IDs to update
    """
    if not source_id:
        raise ValueError(
            "increment_consecutive_misses requires a non-empty source_id"
        )
    if not job_ids:
        return

    cursor = conn.cursor()
    placeholders = _build_id_placeholders(job_ids)

    # consecutive_misses lives in the job_freshness sidecar now (see
    # update_last_seen). Bumping it here no longer rewrites the wide job_listings
    # row / its indexes.
    cursor.execute(
        f"UPDATE {_FRESHNESS_TABLE} SET consecutive_misses = consecutive_misses + 1 "
        f"WHERE source_id = %s AND id IN ({placeholders})",
        [source_id] + job_ids
    )

    affected = cursor.rowcount
    conn.commit()
    if affected != len(job_ids):
        logger.warning(
            "increment_consecutive_misses affected %d/%d rows for "
            "source_id=%s — %d ids did not match the composite "
            "(source_id, id) key",
            affected, len(job_ids), source_id, len(job_ids) - affected,
        )
    else:
        logger.info(
            "Incremented misses for %d/%d jobs (source_id=%s)",
            affected, len(job_ids), source_id,
        )


def mark_jobs_closed(
    conn: Connection, source_id: str, job_ids: List[str], timestamp: str
) -> None:
    """
    Mark jobs as CLOSED with closed_on timestamp

    Args:
        conn: Database connection
        source_id: Source namespace; ``job_ids`` must all belong to this
            source. Must be non-empty; an empty value would silently no-op
            and the jobs would never get closed.
        job_ids: List of job IDs to mark as closed
        timestamp: ISO 8601 timestamp
    """
    if not source_id:
        raise ValueError(
            "mark_jobs_closed requires a non-empty source_id"
        )
    if not job_ids:
        return

    cursor = conn.cursor()
    placeholders = _build_id_placeholders(job_ids)

    cursor.execute(
        f"UPDATE {_JOBS_TABLE} SET status = 'CLOSED', closed_on = %s "
        f"WHERE source_id = %s AND id IN ({placeholders})",
        [timestamp, source_id] + job_ids
    )

    affected = cursor.rowcount
    conn.commit()
    if affected != len(job_ids):
        logger.warning(
            "mark_jobs_closed affected %d/%d rows for source_id=%s — "
            "%d ids did not match the composite (source_id, id) key",
            affected, len(job_ids), source_id, len(job_ids) - affected,
        )
    else:
        logger.info(
            "Marked %d/%d jobs as CLOSED (source_id=%s)",
            affected, len(job_ids), source_id,
        )


def get_jobs_exceeding_miss_threshold(
    conn: Connection,
    source_id: str,
    job_ids: List[str],
    threshold: int,
    *,
    min_seen_age_hours: Optional[float] = None,
) -> Set[str]:
    """
    Get job IDs where consecutive_misses >= threshold in a single query.

    Args:
        conn: Database connection
        source_id: Source namespace; ``job_ids`` must all belong to this
            source. Must be non-empty; an empty value would silently return
            an empty set and skip the close phase.
        job_ids: List of job IDs to check
        threshold: Minimum consecutive_misses value
        min_seen_age_hours: OPTIONAL wall-clock floor (E7 §4.2). When set, a job
            only qualifies if its ``last_seen_at`` is older than
            ``now() - <min_seen_age_hours> hours`` — a hard 36h-style floor that
            a scheduler double-fire or manual rerun cannot shortcut, because it
            is on the timestamp, not the miss counter. ``None`` (the default, and
            what all six public crons pass) omits the clause → byte-identical to
            the pre-E7 query.

    Returns:
        Set of job IDs that have consecutive_misses >= threshold (and, when
        ``min_seen_age_hours`` is set, whose ``last_seen_at`` is older than that).
    """
    if not source_id:
        raise ValueError(
            "get_jobs_exceeding_miss_threshold requires a non-empty source_id"
        )
    if not job_ids:
        return set()

    cursor = conn.cursor()
    placeholders = _build_id_placeholders(job_ids)

    # consecutive_misses is read from the job_freshness sidecar now. Every
    # listing has a freshness row (trigger + FK), so this sees the same ids the
    # old job_listings read did.
    query = (
        f"SELECT id FROM {_FRESHNESS_TABLE} "
        f"WHERE source_id = %s AND id IN ({placeholders}) "
        f"AND consecutive_misses >= %s"
    )
    params: List[object] = [source_id] + list(job_ids) + [threshold]
    if min_seen_age_hours is not None:
        # last_seen_at is timestamptz. Multiply the hour interval by the (possibly
        # fractional) age so any cadence works; parenthesized so it binds before
        # the subtraction.
        query += " AND last_seen_at < now() - (%s * interval '1 hour')"
        params.append(min_seen_age_hours)

    cursor.execute(query, params)

    return {row['id'] for row in cursor.fetchall()}


def reactivate_job(
    conn: Connection, source_id: str, job_id: str, timestamp: str
) -> None:
    """
    Reactivate a closed job (if it reappears in search results).

    **Contract: the (source_id, id) row MUST already exist.** Callers are
    expected to look up the job first (e.g. via ``get_job_by_id``) and only
    call ``reactivate_job`` when they have confirmed the row is present —
    typically when a previously-closed job reappears in a scrape. The
    ``affected != 1`` branch therefore logs a WARNING (not an INFO):
    reaching it means a caller violated the contract and the reactivation
    silently no-op'd, which is a real bug worth surfacing in Railway logs.

    Today's tests (``scripts/tests/integration/test_database.py``) are the
    only callers; they always insert + close + reactivate, so the warning
    only ever fires on regression.

    Args:
        conn: Database connection
        source_id: Source namespace. Must be non-empty; an empty value
            would silently match zero rows and the WARN log below would be
            the only signal.
        job_id: Job ID to reactivate
        timestamp: ISO 8601 timestamp
    """
    if not source_id:
        raise ValueError(
            "reactivate_job requires a non-empty source_id"
        )
    cursor = conn.cursor()

    # Status/closed_on stay on job_listings; freshness moved to the sidecar.
    # Both writes share one transaction so the row's OPEN state and its refreshed
    # last_seen_at commit atomically. `affected` is measured on the job_listings
    # UPDATE because that is the row whose existence the caller contract governs;
    # the sidecar row is guaranteed present by the trigger/FK.
    cursor.execute(
        f"UPDATE {_JOBS_TABLE} SET status = 'OPEN', closed_on = NULL "
        f"WHERE source_id = %s AND id = %s",
        (source_id, job_id)
    )

    affected = cursor.rowcount

    cursor.execute(
        f"UPDATE {_FRESHNESS_TABLE} SET last_seen_at = %s, consecutive_misses = 0 "
        f"WHERE source_id = %s AND id = %s",
        (timestamp, source_id, job_id)
    )

    conn.commit()
    if affected != 1:
        logger.warning(
            "reactivate_job affected %d/1 rows for source_id=%s id=%s — "
            "no row matched the composite (source_id, id) key (contract "
            "violation: caller must ensure the row exists before calling)",
            affected, source_id, job_id,
        )
    else:
        logger.info(f"Reactivated job: {job_id} (source_id={source_id})")


def record_scrape_run(conn: Connection, run_data: ScrapeRun) -> None:
    """
    Record metadata about a scrape run

    Args:
        conn: Database connection
        run_data: ScrapeRun model
    """
    cursor = conn.cursor()

    cursor.execute(
        f"""
        INSERT INTO {_RUNS_TABLE} (
            run_id, company, started_at, completed_at, mode,
            jobs_seen, new_jobs, closed_jobs, details_fetched, error_count,
            skipped_update, guard_reason, source_id, success
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            run_data.run_id, run_data.company, run_data.started_at, run_data.completed_at,
            run_data.mode, run_data.jobs_seen, run_data.new_jobs, run_data.closed_jobs,
            run_data.details_fetched, run_data.error_count, run_data.skipped_update,
            run_data.guard_reason, run_data.source_id, run_data.success,
        )
    )

    conn.commit()
    logger.info(f"Recorded scrape run: {run_data.run_id}")


# How far back count_consecutive_partial_skips may look past failed fetches.
# A failed fetch is no evidence either way (see _is_failed_fetch), but each one
# makes the scan longer, so it stops here: 50 rows is ~10 ticks even when every
# tick fails and is re-run four times.
PARTIAL_SKIP_LOOKBACK_ROWS = 50


def _is_failed_fetch(row: dict) -> bool:
    """True for a run whose fetch failed before the safety guard could look.

    Such a run recorded no jobs seen and an error, with no guard reason and no
    skip. A blocked Workday read is one too: it stores the pages it got, but
    still records 0 jobs seen. It says nothing about the board's size, so it
    neither adds to a ``partial_scrape`` streak nor breaks one. Anything else
    stops the count, including a legacy row whose ``skipped_update`` is NULL
    (``IS False``, not falsy, on purpose): an unknown is never treated as a
    failure.
    """
    return (
        row["guard_reason"] is None
        and row["skipped_update"] is False
        and (row["error_count"] or 0) > 0
        and (row["jobs_seen"] or 0) == 0
    )


def count_consecutive_partial_skips(
    conn: Connection, company: str, limit: int = 3
) -> int:
    """Count how many of the company's MOST RECENT runs were guard-skipped.

    Backs the bounded auto-release in
    ``shared.incremental.resolve_safety_guard``: N identical truncations in
    a row means the board really shrank, not that the scraper hiccuped.

    Counts on ``guard_reason = 'partial_scrape'``, NOT on the
    ``skipped_update`` boolean. That distinction is load-bearing: BOTH
    guard rules set ``skipped_update``, so counting the boolean meant a
    total outage — rule (a) ``empty_scrape``, which is documented as never
    auto-released — supplied the repetition evidence. A dead scraper
    returning ``0, 0, 0`` then released the very first truncated run that
    followed, with zero actual repetition behind it. That is precisely the
    repaired-dead-scraper case (appliedintuition, unity3d) the release was
    written to protect.

    Only the leading run counts; the first row that is anything else — a
    healthy run, an ``empty_scrape``, or ``NULL`` — stops the count. NULL
    is deliberately a stop, not a skip: it means the row predates the
    column, so it is *unknown*, and an unknown must never count as
    evidence toward releasing a destructive guard.

    The one row passed over is a **failed fetch** (``_is_failed_fetch``): it
    errored before the guard looked, so it is neither a healthy run nor a
    truncation, just no observation. It used to stop the count, and a board
    that failed every other run could then never collect 3 skips in a row,
    so a real shrink latched forever (cisco and blueorigin, 2026-12-16: each
    returned the same count on every completed run while ~400 stale OPEN
    rows held the guard shut). The repetition rule is unchanged: the skips
    still have to come with no healthy or ``empty_scrape`` run between them.

    Only ever called on a run that already tripped rule (b) — see
    ``resolve_safety_guard`` — so it is off the hot path (33 truncations
    fleet-wide in 7 months vs ~3,100 healthy runs per day).

    Cost: with ``idx_scrape_runs_company_started_at`` (migration
    ``b4e1c9d77a02``) this is an index scan reading at most
    ``max(limit, PARTIAL_SKIP_LOOKBACK_ROWS)`` rows. Before that index it was
    measured on prod as a Parallel Seq Scan over 452,610 rows / ~70 MB of
    buffers / ~32 ms — the ``LIMIT`` bounded the top-N heapsort but NOT the
    scan volume, so it did not make the query cheap. The index is what fixed
    it.

    Args:
        conn: Database connection. SELECT-only: this never writes and
            always leaves the connection out of a transaction (see the
            ``finally`` below), matching the contract documented in
            ``api/services/scraper_health.py``.
        company: Company id as written to ``scrape_runs.company``.
        limit: The streak length the caller cares about; the count stops
            there. Values < 1 are coerced to 1 — 0 would silently always
            answer "no streak", disabling the release.

    Returns:
        Length of the leading all-``partial_scrape`` run (failed fetches
        passed over), capped at ``limit``.
    """
    limit = max(1, limit)
    try:
        cursor = conn.cursor()

        # started_at is ISO-8601 Text with a trailing Z, so lexicographic DESC
        # is chronological DESC. (Matches get_scrape_runs' ordering.)
        cursor.execute(
            f"""
            SELECT guard_reason, skipped_update, error_count, jobs_seen
            FROM {_RUNS_TABLE}
            WHERE company = %s
            ORDER BY started_at DESC
            LIMIT %s
            """,
            (company, max(limit, PARTIAL_SKIP_LOOKBACK_ROWS)),
        )
        rows = cursor.fetchall()
    finally:
        # Never leave the caller's connection idle-in-transaction — that
        # pins the xmin horizon and blocks vacuum. This helper runs on a
        # long-lived scraper/worker connection, so the leak would persist
        # for the life of the process.
        conn.rollback()

    streak = 0
    for row in rows:
        if _is_failed_fetch(row):
            continue
        if row["guard_reason"] != "partial_scrape":
            break
        streak += 1
        if streak == limit:
            break

    return streak


def get_all_active_jobs(conn: Connection, company: str) -> List[JobListing]:
    """
    Get all active jobs for a company

    Freshness lives on the ``job_freshness`` sidecar, so it is joined in here:
    the shared ``JobListing`` Pydantic model still declares ``last_seen_at`` /
    ``consecutive_misses`` (they feed ``_upsert_freshness`` on the write path),
    and ``last_seen_at`` is required — a bare ``SELECT *`` off ``job_listings``
    would no longer satisfy it. The INNER JOIN is lossless: the AFTER INSERT
    trigger + composite FK guarantee exactly one freshness row per listing.

    Args:
        conn: Database connection
        company: Company name

    Returns:
        List of JobListing objects
    """
    cursor = conn.cursor()

    cursor.execute(
        f"SELECT {_JOBS_TABLE}.*, f.last_seen_at, f.consecutive_misses "
        f"FROM {_JOBS_TABLE} "
        f"JOIN {_FRESHNESS_TABLE} f "
        f"  ON f.source_id = {_JOBS_TABLE}.source_id AND f.id = {_JOBS_TABLE}.id "
        f"WHERE company = %s AND status = 'OPEN'",
        (company,)
    )

    jobs = []
    for row in cursor.fetchall():
        row_dict = dict(row)
        for json_col in ('details', 'ai_metadata'):
            if isinstance(row_dict.get(json_col), str):
                row_dict[json_col] = json.loads(row_dict[json_col])
        # Timestamptz columns come back as tz-aware `datetime` objects, but
        # JobListing models these as ISO 8601 strings (scraper-side contract).
        # Normalize to `datetime.isoformat()` — note this emits `+00:00` (not
        # `Z`) as the UTC offset, a one-way wire-format shift once data flows
        # through this path. All current callers accept both since they pass
        # through `datetime.fromisoformat(v.replace("Z", "+00:00"))`.
        # We intentionally restrict the branch to `datetime` so unexpected
        # types (bytes, Decimal, malformed strings) surface loudly rather
        # than silently no-op past this conversion.
        for ts_col in ('posted_on', 'created_at', 'closed_on', 'first_seen_at', 'last_seen_at'):
            value = row_dict.get(ts_col)
            if value is None:
                continue
            if isinstance(value, datetime):
                row_dict[ts_col] = value.isoformat()
            elif isinstance(value, str):
                # Post-0003/0004 every row is `datetime`. A `str` here means
                # schema drift (column reverted to TEXT, or a new TEXT column
                # was added) — log so the regression is grep-able rather than
                # silently passing strings through.
                logger.warning(
                    "Schema drift suspected: %s.%s is str (expected tz-aware "
                    "datetime post-0003/0004)",
                    _JOBS_TABLE, ts_col,
                )
                continue
            else:
                raise TypeError(
                    f"Unexpected type for {_JOBS_TABLE}.{ts_col}: "
                    f"{type(value).__name__} (expected datetime, str, or None)"
                )
        jobs.append(JobListing(**row_dict))

    return jobs
