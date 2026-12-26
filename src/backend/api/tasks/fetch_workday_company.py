"""Procrastinate task: fetch a single Workday company's postings.

Per-company unit of work for the Workday fan-out cron (see Unit 5).
Fetches the live Workday CXS endpoint for one company, upserts rows into
``job_listings``, advances the consecutive-misses lifecycle, marks jobs
CLOSED once misses exceed ``MISSED_RUN_THRESHOLD``, and records a single
``scrape_runs`` row.

Workday differs from Greenhouse/Ashby/Gem/Lever in that it requires a
per-company JSONB blob (``provider_config``) to construct the URL +
request body. That blob arrives as a third task argument; Procrastinate
serializes it as JSON over the wire and we re-validate the required keys
at the task boundary so a malformed row produces a clean recorded error
rather than a stack trace.

Concurrency model
-----------------
Identical to ``fetch_lever_company``: the task is async; helpers in
:mod:`scripts.shared.database` are sync psycopg2. We acquire a fresh
sync connection per task (separate from the FastAPI request pool) and
wrap calls in ``asyncio.to_thread``. Worker concurrency=5 means at most
5 brief blocked event-loop slices.

Safety guard
------------
Before any destructive write, the run is checked by the ONE shared helper
``scripts.shared.incremental.evaluate_safety_guard`` — never a local copy
of the arithmetic (it used to be duplicated inline in all six ATS leaf
tasks and drifted). Two rules, both keyed off the count of currently-OPEN
rows for this company:

  (a) ``jobs_seen < 0.10 * active``                     -> "empty_scrape"
  (b) ``jobs_seen < SCRAPER_GUARD_MIN_RATIO (0.85) * active`` AND
      ``(active - jobs_seen) >= SCRAPER_GUARD_MIN_ABS_DROP (15)``
                                                        -> "partial_scrape"

Either reason records the run with ``error_count=1`` and
``skipped_update=True`` and returns immediately — note that this skips the
upsert too, so a tripped run performs NO writes to ``job_listings`` at all
(no ingestion, no ``last_seen_at`` refresh, no misses, no closures).

Rule (b) was added because the 0.10-only guard let six of Apple's seven
21-day truncations execute the close phase against partial data. Rule (b)
also carries a bounded auto-release, which is why the call goes through
``resolve_safety_guard`` rather than ``evaluate_safety_guard``: after N
consecutive ``partial_scrape`` skips the company is presumed to have
genuinely shrunk and one run is let through to reconcile. See the
calibration notes in ``scripts/shared/incremental.py``.

Reads at the page cap
---------------------
A board with 2,000 or more jobs can't be read in full (``evidence.cap_hit``),
so a job missing from that read may still be live. Such a run stores what it
read, but counts no misses and closes nothing. It also ignores guard rule (b):
stale OPEN rows pile up while a board stays over the cap, and that rule would
take them for a truncated read and block new jobs. Once a full read is possible
again, the guard's auto-release and the normal miss count close the stale rows.

Blocked reads
-------------
When Cloudflare refuses a page for good (``WorkdayBlockedError``), the run stores
the jobs from the pages before it, then fails with that same error. It closes
nothing, counts no misses, skips the guard and asks Workday for nothing more.
Its ``scrape_runs`` row keeps ``jobs_seen=0`` and ``new_jobs=0``, because the
guard's release count and the health watch know a failed fetch by that. The
number stored is only in the log. ``scan_unnormalized`` tags the new jobs.

Jobs in several places
----------------------
The list says only ``"3 Locations"`` for these, so their places come from one
extra read of the job's own page. ``_keep_stored_locations`` picks the few jobs
that need it, and the rest keep their stored location. The reads run after the
main work has committed and are best effort: a job whose read fails keeps its
stored location, or none if it is new or reopened, and is read again on the
next run.

Bookkeeping
-----------
``record_scrape_run`` writes one row with start + complete already
populated. Wrapped in ``finally`` so a fetch failure still produces a
row. The nested-try shape mirrors fetch_lever_company verbatim — the
fallback connection acquire on bookkeeping failure was added in the
Greenhouse PR Pass 2 review and reproduces here.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Sequence
from typing import Set

import httpx
import psycopg2
from procrastinate import RetryStrategy
from procrastinate import exceptions as procrastinate_exceptions
from procrastinate.jobs import Job
from procrastinate.retry import RetryDecision

from scripts.shared import database as db
from scripts.shared.incremental import (
    GuardDecision,
    GuardReason,
    SAFETY_GUARD_RATIO,
    SCRAPER_GUARD_MIN_ABS_DROP,
    SCRAPER_GUARD_MIN_RATIO,
    resolve_safety_guard,
)
from scripts.shared.models import JobListing, ScrapeRun
from scripts.shared.utils import get_iso_timestamp

from ..config import settings
from ..services.workday_client import (
    SOURCE_ID,
    WorkdayBlockedError,
    WorkdayRateLimitedError,
    _validate_provider_config,
    fetch_jobs_with_meta,
    read_locations,
    transform_to_job_listings,
    workday_http_client,
)
from .normalize_location import normalize_location, tagging_priority
from .procrastinate_app import procrastinate_app

logger = logging.getLogger(__name__)


# Per-task wall-clock cap. Prod runs for the biggest tenants (~80-100 pages)
# already took 111-120s against the old 120s cap, so 600s. That is still well
# inside the 30-min tick, so a long run can't collide with the next one, and
# the per-company queueing lock covers it anyway. Hitting this raises
# asyncio.TimeoutError, which is NOT re-run (see _NoRetryOnRateLimit). Tests
# monkeypatch this to a low value to exercise the timeout path.
_TASK_TIMEOUT_S: float = 600.0


class _NoRetryOnRateLimit(RetryStrategy):
    """Same as the stock strategy, except a 429 or a timeout is never re-run.

    The client already retried the 429 in place and put the pod on cooldown.
    Re-running the task within seconds (exponential_wait=2) only adds load to
    a limiter that is already tripped — it was the retry storm behind the
    all-16-companies-429 incident. The next 30-min fan-out tick retries.

    Covers ``WorkdayBlockedError`` (a Cloudflare challenge) too, as a
    subclass: the client already retried it in place within its budget.

    A timeout (``_TASK_TIMEOUT_S``) is not re-run either: each re-run is a
    full re-scrape, and one that just ran out of time will likely do so
    again. The next tick is the retry.
    """

    def get_retry_decision(
        self, *, exception: BaseException, job: Job
    ) -> RetryDecision | None:
        if isinstance(exception, (WorkdayRateLimitedError, asyncio.TimeoutError)):
            return None
        return super().get_retry_decision(exception=exception, job=job)


def _keep_stored_locations(
    conn: psycopg2.extensions.connection, jobs: list[JobListing]
) -> list[JobListing]:
    """Give multi-place jobs their stored location; return the ones to read.

    The upsert overwrites ``location``, and the list never has it for these
    jobs, so without this every run would erase what an earlier read found.
    Edits ``jobs`` in place.

    A job is read when it is new or reopened, when its last read failed, or when
    the list's count changed since ("Austin" or "2 Locations" is now "3
    Locations"). After a changed count it keeps the old location with the old
    ``locations_text`` until a read succeeds, so the next run sees the difference
    and tries again. A reopened job does not keep its old location: it may have
    come back in other places with the same count.

    Open rows from before these reads existed have neither a location nor a
    ``locations_text``. They are left as they are. To fill them in, set any
    ``locations_text`` in their ``details`` and the next runs will read them.
    """
    multi_place = [
        j for j in jobs if j.location is None and j.details.get("locations_text")
    ]
    if not multi_place:
        return []
    stored = db.get_stored_locations(conn, SOURCE_ID, [j.id for j in multi_place])
    to_read: list[JobListing] = []
    for job in multi_place:
        row = stored.get(job.id)
        if row is None or row["status"] != "OPEN":
            to_read.append(job)
            continue
        if row["location"] is None and row["locations_text"] is None:
            del job.details["locations_text"]
            continue
        if (
            row["location"] is None
            or row["locations_text"] != job.details["locations_text"]
        ):
            to_read.append(job.model_copy(deep=True))
        job.location = row["location"]
        job.details["locations_text"] = row["locations_text"]
    return to_read


async def _read_and_store_locations(
    conn: psycopg2.extensions.connection,
    provider_config: dict,
    jobs: list[JobListing],
) -> int:
    """Read ``jobs``' own pages and store the places found. Returns how many."""
    # Don't sit in an open transaction while we wait on the network.
    await asyncio.to_thread(conn.commit)
    async with workday_http_client() as http:
        found = await read_locations(provider_config, jobs, http)
    located = [
        job.model_copy(update={"location": found[job.id]})
        for job in jobs
        if job.id in found
    ]
    await asyncio.to_thread(db.upsert_jobs_batch, conn, located)
    return len(located)


