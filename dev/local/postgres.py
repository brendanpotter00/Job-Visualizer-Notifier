"""The shared local Postgres: starting it, and making and dropping databases.

Talks to it through ``docker exec``, because this has to work before any Python
package is installed.
"""

from __future__ import annotations

import subprocess
import sys
import time

from .checkout import REPO, locked

CONTAINER = "jvn-local-postgres"
_DOCKER_START_SECONDS = 60


class Failure(Exception):
    """Something the person has to fix. The message is one line and names the fix."""


def start() -> None:
    _start_docker()
    with locked("postgres"):
        state = _docker("inspect", "-f", "{{.State.Status}}", CONTAINER)
        if state.returncode == 0:
            # Left as it is, whatever this copy's docker-compose.yml says: another
            # copy may be using it right now.
            if state.stdout.strip() != "running":
                _checked(_docker("start", CONTAINER))
        else:
            _checked(
                _docker("compose", "-f", str(REPO / "docker-compose.yml"), "up", "-d", "postgres")
            )
        _wait_until_ready()


def is_running() -> bool:
    return _docker("exec", CONTAINER, "pg_isready", "-U", "postgres", "-h", "127.0.0.1").returncode == 0


def query(sql: str, database: str = "postgres") -> list[list[str]]:
    """Run ``sql`` and return its rows as text."""
    done = _docker(
        "exec", "-i", CONTAINER,
        "psql", "-U", "postgres", "-d", database, "-v", "ON_ERROR_STOP=1", "-qAt", "-F", "\t",
        stdin=sql,
    )  # fmt: skip
    _checked(done)
    return [line.split("\t") for line in done.stdout.splitlines()]


def databases(prefix: str) -> list[str]:
    return sorted(
        name for (name,) in query("SELECT datname FROM pg_database") if name.startswith(prefix)
    )


def exists(name: str) -> bool:
    return name in databases(name)


def create(name: str, template: str = "template1") -> None:
    query(f'CREATE DATABASE "{name}" TEMPLATE "{template}"')


def drop(name: str) -> None:
    query(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


def _start_docker() -> None:
    try:
        if _docker("info").returncode == 0:
            return
    except FileNotFoundError:
        raise Failure("Docker is not installed: https://docker.com/get-started") from None
    if sys.platform != "darwin":
        raise Failure("Docker is not running: start it (sudo systemctl start docker)")
    print("Starting Docker in the background", file=sys.stderr, flush=True)
    subprocess.run(["open", "-g", "-a", "Docker"], check=False)
    for _ in range(_DOCKER_START_SECONDS):
        time.sleep(1)
        if _docker("info").returncode == 0:
            return
    raise Failure(f"Docker did not start within {_DOCKER_START_SECONDS} s: open Docker Desktop and look")


def _wait_until_ready() -> None:
    for _ in range(60):
        if is_running():
            return
        time.sleep(0.5)
    raise Failure(f"Postgres did not start: docker logs {CONTAINER}")


def _docker(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["docker", *args], input=stdin, capture_output=True, text=True, check=False)


def _checked(done: subprocess.CompletedProcess[str]) -> None:
    if done.returncode != 0:
        raise Failure((done.stderr or done.stdout).strip() or f"{done.args} failed")
