"""The Resend webhook, ``POST /api/email/webhook`` (routers/email.py, PLAN §7).

Deliveries are signed with svix's own ``Webhook.sign`` over the raw body, the
way Resend (through Svix) signs them, and verified by the real ``svix`` parser.
Payloads follow Resend's documented shape: ``{"type", "created_at", "data":
{"email_id", "to": [...], "bounce": {"type", "subType", "message"}}}``.
"""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from svix.webhooks import Webhook

from api.config import settings

from .conftest import _insert_user, _make_user

WEBHOOK_SECRET = "whsec_" + base64.b64encode(b"resend-webhook-test-secret-32by").decode()
MESSAGE_ID = "4ef9a417-02e9-4d39-ad75-9611e0fcc33c"


@pytest.fixture(autouse=True)
def webhook_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "resend_webhook_secret", WEBHOOK_SECRET)


def _payload(event_type: str, *, to: Any = None, email_id: str = MESSAGE_ID, **data: Any) -> bytes:
    return json.dumps(
        {
            "type": event_type,
            "created_at": "2026-12-01T23:00:01.000Z",
            "data": {
                "created_at": "2026-12-01T23:00:00.000Z",
                "email_id": email_id,
                "from": "onesecondswe <jobs@onesecondswe.dev>",
                "to": ["reader@example.com"] if to is None else to,
                "subject": "3 new jobs",
                **data,
            },
        }
    ).encode()


def _headers(
    body: bytes,
    *,
    svix_id: str = "msg_1",
    secret: str = WEBHOOK_SECRET,
    sent_at: datetime | None = None,
) -> dict[str, str]:
    when = sent_at or datetime.now(timezone.utc)
    return {
        "svix-id": svix_id,
        "svix-timestamp": str(int(when.timestamp())),
        "svix-signature": Webhook(secret).sign(svix_id, when, body.decode()),
        "content-type": "application/json",
    }


def _post(client, body: bytes, headers: dict[str, str] | None = None, **sign: Any):
    return client.post(
        "/api/email/webhook", content=body, headers=headers if headers is not None else _headers(body, **sign)
    )


def _seed_send(db_conn, *, status: str = "sent") -> int:
    user = _make_user({"email": "reader@example.com"})
    _insert_user(db_conn, user)
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO email_digest_sends"
            " (user_id, run_date, to_email, job_count, resend_message_id, status)"
            " VALUES (%s, current_date, 'reader@example.com', 3, %s, %s) RETURNING id",
            (user["id"], MESSAGE_ID, status),
        )
        send_id = cur.fetchone()["id"]
    db_conn.commit()
    return send_id


def _send_status(db_conn, send_id: int) -> str:
    with db_conn.cursor() as cur:
        cur.execute("SELECT status FROM email_digest_sends WHERE id = %s", (send_id,))
        status = cur.fetchone()["status"]
    db_conn.commit()
    return status


def _suppressions(db_conn) -> dict[str, tuple[str, str | None]]:
    with db_conn.cursor() as cur:
        cur.execute("SELECT email, reason, source_event_id FROM email_suppressions")
        rows = {r["email"]: (r["reason"], r["source_event_id"]) for r in cur.fetchall()}
    db_conn.commit()
    return rows


def _events(db_conn) -> list[tuple[str, str]]:
    with db_conn.cursor() as cur:
        cur.execute("SELECT svix_id, type FROM resend_events ORDER BY received_at, svix_id")
        rows = [(r["svix_id"], r["type"]) for r in cur.fetchall()]
    db_conn.commit()
    return rows


