"""Tier 2 of the location-normalization cascade: the Claude Haiku client.

Invoked ONLY on Tier-1 (alias cache) misses by the Unit-5 ``normalize_location``
task. Given one raw free-text location string, asks Claude Haiku 4.5 to return
one OR MORE canonical locations as structured JSON, validated into
``list[CanonicalLocation]``.

Design constraints (locked decisions — do not "simplify" away):

* **NO lat/lng** (Decision #7).
* **Per-location ``confidence``** (Decision #9) surfaced here; the floor is applied in Unit 5.
* **No retry library.** Procrastinate owns retries — client built with ``max_retries=0`` + ``timeout=LLM_TIMEOUT_SECONDS``.
* **Graceful degradation when ANTHROPIC_API_KEY is unset:** raise ``MissingAnthropicKeyError`` BEFORE
  constructing the client / making any call. Unit 5 catches it and degrades without burning retries.

Makes NO database calls (Decision #3 keeps the DB connection closed across the LLM call).
"""

from __future__ import annotations

import json
import logging
import re

import anthropic
from anthropic import AsyncAnthropic
from pydantic import BaseModel, ValidationError, field_validator, model_validator

from ..config import settings

logger = logging.getLogger(__name__)

HAIKU_MODEL = "claude-haiku-4-5-20251001"
# Room for a job that lists ~20+ places. Scrapers now join every office into
# job_listings.location (location_join), and Haiku writes ~50 tokens per place,
# so 1024 truncated the JSON for a 22-place Databricks job (2026-12-17) and the
# job ended up with no tags at all. The timeout grows with it (~7 s for 22).
MAX_TOKENS = 4096
LLM_TIMEOUT_SECONDS = 30.0
_VALID_KINDS = {"city", "region", "country", "remote"}


class LocationLLMError(Exception):
    """Base error: response unparseable into >=1 valid location. Lets Procrastinate retry."""


class MissingAnthropicKeyError(LocationLLMError):
    """anthropic_api_key falsy. Unit 5 catches this specifically and degrades WITHOUT retries."""


class CanonicalLocation(BaseModel):
    """One canonical location. NO lat/lng (Decision #7)."""

    canonical_name: str
    kind: str
    city: str | None = None
    region: str | None = None
    country: str | None = None
    remote_scope: str | None = None
    confidence: float

    @field_validator("kind")
    @classmethod
    def _kind_must_be_valid(cls, v: str) -> str:
        if v not in _VALID_KINDS:
            raise ValueError(f"kind must be one of {sorted(_VALID_KINDS)}; got {v!r}")
        return v

    @field_validator("confidence")
    @classmethod
    def _confidence_in_unit_range(cls, v: float) -> float:
        if not (0.0 <= v <= 1.0):
            raise ValueError(f"confidence must be in [0, 1]; got {v}")
        return v

    @model_validator(mode="after")
    def _kind_remote_scope_invariant(self) -> "CanonicalLocation":
        """Enforce the kind <-> remote_scope cross-field rule.

        A remote role has no specific worksite ``city``, but it MAY be scoped to a
        country or sub-national ``region`` (prod carries 'US - AZ - Remote',
        'Remote - Montana', 'BR - Brazil - Remote', ...) — those parts are kept so
        the scope's geography is not lost. A contradictory LLM response (kind='city'
        with remote_scope set, or kind='remote' carrying a city) becomes a
        ValidationError -> caught by _parse_envelope -> LocationLLMError, so
        Procrastinate retries.
        """
        if self.kind == "remote":
            if self.city is not None:
                raise ValueError(
                    "kind='remote' must have city=None (a remote role has no "
                    "worksite city); region/country may carry the remote's scope. "
                    f"got city={self.city!r}"
                )
        elif self.remote_scope is not None:
            raise ValueError(
                f"remote_scope is only valid for kind='remote'; got kind={self.kind!r} "
                f"remote_scope={self.remote_scope!r}"
            )
        return self


class _LocationsEnvelope(BaseModel):
    locations: list[CanonicalLocation]


