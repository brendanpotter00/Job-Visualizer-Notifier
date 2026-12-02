"""GET / PUT /api/users/email-preferences: the "Daily job updates" switch (PLAN §8, D8).

Driven through the FastAPI test client against real Postgres (the ``db_conn``
module schema). The test app signs every request in as the conftest's default
claims (``test@example.com``); each test seeds that user's row the way it needs.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.auth.dependencies import get_current_user
from api.services import posthog_client
from api.services.email_digest_selection import ELIGIBILITY_REASONS
from api.services.email_links import unsubscribe_user
from api.services.saved_filters_service import upsert_saved_filters

URL = "/api/users/email-preferences"
CALLER_EMAIL = "test@example.com"  # conftest test_app's default claims
CALLER_SUB = "auth0|test_user_123"  # ...and its subject: the PostHog distinct_id


@pytest.fixture(autouse=True)
def _flag_off_no_test_recipients(monkeypatch):
    """Every test starts with EMAIL_DIGEST_ENABLED off and no test recipients,
    whatever a local .env says, so ``available`` is False unless a test opts in."""
    from api.config import settings

    monkeypatch.setattr(settings, "email_digest_enabled", False)
    monkeypatch.setattr(settings, "email_digest_test_recipients", "")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _seed_caller(
    conn,
    *,
    auth0_id: str = "auth0|test_user_123",
    email_verified: bool | None = True,
    daily_updates_enabled: bool = True,
    last_visit_at: datetime | None | str = "recent",
    saved_filters: bool = True,
    email: str = CALLER_EMAIL,
) -> str:
    """The signed-in caller's row; meets every D1 rule unless told otherwise."""
    visit = _now() - timedelta(days=1) if last_visit_at == "recent" else last_visit_at
    user_id = uuid.uuid4().hex
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (id, auth0_id, email, created_at, updated_at,"
            " email_verified, daily_updates_enabled, last_visit_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                user_id,
                auth0_id,
                email,
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:00Z",
                email_verified,
                daily_updates_enabled,
                visit,
            ),
        )
    conn.commit()
    if saved_filters:
        upsert_saved_filters(
            conn,
            user_id,
            recent_time_window="24h",
            trend_time_window="90d",
            locations=[],
            category=["software_engineering"],
            level=[],
            subcategory=[],
            recent_active_keyword_list_id=None,
            trend_active_keyword_list_id=None,
            company_category=[],
        )
    return user_id


def _suppress(conn, email: str, reason: str = "bounce") -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO email_suppressions (email, reason) VALUES (%s, %s)",
            (email, reason),
        )
    conn.commit()


def _user_row(conn, user_id: str) -> dict[str, Any]:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT daily_updates_enabled, updated_at, daily_updates_changed_at"
            " FROM users WHERE id = %s",
            (user_id,),
        )
        row = cur.fetchone()
    conn.commit()
    assert row is not None
    return dict(row)


class TestGetEmailPreferences:
    def test_contract_shape_for_an_account_that_meets_every_rule(self, client, db_conn):
        _seed_caller(db_conn)

        resp = client.get(URL)

        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "dailyUpdatesEnabled": True,
            "verified": True,
            "eligibleReason": None,
            "available": False,
        }

    def test_a_new_account_starts_with_daily_updates_on(self, test_app, client, db_conn):
        """The row GET /api/users creates is on by default (D5). The token here
        carries email_verified=true, so the first thing missing is a saved search."""
        claims = {"sub": "auth0|new_reader_1", "email": CALLER_EMAIL, "email_verified": True}
        saved = test_app.dependency_overrides[get_current_user]
        test_app.dependency_overrides[get_current_user] = lambda: claims
        try:
            assert client.get("/api/users").status_code == 200
            resp = client.get(URL)
        finally:
            test_app.dependency_overrides[get_current_user] = saved

        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "dailyUpdatesEnabled": True,
            "verified": True,
            "eligibleReason": "no_saved_filters",
            "available": False,
        }

    def test_reads_change_nothing(self, client, db_conn):
        user_id = _seed_caller(db_conn)
        before = _user_row(db_conn, user_id)

        assert client.get(URL).status_code == 200

        assert _user_row(db_conn, user_id) == before

    def test_404_when_the_caller_has_no_row(self, client, db_conn):
        resp = client.get(URL)

        assert resp.status_code == 404

    def test_401_without_an_email_claim(self, test_app, client):
        saved = test_app.dependency_overrides[get_current_user]
        test_app.dependency_overrides[get_current_user] = lambda: {"sub": "auth0|x"}
        try:
            resp = client.get(URL)
        finally:
            test_app.dependency_overrides[get_current_user] = saved

        assert resp.status_code == 401


