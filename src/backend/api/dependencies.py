"""FastAPI dependencies for database connection management."""

import logging
import os
import re
import select
import threading
import uuid
from contextlib import contextmanager
from typing import Generator, Iterator

import psycopg2
import psycopg2.extensions
from fastapi import Depends
from psycopg2.pool import PoolError, ThreadedConnectionPool
from psycopg2.extras import RealDictCursor

from scripts.shared.database import augment_db_url

logger = logging.getLogger(__name__)

_pool: ThreadedConnectionPool | None = None
_pool_semaphore: threading.Semaphore | None = None
_pool_timeout: float = 5.0

# Identifier safety: interpolated into SET search_path below.
_PYTEST_SCHEMA_RE = re.compile(r"^(?:public|test_[a-f0-9]{8,})$")

# 30s statement timeout for FastAPI HTTP handlers. List-jobs queries can be
# heavy for large companies but should still complete inside the request
# budget; a query past 30s is misbehaving and we'd rather fail loud.
_HTTP_STATEMENT_TIMEOUT_MS = 30_000


def init_pool(dsn: str, minconn: int = 1, maxconn: int = 15, timeout: float = 5.0) -> None:
    """Create the connection pool. Called once during app lifespan startup."""
    global _pool, _pool_semaphore, _pool_timeout
    augmented_dsn = augment_db_url(
        dsn,
        application_name="fastapi_pool",
        statement_timeout_ms=_HTTP_STATEMENT_TIMEOUT_MS,
    )
    _pool = ThreadedConnectionPool(
        minconn=minconn,
        maxconn=maxconn,
        dsn=augmented_dsn,
        cursor_factory=RealDictCursor,
    )
    _pool_semaphore = threading.Semaphore(maxconn)
    _pool_timeout = timeout
    logger.info("Database connection pool created (min=%d, max=%d, timeout=%.1fs)", minconn, maxconn, timeout)


def close_pool() -> None:
    """Close all connections in the pool. Called during app lifespan shutdown."""
    global _pool, _pool_semaphore
    if _pool is not None:
        _pool.closeall()
        _pool = None
        _pool_semaphore = None
        logger.info("Database connection pool closed")


def pool_is_healthy() -> bool:
    """Check whether the connection pool is available and not closed."""
    return _pool is not None and not _pool.closed


def _is_alive(conn: psycopg2.extensions.connection) -> bool:
    """Whether a pooled connection is still alive. Leaves no transaction open.

    A quiet socket means yes, and looking costs no round trip. When Postgres drops
    a connection (a restart), an error or a hang-up waits on the socket, while
    ``conn.closed`` still reads 0. A live connection can have something waiting too
    (a notification, a TLS message), so then a query decides, and reads it.

    A frozen database looks quiet: the caller's first query hangs, not this check.
    Where that would stop the event loop, use :func:`get_db_awake`.
    """
    if conn.closed:
        return False
    try:
        conn.rollback()  # sends nothing unless a transaction is open
        poller = select.poll()
        poller.register(conn.fileno(), select.POLLIN)  # hang-ups and errors always report
        if not poller.poll(0):
            return True
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
        conn.rollback()
    except psycopg2.Error:
        return False
    return True


def _checkout(pool: ThreadedConnectionPool, key: str) -> psycopg2.extensions.connection:
    """Take a live connection, dropping dead ones until one answers.

    A database restart kills every idle connection at once, so the replacement
    for a dead one can be dead too. The pool keeps at most ``minconn`` idle, so
    the try after that many opens a new connection.
    """
    for _ in range(pool.minconn + 1):
        conn = pool.getconn(key=key)
        if _is_alive(conn):
            return conn
        logger.warning("Stale connection detected, replacing")
        pool.putconn(conn, key=key, close=True)
    raise RuntimeError("Pool unable to provide a healthy connection")


