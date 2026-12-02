"""Server-side filtered search for the Recent Jobs page (``GET /api/jobs/search``).

WHY THIS EXISTS
---------------
Until this module, the Recent Jobs page walked ``/api/jobs`` **unfiltered** — three
parallel company-chunk keyset cursors at 1000 rows a page — merged the chunks
client-side, clamped them to a "complete prefix" horizon, and then applied every
filter in JavaScript. That architecture has one structural defect: a filter can
match nothing in the prefix the client happens to hold while matches sit deeper in
the corpus, so the UI must keep *guessing* how much further to walk. The machinery
built to make that guess (empty-fetch budgets, a manual "search older jobs"
affordance, window widening, horizon math) is what deadlocked in production on
2026-08-10 — see ``docs/incidents/2026-08-10-recent-jobs-empty-filter-deadlock.md``.

Filtering in SQL removes the guess. Every page this module returns contains only
rows the user asked for, so "the page came back empty" means "there are no more",
full stop, and the client needs no deepening logic to be correct.

PARITY IS THE CONTRACT
----------------------
The predicates below are a deliberate, clause-for-clause port of the frontend's
``filterJobsByFilters`` (``src/frontend/src/features/filters/utils/jobFilteringUtils.ts``).
Where the port intentionally diverges it is called out at the predicate. Anything
NOT called out is meant to be identical, and
``api/tests/test_jobs_search_filters.py::test_server_results_match_client_filter_oracle``
holds that line by running a Python translation of the client matcher against the
same corpus.

SOLE EXPANDER
-------------
The ``frontend``/``backend`` ⊃ ``full_stack`` widening for the subcategory filter
happens HERE and nowhere else on this path. **The client does NOT pre-expand**:
``buildSearchJobsArgs`` sends the user's selection verbatim, so this module is the
sole expander for ``GET /api/jobs/search``. Expanding on both sides would put two
copies of the taxonomy in play and — worse — would persist the widened pair
(``['backend', 'full_stack']``) into the user's saved filters and into the chips
they see. The client-side matcher ``matchesSubcategory`` is the sole expander for
the OTHER path (the Companies trend page and demo mode), which never reaches this
module.
"""

import logging
import re
from datetime import datetime
from typing import NamedTuple, TypedDict, Unpack

from psycopg2 import sql

from scripts.shared.database import Connection

from ..pagination import JobCursor
from .company_categories import resolve_company_category_members
from .enrichment_writer import SUBCATEGORY_FILTER_EXPANSION, SUBCATEGORY_PARENT_BY_SLUG
from .database import (
    _CURSOR_PREDICATE,
    _FRESHNESS_JOIN,
    _HIDDEN_COMPANY_PREDICATE,
    _JOBS_TABLE,
    _KEYSET_ORDER_BY,
    _LEVEL_FILTER_EXPANSION,
    _LIST_COLUMNS,
    _OWNED_USER_COMPANY_PREDICATE,
    _SINCE_PREDICATE,
    _USER_COMPANY_PREDICATE,
    _row_to_job_dict,
)

logger = logging.getLogger(__name__)


class SearchFilters(TypedDict):
    """The filter set shared by the page query and the count query.

    A TypedDict rather than a long keyword list repeated three times: the router
    builds it once and unpacks it into both, so a filter added here is a type
    error at every site that forgot it instead of a silently unfiltered count.

    TOTALITY IS THE ENFORCEMENT, and it is why this is not ``total=False``. Under
    ``total=False`` a literal may omit any key and still type-check at both
    ``**filters`` sites — including ``status``, which
    :func:`build_search_where` takes as a REQUIRED keyword with no default, so the
    omission is a runtime ``TypeError`` that mypy is happy with. That made the
    guarantee in the paragraph above false. "No filter on this dimension" is
    spelled ``None``, never an absent key.
    """

    status: str
    since: datetime | None
    categories: list[str] | None
    subcategories: list[str] | None
    levels: list[str] | None
    companies: list[str] | None
    # The company ids the ``company_category`` selection resolved to, server-
    # side, from ``company_category_members``. ``None`` = no filter. ``[]`` =
    # an ACTIVE filter whose categories have no members (or are unknown), which
    # must match NOTHING — so every check on it is ``is not None``, never
    # truthiness. The recency tiles ignore it, like ``categories``.
    company_category_ids: list[str] | None
    locations: list[str] | None
    # The ``locations.id`` set for every location selection EXCEPT the country
    # TIER of a country-tier selection — i.e. the exact-canonical-name branch of
    # every selection plus the full match group of region/city/remote selections,
    # pre-resolved once per request by :func:`resolve_location_filter`. The
    # country tier is split out into :data:`location_country_paths` so it can seek
    # on the denormalized ``primary_country`` (Perf Wave 2, C2). ``locations`` is
    # kept alongside these two only to tell whether a location filter is ACTIVE (a
    # non-empty ``locations`` that resolves to neither an id nor a country path is
    # a name-miss that must still match nothing, not "no filter"). See
    # :func:`_location_predicate` for why ids replaced the per-row cross-table
    # ``EXISTS (… JOIN locations …)`` the descriptors used to drive.
    location_ids: list[int] | None
    # Per country-tier selection: ``(ISO country code, member locations.id set)``.
    # The code drives the ``primary_country = %s`` fast path; the id set is the
    # NULL-``primary_country`` fallback's ``job_locations`` probe (the country
    # tier's own rows). See :func:`build_search_where` / WAVE2-PLAN.md §5a.
    location_country_paths: list[tuple[str, list[int]]] | None
    include: list[str] | None
    exclude: list[str] | None
    # The ``custom:<id>`` namespaces the CALLER owns, resolved server-side from
    # ``user_companies`` by the router — never from anything on the request. It is
    # an authorization input, not a filter: it never narrows the result, it only
    # exempts the caller's own private boards from the blanket private-company
    # guard. ``None`` (anonymous, or a signed-in reader who owns nothing) restores
    # the byte-identical unconditional predicate. See
    # :data:`database._OWNED_USER_COMPANY_PREDICATE`.
    #
    # It lives in ``SearchFilters`` rather than as a separate argument for the
    # reason the class docstring gives: the page query and the count query must
    # never disagree about it. A tile that counted rows the list cannot show would
    # leak the SIZE of a private board even while hiding its contents.
    owned_source_ids: list[str] | None


class SearchCounts(TypedDict):
    """Header metrics, computed once per walk alongside page 1.

    ``filtered_total`` is ``None`` since Wave-1 B1 deferred the exact count off the
    page-1 critical path (owner decision ①: fast searches beat exact counts). The
    key is kept — the meta envelope has always allowed it to be null — so the wire
    contract is unchanged; the client approximates the total from the rows it has
    walked. The two recency tiles stay exact: they are windowed over the cheap 24 h
    slice of the keyset index, not a full-corpus count.
    """

    filtered_total: int | None
    count_last_24h: int
    count_last_3h: int


# ---------------------------------------------------------------------------
# Keyword search
# ---------------------------------------------------------------------------

