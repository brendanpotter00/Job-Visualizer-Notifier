"""Unit tests for the DB watchdog and the boot-time migration retry.

The watchdog's probe and fatal hooks are injectable, and the migration retry's
loop is tested against a monkeypatched apply function. What the retry RECOGNISES
is tested on errors the drivers really raise, against closed ports and a small
scripted TCP server, because hand-made errors kept passing after SQLAlchemy 2.1
switched to a driver the retry did not know. Only the unknown-revision test uses
the test database. Timing uses tiny intervals plus generous wait ceilings so the
tests are fast without being flaky under load.
"""

import contextlib
import socket
import struct
import threading
import time
from collections.abc import Callable, Iterator

import psycopg
import psycopg2
import pytest
from alembic.util import CommandError
from sqlalchemy import create_engine, exc as sqlalchemy_exc, pool

from api import migrations
from api.services.db_watchdog import DbWatchdog

from .conftest import TEST_DB_URL


_WAIT_CEILING_S = 10.0


def _wait_for(event: threading.Event, timeout: float = _WAIT_CEILING_S) -> bool:
    return event.wait(timeout)


class TestDbWatchdog:
    def _make(
        self,
        probe_fn,
        on_fatal,
        *,
        interval: float = 0.01,
        deadline: float = 0.25,
        window: float = 0.05,
    ) -> DbWatchdog:
        return DbWatchdog(
            "postgresql://unused:unused@localhost:5/unused",
            probe_interval_s=interval,
            probe_deadline_s=deadline,
            failure_window_s=window,
            probe_fn=probe_fn,
            on_fatal=on_fatal,
        )

    def test_sustained_probe_failure_triggers_fatal(self) -> None:
        fatal = threading.Event()

        def probe() -> None:
            raise ConnectionError("db down")

        wd = self._make(probe, fatal.set)
        wd.start()
        try:
            assert _wait_for(fatal), "on_fatal not called despite sustained failures"
        finally:
            wd.stop()

    def test_hung_probe_counts_as_failure(self) -> None:
        # The 2026-08-10 signature: the probe neither succeeds nor raises —
        # it just never returns. Must still trip the failure window.
        fatal = threading.Event()

        def probe() -> None:
            time.sleep(30)

        wd = self._make(probe, fatal.set, deadline=0.02)
        wd.start()
        try:
            assert _wait_for(fatal), "hung probe did not count as failure"
        finally:
            wd.stop()

    def test_probe_success_resets_failure_window(self) -> None:
        # Alternate failure/success with a window several intervals wide. A
        # working reset means no failure STREAK ever spans the window, so
        # on_fatal never fires; a broken reset would measure every failure
        # against the very first one and trip within ~window seconds.
        fatal = threading.Event()
        calls = {"n": 0}

        def probe() -> None:
            calls["n"] += 1
            if calls["n"] % 2 == 1:
                raise ConnectionError("transient blip")

        wd = self._make(probe, fatal.set, window=0.2)
        wd.start()
        try:
            deadline = time.monotonic() + 8.0
            while calls["n"] < 10 and time.monotonic() < deadline:
                time.sleep(0.01)
            assert calls["n"] >= 10, "watchdog stopped probing"
            assert not fatal.is_set(), "on_fatal fired despite intervening successes"
        finally:
            wd.stop()

    def test_stop_halts_probing(self) -> None:
        fatal = threading.Event()
        probed = threading.Event()

        wd = self._make(probed.set, fatal.set, window=10.0)
        wd.start()
        assert _wait_for(probed), "watchdog never probed"
        wd.stop()
        assert not fatal.is_set()

    def test_start_twice_raises(self) -> None:
        wd = self._make(lambda: None, lambda: None, window=10.0)
        wd.start()
        try:
            with pytest.raises(RuntimeError):
                wd.start()
        finally:
            wd.stop()


class TestDefaultProbe:
    def test_opens_a_fresh_augmented_connection(self, monkeypatch) -> None:
        # Pins the load-bearing behavior: a NEW connection per probe (never
        # the pool), on a DSN carrying keepalives + a watchdog identity.
        from unittest.mock import MagicMock

        conn = MagicMock()
        connect = MagicMock(return_value=conn)
        monkeypatch.setattr("psycopg2.connect", connect)

        wd = DbWatchdog(
            "postgresql://u:p@dbhost:5432/db",
            probe_interval_s=1.0,
            probe_deadline_s=1.0,
            failure_window_s=1.0,
        )
        wd._default_probe()

        connect.assert_called_once()
        dsn = connect.call_args.args[0]
        assert "application_name=db_watchdog" in dsn
        assert "connect_timeout=10" in dsn
        conn.close.assert_called_once()


