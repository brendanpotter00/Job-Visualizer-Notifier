"""What the email digest's public links do to the database (PLAN §6).

- :func:`record_email_click`: one ``job_apply_clicks`` row for a click on a job
  link in a digest (``/c/<token>``), attributed to the send and its user.
- :func:`unsubscribe_user`: the unsubscribe link (``/u/<token>``) turns off
  ``users.daily_updates_enabled``, the same setting the "Daily job updates"
  toggle on Recent Jobs reads and writes.

The router (``routers/email.py``) owns tokens, redirects and pages; this module
only reads and writes rows.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import psycopg2
from psycopg2 import errors as pg_errors
from psycopg2.extensions import connection as Connection

logger = logging.getLogger(__name__)

# A click this soon after the send is a mail server's link scanner, not a reader
# (PLAN §6): nobody opens the email, reads it and picks a job in ten seconds.
MIN_HUMAN_CLICK_DELAY = timedelta(seconds=10)

# Lower-cased substrings of the user agents that link scanners, security
# gateways, previewers and HTTP libraries send. A match marks the click
# ``suspected_bot``; it is still logged, so ``clicks_all`` can show them.
_SCANNER_USER_AGENT_MARKERS: tuple[str, ...] = (
    "bot",
    "crawler",
    "spider",
    "scanner",
    "barracuda",
    "proofpoint",
    "mimecast",
    "googleimageproxy",
    "urldefense",
    "safelinks",
    "symantec",
    "messagelabs",
    "forcepoint",
    "trendmicro",
    "sophos",
    "zscaler",
    "fireeye",
    "ironport",
    "facebookexternalhit",
    "headlesschrome",
    "phantomjs",
    "python-requests",
    "python-urllib",
    "aiohttp",
    "httpx",
    "go-http-client",
    "okhttp",
    "libwww",
    "curl/",
    "wget",
    "java/",
)


@dataclass(frozen=True)
class LoggedEmailClick:
    """The row :func:`record_email_click` wrote, plus what the PostHog mirror needs."""

    auth0_id: str
    job_age_seconds: int | None
    suspected_bot: bool


def is_scanner_user_agent(user_agent: str | None) -> bool:
    """True for a missing or blank user agent, or one a known scanner sends."""
    if user_agent is None or not user_agent.strip():
        return True
    lowered = user_agent.lower()
    return any(marker in lowered for marker in _SCANNER_USER_AGENT_MARKERS)


def record_email_click(
    conn: Connection,
    *,
    send_id: int,
    source_id: str,
    job_id: str,
    scanner_user_agent: bool,
) -> LoggedEmailClick | None:
    """Log one click on a digest's job link. Commits. Returns the row, or ``None``.

    - ``user_id`` and ``email_send_id`` come from the send, never the request.
    - ``job_age_seconds`` is computed here exactly as ``record_apply_click``
      does (``now() - job_listings.first_seen_at``). A job deleted since the
      send has no listing, so it is NULL and the click is still logged:
      ``job_apply_clicks`` has no foreign key to ``job_listings``.
    - ``suspected_bot`` is ``scanner_user_agent`` OR a click less than
      :data:`MIN_HUMAN_CLICK_DELAY` after the send's ``sent_at``.

    ``None`` (nothing written, a warning logged) when the send no longer exists:
    it CASCADEs away with its user, and ``job_apply_clicks.user_id`` is NOT NULL,
    so there is nobody to attribute the click to. The same holds if the send is
    deleted while this statement runs (a foreign-key violation). Any other driver
    error rolls back and re-raises.
    """
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            WITH send AS (
                SELECT s.id, s.user_id, s.sent_at, u.auth0_id
                FROM email_digest_sends s
                JOIN users u ON u.id = s.user_id
                WHERE s.id = %(send_id)s
            ),
            inserted AS (
                INSERT INTO job_apply_clicks
                    (user_id, source_id, job_id, surface, job_age_seconds,
                     email_send_id, suspected_bot)
                SELECT send.user_id, %(source_id)s, %(job_id)s, 'email',
                       (SELECT floor(extract(epoch FROM now() - jl.first_seen_at))::integer
                        FROM job_listings jl
                        WHERE jl.source_id = %(source_id)s AND jl.id = %(job_id)s),
                       send.id,
                       %(scanner)s OR now() - send.sent_at < %(min_human_delay)s
                FROM send
                RETURNING job_age_seconds, suspected_bot
            )
            SELECT send.auth0_id, inserted.job_age_seconds, inserted.suspected_bot
            FROM inserted CROSS JOIN send
            """,
            {
                "send_id": send_id,
                "source_id": source_id,
                "job_id": job_id,
                "scanner": scanner_user_agent,
                "min_human_delay": MIN_HUMAN_CLICK_DELAY,
            },
        )
        row = cursor.fetchone()
        conn.commit()
    except pg_errors.ForeignKeyViolation:
        conn.rollback()
        logger.warning(
            "Email click on send %s not logged: the send was deleted mid-insert",
            send_id,
        )
        return None
    except psycopg2.Error:
        conn.rollback()
        raise
    if row is None:
        logger.warning("Email click on send %s not logged: no such send", send_id)
        return None
    age = row["job_age_seconds"]
    return LoggedEmailClick(
        auth0_id=row["auth0_id"],
        job_age_seconds=int(age) if age is not None else None,
        suspected_bot=bool(row["suspected_bot"]),
    )


def unsubscribe_user(conn: Connection, user_id: str) -> str | None:
    """Turn off the user's daily job updates. Commits.

    Returns the account's ``auth0_id`` (the PostHog ``distinct_id``) if this
    call turned them off, so the caller can mirror the change; ``None`` if they
    were already off or the user no longer exists. Either way the user now gets
    no digest, so the caller shows the same "you're unsubscribed" page.
    ``updated_at`` and ``daily_updates_changed_at`` move only on a change. A
    driver error rolls back and re-raises.
    """
    # users.updated_at is legacy TEXT holding Python's ISO-8601 string (as
    # user_service writes it); now()::text would store another format.
    # daily_updates_changed_at is a real timestamptz: the same instant.
    changed_at = datetime.now(timezone.utc)
    cursor = conn.cursor()
    try:
        cursor.execute(
            "UPDATE users SET daily_updates_enabled = false, updated_at = %s,"
            " daily_updates_changed_at = %s"
            " WHERE id = %s AND daily_updates_enabled"
            " RETURNING auth0_id",
            (changed_at.isoformat(), changed_at, user_id),
        )
        row = cursor.fetchone()
        conn.commit()
    except psycopg2.Error:
        conn.rollback()
        raise
    return str(row["auth0_id"]) if row is not None else None


__all__ = [
    "LoggedEmailClick",
    "MIN_HUMAN_CLICK_DELAY",
    "is_scanner_user_agent",
    "record_email_click",
    "unsubscribe_user",
]
