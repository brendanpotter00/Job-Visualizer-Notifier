"""Write one enrichment result into the schema.

Called by the backend Decider task (``tasks/enrich_pending.py``) for each
labelled job, each wrapped in its own SAVEPOINT by the caller so one bad row
never fails the whole batch. The filterable facets (category/level) land as
columns on job_listings; the heavy/audit payload lands in job_enrichment; tags in
job_tags; and locations (when a result carries any — Decider results never do)
reuse JVN's existing Tier-2 writer (persist_llm_result), so they converge on the
same locations/job_locations tables and the same normalization_status='done'
bookkeeping.

No function here commits — the caller owns the transaction.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from types import MappingProxyType
from typing import Any

from psycopg2.extensions import connection as Connection

from scripts.shared.database import recompute_search_text_for

from .llm_client import CanonicalLocation
from .location_normalization import normalize_string, persist_llm_result

logger = logging.getLogger(__name__)

# Must match the seeded job_categories / job_levels dimensions + the Decider
# rubric's options (``Rubric.validate`` refuses a rubric that disagrees). An
# out-of-enum value is nulled (never fails the row) so a taxonomy drift degrades
# to "unlabelled", not a dropped write.
#
# SEVEN categories. `project_manager` was retired by the
# `retire_project_manager_category` migration: it had been an orphan, seeded in
# the dimension and listed here but ABSENT from the enricher's own
# `taxonomy.CATEGORIES` for months, which nothing caught because every guard was
# intra-repo. `design` was added by the `add_design_category` migration (Decider
# rubric r6): people who design the product without shipping production code.
CATEGORY_SLUGS = frozenset(
    {
        "software_engineering",
        "hardware_engineer",
        "product_manager",
        "design",
        "data_scientist",
        "growth",
        "business_ops",
    }
)
LEVEL_SLUGS = frozenset({"intern", "new_grad", "entry", "mid", "senior", "senior_plus", "manager"})

# Slugs THIS repo still accepts that the enricher's current taxonomy no longer defines.
# The two live in different repos and are documented as needing to match exactly; they
# do not. JVN carries 7 categories (here, in the seeded ``job_categories`` dimension,
# and in the frontend's enrichment constants); the enricher's SKILL.md taxonomy v6
# carries 6, without ``project_manager``. Prod confirms the direction — 21,933 enriched
# rows across 6 distinct categories and zero ``project_manager``.
#
# Accepted rather than dropped: nulling it would discard a real label the moment an
# older enricher build sends one, and the seeded dimension + the frontend dropdown both
# still know the slug. But it rides the SAME ``warnings[]`` channel as an invalid facet,
# because the failure mode here is identical to the one that channel exists for — a
# taxonomy disagreement that is invisible for weeks. ``_valid`` already covers the other
# direction (a slug we do not know is nulled AND warned); this is the direction where
# both sides look fine individually and disagree anyway.
#
# Emptying this set is the correct fix once the two taxonomies are reconciled — either
# the enricher regains ``project_manager`` or JVN retires it in a migration.
# EMPTIED by SCHEMA-11 (this PR), which is the exact condition the note above
# names: JVN has now retired ``project_manager`` in a migration, so the slug is
# gone from ``CATEGORY_SLUGS``, from the seeded ``job_categories`` dimension and
# from the frontend fallback. The accept-and-warn branch below is therefore
# unreachable for it, and keeping it populated would be actively unsafe — the
# branch WRITES the value, and ``job_listings.enrichment_category`` FKs onto
# ``job_categories.slug``, whose row this PR deletes. An old enricher build
# sending it now gets the ordinary invalid-facet path: nulled, and warned.
# The mechanism is kept (empty) because the next cross-repo drift will need it.
LEGACY_CATEGORY_SLUGS: frozenset[str] = frozenset()

# --- Subcategories (the second dimension) -----------------------------------
#
# THE ONE SOURCE OF TRUTH for which subcategories exist and which category each
# belongs to. Everything else is derived from it (`SUBCATEGORY_SLUGS`,
# `SUBCATEGORY_PARENT_BY_SLUG`) or checked against it: the seed migrations
# (`job_subcategories`, whose `parent_slug` must match), `taxonomy.json`, the
# frontend fallback constant and the Decider rubric
# (`api/data/decider_rubric.json`). `TestTaxonomyParity` and
# `test_taxonomy_artifact.py` assert that.
#
# Five categories have subcategories; `product_manager` and `data_scientist`
# have none, so a job in either may not carry any (the parent constraint an
# array column has no FK to express — enforced here or nowhere).
#
# A slug belongs to exactly ONE category (`job_subcategories.slug` is the PK),
# so a slug alone names its parent.
SUBCATEGORIES_BY_CATEGORY: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "software_engineering": frozenset(
            {
                "ai_engineering",
                "ai_research",
                "backend",
                "data_engineering",
                "devops_sre",
                "embedded_systems",
                "forward_deployed",
                "frontend",
                "full_stack",
                "growth_engineering",
                "infrastructure_platform",
                "low_level_systems",
                "ml_engineering",
                "mobile",
                "product_engineering",
                "qa_testing",
                "quantitative",
                "robotics_autonomy",
                "security",
            }
        ),
        "hardware_engineer": frozenset(
            {
                "electrical_hardware",
                "hardware_test",
                "manufacturing_process",
                "mechanical",
                "rf_wireless",
                "silicon_design",
                "silicon_verification",
                "systems_engineering",
            }
        ),
        "design": frozenset(
            {
                "product_design",
                "ux_research",
            }
        ),
        "growth": frozenset(
            {
                "brand_content_comms",
                "demand_gen_field",
                "performance_lifecycle",
                "product_marketing",
            }
        ),
        "business_ops": frozenset(
            {
                "accounting",
                "customer_success_support",
                "finance",
                "legal_compliance",
                "program_project_mgmt",
                "recruiting",
                "sales",
                "solutions_engineering",
                "supply_chain_procurement",
            }
        ),
    }
)

# Derived — never edit these by hand.
SUBCATEGORY_SLUGS: frozenset[str] = frozenset().union(*SUBCATEGORIES_BY_CATEGORY.values())
SUBCATEGORY_PARENT_BY_SLUG: Mapping[str, str] = MappingProxyType(
    {
        slug: category
        for category, slugs in SUBCATEGORIES_BY_CATEGORY.items()
        for slug in slugs
    }
)


def subcategories_for(category: str | None) -> frozenset[str]:
    """The subcategory slugs a job of ``category`` may carry (empty: none)."""
    if category is None:
        return frozenset()
    return SUBCATEGORIES_BY_CATEGORY.get(category, frozenset())

# A job gets at most two subcategories, ORDERED: index 0 is the primary.
# Past this, the array is truncated with a warning (never a 422).
MAX_SUBCATEGORIES = 2

# The five legal values of `job_listings.enrichment_subcategory_source`, and
# nothing else. `backfill_failed` is deliberately NOT here: a failed backfill
# row stays NULL (still in the queue) with only its attempt counter bumped, so
# it has no source.
#   rule     - deterministic title/tag regex, no model call
#   classify - live Tier-1 enrichment tick
#   backfill - Tier-2 bulk backfill drain
#   judge    - the judge overwrote the classifier's answer
#   human    - an admin correction; ALSO the value the bulk write path treats
#              as a per-field lock
SUBCATEGORY_SOURCES = frozenset({"rule", "classify", "backfill", "judge", "human"})
DEFAULT_SUBCATEGORY_SOURCE = "classify"

# Query-time filter expansion, keyed on the SELECTED slug and running in the
# same direction as `database._LEVEL_FILTER_EXPANSION`: picking Frontend also
# matches Full Stack roles. Deliberately ONE-WAY — selecting Full Stack stays
# exact. `services/database.py` imports this rather than re-declaring it, so
# there is one expansion rule, not two that can drift.
SUBCATEGORY_FILTER_EXPANSION: dict[str, tuple[str, ...]] = {
    "frontend": ("frontend", "full_stack"),
    "backend": ("backend", "full_stack"),
}

# Bounds on what one result may persist into the public read path
# (job_tags feeds every /api/jobs row via the tags subquery). Extras are
# truncated with a warning — degraded, never a dropped batch, mirroring the
# facet soft-nulling contract.
MAX_TAGS_PER_JOB = 16
MAX_TAG_LENGTH = 60


def _valid(
    value: Any, allowed: frozenset[str], job_id: str, facet: str, warnings: list[str]
) -> str | None:
    if value is None:
        return None
    if value in allowed:
        if facet == "category" and value in LEGACY_CATEGORY_SLUGS:
            logger.warning(
                "enrichment: accepted legacy %s=%r for job %s — not in the enricher's "
                "current taxonomy", facet, value, job_id,
            )
            warnings.append(
                f"legacy {facet} {value!r} accepted (not in the enricher's current "
                "taxonomy — the two allowlists have drifted)"
            )
        return str(value)
    logger.warning("enrichment: dropping invalid %s=%r for job %s", facet, value, job_id)
    # Also returned to the caller, which logs it and counts nulled facets on
    # the tick — silently-nulled facets are how taxonomy drift stays invisible
    # for weeks.
    warnings.append(f"invalid {facet} {value!r} nulled (not in taxonomy)")
    return None


class _Unset:
    """Sentinel for "the payload did not carry this key at all"."""

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<UNSET>"


_UNSET = _Unset()


def _valid_source(value: Any, job_id: str, warnings: list[str]) -> str:
    """Soft-null an out-of-enum source to the default, never a 422."""
    if value is None:
        return DEFAULT_SUBCATEGORY_SOURCE
    text = str(value).strip().lower()
    if text in SUBCATEGORY_SOURCES:
        return text
    logger.warning(
        "enrichment: dropping invalid subcategory_source=%r for job %s", value, job_id
    )
    warnings.append(
        f"invalid subcategory_source {value!r} defaulted to "
        f"{DEFAULT_SUBCATEGORY_SOURCE!r}"
    )
    return DEFAULT_SUBCATEGORY_SOURCE


def _valid_subcategories(
    value: Any, category: str | None, job_id: str, warnings: list[str]
) -> Any:
    """Resolve one payload's `subcategories` into what the column should hold.

    Returns `_UNSET` (leave the column alone), `None` (never evaluated — the
    backfill queue), or a list (possibly empty, which is TERMINAL).

    The order of the branches is the contract:

    1. **The parent check runs FIRST and UNCONDITIONALLY**, ahead of the
       key-absent check. A job whose resolved category has no subcategories
       (`product_manager`, `data_scientist`, or a NULL/invalid category) cannot
       carry any. This is the constraint an array column has no FK to express,
       so it is enforced here or nowhere. Checking `_UNSET` first would let a
       keyless payload that RECLASSIFIES a job leave the old array behind.
    2. `_UNSET` when the key is absent on a row whose category has
       subcategories. "Leave the column alone" is only safe while the stored
       array belongs to this category, so `apply_result` re-checks the stored
       slugs against the new category and NULLs a stale array.
    3. A scalar is promoted to a one-element list with a warning rather than
       rejected — the item must never route to `failed[]` over this field.
    4. A list is stripped/lowered; non-strings, unknown slugs AND slugs of
       another category are dropped with the `_valid()` warning shape, DEDUPED
       PRESERVING ORDER (index 0 is the primary specialty, so `set()` would be a
       coin flip), and truncated past MAX_SUBCATEGORIES. It may legitimately come
       back `[]` — "we looked, and nothing applies" — and `[]` is NOT the same
       answer as `None`.
    5. `full_stack` suppresses `frontend`/`backend`: a full-stack role is not
       usefully also tagged one of its halves, and the read-side expansion
       already makes the Frontend filter match it.
    """
    allowed = subcategories_for(category)
    if not allowed:
        # Warn only when the payload actually SENT something to drop. `_UNSET`
        # is truthy, so a bare `if value:` would fire this on every row of a
        # keyless payload — pure noise in the warnings.
        if value is not _UNSET and value:
            warnings.append(
                f"subcategories dropped: category {category!r} has no subcategories"
            )
        return None
    if value is _UNSET:
        return _UNSET
    if value is None:
        return None
    if not isinstance(value, list):
        warnings.append(f"subcategories scalar {value!r} promoted to a single-item list")
        value = [value]

    cleaned: list[str] = []
    for raw in value:
        if not isinstance(raw, str):
            logger.warning(
                "enrichment: dropping non-string subcategory %r for job %s", raw, job_id
            )
            warnings.append(f"invalid subcategory {raw!r} dropped (not a string)")
            continue
        slug = raw.strip().lower()
        if not slug:
            continue
        if slug not in allowed:
            logger.warning(
                "enrichment: dropping invalid subcategory=%r for job %s", raw, job_id
            )
            if slug in SUBCATEGORY_SLUGS:
                warnings.append(
                    f"invalid subcategory {slug!r} dropped (belongs to "
                    f"{SUBCATEGORY_PARENT_BY_SLUG[slug]!r}, not {category!r})"
                )
            else:
                warnings.append(f"invalid subcategory {slug!r} dropped (not in taxonomy)")
            continue
        if slug in cleaned:              # order-preserving dedupe; NEVER set()
            continue
        cleaned.append(slug)

    if "full_stack" in cleaned:
        suppressed = [s for s in cleaned if s in ("frontend", "backend")]
        if suppressed:
            warnings.append(
                f"subcategories {suppressed} suppressed by 'full_stack'"
            )
            cleaned = [s for s in cleaned if s not in ("frontend", "backend")]

    if len(cleaned) > MAX_SUBCATEGORIES:
        warnings.append(
            f"subcategories truncated to {MAX_SUBCATEGORIES} (got {len(cleaned)})"
        )
        cleaned = cleaned[:MAX_SUBCATEGORIES]

    # NOTE: an all-invalid list lands here as `[]`, NOT `None`. The enricher DID
    # evaluate the row; it just produced nothing this taxonomy recognizes.
    return cleaned


def apply_result(
    conn: Connection, result: dict[str, Any], *, require_judge_pass: bool
) -> list[str]:
    """Apply one enrichment result. Raises on malformed input so the caller's
    SAVEPOINT rolls back just this row.

    Returns the row's degradation warnings (facet nulled, tags truncated,
    human-correction skip); the caller logs them and counts nulled facets on the
    tick, so taxonomy drift is observable instead of silent."""
    warnings: list[str] = []
    job_id = result["job_listing_id"]
    # job_listings' PK is the COMPOSITE (source_id, id); `id` is NOT globally
    # unique, so every job_listings UPDATE below keys on BOTH columns. A
    # missing source_id is a per-row failure (rolled back by the caller's
    # SAVEPOINT), never a guess.
    source_id = result.get("source_id")
    if not source_id:
        raise ValueError(f"missing source_id for job_listing_id={job_id!r}")
    judge = result.get("judge") or {}
    needs_human = bool(judge.get("needs_human", False))
    # A judge (when one ran) already applied its corrections; publish unless the
    # JVN-side gate is on AND this row is flagged for a human.
    publish = (not require_judge_pass) or (not needs_human)

    category = _valid(result.get("category"), CATEGORY_SLUGS, job_id, "category", warnings)
    level = _valid(result.get("level"), LEVEL_SLUGS, job_id, "level", warnings)
    # `_UNSET` when the caller's dict has no `subcategories` key at all. The
    # caller pops the key when Pydantic reports it unset, so "absent" survives
    # `model_dump()` — which otherwise flattens absent and null into the same
    # `None`.
    subcategories = _valid_subcategories(
        result.get("subcategories", _UNSET), category, job_id, warnings
    )
    # Tags follow the same absent-vs-sent rule: a result that OMITS the key
    # leaves job_tags alone. The Decider only classifies, so it omits it — a
    # relabel of an old-model row must not delete the tags that row's keyword
    # search (search_text) still matches on.
    tags_provided = "tags" in result

    cur = conn.cursor()
    try:
        # 0. Human-correction guard: a row an admin has corrected is LOCKED
        #    against automated overwrite — a human label must outlive any later
        #    agent re-write (reenrich sweeps, duplicate deliveries, taxonomy
        #    re-runs). The item still counts as written (so the caller does not
        #    retry it); the warning says why nothing changed.
        #    Only the admin re-enrich action (which clears human_corrected_at)
        #    reopens the row.
        #    The same read gives the stored category + array, which a keyless
        #    (`_UNSET`) payload needs below.
        cur.execute(
            "SELECT je.human_corrected_at, jl.enrichment_category, "
            "jl.enrichment_subcategories "
            "FROM job_listings jl "
            "LEFT JOIN job_enrichment je "
            "  ON je.source_id = jl.source_id AND je.job_listing_id = jl.id "
            "WHERE jl.source_id = %s AND jl.id = %s",
            (source_id, job_id),
        )
        guard_row = cur.fetchone()
        stored = guard_row["enrichment_subcategories"] if guard_row else None
        if (
            subcategories is _UNSET
            and stored
            and not set(stored) <= subcategories_for(category)
        ):
            # A keyless payload may only "leave the column alone" while the
            # stored slugs belong to the row's NEW category. A reclassified row
            # would otherwise keep another category's specialties.
            warnings.append(
                f"stored subcategories {list(stored)} cleared: not valid for "
                f"category {category!r}"
            )
            subcategories = None
        subcategory_source = (
            None
            if subcategories is _UNSET or subcategories is None
            else _valid_source(result.get("subcategory_source"), job_id, warnings)
        )
        # ⚠ `is _UNSET` FIRST — `_UNSET` is a plain object() sentinel and
        # therefore TRUTHY, so a bare `not subcategories` lets it through.
        # Without this guard the plain-INSERT arm below (which has no `CASE
        # WHEN` protecting it, unlike the ON CONFLICT arm) writes a confidence
        # beside a NULL array on a first-time-enriched row whose payload carried
        # `subcategoryConfidence` and no `subcategories` key.
        subcategory_confidence = (
            None
            if subcategories is _UNSET or not subcategories
            else result.get("subcategory_confidence")
        )
        if guard_row and guard_row["human_corrected_at"] is not None:
            # PER-FIELD UNLOCK. The lock is still absolute for category, level,
            # tags and the audit payload. It is NOT absolute for subcategories on
            # a row whose array is NULL, and the reason is a fact about time: the
            # human corrected this row BEFORE subcategories existed, so a NULL
            # array is provably not a human decision — there was nothing to
            # decide. Refusing here would permanently exclude the human-labelled
            # pool from the backfill, which is exactly the pool the eval gate is
            # built on. Only when the result agrees with the human's category:
            # the slugs were validated against the RESULT's category, and the
            # locked row keeps the human's.
            if (
                subcategories is not _UNSET
                and subcategories is not None
                and guard_row["enrichment_subcategories"] is None
                and guard_row["enrichment_category"] == category
            ):
                cur.execute(
                    "UPDATE job_listings SET enrichment_subcategories = %s::text[], "
                    "enrichment_subcategory_source = %s "
                    "WHERE source_id = %s AND id = %s",
                    (subcategories, subcategory_source, source_id, job_id),
                )
                cur.execute(
                    "UPDATE job_enrichment SET subcategory_confidence = %s "
                    "WHERE source_id = %s AND job_listing_id = %s",
                    (subcategory_confidence, source_id, job_id),
                )
                logger.info(
                    "enrichment: human-corrected (source_id=%s, id=%s) — wrote "
                    "subcategories only (array was NULL)",
                    source_id, job_id,
                )
                warnings.append(
                    "human-corrected: wrote subcategories only (facets locked)"
                )
                return warnings
            logger.info(
                "enrichment: skipping (source_id=%s, id=%s) — human-corrected at %s",
                source_id, job_id, guard_row["human_corrected_at"],
            )
            warnings.append("skipped: human-corrected (facets locked)")
            return warnings
        # 1. Audit / heavy payload (1:1 side table). Keyed on the composite
        #    (source_id, job_listing_id) — `id` is not globally unique, so an
        #    upsert on job_listing_id alone could collapse a different source's row.
        cur.execute(
            """
            INSERT INTO job_enrichment (
                source_id, job_listing_id, clean_description, classify_confidence,
                classify_reasoning, taxonomy_version, judged, judge_passed,
                judge_confidence, judge_notes, needs_human, subcategory_confidence,
                enriched_at
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now())
            ON CONFLICT (source_id, job_listing_id) DO UPDATE SET
                clean_description = EXCLUDED.clean_description,
                classify_confidence = EXCLUDED.classify_confidence,
                classify_reasoning = EXCLUDED.classify_reasoning,
                taxonomy_version = EXCLUDED.taxonomy_version,
                judged = EXCLUDED.judged,
                judge_passed = EXCLUDED.judge_passed,
                judge_confidence = EXCLUDED.judge_confidence,
                judge_notes = EXCLUDED.judge_notes,
                needs_human = EXCLUDED.needs_human,
                -- Guarded on whether the payload carried subcategories at all.
                -- Without the CASE, an ordinary v6 tick (no subcategories key)
                -- would wipe a backfilled confidence to NULL while `_UNSET`
                -- carefully preserved the array beside it — the two columns
                -- would then disagree about the same decision.
                subcategory_confidence = CASE WHEN %s
                    THEN EXCLUDED.subcategory_confidence
                    ELSE job_enrichment.subcategory_confidence END,
                enriched_at = now()
            """,
            (
                source_id,
                job_id,
                result.get("clean_description"),
                result.get("classify_confidence"),
                result.get("classify_reasoning"),
                result.get("taxonomy_version"),
                bool(judge.get("judged", False)),
                judge.get("passed"),
                judge.get("confidence"),
                judge.get("notes"),
                needs_human,
                subcategory_confidence,
                subcategories is not _UNSET,
            ),
        )

        # 2. Facets on job_listings + tags — only when published. Keyed on the
        #    composite PK (source_id, id).
        if publish:
            set_parts = [
                "enrichment_category = %s",
                "enrichment_level = %s",
                "enrichment_status = 'done'",
                "enrichment_claimed_at = NULL",
            ]
            params: list[Any] = [category, level]
            if subcategories is not _UNSET:
                # The ::text[] cast is REQUIRED. psycopg2 renders an empty list
                # untyped and Postgres raises "cannot determine type of empty
                # array" — and `[]` is a state this path has to be able to write.
                set_parts.append("enrichment_subcategories = %s::text[]")
                params.append(subcategories)
                set_parts.append("enrichment_subcategory_source = %s")
                params.append(subcategory_source)
            params.extend([source_id, job_id])
            cur.execute(
                "UPDATE job_listings SET "  # noqa: S608 — set_parts is a literal allowlist
                + ", ".join(set_parts)
                + " WHERE source_id = %s AND id = %s",
                tuple(params),
            )
            # A well-formed but nonexistent/stale (source_id, id) matches 0 rows.
            # Raise so the caller's SAVEPOINT rolls back the already-inserted
            # job_enrichment audit row (+ tags) — no orphan side-table rows, no
            # false `written`; the item routes to per-row failed[] instead.
            if cur.rowcount == 0:
                raise ValueError(
                    f"no job_listings row for (source_id={source_id!r}, "
                    f"id={job_id!r}) — nothing updated"
                )
            tags = (result.get("tags") or []) if tags_provided else []
            if tags_provided:
                cur.execute(
                    "DELETE FROM job_tags WHERE source_id = %s AND job_listing_id = %s",
                    (source_id, job_id),
                )
            seen: set[str] = set()
            for tag in tags:
                t = str(tag).strip().lower()
                if not t or t in seen:
                    continue
                if len(t) > MAX_TAG_LENGTH:
                    warnings.append(f"tag dropped (> {MAX_TAG_LENGTH} chars): {t[:40]!r}…")
                    continue
                if len(seen) >= MAX_TAGS_PER_JOB:
                    warnings.append(
                        f"tags truncated to {MAX_TAGS_PER_JOB} (got {len(tags)})"
                    )
                    break
                seen.add(t)
                cur.execute(
                    "INSERT INTO job_tags (source_id, job_listing_id, tag) "
                    "VALUES (%s, %s, %s) "
                    "ON CONFLICT (source_id, job_listing_id, tag) DO NOTHING",
                    (source_id, job_id, t),
                )
        else:
            # Demote to needs_human: also NULL the facets + drop the tags so a row
            # previously published 'done' doesn't retain stale published facets
            # after being re-flagged for a human.
            cur.execute(
                "UPDATE job_listings SET enrichment_category = NULL, enrichment_level = NULL, "
                "enrichment_subcategories = NULL, enrichment_subcategory_source = NULL, "
                "enrichment_status = 'needs_human', enrichment_claimed_at = NULL "
                "WHERE source_id = %s AND id = %s",
                (source_id, job_id),
            )
            # Same 0-row guard as the publish branch: a nonexistent/stale
            # (source_id, id) must fail the row (rolling back the audit insert),
            # not silently demote nothing while counting as `written`.
            if cur.rowcount == 0:
                raise ValueError(
                    f"no job_listings row for (source_id={source_id!r}, "
                    f"id={job_id!r}) — nothing updated"
                )
            cur.execute(
                "DELETE FROM job_tags WHERE source_id = %s AND job_listing_id = %s",
                (source_id, job_id),
            )
        # Perf Wave 2: search_text (the denormalized keyword haystack) folds in
        # job_tags, so recompute it in this SAME transaction now that the tag set
        # for this row is settled — published tags inserted, or demote/lock dropped
        # them. The row is guaranteed to exist here (both UPDATEs above raise on 0
        # rows). primary_country is NOT touched here — it tracks job_locations,
        # which persist_llm_result below refreshes when a location is present.
        recompute_search_text_for(cur, source_id, job_id)
    finally:
        cur.close()

    # 3. Locations — reuse the existing Tier-2 write path in its OWN nested
    #    savepoint, AFTER labels+status are committed to this row. A malformed or
    #    failing locations[] element (CanonicalLocation validators, persist
    #    errors) must degrade to "labels persisted, row still done, location
    #    skipped + warning" — it must NEVER roll back the good facets/tags above.
    raw_location = result.get("raw_location")
    loc_dicts = result.get("locations") or []
    if raw_location and loc_dicts:
        loc_cur = conn.cursor()
        try:
            loc_cur.execute("SAVEPOINT enr_loc")
            # `loc_dicts` is truthy here (non-empty), so persist_llm_result's
            # avg-confidence divide never hits an empty sequence (ZeroDivision).
            locations = [CanonicalLocation(**loc) for loc in loc_dicts]
            persist_llm_result(conn, job_id, normalize_string(raw_location), locations)
            loc_cur.execute("RELEASE SAVEPOINT enr_loc")
        except Exception as exc:  # noqa: BLE001 — a bad location must not nuke labels
            loc_cur.execute("ROLLBACK TO SAVEPOINT enr_loc")
            # exc_info=True captures the traceback: a CanonicalLocation validation
            # error is expected/benign, but a psycopg2 or programming error hiding
            # in this subset must be debuggable, not just str()'d away.
            logger.warning(
                "enrichment: skipping locations for job %s (labels kept, row still "
                "done): %s",
                job_id, exc, exc_info=True,
            )
            warnings.append("locations skipped (persist failed; labels kept)")
        finally:
            loc_cur.close()
    elif bool(raw_location) != bool(loc_dicts):
        # Exactly one of raw_location / locations[] is present — can't persist a
        # location without both. Skip + warn (row still done with its labels)
        # rather than silently dropping the half we got.
        logger.warning(
            "enrichment: partial location for job %s (raw_location=%s, locations=%s); "
            "skipping location persist",
            job_id, bool(raw_location), bool(loc_dicts),
        )
        warnings.append("partial location (raw_location XOR locations[]) skipped")
    return warnings