class TestApplyMigrationsWithRetry:
    def test_connectivity_error_retries_then_succeeds(self, monkeypatch) -> None:
        calls: list[str] = []

        def fake_apply(database_url: str) -> None:
            calls.append(database_url)
            if len(calls) < 3:
                raise psycopg2.OperationalError(
                    'connection to server at "dbhost" failed: Connection refused'
                )

        monkeypatch.setattr(migrations, "apply_alembic_migrations", fake_apply)
        monkeypatch.setattr(migrations.time, "sleep", lambda s: None)

        migrations.apply_alembic_migrations_with_retry("postgresql://x", 60.0)
        assert len(calls) == 3
        # Boot path must carry the augmented DSN (keepalives + identity).
        assert "application_name=alembic_startup" in calls[0]

    def test_auth_failure_raises_immediately(self, monkeypatch) -> None:
        # OperationalError but NOT connectivity: retrying a bad password for
        # the whole boot budget would hide a broken deploy.
        calls = {"n": 0}

        def fake_apply(database_url: str) -> None:
            calls["n"] += 1
            raise psycopg2.OperationalError(
                'connection to server at "dbhost" failed: FATAL:  '
                'password authentication failed for user "postgres"'
            )

        monkeypatch.setattr(migrations, "apply_alembic_migrations", fake_apply)
        monkeypatch.setattr(migrations.time, "sleep", lambda s: None)

        with pytest.raises(psycopg2.OperationalError):
            migrations.apply_alembic_migrations_with_retry("postgresql://x", 60.0)
        assert calls["n"] == 1

    @pytest.mark.parametrize("driver", [psycopg2, psycopg], ids=lambda d: d.__name__)
    def test_disk_full_raises_immediately(self, monkeypatch, driver) -> None:
        # DiskFull subclasses OperationalError (the 2026-04-18 incident
        # class) — must fail the deploy, not retry.
        calls = {"n": 0}

        def fake_apply(database_url: str) -> None:
            calls["n"] += 1
            raise driver.errors.DiskFull(
                "could not extend file: No space left on device"
            )

        monkeypatch.setattr(migrations, "apply_alembic_migrations", fake_apply)
        monkeypatch.setattr(migrations.time, "sleep", lambda s: None)

        with pytest.raises(driver.OperationalError):
            migrations.apply_alembic_migrations_with_retry("postgresql://x", 60.0)
        assert calls["n"] == 1

    def test_non_operational_error_raises_immediately(self, monkeypatch) -> None:
        def fake_apply(database_url: str) -> None:
            raise ValueError("broken revision")

        monkeypatch.setattr(migrations, "apply_alembic_migrations", fake_apply)

        with pytest.raises(ValueError):
            migrations.apply_alembic_migrations_with_retry("postgresql://x", 60.0)

    def test_budget_exhaustion_reraises_connectivity_error(self, monkeypatch) -> None:
        def fake_apply(database_url: str) -> None:
            raise psycopg2.OperationalError(
                'connection to server at "dbhost" failed: timeout expired'
            )

        monkeypatch.setattr(migrations, "apply_alembic_migrations", fake_apply)
        monkeypatch.setattr(migrations.time, "sleep", lambda s: None)

        with pytest.raises(psycopg2.OperationalError):
            migrations.apply_alembic_migrations_with_retry("postgresql://x", 0.0)


def _closed_port() -> int:
    """A local port nobody listens on."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextlib.contextmanager
def _scripted_server(answer: Callable[[socket.socket], None]) -> Iterator[int]:
    """Listen on a local port and run `answer` on each connection's first bytes."""
    server = socket.create_server(("127.0.0.1", 0))
    clients: list[socket.socket] = []

    def _serve() -> None:
        while True:
            try:
                client, _ = server.accept()
            except OSError:  # closed below
                return
            clients.append(client)
            with contextlib.suppress(OSError):
                client.recv(4096)
                answer(client)

    threading.Thread(target=_serve, daemon=True).start()
    try:
        yield server.getsockname()[1]
    finally:
        with contextlib.suppress(OSError):
            server.shutdown(socket.SHUT_RDWR)  # wakes accept() on Linux
        server.close()
        for client in clients:
            client.close()


def _never_answer(client: socket.socket) -> None:
    """A frozen Postgres on a live kernel: the 2026-08-10 outage."""


def _hang_up(client: socket.socket) -> None:
    client.close()


def _hang_up_during_tls(client: socket.socket) -> None:
    client.sendall(b"S")  # "yes, let's speak TLS"
    client.recv(4096)
    client.close()


