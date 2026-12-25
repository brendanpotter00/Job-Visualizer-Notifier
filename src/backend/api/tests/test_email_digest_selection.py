"""Who gets the email digest and which jobs it lists (PLAN §3 steps 2-3, §4).

Real Postgres throughout (the ``db_conn`` module schema). Users, saved filters,
keyword lists, followed companies and custom boards are written through their
own services where one exists, so the selection reads them the way production
stores them.

THE KEY TEST is the parity block at the bottom: for a user whose saved filters
use every dimension the Recent Jobs page has, the digest's candidates (window
and bar neutralised) must be exactly what ``GET /api/jobs/search`` returns to
that user for the request the page sends. The request is written out by hand
from ``searchJobsArgs.ts`` rather than derived from the digest's own filter
builder, so the two sides are independent.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from psycopg2 import sql

from api.auth.dependencies import get_optional_user_lenient
from api.config import Settings, settings
from api.services.company_categories import CompanyCategoryDef, seed_company_categories
from api.services.email_digest_selection import (
    DEFAULT_WINDOW,
    WINDOW_OVERLAP,
    ELIGIBILITY_REASONS,
    UserSearchFilters,
    build_user_search_filters,
    digest_window_start,
    get_eligibility,
    list_eligible_users,
    preview_user_digest,
    select_digest_candidates,
)
from api.services.saved_filters_service import (
    BUILTIN_SWE_LIST_ID,
    create_keyword_list,
    upsert_saved_filters,
)
from api.services.user_preferences_service import set_enabled_companies
from scripts.shared.constants import custom

from .conftest import _insert_job, _insert_location, _link_job_location, _make_job

NOW = datetime(2026, 12, 1, 23, 0, 0, tzinfo=timezone.utc)
EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
EPOCH_ISO = "1970-01-01T00:00:00.000Z"  # searchJobsArgs.ts EPOCH_ISO ("all time")

CONFIG = Settings(_env_file=None)


@pytest.fixture(autouse=True)
def clean_enrichment(db_conn, clean_tables):
    """``job_enrichment`` has no FK to anything ``_clear_tables`` truncates."""
    with db_conn.cursor() as cur:
        cur.execute("TRUNCATE job_enrichment")
    db_conn.commit()


# --- seeding ------------------------------------------------------------------


def _user(
    conn,
    *,
    email: str | None = None,
    auth0_id: str | None = None,
    email_verified: bool | None = True,
    daily_updates_enabled: bool = True,
    last_visit_at: datetime | None = NOW - timedelta(days=1),
    saved_filters: bool = True,
) -> str:
    """One user who meets every D1 rule unless told otherwise."""
    user_id = uuid.uuid4().hex
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (id, auth0_id, email, created_at, updated_at,"
            " email_verified, daily_updates_enabled, last_visit_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                user_id,
                auth0_id or f"auth0|{user_id[:12]}",
                email or f"{user_id}@example.com",
                "2026-01-01T00:00:00Z",
                "2026-01-01T00:00:00Z",
                email_verified,
                daily_updates_enabled,
                last_visit_at,
            ),
        )
    conn.commit()
    if saved_filters:
        _save_filters(conn, user_id)
    return user_id


def _save_filters(
    conn,
    user_id: str,
    *,
    locations: list[str] | None = None,
    category: list[str] | None = None,
    level: list[str] | None = None,
    subcategory: list[str] | None = None,
    company_category: list[str] | None = None,
    keyword_list_id: str | None = None,
) -> None:
    upsert_saved_filters(
        conn,
        user_id,
        recent_time_window="24h",
        trend_time_window="90d",
        locations=locations or [],
        category=category or [],
        level=level or [],
        subcategory=subcategory or [],
        recent_active_keyword_list_id=keyword_list_id,
        trend_active_keyword_list_id=None,
        company_category=company_category or [],
    )


def _suppress(conn, email: str, reason: str = "bounce") -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO email_suppressions (email, reason) VALUES (%s, %s)",
            (email, reason),
        )
    conn.commit()


def _company(
    conn,
    company_id: str,
    *,
    display_name: str | None = None,
    visibility: str = "public",
    enabled: bool = True,
    user_display_name: str | None = None,
) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO companies (id, display_name, ats, board_token, enabled,"
            " visibility, user_display_name) VALUES (%s, %s, %s, %s, %s, %s, %s)",
            (
                company_id,
                display_name or company_id.title(),
                "greenhouse",
                company_id,
                enabled,
                visibility,
                user_display_name,
            ),
        )
    conn.commit()


def _own(conn, user_id: str, company_id: str) -> None:
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO user_companies (user_id, company_id, canonical_source_key)"
            " VALUES (%s, %s, %s)",
            (user_id, company_id, f"greenhouse:{company_id}"),
        )
    conn.commit()


def _job(
    conn,
    job_id: str,
    *,
    company: str = "acme",
    source_id: str = "greenhouse_api",
    title: str = "Backend Engineer",
    status: str = "OPEN",
    created_at: datetime = NOW - timedelta(hours=1),
    first_seen_at: datetime | None = None,
    category: str | None = "software_engineering",
    level: str | None = "mid",
    subcategories: list[str] | None = None,
    classify_confidence: float | None = 0.95,
    subcategory_confidence: float | None = None,
    enriched: bool = True,
    location_ids: tuple[int, ...] = (),
) -> str:
    """One job, its enrichment audit row (unless ``enriched=False``) and tags."""
    _insert_job(
        conn,
        _make_job(
            {
                "id": job_id,
                "company": company,
                "source_id": source_id,
                "title": title,
                "url": f"https://jobs.example.com/{job_id}",
                "status": status,
                "created_at": created_at.isoformat(),
                "first_seen_at": (first_seen_at or created_at).isoformat(),
                "last_seen_at": (first_seen_at or created_at).isoformat(),
                "enrichment_category": category,
                "enrichment_level": level,
                "enrichment_subcategories": subcategories,
            }
        ),
    )
    if enriched:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO job_enrichment (source_id, job_listing_id,"
                " classify_confidence, subcategory_confidence)"
                " VALUES (%s, %s, %s, %s)",
                (source_id, job_id, classify_confidence, subcategory_confidence),
            )
        conn.commit()
    for location_id in location_ids:
        _link_job_location(conn, job_id, location_id)
    return job_id


def _send(
    conn,
    user_id: str,
    job_ids: list[str],
    *,
    sent_at: datetime,
    status: str = "sent",
    test_mode: bool = False,
    source_id: str = "greenhouse_api",
) -> int:
    """One recorded digest send and the jobs it listed."""
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO email_digest_sends (user_id, run_date, sent_at, to_email,"
            " job_count, status, test_mode)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
            (
                user_id,
                sent_at.date(),
                sent_at,
                "reader@example.com",
                len(job_ids),
                status,
                test_mode,
            ),
        )
        send_id = int(cur.fetchone()["id"])
        for position, job_id in enumerate(job_ids):
            cur.execute(
                "INSERT INTO email_digest_send_jobs (send_id, source_id, job_id,"
                " position) VALUES (%s, %s, %s, %s)",
                (send_id, source_id, job_id, position),
            )
    conn.commit()
    return send_id


def _no_filters() -> UserSearchFilters:
    return UserSearchFilters(
        categories=None,
        subcategories=None,
        levels=None,
        companies=None,
        company_categories=None,
        locations=None,
        include=None,
        exclude=None,
        owned_source_ids=None,
    )


def _candidates(conn, user_id: str, search: UserSearchFilters | None = None, **kw: Any):
    kw.setdefault("window_start", NOW - DEFAULT_WINDOW)
    kw.setdefault("min_confidence", 0.9)
    kw.setdefault("min_subcategory_confidence", 0.6)
    kw.setdefault("limit", 100)
    return select_digest_candidates(conn, user_id, search or _no_filters(), **kw)


def _ids(jobs) -> list[str]:
    return [job.job_id for job in jobs]


# --- eligibility: each D1 rule ------------------------------------------------


def test_a_user_who_meets_every_rule_is_eligible(db_conn, seed_taxonomy):
    user_id = _user(db_conn)

    verdict = get_eligibility(db_conn, user_id, now=NOW)

    assert verdict is not None
    assert verdict.reasons == ()
    assert verdict.eligible_reason is None
    assert verdict.eligible is True
    assert [v.user_id for v in list_eligible_users(db_conn, now=NOW)] == [
        user_id
    ]


@pytest.mark.parametrize(
    ("reason", "overrides"),
    [
        ("daily_updates_off", {"daily_updates_enabled": False}),
        ("email_not_verified", {"email_verified": None}),
        ("no_saved_filters", {"saved_filters": False}),
        ("inactive", {"last_visit_at": None}),
        ("inactive", {"last_visit_at": NOW - timedelta(days=61)}),
    ],
)
def test_each_rule_on_its_own_makes_a_user_ineligible(db_conn, reason, overrides):
    eligible_id = _user(db_conn)
    user_id = _user(db_conn, **overrides)

    verdict = get_eligibility(db_conn, user_id, now=NOW)

    assert verdict is not None
    assert verdict.reasons == (reason,)
    assert verdict.eligible_reason == reason
    assert verdict.eligible is False
    listed = {v.user_id for v in list_eligible_users(db_conn, now=NOW)}
    assert listed == {eligible_id}


def test_a_visit_inside_the_60_days_counts_as_active(db_conn):
    user_id = _user(db_conn, last_visit_at=NOW - timedelta(days=59, hours=23))

    verdict = get_eligibility(db_conn, user_id, now=NOW)

    assert verdict is not None and verdict.reasons == ()


def test_a_suppressed_address_is_matched_case_insensitively(db_conn):
    eligible_id = _user(db_conn)
    user_id = _user(db_conn, email="Bounced.Reader@Example.com")
    _suppress(db_conn, "bounced.reader@example.com")

    verdict = get_eligibility(db_conn, user_id, now=NOW)

    assert verdict is not None and verdict.reasons == ("suppressed",)
    listed = {v.user_id for v in list_eligible_users(db_conn, now=NOW)}
    assert listed == {eligible_id}


def test_a_complaint_suppresses_too(db_conn):
    user_id = _user(db_conn, email="complainer@example.com")
    _suppress(db_conn, "complainer@example.com", reason="complaint")

    verdict = get_eligibility(db_conn, user_id, now=NOW)

    assert verdict is not None and verdict.reasons == ("suppressed",)


def test_reasons_list_every_failing_rule_in_contract_order(db_conn):
    email = "everything-wrong@example.com"
    user_id = _user(
        db_conn,
        email=email,
        email_verified=None,
        daily_updates_enabled=False,
        last_visit_at=None,
        saved_filters=False,
    )
    _suppress(db_conn, email)
    late_id = _user(db_conn, email="late@example.com", last_visit_at=None)
    _suppress(db_conn, "late@example.com")

    verdict = get_eligibility(db_conn, user_id, now=NOW)
    late = get_eligibility(db_conn, late_id, now=NOW)

    assert ELIGIBILITY_REASONS == (
        "daily_updates_off",
        "email_not_verified",
        "no_saved_filters",
        "inactive",
        "suppressed",
    )
    assert verdict is not None and verdict.reasons == ELIGIBILITY_REASONS
    assert verdict.eligible_reason == "daily_updates_off"
    assert late is not None and late.reasons == ("inactive", "suppressed")
    assert late.eligible_reason == "inactive"


def test_an_unknown_user_has_no_verdict(db_conn):
    assert get_eligibility(db_conn, "no-such-user", now=NOW) is None
    assert preview_user_digest(db_conn, "no-such-user", now=NOW) is None


# --- eligibility: verified email (§4) -----------------------------------------


@pytest.mark.parametrize(
    ("auth0_id", "email_verified", "verified"),
    [
        ("google|1234567890", None, True),  # One Tap: Google verifies
        ("google-oauth2|1234567890", None, True),  # Auth0's Google connection
        ("google|1234567890", False, True),
        ("auth0|abcdef123456", None, False),  # not seen yet: not verified
        ("auth0|abcdef123456", False, False),
        ("auth0|abcdef123456", True, True),
        ("google-apps|1234567890", None, False),  # a lookalike prefix
        ("github|1234567890", True, True),
    ],
)
def test_verified_email_rule(db_conn, auth0_id, email_verified, verified):
    user_id = _user(db_conn, auth0_id=auth0_id, email_verified=email_verified)

    verdict = get_eligibility(db_conn, user_id, now=NOW)

    assert verdict is not None
    assert verdict.verified is verified
    assert verdict.reasons == (() if verified else ("email_not_verified",))
    listed = {v.user_id for v in list_eligible_users(db_conn, now=NOW)}
    assert (user_id in listed) is verified


# --- eligibility: who is listed --------------------------------------------


def test_everyone_who_meets_the_rules_is_listed(db_conn):
    first = _user(db_conn, email="first@example.com")
    second = _user(db_conn, email="second@example.com", auth0_id="google|42")
    _user(db_conn, email="off@example.com", daily_updates_enabled=False)

    listed = {v.user_id for v in list_eligible_users(db_conn, now=NOW)}

    assert listed == {first, second}


def test_a_reader_who_is_not_a_test_recipient_is_listed(db_conn, monkeypatch):
    # EMAIL_DIGEST_TEST_RECIPIENTS only gates the owner's prod CLI now; the
    # daily run's list ignores it.
    monkeypatch.setattr(settings, "email_digest_test_recipients", "owner@example.com")
    stranger = _user(db_conn, email="stranger@example.com")

    listed = [v.user_id for v in list_eligible_users(db_conn, now=NOW)]
    verdict = get_eligibility(db_conn, stranger, now=NOW)

    assert listed == [stranger]
    assert verdict is not None
    assert verdict.reasons == ()
    assert verdict.eligible is True


# --- candidates: the window ---------------------------------------------------


def test_the_window_is_on_created_at_not_first_seen_at(db_conn, seed_taxonomy):
    user_id = _user(db_conn)
    # New to us, but the board dated it a month ago: IN.
    _job(
        db_conn,
        "new-row-old-date",
        created_at=NOW - timedelta(hours=2),
        first_seen_at=NOW - timedelta(days=30),
    )
    # Board says "posted an hour ago", but we stored it two days ago: OUT.
    _job(
        db_conn,
        "old-row-new-date",
        created_at=NOW - timedelta(days=2),
        first_seen_at=NOW - timedelta(hours=1),
    )
    # Stamped a little before the window opened, inside the overlap that
    # covers a scrape's stamp-to-commit lag: IN.
    _job(
        db_conn,
        "inside-the-overlap",
        created_at=NOW - DEFAULT_WINDOW - WINDOW_OVERLAP + timedelta(minutes=1),
    )
    # Exactly on the overlap's edge: the window is strictly after it.
    _job(db_conn, "on-the-boundary", created_at=NOW - DEFAULT_WINDOW - WINDOW_OVERLAP)

    result = _candidates(db_conn, user_id, window_start=NOW - DEFAULT_WINDOW)

    assert sorted(_ids(result.jobs)) == ["inside-the-overlap", "new-row-old-date"]
    assert result.matched_count == 2
    # The email still names the window itself, not the overlap.
    assert result.window_start == NOW - DEFAULT_WINDOW


def test_a_window_end_bounds_the_jobs_and_the_counts(db_conn, seed_taxonomy):
    # A window that closed six hours ago (a simulated 5pm that has passed).
    user_id = _user(db_conn)
    end = NOW - timedelta(hours=6)
    _job(db_conn, "inside", created_at=end - timedelta(hours=1))
    # The real run at 5pm sees every job stamped up to that moment: IN.
    _job(db_conn, "on-the-end", created_at=end)
    _job(db_conn, "after-the-end", created_at=end + timedelta(seconds=1))
    _job(db_conn, "after-and-unsure", created_at=end + timedelta(hours=1), classify_confidence=0.5)

    bounded = _candidates(
        db_conn,
        user_id,
        window_start=end - DEFAULT_WINDOW,
        window_end=end,
        include_matched=True,
    )

    assert sorted(_ids(bounded.jobs)) == ["inside", "on-the-end"]
    assert sorted(_ids(bounded.matched)) == ["inside", "on-the-end"]
    assert (bounded.matched_count, bounded.cleared_count) == (2, 2)
    assert bounded.dropped_by_confidence == 0

    # Without an end (the daily run: it selects at 5pm, so now is its end).
    unbounded = _candidates(db_conn, user_id, window_start=end - DEFAULT_WINDOW)

    assert sorted(_ids(unbounded.jobs)) == ["after-the-end", "inside", "on-the-end"]
    assert (unbounded.matched_count, unbounded.cleared_count) == (4, 3)


def test_window_starts_24h_back_without_a_delivered_digest(db_conn):
    user_id = _user(db_conn)

    assert digest_window_start(db_conn, user_id, now=NOW) == NOW - timedelta(hours=24)


def test_window_starts_at_the_last_delivered_real_digest(db_conn):
    user_id = _user(db_conn)
    other_id = _user(db_conn)
    sent_at = NOW - timedelta(days=3)
    _send(db_conn, user_id, [], sent_at=sent_at - timedelta(days=1), status="delivered")
    _send(db_conn, user_id, [], sent_at=sent_at, status="sent")
    # None of these move it: a failed send, an admin test send, a bounce
    # (suppressed anyway), and somebody else's digest.
    _send(db_conn, user_id, [], sent_at=sent_at + timedelta(days=1), status="failed")
    _send(db_conn, user_id, [], sent_at=sent_at + timedelta(days=2), test_mode=True)
    _send(db_conn, user_id, [], sent_at=sent_at + timedelta(days=2), status="bounced")
    _send(db_conn, other_id, [], sent_at=NOW - timedelta(hours=1))

    assert digest_window_start(db_conn, user_id, now=NOW) == sent_at


# --- candidates: never resend -------------------------------------------------


def test_a_job_an_earlier_digest_sent_is_never_sent_again(db_conn, seed_taxonomy):
    user_id = _user(db_conn)
    other_id = _user(db_conn)
    for job_id in ("in-sent", "in-bounced", "in-failed", "in-test", "theirs", "fresh"):
        _job(db_conn, job_id)
    # One real send per day (the partial unique index), so each on its own day.
    _send(db_conn, user_id, ["in-sent"], sent_at=NOW - timedelta(days=2))
    # A bounced digest still went out: its jobs count as sent.
    _send(db_conn, user_id, ["in-bounced"], sent_at=NOW - timedelta(days=3), status="bounced")
    # A failed send never reached them, and an admin test send is not a digest.
    _send(db_conn, user_id, ["in-failed"], sent_at=NOW - timedelta(days=4), status="failed")
    _send(db_conn, user_id, ["in-test"], sent_at=NOW - timedelta(days=2), test_mode=True)
    # Somebody else's digest says nothing about this user.
    _send(db_conn, other_id, ["theirs"], sent_at=NOW - timedelta(days=2))

    result = _candidates(db_conn, user_id)

    assert sorted(_ids(result.jobs)) == ["fresh", "in-failed", "in-test", "theirs"]
    assert result.matched_count == 4


# --- candidates: the confidence bar -------------------------------------------


def test_the_confidence_bar_keeps_only_confident_labels(db_conn, seed_taxonomy):
    user_id = _user(db_conn)
    _job(db_conn, "confident", classify_confidence=0.95, created_at=NOW - timedelta(minutes=10))
    _job(db_conn, "exactly-the-bar", classify_confidence=0.9, created_at=NOW - timedelta(minutes=20))
    _job(db_conn, "unsure", classify_confidence=0.89, created_at=NOW - timedelta(minutes=30))
    _job(db_conn, "no-confidence", classify_confidence=None, created_at=NOW - timedelta(minutes=40))
    _job(db_conn, "never-enriched", enriched=False, created_at=NOW - timedelta(minutes=50))

    result = _candidates(db_conn, user_id, include_matched=True)

    assert _ids(result.jobs) == ["confident", "exactly-the-bar"]
    assert result.matched_count == 5
    assert result.cleared_count == 2
    assert result.dropped_by_confidence == 3
    assert [(j.job_id, j.clears_bar) for j in result.matched] == [
        ("confident", True),
        ("exactly-the-bar", True),
        ("unsure", False),
        ("no-confidence", False),
        ("never-enriched", False),
    ]


def test_a_subcategory_filter_also_needs_a_confident_subcategory(db_conn, seed_taxonomy):
    user_id = _user(db_conn)
    common = {"subcategories": ["backend"], "classify_confidence": 0.95}
    _job(db_conn, "sure-backend", subcategory_confidence=0.95, **common)
    _job(db_conn, "rule-backend", subcategory_confidence=None, **common)
    _job(db_conn, "unsure-backend", subcategory_confidence=0.5, **common)
    search = replace(
        _no_filters(), categories=["software_engineering"], subcategories=["backend"]
    )

    with_filter = _candidates(db_conn, user_id, search)
    without_filter = _candidates(db_conn, user_id)

    assert sorted(_ids(with_filter.jobs)) == ["rule-backend", "sure-backend"]
    assert with_filter.dropped_by_confidence == 1
    # Without a subcategory filter the job did not match on that label.
    assert sorted(_ids(without_filter.jobs)) == [
        "rule-backend", "sure-backend", "unsure-backend",
    ]


def test_the_subcategory_has_its_own_lower_bar(db_conn, seed_taxonomy):
    """Category and level need 0.9; the subcategory needs 0.6 (D2, 2026-12-25)."""
    user_id = _user(db_conn)
    backend = {"subcategories": ["backend"]}
    _job(db_conn, "exactly-the-bar", classify_confidence=0.9, subcategory_confidence=0.6, **backend)
    _job(db_conn, "just-under", classify_confidence=0.99, subcategory_confidence=0.59, **backend)
    _job(db_conn, "unsure-level", classify_confidence=0.89, subcategory_confidence=0.99, **backend)
    _job(db_conn, "rule-backend", classify_confidence=0.95, subcategory_confidence=None, **backend)
    search = replace(
        _no_filters(), categories=["software_engineering"], subcategories=["backend"]
    )

    result = _candidates(db_conn, user_id, search, include_matched=True)

    assert {j.job_id: j.clears_bar for j in result.matched} == {
        "exactly-the-bar": True,
        "just-under": False,
        "unsure-level": False,
        "rule-backend": True,
    }
    assert sorted(_ids(result.jobs)) == ["exactly-the-bar", "rule-backend"]
    assert (result.min_confidence, result.min_subcategory_confidence) == (0.9, 0.6)

    # Without a subcategory filter only the category / level bar applies.
    unfiltered = _candidates(db_conn, user_id)
    assert sorted(_ids(unfiltered.jobs)) == ["exactly-the-bar", "just-under", "rule-backend"]


def test_a_match_through_the_second_subcategory_is_listed(db_conn, seed_taxonomy):
    """The 0.65 is backend's; the match is on ai_engineering (D2, 2026-12-25)."""
    user_id = _user(db_conn)
    _job(
        db_conn, "two-specialties",
        subcategories=["backend", "ai_engineering"], subcategory_confidence=0.65,
    )
    search = replace(
        _no_filters(),
        categories=["software_engineering"],
        subcategories=["ai_engineering"],
    )

    assert _ids(_candidates(db_conn, user_id, search).jobs) == ["two-specialties"]