# A keyword is a WHOLE-WORD (or whole-phrase) match, never a substring. As a
# substring, ``− intern`` hid "International Payments" and "Internal Tools",
# ``− mobile`` hid "Automobile …", and ``+ ai`` reached every "Mountain View" job
# (prod, 2026-11-25: 12,955 OPEN rows contain the letters "ai", 7,268 the word).
# The match is STRICT: no stemming, no plural tolerance, so "engineer" does NOT
# match "Engineering" or "Engineers". That was the owner's call (2026-11-25), made
# knowing it narrows the built-in Software Engineering list (27,008 -> 24,678 OPEN
# rows that day) — the list was deliberately left as it is.
#
# A term compiles to a Postgres ARE, matched case-insensitively with ``~*``:
#
# * Every character the ARE syntax gives a meaning to is backslash-escaped, so a
#   term is always a literal. In an ARE ``\`` before a NON-alphanumeric character
#   means "that character", and the escaper never puts a backslash before a letter
#   or digit, so user text can never mint an escape such as ``\y`` or ``\d``. The
#   escaped set also covers the start-of-pattern "director" forms (``***=``) and
#   embedded options (``(?i)``), since ``*`` and ``(`` are escaped.
# * ``\y`` (word boundary) is emitted ONLY on a side whose edge character is a
#   word character. ``\y`` sits between a word and a non-word character, so a
#   blanket ``\yc\+\+\y`` would demand a letter right after "++" and never match
#   "C++ Developer". Hence "c++" -> ``\yc\+\+`` (not "ObjC++"), ".net" ->
#   ``\.net\y`` (".NET" and "ASP.NET"), "100%" -> ``\y100%`` ("100% Remote", not
#   "1000"). A term with no word character at either edge ("%") gets no boundary
#   and matches its literal anywhere.
# * A multi-word term is an adjacent PHRASE: its words, in order, joined by
#   ``[ \t]+`` (any run of spaces/tabs). Deliberately NOT ``\s`` or
#   ``[[:space:]]``: both include the newline ``search_text`` uses as its field
#   separator, which would let "backend engineer" match a title ending "Backend"
#   followed by a raw location "Engineer".
#
# "Word character" is the DATABASE's notion, because ``\y`` is evaluated there:
# prod and the test DB are both libc ``en_US.utf8``, where letters of every script
# are word characters (so "café" does not match inside "cafémanager"; a C-locale
# database would disagree). ``_is_word_char`` mirrors it on this side, where it
# only decides whether a boundary is EMITTED. The client matcher
# (``matchesSearchTags`` in ``jobFilteringUtils.ts``) uses ``[\p{L}\p{Nd}_]`` for
# the same reason, and both share these rules so a chip means the same thing on
# the Companies page as on Recent Jobs.
_ARE_SPECIALS = re.compile(r"([\\^$.\[\]|()*+?{}])")

# Between the words of a phrase: spaces or tabs, never the newline separator.
# Splitting the term uses the same two characters, so a term's internal non-ASCII
# whitespace (a no-break space) stays a literal part of its word, exactly as it
# was under the substring match.
_PHRASE_GAP = "[ \t]+"
_PHRASE_SPLIT = re.compile(_PHRASE_GAP)


def _is_word_char(char: str) -> bool:
    """Whether Postgres' ``\\y`` counts ``char`` as part of a word (libc UTF-8)."""
    return char == "_" or char.isalpha() or char.isdecimal()


def _keyword_regex(term: str) -> str:
    """Compile one user term into the whole-word ARE ``_KEYWORD_PREDICATE`` binds."""
    words = [word for word in _PHRASE_SPLIT.split(term) if word]
    if not words:
        # The router rejects blank terms (``_validate_text_list``). One that got
        # here anyway would compile to ``""``, which matches EVERY row — an include
        # that filters nothing, an exclude that hides everything — so refuse it.
        raise ValueError("a keyword term must contain at least one word")
    pattern = _PHRASE_GAP.join(_ARE_SPECIALS.sub(r"\\\1", word) for word in words)
    if _is_word_char(words[0][0]):
        pattern = r"\y" + pattern
    if _is_word_char(words[-1][-1]):
        pattern += r"\y"
    return pattern


# One keyword term against the searchable text of a job.
#
# FAST PATH + FALLBACK (Perf Wave 2, C3). ``job_listings.search_text`` is a
# denormalized, lower-cased ``title ‖ raw location ‖ company ‖ tags`` haystack
# (migration ``e3b1a4c9d7f2``), covered by a GIN trigram index — so
# ``search_text ~* <term regex>`` is one bitmap probe instead of the 4-way OR that
# spans ``job_listings`` and ``job_tags`` and no per-column trigram can serve
# (``gin_trgm_ops`` serves ``~*`` exactly as it serves ``ILIKE`` — the same bitmap
# plan for ``'\ykubernetes\y'`` as for ``'%kubernetes%'``, measured on prod when the
# match became whole-word; at LIMIT 100 the page query usually prefers the keyset
# walk with this predicate as a Filter, before and after — see the measurement
# above ``_MAX_KEYWORDS`` in ``routers/jobs_search.py``).
# But ``search_text`` is nullable and populated lazily (write path + a bounded
# post-deploy backfill), so a row whose value is NULL has NOT been computed yet
# and seeking on it would DROP the row. The predicate therefore keeps the
# per-field 4-way OR as a fallback for exactly those NULL rows:
#
#   (search_text IS NOT NULL AND search_text ~* %s)    -- backfilled: fast path
#   OR (search_text IS NULL AND <4-way OR, ~* per field>) -- not-yet-filled
#
# This is parity-exact for any population state (WAVE2-PLAN.md §5b):
# ``search_text`` is built with the SAME field set the OR tests, so a backfilled
# row matches iff the OR would, and a NULL row runs the OR itself. As the backfill
# drains NULLs the fast branch fires more and the fallback less. Whole-word
# matching keeps that true because the separator is ``chr(10)`` (a newline), which
# does two jobs at once (see ``SEARCH_TEXT_EXPR`` in ``scripts/shared/database.py``):
#
# * A match can never STRADDLE a field or tag boundary. The compiled pattern can
#   only match the term's own escaped characters and ``[ \t]+`` — never a newline
#   — and ``routers/jobs_search.py``'s ``_validate_text_list`` rejects control
#   characters (newline included) in a term, so no term contains one either.
# * A ``\y`` at a field edge sees the same thing on both branches. The newline is
#   a NON-word character, so "engineer" at the end of the title is followed by a
#   boundary in ``search_text`` exactly as it is at the end of ``title`` alone.
#
# Both hold on the include and on the exclude path.
#
# WHY THE ``IS NOT NULL`` GUARD ON THE FAST BRANCH, not the plan's bare
# ``search_text ~* %s OR (…)``: on the EXCLUDE path the whole predicate is
# wrapped in ``NOT (…)``, and for a NULL-``search_text`` row ``NULL ~* %s`` is
# NULL — ``NULL OR (NULL IS NULL AND <false OR>)`` collapses to NULL, and
# ``NOT (NULL)`` is NULL, which Postgres drops. That is the very
# null-drops-the-row hazard the ``COALESCE(location,'')`` below guards against,
# reintroduced one level up. Gating the fast branch on ``search_text IS NOT
# NULL`` and the fallback on ``search_text IS NULL`` makes the whole expression
# total (each branch is boolean under its guard, so the OR is boolean, never
# NULL) — safe under both include and exclude.
#
# The original 4-way OR, now the fallback. Its field set:
# * ``department`` is NOT matched, and the history here is worth keeping because
#   it reversed twice. It used to be ``details.experience_level`` on the frontend
#   (``backendScraperTransformer.ts``), mirrored into the denormalized
#   ``experience_level`` column, so an earlier revision matched that column to
#   preserve parity — dropping it back then genuinely narrowed terms like
#   "intern" or "senior" that users type. E7 Phase 3 (#248) then deleted the
#   field from the frontend model outright: ``Job.department`` is gone and
#   ``matchesSearchTags`` now builds its haystack from
#   ``[title, team, location, ...tags]``. So as of that commit the CLIENT no
#   longer matches it, and keeping the clause would make this endpoint WIDER
#   than the page it replaces rather than equal to it — typing "senior" would
#   return jobs whose title says nothing about seniority, which is exactly the
#   ATS-assigned noise #260 removed from the job card. Matching the deployed
#   client is the whole contract of this predicate, so the column is dropped.
#   ``search_text`` is derived from the same fields, so it excludes it too.
# * ``team`` is never populated by any transformer, so it contributes nothing.
# * ``company`` IS searched, which the frontend does not do. Typing "stripe" into
#   a keyword box and getting Stripe's jobs is what users expect.
#
# ``COALESCE(..., '')`` on ``location`` (the one nullable column in the OR) is
# load-bearing and NOT defensive noise. Without it, a NULL-location row that
# matches none of the other fields makes the OR evaluate to NULL rather than
# false — and on the exclude path ``AND NOT (NULL)`` is NULL, which drops the
# row. A negative keyword would then silently hide every location-less job.
# ``NULL ~* x`` is NULL exactly as ``NULL ILIKE x`` was, so the guard is as
# load-bearing under the regex as it was under LIKE.
# ``title`` and ``company`` are NOT NULL. (``search_text`` on the fast branch is
# built with ``coalesce``s too, so it is never NULL for a backfilled row.)
_KEYWORD_PREDICATE = sql.SQL(
    "("
    " (job_listings.search_text IS NOT NULL"
    "  AND job_listings.search_text ~* %s)"
    " OR (job_listings.search_text IS NULL AND ("
    "   job_listings.title ~* %s"
    "   OR COALESCE(job_listings.location, '') ~* %s"
    "   OR job_listings.company ~* %s"
    "   OR EXISTS ("
    "     SELECT 1 FROM job_tags t"
    "     WHERE t.source_id = job_listings.source_id"
    "       AND t.job_listing_id = job_listings.id"
    "       AND t.tag ~* %s)"
    " ))"
    ")"
)

