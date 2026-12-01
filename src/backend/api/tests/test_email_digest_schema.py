"""The email digest schema (`8ff1b6f1018e`): migration, metrics view, constraints.

Three things are pinned here:

* **The migration round-trips** (modelled on test_migration_north_star.py): build
  the pre-migration shape of `users` + `job_apply_clicks` in a fresh database,
  seed rows that exist "today", stamp the parent revision, upgrade through THIS
  revision, check the new columns' values on old rows and every number
  `metrics.email_clicks_daily` produces, downgrade, check it is all gone, and
  upgrade again.
* **The create_all copy of the view agrees.** `db_models.py` mirrors the view so
  test schemas have it; the same fixture must give the same rows through both.
* **The constraints behave**: one real digest per user per day (test sends
  exempt), the status / reason CHECKs, cascade and SET NULL.
"""

from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

import psycopg2
import psycopg2.errors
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

_EMAIL_DIGEST_REV = "8ff1b6f1018e"

_NEW_TABLES = (
    "email_digest_runs",
    "email_digest_sends",
    "email_digest_send_jobs",
    "email_suppressions",
    "resend_events",
)

# (day, sends, clicks, unique_clickers, clicks_all) for the fixture below.
_EXPECTED_DAYS = [
    # Two digests went out (u1 delivered, u2 sent). Not counted: u3's failed
    # send, the internal account's send, and u1's admin test send. Clicks: u1
    # twice and u2 once, plus one u1 bot click that only clicks_all keeps. The
    # click at 04:30Z on Dec 1 is 22:30 on Nov 30 in Chicago, so it lands here.
    ("2026-11-30", 2, 3, 2, 4),
    # A send (bounced still went out) and no clicks.
    ("2026-12-01", 1, 0, 0, 0),
    # A click on an older digest and no send.
    ("2026-12-03", 0, 1, 1, 1),
]


def _is_prod_like(url: str) -> bool:
    lowered = url.lower()
    return ".railway." in lowered or "prod" in lowered


def _seed_users_and_onsite_click(cur) -> None:
    """Rows that already exist before the migration (pre-migration columns only)."""
    for uid, internal in (("u1", False), ("u2", False), ("u3", False), ("uint", True)):
        cur.execute(
            "INSERT INTO users (id, auth0_id, email, created_at, updated_at, is_internal)"
            " VALUES (%s, %s, %s, '2026-11-01T00:00:00Z', '2026-11-01T00:00:00Z', %s)",
            (uid, f"auth0|{uid}", f"{uid}@example.com", internal),
        )
    # An on-site Apply press: never an email click.
    cur.execute(
        "INSERT INTO job_apply_clicks (clicked_at, user_id, source_id, job_id, surface)"
        " VALUES ('2026-11-30T23:15:00Z', 'u1', 'greenhouse', 'j0', 'recent')"
    )


def _seed_sends_and_email_clicks(cur) -> None:
    def send(uid: str, run_date: str, sent_at: str, status: str, test_mode: bool = False) -> int:
        cur.execute(
            "INSERT INTO email_digest_sends"
            " (user_id, run_date, sent_at, to_email, job_count, status, test_mode)"
            " VALUES (%s, %s, %s, %s, 3, %s, %s) RETURNING id",
            (uid, run_date, sent_at, f"{uid}@example.com", status, test_mode),
        )
        return int(cur.fetchone()["id"])

    def click(uid: str, send_id: int, at: str, bot: bool = False) -> None:
        cur.execute(
            "INSERT INTO job_apply_clicks"
            " (clicked_at, user_id, source_id, job_id, surface, email_send_id, suspected_bot)"
            " VALUES (%s, %s, 'greenhouse', 'j1', 'email', %s, %s)",
            (at, uid, send_id, bot),
        )

    s1 = send("u1", "2026-11-30", "2026-11-30T23:00:00Z", "delivered")
    s2 = send("u2", "2026-11-30", "2026-11-30T23:00:05Z", "sent")
    send("u3", "2026-11-30", "2026-11-30T23:00:10Z", "failed")
    sint = send("uint", "2026-11-30", "2026-11-30T23:00:00Z", "sent")
    stest = send("u1", "2026-11-30", "2026-11-30T20:00:00Z", "sent", test_mode=True)
    send("u1", "2026-12-01", "2026-12-01T23:00:00Z", "bounced")

    click("u1", s1, "2026-12-01T04:30:00Z")
    click("u1", s1, "2026-11-30T23:30:00Z")
    click("u1", s1, "2026-11-30T23:00:03Z", bot=True)
    click("u2", s2, "2026-11-30T23:10:00Z")
    click("uint", sint, "2026-11-30T23:10:00Z")
    click("u1", stest, "2026-11-30T20:05:00Z")
    click("u2", s2, "2026-12-03T18:00:00Z")


