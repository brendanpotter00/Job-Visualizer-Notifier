"""Perplexity Decider: the rubric, the request, the HTTP client, the labels.

Decider (``POST https://api.perplexity.ai/v1/decisions``) answers multiple-choice
questions about a piece of text and returns a probability for every option. We
ask it, per job and in ONE call:

  * a ``category`` question (the 7 categories),
  * a ``level`` question (the 7 levels),
  * one subcategory question per category that has subcategories, each with a
    ``none`` option (``sub__software_engineering`` ...).

Only the subcategory answer for the category the call picked is kept. The top
option is the primary subcategory (``none`` means no subcategory); the option
ranked second is added when its probability is at least
``second_subcategory_min_p``; ``full_stack`` is never paired with ``frontend`` or
``backend``.

The question text lives in ``api/data/decider_rubric.json``; the provenance
stamp is ``<model>+<rubric version>.<rubric hash>``. The rubric is validated
against THIS backend's taxonomy (``enrichment_writer``). Its quality is measured
by the golden-set eval in ``api/eval/decider_eval.py``.

Ported from the retired laptop enricher (labelling only, the one-call design
only). The HTTP client is async because it runs inside a Procrastinate task.

THE API KEY never appears in a log line, an exception message or a return value:
it only ever goes into the ``Authorization`` header.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from ..enrichment_writer import CATEGORY_SLUGS, LEVEL_SLUGS, subcategories_for
from .clean import truncate_for_agent

RUBRIC_PATH = Path(__file__).resolve().parents[2] / "data" / "decider_rubric.json"
DECIDER_BASE_URL = "https://api.perplexity.ai"
DECISIONS_PATH = "/v1/decisions"
DEFAULT_MODEL = "pplx-decider-v1.3"

# $ per 1M input tokens (output tokens are free). docs.perplexity.ai, 2026-11-27.
# Only used to print an estimate in the tick notes.
PRICE_PER_M_INPUT: dict[str, float] = {
    "pplx-decider-v1.3": 0.02,
    "pplx-decider-v1.2": 0.02,
    "pplx-decider-flash-v1.3": 0.01,
    "pplx-decider-flash-v1.2": 0.01,
}

NONE_OPTION = "none"
SUB_PREFIX = "sub__"
# 429 is rate limiting; 5xx is the service. Everything else is the request's fault.
_RETRYABLE = frozenset({429, 500, 502, 503, 504})
# A bad or revoked key. Retrying cannot fix it, and neither can the next job.
_AUTH_FAILED = frozenset({401, 403})
_MAX_BACKOFF_S = 30.0
_FULL_STACK_CONFLICTS = frozenset({"frontend", "backend"})

# The level the rubric falls back to when a posting states neither a seniority
# word nor years of experience. It must follow the fallback in
# decider_rubric.json (`shared.level`).
UNSTATED_LEVEL = "mid"
# A row whose source captured no description is labelled from its title alone. A
# title that states a level ("Intern", "Senior") is enough to trust it. The
# fallback level is not: Decider is sure of it because the TITLE is silent, while
# the posting it never saw often asks for 8+ years. So a title-only fallback
# label is clamped to this ceiling, which keeps it out of the digest email
# (`email_digest_min_confidence`).
TITLE_ONLY_MAX_CONFIDENCE = 0.5
_NO_DESCRIPTION = "(no description captured; decide from the title and company)"


class DeciderError(RuntimeError):
    """One Decider request failed for good (bad request, malformed answer,
    retries exhausted). Fails that one job; the batch carries on."""


class DeciderAuthError(DeciderError):
    """Decider rejected the API key (401/403). Stops the whole run."""


# --- the rubric ---------------------------------------------------------------
@dataclass(frozen=True)
class Rubric:
    raw: dict[str, Any]

    @classmethod
    def load(cls, path: Path | str | None = None) -> "Rubric":
        p = Path(path) if path else RUBRIC_PATH
        rubric = cls(json.loads(p.read_text(encoding="utf-8")))
        rubric.validate()
        return rubric

    @property
    def version(self) -> str:
        return str(self.raw.get("version", "unversioned"))

    @property
    def model(self) -> str:
        return str(self.raw.get("model") or DEFAULT_MODEL)

    @property
    def second_min_p(self) -> float:
        return float(self.raw.get("second_subcategory_min_p", 0.25))

    @property
    def category_question(self) -> dict[str, Any]:
        q: dict[str, Any] = self.raw["shared"]["category"]
        return q

    @property
    def level_question(self) -> dict[str, Any]:
        q: dict[str, Any] = self.raw["shared"]["level"]
        return q

    @property
    def subcategory_questions(self) -> dict[str, dict[str, Any]]:
        qs: dict[str, dict[str, Any]] = self.raw.get("subcategories", {})
        return qs

    def slugs(self, category: str) -> list[str]:
        """The decided subcategory list for a category (without ``none``)."""
        q = self.subcategory_questions.get(category)
        if not q:
            return []
        return [k for k in q["criteria"] if k != NONE_OPTION]

    def content_hash(self) -> str:
        """Short hash of the rubric's canonical JSON — the provenance stamp."""
        canon = json.dumps(self.raw, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canon.encode("utf-8")).hexdigest()[:10]

    @property
    def provenance(self) -> str:
        """What produced a label: model plus the rubric version and hash."""
        return f"{self.model}+{self.version}.{self.content_hash()}"

    def validate(self) -> None:
        cat = set(self.category_question["criteria"])
        if cat != CATEGORY_SLUGS:
            raise ValueError(f"rubric category options {sorted(cat)} != {sorted(CATEGORY_SLUGS)}")
        lvl = set(self.level_question["criteria"])
        if lvl != LEVEL_SLUGS:
            raise ValueError(f"rubric level options {sorted(lvl)} != {sorted(LEVEL_SLUGS)}")
        for c, q in self.subcategory_questions.items():
            if c not in CATEGORY_SLUGS:
                raise ValueError(f"rubric has a subcategory question for unknown category {c!r}")
            if NONE_OPTION not in q["criteria"]:
                raise ValueError(f"subcategory question for {c!r} has no {NONE_OPTION!r} option")
        design = str(self.raw.get("design", "one_call"))
        if design != "one_call":
            raise ValueError(f"rubric design {design!r} is not supported (one_call only)")