def test_a_subcategory_bar_of_0_9_is_the_old_single_bar(db_conn, seed_taxonomy):
    """The way back: EMAIL_DIGEST_MIN_SUBCATEGORY_CONFIDENCE=0.9."""
    user_id = _user(db_conn)
    _job(db_conn, "sure", subcategories=["backend"], subcategory_confidence=0.9)
    _job(db_conn, "less-sure", subcategories=["backend"], subcategory_confidence=0.89)
    search = replace(
        _no_filters(), categories=["software_engineering"], subcategories=["backend"]
    )

    result = _candidates(db_conn, user_id, search, min_subcategory_confidence=0.9)

    assert _ids(result.jobs) == ["sure"]


def test_a_role_that_skips_the_subcategory_filter_skips_its_confidence(
    db_conn, seed_taxonomy
):
    """Product Manager + Backend: PM rows pass the subcategory dimension by
    category, so their subcategory confidence is not a label they matched on."""
    user_id = _user(db_conn)
    _job(db_conn, "pm", category="product_manager", subcategories=["growth_pm"],
         subcategory_confidence=0.2)
    _job(db_conn, "unsure-backend", subcategories=["backend"], subcategory_confidence=0.2)
    _job(db_conn, "sure-backend", subcategories=["backend"], subcategory_confidence=0.99)
    search = replace(
        _no_filters(),
        categories=["product_manager", "software_engineering"],
        subcategories=["backend"],
    )

    result = _candidates(db_conn, user_id, search)

    assert sorted(_ids(result.jobs)) == ["pm", "sure-backend"]
    assert result.matched_count == 3


