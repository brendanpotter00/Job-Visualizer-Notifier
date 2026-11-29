"""Perplexity Decider job labelling, run from the backend.

Ported from the laptop enricher (``src/enricher``), keeping only what labelling
needs:

* ``clean`` — the deterministic description cleaner (no LLM);
* ``labels`` — the rubric, the request, the HTTP client and the answer-to-label
  rules (one-call design only).

The experiment harness (decider-run / score / compare / review) stays in the
enricher. The periodic task that drives this is ``tasks/enrich_pending.py``.
"""
