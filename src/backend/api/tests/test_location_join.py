"""Every location an ATS lists for a job reaches job_listings.location.

Regression for the Vercel bug (2026-12-16): Greenhouse sorts ``offices`` by
name, and taking ``offices[0]`` stored an "SF or NYC" job as NYC only, so it
never got a San Francisco tag.
"""

from __future__ import annotations

import pytest

from api.services import ashby_client, gem_client, greenhouse_client, lever_client
from api.services.llm_client import max_plausible_locations
from api.services.location_join import join_locations


@pytest.mark.parametrize(
    ("candidates", "expected"),
    [
        (
            ["Hybrid - San Francisco, New York City", "Office - New York City", "Office - San Francisco"],
            "Hybrid - San Francisco, New York City; Office - New York City; Office - San Francisco",
        ),
        (["San Francisco, CA", "San Francisco"], "San Francisco, CA"),
        (["san francisco", "San Francisco"], "san francisco"),
        (["Remote", "Remote, US"], "Remote, US"),
        # Whole words only: "NY" is not inside "Sunnyvale".
        (["Sunnyvale, CA", "NY"], "Sunnyvale, CA; NY"),
        # Only a prefix absorbs: a different place that ends a longer name stays.
        (["Mexico", "New Mexico"], "Mexico; New Mexico"),
        (["London", "New London, CT"], "London; New London, CT"),
        (["Hybrid - San Francisco", "San Francisco"], "Hybrid - San Francisco; San Francisco"),
        (["SF", None, "", "  ", 3, "NY"], "SF; NY"),
        ([None, ""], None),
        ([], None),
    ],
)
def test_join_locations(candidates, expected):
    assert join_locations(candidates) == expected


def test_joined_string_raises_the_llm_ceiling():
    # Ten offices must not be truncated by the over-generation guard.
    joined = join_locations([f"City {i}" for i in range(10)])
    assert max_plausible_locations(joined) == 10


def test_greenhouse_keeps_every_office():
    raw = {
        "id": 6288853004,
        "title": "Software Engineer, Full-Stack",
        "absolute_url": "https://vercel.com/careers/6288853004",
        "location": {"name": "Hybrid - San Francisco, New York City"},
        "offices": [{"name": "Office - New York City"}, {"name": "Office - San Francisco"}],
    }
    [job] = greenhouse_client.transform_to_job_listings("vercel", [raw])
    assert job.location == (
        "Hybrid - San Francisco, New York City; Office - New York City; Office - San Francisco"
    )


def test_greenhouse_single_office_that_disagrees_with_location_name():
    # Vercel "Software Engineer, Trust & Safety": one NYC office, SF + NYC text.
    raw = {
        "id": 5649459004,
        "title": "Software Engineer, Trust & Safety",
        "location": {"name": "Hybrid - San Francisco, New York City"},
        "offices": [{"name": "Office - New York City"}],
    }
    [job] = greenhouse_client.transform_to_job_listings("vercel", [raw])
    assert "San Francisco" in job.location


def test_gem_keeps_every_office():
    raw = {
        "id": 1,
        "title": "Engineer",
        "location": {"name": "Remote"},
        "offices": [{"name": "New York"}, {"name": "San Francisco"}],
    }
    [job] = gem_client.transform_to_job_listings("retool", [raw])
    assert job.location == "Remote; New York; San Francisco"


def test_ashby_keeps_secondary_locations():
    # Chalk "Software Engineer": primary NY, secondary SF.
    raw = {
        "id": "x-1",
        "title": "Software Engineer",
        "location": "NY",
        "secondaryLocations": [{"location": "SF"}, {"address": {}}],
    }
    [job] = ashby_client.transform_to_job_listings("chalk", [raw])
    assert job.location == "NY; SF"


def test_lever_keeps_all_locations():
    raw = {
        "id": "abc-9",
        "text": "Software Engineer",
        "categories": {"location": "New York City", "allLocations": ["New York City", "San Francisco"]},
    }
    [job] = lever_client.transform_to_job_listings("x", [raw])
    assert job.location == "New York City; San Francisco"


def test_lever_ignores_malformed_all_locations():
    raw = {"id": "abc-10", "text": "SWE", "categories": {"location": "Austin", "allLocations": "Austin"}}
    [job] = lever_client.transform_to_job_listings("x", [raw])
    assert job.location == "Austin"
