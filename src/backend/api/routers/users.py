"""User profile endpoints."""

import logging

import psycopg2
from fastapi import APIRouter, Depends, HTTPException, Response
from psycopg2.extensions import connection as Connection

from ..auth.claims import email_verified_claim
from ..auth.dependencies import TokenClaims, get_current_user
from ..auth.jwt import get_normalized_subject
from ..dependencies import get_db
from ..models import (
    ApplyClickRequest,
    EmailPreferencesResponse,
    EmailPreferencesUpdateRequest,
    EnabledCompaniesResponse,
    EnabledCompaniesUpdateRequest,
    OnboardingRequest,
    OnboardingResponse,
    SavedFiltersResponse,
    UserResponse,
    UserUpdateRequest,
    VisitRequest,
)
from ..services.admin_service import is_admin_by_email
from ..services.email_digest_selection import EligibilityVerdict, get_eligibility
from ..services.posthog_client import capture_user_event
from ..services.user_preferences_service import (
    list_enabled_companies,
    set_enabled_companies,
)
from ..services.user_service import (
    UserRow,
    change_daily_updates,
    complete_onboarding,
    get_or_create_user,
    get_user_by_email,
    record_apply_click,
    record_visit,
    update_user,
)

logger = logging.getLogger(__name__)

router = APIRouter()


