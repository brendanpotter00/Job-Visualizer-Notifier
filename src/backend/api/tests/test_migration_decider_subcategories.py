"""The `61cdca34a549` migration: 22 more subcategories + the reasoning backfill.

Two halves:

* PURE (no database): the frozen reasoning parser, the writer-rules mapping
  (`shippable`) and the backfill planner, against every line shape
  `labels.reasoning()` writes plus garbage.
* ROUND TRIP (its own throwaway database): stamp the parent, upgrade, check the
  39 rows and what the backfill wrote and skipped, run the migration a second
  time (nothing changes), downgrade.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path



_REPO_ROOT = Path(__file__).resolve().parents[4]
_SCRIPT_LOCATION = _REPO_ROOT / "src" / "backend" / "alembic"
_SRC_BACKEND = _REPO_ROOT / "src" / "backend"
if str(_SRC_BACKEND) not in sys.path:
    sys.path.insert(0, str(_SRC_BACKEND))


def _load(pattern: str):
    path = next((_SCRIPT_LOCATION / "versions").glob(pattern))
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MIG = _load("*decider_subcategories_for_every_category*.py")


# --- the parser -----------------------------------------------------------------
P = MIG.parse_reasoning


def test_parse_matches_what_labels_reasoning_writes():
    """The parser reads the LIVE formatter's output, not just hand-typed lines."""
    from api.services.decider import labels as L

    label = L.DeciderLabel(
        category="business_ops", category_probs={"business_ops": 0.98},
        level="mid", level_probs={"mid": 0.31},
        subcategories=["sales", "recruiting"],
        subcategory_probs={"sales": 0.7, "recruiting": 0.29},
    )
    for shipped in (None, ["sales"], ["sales", "recruiting"]):
        assert P(L.reasoning(label, shipped, "r3")) == (
            "business_ops", [("sales", 0.7), ("recruiting", 0.29)]
        )


# --- the round trip ---------------------------------------------------------------
