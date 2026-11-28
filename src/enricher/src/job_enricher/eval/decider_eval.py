"""Run Decider over a golden JSONL and score it the way EXPERIMENT.md says.

Pure scoring lives here (no network); `run_predictions` takes an injected
`label_fn`, so tests drive it with recorded responses.

Golden rows (`golden/decider/golden.jsonl`): ids, job text, `gold`
{category, level, subcategories, fits_no_category, why}, `prod` (today's labels)
and `split` (tune | holdout). Rows flagged `fits_no_category` are never scored.

Prediction rows: ids + everything `DeciderLabel.to_dict()` returns + run
provenance (rubric version/hash, model, design).

Headline metrics (EXPERIMENT.md "Hypothesis"):
  * category accuracy;
  * level accuracy, filter-consistent (exact, or gold new_grad predicted entry);
  * subcategory primary accuracy over rows whose gold has a subcategory and
    whose predicted category is right;
  * per-slug F1 (set-based) for every slug with >= 8 gold jobs in the split;
  * category accuracy on rows whose category confidence (the API's own
    `confidence` for the category answer) is >= 0.9.
"""

from __future__ import annotations

import json
import threading
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from pathlib import Path
from typing import Any

from job_enricher.eval.scoring import _filter_consistent

THRESHOLDS = {
    "category_accuracy": 0.93,
    "level_accuracy_filter_consistent": 0.88,
    "subcategory_primary_accuracy": 0.80,
    "per_slug_f1_min": 0.60,
    "category_accuracy_at_conf_0_9": 0.97,
}
PER_SLUG_MIN_SUPPORT = 8
CONF_BAR = 0.9
# The 17 slugs prod could already write (the "no regressions" check).
OLD_SWE_SLUGS = frozenset({
    "ai_engineering", "backend", "data_engineering", "devops_sre", "embedded_systems",
    "forward_deployed", "frontend", "full_stack", "growth_engineering",
    "infrastructure_platform", "ml_engineering", "mobile", "product_engineering",
    "qa_testing", "quantitative", "robotics_autonomy", "security",
})


def key(row: dict[str, Any]) -> tuple[str, str]:
    return (str(row["source_id"]), str(row["job_listing_id"]))


def read_jsonl(path: Path | str) -> list[dict[str, Any]]:
    out = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    return out


def select_split(golden: list[dict[str, Any]], split: str) -> list[dict[str, Any]]:
    if split == "all":
        return golden
    return [g for g in golden if g.get("split") == split]


