"""GET /api/admin/email-digest/stats: email clicks for the admin Users page (PLAN §9, D9).

Real Postgres (the ``db_conn`` module schema, which has ``metrics.email_clicks_daily``
through db_models' DDL hook). Sends and clicks are seeded as rows; the endpoint
is driven through the FastAPI test client, and the Chicago-day boundaries through
the service with an injected clock.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from api.auth.dependencies import require_admin
from api.services.email_digest_stats import get_email_digest_stats, stats_window

from .conftest import _insert_user, _make_user

URL = "/api/admin/email-digest/stats"
CHICAGO = ZoneInfo("America/Chicago")


def _today() -> date:
    return datetime.now(timezone.utc).astimezone(CHICAGO).date()


def _chicago(day: date, hour: int = 12, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), tzinfo=CHICAGO)


def _days_ago(n: int, hour: int = 12) -> datetime:
    """Noon in Chicago ``n`` days ago: inside the window even across a midnight."""
    return _chicago(_today() - timedelta(days=n), hour)


def _user(
    conn,
    *,
    display_name: str | None = None,
    is_internal: bool = False,
) -> str:
    user_id = uuid.uuid4().hex
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (id, auth0_id, email, display_name, created_at,"
            " updated_at, is_internal) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                user_id,
                f"auth0|{user_id[:12]}",
                f"{user_id}@example.com",
                display_name,
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:00Z",
                is_internal,
            ),
        )
    conn.commit()
    return user_id


def _send(
    conn,
    user_id: str,
    sent_at: datetime,
    *,
    status: str = "sent",
    test_mode: bool = False,
) -> int:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO email_digest_sends (user_id, run_date, sent_at, to_email,"
            " job_count, status, test_mode)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                user_id,
                sent_at.astimezone(CHICAGO).date(),
                sent_at,
                f"{user_id}@example.com",
                3,
                status,
                test_mode,
            ),
        )
        row = cur.fetchone()
    conn.commit()
    return int(row["id"])


def _click(
    conn,
    user_id: str,
    clicked_at: datetime,
    *,
    send_id: int | None = None,
    bot: bool = False,
    surface: str = "email",
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO job_apply_clicks (user_id, source_id, job_id, surface,"
            " email_send_id, suspected_bot, clicked_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                user_id,
                "greenhouse_api",
                uuid.uuid4().hex[:8],
                surface,
                send_id,
                bot,
                clicked_at,
            ),
        )
    conn.commit()


def _day(body: dict, day: date) -> dict:
    rows = [row for row in body["daily"] if row["date"] == day.isoformat()]
    assert len(rows) == 1, f"{day} missing from {[r['date'] for r in body['daily']]}"
    return rows[0]


class TestShape:
    def test_empty_window_is_zero_filled_oldest_first(self, client):
        resp = client.get(URL)

        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert set(body) == {"days", "daily", "topUsers", "totals"}
        assert body["days"] == 30
        assert len(body["daily"]) == 30
        dates = [date.fromisoformat(row["date"]) for row in body["daily"]]
        assert dates == [dates[0] + timedelta(days=i) for i in range(30)]
        assert dates[-1] in (_today(), _today() + timedelta(days=1))
        assert all(
            row == {"date": row["date"], "sends": 0, "clicks": 0, "uniqueClickers": 0}
            for row in body["daily"]
        )
        assert body["topUsers"] == []
        assert body["totals"] == {"sends": 0, "clicks": 0, "uniqueClickers": 0, "clicksAll": 0}

    @pytest.mark.parametrize("days", [1, 7, 365])
    def test_days_sets_the_number_of_rows(self, client, days):
        body = client.get(URL, params={"days": days}).json()

        assert body["days"] == days
        assert len(body["daily"]) == days

    @pytest.mark.parametrize("days", [0, -1, 366, "abc"])
    def test_days_outside_1_to_365_is_422(self, client, days):
        assert client.get(URL, params={"days": days}).status_code == 422

    def test_a_day_with_sends_and_clicks(self, client, db_conn):
        reader = _user(db_conn, display_name="Reader")
        when = _days_ago(2)
        send_id = _send(db_conn, reader, when)
        _click(db_conn, reader, when + timedelta(minutes=30), send_id=send_id)

        body = client.get(URL).json()

        assert _day(body, when.date()) == {
            "date": when.date().isoformat(),
            "sends": 1,
            "clicks": 1,
            "uniqueClickers": 1,
        }
        assert body["topUsers"] == [
            {
                "userId": reader,
                "email": f"{reader}@example.com",
                "displayName": "Reader",
                "clicks": 1,
                "sends": 1,
                "lastClickAt": body["topUsers"][0]["lastClickAt"],
            }
        ]
        assert datetime.fromisoformat(body["topUsers"][0]["lastClickAt"]) == when + timedelta(
            minutes=30
        )


class TestCounting:
    def test_bots_are_out_of_every_click_count_but_clicks_all(self, client, db_conn):
        reader = _user(db_conn)
        scanner_only = _user(db_conn)
        when = _days_ago(3)
        send_id = _send(db_conn, reader, when)
        _click(db_conn, reader, when + timedelta(hours=1), send_id=send_id)
        # A scanner opening the link seconds after the send, and later too.
        _click(db_conn, reader, when + timedelta(seconds=2), send_id=send_id, bot=True)
        _click(db_conn, reader, when + timedelta(hours=5), send_id=send_id, bot=True)
        _click(db_conn, scanner_only, when + timedelta(hours=2), bot=True)

        body = client.get(URL).json()

        day = _day(body, when.date())
        assert (day["clicks"], day["uniqueClickers"]) == (1, 1)
        assert body["totals"]["clicks"] == 1
        assert body["totals"]["clicksAll"] == 4
        assert body["totals"]["uniqueClickers"] == 1
        assert [u["userId"] for u in body["topUsers"]] == [reader]
        # The bot click at +5h is later than the human one, and does not count.
        assert datetime.fromisoformat(body["topUsers"][0]["lastClickAt"]) == when + timedelta(
            hours=1
        )

    def test_internal_accounts_are_left_out_everywhere(self, client, db_conn):
        staff = _user(db_conn, is_internal=True)
        when = _days_ago(1)
        send_id = _send(db_conn, staff, when)
        _click(db_conn, staff, when + timedelta(minutes=5), send_id=send_id)
        _click(db_conn, staff, when + timedelta(minutes=6), send_id=send_id, bot=True)

        body = client.get(URL).json()

        assert _day(body, when.date())["sends"] == 0
        assert body["totals"] == {"sends": 0, "clicks": 0, "uniqueClickers": 0, "clicksAll": 0}
        assert body["topUsers"] == []

    def test_admin_test_sends_and_their_clicks_are_left_out(self, client, db_conn):
        admin = _user(db_conn)
        when = _days_ago(1)
        test_send = _send(db_conn, admin, when, test_mode=True)
        _click(db_conn, admin, when + timedelta(minutes=5), send_id=test_send)

        body = client.get(URL).json()

        assert body["totals"] == {"sends": 0, "clicks": 0, "uniqueClickers": 0, "clicksAll": 0}
        assert body["topUsers"] == []

    def test_failed_sends_are_not_sends_and_bounces_still_are(self, client, db_conn):
        reader = _user(db_conn)
        when = _days_ago(4)
        _send(db_conn, reader, when, status="failed")
        _send(db_conn, reader, when - timedelta(days=1), status="bounced")
        _send(db_conn, reader, when - timedelta(days=2), status="delivered")

        body = client.get(URL).json()

        assert _day(body, when.date())["sends"] == 0
        assert body["totals"]["sends"] == 2

    def test_on_site_apply_clicks_are_not_email_clicks(self, client, db_conn):
        reader = _user(db_conn)
        _click(db_conn, reader, _days_ago(1), surface="recent")

        body = client.get(URL).json()

        assert body["totals"]["clicksAll"] == 0
        assert body["topUsers"] == []

    def test_a_click_whose_send_was_deleted_still_counts(self, client, db_conn):
        """email_send_id is SET NULL when a send goes; the click is still a click."""
        reader = _user(db_conn)
        _click(db_conn, reader, _days_ago(1), send_id=None)

        assert client.get(URL).json()["totals"]["clicks"] == 1

    def test_unique_clickers_is_people_over_the_window_not_a_sum_of_days(
        self, client, db_conn
    ):
        reader = _user(db_conn)
        other = _user(db_conn)
        for n in (1, 2, 3):
            _click(db_conn, reader, _days_ago(n))
        _click(db_conn, other, _days_ago(2))

        body = client.get(URL).json()

        assert sum(row["uniqueClickers"] for row in body["daily"]) == 4
        assert body["totals"]["uniqueClickers"] == 2
        assert body["totals"]["clicks"] == 4

    def test_totals_match_the_daily_rows(self, client, db_conn):
        a, b = _user(db_conn), _user(db_conn)
        for n, user in ((1, a), (2, b), (2, a), (5, b)):
            send_id = _send(db_conn, user, _days_ago(n, hour=9))
            _click(db_conn, user, _days_ago(n), send_id=send_id)
            _click(db_conn, user, _days_ago(n, hour=10), send_id=send_id, bot=True)

        body = client.get(URL).json()

        for key, total in (("sends", "sends"), ("clicks", "clicks")):
            assert sum(row[key] for row in body["daily"]) == body["totals"][total]
        assert body["totals"]["clicksAll"] == 8

    def test_rows_outside_the_window_are_left_out(self, client, db_conn):
        reader = _user(db_conn)
        old = _days_ago(40)
        send_id = _send(db_conn, reader, old)
        _click(db_conn, reader, old, send_id=send_id)

        thirty = client.get(URL).json()
        sixty = client.get(URL, params={"days": 60}).json()

        assert thirty["totals"] == {"sends": 0, "clicks": 0, "uniqueClickers": 0, "clicksAll": 0}
        assert thirty["topUsers"] == []
        assert sixty["totals"]["sends"] == 1
        assert sixty["totals"]["clicks"] == 1
        assert [u["userId"] for u in sixty["topUsers"]] == [reader]


class TestTopUsers:
    def test_top_ten_by_clicks_most_first(self, client, db_conn):
        users = [_user(db_conn, display_name=f"Reader {n}") for n in range(12)]
        for n, user in enumerate(users):
            for i in range(n + 1):  # Reader n clicks n+1 times
                _click(db_conn, user, _days_ago(1) + timedelta(minutes=i))

        top = client.get(URL).json()["topUsers"]

        assert [u["displayName"] for u in top] == [f"Reader {n}" for n in range(11, 1, -1)]
        assert [u["clicks"] for u in top] == list(range(12, 2, -1))

    def test_a_tie_goes_to_the_more_recent_clicker(self, client, db_conn):
        earlier, later = _user(db_conn), _user(db_conn)
        _click(db_conn, earlier, _days_ago(3))
        _click(db_conn, later, _days_ago(1))

        top = client.get(URL).json()["topUsers"]

        assert [u["userId"] for u in top] == [later, earlier]

    def test_sends_counts_the_users_real_sends_in_the_window(self, client, db_conn):
        reader = _user(db_conn)
        for n in (1, 2, 3):
            _send(db_conn, reader, _days_ago(n, hour=9))
        _send(db_conn, reader, _days_ago(4, hour=9), status="failed")
        _send(db_conn, reader, _days_ago(5, hour=9), test_mode=True)
        _send(db_conn, reader, _days_ago(45, hour=9))
        _click(db_conn, reader, _days_ago(1))

        top = client.get(URL).json()["topUsers"]

        assert top[0]["sends"] == 3

    def test_display_name_may_be_null(self, client, db_conn):
        reader = _user(db_conn, display_name=None)
        _click(db_conn, reader, _days_ago(1))

        top = client.get(URL).json()["topUsers"]

        assert top[0]["displayName"] is None
        assert top[0]["email"] == f"{reader}@example.com"


class TestAdminOnly:
    def test_a_non_admin_gets_403(self, test_app, db_conn):
        # The signed-in test user exists but has no admin grant.
        _insert_user(
            db_conn,
            _make_user({"auth0_id": "auth0|test_user_123", "email": "test@example.com"}),
        )
        saved = test_app.dependency_overrides.pop(require_admin, None)
        try:
            resp = TestClient(test_app).get(URL)
        finally:
            if saved is not None:
                test_app.dependency_overrides[require_admin] = saved

        assert resp.status_code == 403


class TestChicagoDays:
    """The service with an injected clock: days are America/Chicago dates."""

    def test_the_window_ends_on_todays_chicago_date(self):
        # 03:00 UTC on Dec 2 is still Dec 1 in Chicago (CST, UTC-6).
        now = datetime(2026, 12, 2, 3, 0, tzinfo=timezone.utc)

        start, end, start_at, end_at = stats_window(7, now)

        assert (start, end) == (date(2026, 11, 25), date(2026, 12, 1))
        assert start_at == datetime(2026, 11, 25, 6, 0, tzinfo=timezone.utc)
        assert end_at == datetime(2026, 12, 2, 6, 0, tzinfo=timezone.utc)

    @pytest.mark.parametrize("days", [0, 366])
    def test_days_outside_the_range_is_an_error(self, days):
        with pytest.raises(ValueError):
            stats_window(days, datetime(2026, 12, 1, tzinfo=timezone.utc))

    def test_a_late_evening_click_counts_on_its_chicago_day(self, db_conn):
        reader = _user(db_conn)
        # 23:30 CST on Nov 30 is 05:30 UTC on Dec 1.
        _click(db_conn, reader, datetime(2026, 12, 1, 5, 30, tzinfo=timezone.utc))
        now = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)

        stats = get_email_digest_stats(db_conn, days=2, now=now)
        db_conn.rollback()

        assert [(d.day, d.clicks) for d in stats.daily] == [
            (date(2026, 11, 30), 1),
            (date(2026, 12, 1), 0),
        ]
        assert [u.user_id for u in stats.top_users] == [reader]

    def test_a_click_just_before_the_windows_first_midnight_is_out(self, db_conn):
        reader = _user(db_conn)
        _click(db_conn, reader, _chicago(date(2026, 11, 29), 23, 59))  # day before start
        _click(db_conn, reader, _chicago(date(2026, 11, 30), 0, 1))  # start day
        now = datetime(2026, 12, 1, 18, 0, tzinfo=timezone.utc)

        stats = get_email_digest_stats(db_conn, days=2, now=now)
        db_conn.rollback()

        assert stats.clicks == 1
        assert stats.top_users[0].clicks == 1
        assert stats.unique_clickers == 1

    def test_a_window_across_the_end_of_daylight_saving(self, db_conn):
        """Nov 1 2026 is 25 hours long in Chicago; each date is still one row."""
        reader = _user(db_conn)
        _click(db_conn, reader, _chicago(date(2026, 11, 1), 23, 30))
        _click(db_conn, reader, _chicago(date(2026, 10, 31), 0, 30))
        now = _chicago(date(2026, 11, 2), 12)

        stats = get_email_digest_stats(db_conn, days=3, now=now)
        db_conn.rollback()

        assert [(d.day, d.clicks) for d in stats.daily] == [
            (date(2026, 10, 31), 1),
            (date(2026, 11, 1), 1),
            (date(2026, 11, 2), 0),
        ]
        assert stats.top_users[0].clicks == 2
