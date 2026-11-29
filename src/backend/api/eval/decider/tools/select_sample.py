"""Pick the golden-set sample from the stratified candidate pool.

Input: the JSON array the sampling SQL returned (stratum, grp, source_id, id,
title, company, cat, lvl, subs, desc_len), ranked by md5 within each stratum.
Rules: drop rows already in ../seed-human.jsonl (the 57 human-labelled
regression rows stay separate; the old enricher seed's draft rows are not
excluded); one row per (source_id, id); one row per (company, title) so the same
posting cloned across locations is not counted twice; scarce strata are filled
first so a row shared by two strata goes to the one that needs it.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

SEED = Path(__file__).resolve().parents[1] / "seed-human.jsonl"


def norm_title(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def main(pool_path: str, out_path: str, quotas_path: str | None = None) -> None:
    pool = json.loads(Path(pool_path).read_text())
    seed = [json.loads(line) for line in SEED.read_text().splitlines() if line.strip()]
    excluded = {(r["source_id"], str(r["job_listing_id"])) for r in seed}

    # n per stratum (from the SQL VALUES) is not in the result; recover it from
    # sampling.py so there is one definition.
    sys.path.insert(0, str(Path(__file__).parent))
    import sampling as s  # noqa: E402

    quota: dict[str, int] = {}
    for slug in s.SWE_EXISTING:
        quota[slug] = 7
        quota[slug + "__null"] = 2
    quota["swe_none"] = 6
    for st, _p, _e, _c, n_cat, n_null in s.TITLE_STRATA:
        quota[st] = n_cat
        quota[st + "__null"] = n_null
    for st, _p, _e, _c, n in s.HARD_STRATA:
        quota[st] = n
    if quotas_path:
        quota.update(json.loads(Path(quotas_path).read_text()))

    by_stratum: dict[str, list[dict]] = defaultdict(list)
    for r in pool:
        by_stratum[r["stratum"]].append(r)

    order = sorted(quota, key=lambda st: (len(by_stratum.get(st, [])) / max(quota[st], 1), st))
    chosen: list[dict] = []
    seen_ids: set[tuple[str, str]] = set()
    seen_titles: set[tuple[str, str]] = set()
    short: dict[str, tuple[int, int]] = {}
    for st in order:
        got = 0
        for r in by_stratum.get(st, []):
            if got >= quota[st]:
                break
            key = (r["source_id"], str(r["id"]))
            tkey = ((r.get("company") or "").lower(), norm_title(r["title"]))
            if key in excluded or key in seen_ids or tkey in seen_titles:
                continue
            seen_ids.add(key)
            seen_titles.add(tkey)
            chosen.append(r)
            got += 1
        if got < quota[st]:
            short[st] = (got, quota[st])

    Path(out_path).write_text(json.dumps(chosen, indent=1))
    n = len(chosen)
    null = sum(1 for r in chosen if r["cat"] is None)
    hard = sum(1 for r in chosen if r["grp"] == "hard")
    no_desc = sum(1 for r in chosen if not r["desc_len"])
    print(f"selected={n} null_category={null} ({null/n:.0%}) hard={hard} ({hard/n:.0%}) "
          f"title_only={no_desc} ({no_desc/n:.0%})")
    print("today's category:", dict(Counter(r["cat"] for r in chosen).most_common()))
    print("short strata:", short)


if __name__ == "__main__":
    main(*sys.argv[1:])
