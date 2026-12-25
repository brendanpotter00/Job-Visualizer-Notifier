"""One request's database work must not hold up the others.

The handlers in ``routers/users.py`` and ``routers/user_companies.py`` call psycopg2,
which blocks its thread until Postgres answers. In an ``async def`` handler that thread
is the event loop, so every other request waits for each round trip. A plain ``def``
handler runs in the thread pool, so a page's requests overlap.

These tests send requests to the real app on ONE event loop, as uvicorn does.
``TestClient`` would hide the fault: it starts a new loop for every call.
"""

import asyncio
import importlib
import inspect
import pkgutil
import threading
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx
import pytest
from fastapi.routing import APIRoute
from psycopg2.extras import RealDictCursor

from api import routers
from api.auth.dependencies import get_current_user
from api.config import settings
from api.dependencies import close_pool, get_db, get_db_awake, init_pool
from api.main import app
from api.routers import user_companies, users
from api.services import posthog_client, user_service
from api.services.rate_limit import user_company_rename_rate_limiter

from .conftest import TEST_DB_URL, _insert_user, _make_user

EMAIL = "overlap@example.com"

# How long the first request waits for the second. They meet within milliseconds when
# they overlap, so this is only spent when they do not.
MEET_SECONDS = 10

# (method, path, JSON body, router module, service call to meet in, status). The caller
# has no ``users`` row, so a handler that needs one answers 404 or 403 after that call.
# PUT /enabled-companies is missing on purpose: see the last test.
ROUTES = [
    ("GET", "/api/users", None, users, "get_or_create_user", 200),
    ("POST", "/api/users/visit", None, users, "get_or_create_user", 204),
    ("POST", "/api/users/apply-click",
     {"sourceId": "google_scraper", "jobId": "1", "surface": "recent"},
     users, "get_or_create_user", 204),
    ("POST", "/api/users/onboarding", {}, users, "get_or_create_user", 200),
    ("PUT", "/api/users", {"displayName": "A"}, users, "update_user", 404),
    ("GET", "/api/users/enabled-companies", None, users, "get_user_by_email", 200),
    ("GET", "/api/users/companies", None, user_companies, "get_user_by_email", 200),
    ("GET", "/api/users/companies/jobs", None, user_companies, "get_user_by_email", 200),
    ("PATCH", "/api/users/companies/abc", {"displayName": "A"},
     user_companies, "get_user_by_email", 404),
    ("DELETE", "/api/users/companies/abc", None, user_companies, "get_user_by_email", 404),
    ("GET", "/api/users/companies/abc/jobs", None, user_companies, "get_user_by_email", 403),
]


@pytest.fixture(autouse=True)
def signed_in_app(db_conn, monkeypatch):
    """The real app with its own small pool, as a caller who has no ``users`` row yet."""
    monkeypatch.setattr(settings, "internal_api_key", None)
    monkeypatch.setattr(settings, "custom_company_sources_enabled", True)
    monkeypatch.setitem(
        app.dependency_overrides, get_current_user,
        lambda: {"sub": "auth0|overlap", "email": EMAIL},
    )
    user_company_rename_rate_limiter.reset()
    init_pool(TEST_DB_URL, minconn=1, maxconn=2)
    yield
    close_pool()
    user_company_rename_rate_limiter.reset()