# One copy of the pattern for the fast ``search_text`` branch, plus the four the
# fallback OR binds (title / location / company / tag).
_KEYWORD_PARAM_COUNT = 5


def _keyword_condition(term: str) -> tuple[sql.Composable, list[str]]:
    """One keyword term plus the five copies of its whole-word regex it binds."""
    pattern = _keyword_regex(term)
    return _KEYWORD_PREDICATE, [pattern] * _KEYWORD_PARAM_COUNT


# ---------------------------------------------------------------------------
# Location hierarchy
# ---------------------------------------------------------------------------

# Port of ``US_STATE_NAMES`` (src/frontend/src/lib/location.ts), reversed to
# upper-cased name -> code. It resolves a "<State>, US" option the user can pick
# even though no ``locations`` row carries it — the frontend synthesizes those
# labels, so a name-based contract has to be able to resolve them too.
_US_STATE_NAME_TO_CODE: dict[str, str] = {
    "ALABAMA": "AL", "ALASKA": "AK", "ARIZONA": "AZ", "ARKANSAS": "AR",
    "CALIFORNIA": "CA", "COLORADO": "CO", "CONNECTICUT": "CT",
    "DISTRICT OF COLUMBIA": "DC", "DELAWARE": "DE", "FLORIDA": "FL",
    "GEORGIA": "GA", "HAWAII": "HI", "IDAHO": "ID", "ILLINOIS": "IL",
    "INDIANA": "IN", "IOWA": "IA", "KANSAS": "KS", "KENTUCKY": "KY",
    "LOUISIANA": "LA", "MAINE": "ME", "MARYLAND": "MD", "MASSACHUSETTS": "MA",
    "MICHIGAN": "MI", "MINNESOTA": "MN", "MISSISSIPPI": "MS", "MISSOURI": "MO",
    "MONTANA": "MT", "NEBRASKA": "NE", "NEVADA": "NV", "NEW HAMPSHIRE": "NH",
    "NEW JERSEY": "NJ", "NEW MEXICO": "NM", "NEW YORK": "NY",
    "NORTH CAROLINA": "NC", "NORTH DAKOTA": "ND", "OHIO": "OH",
    "OKLAHOMA": "OK", "OREGON": "OR", "PENNSYLVANIA": "PA",
    "RHODE ISLAND": "RI", "SOUTH CAROLINA": "SC", "SOUTH DAKOTA": "SD",
    "TENNESSEE": "TN", "TEXAS": "TX", "UTAH": "UT", "VERMONT": "VT",
    "VIRGINIA": "VA", "WASHINGTON": "WA", "WEST VIRGINIA": "WV",
    "WISCONSIN": "WI", "WYOMING": "WY",
}

# The frontend's hard-coded meta-option: a single "United States" entry that is
# not a ``locations`` row but stands for the whole country.
_UNITED_STATES_OPTION = "United States"

_US_SUFFIX_RE = re.compile(r",\s*US\Z", re.IGNORECASE)


class LocationDescriptor(TypedDict):
    """Structured form of a selected location — mirror of the frontend type."""

    tier: str  # 'country' | 'region' | 'city' | 'remote'
    city: str | None
    region: str | None
    country: str | None
    remote_scope: str | None


def _norm_code(value: str | None) -> str | None:
    """Trim + upper-case a code; empty becomes NULL so comparisons stay strict.

    Mirrors the frontend's ``normCode``. The empty-to-NULL step matters: a blank
    ``region`` must compare equal to a missing one, or a location row written with
    ``''`` would never match the same place written as NULL.
    """
    if value is None:
        return None
    trimmed = value.strip().upper()
    return trimmed or None


def _fields_to_descriptor(
    kind: str,
    city: str | None,
    region: str | None,
    country: str | None,
    remote_scope: str | None,
) -> LocationDescriptor:
    """Normalize one ``locations`` row into a descriptor (frontend ``fieldsToDescriptor``)."""
    tier = kind if kind in ("country", "region", "remote") else "city"
    return LocationDescriptor(
        tier=tier,
        city=city.strip() if city else None,
        region=_norm_code(region),
        country=_norm_code(country),
        remote_scope=_norm_code(remote_scope),
    )


