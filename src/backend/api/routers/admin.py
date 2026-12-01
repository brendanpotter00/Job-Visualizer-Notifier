"""Admin-only API endpoints — platform oversight surface."""

import asyncio
import logging
from datetime import datetime, timezone
from urllib.parse import unquote

import psycopg2
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Response
from procrastinate import exceptions as procrastinate_exceptions
from psycopg2.extensions import connection as Connection

from ..auth.dependencies import TokenClaims, require_admin
from ..config import settings
from ..dependencies import get_db
from ..models import (
    AdminAliasListResponse,
    AdminAliasOriginal,
    AdminAliasOriginalsResponse,
    AdminAliasOverrideRequest,
    AdminAliasResponse,
    AdminFeedbackListResponse,
    AdminLocationHealthResponse,
    AdminLocationIntegrityCheck,
    AdminLocationIntegrityResponse,
    AdminLocationResponse,
    AdminLocationReverseListResponse,
    AdminLocationReverseRow,
    AdminNormalizeJobResponse,
    AdminProblemJob,
    AdminProblemJobsResponse,
    AdminReNormalizeAllResponse,
    AdminReverseLocation,
    AdminCustomCompaniesResponse,
    AdminCustomCompaniesSummary,
    AdminCustomCompanyAttemptRow,
    AdminCustomCompanyAttemptsResponse,
    AdminCustomCompanyRow,
    AdminCustomCompanyUserRow,
    AdminEmailDigestFilters,
    AdminEmailDigestJob,
    AdminEmailDigestPreviewResponse,
    AdminEmailDigestRunResponse,
    AdminEmailDigestSendTestResponse,
    AdminEmailDigestStatsDay,
    AdminEmailDigestStatsResponse,
    AdminEmailDigestStatsTotals,
    AdminEmailDigestTopUser,
    AdminUserRow,
    AdminUsersListResponse,
    AdminEnrichmentCorrectionRequest,
    AdminEnrichmentCorrectionResponse,
    AdminEnrichmentHealthResponse,
    AdminEnrichmentNeedsHumanResponse,
    AdminEnrichmentNeedsHumanRow,
    AdminEnrichmentRecentResponse,
    AdminEnrichmentRecentRow,
    AdminEnrichmentTickRow,
    AdminEnrichmentTicksResponse,
    AdminUserVisitsResponse,
    AdminUsersStatsResponse,
    AdminSettingRow,
    AdminSettingUpdateRequest,
    AdminSettingsResponse,
    AdminSubcategoryResetRequest,
    AdminSubcategoryResetResponse,
    FeedbackResponse,
)
from ..services.admin_service import (
    LastAdminError,
    get_users_stats,
    grant_admin,
    list_users_with_admin_flag,
    revoke_admin,
)
from ..services.email_digest_render import (
    digest_preheader,
    digest_subject,
    load_taxonomy_labels,
    since_phrase,
)
from ..services.email_digest_selection import DigestJob, preview_user_digest
from ..services.email_digest_stats import (
    DEFAULT_STATS_DAYS,
    MAX_STATS_DAYS,
    get_email_digest_stats,
)
from ..services.email_digest_service import (
    SendTestRefused,
    already_sent_today,
    chicago_date,
    run_daily_digest,
    send_test_digest,
)
from ..services.email_sender import EmailSender, get_email_sender
from ..services.feedback_service import count_feedback, list_feedback
from ..services.custom_companies_admin import (
    list_add_attempts,
    list_custom_companies,
)
from ..services.location_admin import (
    alias_originals,
    count_aliases,
    list_aliases,
    list_problem_jobs,
    reset_all_normalization,
    reset_job_normalization,
    reverse_lookup_locations,
    upsert_manual_alias,
)
from ..services.enrichment_monitor import (
    CorrectionError,
    apply_confirmation,
    apply_correction,
    get_admin_health,
    list_needs_human,
    list_recent,
    list_ticks,
    request_reenrich,
    reset_subcategories,
)
from ..services.app_settings import SettingError, get_settings, set_setting
from ..services.location_monitor import get_health, get_integrity
from ..services.location_normalization import normalize_string
from ..services.user_service import (
    get_user_by_email,
    get_user_visit_count,
    list_user_visits,
)
from ..tasks.normalize_location import normalize_location
from ..tasks.scan_unnormalized import scan_unnormalized

logger = logging.getLogger(__name__)

router = APIRouter()

# Hard cap on the alias-inspect page size. The root AGENTS.md memory rule
# forbids unbounded reads, so the GET endpoint enforces this both via the
# Query(le=...) validator (422 above cap) and the service's always-applied LIMIT.
_ALIAS_LIST_CAP = 200

# Hard cap on the admin feedback page size (same unbounded-reads memory rule).
_FEEDBACK_LIST_CAP = 200

# Hard caps on the two admin Custom Companies page sizes (same rule). The
# attempts audit log is append-only and is the one table here that grows
# without bound, which is why both endpoints paginate server-side.
_CUSTOM_COMPANIES_LIST_CAP = 200
_CUSTOM_ATTEMPTS_LIST_CAP = 200


@router.get("/users", response_model=AdminUsersListResponse)
def list_admin_users(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
) -> AdminUsersListResponse:
    """Full user roster with derived signup provider and admin flag."""
    try:
        rows = list_users_with_admin_flag(conn)
    except psycopg2.Error:
        logger.exception("Failed to list users for admin dashboard")
        raise HTTPException(status_code=500, detail="Failed to load users")
    return AdminUsersListResponse(users=[AdminUserRow(**r) for r in rows])


@router.get("/users/stats", response_model=AdminUsersStatsResponse)
def get_admin_users_stats(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
) -> AdminUsersStatsResponse:
    """Aggregate user growth + signup-provider breakdown."""
    try:
        stats = get_users_stats(conn)
    except psycopg2.Error:
        logger.exception("Failed to compute user stats for admin dashboard")
        raise HTTPException(status_code=500, detail="Failed to load user stats")
    return AdminUsersStatsResponse(**stats)