def test_a_non_swe_subcategory_needs_a_confident_subcategory_too(db_conn, seed_taxonomy):
    """Every category has specialties now. Business Ops + Sales narrows Business
    Ops to Sales jobs, so a Sales label is what those jobs matched on and the
    bar checks it. Adding Software Engineering keeps that category whole: its
    rows match by category and skip the subcategory confidence."""
    user_id = _user(db_conn)
    sales = {"category": "business_ops", "subcategories": ["sales"]}
    _job(db_conn, "sure-sales", subcategory_confidence=0.95, **sales)
    _job(db_conn, "rule-sales", subcategory_confidence=None, **sales)
    _job(db_conn, "unsure-sales", subcategory_confidence=0.3, **sales)
    _job(db_conn, "swe", subcategories=["backend"], subcategory_confidence=0.3)

    only_sales = _candidates(
        db_conn,
        user_id,
        replace(_no_filters(), categories=["business_ops"], subcategories=["sales"]),
        include_matched=True,
    )
    with_swe = _candidates(
        db_conn,
        user_id,
        replace(
            _no_filters(),
            categories=["software_engineering", "business_ops"],
            subcategories=["sales"],
        ),
    )

    assert sorted(_ids(only_sales.jobs)) == ["rule-sales", "sure-sales"]
    assert only_sales.matched_count == 3
    assert only_sales.dropped_by_confidence == 1
    assert {j.job_id: j.clears_bar for j in only_sales.matched} == {
        "sure-sales": True,
        "rule-sales": True,
        "unsure-sales": False,
    }
    assert sorted(_ids(with_swe.jobs)) == ["rule-sales", "sure-sales", "swe"]
    assert with_swe.matched_count == 4