class TestEligibleReason:
    """Each D1 rule, alone, is the reason; with several failing, the first wins."""

    def test_daily_updates_off(self, client, db_conn):
        _seed_caller(db_conn, daily_updates_enabled=False)

        body = client.get(URL).json()

        assert body["dailyUpdatesEnabled"] is False
        assert body["eligibleReason"] == "daily_updates_off"

    @pytest.mark.parametrize("email_verified", [False, None])
    def test_email_not_verified_for_a_password_account(self, client, db_conn, email_verified):
        _seed_caller(db_conn, auth0_id="auth0|pw_user", email_verified=email_verified)

        body = client.get(URL).json()

        assert body["verified"] is False
        assert body["eligibleReason"] == "email_not_verified"

    @pytest.mark.parametrize("auth0_id", ["google|1234567890", "google-oauth2|1234567890"])
    def test_google_accounts_count_as_verified_without_the_claim(
        self, client, db_conn, auth0_id
    ):
        _seed_caller(db_conn, auth0_id=auth0_id, email_verified=None)

        body = client.get(URL).json()

        assert body["verified"] is True
        assert body["eligibleReason"] is None

    def test_no_saved_filters(self, client, db_conn):
        _seed_caller(db_conn, saved_filters=False)

        assert client.get(URL).json()["eligibleReason"] == "no_saved_filters"

    @pytest.mark.parametrize("last_visit_days_ago", [61, None])
    def test_inactive(self, client, db_conn, last_visit_days_ago):
        visit = (
            None if last_visit_days_ago is None else _now() - timedelta(days=last_visit_days_ago)
        )
        _seed_caller(db_conn, last_visit_at=visit)

        assert client.get(URL).json()["eligibleReason"] == "inactive"

    @pytest.mark.parametrize("reason", ["bounce", "complaint"])
    def test_suppressed(self, client, db_conn, reason):
        _seed_caller(db_conn)
        _suppress(db_conn, CALLER_EMAIL, reason)

        assert client.get(URL).json()["eligibleReason"] == "suppressed"

    def test_the_first_failing_rule_in_contract_order_wins(self, client, db_conn):
        _seed_caller(
            db_conn,
            daily_updates_enabled=False,
            email_verified=False,
            saved_filters=False,
            last_visit_at=None,
        )
        _suppress(db_conn, CALLER_EMAIL)

        assert client.get(URL).json()["eligibleReason"] == "daily_updates_off"

    def test_every_reason_code_is_one_the_contract_names(self):
        assert ELIGIBILITY_REASONS == (
            "daily_updates_off",
            "email_not_verified",
            "no_saved_filters",
            "inactive",
            "suppressed",
        )

    def test_flag_off_does_not_show_as_the_readers_problem(self, client, db_conn, monkeypatch):
        """EMAIL_DIGEST_ENABLED off with an empty test list reaches nobody, but
        that is not a reason the reader can fix, so it is not one."""
        from api.config import settings

        monkeypatch.setattr(settings, "email_digest_enabled", False)
        monkeypatch.setattr(settings, "email_digest_test_recipients", "")
        _seed_caller(db_conn)

        assert client.get(URL).json()["eligibleReason"] is None


