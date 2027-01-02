"""Which migration files ran on a local database, and what was in them.

A migration runs once. Edit one that already ran and nothing happens, here or
anywhere, and nothing says so. This remembers each file so that ``./local`` can.

Kept in a schema of its own in the database, so it goes when the database goes, and
Alembic, which compares ``public``, does not see it.
"""

from __future__ import annotations

import contextlib
import hashlib
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

from . import postgres
from .checkout import REPO

VERSIONS = REPO / "src" / "backend" / "alembic" / "versions"
# Equal to no file's digest, so the file counts as changed.
_UNSURE = "saved while the migrations ran"


def changed_since_it_ran(database: str, versions: Path = VERSIONS) -> list[str]:
    """Migration files that no longer say what they said when they ran. Standard
    library only: ``./local status`` needs it."""
    if postgres.query("SELECT to_regclass('local_stack.migrations_ran') IS NOT NULL", database) != [["t"]]:
        return []
    ran = postgres.query("SELECT file, digest FROM local_stack.migrations_ran ORDER BY file", database)
    return [
        file for file, digest in ran if (versions / file).exists() and _digest(versions / file) != digest
    ]


@contextlib.contextmanager
def noting(database_url: str) -> Iterator[None]:
    """Around anything that runs migrations. If it fails, those before the failure did
    run, but that failure is the one to report."""
    started = time.time()
    try:
        yield
    except BaseException:
        with contextlib.suppress(Exception):
            note(database_url, started=started)
        raise
    note(database_url, started=started)


def note(database_url: str, versions: Path = VERSIONS, *, started: float | None = None) -> None:
    """Remember every file that has run on this database by now.

    ``started`` is when the migrations began: a file saved after that may not be what
    ran, so it is reported as changed.
    """
    import psycopg2
    from alembic.script import ScriptDirectory

    started = time.time() if started is None else started
    with closing(psycopg2.connect(database_url)) as conn, conn, conn.cursor() as cur:
        cur.execute("CREATE SCHEMA IF NOT EXISTS local_stack")
        cur.execute(
            "CREATE TABLE IF NOT EXISTS local_stack.migrations_ran"
            " (file text PRIMARY KEY, digest text NOT NULL)"
        )
        cur.execute("SELECT file FROM local_stack.migrations_ran")
        known = {file for (file,) in cur.fetchall()}
        if known >= {file.name for file in versions.glob("*.py")}:
            return
        cur.execute("SELECT version_num FROM alembic_version")
        head = cur.fetchone()
        if head is None:
            return
        for revision in ScriptDirectory(str(versions.parent)).iterate_revisions(head[0], "base"):
            file = Path(revision.path)
            if file.name not in known:
                digest = _digest(file) if file.stat().st_mtime <= started else _UNSURE
                cur.execute("INSERT INTO local_stack.migrations_ran VALUES (%s, %s)", (file.name, digest))


def _digest(file: Path) -> str:
    return hashlib.sha256(file.read_bytes()).hexdigest()
