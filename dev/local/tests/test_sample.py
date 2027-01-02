import json
from collections import Counter

from dev.local import sample
from dev.local.checkout import REPO
from dev.local.load_sample import answers_by_text

TAXONOMY = json.loads((REPO / "src/backend/taxonomy.json").read_text())
INVENTED = sample.read(sample.path_of("invented"))


class Site:
    """Answers like the public API, and remembers what it was asked."""

    def __init__(self, jobs: int) -> None:
        self.jobs = [{"sourceId": "s", "id": str(number)} for number in range(jobs)]
        self.asked: list[tuple[str, dict[str, object]]] = []

    def get(self, path: str, **params: object) -> dict[str, object]:
        self.asked.append((path, params))
        if path == "/jobs/facets":
            return {"categories": [{"slug": "design"}, {"slug": "growth"}]}
        if path == "/companies":
            return {"companies": [{"id": "acme"}]}
        if path == "/jobs/settings":
            return {}
        start = int(str(params.get("cursor", 0)))
        end = start + int(str(params["limit"]))
        return {
            "jobs": self.jobs[start:end],
            "nextCursor": str(end) if end < len(self.jobs) else None,
        }


def test_collecting_stops_at_the_limit_without_duplicates():
    site = Site(20_000)
    jobs = sample.collect(site.get)["jobs"]
    assert len(jobs) == sample.MAX_JOBS
    assert len({job["id"] for job in jobs}) == sample.MAX_JOBS
    assert len(site.asked) < 40


def test_collecting_asks_for_every_category_and_for_closed_jobs():
    site = Site(300)
    assert len(sample.collect(site.get)["jobs"]) == 300
    filters = [params for path, params in site.asked if path == "/jobs/search"]
    assert {params.get("category") for params in filters} >= {"design", "growth"}
    assert any(params.get("status") == "CLOSED" for params in filters)


def test_a_sample_on_this_machine_is_not_downloaded_again(tmp_path, monkeypatch):
    monkeypatch.setattr(sample, "CACHE", tmp_path)
    monkeypatch.setattr(sample, "_get", lambda *_, **__: 1 / 0)
    file = sample.path_of("public")
    file.write_bytes(b"what is there")
    assert sample.ensure("public", refresh=False, main_commit="abc") == file
    assert file.read_bytes() == b"what is there"


def test_the_invented_sample_covers_every_label_and_kind_of_place():
    jobs = INVENTED["jobs"]
    subcategories = {name for job in jobs for name in job["subcategories"] or []}
    assert {job["category"] for job in jobs} >= {row["slug"] for row in TAXONOMY["categories"]}
    assert {job["level"] for job in jobs} >= {row["slug"] for row in TAXONOMY["levels"]}
    assert subcategories == {row["slug"] for row in TAXONOMY["subcategories"]}
    assert {spot["kind"] for job in jobs for spot in job["locations"]} == {
        "city", "region", "country", "remote",
    }  # fmt: skip
    assert Counter(job["status"] for job in jobs)["CLOSED"] > 0
    assert any(job["enrichmentStatus"] is None for job in jobs)


def test_the_invented_sample_names_nobody_real():
    migrated = (REPO / "src/frontend/src/config/companies.ts").read_text()
    assert all(job["url"].startswith("https://example.com/") for job in INVENTED["jobs"])
    assert not [row["id"] for row in INVENTED["companies"] if f"'{row['id']}'" in migrated]


def _job(text: str, *cities: str) -> dict[str, object]:
    return {
        "location": text,
        "locations": [
            {
                "kind": "city", "city": city, "region": None, "country": "US",
                "remoteScope": None, "isPrimary": city == cities[-1],
            }
            for city in cities
        ],
    }  # fmt: skip


def test_an_answer_lists_the_primary_place_first():
    (answer,) = answers_by_text([_job("Boston or Austin", "Austin", "Boston")]).values()
    assert [place[1] for place in answer] == ["Boston", "Austin"]


def test_the_most_common_answer_wins_and_jobs_without_a_place_have_no_say():
    jobs = [_job("Springfield", "A"), _job("Springfield", "B"), _job("Springfield", "B")]
    jobs += [_job("Springfield")] * 5 + [_job("", "A")]
    (answer,) = answers_by_text(jobs).values()
    assert [place[1] for place in answer] == ["B"]
