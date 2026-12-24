"""A local stand-in for the Greenhouse, Ashby, Lever and Gem job-board APIs."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

BOARDS = ("greenhouse", "ashby", "lever", "gem")
POSTED = "2026-01-02T03:04:05+00:00"

_PATHS = {
    "greenhouse": "/greenhouse/{token}/jobs?content=true",
    "ashby": "/ashby/{token}?includeCompensation=true",
    "lever": "/lever/{token}?mode=json",
    "gem": "/gem/{token}/job_posts/",
}


def _payload(board: str, jobs: dict[str, str]) -> Any:
    rows = list(jobs.items())
    if board == "greenhouse":
        return {
            "jobs": [
                {"id": i, "title": t, "absolute_url": f"https://example.com/{i}",
                 "location": {"name": "Springfield"}, "first_published": POSTED}
                for i, t in rows
            ],
            "meta": {"total": len(rows)},
        }
    if board == "ashby":
        return {
            "jobs": [
                {"id": i, "title": t, "jobUrl": f"https://example.com/{i}",
                 "location": "Springfield", "publishedAt": POSTED}
                for i, t in rows
            ]
        }
    if board == "lever":
        return [
            {"id": i, "text": t, "hostedUrl": f"https://example.com/{i}",
             "categories": {"location": "Springfield"}, "createdAt": 1767323045000}
            for i, t in rows
        ]
    return [
        {"id": i, "title": t, "absolute_url": f"https://example.com/{i}",
         "location": {"name": "Springfield"}, "first_published_at": POSTED}
        for i, t in rows
    ]


class StandIn:
    """What each company's board answers: ``{job id: title}``, or a 503."""

    def __init__(self, port: int) -> None:
        self._jobs: dict[str, dict[str, str]] = {}
        self._failing: set[str] = set()
        stand_in = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                stand_in._answer(self)

            def log_message(self, *args: Any) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def show(self, token: str, jobs: dict[str, str]) -> None:
        self._failing.discard(token)
        self._jobs[token] = dict(jobs)

    def fail(self, token: str) -> None:
        self._jobs.setdefault(token, {})
        self._failing.add(token)

    def clear(self) -> None:
        self._jobs.clear()
        self._failing.clear()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _answer(self, request: BaseHTTPRequestHandler) -> None:
        for token, jobs in list(self._jobs.items()):
            for board, path in _PATHS.items():
                if request.path == path.format(token=token):
                    body = json.dumps(_payload(board, jobs)).encode()
                    request.send_response(503 if token in self._failing else 200)
                    request.send_header("Content-Length", str(len(body)))
                    request.end_headers()
                    request.wfile.write(body)
                    return
        request.send_error(404)