SYSTEM_PROMPT = (
    "You normalize messy free-text job-posting location strings into a list of "
    "canonical locations. A single input string may contain ONE OR MORE "
    "locations (e.g. 'Sunnyvale, CA, USA; Kirkland, WA, USA' is two). For each "
    "location, return:\n"
    "- canonical_name: a clean human-readable label. For cities use "
    "'City, REGION, COUNTRY' with short region/country codes when unambiguous "
    "(e.g. 'San Francisco, CA, US'). For remote, use 'Remote (US)', 'Remote (EU)', "
    "'Remote (Global)', or a scoped form like 'Remote (AZ, US)' / 'Remote (Brazil)' "
    "when the remote is tied to a region/country.\n"
    "- kind: one of 'city', 'region', 'country', or 'remote'.\n"
    "- city, region, country: the structured parts (short codes, e.g. 'CA', 'US'). "
    "For city, use the standard common name without redundant suffixes "
    "(e.g. 'New York', not 'New York City' or 'NYC'). "
    "Set a part to null when it does not apply for the kind. For kind='remote', "
    "city is ALWAYS null, but if the posting scopes the remote to a country or "
    "sub-national region (e.g. 'US - AZ - Remote', 'Remote - Montana', "
    "'BR - Brazil - Remote'), set country (and region) to short codes so the scope "
    "is not lost; leave them null only for a fully unscoped remote.\n"
    "- remote_scope: ONLY for kind='remote'. Use 'global' when worldwide/unscoped, "
    "'us' or 'eu' for those zones, or a short country code for a country/region-"
    "scoped remote. Null for non-remote kinds.\n"
    "- confidence: your confidence in this single parsed location, 0.0 to 1.0.\n"
    "Strip embedded building/site codes, parenthetical annotations like '(HQ)', and "
    "reorder reversed inputs (e.g. 'United States, Washington, Redmond' is Redmond, "
    "WA, US). Treat a bare city-state (e.g. 'Singapore') as kind='country' with its "
    "country code. Treat the bare macro-region code 'AMER' (the Americas hiring "
    "region some ATS use) as the United States: kind='country', country='US', "
    "canonical_name 'United States', with high confidence. Do NOT invent "
    "coordinates. Do NOT include latitude or longitude."
)

FEW_SHOT_GUIDE = (
    "Examples:\n"
    'Input: "San Francisco, CA"\n'
    'Output: {"locations": [{"canonical_name": "San Francisco, CA, US", '
    '"kind": "city", "city": "San Francisco", "region": "CA", "country": "US", '
    '"remote_scope": null, "confidence": 0.97}]}\n'
    'Input: "Sunnyvale, CA, USA; Kirkland, WA, USA"\n'
    'Output: {"locations": [{"canonical_name": "Sunnyvale, CA, US", '
    '"kind": "city", "city": "Sunnyvale", "region": "CA", "country": "US", '
    '"remote_scope": null, "confidence": 0.96}, '
    '{"canonical_name": "Kirkland, WA, US", "kind": "city", "city": "Kirkland", '
    '"region": "WA", "country": "US", "remote_scope": null, "confidence": 0.96}]}\n'
    'Input: "Remote - United States"\n'
    'Output: {"locations": [{"canonical_name": "Remote (US)", "kind": "remote", '
    '"city": null, "region": null, "country": null, "remote_scope": "us", '
    '"confidence": 0.95}]}\n'
    'Input: "Remote"\n'
    'Output: {"locations": [{"canonical_name": "Remote (Global)", '
    '"kind": "remote", "city": null, "region": null, "country": null, '
    '"remote_scope": "global", "confidence": 0.9}]}\n'
    'Input: "US - AZ - Remote"\n'
    'Output: {"locations": [{"canonical_name": "Remote (AZ, US)", '
    '"kind": "remote", "city": null, "region": "AZ", "country": "US", '
    '"remote_scope": "us", "confidence": 0.9}]}'
)

_LOCATIONS_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "locations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "canonical_name": {"type": "string"},
                    "kind": {"type": "string", "enum": ["city", "region", "country", "remote"]},
                    "city": {"type": ["string", "null"]},
                    "region": {"type": ["string", "null"]},
                    "country": {"type": ["string", "null"]},
                    "remote_scope": {"type": ["string", "null"]},
                    "confidence": {"type": "number"},
                },
                "required": ["canonical_name", "kind", "city", "region", "country", "remote_scope", "confidence"],
            },
        }
    },
    "required": ["locations"],
}


def _build_user_message(raw: str) -> str:
    return f'{FEW_SHOT_GUIDE}\n\nNow normalize this input:\n"{raw}"'


def build_message_params(raw: str) -> dict:
    """The exact ``messages.create(...)`` kwargs for one raw string.

    Single source of truth for the request shape (model, prompt, structured-outputs
    schema). Shared by the sync production path below AND the eval's batch path, so
    the two can never drift — the eval must exercise the production prompt/schema.
    """
    return {
        "model": HAIKU_MODEL,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": _build_user_message(raw)}],
        "output_config": {"format": {"type": "json_schema", "schema": _LOCATIONS_SCHEMA}},
    }


def extract_text_content(response: object) -> str:
    """Join the text blocks of a Messages response (sync or batch)."""
    return "".join(
        getattr(block, "text", "")
        for block in getattr(response, "content", [])
        if getattr(block, "type", None) == "text"
    ).strip()


def _parse_envelope(raw_obj: object) -> list[CanonicalLocation]:
    try:
        envelope = _LocationsEnvelope.model_validate(raw_obj)
    except ValidationError as exc:
        raise LocationLLMError(f"LLM response failed schema validation: {exc}") from exc
    if not envelope.locations:
        raise LocationLLMError("LLM returned zero locations for a non-empty input")
    return envelope.locations


