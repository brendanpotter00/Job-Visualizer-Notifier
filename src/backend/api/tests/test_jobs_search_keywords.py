"""Keyword semantics for ``GET /api/jobs/search`` — what ``include``/``exclude`` search,
how a term matches, and what happens to characters a pattern would otherwise interpret.

WHAT THIS FILE PROTECTS
-----------------------
Three invariants, all of which fail *silently* — a broken keyword filter still
returns 200 with a plausible list, and nobody downstream can tell that the list is
wrong:

1. **The haystack is exactly (title, raw location, company, tags).** Widening it is
   a performance regression with a name — ``department``/``team`` live in the
   ``details`` JSONB, and reading a JSONB key detoasts the full ~10 KB value per
   row, which is the access pattern that timed this table out in the 2026-07-13
   outage. Narrowing it (dropping tags, dropping company) is a search that quietly
   stops finding things. So the field list is pinned here in both directions: a
   test that a term in each field DOES match, and a test that a term in
   ``details`` does NOT.

2. **A user's term is a literal, never a pattern.** The term is compiled to a
   Postgres regex, and job titles are full of regex syntax ("C++ 100% Remote",
   "Engineer (Remote)", "Node.js"). An unescaped ``.`` matches any character, an
   unescaped ``+`` or ``(`` changes the pattern's shape or errors. The ``%``/``_``/
   ``\\`` cases from the LIKE era are kept: they must still be literals.

3. **A term matches WHOLE words, never a fragment of one** (strict: no plural or
   stem tolerance, by the owner's call). As a substring, ``− intern`` hid
   "International Payments", ``− mobile`` hid "Automobile …", and ``+ ai`` matched
   every "Mountain View" job. A word boundary is only required on a side of the
   term that ends in a letter or digit, so "C++" and ".NET" still match.

The single most dangerous case in this file is
:func:`test_a_row_with_no_location_survives_an_exclude_term_it_does_not_match`.
``job_listings.location`` is nullable, and without the ``COALESCE(location, '')``
in ``_KEYWORD_PREDICATE`` the whole OR-chain evaluates to NULL for a
location-less row (``false OR NULL OR false OR false`` = NULL), so ``AND NOT
(NULL)`` is NULL and Postgres drops the row. One negative keyword would then hide
every location-less job in the corpus, with no error anywhere.

Every test seeds a DECOY the filter has to reject — the near-miss row that a
regression would let through, or the row a regression would wrongly keep. Without
one, "the filter returned the row I seeded" is a statement about the seed, not
about the filter.
"""

import json

from scripts.shared.constants import SourceId

from .conftest import _insert_job, _insert_job_tag, _make_job

# Every seeded row shares this instant. Ordering is the pagination file's subject;
# this file only ever asks WHICH rows survive a filter, so the timestamp is held
# constant to keep it out of the way. Well in the past so it never drifts into the
# ``countLast24h`` / ``countLast3h`` windows and perturbs an unrelated assertion.
FIRST_SEEN_AT = "2026-05-01T12:00:00Z"

# Defaults chosen to contain NONE of the search terms used anywhere in this module.
# This matters more than it looks: ``_make_job``'s own defaults are company
# ``google`` and location ``Mountain View, CA``, and a decoy that happens to carry
# the term under test would make its test pass for the wrong reason (or fail for
# one). "acme" / "Springfield, IL" are inert against every term below.
NEUTRAL_TITLE = "Software Engineer"
NEUTRAL_COMPANY = "acme"
NEUTRAL_LOCATION = "Springfield, IL"


def _seed_job(conn, job_id: str, **overrides) -> str:
    """Insert one OPEN job with collision-free defaults; return its id."""
    _insert_job(conn, _make_job({
        "id": job_id,
        "title": NEUTRAL_TITLE,
        "company": NEUTRAL_COMPANY,
        "location": NEUTRAL_LOCATION,
        "source_id": SourceId.GOOGLE,
        "status": "OPEN",
        "first_seen_at": FIRST_SEEN_AT,
        "last_seen_at": FIRST_SEEN_AT,
        **overrides,
    }))
    return job_id


