"""Tests for database connection pool management (dependencies.py)."""

import select
import socket
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import ANY, MagicMock, patch
from urllib.parse import urlsplit, urlunsplit

import psycopg2
import psycopg2.extensions
import pytest

from api import dependencies
from api.config import Settings
from api.dependencies import close_pool, get_db, init_pool, pool_is_healthy, pooled_connection

from .conftest import TEST_DB_URL


def _exhaust(gen):
    """Advance a generator to completion."""
    try:
        next(gen)
    except StopIteration:
        pass


def _mock_pool(*conns, minconn=1):
    """A pool that hands out ``conns`` in order."""
    pool = MagicMock()
    pool.closed = False
    pool.minconn = minconn
    pool.getconn = MagicMock(side_effect=list(conns))
    return pool


def _mock_conn(
    closed=False, status=psycopg2.extensions.TRANSACTION_STATUS_IDLE, hung_up=False
):
    """A connection with a real socket. ``hung_up``: Postgres is gone, but ``closed`` misses it."""
    ours, postgres = socket.socketpair()
    conn = MagicMock()
    conn.closed = closed
    conn.info.transaction_status = status
    conn.fileno = ours.fileno
    conn.postgres = postgres  # an unreferenced socket closes, which would be a hang-up
    if hung_up:
        postgres.close()
        conn.cursor.side_effect = psycopg2.OperationalError("server closed the connection")
    return conn


class TestPoolIsHealthy:
    def test_returns_false_when_pool_is_none(self):
        with patch("api.dependencies._pool", None):
            assert pool_is_healthy() is False

    def test_returns_false_when_pool_is_closed(self):
        mock_pool = MagicMock()
        mock_pool.closed = True
        with patch("api.dependencies._pool", mock_pool):
            assert pool_is_healthy() is False

    def test_returns_true_when_pool_is_open(self):
        mock_pool = MagicMock()
        mock_pool.closed = False
        with patch("api.dependencies._pool", mock_pool):
            assert pool_is_healthy() is True


class TestGetDb:
    @pytest.fixture(autouse=True)
    def _patch_semaphore(self, monkeypatch):
        monkeypatch.delenv("PYTEST_SCHEMA", raising=False)
        with patch("api.dependencies._pool_semaphore", threading.Semaphore(100)):
            yield

    def test_raises_when_pool_not_initialized(self):
        with patch("api.dependencies._pool", None):
            gen = get_db()
            with pytest.raises(RuntimeError, match="Connection pool not initialized"):
                next(gen)

    def test_replaces_closed_connection(self):
        closed_conn = _mock_conn(closed=True)
        good_conn = _mock_conn()
        mock_pool = _mock_pool(closed_conn, good_conn)

        with patch("api.dependencies._pool", mock_pool):
            gen = get_db()
            conn = next(gen)
            assert conn is good_conn
            mock_pool.putconn.assert_any_call(closed_conn, key=ANY, close=True)
            _exhaust(gen)

    def test_checks_the_replacement_too(self):
        """First and second dead, third alive: the caller gets the third."""
        reads_open_but_dead = _mock_conn(hung_up=True)
        good_conn = _mock_conn()
        mock_pool = _mock_pool(reads_open_but_dead, _mock_conn(closed=True), good_conn, minconn=2)

        with patch("api.dependencies._pool", mock_pool):
            gen = get_db()
            assert next(gen) is good_conn
            _exhaust(gen)

    def test_a_quiet_connection_is_handed_out_without_a_query(self):
        dead, good_conn = _mock_conn(hung_up=True), _mock_conn()

        with patch("api.dependencies._pool", _mock_pool(dead, good_conn)):
            gen = get_db()
            assert next(gen) is good_conn
            dead.cursor.assert_called_once()
            good_conn.cursor.assert_not_called()
            _exhaust(gen)

    def test_raises_when_every_replacement_is_closed(self):
        dead = [_mock_conn(closed=True), _mock_conn(closed=True)]
        mock_pool = _mock_pool(*dead)

        with patch("api.dependencies._pool", mock_pool):
            gen = get_db()
            with pytest.raises(RuntimeError, match="Pool unable to provide a healthy connection"):
                next(gen)
            for conn in dead:
                mock_pool.putconn.assert_any_call(conn, key=ANY, close=True)

    def test_resets_bad_transaction_state(self):
        conn = _mock_conn(status=psycopg2.extensions.TRANSACTION_STATUS_INERROR)

        with patch("api.dependencies._pool", _mock_pool(conn)):
            gen = get_db()
            yielded = next(gen)
            assert yielded is conn
            assert conn.rollback.called
            _exhaust(gen)

    def test_rollbacks_on_exception(self):
        conn = _mock_conn()

        with patch("api.dependencies._pool", _mock_pool(conn)):
            gen = get_db()
            next(gen)
            conn.rollback.reset_mock()
            with pytest.raises(ValueError):
                gen.throw(ValueError("test error"))
            assert conn.rollback.called

    def test_returns_connection_to_pool(self):
        conn = _mock_conn()
        mock_pool = _mock_pool(conn)

        with patch("api.dependencies._pool", mock_pool):
            gen = get_db()
            next(gen)
            _exhaust(gen)
            mock_pool.putconn.assert_called_with(conn, key=ANY)

    def test_returns_a_closed_connection_so_the_pool_frees_its_slot(self):
        """The pool counts a connection as in use until it comes back, dead or not."""
        conn = _mock_conn()
        mock_pool = _mock_pool(conn)

        with patch("api.dependencies._pool", mock_pool):
            gen = get_db()
            next(gen)
            conn.rollback.reset_mock()
            conn.closed = True
            with pytest.raises(ValueError):
                gen.throw(ValueError("test error"))
            mock_pool.putconn.assert_called_once_with(conn, key=ANY)
            conn.rollback.assert_not_called()