# --- the request --------------------------------------------------------------
def build_state(
    *, title: str | None, company: str | None, location: str | None, clean_description: str
) -> dict[str, str]:
    """What Decider reads. The description is truncated to the agent budget."""
    return {
        "title": str(title or ""),
        "company": str(company or ""),
        "location": str(location or ""),
        "description": truncate_for_agent(clean_description) or _NO_DESCRIPTION,
    }


def _choice(q: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "choice", "criteria": q["criteria"]}
    if q.get("instructions"):
        out["instructions"] = q["instructions"]
    return out


def first_call_questions(rubric: Rubric) -> dict[str, Any]:
    """The one-call question set: category, level and every subcategory question."""
    questions = {
        "category": _choice(rubric.category_question),
        "level": _choice(rubric.level_question),
    }
    for cat, q in rubric.subcategory_questions.items():
        questions[SUB_PREFIX + cat] = _choice(q)
    return questions


def request_body(model: str, state: dict[str, str], questions: dict[str, Any]) -> dict[str, Any]:
    return {"model": model, "state": state, "questions": questions}


# --- the client ---------------------------------------------------------------
@dataclass
class DeciderResponse:
    answers: dict[str, Any]
    input_tokens: int
    latency_ms: int


class DeciderClient:
    """POST /v1/decisions with retries on 429, 5xx and network errors.

    ``Retry-After`` is honoured on a 429 (capped at 30s). 401/403 raise
    ``DeciderAuthError`` at once; any other 4xx raises ``DeciderError`` at once
    (a bad request does not get better by repeating it). The caller owns the
    ``httpx.AsyncClient``. ``retries`` counts every retry this client made, for
    the tick's stage timings."""

    def __init__(
        self,
        api_key: str,
        *,
        client: httpx.AsyncClient,
        base_url: str = DECIDER_BASE_URL,
        max_retries: int = 4,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        if not api_key:
            raise DeciderError("PERPLEXITY_API_KEY is not set")
        self._key = api_key
        self._url = base_url.rstrip("/") + DECISIONS_PATH
        self._client = client
        self._max_retries = max_retries
        self._sleep = sleep
        self.retries = 0

    async def decide(self, body: dict[str, Any]) -> DeciderResponse:
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        last = "no attempt made"
        for attempt in range(self._max_retries + 1):
            start = time.monotonic()
            try:
                resp = await self._client.post(self._url, json=body, headers=headers)
            except httpx.HTTPError as exc:  # network, timeout
                last = type(exc).__name__
                await self._backoff(attempt, None)
                continue
            latency = int((time.monotonic() - start) * 1000)
            if resp.status_code == 200:
                return _parse_ok(resp, latency)
            if resp.status_code in _AUTH_FAILED:
                raise DeciderAuthError(f"Decider rejected the API key (HTTP {resp.status_code})")
            if resp.status_code in _RETRYABLE:
                last = f"HTTP {resp.status_code}"
                await self._backoff(attempt, resp.headers.get("retry-after"))
                continue
            raise DeciderError(
                f"Decider HTTP {resp.status_code}: {self._scrub(_error_message(resp))}"
            )
        raise DeciderError(f"Decider failed after {self._max_retries + 1} attempts ({last})")

    async def _backoff(self, attempt: int, retry_after: str | None) -> None:
        if attempt >= self._max_retries:
            return
        self.retries += 1
        try:
            wait = float(retry_after) if retry_after else float(2 ** attempt)
        except ValueError:
            wait = float(2 ** attempt)
        await self._sleep(min(max(wait, 0.0), _MAX_BACKOFF_S))

    def _scrub(self, text: str) -> str:
        """Belt and braces: never let an echoed key reach a log line."""
        return text.replace(self._key, "[redacted]") if self._key in text else text


def _parse_ok(resp: httpx.Response, latency_ms: int) -> DeciderResponse:
    try:
        data = resp.json()
    except ValueError as exc:
        raise DeciderError("Decider returned a non-JSON 200 body") from exc
    answers = data.get("answers") if isinstance(data, dict) else None
    if not isinstance(answers, dict):
        raise DeciderError("Decider response has no answers object")
    try:
        input_tokens = int((data.get("usage") or {}).get("input_tokens") or 0)
    except (TypeError, ValueError, AttributeError) as exc:
        raise DeciderError("Decider response has a malformed usage object") from exc
    return DeciderResponse(answers=answers, input_tokens=input_tokens, latency_ms=latency_ms)


def _error_message(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error") or {}
        return str(err.get("message") or "")[:300]
    except (ValueError, AttributeError):
        return ""


# --- answers -> labels --------------------------------------------------------
def _top(answer: dict[str, Any]) -> tuple[str | None, dict[str, float]]:
    try:
        probs = {str(k): float(v) for k, v in (answer.get("probabilities") or {}).items()}
        choice = answer.get("choice")
        if choice is None and probs:
            choice = max(probs, key=lambda k: probs[k])
        return (str(choice) if choice is not None else None), probs
    except (TypeError, ValueError, AttributeError) as exc:
        raise DeciderError("Decider returned a malformed answer") from exc


def pick_subcategories(probs: dict[str, float], second_min_p: float) -> list[str]:
    """Primary = top option (``none`` -> no subcategory). The option ranked second
    is added when it is a real slug at or above `second_min_p`, unless it would
    pair ``full_stack`` with ``frontend``/``backend``."""
    ranked = sorted(probs.items(), key=lambda kv: (-kv[1], kv[0]))
    if not ranked or ranked[0][0] == NONE_OPTION:
        return []
    primary = ranked[0][0]
    out = [primary]
    if len(ranked) > 1:
        second, p = ranked[1]
        conflict = (
            (primary == "full_stack" and second in _FULL_STACK_CONFLICTS)
            or (second == "full_stack" and primary in _FULL_STACK_CONFLICTS)
        )
        if second != NONE_OPTION and p >= second_min_p and not conflict:
            out.append(second)
    return out


@dataclass
class DeciderLabel:
    category: str
    category_probs: dict[str, float]
    level: str
    level_probs: dict[str, float]
    # Decider's answer from the FULL rubric list — may hold slugs this backend
    # does not ship yet. `deployable_subcategories` maps it to what can be written.
    subcategories: list[str]
    subcategory_probs: dict[str, float]
    input_tokens: int = 0
    latency_ms: int = 0

    @property
    def subcategory_confidence(self) -> float | None:
        if not self.subcategories:
            return None
        return self.subcategory_probs.get(self.subcategories[0])

    @property
    def confidence(self) -> float | None:
        """Category+level confidence for the enrichment row: the lower of the two
        top-option probabilities."""
        ps = [p for p in (self.category_probs.get(self.category),
                          self.level_probs.get(self.level)) if p is not None]
        return round(min(ps), 4) if ps else None


async def label_job(
    client: DeciderClient, state: dict[str, str], rubric: Rubric
) -> DeciderLabel:
    """Label one job with one Decider call."""
    resp = await client.decide(
        request_body(rubric.model, state, first_call_questions(rubric))
    )
    category, cat_probs = _top(resp.answers.get("category") or {})
    level, lvl_probs = _top(resp.answers.get("level") or {})
    if category is None or category not in CATEGORY_SLUGS:
        raise DeciderError(f"Decider answered an unknown category {category!r}")
    if level is None or level not in LEVEL_SLUGS:
        raise DeciderError(f"Decider answered an unknown level {level!r}")

    chosen = resp.answers.get(SUB_PREFIX + category)
    sub_probs: dict[str, float] = {}
    if isinstance(chosen, dict):
        _, sub_probs = _top(chosen)
    allowed = set(rubric.slugs(category)) | {NONE_OPTION}
    sub_probs = {k: v for k, v in sub_probs.items() if k in allowed}
    subs = pick_subcategories(sub_probs, rubric.second_min_p) if sub_probs else []
    return DeciderLabel(
        category=category, category_probs=cat_probs,
        level=level, level_probs=lvl_probs,
        subcategories=subs, subcategory_probs=sub_probs,
        input_tokens=resp.input_tokens, latency_ms=resp.latency_ms,
    )


def deployable_subcategories(category: str | None, subcategories: list[str]) -> list[str] | None:
    """Map Decider's subcategories onto what this backend ships for ``category``
    (``enrichment_writer.SUBCATEGORIES_BY_CATEGORY``):
      * Decider said none -> ``[]`` (evaluated, none apply — TERMINAL; the writer
        turns it into NULL for a category that has no subcategories);
      * the primary ships for this category -> the shipped slugs, primary first;
      * the primary does not (a rubric slug added before the backend ships it)
        -> ``None``: not evaluated under the shipped list, so the column stays
        NULL and ``classify_reasoning`` keeps the answer for later.
    Every slug the rubric asks ships today, so the last case needs a rubric
    that runs ahead of the taxonomy."""
    if not subcategories:
        return []
    shipped = subcategories_for(category)
    if subcategories[0] not in shipped:
        return None
    return [s for s in subcategories if s in shipped]


def reasoning(label: DeciderLabel, shipped: list[str] | None, version: str) -> str:
    """One line that keeps Decider's full answer, including a subcategory we
    can't ship yet, so a later run can use it without another call. Stored in
    ``job_enrichment.classify_reasoning``."""
    def p(probs: dict[str, float], k: str | None) -> str:
        v = probs.get(k or "")
        return f"{v:.2f}" if v is not None else "?"

    subs = ", ".join(f"{s} {p(label.subcategory_probs, s)}" for s in label.subcategories) or "none"
    note = "" if shipped == label.subcategories else f" (shipped {shipped})"
    return (
        f"decider {version}: category {label.category} {p(label.category_probs, label.category)}; "
        f"level {label.level} {p(label.level_probs, label.level)}; subcategories {subs}{note}"
    )


def enrichment_result(
    *,
    job_listing_id: str,
    source_id: str,
    clean_description: str,
    label: DeciderLabel,
    rubric: Rubric,
) -> dict[str, Any]:
    """The ``apply_result`` payload for one Decider label:

    * no ``tags`` key — Decider only classifies, so the writer leaves the row's
      existing tags alone (a relabelled old-model row keeps its keyword tags);
    * ``locations: []`` and no ``raw_location`` — the writer then never touches
      the job's locations (the location pipeline owns them);
    * ``judge`` not run, so ``needs_human`` is false and the row publishes;
    * ``subcategories`` is ALWAYS present: a list (possibly ``[]``) or ``None``
      (primary slug not shipped -> column stays NULL).
    """
    subs = deployable_subcategories(label.category, label.subcategories)
    confidence = label.confidence
    if not clean_description.strip() and label.level == UNSTATED_LEVEL:
        confidence = min(
            confidence if confidence is not None else TITLE_ONLY_MAX_CONFIDENCE,
            TITLE_ONLY_MAX_CONFIDENCE,
        )
    return {
        "job_listing_id": job_listing_id,
        "source_id": source_id,
        "category": label.category,
        "level": label.level,
        "clean_description": clean_description,
        "classify_confidence": confidence,
        "classify_reasoning": reasoning(label, subs, rubric.version),
        # JVN has no classify_model column, so the model+rubric stamp rides here.
        "taxonomy_version": rubric.provenance,
        "locations": [],
        "judge": {"judged": False, "needs_human": False},
        "subcategories": subs,
        "subcategory_confidence": label.subcategory_confidence if subs else None,
        "subcategory_source": None if subs is None else "classify",
    }
