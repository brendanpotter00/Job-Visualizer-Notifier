"""BF-10. All four boards share one wait: an idle worker looks for a due retry about every 25 s."""

from __future__ import annotations

import pytest
from boards import BOARDS, StandIn
from conftest import Backend, company_of

JOBS = {"1": "Backend Engineer"}


@pytest.mark.slow
def test_bf10_a_failed_fetch_is_retried(backend: Backend, boards: StandIn) -> None:
    for board in BOARDS:
        boards.fail(company_of(board))
        assert backend.fetch(board)["error_count"] == 1
    for board in BOARDS:
        boards.show(company_of(board), JOBS)

    for board in BOARDS:
        job = backend.wait_for_attempt(f"fetch_{board}_company", attempts=2)
        assert job["status"] == "succeeded"
        assert set(backend.jobs(board)) == set(JOBS)