@router.get("/users/{user_id}/visits", response_model=AdminUserVisitsResponse)
def get_admin_user_visits(
    user_id: str,
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
) -> AdminUserVisitsResponse:
    """A single user's individual visit timestamps, most-recent first.

    Backs the roster's clickable Visits cell → modal. Server-side capped at
    ``_USER_VISITS_LIMIT`` (unbounded-reads memory rule). Also returns the
    denormalized total ``visit_count`` so the modal can flag the count-vs-
    history gap (per-visit history only began when the ``user_visits`` table
    shipped; earlier visits beyond the seeded ``last_visit_at`` have no rows).
    """
    try:
        count = get_user_visit_count(conn, user_id)
        if count is None:
            raise HTTPException(status_code=404, detail="User not found")
        # The service owns the cap + truncation decision (fetches LIMIT+1 and
        # reports whether rows were actually dropped), so the router doesn't
        # re-derive it with an off-by-one ``>=`` against the private cap.
        visits, truncated = list_user_visits(conn, user_id)
    except psycopg2.Error:
        logger.exception("Failed to load visits for user_id=%s", user_id)
        raise HTTPException(status_code=500, detail="Failed to load user visits")
    return AdminUserVisitsResponse(
        visits=visits,
        total_visit_count=count,
        truncated=truncated,
    )


@router.get("/feedback", response_model=AdminFeedbackListResponse)
def list_admin_feedback(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
    # Server-side pagination: the UI requests one page at a time and reads
    # ``total`` to drive the pager, so it can reach all feedback rather than a
    # single fetched slice. Page size is hard-bounded at 200 (unbounded-reads
    # memory rule) and defaults to one screenful.
    limit: int = Query(default=25, ge=1, le=_FEEDBACK_LIST_CAP),
    offset: int = Query(default=0, ge=0),
    sort_dir: str = Query(default="desc", pattern="^(asc|desc)$"),
) -> AdminFeedbackListResponse:
    """One page of user feedback (ordered by ``created_at``) plus the total."""
    try:
        rows = list_feedback(conn, limit, offset, sort_dir)
        total = count_feedback(conn)
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to list feedback for admin dashboard")
        raise HTTPException(status_code=500, detail="Failed to load feedback")
    return AdminFeedbackListResponse(
        feedback=[
            FeedbackResponse(
                id=r["id"],
                message=r["message"],
                user_id=r["user_id"],
                user_email=r["user_email"],
                display_name=r["display_name"],
                created_at=r["created_at"],
            )
            for r in rows
        ],
        total=total,
    )


def _resolve_granter_id(conn: Connection, admin_claims: TokenClaims) -> str:
    """Look up the calling admin's ``users.id`` for audit fields.

    ``require_admin`` has already verified the caller is signed in and holds
    an admin grant. The grant is keyed by email, but the ``admins.granted_by``
    FK is keyed by ``users.id`` — so we re-resolve via the email claim.
    """
    email = admin_claims.get("email")
    if not email:
        # require_admin would have already 401'd on this, but stay defensive.
        raise HTTPException(status_code=401, detail="Token missing 'email' claim")
    granter = get_user_by_email(conn, email)
    if granter is None:
        # Admin has a grant by email but no users row — schema is inconsistent.
        logger.error("Admin %s has no users row; cannot resolve granter id", email)
        raise HTTPException(status_code=500, detail="Granter user record missing")
    return granter["id"]


@router.post("/users/{user_id}/admin", status_code=204)
def grant_user_admin(
    user_id: str,
    conn: Connection = Depends(get_db),
    admin: TokenClaims = Depends(require_admin),
) -> Response:
    """Grant admin status to ``user_id``. Idempotent (204 even if already admin)."""
    granter_id = _resolve_granter_id(conn, admin)
    try:
        grant_admin(conn, user_id, granted_by_id=granter_id)
    except psycopg2.errors.ForeignKeyViolation as exc:
        # admins has two FKs to users.id:
        #   - admins_user_id_fkey: the target — translate to 404.
        #   - admins_granted_by_fkey: the granter's row was deleted between
        #     resolve and insert (rare race). Translate to 500 so admins
        #     don't get a misleading 404 pointing at the wrong record.
        conn.rollback()
        constraint = getattr(getattr(exc, "diag", None), "constraint_name", None)
        if constraint == "admins_granted_by_fkey":
            # Log the granter identity (email + resolved id) so on-call can
            # tell WHICH admin was deleted mid-grant. The target user_id is
            # intentionally omitted from this branch's log — including it
            # would be misleading (the FK violation isn't about the target).
            logger.error(
                "granted_by FK violation during grant (granter race): "
                "granter_email=%s granter_id=%s",
                admin.get("email"),
                granter_id,
            )
            raise HTTPException(
                status_code=500,
                detail="Granter user record changed during grant — please retry.",
            )
        # Default: target user_id doesn't exist (or constraint name is
        # unrecognized; safer to surface as the more specific error).
        raise HTTPException(status_code=404, detail="User not found")
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to grant admin to user_id=%s", user_id)
        raise HTTPException(status_code=500, detail="Failed to grant admin")
    return Response(status_code=204)


@router.delete("/users/{user_id}/admin", status_code=204)
def revoke_user_admin(
    user_id: str,
    conn: Connection = Depends(get_db),
    admin: TokenClaims = Depends(require_admin),
) -> Response:
    """Revoke admin status from ``user_id``. Idempotent.

    Guardrail: an admin cannot revoke their own grant — that's the single
    fastest way to lock the whole platform out of the admin surface. The UI
    disables the menu item too, but the server is the source of truth.
    """
    granter_id = _resolve_granter_id(conn, admin)
    if granter_id == user_id:
        raise HTTPException(
            status_code=400,
            detail="Cannot revoke your own admin grant",
        )
    try:
        revoke_admin(conn, user_id)
    except LastAdminError:
        # ``revoke_admin`` already rolled back its transaction. Translate
        # to 409 so the UI can show a distinguishable "promote another
        # admin first" message instead of a generic 500.
        raise HTTPException(
            status_code=409,
            detail="Cannot revoke the last admin — promote another user first.",
        )
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to revoke admin from user_id=%s", user_id)
        raise HTTPException(status_code=500, detail="Failed to revoke admin")
    return Response(status_code=204)


# --- Location-normalization admin endpoints (Unit 8) -------------------------


