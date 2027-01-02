"""Turn a copy of the template into this checkout's database, or bring it up to date.

Runs with this checkout's own code, after the sample is in: so a migration or a
derivation rule changed on this branch runs over real rows, as it would in production.

    python -m dev.local.prepare new      # a fresh copy of the template
    python -m dev.local.prepare again    # a database this checkout already uses
"""

from __future__ import annotations

import contextlib
import os
import sys
import time

import psycopg2
from psycopg2.extensions import connection as Connection
from psycopg2.extras import RealDictCursor

from api.config import settings
from api.migrations import apply_alembic_migrations
from api.services.admin_service import grant_admin
from api.services.feedback_service import submit_feedback
from api.services.saved_filters_service import upsert_saved_filters
from api.services.user_service import get_or_create_user
from scripts.shared.database import PRIMARY_COUNTRY_EXPR, SEARCH_TEXT_EXPR

from . import migration_log
from .accounts import KINDS, Kind, identity
from .stack_app import check_hosting, check_settings

# Under this age the sample still looks live; leave the dates of work in progress alone.
STALE_AFTER = "1 hour"


def derive(conn: Connection) -> None:
    """Fill the columns the app computes from a job's other columns."""
    with conn.cursor() as cur:
        cur.execute(
            f"UPDATE job_listings jl"
            f" SET primary_country = {PRIMARY_COUNTRY_EXPR}, search_text = {SEARCH_TEXT_EXPR}"
        )
    conn.commit()


def make_recent(conn: Connection) -> None:
    """Move every job date forward by the same amount, so that the newest job is five
    minutes old. Otherwise "last 24 hours" is empty a day after the sample was taken."""
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TEMP TABLE shift ON COMMIT DROP AS
            SELECT now() - interval '5 minutes' - max(first_seen_at) AS ahead
              FROM job_listings
            """
        )
        cur.execute(
            """
            UPDATE job_listings
               SET first_seen_at = first_seen_at + ahead,
                   posted_on = posted_on + ahead,
                   -- These can be later than the newest first_seen_at.
                   created_at = least(created_at + ahead, now()),
                   -- least() skips NULL, and an open job has no closing date.
                   closed_on = CASE WHEN closed_on IS NOT NULL
                                    THEN least(closed_on + ahead, now()) END
              FROM shift WHERE ahead > %s::interval
            """,
            (STALE_AFTER,),
        )
        cur.execute(
            """
            UPDATE job_freshness SET last_seen_at = least(last_seen_at + ahead, now())
              FROM shift WHERE ahead > %s::interval
            """,
            (STALE_AFTER,),
        )
    conn.commit()


def add_accounts(conn: Connection) -> None:
    """The people of ``accounts.py``, made by the app's own code where it has any."""
    ids: dict[Kind, str] = {}
    for kind in KINDS:
        if kind == "new":
            continue
        who = identity(kind)
        ids[kind] = get_or_create_user(conn, who.subject, who.email, given_name=who.given_name)["id"]
    with conn.cursor() as cur:
        # Past onboarding, a recent visitor, and left out of the usage metrics.
        cur.execute(
            "UPDATE users SET onboarding_completed_at = now(), last_visit_at = now(), is_internal = true"
        )
        cur.execute(
            "INSERT INTO user_subscriptions"
            " (user_id, stripe_customer_id, stripe_subscription_id, plan, status, current_period_end)"
            " VALUES (%s, 'cus_local', 'sub_local', 'pro', 'active', now() + interval '1 year')",
            (ids["pro"],),
        )
    conn.commit()
    grant_admin(conn, ids["admin"], None)
    # A saved search is what makes somebody get the email digest.
    upsert_saved_filters(
        conn,
        ids["user"],
        recent_time_window="7d",
        trend_time_window="90d",
        locations=[],
        category=["software_engineering"],
        level=[],
        subcategory=[],
        recent_active_keyword_list_id=None,
        trend_active_keyword_list_id=None,
    )
    submit_feedback(
        conn,
        message="Invented feedback, so the admin page has a row to show.",
        user_id=ids["user"],
        user_email=identity("user").email,
        display_name=identity("user").given_name,
    )


def main(mode: str) -> None:
    check_hosting(os.environ)
    check_settings(settings)
    started = time.time()
    try:
        apply_alembic_migrations(settings.database_url)
    except Exception:
        # Those before the failed one did run. But that failure is the one to report.
        with contextlib.suppress(Exception):
            migration_log.note(settings.database_url, started=started)
        raise
    migration_log.note(settings.database_url, started=started)
    conn = psycopg2.connect(settings.database_url, cursor_factory=RealDictCursor)
    try:
        if mode == "new":
            derive(conn)
            add_accounts(conn)
        make_recent(conn)
    finally:
        conn.close()


if __name__ == "__main__":
    main(sys.argv[1])
