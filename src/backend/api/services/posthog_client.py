"""PostHog analytics client — module-level singleton.

Initialized once from lifespan; imported in routers to capture events.
Call ``init_posthog`` on startup and ``shutdown_posthog`` on shutdown.
"""

import logging
from typing import Any

from posthog import Posthog, identify_context, new_context

logger = logging.getLogger(__name__)

_client: Posthog | None = None


def init_posthog(api_key: str, host: str) -> None:
    global _client
    _client = Posthog(api_key, host=host, enable_exception_autocapture=True)


def shutdown_posthog() -> None:
    if _client is not None:
        _client.shutdown()


def get_posthog() -> Posthog | None:
    return _client


def capture_user_event(
    event: str,
    auth0_id: str,
    properties: dict[str, Any],
    session_id: str | None = None,
) -> None:
    """Mirror one server-side event about a known user to PostHog. Never raises.

    ``distinct_id`` is the provider subject (``users.auth0_id``) the SPA
    ``identify()``s with, so the event joins the person. ``$session_id`` ties it
    to the browser session when one was sent. Analytics must never fail the
    caller, so any error is logged and dropped; with PostHog unset
    (``get_posthog() is None``) this is a no-op.

    Used by the on-site events in ``routers/users.py`` and by the email click
    redirect (``routers/email.py``), so an email click and an on-site Apply
    press land in PostHog the same way.
    """
    ph = get_posthog()
    if ph is None:
        return
    props = dict(properties)
    if session_id:
        props["$session_id"] = session_id
    try:
        with new_context():
            identify_context(auth0_id)
            ph.capture(event, distinct_id=auth0_id, properties=props)
    except Exception:
        logger.warning("PostHog capture failed for %s", event, exc_info=True)
