"""Against the local Postgres, so these need ``./local up`` to have run once."""

from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import asynccontextmanager

import psycopg2
import pytest
from fastapi import FastAPI

from dev.local import environment, migration_log, postgres, sample, template
from dev.local.checkout import DATABASE_PREFIX, REPO, Checkout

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


def test_an_edit_of_a_migration_of_main_is_reported_on_a_fresh_copy(tmp_path):
    """The copy comes with main's migrations already run, so the edit never ran."""
    copy = Checkout(tmp_path, 0)
    versions = tmp_path / "alembic" / "versions"
    shutil.copytree(migration_log.VERSIONS.parent, versions.parent)
    (edited,) = versions.glob("*91337142414f*.py")
    edited.write_text(edited.read_text() + "\n# edited\n")
    try:
        template.copy_for(copy, sample.INVENTED)
        for _ in range(2):
            migration_log.note(environment.database_url(copy.database()), versions)
            assert edited.name in migration_log.changed_since_it_ran(copy.database(), versions)
    finally:
        postgres.drop(copy.database())


def test_a_reset_runs_an_edited_migration_only_if_main_does_not_have_it(tmp_path):
    (on_main,) = migration_log.VERSIONS.glob("*91337142414f*.py")
    assert template.reset_runs(on_main.name)

    for name in (on_main.name, "new_here.py"):
        (tmp_path / name).write_text("edited")
    assert not template.reset_runs(on_main.name, tmp_path)
    assert template.reset_runs("new_here.py", tmp_path)


def test_a_migration_saved_while_they_ran_is_reported(database, tmp_path):
    """Nobody can tell which version ran, and the next start must not take it for fine."""
    versions = tmp_path / "versions"
    versions.mkdir()
    (tmp_path / "env.py").touch()
    _migration(versions, "one", None)
    _migration(versions, "two", "one")
    began = time.time()
    os.utime(versions / "one.py", (began - 60, began - 60))
    os.utime(versions / "two.py", (began + 1, began + 1))
    postgres.query("CREATE TABLE alembic_version AS SELECT 'two' AS version_num", database)

    url = environment.database_url(database)
    for started in (began, began + 60):
        migration_log.note(url, versions, started=started)
        assert migration_log.changed_since_it_ran(database, versions) == ["two.py"]


_RUN_THE_FIRST_MIGRATION = "CREATE TABLE alembic_version AS SELECT '91337142414f' AS version_num"


def _recorded(database: str) -> list[str]:
    return [file for (file,) in postgres.query("SELECT file FROM local_stack.migrations_ran", database)]


@pytest.mark.parametrize("fails", [False, True])
def test_a_start_records_its_migrations_even_if_it_fails_later(database, monkeypatch, fails):
    monkeypatch.setenv("DATABASE_URL", environment.database_url(database))
    from api.config import settings

    from dev.local.stack_app import note_migrations

    monkeypatch.setattr(settings, "database_url", environment.database_url(database))
    seen = []

    @asynccontextmanager
    async def start(_):
        postgres.query(_RUN_THE_FIRST_MIGRATION, database)
        if fails:
            raise RuntimeError("no queue")
        yield {"from": "the app"}
        seen.append("stopped")

    app = FastAPI(lifespan=start)
    note_migrations(app)

    async def run():
        async with app.router.lifespan_context(app) as state:
            seen.append(state["from"])

    if fails:
        with pytest.raises(RuntimeError, match="no queue"):
            asyncio.run(run())
    else:
        asyncio.run(run())
        assert seen == ["the app", "stopped"]
    assert _recorded(database) == ["20260419_040255_91337142414f_baseline.py"]


@pytest.mark.parametrize(
    ("revision", "recorded"),
    [
        ("91337142414f", ["20260419_040255_91337142414f_baseline.py"]),
        # Alembic cannot load the history of this one, and neither can the record.
        ("from_another_branch", None),
    ],
)
def test_a_scraper_that_fails_is_reported_and_its_migrations_recorded(database, tmp_path, revision, recorded):
    postgres.query(
        "CREATE TABLE job_listings (source_id text, id text, title text, location text, url text,"
        " status text, details json, company text)",
        database,
    )
    run_migration = f"CREATE TABLE alembic_version AS SELECT '{revision}' AS version_num"
    (tmp_path / "run_scraper.py").write_text(
        "import sys, psycopg2\n"
        "conn = psycopg2.connect(sys.argv[sys.argv.index('--db-url') + 1])\n"
        f"conn.cursor().execute({run_migration!r})\n"
        "conn.commit()\n"
        "sys.exit(1)\n"
    )
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    answer = subprocess.run(
        [sys.executable, "-m", "dev.local.background", "scraper", "apple"],
        env=environment.stack(Checkout(REPO, 0), database=database) | {"SCRAPER_SCRIPTS_PATH": str(tmp_path)},
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    assert answer.stderr.splitlines()[-1].startswith("error: the scraper stopped (1)")
    if recorded:
        assert _recorded(database) == recorded
