"""Perplexity Decider: the rubric, the request, the HTTP client, the labels.

Decider (`POST https://api.perplexity.ai/v1/decisions`) is a decision model: it
answers multiple-choice questions about a piece of text and returns a probability
for every option. The enricher asks it, per job:

  * a ``category`` question (the 6 categories),
  * a ``level`` question (the 7 levels),
  * one subcategory question per category that has subcategories, each with a
    ``none`` option (``sub__software_engineering`` ...).

That is the ONE-CALL design. Only the subcategory answer for the category the
call picked is kept. The TWO-CALL design asks category + level first, then only
the chosen category's subcategory question.

Subcategory rule (kept from the 2026-11-26 test): the top option is the primary
subcategory and ``none`` means no subcategory; the option ranked second is added
when its probability is at least ``second_subcategory_min_p``; ``full_stack`` is
never paired with ``frontend`` or ``backend``.

The questions' text — instructions plus one description per option — is the
RUBRIC, kept in ``decider/rubric.json`` so tuning it never touches code. The
rubric's option keys ARE the decided subcategory lists
(docs/implementations/expandingSubcategories/README.md); `Rubric.validate`
checks them against the canonical categories and levels.

This module is shared by the ``decider`` classify engine (engines/decider.py)
and the ``decider-run`` evaluation command. It never logs or returns the API
key: the key only ever goes into the ``Authorization`` header.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from job_enricher import taxonomy as tax
from job_enricher.enrich_config import DECIDER_MODEL_DEFAULT
from job_enricher.store import REPO_ROOT

logger = logging.getLogger(__name__)

RUBRIC_PATH = REPO_ROOT / "decider" / "rubric.json"
DECIDER_BASE_URL = "https://api.perplexity.ai"
DECISIONS_PATH = "/v1/decisions"

# $ per 1M input tokens (output tokens are free). docs.perplexity.ai, 2026-11-27.
PRICE_PER_M_INPUT: dict[str, float] = {
    "pplx-decider-v1.3": 0.02,
    "pplx-decider-v1.2": 0.02,
    "pplx-decider-flash-v1.3": 0.01,
    "pplx-decider-flash-v1.2": 0.01,
}

# EXPERIMENT.md word caps; decider-run refuses a rubric over either.
SHARED_WORD_CAP = 600
SUB_RUBRIC_WORD_CAP = 400

NONE_OPTION = "none"
SUB_PREFIX = "sub__"
DESIGNS = ("one_call", "two_call")
# 429 is rate limiting; 5xx is the service. Everything else is the request's fault.
_RETRYABLE = frozenset({429, 500, 502, 503, 504})
_FULL_STACK_CONFLICTS = frozenset({"frontend", "backend"})

LEVEL_INCLUDES: dict[str, list[str]] = {
    "intern": ["intern"],
    "new_grad": ["new_grad", "entry"],
    "entry": ["entry"],
    "mid": ["mid"],
    "senior": ["senior"],
    "senior_plus": ["senior_plus"],
    "manager": ["manager"],
}


class DeciderError(RuntimeError):
    """A Decider request failed for good (bad request, auth, retries exhausted)."""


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
    def design(self) -> str:
        return str(self.raw.get("design", "one_call"))

    @property
    def second_min_p(self) -> float:
        return float(self.raw.get("second_subcategory_min_p", 0.25))

    @property
    def category_question(self) -> dict[str, Any]:
        return self.raw["shared"]["category"]

    @property
    def level_question(self) -> dict[str, Any]:
        return self.raw["shared"]["level"]

    @property
    def subcategory_questions(self) -> dict[str, dict[str, Any]]:
        return self.raw.get("subcategories", {})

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

    def word_counts(self) -> dict[str, int]:
        """Words per rubric part (instructions + every option description).
        EXPERIMENT.md caps the shared rubric near 600 and each sub-rubric near 400."""
        def words(q: dict[str, Any]) -> int:
            text = str(q.get("instructions") or "") + " " + " ".join(
                str(v or "") for v in q["criteria"].values()
            )
            return len(text.split())

        out = {"shared": words(self.category_question) + words(self.level_question)}
        for cat, q in self.subcategory_questions.items():
            out[cat] = words(q)
        return out

    def validate(self) -> None:
        cat = set(self.category_question["criteria"])
        if cat != set(tax.CATEGORIES):
            raise ValueError(f"rubric category options {sorted(cat)} != {sorted(tax.CATEGORIES)}")
        lvl = set(self.level_question["criteria"])
        if lvl != set(tax.LEVELS):
            raise ValueError(f"rubric level options {sorted(lvl)} != {sorted(tax.LEVELS)}")
        for c, q in self.subcategory_questions.items():
            if c not in tax.CATEGORIES:
                raise ValueError(f"rubric has a subcategory question for unknown category {c!r}")
            if NONE_OPTION not in q["criteria"]:
                raise ValueError(f"subcategory question for {c!r} has no {NONE_OPTION!r} option")
        if self.design not in DESIGNS:
            raise ValueError(f"rubric design {self.design!r} not in {DESIGNS}")


# --- the request --------------------------------------------------------------
def build_state(job: dict[str, Any]) -> dict[str, str]:
    """What Decider reads. The description is the enricher's cleaned text, already
    truncated for agents by `classify-queue` (`truncate_for_agent`)."""
    return {
        "title": str(job.get("title") or ""),
        "company": str(job.get("company") or ""),
        "location": str(job.get("raw_location") or ""),
        "description": str(job.get("clean_description") or "")
        or "(no description captured; decide from the title and company)",
    }


def _choice(q: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"type": "choice", "criteria": q["criteria"]}
    if q.get("instructions"):
        out["instructions"] = q["instructions"]
    return out


def first_call_questions(rubric: Rubric, design: str) -> dict[str, Any]:
    questions = {
        "category": _choice(rubric.category_question),
        "level": _choice(rubric.level_question),
    }
    if design == "one_call":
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
    request_id: str | None


class DeciderClient:
    """POST /v1/decisions with retries on 429 and 5xx.

    `Retry-After` is honoured on a 429. Any other 4xx raises at once (a bad
    request does not get better by repeating it). The key is read once and only
    ever placed in the Authorization header, never in a message or a log line."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DECIDER_BASE_URL,
        timeout: float = 90.0,
        max_retries: int = 4,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key:
            raise DeciderError("PERPLEXITY_API_KEY is not set")
        self._key = api_key
        self._url = base_url.rstrip("/") + DECISIONS_PATH
        self._client = client or httpx.Client(timeout=timeout)
        self._max_retries = max_retries
        self._sleep = sleep

    def decide(self, body: dict[str, Any]) -> DeciderResponse:
        headers = {"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"}
        last = "no attempt made"
        for attempt in range(self._max_retries + 1):
            start = time.monotonic()
            try:
                resp = self._client.post(self._url, json=body, headers=headers)
            except httpx.HTTPError as exc:  # network, timeout
                last = f"{type(exc).__name__}"
                self._backoff(attempt, None)
                continue
            latency = int((time.monotonic() - start) * 1000)
            if resp.status_code == 200:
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
                return DeciderResponse(
                    answers=answers,
                    input_tokens=input_tokens,
                    latency_ms=latency,
                    request_id=resp.headers.get("x-request-id"),
                )
            if resp.status_code in _RETRYABLE:
                last = f"HTTP {resp.status_code}"
                self._backoff(attempt, resp.headers.get("retry-after"))
                continue
            raise DeciderError(f"Decider HTTP {resp.status_code}: {_error_message(resp)}")
        raise DeciderError(f"Decider failed after {self._max_retries + 1} attempts ({last})")

    def _backoff(self, attempt: int, retry_after: str | None) -> None:
        if attempt >= self._max_retries:
            return
        try:
            wait = float(retry_after) if retry_after else float(2 ** attempt)
        except ValueError:
            wait = float(2 ** attempt)
        self._sleep(min(wait, 30.0))