# --- cardinality guard -------------------------------------------------------
#
# A raw string can only name so many places. "San Francisco" is one; it is never
# ten. Prod had no such check, so an over-generating response was accepted whole
# and (under the pre-2026-09 append-only cache) fused permanently into the alias
# mapping -- the key 'remote' reached 29 locations including Riyadh.
#
# The bound is deliberately generous: real multi-site postings are separated by
# commas/semicolons, so the separator-group count is a fair ceiling, and
# MIN_PLAUSIBLE_LOCATIONS gives short strings ("Bay Area", "HQ") room to expand.
# A response over the bound is TRUNCATED to the ceiling and logged at ERROR --
# it is deliberately NOT raised. Raising sent the job through 5 Procrastinate
# retries (6 Haiku calls) and then marked it `normalization_status='failed'`,
# which is a DEAD END: scan_unnormalized only ever selects `IS NULL`, so nothing
# retries a failed job. One over-generating raw string would therefore leave
# every job carrying it with ZERO location tags, permanently -- invisible in
# location filters, and dropped into a `failed` bucket that already holds 4,073
# OPEN jobs and that nothing monitors.
#
# Too many tags is a visible, repairable error; no tags is an invisible,
# unrecoverable one. Truncation keeps the most likely locations (the model emits
# the primary first) and #283's replace semantics mean a later correction
# supersedes it cleanly.
_SEPARATORS = re.compile(r"[;,/|\n]")
# Six, not three. Separator-free metro strings legitimately expand: prod has
# "greater seattle area" (376 OPEN jobs), "bay area", "hq". A floor of 3 would
# truncate a correct Seattle/Bellevue/Redmond/Kirkland answer.
MIN_PLAUSIBLE_LOCATIONS = 6


def max_plausible_locations(raw: str) -> int:
    """Ceiling on how many locations ``raw`` could legitimately name."""
    groups = [g for g in _SEPARATORS.split(raw) if g.strip()]
    return max(MIN_PLAUSIBLE_LOCATIONS, len(groups))


def parse_locations_text(text: str, raw: str = "") -> list[CanonicalLocation]:
    """Parse a model text payload into >=1 ``CanonicalLocation``.

    Shared by the sync and batch paths. Raises ``LocationLLMError`` on empty /
    non-JSON / schema-invalid / zero-location output, and on a response naming
    implausibly many locations for the input (see the cardinality guard above).

    The guard is skipped when ``raw`` is not supplied -- the eval's batch path
    calls this without it, and the eval scores answers against a curated expected
    set rather than needing the guard.
    """
    if not text:
        raise LocationLLMError(f"LLM returned no text content for {raw!r}")
    try:
        raw_obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LocationLLMError(f"LLM returned non-JSON text for {raw!r}: {exc}") from exc
    locations = _parse_envelope(raw_obj)

    if raw:
        ceiling = max_plausible_locations(raw)
        if len(locations) > ceiling:
            dropped = [l.canonical_name for l in locations[ceiling:]]
            logger.error(
                "LLM over-generated for %r: %d locations for a string naming at most "
                "%d place(s). Truncating to the first %d and DROPPING %r. "
                "(Truncating rather than rejecting: a rejection retries 5x then marks "
                "the job 'failed', which nothing ever retries, leaving it with no tags.)",
                raw, len(locations), ceiling, ceiling, dropped,
            )
            locations = locations[:ceiling]
    return locations


def is_refusal(exc: BaseException) -> bool:
    """True when Anthropic refused the request, so asking again soon won't help.

    A refusal is a 4xx: no credits left (400), a bad key (401), a retired model
    (404). 408, 409 and 429 can clear on their own, so they are not refusals. They
    are the same 4xx codes the Anthropic SDK itself treats as retryable.
    """
    return (
        isinstance(exc, anthropic.APIStatusError)
        and exc.status_code < 500
        and exc.status_code not in (408, 409, 429)
    )


async def normalize_location_via_llm(raw: str) -> list[CanonicalLocation]:
    """Normalize one raw location string via Claude Haiku 4.5.

    Raises:
        MissingAnthropicKeyError: no key configured. No client built, no call made.
        LocationLLMError: response unparseable into >=1 valid location.
        anthropic.APIError: propagates (timeouts included). Procrastinate retries it,
            unless Anthropic refused the request (``_NoRetryOnRefusal`` in the task).
    """
    api_key = settings.anthropic_api_key  # read at call time
    if not api_key:
        logger.warning(
            "ANTHROPIC_API_KEY is not set; skipping Tier-2 LLM normalization for %r. "
            "Job will remain unnormalized for the safety-net.", raw,
        )
        raise MissingAnthropicKeyError("anthropic_api_key is not configured")

    client = AsyncAnthropic(api_key=api_key, max_retries=0, timeout=LLM_TIMEOUT_SECONDS)

    # Structured outputs (json_schema) — the only call path.
    response = await client.messages.create(**build_message_params(raw))
    text = extract_text_content(response)
    if not text:
        raise LocationLLMError(
            f"LLM returned no text content for {raw!r}; "
            f"stop_reason={getattr(response, 'stop_reason', None)!r}"
        )
    return parse_locations_text(text, raw)
