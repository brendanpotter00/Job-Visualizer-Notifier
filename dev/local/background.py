"""One piece of background work, now, in this process: what ``./local run`` starts.

The schedules are off locally, so nothing of this happens by itself. It is the code
the schedules run in production, with the same guards as the local backend.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections import Counter
from collections.abc import Callable, Coroutine
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

from . import boards, migration_log, outcome
from .stack_app import cut_off

cut_off()

import psycopg2  # noqa: E402
from psycopg2.extras import RealDictCursor  # noqa: E402

from api.config import settings  # noqa: E402
from api.services.email_digest_selection import EligibilityReason, get_eligibility  # noqa: E402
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


async def board(company: str, answer: str | None = None) -> None:
    """Read a company's board. ``answer`` stands in for what the board would say: a
    file, ``empty`` or ``error``."""
    row = _company(company)
    fetch = BOARDS.get(row["ats"])
    if fetch is None:
        raise NotChecked(f"{company} has no job board ({row['ats']}); try ./local run scraper {company}")
    arguments = {"company_id": company, "board_token": row["board_token"]}
    if row["ats"] in _NEEDS_PROVIDER_CONFIG:
        arguments["provider_config"] = row["provider_config"]

    kept = Path(os.environ["LOCAL_RUN_DIR"], "boards", f"{company}.json")
    if row["ats"] in boards.EMPTY:
        boards.pretend(row["ats"], answer) if answer else boards.keep(kept)
    elif answer:
        raise SystemExit(f"error: --answer works for {', '.join(sorted(boards.EMPTY))}; {company} is on {row['ats']}")

    before = _jobs(company)
    async with procrastinate_app.open_async():
        await ensure_schema_async(procrastinate_app)
        try:
            await fetch(**arguments)
        except WorkdayBlockedError as blocked:
            raise NotChecked(f"Workday refused this machine, there is no proxy here: {blocked}") from None
        except Exception as failure:
            # The task has logged the details; end with the one line that matters.
            raise SystemExit(f"error: {boards.explain(failure, company, row)}") from None
    after = _jobs(company)
    _print_difference(company, before, after)
    _print_missing(company)
    if kept.exists() and not answer:
        print(f"the board's answer: {kept} (edit a copy, then --answer COPY)")
    await _place_new_jobs(company)


async def scraper(company: str) -> None:
    before = _jobs(company)
    # Without --incremental it closes nothing, so a handful of jobs cannot close the rest.
    command = [
        sys.executable, str(Path(settings.scraper_scripts_path, "run_scraper.py")),
        "--company", company, "--max-jobs", str(SCRAPER_JOBS), "--update-existing",
        "--detail-scrape", "--db-url", settings.database_url,
    ]  # fmt: skip
    # The scraper runs new migrations first.
    with migration_log.noting(settings.database_url):
        status, errors = await asyncio.to_thread(outcome.stream, command)
        if status != 0:
            raise SystemExit(f"error: the scraper stopped ({status}): {errors[0] if errors else 'see above'}")
    after = _jobs(company)
    _print_difference(company, before, after)
    touched = [job for job in after if before.get(job) != after[job]]
    if touched:
        _print_job(after[touched[0]])
    await _place_new_jobs(company)
    problem = outcome.scraper_problem(_last_run(company), errors)
    if problem:
        raise SystemExit(f"error: {company}: {problem}")


async def digest() -> None:
    with closing(psycopg2.connect(settings.database_url, cursor_factory=RealDictCursor)) as conn:
        today = chicago_date(_now(conn))
        with conn, conn.cursor() as cur:
            # There is one digest a day. Start today's over, so this can be repeated.
            cur.execute("DELETE FROM email_digest_sends WHERE run_date = %s", (today,))
            cur.execute("DELETE FROM email_digest_runs WHERE run_date = %s", (today,))
        result = await run_daily_digest(conn, sender=resend_sender_from_settings(), send_interval=0)
        for who, outcome in _digest_outcomes(conn, today):
            print(f"{who}: {outcome}")
    print(f"{result.sent} sent, {result.skipped_below_min} without a new match, {result.failed} failed")
    print(f"Read them at {settings.public_site_url}/__local/outbox")
    if result.failed:
        raise SystemExit(1)


_NO_DIGEST: dict[EligibilityReason, str] = {
    "daily_updates_off": "daily updates are off",
    "email_not_verified": "the address is not verified",
    "no_saved_filters": "no saved search",
    "inactive": "no visit in 60 days",
    "suppressed": "the address bounced or complained before",
}


def _digest_outcomes(conn: Any, day: date) -> list[tuple[str, str]]:
    """What happened for every user, in the words of the rules that decided it."""
    with conn, conn.cursor() as cur:
        cur.execute(
            "SELECT u.id, u.email, s.status, s.job_count, s.error FROM users u"
            " LEFT JOIN email_digest_sends s ON s.user_id = u.id AND s.run_date = %s AND NOT s.test_mode"
            " ORDER BY u.email",
            (day,),
        )
        users = cur.fetchall()
    outcomes = []
    for user in users:
        verdict = get_eligibility(conn, user["id"])
        if user["status"] == "sent":
            outcome = f"sent, {user['job_count']} job(s)"
        elif user["status"]:
            outcome = f"failed, {user['error']}"
        elif verdict and verdict.reasons:
            outcome = "not sent, " + " and ".join(_NO_DIGEST[reason] for reason in verdict.reasons)
        else:
            outcome = (
                f"not sent, fewer than {settings.email_digest_min_jobs} job(s) that match the saved search,"
                " are new since the last digest (at first: 24 hours) and have sure labels"
            )
        outcomes.append((user["email"], outcome))
    return outcomes


async def _place_new_jobs(company: str) -> None:
    """Give new jobs their places where the text is one the app has seen before.
    The rest would need the paid model, and there is no key here."""
    waiting = [row["id"] for row in _without_place(company)]
    # Both warn about the missing key once per job; the count below says it once.
    for name in ("api.tasks.normalize_location", "api.services.llm_client"):
        logging.getLogger(name).setLevel(logging.ERROR)
    locate: Task = normalize_location
    for job_id in waiting:
        await locate(job_id=job_id)
    left = Counter(row["location"] for row in _without_place(company))
    print(f"places: {len(waiting) - left.total()} known, {left.total()} would need the paid model")
    if left:
        print(f"  most often for {left.most_common(1)[0][0]!r}")
    unlabelled = _query(
        "SELECT count(*) AS n FROM job_listings WHERE company = %s AND enrichment_status IS NULL",
        company,
    )[0]["n"]
    if unlabelled:
        print(f"labels: {unlabelled} job(s) have none, that model is paid too. Until they do, look for")
        print("  them without a category filter, and with a time window that covers their posting date")
    if left or unlabelled:
        print("by hand, for free: docs/LOCAL-SETUP.md, 'Places and labels for new jobs'")


def _print_difference(company: str, before: dict[str, Any], after: dict[str, Any]) -> None:
    new = after.keys() - before.keys()
    both = after.keys() & before.keys()
    closed = [job for job in both if before[job]["status"] == "OPEN" and after[job]["status"] != "OPEN"]
    changed = [job for job in both if job not in closed and before[job] != after[job]]
    print(f"{company}: {len(new)} new, {len(changed)} changed, {len(closed)} closed")
    fields = Counter(field for job in changed for field in outcome.changed_fields(before[job], after[job]))
    if fields:
        print("changed: " + ", ".join(f"{field} ({count})" for field, count in fields.most_common(8)))
    if guard := _last_run(company).get("guard_reason"):
        print(f"the safety guard kept the stored jobs: {guard}")


def _print_missing(company: str) -> None:
    missing = _query(
        "SELECT count(*) AS n FROM job_freshness f JOIN job_listings j USING (source_id, id)"
        " WHERE j.company = %s AND j.status = 'OPEN' AND f.consecutive_misses > 0",
        company,
    )[0]["n"]
    if missing:
        print(f"{missing} missing from the board; a job closes when it is missing again on the next run")


def _print_job(job: dict[str, Any]) -> None:
    """All of it, empty values too: a misspelt field is an empty one."""
    print("one of them, as saved:")
    values = {name: value for name, value in job.items() if name != "details"}
    values |= {f"details.{key}": value for key, value in (job["details"] or {}).items()}
    for name, value in values.items():
        text = "(empty)" if value in (None, "", [], {}) else " ".join(str(value).split())
        print(f"  {name:28} {text[:90]}{'...' if len(text) > 90 else ''}")


def _last_run(company: str) -> dict[str, Any]:
    rows = _query(
        "SELECT jobs_seen, new_jobs, error_count, guard_reason FROM scrape_runs WHERE company = %s"
        " ORDER BY started_at DESC LIMIT 1",
        company,
    )
    return rows[0] if rows else {}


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


def _without_place(company: str) -> list[dict[str, Any]]:
    return _query(
        "SELECT id, location FROM job_listings WHERE company = %s AND normalization_status IS NULL", company
    )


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