# Resolves each selected canonical name to exactly ONE ``locations`` row.
#
# ``canonical_name`` has no UNIQUE constraint — uniqueness is on the structured
# tuple (kind, city, region, country, remote_scope) — so a display name can map to
# several rows. In practice those duplicates are NOT spellings of one place; they
# are inconsistently-normalized *different* places that happen to render the same
# label (prod carries 48 such names, e.g. "Remote (US)" across six different
# ``remote_scope`` values, and "New York, NY, US" as both a city and a region).
#
# Taking the union of their predicates is therefore badly wrong, not a harmless
# superset: one "Remote (US)" duplicate has a NULL ``remote_scope``, whose
# predicate degenerates to "any remote tag at all", so selecting Remote (US)
# would return Remote (Canada), Remote (India), Remote (Germany) and the rest.
# The frontend resolves a selection to exactly one descriptor, and so must this.
#
# The winner is the row the most jobs are actually tagged with — the one the
# reader most likely saw in the picker — with the lowest id as a stable
# tie-break so the choice never depends on physical row order.
_RESOLVE_LOCATIONS_SQL = """
    SELECT canonical_name, kind, city, region, country, remote_scope
    FROM (
        SELECT l.canonical_name, l.kind, l.city, l.region, l.country,
               l.remote_scope,
               row_number() OVER (
                   PARTITION BY l.canonical_name
                   ORDER BY (
                       SELECT count(*) FROM job_locations jl
                       WHERE jl.normalized_location_id = l.id
                   ) DESC, l.id ASC
               ) AS rank
        FROM locations l
        WHERE l.canonical_name = ANY(%s::text[])
    ) ranked
    WHERE rank = 1
"""


def resolve_location_selections(
    conn: Connection, selections: list[str]
) -> dict[str, LocationDescriptor]:
    """Resolve canonical-name selections to one structured descriptor each.

    Port of the frontend's ``resolveSelectedDescriptor``, in its exact precedence
    order: the "United States" meta-option, then the catalog, then the
    "<State>, US" fallback. A selection that resolves to nothing is simply absent
    from the returned mapping — it can still match by exact canonical name (see
    :func:`_location_condition`), which is also what the frontend does.

    WHY NAMES AND NOT IDS: the frontend filter state and the persisted
    ``user_saved_filters.locations`` column both hold canonical-name strings today,
    and two of the pickable options ("United States" and the synthesized state
    labels) have no ``locations`` row to take an id from. An id-based contract
    would force a saved-filters migration and still could not express those two.
    """
    resolved: dict[str, LocationDescriptor] = {}
    if not selections:
        return resolved

    # One batched lookup for every selection, rather than a query per name.
    with conn.cursor() as cursor:
        cursor.execute(_RESOLVE_LOCATIONS_SQL, (list(selections),))
        for row in cursor.fetchall():
            resolved[row["canonical_name"]] = _fields_to_descriptor(
                row["kind"], row["city"], row["region"],
                row["country"], row["remote_scope"],
            )

    for selection in selections:
        if selection == _UNITED_STATES_OPTION:
            # Precedence: the meta-option wins even if a row happens to share the
            # name, matching the frontend's ordering.
            resolved[selection] = LocationDescriptor(
                tier="country", city=None, region=None,
                country="US", remote_scope=None,
            )
            continue
        if selection in resolved:
            continue
        state_code = _US_STATE_NAME_TO_CODE.get(
            _US_SUFFIX_RE.sub("", selection).strip().upper()
        )
        if state_code:
            resolved[selection] = LocationDescriptor(
                tier="region", city=None, region=state_code,
                country="US", remote_scope=None,
            )
    return resolved


def _tier_condition(want: LocationDescriptor) -> tuple[sql.Composable, list] | None:
    """The hierarchical-containment predicate for one resolved selection.

    Clause-for-clause port of ``matchesLocation``'s switch. Two subtleties carried
    over deliberately:

    * ``IS NOT DISTINCT FROM``, not ``=``, wherever the frontend compares two
      possibly-null fields with ``===``. In JS ``null === null`` is **true**, so a
      city tag with no region must match a wanted city with no region; SQL ``=``
      would yield NULL there and drop the row.
    * Remote is opt-in on both sides. Geographic selections exclude ``kind =
      'remote'`` tags (so "United States" returns on-site roles, and "Remote (US)"
      stays its own option); a remote selection with no scope matches ANY remote
      tag, while a scoped one requires equality — so "Remote (US)" does not match
      an unscoped global-remote tag.
    """
    tier = want["tier"]
    if tier == "country":
        if want["country"] is None:
            return None
        return (
            sql.SQL("(l.kind <> 'remote' AND upper(l.country) = %s)"),
            [want["country"]],
        )
    if tier == "region":
        if want["region"] is None:
            return None
        return (
            sql.SQL(
                "(l.kind <> 'remote' AND upper(l.region) = %s"
                " AND upper(l.country) IS NOT DISTINCT FROM %s)"
            ),
            [want["region"], want["country"]],
        )
    if tier == "city":
        if want["city"] is None:
            return None
        return (
            sql.SQL(
                "(upper(l.city) = %s"
                " AND upper(l.region) IS NOT DISTINCT FROM %s"
                " AND upper(l.country) IS NOT DISTINCT FROM %s)"
            ),
            [want["city"].upper(), want["region"], want["country"]],
        )
    if tier == "remote":
        return (
            sql.SQL(
                "(l.kind = 'remote'"
                " AND (%s::text IS NULL OR upper(l.remote_scope) = %s))"
            ),
            [want["remote_scope"], want["remote_scope"]],
        )
    return None


def _location_match_group(
    selection: str, descriptor: LocationDescriptor | None
) -> tuple[sql.Composable, list]:
    """One selection's match test against the ``locations`` catalog: ``(name OR tier)``.

    Exactly the predicate the old per-row ``_location_condition`` EXISTS carried,
    but lifted OUT of the correlated subquery so it can be evaluated ONCE against
    the 1,186-row ``locations`` table at resolve time (see
    :func:`resolve_location_ids`) instead of once per candidate job row.

    The ``canonical_name = %s`` branch is always present — the exact-name fallback
    the frontend requires for a selection that resolves to no descriptor (e.g. a
    catalog row with no usable structure, or a name the catalog does not know) —
    and the tier branch is appended only when the descriptor yields one. Both read
    the same ``l.*`` columns and use the same ``upper()`` / ``IS NOT DISTINCT
    FROM`` null-equality as before, so the id set this gathers is identical to the
    set of ``locations`` rows the old EXISTS would have joined against.
    """
    branches: list[sql.Composable] = [sql.SQL("l.canonical_name = %s")]
    params: list = [selection]
    built = _tier_condition(descriptor) if descriptor is not None else None
    if built is not None:
        clause, clause_params = built
        branches.append(clause)
        params.extend(clause_params)
    return sql.SQL("(") + sql.SQL(" OR ").join(branches) + sql.SQL(")"), params


# The country tier's own ``locations`` rows: the exact predicate the country
# branch of :func:`_tier_condition` carries, resolved to an id set at request
# time so the NULL-``primary_country`` fallback probes ``job_locations`` with the
# same join-free int-array test :func:`_location_predicate` uses.
_COUNTRY_TIER_IDS_SQL = sql.SQL(
    "SELECT id FROM locations l WHERE l.kind <> 'remote' AND upper(l.country) = %s"
)


