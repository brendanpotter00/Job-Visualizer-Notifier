"""On-demand golden-set eval for Decider labelling (Perplexity).

Labels the golden jobs in ``decider/golden.jsonl`` with the SAME code the
``enrich_pending`` task uses — ``services/decider/labels.py`` (``build_state``,
``label_job``) and the rubric in ``api/data/decider_rubric.json`` — and scores
them against Opus gold. Human-run, never CI: every labelled job is one paid
Decider call. The scorer itself is pure and is tested with recorded responses
(``api/tests/test_decider_eval.py``).

Canonical invocation (from the repo ROOT, with PERPLEXITY_API_KEY exported for
``run`` — not in .env.local, which a local backend also reads):

    PYTHONPATH=. python -m src.backend.api.eval.decider_eval run --split tune --out <pred.jsonl>
    PYTHONPATH=. python -m src.backend.api.eval.decider_eval score --split tune \
        --pred <pred.jsonl> --summary <summary.json>
    PYTHONPATH=. python -m src.backend.api.eval.decider_eval compare \
        --base src/backend/api/eval/decider/baseline/summary-tune.json --new <summary.json>

The review queue (``review-build`` / ``review-serve`` / ``review-apply``) lives in
``decider_review.py``. The workflow is the ``decider-review`` skill
(``.claude/skills/decider-review/SKILL.md``).

Golden rows (``decider/golden.jsonl``): ids, job text, ``gold`` {category, level,
subcategories, fits_no_category, why}, ``prod`` (prod's labels when the set was
built) and ``split`` (tune | holdout | holdout2; ``--split tune2`` takes tune +
holdout, see ``SPLITS``). Rows flagged ``fits_no_category`` are never scored.

Prediction rows: ids + Decider's labels (the FULL rubric answer, before the task
maps it to the shipped slugs), every option's probability, the API's own
confidence per question, and run provenance (rubric version/hash, model).

Headline metrics (``docs/implementations/expandingSubcategories/EXPERIMENT.md``):
  * category accuracy;
  * level accuracy, filter-consistent (exact, or gold new_grad predicted entry);
  * subcategory primary accuracy over rows whose gold has a subcategory and
    whose predicted category is right;
  * per-slug F1 (set-based) for every slug with >= 8 gold jobs in the split;
  * category accuracy on rows whose category confidence (the API's own
    ``confidence`` for the category answer) is >= 0.9.

Exit codes:
    run      0 every job labelled; 1 some calls failed (rows kept, a rerun
             resumes); 2 refused (rubric over a word cap or quoting golden text,
             budget spent, PERPLEXITY_API_KEY unset or rejected)
    score    0 (the summary says whether the thresholds pass)
    compare  0; 1 with --fail-on-regression when a metric or slug dropped
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Awaitable, Callable, Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, cast

import httpx

from ..config import settings
from ..services.decider.clean import clean_description
from ..services.decider.labels import (
    PRICE_PER_M_INPUT,
    SUB_PREFIX,
    DeciderAuthError,
    DeciderClient,
    DeciderResponse,
    Rubric,
    build_state,
    label_job,
)

_HERE = Path(__file__).resolve().parent
DECIDER_DIR = _HERE / "decider"
GOLDEN_PATH = DECIDER_DIR / "golden.jsonl"
# The 57 human-labelled rows of the retired enricher's golden/seed/golden.json —
# the regression set (category + level only).
SEED_HUMAN_PATH = DECIDER_DIR / "seed-human.jsonl"

THRESHOLDS = {
    "category_accuracy": 0.93,
    "level_accuracy_filter_consistent": 0.88,
    "subcategory_primary_accuracy": 0.80,
    "per_slug_f1_min": 0.60,
    "category_accuracy_at_conf_0_9": 0.97,
}
PER_SLUG_MIN_SUPPORT = 8
CONF_BAR = 0.9
# EXPERIMENT.md word caps; `run` refuses a rubric over either.
SHARED_WORD_CAP = 600
SUB_RUBRIC_WORD_CAP = 400
# Golden companies whose name is a common English word the rubric may use in its
# ordinary sense: "factory automation" is hardware wording, not the company
# Factory. For these, only the name used as a name counts: capitalised in the
# middle of a sentence ("roles at Factory"), not the word ("factory automation",
# or "Factory and process engineering" opening a sentence). Add a name only when
# it is an everyday word; a distinctive name (Stripe, Apple, Notion) stays out,
# and is still caught in any case.
COMMON_WORD_COMPANIES = frozenset({"factory"})
# The 17 slugs prod could already write (the "no regressions" check).
OLD_SWE_SLUGS = frozenset({
    "ai_engineering", "backend", "data_engineering", "devops_sre", "embedded_systems",
    "forward_deployed", "frontend", "full_stack", "growth_engineering",
    "infrastructure_platform", "ml_engineering", "mobile", "product_engineering",
    "qa_testing", "quantitative", "robotics_autonomy", "security",
})
_HTTP_TIMEOUT_S = 90.0


def _http_client() -> httpx.AsyncClient:
    """The Decider HTTP client. A seam: tests swap in a MockTransport."""
    return httpx.AsyncClient(timeout=_HTTP_TIMEOUT_S)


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


# The `--split` choices and the golden `split` values each one takes. tune2 is
# the old tune + the old holdout, which joined tuning once it had been seen;
# holdout2 is the fresh set scored once at the end (EXPERIMENT-r4c.md). `all`
# is every row.
SPLITS: dict[str, frozenset[str]] = {
    "tune": frozenset({"tune"}),
    "holdout": frozenset({"holdout"}),
    "tune2": frozenset({"tune", "holdout"}),
    "holdout2": frozenset({"holdout2"}),
}
SPLIT_CHOICES = [*SPLITS, "all"]


def select_split(golden: list[dict[str, Any]], split: str) -> list[dict[str, Any]]:
    if split == "all":
        return golden
    members = SPLITS[split]
    return [g for g in golden if g.get("split") in members]


def _filter_consistent(pred_level: str | None, gold_level: str | None) -> bool:
    """Exact match, or gold new_grad predicted entry (it surfaces under the Entry
    filter, the safe superset). Predicting new_grad for gold entry over-narrows."""
    if pred_level == gold_level:
        return True
    return gold_level == "new_grad" and pred_level == "entry"


# --- the rubric's guards ---------------------------------------------------------
def word_counts(rubric: Rubric) -> dict[str, int]:
    """Words per rubric part (instructions + every option description).
    EXPERIMENT.md caps the shared rubric near 600 and each sub-rubric near 400."""
    def words(q: dict[str, Any]) -> int:
        text = str(q.get("instructions") or "") + " " + " ".join(
            str(v or "") for v in q["criteria"].values()
        )
        return len(text.split())

    out = {"shared": words(rubric.category_question) + words(rubric.level_question)}
    for cat, q in rubric.subcategory_questions.items():
        out[cat] = words(q)
    return out


def over_word_caps(rubric: Rubric) -> dict[str, int]:
    return {part: n for part, n in word_counts(rubric).items()
            if n > (SHARED_WORD_CAP if part == "shared" else SUB_RUBRIC_WORD_CAP)}


def overfit_guard(rubric_text: str, golden: list[dict[str, Any]], min_title_words: int = 3) -> list[str]:
    """EXPERIMENT.md: no golden job, title or company may be quoted in a rubric.
    Returns the golden titles (>= `min_title_words` words) and company names that
    appear verbatim (case-insensitive, whole words) in the rubric text. A company
    in `COMMON_WORD_COMPANIES` counts only when used as a name (see there)."""
    cased = re.sub(r"\s+", " ", rubric_text)
    text = cased.lower()
    hits = []
    for g in golden:
        title = re.sub(r"\s+", " ", str(g.get("title") or "").lower()).strip()
        if len(title.split()) >= min_title_words and re.search(rf"(?<!\w){re.escape(title)}(?!\w)", text):
            hits.append(f"title: {g.get('title')}")
        company = str(g.get("company") or "").lower().strip()
        if company in COMMON_WORD_COMPANIES:
            # After a lowercase word, digit or comma: mid-sentence, so a name.
            quoted = re.search(rf"(?<=[a-z0-9,] ){re.escape(company.capitalize())}(?!\w)", cased)
        else:
            quoted = re.search(rf"(?<!\w){re.escape(company)}(?!\w)", text)
        if len(company) >= 3 and quoted:
            hits.append(f"company: {g.get('company')}")
    return sorted(set(hits))


# --- the jobs -----------------------------------------------------------------------
def human_seed_jobs(path: Path | str = SEED_HUMAN_PATH) -> list[dict[str, Any]]:
    """The human regression rows, cleaned the way the task cleans a description."""
    out = []
    for r in read_jsonl(path):
        html = r.get("description_html") or ""
        out.append({
            "source_id": r["source_id"], "job_listing_id": str(r["job_listing_id"]),
            "title": r.get("title"), "company": r.get("company"),
            "raw_location": r.get("raw_location"),
            "clean_description": clean_description(html) if html else "",
            "category": r.get("category"), "level": r.get("level"),
        })
    return out


def job_state(job: dict[str, Any]) -> dict[str, str]:
    """What Decider reads for one golden job — `build_state`, as the task calls it."""
    return build_state(
        title=job.get("title"), company=job.get("company"),
        location=job.get("raw_location"),
        clean_description=str(job.get("clean_description") or ""),
    )


# --- labelling ----------------------------------------------------------------------
class _Recorder:
    """Wraps the shared client for ONE job and keeps the raw response, so a
    prediction can carry the API's own per-question confidence (which
    ``DeciderLabel`` does not keep). One per job: concurrent jobs share the
    inner client, never a recorder."""

    def __init__(self, inner: DeciderClient) -> None:
        self._inner = inner
        self.response: DeciderResponse | None = None

    async def decide(self, body: dict[str, Any]) -> DeciderResponse:
        self.response = await self._inner.decide(body)
        return self.response


def _confidence(answer: Any) -> float | None:
    try:
        conf = answer.get("confidence") if isinstance(answer, dict) else None
        return float(conf) if conf is not None else None
    except (TypeError, ValueError):
        return None


def _sub_answers(answers: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out = {}
    for name, ans in answers.items():
        if name.startswith(SUB_PREFIX) and isinstance(ans, dict):
            out[name[len(SUB_PREFIX):]] = {
                "choice": ans.get("choice"),
                "confidence": _confidence(ans),
                "probabilities": ans.get("probabilities") or {},
            }
    return out


def make_label_fn(
    client: DeciderClient, rubric: Rubric, *, rubric_hash: str
) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]:
    """One golden job -> one prediction row (one Decider call)."""
    async def label(job: dict[str, Any]) -> dict[str, Any]:
        rec = _Recorder(client)
        lab = await label_job(cast(DeciderClient, rec), job_state(job), rubric)
        answers = rec.response.answers if rec.response is not None else {}
        cost = lab.input_tokens * PRICE_PER_M_INPUT.get(rubric.model, 0.02) / 1_000_000
        return {
            "category": lab.category,
            "category_confidence": _confidence(answers.get("category")),
            "category_probs": lab.category_probs,
            "level": lab.level,
            "level_confidence": _confidence(answers.get("level")),
            "level_probs": lab.level_probs,
            "subcategories": lab.subcategories,
            "subcategory_confidence": lab.subcategory_confidence,
            "subcategory_probs": lab.subcategory_probs,
            "sub_answers": _sub_answers(answers),
            "confidence": lab.confidence,
            "input_tokens": lab.input_tokens,
            "latency_ms": lab.latency_ms,
            "calls": 1,
            "cost_usd": round(cost, 8),
            "model": rubric.model,
            "design": "one_call",
            "rubric_version": rubric.version,
            "rubric_hash": rubric_hash,
        }

    return label


async def run_predictions(
    jobs: list[dict[str, Any]],
    label_fn: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]],
    out_path: Path,
    *,
    concurrency: int = 4,
    budget_left_usd: float | None = None,
    cost_of: Callable[[dict[str, Any]], float] = lambda p: float(p.get("cost_usd") or 0.0),
) -> dict[str, Any]:
    """Label `jobs` and APPEND one JSON line per job to `out_path` as each finishes,
    so a crash keeps the work already done. Jobs with a non-error row already in
    `out_path` are skipped (resume); a job whose earlier call failed is retried.
    Stops scheduling once `budget_left_usd` is spent, or at the first rejected
    key. A job whose call fails is recorded as an error row and the run continues."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    done = ({key(r) for r in read_jsonl(out_path) if "error" not in r}
            if out_path.exists() else set())
    todo = [j for j in jobs if key(j) not in done]
    stats: Counter[str] = Counter()
    spent = 0.0
    stopped_for_budget = False
    auth_failed = False

    async def work(job: dict[str, Any]) -> dict[str, Any]:
        nonlocal auth_failed
        ids = {"source_id": job["source_id"], "job_listing_id": job["job_listing_id"]}
        try:
            pred = await label_fn(job)
        except Exception as exc:  # noqa: BLE001 - one bad job must not end the run
            if isinstance(exc, DeciderAuthError):
                auth_failed = True
            return {**ids, "error": f"{type(exc).__name__}: {exc}"[:300]}
        return {**ids, **pred}

    def write(row: dict[str, Any]) -> float:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        fh.flush()
        stats["error" if "error" in row else "ok"] += 1
        return cost_of(row)

    with open(out_path, "a", encoding="utf-8") as fh:
        pending: set[asyncio.Task[dict[str, Any]]] = set()
        for job in todo:
            # At most `concurrency` calls in flight, and the budget is checked
            # against finished calls before each new one, so a run overshoots
            # the cap by at most `concurrency - 1` calls.
            while len(pending) >= concurrency:
                finished, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for t in finished:
                    spent += write(t.result())
            if auth_failed:
                break
            if budget_left_usd is not None and spent >= budget_left_usd:
                stopped_for_budget = True
                break
            pending.add(asyncio.create_task(work(job)))
        if pending:
            finished, _ = await asyncio.wait(pending)
            for t in finished:
                spent += write(t.result())
    return {"labelled": stats["ok"], "errors": stats["error"], "skipped_resume": len(done),
            "cost_usd": round(spent, 6), "stopped_for_budget": stopped_for_budget,
            "stopped_for_auth": auth_failed}


