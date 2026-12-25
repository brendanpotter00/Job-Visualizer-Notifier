"""Admin + internal SQL for observing/steering the enrichment pipeline.

Backs the admin enrichment endpoints (summary / labelled-jobs listing / correct
/ re-enrich / subcategory reset), the jobs facets catalog (``get_facets``) and
the Decider task's tick (``record_tick``). Read functions are SELECT-only and
never commit (``conn.rollback()`` in a ``finally`` so the pooled connection is
never left mid-transaction; ``get_facets`` leaves that to ``get_db``, see its
docstring); the mutation functions own their commit/rollback like
``location_admin``.

Search-path correctness: table-existence guards use ``to_regclass`` so they
behave identically inside the per-worker test schema and prod (mirrors
``location_monitor`` — see that module's docstring for why the probe must be
non-raising on a non-autocommit connection).
"""

from __future__ import annotations

import logging
import re
from typing import Any

import psycopg2
from psycopg2.extensions import connection as Connection

from scripts.shared.database import recompute_search_text_for

from .company_categories import list_company_category_facets
from .custom_companies_service import EFFECTIVE_DISPLAY_NAME_SQL
from .db_rows import scalar
from .enrichment_writer import (
    CATEGORY_SLUGS,
    LEVEL_SLUGS,
    MAX_SUBCATEGORIES,
    MAX_TAGS_PER_JOB,
    SUBCATEGORIES_BY_CATEGORY,
    SUBCATEGORY_SLUGS,
    SUBCATEGORY_SOURCES,
    subcategories_for,
)

logger = logging.getLogger(__name__)

# The claimable-description predicate used by the claim
# (services/enrichment_claim.py). COALESCE
# across the real per-ATS storage shapes (verified against prod 2026-07-12):
# Ashby/Lever store description_html, Greenhouse under 'content', Gem under
# 'content_html', the Apple/Microsoft scrapers under 'description', and the
# Google scraper's "About the job" narrative
# under 'about_the_job' (NULLIF drops the empties so they fall through to
# title-only rather than a blank description). Workday carries a description_html
# key whose VALUE is JSON null (->> maps it to SQL NULL, falling through).
# Without the COALESCE only ~17% of OPEN prod rows were claimable; missing
# content_html/about_the_job left gem_api + google_scraper permanently invisible.
#
# The WRITE side of the same question is ``job_details.has_description``, which is what
# the ATS clients now set ``details_scraped`` from. Kept as a literal here rather than
# generated from ``DESCRIPTION_KEYS`` (this string is the claim predicate for the whole
# enrichment pipeline and is not worth making computed);
# ``test_details_scraped_truthfulness.py`` fails if the two key sets drift apart.
DESCRIPTION_SQL = (
    "COALESCE(details->>'description_html', details->>'content', "
    "details->>'content_html', details->>'description', "
    "NULLIF(details->>'about_the_job', ''))"
)


class CorrectionError(Exception):
    """Invalid correction input (unknown slug / unknown job). Router maps to
    409/404 — an admin in a stale UI deserves an explicit error, never the
    agent-path's silent soft-nulling."""

    def __init__(self, message: str, *, not_found: bool = False) -> None:
        super().__init__(message)
        self.not_found = not_found


def _regclass(cur: Any, name: str) -> bool:
    cur.execute("SELECT to_regclass(%s) AS oid", (name,))
    return scalar(cur.fetchone(), "oid") is not None


# --- The current labeller's output: summary + labelled-jobs listing ----------
#
# "Labelled" means labelled by the CURRENT labeller, the backend Decider task.
# It stamps `job_enrichment.taxonomy_version` with `Rubric.provenance`
# (`<model>+<rubric version>.<hash>`, e.g. `pplx-decider-v1.3+r3.051c3afe4f`),
# and every Decider model id starts with this prefix. The retired laptop
# enricher's qwen/Claude labels carry other stamps (`v4+…`, `v6+…`, `v7+…`) and
# are not counted. No `_` in the prefix: it is a LIKE wildcard.
DECIDER_TAXONOMY_PREFIX = "pplx-"

# A labelled row whose `classify_confidence` is BELOW this is low confidence.
# 0.7 itself is not. Note the Decider clamps a label made without a
# description to 0.5 when the title states no level, so a row can sit here with
# confident category and level probabilities; `parse_decider_confidences` is how
# the page tells them apart.
LOW_CONFIDENCE_THRESHOLD = 0.7

_LABELLED_FROM = (
    "FROM job_enrichment je "
    "JOIN job_listings jl ON jl.source_id = je.source_id AND jl.id = je.job_listing_id "
)
_LABELLED_WHERE = (
    "jl.status = 'OPEN' AND jl.enrichment_status = 'done' "
    "AND jl.enrichment_category IS NOT NULL "
    "AND je.taxonomy_version LIKE %s"
)
_LOW_CONFIDENCE_WHERE = (
    "je.human_corrected_at IS NULL AND je.classify_confidence < %s"
)

# `reasoning()` in services/decider/labels.py writes one fixed line, e.g.
#   decider r3: category business_ops 0.99; level mid 0.29; subcategories ...
# A probability is formatted `{:.2f}`, or `?` when Decider gave none.
_DECIDER_REASONING_RE = re.compile(
    r"^decider \S+: category [a-z_]+ (?P<category>\d+(?:\.\d+)?|\?); "
    r"level [a-z_]+ (?P<level>\d+(?:\.\d+)?|\?);"
)


def _prefix_pattern() -> str:
    return DECIDER_TAXONOMY_PREFIX + "%"