@router.post("/jobs/{job_id}/normalize", response_model=AdminNormalizeJobResponse)
async def admin_normalize_job(
    job_id: str,
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
) -> AdminNormalizeJobResponse:
    """Reset one job's normalization_status to NULL and re-defer normalize_location.

    The audit agent's per-job fix (Decision #10). Keys on `id` alone (globally
    unique in practice; the task does likewise). 404 if no such job. Returns
    200 with status "queued" on a successful defer (or when an equivalent
    normalize is already enqueued — queueing_lock collapse), or status
    "reset_defer_failed" when the defer fails after the reset committed (the
    safety-net scan picks the NULL row up within ~5 minutes). `keyConfigured`
    is False when ANTHROPIC_API_KEY is unset — a Tier-1 miss will then stay
    NULL until the key is set.

    The DB reset is a short sync write via the request connection; the defer is
    awaited on the app connector (opened in the FastAPI lifespan) — mirrors the
    defer-from-handler pattern in routers/jobs_qa.py. Because this handler is
    ``async`` (it awaits ``defer_async``), the sync psycopg2 write is wrapped in
    ``asyncio.to_thread`` so it doesn't block the event loop.
    """
    try:
        matched = await asyncio.to_thread(reset_job_normalization, conn, job_id)
    except psycopg2.Error:
        logger.exception("admin_normalize_job: reset failed for job_id=%s", job_id)
        raise HTTPException(status_code=500, detail="Failed to reset job status")
    if not matched:
        raise HTTPException(status_code=404, detail="Job not found")

    try:
        await normalize_location.configure(
            queueing_lock=f"normalize:{job_id}",
        ).defer_async(job_id=job_id)
    except procrastinate_exceptions.AlreadyEnqueued:
        # A normalize for this job is already in flight (queueing_lock dedup).
        # The status reset still applies; the in-flight task will pick it up.
        logger.info(
            "admin_normalize_job: normalize_location already enqueued for %s; "
            "reset applied, defer collapsed by queueing_lock", job_id,
        )
    except (procrastinate_exceptions.ConnectorException, psycopg2.Error):
        # The reset already committed; a failed defer must NOT 500 after a
        # successful reset (that hides the partial success — mirrors
        # admin_re_normalize_all). The row is NULL now, so the periodic
        # scan_unnormalized tick normalizes it within ~5 minutes anyway.
        logger.exception(
            "admin_normalize_job: defer failed after reset committed for %s; "
            "returning 200 (safety-net will normalize the job)", job_id,
        )
        return AdminNormalizeJobResponse(
            job_id=job_id, status="reset_defer_failed",
            key_configured=bool(settings.anthropic_api_key),
        )
    return AdminNormalizeJobResponse(
        job_id=job_id, status="queued",
        key_configured=bool(settings.anthropic_api_key),
    )


@router.put("/locations/aliases/{raw_text:path}", response_model=AdminAliasResponse)
def admin_override_alias(
    raw_text: str,
    body: AdminAliasOverrideRequest,
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
) -> AdminAliasResponse:
    """Manual alias override — the PRIMARY correction primitive (Decision #10).

    OVERWRITE / manual-wins semantics:
      * key = normalize_string(raw_text)  (the URL path segment is the raw
        string; we URL-decode then normalize it to the cache key). The
        `:path` converter lets the segment carry literal slashes — real
        location strings like "EMEA / Remote" are exactly the messy
        multi-location inputs this override exists to correct.
      * Upsert each location spec into `locations` (NULLS-NOT-DISTINCT dedup).
      * Upsert the alias as source='manual', confidence=1.0 with
        ON CONFLICT (raw_text) DO UPDATE — promotes a cached 'llm' alias to
        'manual' so the correction wins.
      * REPLACE the mapping (DELETE alias_locations for the key, INSERT the new
        ordered rows). A later LLM run can't clobber it: persist_llm_result's
        alias INSERT is ON CONFLICT (raw_text) DO NOTHING, so manual persists.

    The admin applies this correction to jobs by calling endpoint #1 (per job)
    or #4 (break-glass) afterwards; this endpoint does no re-linking itself.

    Plain ``def`` (no defer), so FastAPI runs it in a threadpool — no
    ``asyncio.to_thread`` needed for the sync DB write.
    """
    key = normalize_string(unquote(raw_text))
    if not key:
        raise HTTPException(status_code=400, detail="raw_text normalizes to empty")
    try:
        result = upsert_manual_alias(conn, key, body.locations)
    except psycopg2.Error:
        logger.exception("admin_override_alias: write failed for key=%r", key)
        raise HTTPException(status_code=500, detail="Failed to write alias override")
    return AdminAliasResponse(
        raw_text=result["raw_text"],
        source=result["source"],
        confidence=result["confidence"],
        locations=[AdminLocationResponse(**loc) for loc in result["locations"]],
    )


@router.get("/locations/aliases", response_model=AdminAliasListResponse)
def admin_list_aliases(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
    contains: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=_ALIAS_LIST_CAP),
    offset: int = Query(default=0, ge=0),
) -> AdminAliasListResponse:
    """Inspect/debug the alias cache. Bounded (limit <= 200 — memory rule).

    Filters raw_text by case-insensitive substring when `contains` is given
    (parameterized ILIKE; never string-formatted), else returns the most recent
    `limit` aliases. `offset` paginates. Each row includes the mapped canonical
    locations (ordered). `total` is a bounded count under the same filter,
    independent of `limit`, so the UI can paginate.
    """
    try:
        rows = list_aliases(conn, contains, limit, offset)
        total = count_aliases(conn, contains)
    except psycopg2.Error:
        logger.exception("admin_list_aliases failed (contains=%r)", contains)
        raise HTTPException(status_code=500, detail="Failed to list aliases")
    return AdminAliasListResponse(
        aliases=[
            AdminAliasResponse(
                raw_text=a["raw_text"],
                source=a["source"],
                confidence=a["confidence"],
                locations=[AdminLocationResponse(**loc) for loc in a["locations"]],
            )
            for a in rows
        ],
        total=total,
    )


