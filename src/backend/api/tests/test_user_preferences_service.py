"""Unit tests for user_preferences_service.py CRUD operations."""

import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import psycopg2
import pytest
from psycopg2 import sql
from psycopg2.extras import RealDictCursor

from api.services.user_preferences_service import (
    list_enabled_companies,
    set_enabled_companies,
)

from .conftest import TEST_DB_URL, _insert_user, _make_user


def _seed_user(db_conn, overrides=None) -> str:
    user = _make_user(overrides)
    _insert_user(db_conn, user)
    return user["id"]


def _insert_company(db_conn, cid, *, enabled=True, created_at="2021-01-01T00:00:00Z"):
    cur = db_conn.cursor()
    cur.execute(
        "INSERT INTO companies (id, display_name, ats, board_token, enabled, created_at) "
        "VALUES (%s, %s, 'greenhouse', %s, %s, %s)",
        (cid, cid.title(), cid, enabled, created_at),
    )
    db_conn.commit()


def _set_watermark(db_conn, user_id, ts):
    cur = db_conn.cursor()
    cur.execute(
        "UPDATE users SET company_enroll_watermark = %s WHERE id = %s", (ts, user_id)
    )
    db_conn.commit()


def _add_enabled_row(db_conn, user_id, cid):
    """Insert a stored row directly, WITHOUT bumping the watermark (unlike
    set_enabled_companies), so tests control the watermark independently."""
    cur = db_conn.cursor()
    cur.execute(
        "INSERT INTO user_enabled_companies (user_id, company_id) VALUES (%s, %s)",
        (user_id, cid),
    )
    db_conn.commit()


def _stored_state(db_conn, user_id) -> tuple[list[str], dict]:
    """What a save writes: the stored rows, and the watermark and toggle."""
    cur = db_conn.cursor()
    cur.execute(
        "SELECT company_id FROM user_enabled_companies WHERE user_id = %s "
        "ORDER BY company_id",
        (user_id,),
    )
    rows = [row["company_id"] for row in cur.fetchall()]
    cur.execute(
        "SELECT company_enroll_watermark, auto_enroll_new_companies "
        "FROM users WHERE id = %s",
        (user_id,),
    )
    return rows, dict(cur.fetchone())


