"""Worker heartbeat: a side-effect-only periodic task whose body is one
INSERT into ``worker_heartbeats`` and whose freshness proves the
Procrastinate scheduler + worker pair is still alive.

Why a heartbeat at all when /health/worker already reads
``procrastinate_events``? Two reasons — both about narrowing the failure
class the freshness probe can detect:

1. **Independent write path.** ``_insert_heartbeat_sync`` opens a fresh
   psycopg2 connection (NOT through Procrastinate's connector pool) before
   writing the row. The heartbeat IS still a Procrastinate task, so its
   dequeue path shares the same connector — meaning a fully-dead connector
   stops both streams. But a connector that can still dequeue jobs while
   its event-write trigger is broken (e.g. trigger disabled, schema
   corruption, role permissions drift on ``procrastinate_events``) will
   keep producing healthy heartbeat rows. That's the case this layer
   exists for — and the only case where heartbeat freshness disagrees
   with event freshness in a useful direction.
2. **Independent table.** A future Procrastinate upgrade that renames
   or reshapes ``procrastinate_events`` can't break the probe.

Fires every 5 minutes. The companion cleanup task (``cleanup_heartbeats``)
prunes rows older than 24 hours so the table stays tiny.
"""

from __future__ import annotations

import asyncio
import logging

import psycopg2
from psycopg2.extensions import connection as Connection

from scripts.shared import database as db

from ..config import settings
from .procrastinate_app import procrastinate_app

logger = logging.getLogger(__name__)

# Lane tags written into `worker_heartbeats.lane`. One per Procrastinate worker
# started by `api.main`'s lifespan. A lane's heartbeat task rides that lane's
# OWN queue, so a fresh row is proof that THAT worker is dequeuing — not merely
# that some worker somewhere is alive.
LANE_BULK = "bulk"
LANE_INTERACTIVE = "interactive"


def _insert_heartbeat_sync(database_url: str, lane: str = LANE_BULK) -> None:
    """Open a fresh sync psycopg2 conn, INSERT one heartbeat row, close.

    Uses path-specific application_name so connection leaks here can be
    attributed in pg_stat_activity. statement_timeout=10s — heartbeat
    write should be instant; a hang here is itself a hang signal.

    ``lane`` tags the row with the worker that wrote it. The row is only ever
    written by the task that ran ON that lane's queue, so its presence proves
    that specific worker is still dequeuing.
    """
    conn: Connection = db.get_connection(
        database_url,
        application_name="task_heartbeat",
        statement_timeout_ms=10_000,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO worker_heartbeats (at, lane) VALUES (now(), %s)",
                (lane,),
            )
        conn.commit()
    except Exception:
        # End the aborted transaction explicitly so close() doesn't have
        # to handle TRANSACTION_STATUS_INERROR cleanup, and so the
        # original exception isn't masked by a close-time error.
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            conn.close()
        except Exception:
            logger.error(
                "task_heartbeat connection close failed", exc_info=True
            )


def _cleanup_heartbeats_sync(database_url: str) -> int:
    """DELETE worker_heartbeats rows older than 24 hours. Returns row count."""
    conn: Connection = db.get_connection(
        database_url,
        application_name="task_heartbeat_cleanup",
        statement_timeout_ms=30_000,
    )
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM worker_heartbeats WHERE at < now() - interval '24 hours'"
            )
            deleted = cur.rowcount
        conn.commit()
        return int(deleted)
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        try:
            conn.close()
        except Exception:
            logger.error(
                "task_heartbeat_cleanup connection close failed", exc_info=True
            )


# priority=9 (well above everything else here: labelling and a small board's
# location tagging have 1, the fetches and the rest the default 0): the worker
# fetches jobs `ORDER BY priority DESC, id ASC`, so without this the heartbeat —
# which is deferred with a higher id than the per-company fetches a fan-out just
# enqueued — would queue BEHIND the entire fetch backlog and go stale under
# load, even on a perfectly healthy worker. That stale-under-load
# window is exactly what worker_watchdog reads to decide a worker is wedged, so
# a starved heartbeat would risk a false-positive restart during a heavy drain
# (e.g. right after recovering from an outage). Jumping the one sub-second
# heartbeat ahead of fetches every 5 min keeps the liveness signal honest at
# negligible cost to fetch throughput. See the 2026-08-29 incident doc.
@procrastinate_app.periodic(cron="*/5 * * * *", periodic_id="heartbeat")
@procrastinate_app.task(queue="heartbeat", name="worker_heartbeat", priority=9)
async def worker_heartbeat(timestamp: int) -> None:
    """Insert one ``lane='bulk'`` row into ``worker_heartbeats``. No retries —
    if a tick misses (connector blip, etc.) the next */5 tick will catch up; a
    persistent freshness gap is what /health/worker is supposed to detect.
    """
    try:
        # Positional-arg-free on purpose: LANE_BULK is `_insert_heartbeat_sync`'s
        # default, so this call is byte-identical to the pre-lane one.
        await asyncio.to_thread(_insert_heartbeat_sync, settings.database_url)
    except (psycopg2.Error, OSError) as e:
        # Narrow: programmer errors must propagate so Procrastinate marks
        # the task failed. We log instead of re-raise on DB/network errors
        # because the heartbeat is the canary — a noisy stack trace every
        # 5 minutes would drown out real worker errors.
        logger.error("worker_heartbeat insert failed: %s", e, exc_info=True)


@procrastinate_app.periodic(cron="*/5 * * * *", periodic_id="interactive_heartbeat")
@procrastinate_app.task(queue="interactive_heartbeat", name="interactive_worker_heartbeat")
async def interactive_worker_heartbeat(timestamp: int) -> None:
    """The same tick, for the RESERVED INTERACTIVE LANE.

    A separate task on a separate queue, not a parameter on the bulk one, and
    that is the entire point: this row can only be written by a worker that
    drains ``interactive_heartbeat``. If the interactive worker dies, the bulk
    worker's periodic deferrer still defers this job (Procrastinate's deferrer
    walks the whole app registry, not just its own queues) — it simply piles up
    unexecuted, the lane's freshness gap grows, and /health/worker goes 503.

    Without this, a dead interactive lane would be completely invisible: the
    bulk worker would keep the single old heartbeat stream fresh and the probe
    would report a healthy worker while nobody's pasted URL ever got discovered.
    """
    try:
        await asyncio.to_thread(
            _insert_heartbeat_sync, settings.database_url, LANE_INTERACTIVE
        )
    except (psycopg2.Error, OSError) as e:
        logger.error(
            "interactive_worker_heartbeat insert failed: %s", e, exc_info=True
        )


@procrastinate_app.periodic(cron="17 */6 * * *", periodic_id="heartbeat_cleanup")
@procrastinate_app.task(queue="heartbeat", name="cleanup_heartbeats")
async def cleanup_heartbeats(timestamp: int) -> int:
    """Prune worker_heartbeats rows older than 24h. Returns count deleted.

    Fires every 6 hours at :17 past to avoid colliding with the */5 ticks
    or the */30 fan-outs. With heartbeats inserted every 5 minutes
    (~288/day), each cleanup removes ~72 rows (the 6h window that just
    aged past 24h). Table steady-state stays under ~288 rows — cheap.
    """
    deleted = await asyncio.to_thread(_cleanup_heartbeats_sync, settings.database_url)
    logger.info("cleanup_heartbeats: pruned %d rows older than 24h", deleted)
    return deleted