def _search(client, **params) -> set[str]:
    """Run one page-1 search and return the set of job ids it matched.

    The envelope assertions here are not ceremony — they buy every test in this
    module coverage of the COUNT query for free. ``get_search_counts`` composes
    the same WHERE clause as the page query through ``build_search_where`` but
    drops the freshness join and runs its own statement, so a keyword predicate
    that behaved differently across the two would be invisible in the ``jobs``
    array and show up only as a ``filteredTotal`` that disagrees with it. Every
    fixture here is a handful of rows against the default limit of 100, so the
    page is never full and the two numbers must be equal.
    """
    resp = client.get("/api/jobs/search", params=params)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    assert body["nextCursor"] is None, (
        "a fixture in this module grew past the default page size — the "
        "filteredTotal cross-check below is only valid on a non-full page"
    )
    meta = body["meta"]
    assert meta is not None, "page 1 (no cursor) must carry meta"
    assert meta["filteredTotal"] is None
    return {job["id"] for job in body["jobs"]}


# ---------------------------------------------------------------------------
# (1) The haystack: which fields an include term reaches
# ---------------------------------------------------------------------------


def test_a_tag_belonging_to_another_sources_job_of_the_same_id_does_not_match(
    client, db_conn
):
    """``job_tags`` is keyed by the composite ``(source_id, job_listing_id)``,
    because a job id is only unique WITHIN a source — Greenhouse and Apple both
    hand out short numeric ids and they collide constantly.

    If the EXISTS correlated on ``job_listing_id`` alone, one company's tags would
    silently answer for another company's job. Two rows sharing an id under
    different sources is the whole fixture.
    """
    shared_id = "4815162342"
    _seed_job(db_conn, shared_id, source_id=SourceId.GOOGLE, company="google")
    _seed_job(db_conn, shared_id, source_id=SourceId.APPLE, company="apple")
    # The tag hangs off the GOOGLE row only.
    _insert_job_tag(db_conn, SourceId.GOOGLE, shared_id, "kubernetes")

    resp = client.get("/api/jobs/search", params={"include": "kubernetes"})
    assert resp.status_code == 200, resp.text
    matched = {(job["sourceId"], job["id"]) for job in resp.json()["jobs"]}

    assert matched == {(SourceId.GOOGLE, shared_id)}, (
        "the tag subquery must correlate on source_id as well as id, or a tag "
        "leaks onto every same-id job from every other source"
    )


def test_raw_details_json_keys_are_not_searched(client, db_conn):
    """The haystack is columns, never the ``details`` blob.

    Touching a JSONB key detoasts the whole value per row, which is what timed
    ``/api/jobs`` out in 2026-07-13. Nothing the client matcher reads is lost by
    staying off it: ``department`` is no longer part of the client haystack at
    all (see the test above), and ``team`` is never populated by any transformer,
    so it has no client-side meaning to preserve.
    """
    _seed_job(db_conn, "in-details", details=json.dumps({
        "department": "Quixotic", "team": "Quixotic Platform",
    }))
    _seed_job(db_conn, "in-title", title="Quixotic Engineer")

    assert _search(client, include="quixotic") == {"in-title"}


# ---------------------------------------------------------------------------
# (2) Composition: OR within a dimension, AND across include/exclude
# ---------------------------------------------------------------------------


def test_exclude_removes_every_row_a_term_matches_anywhere_in_the_haystack(
    client, db_conn
):
    """``exclude`` searches the SAME four fields ``include`` does.

    A negative keyword that only consulted the title would leave the user staring
    at rows they explicitly filtered out, with no way to express what they meant.
    One decoy per field, so a dropped branch of the OR-chain surfaces as a named
    id in the diff rather than as a count.
    """
    _seed_job(db_conn, "keep", title="Backend Engineer")
    _seed_job(db_conn, "drop-by-title", title="Contract Backend Engineer")
    # A hyphen is a word boundary, so the whole word "contract" is in this slug.
    _seed_job(db_conn, "drop-by-company", company="contract-co")
    _seed_job(db_conn, "drop-by-location", location="Contract City, TX")
    _seed_job(db_conn, "drop-by-tag")
    _insert_job_tag(db_conn, SourceId.GOOGLE, "drop-by-tag", "contract-to-hire")

    assert _search(client, exclude="contract") == {"keep"}


