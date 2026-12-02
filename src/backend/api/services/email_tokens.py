"""Signed tokens for the email digest's links (PLAN §6).

Two kinds, both ``base64url(json payload) + "." + base64url(HMAC-SHA256)``:

- click, ``/c/<token>``: ``{"t":"c","s":send_id,"src":source_id,"j":job_id,"u":job_url}``.
  The redirect goes to ``u`` and nowhere else, so the signature is what stops
  ``/c/`` from being an open redirect.
- unsubscribe, ``/u/<token>``: ``{"t":"u","uid":user_id}``.

The HMAC is taken over the base64url payload segment (as JWS does), so a token
is verified before a byte of it is JSON-decoded. Signatures are compared with
``hmac.compare_digest`` (constant time). Tokens never expire: a digest from
last month must still open its job and still unsubscribe. No email address is
ever put in a token, because a token is a URL.

The key is ``EMAIL_LINK_SECRET``. Without it, minting raises
:class:`EmailLinkSecretMissing` (a digest must not go out with links nobody can
honour) and verifying fails closed: every token is invalid.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Any

from ..config import settings

_CLICK = "c"
_UNSUBSCRIBE = "u"
# job_apply_clicks.email_send_id / email_digest_sends.id are BIGINT.
_MAX_BIGINT = 2**63 - 1


class EmailLinkSecretMissing(RuntimeError):
    """``EMAIL_LINK_SECRET`` is unset, so no link can be signed."""


@dataclass(frozen=True)
class ClickToken:
    """A verified click token: which send, which job, and where to send the reader."""

    send_id: int
    source_id: str
    job_id: str
    url: str


@dataclass(frozen=True)
class UnsubscribeToken:
    """A verified unsubscribe token."""

    user_id: str


def mint_click_token(*, send_id: int, source_id: str, job_id: str, job_url: str) -> str:
    """Sign a click link for one job in one send. Raises if the secret is unset."""
    payload = {"t": _CLICK, "s": send_id, "src": source_id, "j": job_id, "u": job_url}
    if _parse_click(payload) is None:
        raise ValueError("refusing to sign an invalid click payload")
    return _sign(payload)


def mint_unsubscribe_token(*, user_id: str) -> str:
    """Sign an unsubscribe link for one user. Raises if the secret is unset."""
    payload = {"t": _UNSUBSCRIBE, "uid": user_id}
    if _parse_unsubscribe(payload) is None:
        raise ValueError("refusing to sign an invalid unsubscribe payload")
    return _sign(payload)


def verify_click_token(token: str) -> ClickToken | None:
    """The click token's contents, or ``None`` if it is not one we signed."""
    payload = _verified_payload(token)
    return _parse_click(payload) if payload is not None else None


def verify_unsubscribe_token(token: str) -> UnsubscribeToken | None:
    """The unsubscribe token's contents, or ``None`` if it is not one we signed."""
    payload = _verified_payload(token)
    return _parse_unsubscribe(payload) if payload is not None else None


def _secret() -> bytes | None:
    secret = settings.email_link_secret
    return secret.encode("utf-8") if secret else None


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _mac(secret: bytes, segment: str) -> bytes:
    return hmac.new(secret, segment.encode("ascii"), hashlib.sha256).digest()


def _sign(payload: dict[str, Any]) -> str:
    secret = _secret()
    if secret is None:
        raise EmailLinkSecretMissing("EMAIL_LINK_SECRET is not set")
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    segment = _b64encode(body.encode("utf-8"))
    return f"{segment}.{_b64encode(_mac(secret, segment))}"


def _verified_payload(token: str) -> dict[str, Any] | None:
    """Check the signature, THEN decode. Any malformed input is just invalid."""
    secret = _secret()
    if secret is None:
        return None
    if not token.isascii():
        return None
    segment, dot, signature = token.partition(".")
    if not dot or not segment or not signature:
        return None
    # Compare the encoded signature against the one we would mint, rather than
    # decoding the presented one: base64 has spare bits, so decoding would let
    # several spellings of one signature through.
    expected = _b64encode(_mac(secret, segment))
    if not hmac.compare_digest(signature.encode("ascii"), expected.encode("ascii")):
        return None
    try:
        payload = json.loads(_b64decode(segment))
    except (binascii.Error, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _parse_click(payload: dict[str, Any]) -> ClickToken | None:
    send_id, source_id, job_id, url = (
        payload.get("s"),
        payload.get("src"),
        payload.get("j"),
        payload.get("u"),
    )
    if payload.get("t") != _CLICK or set(payload) != {"t", "s", "src", "j", "u"}:
        return None
    # bool is an int subclass; True is not a send id.
    if not isinstance(send_id, int) or isinstance(send_id, bool):
        return None
    if not 0 < send_id <= _MAX_BIGINT:
        return None
    if not (isinstance(source_id, str) and isinstance(job_id, str) and isinstance(url, str)):
        return None
    if not (source_id and job_id and url):
        return None
    # Even a signed target must be a web URL: never javascript:, data: or a
    # scheme-relative //host the browser would resolve against our origin.
    if not url.lower().startswith(("https://", "http://")):
        return None
    return ClickToken(send_id=send_id, source_id=source_id, job_id=job_id, url=url)


def _parse_unsubscribe(payload: dict[str, Any]) -> UnsubscribeToken | None:
    user_id = payload.get("uid")
    if payload.get("t") != _UNSUBSCRIBE or set(payload) != {"t", "uid"}:
        return None
    if not isinstance(user_id, str) or not user_id:
        return None
    return UnsubscribeToken(user_id=user_id)


__all__ = [
    "ClickToken",
    "EmailLinkSecretMissing",
    "UnsubscribeToken",
    "mint_click_token",
    "mint_unsubscribe_token",
    "verify_click_token",
    "verify_unsubscribe_token",
]
