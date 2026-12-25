"""Procrastinate periodic task: the daily email digest at 5pm America/Chicago (PLAN §3).

Procrastinate 2.x cron is UTC-only, and 5pm in Chicago is 22:00 UTC under CDT
and 23:00 UTC under CST. So the task is scheduled at both, ``0 22,23 * * *``,
and ``services.email_digest_service.run_scheduled_digest`` acts only on the tick
whose scheduled time is 17:00 in Chicago: exactly one real run a day, across
daylight saving, with nothing to change twice a year.

ONE RUN A DAY. The run claims that day's ``email_digest_runs`` row before it
sends anything, so a retry or an admin run-now on the same day sends nothing,
even while the first run is still sending. ``queueing_lock`` only keeps a second
job from waiting in the queue.

Deliberately NO Procrastinate ``lock``. Nothing in this app recovers a job whose
worker was killed mid-run: it stays 'doing' forever, and a 'doing' job holding a
``lock`` blocks every later job with that lock. One badly timed restart would
silently stop the digest for good. (``enrich_pending`` has none either.)

Rides ``EMAIL_DIGEST_QUEUE`` in the BULK lane (``api.main._BULK_QUEUES``). It
opens its own psycopg2 connection (not the API pool, not Procrastinate's) for
the length of the run, the way the fan-out tasks do.
"""

from __future__ import annotations

import logging
from dataclasses import asdict
from typing import Any

from procrastinate import RetryStrategy
from psycopg2.extensions import connection as Connection

from scripts.shared import database as db

from ..config import settings
from ..services.email_digest_service import run_scheduled_digest
from ..services.email_sender import resend_sender_from_settings
from .procrastinate_app import EMAIL_DIGEST_QUEUE, procrastinate_app

logger = logging.getLogger(__name__)

# UTC hours that can be 17:00 in Chicago (CDT: 22, CST: 23).
EMAIL_DIGEST_CRON = "0 22,23 * * *"
EMAIL_DIGEST_QUEUEING_LOCK = "email_digest"

# One statement past this is broken; the run's own queries are small.
_STATEMENT_TIMEOUT_MS = 60_000


def _connect() -> Connection:
    return db.get_connection(
        settings.database_url,
        application_name="task_email_digest",
        statement_timeout_ms=_STATEMENT_TIMEOUT_MS,
    )


@procrastinate_app.periodic(cron=EMAIL_DIGEST_CRON, periodic_id="email_digest_daily")
@procrastinate_app.task(
    queue=EMAIL_DIGEST_QUEUE,
    name="send_email_digest",
    queueing_lock=EMAIL_DIGEST_QUEUEING_LOCK,
    # A transient DB blip before the day's run row is claimed would otherwise
    # lose the whole day. Retrying is always safe: once the row is claimed, a
    # retry finds it and does nothing.
    retry=RetryStrategy(max_attempts=3, exponential_wait=2),
)
async def send_email_digest(timestamp: int) -> dict[str, Any] | None:
    """Run today's digest if this tick is 5pm in Chicago; otherwise do nothing."""
    result = await run_scheduled_digest(
        timestamp,
        connect=_connect,
        sender=resend_sender_from_settings(),
    )
    if result is None:
        return None
    summary = asdict(result)
    summary["run_date"] = result.run_date.isoformat()
    return summary
