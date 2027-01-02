"""Databases that are ready to copy: the schema of ``main`` with the sample in it.

Copying one takes well under a second. They are shared by every checkout on the
machine, and the name says what went in, so a change to any of it makes a new one.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import tarfile
import tempfile
from io import BytesIO
from pathlib import Path
from typing import Any

from . import environment, migration_log, postgres
from .checkout import CACHE, REPO, Checkout, locked

PREFIX = "jvn_template_"
_KEEP = 6
# The code whose migrations and labelling rules the template is built with.
_CODE = ("alembic.ini", "src/backend/alembic", "src/backend/api", "scripts")
_OWN_FILES = ("pre_alembic.sql", "load_sample.py", "migration_log.py", "template.py")


def merge_base() -> str | None:
    """Where this branch left ``main``. None without an ``origin/main``."""
    base = _git("merge-base", "HEAD", "origin/main")
    return base.decode().strip() if base else None


def main_commit() -> str:
    return merge_base() or (_git("rev-parse", "HEAD") or b"").decode().strip()


def reset_runs(migration: str, versions: Path = migration_log.VERSIONS) -> bool:
    """Whether a fresh database would run this file as it is now. Not if it differs from
    ``main``'s, because the template has run that one."""
    path = migration_log.VERSIONS.relative_to(REPO) / migration
    on_main = _git("show", f"{main_commit()}:{path}")
    return on_main is None or on_main == (versions / migration).read_bytes()


def copy_for(checkout: Checkout, sample: Path | None, section: str | None = None) -> dict[str, Any]:
    """Replace the checkout's database, or that of a section, with a fresh copy, for
    ``prepare`` to finish. Without a sample it holds what the migrations put in.

    Returns what the loader said. One lock around all of it, so that no other checkout
    removes the template in between.
    """
    commit = main_commit()
    name = PREFIX + _fingerprint(commit, sample)
    report = _report_file(name)
    with locked("template"):
        if not (postgres.exists(name) and report.exists()):
            print("Building the database once: every migration, then the jobs if any", flush=True)
            _build(name, commit, sample)
        report.touch()
        _drop_old()
        postgres.drop(checkout.database(section))
        postgres.create(checkout.database(section), name)
        answer: dict[str, Any] = json.loads(report.read_text())
    return answer


def prepare(checkout: Checkout, mode: str, *, run_cwd: Path, section: str | None = None) -> None:
    database = checkout.database(section)
    _run("dev.local.prepare", mode, code=checkout.path, database=database, cwd=run_cwd)


def _build(name: str, commit: str, sample: Path | None) -> None:
    unfinished = f"{name}_building"
    postgres.drop(unfinished)
    postgres.create(unfinished)
    postgres.query((REPO / "dev" / "local" / "pre_alembic.sql").read_text(), unfinished)
    with tempfile.TemporaryDirectory(prefix="jvn-local-") as scratch:
        code = Path(scratch, "main")
        archive = _git("archive", commit, *_CODE)
        if archive is None:
            raise postgres.Failure(f"could not read commit {commit}: run git fetch")
        with tarfile.open(fileobj=BytesIO(archive)) as tar:
            tar.extractall(code, filter="data")
        cwd = Path(scratch, "cwd")
        cwd.mkdir()
        file = [str(sample)] if sample else []
        answer = _run("dev.local.load_sample", *file, code=code, database=unfinished, cwd=cwd)
    _report_file(name).write_text(answer.splitlines()[-1])
    postgres.drop(name)
    postgres.query(f'ALTER DATABASE "{unfinished}" RENAME TO "{name}"')


def _drop_old() -> None:
    """Keep the ones used last. A copy does not need its template any more, so the
    others are only disk space."""
    used = {name: _report_file(name) for name in postgres.databases(PREFIX)}
    newest_first = sorted(
        used, key=lambda name: used[name].stat().st_mtime if used[name].exists() else 0, reverse=True
    )
    for name in newest_first[_KEEP:]:
        postgres.drop(name)
        used[name].unlink(missing_ok=True)


def _fingerprint(commit: str, sample: Path | None) -> str:
    parts = hashlib.sha256()
    for path in _CODE:
        parts.update(_git("rev-parse", f"{commit}:{path}") or b"")
    for file in (sample, *(REPO / "dev" / "local" / own for own in _OWN_FILES)):
        parts.update(file.read_bytes() if file else b"no sample")
    return parts.hexdigest()[:12]


def _report_file(name: str) -> Path:
    return CACHE / f"{name}.json"


def _run(module: str, *args: str, code: Path, database: str, cwd: Path) -> str:
    """Run one of our modules against the backend in ``code``."""
    done = subprocess.run(
        [REPO / ".venv" / "bin" / "python", "-m", module, *args],
        env=environment.python(code, database),
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        raise postgres.Failure(f"{module} failed:\n{done.stderr.strip()[-3000:]}")
    return done.stdout


def _git(*args: str) -> bytes | None:
    done = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, check=False)
    return done.stdout if done.returncode == 0 else None
