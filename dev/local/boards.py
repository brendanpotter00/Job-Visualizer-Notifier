"""Standing in for a company's job board, to see what a changed, empty or broken one
does here. For the providers whose whole board is one answer."""

from __future__ import annotations

import functools
import json
from pathlib import Path
from typing import Any

import httpx

EMPTY: dict[str, Any] = {
    "ashby": {"jobs": []},
    "greenhouse": {"jobs": [], "meta": {"total": 0}},
    "lever": [],
    "gem": [],
}


def pretend(ats: str, answer: str) -> None:
    """From here on, every request of this process gets ``answer``."""
    if answer == "error":
        status, body = 500, b"pretended error"
    elif answer == "empty":
        status, body = 200, json.dumps(EMPTY[ats]).encode()
    elif Path(answer).is_file():
        status, body = 200, Path(answer).read_bytes()
        try:
            json.loads(body)
        except ValueError as wrong:
            raise SystemExit(f"error: {answer} is not JSON: {wrong}") from None
    else:
        raise SystemExit(f"error: --answer takes a file, empty or error; there is no file {answer}")
    _for_every_client(transport=httpx.MockTransport(lambda _: httpx.Response(status, content=body)))


def keep(file: Path) -> None:
    """Save what the board really answers, as something to edit for ``pretend``."""

    async def save(response: httpx.Response) -> None:
        if response.is_success:
            file.parent.mkdir(exist_ok=True)
            file.write_bytes(await response.aread())

    _for_every_client(event_hooks={"response": [save]})


def _for_every_client(**extra: Any) -> None:
    setattr(httpx, "AsyncClient", functools.partial(httpx.AsyncClient, **extra))


def explain(failure: Exception, company: str, row: dict[str, Any]) -> str:
    """One line on why a board could not be read."""
    if isinstance(failure, httpx.HTTPStatusError) and failure.response.status_code == 404:
        return f"{company}: {row['ats']} has no board {row['board_token']!r} (404), see companies.board_token"
    return f"{company}: {type(failure).__name__}: {str(failure).partition(chr(10))[0][:300]}"
