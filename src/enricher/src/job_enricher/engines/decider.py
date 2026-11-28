"""Decider engine — Perplexity's decision model as a classify engine.

Chosen by `classify:engine = decider` (OFF by default; prod keeps qwen). One
Decider call per job answers category, level and subcategories from the rubric
in `decider/rubric.json` (see job_enricher/decider.py for the call design).

It writes category, level and subcategories ONLY:
  * no tags — the enricher only classifies;
  * no locations — locations are not Decider's job. The item carries no
    `locations`, the recorder stores `[]`, and JVN's writer skips the location
    persist when `locations[]` is empty, so a Decider row never touches the
    job's existing locations (JVN's own location pipeline owns them).
It is classify-only: `judge` raises, and `judge-queue` skips Decider rows.

Unlike the open engines it is not a prompt-and-parse engine, so it implements
the `InferenceEngine` protocol directly rather than `ChunkEngine._call`. A failed
call raises `EngineError` for the chunk, which `classify-run` already counts and
retries on the next tick (`record_classify_failure`).
"""

from __future__ import annotations

from typing import Any

from job_enricher import decider as dec
from job_enricher.engines.base import CLASSIFY_LATENCY_FIELD, EngineError


class DeciderEngine:
    name = "decider"

    def __init__(
        self,
        model: str,
        *,
        client: dec.DeciderClient,
        rubric: dec.Rubric,
    ) -> None:
        self._model = model
        self._client = client
        self._rubric = rubric

    @property
    def provenance(self) -> str:
        """`classify_model` stamp: the model plus the rubric that produced the label."""
        return f"{self._model}+{self._rubric.version}.{self._rubric.content_hash()}"

    def classify(self, jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for job in jobs:
            try:
                label = dec.label_job(self._client, job, self._rubric, model=self._model)
            except dec.DeciderError as exc:
                raise EngineError(f"decider call failed: {exc}") from exc
            out.append(self._item(job, label))
        return out

    def judge(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        raise EngineError("decider is a classify-only engine; it cannot judge")

    def _item(self, job: dict[str, Any], label: dec.DeciderLabel) -> dict[str, Any]:
        subs = dec.deployable_subcategories(label.category, label.subcategories)
        return {
            "job_listing_id": job.get("job_listing_id"),
            "source_id": job.get("source_id"),
            "category": label.category,
            "level": label.level,
            "level_includes": list(dec.LEVEL_INCLUDES.get(label.level or "", [])),
            "subcategories": subs,
            "subcategory_confidence": label.subcategory_confidence if subs else None,
            "tags": [],
            "confidence": label.confidence,
            "reasoning": _reasoning(label, subs, self._rubric.version),
            CLASSIFY_LATENCY_FIELD: label.latency_ms,
        }


def _reasoning(label: dec.DeciderLabel, shipped: list[str] | None, version: str) -> str:
    """One line that keeps Decider's full answer, including a subcategory the
    enricher can't ship yet, so a later run can use it without another call."""
    def p(probs: dict[str, float], k: str | None) -> str:
        v = probs.get(k or "")
        return f"{v:.2f}" if v is not None else "?"

    subs = ", ".join(f"{s} {p(label.subcategory_probs, s)}" for s in label.subcategories) or "none"
    note = "" if shipped == label.subcategories else f" (shipped {shipped})"
    return (
        f"decider {version}: category {label.category} {p(label.category_probs, label.category)}; "
        f"level {label.level} {p(label.level_probs, label.level)}; subcategories {subs}{note}"
    )
