"""Integration test: the retire-dead-boards data migration (``7ab151791fcc``)
applies, fully reverses, and is idempotent.

Same harness as ``test_migration_repoint_ashby.py``: a throwaway database,
schema from ``Base.metadata.create_all``, Alembic stamped at the migration's
``down_revision``, then the real ``alembic upgrade`` / ``downgrade`` commands.
"""

from __future__ import annotations

import logging
import os
import sys
import uuid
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

BASE_REV = "70cb6d92fe4e"
RETIRE_REV = "7ab151791fcc"

SPOTIFY_SENTINEL = "2026-12-09T06:00:00+00:00"
ZED_SENTINEL = "2026-12-01T00:34:00+00:00"
OPENEVIDENCE_SENTINEL = "2026-11-30T21:34:00+00:00"
# Real closes from before the drain. They keep their own timestamps and are
# never re-opened by the downgrade.
SPOTIFY_REAL_CLOSE = "2026-12-08T12:30:20.000000+00:00"
OPENEVIDENCE_REAL_CLOSE = "2026-11-30T18:34:03.000000+00:00"

DISABLED = ("xai", "cursor", "corma")
STILL_ENABLED = ("spotify", "zed", "openevidence", "stripe")

# (source_id, id) -> the sentinel it must be closed with.
FROZEN = {
    ("lever_api", "spotify-frozen-1"): SPOTIFY_SENTINEL,
    ("lever_api", "spotify-frozen-2"): SPOTIFY_SENTINEL,
    ("ashby_api", "zed-frozen-1"): ZED_SENTINEL,
    ("ashby_api", "oe-frozen-1"): OPENEVIDENCE_SENTINEL,
}
# OPEN rows that must stay OPEN through upgrade and downgrade.
UNTOUCHED_OPEN = (
    ("lever_api", "spotify-repost-1"),  # seen after the drain: a real repost
    ("greenhouse_api", "spotify-gh-1"),  # same company, other source
    ("lever_api", "stripe-open-1"),  # other company, same source
    ("greenhouse_api", "xai-open-1"),  # soft-disable leaves job rows alone
    ("ashby_api", "cursor-open-1"),
)
# Already CLOSED before the migration: (key, original closed_on).
REAL_CLOSES = {
    ("lever_api", "spotify-closed-1"): SPOTIFY_REAL_CLOSE,
    ("ashby_api", "oe-closed-1"): OPENEVIDENCE_REAL_CLOSE,
}


def _is_prod_like(url: str) -> bool:
    lowered = url.lower()
    return ".railway." in lowered or "prod" in lowered


def _enabled(conn) -> dict[str, bool]:
    cur = conn.cursor()
    cur.execute("SELECT id, enabled FROM companies")
    return {row["id"]: row["enabled"] for row in cur.fetchall()}


def _jobs(conn) -> dict[tuple[str, str], dict]:
    cur = conn.cursor()
    cur.execute("SELECT source_id, id, status, closed_on FROM job_listings")
    return {(row["source_id"], row["id"]): dict(row) for row in cur.fetchall()}


def _ts(conn, value: str):
    cur = conn.cursor()
    cur.execute("SELECT CAST(%s AS timestamptz) AS t", (value,))
    return cur.fetchone()["t"]


def _seed(conn) -> None:
    cur = conn.cursor()
    for company_id in (*DISABLED, *STILL_ENABLED):
        cur.execute(
            "INSERT INTO companies (id, display_name, ats, board_token, enabled)"
            " VALUES (%s, %s, 'ashby', %s, TRUE)",
            (company_id, company_id.title(), company_id),
        )

    # (source_id, id, company, status, closed_on, last_seen_at)
    jobs = [
        ("lever_api", "spotify-frozen-1", "spotify", "OPEN", None, "2026-12-09T05:30:20Z"),
        ("lever_api", "spotify-frozen-2", "spotify", "OPEN", None, "2026-12-09T05:00:19Z"),
        ("lever_api", "spotify-repost-1", "spotify", "OPEN", None, "2026-12-10T08:00:00Z"),
        ("lever_api", "spotify-closed-1", "spotify", "CLOSED", SPOTIFY_REAL_CLOSE, "2026-12-08T09:00:00Z"),
        ("greenhouse_api", "spotify-gh-1", "spotify", "OPEN", None, "2026-12-01T00:00:00Z"),
        ("ashby_api", "zed-frozen-1", "zed", "OPEN", None, "2026-12-01T00:04:51Z"),
        ("ashby_api", "oe-frozen-1", "openevidence", "OPEN", None, "2026-11-30T21:04:06Z"),
        ("ashby_api", "oe-closed-1", "openevidence", "CLOSED", OPENEVIDENCE_REAL_CLOSE, "2026-11-30T18:04:00Z"),
        ("lever_api", "stripe-open-1", "stripe", "OPEN", None, "2026-12-01T00:00:00Z"),
        ("greenhouse_api", "xai-open-1", "xai", "OPEN", None, "2026-12-01T01:03:00Z"),
        ("ashby_api", "cursor-open-1", "cursor", "OPEN", None, "2026-11-30T23:31:00Z"),
    ]
    for source_id, job_id, company, status, closed_on, last_seen in jobs:
        cur.execute(
            "INSERT INTO job_listings"
            " (id, title, company, url, source_id, status, closed_on,"
            "  created_at, first_seen_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s,"
            "  '2026-11-01T00:00:00Z', '2026-11-01T00:00:00Z')",
            (job_id, f"Engineer {job_id}", company,
             f"https://example.test/{job_id}", source_id, status, closed_on),
        )
        # The insert trigger stamps last_seen_at = now(); set the scrape time.
        cur.execute(
            "UPDATE job_freshness SET last_seen_at = %s WHERE source_id = %s AND id = %s",
            (last_seen, source_id, job_id),
        )
    conn.commit()