class TestAvailable:
    """``available`` is the D7 gate the Recent Jobs button hides behind: the
    flag on, or the caller is a test recipient."""

    def test_flag_off_hides_it_from_a_reader_who_is_not_a_test_recipient(
        self, client, db_conn, monkeypatch
    ):
        from api.config import settings

        monkeypatch.setattr(settings, "email_digest_test_recipients", "owner@example.com")
        _seed_caller(db_conn)

        assert client.get(URL).json()["available"] is False

    def test_flag_off_shows_it_to_a_test_recipient_whatever_the_case(
        self, client, db_conn, monkeypatch
    ):
        from api.config import settings

        monkeypatch.setattr(
            settings, "email_digest_test_recipients", "owner@example.com, TEST@Example.com"
        )
        _seed_caller(db_conn)

        assert client.get(URL).json()["available"] is True

    def test_flag_on_shows_it_to_everyone(self, client, db_conn, monkeypatch):
        from api.config import settings

        monkeypatch.setattr(settings, "email_digest_enabled", True)
        _seed_caller(db_conn)

        assert client.get(URL).json()["available"] is True

    def test_it_does_not_depend_on_the_readers_own_setting(self, client, db_conn, monkeypatch):
        """Off or unsubscribed, a test recipient still sees the button, to turn it back on."""
        from api.config import settings

        monkeypatch.setattr(settings, "email_digest_test_recipients", CALLER_EMAIL)
        _seed_caller(db_conn, daily_updates_enabled=False, saved_filters=False)

        body = client.get(URL).json()
        assert (body["available"], body["eligibleReason"]) == (True, "daily_updates_off")

    def test_the_put_answers_with_it_too(self, client, db_conn, monkeypatch):
        from api.config import settings

        monkeypatch.setattr(settings, "email_digest_test_recipients", CALLER_EMAIL)
        _seed_caller(db_conn)

        resp = client.put(URL, json={"dailyUpdatesEnabled": False})

        assert resp.status_code == 200, resp.text
        assert resp.json()["available"] is True