_POOL_MIN = 4
_POOL_MAX = 6


def _on_database(name: str) -> str:
    """TEST_DB_URL, pointed at another database on the same server."""
    return urlunsplit(urlsplit(TEST_DB_URL)._replace(path=f"/{name}"))


class TestRealPool:
    """The pool against a real Postgres that restarts or refuses under it.

    It gets a database of its own, so refusing connections to that database, or
    killing its sessions, cannot touch another test.
    """

    @pytest.fixture(scope="class")
    def admin(self) -> Iterator[psycopg2.extensions.cursor]:
        conn = psycopg2.connect(TEST_DB_URL)
        conn.autocommit = True
        with conn.cursor() as cur:
            yield cur
        conn.close()

    @pytest.fixture(scope="class")
    def database(self, admin) -> Iterator[str]:
        name = f"test_pool_{uuid.uuid4().hex[:8]}"
        admin.execute(f'CREATE DATABASE "{name}"')
        yield name
        admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')

    @pytest.fixture(autouse=True)
    def pool(self, database, monkeypatch) -> Iterator[None]:
        monkeypatch.delenv("PYTEST_SCHEMA", raising=False)
        dsn = _on_database(database)
        init_pool(dsn, minconn=_POOL_MIN, maxconn=_POOL_MAX, timeout=1)
        yield
        close_pool()

    @pytest.fixture
    def kill_sessions(self, admin, database):
        """End every session the pool has open, as a Postgres restart does."""

        def _kill() -> None:
            admin.execute(
                # The timeout makes it wait until each session is really gone.
                "SELECT pg_terminate_backend(pid, 5000) FROM pg_stat_activity WHERE datname = %s",
                (database,),
            )

        return _kill

    @pytest.fixture
    def last_heard(self, admin, database):
        """When Postgres last heard anything on any of the pool's connections."""

        def _last_heard():
            admin.execute(
                "SELECT max(state_change) FROM pg_stat_activity WHERE datname = %s", (database,)
            )
            return admin.fetchone()[0]

        return _last_heard

    def _request(self) -> None:
        with pooled_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")

    def _sessions_used_by_burst(self, n: int) -> set[int]:
        """The Postgres sessions that serve ``n`` requests holding a connection at once."""
        together = threading.Barrier(n, timeout=10)

        def one() -> int:
            with pooled_connection() as conn, conn.cursor() as cur:
                together.wait()
                cur.execute("SELECT pg_backend_pid() AS pid")
                return cur.fetchone()["pid"]

        with ThreadPoolExecutor(n) as threads:
            return {f.result() for f in [threads.submit(one) for _ in range(n)]}

    def _assert_every_slot_is_free(self) -> None:
        assert len(self._sessions_used_by_burst(_POOL_MAX)) == _POOL_MAX

    def test_an_idle_connection_is_handed_out_without_asking_postgres(self, last_heard):
        self._request()
        before = last_heard()
        with pooled_connection():
            assert last_heard() == before

    def test_a_live_connection_with_a_message_waiting_is_kept(self, database, last_heard):
        with pooled_connection() as conn, conn.cursor() as cur:
            cur.execute("LISTEN news")
            conn.commit()
        with psycopg2.connect(_on_database(database)) as other, other.cursor() as cur:
            cur.execute("NOTIFY news")
        other.close()
        assert select.select([conn], [], [], 10)[0], "the message never arrived"

        before = last_heard()
        with pooled_connection() as again:
            assert again is conn  # the pool hands out the last one returned
            assert last_heard() > before
        read = last_heard()
        with pooled_connection() as again:
            assert again is conn
            assert last_heard() == read  # the message is read, so nobody asks again

    def test_parallel_checkouts_survive_a_postgres_restart(self, kill_sessions):
        kill_sessions()  # every idle connection is now dead, and none knows it
        self._assert_every_slot_is_free()

    def test_recovers_when_the_database_accepts_connections_again(
        self, admin, database, kill_sessions
    ):
        """More failed connects than there are permits must not use the permits up."""
        admin.execute(f'ALTER DATABASE "{database}" ALLOW_CONNECTIONS false')
        try:
            kill_sessions()
            for _ in range(_POOL_MAX + 2):
                with pytest.raises(psycopg2.OperationalError):
                    self._request()
        finally:
            admin.execute(f'ALTER DATABASE "{database}" ALLOW_CONNECTIONS true')
        self._assert_every_slot_is_free()

    def test_connection_that_dies_during_a_request_frees_its_slot(self, kill_sessions):
        for _ in range(_POOL_MAX):
            with pytest.raises(psycopg2.OperationalError):
                with pooled_connection() as conn, conn.cursor() as cur:
                    kill_sessions()
                    cur.execute("SELECT 1")
        self._assert_every_slot_is_free()

    def test_connection_that_dies_after_the_last_query_frees_its_slot(self, kill_sessions):
        """The answer is already complete, so the caller must not see an error either."""
        for _ in range(_POOL_MAX):
            with pooled_connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT 1")  # leaves a transaction open
                kill_sessions()
        self._assert_every_slot_is_free()

    def test_pool_closed_under_a_running_request(self):
        """Shutdown closes the pool while a request still holds a connection."""
        with pooled_connection() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
            close_pool()
        assert conn.closed

    def test_uncommitted_work_is_rolled_back_for_the_next_request(self):
        with pooled_connection() as conn, conn.cursor() as cur:
            cur.execute("CREATE TABLE left_open (id int)")
        with pytest.raises(psycopg2.ProgrammingError):
            with pooled_connection() as conn, conn.cursor() as cur:
                cur.execute("SELECT broken")
        for _ in range(_POOL_MIN + 1):
            with pooled_connection() as conn, conn.cursor() as cur:
                assert (
                    conn.info.transaction_status
                    == psycopg2.extensions.TRANSACTION_STATUS_IDLE
                )
                cur.execute("SELECT to_regclass('left_open') AS t")
                assert cur.fetchone()["t"] is None

    def test_bad_pytest_schema_gives_the_connection_back(self, monkeypatch):
        monkeypatch.setenv("PYTEST_SCHEMA", "public; DROP SCHEMA public")
        for _ in range(_POOL_MAX + 1):
            with pytest.raises(ValueError, match="does not match expected"):
                self._request()
        monkeypatch.delenv("PYTEST_SCHEMA")
        self._assert_every_slot_is_free()

    def test_default_settings_keep_a_page_load_worth_of_connections_open(self, database):
        """A signed-in page sends 8 requests at once; the next page must not reconnect."""
        close_pool()
        defaults = Settings(_env_file=None)
        init_pool(
            _on_database(database), minconn=defaults.db_pool_min, maxconn=defaults.db_pool_max
        )
        first, second = self._sessions_used_by_burst(8), self._sessions_used_by_burst(8)
        assert len(first) == 8
        assert second == first

    def test_used_up_pool_still_times_out_with_the_same_error(self, monkeypatch):
        monkeypatch.setattr(dependencies, "_pool_timeout", 0.05)
        held = [pooled_connection() for _ in range(_POOL_MAX)]
        for cm in held:
            cm.__enter__()
        try:
            with pytest.raises(RuntimeError, match="Timed out waiting for a database connection"):
                self._request()
        finally:
            for cm in held:
                cm.__exit__(None, None, None)
        self._assert_every_slot_is_free()