# --- running -------------------------------------------------------------------
def run_predictions(
    jobs: list[dict[str, Any]],
    label_fn: Callable[[dict[str, Any]], dict[str, Any]],
    out_path: Path,
    *,
    concurrency: int = 4,
    budget_left_usd: float | None = None,
    cost_of: Callable[[dict[str, Any]], float] = lambda p: float(p.get("cost_usd") or 0.0),
) -> dict[str, Any]:
    """Label `jobs` and APPEND one JSON line per job to `out_path` as each finishes,
    so a crash keeps the work already done. Jobs with a non-error row already in
    `out_path` are skipped (resume); a job whose earlier call failed is retried. Stops scheduling once `budget_left_usd` is spent. A job whose call
    fails is recorded as an error row and the run continues."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    done = ({key(r) for r in read_jsonl(out_path) if "error" not in r}
            if out_path.exists() else set())
    todo = [j for j in jobs if key(j) not in done]
    lock = threading.Lock()
    spent = 0.0
    stats = Counter()
    stopped_for_budget = False

    def work(job: dict[str, Any]) -> dict[str, Any]:
        try:
            pred = label_fn(job)
        except Exception as exc:  # noqa: BLE001 - one bad job must not end the run
            return {"source_id": job["source_id"], "job_listing_id": job["job_listing_id"],
                    "error": f"{type(exc).__name__}: {exc}"[:300]}
        return {"source_id": job["source_id"], "job_listing_id": job["job_listing_id"], **pred}

    with open(out_path, "a", encoding="utf-8") as fh, ThreadPoolExecutor(max_workers=concurrency) as pool:
        pending: set[Any] = set()
        for job in todo:
            # At most `concurrency` calls in flight, and the budget is checked
            # against finished calls before each new one, so a run overshoots
            # the cap by at most `concurrency - 1` calls.
            while len(pending) >= concurrency:
                done_now, pending = wait(pending, return_when=FIRST_COMPLETED)
                for f in done_now:
                    spent += _write(f.result(), fh, lock, stats, cost_of)
            if budget_left_usd is not None and spent >= budget_left_usd:
                stopped_for_budget = True
                break
            pending.add(pool.submit(work, job))
        for f in as_completed(pending):
            spent += _write(f.result(), fh, lock, stats, cost_of)
    return {"labelled": stats["ok"], "errors": stats["error"], "skipped_resume": len(done),
            "cost_usd": round(spent, 6), "stopped_for_budget": stopped_for_budget}


def _write(row: dict[str, Any], fh: Any, lock: threading.Lock, stats: Counter,
           cost_of: Callable[[dict[str, Any]], float]) -> float:
    with lock:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()
    stats["error" if "error" in row else "ok"] += 1
    return cost_of(row)


# --- scoring -------------------------------------------------------------------
def _prf(tp: int, fp: int, fn: int) -> dict[str, float]:
    p = tp / (tp + fp) if tp + fp else 0.0
    r = tp / (tp + fn) if tp + fn else 0.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(f, 4)}


def _acc(n_ok: int, n: int) -> float | None:
    return round(n_ok / n, 4) if n else None


def _calibration(pairs: Iterable[tuple[float | None, bool]]) -> list[dict[str, Any]]:
    bins = [(0.0, 0.5), (0.5, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 0.97), (0.97, 1.01)]
    out = []
    pairs = [(p, ok) for p, ok in pairs if p is not None]
    for lo, hi in bins:
        sel = [ok for p, ok in pairs if lo <= p < hi]
        out.append({"bin": f"[{lo:.2f},{min(hi, 1.0):.2f})", "n": len(sel),
                    "accuracy": _acc(sum(sel), len(sel))})
    return out


def _primary(subs: Any) -> str:
    return subs[0] if isinstance(subs, list) and subs else "none"


def score(golden: list[dict[str, Any]], preds: list[dict[str, Any]]) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return (summary, errors). Only golden rows with a prediction are scored;
    `missing` counts the rest. `fits_no_category` rows are left out."""
    by_key = {key(p): p for p in preds if "error" not in p}
    failed = {key(p) for p in preds if "error" in p}
    n = cat_ok = lvl_ok = lvl_exact = 0
    sub_n = sub_ok = 0
    conf_n = conf_ok = 0
    missing = excluded = 0
    per_cat = defaultdict(lambda: [0, 0])
    cat_conf = Counter()
    lvl_conf = Counter()
    sub_conf = Counter()
    slug_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])  # tp fp fn
    support = Counter()
    cal_cat, cal_lvl, cal_sub = [], [], []
    errors: list[dict[str, Any]] = []
    prod_cat_n = prod_cat_ok = prod_lvl_n = prod_lvl_ok = 0
    reg_n = reg_prod = reg_dec = 0
    tokens = 0
    cost = 0.0

    for g in golden:
        gold = g["gold"]
        if gold.get("fits_no_category"):
            excluded += 1
            continue
        p = by_key.get(key(g))
        if p is None:
            missing += 1
            continue
        n += 1
        tokens += int(p.get("input_tokens") or 0)
        cost += float(p.get("cost_usd") or 0.0)
        gc, gl, gs = gold["category"], gold["level"], gold.get("subcategories") or []
        pc, pl, ps = p.get("category"), p.get("level"), p.get("subcategories") or []
        c_ok = pc == gc
        l_ok = _filter_consistent(pl, gl)
        cat_ok += c_ok
        lvl_ok += l_ok
        lvl_exact += pl == gl
        per_cat[gc][0] += 1
        per_cat[gc][1] += c_ok
        if not c_ok:
            cat_conf[f"{gc} -> {pc}"] += 1
        if not l_ok:
            lvl_conf[f"{gl} -> {pl}"] += 1
        top_cat_p = (p.get("category_probs") or {}).get(pc)
        cal_cat.append((top_cat_p, c_ok))
        cal_lvl.append(((p.get("level_probs") or {}).get(pl), l_ok))
        cconf = p.get("category_confidence")
        if cconf is not None and cconf >= CONF_BAR:
            conf_n += 1
            conf_ok += c_ok

        s_ok = None
        if gs and c_ok:
            sub_n += 1
            s_ok = _primary(ps) == gs[0]
            sub_ok += s_ok
            if not s_ok:
                sub_conf[f"{gs[0]} -> {_primary(ps)}"] += 1
            cal_sub.append((p.get("subcategory_confidence")
                            if ps else (p.get("subcategory_probs") or {}).get("none"), s_ok))
        gset, pset = set(gs), set(ps)
        for s in gset:
            support[s] += 1
        for s in gset | pset:
            if s in gset and s in pset:
                slug_counts[s][0] += 1
            elif s in pset:
                slug_counts[s][1] += 1
            else:
                slug_counts[s][2] += 1

        prod = g.get("prod") or {}
        if prod.get("category") is not None:
            prod_cat_n += 1
            prod_cat_ok += prod["category"] == gc
        if prod.get("level") is not None:
            prod_lvl_n += 1
            prod_lvl_ok += _filter_consistent(prod["level"], gl)
        # no-regression check on the 17 old SWE slugs: rows where prod already
        # evaluated subcategories and gold's primary is an old slug or none.
        if (gc == "software_engineering" and prod.get("subcategories") is not None
                and _primary(gs) in (OLD_SWE_SLUGS | {"none"})):
            reg_n += 1
            reg_prod += _primary(prod["subcategories"]) == _primary(gs)
            reg_dec += (pc == "software_engineering") and _primary(ps) == _primary(gs)

        wrong = [f for f, ok in (("category", c_ok), ("level", l_ok), ("subcategory", s_ok))
                 if ok is False]
        sub_wrong_set = gset != pset
        if wrong or sub_wrong_set:
            errors.append(_error_row(g, p, wrong, sub_wrong_set))

    per_slug = {s: {**_prf(*slug_counts[s]), "support": support[s]}
                for s in sorted(set(support) | set(slug_counts))}
    gated = {s: v for s, v in per_slug.items() if v["support"] >= PER_SLUG_MIN_SUPPORT}
    metrics = {
        "category_accuracy": _acc(cat_ok, n),
        "level_accuracy_filter_consistent": _acc(lvl_ok, n),
        "level_accuracy_exact": _acc(lvl_exact, n),
        "subcategory_primary_accuracy": _acc(sub_ok, sub_n),
        "category_accuracy_at_conf_0_9": _acc(conf_ok, conf_n),
        "conf_0_9_coverage": _acc(conf_n, n),
        "per_slug_f1_min": min((v["f1"] for v in gated.values()), default=None),
    }
    checks = {}
    for m, bar in THRESHOLDS.items():
        v = metrics.get(m)
        checks[m] = {"value": v, "threshold": bar, "pass": v is not None and v >= bar}
    checks["per_slug_f1_min"]["slugs"] = {s: v["f1"] for s, v in gated.items()}
    summary = {
        "n_scored": n, "n_missing": missing, "n_failed_calls": len(failed & {key(g) for g in golden}),
        "n_excluded_fits_no_category": excluded,
        "n_subcategory_denominator": sub_n, "n_conf_0_9": conf_n,
        "metrics": metrics,
        "thresholds": checks,
        "all_thresholds_pass": all(c["pass"] for c in checks.values()),
        "per_category_accuracy": {c: {"n": v[0], "accuracy": _acc(v[1], v[0])}
                                  for c, v in sorted(per_cat.items())},
        "per_slug": per_slug,
        "confusion": {
            "category": dict(cat_conf.most_common()),
            "level": dict(lvl_conf.most_common()),
            "subcategory_primary": dict(sub_conf.most_common()),
        },
        "calibration": {
            "category_top_probability": _calibration(cal_cat),
            "level_top_probability": _calibration(cal_lvl),
            "subcategory_primary_probability": _calibration(cal_sub),
        },
        "prod_baseline": {
            "category_accuracy": _acc(prod_cat_ok, prod_cat_n), "category_n": prod_cat_n,
            "level_accuracy_filter_consistent": _acc(prod_lvl_ok, prod_lvl_n), "level_n": prod_lvl_n,
        },
        "no_regression_old_swe_slugs": {
            "n": reg_n, "prod_agreement": _acc(reg_prod, reg_n),
            "decider_agreement": _acc(reg_dec, reg_n),
            "pass": reg_n > 0 and reg_dec >= reg_prod,
        },
        "input_tokens": tokens,
        "cost_usd": round(cost, 6),
    }
    return summary, errors


