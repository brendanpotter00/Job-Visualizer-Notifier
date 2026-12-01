"""The email digest's signed link tokens (services/email_tokens.py, PLAN §6).

Pure functions over ``EMAIL_LINK_SECRET``: no database.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

import pytest

from api.config import settings
from api.services.email_tokens import (
    ClickToken,
    EmailLinkSecretMissing,
    UnsubscribeToken,
    mint_click_token,
    mint_unsubscribe_token,
    verify_click_token,
    verify_unsubscribe_token,
)

SECRET = "test-link-secret"
JOB_URL = "https://boards.example.com/acme/jobs/123?gh_src=abc&x=1"


# No database here: replace conftest's autouse table truncation (and the
# Postgres schema it would pull in) with a no-op.
@pytest.fixture(autouse=True)
def clean_tables():
    yield


@pytest.fixture(autouse=True)
def link_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "email_link_secret", SECRET)


def _click(**overrides: object) -> str:
    args: dict = {"send_id": 42, "source_id": "greenhouse", "job_id": "123", "job_url": JOB_URL}
    args.update(overrides)
    return mint_click_token(**args)


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _sign_raw(payload: bytes, secret: str = SECRET) -> str:
    """A token in the documented format, signed by hand: for payloads mint refuses."""
    segment = _b64(payload)
    mac = hmac.new(secret.encode(), segment.encode(), hashlib.sha256).digest()
    return f"{segment}.{_b64(mac)}"


class TestRoundTrip:
    def test_a_click_token_verifies_to_what_was_signed(self) -> None:
        assert verify_click_token(_click()) == ClickToken(
            send_id=42, source_id="greenhouse", job_id="123", url=JOB_URL
        )

    def test_an_unsubscribe_token_verifies_to_its_user(self) -> None:
        token = mint_unsubscribe_token(user_id="a1b2c3")
        assert verify_unsubscribe_token(token) == UnsubscribeToken(user_id="a1b2c3")

    def test_the_format_is_a_base64url_json_payload_and_a_signature(self) -> None:
        segment, signature = _click().split(".")
        padded = segment + "=" * (-len(segment) % 4)
        assert json.loads(base64.urlsafe_b64decode(padded)) == {
            "t": "c", "s": 42, "src": "greenhouse", "j": "123", "u": JOB_URL,
        }
        # URL-safe and unpadded, so the token is one clean path segment.
        assert all(ch.isalnum() or ch in "-_" for ch in segment + signature)

    def test_unsubscribe_payload_carries_only_the_user_id(self) -> None:
        segment = mint_unsubscribe_token(user_id="a1b2c3").split(".")[0]
        padded = segment + "=" * (-len(segment) % 4)
        assert json.loads(base64.urlsafe_b64decode(padded)) == {"t": "u", "uid": "a1b2c3"}

    def test_non_ascii_job_urls_round_trip(self) -> None:
        url = "https://jobs.example.com/zürich/ingénieur"
        assert verify_click_token(_click(job_url=url)).url == url  # type: ignore[union-attr]


class TestRejected:
    def test_a_tampered_payload_is_rejected(self) -> None:
        segment, signature = _click().split(".")
        other_segment = _click(job_url="https://evil.example.com/").split(".")[0]
        assert verify_click_token(f"{other_segment}.{signature}") is None
        # One flipped character of the payload is enough.
        flipped = ("B" if segment[0] != "B" else "C") + segment[1:]
        assert verify_click_token(f"{flipped}.{signature}") is None

    def test_a_tampered_signature_is_rejected(self) -> None:
        segment, signature = _click().split(".")
        for i in (0, len(signature) // 2, len(signature) - 1):
            swapped = "A" if signature[i] != "A" else "B"
            tampered = signature[:i] + swapped + signature[i + 1 :]
            assert verify_click_token(f"{segment}.{tampered}") is None

    def test_a_token_signed_with_another_secret_is_rejected(self) -> None:
        assert verify_click_token(_sign_raw(json.dumps({
            "t": "c", "s": 1, "src": "a", "j": "b", "u": JOB_URL,
        }).encode(), secret="some-other-secret")) is None

    def test_a_click_token_is_not_an_unsubscribe_token_and_vice_versa(self) -> None:
        assert verify_unsubscribe_token(_click()) is None
        assert verify_click_token(mint_unsubscribe_token(user_id="u1")) is None

    @pytest.mark.parametrize(
        "garbage",
        ["", ".", "abc", "abc.", ".abc", "a.b.c", "é.é", "%%%.%%%", "a" * 5000],
    )
    def test_malformed_input_is_just_invalid(self, garbage: str) -> None:
        assert verify_click_token(garbage) is None
        assert verify_unsubscribe_token(garbage) is None

    @pytest.mark.parametrize(
        "payload",
        [
            b"not json",
            b"[1, 2]",
            json.dumps({"t": "c", "s": 1, "src": "a", "j": "b", "u": "javascript:alert(1)"}).encode(),
            json.dumps({"t": "c", "s": 1, "src": "a", "j": "b", "u": "//evil.example.com"}).encode(),
            json.dumps({"t": "c", "s": True, "src": "a", "j": "b", "u": JOB_URL}).encode(),
            json.dumps({"t": "c", "s": 0, "src": "a", "j": "b", "u": JOB_URL}).encode(),
            json.dumps({"t": "c", "s": 2**63, "src": "a", "j": "b", "u": JOB_URL}).encode(),
            json.dumps({"t": "c", "s": "1", "src": "a", "j": "b", "u": JOB_URL}).encode(),
            json.dumps({"t": "c", "s": 1, "src": "", "j": "b", "u": JOB_URL}).encode(),
            json.dumps({"t": "c", "s": 1, "src": "a", "j": "b", "u": JOB_URL, "x": 1}).encode(),
            json.dumps({"t": "u", "uid": ""}).encode(),
            json.dumps({"t": "u", "uid": 7}).encode(),
        ],
    )
    def test_a_correctly_signed_but_invalid_payload_is_rejected(self, payload: bytes) -> None:
        token = _sign_raw(payload)
        assert verify_click_token(token) is None
        assert verify_unsubscribe_token(token) is None

    def test_mint_refuses_a_target_that_is_not_a_web_url(self) -> None:
        with pytest.raises(ValueError):
            _click(job_url="javascript:alert(1)")
        with pytest.raises(ValueError):
            mint_unsubscribe_token(user_id="")


class TestSecret:
    def test_minting_without_a_secret_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(settings, "email_link_secret", None)
        with pytest.raises(EmailLinkSecretMissing):
            _click()
        with pytest.raises(EmailLinkSecretMissing):
            mint_unsubscribe_token(user_id="u1")

    def test_verifying_without_a_secret_fails_closed(self, monkeypatch: pytest.MonkeyPatch) -> None:
        click, unsub = _click(), mint_unsubscribe_token(user_id="u1")
        monkeypatch.setattr(settings, "email_link_secret", None)
        assert verify_click_token(click) is None
        assert verify_unsubscribe_token(unsub) is None

    def test_rotating_the_secret_invalidates_old_tokens(self, monkeypatch: pytest.MonkeyPatch) -> None:
        click = _click()
        monkeypatch.setattr(settings, "email_link_secret", "rotated-secret")
        assert verify_click_token(click) is None


def test_signatures_are_compared_in_constant_time(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verification goes through hmac.compare_digest, the stdlib's constant-time compare."""
    calls: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return real(a, b)

    monkeypatch.setattr(hmac, "compare_digest", spy)
    token = _click()
    assert verify_click_token(token) is not None
    assert verify_click_token(token[:-1] + ("A" if token[-1] != "A" else "B")) is None
    assert len(calls) == 2