def _assert_untouched_rows(conn, jobs: dict) -> None:
    for key in UNTOUCHED_OPEN:
        assert jobs[key]["status"] == "OPEN", f"{key} was closed"
        assert jobs[key]["closed_on"] is None, f"{key} closed_on={jobs[key]['closed_on']!r}"
    for key, closed_on in REAL_CLOSES.items():
        assert jobs[key]["status"] == "CLOSED", f"{key} was re-opened"
        assert jobs[key]["closed_on"] == _ts(conn, closed_on), f"{key} closed_on moved"


def _assert_upgraded(conn) -> None:
    enabled = _enabled(conn)
    for company_id in DISABLED:
        assert enabled[company_id] is False, f"{company_id} still enabled"
    for company_id in STILL_ENABLED:
        assert enabled[company_id] is True, f"{company_id} was disabled"

    jobs = _jobs(conn)
    for key, sentinel in FROZEN.items():
        assert jobs[key]["status"] == "CLOSED", f"{key} still OPEN"
        assert jobs[key]["closed_on"] == _ts(conn, sentinel), (
            f"{key} closed_on={jobs[key]['closed_on']!r}, want {sentinel}"
        )
    _assert_untouched_rows(conn, jobs)


def _assert_downgraded(conn) -> None:
    enabled = _enabled(conn)
    for company_id in (*DISABLED, *STILL_ENABLED):
        assert enabled[company_id] is True, f"{company_id} not re-enabled"

    jobs = _jobs(conn)
    for key in FROZEN:
        assert jobs[key]["status"] == "OPEN", f"{key} not re-opened"
        assert jobs[key]["closed_on"] is None, f"{key} closed_on not cleared"
    _assert_untouched_rows(conn, jobs)


@pytest.mark.skipif(
    _is_prod_like(TEST_DB_URL),
    reason="refusing to run migration roundtrip against a prod-like TEST_DATABASE_URL",
)
def test_retire_dead_boards_migration_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    """upgrade -> assert -> downgrade -> assert full reversal -> re-upgrade ->
    assert idempotency, on a throwaway database."""
    monkeypatch.delenv("PYTEST_SCHEMA", raising=False)

    suffix = uuid.uuid4().hex[:8]
    roundtrip_db = f"migrate_retire_dead_{suffix}"
    maintenance_url = TEST_DB_URL.rsplit("/", 1)[0] + "/postgres"
    roundtrip_url = TEST_DB_URL.rsplit("/", 1)[0] + f"/{roundtrip_db}"

    maint = psycopg2.connect(maintenance_url, cursor_factory=RealDictCursor)
    maint.autocommit = True
    maint.cursor().execute(f'CREATE DATABASE "{roundtrip_db}"')
    maint.close()

    def check(assertion) -> None:
        conn = psycopg2.connect(roundtrip_url, cursor_factory=RealDictCursor)
        try:
            assertion(conn)
        finally:
            conn.close()

    try:
        from alembic import command
        from alembic.config import Config
        from sqlalchemy import create_engine

        import api.db_models as _db_models

        engine = create_engine(roundtrip_url)
        _db_models.Base.metadata.create_all(engine)
        engine.dispose()

        cfg = Config(str(_ALEMBIC_INI))
        cfg.set_main_option("sqlalchemy.url", roundtrip_url)
        cfg.set_main_option("script_location", str(_SCRIPT_LOCATION))
        cfg.config_file_name = None
        command.stamp(cfg, BASE_REV)

        check(_seed)

        command.upgrade(cfg, RETIRE_REV)
        check(_assert_upgraded)

        command.downgrade(cfg, BASE_REV)
        check(_assert_downgraded)

        command.upgrade(cfg, RETIRE_REV)
        check(_assert_upgraded)

        # Running the upgrade body again on already-upgraded data is a no-op.
        command.stamp(cfg, BASE_REV)
        command.upgrade(cfg, RETIRE_REV)
        check(_assert_upgraded)
    finally:
        try:
            maint = psycopg2.connect(maintenance_url, cursor_factory=RealDictCursor)
            maint.autocommit = True
            maint_cur = maint.cursor()
            maint_cur.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity"
                " WHERE datname = %s AND pid <> pg_backend_pid()",
                (roundtrip_db,),
            )
            maint_cur.execute(f'DROP DATABASE IF EXISTS "{roundtrip_db}"')
            maint.close()
        except Exception as drop_exc:
            logging.getLogger(__name__).error(
                "Failed to drop roundtrip test database %s during teardown: %s",
                roundtrip_db,
                drop_exc,
            )