def test_jobs_come_newest_first_and_limit_caps_the_list_not_the_counts(
    db_conn, seed_taxonomy
):
    user_id = _user(db_conn)
    for minutes in range(5):
        _job(db_conn, f"job-{minutes}", created_at=NOW - timedelta(minutes=minutes + 1))
    # Same posted date: the keyset tiebreak (source_id DESC, id DESC) decides.
    _job(db_conn, "tie-a", created_at=NOW - timedelta(hours=3))
    _job(db_conn, "tie-b", created_at=NOW - timedelta(hours=3))
    _job(db_conn, "below-bar", classify_confidence=0.1)

    result = _candidates(db_conn, user_id, limit=3, include_matched=True)
    everything = _candidates(db_conn, user_id, limit=100)

    assert _ids(result.jobs) == ["job-0", "job-1", "job-2"]
    assert len(result.matched) == 3
    assert result.cleared_count == 7
    assert result.matched_count == 8
    assert _ids(everything.jobs)[-2:] == ["tie-b", "tie-a"]


def test_a_job_carries_what_the_email_shows(db_conn, seed_taxonomy):
    user_id = _user(db_conn)
    _company(db_conn, "acme", display_name="Acme Corp")
    _company(db_conn, "u-renamed0001", visibility="user", display_name="boards.example",
             user_display_name="My Startup")
    _own(db_conn, user_id, "u-renamed0001")
    posted = NOW - timedelta(days=3)
    _job(db_conn, "public-job", title="Backend Engineer, Payments", first_seen_at=posted,
         subcategories=["backend"], subcategory_confidence=0.97,
         created_at=NOW - timedelta(hours=1))
    _job(db_conn, "custom-job", company="u-renamed0001",
         source_id=custom("u-renamed0001"), created_at=NOW - timedelta(hours=2))
    search = build_user_search_filters(db_conn, user_id)

    result = _candidates(db_conn, user_id, search)

    by_id = {job.job_id: job for job in result.jobs}
    assert set(by_id) == {"public-job", "custom-job"}
    public, own = by_id["public-job"], by_id["custom-job"]
    assert public.job_id == "public-job"
    assert public.source_id == "greenhouse_api"
    assert public.title == "Backend Engineer, Payments"
    assert public.company_id == "acme"
    assert public.company_name == "Acme Corp"
    assert public.location == "Mountain View, CA"
    assert public.url == "https://jobs.example.com/public-job"
    assert public.posted_at == posted
    assert public.created_at == NOW - timedelta(hours=1)
    assert (public.category, public.level) == ("software_engineering", "mid")
    assert public.subcategories == ["backend"]
    assert (public.classify_confidence, public.subcategory_confidence) == (0.95, 0.97)
    assert public.clears_bar is True
    # The owner's own label for a renamed custom board, as the site shows it.
    assert own.company_name == "My Startup"