def resolve_location_filter(
    conn: Connection,
    selections: list[str],
    descriptors: dict[str, LocationDescriptor],
) -> tuple[list[tuple[str, list[int]]], list[int], list[int]]:
    """Resolve active location selections into the country fast path + the id-set path.

    Returns ``(country_paths, other_ids, all_ids)``:

    * ``country_paths`` — for each DISTINCT country-tier selection, ``(ISO code,
      member locations.id set)``. The code feeds the ``primary_country = %s`` seek
      (Perf Wave 2, C2); the id set is the fallback ``job_locations`` probe for
      rows whose ``primary_country IS NULL`` (its own country-tier rows only).
    * ``other_ids`` — the UNION of every selection's exact-``canonical_name``
      branch plus the FULL match group of every NON-country selection
      (region/city/remote), probed by :func:`_location_predicate` exactly as
      before. Region/city/remote tiers are unchanged — they match far fewer rows,
      so the planner never mis-estimated them.
    * ``all_ids`` — ``other_ids`` ∪ every country tier's ids, i.e. the SAME set
      the pre-Wave-2 single-union resolver returned. It exists solely for the
      cursor fingerprint, so splitting the WHERE clause does not perturb which
      catalog growth invalidates a walk.

    WHY THE SPLIT IS PARITY-EXACT (WAVE2-PLAN.md §5a). The whole location filter
    is ``loc(sel₁) OR loc(sel₂) OR …`` and EXISTS distributes over OR, so the old
    single ``EXISTS(id ∈ ⋃ ids(sel))`` equals ``OR_sel [NameExists(sel) OR
    TierExists(sel)]``. This function keeps every ``NameExists`` and every
    non-country ``TierExists`` in ``other_ids`` untouched; it only lifts a
    country selection's ``TierExists(sel)`` out, and :func:`build_search_where`
    replaces it with ``primary_country = code OR (primary_country IS NULL AND
    TierExists(sel))`` — which is row-for-row equal to ``TierExists(sel)`` because
    ``primary_country = code`` is a strict subset of it (a job whose single
    non-remote country is ``code`` necessarily carries a country-tier row) and a
    non-matching or NULL value falls through to the identical EXISTS. So the
    result set is unchanged for ANY population state of ``primary_country``,
    including entirely un-backfilled.

    Returns ``([], [], [])`` when nothing resolves. A caller with an active
    ``locations`` filter that resolves to neither a country path nor an id must
    still emit a predicate matching nothing (a name-miss) — handled at the call
    site (:func:`build_search_where`), not by skipping the filter.
    """
    if not selections:
        return [], [], []
    other_groups: list[sql.Composable] = []
    other_params: list = []
    # Keyed by ISO code so two selections resolving to the same country (e.g.
    # "United States" and a catalog "USA" row) contribute one fast path, and the
    # order stays the selections' first-seen order for stable SQL.
    country_ids: dict[str, list[int]] = {}
    with conn.cursor() as cursor:
        for selection in selections:
            descriptor = descriptors.get(selection)
            if (
                descriptor is not None
                and descriptor["tier"] == "country"
                and descriptor["country"] is not None
            ):
                country = descriptor["country"]
                # Only the country TIER moves to the fast path; the exact-name
                # branch stays in the id-set union, exactly as before — so a
                # (pathological) job tagged with a same-named remote row still
                # matches through ``other_ids``.
                other_groups.append(sql.SQL("l.canonical_name = %s"))
                other_params.append(selection)
                if country not in country_ids:
                    cursor.execute(_COUNTRY_TIER_IDS_SQL, (country,))
                    country_ids[country] = sorted(
                        {int(row["id"]) for row in cursor.fetchall()}
                    )
            else:
                clause, clause_params = _location_match_group(selection, descriptor)
                other_groups.append(clause)
                other_params.extend(clause_params)

        if other_groups:
            query = sql.SQL("SELECT id FROM locations l WHERE ") + sql.SQL(
                " OR "
            ).join(other_groups)
            cursor.execute(query, other_params)
            other_ids = sorted({int(row["id"]) for row in cursor.fetchall()})
        else:  # pragma: no cover - every selection contributes at least a name branch
            other_ids = []

    country_paths = [(code, ids) for code, ids in country_ids.items()]
    all_id_set = set(other_ids)
    for ids in country_ids.values():
        all_id_set.update(ids)
    return country_paths, other_ids, sorted(all_id_set)


def _location_predicate(location_ids: list[int]) -> tuple[sql.Composable, list]:
    """The location filter as one EXISTS over the pre-resolved ``normalized_location_id`` set.

    Replaces the per-row ``EXISTS (… JOIN locations l ON l.id =
    jl.normalized_location_id WHERE … AND (canonical_name = … OR <tier>))`` with a
    join-free integer-set probe. Correlated on ``job_listings.id`` alone, the way
    ``job_locations`` is keyed.

    An EMPTY id set yields ``= ANY('{}')`` → matches nothing, identical to the old
    name-miss behaviour (an EXISTS whose inner predicate no ``locations`` row
    satisfied). A job with NO location tags matches no active location filter,
    unchanged — the frontend's ``matchesLocation`` returns false on an empty tag
    list too, so an unnormalized job is never treated as "everywhere".
    """
    return (
        sql.SQL(
            "EXISTS ("
            " SELECT 1 FROM job_locations jl"
            " WHERE jl.job_listing_id = job_listings.id"
            " AND jl.normalized_location_id = ANY(%s::int[]))"
        ),
        [location_ids],
    )


# One country-tier selection's predicate (Perf Wave 2, C2). The fast branch seeks
# the denormalized ``primary_country`` — which carries real column stats, so the
# planner keeps the ordered ``idx_job_listings_open_country_keyset`` walk and
# early-stops at the LIMIT instead of top-N sorting ~25k rows. The fallback fires
# ONLY for rows whose ``primary_country IS NULL`` (multi-country, remote-only,
# untagged, or not-yet-backfilled) and re-runs the ORIGINAL country-tier test as
# a join-free int-array probe over that selection's own ``locations`` rows, so a
# not-yet-filled value is never a wrong answer. Binds ``[country_code,
# tier_ids]``. Never negated (the location filter is inclusion-only), so a NULL
# result on a NULL-``primary_country`` non-match is indistinguishable from false
# under the AND — exactly as the plain EXISTS was.
_COUNTRY_TIER_PREDICATE = sql.SQL(
    "("
    " job_listings.primary_country = %s"
    " OR ("
    "  job_listings.primary_country IS NULL AND EXISTS ("
    "   SELECT 1 FROM job_locations jl"
    "   WHERE jl.job_listing_id = job_listings.id"
    "   AND jl.normalized_location_id = ANY(%s::int[]))"
    " )"
    ")"
)


# ---------------------------------------------------------------------------
# Filter resolution (shared by the endpoint and the email digest)
# ---------------------------------------------------------------------------


class ResolvedSearchFilters(NamedTuple):
    """A request's filter set after its catalog lookups, ready for the WHERE clause.

    ``filters`` is what :func:`search_jobs` / :func:`build_search_where` take.
    The other two fields are the location resolution's intermediate results,
    which only the endpoint needs: it folds them into the cursor fingerprint so a
    catalog change mid-walk is a 409 rather than a silently different filter.
    """

    filters: SearchFilters
    location_descriptors: dict[str, LocationDescriptor]
    all_location_ids: list[int]


