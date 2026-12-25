"""Unit tests for user_service.py CRUD operations."""

import psycopg2
import pytest
from psycopg2 import sql

from api.services.user_service import (
    get_or_create_user,
    get_user_visit_count,
    list_user_visits,
    record_visit,
    update_user,
)

from .conftest import _insert_user, _insert_user_visit, _make_user


class TestGetOrCreateUser:
    def test_creates_new_user(self, db_conn):
        """get_or_create_user inserts a new user when neither key matches."""
        result = get_or_create_user(
            db_conn,
            auth0_id="auth0|new_user_001",
            email="new@example.com",
            given_name="New",
            family_name="User",
            picture_url="https://example.com/pic.jpg",
        )
        assert result["auth0_id"] == "auth0|new_user_001"
        assert result["email"] == "new@example.com"
        assert result["given_name"] == "New"
        assert result["family_name"] == "User"
        assert result["picture_url"] == "https://example.com/pic.jpg"
        assert result["display_name"] is None
        assert result["id"] is not None

    def test_upsert_updates_token_fields_on_email_match(self, db_conn):
        """Cross-provider merge: same email, different auth0_id → UPDATE existing row."""
        user = _make_user({
            "auth0_id": "auth0|upsert_test",
            "email": "shared@example.com",
            "display_name": "Custom Name",
            "given_name": "Old",
            "family_name": "Name",
        })
        _insert_user(db_conn, user)

        result = get_or_create_user(
            db_conn,
            auth0_id="google|upsert_test",  # different provider, same human
            email="shared@example.com",
            given_name="New",
            family_name="Person",
            picture_url="https://example.com/new.jpg",
        )
        # auth0_id IS updated — tracks the most recent login provider
        assert result["auth0_id"] == "google|upsert_test"
        assert result["given_name"] == "New"
        assert result["family_name"] == "Person"
        assert result["picture_url"] == "https://example.com/new.jpg"
        # display_name is NOT in the UPDATE SET clause, so it's preserved
        assert result["display_name"] == "Custom Name"

    def test_upsert_preserves_original_id(self, db_conn):
        """Existing row's id is preserved across cross-provider re-login."""
        user = _make_user({"auth0_id": "auth0|id_test", "email": "id_test@example.com"})
        _insert_user(db_conn, user)

        result = get_or_create_user(
            db_conn,
            auth0_id="auth0|id_test",
            email="id_test@example.com",
        )
        assert result["id"] == user["id"]

    def test_cross_provider_login_merges_to_one_row(self, db_conn):
        """Two different auth0_ids sharing an email resolve to ONE row."""
        first = get_or_create_user(
            db_conn,
            auth0_id="auth0|alice",
            email="alice@example.com",
        )
        second = get_or_create_user(
            db_conn,
            auth0_id="google|alice",
            email="alice@example.com",
        )
        assert second["id"] == first["id"]
        assert second["auth0_id"] == "google|alice"

        cursor = db_conn.cursor()
        cursor.execute(
            sql.SQL("SELECT COUNT(*) AS n FROM {} WHERE email = %s").format(
                sql.Identifier("users")
            ),
            ("alice@example.com",),
        )
        assert cursor.fetchone()["n"] == 1

    def test_idp_email_change_updates_existing_row(self, db_conn):
        """Same auth0_id, new email → UPDATE existing row's email. One row, not two.

        This is the IdP email-change case. A prior design dropped
        UNIQUE(auth0_id) to avoid crashing here, but that silently created a
        duplicate row. The two-key lookup matches by auth0_id and UPDATEs the
        email field instead.
        """
        existing = _make_user({
            "auth0_id": "auth0|email_change",
            "email": "old@example.com",
            "display_name": "Custom",
        })
        _insert_user(db_conn, existing)

        result = get_or_create_user(
            db_conn,
            auth0_id="auth0|email_change",
            email="new@example.com",
        )
        assert result["id"] == existing["id"], "should update the existing row"
        assert result["email"] == "new@example.com"
        assert result["auth0_id"] == "auth0|email_change"
        assert result["display_name"] == "Custom"  # preserved

        # Exactly one row for this auth0_id, and zero for the old email
        cursor = db_conn.cursor()
        cursor.execute(
            sql.SQL("SELECT COUNT(*) AS n FROM {} WHERE auth0_id = %s").format(
                sql.Identifier("users")
            ),
            ("auth0|email_change",),
        )
        assert cursor.fetchone()["n"] == 1
        cursor.execute(
            sql.SQL("SELECT COUNT(*) AS n FROM {} WHERE email = %s").format(
                sql.Identifier("users")
            ),
            ("old@example.com",),
        )
        assert cursor.fetchone()["n"] == 0

    def test_ambiguous_identity_raises(self, db_conn):
        """Two pre-existing rows, one matches by auth0_id, the other by email
        → RuntimeError rather than silent merge.

        This should not happen under correct operation (both columns are UNIQUE
        and maintained by this service), but if the identity model is ever
        corrupted by external writes or a bug, surface it loudly.
        """
        row_a = _make_user({
            "auth0_id": "auth0|person_a",
            "email": "a@example.com",
            "id": "row_a_id",
        })
        row_b = _make_user({
            "auth0_id": "auth0|person_b",
            "email": "b@example.com",
            "id": "row_b_id",
        })
        _insert_user(db_conn, row_a)
        _insert_user(db_conn, row_b)

        # Token claims: auth0_id matches row A, email matches row B — ambiguous
        with pytest.raises(RuntimeError, match="Ambiguous identity"):
            get_or_create_user(
                db_conn,
                auth0_id="auth0|person_a",
                email="b@example.com",
            )

    def test_concurrent_first_login_is_idempotent(self, db_conn):
        """Two sequential upserts for the same user produce one row."""
        first = get_or_create_user(
            db_conn,
            auth0_id="auth0|rapid",
            email="rapid@example.com",
        )
        second = get_or_create_user(
            db_conn,
            auth0_id="auth0|rapid",
            email="rapid@example.com",
        )
        assert second["id"] == first["id"]

        cursor = db_conn.cursor()
        cursor.execute(
            sql.SQL("SELECT COUNT(*) AS n FROM {} WHERE email = %s").format(
                sql.Identifier("users")
            ),
            ("rapid@example.com",),
        )
        assert cursor.fetchone()["n"] == 1

    def test_unique_violation_retries_once(self, db_conn):
        """Simulated UniqueViolation on first attempt retries and succeeds.

        Models the concurrent-first-login race: two transactions SELECT empty,
        both INSERT, the second hits UniqueViolation. The retry re-runs SELECT,
        finds the row the other transaction just committed, and UPDATEs it.
        """
        from unittest.mock import patch

        # Pre-insert the row that the "other transaction" would have created.
        user = _make_user({
            "auth0_id": "auth0|race",
            "email": "race@example.com",
        })
        _insert_user(db_conn, user)

        # Patch _lookup_and_upsert to raise UniqueViolation on first call,
        # then delegate to the real implementation on second call.
        from api.services import user_service

        real = user_service._lookup_and_upsert
        calls = {"n": 0}

        def flaky(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                raise psycopg2.errors.UniqueViolation("simulated race")
            return real(*args, **kwargs)

        with patch.object(user_service, "_lookup_and_upsert", side_effect=flaky):
            result = get_or_create_user(
                db_conn,
                auth0_id="auth0|race",
                email="race@example.com",
            )

        assert calls["n"] == 2, "should retry exactly once"
        assert result["id"] == user["id"]

    def test_handles_null_optional_fields(self, db_conn):
        """get_or_create_user works when optional fields are None."""
        result = get_or_create_user(
            db_conn,
            auth0_id="auth0|null_test",
            email="null@example.com",
        )
        assert result["given_name"] is None
        assert result["family_name"] is None
        assert result["picture_url"] is None

    def test_database_error_triggers_rollback(self):
        """Non-unique DB errors are caught, rolled back, and re-raised."""
        from unittest.mock import MagicMock

        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value = mock_cursor
        mock_cursor.execute.side_effect = psycopg2.OperationalError("connection lost")

        with pytest.raises(psycopg2.OperationalError, match="connection lost"):
            get_or_create_user(
                mock_conn, auth0_id="auth0|err", email="err@example.com"
            )
        mock_conn.rollback.assert_called_once()


class TestSignedUpEvent:
    """``user_signed_up`` belongs to the INSERT, so each account sends it once."""

    @pytest.fixture
    def events(self, monkeypatch):
        """Every PostHog event the service sends, as (event, auth0_id, properties)."""
        from api.services import user_service

        sent: list[tuple] = []
        monkeypatch.setattr(
            user_service, "capture_user_event", lambda *args: sent.append(args)
        )
        return sent

    def test_sent_once_when_the_row_is_created(self, db_conn, events):
        for _ in range(2):
            get_or_create_user(db_conn, auth0_id="auth0|new", email="new@example.com")
        assert events == [
            ("user_signed_up", "auth0|new", {"$set": {"email": "new@example.com"}})
        ]

    def test_not_sent_when_a_second_provider_joins_an_account(self, db_conn, events):
        _insert_user(
            db_conn, _make_user({"auth0_id": "auth0|a", "email": "shared@example.com"})
        )
        get_or_create_user(db_conn, auth0_id="google|a", email="shared@example.com")
        assert events == []

    def test_sent_once_when_two_requests_race_to_create_the_row(
        self, db_conn, events, monkeypatch
    ):
        """A real race: the rival request commits between our SELECT and INSERT.

        The new row's id is generated between the two statements, so that is
        where the rival runs. Our INSERT then hits a genuine UniqueViolation and
        the retry finds the rival's row: one account, one event.
        """
        import uuid
        from types import SimpleNamespace

        from psycopg2.extras import RealDictCursor

        from api.services import user_service

        from .conftest import TEST_DB_URL

        with db_conn.cursor() as cur:
            cur.execute("SHOW search_path")
            search_path = cur.fetchone()["search_path"]
        db_conn.commit()
        rival = psycopg2.connect(
            TEST_DB_URL,
            cursor_factory=RealDictCursor,
            options="-c search_path=" + search_path.replace(" ", ""),
        )
        who = {"auth0_id": "auth0|racer", "email": "racer@example.com"}
        rival_rows = []

        def uuid4():
            if not rival_rows:
                rival_rows.append(None)  # the rival's own INSERT needs an id too
                rival_rows[0] = get_or_create_user(rival, **who)
            return uuid.uuid4()

        monkeypatch.setattr(user_service, "uuid", SimpleNamespace(uuid4=uuid4))
        try:
            ours = get_or_create_user(db_conn, **who)
        finally:
            rival.close()

        assert ours["id"] == rival_rows[0]["id"]
        assert [event for event, *_ in events] == ["user_signed_up"]


class TestEmailVerified:
    """get_or_create_user stores the token's ``email_verified`` claim (PLAN §4).

    ``email_verified=None`` is "the token has no claim": an insert stores NULL
    and an update keeps whatever was stored.
    """

    def test_insert_stores_the_claim(self, db_conn):
        row = get_or_create_user(
            db_conn, auth0_id="auth0|ev_ins", email="ev-ins@example.com", email_verified=True
        )
        assert row["email_verified"] is True

    def test_insert_without_the_claim_stores_null(self, db_conn):
        row = get_or_create_user(db_conn, auth0_id="auth0|ev_null", email="ev-null@example.com")
        assert row["email_verified"] is None

    def test_a_new_account_has_daily_updates_on(self, db_conn):
        row = get_or_create_user(db_conn, auth0_id="auth0|ev_du", email="ev-du@example.com")
        assert row["daily_updates_enabled"] is True

    def test_update_stores_the_latest_claim(self, db_conn):
        get_or_create_user(
            db_conn, auth0_id="auth0|ev_upd", email="ev-upd@example.com", email_verified=False
        )
        verified = get_or_create_user(
            db_conn, auth0_id="auth0|ev_upd", email="ev-upd@example.com", email_verified=True
        )
        assert verified["email_verified"] is True
        unverified = get_or_create_user(
            db_conn, auth0_id="auth0|ev_upd", email="ev-upd@example.com", email_verified=False
        )
        assert unverified["email_verified"] is False

    @pytest.mark.parametrize("known", [True, False])
    def test_update_without_the_claim_keeps_the_known_value(self, db_conn, known):
        get_or_create_user(
            db_conn, auth0_id="auth0|ev_keep", email="ev-keep@example.com", email_verified=known
        )
        row = get_or_create_user(db_conn, auth0_id="auth0|ev_keep", email="ev-keep@example.com")
        assert row["email_verified"] is known

    def test_cross_provider_merge_takes_the_new_providers_claim(self, db_conn):
        """An unverified password account later signs in with Google (same email)."""
        first = get_or_create_user(
            db_conn, auth0_id="auth0|ev_merge", email="ev-merge@example.com", email_verified=False
        )
        merged = get_or_create_user(
            db_conn, auth0_id="google|ev_merge", email="ev-merge@example.com", email_verified=True
        )
        assert merged["id"] == first["id"]
        assert merged["email_verified"] is True


class TestUpdateUser:
    def test_updates_display_name(self, db_conn):
        """update_user sets the display_name field, keyed by email."""
        user = _make_user({"email": "update@example.com"})
        _insert_user(db_conn, user)

        result = update_user(
            db_conn, email="update@example.com", display_name="Updated Name"
        )
        assert result is not None
        assert result["display_name"] == "Updated Name"
        assert result["email"] == "update@example.com"

    def test_clears_display_name_with_none(self, db_conn):
        """update_user can clear display_name by passing None."""
        user = _make_user({"email": "clear@example.com", "display_name": "Has Name"})
        _insert_user(db_conn, user)

        result = update_user(
            db_conn, email="clear@example.com", display_name=None
        )
        assert result is not None
        assert result["display_name"] is None

    def test_returns_none_for_nonexistent_user(self, db_conn):
        """update_user returns None when the email doesn't exist."""
        result = update_user(
            db_conn, email="nonexistent@example.com", display_name="Name"
        )
        assert result is None

    def test_updates_updated_at_timestamp(self, db_conn):
        """update_user refreshes the updated_at timestamp."""
        user = _make_user({
            "email": "ts@example.com",
            "updated_at": "2020-01-01T00:00:00Z",
        })
        _insert_user(db_conn, user)

        result = update_user(
            db_conn, email="ts@example.com", display_name="New"
        )
        assert result["updated_at"] != "2020-01-01T00:00:00Z"

    def test_database_error_triggers_rollback(self):
        """Database errors are caught, connection is rolled back, and error is re-raised."""
        from unittest.mock import MagicMock

        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value = mock_cursor
        mock_cursor.execute.side_effect = psycopg2.OperationalError("connection lost")

        with pytest.raises(psycopg2.OperationalError, match="connection lost"):
            update_user(mock_conn, email="err@example.com", display_name="x")
        mock_conn.rollback.assert_called_once()


def _count_visit_rows(db_conn, user_id: str) -> int:
    cursor = db_conn.cursor()
    cursor.execute(
        sql.SQL("SELECT count(*) AS n FROM {} WHERE user_id = %s").format(
            sql.Identifier("user_visits")
        ),
        (user_id,),
    )
    return cursor.fetchone()["n"]


class TestRecordVisitLog:
    """record_visit writes the per-visit log alongside the denormalized counter."""

    def test_inserts_one_log_row_and_increments_count(self, db_conn):
        user = _make_user()
        _insert_user(db_conn, user)
        record_visit(db_conn, user["id"])
        assert _count_visit_rows(db_conn, user["id"]) == 1
        assert get_user_visit_count(db_conn, user["id"]) == 1

    def test_appends_a_row_per_call_in_step_with_count(self, db_conn):
        user = _make_user()
        _insert_user(db_conn, user)
        for _ in range(3):
            record_visit(db_conn, user["id"])
        assert _count_visit_rows(db_conn, user["id"]) == 3
        assert get_user_visit_count(db_conn, user["id"]) == 3

    def test_deleted_user_inserts_no_row_and_does_not_raise(self, db_conn):
        """A 0-row UPDATE match (user deleted mid-request) must skip the INSERT
        (no orphan FK violation) and be a logged no-op — telemetry must never
        fail the request that triggered it."""
        # No user inserted; this id matches no row.
        record_visit(db_conn, "ghost-user-id")
        assert _count_visit_rows(db_conn, "ghost-user-id") == 0

    def test_database_error_triggers_rollback(self):
        """A driver error on the UPDATE is rolled back and re-raised."""
        from unittest.mock import MagicMock

        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value = mock_cursor
        mock_cursor.execute.side_effect = psycopg2.OperationalError("connection lost")

        with pytest.raises(psycopg2.OperationalError, match="connection lost"):
            record_visit(mock_conn, "any-id")
        mock_conn.rollback.assert_called_once()


class TestListUserVisits:
    def test_returns_timestamps_most_recent_first(self, db_conn):
        user = _make_user()
        _insert_user(db_conn, user)
        _insert_user_visit(db_conn, user["id"], "2026-06-01T10:00:00Z")
        _insert_user_visit(db_conn, user["id"], "2026-06-03T10:00:00Z")
        _insert_user_visit(db_conn, user["id"], "2026-06-02T10:00:00Z")
        visits, truncated = list_user_visits(db_conn, user["id"])
        assert len(visits) == 3
        assert truncated is False
        assert visits == sorted(visits, reverse=True)
        # Newest first.
        assert visits[0].day == 3 and visits[-1].day == 1

    def test_respects_limit_returning_newest_and_flags_truncation(self, db_conn):
        user = _make_user()
        _insert_user(db_conn, user)
        for day in range(1, 6):  # 5 visits, days 1..5
            _insert_user_visit(db_conn, user["id"], f"2026-06-0{day}T10:00:00Z")
        visits, truncated = list_user_visits(db_conn, user["id"], limit=3)
        assert len(visits) == 3
        assert [v.day for v in visits] == [5, 4, 3]
        # 5 rows logged but only 3 requested → the cap actually dropped rows.
        assert truncated is True

    def test_truncated_false_when_exactly_at_limit(self, db_conn):
        """Boundary: EXACTLY ``limit`` logged visits is NOT truncated — nothing
        was dropped. This is the off-by-one a caller-side ``len(visits) >=
        limit`` check gets wrong (it would report truncated=True here)."""
        user = _make_user()
        _insert_user(db_conn, user)
        for day in range(1, 4):  # exactly 3 visits, days 1..3
            _insert_user_visit(db_conn, user["id"], f"2026-06-0{day}T10:00:00Z")
        visits, truncated = list_user_visits(db_conn, user["id"], limit=3)
        assert len(visits) == 3
        assert truncated is False

    def test_empty_for_user_with_no_visits(self, db_conn):
        user = _make_user()
        _insert_user(db_conn, user)
        visits, truncated = list_user_visits(db_conn, user["id"])
        assert visits == []
        assert truncated is False


class TestGetUserVisitCount:
    def test_returns_count_for_existing_user(self, db_conn):
        user = _make_user({"visit_count": 7})
        _insert_user(db_conn, user)
        assert get_user_visit_count(db_conn, user["id"]) == 7

    def test_returns_zero_for_existing_user_with_no_visits(self, db_conn):
        user = _make_user()  # visit_count defaults to 0 via the column default
        _insert_user(db_conn, user)
        assert get_user_visit_count(db_conn, user["id"]) == 0

    def test_returns_none_for_missing_user(self, db_conn):
        assert get_user_visit_count(db_conn, "no-such-id") is None


class TestRecordApplyClick:
    def test_missing_user_row_is_a_noop(self, db_conn):
        """A user deleted mid-request writes nothing and does not raise."""
        from api.services.user_service import record_apply_click

        age = record_apply_click(
            db_conn, "no-such-user", source_id="s", job_id="j", surface="recent"
        )
        assert age is None
        cursor = db_conn.cursor()
        cursor.execute("SELECT count(*) AS n FROM job_apply_clicks")
        assert cursor.fetchone()["n"] == 0

    def test_email_surface_is_stored_and_new_columns_default(self, db_conn):
        """The server's email click redirect logs ``surface='email'``. A click
        written without the email columns is a human, on-site-shaped row."""
        from api.services.user_service import record_apply_click

        user = _make_user({"auth0_id": "auth0|clicker", "email": "clicker@example.com"})
        _insert_user(db_conn, user)
        record_apply_click(db_conn, user["id"], source_id="s", job_id="j", surface="email")
        cursor = db_conn.cursor()
        cursor.execute("SELECT surface, email_send_id, suspected_bot FROM job_apply_clicks")
        assert cursor.fetchall() == [
            {"surface": "email", "email_send_id": None, "suspected_bot": False}
        ]
