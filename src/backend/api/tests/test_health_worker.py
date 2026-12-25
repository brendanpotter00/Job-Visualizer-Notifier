"""Tests for the /health/worker DB-freshness liveness endpoint.

The endpoint reads the newest `procrastinate_events` row (by id, leaving out
`scheduled` ones) AND `MAX(worker_heartbeats.at)`; if EITHER is older than its
threshold (35 min for events, 10 min for heartbeats) it returns 503. A
`psycopg2.Error` from either probe query also returns 503 (the
probe can't read its data plane, so the data plane is unhealthy).
This is Railway's healthcheckPath: it gates deploys, and Railway keeps
calling it every 30 seconds afterwards, so it also has to be cheap.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture(autouse=True)
def _procrastinate_tables(procrastinate_schema):
    """Every probe here reads `procrastinate_events`, so this module brings its own
    copy of the table. Relying on one some earlier module left in `public` only held
    while one process ran every file in name order; under xdist this file can be the
    first thing its worker's fresh database sees."""


def _wipe(db_conn) -> None:
    cur = db_conn.cursor()
    cur.execute("DELETE FROM procrastinate_events")
    cur.execute("DELETE FROM worker_heartbeats")
    db_conn.commit()


def _insert_event(db_conn, age_seconds: float, type_: str = "succeeded") -> None:
    """Insert one synthetic procrastinate_events row with the given age.

    A negative age puts the row in the future, as Procrastinate does for
    ``scheduled`` events."""
    cur = db_conn.cursor()
    # Procrastinate's schema requires a non-null job_id with a FK to
    # procrastinate_jobs; create a stub row first.
    cur.execute(
        """
        INSERT INTO procrastinate_jobs (queue_name, task_name, args, status)
        VALUES ('test_q', 'test_task', '{}'::jsonb, 'succeeded')
        RETURNING id
        """
    )
    job_id = cur.fetchone()["id"]
    at = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    cur.execute(
        "INSERT INTO procrastinate_events (job_id, type, at) VALUES (%s, %s, %s)",
        (job_id, type_, at),
    )
    db_conn.commit()


def _insert_heartbeat(db_conn, age_seconds: float) -> None:
    at = datetime.now(timezone.utc) - timedelta(seconds=age_seconds)
    cur = db_conn.cursor()
    cur.execute("INSERT INTO worker_heartbeats (at) VALUES (%s)", (at,))
    db_conn.commit()


def test_health_worker_returns_ok_when_both_recent(client, db_conn):
    _wipe(db_conn)
    _insert_event(db_conn, age_seconds=120)
    _insert_heartbeat(db_conn, age_seconds=60)

    resp = client.get("/health/worker")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["gap_seconds"] < 300
    assert body["heartbeat_gap_seconds"] < 120


def test_health_worker_returns_503_when_events_stale(client, db_conn):
    _wipe(db_conn)
    _insert_event(db_conn, age_seconds=40 * 60)  # past 35-min threshold
    _insert_heartbeat(db_conn, age_seconds=60)  # fresh

    resp = client.get("/health/worker")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "stale"
    assert body["gap_seconds"] > 35 * 60


def test_health_worker_dead_worker_is_stale_despite_a_future_retry(client, db_conn):
    """A `scheduled` event's `at` is when the retry is DUE, not when it was
    written. A worker that died right after scheduling one must still read as
    stale, so the newest row of any other type is the one that counts."""
    _wipe(db_conn)
    _insert_event(db_conn, age_seconds=40 * 60, type_="deferred_for_retry")
    _insert_event(db_conn, age_seconds=-60 * 60, type_="scheduled")
    _insert_heartbeat(db_conn, age_seconds=60)  # fresh, so only events decide

    resp = client.get("/health/worker")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "stale"
    assert body["gap_seconds"] > 35 * 60


def test_health_worker_event_read_does_not_scan_the_table(db_conn):
    """Railway runs this probe every 30 seconds. `at` has no index, so
    `MAX(at)` read the whole ~1 GB table each time and kept it in memory."""
    from api.main import _LATEST_EVENT_SQL

    _wipe(db_conn)
    _insert_event(db_conn, age_seconds=60)
    cur = db_conn.cursor()
    cur.execute(
        "INSERT INTO procrastinate_events (job_id, type, at) "
        "SELECT job_id, 'succeeded', now() "
        "FROM procrastinate_events, generate_series(1, 5000)"
    )
    cur.execute("ANALYZE procrastinate_events")
    cur.execute("EXPLAIN " + _LATEST_EVENT_SQL)
    plan = "\n".join(row["QUERY PLAN"] for row in cur.fetchall())
    db_conn.commit()

    assert "Index Scan Backward using procrastinate_events_pkey" in plan, plan
    assert "Seq Scan" not in plan, plan