class TestPutEmailPreferences:
    def test_turn_off_then_back_on(self, client, db_conn):
        user_id = _seed_caller(db_conn)

        off = client.put(URL, json={"dailyUpdatesEnabled": False})

        assert off.status_code == 200, off.text
        assert off.json() == {
            "dailyUpdatesEnabled": False,
            "verified": True,
            "eligibleReason": "daily_updates_off",
            "available": False,
        }
        assert client.get(URL).json() == off.json()
        assert _user_row(db_conn, user_id)["daily_updates_enabled"] is False

        on = client.put(URL, json={"dailyUpdatesEnabled": True})

        assert on.status_code == 200, on.text
        assert on.json() == {
            "dailyUpdatesEnabled": True,
            "verified": True,
            "eligibleReason": None,
            "available": False,
        }
        assert _user_row(db_conn, user_id)["daily_updates_enabled"] is True

    def test_turning_it_on_re_subscribes_after_the_unsubscribe_link(self, client, db_conn):
        """The email's unsubscribe link and the switch write the same setting."""
        user_id = _seed_caller(db_conn)
        assert unsubscribe_user(db_conn, user_id) == CALLER_SUB
        assert client.get(URL).json()["eligibleReason"] == "daily_updates_off"

        resp = client.put(URL, json={"dailyUpdatesEnabled": True})

        assert resp.json()["dailyUpdatesEnabled"] is True
        assert resp.json()["eligibleReason"] is None
        assert _user_row(db_conn, user_id)["daily_updates_enabled"] is True

    def test_the_answer_still_names_the_next_missing_rule(self, client, db_conn):
        _seed_caller(db_conn, daily_updates_enabled=False, saved_filters=False)

        resp = client.put(URL, json={"dailyUpdatesEnabled": True})

        assert resp.json()["eligibleReason"] == "no_saved_filters"

    def test_saving_the_same_value_is_a_no_op(self, client, db_conn):
        user_id = _seed_caller(db_conn)
        before = _user_row(db_conn, user_id)

        resp = client.put(URL, json={"dailyUpdatesEnabled": True})

        assert resp.status_code == 200
        assert _user_row(db_conn, user_id) == before

    def test_a_change_moves_updated_at_in_the_columns_iso_format(self, client, db_conn):
        """users.updated_at is TEXT holding ISO-8601 (what GET /api/users returns)."""
        user_id = _seed_caller(db_conn)
        before = datetime.fromisoformat(_user_row(db_conn, user_id)["updated_at"])

        client.put(URL, json={"dailyUpdatesEnabled": False})

        raw = _user_row(db_conn, user_id)["updated_at"]
        after = datetime.fromisoformat(raw)
        assert "T" in raw and after.tzinfo is not None  # isoformat(), not now()::text
        assert after > before

    def test_the_unsubscribe_link_writes_the_same_iso_format(self, db_conn):
        user_id = _seed_caller(db_conn)

        unsubscribe_user(db_conn, user_id)

        raw = _user_row(db_conn, user_id)["updated_at"]
        stored = datetime.fromisoformat(raw)
        assert "T" in raw and stored.tzinfo is not None
        assert stored > datetime(2026, 1, 1, tzinfo=timezone.utc)

    @pytest.mark.parametrize(
        "body",
        [
            {},
            {"dailyUpdatesEnabled": None},
            {"dailyUpdatesEnabled": "false"},
            {"dailyUpdatesEnabled": 0},
            {"dailyUpdatesEnabled": False, "email": "other@example.com"},
            {"dailyUpdatesEnabled": False, "userId": "someone-else"},
        ],
    )
    def test_bad_bodies_are_422_and_write_nothing(self, client, db_conn, body):
        user_id = _seed_caller(db_conn)

        resp = client.put(URL, json=body)

        assert resp.status_code == 422
        assert _user_row(db_conn, user_id)["daily_updates_enabled"] is True

    def test_only_the_callers_row_changes(self, client, db_conn):
        _seed_caller(db_conn)
        other = _seed_caller(db_conn, auth0_id="auth0|someone_else", email="other@example.com")

        client.put(URL, json={"dailyUpdatesEnabled": False})

        assert _user_row(db_conn, other)["daily_updates_enabled"] is True

    def test_404_when_the_caller_has_no_row(self, client, db_conn):
        resp = client.put(URL, json={"dailyUpdatesEnabled": False})

        assert resp.status_code == 404

    def test_works_through_a_fresh_client(self, test_app, db_conn):
        """No state carried on the module's shared client."""
        _seed_caller(db_conn)

        resp = TestClient(test_app).put(URL, json={"dailyUpdatesEnabled": False})

        assert resp.status_code == 200


# --- daily_updates_changed_at + PostHog (the toggle's half; the link's half is
# in test_email_links.py) ----------------------------------------------------


class FakePostHog:
    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[dict[str, Any]] = []
        self.fail = fail

    def capture(self, event, *, distinct_id, properties):
        if self.fail:
            raise RuntimeError("simulated PostHog outage")
        self.calls.append({"event": event, "distinct_id": distinct_id, "properties": properties})


@pytest.fixture
def posthog(monkeypatch: pytest.MonkeyPatch) -> FakePostHog:
    fake = FakePostHog()
    monkeypatch.setattr(posthog_client, "get_posthog", lambda: fake)
    return fake


