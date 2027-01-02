"""Telling what a background job did from what it left behind."""

from __future__ import annotations

import subprocess
from typing import Any


def scraper_problem(run: dict[str, Any], errors: list[str]) -> str | None:
    """The scraper ends well even when every job failed, and some count no error when a
    job's own page did: that is only in what they log. Few jobs are read here, so one is
    enough to fail."""
    if errors:
        return f"{run['jobs_seen']} jobs found, but there were {len(errors)} errors. The first: {errors[0]}"
    if run["error_count"]:
        return f"{run['error_count']} of {run['jobs_seen']} jobs failed, see above"
    if not run["jobs_seen"]:
        return "it found no jobs at all"
    return None


def stream(command: list[str]) -> tuple[int, list[str]]:
    """Run ``command``, show what it prints, and return its error lines too."""
    errors = []
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as process:
        assert process.stdout is not None
        for line in process.stdout:
            print(line, end="", flush=True)
            if " - ERROR - " in line:
                errors.append(line.partition(" - ERROR - ")[2].strip())
    return process.returncode, errors


def changed_fields(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    """The columns that differ, and inside ``details`` its keys."""
    names = [name for name in after if name != "details" and before[name] != after[name]]
    old, new = before["details"] or {}, after["details"] or {}
    return names + [f"details.{key}" for key in {**old, **new} if old.get(key) != new.get(key)]