def _fatal(sqlstate: str, message: str) -> Callable[[socket.socket], None]:
    """Refuse the way Postgres does, with a FATAL ErrorResponse."""

    def answer(client: socket.socket) -> None:
        fields = f"SFATAL\0VFATAL\0C{sqlstate}\0M{message}\0\0".encode()
        client.sendall(b"E" + struct.pack("!I", len(fields) + 4) + fields)
        client.close()

    return answer


_WRONG_PASSWORD = _fatal("28P01", 'password authentication failed for user "u"')


def _connect_error(driver: str, address: str, options: str = "") -> Exception:
    """The error Alembic's env.py would get from this driver, not a copy of it."""
    engine = create_engine(
        f"postgresql+{driver}://u:p@{address}/d?gssencmode=disable&{options}",
        poolclass=pool.NullPool,
    )
    with pytest.raises(sqlalchemy_exc.OperationalError) as caught:
        engine.connect()
    return caught.value


class TestRetryRecognisesRealErrors:
    def test_refused_connection_is_waited_out_whatever_the_driver(
        self, monkeypatch
    ) -> None:
        # Real Alembic, real refusal; only the sleep and the database's return are
        # faked. No driver is named, so this fails the day SQLAlchemy picks one the
        # retry doesn't know, as it did with psycopg 3 in 2.1.
        real_apply = migrations.apply_alembic_migrations
        attempts: list[str] = []

        def database_is_back_on_third_try(database_url: str) -> None:
            attempts.append(database_url)
            if len(attempts) < 3:
                real_apply(database_url)

        monkeypatch.setattr(
            migrations, "apply_alembic_migrations", database_is_back_on_third_try
        )
        monkeypatch.setattr(migrations.time, "sleep", lambda s: None)

        migrations.apply_alembic_migrations_with_retry(
            f"postgresql://u:p@127.0.0.1:{_closed_port()}/d", 60.0
        )
        assert len(attempts) == 3

    @pytest.mark.parametrize("driver", ["psycopg2", "psycopg"])
    def test_refused_connection(self, driver: str) -> None:
        error = _connect_error(driver, f"127.0.0.1:{_closed_port()}")
        assert migrations._is_connectivity_error(error), error

    @pytest.mark.parametrize("driver", ["psycopg2", "psycopg"])
    def test_host_name_that_does_not_resolve(self, driver: str) -> None:
        error = _connect_error(driver, "no-such-host.invalid:5432")
        assert migrations._is_connectivity_error(error), error

    @pytest.mark.parametrize("driver", ["psycopg2", "psycopg"])
    @pytest.mark.parametrize(
        ("answer", "options"),
        [
            # 2 s is the shortest connect_timeout either driver accepts.
            pytest.param(
                _never_answer, "sslmode=disable&connect_timeout=2", id="never-answers"
            ),
            pytest.param(_hang_up, "sslmode=disable", id="hangs-up"),
            pytest.param(_hang_up_during_tls, "sslmode=require", id="hangs-up-in-tls"),
            pytest.param(
                _fatal("57P03", "the database system is starting up"),
                "sslmode=disable",
                id="starting-up",
            ),
        ],
    )
    def test_server_that_cannot_serve_yet(self, driver: str, answer, options) -> None:
        with _scripted_server(answer) as port:
            error = _connect_error(driver, f"127.0.0.1:{port}", options)
        assert migrations._is_connectivity_error(error), error

    @pytest.mark.parametrize("driver", ["psycopg2", "psycopg"])
    @pytest.mark.parametrize("host", ["127.0.0.1", "localhost"])
    def test_wrong_password_is_not_waited_out(self, driver: str, host: str) -> None:
        # localhost is ::1 as well, where this server refuses, so the message
        # says both "Connection refused" and "password authentication failed".
        with _scripted_server(_WRONG_PASSWORD) as port:
            error = _connect_error(driver, f"{host}:{port}", "sslmode=disable")
        assert "password authentication failed" in str(error)
        assert not migrations._is_connectivity_error(error), error

    def test_unknown_revision_raises_immediately(self, monkeypatch, db_conn) -> None:
        # A real migration error through the real Alembic call: this database was
        # migrated by a newer build. db_conn's schema is at head until we say not.
        sleeps: list[float] = []
        monkeypatch.setattr(migrations.time, "sleep", sleeps.append)
        with db_conn.cursor() as cur:
            cur.execute("UPDATE alembic_version SET version_num = 'ffffffffffff'")
        db_conn.commit()

        with pytest.raises(CommandError, match="Can't locate revision"):
            migrations.apply_alembic_migrations_with_retry(TEST_DB_URL, 60.0)
        assert sleeps == []
