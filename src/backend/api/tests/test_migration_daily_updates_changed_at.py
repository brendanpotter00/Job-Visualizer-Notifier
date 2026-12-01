"""Integration test: revision `8ac3f8bf0a74` round-trips.

It adds ``users.daily_updates_changed_at`` and redefines
``metrics.apply_clicks_weekly`` so suspected-bot clicks count neither as clicks
nor as sessions, while email clicks still count (the owner's call).

Modelled on test_migration_north_star.py: build the pre-migration shape in a
fresh database (the ORM tables minus the new column, plus the view exactly as
`bcbc67dbd87e` defined it), seed clicks, stamp the parent revision, upgrade
through THIS revision and check the numbers, then downgrade and check the old
counting and the old definition are back.
"""

from __future__ import annotations

import os
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import psycopg2
import pytest
from psycopg2.extras import RealDictCursor

_REPO_ROOT = Path(__file__).resolve().parents[4]
_ALEMBIC_INI = _REPO_ROOT / "alembic.ini"
_SCRIPT_LOCATION = _REPO_ROOT / "src" / "backend" / "alembic"
_SRC_BACKEND = _REPO_ROOT / "src" / "backend"

if str(_SRC_BACKEND) not in sys.path:
    sys.path.insert(0, str(_SRC_BACKEND))

TEST_DB_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql://postgres:postgres@localhost:5432/jobscraper",
)

_REV = "8ac3f8bf0a74"
_NORTH_STAR_REV = "bcbc67dbd87e"

# Two Monday-start UTC weeks.
_WEEK1 = "2026-11-30"
_WEEK2 = "2026-12-07"

# (week, clicks, sessions, clicks_per_session) before the change: every click
# counts, and a bot click's session counts.
_OLD_COUNTING = [
    (_WEEK1, 3, 2, Decimal("1.5000")),
    (_WEEK2, 1, 1, Decimal("1.0000")),
]
# After: the on-site click and the email click count; the bot clicks add
# neither a click nor a session, so week 2 (bot only) has no row at all.
_NEW_COUNTING = [
    (_WEEK1, 2, 1, Decimal("2.0000")),
]


def _is_prod_like(url: str) -> bool:
    lowered = url.lower()
    return ".railway." in lowered or "prod" in lowered


def _column(cur, table: str, column: str):
    cur.execute(
        "SELECT data_type, is_nullable, column_default FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
        (table, column),
    )
    return cur.fetchone()


def _weekly(cur) -> list[tuple]:
    cur.execute("SELECT * FROM metrics.apply_clicks_weekly ORDER BY week")
    return [
        (r["week"].isoformat(), r["clicks"], r["sessions"], r["clicks_per_session"])
        for r in cur.fetchall()
    ]


def _viewdef(cur) -> str:
    cur.execute("SELECT pg_get_viewdef('metrics.apply_clicks_weekly'::regclass) AS d")
    return str(cur.fetchone()["d"])


def _seed(cur) -> None:
    for uid, internal in (("ua", False), ("uint", True)):
        cur.execute(
            "INSERT INTO users (id, auth0_id, email, created_at, updated_at, is_internal)"
            " VALUES (%s, %s, %s, '2026-11-01T00:00:00Z', '2026-11-01T00:00:00Z', %s)",
            (uid, f"auth0|{uid}", f"{uid}@example.com", internal),
        )
    cur.execute(
        "INSERT INTO email_digest_sends"
        " (user_id, run_date, sent_at, to_email, job_count, status)"
        " VALUES ('ua', '2026-11-30', '2026-11-30T23:00:00Z', 'ua@example.com', 3, 'sent')"
        " RETURNING id"
    )
    send_id = cur.fetchone()["id"]
    cur.execute(
        "INSERT INTO user_visits (user_id, visited_at, session_id)"
        " VALUES ('ua', '2026-11-30T10:00:00Z', 'v1')"
    )

    def click(uid, at, surface, session_id=None, email_send_id=None, bot=False):
        cur.execute(
            "INSERT INTO job_apply_clicks (clicked_at, user_id, session_id, source_id,"
            " job_id, surface, email_send_id, suspected_bot)"
            " VALUES (%s, %s, %s, 'greenhouse', 'j1', %s, %s, %s)",
            (at, uid, session_id, surface, email_send_id, bot),
        )

    # An on-site Apply press in the visit's session.
    click("ua", "2026-11-30T10:05:00Z", "recent", session_id="v1")
    # A reader's click on a digest link (the redirect stores no session).
    click("ua", "2026-12-01T15:00:00Z", "email", email_send_id=send_id)
    # A mail scanner opening a digest link. It carries a session id here only
    # to prove the session half of the view skips it too.
    click("ua", "2026-11-30T23:00:02Z", "email", "bot-s", send_id, bot=True)
    # A week whose only activity is a bot click.
    click("ua", "2026-12-08T09:00:00Z", "email", "bot-only", send_id, bot=True)
    # Internal accounts are skipped before and after.
    click("uint", "2026-11-30T12:00:00Z", "recent", session_id="int-s")