def _view_rows(cur) -> list[tuple]:
    cur.execute("SELECT * FROM metrics.email_clicks_daily ORDER BY day")
    return [
        (
            r["day"].isoformat(),
            r["sends"],
            r["clicks"],
            r["unique_clickers"],
            r["clicks_all"],
        )
        for r in cur.fetchall()
    ]


def _column(cur, table: str, column: str):
    cur.execute(
        "SELECT data_type, is_nullable, column_default FROM information_schema.columns"
        " WHERE table_schema = 'public' AND table_name = %s AND column_name = %s",
        (table, column),
    )
    return cur.fetchone()


def _regclass(cur, name: str):
    cur.execute("SELECT to_regclass(%s) AS oid", (name,))
    return cur.fetchone()["oid"]


@pytest.mark.skipif(
    _is_prod_like(TEST_DB_URL),
    reason="refusing to run migration roundtrip against a prod-like TEST_DATABASE_URL",
)
def test_email_digest_migration_upgrade_view_and_downgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("PYTEST_SCHEMA", raising=False)

    roundtrip_db = f"email_digest_{uuid.uuid4().hex[:8]}"
    maintenance_url = TEST_DB_URL.rsplit("/", 1)[0] + "/postgres"
    maint = psycopg2.connect(maintenance_url, cursor_factory=RealDictCursor)
    maint.autocommit = True
    maint.cursor().execute(f'CREATE DATABASE "{roundtrip_db}"')
    maint.close()
    roundtrip_url = TEST_DB_URL.rsplit("/", 1)[0] + f"/{roundtrip_db}"

    try:
        # The two tables this revision alters, in their pre-migration shape
        # (only the columns it touches or reads). job_apply_clicks is exactly
        # what bcbc67dbd87e created.
        seed = psycopg2.connect(roundtrip_url, cursor_factory=RealDictCursor)
        seed.autocommit = True
        try:
            cur = seed.cursor()
            cur.execute(
                "CREATE TABLE users ("
                " id TEXT PRIMARY KEY, auth0_id TEXT NOT NULL UNIQUE,"
                " email TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL,"
                " updated_at TEXT NOT NULL,"
                " is_internal BOOLEAN NOT NULL DEFAULT false)"
            )
            cur.execute(
                "CREATE TABLE job_apply_clicks ("
                " id BIGSERIAL PRIMARY KEY,"
                " clicked_at TIMESTAMPTZ NOT NULL DEFAULT now(),"
                " user_id TEXT NOT NULL REFERENCES users (id) ON DELETE CASCADE,"
                " session_id TEXT, source_id TEXT NOT NULL, job_id TEXT NOT NULL,"
                " job_age_seconds INTEGER, surface TEXT NOT NULL)"
            )
            _seed_users_and_onsite_click(cur)
        finally:
            seed.close()

        from alembic import command
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        cfg = Config(str(_ALEMBIC_INI))
        cfg.set_main_option("sqlalchemy.url", roundtrip_url)
        cfg.set_main_option("script_location", str(_SCRIPT_LOCATION))
        cfg.config_file_name = None

        # The parent is read from the revision rather than hard-coded, so
        # re-parenting the revision onto a newer main head keeps this test valid.
        revision = ScriptDirectory.from_config(cfg).get_revision(_EMAIL_DIGEST_REV)
        assert revision is not None
        prior = revision.down_revision
        assert isinstance(prior, str)

        command.stamp(cfg, prior)
        command.upgrade(cfg, _EMAIL_DIGEST_REV)

        conn = psycopg2.connect(roundtrip_url, cursor_factory=RealDictCursor)
        conn.autocommit = True
        try:
            cur = conn.cursor()

            col = _column(cur, "users", "email_verified")
            assert col["data_type"] == "boolean" and col["is_nullable"] == "YES"
            assert col["column_default"] is None
            col = _column(cur, "users", "daily_updates_enabled")
            assert col["data_type"] == "boolean" and col["is_nullable"] == "NO"
            assert "true" in (col["column_default"] or "")
            col = _column(cur, "job_apply_clicks", "email_send_id")
            assert col["data_type"] == "bigint" and col["is_nullable"] == "YES"
            col = _column(cur, "job_apply_clicks", "suspected_bot")
            assert col["data_type"] == "boolean" and col["is_nullable"] == "NO"
            for table in _NEW_TABLES:
                assert _regclass(cur, f"public.{table}") is not None, table

            # Accounts that existed before: daily updates ON (D5), verification
            # not seen yet. The old click: not a bot, not from an email.
            cur.execute("SELECT DISTINCT daily_updates_enabled, email_verified FROM users")
            assert cur.fetchall() == [{"daily_updates_enabled": True, "email_verified": None}]
            cur.execute("SELECT suspected_bot, email_send_id FROM job_apply_clicks")
            assert cur.fetchall() == [{"suspected_bot": False, "email_send_id": None}]

            _seed_sends_and_email_clicks(cur)
            assert _view_rows(cur) == _EXPECTED_DAYS

            # The read-only grant is guarded on the role existing: without it
            # the upgrade above still ran; with it the role can read the view
            # and the new tables.
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'claude_readonly'")
            if cur.fetchone() is not None:
                cur.execute(
                    "SELECT has_schema_privilege('claude_readonly', 'metrics', 'USAGE') AS s,"
                    " has_table_privilege('claude_readonly',"
                    " 'metrics.email_clicks_daily', 'SELECT') AS v,"
                    " has_table_privilege('claude_readonly', 'email_digest_sends', 'SELECT') AS t"
                )
                assert cur.fetchone() == {"s": True, "v": True, "t": True}
        finally:
            conn.close()

        command.downgrade(cfg, prior)

        conn = psycopg2.connect(roundtrip_url, cursor_factory=RealDictCursor)
        try:
            cur = conn.cursor()
            assert _regclass(cur, "metrics.email_clicks_daily") is None
            for table in _NEW_TABLES:
                assert _regclass(cur, f"public.{table}") is None, table
            for table, column in (
                ("users", "email_verified"),
                ("users", "daily_updates_enabled"),
                ("job_apply_clicks", "email_send_id"),
                ("job_apply_clicks", "suspected_bot"),
            ):
                assert _column(cur, table, column) is None, (table, column)
            # The accounts and the click log survive.
            cur.execute("SELECT count(*) AS n FROM users")
            assert cur.fetchone()["n"] == 4
            cur.execute("SELECT count(*) AS n FROM job_apply_clicks")
            assert cur.fetchone()["n"] == 8
        finally:
            conn.close()

        # And it upgrades again from there.
        command.upgrade(cfg, _EMAIL_DIGEST_REV)
        conn = psycopg2.connect(roundtrip_url, cursor_factory=RealDictCursor)
        try:
            cur = conn.cursor()
            assert _regclass(cur, "metrics.email_clicks_daily") is not None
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