def _top_k(probs: dict[str, float] | None, k: int = 4) -> dict[str, float]:
    return {o: round(p, 3) for o, p in sorted((probs or {}).items(), key=lambda kv: -kv[1])[:k]}


def _error_row(g: dict[str, Any], p: dict[str, Any], wrong: list[str], sub_set_wrong: bool) -> dict[str, Any]:
    gold = g["gold"]
    return {
        "source_id": g["source_id"], "job_listing_id": g["job_listing_id"],
        "title": g.get("title"), "company": g.get("company"),
        "wrong": wrong + (["subcategory_set"] if sub_set_wrong and "subcategory" not in wrong else []),
        "gold": {"category": gold["category"], "level": gold["level"],
                 "subcategories": gold.get("subcategories") or [], "why": gold.get("why")},
        "decider": {
            "category": p.get("category"), "category_probs": _top_k(p.get("category_probs")),
            "category_confidence": p.get("category_confidence"),
            "level": p.get("level"), "level_probs": _top_k(p.get("level_probs")),
            "subcategories": p.get("subcategories") or [],
            "subcategory_probs": _top_k(p.get("subcategory_probs")),
        },
        "title_only": not (g.get("clean_description") or "").strip(),
        "split": g.get("split"),
    }


# --- the 57 human-labelled regression rows (golden/seed/golden.json) -----------
def score_human_seed(seed_rows: list[dict[str, Any]], preds: list[dict[str, Any]]) -> dict[str, Any]:
    by_key = {key(p): p for p in preds if "error" not in p}
    n = cat = lvl = lvl_exact = 0
    misses = []
    for r in seed_rows:
        p = by_key.get(key(r))
        if p is None:
            continue
        n += 1
        c_ok = p.get("category") == r.get("category")
        l_ok = _filter_consistent(p.get("level"), r.get("level"))
        cat += c_ok
        lvl += l_ok
        lvl_exact += p.get("level") == r.get("level")
        if not (c_ok and l_ok):
            misses.append({"title": r.get("title"), "gold": [r.get("category"), r.get("level")],
                           "decider": [p.get("category"), p.get("level")]})
    return {
        "n": n, "category_correct": cat, "level_correct_filter_consistent": lvl,
        "level_correct_exact": lvl_exact,
        "pass_category": cat >= 48, "pass_level": lvl >= 47,
        "bars": {"category": 48, "level": 47, "haiku_2026_11_27": {"category": 51, "level": 50}},
        "misses": misses,
    }


def overfit_guard(rubric_text: str, golden: list[dict[str, Any]], min_title_words: int = 3) -> list[str]:
    """EXPERIMENT.md: no golden job, title or company may be quoted in a rubric.
    Returns the golden titles (>= `min_title_words` words) and company names that
    appear verbatim (case-insensitive, whole words) in the rubric text."""
    import re

    text = re.sub(r"\s+", " ", rubric_text.lower())
    hits = []
    for g in golden:
        title = re.sub(r"\s+", " ", str(g.get("title") or "").lower()).strip()
        if len(title.split()) >= min_title_words and re.search(rf"(?<!\w){re.escape(title)}(?!\w)", text):
            hits.append(f"title: {g.get('title')}")
        company = str(g.get("company") or "").lower().strip()
        if len(company) >= 3 and re.search(rf"(?<!\w){re.escape(company)}(?!\w)", text):
            hits.append(f"company: {g.get('company')}")
    return sorted(set(hits))