def test_select_rejects_a_zero_limit(db_conn):
    user_id = _user(db_conn)
    with pytest.raises(ValueError):
        _candidates(db_conn, user_id, limit=0)


# --- the user's search --------------------------------------------------------


def test_the_search_is_built_from_saved_filters_like_the_recent_page(db_conn):
    user_id = _user(db_conn, saved_filters=False)
    _company(db_conn, "zeta")
    _company(db_conn, "acme")
    _company(db_conn, "u-mine000001", visibility="user")
    _own(db_conn, user_id, "u-mine000001")
    set_enabled_companies(db_conn, user_id, ["zeta", "acme"])
    keyword_list = create_keyword_list(
        db_conn,
        user_id,
        name="Mine",
        tags=[
            {"text": "platform", "mode": "include"},
            {"text": "backend", "mode": "include"},
            {"text": "intern", "mode": "exclude"},
        ],
    )
    _save_filters(
        db_conn,
        user_id,
        locations=["Seattle, WA, US", "Austin, TX, US"],
        category=["software_engineering"],
        level=["senior", "mid", "mid"],
        subcategory=["backend"],
        company_category=["big_tech"],
        keyword_list_id=keyword_list["id"],
    )

    with_custom = build_user_search_filters(
        db_conn, user_id, config=Settings(_env_file=None, custom_company_sources_enabled=True)
    )
    without_custom = build_user_search_filters(
        db_conn, user_id, config=Settings(_env_file=None, custom_company_sources_enabled=False)
    )

    assert with_custom == UserSearchFilters(
        categories=["software_engineering"],
        subcategories=["backend"],
        levels=["mid", "senior"],
        companies=["acme", "u-mine000001", "zeta"],
        company_categories=["big_tech"],
        locations=["Austin, TX, US", "Seattle, WA, US"],
        include=["backend", "platform"],
        exclude=["intern"],
        owned_source_ids=[custom("u-mine000001")],
    )
    # The page cannot list the custom boards while the feature is off; the
    # private-board scope still comes from the user, as on the endpoint.
    assert without_custom.companies == ["acme", "zeta"]
    assert without_custom.owned_source_ids == [custom("u-mine000001")]