def _store_blocked_read(
    conn: psycopg2.extensions.connection,
    company_id: str,
    provider_config: dict,
    postings: Sequence[dict],
) -> int:
    """Store what a blocked read got. Returns how many jobs.

    The jobs ``_keep_stored_locations`` wants read are left for the next full
    read: a blocked run must not ask Workday for more.
    """
    jobs = transform_to_job_listings(company_id, list(postings), provider_config)
    _keep_stored_locations(conn, jobs)
    return db.upsert_jobs_batch(conn, jobs)


@procrastinate_app.task(
    queue="workday_fetch",
    name="fetch_workday_company",
    retry=_NoRetryOnRateLimit(max_attempts=5, exponential_wait=2),
)
async def fetch_workday_company(
    company_id: str,
    board_token: str,
    provider_config: dict,
) -> None:
    """Fetch one Workday company, upsert jobs, advance lifecycle.

    ``provider_config`` is the JSONB blob from ``companies.provider_config``.
    Procrastinate serializes the dict to JSON over the wire; we re-validate
    required keys here so a malformed row records a clean error instead
    of producing a half-baked POST URL.

    Procrastinate retries on any unhandled exception per RetryStrategy;
    the safety-guard and missing-provider-keys paths return normally so
    they don't consume retries on what is fundamentally data-driven
    (not transient).

    ``board_token`` is accepted for API symmetry with the other
    per-company fetch tasks (greenhouse/ashby/gem/lever) — it's a no-op
    for Workday because the per-row identifier lives in `provider_config`,
    but the fan-out passes all three so the trigger-endpoint code can
    share the lookup shape across providers.
    """
    run_id = str(uuid.uuid4())
    started_at = get_iso_timestamp()
    jobs_seen = 0
    new_jobs_count = 0
    closed_jobs_count = 0
    details_fetched = 0
    error_count = 0
    skipped_update = False
    guard_reason: GuardReason | None = None
    new_ids: Set[str] = set()
    unread_jobs: list[JobListing] = []
    scrape_error: BaseException | None = None

    # Acquire a sync psycopg2 connection in a thread. libpq connect_timeout=10
    # (set by augment_db_url in scripts/shared/database.py) bounds the
    # handshake; no shield — task-level cancellation (Procrastinate shutdown /
    # SIGTERM) must propagate so the worker slot frees cleanly. The wait_for
    # below wraps `_work()` only; this acquire runs to completion first.
    conn = await asyncio.to_thread(
        db.get_connection,
        settings.database_url,
        application_name="task_fetch_workday",
        statement_timeout_ms=60_000,
    )
    try:
        try:
            async def _work() -> None:
                nonlocal jobs_seen, new_jobs_count, closed_jobs_count, error_count
                nonlocal new_ids, skipped_update, guard_reason, unread_jobs

                # Validate provider_config BEFORE doing any IO so a bad row
                # doesn't waste an HTTP round-trip. ValueError lands in the
                # narrow except below and is recorded as a failed run.
                _validate_provider_config(provider_config)

                # Not a plain AsyncClient: Cloudflare challenges Python's
                # stock TLS fingerprint; see workday_http_client.
                async with workday_http_client() as http:
                    raw_jobs, evidence = await fetch_jobs_with_meta(
                        provider_config, http
                    )
                jobs = transform_to_job_listings(
                    company_id, raw_jobs, provider_config,
                )
                jobs_seen = len(jobs)

                active_count = await asyncio.to_thread(
                    db.count_active_jobs, conn, SOURCE_ID, company_id
                )

                # resolve_ (not evaluate_) so the bounded auto-release is in
                # play: it reads the company's recent scrape_runs history ONLY
                # when rule (b) would otherwise trip, so the healthy path pays
                # nothing. to_thread because the helper is sync psycopg2, like
                # every other db call in this task.
                decision = await asyncio.to_thread(
                    resolve_safety_guard, conn, company_id, jobs_seen, active_count
                )
                # See "Reads at the page cap" in the module docstring.
                if evidence.cap_hit and decision.reason == "partial_scrape":
                    decision = GuardDecision(reason=None)
                guard_reason = decision.reason
                if guard_reason is not None:
                    # ERROR (not WARNING): Railway routes by Python level —
                    # see _configure_logging in main.py. A persistently-
                    # tripping safety guard would otherwise be invisible in
                    # @level:error filters.
                    logger.error(
                        "SAFETY GUARD (%s) for %s: returned %d jobs but %d "
                        "active in DB (empty<%.0f%%, partial<%.0f%% with "
                        "drop>=%d). Skipping update/close phases.",
                        guard_reason, company_id, jobs_seen, active_count,
                        SAFETY_GUARD_RATIO * 100, SCRAPER_GUARD_MIN_RATIO * 100,
                        SCRAPER_GUARD_MIN_ABS_DROP,
                    )
                    error_count = 1
                    skipped_update = True
                    return

                timestamp = get_iso_timestamp()
                seen_ids: Set[str] = {j.id for j in jobs}

                pre_upsert_active = await asyncio.to_thread(
                    db.get_active_job_ids, conn, SOURCE_ID, company_id
                )

                # =================================================================
                # Per-step auto-commit + retry idempotency (load-bearing comment).
                #
                # Each helper below opens its own transaction and commits internally.
                # A mid-task failure (worker crash, Procrastinate kill, etc.) can
                # leave the DB partially-applied, and the RetryStrategy re-runs
                # the whole handler. The order below makes that safe:
                #
                #   1. upsert_jobs_batch       -- INSERT ... ON CONFLICT DO UPDATE.
                #                                 Idempotent: same input → same row state.
                #   2. update_last_seen        -- Sets last_seen_at AND resets
                #                                 consecutive_misses=0 for any id we
                #                                 saw in *this* run. Wipes any spurious
                #                                 increments from a prior partial run
                #                                 for any job still on the board.
                #   3. increment_consecutive_misses -- Only for ids active before
                #                                 this fetch and NOT in seen_ids. If
                #                                 a previous retry already incremented
                #                                 them and the job is still missing,
                #                                 the increment is correct (missed both
                #                                 runs). If the job came back, step 2
                #                                 reset the counter.
                #   4. mark_jobs_closed        -- Idempotent (status='CLOSED' terminal).
                #
                # Do NOT reorder these without re-doing the analysis. Mirrors
                # fetch_ashby_company / fetch_lever_company verbatim.
                # =================================================================

                unread_jobs = await asyncio.to_thread(
                    _keep_stored_locations, conn, jobs
                )
                if jobs:
                    await asyncio.to_thread(db.upsert_jobs_batch, conn, jobs)

                if seen_ids:
                    await asyncio.to_thread(
                        db.update_last_seen, conn, SOURCE_ID, list(seen_ids), timestamp,
                    )

                new_ids = seen_ids - pre_upsert_active
                new_jobs_count = len(new_ids)

                post_upsert_active = await asyncio.to_thread(
                    db.get_active_job_ids, conn, SOURCE_ID, company_id
                )
                missing_ids = post_upsert_active - seen_ids

                # A job past the cap is unread, not gone.
                if missing_ids and evidence.cap_hit:
                    logger.warning(
                        "%s: read hit the page cap (%d jobs); not counting %d "
                        "missing job(s) this run",
                        company_id, jobs_seen, len(missing_ids),
                    )
                    missing_ids = set()

                if missing_ids:
                    await asyncio.to_thread(
                        db.increment_consecutive_misses,
                        conn, SOURCE_ID, list(missing_ids),
                    )
                    to_close = await asyncio.to_thread(
                        db.get_jobs_exceeding_miss_threshold,
                        conn,
                        SOURCE_ID,
                        list(missing_ids),
                        # decision.miss_threshold, NOT MISSED_RUN_THRESHOLD:
                        # an auto-released run closes one miss later, which is
                        # what makes "a single released run cannot close
                        # anything" provable rather than hopeful.
                        decision.miss_threshold,
                    )
                    if to_close:
                        await asyncio.to_thread(
                            db.mark_jobs_closed,
                            conn, SOURCE_ID, list(to_close), timestamp,
                        )
                        closed_jobs_count = len(to_close)
                        if decision.released:
                            # Whatever an auto-released run closes, a human
                            # should see. ERROR for the same stderr /
                            # @level:error routing reason as the guard log.
                            logger.error(
                                "AUTO-RELEASED run for %s closed %d job(s) at "
                                "threshold %d (seen=%d active=%d). If the "
                                "scraper is broken rather than the board "
                                "genuinely smaller, fix it — these rows "
                                "reactivate on the next healthy scrape.",
                                company_id, closed_jobs_count,
                                decision.miss_threshold, jobs_seen, active_count,
                            )

                logger.info(
                    "fetch_workday_company %s: seen=%d new=%d closed=%d",
                    company_id, jobs_seen, new_jobs_count, closed_jobs_count,
                )

            try:
                await asyncio.wait_for(_work(), timeout=_TASK_TIMEOUT_S)
            except WorkdayBlockedError as blocked:
                # See "Blocked reads" in the module docstring.
                if blocked.postings:
                    try:
                        stored = await asyncio.to_thread(
                            _store_blocked_read,
                            conn, company_id, provider_config, blocked.postings,
                        )
                        logger.info(
                            "%s: read blocked; stored %d job(s) already read, "
                            "closed none",
                            company_id, stored,
                        )
                    except Exception:
                        # Must not replace the block: the retry rule re-runs any
                        # other error, and each re-run reads the whole board
                        # again through the paid proxy.
                        logger.exception(
                            "%s: could not store a blocked read", company_id
                        )
                raise

            # After _work so slow reads can't cost the run its jobs, and before
            # the defer below so new jobs are tagged with their places.
            if unread_jobs:
                details_fetched = await _read_and_store_locations(
                    conn, provider_config, unread_jobs
                )

            # ===== Unit 6: defer normalize_location for new ids =====
            # new_ids = seen_ids - pre_upsert_active (same set as new_jobs_count).
            # Run AFTER wait_for so deferring isn't charged against
            # _TASK_TIMEOUT_S and only happens when the scrape succeeded (the
            # upsert committed inside _work, so job_listings rows exist).
            # queueing_lock dedups against a defer for the same job already
            # pending (Unit-6 re-run or the Unit-7 safety-net) — AlreadyEnqueued
            # is the expected, swallowed path. Per-id try/except mirrors
            # enqueue_*_fan_out so one transient blip doesn't strand the rest.
            normalize_deferred = 0
            for job_id in new_ids:
                try:
                    await normalize_location.configure(
                        queueing_lock=f"normalize:{job_id}",
                        priority=tagging_priority(len(new_ids)),
                    ).defer_async(job_id=job_id)
                    normalize_deferred += 1
                except procrastinate_exceptions.AlreadyEnqueued:
                    logger.debug(
                        "normalize_location already enqueued for job %s; skipping",
                        job_id,
                    )
                except (
                    procrastinate_exceptions.ConnectorException,
                    psycopg2.Error,
                ):
                    logger.exception(
                        "Failed to defer normalize_location for job %s; "
                        "continuing with remaining new ids",
                        job_id,
                    )
            if new_ids:
                logger.info(
                    "%s: deferred normalize_location for %d/%d new job(s)",
                    company_id, normalize_deferred, len(new_ids),
                )
            # ===== end Unit 6 =====
        except asyncio.TimeoutError as e:
            logger.error(
                "fetch_workday_company exceeded %ss for %s — not re-run; "
                "the next fan-out tick retries",
                _TASK_TIMEOUT_S,
                company_id,
            )
            error_count = 1
            scrape_error = e
        except (httpx.HTTPError, ValueError, psycopg2.Error) as e:
            # Narrow on purpose: programmer errors (AttributeError, TypeError,
            # NameError, etc.) should propagate so Procrastinate marks the
            # task failed immediately rather than burning all 5 retries on a
            # deterministic bug. ValueError covers both `_validate_provider_config`
            # rejecting a bad row AND the client's response-shape guards.
            logger.error(
                "fetch_workday_company failed for %s: %s",
                company_id, e, exc_info=True,
            )
            error_count = 1
            scrape_error = e
    finally:
        run_record = ScrapeRun(
            run_id=run_id,
            company=company_id,
            started_at=started_at,
            completed_at=get_iso_timestamp(),
            mode="full",
            jobs_seen=jobs_seen,
            new_jobs=new_jobs_count,
            closed_jobs=closed_jobs_count,
            details_fetched=details_fetched,
            error_count=error_count,
            skipped_update=skipped_update,
            guard_reason=guard_reason,
        )
        try:
            await asyncio.to_thread(db.record_scrape_run, conn, run_record)
        except Exception:
            logger.exception(
                "Failed to record scrape run %s on primary connection; "
                "retrying on fresh connection",
                run_id,
            )
            try:
                fallback_conn = await asyncio.to_thread(
                    db.get_connection,
                    settings.database_url,
                    application_name="task_fetch_workday_fallback",
                    statement_timeout_ms=60_000,
                )
                try:
                    await asyncio.to_thread(
                        db.record_scrape_run, fallback_conn, run_record,
                    )
                finally:
                    try:
                        await asyncio.to_thread(fallback_conn.close)
                    except Exception:
                        # ERROR: a leaked fallback connection won't show
                        # in pool metrics. @level:error so it's visible.
                        logger.error(
                            "Fallback record_scrape_run connection close "
                            "failed for %s (potential connection leak)",
                            run_id,
                            exc_info=True,
                        )
            except Exception:
                logger.exception(
                    "Fallback record_scrape_run also failed for %s",
                    run_id,
                )

        try:
            await asyncio.to_thread(conn.close)
        except Exception:
            # ERROR (not WARNING): leaked task connections are direct
            # (not pooled) and need @level:error visibility.
            logger.error(
                "Error closing task connection (potential connection leak)",
                exc_info=True,
            )

    if scrape_error is not None:
        raise scrape_error