# --- scoring ------------------------------------------------------------------------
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
    scored = [(p, ok) for p, ok in pairs if p is not None]
    for lo, hi in bins:
        sel = [ok for p, ok in scored if lo <= p < hi]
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
    per_cat: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    cat_conf: Counter[str] = Counter()
    lvl_conf: Counter[str] = Counter()
    sub_conf: Counter[str] = Counter()
    slug_counts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])  # tp fp fn
    support: Counter[str] = Counter()
    cal_cat: list[tuple[float | None, bool]] = []
    cal_lvl: list[tuple[float | None, bool]] = []
    cal_sub: list[tuple[float | None, bool]] = []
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
        cal_cat.append(((p.get("category_probs") or {}).get(pc), c_ok))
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
    checks: dict[str, dict[str, Any]] = {}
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


def score_human_seed(seed_rows: list[dict[str, Any]], preds: list[dict[str, Any]]) -> dict[str, Any]:
    """The 57 human-labelled regression rows: category and level only."""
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


def compare(base: dict[str, Any], new: dict[str, Any], *, min_delta: float) -> dict[str, Any]:
    """Metric and per-slug deltas between two `score` summaries; a drop of at
    least `min_delta` is listed under `regressions`."""
    rows = []
    for m, v in new["metrics"].items():
        b = base["metrics"].get(m)
        if isinstance(v, (int, float)) and isinstance(b, (int, float)):
            rows.append({"metric": m, "base": b, "new": v, "delta": round(v - b, 4)})
    slugs = []
    for s, v in new.get("per_slug", {}).items():
        b = base.get("per_slug", {}).get(s)
        if b is None or abs(v["f1"] - b["f1"]) >= min_delta:
            slugs.append({"slug": s, "support": v["support"], "base_f1": b and b["f1"],
                          "new_f1": v["f1"], "delta": None if b is None else round(v["f1"] - b["f1"], 4)})
    regressed = [r for r in rows if r["delta"] < -min_delta] + [
        s for s in slugs if s["delta"] is not None and s["delta"] < -min_delta]
    return {"metrics": rows, "slugs_changed": slugs, "regressions": regressed}


