"""Join the sample with the fetched descriptions and clean them exactly the way
the enrich_pending task does before Decider sees them: clean_description
(deterministic HTML -> text, boilerplate cut) then truncate_for_agent (6,000
chars). Both the Opus labellers and Decider see this same text.

Run from src/backend:
    PYTHONPATH=. python api/eval/decider/tools/build_jobs.py sample.json fetch_a.json fetch_b.json out.jsonl
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from api.services.decider.clean import clean_description, truncate_for_agent


def main(sample_path: str, *rest: str) -> None:
    *fetch_paths, out_path = rest
    sample = json.loads(Path(sample_path).read_text())
    fetched: dict[tuple[str, str], dict] = {}
    for fp in fetch_paths:
        for r in json.loads(Path(fp).read_text()):
            fetched[(r["source_id"], str(r["id"]))] = r
    out = []
    missing = 0
    for s in sample:
        key = (s["source_id"], str(s["id"]))
        f = fetched.get(key)
        if f is None:
            missing += 1
            continue
        raw = f.get("description_html") or ""
        clean = truncate_for_agent(clean_description(raw)) if raw else ""
        out.append({
            "source_id": s["source_id"],
            "job_listing_id": str(s["id"]),
            "title": f["title"],
            "company": f.get("company"),
            "raw_location": f.get("location"),
            "department": f.get("department"),
            "clean_description": clean,
            "stratum": s["stratum"],
            "hard_case": s["grp"] == "hard",
            "prod": {
                "category": s["cat"],
                "level": s["lvl"],
                "subcategories": s["subs"],
            },
        })
    with open(out_path, "w") as fh:
        for r in out:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    n = len(out)
    empty = sum(1 for r in out if not r["clean_description"])
    avg = sum(len(r["clean_description"]) for r in out) / max(n, 1)
    print(f"jobs={n} missing={missing} title_only={empty} avg_desc_chars={avg:.0f}")


if __name__ == "__main__":
    main(*sys.argv[1:])