@pytest.mark.skipif(
    _is_prod_like(TEST_DB_URL),
    reason="refusing to run migration roundtrip against a prod-like TEST_DATABASE_URL",
)
def test_apply_clicks_weekly_skips_bot_clicks_and_downgrade_restores_old_counting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYTEST_SCHEMA", raising=False)

    roundtrip_db = f"daily_updates_{uuid.uuid4().hex[:8]}"
    maintenance_url = TEST_DB_URL.rsplit("/", 1)[0] + "/postgres"
    maint = psycopg2.connect(maintenance_url, cursor_factory=RealDictCursor)
    maint.autocommit = True
    maint.cursor().execute(f'CREATE DATABASE "{roundtrip_db}"')
    maint.close()
    roundtrip_url = TEST_DB_URL.rsplit("/", 1)[0] + f"/{roundtrip_db}"

    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    from api.db_models import Base

    cfg = Config(str(_ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", roundtrip_url)
    cfg.set_main_option("script_location", str(_SCRIPT_LOCATION))
    cfg.config_file_name = None
    script = ScriptDirectory.from_config(cfg)

    # The parent is read from the revision rather than hard-coded, so
    # re-parenting onto a newer main head keeps this test valid.
    revision = script.get_revision(_REV)
    assert revision is not None
    prior = revision.down_revision
    assert isinstance(prior, str)
    north_star = script.get_revision(_NORTH_STAR_REV)
    assert north_star is not None
    original_view_sql = north_star.module.APPLY_CLICKS_WEEKLY_SQL

    try:
        from sqlalchemy import create_engine

        engine = create_engine(roundtrip_url)
        users = Base.metadata.tables["users"]
        tables = [
            users,
            Base.metadata.tables["user_visits"],
            Base.metadata.tables["email_digest_sends"],
            Base.metadata.tables["job_apply_clicks"],
        ]
        # The ORM already declares the column this revision adds; strip it for
        # the pre-migration shape and restore it in `finally` (the metadata is
        # shared process-wide).
        changed_at = users.c["daily_updates_changed_at"]
        try:
            users._columns.remove(changed_at)
            Base.metadata.create_all(engine, tables=tables)
        finally:
            if "daily_updates_changed_at" not in users.c:
                users.append_column(changed_at)
        engine.dispose()

        conn = psycopg2.connect(roundtrip_url, cursor_factory=RealDictCursor)
        conn.autocommit = True
        try:
            cur = conn.cursor()
            # create_all made the metrics schema (db_models mirrors
            # email_clicks_daily); the North Star view is migration-only.
            cur.execute(original_view_sql)
            original_def = _viewdef(cur)
            _seed(cur)
            assert _weekly(cur) == _OLD_COUNTING
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'claude_readonly'")
            has_readonly_role = cur.fetchone() is not None
            if has_readonly_role:
                cur.execute("GRANT SELECT ON metrics.apply_clicks_weekly TO claude_readonly")
        finally:
            conn.close()

        command.stamp(cfg, prior)
        command.upgrade(cfg, _REV)

        conn = psycopg2.connect(roundtrip_url, cursor_factory=RealDictCursor)
        conn.autocommit = True
        try:
            cur = conn.cursor()
            col = _column(cur, "users", "daily_updates_changed_at")
            assert col["data_type"] == "timestamp with time zone"
            assert col["is_nullable"] == "YES"
            assert col["column_default"] is None
            # Accounts that existed before: never changed.
            cur.execute("SELECT DISTINCT daily_updates_changed_at FROM users")
            assert cur.fetchall() == [{"daily_updates_changed_at": None}]

            assert _weekly(cur) == _NEW_COUNTING
            assert _viewdef(cur) != original_def

            # CREATE OR REPLACE keeps the view's grants.
            if has_readonly_role:
                cur.execute(
                    "SELECT has_table_privilege('claude_readonly',"
                    " 'metrics.apply_clicks_weekly', 'SELECT') AS v"
                )
                assert cur.fetchone() == {"v": True}
        finally:
            conn.close()

        command.downgrade(cfg, prior)

        conn = psycopg2.connect(roundtrip_url, cursor_factory=RealDictCursor)
        try:
            cur = conn.cursor()
            assert _column(cur, "users", "daily_updates_changed_at") is None
            assert _weekly(cur) == _OLD_COUNTING
            assert _viewdef(cur) == original_def
            # The clicks themselves survive.
            cur.execute("SELECT count(*) AS n FROM job_apply_clicks")
            assert cur.fetchone()["n"] == 5
        finally:
            conn.close()

        # And it upgrades again from there.
        command.upgrade(cfg, _REV)
        conn = psycopg2.connect(roundtrip_url, cursor_factory=RealDictCursor)
        try:
            assert _weekly(conn.cursor()) == _NEW_COUNTING
        finally:
            conn.close()
    finally:
        maint = psycopg2.connect(maintenance_url, cursor_factory=RealDictCursor)
        maint.autocommit = True
        maint_cur = maint.cursor()
        maint_cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (roundtrip_db,),
        )
        maint_cur.execute(f'DROP DATABASE IF EXISTS "{roundtrip_db}"')
        maint.close()