def parse_decider_confidences(reasoning: str | None) -> tuple[float | None, float | None]:
    """(category, level) top-option probabilities from a Decider reasoning line.

    `None` for a `?` value, and both `None` when the line is not in the
    Decider's format. They show WHICH half of `classify_confidence` (the lower
    of the two) the model was unsure about."""
    match = _DECIDER_REASONING_RE.match(reasoning or "")
    if match is None:
        return None, None

    def value(raw: str) -> float | None:
        return None if raw == "?" else float(raw)

    return value(match["category"]), value(match["level"])


def _subcategory_breakdown(cur: Any) -> dict[str, dict[str, Any]]:
    """Per category that HAS subcategories: labelled and low-confidence counts
    for each of its subcategories, plus the "none" bucket (array NULL or empty).

    `unnest` under a LEFT JOIN LATERAL gives one row per (job, slug) and one
    NULL-slug row for a job with no slugs, so a job with two subcategories is
    counted under BOTH. The rows of one category can therefore add up to more
    than the category. A slug that does not belong to the row's category (the
    writer never stores one) is left out rather than invented as a row the
    jobs listing would 422."""
    cur.execute(
        "SELECT jl.enrichment_category AS category, s.slug AS slug, "
        "COUNT(*) AS labelled, "
        f"COUNT(*) FILTER (WHERE {_LOW_CONFIDENCE_WHERE}) AS low_confidence "
        f"{_LABELLED_FROM}"
        "LEFT JOIN LATERAL unnest(jl.enrichment_subcategories) AS s(slug) ON true "
        f"WHERE {_LABELLED_WHERE} AND jl.enrichment_category = ANY(%s) "
        "GROUP BY jl.enrichment_category, s.slug",
        (LOW_CONFIDENCE_THRESHOLD, _prefix_pattern(), sorted(SUBCATEGORIES_BY_CATEGORY)),
    )
    out: dict[str, dict[str, Any]] = {
        category: {"subcategories": [], "no_subcategory": {"labelled": 0, "low_confidence": 0}}
        for category in SUBCATEGORIES_BY_CATEGORY
    }
    for r in cur.fetchall():
        bucket = out[r["category"]]
        counts = {"labelled": int(r["labelled"]), "low_confidence": int(r["low_confidence"])}
        if r["slug"] is None:
            bucket["no_subcategory"] = counts
        elif r["slug"] in SUBCATEGORIES_BY_CATEGORY[r["category"]]:
            bucket["subcategories"].append({"slug": r["slug"], **counts})
    for bucket in out.values():
        bucket["subcategories"].sort(key=lambda c: (-c["labelled"], c["slug"]))
    return out


def get_labelling_summary(conn: Connection) -> dict[str, Any]:
    """How many OPEN jobs the Decider has labelled, and how many of those are
    low confidence, overall, per category and per subcategory (snake_case
    keys; the router's Pydantic model camelCases them). Categories with no
    labelled rows are left out; the rest are ordered by labelled DESC, then
    slug, and so are each category's subcategories.

    A category WITH subcategories carries `subcategories` (only the ones with
    labelled rows) and a `no_subcategory` bucket (always present, possibly
    zero). A category without them carries `[]` and `None`, and `None` is how
    a caller tells the two apart."""
    cur = conn.cursor()
    try:
        cur.execute("SELECT COUNT(*) AS n FROM job_listings WHERE status = 'OPEN'")
        open_total = int(scalar(cur.fetchone(), "n") or 0)
        cur.execute(
            "SELECT jl.enrichment_category AS slug, COUNT(*) AS labelled, "
            f"COUNT(*) FILTER (WHERE {_LOW_CONFIDENCE_WHERE}) AS low_confidence "
            f"{_LABELLED_FROM}"
            f"WHERE {_LABELLED_WHERE} "
            "GROUP BY jl.enrichment_category "
            "ORDER BY labelled DESC, slug ASC",
            (LOW_CONFIDENCE_THRESHOLD, _prefix_pattern()),
        )
        category_rows = cur.fetchall()
        breakdown = _subcategory_breakdown(cur)
        categories = [
            {
                "slug": r["slug"],
                "labelled": int(r["labelled"]),
                "low_confidence": int(r["low_confidence"]),
                **breakdown.get(r["slug"], {"subcategories": [], "no_subcategory": None}),
            }
            for r in category_rows
        ]
        return {
            "open_total": open_total,
            "labelled": sum(c["labelled"] for c in categories),
            "low_confidence": sum(c["low_confidence"] for c in categories),
            "threshold": LOW_CONFIDENCE_THRESHOLD,
            "categories": categories,
        }
    finally:
        cur.close()
        conn.rollback()


# --- The labelled-jobs listing ------------------------------------------------
#
# Every sort key the listing accepts, mapped to the column of the paging
# subquery it orders by. Client input only ever picks a KEY from this map; the
# SQL text is always one of these literals.
JOB_SORT_COLUMNS: dict[str, str] = {
    "score": "classify_confidence",
    "subcategory": "shown_subcategory_confidence",
    "posted": "first_seen_at",
}
JOB_SORT_DIRECTIONS: dict[str, str] = {"asc": "ASC", "desc": "DESC"}

_SLUG_RE = re.compile(r"^[a-z_]+$")


class EnrichmentQueryError(ValueError):
    """A jobs-listing request that names an impossible selection (a
    subcategory of another category, "no subcategory" for a category that has
    none) or an unknown sort. The router maps it to a 422."""


