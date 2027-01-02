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

from . import environment, postgres
from .checkout import CACHE, REPO, Checkout, locked

PREFIX = "jvn_template_"
_KEEP = 3
# The code whose migrations and labelling rules the template is built with.
_CODE = ("alembic.ini", "src/backend/alembic", "src/backend/api", "scripts")
_OWN_FILES = ("pre_alembic.sql", "load_sample.py", "template.py")


def main_commit() -> str:
    """Where this branch left ``main``. Without an ``origin/main``, the branch itself."""
    base = _git("merge-base", "HEAD", "origin/main")
    return (base or _git("rev-parse", "HEAD") or b"").decode().strip()


def ensure(sample: Path) -> str:
    """The name of a template holding ``sample``, built if there is none yet."""
    commit = main_commit()
    name = PREFIX + _fingerprint(commit, sample)
    with locked("template"):
        if not (postgres.exists(name) and _report_file(name).exists()):
            print("Building the database once: every migration, then the jobs", flush=True)
            _build(name, commit, sample)
            _drop_old(keep=name)
    return name


def report(name: str) -> dict[str, Any]:
    """What the loader said about this template."""
    answer: dict[str, Any] = json.loads(_report_file(name).read_text())
    return answer


def copy_for(checkout: Checkout, template: str, *, run_cwd: Path) -> None:
    """Replace the checkout's database with a fresh copy, migrated to its own code."""
    database = checkout.database()
    with locked("template"):
        postgres.drop(database)
        postgres.create(database, template)
    prepare(checkout, "new", run_cwd=run_cwd)


def prepare(checkout: Checkout, mode: str, *, run_cwd: Path) -> None:
    _run("dev.local.prepare", mode, code=checkout.path, database=checkout.database(), cwd=run_cwd)


def _build(name: str, commit: str, sample: Path) -> None:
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
        answer = _run("dev.local.load_sample", str(sample), code=code, database=unfinished, cwd=cwd)
    _report_file(name).write_text(answer.splitlines()[-1])
    postgres.drop(name)
    postgres.query(f'ALTER DATABASE "{unfinished}" RENAME TO "{name}"')


def _drop_old(*, keep: str) -> None:
    """A copy does not need its template any more, so old ones are only disk space."""
    newest_first = sorted(
        (name for name in postgres.databases(PREFIX) if name != keep),
        key=lambda name: _report_file(name).stat().st_mtime if _report_file(name).exists() else 0,
        reverse=True,
    )
    for name in newest_first[_KEEP - 1 :]:
        postgres.drop(name)
        _report_file(name).unlink(missing_ok=True)


def _fingerprint(commit: str, sample: Path) -> str:
    parts = hashlib.sha256()
    for path in _CODE:
        parts.update(_git("rev-parse", f"{commit}:{path}") or b"")
    for file in (sample, *(REPO / "dev" / "local" / own for own in _OWN_FILES)):
        parts.update(file.read_bytes())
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
