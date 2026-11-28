"""Internal enrichment endpoints: the pull integration with src/enricher/.

Mounted at /api/internal/enrichment and protected by the global
require_internal_key middleware (X-Internal-Key), so no per-route auth here. The
laptop makes only OUTBOUND calls to these routes:

    GET  /pending?limit=N   claim a batch of unenriched OPEN jobs (server-side
                            claim so concurrent polls never hand out the same rows).
                            Ordered by title-priority tier — entry-level/intern,
                            then software-engineering (incl. "Member of Technical
                            Staff"/MTS), then everything else — with newest
                            first_seen_at as the within-tier tie-breaker.
                            The batch is SPLIT: a reserved share (default 10%)
                            goes to custom (user-added) companies, round-robin
                            across them; the rest keeps the published ordering
                            untouched. Either slice absorbs the other's unused
                            budget, so the reservation never idles the enricher.
    POST /results           idempotent per-row upsert of enrichment results
                            (FULL-REPLACE — every item ships clean_description)
    POST /subcategories     BULK PARTIAL write-back: the subcategory triple ONLY,
                            two narrow UPDATEs per row and nothing else. The one
                            partial write path into enrichment, and the reason
                            an overnight backfill's labels reach JVN overnight
                            instead of over the following fortnight.
    GET  /sample?n=&...     stratified raw sample for the eval golden set
    GET  /health            enrichment_status counts + stale/needs_human + metrics
    POST /metrics           per-tick pipeline snapshot push (idempotent on tick_uuid)
    GET  /corrections       human-correction feed (for the enricher's golden-merge)

Only /pending's CLAIM is gated by settings.enrichment_use_external: OFF -> no
jobs are handed out, so the cloud-Haiku location pipeline stays the sole floor.
The stale-claim RECLAIM inside /pending runs regardless of the flag — the kill
switch's contract is "claimed rows auto-reclaim after the TTL", which must hold
precisely when the flag was just turned off (otherwise in-flight rows strand at
'claimed' forever). /results, /subcategories, /sample, /health, /metrics and
/corrections all run regardless of the flag.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg2.extensions import connection as Connection

from ..config import settings
from ..dependencies import get_db
from ..models import (
    EnrichmentMetricsBody,
    EnrichmentResultItem,
    EnrichmentResultsBody,
    SubcategoryResultItem,
    SubcategoryResultsBody,
)
from ..services.enrichment_claim import (
    JOB_PROJECTION,
    claim_batch,
    reclaim_expired_claims,
    to_job,
)
from ..services.enrichment_monitor import (
    DESCRIPTION_SQL,
    list_corrections_since,
    record_tick,
)
from ..services.enrichment_writer import apply_result, apply_subcategory_result

logger = logging.getLogger(__name__)

router = APIRouter()

# Hard cap on /results batch size: bounds one internal-key call's write
# amplification (each row fans out to job_listings + job_enrichment + job_tags
# + locations). The enricher batches well below this; a bigger payload is a bug
# or abuse, and 413 is a clearer signal than a multi-minute transaction.
MAX_RESULTS_PER_BATCH = 500


@router.get("/pending")
def pending(
    conn: Connection = Depends(get_db),
    limit: int = Query(default=60, ge=1, le=500),
) -> dict[str, Any]:
    cur = conn.cursor()
    try:
        # Reclaim claims older than the TTL (a laptop that died mid-batch).
        # Runs BEFORE the flag gate: the kill switch's contract is that flipping
        # the flag off lets in-flight 'claimed' rows drain back to NULL after
        # the TTL — gating the reclaim would strand them at 'claimed' forever
        # exactly when the operator hit the kill switch.
        reclaim_expired_claims(cur, limit)

        if not settings.enrichment_use_external:
            conn.commit()  # persist the reclaim even when handing out nothing
            return {"jobs": [], "enabled": False}

        # The claim itself (description guard, tier/recency order, custom
        # slice, FOR UPDATE SKIP LOCKED) is shared with the backend Decider
        # task — see services/enrichment_claim.py.
        rows = claim_batch(cur, limit)
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
    return {"jobs": [to_job(r) for r in rows], "enabled": True}


def _item_ident(raw_item: Any) -> str:
    """Best-effort identifier for a raw /results element, for logging a failure
    whose item never validated (so we have no parsed job_listing_id)."""
    if isinstance(raw_item, dict):
        jid = raw_item.get("job_listing_id")
        if jid is not None:
            return str(jid)
        return f"keys={sorted(raw_item.keys())}"
    return f"type={type(raw_item).__name__}"


@router.post("/results")
def results(
    payload: EnrichmentResultsBody,
    conn: Connection = Depends(get_db),
) -> dict[str, Any]:
    # Only the ENVELOPE ({"results": [...]}) is validated by FastAPI. Each ITEM is
    # validated into an EnrichmentResultItem INSIDE the per-row SAVEPOINT below,
    # so a null / non-dict / schema-invalid element lands in `failed[]` instead of
    # 422/500-ing the whole batch (per-row isolation contract).
    if len(payload.results) > MAX_RESULTS_PER_BATCH:
        raise HTTPException(
            status_code=413,
            detail=f"results batch exceeds {MAX_RESULTS_PER_BATCH} items",
        )
    written = 0
    failed: list[dict[str, Any]] = []
    # Per-row degradation feedback (facets nulled, tags truncated, human-
    # correction skip). Echoed to the enricher so laptop-side drift is VISIBLE
    # in its logs/metrics instead of silently degrading for weeks.
    row_warnings: list[dict[str, Any]] = []
    cur = conn.cursor()
    try:
        for index, raw_item in enumerate(payload.results):
            # Best-effort ids captured BEFORE validation so a failed row still
            # reports which job it was (they survive even a failed validation).
            fallback_id = (
                raw_item.get("job_listing_id") if isinstance(raw_item, dict) else None
            )
            fallback_source = (
                raw_item.get("source_id") if isinstance(raw_item, dict) else None
            )
            try:
                cur.execute("SAVEPOINT enr_row")
                item = EnrichmentResultItem.model_validate(raw_item)
                result_payload = item.model_dump()
                # `model_dump()` flattens "key absent" and "key explicitly null"
                # into the same `None`, and for subcategories those are DIFFERENT
                # INSTRUCTIONS: absent means "leave the column alone" (which is
                # what lets a v6 enricher keep ticking without NULLing every row),
                # null means "never evaluated, re-queue me". Popping the key when
                # Pydantic reports it unset is what carries the distinction into
                # the writer.
                if "subcategories" not in item.model_fields_set:
                    result_payload.pop("subcategories", None)
                warnings = apply_result(
                    conn,
                    result_payload,
                    require_judge_pass=settings.enrichment_require_judge_pass,
                )
                cur.execute("RELEASE SAVEPOINT enr_row")
                written += 1
                if warnings:
                    row_warnings.append(
                        {
                            "job_listing_id": item.job_listing_id,
                            "source_id": item.source_id,
                            "warnings": warnings,
                        }
                    )
            except Exception as exc:  # noqa: BLE001 — one bad row must not fail the batch
                cur.execute("ROLLBACK TO SAVEPOINT enr_row")
                # exc_info=True captures the traceback: most failures here are
                # benign per-row ValidationErrors, but an unexpected psycopg2 /
                # programming error hiding in the same subset must be debuggable,
                # even though the row still lands in failed[] either way.
                logger.warning(
                    "enrichment /results: item %d (%s) failed: %s",
                    index, fallback_id or _item_ident(raw_item), exc,
                    exc_info=True,
                )
                # source_id included so the enricher can match the failure to
                # its composite-keyed local row (id alone is ambiguous across
                # sources).
                failed.append(
                    {
                        "job_listing_id": fallback_id,
                        "source_id": fallback_source,
                        "error": str(exc),
                    }
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
    return {"written": written, "failed": failed, "warnings": row_warnings}


@router.post("/subcategories")
def subcategory_results(
    payload: SubcategoryResultsBody,
    conn: Connection = Depends(get_db),
) -> dict[str, Any]:
    """BULK subcategory write-back — the ONLY partial write path into enrichment.

    Two narrow UPDATEs per row and nothing else: not the description, not
    category/level, not tags, not `enriched_at`. `/results` is full-replace and
    every one of its items ships `clean_description`, so draining ~8k backfilled
    labels through it would mean re-shipping ~8k full descriptions to set two
    columns — and the coverage counter would lag an overnight backfill by weeks.

    Same envelope-vs-element split as `/results`: the ENVELOPE is validated up
    front (a mis-keyed body 422s instead of returning `200 {"written": 0}`) while
    each ELEMENT is validated inside its own SAVEPOINT so one bad element lands
    in `failed[]`.

    THE BATCH BOUND IS THE SAME 500 as `/results`, for the same reason:
    `DB_POOL_MAX` is 15 and `docs/incidents/2026-05-17-recent-jobs-pool-exhaustion.md`
    is on record. The DRAIN RATE — how often the client sends a batch — is the
    enricher's knob, not JVN's.

    No per-route auth: this router sits behind `require_internal_key`.
    """
    if len(payload.items) > MAX_RESULTS_PER_BATCH:
        raise HTTPException(
            status_code=422,
            detail=f"subcategory batch exceeds {MAX_RESULTS_PER_BATCH} items",
        )
    written = 0
    skipped: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    row_warnings: list[dict[str, Any]] = []
    cur = conn.cursor()
    try:
        for index, raw_item in enumerate(payload.items):
            # Best-effort ids captured BEFORE validation so a failed row still
            # reports which job it was. Both spellings, because the enricher
            # posts camelCase aliases and a failed row would otherwise come back
            # with `job_listing_id: null` — useless to the client trying to
            # retry it.
            fallback_id = (
                raw_item.get("job_listing_id") or raw_item.get("jobListingId")
                if isinstance(raw_item, dict) else None
            )
            fallback_source = (
                raw_item.get("source_id") or raw_item.get("sourceId")
                if isinstance(raw_item, dict) else None
            )
            try:
                cur.execute("SAVEPOINT subcat_row")
                item = SubcategoryResultItem.model_validate(raw_item)
                item_payload = item.model_dump()
                # Same `model_fields_set` pop as /results, for the OPPOSITE
                # reason. `model_dump()` flattens "key absent" and "key null"
                # into the same `None`, and on THIS endpoint the key may not be
                # absent at all (§1.2 B): there is nothing else in the payload,
                # so an item without `subcategories` said nothing. Popping it
                # lets the writer's `_UNSET` guard fire and route the row to
                # `failed[]` — without this, an absent key would read as an
                # explicit null and silently NULL an existing label array and
                # its source while the response still reported `written: 1`.
                if "subcategories" not in item.model_fields_set:
                    item_payload.pop("subcategories", None)
                did_write, warnings = apply_subcategory_result(
                    conn, item_payload
                )
                cur.execute("RELEASE SAVEPOINT subcat_row")
                if did_write:
                    written += 1
                else:
                    skipped.append(
                        {
                            "job_listing_id": item.job_listing_id,
                            "source_id": item.source_id,
                            "reason": "human-locked",
                        }
                    )
                if warnings:
                    row_warnings.append(
                        {
                            "job_listing_id": item.job_listing_id,
                            "source_id": item.source_id,
                            "warnings": warnings,
                        }
                    )
            except Exception as exc:  # noqa: BLE001 — one bad row must not fail the batch
                cur.execute("ROLLBACK TO SAVEPOINT subcat_row")
                logger.warning(
                    "enrichment /subcategories: item %d (%s) failed: %s",
                    index, fallback_id or _item_ident(raw_item), exc,
                    exc_info=True,
                )
                failed.append(
                    {
                        "job_listing_id": fallback_id,
                        "source_id": fallback_source,
                        "error": str(exc),
                    }
                )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()
    return {
        "written": written,
        "skipped": skipped,
        "failed": failed,
        "warnings": row_warnings,
    }


@router.get("/sample")
def sample(
    conn: Connection = Depends(get_db),
    n: int = Query(default=150, ge=1, le=1000),
    stratify: str = Query(default="company"),
) -> dict[str, Any]:
    """Return a raw job sample for the eval golden set. `stratify=company` caps
    a few per company so one company's phrasing can't dominate the golden set."""
    cur = conn.cursor()
    try:
        if stratify == "company":
            cur.execute(
                f"SELECT {JOB_PROJECTION} FROM ("
                "  SELECT *, row_number() OVER (PARTITION BY company ORDER BY random()) AS _rn "
                "  FROM job_listings "
                f"  WHERE status = 'OPEN' AND {DESCRIPTION_SQL} IS NOT NULL"
                ") job_listings WHERE _rn <= 3 ORDER BY random() LIMIT %s",
                (n,),
            )
        else:
            cur.execute(
                f"SELECT {JOB_PROJECTION} FROM job_listings "
                f"WHERE status = 'OPEN' AND {DESCRIPTION_SQL} IS NOT NULL "
                "ORDER BY random() LIMIT %s",
                (n,),
            )
        rows = cur.fetchall()
    finally:
        cur.close()
    return {"jobs": [to_job(r) for r in rows]}


@router.get("/health")
def health(conn: Connection = Depends(get_db)) -> dict[str, Any]:
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COALESCE(enrichment_status, 'unenriched') AS status, COUNT(*) AS n "
            "FROM job_listings WHERE status = 'OPEN' GROUP BY 1"
        )
        status_counts = {r["status"]: r["n"] for r in cur.fetchall()}

        # 'unenriched' above includes rows /pending can never hand out (no
        # description under any known key). Surface the CLAIMABLE count
        # separately so a drained-but-capped pipeline is distinguishable from
        # a genuinely idle one. Mirror /pending's desc_guard so this stays equal
        # to what /pending actually claims: when title-only claiming is ON,
        # description-less rows ARE claimable and must be counted here too
        # (otherwise a title-only-draining pipeline reads as idle/starved).
        desc_guard = (
            "" if settings.enrichment_claim_without_description
            else f"AND {DESCRIPTION_SQL} IS NOT NULL"
        )
        cur.execute(
            "SELECT COUNT(*) AS n FROM job_listings "
            "WHERE enrichment_status IS NULL AND status = 'OPEN' "
            f"{desc_guard}"
        )
        eligible_unenriched = cur.fetchone()["n"]

        cur.execute(
            "SELECT COUNT(*) AS n FROM job_listings "
            "WHERE enrichment_status = 'claimed' "
            "AND enrichment_claimed_at < now() - make_interval(mins => %s)",
            (settings.enrichment_claim_ttl_minutes,),
        )
        stale_claims = cur.fetchone()["n"]

        cur.execute("SELECT COUNT(*) AS n FROM job_enrichment WHERE needs_human")
        needs_human = cur.fetchone()["n"]

        # The ACTIONABLE queue depth (OPEN jobs, not yet human-corrected) —
        # the raw needs_human count above includes CLOSED jobs and corrected
        # rows, so it only ever grows; kept for backward compat.
        cur.execute(
            "SELECT COUNT(*) AS n FROM job_enrichment je "
            "JOIN job_listings jl ON jl.source_id = je.source_id "
            "AND jl.id = je.job_listing_id "
            "WHERE je.needs_human AND je.human_corrected_at IS NULL "
            "AND jl.status = 'OPEN'"
        )
        needs_human_open = cur.fetchone()["n"]

        cur.execute(
            "SELECT MAX(enriched_at) AS last, "
            "EXTRACT(EPOCH FROM now() - MAX(enriched_at))::bigint AS age_s "
            "FROM job_enrichment"
        )
        last_row = cur.fetchone()
    finally:
        cur.close()
    return {
        "enabled": settings.enrichment_use_external,
        "open_by_status": status_counts,
        "eligible_unenriched": eligible_unenriched,
        "stale_claims": stale_claims,
        "needs_human": needs_human,
        "needs_human_open": needs_human_open,
        "last_enriched_at": last_row["last"].isoformat() if last_row["last"] else None,
        "last_enriched_age_s": last_row["age_s"],
        "claim_ttl_minutes": settings.enrichment_claim_ttl_minutes,
    }


@router.post("/metrics")
def metrics(
    payload: EnrichmentMetricsBody,
    conn: Connection = Depends(get_db),
) -> dict[str, Any]:
    """Per-tick pipeline snapshot from the enricher (see ``cli metrics-push``).
    Idempotent on ``tick_uuid`` — a re-push (running → ok, or a retry) upserts.
    This is the only channel carrying laptop-side observability (per-stage
    latency, heartbeat, knobs, eval scorecards) into JVN; job-level provenance
    already arrives via /results."""
    record_tick(conn, payload.model_dump())
    return {"ok": True}


@router.get("/corrections")
def corrections(
    conn: Connection = Depends(get_db),
    since: datetime | None = Query(default=None),
    limit: int = Query(default=500, ge=1, le=2000),
) -> dict[str, Any]:
    """Human-review feed (admin needs-human queue output). Consumed by the
    enricher's ``cli golden-merge`` to upgrade matching golden-set rows to
    ``label_source='human'`` — the loop that turns admin triage into real gold
    labels for the eval gate. Each row's ``decision`` ('corrected' |
    'confirmed_correct') lets the consumer tell a human fix from a
    flagged-but-validated label (the raised-yet-correct signal).

    ``subcategories`` and ``taxonomy_version`` both ride the feed. The second is
    what lets the consumer tell a PRE-v7 ``confirmed_correct`` row — a human
    validating a label set that had no subcategory field in it — from a real
    subcategory confirmation. Without it every such row becomes a false
    ``subcategories: []`` gold label."""
    rows = list_corrections_since(conn, since=since, limit=limit)
    return {
        "corrections": [
            {
                "job_listing_id": r["job_listing_id"],
                "source_id": r["source_id"],
                "title": r["title"],
                "company": r["company"],
                "category": r["category"],
                "level": r["level"],
                "tags": r["tags"],
                # Tri-state, uncoerced: null = never evaluated, [] = evaluated
                # and nothing applies.
                "subcategories": r["subcategories"],
                "taxonomy_version": r["taxonomy_version"],
                "decision": r["decision"],
                "corrected_at": r["corrected_at"].isoformat() if r["corrected_at"] else None,
            }
            for r in rows
        ],
        "count": len(rows),
    }