def _give_back(
    pool: ThreadedConnectionPool, conn: psycopg2.extensions.connection, key: str
) -> None:
    """Roll back and return a connection, dead or alive.

    A dead one goes back too: the pool counts it as in use until then, and drops
    it on return. The rollback runs here because ``putconn`` would run it while
    holding the pool's lock, making every other checkout wait for the round trip.
    """
    try:
        if not conn.closed:
            conn.rollback()
    except psycopg2.Error:
        logger.warning("Connection died before it was returned", exc_info=True)
        conn.close()
    try:
        pool.putconn(conn, key=key)
    except PoolError:
        if not pool.closed:  # shutdown closes the pool, and this connection with it
            raise


def get_db() -> Generator[psycopg2.extensions.connection, None, None]:
    """FastAPI dependency that yields a connection from the pool.

    Uses a semaphore so requests wait for a free connection instead of
    getting an immediate PoolError when the pool is exhausted.

    Checks for stale connections before yielding. Always rolls back, returns
    the connection to the pool and releases the semaphore, whatever failed.

    When PYTEST_SCHEMA is set, pins the connection's search_path to the
    test schema before yielding. `SET search_path` persists on the psycopg2
    connection across putconn/getconn cycles within the same process, so
    reapplying on each checkout is defensive but cheap (one round-trip).

    Note: connections are NOT auto-committed. Callers performing writes
    must call conn.commit() explicitly.
    """
    if _pool is None or _pool_semaphore is None:
        raise RuntimeError("Connection pool not initialized")
    pool = _pool  # Capture reference before yield to avoid shutdown race
    semaphore = _pool_semaphore

    if not semaphore.acquire(timeout=_pool_timeout):
        raise RuntimeError("Timed out waiting for a database connection")

    try:
        # Use an explicit key instead of the default thread-id key.
        # FastAPI runs __enter__ and __exit__ of sync generators in different
        # threads via run_in_threadpool, so thread-based keying leaks connections.
        key = str(uuid.uuid4())
        conn = _checkout(pool, key)
        try:
            # Test-isolation hook: pin search_path per checkout when pytest
            # owns this process. Unset in prod and normal local dev.
            pytest_schema = os.environ.get("PYTEST_SCHEMA")
            if pytest_schema is not None:
                if not _PYTEST_SCHEMA_RE.match(pytest_schema):
                    raise ValueError(
                        f"PYTEST_SCHEMA={pytest_schema!r} does not match expected "
                        f"pattern 'test_<hex>' or 'public'."
                    )
                with conn.cursor() as cur:
                    cur.execute(f'SET search_path TO "{pytest_schema}", public')
                # SET opens a transaction; COMMIT it. A rollback would close the
                # transaction too, but it also UNDOES the SET, leaving the
                # connection on the default search_path.
                conn.commit()

            yield conn
        finally:
            _give_back(pool, conn, key)
    finally:
        semaphore.release()


def get_db_awake(
    conn: psycopg2.extensions.connection = Depends(get_db),
) -> psycopg2.extensions.connection:
    """:func:`get_db` for routes with ``async def`` code that queries.

    Such code runs on the event loop, so on a frozen database its first query would
    stop every request. This asks Postgres first, in a worker thread. It costs the
    round trips ``get_db`` saves, so a route with only plain ``def`` code takes ``get_db``.

    The rollback leaves no transaction open, because the route may call other sites
    for seconds before it queries.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT 1")
    conn.rollback()
    return conn


@contextmanager
def pooled_connection() -> Iterator[psycopg2.extensions.connection]:
    """:func:`get_db` as a context manager, for work outside a request's dependencies.

    A FastAPI ``BackgroundTask`` runs after the response is sent, by which point
    the request's own ``get_db`` connection may already be back in the pool, so
    the task takes its own here (the email click redirect logs this way). Same
    checkout rules as ``get_db``: it waits up to the pool timeout, then raises
    ``RuntimeError``; an exception inside the block rolls back and propagates.
    """
    yield from get_db()
