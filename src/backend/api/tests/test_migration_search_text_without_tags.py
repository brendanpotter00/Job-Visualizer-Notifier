"""The `8d7dbb735baa` migration: `search_text` loses the keyword tags.

One round trip in its own throwaway database, plus the case that decides whether
it is safe next to a running scraper: a row somebody else holds is skipped, then
done once it is free.
"""

from __future__ import annotations

import importlib.util
import os
import threading
import uuid
from pathlib import Path

import psycopg2
import pytest
from psycopg2.extras import RealDictCursor

from scripts.shared.database import SEARCH_TEXT_EXPR

from .conftest import _insert_job, _insert_job_tag, _make_job

_REPO_ROOT = Path(__file__).resolve().parents[4]
_ALEMBIC_INI = _REPO_ROOT / "alembic.ini"
_SCRIPT_LOCATION = _REPO_ROOT / "src" / "backend" / "alembic"

TEST_DB_URL = os.environ.get(
    "TEST_DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/jobscraper"
)
_PARENT = "1bf2bb35c75b"
_REV = "8d7dbb735baa"

pytestmark = pytest.mark.skipif(
    ".railway." in TEST_DB_URL.lower() or "prod" in TEST_DB_URL.lower(),
    reason="refusing to run a migration against a prod-like TEST_DATABASE_URL",
)


def _load_migration():
    path = next((_SCRIPT_LOCATION / "versions").glob(f"*{_REV}*.py"))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MIG = _load_migration()


def _connect(url: str):
    return psycopg2.connect(url, cursor_factory=RealDictCursor)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch):
    """A throwaway database at the parent revision, holding old-style rows."""
    monkeypatch.delenv("PYTEST_SCHEMA", raising=False)
    db = f"migrate_search_text_{uuid.uuid4().hex[:8]}"
    base = TEST_DB_URL.rsplit("/", 1)[0]
    url = f"{base}/{db}"

    def maintenance(*statements):
        conn = psycopg2.connect(f"{base}/postgres")
        conn.autocommit = True
        for statement, params in statements:
            conn.cursor().execute(statement, params)
        conn.close()

    maintenance((f'CREATE DATABASE "{db}"', None))
    monkeypatch.setenv("DATABASE_URL", url)

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine

    from api.db_models import Base

    try:
        engine = create_engine(url)
        Base.metadata.create_all(engine)
        engine.dispose()
        cfg = Config(str(_ALEMBIC_INI))
        cfg.set_main_option("sqlalchemy.url", url)
        cfg.set_main_option("script_location", str(_SCRIPT_LOCATION))
        cfg.config_file_name = None
        command.stamp(cfg, _PARENT)

        conn = _connect(url)
        for job_id, status, tags in [
            ("open", "OPEN", ("python", "aws")),
            ("closed", "CLOSED", ("sql",)),
            ("untagged", "OPEN", ()),
            ("no-text", "OPEN", ("go",)),
        ]:
            _insert_job(conn, _make_job({
                "id": job_id, "source_id": "mig", "status": status,
                "title": "Backend Engineer", "location": "Austin, TX", "company": "acme",
            }))
            for tag in tags:
                _insert_job_tag(conn, "mig", job_id, tag)
        # The same id under another source, with no tags of its own.
        _insert_job(conn, _make_job({
            "id": "open", "source_id": "other", "title": "Chef", "location": None,
            "company": "acme",
        }))
        conn.cursor().execute(
            f"UPDATE job_listings jl SET search_text = {MIG._WITH_TAGS} WHERE id <> 'no-text'"
        )
        conn.commit()
        conn.close()
        yield url, cfg, command
    finally:
        maintenance(
            ("SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
             "WHERE datname = %s AND pid <> pg_backend_pid()", (db,)),
            (f'DROP DATABASE IF EXISTS "{db}"', None),
        )


def _state(url: str) -> tuple[dict, int]:
    conn = _connect(url)
    try:
        cur = conn.cursor()
        cur.execute("SELECT source_id, id, search_text FROM job_listings")
        texts = {(r["source_id"], r["id"]): r["search_text"] for r in cur.fetchall()}
        cur.execute("SELECT count(*) AS n FROM job_tags")
        return texts, cur.fetchone()["n"]
    finally:
        conn.close()


_BASE = "backend engineer\naustin, tx\nacme\n"


def test_the_frozen_text_is_what_the_scrapers_write():
    assert MIG._WITHOUT_TAGS == SEARCH_TEXT_EXPR


def test_round_trip(world):
    url, cfg, command = world
    before, tags = _state(url)
    assert before[("mig", "open")] == f"{_BASE}aws\npython"

    command.upgrade(cfg, _REV)
    after, tags_after = _state(url)
    assert after[("mig", "open")] == _BASE
    assert after[("mig", "closed")] == _BASE
    # No stored tags, or no stored text: not touched.
    for key in [("mig", "untagged"), ("mig", "no-text"), ("other", "open")]:
        assert after[key] == before[key]
    assert tags_after == tags == 4  # nothing is deleted

    # Safe to run twice.
    command.stamp(cfg, _PARENT)
    command.upgrade(cfg, _REV)
    assert _state(url) == (after, tags)

    # The way back: the old text, rebuilt from the stored tags.
    command.downgrade(cfg, _PARENT)
    assert _state(url) == (before, tags)


def test_a_locked_job_is_skipped_then_done(world, monkeypatch: pytest.MonkeyPatch):
    """A scraper holds the row: the first pass must not wait for it, and a later
    pass must still rewrite it."""
    url, _cfg, _command = world
    scraper = _connect(url)
    scraper.cursor().execute(
        "UPDATE job_listings SET title = 'Data Engineer' WHERE source_id = 'mig' AND id = 'open'"
    )
    passes = []

    def released_between_passes(_seconds):
        passes.append(_state(url)[0])
        scraper.commit()

    monkeypatch.setattr(MIG.time, "sleep", released_between_passes)
    engine = _engine(url)
    worker = threading.Thread(target=_rebuild, args=(engine,))
    worker.start()
    worker.join(timeout=30)
    assert not worker.is_alive(), "the rebuild waited for a locked row"
    engine.dispose()
    scraper.close()

    assert len(passes) == 1
    assert passes[0][("mig", "closed")] == _BASE  # the free one was done at once
    assert passes[0][("mig", "open")] == f"{_BASE}aws\npython"
    # Rebuilt from the title the scraper committed, not from the old one.
    assert _state(url)[0][("mig", "open")] == "data engineer\naustin, tx\nacme\n"


def test_a_job_that_stays_locked_fails_loudly(world, monkeypatch: pytest.MonkeyPatch):
    url, _cfg, _command = world
    scraper = _connect(url)
    scraper.cursor().execute(
        "SELECT 1 FROM job_listings WHERE source_id = 'mig' AND id = 'open' FOR UPDATE"
    )
    monkeypatch.setattr(MIG.time, "sleep", lambda _seconds: None)
    engine = _engine(url)
    try:
        with pytest.raises(RuntimeError, match="1 job\\(s\\) still locked"):
            _rebuild(engine)
    finally:
        scraper.close()
        engine.dispose()


def _engine(url: str):
    from sqlalchemy import create_engine

    return create_engine(url, isolation_level="AUTOCOMMIT")


def _rebuild(engine) -> None:
    with engine.connect() as bind:
        MIG.rebuild_search_text(bind, MIG._WITHOUT_TAGS)