def subcategory_probability_pattern(slug: str) -> str:
    """A Postgres regex whose one capture group is ``slug``'s own probability
    in a Decider reasoning line.

    `decider.labels.reasoning()` lists every decided slug with its probability,
    e.g. ``...; subcategories sales 0.85, accounting 0.40`` and maybe a
    ``(shipped [...])`` note. The pattern walks the list item by item from
    ``; subcategories `` so it never matches inside a longer slug or inside the
    note (whose slugs carry quotes and no number). A slug missing from the
    list, or listed with ``?``, does not match, which reads as NULL in SQL.
    Verified against every labelled prod row on 2026-11-29: the primary slug's
    parsed value matches the stored ``subcategory_confidence`` (to the two
    places the line is written with) on all 23,092.

    ``slug`` must be a known subcategory: it is part of the pattern text."""
    if slug not in SUBCATEGORY_SLUGS or not _SLUG_RE.match(slug):
        raise EnrichmentQueryError(f"unknown subcategory {slug!r}")
    return (
        r"; subcategories (?:[a-z_]+ (?:\d+(?:\.\d+)?|\?), )*"
        + slug
        + r" (\d+(?:\.\d+)?)"
    )


def _job_order_by(sort: str, direction: str, prefix: str = "") -> str:
    """ORDER BY text for the listing, from the two allowlists only.

    NULLS LAST in both directions, so a row with nothing to sort on (no
    subcategory, no parsed probability) always sits at the end. The tail is
    the composite primary key: scores tie constantly (every clamped label
    is exactly 0.5), and OFFSET paging over an unspecified order repeats some
    rows and hides others. Score and subcategory sorts break ties newest
    posted first."""
    try:
        column = JOB_SORT_COLUMNS[sort]
        sql_dir = JOB_SORT_DIRECTIONS[direction]
    except KeyError:
        raise EnrichmentQueryError(f"unknown sort {sort!r} {direction!r}") from None
    p = prefix
    if sort == "posted":
        return (
            f"{p}{column} {sql_dir} NULLS LAST, "
            f"{p}source_id {sql_dir}, {p}job_listing_id {sql_dir}"
        )
    return (
        f"{p}{column} {sql_dir} NULLS LAST, {p}first_seen_at DESC, "
        f"{p}source_id ASC, {p}job_listing_id ASC"
    )


def _validate_selection(
    category: str | None, subcategory: str | None, no_subcategory: bool
) -> None:
    if subcategory is not None and no_subcategory:
        raise EnrichmentQueryError("pick a subcategory or no subcategory, not both")
    if subcategory is not None:
        if category is None:
            raise EnrichmentQueryError("a subcategory needs its category")
        if subcategory not in subcategories_for(category):
            raise EnrichmentQueryError(
                f"{subcategory!r} is not a subcategory of {category!r}"
            )
    if no_subcategory:
        if category is None:
            raise EnrichmentQueryError("no subcategory needs a category")
        if not subcategories_for(category):
            raise EnrichmentQueryError(f"{category!r} has no subcategories")


def list_labelled_jobs(
    conn: Connection,
    *,
    limit: int,
    offset: int,
    category: str | None = None,
    subcategory: str | None = None,
    no_subcategory: bool = False,
    low_only: bool = False,
    sort: str = "score",
    direction: str = "asc",
) -> tuple[list[dict[str, Any]], int]:
    """One page of OPEN jobs the Decider labelled (rows, total), in one
    selection: all, a category, a subcategory of it, or its jobs with no
    subcategory. ``low_only`` keeps the low-confidence ones.

    Each row carries a SHOWN subcategory and its probability, which is also
    what the ``subcategory`` sort orders by: the selected subcategory's own
    probability, parsed from the reasoning line (so a job where it is the
    second slug shows ITS number, not the primary's), else the primary slug
    and the stored ``subcategory_confidence``.

    The page is picked in a narrow subquery and only its rows are joined to
    companies and tags. Selecting those for every row made OFFSET pay for all
    the rows it skipped: 399 ms at offset 23,000 on prod, 80 ms this way."""
    _validate_selection(category, subcategory, no_subcategory)
    order_inner = _job_order_by(sort, direction)
    order_outer = _job_order_by(sort, direction, prefix="p.")

    where = _LABELLED_WHERE
    params: list[Any] = [_prefix_pattern()]
    if low_only:
        where += f" AND {_LOW_CONFIDENCE_WHERE}"
        params.append(LOW_CONFIDENCE_THRESHOLD)
    if category is not None:
        where += " AND jl.enrichment_category = %s"
        params.append(category)
    if subcategory is not None:
        where += " AND jl.enrichment_subcategories @> ARRAY[%s]::text[]"
        params.append(subcategory)
    if no_subcategory:
        where += " AND COALESCE(cardinality(jl.enrichment_subcategories), 0) = 0"

    if subcategory is not None:
        shown_sql = (
            "%s::text AS shown_subcategory, "
            "substring(je.classify_reasoning from %s)::float8 "
            "AS shown_subcategory_confidence"
        )
        shown_params: list[Any] = [subcategory, subcategory_probability_pattern(subcategory)]
    else:
        shown_sql = (
            "jl.enrichment_subcategories[1] AS shown_subcategory, "
            "CASE WHEN cardinality(jl.enrichment_subcategories) > 0 "
            "THEN je.subcategory_confidence END AS shown_subcategory_confidence"
        )
        shown_params = []

    cur = conn.cursor()
    try:
        cur.execute(f"SELECT COUNT(*) AS n {_LABELLED_FROM}WHERE {where}", tuple(params))
        total = int(scalar(cur.fetchone(), "n") or 0)
        cur.execute(
            # The human name, not the raw id (a custom board's id is `u-…`):
            # the owner's rename, then the derived name, then the id itself
            # when there is no companies row.
            "SELECT je.source_id, je.job_listing_id, jl.title, "
            f"COALESCE({EFFECTIVE_DISPLAY_NAME_SQL}, jl.company) AS company, jl.url, "
            "jl.enrichment_category AS category, jl.enrichment_level AS level, "
            "jl.enrichment_subcategories AS subcategories, je.subcategory_confidence, "
            "COALESCE((SELECT json_agg(tag ORDER BY tag) FROM job_tags "
            "  WHERE job_tags.source_id = je.source_id "
            "  AND job_tags.job_listing_id = je.job_listing_id), '[]'::json) AS tags, "
            "je.classify_confidence, je.classify_reasoning, je.enriched_at, "
            "je.human_corrected_at, jl.first_seen_at, "
            "p.shown_subcategory, p.shown_subcategory_confidence "
            "FROM ("
            "  SELECT je.source_id, je.job_listing_id, je.classify_confidence, "
            f"  jl.first_seen_at, {shown_sql} "
            f"  {_LABELLED_FROM}WHERE {where} "
            # Bare output-column names: they resolve to this subquery's own
            # select list, not to je/jl.
            f"  ORDER BY {order_inner} LIMIT %s OFFSET %s"
            ") p "
            "JOIN job_enrichment je ON je.source_id = p.source_id "
            "  AND je.job_listing_id = p.job_listing_id "
            "JOIN job_listings jl ON jl.source_id = p.source_id AND jl.id = p.job_listing_id "
            "LEFT JOIN companies c ON c.id = jl.company "
            f"ORDER BY {order_outer}",
            tuple(shown_params) + tuple(params) + (limit, offset),
        )
        rows = []
        for r in cur.fetchall():
            row = dict(r)
            row["category_confidence"], row["level_confidence"] = (
                parse_decider_confidences(row["classify_reasoning"])
            )
            rows.append(row)
        return rows, total
    finally:
        cur.close()
        conn.rollback()


