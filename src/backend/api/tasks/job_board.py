"""Fetch a company's public job board and store it: the one path Greenhouse,
Ashby, Lever and Gem share. Each board's own file supplies a ``JobBoard`` and
registers its two Procrastinate tasks.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any, NamedTuple

import httpx
import psycopg2
from procrastinate import RetryStrategy
from procrastinate import exceptions as procrastinate_exceptions
from procrastinate.tasks import Task
from psycopg2.extensions import connection as Connection

from scripts.shared import database as db
from scripts.shared.incremental import (
    SAFETY_GUARD_RATIO,
    SCRAPER_GUARD_MIN_ABS_DROP,
    SCRAPER_GUARD_MIN_RATIO,
    GuardDecision,
    resolve_safety_guard,
)
from scripts.shared.models import JobListing, ScrapeRun
from scripts.shared.utils import get_iso_timestamp

from ..config import settings
from .normalize_location import normalize_location

FETCH_RETRY = RetryStrategy(max_attempts=5, exponential_wait=2)
FAN_OUT_RETRY = RetryStrategy(max_attempts=3, exponential_wait=2)
FAN_OUT_CRON = "*/30 * * * *"

_TASK_TIMEOUT_S: float = 120.0


class JobBoard(NamedTuple):
    name: str
    source_id: str
    fetch_jobs: Callable[[str, httpx.AsyncClient], Awaitable[list[dict[str, Any]]]]
    transform: Callable[[str, list[dict[str, Any]]], list[JobListing]]


async def fetch_board(board: JobBoard, company_id: str, board_token: str) -> None:
    """Fetch one company's board, store it and record the run.

    A tripped safety guard returns normally, so it uses up no retries.
    """
    logger = logging.getLogger(f"{__package__}.fetch_{board.name}_company")
    run = ScrapeRun(
        run_id=str(uuid.uuid4()),
        company=company_id,
        started_at=get_iso_timestamp(),
        mode="full",
    )
    conn = await _connect(f"task_fetch_{board.name}")
    try:
        new_ids = await asyncio.wait_for(
            _scrape(board, company_id, board_token, conn, run, logger),
            timeout=_TASK_TIMEOUT_S,
        )
        await _defer_location_tagging(company_id, new_ids, logger)
    except asyncio.TimeoutError:
        logger.error(
            "fetch_%s_company exceeded %ss for %s — Procrastinate will retry",
            board.name, _TASK_TIMEOUT_S, company_id,
        )
        run.error_count = 1
        raise
    except (httpx.HTTPError, ValueError, psycopg2.Error) as e:
        logger.error(
            "fetch_%s_company failed for %s: %s",
            board.name, company_id, e, exc_info=True,
        )
        run.error_count = 1
        raise
    finally:
        await _record_run(run, conn, f"task_fetch_{board.name}_fallback", logger)
        await _close(conn, logger, "Error closing task connection (potential connection leak)")


async def _scrape(
    board: JobBoard,
    company_id: str,
    board_token: str,
    conn: Connection,
    run: ScrapeRun,
    logger: logging.Logger,
) -> set[str]:
    """Read the board, check the result, store it and return the new ids.

    Fills in ``run`` as it goes, so a timeout still records the counts reached.
    """
    async with httpx.AsyncClient() as http:
        raw_jobs = await board.fetch_jobs(board_token, http)
    jobs = board.transform(company_id, raw_jobs)
    run.jobs_seen = len(jobs)

    active_count = await asyncio.to_thread(
        db.count_active_jobs, conn, board.source_id, company_id
    )
    decision = await _check_guard(company_id, active_count, conn, run, logger)
    if decision.reason is not None:
        return set()

    new_ids = await _store(
        board.source_id, company_id, jobs, decision.miss_threshold, conn, run
    )
    if decision.released and run.closed_jobs:
        logger.error(
            "AUTO-RELEASED run for %s closed %d job(s) at "
            "threshold %d (seen=%d active=%d). If the "
            "scraper is broken rather than the board "
            "genuinely smaller, fix it — these rows "
            "reactivate on the next healthy scrape.",
            company_id, run.closed_jobs,
            decision.miss_threshold, run.jobs_seen, active_count,
        )
    logger.info(
        "fetch_%s_company %s: seen=%d new=%d closed=%d",
        board.name, company_id, run.jobs_seen, run.new_jobs, run.closed_jobs,
    )
    return new_ids


async def _check_guard(
    company_id: str,
    active_count: int,
    conn: Connection,
    run: ScrapeRun,
    logger: logging.Logger,
) -> GuardDecision:
    """Decide whether the result can be trusted, and mark ``run`` skipped if not."""
    decision = await asyncio.to_thread(
        resolve_safety_guard, conn, company_id, run.jobs_seen, active_count
    )
    run.guard_reason = decision.reason
    if decision.reason is not None:
        run.error_count = 1
        run.skipped_update = True
        logger.error(
            "SAFETY GUARD (%s) for %s: returned %d jobs but %d "
            "active in DB (empty<%.0f%%, partial<%.0f%% with "
            "drop>=%d). Skipping update/close phases.",
            decision.reason, company_id, run.jobs_seen, active_count,
            SAFETY_GUARD_RATIO * 100, SCRAPER_GUARD_MIN_RATIO * 100,
            SCRAPER_GUARD_MIN_ABS_DROP,
        )
    return decision


async def _store(
    source_id: str,
    company_id: str,
    jobs: list[JobListing],
    miss_threshold: int,
    conn: Connection,
    run: ScrapeRun,
) -> set[str]:
    """Upsert what was seen, count a miss for what was not, close repeat misses.

    Each step commits on its own and a retry starts again from the top. Keep the
    order: ``update_last_seen`` zeroes the misses of every job still on the
    board, which undoes what an earlier half-finished run counted.
    """
    timestamp = get_iso_timestamp()
    seen_ids = {job.id for job in jobs}
    active_before = await asyncio.to_thread(
        db.get_active_job_ids, conn, source_id, company_id
    )
    if jobs:
        await asyncio.to_thread(db.upsert_jobs_batch, conn, jobs)
        await asyncio.to_thread(
            db.update_last_seen, conn, source_id, list(seen_ids), timestamp
        )
    new_ids = seen_ids - active_before
    run.new_jobs = len(new_ids)

    active_after = await asyncio.to_thread(
        db.get_active_job_ids, conn, source_id, company_id
    )
    missing_ids = list(active_after - seen_ids)
    if missing_ids:
        await asyncio.to_thread(
            db.increment_consecutive_misses, conn, source_id, missing_ids
        )
        to_close = await asyncio.to_thread(
            db.get_jobs_exceeding_miss_threshold,
            conn, source_id, missing_ids, miss_threshold,
        )
        if to_close:
            await asyncio.to_thread(
                db.mark_jobs_closed, conn, source_id, list(to_close), timestamp
            )
            run.closed_jobs = len(to_close)
    return new_ids


async def _defer_location_tagging(
    company_id: str, new_ids: set[str], logger: logging.Logger
) -> None:
    deferred = 0
    for job_id in new_ids:
        try:
            await normalize_location.configure(
                queueing_lock=f"normalize:{job_id}",
            ).defer_async(job_id=job_id)
            deferred += 1
        except procrastinate_exceptions.AlreadyEnqueued:
            logger.debug(
                "normalize_location already enqueued for job %s; skipping", job_id
            )
        except (procrastinate_exceptions.ConnectorException, psycopg2.Error):
            logger.exception(
                "Failed to defer normalize_location for job %s; "
                "continuing with remaining new ids",
                job_id,
            )
    if new_ids:
        logger.info(
            "%s: deferred normalize_location for %d/%d new job(s)",
            company_id, deferred, len(new_ids),
        )


async def _record_run(
    run: ScrapeRun,
    conn: Connection,
    fallback_application_name: str,
    logger: logging.Logger,
) -> None:
    """Write the ``scrape_runs`` row, on a fresh connection if ``conn`` is broken.

    Never raises, so it cannot hide the error Procrastinate needs for its retry.
    """
    run.completed_at = get_iso_timestamp()
    try:
        await asyncio.to_thread(db.record_scrape_run, conn, run)
        return
    except Exception:
        logger.exception(
            "Failed to record scrape run %s on primary connection; "
            "retrying on fresh connection",
            run.run_id,
        )
    try:
        fallback_conn = await _connect(fallback_application_name)
        try:
            await asyncio.to_thread(db.record_scrape_run, fallback_conn, run)
        finally:
            await _close(
                fallback_conn,
                logger,
                "Fallback record_scrape_run connection close "
                "failed for %s (potential connection leak)",
                run.run_id,
            )
    except Exception:
        logger.exception("Fallback record_scrape_run also failed for %s", run.run_id)


async def queue_companies(
    board: JobBoard, fetch_task: Task[Any, Any, Any], timestamp: int
) -> int:
    """Queue one ``fetch_task`` per enabled company and return how many were queued.

    The per-company queueing lock stops a slow company piling up duplicates.
    """
    logger = logging.getLogger(f"{__package__}.enqueue_{board.name}_fan_out")
    conn = await asyncio.to_thread(db.get_connection, settings.database_url)
    try:
        companies = await asyncio.to_thread(db.list_enabled_companies, conn, board.name)
    finally:
        await _close(conn, logger, "Error closing fan-out connection (potential connection leak)")

    if not companies:
        logger.info(
            "enqueue_%s_fan_out tick %d: no enabled %s companies",
            board.name, timestamp, board.name,
        )
        return 0

    deferred = 0
    failed = 0
    for company in companies:
        company_id = company["id"]
        try:
            await fetch_task.configure(
                queueing_lock=f"{board.name}:{company_id}",
            ).defer_async(company_id=company_id, board_token=company["board_token"])
            deferred += 1
        except procrastinate_exceptions.AlreadyEnqueued:
            logger.info(
                "%s already enqueued for %s; skipping this tick",
                fetch_task.name, company_id,
            )
        except (procrastinate_exceptions.ConnectorException, psycopg2.Error):
            failed += 1
            logger.exception(
                "Failed to defer %s for %s; continuing with remaining companies",
                fetch_task.name, company_id,
            )
    logger.info(
        "enqueue_%s_fan_out tick %d: deferred %d / %d companies (failed=%d)",
        board.name, timestamp, deferred, len(companies), failed,
    )
    return deferred


async def _connect(application_name: str) -> Connection:
    return await asyncio.to_thread(
        db.get_connection,
        settings.database_url,
        application_name=application_name,
        statement_timeout_ms=60_000,
    )


async def _close(
    conn: Connection, logger: logging.Logger, message: str, *args: object
) -> None:
    try:
        await asyncio.to_thread(conn.close)
    except Exception:
        logger.error(message, *args, exc_info=True)
