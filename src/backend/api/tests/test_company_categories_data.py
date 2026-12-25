"""Pure checks on the committed ``data/company_categories.json``.

The file is the one source of truth for the company categories: the backend
seeds its tables from it and the frontend imports it. These tests pin the
approved category set and the rules every edit (for example the add-company
skill's Step 4.5) must keep. No database.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from api.services.company_categories import load_company_categories

_PROFILES_PATH = Path(__file__).resolve().parents[1] / "data" / "company_profiles.json"

# The approved set, in display order. Changing it needs the owner's yes.
APPROVED_SLUGS = [
    "big_tech",
    "ai_labs",
    "ai_startups",
    "yc_alumni",
    "unicorns",
    "breakout_startups",
    "hard_tech",
    "fintech",
    "dev_tools",
    "household_names",
]

# Big Tech is the giants only, never a subsidiary of one.
BIG_TECH_SUBSIDIARIES = {"github", "slack", "twitch", "waymo", "zoox", "xai"}
BIG_TECH_MAX = 25
MIN_MEMBERS = 5


@pytest.fixture(scope="module")
def categories():
    return load_company_categories()


@pytest.fixture(scope="module")
def profile_ids() -> set[str]:
    with open(_PROFILES_PATH, encoding="utf-8") as fh:
        return set(json.load(fh))


def test_exactly_the_approved_slugs_in_display_order(categories):
    assert [c["slug"] for c in categories] == APPROVED_SLUGS


def test_every_category_has_at_least_five_members(categories):
    for category in categories:
        assert len(category["company_ids"]) >= MIN_MEMBERS, category["slug"]


def test_every_roster_company_is_in_at_least_one_category(categories, profile_ids):
    """Backend-side roster parity: company_profiles.json lists every curated id."""
    members = {cid for c in categories for cid in c["company_ids"]}
    missing = sorted(profile_ids - members)
    assert not missing, f"companies with no category: {missing}"


def test_every_member_is_a_roster_company(categories, profile_ids):
    members = {cid for c in categories for cid in c["company_ids"]}
    unknown = sorted(members - profile_ids)
    assert not unknown, f"category members not in company_profiles.json: {unknown}"


def test_a_company_can_be_in_several_categories(categories):
    """Overlap is allowed and expected (Google is Big Tech and AI Labs)."""
    in_big_tech = set(next(c for c in categories if c["slug"] == "big_tech")["company_ids"])
    in_ai_labs = set(next(c for c in categories if c["slug"] == "ai_labs")["company_ids"])
    assert "google" in in_big_tech & in_ai_labs


def test_big_tech_is_the_giants_only(categories):
    big_tech = next(c for c in categories if c["slug"] == "big_tech")["company_ids"]
    assert len(big_tech) <= BIG_TECH_MAX
    assert not BIG_TECH_SUBSIDIARIES & set(big_tech)