def _error_message(resp: httpx.Response) -> str:
    try:
        err = resp.json().get("error") or {}
        return str(err.get("message") or "")[:300]
    except (ValueError, AttributeError):
        return ""


# --- answers -> labels --------------------------------------------------------
def _top(answer: dict[str, Any]) -> tuple[str | None, float | None, dict[str, float]]:
    try:
        probs = {str(k): float(v) for k, v in (answer.get("probabilities") or {}).items()}
        choice = answer.get("choice")
        if choice is None and probs:
            choice = max(probs, key=probs.get)
        conf = answer.get("confidence")
        return (str(choice) if choice is not None else None,
                float(conf) if conf is not None else None, probs)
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
    category: str | None
    category_confidence: float | None
    category_probs: dict[str, float]
    level: str | None
    level_confidence: float | None
    level_probs: dict[str, float]
    subcategories: list[str]
    subcategory_probs: dict[str, float]
    sub_answers: dict[str, dict[str, Any]] = field(default_factory=dict)
    input_tokens: int = 0
    latency_ms: int = 0
    calls: int = 1

    @property
    def subcategory_confidence(self) -> float | None:
        if not self.subcategories:
            return None
        return self.subcategory_probs.get(self.subcategories[0])

    @property
    def confidence(self) -> float | None:
        """Category+level confidence for the enrichment row: the lower of the two
        top-option probabilities."""
        ps = [p for p in (self.category_probs.get(self.category or ""),
                          self.level_probs.get(self.level or "")) if p is not None]
        return round(min(ps), 4) if ps else None

    def cost_usd(self, model: str) -> float:
        return self.input_tokens * PRICE_PER_M_INPUT.get(model, 0.02) / 1_000_000

    def to_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "category_confidence": self.category_confidence,
            "category_probs": self.category_probs,
            "level": self.level,
            "level_confidence": self.level_confidence,
            "level_probs": self.level_probs,
            "subcategories": self.subcategories,
            "subcategory_confidence": self.subcategory_confidence,
            "subcategory_probs": self.subcategory_probs,
            "sub_answers": self.sub_answers,
            "confidence": self.confidence,
            "input_tokens": self.input_tokens,
            "latency_ms": self.latency_ms,
            "calls": self.calls,
        }