def resolve_search_filters(
    conn: Connection,
    *,
    status: str,
    since: datetime | None,
    categories: list[str] | None,
    subcategories: list[str] | None,
    levels: list[str] | None,
    companies: list[str] | None,
    company_categories: list[str] | None,
    locations: list[str] | None,
    include: list[str] | None,
    exclude: list[str] | None,
    owned_source_ids: list[str] | None,
) -> ResolvedSearchFilters:
    """Resolve a validated filter set into :class:`SearchFilters`.

    ONE implementation for every caller that has to match what the Recent Jobs
    page shows: ``GET /api/jobs/search`` (from the query string) and the email
    digest (from a user's saved filters, ``services/email_digest_selection.py``).
    A second copy of this mapping is exactly how the email would drift from the
    page it promises to match.

    Takes already-validated, de-duplicated values; validation belongs to each
    caller's boundary. ``owned_source_ids`` is an authorization input the caller
    resolves server-side for the reader (never from the request); it is carried
    through untouched.

    Two catalog lookups happen here, both only when their filter is active:

    * Locations: the selections resolve to their descriptors (which carry the
      live duplicate-name ranking), then to the ``locations.id`` set the WHERE
      clause actually probes (owner decision ③: one integer-set test on
      ``job_locations`` instead of a per-row ``locations`` join + ``upper()``),
      split into the country-tier fast paths and everything else (Perf Wave 2,
      C2). An active filter therefore costs two small catalog reads here rather
      than a cross-table join on every candidate job row.
    * Company type: the slugs resolve to their member company ids, so the SQL is
      the same ``company = ANY(...)`` shape as the ``company`` filter. ``None``
      when inactive; ``[]`` when active but nothing matched (match nothing).
    """
    location_descriptors = (
        resolve_location_selections(conn, locations) if locations else {}
    )
    country_paths, other_location_ids, all_location_ids = (
        resolve_location_filter(conn, locations, location_descriptors)
        if locations
        else ([], [], [])
    )
    company_category_ids = (
        resolve_company_category_members(conn, company_categories)
        if company_categories
        else None
    )
    # Annotated, not inferred: a bare dict literal widens to
    # dict[str, <union of everything>] and the unpack sites stop being
    # type-checked at all.
    filters: SearchFilters = {
        "status": status,
        "since": since,
        "categories": categories,
        "subcategories": subcategories,
        "levels": levels,
        "companies": companies,
        "company_category_ids": company_category_ids,
        "locations": locations,
        "location_ids": other_location_ids,
        "location_country_paths": country_paths,
        "include": include,
        "exclude": exclude,
        "owned_source_ids": owned_source_ids,
    }
    return ResolvedSearchFilters(
        filters=filters,
        location_descriptors=location_descriptors,
        all_location_ids=all_location_ids,
    )


# ---------------------------------------------------------------------------
# WHERE composition
# ---------------------------------------------------------------------------


def expand_levels(levels: list[str]) -> list[str]:
    """Apply the new_grad⊂entry hierarchy to a multi-select level filter.

    Selecting "entry" surfaces new-grad roles too; selecting "new_grad" stays
    exact. Same table as the single-value path in ``database._build_where`` — kept
    in code rather than joined from ``job_levels.parent_slug`` for the same reason
    stated there.
    """
    expanded: list[str] = []
    for level in levels:
        for slug in _LEVEL_FILTER_EXPANSION.get(level, [level]):
            if slug not in expanded:
                expanded.append(slug)
    return expanded


def expand_subcategories(subcategories: list[str]) -> list[str]:
    """Apply the full_stack widening to a multi-select subcategory filter.

    Selecting Frontend or Backend also surfaces Full Stack roles; selecting Full
    Stack stays EXACT — the relation is deliberately one-way, so a reader who
    asks specifically for full-stack work does not get every frontend job back.

    Order-preserving and de-duplicating, exactly like :func:`expand_levels`. The
    map itself lives in ``enrichment_writer`` beside the slug set, so there is
    one expansion rule rather than two that can drift.

    THIS IS THE SOLE EXPANDER FOR THIS PATH — see the module docstring.
    """
    expanded: list[str] = []
    for subcategory in subcategories:
        for slug in SUBCATEGORY_FILTER_EXPANSION.get(subcategory, (subcategory,)):
            if slug not in expanded:
                expanded.append(slug)
    return expanded


def subcategory_whole_categories(
    categories: list[str] | None, subcategories: list[str] | None
) -> list[str]:
    """The selected categories a subcategory filter leaves WHOLE.

    A subcategory is a specialty of ONE category, so it narrows only that
    category (``SUBCATEGORY_PARENT_BY_SLUG``). A selected category that none of
    the selected slugs belong to keeps all its jobs, and those rows match on
    their category rather than on a subcategory. An unknown slug belongs to no
    category, so it narrows nothing. ``[]`` when no category is selected, no
    subcategory is selected, or every selected category is narrowed.

    One rule for :func:`build_search_where` and for the email digest's
    confidence bar (``email_digest_selection``), which must check the
    subcategory label on exactly the rows this filter narrowed.
    """
    if not subcategories:
        return []
    narrowed = {
        SUBCATEGORY_PARENT_BY_SLUG[slug]
        for slug in subcategories
        if slug in SUBCATEGORY_PARENT_BY_SLUG
    }
    return [c for c in categories or [] if c not in narrowed]