# --- Location-normalization MONITOR endpoints (read-only oversight) -----------
#
# These STATIC GET paths are registered AFTER the catch-all
# PUT /locations/aliases/{raw_text:path} (defined earlier in this file), but
# order is irrelevant here: that route is a PUT under a different path prefix
# (/locations/aliases/...), so it can never match these GETs on /locations/health,
# /integrity, /reverse, /alias-originals, or /problem-jobs — the method AND the
# prefix both differ. (If a future `:path` GET on /locations/... is ever added,
# register it LAST so it can't shadow these static GETs.)


@router.get("/locations/health", response_model=AdminLocationHealthResponse)
def admin_locations_health(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
    window_hours: int = Query(default=24, ge=1, le=168, alias="windowHours"),
) -> AdminLocationHealthResponse:
    """Operational health snapshot for the location-normalization pipeline.

    Pure SELECTs (sync def → FastAPI threadpool). `windowHours` bounds the
    backlog-aging + throughput windows (1..168; 422 outside).
    """
    try:
        result = get_health(conn, window_hours)
    except psycopg2.Error:
        logger.exception("admin_locations_health failed (window_hours=%s)", window_hours)
        raise HTTPException(status_code=500, detail="Failed to load location health")
    return AdminLocationHealthResponse(**result)


@router.get("/locations/integrity", response_model=AdminLocationIntegrityResponse)
def admin_locations_integrity(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
) -> AdminLocationIntegrityResponse:
    """Run the C1..C9 data-integrity checks. Pure SELECTs."""
    try:
        result = get_integrity(conn)
    except psycopg2.Error:
        logger.exception("admin_locations_integrity failed")
        raise HTTPException(status_code=500, detail="Failed to run integrity checks")
    return AdminLocationIntegrityResponse(
        schema_present=result["schema_present"],
        checks=[AdminLocationIntegrityCheck(**c) for c in result["checks"]],
    )


@router.get("/locations/reverse", response_model=AdminLocationReverseListResponse)
def admin_locations_reverse(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
    contains: str | None = Query(default=None, max_length=200),
    limit: int = Query(default=50, ge=1, le=_ALIAS_LIST_CAP),
) -> AdminLocationReverseListResponse:
    """Reverse lookup: canonical locations + every raw_text that maps to each.

    Searches `canonical_name ILIKE %contains%` (parameterized) when `contains`
    is given, else returns up to `limit` recent locations. Bounded (limit <=
    200 — memory rule).
    """
    try:
        rows = reverse_lookup_locations(conn, contains, limit)
    except psycopg2.Error:
        logger.exception("admin_locations_reverse failed (contains=%r)", contains)
        raise HTTPException(status_code=500, detail="Failed to reverse-lookup locations")
    return AdminLocationReverseListResponse(
        results=[
            AdminLocationReverseRow(
                location=AdminReverseLocation(**r["location"]),
                raw_texts=r["raw_texts"],
            )
            for r in rows
        ]
    )


@router.get("/locations/alias-originals", response_model=AdminAliasOriginalsResponse)
def admin_locations_alias_originals(
    raw_text: str = Query(..., max_length=400, alias="rawText"),
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
    limit: int = Query(default=50, ge=1, le=_ALIAS_LIST_CAP),
) -> AdminAliasOriginalsResponse:
    """Verbatim job-location strings that normalize to the given alias key.

    `rawText` is the (already-normalized) alias key. Reconstructs the implicit
    job→alias link via `normalize_string(job_listings.location) == rawText`
    (SQL prefilter + Python SSOT verify). Bounded (limit <= 200).
    """
    try:
        result = alias_originals(conn, raw_text, limit)
    except psycopg2.Error:
        logger.exception("admin_locations_alias_originals failed (raw_text=%r)", raw_text)
        raise HTTPException(status_code=500, detail="Failed to load alias originals")
    return AdminAliasOriginalsResponse(
        raw_text=result["raw_text"],
        total=result["total"],
        originals=[AdminAliasOriginal(**o) for o in result["originals"]],
    )


@router.get("/locations/problem-jobs", response_model=AdminProblemJobsResponse)
def admin_locations_problem_jobs(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
    limit: int = Query(default=50, ge=1, le=_ALIAS_LIST_CAP),
    offset: int = Query(default=0, ge=0),
) -> AdminProblemJobsResponse:
    """Actionable failed jobs: failed status with a NON-blank location.

    Blank-location failures are excluded (nothing to fix). Ordered by
    last_seen_at DESC; paginated by limit/offset. Bounded (limit <= 200).
    """
    try:
        result = list_problem_jobs(conn, limit, offset)
    except psycopg2.Error:
        logger.exception(
            "admin_locations_problem_jobs failed (limit=%s offset=%s)", limit, offset
        )
        raise HTTPException(status_code=500, detail="Failed to load problem jobs")
    return AdminProblemJobsResponse(
        jobs=[AdminProblemJob(**j) for j in result["jobs"]],
        total=result["total"],
    )