def _row_to_user_response(row: UserRow, *, is_admin: bool) -> UserResponse:
    """Map a DB row to the API response model.

    The DB column is ``auth0_id`` (legacy name) but the boundary field is
    ``provider_subject`` — see ``UserResponse`` docstring.

    ``is_admin`` is keyword-only with no default so a caller that forgets to
    compute it gets a TypeError at the helper, not a silent ``False`` that
    demotes an admin in the response.

    ``row`` is the ``UserRow`` TypedDict from ``user_service`` rather than an
    opaque ``dict`` — so a column rename in ``db_models.User`` becomes a
    mypy/pyright error at the per-field reads below instead of a runtime
    ``KeyError`` on the next ``/api/users`` request.
    """
    return UserResponse(
        id=row["id"],
        provider_subject=row["auth0_id"],
        email=row["email"],
        display_name=row["display_name"],
        given_name=row["given_name"],
        family_name=row["family_name"],
        picture_url=row["picture_url"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        is_admin=is_admin,
        onboarding_completed_at=row["onboarding_completed_at"],
    )


@router.get("", response_model=UserResponse)
async def get_current_user_profile(
    conn: Connection = Depends(get_db),
    user: TokenClaims = Depends(get_current_user),
) -> UserResponse:
    """Get or create the authenticated user's profile.

    Catches only ``psycopg2.Error`` around ``get_or_create_user`` —
    ``RuntimeError`` (raised by the service on ambiguous identity) and
    ``HTTPException`` must propagate. The ambiguous-identity raise is
    load-bearing per ``docs/implementations/auth0/REVIEW_AUDIT.md``;
    swallowing it would hide a corrupted identity model.

    ``is_admin_by_email`` is intentionally called OUTSIDE the
    ``psycopg2.Error`` block so a failure surfaces as a 500 (per the
    service's "raise rather than silently deny" contract) instead of
    being demoted to ``isAdmin: false`` in the response.
    """
    auth0_id = get_normalized_subject(user)
    if not auth0_id:
        raise HTTPException(status_code=401, detail="Token missing required 'sub' claim")
    email = user.get("email")
    if not email:
        raise HTTPException(status_code=401, detail="Token missing required 'email' claim")
    try:
        result = get_or_create_user(
            conn,
            auth0_id=auth0_id,
            email=email,
            given_name=user.get("given_name"),
            family_name=user.get("family_name"),
            picture_url=user.get("picture"),
            email_verified=email_verified_claim(user),
        )
    except psycopg2.Error:
        logger.exception("Failed to get/create user profile for sub=%s", auth0_id)
        raise HTTPException(status_code=500, detail="Failed to load user profile")
    is_new_user = result["created_at"] == result["updated_at"]
    if is_new_user:
        capture_user_event("user_signed_up", auth0_id, {"$set": {"email": email}}, None)
    is_admin = is_admin_by_email(conn, email)
    return _row_to_user_response(result, is_admin=is_admin)


@router.post("/visit", status_code=204)
async def record_user_visit(
    body: VisitRequest | None = None,
    conn: Connection = Depends(get_db),
    user: TokenClaims = Depends(get_current_user),
) -> Response:
    """Record one full-page-load visit for the authenticated user.

    The frontend calls this once per full page load / refresh (see the
    ``useRecordVisit`` hook); client-side SPA route navigation does NOT trigger
    it. Upserts the user row first — so a brand-new user's very first load,
    which can race ahead of ``GET /api/users``, is still counted — then
    atomically increments ``visit_count`` and stamps ``last_visit_at``.

    Subject/email resolution mirrors ``get_current_user_profile``. Only
    ``psycopg2.Error`` is caught (→ 500); ``RuntimeError`` from
    ``get_or_create_user`` on ambiguous identity must propagate, as in the GET.

    The body is optional: ``{"sessionId": ...}`` carries the page load's
    PostHog session id, stored on the ``user_visits`` row. After the write the
    visit is mirrored to PostHog as ``user_visited`` (best-effort).
    """
    session_id = body.session_id if body is not None else None
    auth0_id = get_normalized_subject(user)
    if not auth0_id:
        raise HTTPException(status_code=401, detail="Token missing required 'sub' claim")
    email = user.get("email")
    if not email:
        raise HTTPException(status_code=401, detail="Token missing required 'email' claim")
    try:
        result = get_or_create_user(
            conn,
            auth0_id=auth0_id,
            email=email,
            given_name=user.get("given_name"),
            family_name=user.get("family_name"),
            picture_url=user.get("picture"),
            email_verified=email_verified_claim(user),
        )
        record_visit(conn, result["id"], session_id)
    except psycopg2.Error:
        logger.exception("Failed to record visit for sub=%s", auth0_id)
        raise HTTPException(status_code=500, detail="Failed to record visit")
    capture_user_event("user_visited", auth0_id, {}, session_id)
    return Response(status_code=204)


@router.post("/apply-click", status_code=204)
async def record_user_apply_click(
    body: ApplyClickRequest,
    conn: Connection = Depends(get_db),
    user: TokenClaims = Depends(get_current_user),
) -> Response:
    """Log one press of a job card's Apply button by the signed-in user.

    Signed-in only (anonymous clicks are not logged). Writes one
    ``job_apply_clicks`` row, with the job's age computed server-side from
    ``job_listings.first_seen_at``, then mirrors it to PostHog as
    ``job_apply_clicked`` (best-effort). The SPA fires this with
    ``keepalive`` while the job opens in a new tab and ignores the result.

    Subject/email resolution and error handling mirror ``record_user_visit``:
    the user row is upserted first (a first page load can race ahead of
    ``GET /api/users``), only ``psycopg2.Error`` becomes a 500, and a user row
    deleted mid-request is a logged no-op.
    """
    auth0_id = get_normalized_subject(user)
    if not auth0_id:
        raise HTTPException(status_code=401, detail="Token missing required 'sub' claim")
    email = user.get("email")
    if not email:
        raise HTTPException(status_code=401, detail="Token missing required 'email' claim")
    try:
        result = get_or_create_user(
            conn,
            auth0_id=auth0_id,
            email=email,
            given_name=user.get("given_name"),
            family_name=user.get("family_name"),
            picture_url=user.get("picture"),
            email_verified=email_verified_claim(user),
        )
        job_age_seconds = record_apply_click(
            conn,
            result["id"],
            source_id=body.source_id,
            job_id=body.job_id,
            surface=body.surface,
            session_id=body.session_id,
        )
    except psycopg2.Error:
        logger.exception("Failed to record apply click for sub=%s", auth0_id)
        raise HTTPException(status_code=500, detail="Failed to record apply click")
    capture_user_event(
        "job_apply_clicked",
        auth0_id,
        {
            "source_id": body.source_id,
            "job_id": body.job_id,
            "surface": body.surface,
            "job_age_seconds": job_age_seconds,
        },
        body.session_id,
    )
    return Response(status_code=204)


@router.post("/onboarding", response_model=OnboardingResponse)
async def complete_user_onboarding(
    body: OnboardingRequest,
    conn: Connection = Depends(get_db),
    user: TokenClaims = Depends(get_current_user),
) -> OnboardingResponse:
    """Save the first-sign-in answers and stamp the account as onboarded.

    Finish and Skip both end here (``skipped`` tells them apart, and Skip
    keeps the answers already given). The stamp and the five saved-filter
    columns are written in one transaction by ``complete_onboarding``, whose
    ``IS NULL`` guard makes a second call a no-op: it neither re-stamps nor
    replaces the first answers, and it answers with what is stored.

    The user row is upserted first, like ``/visit``, so this never 404s for a
    signed-in caller whose row does not exist yet. Subject/email resolution
    and error handling mirror ``record_user_visit``: only ``psycopg2.Error``
    becomes a 500, and ``RuntimeError`` (ambiguous identity) propagates.

    ``onboarding_completed`` / ``onboarding_skipped`` are mirrored to PostHog
    (best-effort) only by the request that set the stamp, so each account
    counts once.
    """
    auth0_id = get_normalized_subject(user)
    if not auth0_id:
        raise HTTPException(status_code=401, detail="Token missing required 'sub' claim")
    email = user.get("email")
    if not email:
        raise HTTPException(status_code=401, detail="Token missing required 'email' claim")
    try:
        row = get_or_create_user(
            conn,
            auth0_id=auth0_id,
            email=email,
            given_name=user.get("given_name"),
            family_name=user.get("family_name"),
            picture_url=user.get("picture"),
            email_verified=email_verified_claim(user),
        )
        result = complete_onboarding(
            conn,
            row["id"],
            category=body.category,
            subcategory=body.subcategory,
            level=body.level,
            locations=body.locations,
            company_category=body.company_category,
        )
    except psycopg2.Error:
        logger.exception("Failed to complete onboarding for sub=%s", auth0_id)
        raise HTTPException(status_code=500, detail="Failed to save onboarding")
    if result is None:
        raise HTTPException(status_code=404, detail="User not found")
    saved = result["saved_filters"]
    if result["newly_completed"]:
        counts = {
            "category_count": len(saved["category"]),
            "subcategory_count": len(saved["subcategory"]),
            "level_count": len(saved["level"]),
            "location_count": len(saved["locations"]),
            "company_category_count": len(saved["company_category"]),
        }
        if body.skipped:
            capture_user_event(
                "onboarding_skipped",
                auth0_id,
                {"step": body.step, **counts},
                body.session_id,
            )
        else:
            capture_user_event("onboarding_completed", auth0_id, counts, body.session_id)
    return OnboardingResponse(
        onboarding_completed_at=result["completed_at"],
        saved_filters=SavedFiltersResponse.model_validate(saved),
    )


@router.put("", response_model=UserResponse)
async def update_current_user_profile(
    body: UserUpdateRequest,
    conn: Connection = Depends(get_db),
    user: TokenClaims = Depends(get_current_user),
) -> UserResponse:
    """Update the authenticated user's display name.

    Keyed by ``email`` (the stable identifier) rather than ``auth0_id`` — a
    user's ``auth0_id`` can legitimately change when they switch providers,
    while their verified email is stable per row.
    """
    email = user.get("email")
    if not email:
        raise HTTPException(
            status_code=401, detail="Token missing required 'email' claim"
        )
    try:
        result = update_user(conn, email=email, display_name=body.display_name)
    except psycopg2.Error:
        logger.exception("Failed to update user profile for email=%s", email)
        raise HTTPException(status_code=500, detail="Failed to update user profile")
    if result is None:
        # Surface the 404 BEFORE touching ``is_admin_by_email`` so the
        # admin-lookup failure mode isn't conflated with "no row" and so
        # the previous dead ``is_admin = False`` branch is removed.
        raise HTTPException(status_code=404, detail="User not found")
    # ``is_admin_by_email`` deliberately raises rather than silently
    # returning False on a driver error; let that propagate as 500 instead
    # of being caught above.
    is_admin = is_admin_by_email(conn, email)
    return _row_to_user_response(result, is_admin=is_admin)


@router.get("/enabled-companies", response_model=EnabledCompaniesResponse)
async def get_enabled_companies(
    conn: Connection = Depends(get_db),
    user: TokenClaims = Depends(get_current_user),
) -> EnabledCompaniesResponse:
    """Return the company IDs the authenticated user has enabled."""
    email = user.get("email")
    if not email:
        raise HTTPException(
            status_code=401, detail="Token missing required 'email' claim"
        )
    row = get_user_by_email(conn, email)
    if row is None:
        return EnabledCompaniesResponse(company_ids=[])
    try:
        ids = list_enabled_companies(conn, row["id"])
    except psycopg2.Error:
        logger.exception("Failed to list enabled companies for user=%s", row["id"])
        raise HTTPException(
            status_code=500, detail="Failed to load enabled companies"
        )
    return EnabledCompaniesResponse(
        company_ids=ids,
        auto_enroll_new_companies=row["auto_enroll_new_companies"],
    )


@router.put("/enabled-companies", response_model=EnabledCompaniesResponse)
async def update_enabled_companies(
    body: EnabledCompaniesUpdateRequest,
    conn: Connection = Depends(get_db),
    user: TokenClaims = Depends(get_current_user),
) -> EnabledCompaniesResponse:
    """Replace the authenticated user's enabled-companies set."""
    email = user.get("email")
    if not email:
        raise HTTPException(
            status_code=401, detail="Token missing required 'email' claim"
        )
    row = get_user_by_email(conn, email)
    if row is None:
        raise HTTPException(status_code=404, detail="User not found")
    try:
        saved = set_enabled_companies(
            conn,
            row["id"],
            body.company_ids,
            body.auto_enroll_new_companies,
        )
    except psycopg2.Error:
        logger.exception("Failed to save enabled companies for user=%s", row["id"])
        raise HTTPException(
            status_code=500, detail="Failed to save enabled companies"
        )
    return EnabledCompaniesResponse(
        company_ids=saved,
        auto_enroll_new_companies=body.auto_enroll_new_companies,
    )


# --- Daily email digest setting (PLAN §8, D8) --------------------------------
#
# The Recent Jobs "Daily job updates" switch. Keyed by the token's email claim
# like ``PUT /api/users`` and ``/enabled-companies``. Neither route creates the
# caller's row: GET /api/users does that on every page load, and a settings read
# that upserted would race it and steal its ``user_signed_up`` event.


def _email_preferences_response(verdict: EligibilityVerdict) -> EmailPreferencesResponse:
    return EmailPreferencesResponse(
        daily_updates_enabled=verdict.daily_updates_enabled,
        verified=verdict.verified,
        eligible_reason=verdict.eligible_reason,
        available=verdict.may_send,
    )


def _token_email(user: TokenClaims) -> str:
    email = user.get("email")
    if not email:
        raise HTTPException(status_code=401, detail="Token missing required 'email' claim")
    return email


@router.get("/email-preferences", response_model=EmailPreferencesResponse)
def get_email_preferences(
    conn: Connection = Depends(get_db),
    user: TokenClaims = Depends(get_current_user),
) -> EmailPreferencesResponse:
    """The caller's daily-digest setting and the first D1 rule they fail.

    ``eligibleReason`` comes from the same rules the 5pm run applies
    (``email_digest_selection.get_eligibility``), so the switch can never say
    "you're set" to someone the run skips, flag gate and job counts aside.
    Reads only. 404 when the caller has no ``users`` row yet.
    """
    email = _token_email(user)
    try:
        row = get_user_by_email(conn, email)
        verdict = get_eligibility(conn, row["id"]) if row is not None else None
    except psycopg2.Error:
        logger.exception("Failed to load email preferences")
        raise HTTPException(status_code=500, detail="Failed to load email preferences")
    finally:
        conn.rollback()
    if verdict is None:
        raise HTTPException(status_code=404, detail="User not found")
    return _email_preferences_response(verdict)


@router.put("/email-preferences", response_model=EmailPreferencesResponse)
def update_email_preferences(
    body: EmailPreferencesUpdateRequest,
    conn: Connection = Depends(get_db),
    user: TokenClaims = Depends(get_current_user),
) -> EmailPreferencesResponse:
    """Turn the caller's daily digest on or off; answers like the GET.

    The same setting the email's unsubscribe link turns off, so ``true``
    re-subscribes. Idempotent. 404 when the caller has no ``users`` row.

    A write that actually flips the value is mirrored to PostHog as
    ``email_unsubscribed`` / ``email_resubscribed`` with ``source: "toggle"``
    (best-effort, like the other events here); saving the same value captures
    nothing. ``distinct_id`` is the token's subject, as for the other events in
    this router. The write and the event are ``user_service.change_daily_updates``,
    the path the owner's resubscribe CLI shares.
    """
    email = _token_email(user)
    verdict: EligibilityVerdict | None = None
    try:
        row = get_user_by_email(conn, email)
        if row is not None:
            # Captures the event once the write has committed, so it is
            # mirrored even if the read below fails.
            outcome = change_daily_updates(
                conn,
                row["id"],
                body.daily_updates_enabled,
                distinct_id=get_normalized_subject(user) or row["auth0_id"],
                source="toggle",
            )
            if outcome != "no_user":
                verdict = get_eligibility(conn, row["id"])
    except psycopg2.Error:
        logger.exception("Failed to save email preferences")
        raise HTTPException(status_code=500, detail="Failed to save email preferences")
    finally:
        # The write committed inside change_daily_updates; this only ends the
        # read transaction (or the aborted one after an error).
        conn.rollback()
    if verdict is None:
        raise HTTPException(status_code=404, detail="User not found")
    return _email_preferences_response(verdict)
