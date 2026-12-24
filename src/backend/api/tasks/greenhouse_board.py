"""The Greenhouse job board: what the shared path in ``job_board.py`` needs, and its two tasks."""

from __future__ import annotations

from ..services.greenhouse_client import SOURCE_ID, fetch_jobs, transform_to_job_listings
from .job_board import (
    FAN_OUT_CRON,
    FAN_OUT_RETRY,
    FETCH_RETRY,
    JobBoard,
    fetch_board,
    queue_companies,
)
from .procrastinate_app import procrastinate_app

GREENHOUSE = JobBoard(
    name="greenhouse",
    source_id=SOURCE_ID,
    fetch_jobs=fetch_jobs,
    transform=transform_to_job_listings,
)


@procrastinate_app.task(
    queue="greenhouse_fetch", name="fetch_greenhouse_company", retry=FETCH_RETRY
)
async def fetch_greenhouse_company(company_id: str, board_token: str) -> None:
    await fetch_board(GREENHOUSE, company_id, board_token)


@procrastinate_app.periodic(cron=FAN_OUT_CRON, periodic_id="greenhouse_fan_out")
@procrastinate_app.task(
    queue="greenhouse_fetch", name="enqueue_greenhouse_fan_out", retry=FAN_OUT_RETRY
)
async def enqueue_greenhouse_fan_out(timestamp: int) -> int:
    return await queue_companies(GREENHOUSE, fetch_greenhouse_company, timestamp)
