"""Tests for the run-log cleanup (``tasks/prune_run_logs.py``).

This task deletes production rows for good, so most of these pin what must
SURVIVE: unfinished jobs however old, jobs that finished recently after a long
retry, and everything inside the retention window.
"""

from __future__ import annotations

import asyncio
import os
import threading
from datetime import datetime, timedelta, timezone

import pytest

from api.main import _BULK_QUEUES
from api.tasks import prune_run_logs as prune
from api.tasks.procrastinate_app import procrastinate_app
from api.tests.conftest import _insert_scrape_run
from scripts.shared.utils import get_iso_timestamp

NOW = datetime.now(timezone.utc)


@pytest.fixture(autouse=True)
def _clean(db_conn, procrastinate_schema, monkeypatch):
    # The tasks delete from ``settings.database_url``, which was read at import and
    # can be a developer's own database. Point it at the test one.
    monkeypatch.setattr(prune.settings, "database_url", os.environ["DATABASE_URL"])
    monkeypatch.setattr(prune, "_PAUSE_S", 0.0)
    cur = db_conn.cursor()
    cur.execute("DELETE FROM procrastinate_periodic_defers")
    cur.execute("DELETE FROM procrastinate_jobs")
    cur.execute("DELETE FROM scrape_runs")
    db_conn.commit()
    yield


def _job(db_conn, status: str, *event_days_ago: float) -> int:
    """One job with one event per age given, oldest first."""
    cur = db_conn.cursor()
    cur.execute(
        "INSERT INTO procrastinate_jobs (queue_name, task_name, status) "
        "VALUES ('normalize', 't', %s) RETURNING id",
        (status,),
    )
    job_id = int(cur.fetchone()["id"])
    # Drop what the insert trigger wrote: these tests set the ages themselves.
    cur.execute("DELETE FROM procrastinate_events WHERE job_id = %s", (job_id,))
    for days in event_days_ago:
        cur.execute(
            "INSERT INTO procrastinate_events (job_id, type, at) VALUES (%s, 'started', %s)",
            (job_id, NOW - timedelta(days=days)),
        )
    db_conn.commit()
    return job_id


