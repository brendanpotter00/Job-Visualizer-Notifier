"""Delete old run logs: finished queue jobs (with their events) and scrape runs.

Nothing used to delete these, so by 2026-12-24 they were 2.2 GB of the 4.2 GB
production database, and Railway bills the memory Postgres uses to cache them.

THIS DELETES ROWS FOR GOOD. What goes, and what never does:

- ``procrastinate_jobs`` rows in a FINAL status whose last event is older than
  ``QUEUE_JOB_RETENTION``. Their ``procrastinate_events`` go with them (ON DELETE
  CASCADE). A ``todo`` or ``doing`` job is never deleted, however old: the
  reconcilers read those (``reconcile_discovering``, ``claim_custom_companies``).
- ``scrape_runs`` rows started before ``SCRAPE_RUN_RETENTION``.

Why these two numbers: the longest reader of finished jobs is the admin location
health page (``windowHours`` up to 168, so 7 days); the longest reader of
``scrape_runs`` is the partial-scrape guard, which reads a company's last 50 runs
(about 3 days for the slowest one). Check the readers before lowering either.

Procrastinate's own ``remove_old_jobs`` is not used: it is one DELETE over the
whole backlog, which the worker connector's 60s statement timeout would kill, and
it runs on the ``builtin`` queue, which no worker lane drains.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from typing import Any

from psycopg2.extensions import connection as Connection

from scripts.shared import database as db

from ..config import settings
from .procrastinate_app import procrastinate_app

logger = logging.getLogger(__name__)

QUEUE_JOB_RETENTION = timedelta(days=14)
SCRAPE_RUN_RETENTION = timedelta(days=30)

# ``aborting`` is absent on purpose: that job is still running.
_FINAL_JOB_STATUSES = ["succeeded", "failed", "cancelled", "aborted"]

# Each batch is its own transaction, so row locks last a fraction of a second,
# and the pause lets the worker and the site in between batches.
_JOB_BATCH = 1_000
_SCRAPE_RUN_BATCH = 5_000
_PAUSE_S = 0.1
# Longest one run may hold a bulk-lane slot. A backlog drains over several runs.
_RUN_BUDGET_S = 60.0
_STATEMENT_TIMEOUT_MS = 30_000

# Same shape as ``scripts.shared.utils.get_iso_timestamp``: ``started_at`` is
# TEXT, so the cutoff has to compare as text.
_ISO_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"

_JOB_PAGE_SQL = """
SELECT j.id, j.status::text AS status, e.first_at, e.last_at
FROM (
    SELECT id, status FROM procrastinate_jobs WHERE id > %s ORDER BY id LIMIT %s
) j
CROSS JOIN LATERAL (
    SELECT min(at) AS first_at, max(at) AS last_at
    FROM procrastinate_events WHERE job_id = j.id
) e
ORDER BY j.id
"""

# The status is checked again here: a job retried by hand since the page was read
# must survive.
_DELETE_JOBS_SQL = (
    "DELETE FROM procrastinate_jobs WHERE id = ANY(%s) AND status::text = ANY(%s)"
)

# One index probe per company. ``SELECT DISTINCT`` would read the whole index.
_COMPANIES_SQL = """
WITH RECURSIVE c AS (
    (SELECT company FROM scrape_runs ORDER BY company LIMIT 1)
    UNION ALL
    SELECT (SELECT s.company FROM scrape_runs s
            WHERE s.company > c.company ORDER BY s.company LIMIT 1)
    FROM c WHERE c.company IS NOT NULL
)
SELECT company FROM c WHERE company IS NOT NULL
"""

_DELETE_SCRAPE_RUNS_SQL = """
DELETE FROM scrape_runs WHERE run_id IN (
    SELECT run_id FROM scrape_runs
    WHERE company = %s AND started_at < %s ORDER BY started_at LIMIT %s
)
"""

# Runs the next batch on the cursor and yields how many rows it deleted.
_Batches = Callable[[Any, datetime], Iterator[int]]


def _queue_job_batches(cur: Any, now: datetime) -> Iterator[int]:
    """Walk jobs oldest first. Ids follow creation order, so the first job created
    after the cutoff ends the walk."""
    cutoff = now - QUEUE_JOB_RETENTION
    after = 0
    while True:
        cur.execute(_JOB_PAGE_SQL, (after, _JOB_BATCH))
        page = cur.fetchall()
        if not page:
            return
        # A job with no events has no known age, so it stays.
        old = [
            row["id"]
            for row in page
            if row["status"] in _FINAL_JOB_STATUSES
            and row["last_at"] is not None
            and row["last_at"] < cutoff
        ]
        if old:
            cur.execute(_DELETE_JOBS_SQL, (old, _FINAL_JOB_STATUSES))
            yield cur.rowcount
        if any(r["first_at"] is not None and r["first_at"] >= cutoff for r in page):
            return
        after = page[-1]["id"]


def _scrape_run_batches(cur: Any, now: datetime) -> Iterator[int]:
    cutoff = (now - SCRAPE_RUN_RETENTION).strftime(_ISO_FORMAT)
    cur.execute(_COMPANIES_SQL)
    for company in [row["company"] for row in cur.fetchall()]:
        while True:
            cur.execute(_DELETE_SCRAPE_RUNS_SQL, (company, cutoff, _SCRAPE_RUN_BATCH))
            deleted = cur.rowcount
            if deleted:
                yield deleted
            if deleted < _SCRAPE_RUN_BATCH:
                break


def _prune_sync(
    database_url: str, batches: _Batches, stop: threading.Event
) -> tuple[int, bool]:
    """Commit batch by batch until done, out of time, or told to stop.

    Returns (rows deleted, whether nothing old is left).
    """
    conn: Connection = db.get_connection(
        database_url,
        application_name="task_prune_run_logs",
        statement_timeout_ms=_STATEMENT_TIMEOUT_MS,
    )
    deadline = time.monotonic() + _RUN_BUDGET_S
    deleted = 0
    try:
        # A failure needs no rollback here: closing the connection does it.
        with conn.cursor() as cur:
            for count in batches(cur, datetime.now(timezone.utc)):
                conn.commit()
                deleted += count
                if stop.wait(_PAUSE_S) or time.monotonic() >= deadline:
                    return deleted, False
        return deleted, True
    finally:
        conn.close()


async def _prune(what: str, batches: _Batches) -> int:
    stop = threading.Event()
    try:
        deleted, finished = await asyncio.to_thread(
            _prune_sync, settings.database_url, batches, stop
        )
    finally:
        # Cancelling the await does not stop the thread. This does, after the
        # batch it is on, so a deploy is not held up.
        stop.set()
    logger.info(
        "prune_run_logs: deleted %d old %s%s",
        deleted,
        what,
        "" if finished else " (more left for the next run)",
    )
    return deleted


# Both ride the ``heartbeat`` queue, like ``cleanup_heartbeats``: bulk lane, one
# slot, nobody waiting. The minutes sit between the */30 fan-outs and the */15
# custom claims.
#
# ``queueing_lock`` and NOT ``lock``, for the reason spelled out in
# ``enrich_pending``: a deploy mid-run leaves the job 'doing' forever, and that
# would block every later run that shares its ``lock``.
@procrastinate_app.periodic(cron="20 * * * *", periodic_id="prune_queue_jobs")
@procrastinate_app.task(
    queue="heartbeat", name="prune_queue_jobs", queueing_lock="prune_queue_jobs"
)
async def prune_queue_jobs(timestamp: int) -> int:
    """Delete finished queue jobs past ``QUEUE_JOB_RETENTION``, with their events."""
    return await _prune("queue jobs", _queue_job_batches)


@procrastinate_app.periodic(cron="50 * * * *", periodic_id="prune_scrape_runs")
@procrastinate_app.task(
    queue="heartbeat", name="prune_scrape_runs", queueing_lock="prune_scrape_runs"
)
async def prune_scrape_runs(timestamp: int) -> int:
    """Delete scrape runs past ``SCRAPE_RUN_RETENTION``."""
    return await _prune("scrape runs", _scrape_run_batches)
