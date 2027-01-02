"""The backend of the local stack: the real app, cut off from the outside world.

Started by ``./local up`` as ``uvicorn --factory dev.local.stack_app:create_app``. On top of
``e2e_app.py``, which checks sign-in tokens against this checkout's own key instead
of Auth0's, it refuses to start anywhere but here, turns the schedules off, writes
mail to disk, and hands out sign-in tokens.

None of this is in the production image: the Dockerfile copies ``src/backend/api``
and ``scripts``, never ``dev`` or ``e2e``.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import AsyncIterator, Collection, Mapping
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request

from . import migration_log
from .accounts import Kind, sign_in
from .checkout import DATABASE_PREFIX

# Made-up values the app needs to have at all. Same as in env.local-stack.
LOCAL_VALUES = {
    "internal_api_key": "local-internal-key",
    "resend_api_key": "re_local_outbox",
    "email_link_secret": "local-email-link-secret",
}
# Every other schedule reaches the internet or spends money. Listed here are the ones
# to keep, so a schedule added next month is off until somebody decides otherwise.
KEPT_SCHEDULES = frozenset({"heartbeat", "interactive_heartbeat", "heartbeat_cleanup"})


class Refused(RuntimeError):
    """This process would not be a local stack."""


def check_hosting(environ: Mapping[str, str]) -> None:
    hosted = sorted(name for name in environ if name.startswith(("RAILWAY_", "VERCEL")))
    if hosted:
        raise Refused(f"the local stack does not run on a hosting platform ({hosted[0]} is set)")


def check_settings(settings: Any, prefix: str = DATABASE_PREFIX, allowed: Collection[str] = ()) -> None:
    """The database is ours, and no credential is set except those ``allowed``. By name,
    so that a credential setting added next month is covered without an edit here."""
    from psycopg2.extensions import parse_dsn

    from api.services.dev_reset import NonLocalDatabaseError, assert_local_database

    try:
        assert_local_database(settings.database_url)
    except NonLocalDatabaseError:
        raise Refused("the local stack needs a database on this machine, not DATABASE_URL's") from None
    # libpq's own reading of it: a ``?dbname=`` beats the name in the path.
    name = parse_dsn(settings.database_url).get("dbname", "")
    if not name.startswith(prefix):
        raise Refused(f"database {name!r} is not one of ours ({prefix}...)")

    for setting in type(settings).model_fields:
        secret = setting.endswith(("_key", "_token", "_secret")) or setting == "workday_proxy_url"
        value = getattr(settings, setting)
        if secret and value and setting not in allowed and value != LOCAL_VALUES.get(setting):
            raise Refused(f"{setting.upper()} is set; the local stack runs without it")


def keep_only(schedules: dict[tuple[str, str], Any], kept: frozenset[str]) -> None:
    for key in [key for key in schedules if key[1] not in kept]:
        del schedules[key]


def write_mail(outbox: Path, **mail: Any) -> str:
    """Stands in for ``ResendEmailSender.send``: same arguments, same kind of answer."""
    outbox.mkdir(parents=True, exist_ok=True)
    message_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{time.monotonic_ns() % 10**6:06d}"
    (outbox / f"{message_id}.html").write_text(mail["html"])
    (outbox / f"{message_id}.txt").write_text(mail["text"])
    envelope = {name: mail[name] for name in ("to", "subject", "headers", "tags")}
    (outbox / f"{message_id}.json").write_text(json.dumps(envelope, indent=1, default=dict))
    return message_id


def note_migrations(app: FastAPI) -> None:
    """The app runs new migrations whenever it starts, which is also after every edit."""
    from api.config import settings

    start = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[Any]:
        async with AsyncExitStack() as running:
            with migration_log.noting(settings.database_url):
                state = await running.enter_async_context(start(app))
            yield state

    app.router.lifespan_context = lifespan


def cut_off() -> None:
    """Everything above, applied to this process. ``background.py`` needs it too."""
    check_hosting(os.environ)
    from api.config import settings

    check_settings(settings)

    import api.tasks  # noqa: F401  (registers the schedules)
    from api.services.email_sender import ResendEmailSender
    from api.tasks.procrastinate_app import procrastinate_app

    keep_only(procrastinate_app.periodic_registry.periodic_tasks, KEPT_SCHEDULES)
    outbox = Path(os.environ["LOCAL_RUN_DIR"], "outbox")
    setattr(ResendEmailSender, "send", lambda self, **mail: write_mail(outbox, **mail))


def create_app() -> FastAPI:
    cut_off()
    from api.auth import internal_key
    from e2e.shared.auth.mint import mint_token
    from e2e.shared.stack.e2e_app import app

    def token(kind: Kind | Literal["again"], request: Request) -> dict[str, str]:
        # A page elsewhere can point its own name at 127.0.0.1 and then read answers
        # as if they were its own. Its name still shows up here.
        if request.url.hostname not in {"127.0.0.1", "localhost"}:
            raise HTTPException(403, "only for this machine")
        who = sign_in(kind, Path(os.environ["LOCAL_RUN_DIR"], "last-new-account"))
        if who is None:
            raise HTTPException(404, "no brand-new account was made yet")
        claims = {
            "sub": who.subject,
            "email": who.email,
            "given_name": who.given_name,
            "family_name": "",
        }
        return {"token": mint_token(claims)}

    # So that the API docs open in a browser, which cannot send the key.
    internal_key._EXEMPT_PATHS |= {"/docs", "/openapi.json"}
    note_migrations(app)
    app.add_api_route("/api/__local/token/{kind}", token, methods=["GET"])
    return app