def test_a_row_with_no_location_survives_an_exclude_term_it_does_not_match(
    client, db_conn
):
    """THE case this file exists for. ``location`` is nullable.

    Without ``COALESCE(job_listings.location, '')`` the OR-chain for a
    location-less row is ``false OR NULL OR false OR false`` = **NULL**, and the
    exclude path wraps that in ``AND NOT (…)``. ``NOT NULL`` is NULL, which is not
    TRUE, so Postgres drops the row from the result set — one negative keyword
    would silently hide every location-less job in the corpus.

    Note that the include path is immune (a NULL there correctly fails to match),
    so this is only ever reachable through ``exclude``, which is exactly why it
    survived review as "defensive noise" once already.

    The fixture is built so the assertion inverts if the COALESCE is removed: the
    two ``location=None`` rows differ only in whether the term is present in their
    TITLE, so a regression keeps the one that should be dropped and drops the one
    that should be kept.
    """
    _seed_job(db_conn, "null-loc-keep", title="Data Analyst", location=None)
    _seed_job(db_conn, "has-loc-keep", title="Data Analyst")
    _seed_job(db_conn, "null-loc-drop", title="Head Chef", location=None)
    _seed_job(db_conn, "has-loc-drop", title="Head Chef")

    survivors = _search(client, exclude="chef")

    assert "null-loc-keep" in survivors, (
        "a job with a NULL location that does not match the exclude term was "
        "dropped — the COALESCE(location, '') guard in _KEYWORD_PREDICATE is "
        "gone and NOT (NULL) is silently discarding rows"
    )
    assert survivors == {"null-loc-keep", "has-loc-keep"}


# ---------------------------------------------------------------------------
# (3) Whole words: the false friends a substring match got wrong
# ---------------------------------------------------------------------------


def test_a_word_boundary_holds_in_every_haystack_field(client, db_conn):
    """The boundary rule applies to location, company and tags, not just title —
    each field has its own decoy that contains the term mid-word."""
    _seed_job(db_conn, "loc-word", location="Remote - Mobile, AL")
    _seed_job(db_conn, "loc-decoy", location="Automobile City, MI")
    _seed_job(db_conn, "company-word", company="mobile-co")
    _seed_job(db_conn, "company-decoy", company="automobileco")
    _seed_job(db_conn, "tag-word")
    _seed_job(db_conn, "tag-decoy")
    _insert_job_tag(db_conn, SourceId.GOOGLE, "tag-word", "mobile")
    _insert_job_tag(db_conn, SourceId.GOOGLE, "tag-decoy", "automobile")

    assert _search(client, include="mobile") == {"loc-word", "company-word", "tag-word"}


def test_a_multi_word_term_is_an_adjacent_phrase(client, db_conn):
    """Words in order, next to each other, bounded at both ends. Any run of spaces
    between the words counts, because ATS titles are not tidy about spacing."""
    _seed_job(db_conn, "mts", title="Member of Technical Staff")
    _seed_job(db_conn, "mts-spaced", title="Member of  Technical Staff")
    _seed_job(db_conn, "reordered", title="Technical Member of Staff")
    _seed_job(db_conn, "glued", title="Member of Technicality")

    assert _search(client, include="member of technical") == {"mts", "mts-spaced"}
    assert _search(client, exclude="member of technical") == {"reordered", "glued"}


def test_a_boundary_is_only_required_on_a_letter_or_digit_edge(client, db_conn):
    """``\\y`` sits between a word and a non-word character, so a blanket
    ``\\yc\\+\\+\\y`` would demand a letter straight after "++" and never match
    "C++ Developer". The boundary is emitted only where the term's own edge is a
    letter or digit — each decoy is the near miss that rule must still reject."""
    _seed_job(db_conn, "cpp", title="C++ Developer")
    _seed_job(db_conn, "objcpp", title="ObjC++ Developer")
    _seed_job(db_conn, "csharp", title="C#/.NET Developer")
    _seed_job(db_conn, "aspnet", title="ASP.NET Developer")
    _seed_job(db_conn, "node", title="Node.js Engineer")
    _seed_job(db_conn, "nodex", title="Nodexjs Engineer")

    assert _search(client, include="C++") == {"cpp"}
    assert _search(client, include="c#") == {"csharp"}
    assert _search(client, include=".net") == {"csharp", "aspnet"}
    assert _search(client, include="node.js") == {"node"}


