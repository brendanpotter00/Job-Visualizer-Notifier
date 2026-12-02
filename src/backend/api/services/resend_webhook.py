"""The Resend webhook: verify a delivery, then apply it (PLAN §7).

Resend signs webhooks with Svix: the ``svix-id``, ``svix-timestamp`` and
``svix-signature`` headers over the raw body, keyed by ``RESEND_WEBHOOK_SECRET``
(``whsec_…``). :func:`verify_delivery` checks that with the ``svix`` package,
which also refuses a timestamp more than five minutes off (replay protection).
Nothing touches the database before it passes.

:func:`apply_delivery` then records the delivery in ``resend_events`` and
applies its effect in ONE transaction, so a replay (Svix retries with the same
``svix-id``) is a no-op and a failure leaves no half-applied event:

- ``email.bounced``: a hard bounce suppresses every recipient and marks the
  send ``bounced``. Resend's payload (``data.bounce.type``) says ``Permanent``
  or ``Temporary``; only a bounce explicitly marked temporary/transient/soft is
  treated as soft, which is logged and changes nothing. Anything else, a
  missing ``bounce`` object included, counts as hard.
- ``email.complained``: suppresses every recipient, marks the send ``complained``.
- ``email.delivered``: marks the send ``delivered``.
- Any other type: recorded and acknowledged, no effect.

Sends are matched on ``email_digest_sends.resend_message_id = data.email_id``.
Statuses only move forward (``sent`` → ``delivered`` → ``bounced`` →
``complained``), so a late ``delivered`` never hides a bounce or a complaint.
The suppression list is keyed by address, not by send: Resend reports every
email the account sends (Auth0's verification emails too), and an address that
bounced or complained there should not get a digest either.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import dataclass
from email.utils import parseaddr
from typing import Any

import psycopg2
from psycopg2.extensions import connection as Connection
from svix.webhooks import Webhook, WebhookVerificationError

from ..config import settings

logger = logging.getLogger(__name__)

_SOFT_BOUNCE_TYPES = frozenset({"temporary", "transient", "soft"})

# The statuses each new status may replace. Forward only; ``failed`` (no
# Resend id) is never touched.
_REPLACEABLE_STATUSES: dict[str, list[str]] = {
    "delivered": ["sent"],
    "bounced": ["sent", "delivered"],
    "complained": ["sent", "delivered", "bounced"],
}


class ResendWebhookNotConfigured(RuntimeError):
    """``RESEND_WEBHOOK_SECRET`` is unset or not a usable Svix secret."""


class InvalidResendDelivery(ValueError):
    """The signature, the headers or the body did not verify."""


@dataclass(frozen=True)
class ResendDelivery:
    """A verified webhook delivery: its Svix message id and the parsed event."""

    svix_id: str
    event: dict[str, Any]


def verify_delivery(body: bytes, headers: Mapping[str, str]) -> ResendDelivery:
    """Verify the Svix signature over ``body`` and parse it. No database access.

    Raises :class:`ResendWebhookNotConfigured` when there is no usable secret and
    :class:`InvalidResendDelivery` when the delivery does not verify.
    """
    secret = settings.resend_webhook_secret
    if not secret:
        raise ResendWebhookNotConfigured("RESEND_WEBHOOK_SECRET is not set")
    try:
        verifier = Webhook(secret)
    except Exception as exc:  # a malformed secret: binascii.Error, empty, ...
        raise ResendWebhookNotConfigured("RESEND_WEBHOOK_SECRET is not a valid Svix secret") from exc
    lowered = {key.lower(): value for key, value in headers.items()}
    try:
        verifier.verify(body, lowered)
    except WebhookVerificationError as exc:
        raise InvalidResendDelivery(str(exc)) from exc
    try:
        event = json.loads(body)
    except ValueError as exc:
        raise InvalidResendDelivery("body is not JSON") from exc
    if not isinstance(event, dict):
        raise InvalidResendDelivery("body is not a JSON object")
    # verify() has already refused a delivery without svix-id.
    return ResendDelivery(svix_id=lowered["svix-id"], event=event)


def apply_delivery(conn: Connection, delivery: ResendDelivery) -> bool:
    """Record and apply one verified delivery in a single transaction. Commits.

    Returns False for a replay (its ``svix-id`` was already recorded), which
    changes nothing. Any error rolls back, so the event stays unrecorded and
    Resend's retry applies it.
    """
    event = delivery.event
    event_type = event.get("type")
    if not isinstance(event_type, str) or not event_type:
        event_type = "unknown"
    raw_data = event.get("data")
    data: dict[str, Any] = raw_data if isinstance(raw_data, dict) else {}
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO resend_events (svix_id, type) VALUES (%s, %s)"
            " ON CONFLICT (svix_id) DO NOTHING RETURNING svix_id",
            (delivery.svix_id, event_type),
        )
        if cursor.fetchone() is None:
            conn.rollback()
            logger.info("Resend webhook %s already processed", delivery.svix_id)
            return False
        if event_type == "email.bounced":
            if _is_hard_bounce(data):
                _suppress(cursor, _recipients(data), "bounce", delivery.svix_id)
                _advance_send_status(cursor, data, "bounced")
            else:
                logger.info(
                    "Resend soft bounce for email %s; not suppressing", data.get("email_id")
                )
        elif event_type == "email.complained":
            _suppress(cursor, _recipients(data), "complaint", delivery.svix_id)
            _advance_send_status(cursor, data, "complained")
        elif event_type == "email.delivered":
            _advance_send_status(cursor, data, "delivered")
        conn.commit()
    except psycopg2.Error:
        conn.rollback()
        raise
    return True


def _is_hard_bounce(data: dict[str, Any]) -> bool:
    bounce = data.get("bounce")
    bounce_type = bounce.get("type") if isinstance(bounce, dict) else None
    if isinstance(bounce_type, str) and bounce_type.strip().lower() in _SOFT_BOUNCE_TYPES:
        return False
    return True


def _recipients(data: dict[str, Any]) -> list[str]:
    """``data.to`` as lower-cased bare addresses (a ``Name <addr>`` form is unwrapped)."""
    raw = data.get("to")
    values = [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else []
    addresses: list[str] = []
    for value in values:
        if not isinstance(value, str):
            continue
        address = parseaddr(value)[1].strip().lower()
        if "@" in address and address not in addresses:
            addresses.append(address)
    return addresses


def _suppress(cursor: Any, addresses: list[str], reason: str, svix_id: str) -> None:
    """Upsert each address into email_suppressions. A complaint outranks a bounce."""
    for address in addresses:
        cursor.execute(
            "INSERT INTO email_suppressions (email, reason, source_event_id)"
            " VALUES (%s, %s, %s)"
            " ON CONFLICT (email) DO UPDATE"
            " SET reason = EXCLUDED.reason, source_event_id = EXCLUDED.source_event_id"
            " WHERE email_suppressions.reason = 'bounce' AND EXCLUDED.reason = 'complaint'",
            (address, reason, svix_id),
        )


def _advance_send_status(cursor: Any, data: dict[str, Any], status: str) -> None:
    email_id = data.get("email_id")
    if not isinstance(email_id, str) or not email_id:
        logger.warning("Resend %s event without data.email_id; no send updated", status)
        return
    cursor.execute(
        "UPDATE email_digest_sends SET status = %s"
        " WHERE resend_message_id = %s AND status = ANY(%s)",
        (status, email_id, _REPLACEABLE_STATUSES[status]),
    )


__all__ = [
    "InvalidResendDelivery",
    "ResendDelivery",
    "ResendWebhookNotConfigured",
    "apply_delivery",
    "verify_delivery",
]
