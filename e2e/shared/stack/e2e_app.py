"""The backend of an e2e section: the real app, with two things changed.

1. The public key that sign-in tokens are checked against is ours
   (``shared/auth/keypair.py``) instead of Auth0's. Everything else about a token is
   still checked for real: algorithm, audience, issuer, expiry, the email claim.
2. The schedules are off, apart from the heartbeat. Production fetches job boards every
   half hour; here that would put real requests, and rows nobody seeded, into whichever
   run is under way at that minute.

It refuses to start on a database that is not ours, on a hosting platform, or with a
credential the section did not ask for. Started by ``e2e/run.sh``, never by ``api.main``;
with the real ``AUTH0_DOMAIN`` production rejects our tokens by signature and by issuer.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import api.auth.jwt as jwt_module
import api.tasks  # noqa: F401  (registers the schedules)
from api.config import settings
from api.tasks.procrastinate_app import procrastinate_app

from dev.local.stack_app import KEPT_SCHEDULES, Refused, check_hosting, check_settings, keep_only

from ..auth.keypair import public_key

# Set by the runner (dev/local/e2e.py) for the sections that need a key.
_allowed = frozenset(os.environ.get("E2E_ALLOWED_SETTINGS", "").split(",")) - {""}

check_hosting(os.environ)
check_settings(settings, allowed=_allowed)
if settings.database_url.rpartition("/")[2] != os.environ["E2E_EXPECTED_DB"]:
    raise Refused(f"DATABASE_URL is not {os.environ['E2E_EXPECTED_DB']}, the database of this run")
if settings.capture_use_browserbase and "capture_use_browserbase" not in _allowed:
    raise Refused("CAPTURE_USE_BROWSERBASE is on, which opens paid browser sessions")
if settings.auth0_domain != "e2e.local.test":
    raise Refused(f"AUTH0_DOMAIN is {settings.auth0_domain!r}, not our own 'e2e.local.test'")

_key = SimpleNamespace(key=public_key())
# Looked up by name on every request, so replacing it here is enough.
jwt_module._get_jwks_client = lambda: SimpleNamespace(  # type: ignore[assignment]
    get_signing_key_from_jwt=lambda _token: _key
)
keep_only(procrastinate_app.periodic_registry.periodic_tasks, KEPT_SCHEDULES)

from api.main import app  # noqa: E402

__all__ = ["app"]
