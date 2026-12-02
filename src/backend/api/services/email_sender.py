"""The email digest's one door to Resend (PLAN §3 3.5, §5).

Everything that sends mail takes an :class:`EmailSender` as a parameter, so the
digest run, the admin send-test and their tests never import the Resend SDK
themselves. Production builds one :class:`ResendEmailSender` from settings
(:func:`resend_sender_from_settings`); tests pass a fake that records what it
was asked to send. Nothing else in the codebase talks to Resend.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

import resend

from ..config import Settings, settings

# Resend's SDK times out at 30 s by default. A digest run sends one email at a
# time, so a stuck call would hold the whole run; 15 s is ample for one POST.
_RESEND_TIMEOUT_SECONDS = 15


class EmailSendError(RuntimeError):
    """Resend refused the email or answered with something we cannot use."""


class EmailSender(Protocol):
    """Sends one email and returns the provider's message id."""

    def send(
        self,
        *,
        to: str,
        subject: str,
        html: str,
        text: str,
        headers: Mapping[str, str],
        tags: Mapping[str, str],
        idempotency_key: str | None = None,
    ) -> str:
        """Send one email to ``to``. Returns the message id; raises on failure."""
        ...


class ResendEmailSender:
    """:class:`EmailSender` over the Resend Python SDK.

    ``tags`` become Resend tags (ASCII letters, digits, ``_`` and ``-`` only),
    which the Resend dashboard can filter on. ``idempotency_key`` is passed as
    Resend's ``Idempotency-Key``: a retried call with the same key within 24
    hours is answered with the first call's result instead of a second email.
    """

    def __init__(self, *, api_key: str, from_address: str) -> None:
        if not api_key:
            raise ValueError("a Resend API key is required")
        self._api_key = api_key
        self._from_address = from_address

    def send(
        self,
        *,
        to: str,
        subject: str,
        html: str,
        text: str,
        headers: Mapping[str, str],
        tags: Mapping[str, str],
        idempotency_key: str | None = None,
    ) -> str:
        # The SDK reads its key and HTTP client from module globals. Every
        # sender in this process uses the same key, so setting it per call is
        # safe and keeps this class the only place that knows about it.
        resend.api_key = self._api_key
        resend.default_http_client = resend.RequestsClient(
            timeout=_RESEND_TIMEOUT_SECONDS
        )
        params: resend.Emails.SendParams = {
            "from": self._from_address,
            "to": [to],
            "subject": subject,
            "html": html,
            "text": text,
            "headers": dict(headers),
            "tags": [{"name": name, "value": value} for name, value in tags.items()],
        }
        options: resend.Emails.SendOptions = {}
        if idempotency_key:
            options["idempotency_key"] = idempotency_key
        response = resend.Emails.send(params, options)
        message_id = response.get("id") if isinstance(response, Mapping) else None
        if not isinstance(message_id, str) or not message_id:
            raise EmailSendError("Resend accepted the email but returned no id")
        return message_id


def resend_sender_from_settings(config: Settings | None = None) -> ResendEmailSender | None:
    """The production sender, or ``None`` while ``RESEND_API_KEY`` is unset."""
    cfg = config if config is not None else settings
    if not cfg.resend_api_key:
        return None
    return ResendEmailSender(api_key=cfg.resend_api_key, from_address=cfg.email_from)


def get_email_sender() -> EmailSender | None:
    """FastAPI dependency: the sender the admin email-digest endpoints use.

    Tests replace it through ``app.dependency_overrides`` with a fake.
    """
    return resend_sender_from_settings()