def build_search_where(
    *,
    status: str,
    since: datetime | None = None,
    categories: list[str] | None = None,
    subcategories: list[str] | None = None,
    levels: list[str] | None = None,
    companies: list[str] | None = None,
    company_category_ids: list[str] | None = None,
    location_ids: list[int] | None = None,
    location_country_paths: list[tuple[str, list[int]]] | None = None,
    locations: list[str] | None = None,
    include: list[str] | None = None,
    exclude: list[str] | None = None,
    owned_source_ids: list[str] | None = None,
    cursor: JobCursor | None = None,
) -> tuple[sql.Composable, list]:
    """Compose the full filter set into one WHERE clause.

    Every dimension ANDs with the others, and multi-value dimensions OR within
    themselves — the same shape as the frontend's ``filterJobsByFilters``. ONE
    exception: a subcategory is a specialty of ONE category, so it narrows only
    that category's rows. A selected category none of the selected subcategories
    belong to (Product Manager + Backend) keeps all its rows.

    NULL-HIDING: ``enrichment_category = ANY(...)`` evaluates to NULL for an
    unenriched row, so an active category or level filter excludes the 65% of OPEN
    rows the enricher has not labelled yet. That is deliberate and matches the
    client matcher (``matchesCategory`` / ``matchesLevel`` both require a non-null
    value). It is stated here because the type docs in ``types/index.ts`` claimed
    the opposite for months.

    THE SUBCATEGORY DIMENSION HIDES HARDER, and the difference matters: ``&&``
    is false for ``'{}'`` and NULL for ``NULL``, so an active subcategory filter
    excludes BOTH the rows nobody has evaluated yet AND the rows evaluated to
    "no specialty applies". Mid-backfill that means an active filter hides every
    not-yet-labelled SWE row — on day 0, ALL of them. That is precisely why the
    reveal flag exists: the control stays hidden until coverage is high enough
    that the filter returns a sensible set rather than an almost-empty one.
    """
    conditions: list[sql.Composable] = []
    params: list = []

    conditions.append(sql.SQL("job_listings.status = %s"))
    params.append(status)

    if companies:
        conditions.append(sql.SQL("job_listings.company = ANY(%s::text[])"))
        params.append(list(companies))

    # Company type, as the member ids the router resolved. ANDs with the
    # ``companies`` clause above (the reader's followed boards). ``is not
    # None``, NOT truthiness: ``[]`` is an active filter that matched no
    # company and must return no rows, where a truthiness check would drop the
    # clause and return every job. Same plan shape as ``companies`` on prod:
    # the keyset ``Index Scan Backward`` with company as a ``Filter``, no Sort.
    # A private custom board is never a member, so an active filter hides it.
    if company_category_ids is not None:
        conditions.append(sql.SQL("job_listings.company = ANY(%s::text[])"))
        params.append(list(company_category_ids))

    if categories:
        if len(categories) == 1:
            # Plain equality on a single value, not ``= ANY(ARRAY[x])``: it is what
            # lets the planner take ``idx_job_listings_open_category_keyset`` as an
            # ordered equality seek rather than a bitmap + sort.
            conditions.append(sql.SQL("job_listings.enrichment_category = %s"))
            params.append(categories[0])
        else:
            conditions.append(sql.SQL("job_listings.enrichment_category = ANY(%s::text[])"))
            params.append(list(categories))

    if subcategories:
        # Array OVERLAP. `&&` gives OR-within-the-dimension for free AND hides
        # unlabelled rows without a second clause: `NULL && x` is NULL and
        # `'{}' && x` is false, so both the never-evaluated queue and the
        # evaluated-but-no-specialty terminal state drop out the moment a filter
        # is active. It ANDs with every other condition, including the cursor
        # comparison, and never touches `_KEYSET_ORDER_BY`.
        overlap = sql.SQL("job_listings.enrichment_subcategories && %s::text[]")
        # A specialty narrows only ITS category. A selected category that none
        # of the selected slugs belong to keeps all its jobs (Product Manager +
        # Backend returns every PM job plus the Backend SWE jobs; Software
        # Engineering + Business Ops + Sales returns every SWE job plus the
        # Sales jobs). An unknown slug belongs to no category, so it narrows
        # nothing. With no category selected, or every selected category
        # narrowed, it is the plain overlap. The category clause above has
        # already dropped NULL-category rows. Mirrored by `matchesSubcategory`
        # in the frontend's jobFilteringUtils.ts, and pinned for both by the
        # committed subcategory oracle.
        whole = subcategory_whole_categories(categories, subcategories)
        if whole:
            conditions.append(
                sql.SQL("(job_listings.enrichment_category = ANY(%s::text[]) OR {})").format(
                    overlap
                )
            )
            params.append(whole)
        else:
            conditions.append(overlap)
        params.append(expand_subcategories(subcategories))

    if levels:
        conditions.append(sql.SQL("job_listings.enrichment_level = ANY(%s::text[])"))
        params.append(expand_levels(levels))

    # Globally deactivated companies stay hidden regardless of what the caller
    # asked for — same public-read-path guard as ``/api/jobs``.
    conditions.append(_HIDDEN_COMPANY_PREDICATE)

    # ...and so do PRIVATE companies. This endpoint is allow-listed through the
    # public Vercel proxy and serves anonymous callers, so it is a public read
    # path in exactly the sense :data:`_USER_COMPANY_PREDICATE` means. It was
    # written before ``visibility`` existed and mirrored only the OTHER guard,
    # which left one user's private board readable by anyone the moment E7 landed
    # — rows, ``filtered_total`` and both recency tiles alike.
    #
    # The blanket form is the DEFAULT and the anonymous form: with no
    # ``owned_source_ids`` the SQL emitted here is byte-identical to what shipped,
    # which is what keeps the Leak-6 regression cases honest.
    #
    # The relaxed form applies ONLY to a caller whose owned ``custom:<id>``
    # namespaces the router resolved from ``user_companies`` against a validated
    # token. That set is closed and server-derived — see
    # :data:`database._OWNED_USER_COMPANY_PREDICATE` for why this is not the
    # request-derived "conditional leak" the blanket predicate's docstring warns
    # about. Without it the Recent feed could not show a reader their OWN custom
    # boards, which is the bug this branch exists to fix: the page migrated to
    # this endpoint and left the old client-side merge of
    # ``GET /api/users/companies/jobs`` behind.
    if owned_source_ids:
        conditions.append(_OWNED_USER_COMPANY_PREDICATE)
        params.append(list(owned_source_ids))
    else:
        conditions.append(_USER_COMPANY_PREDICATE)

    if since is not None:
        conditions.append(_SINCE_PREDICATE)
        params.append(since)

    if locations:
        # The location filter is ``loc(sel₁) OR loc(sel₂) OR …``. Country-tier
        # selections take the ``primary_country`` fast path (Perf Wave 2, C2);
        # every other selection and every selection's exact-name branch stay on
        # the pre-resolved id-set EXISTS (owner decision ③, app half). ``locations``
        # gates the filter as ACTIVE; the split is what it resolved to (see
        # :func:`resolve_location_filter`).
        location_branches: list[sql.Composable] = []
        for country_code, tier_ids in location_country_paths or []:
            location_branches.append(_COUNTRY_TIER_PREDICATE)
            params.append(country_code)
            params.append(tier_ids)
        other_ids = location_ids or []
        # Emit the id-set EXISTS whenever it carries rows, OR when there is no
        # country path at all — the latter keeps the name-miss case (an active
        # filter that resolved to nothing) matching NOTHING via ``= ANY('{}')``,
        # exactly as before. When country paths do the work and there are no other
        # ids, it is skipped so no dead empty-array semi-join is planned.
        if other_ids or not location_country_paths:
            clause, clause_params = _location_predicate(other_ids)
            location_branches.append(clause)
            params.extend(clause_params)
        conditions.append(
            sql.SQL("(") + sql.SQL(" OR ").join(location_branches) + sql.SQL(")")
        )

    if include:
        branches: list[sql.Composable] = []
        for term in include:
            clause, clause_params = _keyword_condition(term)
            branches.append(clause)
            params.extend(clause_params)
        conditions.append(sql.SQL("(") + sql.SQL(" OR ").join(branches) + sql.SQL(")"))

    for term in exclude or []:
        clause, clause_params = _keyword_condition(term)
        conditions.append(sql.SQL("NOT ") + clause)
        params.extend(clause_params)

    if cursor is not None:
        conditions.append(_CURSOR_PREDICATE)
        params.extend([cursor.first_seen_at, cursor.source_id, cursor.job_id])

    return sql.SQL(" WHERE ") + sql.SQL(" AND ").join(conditions), params


def search_jobs(
    conn: Connection,
    *,
    limit: int,
    cursor: JobCursor | None = None,
    **filters: Unpack[SearchFilters],
) -> list[dict]:
    """One page of the filtered keyset walk, newest ``first_seen_at`` first.

    Same column list, freshness join and ordering as ``database.get_jobs``' keyset
    mode, so a row serialized by this endpoint is byte-identical to the same row
    from ``/api/jobs`` and the frontend transformer is shared.

    ``cursor`` is an explicit parameter and deliberately NOT part of
    :class:`SearchFilters`: a page position belongs to the reader, not to the
    query, and keeping it out of the shared filter set is what makes it
    impossible to hand one to :func:`get_search_counts` — which would silently
    return "rows after here" instead of a total.
    """
    where, params = build_search_where(cursor=cursor, **filters)
    # ``db_cursor``, not ``cursor``: the keyset position parameter owns that name
    # here, and shadowing it would make the two silently interchangeable to a
    # reader. Matches ``database.get_jobs``.
    with conn.cursor() as db_cursor:
        db_cursor.execute(_DISABLE_JIT)
        query = sql.SQL("SELECT {} FROM {}{} {} {} LIMIT %s").format(
            _LIST_COLUMNS, _JOBS_TABLE, _FRESHNESS_JOIN, where, _KEYSET_ORDER_BY
        )
        db_cursor.execute(query, [*params, limit])
        return [_row_to_job_dict(row) for row in db_cursor.fetchall()]