def test_following_every_company_sends_no_company_list(db_conn):
    """No stored rows means "all companies": the user's own boards must not
    turn that into an explicit list of just them."""
    user_id = _user(db_conn)
    _company(db_conn, "u-mine000002", visibility="user")
    _own(db_conn, user_id, "u-mine000002")

    search = build_user_search_filters(
        db_conn, user_id, config=Settings(_env_file=None, custom_company_sources_enabled=True)
    )

    assert search.companies is None
    assert search.owned_source_ids == [custom("u-mine000002")]


def test_the_builtin_keyword_list_and_a_missing_list(db_conn):
    builtin_user = _user(db_conn, saved_filters=False)
    _save_filters(db_conn, builtin_user, keyword_list_id=BUILTIN_SWE_LIST_ID)
    no_list_user = _user(db_conn)

    builtin = build_user_search_filters(db_conn, builtin_user)
    none = build_user_search_filters(db_conn, no_list_user)

    assert builtin.include == sorted(
        ["software engineer", "developer", "engineer", "data engineer", "backend", "frontend"]
    )
    assert builtin.exclude is None
    assert none == _no_filters()


# --- dry-run preview ----------------------------------------------------------


def test_preview_shows_the_verdict_the_jobs_before_and_after_the_bar(db_conn, seed_taxonomy):
    user_id = _user(db_conn, daily_updates_enabled=False)
    _job(db_conn, "a", created_at=NOW - timedelta(hours=1))
    _job(db_conn, "b", created_at=NOW - timedelta(hours=2))
    _job(db_conn, "low", classify_confidence=0.3, created_at=NOW - timedelta(hours=3))
    _job(db_conn, "too-old", created_at=NOW - timedelta(days=2))
    config = Settings(_env_file=None, email_digest_max_jobs=10)

    preview = preview_user_digest(db_conn, user_id, now=NOW, config=config)

    assert preview is not None
    assert preview.verdict.reasons == ("daily_updates_off",)
    assert preview.would_send is False  # enough jobs, but they turned it off
    assert preview.candidates.window_start == NOW - DEFAULT_WINDOW
    assert _ids(preview.candidates.jobs) == ["a", "b"]
    assert _ids(preview.candidates.matched) == ["a", "b", "low"]
    assert preview.candidates.dropped_by_confidence == 1
    assert preview.min_jobs == 1


