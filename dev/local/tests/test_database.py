"""Against the local Postgres, so these need ``./local up`` to have run once."""

from __future__ import annotations

import os
from collections.abc import Iterator

import psycopg2
import pytest

from dev.local import environment, migration_log, postgres
from dev.local.checkout import DATABASE_PREFIX

NAME = f"{DATABASE_PREFIX}devtests_{os.getpid()}"


@pytest.fixture
def database() -> Iterator[str]:
    postgres.drop(NAME)
    postgres.create(NAME)
    yield NAME
    postgres.drop(NAME)


def test_moving_the_dates_leaves_open_jobs_open(database, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", environment.database_url(database))
    from dev.local.prepare import make_recent

    conn = psycopg2.connect(environment.database_url(database))
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE job_listings (id text, first_seen_at timestamptz, posted_on timestamptz,
                                       created_at timestamptz, closed_on timestamptz);
            CREATE TABLE job_freshness (last_seen_at timestamptz);
            INSERT INTO job_listings VALUES
              ('open',   now() - interval '3 days', NULL, now() - interval '3 days', NULL),
              ('closed', now() - interval '9 days', NULL, now() - interval '9 days', now() - interval '4 days');
            """
        )
    make_recent(conn)
    with conn.cursor() as cur:
        cur.execute("SELECT id, closed_on IS NULL, now() - first_seen_at < '1 hour' FROM job_listings")
        assert sorted(cur.fetchall()) == [("closed", False, False), ("open", True, True)]
    conn.close()


def _migration(versions, name: str, after: str | None, body: str = "pass") -> None:
    (versions / f"{name}.py").write_text(
        f"revision = {name!r}\ndown_revision = {after!r}\ndef upgrade():\n    {body}\n"
    )


def test_a_migration_edited_after_it_ran_is_reported(database, tmp_path):
    versions = tmp_path / "versions"
    versions.mkdir()
    (tmp_path / "env.py").touch()
    _migration(versions, "one", None)
    _migration(versions, "two", "one")
    _migration(versions, "not_run_yet", "two")
    postgres.query("CREATE TABLE alembic_version AS SELECT 'two' AS version_num", database)
    assert migration_log.changed_since_it_ran(database, versions) == []

    url = environment.database_url(database)
    migration_log.note(url, versions)
    assert migration_log.changed_since_it_ran(database, versions) == []

    for name, after in (("two", "one"), ("not_run_yet", "two")):
        _migration(versions, name, after, "print('edited')")
    assert migration_log.changed_since_it_ran(database, versions) == ["two.py"]
    # Starting again does not run it again, so it must not look fine from then on.
    migration_log.note(url, versions)
    assert migration_log.changed_since_it_ran(database, versions) == ["two.py"]