# ---------------------------------------------------------------------------
# The create_all-built schema every other backend test runs on (db_conn).
# ---------------------------------------------------------------------------


def test_create_all_view_gives_the_same_rows_as_the_migration(db_conn):
    cur = db_conn.cursor()
    _seed_users_and_onsite_click(cur)
    _seed_sends_and_email_clicks(cur)
    db_conn.commit()
    assert _view_rows(cur) == _EXPECTED_DAYS


def _insert_user(cur, uid: str) -> None:
    cur.execute(
        "INSERT INTO users (id, auth0_id, email, created_at, updated_at)"
        " VALUES (%s, %s, %s, '2026-11-01T00:00:00Z', '2026-11-01T00:00:00Z')",
        (uid, f"auth0|{uid}", f"{uid}@example.com"),
    )


def _insert_send(cur, uid: str, run_date: str, *, test_mode: bool = False, status: str = "sent"):
    cur.execute(
        "INSERT INTO email_digest_sends (user_id, run_date, to_email, job_count, status, test_mode)"
        " VALUES (%s, %s, %s, 2, %s, %s) RETURNING id",
        (uid, run_date, f"{uid}@example.com", status, test_mode),
    )
    return int(cur.fetchone()["id"])


def test_one_real_digest_per_user_per_day_but_test_sends_are_exempt(db_conn):
    cur = db_conn.cursor()
    _insert_user(cur, "ua")
    _insert_send(cur, "ua", "2026-12-01")
    # Admin test sends on the same day, as many as wanted.
    _insert_send(cur, "ua", "2026-12-01", test_mode=True)
    _insert_send(cur, "ua", "2026-12-01", test_mode=True)
    # The next day is a new digest.
    _insert_send(cur, "ua", "2026-12-02")
    db_conn.commit()

    with pytest.raises(psycopg2.errors.UniqueViolation):
        _insert_send(cur, "ua", "2026-12-01")
    db_conn.rollback()

    # The conflict target a sender uses must repeat the index predicate.
    cur.execute(
        "INSERT INTO email_digest_sends (user_id, run_date, to_email, job_count, status)"
        " VALUES ('ua', '2026-12-01', 'ua@example.com', 2, 'sent')"
        " ON CONFLICT (user_id, run_date) WHERE NOT test_mode DO NOTHING RETURNING id"
    )
    assert cur.fetchone() is None
    db_conn.commit()
    cur.execute("SELECT count(*) AS n FROM email_digest_sends WHERE NOT test_mode")
    assert cur.fetchone()["n"] == 2