def test_preview_applies_both_configured_bars(db_conn, seed_taxonomy):
    user_id = _user(db_conn, saved_filters=False)
    _save_filters(
        db_conn, user_id, category=["software_engineering"], subcategory=["backend"]
    )
    _job(db_conn, "sc-70", subcategories=["backend"], subcategory_confidence=0.7)

    def cleared(**overrides: Any) -> list[str]:
        config = Settings(_env_file=None, **overrides)
        preview = preview_user_digest(db_conn, user_id, now=NOW, config=config)
        assert preview is not None
        return _ids(preview.candidates.jobs)

    assert cleared(email_digest_min_subcategory_confidence=0.6) == ["sc-70"]
    assert cleared(email_digest_min_subcategory_confidence=0.9) == []


def test_preview_would_send_with_one_job(db_conn, seed_taxonomy):
    user_id = _user(db_conn, email="reader@example.com")

    none = preview_user_digest(db_conn, user_id, now=NOW, config=CONFIG)
    _job(db_conn, "only-one", created_at=NOW - timedelta(hours=1))
    one = preview_user_digest(db_conn, user_id, now=NOW, config=CONFIG)

    assert none is not None and none.would_send is False
    assert one is not None and one.would_send is True


def test_preview_writes_nothing(db_conn, seed_taxonomy):
    user_id = _user(db_conn)
    _job(db_conn, "a")
    _job(db_conn, "b")

    preview_user_digest(db_conn, user_id, now=NOW)
    db_conn.commit()

    with db_conn.cursor() as cur:
        for table in ("email_digest_runs", "email_digest_sends", "email_digest_send_jobs"):
            cur.execute(sql.SQL("SELECT count(*) AS n FROM {}").format(sql.Identifier(table)))
            assert cur.fetchone()["n"] == 0, table


# --- THE PARITY TEST: digest candidates == GET /api/jobs/search ---------------

_SF = "San Francisco, CA, US"
_AUSTIN = "Austin, TX, US"


def _seed_parity_world(conn) -> dict[str, Any]:
    """A corpus with one row per way the Recent page's filters can say no.

    Every decoy is one field away from matching, so a filter dimension the
    digest forgot (or applied differently) changes the result.
    """
    user_id = _user(conn, saved_filters=False, email="parity@example.com")
    rival_id = _user(conn, email="rival@example.com")

    for company_id in ("acme", "globex", "initech", "hooli"):
        _company(conn, company_id)
    _company(conn, "defunct", enabled=False)
    _company(conn, "u-parity0001", visibility="user")
    _company(conn, "u-rival00001", visibility="user")
    _own(conn, user_id, "u-parity0001")
    _own(conn, rival_id, "u-rival00001")
    categories: list[CompanyCategoryDef] = [
        {
            "slug": "big_tech",
            "label": "Big Tech",
            "definition": "Members of big_tech.",
            "company_ids": ["acme", "globex", "hooli", "defunct"],
        },
    ]
    seed_company_categories(conn, categories)
    set_enabled_companies(conn, user_id, ["acme", "globex", "initech", "defunct"])

    sf = _insert_location(
        conn, canonical_name=_SF, kind="city", city="San Francisco", region="CA",
        country="US",
    )
    austin = _insert_location(
        conn, canonical_name=_AUSTIN, kind="city", city="Austin", region="TX",
        country="US",
    )
    keyword_list = create_keyword_list(
        conn,
        user_id,
        name="Parity",
        tags=[
            {"text": "engineer", "mode": "include"},
            {"text": "platform", "mode": "include"},
            {"text": "intern", "mode": "exclude"},
        ],
    )

    minutes = iter(range(1, 1000))

    def job(job_id: str, **kw: Any) -> None:
        kw.setdefault("location_ids", (sf,))
        kw.setdefault("subcategories", ["backend"])
        kw.setdefault("created_at", NOW - timedelta(minutes=next(minutes)))
        # Confidence is irrelevant here (the bar is neutralised), so make some
        # rows low to prove the comparison is BEFORE the bar.
        kw.setdefault("classify_confidence", 0.4)
        _job(conn, job_id, **kw)

    # Matches every dimension.
    job("match-backend", company="acme", title="Backend Software Engineer")
    # new_grad under entry, full_stack under backend: both expansions.
    job("match-fullstack-newgrad", company="globex", level="new_grad",
        subcategories=["full_stack"], title="Full Stack Engineer", classify_confidence=0.99)
    # A Product Manager row skips the subcategory filter; "Platform" is an
    # include term.
    job("match-pm", company="acme", category="product_manager", subcategories=None,
        title="Product Manager, Platform")
    # The user's own board (visible to them; in no company category).
    job("own-board", company="u-parity0001", source_id=custom("u-parity0001"))
    # Decoys.
    job("x-level", company="acme", level="senior")
    job("x-subcategory", company="acme", subcategories=["frontend"])
    job("x-location", company="acme", location_ids=(austin,))
    job("x-exclude", company="acme", title="Backend Engineer Intern")
    job("x-include", company="acme", title="Backend Developer")
    job("x-category", company="acme", category="data_scientist", subcategories=None,
        title="Data Engineer")
    job("x-company-category", company="initech")
    job("x-unfollowed", company="hooli")
    job("x-hidden-company", company="defunct")
    job("x-closed", company="acme", status="CLOSED")
    job("x-rival-board", company="u-rival00001", source_id=custom("u-rival00001"))
    job("x-unlabelled", company="acme", category=None, level=None, subcategories=None)

    return {"user_id": user_id, "keyword_list_id": keyword_list["id"]}