@router.post(
    "/locations/re-normalize-all", response_model=AdminReNormalizeAllResponse
)
async def admin_re_normalize_all(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
) -> AdminReNormalizeAllResponse:
    """BREAK-GLASS (Decision #10 / Risk F3). Gated + bounded.

    Conservative behavior (deliberate deviation from F3's "bypass the cache /
    fan thousands of Haiku calls" framing — see the note below for why this is
    safer):
      1. UPDATE job_listings SET normalization_status = NULL
         WHERE normalization_status IS NOT NULL  (reset done/failed so they
         re-process).
      2. await scan_unnormalized.defer_async(timestamp=0) to kick off draining.
         The periodic scan_unnormalized task + its SCAN_LIMIT throttle bound the
         re-processing rate, so this can't fan thousands of concurrent Haiku
         calls at once.

    Does NOT clear the alias cache: re-linking uses the current cache (incl.
    manual overrides), so it is cheap (mostly Tier-1 hits), spends no new LLM
    money, and PRESERVES manual corrections. This is "correctness over flashy /
    destructive shortcuts": to FORCE fresh LLM re-normalization an operator must
    clear the alias tables manually — deliberately not a one-click destructive
    op. The response `note` surfaces this to the caller.

    ``async`` (awaits ``defer_async``), so the sync reset is wrapped in
    ``asyncio.to_thread``.
    """
    try:
        reset_count = await asyncio.to_thread(reset_all_normalization, conn)
    except psycopg2.Error:
        logger.exception("admin_re_normalize_all: reset failed")
        raise HTTPException(status_code=500, detail="Failed to reset statuses")

    scan_deferred = True
    try:
        await scan_unnormalized.defer_async(timestamp=0)
    except procrastinate_exceptions.AlreadyEnqueued:
        scan_deferred = False
        logger.info(
            "admin_re_normalize_all: scan_unnormalized already enqueued; "
            "reset applied, defer collapsed"
        )
    except (procrastinate_exceptions.ConnectorException, psycopg2.Error):
        # The destructive reset already committed; a failed defer must NOT 500
        # after a successful reset (that hides the partial success). Return 200
        # with scanDeferred=False — the periodic scan_unnormalized tick (every
        # 5 min) will pick up the now-NULL rows, as the response `note` explains.
        scan_deferred = False
        logger.exception(
            "admin_re_normalize_all: scan_unnormalized defer failed after reset "
            "committed; returning 200 (periodic scan will drain the backlog)"
        )

    key_configured = bool(settings.anthropic_api_key)
    note = (
        "Re-applies the normalization pipeline against the current alias "
        "cache (manual overrides preserved). Does NOT force fresh LLM "
        "re-normalization; clear the alias tables manually to do that."
    )
    if not key_configured:
        # The reset committed, but the deferred scan skips while the key is
        # absent — without this the break-glass action would claim progress
        # that won't happen until someone sets the key.
        note += (
            " WARNING: ANTHROPIC_API_KEY is not configured — draining is "
            "PAUSED until the key is set (it then auto-resumes on the next "
            "periodic scan tick)."
        )
        logger.warning(
            "admin_re_normalize_all: reset %d row(s) but ANTHROPIC_API_KEY is "
            "unset; draining paused until the key is configured", reset_count,
        )
    return AdminReNormalizeAllResponse(
        reset_count=reset_count,
        scan_deferred=scan_deferred,
        key_configured=key_configured,
        note=note,
    )


# --- Enrichment pipeline oversight (admin mirror of the pull integration) -----
#
# Read endpoints back the AdminEnrichmentPage (verdict banner, funnel, tick
# charts, needs-human queue, recent writes); the two POSTs are the human side
# of the agent loop — corrections lock a row against automated overwrite (and
# feed the enricher's golden set via GET /api/internal/enrichment/corrections),
# re-enrich is the sanctioned unlock that hands a row back to the agent.


@router.get("/enrichment/health", response_model=AdminEnrichmentHealthResponse)
def admin_enrichment_health(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
    window_hours: int = Query(default=24, ge=1, le=168, alias="windowHours"),
) -> AdminEnrichmentHealthResponse:
    """Pipeline health snapshot (pure SELECTs; sync def -> FastAPI threadpool)."""
    try:
        data = get_admin_health(conn, window_hours)
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to load enrichment health")
        raise HTTPException(status_code=500, detail="Failed to load enrichment health")
    return AdminEnrichmentHealthResponse(**data)


