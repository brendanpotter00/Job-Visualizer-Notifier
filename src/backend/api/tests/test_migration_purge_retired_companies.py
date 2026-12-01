"""The `87e18dac1a0d` migration: the five soft-disabled companies are deleted.

Runs in its own throwaway database (like `test_migration_split_finance_accounting.py`):
stamp the parent, seed a retired company with every kind of dependent row plus a
live control company, upgrade, and check that only the retired company's rows
are gone. Then run it again (no-op) and downgrade (pointer only).
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import sys
import uuid
from pathlib import Path

import psycopg2
import pytest
from psycopg2.extras import RealDictCursor

from .conftest import _insert_job, _make_job

_REPO_ROOT = Path(__file__).resolve().parents[4]
_ALEMBIC_INI = _REPO_ROOT / "alembic.ini"
_SCRIPT_LOCATION = _REPO_ROOT / "src" / "backend" / "alembic"
_SRC_BACKEND = _REPO_ROOT / "src" / "backend"
if str(_SRC_BACKEND) not in sys.path:
    sys.path.insert(0, str(_SRC_BACKEND))

TEST_DB_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/jobscraper"
)
_PARENT = "0b546c556b05"
_REV = "87e18dac1a0d"


def _load(pattern: str):
    path = next((_SCRIPT_LOCATION / "versions").glob(pattern))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MIG = _load("*purge_retired_companies*.py")


def test_it_targets_exactly_the_five_soft_disabled_companies():
    assert MIG.RETIRED_IDS == ["unity3d", "poke", "console", "yutori", "accomplish"]
    assert MIG.down_revision == _PARENT


def _is_prod_like(url: str) -> bool:
    lowered = url.lower()
    return ".railway." in lowered or "prod" in lowered


def _seed_world(conn) -> None:
    cur = conn.cursor()
    for cid, enabled in [
        ("unity3d", False),   # retired: purged
        ("console", False),   # retired, no jobs: purged
        ("yutori", True),     # turned back on out of band: SKIPPED
        ("boltz", True),      # live control: untouched
    ]:
        cur.execute(
            "INSERT INTO companies (id, display_name, ats, board_token, enabled) "
            "VALUES (%s, %s, 'greenhouse', %s, %s)",
            (cid, cid.title(), cid, enabled),
        )
    cur.execute(
        "INSERT INTO locations (id, canonical_name, kind) VALUES (1, 'Remote', 'remote')"
    )
    cur.execute(
        "INSERT INTO company_categories (slug, label, definition) "
        "VALUES ('games', 'Games', 'x')"
    )
    for uid in ("u-both", "u-only-unity"):
        cur.execute(
            "INSERT INTO users (id, auth0_id, email, created_at, updated_at) "
            "VALUES (%s, %s, %s, now()::text, now()::text)",
            (uid, f"auth0|{uid}", f"{uid}@example.test"),
        )
    conn.commit()

    # "shared" is the same job id on two companies: unity3d's location row for
    # it must go, boltz's (same id, same location) must stay.
    for jid, company, source in [
        ("u-open", "unity3d", "greenhouse_api"),
        ("u-closed", "unity3d", "greenhouse_api"),
        ("shared", "unity3d", "greenhouse_api"),
        ("b-open", "boltz", "ashby_api"),
        ("shared", "boltz", "ashby_api"),
        ("y-open", "yutori", "ashby_api"),
    ]:
        _insert_job(conn, _make_job({
            "id": jid, "company": company, "source_id": source,
            "status": "CLOSED" if jid.endswith("closed") else "OPEN",
        }))
        cur.execute(
            "INSERT INTO job_tags (source_id, job_listing_id, tag) VALUES (%s, %s, 'go')",
            (source, jid),
        )
        cur.execute(
            "INSERT INTO job_enrichment (source_id, job_listing_id) VALUES (%s, %s)",
            (source, jid),
        )
        cur.execute(
            "INSERT INTO job_locations (job_listing_id, normalized_location_id) "
            "VALUES (%s, 1) ON CONFLICT DO NOTHING",
            (jid,),
        )
    for run_id, company in [("r-unity", "unity3d"), ("r-boltz", "boltz")]:
        cur.execute(
            "INSERT INTO scrape_runs (run_id, company, started_at, mode) "
            "VALUES (%s, %s, now()::text, 'incremental')",
            (run_id, company),
        )
    for uid, cid in [("u-both", "unity3d"), ("u-both", "boltz"), ("u-only-unity", "unity3d")]:
        cur.execute(
            "INSERT INTO user_enabled_companies (user_id, company_id) VALUES (%s, %s)",
            (uid, cid),
        )
    for cid in ("unity3d", "boltz"):
        cur.execute(
            "INSERT INTO company_category_members (category_slug, company_id, position) "
            "VALUES ('games', %s, 0)",
            (cid,),
        )
    cur.execute(
        "INSERT INTO job_apply_clicks (user_id, source_id, job_id, surface) "
        "VALUES ('u-both', 'greenhouse_api', 'u-open', 'recent')"
    )
    for cid in ("unity3d", "boltz"):
        cur.execute(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, args) "
            "VALUES ('greenhouse_fetch', 'fetch_greenhouse_company', "
            "jsonb_build_object('company_id', %s::text, 'board_token', %s::text))",
            (cid, cid),
        )
    conn.commit()


def _rows(conn, sql: str) -> list[tuple]:
    cur = conn.cursor()
    cur.execute(sql)
    return sorted(tuple(r.values()) for r in cur.fetchall())


def _snapshot(conn) -> dict:
    return {
        "companies": _rows(conn, "SELECT id FROM companies"),
        "jobs": _rows(conn, "SELECT company, id FROM job_listings"),
        "freshness": _rows(conn, "SELECT source_id, id FROM job_freshness"),
        "tags": _rows(conn, "SELECT source_id, job_listing_id FROM job_tags"),
        "enrichment": _rows(conn, "SELECT source_id, job_listing_id FROM job_enrichment"),
        "locations": _rows(conn, "SELECT job_listing_id FROM job_locations"),
        "runs": _rows(conn, "SELECT company FROM scrape_runs"),
        "picks": _rows(conn, "SELECT user_id, company_id FROM user_enabled_companies"),
        "members": _rows(conn, "SELECT company_id FROM company_category_members"),
        "clicks": _rows(conn, "SELECT job_id FROM job_apply_clicks"),
        "queue": _rows(conn, "SELECT args->>'company_id', status::text FROM procrastinate_jobs"),
    }


AFTER = {
    "companies": [("boltz",), ("yutori",)],
    "jobs": [("boltz", "b-open"), ("boltz", "shared"), ("yutori", "y-open")],
    "freshness": [("ashby_api", "b-open"), ("ashby_api", "shared"), ("ashby_api", "y-open")],
    "tags": [("ashby_api", "b-open"), ("ashby_api", "shared"), ("ashby_api", "y-open")],
    "enrichment": [("ashby_api", "b-open"), ("ashby_api", "shared"), ("ashby_api", "y-open")],
    # "shared" survives: boltz still has a listing with that id.
    "locations": [("b-open",), ("shared",), ("y-open",)],
    "runs": [("boltz",)],
    # u-only-unity is left with no picks, which means "all companies".
    "picks": [("u-both", "boltz")],
    "members": [("boltz",)],
    # A click is a historical fact: kept even though its listing is gone.
    "clicks": [("u-open",)],
    "queue": [("boltz", "todo"), ("unity3d", "cancelled")],
}


@pytest.mark.skipif(
    _is_prod_like(TEST_DB_URL),
    reason="refusing to run migration roundtrip against a prod-like TEST_DATABASE_URL",
)
def test_upgrade_purges_only_retired_companies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PYTEST_SCHEMA", raising=False)
    db = f"migrate_purge_retired_{uuid.uuid4().hex[:8]}"
    maintenance_url = TEST_DB_URL.rsplit("/", 1)[0] + "/postgres"
    maint = psycopg2.connect(maintenance_url)
    maint.autocommit = True
    maint.cursor().execute(f'CREATE DATABASE "{db}"')
    maint.close()
    url = TEST_DB_URL.rsplit("/", 1)[0] + f"/{db}"
    monkeypatch.setenv("DATABASE_URL", url)

    import procrastinate as _procrastinate
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine

    from api.db_models import Base

    def connect():
        return psycopg2.connect(url, cursor_factory=RealDictCursor)

    try:
        engine = create_engine(url)
        Base.metadata.create_all(engine)
        engine.dispose()

        conn = connect()
        try:
            schema_sql = pathlib.Path(_procrastinate.__file__).parent / "sql" / "schema.sql"
            conn.cursor().execute(schema_sql.read_text())
            conn.commit()
            _seed_world(conn)
        finally:
            conn.close()

        cfg = Config(str(_ALEMBIC_INI))
        cfg.set_main_option("sqlalchemy.url", url)
        cfg.set_main_option("script_location", str(_SCRIPT_LOCATION))
        cfg.config_file_name = None
        command.stamp(cfg, _PARENT)
        command.upgrade(cfg, _REV)

        conn = connect()
        try:
            assert _snapshot(conn) == AFTER
        finally:
            conn.close()

        # SAFE TO RUN TWICE: nothing left to purge, nothing else touched.
        command.stamp(cfg, _PARENT)
        command.upgrade(cfg, _REV)
        conn = connect()
        try:
            assert _snapshot(conn) == AFTER
        finally:
            conn.close()

        # Downgrade only moves the pointer; nothing comes back.
        command.downgrade(cfg, _PARENT)
        conn = connect()
        try:
            assert _snapshot(conn) == AFTER
        finally:
            conn.close()
    finally:
        maint = psycopg2.connect(maintenance_url)
        maint.autocommit = True
        cur = maint.cursor()
        cur.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
            "WHERE datname = %s AND pid <> pg_backend_pid()",
            (db,),
        )
        cur.execute(f'DROP DATABASE IF EXISTS "{db}"')
        maint.close()
