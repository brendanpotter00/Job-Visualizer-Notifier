"""User CRUD operations.

Identity model: ``auth0_id`` and ``email`` are both UNIQUE. The upsert uses a
two-key SELECT lookup (match by either) so that:

* Cross-provider merge (same email, different auth0_id) → matches by email →
  UPDATE sets new auth0_id.
* IdP email change (same auth0_id, different email) → matches by auth0_id →
  UPDATE sets new email.
* Brand-new user → no match → INSERT.

If both keys match different rows, the identity model is corrupted; we raise
``RuntimeError`` rather than silently merging two humans into one row.

See ``docs/implementations/auth0/REVIEW_AUDIT.md`` "2026-04-14 — Design reversal".
"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Literal, TypedDict, cast

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import connection as Connection
from psycopg2.extras import Json

from ..models import ApplyClickSurface
from .enrichment_writer import SUBCATEGORY_PARENT_BY_SLUG
from .posthog_client import capture_user_event
from .saved_filters_service import (
    SavedFiltersRow,
    default_saved_filters,
    get_saved_filters,
)

logger = logging.getLogger(__name__)

_USERS_TABLE = sql.Identifier("users")
_USER_VISITS_TABLE = sql.Identifier("user_visits")
_JOB_APPLY_CLICKS_TABLE = sql.Identifier("job_apply_clicks")
_JOB_LISTINGS_TABLE = sql.Identifier("job_listings")
_SAVED_FILTERS_TABLE = sql.Identifier("user_saved_filters")

# Hard cap on a per-user visit-history page (root AGENTS.md gotcha #7 — never
# return an unbounded list). The admin modal shows the most recent visits;
# 500 is generous for a human-readable list and keeps the response small.
_USER_VISITS_LIMIT = 500


class UserRow(TypedDict):
    """Shape of a ``users`` row as returned by the service layer.

    Mirrors the columns declared in ``db_models.User``. The ``auth0_id``
    column name is historical — it tracks the most recent identity
    provider's subject (Auth0 ``sub`` or Google-prefixed One Tap ``sub``),
    not just Auth0 specifically. See ``models.UserResponse`` for the
    API-boundary rename to ``provider_subject``.

    Threaded through ``_row_to_user_response`` in ``routers/users.py`` so
    a column rename in ``db_models`` becomes a mypy/pyright error at the
    router's row-key reads rather than a runtime ``KeyError`` on the
    next request.
    """

    id: str
    auth0_id: str
    email: str
    display_name: str | None
    given_name: str | None
    family_name: str | None
    picture_url: str | None
    created_at: str
    updated_at: str
    company_enroll_watermark: datetime
    auto_enroll_new_companies: bool
    visit_count: int
    last_visit_at: datetime | None
    is_internal: bool
    onboarding_completed_at: datetime | None
    email_verified: bool | None
    daily_updates_enabled: bool
    daily_updates_changed_at: datetime | None


def get_or_create_user(
    conn: Connection,
    auth0_id: str,
    email: str,
    given_name: str | None = None,
    family_name: str | None = None,
    picture_url: str | None = None,
    email_verified: bool | None = None,
) -> UserRow:
    """Upsert a user via a two-key identity lookup.

    Looks up by ``auth0_id OR email``, then UPDATE or INSERT. ``display_name``
    is never overwritten — user customizations persist across provider switches.

    ``email_verified`` is the token's claim (``auth.claims.email_verified_claim``)
    and is stored on both insert and update. ``None`` means the token did not
    carry the claim: an insert stores NULL and an update leaves the stored
    value alone, so a known value is never overwritten with NULL.

    Mirrors ``user_signed_up`` to PostHog (best-effort) when this call's own
    INSERT created the row. A first page load sends several requests at once and
    any of them can create the account, so the event belongs to the insert, not
    to an endpoint: each account sends it exactly once, whichever request wins.

    Raises ``RuntimeError`` if the lookup matches more than one row (ambiguous
    identity). Retries once on ``UniqueViolation`` to tolerate concurrent
    first-login races.
    """
    table = _USERS_TABLE

    for attempt in range(2):
        try:
            return _lookup_and_upsert(
                conn,
                table,
                auth0_id,
                email,
                given_name,
                family_name,
                picture_url,
                email_verified,
            )
        except psycopg2.errors.UniqueViolation:
            conn.rollback()
            if attempt == 0:
                # Concurrent first-login race: another transaction inserted the
                # row between our SELECT and INSERT. Retry the SELECT to match it.
                logger.info(
                    "UniqueViolation on user upsert for auth0_id=%s; retrying "
                    "(concurrent first-login race)",
                    auth0_id,
                )
                continue
            logger.error(
                "UniqueViolation on user upsert for auth0_id=%s persisted after retry",
                auth0_id,
            )
            raise
        except psycopg2.Error as exc:
            conn.rollback()
            logger.error(
                "Database error in get_or_create_user for auth0_id=%s: %s",
                auth0_id,
                exc,
                exc_info=True,
            )
            raise

    # Unreachable: the loop either returns or raises on every iteration.
    raise RuntimeError("get_or_create_user retry loop exhausted without result")


def _lookup_and_upsert(
    conn: Connection,
    table: sql.Identifier,
    auth0_id: str,
    email: str,
    given_name: str | None,
    family_name: str | None,
    picture_url: str | None,
    email_verified: bool | None,
) -> UserRow:
    """SELECT by either key, then UPDATE or INSERT. Raises on ambiguous match."""
    now = datetime.now(timezone.utc).isoformat()
    cursor = conn.cursor()

    cursor.execute(
        sql.SQL("SELECT id FROM {} WHERE auth0_id = %s OR email = %s").format(table),
        (auth0_id, email),
    )
    matches = cursor.fetchall()

    if len(matches) > 1:
        raise RuntimeError(
            f"Ambiguous identity: auth0_id={auth0_id!r} and email={email!r} "
            f"map to {len(matches)} different rows. Identity model corrupted."
        )

    if matches:
        row_id = matches[0]["id"]
        cursor.execute(
            sql.SQL(
                "UPDATE {} SET auth0_id = %s, email = %s, given_name = %s,"
                " family_name = %s, picture_url = %s, updated_at = %s,"
                # A token without the claim (None) keeps the stored value.
                " email_verified = COALESCE(%s, email_verified)"
                " WHERE id = %s RETURNING *"
            ).format(table),
            (
                auth0_id,
                email,
                given_name,
                family_name,
                picture_url,
                now,
                email_verified,
                row_id,
            ),
        )
    else:
        user_id = uuid.uuid4().hex
        cursor.execute(
            sql.SQL(
                "INSERT INTO {} (id, auth0_id, email, given_name, family_name,"
                " picture_url, created_at, updated_at, email_verified)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING *"
            ).format(table),
            (
                user_id,
                auth0_id,
                email,
                given_name,
                family_name,
                picture_url,
                now,
                now,
                email_verified,
            ),
        )

    conn.commit()
    row = cursor.fetchone()
    if row is None:
        raise RuntimeError(
            f"User upsert returned no rows for auth0_id={auth0_id}"
        )
    if not matches:
        # After the commit: the loser of a first-login race never gets here.
        capture_user_event("user_signed_up", auth0_id, {"$set": {"email": email}})
    return cast(UserRow, dict(row))


def update_user(
    conn: Connection,
    email: str,
    display_name: str | None = None,
) -> UserRow | None:
    """Update a user's display name, keyed by email (the stable identifier).

    Returns ``None`` if no user matches the email.
    """
    table = _USERS_TABLE
    now = datetime.now(timezone.utc).isoformat()
    cursor = conn.cursor()
    try:
        cursor.execute(
            sql.SQL(
                "UPDATE {} SET display_name = %s, updated_at = %s"
                " WHERE email = %s RETURNING *"
            ).format(table),
            (display_name, now, email),
        )
        conn.commit()
    except psycopg2.Error as exc:
        conn.rollback()
        logger.error(
            "Database error in update_user for email=%s: %s",
            email,
            exc,
            exc_info=True,
        )
        raise
    row = cursor.fetchone()
    return cast(UserRow, dict(row)) if row else None


# What ``set_daily_updates_enabled`` did: ``"changed"`` (this call flipped the
# value), ``"unchanged"`` (it already had it) or ``"no_user"`` (no such row).
DailyUpdatesWrite = Literal["changed", "unchanged", "no_user"]


def set_daily_updates_enabled(
    conn: Connection, user_id: str, enabled: bool
) -> DailyUpdatesWrite:
    """Turn the user's daily email digest on or off. Commits.

    The same column the email's unsubscribe link turns off
    (``email_links.unsubscribe_user``), so turning it on re-subscribes.
    ``updated_at`` and ``daily_updates_changed_at`` move only when the value
    changes, so a repeated PUT is a no-op and returns ``"unchanged"``; the
    router mirrors only a ``"changed"`` write to PostHog. A driver error rolls
    back and re-raises.
    """
    # users.updated_at is legacy TEXT holding Python's ISO-8601 string (see
    # update_user); now()::text would store another format in the session zone.
    # daily_updates_changed_at is a real timestamptz: the same instant.
    changed_at = datetime.now(timezone.utc)
    cursor = conn.cursor()
    try:
        cursor.execute(
            sql.SQL(
                "UPDATE {} SET daily_updates_enabled = %s, updated_at = %s,"
                " daily_updates_changed_at = %s"
                " WHERE id = %s AND daily_updates_enabled IS DISTINCT FROM %s"
            ).format(_USERS_TABLE),
            (enabled, changed_at.isoformat(), changed_at, user_id, enabled),
        )
        outcome: DailyUpdatesWrite
        if cursor.rowcount == 1:
            outcome = "changed"
        else:
            cursor.execute(
                sql.SQL("SELECT 1 FROM {} WHERE id = %s").format(_USERS_TABLE),
                (user_id,),
            )
            outcome = "unchanged" if cursor.fetchone() is not None else "no_user"
        conn.commit()
    except psycopg2.Error as exc:
        conn.rollback()
        logger.error(
            "Database error in set_daily_updates_enabled for user=%s: %s",
            user_id,
            exc,
            exc_info=True,
        )
        raise
    return outcome


# Who flipped the setting, as the PostHog event's ``source``: the Recent Jobs
# switch (``PUT /api/users/email-preferences``) or the owner's CLI
# (``python -m api.cli.email_digest_simulate resubscribe``). The unsubscribe
# link's ``link`` / ``one_click`` are captured by ``routers/email.py``.
DailyUpdatesSource = Literal["toggle", "cli"]


def change_daily_updates(
    conn: Connection,
    user_id: str,
    enabled: bool,
    *,
    distinct_id: str,
    source: DailyUpdatesSource,
) -> DailyUpdatesWrite:
    """Set the user's daily updates and mirror a real change to PostHog. Commits.

    The one path that turns the digest on or off from a setting, shared by the
    Recent Jobs toggle and the owner's resubscribe CLI, so both stamp
    ``daily_updates_changed_at`` (:func:`set_daily_updates_enabled`) and send
    the same event. Only a ``"changed"`` write is captured, after it has
    committed: ``email_resubscribed`` when ``enabled``, else
    ``email_unsubscribed``, with ``{"source": source}``. ``distinct_id`` is
    the person's provider subject. The capture never raises
    (:func:`~.posthog_client.capture_user_event`); a driver error from the
    write rolls back and re-raises, and nothing is captured.
    """
    outcome = set_daily_updates_enabled(conn, user_id, enabled)
    if outcome == "changed":
        capture_user_event(
            "email_resubscribed" if enabled else "email_unsubscribed",
            distinct_id,
            {"source": source},
        )
    return outcome


def record_visit(
    conn: Connection, user_id: str, session_id: str | None = None
) -> None:
    """Record one page-load visit for a user (POST /api/users/visit).

    A "visit" is one full page load / refresh by the authenticated user — NOT
    a client-side SPA route navigation. Two writes in ONE transaction (a single
    ``conn.commit()``):

    1. ``UPDATE users SET visit_count = visit_count + 1, last_visit_at = now()``
       — the denormalized counters the admin roster reads/sorts on. The
       increment is read-modify-write in one statement, so concurrent loads
       from multiple tabs can't lose an increment.
    2. ``INSERT INTO user_visits (user_id, session_id)`` — the append-only
       per-visit log that backs the admin roster's clickable "Visits" modal
       and the ``metrics`` views. ``visited_at`` defaults to ``now()``, so the
       newest log row matches ``last_visit_at`` to the same transaction
       timestamp. ``session_id`` is the page load's PostHog session (NULL when
       the SPA has no PostHog).

    Because both run on the same connection before one commit, the count and
    the log can never diverge. The INSERT is gated on the UPDATE matching a row:
    keyed by ``users.id``, the caller upserts the row first, so a 0-row match
    means the row was deleted mid-request. In that case we skip the INSERT (it
    would otherwise raise a ForeignKeyViolation against the now-missing user),
    log a warning, and treat the whole thing as a no-op — visit telemetry must
    never fail the request that triggered it.
    """
    users = _USERS_TABLE
    visits = _USER_VISITS_TABLE
    cursor = conn.cursor()
    try:
        cursor.execute(
            sql.SQL(
                "UPDATE {} SET visit_count = visit_count + 1,"
                " last_visit_at = now() WHERE id = %s"
            ).format(users),
            (user_id,),
        )
        matched = cursor.rowcount
        if matched > 0:
            cursor.execute(
                sql.SQL("INSERT INTO {} (user_id, session_id) VALUES (%s, %s)").format(
                    visits
                ),
                (user_id, session_id),
            )
        conn.commit()
    except psycopg2.Error as exc:
        conn.rollback()
        logger.error(
            "Database error in record_visit for user_id=%s: %s",
            user_id,
            exc,
            exc_info=True,
        )
        raise
    if matched == 0:
        logger.warning("record_visit matched no user row for user_id=%s", user_id)


def record_apply_click(
    conn: Connection,
    user_id: str,
    *,
    source_id: str,
    job_id: str,
    surface: ApplyClickSurface,
    session_id: str | None = None,
) -> int | None:
    """Log one Apply press (POST /api/users/apply-click). Returns the job's age.

    ``job_age_seconds`` is computed HERE, in the same statement, as
    ``now() - job_listings.first_seen_at`` for ``(source_id, job_id)`` — never
    taken from the client. It is NULL when no such listing exists (a user's own
    board, or a job deleted since the page loaded); the click is still logged.

    Same no-op contract as ``record_visit``: the INSERT is gated on the user row
    still existing (the caller upserts it first), so a row deleted mid-request
    logs a warning and writes nothing instead of raising a ForeignKeyViolation.
    A driver error rolls back and re-raises.

    Returns the computed age (or ``None``), for the PostHog mirror.
    """
    cursor = conn.cursor()
    try:
        cursor.execute(
            sql.SQL(
                "INSERT INTO {clicks}"
                " (user_id, session_id, source_id, job_id, surface, job_age_seconds)"
                " SELECT u.id, %s, %s, %s, %s,"
                "   (SELECT floor(extract(epoch FROM now() - jl.first_seen_at))::integer"
                "    FROM {listings} jl WHERE jl.source_id = %s AND jl.id = %s)"
                " FROM {users} u WHERE u.id = %s"
                " RETURNING job_age_seconds"
            ).format(
                clicks=_JOB_APPLY_CLICKS_TABLE,
                listings=_JOB_LISTINGS_TABLE,
                users=_USERS_TABLE,
            ),
            (session_id, source_id, job_id, surface, source_id, job_id, user_id),
        )
        row = cursor.fetchone()
        conn.commit()
    except psycopg2.Error as exc:
        conn.rollback()
        logger.error(
            "Database error in record_apply_click for user_id=%s: %s",
            user_id,
            exc,
            exc_info=True,
        )
        raise
    if row is None:
        logger.warning("record_apply_click matched no user row for user_id=%s", user_id)
        return None
    age = row["job_age_seconds"]
    return int(age) if age is not None else None


def list_user_visits(
    conn: Connection, user_id: str, limit: int | None = None
) -> tuple[list[datetime], bool]:
    """Return ``(visits, truncated)``: a user's visit timestamps, most-recent
    first and capped at ``limit``, plus whether the cap actually dropped rows.

    ``limit`` defaults to ``_USER_VISITS_LIMIT`` when not given — resolved at
    call time (not bind time) so the module cap stays monkeypatchable in tests.
    The ``LIMIT`` is always applied (root AGENTS.md gotcha #7, unbounded-reads
    memory rule).

    The SERVICE — not the caller — owns the truncation decision. We fetch
    ``limit + 1`` rows and report ``truncated`` only when MORE than ``limit``
    came back, then slice the probe row off before returning. A user with
    EXACTLY ``limit`` logged visits therefore reports ``truncated=False``
    (nothing was dropped), fixing the off-by-one a caller-side
    ``len(visits) >= limit`` check gets wrong at the boundary.

    Pure SELECT against the ``(user_id, visited_at)`` index (the descending
    order is served by a backward index scan) — no commit. A user with no row
    and a user with zero visits both yield an empty list — the endpoint
    distinguishes them via the user lookup.
    """
    if limit is None:
        limit = _USER_VISITS_LIMIT
    visits = _USER_VISITS_TABLE
    with conn.cursor() as cursor:
        cursor.execute(
            sql.SQL(
                "SELECT visited_at FROM {}"
                " WHERE user_id = %s"
                " ORDER BY visited_at DESC"
                " LIMIT %s"
            ).format(visits),
            (user_id, limit + 1),
        )
        rows = cursor.fetchall()
    truncated = len(rows) > limit
    timestamps = [row["visited_at"] for row in rows[:limit]]
    return timestamps, truncated


def get_user_visit_count(conn: Connection, user_id: str) -> int | None:
    """Return a user's denormalized ``visit_count``, or ``None`` if no such user.

    Lets the admin visits endpoint tell "user does not exist" (→ 404) apart
    from "user exists with zero visits" (→ 0). Pure SELECT, no commit.
    """
    users = _USERS_TABLE
    with conn.cursor() as cursor:
        cursor.execute(
            sql.SQL("SELECT visit_count FROM {} WHERE id = %s").format(users),
            (user_id,),
        )
        row = cursor.fetchone()
    return int(row["visit_count"]) if row is not None else None


def get_user_by_email(
    conn: Connection,
    email: str,
) -> UserRow | None:
    """Fetch a user row by email. Returns ``None`` if not found.

    Return type is the typed ``UserRow`` (not raw ``dict``) so callers
    that read ``row["id"]`` / etc. surface a column rename in
    ``db_models.User`` as a mypy/pyright error at the read site instead
    of a runtime ``KeyError`` on the next request. Matches the threading
    done for ``get_or_create_user`` / ``update_user`` in pass 2.
    """
    table = _USERS_TABLE
    cursor = conn.cursor()
    cursor.execute(
        sql.SQL("SELECT * FROM {} WHERE email = %s").format(table),
        (email,),
    )
    row = cursor.fetchone()
    return cast(UserRow, dict(row)) if row else None


class OnboardingResult(TypedDict):
    """What ``complete_onboarding`` did, for the router.

    ``completed_at`` is the account's stamp (this request's, or the earlier
    one). ``newly_completed`` is True only for the request that set it, so the
    analytics events fire once per account. ``saved_filters`` is the account's
    saved filters after the call.
    """

    completed_at: datetime
    newly_completed: bool
    saved_filters: SavedFiltersRow


def complete_onboarding(
    conn: Connection,
    user_id: str,
    *,
    category: list[str],
    subcategory: list[str],
    level: list[str],
    locations: list[str],
    company_category: list[str] | None = None,
) -> OnboardingResult | None:
    """Stamp the account as onboarded and save its answers (POST /api/users/onboarding).

    ONE transaction, two writes:

    1. ``UPDATE users SET onboarding_completed_at = now() WHERE id = %s AND
       onboarding_completed_at IS NULL``. The ``IS NULL`` guard is what makes the
       call idempotent: a retry or a second tab matches no row (a concurrent
       one waits on the row lock, then re-checks the guard and matches none).
       When it matches nothing, NOTHING is written — the answers of a later
       call never replace the first ones — and the existing stamp is returned.
    2. An UPSERT of the five onboarding columns of ``user_saved_filters``
       (``category``, ``subcategory``, ``level``, ``locations``,
       ``company_category``). An existing
       row keeps its time windows and keyword-list pointers. A NEW row sets
       the time windows explicitly to the app defaults (Recent ``'all'``,
       Trend ``'90d'``, from ``default_saved_filters``): the columns' own DB
       defaults are the stale ``'3h'`` / ``'7d'``.

    ``subcategory`` refines a category, so a slug is saved only when its own
    category is among ``category`` (``backend`` needs ``software_engineering``,
    ``sales`` needs ``business_ops``); the rest, unknown slugs included, are
    dropped, which can leave ``[]`` (no filter).

    ``company_category`` (step 4) follows the saved-filters PUT's exception:
    ``None`` (an SPA that does not send it) keeps the stored value, and a new
    row gets ``[]``.

    Returns ``None`` when no ``users`` row has this id (deleted mid-request;
    the caller upserts it first). Rolls back and re-raises on
    ``psycopg2.Error``.
    """
    subcategory = [
        slug for slug in subcategory if SUBCATEGORY_PARENT_BY_SLUG.get(slug) in category
    ]
    defaults = default_saved_filters()
    cursor = conn.cursor()
    try:
        cursor.execute(
            sql.SQL(
                "UPDATE {} SET onboarding_completed_at = now()"
                " WHERE id = %s AND onboarding_completed_at IS NULL"
                " RETURNING onboarding_completed_at"
            ).format(_USERS_TABLE),
            (user_id,),
        )
        stamped = cursor.fetchone()
        if stamped is None:
            # Already onboarded (or no such row). Write nothing; report what is
            # there now.
            cursor.execute(
                sql.SQL("SELECT onboarding_completed_at FROM {} WHERE id = %s").format(
                    _USERS_TABLE
                ),
                (user_id,),
            )
            existing = cursor.fetchone()
            saved = get_saved_filters(conn, user_id)
            conn.commit()
            if existing is None or existing["onboarding_completed_at"] is None:
                logger.warning(
                    "complete_onboarding matched no user row for user_id=%s", user_id
                )
                return None
            return {
                "completed_at": existing["onboarding_completed_at"],
                "newly_completed": False,
                "saved_filters": saved,
            }

        company_category_param = (
            None if company_category is None else Json(company_category)
        )
        cursor.execute(
            sql.SQL(
                "INSERT INTO {table} ("
                " user_id, recent_time_window, trend_time_window,"
                " locations, category, level, subcategory, company_category"
                ") VALUES (%s, %s, %s, %s, %s, %s, %s,"
                " COALESCE(%s::jsonb, '[]'::jsonb))"
                " ON CONFLICT (user_id) DO UPDATE SET"
                " locations = EXCLUDED.locations,"
                " category = EXCLUDED.category,"
                " level = EXCLUDED.level,"
                " subcategory = EXCLUDED.subcategory,"
                " company_category ="
                " COALESCE(%s::jsonb, {table}.company_category),"
                " updated_at = now()"
            ).format(table=_SAVED_FILTERS_TABLE),
            (
                user_id,
                defaults["recent_time_window"],
                defaults["trend_time_window"],
                Json(locations),
                Json(category),
                Json(level),
                Json(subcategory),
                company_category_param,
                company_category_param,
            ),
        )
        saved = get_saved_filters(conn, user_id)
        conn.commit()
    except psycopg2.Error as exc:
        conn.rollback()
        logger.error(
            "Database error in complete_onboarding for user_id=%s: %s",
            user_id,
            exc,
            exc_info=True,
        )
        raise
    return {
        "completed_at": stamped["onboarding_completed_at"],
        "newly_completed": True,
        "saved_filters": saved,
    }