@router.get("/enrichment/needs-human", response_model=AdminEnrichmentNeedsHumanResponse)
def admin_enrichment_needs_human(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
    limit: int = Query(default=25, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    company: str | None = Query(default=None, max_length=100),
    category: str | None = Query(default=None, pattern=r"^[a-z_]{1,40}$"),
    level: str | None = Query(default=None, pattern=r"^[a-z_]{1,20}$"),
    include_corrected: bool = Query(default=False, alias="includeCorrected"),
    only_open: bool = Query(default=True, alias="onlyOpen"),
    sort: str = Query(default="enriched_at", pattern=r"^[a-z_]{1,40}$"),
    sort_dir: str = Query(default="desc", pattern=r"^(asc|desc)$", alias="sortDir"),
    subcategory: str | None = Query(default=None, pattern=r"^[a-z_]{1,40}$"),
    subcategory_state: str = Query(
        default="any",
        pattern=r"^(any|unlabelled_swe|labelled)$",
        alias="subcategoryState",
    ),
) -> AdminEnrichmentNeedsHumanResponse:
    """One page of the needs-human triage queue.

    Default order is newest-first. `sort` is resolved through the service's
    allowlist (`enriched_at` | `classify_confidence` | `judge_confidence` |
    `subcategory_confidence`), always NULLS LAST in both directions, with the
    composite PK as a tiebreak so OFFSET paging over ties is stable."""
    try:
        rows, total = list_needs_human(
            conn,
            limit=limit,
            offset=offset,
            company=company,
            category=category,
            level=level,
            include_corrected=include_corrected,
            only_open=only_open,
            sort=sort,
            sort_dir=sort_dir,
            subcategory=subcategory,
            subcategory_state=subcategory_state,
        )
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to list needs-human queue")
        raise HTTPException(status_code=500, detail="Failed to load needs-human queue")
    return AdminEnrichmentNeedsHumanResponse(
        rows=[AdminEnrichmentNeedsHumanRow(**r) for r in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/enrichment/ticks", response_model=AdminEnrichmentTicksResponse)
def admin_enrichment_ticks(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
    window_hours: int = Query(default=24, ge=1, le=168, alias="windowHours"),
) -> AdminEnrichmentTicksResponse:
    """Pushed tick series for the charts + the latest scorecard/knobs."""
    try:
        data = list_ticks(conn, window_hours)
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to list enrichment ticks")
        raise HTTPException(status_code=500, detail="Failed to load enrichment ticks")
    return AdminEnrichmentTicksResponse(
        ticks=[AdminEnrichmentTickRow(**t) for t in data["ticks"]],
        window_hours=data["window_hours"],
        latest_scorecard=data["latest_scorecard"],
        latest_scorecard_tick_uuid=data["latest_scorecard_tick_uuid"],
        latest_knobs=data["latest_knobs"],
    )


@router.get("/enrichment/recent", response_model=AdminEnrichmentRecentResponse)
def admin_enrichment_recent(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
    limit: int = Query(default=25, ge=1, le=100),
) -> AdminEnrichmentRecentResponse:
    """Latest enrichment writes — eyeball the agent's output without SQL."""
    try:
        rows = list_recent(conn, limit)
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to list recent enrichments")
        raise HTTPException(status_code=500, detail="Failed to load recent enrichments")
    return AdminEnrichmentRecentResponse(rows=[AdminEnrichmentRecentRow(**r) for r in rows])


@router.post(
    "/enrichment/jobs/{source_id}/{job_id}/correct",
    response_model=AdminEnrichmentCorrectionResponse,
)
def admin_enrichment_correct(
    source_id: str,
    job_id: str,
    body: AdminEnrichmentCorrectionRequest,
    conn: Connection = Depends(get_db),
    admin: TokenClaims = Depends(require_admin),
) -> AdminEnrichmentCorrectionResponse:
    """Apply a human facet correction: publishes the corrected facets, clears
    the needs-human flag, and LOCKS the row against automated overwrite (the
    writer refuses while human_corrected_at is set). Slugs are validated against
    the live dimensions -> 409 for a stale admin UI, 404 for an unknown job."""
    try:
        result = apply_correction(
            conn,
            source_id=source_id,
            job_listing_id=job_id,
            category=body.category,
            level=body.level,
            tags=body.tags,
            note=body.note,
            admin_email=admin.get("email", "unknown"),
            subcategories=body.subcategories,
            # `None` and "key absent" are the SAME VALUE by the time they reach
            # apply_correction; `model_fields_set` is the only thing that can
            # still tell them apart, and the difference is whether a level-only
            # correction wipes the row's subcategories.
            subcategories_provided="subcategories" in body.model_fields_set,
        )
    except CorrectionError as exc:
        raise HTTPException(status_code=404 if exc.not_found else 409, detail=str(exc))
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to apply enrichment correction")
        raise HTTPException(status_code=500, detail="Failed to apply correction")
    return AdminEnrichmentCorrectionResponse(**result)


@router.post(
    "/enrichment/jobs/{source_id}/{job_id}/confirm",
    response_model=AdminEnrichmentCorrectionResponse,
)
def admin_enrichment_confirm(
    source_id: str,
    job_id: str,
    conn: Connection = Depends(get_db),
    admin: TokenClaims = Depends(require_admin),
) -> AdminEnrichmentCorrectionResponse:
    """Confirm a needs-human row's proposal as correct in one click: keeps the
    published facets, clears the needs-human flag, and LOCKS the row (same lock
    as a correction) while recording human_decision='confirmed_correct' — the
    'flagged but the AI was right' signal for the golden-merge feed. 409 for a
    row with no proposed labels (a demoted row — use Correct), 404 for an
    unknown job."""
    try:
        result = apply_confirmation(
            conn,
            source_id=source_id,
            job_listing_id=job_id,
            admin_email=admin.get("email", "unknown"),
        )
    except CorrectionError as exc:
        raise HTTPException(status_code=404 if exc.not_found else 409, detail=str(exc))
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to confirm enrichment")
        raise HTTPException(status_code=500, detail="Failed to confirm enrichment")
    return AdminEnrichmentCorrectionResponse(**result)


@router.get("/settings", response_model=AdminSettingsResponse)
def admin_settings(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
) -> AdminSettingsResponse:
    """Every allowlisted runtime setting, with defaults MATERIALIZED.

    There is no seed row, so a key with no DB row is the NORMAL state and comes
    back with `value` = the code default and `updatedAt` = null. The UI never has
    to render "missing"."""
    try:
        rows = get_settings(conn)
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to load app settings")
        raise HTTPException(status_code=500, detail="Failed to load settings")
    return AdminSettingsResponse(settings=[AdminSettingRow(**r) for r in rows])


@router.put("/settings/{key}", response_model=AdminSettingRow)
def admin_set_setting(
    body: AdminSettingUpdateRequest,
    key: str = Path(pattern=r"^[a-z_]{1,64}$"),
    conn: Connection = Depends(get_db),
    admin: TokenClaims = Depends(require_admin),
) -> AdminSettingRow:
    """Upsert one allowlisted setting. 404 for an un-allowlisted key (a typo must
    not persist happily while the setting it meant stays at its default), 400 for
    a value the key's coercer rejects."""
    try:
        row = set_setting(
            conn,
            key=key,
            value=body.value,
            updated_by=admin.get("email", "unknown"),
        )
    except SettingError as exc:
        raise HTTPException(status_code=404 if exc.not_found else 400, detail=str(exc))
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to update app setting")
        raise HTTPException(status_code=500, detail="Failed to update setting")
    return AdminSettingRow(**row)


@router.post(
    "/enrichment/subcategories/reset",
    response_model=AdminSubcategoryResetResponse,
)
def admin_enrichment_subcategory_reset(
    body: AdminSubcategoryResetRequest,
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
) -> AdminSubcategoryResetResponse:
    """Scoped, source-keyed reversal of automated subcategory labels.

    NULLs `enrichment_subcategories` and `enrichment_subcategory_source` for
    every row whose source matches — which re-queues them for the backfill,
    because a NULL array IS the queue.

    `dryRun` defaults to TRUE: the destructive form needs an explicit `false`.
    `source='human'` is only matched when passed explicitly; there is no
    unscoped variant, because one would destroy the only ground truth the eval
    gate has."""
    try:
        result = reset_subcategories(
            conn, source=body.source, dry_run=body.dry_run
        )
    except CorrectionError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to reset subcategories")
        raise HTTPException(status_code=500, detail="Failed to reset subcategories")
    return AdminSubcategoryResetResponse(**result)


@router.post(
    "/enrichment/jobs/{source_id}/{job_id}/reenrich",
    response_model=AdminEnrichmentCorrectionResponse,
)
def admin_enrichment_reenrich(
    source_id: str,
    job_id: str,
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
) -> AdminEnrichmentCorrectionResponse:
    """Reset a job to unenriched: facets/tags cleared, needs-human cleared, and
    the human-correction lock LIFTED — the one sanctioned way to hand a
    corrected row back to the agent. The next /pending poll re-claims it."""
    try:
        result = request_reenrich(conn, source_id=source_id, job_listing_id=job_id)
    except CorrectionError as exc:
        raise HTTPException(status_code=404 if exc.not_found else 409, detail=str(exc))
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to request re-enrich")
        raise HTTPException(status_code=500, detail="Failed to request re-enrich")
    return AdminEnrichmentCorrectionResponse(**result)


# ---------------------------------------------------------------------------
# Custom Companies (E7 oversight) — read-only, two GETs, no actions
# ---------------------------------------------------------------------------


@router.get("/custom-companies", response_model=AdminCustomCompaniesResponse)
def admin_custom_companies(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
    # Server-side pagination, like list_admin_feedback: the UI asks for one page
    # and reads ``total`` to drive the pager. Page size is hard-bounded at 200
    # (unbounded-reads memory rule) and defaults to one screenful.
    limit: int = Query(default=25, ge=1, le=_CUSTOM_COMPANIES_LIST_CAP),
    offset: int = Query(default=0, ge=0),
    health: str | None = Query(default=None, max_length=64),
    search: str | None = Query(default=None, max_length=200),
) -> AdminCustomCompaniesResponse:
    """One page of user-added boards plus the four headline counts.

    An unknown ``health`` value is not a 422 — it simply matches nothing and
    returns an empty page with ``total = 0``, so a stale UI degrades to "no
    results" rather than an error banner.
    """
    try:
        data = list_custom_companies(
            conn, limit=limit, offset=offset, health=health, search=search
        )
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to list custom companies for admin dashboard")
        raise HTTPException(status_code=500, detail="Failed to load custom companies")
    return AdminCustomCompaniesResponse(
        companies=[AdminCustomCompanyRow(**r) for r in data["companies"]],
        total=data["total"],
        summary=AdminCustomCompaniesSummary(**data["summary"]),
        schema_present=data["schema_present"],
    )


@router.get(
    "/custom-companies/attempts",
    response_model=AdminCustomCompanyAttemptsResponse,
)
def admin_custom_company_attempts(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
    limit: int = Query(default=25, ge=1, le=_CUSTOM_ATTEMPTS_LIST_CAP),
    offset: int = Query(default=0, ge=0),
    outcome: str | None = Query(default=None, max_length=32),
    user_id: str | None = Query(default=None, max_length=128),
    search: str | None = Query(default=None, max_length=500),
) -> AdminCustomCompanyAttemptsResponse:
    """One row per ADD ATTEMPT (not per audit row) plus the per-user rollup.

    ``by_outcome`` and ``users`` are deliberately computed over ALL attempts and
    ignore the filters — the User dropdown is fed from the rollup, so narrowing
    it by the current selection would erase every other option.
    """
    try:
        data = list_add_attempts(
            conn,
            limit=limit,
            offset=offset,
            outcome=outcome,
            user_id=user_id,
            search=search,
        )
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Failed to list custom-company add attempts for admin dashboard")
        raise HTTPException(status_code=500, detail="Failed to load add attempts")
    return AdminCustomCompanyAttemptsResponse(
        attempts=[AdminCustomCompanyAttemptRow(**r) for r in data["attempts"]],
        total=data["total"],
        by_outcome=data["by_outcome"],
        users=[AdminCustomCompanyUserRow(**r) for r in data["users"]],
        users_truncated=data["users_truncated"],
        schema_present=data["schema_present"],
    )


# --- Email digest (PLAN §3, §9) -----------------------------------------------
#
# The click metrics for the admin Users page (stats), and three admin helpers
# for the daily digest. None of them takes an email address
# from the request: preview reads, send-test goes to the caller's own stored
# address, and run-now runs today's digest exactly as the 5pm task would (D7
# flag included, idempotent per America/Chicago day).


def _digest_job(job: DigestJob) -> AdminEmailDigestJob:
    return AdminEmailDigestJob(
        source_id=job.source_id,
        job_id=job.job_id,
        title=job.title,
        company_id=job.company_id,
        company_name=job.company_name,
        location=job.location,
        url=job.url,
        posted_at=job.posted_at,
        created_at=job.created_at,
        category=job.category,
        level=job.level,
        subcategories=job.subcategories,
        classify_confidence=job.classify_confidence,
        subcategory_confidence=job.subcategory_confidence,
        clears_bar=job.clears_bar,
    )


def _require_email_sender(sender: EmailSender | None) -> EmailSender:
    """503 unless Resend and the link secret are both configured."""
    if sender is None or not settings.email_sending_configured:
        raise HTTPException(
            status_code=503,
            detail="Email sending is not configured (RESEND_API_KEY / EMAIL_LINK_SECRET)",
        )
    return sender


@router.get("/email-digest/preview", response_model=AdminEmailDigestPreviewResponse)
def admin_email_digest_preview(
    user_id: str = Query(min_length=1, max_length=128),
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
) -> AdminEmailDigestPreviewResponse:
    """Dry-run one user's digest: verdict, jobs before and after the bar, would it send.

    Uses the window, bar and limits today's run would use. Writes nothing:
    every read here is rolled back, nothing is recorded and nothing is sent.
    """
    now = datetime.now(timezone.utc)
    run_date = chicago_date(now)
    try:
        preview = preview_user_digest(conn, user_id, now=now)
        sent_today = (
            already_sent_today(conn, user_id, run_date) if preview is not None else False
        )
        labels = load_taxonomy_labels(conn) if preview is not None else None
    except psycopg2.Error:
        logger.exception("Failed to preview the email digest for user_id=%s", user_id)
        raise HTTPException(status_code=500, detail="Failed to preview the digest")
    finally:
        conn.rollback()
    if preview is None or labels is None:
        raise HTTPException(status_code=404, detail="User not found")

    verdict = preview.verdict
    candidates = preview.candidates
    cleared = candidates.jobs
    subject = preheader = None
    if cleared:
        subject = digest_subject(candidates.cleared_count, preview.filters, labels)
        preheader = digest_preheader(cleared, since_phrase(candidates.window_start, now))
    filters = preview.filters
    return AdminEmailDigestPreviewResponse(
        user_id=verdict.user_id,
        email=verdict.email,
        eligible=verdict.eligible,
        meets_rules=verdict.meets_rules,
        may_send=verdict.may_send,
        reasons=list(verdict.reasons),
        eligible_reason=verdict.eligible_reason,
        verified=verdict.verified,
        daily_updates_enabled=verdict.daily_updates_enabled,
        run_date=run_date.isoformat(),
        already_sent_today=sent_today,
        would_send=preview.would_send and not sent_today,
        window_start=candidates.window_start,
        min_confidence=candidates.min_confidence,
        min_jobs=preview.min_jobs,
        max_jobs=settings.email_digest_max_jobs,
        matched_count=candidates.matched_count,
        cleared_count=candidates.cleared_count,
        dropped_by_confidence=candidates.dropped_by_confidence,
        subject=subject,
        preheader=preheader,
        filters=AdminEmailDigestFilters(
            categories=filters.categories,
            subcategories=filters.subcategories,
            levels=filters.levels,
            companies=filters.companies,
            company_categories=filters.company_categories,
            locations=filters.locations,
            include=filters.include,
            exclude=filters.exclude,
            owned_source_ids=filters.owned_source_ids,
        ),
        matched=[_digest_job(job) for job in candidates.matched],
        cleared=[_digest_job(job) for job in cleared],
    )


@router.post("/email-digest/send-test", response_model=AdminEmailDigestSendTestResponse)
def admin_email_digest_send_test(
    conn: Connection = Depends(get_db),
    admin_claims: TokenClaims = Depends(require_admin),
    sender: EmailSender | None = Depends(get_email_sender),
) -> AdminEmailDigestSendTestResponse:
    """Send the CALLING admin their own digest now, as a test.

    The recipient is the caller's stored ``users.email``, found by their token's
    email claim (the key their admin grant uses); the request carries no
    address and no user id. Their saved filters, the last 24 hours, one job is
    enough, ``[TEST]`` subject, recorded with ``test_mode = true`` (so it never
    blocks or moves the real 5pm digest). 503 unconfigured; 409 when the D7
    flag gate or a suppression refuses the caller's address.
    """
    email_sender = _require_email_sender(sender)
    email = admin_claims.get("email")
    if not email:
        raise HTTPException(status_code=401, detail="Token missing 'email' claim")
    try:
        caller = get_user_by_email(conn, email)
        conn.rollback()
        if caller is None:
            raise HTTPException(status_code=404, detail="No user record for the caller")
        outcome = send_test_digest(conn, user_id=caller["id"], sender=email_sender)
    except SendTestRefused as exc:
        status = 404 if exc.code == "unknown_user" else 409
        raise HTTPException(status_code=status, detail=str(exc))
    except psycopg2.Error:
        conn.rollback()
        logger.exception("Email digest send-test failed on the database")
        raise HTTPException(status_code=500, detail="Failed to send the test digest")
    return AdminEmailDigestSendTestResponse(
        sent=outcome.status == "sent",
        status=outcome.status,
        to_email=outcome.to_email or caller["email"],
        send_id=outcome.send_id,
        job_count=outcome.job_count,
        total_count=outcome.total_count,
        subject=outcome.subject,
        resend_message_id=outcome.resend_message_id,
        error=outcome.error,
    )


@router.post("/email-digest/run-now", response_model=AdminEmailDigestRunResponse)
async def admin_email_digest_run_now(
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
    sender: EmailSender | None = Depends(get_email_sender),
) -> AdminEmailDigestRunResponse:
    """Run today's digest now, exactly as the 5pm task would.

    Respects ``EMAIL_DIGEST_ENABLED`` (flag off: test recipients only) and the
    send cap, and is idempotent per America/Chicago day: if today's run already
    happened (or is happening), this returns its counts with
    ``skipReason = "already_ran"`` and sends nothing. Running it before 5pm
    means the 5pm task finds today done. 503 unconfigured.
    """
    email_sender = _require_email_sender(sender)
    try:
        result = await run_daily_digest(conn, sender=email_sender)
    except psycopg2.Error:
        await asyncio.to_thread(conn.rollback)
        logger.exception("Email digest run-now failed on the database")
        raise HTTPException(status_code=500, detail="Failed to run the digest")
    return AdminEmailDigestRunResponse(
        run_date=result.run_date.isoformat(),
        ran=result.ran,
        skip_reason=result.skip_reason,
        status=result.status,
        eligible=result.eligible,
        sent=result.sent,
        skipped_below_min=result.skipped_below_min,
        failed=result.failed,
        dropped_by_confidence=result.dropped_by_confidence,
        stopped_at_cap=result.stopped_at_cap,
    )


@router.get("/email-digest/stats", response_model=AdminEmailDigestStatsResponse)
def admin_email_digest_stats(
    days: int = Query(default=DEFAULT_STATS_DAYS, ge=1, le=MAX_STATS_DAYS),
    conn: Connection = Depends(get_db),
    _admin: TokenClaims = Depends(require_admin),
) -> AdminEmailDigestStatsResponse:
    """Email digest sends and clicks per America/Chicago day, plus the top clickers.

    ``daily`` comes from ``metrics.email_clicks_daily``, one row per day in the
    last ``days`` days (today included), oldest first, zero-filled.
    ``topUsers`` is the 10 people with the most non-bot email clicks in the
    window. Suspected bots are left out of every click count but ``clicksAll``;
    internal accounts and admin test sends are left out everywhere. Reads only.
    """
    try:
        stats = get_email_digest_stats(conn, days=days)
    except psycopg2.Error:
        logger.exception("Failed to load email digest stats")
        raise HTTPException(status_code=500, detail="Failed to load email digest stats")
    finally:
        conn.rollback()
    return AdminEmailDigestStatsResponse(
        days=stats.days,
        daily=[
            AdminEmailDigestStatsDay(
                date=day.day.isoformat(),
                sends=day.sends,
                clicks=day.clicks,
                unique_clickers=day.unique_clickers,
            )
            for day in stats.daily
        ],
        top_users=[
            AdminEmailDigestTopUser(
                user_id=user.user_id,
                email=user.email,
                display_name=user.display_name,
                clicks=user.clicks,
                sends=user.sends,
                last_click_at=user.last_click_at,
            )
            for user in stats.top_users
        ],
        totals=AdminEmailDigestStatsTotals(
            sends=stats.sends,
            clicks=stats.clicks,
            unique_clickers=stats.unique_clickers,
            clicks_all=stats.clicks_all,
        ),
    )
