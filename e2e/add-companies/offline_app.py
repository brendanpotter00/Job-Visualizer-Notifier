"""The shared e2e backend of a ``--fast`` run, with the internet replaced by this file.

A real careers site answers differently by the hour: Workday closes for maintenance on
Saturday mornings, and the cases that only need *some* board then failed. So the pages
they paste are made up here, and no other name resolves. A full run asks the real sites.
"""

from __future__ import annotations

import json
import socket
from collections.abc import Callable
from typing import Any

import httpx

from e2e.shared.stack.e2e_app import app

_SOME_PUBLIC_ADDRESS = "93.184.215.14"
_WORKDAY = "cisco.wd5.myworkdayjobs.com"
_JOBS = [
    {
        "title": f"Made-up Engineer {number}",
        "externalPath": f"/job/San-Jose/Made-up-Engineer-{number}_{1000 + number}",
        "locationsText": "San Jose, California, US",
        "postedOn": "Posted Yesterday",
        "bulletFields": [str(1000 + number)],
    }
    for number in range(45)
]


def _page(title: str, body: str = "") -> Callable[[httpx.Request], httpx.Response]:
    html = f"<!doctype html><html><head><title>{title}</title></head><body><h1>{title}</h1>{body}</body></html>"
    return lambda _request: httpx.Response(200, html=html)


def _workday(request: httpx.Request) -> httpx.Response:
    if request.method != "POST" or request.url.path != "/wday/cxs/cisco/Cisco_Careers/jobs":
        return httpx.Response(404, text="not a path of this made-up board")
    asked = json.loads(request.content)
    jobs = _JOBS[asked["offset"] : asked["offset"] + asked["limit"]]
    return httpx.Response(200, json={"total": len(_JOBS), "jobPostings": jobs, "facets": []})


SITES: dict[str, Callable[[httpx.Request], httpx.Response]] = {
    # Its board is only linked from the page, like the real one.
    "jobs.cisco.com": _page("Cisco Careers", f'<a href="https://{_WORKDAY}/Cisco_Careers">Search jobs</a>'),
    _WORKDAY: _workday,
    "jobs.careers.microsoft.com": _page("Microsoft Careers"),
    "www.amazon.jobs": _page("Amazon.jobs"),
    "www.atlassian.com": _page("Careers at Atlassian"),
    "www.lifeatspotify.com": _page("Life at Spotify"),
}


class _MadeUpWeb(httpx.AsyncBaseTransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        site = SITES.get(request.url.host)
        if site is None:
            raise httpx.ConnectError(f"{request.url.host} is not in {__file__}", request=request)
        await request.aread()
        return site(request)


_look_up = socket.getaddrinfo


def _getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
    if host in SITES:
        host = _SOME_PUBLIC_ADDRESS
    elif host not in ("127.0.0.1", "localhost"):
        raise socket.gaierror(f"{host} is not in {__file__}")
    return _look_up(host, *args, **kwargs)


socket.getaddrinfo = _getaddrinfo
# What every client of the backend is made of, also one that is made for one request.
httpx.AsyncHTTPTransport.handle_async_request = _MadeUpWeb.handle_async_request  # type: ignore[method-assign,assignment]

__all__ = ["app"]
