"""Email digest click metrics for the admin Users page (PLAN §9, D9).

Read-only. Backs ``GET /api/admin/email-digest/stats``.

* ``daily`` reads ``metrics.email_clicks_daily`` (the view every metrics
  reader shares) over a ``generate_series`` of the window's America/Chicago
  dates, because the view has a row only for a day with a send or a click.
* ``top_users`` and the window's distinct clickers cannot come from the view
  (it is already grouped by day), so they read ``job_apply_clicks`` directly
  with the view's exclusions, kept in one place (``_COUNTED_EMAIL_CLICKS``):
  ``surface = 'email'``, no internal accounts, no clicks on an admin test send.
  Suspected bots are left out of every click count except ``clicks_all``.

The window is the last ``days`` Chicago dates, today included, the same
calendar the view groups by.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone

from psycopg2.extensions import connection as Connection

from .email_digest_render import DIGEST_TZ

DEFAULT_STATS_DAYS = 30
MAX_STATS_DAYS = 365
TOP_USERS_LIMIT = 10


@dataclass(frozen=True)
class EmailDigestDay:
    day: date
    sends: int
    clicks: int
    unique_clickers: int
    clicks_all: int


@dataclass(frozen=True)
class EmailDigestTopUser:
    user_id: str
    email: str
    display_name: str | None
    clicks: int
    sends: int
    last_click_at: datetime | None


@dataclass(frozen=True)
class EmailDigestStats:
    days: int
    start: date
    end: date
    daily: list[EmailDigestDay]
    top_users: list[EmailDigestTopUser]
    sends: int
    clicks: int
    unique_clickers: int
    clicks_all: int


def stats_window(days: int, now: datetime) -> tuple[date, date, datetime, datetime]:
    """The window's first and last Chicago dates, and its [start, end) instants."""
    if not 1 <= days <= MAX_STATS_DAYS:
        raise ValueError(f"days must be 1-{MAX_STATS_DAYS}, got {days}")
    end = now.astimezone(DIGEST_TZ).date()
    start = end - timedelta(days=days - 1)
    # Chicago midnight is never skipped or repeated (DST changes at 2am), so
    # these are exact day boundaries in both seasons.
    start_at = datetime.combine(start, time(0), tzinfo=DIGEST_TZ)
    end_at = datetime.combine(end + timedelta(days=1), time(0), tzinfo=DIGEST_TZ)
    return start, end, start_at, end_at


_DAILY_SQL = """
SELECT d.day::date AS day,
       COALESCE(v.sends, 0) AS sends,
       COALESCE(v.clicks, 0) AS clicks,
       COALESCE(v.unique_clickers, 0) AS unique_clickers,
       COALESCE(v.clicks_all, 0) AS clicks_all
FROM generate_series(%(start)s::date, %(end)s::date, interval '1 day') AS d(day)
LEFT JOIN metrics.email_clicks_daily v ON v.day = d.day::date
ORDER BY d.day
"""

# The view's click side, for the window. Keep in step with
# metrics.email_clicks_daily (db_models._EMAIL_CLICKS_DAILY_VIEW).
_COUNTED_EMAIL_CLICKS = """
counted AS (
    SELECT c.user_id, c.clicked_at
    FROM job_apply_clicks c
    JOIN users u ON u.id = c.user_id
    LEFT JOIN email_digest_sends s ON s.id = c.email_send_id
    WHERE c.surface = 'email'
      AND NOT c.suspected_bot
      AND NOT u.is_internal
      AND NOT COALESCE(s.test_mode, false)
      AND c.clicked_at >= %(start_at)s
      AND c.clicked_at < %(end_at)s
)
"""

_UNIQUE_CLICKERS_SQL = (
    "WITH" + _COUNTED_EMAIL_CLICKS + "SELECT count(DISTINCT user_id) AS n FROM counted"
)

_TOP_USERS_SQL = (
    "WITH"
    + _COUNTED_EMAIL_CLICKS
    + """,
clickers AS (
    SELECT user_id, count(*) AS clicks, max(clicked_at) AS last_click_at
    FROM counted
    GROUP BY user_id
    ORDER BY clicks DESC, last_click_at DESC, user_id
    LIMIT %(limit)s
),
sends AS (
    -- The view's send side: went out (not failed), not an admin test.
    SELECT s.user_id, count(*) AS sends
    FROM email_digest_sends s
    JOIN clickers k ON k.user_id = s.user_id
    WHERE NOT s.test_mode
      AND s.status <> 'failed'
      AND s.sent_at >= %(start_at)s
      AND s.sent_at < %(end_at)s
    GROUP BY s.user_id
)
SELECT u.id AS user_id, u.email, u.display_name,
       k.clicks, COALESCE(sd.sends, 0) AS sends, k.last_click_at
FROM clickers k
JOIN users u ON u.id = k.user_id
LEFT JOIN sends sd ON sd.user_id = k.user_id
ORDER BY k.clicks DESC, k.last_click_at DESC, u.id
"""
)


def get_email_digest_stats(
    conn: Connection,
    *,
    days: int = DEFAULT_STATS_DAYS,
    now: datetime | None = None,
) -> EmailDigestStats:
    """Sends and clicks per Chicago day for the last ``days`` days, plus the top clickers.

    ``daily`` has exactly ``days`` rows, oldest first, zero-filled. The totals'
    sends / clicks / clicks_all are the sums of ``daily``; ``unique_clickers``
    counts distinct people over the whole window. Raises ``ValueError`` when
    ``days`` is outside 1-365. Reads only; the caller ends the transaction.
    """
    start, end, start_at, end_at = stats_window(
        days, now if now is not None else datetime.now(timezone.utc)
    )
    window = {"start": start, "end": end, "start_at": start_at, "end_at": end_at}
    with conn.cursor() as cur:
        cur.execute(_DAILY_SQL, window)
        daily = [
            EmailDigestDay(
                day=row["day"],
                sends=int(row["sends"]),
                clicks=int(row["clicks"]),
                unique_clickers=int(row["unique_clickers"]),
                clicks_all=int(row["clicks_all"]),
            )
            for row in cur.fetchall()
        ]
        cur.execute(_UNIQUE_CLICKERS_SQL, window)
        unique_row = cur.fetchone()
        cur.execute(_TOP_USERS_SQL, {**window, "limit": TOP_USERS_LIMIT})
        top_users = [
            EmailDigestTopUser(
                user_id=row["user_id"],
                email=row["email"],
                display_name=row["display_name"],
                clicks=int(row["clicks"]),
                sends=int(row["sends"]),
                last_click_at=row["last_click_at"],
            )
            for row in cur.fetchall()
        ]
    return EmailDigestStats(
        days=days,
        start=start,
        end=end,
        daily=daily,
        top_users=top_users,
        sends=sum(d.sends for d in daily),
        clicks=sum(d.clicks for d in daily),
        unique_clickers=int(unique_row["n"]) if unique_row else 0,
        clicks_all=sum(d.clicks_all for d in daily),
    )


__all__ = [
    "DEFAULT_STATS_DAYS",
    "EmailDigestDay",
    "EmailDigestStats",
    "EmailDigestTopUser",
    "MAX_STATS_DAYS",
    "TOP_USERS_LIMIT",
    "get_email_digest_stats",
    "stats_window",
]
