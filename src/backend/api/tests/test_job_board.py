"""The parts of ``job_board.py`` that must hold for every board that uses it."""

import asyncio
import inspect
import logging

import httpcore
import httpx
import pytest
from pydantic import SecretStr

from api.config import settings
from api.tasks import ashby_board, job_board, procrastinate_app
from api.tasks.ashby_board import fetch_ashby_company
from api.tasks.fetch_eightfold_company import fetch_eightfold_company
from api.tasks.gem_board import fetch_gem_company
from api.tasks.greenhouse_board import fetch_greenhouse_company
from api.tasks.lever_board import fetch_lever_company
from scripts.shared import database as db
from scripts.shared.incremental import GuardDecision

BOARDS = ("greenhouse", "ashby", "lever", "gem")
EIGHTFOLD_CONFIG = {"tenant_host": "explore.jobs.netflix.net", "domain": "netflix.com"}


@pytest.mark.parametrize("board", BOARDS)
def test_queued_jobs_still_find_their_task(board):
    fetch = procrastinate_app.tasks[f"fetch_{board}_company"]
    fan_out = procrastinate_app.tasks[f"enqueue_{board}_fan_out"]

    assert list(inspect.signature(fetch.func).parameters) == ["company_id", "board_token"]
    assert list(inspect.signature(fan_out.func).parameters) == ["timestamp"]
    for task, attempts in ((fetch, 5), (fan_out, 3)):
        assert task.queue == f"{board}_fetch"
        assert (task.priority, task.lock, task.queueing_lock) == (0, None, None)
        assert task.pass_context is False
        assert task.retry_strategy.max_attempts == attempts
        assert task.retry_strategy.exponential_wait == 2

    periodic = procrastinate_app.periodic_registry.periodic_tasks[
        (f"enqueue_{board}_fan_out", f"{board}_fan_out")
    ]
    assert periodic.cron == "*/30 * * * *"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fetch, extra",
    [
        (fetch_greenhouse_company, {}),
        (fetch_ashby_company, {}),
        (fetch_lever_company, {}),
        (fetch_gem_company, {}),
        (fetch_eightfold_company, {"provider_config": EIGHTFOLD_CONFIG}),
    ],
    ids=[*BOARDS, "eightfold"],
)
async def test_only_workday_may_use_the_paid_proxy(fetch, extra, db_conn, monkeypatch, caplog):
    monkeypatch.setattr(
        settings, "workday_proxy_url", SecretStr("http://user:pass@proxy.example.com:1")
    )
    clients = []

    class StoppedClient(httpx.AsyncClient):
        async def send(self, request, **kwargs):
            clients.append(self)
            raise httpx.ConnectError("stop before the network", request=request)

    monkeypatch.setattr(httpx, "AsyncClient", StoppedClient)

    with caplog.at_level(logging.ERROR), pytest.raises(httpx.ConnectError):
        await fetch(company_id="acme", board_token="acme", **extra)

    (client,) = set(clients)
    transports = [client._transport, *client._mounts.values()]
    assert not any(isinstance(t._pool, httpcore.AsyncHTTPProxy) for t in transports if t)
    # Several of these messages do not name the board, so the logger must.
    assert {r.name for r in caplog.records} == {f"api.tasks.{fetch.name}"}


def _use_ashby_board(monkeypatch, fetch_jobs):
    monkeypatch.setattr(
        ashby_board, "ASHBY", ashby_board.ASHBY._replace(fetch_jobs=fetch_jobs)
    )


@pytest.mark.asyncio
async def test_a_timeout_reaches_procrastinate(db_conn, monkeypatch):
    async def hang(board_token, http):
        await asyncio.sleep(5)

    _use_ashby_board(monkeypatch, hang)
    monkeypatch.setattr(job_board, "_TASK_TIMEOUT_S", 0.05)

    with pytest.raises(asyncio.TimeoutError):
        await fetch_ashby_company(company_id="hangs", board_token="hangs")


@pytest.mark.asyncio
async def test_a_released_run_closes_on_the_third_miss(db_conn, monkeypatch):
    async def empty(board_token, http):
        return []

    raw = {"id": "gone", "title": "Engineer", "jobUrl": "https://example.com/gone"}
    db.upsert_jobs_batch(db_conn, ashby_board.ASHBY.transform("released", [raw]))
    _use_ashby_board(monkeypatch, empty)
    monkeypatch.setattr(
        job_board, "resolve_safety_guard", lambda *args: GuardDecision(None, released=True)
    )

    open_after = []
    for _ in range(3):
        await fetch_ashby_company(company_id="released", board_token="released")
        open_after.append(db.count_active_jobs(db_conn, "ashby_api", "released"))
        db_conn.rollback()

    assert open_after == [1, 1, 0]