class TestVerification:
    def test_503_when_the_secret_is_unset(self, client, db_conn, monkeypatch):
        monkeypatch.setattr(settings, "resend_webhook_secret", None)
        assert _post(client, _payload("email.delivered")).status_code == 503

    def test_503_when_the_secret_is_not_a_svix_secret(self, client, db_conn, monkeypatch):
        monkeypatch.setattr(settings, "resend_webhook_secret", "whsec_!!!")
        assert _post(client, _payload("email.delivered")).status_code == 503

    def test_413_on_an_oversized_body_before_any_signature_work(self, client, db_conn):
        from api.routers.email import MAX_WEBHOOK_BODY_BYTES

        body = b"x" * (MAX_WEBHOOK_BODY_BYTES + 1)
        resp = _post(client, body, headers={"svix-id": "a", "svix-timestamp": "1", "svix-signature": "v1,x"})
        assert resp.status_code == 413

    def test_a_bad_signature_is_400_and_writes_nothing(self, client, db_conn):
        _seed_send(db_conn)
        body = _payload("email.complained")
        other_secret = "whsec_" + base64.b64encode(b"some-other-secret-entirely-here").decode()

        assert _post(client, body, secret=other_secret).status_code == 400
        assert _events(db_conn) == []
        assert _suppressions(db_conn) == {}

    def test_a_body_changed_after_signing_is_400(self, client, db_conn):
        headers = _headers(_payload("email.delivered"))
        assert _post(client, _payload("email.complained"), headers=headers).status_code == 400
        assert _events(db_conn) == []

    def test_missing_signature_headers_are_400(self, client, db_conn):
        body = _payload("email.delivered")
        assert _post(client, body, headers={"content-type": "application/json"}).status_code == 400
        headers = _headers(body)
        del headers["svix-id"]
        assert _post(client, body, headers=headers).status_code == 400

    def test_a_stale_timestamp_is_400(self, client, db_conn):
        """Svix refuses a delivery more than five minutes old: a replayed capture."""
        body = _payload("email.complained")
        old = datetime.now(timezone.utc) - timedelta(minutes=10)
        assert _post(client, body, sent_at=old).status_code == 400
        assert _suppressions(db_conn) == {}

    def test_a_bad_signature_never_takes_a_db_connection(self, test_app, client):
        from api.dependencies import get_db

        real_get_db = test_app.dependency_overrides[get_db]
        taken: list[bool] = []

        def counting_get_db():
            taken.append(True)
            yield from real_get_db()

        test_app.dependency_overrides[get_db] = counting_get_db
        try:
            body = _payload("email.delivered")
            assert _post(client, body, secret="whsec_" + base64.b64encode(b"x" * 24).decode()).status_code == 400
            assert taken == []
            assert _post(client, body).status_code == 200
            assert taken == [True]
        finally:
            test_app.dependency_overrides[get_db] = real_get_db


