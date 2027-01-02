"""Installing what the stack needs, and only when something changed."""

from __future__ import annotations

import hashlib
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterable
from pathlib import Path

from . import environment
from .checkout import REPO
from .postgres import Failure

VENV = REPO / ".venv"
NODE = (22, 13)

_NODE_FILES = ("package-lock.json", "package.json", "src/frontend/package.json")
_PYTHON_FILES = (
    "src/backend/api/requirements.txt",
    "src/backend/api/requirements-dev.txt",
    "scripts/requirements.txt",
    "scripts/requirements-dev.txt",
)


def ensure() -> None:
    node()
    _unless_done(REPO / "node_modules", _NODE_FILES, "Installing npm packages", _npm_ci)
    _unless_done(VENV, _PYTHON_FILES, "Installing Python packages", _pip_install)


def ensure_playwright() -> None:
    """The browser tests' own packages, for ``./local smoke``."""
    e2e = REPO / "e2e"
    _unless_done(
        e2e / "node_modules",
        ("e2e/package-lock.json",),
        "Installing Playwright",
        lambda: _run("npm", "ci", "--no-audit", "--no-fund", cwd=e2e),
    )
    _run(str(e2e / "node_modules" / ".bin" / "playwright"), "install", "chromium", cwd=e2e)


def ensure_scraper_browser() -> None:
    _run(str(VENV / "bin" / "playwright"), "install", "chromium")


def node() -> Path:
    """The folder of a Node new enough for Vite: older ones start and then hang."""
    on_path = shutil.which("node")
    candidates = [Path(on_path).parent] if on_path else []
    candidates += sorted(
        Path.home().glob(".nvm/versions/node/v*/bin"),
        key=lambda folder: _numbers(folder.parent.name),
        reverse=True,
    )
    for folder in candidates:
        if (folder / "node").exists() and _version_of(folder / "node") >= NODE:
            return folder
    raise Failure(f"Node {NODE[0]}.{NODE[1]} or newer is needed: nvm install 22, or https://nodejs.org")


def _version_of(binary: Path) -> tuple[int, ...]:
    done = subprocess.run([binary, "--version"], capture_output=True, text=True, check=False)
    return _numbers(done.stdout)


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(number) for number in re.findall(r"\d+", version))


def _npm_ci() -> None:
    # Not `npm install`, which rewrites package-lock.json.
    _run("npm", "ci", "--prefer-offline", "--no-audit", "--no-fund")


def _pip_install() -> None:
    uv = shutil.which("uv")
    requirements = [word for file in _PYTHON_FILES for word in ("-r", file)]
    if not (VENV / "bin" / "python").exists():
        _run(*([uv, "venv", "--python", sys.executable] if uv else [sys.executable, "-m", "venv"]), str(VENV))
    if uv:
        _run(uv, "pip", "install", "--python", str(VENV / "bin" / "python"), *requirements)
    else:
        _run(str(VENV / "bin" / "python"), "-m", "pip", "install", "-q", *requirements)


def _unless_done(folder: Path, files: Iterable[str], message: str, install: Callable[[], None]) -> None:
    """A stamp inside the folder records which versions of ``files`` it was installed from."""
    stamp = folder / ".jvn-local"
    wanted = hashlib.sha256(b"".join((REPO / file).read_bytes() for file in files)).hexdigest()
    if stamp.exists() and stamp.read_text() == wanted:
        return
    print(message, flush=True)
    install()
    stamp.write_text(wanted)


def _run(*command: str, cwd: Path = REPO) -> None:
    done = subprocess.run(
        command, cwd=cwd, env=environment.base(node()), capture_output=True, text=True, check=False
    )
    if done.returncode != 0:
        raise Failure(f"{' '.join(command)} failed:\n{(done.stderr or done.stdout).strip()[-2000:]}")