# --- commands -----------------------------------------------------------------------
def _ledger_total(path: Path | None) -> float:
    if path is None or not path.exists():
        return 0.0
    total = 0.0
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            total += float(json.loads(line).get("cost_usd") or 0.0)
        except (ValueError, AttributeError):
            continue
    return total


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


async def _cmd_run(args: argparse.Namespace) -> int:
    """Label golden jobs with Decider; append one prediction per job to --out."""
    loaded = Rubric.load(args.rubric)
    rubric_hash = loaded.content_hash()
    # --model swaps the model only; the recorded rubric hash stays the loaded one.
    rubric = Rubric({**loaded.raw, "model": args.model}) if args.model else loaded
    golden_all = read_jsonl(args.golden)
    seed_jobs = human_seed_jobs(args.seed)
    quoted = overfit_guard(json.dumps(rubric.raw, ensure_ascii=False), golden_all + seed_jobs)
    if quoted:
        print("run: rubric quotes golden text: " + "; ".join(quoted), file=sys.stderr)
    over = over_word_caps(rubric)
    if over:
        print(f"run: rubric over its word cap (shared {SHARED_WORD_CAP}, "
              f"each sub-rubric {SUB_RUBRIC_WORD_CAP}): {json.dumps(over)}", file=sys.stderr)
    if over or (quoted and not args.allow_quotes):
        return 2
    jobs = seed_jobs if args.seed_human else select_split(golden_all, args.split)
    if args.limit:
        jobs = jobs[: args.limit]
    ledger = Path(args.ledger) if args.ledger else None
    spent_before = _ledger_total(ledger)
    budget_left = None if args.budget_usd is None else args.budget_usd - spent_before
    if budget_left is not None and budget_left <= 0:
        print(f"run: budget spent ({spent_before:.4f} of {args.budget_usd} USD)", file=sys.stderr)
        return 2
    if not settings.perplexity_api_key:
        print("run: PERPLEXITY_API_KEY is not set. Export it for this command (not in "
              ".env.local, which would also start a local backend's labelling task).",
              file=sys.stderr)
        return 2

    async with _http_client() as http:
        client = DeciderClient(settings.perplexity_api_key, client=http)
        res = await run_predictions(
            jobs, make_label_fn(client, rubric, rubric_hash=rubric_hash), Path(args.out),
            concurrency=args.concurrency, budget_left_usd=budget_left,
        )
    if ledger is not None:
        ledger.parent.mkdir(parents=True, exist_ok=True)
        with open(ledger, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({
                "at": _now_iso(), "out": str(args.out), "rubric": rubric.version,
                "rubric_hash": rubric_hash, "model": rubric.model, "jobs": len(jobs), **res,
            }) + "\n")
    print(json.dumps({**res, "jobs": len(jobs), "rubric": rubric.version, "model": rubric.model,
                      "ledger_total_usd": round(spent_before + res["cost_usd"], 6),
                      "word_counts": word_counts(rubric)}))
    if res["stopped_for_auth"]:
        print("run: Decider rejected the API key; stopped. Check PERPLEXITY_API_KEY.",
              file=sys.stderr)
        return 2
    return 0 if res["errors"] == 0 else 1


