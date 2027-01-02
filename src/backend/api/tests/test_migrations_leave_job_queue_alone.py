"""Migrations against a database that also holds the job queue, as production does.

The queue's tables belong to Procrastinate, which creates them at boot, so
``db_models`` knows nothing of them. Autogenerate reads that as "these tables were
removed" and used to write DROPs for them. Such a migration looks harmless: a fresh
database has no queue yet, and the app makes the tables again. In production it would
delete every queued job.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import psycopg2
import pytest
from alembic import command
from alembic.config import Config
from procrastinate.schema import SchemaManager
from psycopg2 import sql
from sqlalchemy.engine import make_url

from .conftest import TEST_DB_URL

_REPO = Path(__file__).resolve().parents[4]

# Everything of the queue's, by the id Postgres gave it: one that is dropped and made
# again has another id.
_QUEUE_OBJECTS = """
SELECT c.relname, c.oid FROM pg_class c
 WHERE c.relnamespace = 'public'::regnamespace AND c.relname LIKE 'procrastinate%'
"""


@pytest.fixture(scope="module")
def migrated() -> Iterator[tuple[str, dict[str, int], dict[str, int]]]:
    """A database that had a queue before the first migration ran: its address, and
    the queue's tables and indexes before and after every migration."""
    base = make_url(TEST_DB_URL)
    name = f"{base.database}_queue"
    url = base.set(database=name).render_as_string(hide_password=False)
    admin = psycopg2.connect(TEST_DB_URL)
    admin.autocommit = True
    drop = sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name))
    try:
        with admin.cursor() as cur:
            cur.execute(drop)
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        _run(url, (_REPO / "dev" / "local" / "pre_alembic.sql").read_text())
        before = _run(url, SchemaManager.get_schema())
        with pytest.MonkeyPatch.context() as patch:
            patch.delenv("PYTEST_SCHEMA", raising=False)
            command.upgrade(_config(url), "head")
        yield url, before, _run(url, "")
    finally:
        with admin.cursor() as cur:
            cur.execute(drop)
        admin.close()


def _config(url: str) -> Config:
    config = Config(str(_REPO / "alembic.ini"))
    config.set_main_option("script_location", str(_REPO / "src" / "backend" / "alembic"))
    config.set_main_option("sqlalchemy.url", url)
    # Keeps env.py from reconfiguring the logging of the whole test run.
    config.config_file_name = None
    return config


def _run(url: str, statements: str) -> dict[str, int]:
    conn = psycopg2.connect(url)
    try:
        with conn, conn.cursor() as cur:
            if statements:
                cur.execute(statements)
            cur.execute(_QUEUE_OBJECTS)
            return dict(cur.fetchall())
    finally:
        conn.close()


def test_no_migration_drops_a_table_or_index_of_the_queue(migrated):
    _, before, after = migrated
    assert "procrastinate_jobs" in before
    assert after == before


def test_autogenerate_sees_nothing_to_do(migrated, monkeypatch):
    """``alembic check`` is autogenerate without the file, so this covers both."""
    monkeypatch.delenv("PYTEST_SCHEMA", raising=False)
    command.check(_config(migrated[0]))