def test_health_worker_returns_503_when_heartbeat_stale(client, db_conn):
    """A stale heartbeat alone is enough to flip to 503 — catches the case
    where event writes still succeed but the scheduler is hung."""
    _wipe(db_conn)
    _insert_event(db_conn, age_seconds=60)  # fresh
    _insert_heartbeat(db_conn, age_seconds=15 * 60)  # past 10-min threshold

    resp = client.get("/health/worker")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "stale"
    assert body["heartbeat_gap_seconds"] > 10 * 60


def test_health_worker_cold_start_is_ok(client, db_conn):
    """No events or heartbeats ever → cold-start state, not stale."""
    _wipe(db_conn)

    resp = client.get("/health/worker")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "cold"
    assert body["latest_event"] is None
    assert body["latest_heartbeat"] is None


def test_health_worker_returns_503_when_both_stale(client, db_conn):
    """Both streams stale → 503. Pins the `or` short-circuit so a refactor
    to `and` (which would mask a real outage as healthy) is caught."""
    _wipe(db_conn)
    _insert_event(db_conn, age_seconds=40 * 60)  # past 35-min threshold
    _insert_heartbeat(db_conn, age_seconds=15 * 60)  # past 10-min threshold

    resp = client.get("/health/worker")
    assert resp.status_code == 503
    body = resp.json()
    assert body["status"] == "stale"
    assert body["gap_seconds"] > 35 * 60
    assert body["heartbeat_gap_seconds"] > 10 * 60


def test_worker_queues_include_heartbeat():
    """Pin that "heartbeat" is in the worker's queue list. If it gets
    removed, the heartbeat task piles up unprocessed and /health/worker
    flips to 503 — but only in production. Catching it at test time is
    much cheaper than discovering it via a Railway restart loop.
    """
    from api.main import _WORKER_QUEUES

    assert "heartbeat" in _WORKER_QUEUES, (
        f"'heartbeat' queue missing from worker queues={_WORKER_QUEUES!r} — "
        "the */5 heartbeat task would pile up unprocessed and "
        "/health/worker would flip to 503 in production"
    )


def test_worker_queues_include_normalize():
    """Pin that "normalize" is in the worker's queue list. The location
    normalization task is deferred onto this queue; if it gets removed,
    normalize jobs pile up unprocessed and locations are never resolved.
    """
    from api.main import _WORKER_QUEUES

    assert "normalize" in _WORKER_QUEUES, (
        f"'normalize' queue missing from worker queues={_WORKER_QUEUES!r} — "
        "location normalization tasks would pile up unprocessed and "
        "job_listings rows would never get normalized"
    )


def test_health_worker_returns_503_on_db_error(client, test_app, monkeypatch, caplog):
    """A psycopg2.Error from a probe query returns 503 with
    status='db_error'. A liveness probe that can't read its data plane IS
    a liveness failure — Railway should restart, not 500.

    Also asserts the failure is logged at ERROR with exc_info so silent
    removal of the `logger.exception(...)` call would fail this test.
    """
    import logging
    import psycopg2

    from api.dependencies import get_db

    class _BoomCursorCtx:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, *a, **kw):
            raise psycopg2.OperationalError("simulated DB hiccup")

        def fetchone(self):
            return None

    class _BoomConn:
        def cursor(self):
            return _BoomCursorCtx()

        def rollback(self):
            pass

    def override():
        yield _BoomConn()

    # monkeypatch.setitem guarantees restoration even on BaseException.
    monkeypatch.setitem(test_app.dependency_overrides, get_db, override)

    with caplog.at_level(logging.ERROR, logger="api.main"):
        resp = client.get("/health/worker")

    assert resp.status_code == 503, (
        f"expected 503 on DB error (Railway restart signal), got {resp.status_code}"
    )
    assert resp.json()["status"] == "db_error"
    # The log line must include exc_info so the operator can grep for the
    # stack trace in Railway logs. Silent removal of logger.exception
    # would fail this assertion.
    matching = [
        r for r in caplog.records
        if r.levelno == logging.ERROR
        and "health_worker DB query failed" in r.getMessage()
    ]
    assert matching, (
        "expected ERROR log 'health_worker DB query failed' on DB-error path"
    )
    assert matching[0].exc_info is not None, (
        "log line must include exc_info=True so Railway surfaces the stack trace"
    )