def _facet_slugs(cur: Any, table: str) -> set[str]:
    cur.execute(f"SELECT slug FROM {table}")  # noqa: S608 — table is a literal below
    return {r["slug"] for r in cur.fetchall()}


class _Unset:
    """Sentinel for "the client did not send this key at all"."""

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return "<UNSET>"


_UNSET = _Unset()


def _subcategory_slugs_for(cur: Any, category: str) -> set[str]:
    """The subcategories a job of ``category`` may carry, from the LIVE
    dimension (the same rule as the category/level validation), falling back to
    the code map while the dimension has no rows for this category yet."""
    cur.execute(
        "SELECT slug FROM job_subcategories WHERE parent_slug = %s", (category,)
    )
    return {r["slug"] for r in cur.fetchall()} or set(subcategories_for(category))


def _validate_subcategories(
    cur: Any, value: list[str] | None, category: str
) -> list[str] | None:
    """Validate an EXPLICITLY SENT subcategory array for a correction to a
    category that has subcategories.

    Never called for the absent-key case — that is handled by the caller, and
    keeping the two apart is the whole point (see `apply_correction`).

    Order is PRESERVED and dedupe is order-preserving: index 0 is the primary
    specialty, so `set()` anywhere in this function would be a bug. A slug of
    ANOTHER category is a 409 like an unknown one: the parent constraint an
    array column has no FK to express.
    """
    if value is None:
        return None
    allowed = _subcategory_slugs_for(cur, category)
    cleaned: list[str] = []
    for raw in value:
        slug = str(raw).strip().lower()
        if not slug:
            continue
        if slug not in allowed:
            raise CorrectionError(
                f"unknown subcategory slug {slug!r} for category {category!r}"
            )
        if slug not in cleaned:      # order-preserving dedupe; NEVER set()
            cleaned.append(slug)
    if len(cleaned) > MAX_SUBCATEGORIES:
        raise CorrectionError(
            f"more than {MAX_SUBCATEGORIES} subcategories ({len(cleaned)})"
        )
    return cleaned