# ---------------------------------------------------------------------------
# (4) Pattern metacharacters are literals, not patterns
# ---------------------------------------------------------------------------


def test_regex_syntax_in_a_term_is_matched_literally(client, db_conn):
    """The term is compiled to a regex, so every character with regex meaning is
    escaped. Each decoy is what the UNESCAPED pattern would have matched: ``.`` as
    any character, ``(…)`` as a group, ``+`` as "one or more", ``[…]`` as a
    character class, ``*`` as the ``***=`` "director" at the start of a pattern."""
    _seed_job(db_conn, "parens", title="Engineer (Remote)")
    _seed_job(db_conn, "no-parens", title="Engineer Remote")
    _seed_job(db_conn, "dot", title="a.b Engineer")
    _seed_job(db_conn, "any-char", title="axb Engineer")
    _seed_job(db_conn, "plus", title="Go+ Engineer")
    _seed_job(db_conn, "repeated", title="Goo Engineer")
    _seed_job(db_conn, "brackets", title="[Hybrid] Engineer")
    _seed_job(db_conn, "class", title="H Engineer")
    _seed_job(db_conn, "director", title="***=x Engineer")

    assert _search(client, include="(remote)") == {"parens"}
    assert _search(client, include="a.b") == {"dot"}
    assert _search(client, include="go+") == {"plus"}
    assert _search(client, include="[hybrid]") == {"brackets"}
    assert _search(client, include="***=x") == {"director"}


# ---------------------------------------------------------------------------
# (5) LIKE-era metacharacters stay literals too
# ---------------------------------------------------------------------------


def test_backslash_in_a_term_matches_a_literal_backslash(client, db_conn):
    """The escape character itself.

    This fixture makes the failure a full inversion rather than a widening: with
    ``\\`` unescaped, the regex ``C:\\Drivers`` reads ``\\D`` as "any non-digit",
    so it matches "C:Drivers" (``D`` is a non-digit) and NOT "C:\\Drivers" — the
    regression returns the decoy and not the row the user was looking for. A bare
    ``\\`` term degrades further: a trailing backslash is an invalid regex, so the
    request would 500. (Under the old LIKE match the same two terms failed the same
    two ways, which is why the test predates the regex.)
    """
    _seed_job(db_conn, "with-backslash", title=r"Windows C:\Drivers Engineer")
    _seed_job(db_conn, "without-backslash", title="Windows C:Drivers Engineer")

    assert _search(client, include=r"C:\Drivers") == {"with-backslash"}
    assert _search(client, include="\\") == {"with-backslash"}


def test_accented_terms_match_case_insensitively_in_both_directions(client, db_conn):
    """``~*`` case-folds non-ASCII too, and the search box is UTF-8 end to end.

    Both directions are asserted because the folding is done by the database's
    ctype: a lower-cased term against an upper-cased title exercises a different
    half of the comparison than the reverse, and a C-collation database would pass
    one and fail the other.

    The unaccented decoy pins the other edge: the match case-folds, it does NOT
    accent-fold, so "Ingenieur" is a different string from "Ingénieur" and must
    not be swept in. The last assertion pins the locale's notion of a word: an
    accented letter is a WORD character, so "café" does not match inside
    "Cafémanager" — the same rule the client matcher's ``\\p{L}`` applies.
    """
    _seed_job(db_conn, "cafe-glued", title="Cafémanager")
    _seed_job(db_conn, "accent-lower", title="Ingénieur Logiciel")
    _seed_job(db_conn, "accent-upper", title="INGÉNIEUR LOGICIEL")
    _seed_job(db_conn, "unaccented", title="Ingenieur Logiciel")

    accented = {"accent-lower", "accent-upper"}
    assert _search(client, include="INGÉNIEUR") == accented
    assert _search(client, include="ingénieur") == accented
    assert _search(client, include="café") == set()


# ---------------------------------------------------------------------------
# (6) The empty result is a first-class answer, not an error
# ---------------------------------------------------------------------------
