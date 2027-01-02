"""The environment of every process the local stack starts, built from nothing.

Settings are read from the environment and from ``.env`` files in the current
folder. So each process gets only the variables listed here and starts in an empty
folder: a production key in the calling shell or in ``.env.local`` cannot reach it,
and neither can one somebody adds next year.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from .checkout import REPO, Checkout, Ports

DATABASE_PORT = 55432
_PASSED_ON = ("PATH", "HOME", "LANG", "TMPDIR", "PLAYWRIGHT_BROWSERS_PATH")


def database_url(name: str) -> str:
    return f"postgresql://postgres:postgres@127.0.0.1:{DATABASE_PORT}/{name}"


def read_env_file(file: Path) -> dict[str, str]:
    values = {}
    for line in file.read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            name, _, value = line.partition("=")
            values[name.strip()] = value.strip()
    return values


def base(*first_on_path: Path) -> dict[str, str]:
    env = {name: os.environ[name] for name in _PASSED_ON if name in os.environ}
    env["PATH"] = os.pathsep.join([*map(str, first_on_path), env.get("PATH", os.defpath)])
    return env


def python(code: Path, database: str, *first_on_path: Path) -> dict[str, str]:
    """For a script that imports the backend from ``code``, a copy of the repo."""
    return base(REPO / ".venv" / "bin", *first_on_path) | {
        "DATABASE_URL": database_url(database),
        "PYTHONPATH": os.pathsep.join(map(str, (code / "src" / "backend", code, REPO))),
        "PYTHONUNBUFFERED": "1",
    }


def stack(
    checkout: Checkout,
    *first_on_path: Path,
    ports: Ports | None = None,
    database: str | None = None,
    flags: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """For the backend, for Vite and for anything that acts like the backend."""
    ports = ports or checkout.ports()
    database = database or checkout.database()
    app = f"http://127.0.0.1:{ports.frontend}"
    return (
        python(checkout.path, database, *first_on_path)
        | read_env_file(REPO / "dev" / "local" / "env.local-stack")
        | dict(flags or {})
        | {
            "E2E_EXPECTED_DB": database,
            "LOCAL_FRONTEND_PORT": str(ports.frontend),
            "LOCAL_BACKEND_URL": f"http://127.0.0.1:{ports.backend}",
            "LOCAL_RUN_DIR": str(checkout.run_dir),
            # Links in an email: they must open here, not on the live site.
            "PUBLIC_SITE_URL": app,
            "CORS_ORIGINS": app,
            # The defaults are relative to a folder we deliberately do not start in.
            "SCRAPER_SCRIPTS_PATH": str(checkout.path / "scripts"),
            "SCRAPER_PYTHON_PATH": str(checkout.path / ".venv" / "bin" / "python"),
        }
    )