class TestToggleChangeTracking:
    def test_turning_it_off_stamps_the_change_and_captures_email_unsubscribed(
        self, client, db_conn, posthog
    ):
        user_id = _seed_caller(db_conn)
        assert _user_row(db_conn, user_id)["daily_updates_changed_at"] is None
        before = _now()

        resp = client.put(URL, json={"dailyUpdatesEnabled": False})

        assert resp.status_code == 200, resp.text
        row = _user_row(db_conn, user_id)
        changed_at = row["daily_updates_changed_at"]
        assert changed_at is not None and before <= changed_at <= _now()
        # The same instant the legacy TEXT updated_at records.
        assert datetime.fromisoformat(row["updated_at"]) == changed_at
        assert posthog.calls == [
            {
                "event": "email_unsubscribed",
                "distinct_id": CALLER_SUB,
                "properties": {"source": "toggle"},
            }
        ]

    def test_turning_it_back_on_captures_email_resubscribed(self, client, db_conn, posthog):
        user_id = _seed_caller(db_conn, daily_updates_enabled=False)

        resp = client.put(URL, json={"dailyUpdatesEnabled": True})

        assert resp.status_code == 200, resp.text
        assert _user_row(db_conn, user_id)["daily_updates_changed_at"] is not None
        assert posthog.calls == [
            {
                "event": "email_resubscribed",
                "distinct_id": CALLER_SUB,
                "properties": {"source": "toggle"},
            }
        ]

    def test_saving_the_same_value_moves_nothing_and_captures_nothing(
        self, client, db_conn, posthog
    ):
        user_id = _seed_caller(db_conn)

        assert client.put(URL, json={"dailyUpdatesEnabled": True}).status_code == 200

        assert _user_row(db_conn, user_id)["daily_updates_changed_at"] is None
        assert posthog.calls == []

    def test_a_repeat_keeps_the_first_changes_stamp(self, client, db_conn, posthog):
        user_id = _seed_caller(db_conn)
        client.put(URL, json={"dailyUpdatesEnabled": False})
        first = _user_row(db_conn, user_id)

        assert client.put(URL, json={"dailyUpdatesEnabled": False}).status_code == 200

        assert _user_row(db_conn, user_id) == first
        assert [c["event"] for c in posthog.calls] == ["email_unsubscribed"]

    def test_each_real_change_moves_the_stamp(self, client, db_conn, posthog):
        user_id = _seed_caller(db_conn)
        client.put(URL, json={"dailyUpdatesEnabled": False})
        off_at = _user_row(db_conn, user_id)["daily_updates_changed_at"]

        client.put(URL, json={"dailyUpdatesEnabled": True})

        assert _user_row(db_conn, user_id)["daily_updates_changed_at"] > off_at
        assert [c["event"] for c in posthog.calls] == [
            "email_unsubscribed",
            "email_resubscribed",
        ]

    def test_reads_capture_nothing(self, client, db_conn, posthog):
        _seed_caller(db_conn)

        assert client.get(URL).status_code == 200

        assert posthog.calls == []

    def test_a_404_or_a_bad_body_captures_nothing(self, client, db_conn, posthog):
        assert client.put(URL, json={"dailyUpdatesEnabled": False}).status_code == 404
        _seed_caller(db_conn)
        assert client.put(URL, json={"dailyUpdatesEnabled": "false"}).status_code == 422

        assert posthog.calls == []

    def test_a_posthog_failure_changes_neither_the_answer_nor_the_write(
        self, client, db_conn, monkeypatch
    ):
        monkeypatch.setattr(posthog_client, "get_posthog", lambda: FakePostHog(fail=True))
        user_id = _seed_caller(db_conn)

        resp = client.put(URL, json={"dailyUpdatesEnabled": False})

        assert resp.status_code == 200, resp.text
        assert resp.json() == {
            "dailyUpdatesEnabled": False,
            "verified": True,
            "eligibleReason": "daily_updates_off",
            "available": False,
        }
        row = _user_row(db_conn, user_id)
        assert row["daily_updates_enabled"] is False
        assert row["daily_updates_changed_at"] is not None

    def test_the_stored_subject_is_the_fallback_without_a_sub_claim(
        self, test_app, client, db_conn, posthog
    ):
        _seed_caller(db_conn, auth0_id="google-oauth2|stored_subject")
        saved = test_app.dependency_overrides[get_current_user]
        test_app.dependency_overrides[get_current_user] = lambda: {"email": CALLER_EMAIL}
        try:
            resp = client.put(URL, json={"dailyUpdatesEnabled": False})
        finally:
            test_app.dependency_overrides[get_current_user] = saved

        assert resp.status_code == 200, resp.text
        assert posthog.calls[0]["distinct_id"] == "google-oauth2|stored_subject"
