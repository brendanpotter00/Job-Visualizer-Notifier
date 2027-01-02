"""One piece of background work, now, in this process: what ``./local run`` starts.

The schedules are off locally, so nothing of this happens by itself. It is the code
the schedules run in production, with the same guards as the local backend.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import sys
from collections.abc import Callable, Coroutine
from contextlib import closing
from pathlib import Path
from typing import Any

from .stack_app import cut_off

cut_off()

import psycopg2  # noqa: E402
from psycopg2.extras import RealDictCursor  # noqa: E402

from api.config import settings  # noqa: E402
from api.services.email_digest_service import chicago_date, run_daily_digest  # noqa: E402
from api.services.email_sender import resend_sender_from_settings  # noqa: E402
from api.services.workday_client import WorkdayBlockedError  # noqa: E402
from api.tasks.ashby_board import fetch_ashby_company  # noqa: E402
from api.tasks.fetch_eightfold_company import fetch_eightfold_company  # noqa: E402
from api.tasks.fetch_workday_company import fetch_workday_company  # noqa: E402
from api.tasks.gem_board import fetch_gem_company  # noqa: E402
from api.tasks.greenhouse_board import fetch_greenhouse_company  # noqa: E402
from api.tasks.lever_board import fetch_lever_company  # noqa: E402
from api.tasks.normalize_location import normalize_location  # noqa: E402
from api.tasks.procrastinate_app import ensure_schema_async, procrastinate_app  # noqa: E402

Task = Callable[..., Coroutine[Any, Any, None]]
BOARDS: dict[str, Task] = {
    "ashby": fetch_ashby_company,
    "greenhouse": fetch_greenhouse_company,
    "lever": fetch_lever_company,
    "gem": fetch_gem_company,
    "eightfold": fetch_eightfold_company,
    "workday": fetch_workday_company,
}
_NEEDS_PROVIDER_CONFIG = {"eightfold", "workday"}
SCRAPER_JOBS = 5


class NotChecked(Exception):
    """Could not be tried here. That says nothing about whether it works."""


async def board(company: str) -> None:
    row = _company(company)
    fetch = BOARDS.get(row["ats"])
    if fetch is None:
        raise NotChecked(f"{company} has no job board ({row['ats']}); try ./local run scraper {company}")
    arguments = {"company_id": company, "board_token": row["board_token"]}
    if row["ats"] in _NEEDS_PROVIDER_CONFIG:
        arguments["provider_config"] = row["provider_config"]

    before = _jobs(company)
    async with procrastinate_app.open_async():
        await ensure_schema_async(procrastinate_app)
        try:
            await fetch(**arguments)
        except WorkdayBlockedError as blocked:
            raise NotChecked(f"Workday refused this machine, there is no proxy here: {blocked}") from None
    after = _jobs(company)
    _print_difference(company, before, after)
    await _place_new_jobs(company)


async def scraper(company: str) -> None:
    before = _jobs(company)
    # Without --incremental it only adds, so a handful of jobs cannot close the rest.
    done = await asyncio.to_thread(
        subprocess.run,
        [
            sys.executable, str(Path(settings.scraper_scripts_path, "run_scraper.py")),
            "--company", company, "--max-jobs", str(SCRAPER_JOBS),
            "--detail-scrape", "--db-url", settings.database_url,
        ],
        check=False,
    )  # fmt: skip
    if done.returncode != 0:
        raise SystemExit(done.returncode)
    _print_difference(company, before, _jobs(company))
    await _place_new_jobs(company)


async def digest() -> None:
    with closing(psycopg2.connect(settings.database_url, cursor_factory=RealDictCursor)) as conn:
        today = chicago_date(_now(conn))
        with conn, conn.cursor() as cur:
            # There is one digest a day. Start today's over, so this can be repeated.
            cur.execute("DELETE FROM email_digest_sends WHERE run_date = %s", (today,))
            cur.execute("DELETE FROM email_digest_runs WHERE run_date = %s", (today,))
        result = await run_daily_digest(conn, sender=resend_sender_from_settings(), send_interval=0)
    print(f"{result.sent} sent, {result.skipped_below_min} without a new match, {result.failed} failed")
    print(f"Read them at {settings.public_site_url}/__local/outbox")
    if result.failed:
        raise SystemExit(1)


async def _place_new_jobs(company: str) -> None:
    """Give new jobs their places where the text is one the app has seen before.
    The rest would need the paid model, and there is no key here."""
    waiting = _without_place(company)
    # Both warn about the missing key once per job; the count below says it once.
    for name in ("api.tasks.normalize_location", "api.services.llm_client"):
        logging.getLogger(name).setLevel(logging.ERROR)
    locate: Task = normalize_location
    for job_id in waiting:
        await locate(job_id=job_id)
    left = len(_without_place(company))
    print(f"places: {len(waiting) - left} known, {left} would need the paid model")
    unlabelled = _query(
        "SELECT count(*) AS n FROM job_listings WHERE company = %s AND enrichment_status IS NULL",
        company,
    )[0]["n"]
    print(f"labels: {unlabelled} job(s) have none, that model is paid: look for them without a category filter")


def _print_difference(company: str, before: dict[str, Any], after: dict[str, Any]) -> None:
    new = after.keys() - before.keys()
    both = after.keys() & before.keys()
    closed = [job for job in both if before[job]["status"] == "OPEN" and after[job]["status"] != "OPEN"]
    changed = [job for job in both if job not in closed and before[job] != after[job]]
    print(f"{company}: {len(new)} new, {len(changed)} changed, {len(closed)} closed")
    run = _query(
        "SELECT jobs_seen, guard_reason FROM scrape_runs WHERE company = %s"
        " ORDER BY started_at DESC LIMIT 1",
        company,
    )
    if run and run[0]["guard_reason"]:
        print(f"the safety guard kept the stored jobs: {run[0]['guard_reason']}")


def _company(company: str) -> dict[str, Any]:
    rows = _query("SELECT ats, board_token, provider_config FROM companies WHERE id = %s", company)
    if not rows:
        raise SystemExit(f"no company {company!r}: see src/frontend/src/config/companies.ts for ids")
    return rows[0]


def _jobs(company: str) -> dict[str, Any]:
    return {
        f"{row['source_id']}/{row['id']}": row
        for row in _query(
            "SELECT source_id, id, title, location, url, status, details FROM job_listings"
            " WHERE company = %s",
            company,
        )
    }


def _without_place(company: str) -> list[str]:
    rows = _query(
        "SELECT id FROM job_listings WHERE company = %s AND normalization_status IS NULL", company
    )
    return [row["id"] for row in rows]


def _query(sql: str, *parameters: str) -> list[dict[str, Any]]:
    with closing(psycopg2.connect(settings.database_url, cursor_factory=RealDictCursor)) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, parameters)
            return [dict(row) for row in cur.fetchall()]


def _now(conn: Any) -> Any:
    with conn.cursor() as cur:
        cur.execute("SELECT now() AS now")
        now = cur.fetchone()["now"]
    conn.rollback()
    return now


WORK: dict[str, Callable[..., Coroutine[Any, Any, None]]] = {
    "board": board,
    "scraper": scraper,
    "digest": digest,
}

if __name__ == "__main__":
    kind, *names = sys.argv[1:]
    try:
        asyncio.run(WORK[kind](*names))
    except NotChecked as reason:
        print(f"NOT CHECKED: {reason}")
        sys.exit(2)