def test_a_second_run_on_the_same_day_is_refused(db_conn):
    cur = db_conn.cursor()
    cur.execute(
        "INSERT INTO email_digest_runs (run_date) VALUES ('2026-12-01')"
        " RETURNING status, eligible, sent, skipped_below_min, failed, dropped_by_confidence"
    )
    assert cur.fetchone() == {
        "status": "running",
        "eligible": 0,
        "sent": 0,
        "skipped_below_min": 0,
        "failed": 0,
        "dropped_by_confidence": 0,
    }
    db_conn.commit()
    cur.execute(
        "INSERT INTO email_digest_runs (run_date) VALUES ('2026-12-01')"
        " ON CONFLICT (run_date) DO NOTHING RETURNING run_date"
    )
    assert cur.fetchone() is None
    db_conn.commit()


@pytest.mark.parametrize(
    "statement",
    [
        pytest.param(
            "INSERT INTO email_digest_runs (run_date, status) VALUES ('2026-12-01', 'paused')",
            id="run-status",
        ),
        pytest.param(
            "INSERT INTO email_digest_sends (user_id, run_date, to_email, job_count, status)"
            " VALUES ('uc', '2026-12-01', 'uc@example.com', 2, 'opened')",
            id="send-status",
        ),
        pytest.param(
            "INSERT INTO email_suppressions (email, reason) VALUES ('x@example.com', 'spam')",
            id="suppression-reason",
        ),
        pytest.param(
            "INSERT INTO email_suppressions (email, reason) VALUES ('X@Example.com', 'bounce')",
            id="suppression-not-lower-cased",
        ),
    ],
)
def test_check_constraints_reject_unknown_values(db_conn, statement):
    cur = db_conn.cursor()
    _insert_user(cur, "uc")
    db_conn.commit()
    with pytest.raises(psycopg2.errors.CheckViolation):
        cur.execute(statement)
    db_conn.rollback()


def test_suppressions_and_webhook_events_dedupe_on_their_keys(db_conn):
    cur = db_conn.cursor()
    for _ in range(2):
        cur.execute(
            "INSERT INTO email_suppressions (email, reason, source_event_id)"
            " VALUES ('gone@example.com', 'bounce', 'msg_1') ON CONFLICT (email) DO NOTHING"
        )
        cur.execute(
            "INSERT INTO resend_events (svix_id, type) VALUES ('msg_1', 'email.bounced')"
            " ON CONFLICT (svix_id) DO NOTHING"
        )
    db_conn.commit()
    cur.execute("SELECT count(*) AS n FROM email_suppressions")
    assert cur.fetchone()["n"] == 1
    cur.execute("SELECT count(*) AS n FROM resend_events")
    assert cur.fetchone()["n"] == 1


def test_deleting_a_send_keeps_its_clicks_and_deleting_a_user_removes_their_sends(db_conn):
    cur = db_conn.cursor()
    _insert_user(cur, "ud")
    _insert_user(cur, "ue")
    keep_click_send = _insert_send(cur, "ud", "2026-12-01")
    gone_send = _insert_send(cur, "ue", "2026-12-01")
    cur.execute(
        "INSERT INTO email_digest_send_jobs (send_id, source_id, job_id, position)"
        " VALUES (%s, 'greenhouse', 'j1', 0), (%s, 'greenhouse', 'j1', 0)",
        (keep_click_send, gone_send),
    )
    cur.execute(
        "INSERT INTO job_apply_clicks (user_id, source_id, job_id, surface, email_send_id)"
        " VALUES ('ud', 'greenhouse', 'j1', 'email', %s)",
        (keep_click_send,),
    )
    db_conn.commit()

    # A click is a historical fact: losing its send only clears the link.
    cur.execute("DELETE FROM email_digest_sends WHERE id = %s", (keep_click_send,))
    cur.execute("SELECT email_send_id, suspected_bot FROM job_apply_clicks")
    assert cur.fetchall() == [{"email_send_id": None, "suspected_bot": False}]

    # A deleted account takes its sends and their job lists with it.
    cur.execute("DELETE FROM users WHERE id = 'ue'")
    cur.execute("SELECT count(*) AS n FROM email_digest_sends")
    assert cur.fetchone()["n"] == 0
    cur.execute("SELECT count(*) AS n FROM email_digest_send_jobs")
    assert cur.fetchone()["n"] == 0
    db_conn.commit()