class TestEffects:
    def test_a_hard_bounce_suppresses_the_recipient_and_marks_the_send(self, client, db_conn):
        send_id = _seed_send(db_conn)
        body = _payload(
            "email.bounced",
            to=["Reader@Example.com"],
            bounce={"type": "Permanent", "subType": "General", "message": "mailbox does not exist"},
        )

        resp = _post(client, body, svix_id="msg_bounce")

        assert resp.status_code == 200
        assert resp.json() == {"received": True}
        assert _suppressions(db_conn) == {"reader@example.com": ("bounce", "msg_bounce")}
        assert _send_status(db_conn, send_id) == "bounced"
        assert _events(db_conn) == [("msg_bounce", "email.bounced")]

    def test_a_bounce_without_a_type_counts_as_hard(self, client, db_conn):
        send_id = _seed_send(db_conn)
        assert _post(client, _payload("email.bounced")).status_code == 200
        assert _suppressions(db_conn) == {"reader@example.com": ("bounce", "msg_1")}
        assert _send_status(db_conn, send_id) == "bounced"

    @pytest.mark.parametrize("soft", ["Temporary", "Transient", "soft"])
    def test_a_soft_bounce_changes_nothing_but_is_recorded(self, client, db_conn, soft):
        send_id = _seed_send(db_conn)
        body = _payload("email.bounced", bounce={"type": soft, "subType": "MailboxFull", "message": "full"})

        assert _post(client, body).status_code == 200
        assert _suppressions(db_conn) == {}
        assert _send_status(db_conn, send_id) == "sent"
        assert _events(db_conn) == [("msg_1", "email.bounced")]

    def test_a_complaint_suppresses_and_marks_the_send(self, client, db_conn):
        send_id = _seed_send(db_conn)

        assert _post(client, _payload("email.complained"), svix_id="msg_c").status_code == 200

        assert _suppressions(db_conn) == {"reader@example.com": ("complaint", "msg_c")}
        assert _send_status(db_conn, send_id) == "complained"

    def test_a_complaint_outranks_an_earlier_bounce_but_not_the_reverse(self, client, db_conn):
        send_id = _seed_send(db_conn)
        _post(client, _payload("email.bounced"), svix_id="msg_b1")
        _post(client, _payload("email.complained"), svix_id="msg_c")
        assert _suppressions(db_conn) == {"reader@example.com": ("complaint", "msg_c")}
        assert _send_status(db_conn, send_id) == "complained"

        _post(client, _payload("email.bounced"), svix_id="msg_b2")
        assert _suppressions(db_conn) == {"reader@example.com": ("complaint", "msg_c")}
        assert _send_status(db_conn, send_id) == "complained"

    def test_delivered_marks_the_send(self, client, db_conn):
        send_id = _seed_send(db_conn)
        assert _post(client, _payload("email.delivered")).status_code == 200
        assert _send_status(db_conn, send_id) == "delivered"
        assert _suppressions(db_conn) == {}

    @pytest.mark.parametrize("earlier", ["bounced", "complained", "failed"])
    def test_a_late_delivered_never_overwrites_a_worse_status(self, client, db_conn, earlier):
        send_id = _seed_send(db_conn, status=earlier)
        assert _post(client, _payload("email.delivered")).status_code == 200
        assert _send_status(db_conn, send_id) == earlier

    def test_every_recipient_is_suppressed_lower_cased_once(self, client, db_conn):
        body = _payload(
            "email.complained",
            to=["A@Example.com", "Second Reader <b@example.com>", "a@example.com", 7],
        )
        assert _post(client, body, svix_id="msg_many").status_code == 200
        assert _suppressions(db_conn) == {
            "a@example.com": ("complaint", "msg_many"),
            "b@example.com": ("complaint", "msg_many"),
        }

    def test_an_event_for_an_email_we_did_not_send_still_suppresses(self, client, db_conn):
        """Resend reports every email on the account (Auth0's too): the address is bad either way."""
        send_id = _seed_send(db_conn)
        body = _payload("email.bounced", email_id="someone-elses-email")
        assert _post(client, body).status_code == 200
        assert _suppressions(db_conn) == {"reader@example.com": ("bounce", "msg_1")}
        assert _send_status(db_conn, send_id) == "sent"

    def test_a_replayed_delivery_is_a_200_no_op(self, client, db_conn):
        send_id = _seed_send(db_conn)
        body = _payload("email.delivered")
        assert _post(client, body, svix_id="msg_same").status_code == 200
        # Same svix-id again, even carrying a different event: nothing happens.
        replay = _payload("email.complained")
        assert _post(client, replay, svix_id="msg_same").status_code == 200
        assert _send_status(db_conn, send_id) == "delivered"
        assert _suppressions(db_conn) == {}
        assert _events(db_conn) == [("msg_same", "email.delivered")]

    def test_other_event_types_are_acknowledged_and_recorded(self, client, db_conn):
        send_id = _seed_send(db_conn)
        for i, event_type in enumerate(["email.sent", "email.opened", "email.delivery_delayed"]):
            assert _post(client, _payload(event_type), svix_id=f"msg_{i}").status_code == 200
        assert _send_status(db_conn, send_id) == "sent"
        assert _suppressions(db_conn) == {}
        assert sorted(t for _, t in _events(db_conn)) == [
            "email.delivery_delayed", "email.opened", "email.sent",
        ]

    def test_a_signed_body_that_is_not_an_object_is_400(self, client, db_conn):
        assert _post(client, b"[1, 2, 3]").status_code == 400
        assert _events(db_conn) == []