def label_job(
    client: DeciderClient,
    job: dict[str, Any],
    rubric: Rubric,
    *,
    model: str = DECIDER_MODEL_DEFAULT,
    design: str | None = None,
) -> DeciderLabel:
    """Label one job with one call (or two, under the two-call design)."""
    design = design or rubric.design
    if design not in DESIGNS:
        raise ValueError(f"unknown design {design!r}")
    state = build_state(job)
    first = client.decide(request_body(model, state, first_call_questions(rubric, design)))
    category, cat_conf, cat_probs = _top(first.answers.get("category") or {})
    level, lvl_conf, lvl_probs = _top(first.answers.get("level") or {})
    if category not in tax.CATEGORIES:
        raise DeciderError(f"Decider answered an unknown category {category!r}")
    if level not in tax.LEVELS:
        raise DeciderError(f"Decider answered an unknown level {level!r}")

    sub_answers: dict[str, dict[str, Any]] = {}
    for name, ans in first.answers.items():
        if name.startswith(SUB_PREFIX) and isinstance(ans, dict):
            choice, conf, probs = _top(ans)
            sub_answers[name[len(SUB_PREFIX):]] = {
                "choice": choice, "confidence": conf, "probabilities": probs,
            }
    tokens, latency, calls = first.input_tokens, first.latency_ms, 1

    if design == "two_call" and category in rubric.subcategory_questions:
        second = client.decide(request_body(
            model, state,
            {SUB_PREFIX + category: _choice(rubric.subcategory_questions[category])},
        ))
        choice, conf, probs = _top(second.answers.get(SUB_PREFIX + category) or {})
        sub_answers[category] = {"choice": choice, "confidence": conf, "probabilities": probs}
        tokens, latency, calls = tokens + second.input_tokens, latency + second.latency_ms, 2

    chosen = sub_answers.get(category, {})
    sub_probs = chosen.get("probabilities") or {}
    allowed = set(rubric.slugs(category)) | {NONE_OPTION}
    sub_probs = {k: v for k, v in sub_probs.items() if k in allowed}
    subs = pick_subcategories(sub_probs, rubric.second_min_p) if sub_probs else []
    return DeciderLabel(
        category=category, category_confidence=cat_conf, category_probs=cat_probs,
        level=level, level_confidence=lvl_conf, level_probs=lvl_probs,
        subcategories=subs, subcategory_probs=sub_probs, sub_answers=sub_answers,
        input_tokens=tokens, latency_ms=latency, calls=calls,
    )


def deployable_subcategories(category: str | None, subcategories: list[str]) -> list[str] | None:
    """Map Decider's subcategories onto what the enricher can ship TODAY.

    The rubric asks the full decided lists, but write-back only accepts the slugs
    in `taxonomy.SUBCATEGORIES`, and only on `SUBCATEGORY_PARENT` rows. So:
      * Decider said none -> ``[]`` (evaluated, none apply);
      * the primary is shippable -> the shippable slugs, primary first;
      * the primary is not shippable yet (a new slug, or any non-SWE slug) ->
        ``None``: not evaluated under the shipped list, so the row is not marked
        done and a later run can label it once the slug ships.
    When the shipped list grows, this follows it with no change here."""
    if not subcategories:
        return []
    if category != tax.SUBCATEGORY_PARENT or subcategories[0] not in tax.SUBCATEGORIES:
        return None
    return [s for s in subcategories if s in tax.SUBCATEGORIES]


def is_decider_model(classify_model: str | None) -> bool:
    """True for an enrichment whose `classify_model` came from the decider engine."""
    return bool(classify_model) and str(classify_model).startswith("pplx-decider")
