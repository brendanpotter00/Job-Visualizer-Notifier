"""Runs Alembic migrations in-process during backend startup.

Replaces the old hand-rolled migration runner that lived in `scripts/shared/migrations/`
(deleted in the Alembic migration PR).
See `docs/implementations/alembicMigration/PLAN.md` for the migration story and
`docs/incidents/2026-04-18-migration-filled-postgres-volume/` for why each new
schema change MUST be an Alembic autogenerate revision (frozen after the 2026-04-19
production incident).
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path

import psycopg
import psycopg2
from alembic import command
from alembic.config import Config
from sqlalchemy import exc as sqlalchemy_exc

from scripts.shared.database import augment_db_url

logger = logging.getLogger(__name__)

# Path resolution has three modes:
#   1. ALEMBIC_INI_PATH / ALEMBIC_SCRIPT_LOCATION env vars (explicit override).
#   2. Dev layout: migrations.py lives at src/backend/api/migrations.py;
#      parents[3] is the repo root, which holds alembic.ini and src/backend/alembic.
#   3. Docker layout: migrations.py lives at /app/api/migrations.py; the Dockerfile
#      COPYs alembic.ini and alembic/ into /app, so parents[1] is the alembic root.
_HERE = Path(__file__).resolve()


def _resolve_alembic_paths() -> tuple[Path, Path]:
    ini_override = os.environ.get("ALEMBIC_INI_PATH")
    script_override = os.environ.get("ALEMBIC_SCRIPT_LOCATION")
    if ini_override and script_override:
        return Path(ini_override), Path(script_override)
    # Both overrides must be set together. A single one (typo on the other
    # name, half-completed deploy config) previously fell through to dev/docker
    # auto-discovery silently — the operator would see "it worked" and never
    # learn their override was ignored. Raise so the misconfig surfaces loudly.
    if ini_override or script_override:
        missing = "ALEMBIC_SCRIPT_LOCATION" if ini_override else "ALEMBIC_INI_PATH"
        set_var = "ALEMBIC_INI_PATH" if ini_override else "ALEMBIC_SCRIPT_LOCATION"
        raise ValueError(
            f"Partial Alembic path override: {set_var} is set but {missing} is not. "
            f"Both must be set together, or neither (to use layout auto-discovery)."
        )

    dev_root = _HERE.parents[3] if len(_HERE.parents) > 3 else None
    if dev_root is not None:
        dev_ini = dev_root / "alembic.ini"
        dev_scripts = dev_root / "src" / "backend" / "alembic"
        if dev_ini.exists() and dev_scripts.is_dir():
            return dev_ini, dev_scripts

    # Docker layout: migrations.py is /app/api/migrations.py; /app holds
    # alembic.ini and alembic/ thanks to Dockerfile COPYs.
    docker_root = _HERE.parents[1]
    docker_ini = docker_root / "alembic.ini"
    docker_scripts = docker_root / "alembic"
    if docker_ini.exists() and docker_scripts.is_dir():
        return docker_ini, docker_scripts

    raise FileNotFoundError(
        f"Could not locate alembic.ini / alembic script directory. "
        f"Searched: {dev_root / 'alembic.ini' if dev_root else '(no dev root)'}, "
        f"{docker_ini}. Set ALEMBIC_INI_PATH and ALEMBIC_SCRIPT_LOCATION to override."
    )


_ALEMBIC_INI, _SCRIPT_LOCATION = _resolve_alembic_paths()
logger.info(
    "Alembic paths resolved: ini=%s script_location=%s",
    _ALEMBIC_INI,
    _SCRIPT_LOCATION,
)


def apply_alembic_migrations(database_url: str) -> None:
    """Run `alembic upgrade head` against the given database URL."""
    cfg = Config(str(_ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", database_url)
    # alembic.ini's script_location is relative ("src/backend/alembic"); when
    # called from a cwd other than the repo root (e.g. backend pytest runs from
    # src/backend/, Railway containers from /app), the relative path doesn't
    # resolve. Override with an absolute path computed from this file's location.
    cfg.set_main_option("script_location", str(_SCRIPT_LOCATION))
    # alembic.ini contains [loggers]/[handlers]/[formatters] sections; env.py's
    # default `if config.config_file_name is not None: fileConfig(...)` would
    # destructively reset the root logger and disable existing handlers (caplog
    # in tests, and our basicConfig in main.py). When Alembic is invoked
    # in-process, the calling context owns logging — clear the file name so
    # env.py's fileConfig branch is skipped.
    cfg.config_file_name = None
    try:
        command.upgrade(cfg, "head")
    except Exception:
        logger.exception("Failed to apply Alembic migrations")
        raise


_CONNECTIVITY_RETRY_INTERVAL_S = 15.0

# Both drivers, because SQLAlchemy chooses which one a postgresql:// URL gets:
# psycopg2 up to 2.0, psycopg 3 since 2.1. While only psycopg2 was listed here,
# that upgrade silently turned the boot wait off.
_DRIVER_OPERATIONAL_ERRORS = (psycopg2.OperationalError, psycopg.OperationalError)

# Server-unreachable signatures worth waiting out at boot. Deliberately NOT
# "any OperationalError": auth failures, DiskFull (the 2026-04-18 incident
# class), QueryCanceled etc. are all OperationalError subclasses and must
# fail the deploy immediately, not retry for the whole boot budget.
_RETRYABLE_MARKERS = (
    "could not translate host name",
    "failed to resolve host",  # the same failure, as psycopg 3 words it
    "connection refused",
    "timeout expired",
    "server closed the connection unexpectedly",
    "connection reset by peer",
    "no route to host",
    "network is unreachable",
    "ssl syscall error",
    "ssl error: unexpected eof while reading",  # "EOF detected", from psycopg 3
    "the database system is starting up",
    "the database system is not yet accepting connections",
    "the database system is in recovery mode",
    "the database system is shutting down",
)


def _is_connectivity_error(exc: BaseException) -> bool:
    root: BaseException = exc
    if isinstance(exc, sqlalchemy_exc.OperationalError) and exc.orig is not None:
        root = exc.orig
    if not isinstance(root, _DRIVER_OPERATIONAL_ERRORS):
        return False
    msg = str(root).lower()
    # One message can report several addresses of a host (localhost is ::1 and
    # 127.0.0.1). If one refused but another rejected the password, the server
    # is up and waiting can't help.
    if "password authentication failed" in msg:
        return False
    return any(marker in msg for marker in _RETRYABLE_MARKERS)


def apply_alembic_migrations_with_retry(
    database_url: str, max_wait_seconds: float
) -> None:
    """Run migrations, retrying server-unreachable failures up to a budget.

    Keeps a restart during a DB outage from crash-looping in seconds and
    burning railway.toml's restartPolicyMaxRetries (2026-08-10 incident).
    Anything that isn't a connectivity failure raises immediately.
    """
    # Boot path gets the same keepalives + connect_timeout as every other
    # DB path — alembic's env.py builds its engine from this URL verbatim,
    # and an un-augmented URL would hang instead of erroring into the retry.
    augmented_url = augment_db_url(database_url, application_name="alembic_startup")
    deadline = time.monotonic() + max_wait_seconds
    while True:
        try:
            apply_alembic_migrations(augmented_url)
            return
        except (*_DRIVER_OPERATIONAL_ERRORS, sqlalchemy_exc.OperationalError) as exc:
            if not _is_connectivity_error(exc):
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            logger.warning(
                "Database unreachable during startup migrations (%s); "
                "retrying in %.0fs (%.0fs left in boot retry budget)",
                exc,
                _CONNECTIVITY_RETRY_INTERVAL_S,
                remaining,
            )
            time.sleep(_CONNECTIVITY_RETRY_INTERVAL_S)


def stamp_alembic_head(database_url: str) -> None:
    """Mark `alembic_version` at head without running any upgrade body.

    For test fixtures that bootstrap the schema via `Base.metadata.create_all`:
    the ORM metadata already produces the target schema, so running Alembic
    upgrade on top would re-execute every `op.create_table` and fail with a
    DuplicateTable error. Stamping writes only to the version tracker, leaving
    the already-materialized tables alone.
    """
    cfg = Config(str(_ALEMBIC_INI))
    cfg.set_main_option("sqlalchemy.url", database_url)
    cfg.set_main_option("script_location", str(_SCRIPT_LOCATION))
    cfg.config_file_name = None
    try:
        command.stamp(cfg, "head")
    except Exception:
        logger.exception("Failed to stamp Alembic head")
        raise
