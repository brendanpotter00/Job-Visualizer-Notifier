"""Who gets the email digest, and which jobs it lists (PLAN §3 steps 2-3, §4).

Read-only. Nothing here sends, renders or writes; the daily task, the admin
preview / send-test and ``GET /api/users/email-preferences`` build on it.

ELIGIBILITY (D1, §4)
--------------------
A user can get the digest only when every rule below holds. The order is the
contract's ``eligibleReason`` order, and a verdict lists every rule that fails:

1. ``daily_updates_off``: ``users.daily_updates_enabled`` is false (the Recent
   Jobs toggle or the unsubscribe link turned it off).
2. ``email_not_verified``: neither ``email_verified IS TRUE`` nor a Google
   subject (``google|`` One Tap, ``google-oauth2|`` Auth0's Google connection;
   Google verifies those addresses). An ``auth0|`` user with NULL is NOT
   verified until a login brings the claim.
3. ``no_saved_filters``: no ``user_saved_filters`` row.
4. ``inactive``: no visit in the last 60 days (``users.last_visit_at``).
5. ``suppressed``: ``lower(users.email)`` is in ``email_suppressions`` (a hard
   bounce or a complaint).

The D7 feature flag is a separate gate, kept OUT of the reasons on purpose:
with ``EMAIL_DIGEST_ENABLED`` off only ``EMAIL_DIGEST_TEST_RECIPIENTS`` may be
emailed (an empty list means nobody), but that says nothing about the user, so
the settings toggle must not show it as their problem. :class:`EligibilityVerdict`
carries it as ``may_send``.

CANDIDATES (D2)
---------------
The email has to match what the Recent Jobs page shows the same user, so the
search is built the way that page builds it (``searchJobsArgs.ts`` plus
``useHydrateSavedFilters``): the saved filters, the active Recent keyword list
split into include / exclude terms, the followed companies plus the user's own
custom boards, and their private-board scope. It then goes through the SAME
resolution (``job_search.resolve_search_filters``) and the SAME WHERE clause
(``job_search.build_search_where``) as ``GET /api/jobs/search``. The digest adds
only:

* ``status = 'OPEN'`` (the endpoint's default too);
* ``created_at > window_start - WINDOW_OVERLAP``. ``created_at`` is when WE
  first stored the job; ``first_seen_at`` holds the board's posting date, which
  can be weeks old for a job that is new to us. The window starts at the user's
  last delivered digest (``sent`` / ``delivered``, not a test), or 24 hours ago.
  The query reaches :data:`WINDOW_OVERLAP` further back than that, because
  ``created_at`` is stamped in Python before the scrape's upsert commits: a job
  stamped just before the last send but committed after that send's selection
  was invisible then and would be "too old" ever after. The never-resend rule
  below makes the overlap safe (a job the last digest listed is not listed
  again). The daily run gives the window no end: it selects at 5pm, so "now"
  is its end. A caller replaying a window that has already closed (the
  production check CLI) passes ``window_end`` for ``created_at <= window_end``;
* a job URL starting ``http://`` or ``https://`` (the only kind the click
  redirect signs; a custom-board row can store an empty url);
* never a job an earlier digest already sent this user (a failed send or an
  admin test send does not count: the user never got that as a digest).

Then the confidence bar: ``job_enrichment.classify_confidence >= min`` and, when
the user filters by subcategory, the subcategory confidence too (NULL counts as
passing: a rule assigned it, not the model). A job with no enrichment row fails.
Ordering is the Recent page's: ``first_seen_at DESC, source_id DESC, id DESC``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from psycopg2 import sql
from psycopg2.extensions import connection as Connection

from ..config import Settings, settings
from .custom_companies_service import list_owned_companies, list_owned_source_ids
from .database import _JOBS_TABLE, _KEYSET_ORDER_BY
from .job_search import (
    _DISABLE_JIT,
    build_search_where,
    resolve_search_filters,
    subcategory_whole_categories,
)
from .saved_filters_service import get_saved_filters, list_keyword_lists
from .user_preferences_service import list_enabled_companies

logger = logging.getLogger(__name__)

# D1: "visited in the last 60 days".
ACTIVE_WINDOW = timedelta(days=60)
# The window for a user who has never had a digest delivered (PLAN §3 3.1).
DEFAULT_WINDOW = timedelta(hours=24)
# How much further back than ``window_start`` the ``created_at`` filter reaches.
# ``job_listings.created_at`` is a client-side stamp taken when a scraper
# transforms the job, before its upsert commits (seconds for an ATS fetch, up to
# a whole run for a script scraper that commits in one batch at the end). The
# window starts at the last digest's ``sent_at``, which is AFTER that digest's
# selection ran, so without an overlap a job stamped before the send but
# committed after the selection would never be emailed. Jobs an earlier digest
# already listed are excluded by ``_NOT_SENT_BEFORE``, so the overlap only ever
# adds jobs this user has not been sent.
WINDOW_OVERLAP = timedelta(hours=2)

EligibilityReason = Literal[
    "daily_updates_off",
    "email_not_verified",
    "no_saved_filters",
    "inactive",
    "suppressed",
]

# Each rule as a SQL expression that is TRUE when the rule PASSES, in the
# contract's ``eligibleReason`` order. One definition serves both the per-user
# verdict (selected as columns) and the run's eligible list (ANDed in WHERE), so
# the settings page and the daily run cannot disagree about a rule.
#
# ``users`` is aliased ``u``. ``%(active_since)s`` is the only parameter.
_RULES: tuple[tuple[EligibilityReason, str], ...] = (
    ("daily_updates_off", "u.daily_updates_enabled"),
    (
        "email_not_verified",
        "(u.email_verified IS TRUE"
        " OR starts_with(u.auth0_id, 'google|')"
        " OR starts_with(u.auth0_id, 'google-oauth2|'))",
    ),
    (
        "no_saved_filters",
        "EXISTS (SELECT 1 FROM user_saved_filters sf WHERE sf.user_id = u.id)",
    ),
    # COALESCE: a user who never visited has a NULL last_visit_at, which must
    # read as "inactive", not as an unknown that slips through a NOT.
    ("inactive", "COALESCE(u.last_visit_at >= %(active_since)s, false)"),
    (
        "suppressed",
        "NOT EXISTS (SELECT 1 FROM email_suppressions es"
        " WHERE es.email = lower(u.email))",
    ),
)

ELIGIBILITY_REASONS: tuple[EligibilityReason, ...] = tuple(code for code, _ in _RULES)


@dataclass(frozen=True)
class EligibilityVerdict:
    """One user's D1 verdict, plus the D7 send gate.

    ``reasons`` holds every failing rule in contract order; ``eligible_reason``
    is the first (what ``GET /api/users/email-preferences`` returns).
    ``may_send`` is the feature-flag gate alone: flag on, or the address is a
    test recipient. The digest goes out only when both agree (``eligible``).
    """

    user_id: str
    email: str
    auth0_id: str
    daily_updates_enabled: bool
    verified: bool
    reasons: tuple[EligibilityReason, ...]
    may_send: bool

    @property
    def eligible_reason(self) -> EligibilityReason | None:
        return self.reasons[0] if self.reasons else None

    @property
    def meets_rules(self) -> bool:
        """Every D1 rule holds (the flag gate aside)."""
        return not self.reasons

    @property
    def eligible(self) -> bool:
        """The digest may go to this user: every rule holds AND the flag allows it."""
        return self.meets_rules and self.may_send


def _now(now: datetime | None) -> datetime:
    return now if now is not None else datetime.now(timezone.utc)


def _verdict_query(where: sql.Composable) -> sql.Composed:
    passes = sql.SQL(", ").join(
        sql.SQL(expr) + sql.SQL(" AS ") + sql.Identifier(f"pass_{code}")
        for code, expr in _RULES
    )
    return sql.SQL(
        "SELECT u.id, u.email, u.auth0_id, u.daily_updates_enabled, {passes}"
        " FROM users u WHERE {where} ORDER BY u.id"
    ).format(passes=passes, where=where)


def _row_to_verdict(row: dict[str, Any], config: Settings) -> EligibilityVerdict:
    reasons = tuple(code for code, _ in _RULES if not row[f"pass_{code}"])
    return EligibilityVerdict(
        user_id=row["id"],
        email=row["email"],
        auth0_id=row["auth0_id"],
        daily_updates_enabled=bool(row["daily_updates_enabled"]),
        verified=bool(row["pass_email_not_verified"]),
        reasons=reasons,
        may_send=config.email_digest_may_send_to(row["email"]),
    )


def get_eligibility(
    conn: Connection,
    user_id: str,
    *,
    now: datetime | None = None,
    config: Settings | None = None,
) -> EligibilityVerdict | None:
    """One user's verdict, or ``None`` when there is no such user.

    For the settings toggle (``eligibleReason``) and the admin preview. Read-only.
    """
    cfg = config if config is not None else settings
    with conn.cursor() as cur:
        cur.execute(
            _verdict_query(sql.SQL("u.id = %(user_id)s")),
            {"user_id": user_id, "active_since": _now(now) - ACTIVE_WINDOW},
        )
        row = cur.fetchone()
    return _row_to_verdict(dict(row), cfg) if row else None


def list_eligible_users(
    conn: Connection,
    *,
    now: datetime | None = None,
    config: Settings | None = None,
) -> list[EligibilityVerdict]:
    """Everyone the digest may go to today: every D1 rule AND the D7 gate.

    With ``EMAIL_DIGEST_ENABLED`` off, only test recipients (compared
    lower-cased), and an empty list returns nobody without a query. Ordered by
    user id so a run is deterministic. Read-only.
    """
    cfg = config if config is not None else settings
    params: dict[str, Any] = {"active_since": _now(now) - ACTIVE_WINDOW}
    conditions: list[sql.Composable] = [sql.SQL(expr) for _, expr in _RULES]
    if not cfg.email_digest_enabled:
        recipients = sorted(cfg.email_digest_test_recipient_set)
        if not recipients:
            return []
        conditions.append(sql.SQL("lower(u.email) = ANY(%(recipients)s::text[])"))
        params["recipients"] = recipients
    with conn.cursor() as cur:
        cur.execute(_verdict_query(sql.SQL(" AND ").join(conditions)), params)
        rows = cur.fetchall()
    verdicts = [_row_to_verdict(dict(row), cfg) for row in rows]
    # The SQL already applied both gates; this is the belt to its braces, so a
    # drift between the SQL rules and the verdict can only drop a user.
    return [verdict for verdict in verdicts if verdict.eligible]


# ---------------------------------------------------------------------------
# The Recent Jobs page's search, for one user
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UserSearchFilters:
    """The search the Recent Jobs page sends for this user, before resolution.

    Every list is sorted and de-duplicated, and ``None`` when empty, exactly as
    ``searchJobsArgs.ts``'s ``normalizeList`` leaves it. The email template can
    read it too (the subject's "{n} new {label} jobs in {city}").
    """

    categories: list[str] | None
    subcategories: list[str] | None
    levels: list[str] | None
    # The ``company`` param: the followed companies (plus the user's own custom
    # boards when that list is explicit), or ``None`` for all companies.
    companies: list[str] | None
    company_categories: list[str] | None
    locations: list[str] | None
    include: list[str] | None
    exclude: list[str] | None
    # Not a request parameter: the ``custom:<id>`` namespaces this user owns,
    # which the endpoint resolves from the reader's token.
    owned_source_ids: list[str] | None


def _normalize(values: Iterable[str] | None) -> list[str] | None:
    """Sorted, de-duplicated copy, or ``None`` when empty (``normalizeList``)."""
    unique = sorted(set(values or ()))
    return unique or None


def _active_keyword_tags(
    conn: Connection, user_id: str, active_list_id: str | None
) -> list[dict[str, str]]:
    """The tags of the user's active Recent keyword list (``resolveActiveTags``).

    ``None`` means no keyword filter. The built-in list is resolved from
    ``list_keyword_lists``, which synthesizes it, so its tags can never drift
    from the ones the page applies. A pointer to a list that no longer exists
    is no filter, as on the page.
    """
    if active_list_id is None:
        return []
    for keyword_list in list_keyword_lists(conn, user_id):
        if keyword_list["id"] == active_list_id:
            return keyword_list["tags"]
    return []


def build_user_search_filters(
    conn: Connection, user_id: str, *, config: Settings | None = None
) -> UserSearchFilters:
    """Build the Recent Jobs page's search for ``user_id`` from what is stored.

    Mirrors the page step for step: ``useHydrateSavedFilters`` copies the saved
    filters and the active Recent keyword list into the filter slice, and
    ``buildSearchJobsArgs`` turns that slice, the enabled-companies preference
    and the user's own custom boards into the request. The custom boards come
    from ``GET /api/users/companies``, which answers only while
    ``CUSTOM_COMPANY_SOURCES_ENABLED`` is on; with it off the page sends none.
    The time window is NOT part of it: the digest has its own window.
    """
    cfg = config if config is not None else settings
    saved = get_saved_filters(conn, user_id)
    tags = _active_keyword_tags(conn, user_id, saved["recent_active_keyword_list_id"])

    # `[]` from the preference means "all companies", which is no param at all.
    enabled = _normalize(list_enabled_companies(conn, user_id))
    owned_company_ids = (
        [row["id"] for row in list_owned_companies(conn, user_id)]
        if cfg.custom_company_sources_enabled
        else []
    )
    # ONLY widen an allowlist that already exists: turning "all companies"
    # into a list of just the user's own boards would hide the public corpus.
    companies = (
        _normalize([*enabled, *owned_company_ids])
        if enabled and owned_company_ids
        else enabled
    )

    return UserSearchFilters(
        categories=_normalize(saved["category"]),
        subcategories=_normalize(saved["subcategory"]),
        levels=_normalize(saved["level"]),
        companies=companies,
        company_categories=_normalize(saved["company_category"]),
        locations=_normalize(saved["locations"]),
        include=_normalize(t["text"] for t in tags if t["mode"] == "include"),
        exclude=_normalize(t["text"] for t in tags if t["mode"] == "exclude"),
        # The endpoint's `_resolve_owned_source_ids`: `[]` becomes None.
        owned_source_ids=list_owned_source_ids(conn, user_id) or None,
    )


# ---------------------------------------------------------------------------
# Candidate jobs
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DigestJob:
    """One job as the email shows it."""

    source_id: str
    job_id: str
    title: str
    company_id: str
    # The company's name as the site shows it: the owner's own label for a
    # renamed custom board, else ``companies.display_name``, else the id.
    company_name: str
    # The raw location string from the board.
    location: str | None
    url: str
    # The date the site shows ("3h ago"): ``first_seen_at``, the effective
    # posted date. Not ``created_at``, which only decides the window.
    posted_at: datetime
    created_at: datetime
    category: str | None
    level: str | None
    subcategories: list[str] | None
    classify_confidence: float | None
    subcategory_confidence: float | None
    # Whether this job clears the confidence bar.
    clears_bar: bool


@dataclass(frozen=True)
class DigestCandidates:
    """The jobs that would go in one user's digest.

    ``window_start`` is the window as the email states it ("new since …"); the
    query itself reaches :data:`WINDOW_OVERLAP` before it. ``window_end`` is
    the last ``created_at`` the query took, or ``None`` for no end (the daily
    run, whose end is the moment it selects). ``jobs`` is the
    newest ``limit`` jobs that clear the confidence bar, which is what the
    email lists. ``matched`` (only when asked for, for the admin
    preview) is the newest ``limit`` jobs before the bar, each marked with
    ``clears_bar``. The two counts cover the whole window, not just ``limit``.
    """

    window_start: datetime
    window_end: datetime | None
    min_confidence: float
    matched_count: int
    cleared_count: int
    jobs: list[DigestJob]
    matched: list[DigestJob]

    @property
    def dropped_by_confidence(self) -> int:
        """Jobs the confidence bar removed (``email_digest_runs.dropped_by_confidence``)."""
        return self.matched_count - self.cleared_count


def digest_window_start(
    conn: Connection, user_id: str, *, now: datetime | None = None
) -> datetime:
    """Where this user's window starts: their last delivered digest, or 24h ago.

    "Delivered" means a real (non-test) send whose status is ``sent`` or
    ``delivered``. A failed send never reached them, and an admin test send is
    not a digest, so neither moves the window.

    This is the time the email names ("new since …").
    :func:`select_digest_candidates` reaches :data:`WINDOW_OVERLAP` further
    back so a job committed after the last digest's selection is not lost.
    """
    with conn.cursor() as cur:
        cur.execute(
            "SELECT max(sent_at) AS last_sent_at FROM email_digest_sends"
            " WHERE user_id = %s AND NOT test_mode"
            " AND status IN ('sent', 'delivered')",
            (user_id,),
        )
        row = cur.fetchone()
    last_sent_at: datetime | None = row["last_sent_at"] if row else None
    return last_sent_at if last_sent_at is not None else _now(now) - DEFAULT_WINDOW


# Never resend: a job an earlier real digest already listed for this user. A
# failed send never reached them, and a test send is not a digest (it must not
# empty the admin's real digest that evening), so neither counts.
_NOT_SENT_BEFORE = sql.SQL(
    "NOT EXISTS ("
    " SELECT 1 FROM email_digest_send_jobs sj"
    " JOIN email_digest_sends s ON s.id = sj.send_id"
    " WHERE sj.source_id = job_listings.source_id"
    " AND sj.job_id = job_listings.id"
    " AND s.user_id = %s AND NOT s.test_mode AND s.status <> 'failed')"
)

# Only a web URL can go through the signed click redirect (``email_tokens``);
# a custom-board row may store an empty url.
_SIGNABLE_URL = sql.SQL("job_listings.url ~* '^https?://'")

# ``job_enrichment`` keyed the way every other reader joins it
# (``enrichment_monitor``): the composite (source_id, job_listing_id).
_ENRICHMENT_JOIN = sql.SQL(
    " LEFT JOIN job_enrichment je"
    " ON je.source_id = job_listings.source_id"
    " AND je.job_listing_id = job_listings.id"
)


def _confidence_bar(
    search: UserSearchFilters, min_confidence: float
) -> tuple[sql.Composable, list[Any]]:
    """D2's quality bar on the labels the job matched on.

    The category / level label always (``classify_confidence``). The
    subcategory label only when the user filters by subcategory, and then only
    for the rows the subcategory filter actually narrowed: a selected category
    that none of the chosen slugs belong to stays whole in
    ``build_search_where`` (its rows match on category, not on a subcategory),
    so its rows skip the subcategory confidence too. Every narrowed category,
    Software Engineering or not, is checked. The same
    ``subcategory_whole_categories`` rule decides both. A NULL subcategory
    confidence passes (a rule assigned the label, not the model).
    """
    parts: list[sql.Composable] = [sql.SQL("je.classify_confidence >= %s")]
    params: list[Any] = [min_confidence]
    if search.subcategories:
        subcategory_ok: sql.Composable = sql.SQL(
            "je.subcategory_confidence >= %s OR je.subcategory_confidence IS NULL"
        )
        whole = subcategory_whole_categories(search.categories, search.subcategories)
        if whole:
            subcategory_ok = sql.SQL(
                "job_listings.enrichment_category = ANY(%s::text[]) OR "
            ) + subcategory_ok
            params.append(whole)
        parts.append(sql.SQL("(") + subcategory_ok + sql.SQL(")"))
        params.append(min_confidence)
    return sql.SQL("(") + sql.SQL(" AND ").join(parts) + sql.SQL(")"), params


_JOB_COLUMNS = sql.SQL(
    "job_listings.source_id, job_listings.id AS job_id, job_listings.title,"
    " job_listings.company AS company_id,"
    " COALESCE(co.user_display_name, co.display_name, job_listings.company)"
    "   AS company_name,"
    " job_listings.location, job_listings.url,"
    " job_listings.first_seen_at AS posted_at, job_listings.created_at,"
    " job_listings.enrichment_category AS category,"
    " job_listings.enrichment_level AS level,"
    " job_listings.enrichment_subcategories AS subcategories,"
    " je.classify_confidence, je.subcategory_confidence"
)


def _row_to_job(row: dict[str, Any]) -> DigestJob:
    subcategories = row["subcategories"]
    return DigestJob(
        source_id=row["source_id"],
        job_id=row["job_id"],
        title=row["title"],
        company_id=row["company_id"],
        company_name=row["company_name"],
        location=row["location"],
        url=row["url"],
        posted_at=row["posted_at"],
        created_at=row["created_at"],
        category=row["category"],
        level=row["level"],
        subcategories=list(subcategories) if subcategories is not None else None,
        classify_confidence=row["classify_confidence"],
        subcategory_confidence=row["subcategory_confidence"],
        clears_bar=bool(row["clears_bar"]),
    )


def select_digest_candidates(
    conn: Connection,
    user_id: str,
    search: UserSearchFilters,
    *,
    window_start: datetime,
    min_confidence: float,
    limit: int,
    include_matched: bool = False,
    window_end: datetime | None = None,
) -> DigestCandidates:
    """The jobs for one user's digest: their Recent Jobs search, new and unsent.

    ``search`` comes from :func:`build_user_search_filters`. Resolution and the
    WHERE clause are the ones ``GET /api/jobs/search`` uses; this adds OPEN, the
    ``created_at`` window (from ``window_start`` minus :data:`WINDOW_OVERLAP`)
    and "never sent before" (see the module docstring), then counts and lists
    the jobs before and after the confidence bar.

    The caller passes ``window_start`` (:func:`digest_window_start` for the
    daily run; the admin send-test uses its own 24 hours) and ``min_confidence``
    (``EMAIL_DIGEST_MIN_CONFIDENCE``). ``window_end``, when given, keeps only
    jobs with ``created_at <= window_end``, the lists and the counts alike: for
    a window that has already closed. The daily run leaves it out, as it
    selects at the window's end. ``limit`` caps each returned list, never
    the counts. Read-only; disables JIT for the rest of the caller's
    transaction, as the endpoint does (a keyword set compiles to dozens of JIT
    functions that cost more than the query).
    """
    if limit < 1:
        raise ValueError("limit must be at least 1")
    resolved = resolve_search_filters(
        conn,
        status="OPEN",
        since=None,
        categories=search.categories,
        subcategories=search.subcategories,
        levels=search.levels,
        companies=search.companies,
        company_categories=search.company_categories,
        locations=search.locations,
        include=search.include,
        exclude=search.exclude,
        owned_source_ids=search.owned_source_ids,
    )
    search_where, search_params = build_search_where(**resolved.filters)
    where_params: list[Any] = [*search_params, window_start - WINDOW_OVERLAP]
    window: sql.Composable = sql.SQL(" AND job_listings.created_at > %s")
    if window_end is not None:
        window += sql.SQL(" AND job_listings.created_at <= %s")
        where_params.append(window_end)
    where = (
        search_where
        + window
        + sql.SQL(" AND ")
        + _SIGNABLE_URL
        + sql.SQL(" AND ")
        + _NOT_SENT_BEFORE
    )
    where_params.append(user_id)
    bar, bar_params = _confidence_bar(search, min_confidence)

    with conn.cursor() as cur:
        cur.execute(_DISABLE_JIT)
        cur.execute(
            sql.SQL(
                "SELECT count(*) AS matched, count(*) FILTER (WHERE {bar}) AS cleared"
                " FROM {jobs}{enrichment}{where}"
            ).format(
                bar=bar, jobs=_JOBS_TABLE, enrichment=_ENRICHMENT_JOIN, where=where
            ),
            [*bar_params, *where_params],
        )
        counts = cur.fetchone()

        def fetch(only_clearing: bool) -> list[DigestJob]:
            query = sql.SQL(
                "SELECT {columns}, COALESCE({bar}, false) AS clears_bar"
                " FROM {jobs}{enrichment}"
                " LEFT JOIN companies co ON co.id = job_listings.company"
                "{where}{bar_filter} {order} LIMIT %s"
            ).format(
                columns=_JOB_COLUMNS,
                bar=bar,
                jobs=_JOBS_TABLE,
                enrichment=_ENRICHMENT_JOIN,
                where=where,
                bar_filter=(sql.SQL(" AND ") + bar) if only_clearing else sql.SQL(""),
                order=_KEYSET_ORDER_BY,
            )
            params: list[Any] = [
                *bar_params,
                *where_params,
                *(bar_params if only_clearing else []),
                limit,
            ]
            cur.execute(query, params)
            return [_row_to_job(dict(row)) for row in cur.fetchall()]

        jobs = fetch(only_clearing=True)
        matched = fetch(only_clearing=False) if include_matched else []

    return DigestCandidates(
        window_start=window_start,
        window_end=window_end,
        min_confidence=min_confidence,
        matched_count=int(counts["matched"]) if counts else 0,
        cleared_count=int(counts["cleared"]) if counts else 0,
        jobs=jobs,
        matched=matched,
    )


# ---------------------------------------------------------------------------
# Dry-run preview (the data behind GET /api/admin/email-digest/preview)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DigestPreview:
    """Everything the admin dry run shows for one user. Computing it writes nothing.

    ``would_send`` is this function's view only: eligible (rules and flag) and
    enough jobs clear the bar. Whether today's run already sent this user, and
    the run's send cap, are the run's business.
    """

    verdict: EligibilityVerdict
    filters: UserSearchFilters
    candidates: DigestCandidates
    min_jobs: int
    would_send: bool


def preview_user_digest(
    conn: Connection,
    user_id: str,
    *,
    now: datetime | None = None,
    config: Settings | None = None,
) -> DigestPreview | None:
    """Dry-run one user's digest exactly as the daily run would select it.

    The verdict with reasons, the search built from their saved filters, the
    jobs before and after the confidence bar (``EMAIL_DIGEST_MAX_JOBS`` of
    each) in the window the run would use, and whether it would send.
    Candidates are computed even for an ineligible user, so an admin can see
    what they would get. ``None`` when there is no such user.
    """
    cfg = config if config is not None else settings
    at = _now(now)
    verdict = get_eligibility(conn, user_id, now=at, config=cfg)
    if verdict is None:
        return None
    filters = build_user_search_filters(conn, user_id, config=cfg)
    candidates = select_digest_candidates(
        conn,
        user_id,
        filters,
        window_start=digest_window_start(conn, user_id, now=at),
        min_confidence=cfg.email_digest_min_confidence,
        limit=cfg.email_digest_max_jobs,
        include_matched=True,
    )
    return DigestPreview(
        verdict=verdict,
        filters=filters,
        candidates=candidates,
        min_jobs=cfg.email_digest_min_jobs,
        would_send=verdict.eligible
        and candidates.cleared_count >= cfg.email_digest_min_jobs,
    )