# Each scenario: the saved filters, and the expected ids (the oracle the parity
# check alone could not give: both sides agreeing on the wrong set).
_SCENARIOS: dict[str, dict[str, Any]] = {
    "every dimension": {
        "saved": {
            "category": ["software_engineering", "product_manager"],
            "level": ["mid", "entry"],
            "subcategory": ["backend"],
            "locations": [_SF],
            "company_category": ["big_tech"],
            "keywords": True,
        },
        "custom_flag": True,
        "expected": {"match-backend", "match-fullstack-newgrad", "match-pm"},
    },
    "no company type, so the own board shows": {
        "saved": {
            "category": ["software_engineering", "product_manager"],
            "level": ["mid", "entry"],
            "subcategory": ["backend"],
            "locations": [_SF],
            "keywords": True,
        },
        "custom_flag": True,
        "expected": {
            "match-backend", "match-fullstack-newgrad", "match-pm", "own-board",
            "x-company-category",
        },
    },
    "custom boards off: the page cannot add the own board to its list": {
        "saved": {
            "category": ["software_engineering"],
            "level": ["mid"],
            "locations": [_SF],
        },
        "custom_flag": False,
        "expected": {
            "match-backend", "x-subcategory", "x-exclude", "x-include",
            "x-company-category",
        },
    },
}


def _page_request(
    saved: dict[str, Any],
    *,
    keyword_tags: list[dict[str, str]],
    enabled: list[str],
    owned: list[str],
) -> dict[str, Any]:
    """The query the Recent page sends: ``buildSearchJobsArgs`` +
    ``buildSearchJobsQuery`` (searchJobsArgs.ts), written out by hand."""

    def normalize(values: list[str] | None) -> list[str] | None:
        return sorted(set(values)) if values else None

    stored = normalize(enabled)
    companies = normalize([*stored, *owned]) if stored and owned else stored
    params: dict[str, Any] = {
        "since": EPOCH_ISO,
        "limit": 500,
        "company": companies,
        "category": normalize(saved.get("category")),
        "subcategory": normalize(saved.get("subcategory")),
        "level": normalize(saved.get("level")),
        "company_category": normalize(saved.get("company_category")),
        "location": normalize(saved.get("locations")),
        "include": normalize([t["text"] for t in keyword_tags if t["mode"] == "include"]),
        "exclude": normalize([t["text"] for t in keyword_tags if t["mode"] == "exclude"]),
    }
    return {key: value for key, value in params.items() if value is not None}


def _endpoint_ids(client, email: str, params: dict[str, Any]) -> list[str]:
    """Walk every page of ``GET /api/jobs/search`` signed in as ``email``."""
    client.app.dependency_overrides[get_optional_user_lenient] = lambda: {
        "sub": f"auth0|{email}", "email": email,
        "given_name": "P", "family_name": "T", "picture": None,
    }
    try:
        ids: list[str] = []
        cursor = None
        while True:
            page_params = dict(params, **({"cursor": cursor} if cursor else {}))
            response = client.get("/api/jobs/search", params=page_params)
            assert response.status_code == 200, response.text
            body = response.json()
            ids.extend(job["id"] for job in body["jobs"])
            cursor = body.get("nextCursor")
            if not cursor:
                return ids
    finally:
        client.app.dependency_overrides.pop(get_optional_user_lenient, None)


@pytest.mark.parametrize("scenario", list(_SCENARIOS))
def test_digest_candidates_equal_what_the_recent_page_shows(
    client, db_conn, seed_taxonomy, scenario
):
    world = _seed_parity_world(db_conn)
    spec = _SCENARIOS[scenario]
    saved = spec["saved"]
    user_id = world["user_id"]
    keyword_tags = (
        [
            {"text": "engineer", "mode": "include"},
            {"text": "platform", "mode": "include"},
            {"text": "intern", "mode": "exclude"},
        ]
        if saved.get("keywords")
        else []
    )
    _save_filters(
        db_conn,
        user_id,
        locations=saved.get("locations"),
        category=saved.get("category"),
        level=saved.get("level"),
        subcategory=saved.get("subcategory"),
        company_category=saved.get("company_category"),
        keyword_list_id=world["keyword_list_id"] if saved.get("keywords") else None,
    )
    config = Settings(_env_file=None, custom_company_sources_enabled=spec["custom_flag"])

    search = build_user_search_filters(db_conn, user_id, config=config)
    digest = select_digest_candidates(
        db_conn, user_id, search,
        window_start=EPOCH, min_confidence=0.9, min_subcategory_confidence=0.6,
        limit=1000, include_matched=True,
    )
    page = _endpoint_ids(
        client,
        "parity@example.com",
        _page_request(
            saved,
            keyword_tags=keyword_tags,
            enabled=["acme", "globex", "initech", "defunct"],
            owned=["u-parity0001"] if spec["custom_flag"] else [],
        ),
    )

    # Same jobs, same order (the Recent page's keyset ordering).
    assert _ids(digest.matched) == page
    assert digest.matched_count == len(page)
    # And it is the right set, not just the same one.
    assert set(page) == spec["expected"]