def apply_correction(
    conn: Connection,
    *,
    source_id: str,
    job_listing_id: str,
    category: str | None,
    level: str | None,
    tags: list[str],
    note: str | None,
    admin_email: str,
    subcategories: list[str] | None = None,
    subcategories_provided: bool = False,
) -> dict[str, Any]:
    """Apply a human facet correction. Owns commit/rollback (location_admin
    convention). Publishes the corrected facets (enrichment_status='done'),
    replaces the tag set, clears needs_human, and stamps human_corrected_at/by —
    which locks the row against later automated overwrite (see apply_result's
    guard). Validates slugs against the LIVE dimension tables so a stale admin
    UI gets a CorrectionError (409), never a silent null.

    THE SUBCATEGORY WRITE RULE, stated once, in full
    ------------------------------------------------
    `subcategories=None` and "the client did not send the key" are the SAME
    VALUE at this signature, so the caller MUST pass
    `subcategories_provided='subcategories' in body.model_fields_set`. Do not
    "simplify" the branch below into `if subcategories is None`.

    "Has subcategories" = the category is a key of
    `enrichment_writer.SUBCATEGORIES_BY_CATEGORY` (SWE, Hardware, Design,
    Growth, Business Ops); Product Manager and Data Scientist have none.

    | resolved category    | key sent?     | what happens to enrichment_subcategories |
    |----------------------|---------------|------------------------------------------|
    | has subcategories    | not sent      | **UNTOUCHED** if the row was this (or no) |
    |                      |               | category and its slugs fit; else NULL     |
    | has subcategories    | a list        | validated against THIS category, ordered  |
    | has subcategories    | explicit null | set to NULL — an explicit re-queue        |
    | has none             | not sent      | forced to `'{}'`                          |
    | has none             | null or `[]`  | forced to `'{}'`                          |
    | has none             | non-empty     | **409** — CorrectionError                 |
    | NULL (unlabelled)    | not sent      | **UNTOUCHED**                             |
    | NULL (unlabelled)    | non-empty     | **409**                                   |
    | NULL (unlabelled)    | null or `[]`  | written as sent                           |

    The UNTOUCHED row is the fix, and it is not cosmetic. Appending
    `enrichment_subcategories = %s` unconditionally would mean a LEVEL-ONLY
    correction NULLs the array and then stamps `human_corrected_at`, locking the
    row — so no backfill could ever repair it. Silent, permanent, and invisible
    in the response. It only holds while the category is unchanged: a stored
    array names the OLD category's specialties, and nobody has evaluated the new
    one's, so a re-categorisation without the key NULLs it.

    The `category IS NULL` rows are deliberately UNTOUCHED rather than forced to
    `'{}'`. A NULL category means "not labelled", not "labelled as something
    without subcategories", so writing the terminal empty array would be
    asserting a fact nobody established — and it would do so on exactly the
    level-only correction path this step exists to protect. Forcing only fires
    for an EXPLICIT category that has no subcategories.

    `enrichment_subcategory_source` is written alongside, and only alongside:
    `'human'` whenever an array is written (including the forced `'{}'`), and
    NULL when the array is set to NULL, so an explicit re-queue really does
    re-enter the backfill queue instead of sitting there locked and empty.
    """
    cur = conn.cursor()
    try:
        # Validate against live dims (they may be ahead of the code constants
        # mid-taxonomy-migration; the DB is the source of truth for what the FK
        # will accept). Code constants are a fallback if dims are empty.
        cat_slugs = _facet_slugs(cur, "job_categories") or set(CATEGORY_SLUGS)
        lvl_slugs = _facet_slugs(cur, "job_levels") or set(LEVEL_SLUGS)
        if category is not None and category not in cat_slugs:
            raise CorrectionError(f"unknown category slug {category!r}")
        if level is not None and level not in lvl_slugs:
            raise CorrectionError(f"unknown level slug {level!r}")
        if len(tags) > MAX_TAGS_PER_JOB:
            raise CorrectionError(f"more than {MAX_TAGS_PER_JOB} tags")

        # Resolve the subcategory write into (write_it?, value) per the table in
        # the docstring. `subcategories_provided` is the ONLY thing separating
        # "sent null" from "not sent".
        write_subcategories = False
        subcategory_value: list[str] | None = None
        if category is not None and subcategories_for(category):
            if subcategories_provided:
                write_subcategories = True
                subcategory_value = _validate_subcategories(cur, subcategories, category)
            else:
                cur.execute(
                    "SELECT enrichment_category, enrichment_subcategories "
                    "FROM job_listings WHERE source_id = %s AND id = %s",
                    (source_id, job_listing_id),
                )
                current = cur.fetchone()
                if current is not None and (
                    current["enrichment_category"] not in (None, category)
                    or not set(current["enrichment_subcategories"] or [])
                    <= subcategories_for(category)
                ):
                    # RE-CATEGORISED without the key: the stored array names the
                    # old category's specialties (or says none of them apply),
                    # and nobody has evaluated this one's, so it is re-queued.
                    write_subcategories = True
                    subcategory_value = None
                # else: NOT SENT on an unchanged (or never-set) category -> leave
                # the column out of the SET list entirely.
        elif subcategories_provided and subcategories:
            # A non-empty array under a category without subcategories (or no
            # category) is a client bug: the parent constraint an array column
            # has no FK to express.
            raise CorrectionError(
                f"category {category!r} has no subcategories; got {subcategories!r}"
            )
        elif category is not None:
            # An EXPLICIT category without subcategories: "no specialty" is a
            # true and permanent statement about this job, so write the terminal
            # empty array whether or not the client sent the key.
            write_subcategories = True
            subcategory_value = []
        elif subcategories_provided:
            # category IS NULL and the client sent null or [] — honour it.
            write_subcategories = True
            subcategory_value = subcategories
        # else: category IS NULL and the key was not sent -> UNTOUCHED.

        set_parts = [
            "enrichment_category = %s",
            "enrichment_level = %s",
            "enrichment_status = 'done'",
            "enrichment_claimed_at = NULL",
        ]
        params: list[Any] = [category, level]
        if write_subcategories:
            # The ::text[] cast is REQUIRED: psycopg2 renders [] untyped and
            # Postgres raises "cannot determine type of empty array".
            set_parts.append("enrichment_subcategories = %s::text[]")
            params.append(subcategory_value)
            set_parts.append("enrichment_subcategory_source = %s")
            params.append("human" if subcategory_value is not None else None)
        params.extend([source_id, job_listing_id])

        cur.execute(
            "UPDATE job_listings SET "  # noqa: S608 — set_parts is a literal allowlist
            + ", ".join(set_parts)
            + " WHERE source_id = %s AND id = %s",
            tuple(params),
        )
        if cur.rowcount == 0:
            raise CorrectionError(
                f"no job_listings row for (source_id={source_id!r}, id={job_listing_id!r})",
                not_found=True,
            )
        cur.execute(
            "DELETE FROM job_tags WHERE source_id = %s AND job_listing_id = %s",
            (source_id, job_listing_id),
        )
        for tag in tags:
            cur.execute(
                "INSERT INTO job_tags (source_id, job_listing_id, tag) VALUES (%s, %s, %s) "
                "ON CONFLICT (source_id, job_listing_id, tag) DO NOTHING",
                (source_id, job_listing_id, tag),
            )
        # Perf Wave 2: the corrected tag set changes the denormalized search_text
        # haystack — recompute it in the same transaction as the tag rewrite.
        recompute_search_text_for(cur, source_id, job_listing_id)
        # The audit row may not exist (e.g. correcting a never-enriched job an
        # admin found by hand) — upsert so the lock + provenance always land.
        # The correction note rides in judge_notes with an explicit [human]
        # prefix (kept distinct from the judge's own text by the marker; a
        # dedicated column isn't worth a second migration).
        note_sql = (
            "CASE WHEN %s::text IS NULL THEN job_enrichment.judge_notes "
            "ELSE COALESCE(job_enrichment.judge_notes || E'\\n', '') || '[human] ' || %s::text END"
        )
        # `subcategory_confidence` is a MODEL artefact: it scores a producer's
        # guess. The moment a human writes the array it describes a decision
        # that no longer exists, so it is cleared alongside — which also
        # satisfies §1.2's hard invariant ("confidence MUST be null when the
        # array is `[]` or null") on the two paths that reach it here: an
        # explicit re-queue (`null`) and the forced `'{}'` of a re-categorise
        # to a category without subcategories. Guarded on `write_subcategories`
        # for the same reason the array itself is: a LEVEL-ONLY correction must
        # leave the whole subcategory triple exactly as it found it.
        # The INSERT arm needs no equivalent — a row created here has never
        # carried a confidence, and the column is omitted (so NULL).
        cur.execute(
            "INSERT INTO job_enrichment (source_id, job_listing_id, needs_human, "
            "human_corrected_at, human_corrected_by, human_decision, judge_notes) "
            "VALUES (%s, %s, false, now(), %s, 'corrected', "
            "CASE WHEN %s::text IS NULL THEN NULL "
            "ELSE '[human] ' || %s::text END) "
            "ON CONFLICT (source_id, job_listing_id) DO UPDATE SET "
            "needs_human = false, human_corrected_at = now(), human_corrected_by = %s, "
            "human_decision = 'corrected', "
            "subcategory_confidence = CASE WHEN %s THEN NULL "
            "  ELSE job_enrichment.subcategory_confidence END, "
            f"judge_notes = {note_sql}",
            (
                source_id, job_listing_id, admin_email, note, note,
                admin_email, write_subcategories, note, note,
            ),
        )
        cur.execute(
            "SELECT jl.enrichment_status, jl.enrichment_category AS category, "
            "jl.enrichment_level AS level, "
            "jl.enrichment_subcategories AS subcategories, "
            "je.human_corrected_at, je.human_corrected_by, "
            "je.human_decision "
            "FROM job_listings jl "
            "JOIN job_enrichment je ON je.source_id = jl.source_id AND je.job_listing_id = jl.id "
            "WHERE jl.source_id = %s AND jl.id = %s",
            (source_id, job_listing_id),
        )
        row = cur.fetchone()
        conn.commit()
        return {
            "source_id": source_id,
            "job_listing_id": job_listing_id,
            "enrichment_status": row["enrichment_status"],
            "category": row["category"],
            "level": row["level"],
            # Read BACK from the row, never echoed from the request — on the
            # not-sent path the request has nothing to echo, and echoing would
            # report a NULL the endpoint deliberately did not write.
            "subcategories": row["subcategories"],
            "tags": tags,
            "human_corrected_at": row["human_corrected_at"],
            "human_corrected_by": row["human_corrected_by"],
            "human_decision": row["human_decision"],
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def reset_subcategories(
    conn: Connection, *, source: str, dry_run: bool = True
) -> dict[str, Any]:
    """SCOPED, source-keyed reversal of automated subcategory labels.

    ``enrichment_subcategory_source`` exists specifically to make this possible.
    The only other JVN-side reversal on offer is SCHEMA-1's ``downgrade()``,
    whose own docstring admits a plain ``DROP COLUMN`` discards every backfilled
    label — a blunt instrument for backing the whole feature out, not for undoing
    one bad run. The enricher has its own run-scoped ``subcategory-reset``, but
    THE LABELS USERS ACTUALLY SEE LIVE IN POSTGRES, and nothing was clearing
    those.

    ``dry_run`` DEFAULTS TO TRUE. The destructive form needs an explicit
    ``false``, so the reflexive "just run it and see" produces a count and
    changes nothing.

    ``source='human'`` is only ever matched when passed EXPLICITLY. An unscoped
    variant of this function would destroy the only ground truth the eval gate
    has, and there is no code path here that can reach the human rows by
    accident.

    ``job_enrichment.subcategory_confidence`` is cleared for the same rows.
    It scores the very label being withdrawn, so leaving it would strand a
    confidence beside a NULL array — the disagreement §1.2 forbids, and one the
    admin labelled-jobs table renders.

    Owns commit/rollback, like the other mutations in this module.
    """
    if source not in SUBCATEGORY_SOURCES:
        raise CorrectionError(
            f"unknown subcategory source {source!r}; expected one of "
            f"{sorted(SUBCATEGORY_SOURCES)}"
        )
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT COUNT(*) AS n FROM job_listings "
            "WHERE enrichment_subcategory_source = %s",
            (source,),
        )
        matched = int(scalar(cur.fetchone(), "n") or 0)

        applied = 0
        if not dry_run:
            # The audit column goes FIRST, because it is selected THROUGH the
            # source column the next statement clears — reversing these two
            # leaves every confidence orphaned beside a NULL array, the same
            # array/confidence disagreement §1.2 forbids. Same transaction, so
            # the pair is atomic.
            cur.execute(
                "UPDATE job_enrichment je SET subcategory_confidence = NULL "
                "FROM job_listings jl "
                "WHERE jl.source_id = je.source_id AND jl.id = je.job_listing_id "
                "AND jl.enrichment_subcategory_source = %s",
                (source,),
            )
            # Both columns in ONE SET list: a row whose array is NULL but whose
            # source still names the producer would be a lie the backfill queue
            # would then act on.
            cur.execute(
                "UPDATE job_listings SET enrichment_subcategories = NULL, "
                "enrichment_subcategory_source = NULL "
                "WHERE enrichment_subcategory_source = %s",
                (source,),
            )
            # `applied` counts JOB rows reset — never the audit rows, which are
            # a subset (a job may have no job_enrichment row at all).
            applied = cur.rowcount
        conn.commit()
        return {"source": source, "matched": matched, "applied": applied}
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def request_reenrich(
    conn: Connection, *, source_id: str, job_listing_id: str
) -> dict[str, Any]:
    """Reset a job to unenriched so the next claim hands it out again. Fully
    reopens the row: facets/tags cleared, needs_human cleared, and the
    human-correction lock LIFTED (an explicit re-enrich is the one sanctioned
    way to let the labeller overwrite a human label); the next run labels it
    from scratch.

    ⚠ THE SUBCATEGORY TRIPLE IS PART OF "FULLY REOPENS", NOT AN AFTERTHOUGHT.
    Leaving `enrichment_subcategories` / `enrichment_subcategory_source` /
    `subcategory_confidence` behind would break the promise in three ways at
    once: (a) a row with a NULL category would still publish subcategory labels
    to `/api/jobs` (`database.py::_LIST_COLUMNS` serializes the column
    regardless of category); (b) a surviving `source='human'` keeps marking
    the row human-labelled (the scoped subcategory reset never matches it
    implicitly) — on a row whose lock was just explicitly LIFTED, which is the
    only escape hatch a mis-written terminal `'{}'` has; and
    (c) a stale confidence would sit beside a NULL array, the invariant §1.2
    forbids. NULLing the array is also what puts the row back in the backfill
    queue, since a NULL array IS the queue."""
    cur = conn.cursor()
    try:
        cur.execute(
            "UPDATE job_listings SET enrichment_status = NULL, enrichment_category = NULL, "
            "enrichment_level = NULL, enrichment_subcategories = NULL, "
            "enrichment_subcategory_source = NULL, enrichment_claimed_at = NULL "
            "WHERE source_id = %s AND id = %s",
            (source_id, job_listing_id),
        )
        if cur.rowcount == 0:
            raise CorrectionError(
                f"no job_listings row for (source_id={source_id!r}, id={job_listing_id!r})",
                not_found=True,
            )
        cur.execute(
            "DELETE FROM job_tags WHERE source_id = %s AND job_listing_id = %s",
            (source_id, job_listing_id),
        )
        # Perf Wave 2: dropping the tags empties that part of the denormalized
        # search_text — recompute it in the same transaction as the tag delete.
        recompute_search_text_for(cur, source_id, job_listing_id)
        cur.execute(
            "UPDATE job_enrichment SET needs_human = false, "
            "human_corrected_at = NULL, human_corrected_by = NULL, "
            "human_decision = NULL, subcategory_confidence = NULL "
            "WHERE source_id = %s AND job_listing_id = %s",
            (source_id, job_listing_id),
        )
        conn.commit()
        return {
            "source_id": source_id,
            "job_listing_id": job_listing_id,
            "enrichment_status": None,
            "category": None,
            "level": None,
            # Not omitted: the response model defaults `subcategories` to None,
            # so leaving it out reported `null` by ACCIDENT rather than because
            # the row was cleared. State it, now that it is true.
            "subcategories": None,
            "tags": [],
            "human_corrected_at": None,
            "human_corrected_by": None,
            "human_decision": None,
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def record_tick(conn: Connection, payload: dict[str, Any]) -> None:
    """Upsert one tick (idempotent on tick_uuid; a re-record wins, so a
    'running' -> 'ok' update lands on the same row). Owns commit."""
    counters = payload.get("counters") or {}
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO enrichment_ticks (
                tick_uuid, started_at, ended_at, status, notes,
                claimed, cleaned, classified, judged, corrected, needs_human,
                sent, errors, nulled_facets, duration_s, taxonomy_version,
                knobs, stage_timings, heartbeat_age_s, scorecard,
                enricher_version, drift_suspected
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                      %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (tick_uuid) DO UPDATE SET
                started_at = EXCLUDED.started_at,
                ended_at = EXCLUDED.ended_at,
                status = EXCLUDED.status,
                notes = EXCLUDED.notes,
                claimed = EXCLUDED.claimed,
                cleaned = EXCLUDED.cleaned,
                classified = EXCLUDED.classified,
                judged = EXCLUDED.judged,
                corrected = EXCLUDED.corrected,
                needs_human = EXCLUDED.needs_human,
                sent = EXCLUDED.sent,
                errors = EXCLUDED.errors,
                nulled_facets = EXCLUDED.nulled_facets,
                duration_s = EXCLUDED.duration_s,
                taxonomy_version = EXCLUDED.taxonomy_version,
                knobs = COALESCE(EXCLUDED.knobs, enrichment_ticks.knobs),
                stage_timings = COALESCE(EXCLUDED.stage_timings, enrichment_ticks.stage_timings),
                heartbeat_age_s = EXCLUDED.heartbeat_age_s,
                scorecard = COALESCE(EXCLUDED.scorecard, enrichment_ticks.scorecard),
                enricher_version = EXCLUDED.enricher_version,
                drift_suspected = EXCLUDED.drift_suspected,
                received_at = now()
            """,
            (
                payload["tick_uuid"],
                payload["started_at"],
                payload.get("ended_at"),
                payload["status"],
                payload.get("notes"),
                counters.get("claimed", 0),
                counters.get("cleaned", 0),
                counters.get("classified", 0),
                counters.get("judged", 0),
                counters.get("corrected", 0),
                counters.get("needs_human", 0),
                counters.get("sent", 0),
                counters.get("errors", 0),
                counters.get("nulled_facets", 0),
                payload.get("duration_s"),
                payload.get("taxonomy_version"),
                _jsonb(payload.get("knobs")),
                _jsonb(payload.get("stage_timings")),
                payload.get("heartbeat_age_s"),
                _jsonb(payload.get("scorecard")),
                payload.get("enricher_version"),
                bool(payload.get("drift_suspected", False)),
            ),
        )
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        cur.close()


def _jsonb(value: Any) -> Any:
    """psycopg2 adapts dict/list only via Json; None passes through."""
    if value is None:
        return None
    from psycopg2.extras import Json

    return Json(value)


# All four dropdown lists in one round trip. ``kind`` says which list a row is in.
_FACETS_SQL = """
SELECT 1 AS kind, slug, label, sort_order, NULL::text AS parent_slug FROM job_categories
UNION ALL SELECT 2, slug, label, rank, parent_slug FROM job_levels
UNION ALL SELECT 3, slug, label, sort_order, parent_slug FROM job_subcategories
UNION ALL SELECT 4, slug, label, sort_order, NULL FROM company_categories
ORDER BY kind, sort_order, slug
"""
_FACET_LISTS = {
    1: "categories",
    2: "levels",
    3: "subcategories",
    4: "company_categories",
}


def get_facets(conn: Connection) -> dict[str, list[dict[str, Any]]]:
    """The four dropdown lists behind GET /api/jobs/facets, in ONE statement.

    The filter bar on /jobs stays grey until this answers, and each round trip
    to the production database takes about 60 ms.

    One missing or unreadable table fails the whole statement. The lists are
    then read one by one, so a missing ``job_subcategories`` or
    ``company_categories`` still gives ``[]`` for that list only.

    No rollback on success, because it would be one more round trip before the
    answer: ``get_db`` ends the transaction after the response.
    """
    try:
        with conn.cursor() as cur:
            cur.execute(_FACETS_SQL)
            rows = [dict(r) for r in cur.fetchall()]
    except psycopg2.Error:
        logger.warning(
            "Facets statement failed, reading the lists one by one", exc_info=True
        )
        conn.rollback()
        return {
            **_get_facets_separately(conn),
            "company_categories": list_company_category_facets(conn),
        }
    facets: dict[str, list[dict[str, Any]]] = {name: [] for name in _FACET_LISTS.values()}
    for row in rows:
        facets[_FACET_LISTS[row.pop("kind")]].append(row)
    return facets


def _get_facets_separately(conn: Connection) -> dict[str, list[dict[str, Any]]]:
    """``get_facets``' fallback: categories, levels and subcategories, one
    query each.

    All three row shapes match — the categories query selects
    `NULL AS parent_slug` — so `FacetOption` needs no per-dimension variant.
    """
    cur = conn.cursor()
    try:
        cur.execute(
            "SELECT slug, label, sort_order, NULL AS parent_slug "
            "FROM job_categories ORDER BY sort_order"
        )
        categories = [dict(r) for r in cur.fetchall()]
        cur.execute(
            "SELECT slug, label, rank AS sort_order, parent_slug "
            "FROM job_levels ORDER BY rank"
        )
        levels = [dict(r) for r in cur.fetchall()]
        # The subcategory arm is guarded on the relation existing, because a
        # process running ahead of the migration must render today's flat
        # dropdown rather than 500 the catalog for every visitor.
        #
        # The seed migrations publish 42 rows across five categories. Seeding IS
        # the user-visible publish — the reveal flag is a second, independent
        # gate on the TREE, not on these options.
        #
        # `parent_slug` here is a GROUPING edge (the row's category), NOT the
        # filter-expansion edge `job_levels` uses for new_grad ⊂ entry. Same
        # field name on the wire, two meanings; the frontend must never feed
        # this one to the level-expansion builder, which would silently expand
        # one category selection into all of its subcategories.
        subcategories: list[dict[str, Any]] = []
        if _regclass(cur, "job_subcategories"):
            cur.execute(
                "SELECT slug, label, sort_order, parent_slug "
                "FROM job_subcategories ORDER BY sort_order"
            )
            subcategories = [dict(r) for r in cur.fetchall()]
        return {
            "categories": categories,
            "levels": levels,
            "subcategories": subcategories,
        }
    finally:
        cur.close()
        conn.rollback()
