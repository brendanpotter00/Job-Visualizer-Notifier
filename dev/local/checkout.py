"""Which ports and databases belong to which copy of the repo.

Every git worktree is a checkout with its own servers and databases, so several
can run at once. A checkout's databases are named after its folder; its ports come
from a slot, a small number recorded in one file per machine. Other scripts can ask
for both with ``./local env --section NAME``.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import socket
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
CACHE = Path(os.environ.get("JVN_LOCAL_CACHE") or Path.home() / ".cache" / "jvn-local")

# The prefix is what e2e/shared/stack/e2e_app.py insists on before it boots.
DATABASE_PREFIX = "jobscraper_e2e_"

# Well below the ports operating systems hand out by themselves (32768 and up).
FIRST_PORT = 21000
PORTS_PER_SLOT = 20
FIRST_SECTION_PORT = 25000
SECTION_PORTS_PER_SLOT = 30
SLOTS = 200

# Two ports each, 15 at most. Append only: the order is the port.
SECTIONS = (
    "add-companies",
    "company-name-search",
    "subcategories",
    "billing",
    "onboarding",
    "company-categories",
    "board-fetch",
    "live-view",
    "email-digest",
    "pages",
)


@dataclass(frozen=True)
class Ports:
    """``frontend`` is what you open. A section without a UI may reuse that port."""

    frontend: int
    backend: int


@dataclass(frozen=True)
class Checkout:
    path: Path
    slot: int

    @property
    def key(self) -> str:
        return key_of(self.path)

    @property
    def run_dir(self) -> Path:
        """Logs, process records and sent mail. Goes away with the worktree."""
        return self.path / "dev" / "local" / ".run"

    def database(self, section: str | None = None) -> str:
        suffix = "" if section is None else "_" + _known(section).replace("-", "_")
        return f"{DATABASE_PREFIX}{self.key}{suffix}"

    @property
    def tests_database(self) -> str:
        return f"{DATABASE_PREFIX}{self.key}_tests"

    def ports(self, section: str | None = None) -> Ports:
        if section is None:
            first = FIRST_PORT + self.slot * PORTS_PER_SLOT
        else:
            first = FIRST_SECTION_PORT + self.slot * SECTION_PORTS_PER_SLOT + 2 * SECTIONS.index(_known(section))
        return Ports(frontend=first, backend=first + 1)


def key_of(path: Path | str) -> str:
    return hashlib.sha256(str(path).encode()).hexdigest()[:8]


def _known(section: str) -> str:
    if section not in SECTIONS:
        raise ValueError(f"unknown section {section!r}; known: {', '.join(SECTIONS)}")
    return section


@contextlib.contextmanager
def locked(name: str) -> Iterator[None]:
    """One process at a time, on this machine, for the thing called ``name``."""
    CACHE.mkdir(parents=True, exist_ok=True)
    with open(CACHE / f"{name}.lock", "w") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


class Registry:
    """``slots.json``: one record per checkout, keyed by :func:`key_of` its path.

    It also remembers the processes a checkout started, so they can still be stopped
    after its folder is gone.
    """

    def __init__(self, file: Path | None = None) -> None:
        self._file = file or CACHE / "slots.json"

    def read(self) -> dict[str, dict[str, Any]]:
        try:
            records: dict[str, dict[str, Any]] = json.loads(self._file.read_text())
        except FileNotFoundError:
            return {}
        return records

    @contextlib.contextmanager
    def edit(self) -> Iterator[dict[str, dict[str, Any]]]:
        with locked("slots"):
            records = self.read()
            yield records
            temporary = self._file.with_suffix(".tmp")
            temporary.write_text(json.dumps(records, indent=1, sort_keys=True))
            temporary.replace(self._file)

    def checkout(self, path: Path = REPO) -> Checkout:
        """This folder's checkout, taking the lowest free slot the first time."""
        with self.edit() as records:
            record = records.get(key_of(path))
            if record is None:
                record = records[key_of(path)] = {"path": str(path), "slot": _free_slot(records)}
            return Checkout(path, int(record["slot"]))

    def move(self, checkout: Checkout, *, is_free: Callable[[int], bool]) -> Checkout:
        """The next slot whose two app ports nothing is listening on."""
        with self.edit() as records:
            slot = checkout.slot
            while True:
                slot = _free_slot(records, above=slot)
                moved = Checkout(checkout.path, slot)
                ports = moved.ports()
                if is_free(ports.frontend) and is_free(ports.backend):
                    records[checkout.key]["slot"] = slot
                    return moved


def _free_slot(records: dict[str, dict[str, Any]], above: int = -1) -> int:
    taken = {record["slot"] for record in records.values()}
    for slot in range(above + 1, SLOTS):
        if slot not in taken:
            return slot
    raise RuntimeError("no free port range left: run ./local clean")


def port_is_free(port: int) -> bool:
    """Nothing answers there. Asked by connecting: on macOS a bind would succeed
    beside a server that listens on every address."""
    with socket.socket() as probe:
        return probe.connect_ex(("127.0.0.1", port)) != 0
