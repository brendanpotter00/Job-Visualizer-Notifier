"""ResendEmailSender against the Resend SDK, faked at the SDK's own boundary.

Every other digest test fakes the whole ``EmailSender`` protocol, so this file
is what pins the mapping onto ``resend.Emails.send``: the params, the
idempotency key in the options, the per-call API key and timeout, and the id
coming back. ``resend.Emails.send`` is replaced, so nothing reaches the network.
"""

from __future__ import annotations

from typing import Any

import pytest
import resend

from api.config import Settings
from api.services.email_sender import (
    EmailSendError,
    ResendEmailSender,
    resend_sender_from_settings,
)

FROM = "onesecondswe <jobs@onesecondswe.dev>"


@pytest.fixture(autouse=True)
def clean_tables():
    """No database here: replace conftest's autouse truncation."""
    yield


class FakeEmails:
    """Stands in for ``resend.Emails.send``; records each call."""

    def __init__(self, response: Any) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def send(self, params: dict[str, Any], options: dict[str, Any] | None = None) -> Any:
        self.calls.append(
            {
                "params": params,
                "options": options,
                "api_key": resend.api_key,
                "http_client": resend.default_http_client,
            }
        )
        return self.response


@pytest.fixture
def sdk(monkeypatch: pytest.MonkeyPatch):
    """Swap in a fake ``Emails.send`` and restore the SDK's globals afterwards."""

    def install(response: Any) -> FakeEmails:
        fake = FakeEmails(response)
        monkeypatch.setattr(resend.Emails, "send", staticmethod(fake.send))
        return fake

    # The sender sets these module globals; monkeypatch puts them back.
    monkeypatch.setattr(resend, "api_key", None)
    monkeypatch.setattr(resend, "default_http_client", None)
    return install


def _send(sender: ResendEmailSender, **overrides: Any) -> str:
    values: dict[str, Any] = {
        "to": "reader@example.com",
        "subject": "3 new backend jobs",
        "html": "<p>jobs</p>",
        "text": "jobs",
        "headers": {
            "List-Unsubscribe": "<https://onesecondswe.dev/u/tok>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
        "tags": {"category": "email_digest", "run_date": "2026-12-01", "test_mode": "false"},
        "idempotency_key": "email-digest-42",
    }
    values.update(overrides)
    return sender.send(**values)


def test_send_maps_the_email_onto_resend_and_returns_its_id(sdk):
    fake = sdk({"id": "re_abc123"})
    sender = ResendEmailSender(api_key="re_test_key", from_address=FROM)

    message_id = _send(sender)

    assert message_id == "re_abc123"
    [call] = fake.calls
    assert call["params"] == {
        "from": FROM,
        "to": ["reader@example.com"],
        "subject": "3 new backend jobs",
        "html": "<p>jobs</p>",
        "text": "jobs",
        "headers": {
            "List-Unsubscribe": "<https://onesecondswe.dev/u/tok>",
            "List-Unsubscribe-Post": "List-Unsubscribe=One-Click",
        },
        "tags": [
            {"name": "category", "value": "email_digest"},
            {"name": "run_date", "value": "2026-12-01"},
            {"name": "test_mode", "value": "false"},
        ],
    }
    assert call["options"] == {"idempotency_key": "email-digest-42"}
    # The key and a shorter-than-default timeout are in place for the call.
    assert call["api_key"] == "re_test_key"
    assert isinstance(call["http_client"], resend.RequestsClient)
    assert call["http_client"]._timeout == 15


def test_send_without_an_idempotency_key_sends_empty_options(sdk):
    fake = sdk({"id": "re_1"})

    _send(ResendEmailSender(api_key="re_test_key", from_address=FROM), idempotency_key=None)

    assert fake.calls[0]["options"] == {}


@pytest.mark.parametrize("response", [{}, {"id": ""}, {"id": None}, None, "re_1"])
def test_a_response_without_an_id_is_an_error(sdk, response):
    sdk(response)
    sender = ResendEmailSender(api_key="re_test_key", from_address=FROM)

    with pytest.raises(EmailSendError):
        _send(sender)


def test_an_sdk_error_propagates(sdk, monkeypatch: pytest.MonkeyPatch):
    sdk({"id": "unused"})

    def refuse(params: dict[str, Any], options: dict[str, Any] | None = None) -> Any:
        raise resend.exceptions.ResendError(
            code=422,
            error_type="validation_error",
            message="Invalid `to` field.",
            suggested_action="",
        )

    monkeypatch.setattr(resend.Emails, "send", staticmethod(refuse))

    with pytest.raises(resend.exceptions.ResendError):
        _send(ResendEmailSender(api_key="re_test_key", from_address=FROM))


def test_a_sender_needs_an_api_key():
    with pytest.raises(ValueError):
        ResendEmailSender(api_key="", from_address=FROM)


def test_the_production_sender_comes_from_settings(sdk):
    assert resend_sender_from_settings(Settings(_env_file=None, resend_api_key=None)) is None

    fake = sdk({"id": "re_2"})
    sender = resend_sender_from_settings(
        Settings(_env_file=None, resend_api_key="re_from_settings", email_from=FROM)
    )

    assert sender is not None
    assert _send(sender) == "re_2"
    assert fake.calls[0]["params"]["from"] == FROM
    assert fake.calls[0]["api_key"] == "re_from_settings"