def _cmd_score(args: argparse.Namespace) -> int:
    """Score predictions: a summary JSON and an errors JSONL."""
    preds = read_jsonl(args.pred)
    if args.seed_human:
        summary = score_human_seed(human_seed_jobs(args.seed), preds)
        errors = summary.get("misses", [])
        headline = {k: summary[k] for k in (
            "n", "category_correct", "level_correct_filter_consistent",
            "pass_category", "pass_level")}
    else:
        golden = select_split(read_jsonl(args.golden), args.split)
        summary, errors = score(golden, preds)
        summary["split"] = args.split
        headline = {**summary["metrics"], "all_thresholds_pass": summary["all_thresholds_pass"],
                    "n_scored": summary["n_scored"], "n_missing": summary["n_missing"]}
    Path(args.summary).parent.mkdir(parents=True, exist_ok=True)
    Path(args.summary).write_text(json.dumps(summary, indent=2), encoding="utf-8")
    if args.errors:
        with open(args.errors, "w", encoding="utf-8") as fh:
            for e in errors:
                fh.write(json.dumps(e, ensure_ascii=False) + "\n")
    print(json.dumps(headline))
    return 0


def _cmd_compare(args: argparse.Namespace) -> int:
    base = json.loads(Path(args.base).read_text(encoding="utf-8"))
    new = json.loads(Path(args.new).read_text(encoding="utf-8"))
    out = compare(base, new, min_delta=args.min_delta)
    print(json.dumps(out, indent=2))
    return 1 if out["regressions"] and args.fail_on_regression else 0