def _run(db_conn, run_id: str, company: str, days_ago: float) -> None:
    started = (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    _insert_scrape_run(
        db_conn, {"run_id": run_id, "company": company, "started_at": started, "mode": "full"}
    )


def _ids(db_conn, sql: str) -> list:
    db_conn.rollback()
    cur = db_conn.cursor()
    cur.execute(sql)
    return [next(iter(row.values())) for row in cur.fetchall()]


def _jobs_left(db_conn) -> list[int]:
    return _ids(db_conn, "SELECT id FROM procrastinate_jobs ORDER BY id")


def _runs_left(db_conn) -> list[str]:
    return _ids(db_conn, "SELECT run_id FROM scrape_runs ORDER BY run_id")


def _prune(batches) -> tuple[int, bool]:
    return prune._prune_sync(os.environ["DATABASE_URL"], batches, threading.Event())


# --- queue jobs -------------------------------------------------------------


@pytest.mark.parametrize("status", ["succeeded", "failed", "cancelled", "aborted"])
def test_an_old_finished_job_goes_with_its_events(db_conn, status):
    _job(db_conn, status, 15.1, 15)
    kept = _job(db_conn, status, 13.1, 13)

    assert _prune(prune._queue_job_batches) == (1, True)

    assert _jobs_left(db_conn) == [kept]
    assert _ids(db_conn, "SELECT job_id FROM procrastinate_events") == [kept, kept]


@pytest.mark.parametrize("status", ["todo", "doing", "aborting"])
def test_an_unfinished_job_is_never_deleted(db_conn, status):
    """The reconcilers look for exactly these: old and still unfinished."""
    stuck = _job(db_conn, status, 400)

    assert _prune(prune._queue_job_batches) == (0, True)
    assert _jobs_left(db_conn) == [stuck]


def test_age_is_counted_from_the_last_event_not_the_first(db_conn):
    """A job that retried for weeks and finished yesterday is one day old."""
    long_retry = _job(db_conn, "failed", 40, 20, 1)

    assert _prune(prune._queue_job_batches) == (0, True)
    assert _jobs_left(db_conn) == [long_retry]


def test_a_job_without_events_has_no_known_age_and_stays(db_conn):
    unknown = _job(db_conn, "succeeded")

    assert _prune(prune._queue_job_batches) == (0, True)
    assert _jobs_left(db_conn) == [unknown]


def test_the_walk_goes_past_kept_jobs_across_batches(db_conn, monkeypatch):
    """Kept rows fill whole pages; the old finished jobs after them still go."""
    monkeypatch.setattr(prune, "_JOB_BATCH", 2)
    stuck = [_job(db_conn, "doing", 100) for _ in range(4)]
    for _ in range(5):
        _job(db_conn, "succeeded", 50)
    recent = [_job(db_conn, "succeeded", 1) for _ in range(3)]

    assert _prune(prune._queue_job_batches) == (5, True)
    assert _jobs_left(db_conn) == stuck + recent


def test_a_periodic_job_can_be_deleted_and_its_cron_tick_is_remembered(db_conn):
    """``procrastinate_periodic_defers`` points at the job with no cascade. Losing
    that row would let Procrastinate defer the same cron tick twice."""
    job_id = _job(db_conn, "succeeded", 30)
    cur = db_conn.cursor()
    cur.execute(
        "INSERT INTO procrastinate_periodic_defers "
        "(task_name, periodic_id, defer_timestamp, job_id) VALUES ('t', 'p', 1, %s)",
        (job_id,),
    )
    db_conn.commit()

    assert _prune(prune._queue_job_batches) == (1, True)
    assert _ids(db_conn, "SELECT job_id FROM procrastinate_periodic_defers") == [None]


# --- scrape runs ------------------------------------------------------------


def test_old_scrape_runs_go_for_every_company(db_conn, monkeypatch):
    monkeypatch.setattr(prune, "_SCRAPE_RUN_BATCH", 2)
    for company in ("acme", "zeta"):
        for i in range(5):
            _run(db_conn, f"{company}-old-{i}", company, 31 + i)
        _run(db_conn, f"{company}-new", company, 29)
    # A company that no longer runs loses all of its history.
    _run(db_conn, "gone-old", "gone", 90)

    assert _prune(prune._scrape_run_batches) == (11, True)
    assert _runs_left(db_conn) == ["acme-new", "zeta-new"]


def test_the_cutoff_compares_with_what_the_scrapers_write(db_conn):
    """``started_at`` is TEXT. A cutoff in another format would still compare, and
    could delete the wrong rows without an error."""
    now_text = get_iso_timestamp()
    parsed = datetime.strptime(now_text, prune._ISO_FORMAT)
    assert parsed.strftime(prune._ISO_FORMAT) == now_text


def test_no_scrape_runs_at_all_is_fine(db_conn):
    assert _prune(prune._scrape_run_batches) == (0, True)


# --- how a run ends ---------------------------------------------------------


def test_out_of_time_keeps_what_is_done_and_the_next_run_goes_on(db_conn, monkeypatch):
    monkeypatch.setattr(prune, "_JOB_BATCH", 2)
    for _ in range(5):
        _job(db_conn, "succeeded", 50)

    monkeypatch.setattr(prune, "_RUN_BUDGET_S", 0.0)
    assert _prune(prune._queue_job_batches) == (2, False)
    assert len(_jobs_left(db_conn)) == 3

    monkeypatch.setattr(prune, "_RUN_BUDGET_S", 60.0)
    assert _prune(prune._queue_job_batches) == (3, True)
    assert _jobs_left(db_conn) == []


@pytest.mark.asyncio
async def test_cancelling_the_task_stops_the_thread(monkeypatch):
    """A deploy cancels the worker. The delete loop runs in a thread, which a
    cancel does not reach by itself."""
    started, ended = threading.Event(), threading.Event()

    def endless(cur, now):
        try:
            while True:
                started.set()
                yield 1
        finally:
            ended.set()

    monkeypatch.setattr(prune, "_PAUSE_S", 0.01)
    task = asyncio.create_task(prune._prune("test rows", endless))
    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await asyncio.to_thread(ended.wait, 5)


# --- wiring -----------------------------------------------------------------


@pytest.mark.asyncio
async def test_the_tasks_delete_end_to_end(db_conn):
    _job(db_conn, "succeeded", 50)
    _run(db_conn, "old", "acme", 50)

    assert await prune.prune_queue_jobs(timestamp=0) == 1
    assert await prune.prune_scrape_runs(timestamp=0) == 1
    assert _jobs_left(db_conn) == []
    assert _runs_left(db_conn) == []


@pytest.mark.parametrize("task", [prune.prune_queue_jobs, prune.prune_scrape_runs])
def test_each_task_is_scheduled_on_a_queue_the_bulk_lane_drains(task):
    scheduled = {t.task.name for t in procrastinate_app.periodic_registry.periodic_tasks.values()}
    assert task.name in scheduled
    assert task.queue in _BULK_QUEUES
    # A task-level lock is held forever by a job a deploy left in 'doing'.
    assert task.lock is None
