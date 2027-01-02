"""The jobs in a local database: real ones from the public site, or invented ones.

The public sample is what any visitor can read: no account, no key, no user data.
It is kept on this machine and never committed, because this repo is public and the
job text is not ours to republish.
"""

from __future__ import annotations

import gzip
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .checkout import CACHE, REPO, locked
from .postgres import Failure

API = "https://onesecondswe.dev/api"
MAX_JOBS = 5000
PAGE = 200
PAUSE_SECONDS = 1.0
OLD_AFTER_DAYS = 14

INVENTED = REPO / "dev" / "local" / "invented_sample.json"

Get = Callable[..., dict[str, Any]]


def path_of(kind: str) -> Path:
    return INVENTED if kind == "invented" else CACHE / "public_sample.json.gz"


def read(file: Path) -> dict[str, Any]:
    opener = gzip.open if file.suffix == ".gz" else open
    with opener(file, "rt") as handle:
        sample: dict[str, Any] = json.load(handle)
    return sample


def age_in_days(sample: dict[str, Any]) -> int:
    return (datetime.now(UTC) - datetime.fromisoformat(sample["fetched_at"])).days


def ensure(kind: str, *, refresh: bool, main_commit: str) -> Path:
    """The sample's file, downloading it if this machine has none yet.

    Only ``refresh`` replaces one, so results never change under work in progress.
    """
    file = path_of(kind)
    if kind == "invented":
        return file
    with locked("sample"):
        if refresh or not file.exists():
            print("Copying about 5,000 public jobs from onesecondswe.dev (about a minute)", flush=True)
            sample = collect(_get) | {
                "fetched_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "main_commit": main_commit,
                "source": "onesecondswe.dev",
            }
            temporary = file.with_suffix(".tmp")
            with gzip.open(temporary, "wt") as handle:
                json.dump(sample, handle)
            temporary.replace(file)
    return file


def collect(get: Get) -> dict[str, Any]:
    """A bit of everything, newest first: each category, the two junior levels,
    some closed jobs, and then whatever is newest."""
    facets = get("/jobs/facets")
    companies = get("/companies")["companies"]
    settings = get("/jobs/settings")
    jobs: dict[tuple[str, str], dict[str, Any]] = {}

    def add(pages: int, **filters: str) -> None:
        cursor: dict[str, str] = {}
        for _ in range(pages):
            if len(jobs) >= MAX_JOBS:
                return
            page = get("/jobs/search", limit=PAGE, **filters, **cursor)
            for job in page["jobs"]:
                if len(jobs) < MAX_JOBS:
                    jobs[job["sourceId"], job["id"]] = job
            if not page.get("nextCursor"):
                return
            cursor = {"cursor": page["nextCursor"]}

    for category in facets["categories"]:
        add(1, category=category["slug"])
    add(1, level="intern")
    add(1, level="new_grad")
    add(2, status="CLOSED")
    add(MAX_JOBS // PAGE)
    return {"companies": companies, "settings": settings, "jobs": list(jobs.values())}


def _get(path: str, **params: Any) -> dict[str, Any]:
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    request = urllib.request.Request(url, headers={"User-Agent": "jvn-local-sample"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            answer: dict[str, Any] = json.load(response)
    except (urllib.error.URLError, TimeoutError) as error:
        raise Failure(
            f"could not read {url}: {error}. Without the site: ./local up --sample invented"
        ) from None
    time.sleep(PAUSE_SECONDS)
    return answer