def _cmd_review_build(args: argparse.Namespace) -> int:
    from . import decider_review as dr

    golden = select_split(read_jsonl(args.golden), args.split)
    preds: list[dict[str, Any]] = []
    for p in args.pred:
        preds.extend(read_jsonl(p))
    reviewed = {key(d) for d in dr.read_decisions(Path(args.decisions))} if args.decisions else set()
    queue = dr.build_queue(golden, preds, reviewed=reviewed, limit=min(args.limit, dr.MAX_QUEUE))
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    queue_path = out.with_suffix(".queue.json")
    queue_path.write_text(json.dumps(queue, ensure_ascii=False, indent=1), encoding="utf-8")
    decisions_default = out.with_name(out.name.replace("-review.html", "") + "-decisions.jsonl")
    serve = ("PYTHONPATH=. python -m src.backend.api.eval.decider_eval review-serve "
             f"--page {out} --decisions {args.decisions or decisions_default}")
    out.write_text(dr.render_html(queue, title=args.title, run_label=",".join(args.pred),
                                  serve_command=serve),
                   encoding="utf-8")
    reasons: dict[str, int] = {}
    cats: dict[str, int] = {}
    for e in queue:
        for r in e["reasons"]:
            reasons[r] = reasons.get(r, 0) + 1
        cats[e["gold_category"]] = cats.get(e["gold_category"], 0) + 1
    print(json.dumps({"queue": len(queue), "page": str(out), "queue_json": str(queue_path),
                      "by_gold_category": cats, "reasons": reasons,
                      "skipped_already_reviewed": len(reviewed)}))
    return 0