# Disables Postgres' JIT for the statement that follows, for the rest of the
# transaction (``get_db`` rolls back at the end of every request, so the scope is
# exactly this request).
#
# Measured on prod: the built-in "Software Engineering" keyword set is six terms,
# each expanding to three per-field ILIKEs (``~*`` regexes since keywords became
# whole-word) plus an EXISTS, and the resulting OR-chain makes
# the planner emit 94 JIT-compiled functions — 1,044 ms of inlining/optimisation/
# emission on top of ~620 ms of actual work. The compiled code is then thrown away
# with the connection. JIT pays off for long analytical scans, not for a
# sub-second OLTP predicate evaluated once, so the cost here is pure overhead.
_DISABLE_JIT = sql.SQL("SET LOCAL jit = off")


def _header_counts_where(
    companies: list[str] | None,
    owned_source_ids: list[str] | None = None,
) -> tuple[sql.Composable, list]:
    """WHERE for the two recency tiles: the visible OPEN corpus the reader FOLLOWS.

    COMPANY-SCOPED, AND ONLY COMPANY-SCOPED. The tiles ignore category, level,
    keywords, locations, ``since`` and ``status`` — a "Past 24 Hours" number that
    shrank as the user typed in the keyword box would answer a different question
    while looking identical — but they have never counted companies the reader does
    not follow. On the client-side page this endpoint replaces, both figures came
    from ``selectRecentJobsTimeBasedCounts`` → ``selectAllJobsFromQuery`` →
    ``selectEnabledByCompanyId``, i.e. the enabled-companies prefilter and nothing
    else. Dropping that scope here would multiply the tiles by ~40x for a reader
    following 3 of 133 companies.

    The ``first_seen_at >= now() - interval '24 hours'`` bound is what keeps this
    cheap: it restricts the scan to a few hundred index entries of
    ``idx_job_listings_open_first_seen_keyset`` instead of counting all ~31k OPEN
    rows. The FILTERs at the call site then split that window into the two tiles.
    """
    conditions: list[sql.Composable] = [
        sql.SQL("job_listings.status = 'OPEN'"),
        sql.SQL("job_listings.first_seen_at >= now() - interval '24 hours'"),
        _HIDDEN_COMPANY_PREDICATE,
    ]
    params: list = []

    # The SAME private-company guard as ``build_search_where``, resolved the SAME
    # way for the same caller. Without it the tiles COUNT rows the list cannot
    # show, so the two numbers disagree with the feed beneath them and leak the
    # size of someone else's private board — and with the owner-scoped form on
    # only ONE of the two, the owner's own boards would be shown but not counted,
    # which is the same disagreement wearing the other sign.
    #
    # Appended (not seeded in the literal above) because its parameter must land
    # in the list at the position its placeholder occupies in the joined SQL —
    # i.e. before ``companies`` below.
    if owned_source_ids:
        conditions.append(_OWNED_USER_COMPANY_PREDICATE)
        params.append(list(owned_source_ids))
    else:
        conditions.append(_USER_COMPANY_PREDICATE)

    if companies:
        conditions.append(sql.SQL("job_listings.company = ANY(%s::text[])"))
        params.append(list(companies))
    return sql.SQL(" WHERE ") + sql.SQL(" AND ").join(conditions), params


# The two recency tiles, in ONE round trip. Both are ``FILTER`` clauses over a
# single scan bounded at 24 h, so the 3 h number is a subset of the 24 h one by
# construction.
#
# WHAT USED TO BE HERE — the expensive half. Until Wave-1 B1 this statement also
# carried ``(SELECT count(*) FROM {jobs}{filtered_where}) AS filtered_total`` — an
# EXACT count over the WHOLE matching set, which cannot early-stop the way the
# LIMITed page query does. On a keyword search it re-ran ``_KEYWORD_PREDICATE`` (a
# de-correlated hashed ``SubPlan``, LIMIT-independent) over the entire OPEN corpus,
# so page 1 evaluated the whole keyword predicate TWICE on one pooled connection;
# on a location search it re-ran the 25 k-row materialize a second time (~444 ms).
# Measured on prod that count was the villain of nearly every filtered page-1
# search — keyword page 1 ~1.45 s, location ~2.08 s — and it bought little a reader
# uses on a feed. Owner decision ①: DEFER it. It is now returned ``None`` and the
# client approximates the total from the rows it walks. The exact count, if ever
# wanted back, belongs behind a separate lightweight async request, not on the
# page-1 critical path.
#
# So this statement is now ONLY the tiles. The ``first_seen_at >= now() - interval
# '24 hours'`` bound is what keeps it cheap — a few hundred index entries of
# ``idx_job_listings_open_first_seen_keyset`` rather than a full-corpus scan. It is
# company-scoped and nothing else (``_header_counts_where``): a "Past 24 Hours"
# tile answers "how busy is the market I follow", not "how many rows match my
# current chips".
_SEARCH_COUNTS_SQL = sql.SQL(
    "SELECT"
    " count(*) FILTER"
    "   (WHERE job_listings.first_seen_at >= now() - interval '24 hours')"
    "   AS count_last_24h,"
    " count(*) FILTER"
    "   (WHERE job_listings.first_seen_at >= now() - interval '3 hours')"
    "   AS count_last_3h"
    " FROM {jobs}{header_where}"
)


def get_search_counts(conn: Connection, **filters: Unpack[SearchFilters]) -> SearchCounts:
    """The ``meta`` block for page 1: the two recency tiles, with a deferred total.

    ``filtered_total`` is ``None`` — the exact count is off the page-1 critical path
    since Wave-1 B1 (owner decision ①). The client approximates it from the rows it
    has walked. This deletes the second, expensive predicate evaluation entirely:
    page 1 no longer runs the keyword / location predicate a second time, and the
    ``build_search_where`` call the filtered count needed is gone.

    The two recency figures answer "how busy is the market I follow" and are scoped
    to ``companies`` only; see :func:`_header_counts_where`. ``**filters`` is kept
    in the signature (rather than narrowing to ``companies``) so the router still
    unpacks one shared filter set into both the page and count queries — a filter
    added to :class:`SearchFilters` stays a type error at every site that forgot it.

    The caller must not pass ``cursor``: the tiles are a property of the filter set,
    not of where the reader happens to be, and there is no way to hand one in — the
    keyset position is not part of :class:`SearchFilters`.
    """
    header_where, header_params = _header_counts_where(
        filters.get("companies"), filters.get("owned_source_ids")
    )
    query = _SEARCH_COUNTS_SQL.format(jobs=_JOBS_TABLE, header_where=header_where)
    with conn.cursor() as cursor:
        cursor.execute(_DISABLE_JIT)
        cursor.execute(query, header_params)
        row = cursor.fetchone()
        if not row:
            return SearchCounts(
                filtered_total=None, count_last_24h=0, count_last_3h=0
            )
        return SearchCounts(
            filtered_total=None,
            count_last_24h=int(row["count_last_24h"] or 0),
            count_last_3h=int(row["count_last_3h"] or 0),
        )