class _HeldCommit(psycopg2.extensions.connection):
    """A real connection whose ``commit()`` waits for ``release``, so a test can
    act while a save has run all its statements but not committed."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.reached_commit = threading.Event()
        self.release = threading.Event()

    def commit(self):
        self.reached_commit.set()
        assert self.release.wait(10), "the test never released the commit"
        super().commit()


@pytest.fixture
def open_conn(db_conn):
    """Open extra connections on this module's schema, for tests that need a
    second session. Closed after the test, so no lock outlives it."""
    opened = []

    def _open(connection_factory=None):
        conn = psycopg2.connect(
            TEST_DB_URL,
            cursor_factory=RealDictCursor,
            connection_factory=connection_factory,
            options=f"-c search_path={os.environ['PYTEST_SCHEMA']},public",
        )
        opened.append(conn)
        return conn

    yield _open
    for conn in opened:
        conn.close()


def _wait_until_blocked(db_conn, pid):
    cur = db_conn.cursor()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        cur.execute("SELECT cardinality(pg_blocking_pids(%s)) AS blockers", (pid,))
        if cur.fetchone()["blockers"]:
            return
        time.sleep(0.01)
    raise AssertionError(f"session {pid} never waited for a lock")


class TestListEnabledCompanies:
    def test_isolates_users(self, db_conn):
        user_a = _seed_user(db_conn, {"email": "a@example.com", "auth0_id": "auth0|a"})
        user_b = _seed_user(db_conn, {"email": "b@example.com", "auth0_id": "auth0|b"})
        set_enabled_companies(db_conn, user_a, ["airbnb"])
        set_enabled_companies(db_conn, user_b, ["stripe"])
        assert list_enabled_companies(db_conn, user_a) == ["airbnb"]
        assert list_enabled_companies(db_conn, user_b) == ["stripe"]


class TestSetEnabledCompanies:
    def test_stores_sorted_dedup(self, db_conn):
        user_id = _seed_user(db_conn)
        result = set_enabled_companies(db_conn, user_id, ["c", "a", "b"])
        assert result == ["a", "b", "c"]
        assert list_enabled_companies(db_conn, user_id) == ["a", "b", "c"]

    def test_empty_list_clears_existing(self, db_conn):
        user_id = _seed_user(db_conn)
        set_enabled_companies(db_conn, user_id, ["a", "b"])
        result = set_enabled_companies(db_conn, user_id, [])
        assert result == []
        assert list_enabled_companies(db_conn, user_id) == []

    def test_replaces_previous_set(self, db_conn):
        user_id = _seed_user(db_conn)
        set_enabled_companies(db_conn, user_id, ["a", "b", "c"])
        set_enabled_companies(db_conn, user_id, ["x", "y"])
        assert list_enabled_companies(db_conn, user_id) == ["x", "y"]

    @pytest.mark.parametrize("count", [0, 1, 116, 244])
    def test_replaces_list_of_any_size(self, db_conn, count):
        """116 is a typical saved list in production, 244 the longest."""
        user_id = _seed_user(db_conn)
        set_enabled_companies(db_conn, user_id, ["company-000", "old"])
        ids = [f"company-{i:03d}" for i in range(count)]
        payload = ids[::-1] + ids[:3]
        assert set_enabled_companies(db_conn, user_id, payload) == ids
        assert _stored_state(db_conn, user_id)[0] == ids

    def test_writes_the_list_in_one_statement(self, db_conn):
        """One INSERT per company costs one round trip per company, which took
        seconds in production. Rows written by one statement share its command id
        (``cmin``), so Postgres itself says how many statements wrote the list."""
        user_id = _seed_user(db_conn)
        set_enabled_companies(db_conn, user_id, [f"company-{i:03d}" for i in range(244)])
        cur = db_conn.cursor()
        cur.execute(
            "SELECT count(*) AS stored, count(DISTINCT cmin::text) AS statements "
            "FROM user_enabled_companies WHERE user_id = %s",
            (user_id,),
        )
        assert dict(cur.fetchone()) == {"stored": 244, "statements": 1}

    def test_stores_id_that_is_not_a_company(self, db_conn):
        """``company_id`` has no foreign key: an id with no ``companies`` row is
        stored and returned like any other."""
        user_id = _seed_user(db_conn)
        _insert_company(db_conn, "known")
        assert set_enabled_companies(db_conn, user_id, ["unknown", "known"]) == [
            "known",
            "unknown",
        ]
        assert _stored_state(db_conn, user_id)[0] == ["known", "unknown"]

    def test_unknown_user_stores_nothing(self, db_conn):
        """No row to update or lock: the foreign key rejects a list, and an empty
        one has nothing to write."""
        with pytest.raises(psycopg2.errors.ForeignKeyViolation):
            set_enabled_companies(db_conn, "no-such-user", ["alpha", "beta"])
        assert set_enabled_companies(db_conn, "no-such-user", []) == []
        cur = db_conn.cursor()
        cur.execute("SELECT count(*) AS n FROM user_enabled_companies")
        assert cur.fetchone()["n"] == 0

    @pytest.mark.parametrize(
        ("company_ids", "auto_enroll"),
        [([None], True), (["x", "y"], None)],
        ids=["insert_fails", "users_update_fails"],
    )
    def test_failed_save_keeps_everything(self, db_conn, company_ids, auto_enroll):
        """Postgres rejects a NULL in the last write or in the first one: the old
        list, watermark and toggle stay."""
        user_id = _seed_user(db_conn)
        set_enabled_companies(db_conn, user_id, ["alpha", "beta"], False)
        before = _stored_state(db_conn, user_id)
        with pytest.raises(psycopg2.errors.NotNullViolation):
            set_enabled_companies(db_conn, user_id, company_ids, auto_enroll)
        assert _stored_state(db_conn, user_id) == before
        assert before[0] == ["alpha", "beta"]

    def test_connection_dropped_before_commit_keeps_everything(self, db_conn, open_conn):
        user_id = _seed_user(db_conn)
        set_enabled_companies(db_conn, user_id, ["alpha", "beta"], False)
        before = _stored_state(db_conn, user_id)
        saver = open_conn(_HeldCommit)
        with ThreadPoolExecutor(max_workers=1) as pool:
            save = pool.submit(set_enabled_companies, saver, user_id, ["x", "y"], True)
            try:
                assert saver.reached_commit.wait(10)
                db_conn.cursor().execute(
                    "SELECT pg_terminate_backend(%s)", (saver.info.backend_pid,)
                )
            finally:
                saver.release.set()
            assert isinstance(save.exception(timeout=10), psycopg2.Error)
        assert _stored_state(db_conn, user_id) == before
        assert before[0] == ["alpha", "beta"]

    @pytest.mark.parametrize(
        "second_list",
        [["a", "b"], ["x", "y"], ["b", "x"]],
        ids=["same_list", "no_company_in_common", "one_company_in_common"],
    )
    def test_overlapping_saves_both_succeed_and_the_last_wins(
        self, db_conn, open_conn, second_list
    ):
        """The second save starts while the first is about to commit. It must wait
        and then replace the first list: not fail on a duplicate key, and not
        leave a mix of both."""
        user_id = _seed_user(db_conn)
        set_enabled_companies(db_conn, user_id, ["old"])
        first_conn, second_conn = open_conn(_HeldCommit), open_conn()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(
                set_enabled_companies, first_conn, user_id, ["a", "b"], True
            )
            try:
                assert first_conn.reached_commit.wait(10)
                second = pool.submit(
                    set_enabled_companies, second_conn, user_id, second_list, False
                )
                _wait_until_blocked(db_conn, second_conn.info.backend_pid)
            finally:
                first_conn.release.set()
            assert first.result(timeout=10) == ["a", "b"]
            assert second.result(timeout=10) == second_list
        rows, user = _stored_state(db_conn, user_id)
        assert rows == second_list
        assert user["auto_enroll_new_companies"] is False

    def test_cascade_delete_when_user_removed(self, db_conn):
        user_id = _seed_user(db_conn)
        set_enabled_companies(db_conn, user_id, ["a", "b"])

        cursor = db_conn.cursor()
        cursor.execute(
            sql.SQL("DELETE FROM {} WHERE id = %s").format(sql.Identifier("users")),
            (user_id,),
        )
        db_conn.commit()

        assert list_enabled_companies(db_conn, user_id) == []

    def test_database_error_triggers_rollback(self):
        from unittest.mock import MagicMock

        mock_conn = MagicMock()
        mock_cursor = MagicMock()
        mock_conn.cursor.return_value = mock_cursor
        mock_cursor.execute.side_effect = psycopg2.OperationalError("connection lost")

        with pytest.raises(psycopg2.OperationalError, match="connection lost"):
            set_enabled_companies(mock_conn, "user-id", ["a"])
        mock_conn.rollback.assert_called_once()

    def test_persists_auto_enroll_toggle(self, db_conn):
        user_id = _seed_user(db_conn)
        set_enabled_companies(db_conn, user_id, ["alpha"], auto_enroll_new_companies=False)
        cursor = db_conn.cursor()
        cursor.execute(
            "SELECT auto_enroll_new_companies FROM users WHERE id = %s", (user_id,)
        )
        assert cursor.fetchone()["auto_enroll_new_companies"] is False


class TestAutoEnrollMerge:
    """list_enabled_companies merges companies added after the watermark."""

    def test_merges_company_added_after_watermark(self, db_conn):
        user_id = _seed_user(db_conn)
        _add_enabled_row(db_conn, user_id, "alpha")
        _set_watermark(db_conn, user_id, "2020-01-01T00:00:00Z")
        _insert_company(db_conn, "beta", created_at="2021-01-01T00:00:00Z")
        assert list_enabled_companies(db_conn, user_id) == ["alpha", "beta"]

    def test_zero_row_user_stays_see_all(self, db_conn):
        """A user with no stored rows must resolve to [] (see-all), never get
        the merge — otherwise a brand-new signup is silently converted to an
        explicit list."""
        user_id = _seed_user(db_conn)
        _set_watermark(db_conn, user_id, "2020-01-01T00:00:00Z")
        _insert_company(db_conn, "beta", created_at="2021-01-01T00:00:00Z")
        assert list_enabled_companies(db_conn, user_id) == []

    def test_forward_only_ignores_company_before_watermark(self, db_conn):
        user_id = _seed_user(db_conn)
        _add_enabled_row(db_conn, user_id, "alpha")
        _set_watermark(db_conn, user_id, "2021-06-01T00:00:00Z")
        _insert_company(db_conn, "old", created_at="2021-01-01T00:00:00Z")
        assert list_enabled_companies(db_conn, user_id) == ["alpha"]

    def test_disabled_company_not_merged(self, db_conn):
        user_id = _seed_user(db_conn)
        _add_enabled_row(db_conn, user_id, "alpha")
        _set_watermark(db_conn, user_id, "2020-01-01T00:00:00Z")
        _insert_company(db_conn, "beta", enabled=False, created_at="2021-01-01T00:00:00Z")
        assert list_enabled_companies(db_conn, user_id) == ["alpha"]

    def test_toggle_off_suppresses_merge(self, db_conn):
        user_id = _seed_user(db_conn)
        _add_enabled_row(db_conn, user_id, "alpha")
        _set_watermark(db_conn, user_id, "2020-01-01T00:00:00Z")
        cursor = db_conn.cursor()
        cursor.execute(
            "UPDATE users SET auto_enroll_new_companies = false WHERE id = %s", (user_id,)
        )
        db_conn.commit()
        _insert_company(db_conn, "beta", created_at="2021-01-01T00:00:00Z")
        assert list_enabled_companies(db_conn, user_id) == ["alpha"]

    def test_opt_out_sticks_after_save(self, db_conn):
        """A merged company that the user removes and saves must not re-merge:
        the save bumps the watermark past the company's created_at."""
        user_id = _seed_user(db_conn)
        _add_enabled_row(db_conn, user_id, "alpha")
        _set_watermark(db_conn, user_id, "2020-01-01T00:00:00Z")
        _insert_company(db_conn, "beta", created_at="2021-01-01T00:00:00Z")
        assert list_enabled_companies(db_conn, user_id) == ["alpha", "beta"]

        # User opts out of beta -> saves the set without it; watermark -> now().
        set_enabled_companies(db_conn, user_id, ["alpha"])
        assert list_enabled_companies(db_conn, user_id) == ["alpha"]
