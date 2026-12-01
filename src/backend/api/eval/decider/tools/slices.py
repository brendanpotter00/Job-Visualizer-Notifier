"""Manager-level slice metrics for the 2026-11-29 experiments
(docs/implementations/financeSplitManagerLevel/EXPERIMENT.md and EXPERIMENT-r4c.md).

The main scorer (decider_eval score) already reports level accuracy and per-slug
F1. This adds the level metrics it does not.

From EXPERIMENT.md (unchanged, every split):

  * manager_slice_level_accuracy: filter-consistent level accuracy on business_ops
    and growth gold rows whose title has the word "Manager";
  * ic_manager_false_manager_rate: of the rows in that slice whose title is an
    individual-role "<job name> Manager" (IC_MANAGER) and whose gold is not
    `manager`, the share Decider answered `manager`.

From EXPERIMENT-r4c.md (the holdout2 thresholds, reported for every split):

  * ic_manager_any_false_manager_rate: the same rate over ANY gold category. A row
    counts when the job name directly before "Manager" is in IC_MANAGER and its
    gold is not `manager`. Bar <= 10%;
  * mixed_tier_manager_rate: of the rows in the `mixed_tier` stratum (holdout2
    only) whose gold is `manager`, the share Decider answered `manager`. Bar >= 85%.

Rows flagged fits_no_category are skipped, as in the main scorer.

Run from the repo root:
    python3 src/backend/api/eval/decider/tools/slices.py \
        --pred <pred.jsonl> --split tune [--golden <golden.jsonl>] [--out <slices.json>]
"""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Any

GOLDEN = Path(__file__).resolve().parents[1] / "golden.jsonl"

MANAGER_WORD = re.compile(r"\bmanager\b", re.I)
# Individual-role "Manager" job names (LABELLING-GUIDE.md, Levels rule 5), each
# matched directly before "Manager". Plurals ("Partnerships Manager") and the
# British "programme" count as the same job name.
IC_MANAGER = re.compile(
    r"\b(product|program|programme|project|delivery|account|success|client|relationship|"
    r"partner|partnerships?|alliances?|sourcing|commodity|supply|vendor|category|marketing|"
    r"campaign|community|content|brand|lifecycle|engagement)\s+manager\b",
    re.I,
)
SLICE_CATEGORIES = {"business_ops", "growth"}
# Kept in step with decider_eval.SPLITS (a test checks they agree).
SPLITS: dict[str, frozenset[str]] = {
    "tune": frozenset({"tune"}),
    "holdout": frozenset({"holdout"}),
    "tune2": frozenset({"tune", "holdout"}),
    "holdout2": frozenset({"holdout2"}),
}
SPLIT_CHOICES = [*SPLITS, "all"]


def _filter_consistent(pred: str | None, gold: str | None) -> bool:
    return pred == gold or (gold == "new_grad" and pred == "entry")


def _load(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _rate(hits: int, n: int) -> float | None:
    return round(hits / n, 4) if n else None


def _miss(g: dict[str, Any], p: dict[str, Any]) -> dict[str, Any]:
    return {"title": g["title"], "gold": g["gold"]["level"], "pred": p.get("level"),
            "pred_conf": p.get("level_confidence")}


def slices(golden: list[dict[str, Any]], preds: list[dict[str, Any]], split: str) -> dict[str, Any]:
    by_key = {(p["source_id"], str(p["job_listing_id"])): p for p in preds if "error" not in p}
    members = None if split == "all" else SPLITS[split]
    n = ok = ic_n = ic_mgr = 0
    any_n = any_mgr = tier_n = tier_mgr = 0
    misses: list[dict[str, Any]] = []
    ic_any_misses: list[dict[str, Any]] = []
    tier_misses: list[dict[str, Any]] = []
    for g in golden:
        if members is not None and g.get("split") not in members:
            continue
        gold = g["gold"]
        if gold.get("fits_no_category"):
            continue
        p = by_key.get((g["source_id"], str(g["job_listing_id"])))
        if p is None:
            continue
        title = g["title"] or ""
        answered_manager = p.get("level") == "manager"
        # EXPERIMENT-r4c.md: any category.
        if IC_MANAGER.search(title) and gold["level"] != "manager":
            any_n += 1
            any_mgr += answered_manager
            if answered_manager:
                ic_any_misses.append(_miss(g, p))
        if g.get("stratum") == "mixed_tier" and gold["level"] == "manager":
            tier_n += 1
            tier_mgr += answered_manager
            if not answered_manager:
                tier_misses.append(_miss(g, p))
        # EXPERIMENT.md: the business_ops and growth manager slice.
        if gold["category"] not in SLICE_CATEGORIES or not MANAGER_WORD.search(title):
            continue
        n += 1
        hit = _filter_consistent(p.get("level"), gold["level"])
        ok += hit
        if not hit:
            misses.append(_miss(g, p))
        if IC_MANAGER.search(title) and gold["level"] != "manager":
            ic_n += 1
            ic_mgr += answered_manager
    return {
        "split": split,
        "manager_slice_n": n,
        "manager_slice_level_accuracy": _rate(ok, n),
        "ic_manager_n": ic_n,
        "ic_manager_false_manager_rate": _rate(ic_mgr, ic_n),
        "ic_manager_any_n": any_n,
        "ic_manager_any_false_manager_rate": _rate(any_mgr, any_n),
        "mixed_tier_manager_n": tier_n,
        "mixed_tier_manager_rate": _rate(tier_mgr, tier_n),
        "thresholds": {"manager_slice_level_accuracy": 0.85, "ic_manager_false_manager_rate_max": 0.10,
                       "ic_manager_any_false_manager_rate_max": 0.10,
                       "mixed_tier_manager_rate": 0.85},
        "misses": misses,
        "ic_manager_any_misses": ic_any_misses,
        "mixed_tier_misses": tier_misses,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--golden", default=str(GOLDEN))
    ap.add_argument("--pred", required=True)
    ap.add_argument("--split", default="tune", choices=SPLIT_CHOICES)
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    res = slices(_load(Path(a.golden)), _load(Path(a.pred)), a.split)
    text = json.dumps(res, indent=2, ensure_ascii=False)
    if a.out:
        Path(a.out).write_text(text + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if not k.endswith("misses")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
