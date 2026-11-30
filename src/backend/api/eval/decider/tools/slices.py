"""Manager-level slice metrics for the 2026-11-29 experiment
(docs/implementations/financeSplitManagerLevel/EXPERIMENT.md).

The main scorer (decider_eval score) already reports per-slug F1 for `finance`
and `accounting`. This adds the two level thresholds it does not:

  * manager_slice_level_accuracy: filter-consistent level accuracy on business_ops
    and growth gold rows whose title has the word "Manager";
  * ic_manager_false_manager_rate: of the rows in that slice whose title is an
    individual-role "<function> Manager" (product, program, project, account,
    customer success, partner, sourcing, marketing channel, ...) and whose gold
    is not `manager`, the share Decider answered `manager`.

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
# Individual-role "Manager" job names (LABELLING-GUIDE.md, Levels rule 5).
IC_MANAGER = re.compile(
    r"\b(product|program|programme|project|delivery|account|success|client|relationship|"
    r"partner|partnerships?|alliances?|sourcing|commodity|supply|vendor|category|marketing|"
    r"campaign|community|content|brand|lifecycle|engagement)\s+manager\b",
    re.I,
)
SLICE_CATEGORIES = {"business_ops", "growth"}


def _filter_consistent(pred: str | None, gold: str | None) -> bool:
    return pred == gold or (gold == "new_grad" and pred == "entry")


def _load(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def slices(golden: list[dict[str, Any]], preds: list[dict[str, Any]], split: str) -> dict[str, Any]:
    by_key = {(p["source_id"], str(p["job_listing_id"])): p for p in preds if "error" not in p}
    n = ok = ic_n = ic_mgr = 0
    misses: list[dict[str, Any]] = []
    for g in golden:
        if split != "all" and g.get("split") != split:
            continue
        gold = g["gold"]
        if gold.get("fits_no_category") or gold["category"] not in SLICE_CATEGORIES:
            continue
        if not MANAGER_WORD.search(g["title"] or ""):
            continue
        p = by_key.get((g["source_id"], str(g["job_listing_id"])))
        if p is None:
            continue
        n += 1
        hit = _filter_consistent(p.get("level"), gold["level"])
        ok += hit
        if not hit:
            misses.append({"title": g["title"], "gold": gold["level"], "pred": p.get("level"),
                           "pred_conf": p.get("level_confidence")})
        if IC_MANAGER.search(g["title"]) and gold["level"] != "manager":
            ic_n += 1
            ic_mgr += p.get("level") == "manager"
    return {
        "split": split,
        "manager_slice_n": n,
        "manager_slice_level_accuracy": round(ok / n, 4) if n else None,
        "ic_manager_n": ic_n,
        "ic_manager_false_manager_rate": round(ic_mgr / ic_n, 4) if ic_n else None,
        "thresholds": {"manager_slice_level_accuracy": 0.85, "ic_manager_false_manager_rate_max": 0.10},
        "misses": misses,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--golden", default=str(GOLDEN))
    ap.add_argument("--pred", required=True)
    ap.add_argument("--split", default="tune", choices=["tune", "holdout", "all"])
    ap.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    res = slices(_load(Path(a.golden)), _load(Path(a.pred)), a.split)
    text = json.dumps(res, indent=2, ensure_ascii=False)
    if a.out:
        Path(a.out).write_text(text + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k != "misses"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
