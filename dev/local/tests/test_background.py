"""What ``./local run`` says about what it did."""

from __future__ import annotations

import asyncio
import json
import sys

import httpx
import pytest

from dev.local import boards, outcome


def _run(**counts) -> dict[str, int]:
    return {"jobs_seen": 5, "new_jobs": 5, "error_count": 0, **counts}


def test_a_scraper_that_failed_is_not_reported_as_fine():
    assert outcome.scraper_problem(_run(), []) is None
    assert "The first: no title" in outcome.scraper_problem(_run(), ["no title", "no title"])
    assert "2 of 5 jobs failed" in outcome.scraper_problem(_run(error_count=2), [])
    assert "no jobs" in outcome.scraper_problem(_run(jobs_seen=0), [])


def test_errors_are_read_from_what_the_scraper_logs(capfd):
    log = "print('12:00:00 - scripts.apple - ERROR - no title'); print('fine')"
    assert outcome.stream([sys.executable, "-c", log]) == (0, ["no title"])
    assert "fine" in capfd.readouterr().out


def test_a_change_names_its_fields():
    before = {"title": "Engineer", "details": {"team": "Maps", "pay": None}}
    after = {"title": "Engineer", "details": {"team": "Ads", "pay": None, "remote": True}}
    assert outcome.changed_fields(before, after) == ["details.team", "details.remote"]


@pytest.mark.parametrize("ats", boards.EMPTY)
def test_a_pretended_answer_is_what_the_provider_client_reads(monkeypatch, tmp_path, ats):
    from importlib import import_module

    fetch = import_module(f"api.services.{ats}_client").fetch_jobs
    monkeypatch.setattr(httpx, "AsyncClient", httpx.AsyncClient)  # put back afterwards
    real = httpx.AsyncClient

    async def read(answer: str):
        httpx.AsyncClient = real
        boards.pretend(ats, answer)
        async with httpx.AsyncClient() as http:
            return await fetch("token", http)

    assert asyncio.run(read("empty")) == []

    empty = boards.EMPTY[ats]
    one = [{"id": "1"}] if isinstance(empty, list) else {**empty, "jobs": [{"id": "1"}]}
    if "meta" in one:
        one["meta"] = {"total": 1}
    file = tmp_path / "one.json"
    file.write_text(json.dumps(one))
    assert [job["id"] for job in asyncio.run(read(str(file)))] == ["1"]

    with pytest.raises(httpx.HTTPStatusError) as failure:
        asyncio.run(read("error"))
    line = boards.explain(failure.value, "acme", {"ats": ats, "board_token": "token"})
    assert line.startswith("acme: HTTPStatusError") and "\n" not in line


def test_a_board_that_does_not_exist_is_named():
    request = httpx.Request("GET", "https://example.test")
    gone = httpx.HTTPStatusError("no", request=request, response=httpx.Response(404, request=request))
    line = boards.explain(gone, "acme", {"ats": "ashby", "board_token": "acmee"})
    assert line == "acme: ashby has no board 'acmee' (404), see companies.board_token"
