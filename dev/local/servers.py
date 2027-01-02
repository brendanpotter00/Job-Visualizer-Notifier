"""Starting and stopping the two servers of a checkout.

Each runs in a process group of its own, whose id and start time are recorded. Only
a group that still matches its record is ever stopped.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import environment, install
from .checkout import REPO, Checkout, Ports, Registry
from .postgres import Failure

_START_SECONDS = 300
# With --reload, uvicorn outlives an app that cannot start and waits for an edit.
# These are what it, and Python, print about such an app.
_GAVE_UP = ("Application startup failed", "Process SpawnProcess-")
Record = dict[str, Any]


def start(registry: Registry, checkout: Checkout, flags: Mapping[str, str]) -> None:
    cwd = empty_cwd(checkout)
    ports = checkout.ports()
    node = install.node()
    env = environment.stack(checkout, node, flags=flags)
    commands: dict[str, list[str]] = {
        "backend": [
            str(install.VENV / "bin" / "python"), "-m", "uvicorn",
            "--factory", "dev.local.stack_app:create_app",
            "--host", "127.0.0.1", "--port", str(ports.backend),
            "--reload", "--timeout-graceful-shutdown", "3",
            "--reload-dir", str(REPO / "src" / "backend" / "api"),
            "--reload-dir", str(REPO / "scripts"),
        ],
        "frontend": [
            str(node / "node"), str(REPO / "node_modules" / "vite" / "bin" / "vite.js"),
            "--config", str(REPO / "dev" / "local" / "vite.local.config.ts"),
        ],
    }  # fmt: skip
    started = {name: spawn(command, env, cwd, log_file(checkout, name)) for name, command in commands.items()}
    with registry.edit() as records:
        records[checkout.key]["processes"] = {name: record(process) for name, process in started.items()}
    for name, process in started.items():
        wait(name, address(ports, name), process, log_file(checkout, name))


def address(ports: Ports, name: str) -> str:
    """Answers once the server called ``name`` is ready."""
    if name == "backend":
        return f"http://127.0.0.1:{ports.backend}/health"
    return f"http://127.0.0.1:{ports.frontend}/"


def stop(registry: Registry, key: str) -> list[str]:
    """Stop what the checkout ``key`` started. Returns the names that were running."""
    running = []
    with registry.edit() as records:
        processes: dict[str, Record] = records.get(key, {}).pop("processes", {})
    for name, process in processes.items():
        if is_alive(process):
            running.append(name)
            stop_group(process["group"])
    return running


def running(registry: Registry, key: str) -> list[str]:
    processes = registry.read().get(key, {}).get("processes", {})
    return [name for name, process in processes.items() if is_alive(process)]


def record(process: subprocess.Popen[bytes]) -> Record:
    """Enough to recognise the process group later, from another process."""
    return {"group": process.pid, "started": _started(process.pid)}


def is_alive(process: Record) -> bool:
    """Ids are reused, so the start time has to match too. Not to the second: Linux
    works it out from the uptime, and can give two answers a second apart."""
    try:
        recorded, now = (
            datetime.strptime(" ".join(started.split()), "%a %b %d %H:%M:%S %Y")
            for started in (process["started"], _started(process["group"]))
        )
    except ValueError:  # Empty: there is no such process.
        return False
    return abs(now - recorded) <= timedelta(seconds=2)


def log_file(checkout: Checkout, name: str) -> Path:
    return checkout.run_dir / f"{name}.log"


def empty_cwd(checkout: Checkout) -> Path:
    """Settings are read from .env files in the current folder. This one has none."""
    cwd = checkout.run_dir / "cwd"
    cwd.mkdir(parents=True, exist_ok=True)
    stray = [file.name for file in cwd.iterdir()]
    if stray:
        raise Failure(f"{cwd} must stay empty, found {', '.join(stray)}: remove it")
    return cwd


def spawn(command: Sequence[str], env: dict[str, str], cwd: Path, log: Path) -> subprocess.Popen[bytes]:
    with open(log, "wb") as output:
        return subprocess.Popen(
            command,
            env=env,
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )


def wait(name: str, address: str, process: subprocess.Popen[bytes], log: Path) -> None:
    deadline = time.monotonic() + _START_SECONDS
    while time.monotonic() < deadline:
        if process.poll() is not None or any(sign in log.read_text(errors="replace") for sign in _GAVE_UP):
            break
        try:
            with urllib.request.urlopen(address, timeout=5):
                return
        except (urllib.error.URLError, OSError):
            time.sleep(0.2)
    last_lines = "\n".join(log.read_text(errors="replace").splitlines()[-25:])
    raise Failure(f"the {name} did not start:\n{last_lines}\nFull log: {log}")


def _started(pid: int) -> str:
    done = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(pid)],
        env={"PATH": os.defpath, "LC_ALL": "C", "TZ": "UTC"},
        capture_output=True,
        text=True,
        check=False,
    )
    return done.stdout.strip()


def stop_group(group: int) -> None:
    for how in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(group, how)
            for _ in range(50):
                time.sleep(0.1)
                os.killpg(group, 0)
        except (ProcessLookupError, PermissionError):
            # Gone. (macOS says "not permitted" about a group whose last member is
            # a zombie.)
            return