def _cmd_review_serve(args: argparse.Namespace) -> int:
    from . import decider_review as dr

    server = dr.make_server(Path(args.page), Path(args.decisions), args.port)
    print(f"review-serve: http://127.0.0.1:{args.port}/  (decisions -> {args.decisions}; "
          "Ctrl-C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _cmd_review_apply(args: argparse.Namespace) -> int:
    from . import decider_review as dr

    queue = json.loads(Path(args.queue).read_text(encoding="utf-8"))
    decisions = dr.read_decisions(Path(args.decisions))
    res = dr.apply_decisions(decisions, queue)
    if args.out:
        out = Path(args.out)
        existing = {key(r): r for r in read_jsonl(out)} if out.exists() else {}
        for r in res["rows"]:
            existing[key(r)] = r
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8") as fh:
            for r in existing.values():
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    print(json.dumps({k: res[k] for k in ("decided", "queue", "picks", "unknown_jobs")}
                     | {"eval_rows_written": len(res["rows"]) if args.out else 0,
                        "needs_label": res["needs_label"]}, indent=2))
    return 0


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Decider golden-set eval (real Perplexity calls in `run`).")
    subs = p.add_subparsers(dest="command", required=True)

    r = subs.add_parser("run", help="label golden jobs with Decider; append one prediction "
                                    "per job, with every option's probability, to --out")
    r.add_argument("--golden", default=str(GOLDEN_PATH))
    r.add_argument("--seed", default=str(SEED_HUMAN_PATH),
                   help="the human regression rows (JSONL)")
    r.add_argument("--seed-human", action="store_true",
                   help="label the 57 human-labelled seed rows instead of --golden")
    r.add_argument("--split", default="tune", choices=SPLIT_CHOICES)
    r.add_argument("--rubric", default=None, help="rubric JSON (default api/data/decider_rubric.json)")
    r.add_argument("--model", default=None, help="override the rubric's model")
    r.add_argument("--out", required=True, help="predictions JSONL (appended; resumes)")
    r.add_argument("--concurrency", type=int, default=4)
    r.add_argument("--limit", type=int, default=None)
    r.add_argument("--ledger", default=None, help="cost ledger JSONL shared across runs")
    r.add_argument("--budget-usd", type=float, default=None,
                   help="refuse/stop once the ledger total reaches this")
    r.add_argument("--allow-quotes", action="store_true",
                   help="run even if the rubric quotes a golden job title or company (false "
                        "positives); the word caps have no override")
    r.set_defaults(func=_cmd_run)

    s = subs.add_parser("score", help="score predictions against the golden set "
                                      "(summary JSON + errors JSONL)")
    s.add_argument("--golden", default=str(GOLDEN_PATH))
    s.add_argument("--seed", default=str(SEED_HUMAN_PATH))
    s.add_argument("--seed-human", action="store_true")
    s.add_argument("--split", default="tune", choices=SPLIT_CHOICES)
    s.add_argument("--pred", required=True)
    s.add_argument("--summary", required=True)
    s.add_argument("--errors", default=None)
    s.set_defaults(func=_cmd_score)

    c = subs.add_parser("compare", help="metric + per-slug deltas between two score summaries")
    c.add_argument("--base", required=True,
                   help="e.g. src/backend/api/eval/decider/baseline/summary-tune.json")
    c.add_argument("--new", required=True)
    c.add_argument("--min-delta", type=float, default=0.01)
    c.add_argument("--fail-on-regression", action="store_true")
    c.set_defaults(func=_cmd_compare)

    rb = subs.add_parser("review-build", help="pick up to 50 jobs where Opus gold and Decider "
                                              "disagree (or Decider is unsure), spread across "
                                              "categories, and render one review page")
    rb.add_argument("--golden", default=str(GOLDEN_PATH))
    rb.add_argument("--split", default="all", choices=SPLIT_CHOICES,
                    help="queue only jobs of this split (default: every row)")
    rb.add_argument("--pred", action="append", required=True,
                    help="`run` predictions JSONL (repeatable)")
    rb.add_argument("--decisions", default=None,
                    help="existing decisions JSONL: already-reviewed jobs are skipped")
    rb.add_argument("--limit", type=int, default=50)
    rb.add_argument("--title", default="Decider review")
    rb.add_argument("--out", required=True, help="the HTML page (a .queue.json goes beside it)")
    rb.set_defaults(func=_cmd_review_build)

    rs = subs.add_parser("review-serve", help="serve the review page on 127.0.0.1 and save "
                                              "picks to JSONL")
    rs.add_argument("--page", required=True)
    rs.add_argument("--decisions", required=True)
    rs.add_argument("--port", type=int, default=8766)
    rs.set_defaults(func=_cmd_review_serve)

    ra = subs.add_parser("review-apply", help="read review picks back; write them as "
                                              "human-verified eval rows")
    ra.add_argument("--queue", required=True, help="the .queue.json beside the page")
    ra.add_argument("--decisions", required=True)
    ra.add_argument("--out", default=None, help="eval JSONL to merge the picks into")
    ra.set_defaults(func=_cmd_review_apply)
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if args.command == "run":
        return asyncio.run(_cmd_run(args))
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