def _send_together(*requests: tuple[str, str, dict | None]) -> list[httpx.Response]:
    async def send() -> list[httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await asyncio.gather(
                *(client.request(method, path, json=body) for method, path, body in requests)
            )

    return asyncio.run(send())


def _meet_then(real):
    """``real``, except that nobody gets past it until two callers are in it at once."""
    barrier = threading.Barrier(2, timeout=MEET_SECONDS)

    def meet(*args, **kwargs):
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            raise AssertionError("the other request never got here: the event loop was blocked")
        return real(*args, **kwargs)

    return meet


@pytest.mark.parametrize(
    "method, path, body, router, service_call, status",
    ROUTES,
    ids=[f"{method} {path}" for method, path, *_ in ROUTES],
)
def test_two_requests_are_inside_the_handler_at_once(
    monkeypatch, method, path, body, router, service_call, status
):
    monkeypatch.setattr(router, service_call, _meet_then(getattr(router, service_call)))

    responses = _send_together((method, path, body), (method, path, body))

    assert [r.status_code for r in responses] == [status, status]


def test_parallel_first_requests_make_one_user_and_one_sign_up_event(
    db_conn, monkeypatch
):
    """A first page load sends ``GET /api/users`` and ``/visit`` together, and either may
    create the row. Meeting in ``uuid4`` (called between the lookup and the INSERT)
    forces the worst case: both looked, and neither found a user."""
    posthog = MagicMock()
    monkeypatch.setattr(posthog_client, "get_posthog", lambda: posthog)
    monkeypatch.setattr(
        user_service, "uuid", SimpleNamespace(uuid4=_meet_then(uuid.uuid4))
    )

    responses = _send_together(
        ("GET", "/api/users", None), ("POST", "/api/users/visit", None)
    )

    assert [r.status_code for r in responses] == [200, 204]
    cursor = db_conn.cursor()
    cursor.execute("SELECT id, visit_count FROM users WHERE email = %s", (EMAIL,))
    rows = cursor.fetchall()
    assert [(row["id"], row["visit_count"]) for row in rows] == [(responses[0].json()["id"], 1)]
    events = [call.args[0] for call in posthog.capture.call_args_list]
    assert events.count("user_visited") == 1
    assert events.count("user_signed_up") == 1


def test_overlapping_saves_of_one_company_list_keep_one_of_the_lists(db_conn):
    """``set_enabled_companies`` deletes the old rows, then inserts the new ones. Two saves
    of one user's list that overlap collide on the primary key (a 500) or keep both lists.
    ``update_enabled_companies`` stays ``async def`` until the service locks the user's row
    first: today the event loop is what makes the second save wait."""
    _insert_user(db_conn, _make_user({"auth0_id": "auth0|overlap", "email": EMAIL}))
    lists = [[f"{tab}-{n:03}" for n in range(120)] for tab in ("a", "b")]
    path = "/api/users/enabled-companies"

    responses = _send_together(*(("PUT", path, {"companyIds": ids}) for ids in lists))

    assert [r.status_code for r in responses] == [200, 200]
    [saved] = _send_together(("GET", path, None))
    assert saved.json()["companyIds"] in lists


# ``async def`` code that is handed a connection nobody has asked, and why that is safe.
NOT_ASKED = {
    "stripe_webhook": "does all its database work in the thread pool",
    "resend_webhook": "does all its database work in the thread pool",
    "dev_reset_status": "is never registered in production",
    "dev_reset_custom_companies": "is never registered in production",
}


def _in_call_order(dependant):
    """A route's dependencies and then its handler, in the order FastAPI calls them."""
    for sub in dependant.dependencies:
        yield from _in_call_order(sub)
    yield dependant


def test_async_code_only_gets_a_connection_that_has_been_asked():
    """``get_db`` hands a connection out without a query, so on a frozen Postgres the
    first query hangs. In ``async def`` code that stops the whole API. ``get_db_awake``
    makes the first query in a worker thread, so it has to run before such code."""
    modules = pkgutil.iter_modules(routers.__path__, f"{routers.__name__}.")
    every_router = [importlib.import_module(module.name).router for module in modules]
    not_asked = set()
    for route in [route for router in (*every_router, app) for route in router.routes]:
        if not isinstance(route, APIRoute):
            continue
        asked = False
        for step in _in_call_order(route.dependant):
            asked = asked or step.call is get_db_awake
            is_async = inspect.iscoroutinefunction(step.call) or inspect.isasyncgenfunction(
                step.call
            )
            if is_async and not asked and any(sub.call is get_db for sub in step.dependencies):
                not_asked.add(step.call.__name__)

    assert not_asked == set(NOT_ASKED)


@pytest.mark.parametrize(
    "method, path, body, status",
    [
        ("PUT", "/api/users/enabled-companies", {"companyIds": []}, 404),
        ("GET", "/api/admin/users", None, 403),
    ],
    ids=["visitor", "admin"],
)
def test_a_first_query_that_hangs_holds_up_nobody_else(monkeypatch, method, path, body, status):
    """Postgres stops answering just before the request's first query."""
    hanging, answered = threading.Event(), threading.Event()
    execute = RealDictCursor.execute

    def hang_once(cursor, query, params=None):
        ours = "SET search_path" not in str(query)  # get_db sends that one, and only in tests
        if ours and not hanging.is_set():
            hanging.set()
            assert answered.wait(MEET_SECONDS), "no answer in time: the event loop was blocked"
        return execute(cursor, query, params)

    monkeypatch.setattr(RealDictCursor, "execute", hang_once)

    async def send() -> tuple[httpx.Response, httpx.Response]:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            stuck = asyncio.create_task(client.request(method, path, json=body))
            assert await asyncio.to_thread(hanging.wait, MEET_SECONDS)
            other = await client.get("/health")
            answered.set()
            return other, await stuck

    other, stuck = asyncio.run(send())

    assert [other.status_code, stuck.status_code] == [200, status]
