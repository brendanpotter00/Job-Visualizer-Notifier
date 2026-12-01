"""Perplexity Decider job labelling, run from the backend.

* ``clean`` — the deterministic description cleaner (no LLM);
* ``labels`` — the rubric, the request, the HTTP client and the answer-to-label
  rules (one-call design only).

The periodic task that drives this is ``tasks/enrich_pending.py``. The golden-set
eval (run / score / compare / review) is ``api/eval/decider_eval.py``.
"""
