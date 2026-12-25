"""Unit tests for the backend Decider port (no database).

``api/services/decider/clean.py`` and ``labels.py`` are ports of the laptop
enricher's ``clean.py`` / ``decider.py`` / ``engines/decider.py``. The Decider
responses replayed here are the real ones recorded on 2026-11-27 (copied from
the retired laptop enricher's test fixtures), served through
``httpx.MockTransport``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest

from api.services.decider import labels as L
from api.services.decider.clean import clean_description, truncate_for_agent
from api.services.enrichment_writer import SUBCATEGORIES_BY_CATEGORY, CATEGORY_SLUGS

FIXTURES = Path(__file__).parent / "fixtures" / "decider"
URL = "https://api.perplexity.ai/v1/decisions"
KEY = "pplx-test-key-do-not-log"



def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def design_response(sub_probs: dict[str, float] | None = None) -> dict:
    """A Decider answer for a designer: the recorded ``one_call_generic``
    response with its category answer moved to ``design`` and a
    ``sub__design`` answer added.

    SYNTHETIC, unlike the other fixtures: no recorded response carries a
    ``design`` answer yet (rubric r6 has not been run against the live API), so
    the shape is the recorded one and only these numbers are typed here."""
    data = _fixture("one_call_generic")
    category = data["answers"]["category"]
    others = [k for k in category["probabilities"] if k != "design"]
    category["probabilities"] = {k: 0.01 for k in others}
    category["probabilities"]["design"] = round(1 - 0.01 * len(others), 4)
    category["choice"] = "design"
    category["confidence"] = category["probabilities"]["design"]
    probs = sub_probs or {"none": 0.05, "product_design": 0.85, "ux_research": 0.10}
    data["answers"]["sub__design"] = {
        "type": "choice",
        "choice": max(probs, key=lambda k: probs[k]),
        "confidence": max(probs.values()),
        "probabilities": probs,
    }
    return data


async def _no_sleep(_seconds: float) -> None:
    return None


def _client(handler, *, sleep=_no_sleep) -> tuple[L.DeciderClient, httpx.AsyncClient]:
    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return L.DeciderClient(KEY, client=http, sleep=sleep), http


def _state() -> dict[str, str]:
    return L.build_state(
        title="Senior Backend Engineer", company="Acme", location="Remote",
        clean_description="Build APIs.",
    )


# --- the client ---------------------------------------------------------------
@pytest.mark.asyncio
async def test_client_posts_the_one_call_request_with_a_bearer_key():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=_fixture("one_call_backend"))

    client, http = _client(handler)
    async with http:
        label = await L.label_job(client, _state(), L.Rubric.load())

    assert len(seen) == 1
    req = seen[0]
    assert str(req.url) == URL
    assert req.headers["authorization"] == f"Bearer {KEY}"
    body = json.loads(req.content)
    assert body["model"] == "pplx-decider-v1.3"
    assert body["state"]["title"] == "Senior Backend Engineer"
    # One call asks category, level and every subcategory question.
    assert set(body["questions"]) == {
        "category", "level", "sub__software_engineering", "sub__hardware_engineer",
        "sub__business_ops", "sub__growth", "sub__design",
    }
    assert label.input_tokens == 2215


@pytest.mark.asyncio
async def test_client_retries_a_429_after_retry_after_then_succeeds():
    waits: list[float] = []
    responses = iter([
        httpx.Response(429, headers={"retry-after": "3"}),
        httpx.Response(503),
        httpx.Response(200, json=_fixture("one_call_backend")),
    ])

    async def record_sleep(seconds: float) -> None:
        waits.append(seconds)

    client, http = _client(lambda _req: next(responses), sleep=record_sleep)
    async with http:
        resp = await client.decide({"model": "m", "state": {}, "questions": {}})
    assert resp.answers["category"]["choice"] == "software_engineering"
    assert waits == [3.0, 2.0]  # Retry-After honoured, then 2**attempt
    assert client.retries == 2


@pytest.mark.asyncio
async def test_client_gives_up_after_repeated_5xx_without_the_key_in_the_error():
    calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, json={"error": {"message": f"boom {KEY}"}})

    client, http = _client(handler)
    async with http:
        with pytest.raises(L.DeciderError) as exc:
            await client.decide({})
    assert calls == 5  # 1 + max_retries
    assert KEY not in str(exc.value)
    assert not isinstance(exc.value, L.DeciderAuthError)


@pytest.mark.asyncio
async def test_client_fails_fast_on_a_400_with_the_api_message_scrubbed():
    calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, json={"error": {"message": f"bad state for {KEY}"}})

    client, http = _client(handler)
    async with http:
        with pytest.raises(L.DeciderError) as exc:
            await client.decide({})
    assert calls == 1
    assert "HTTP 400" in str(exc.value) and "bad state" in str(exc.value)
    assert KEY not in str(exc.value)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [401, 403])
async def test_client_raises_auth_error_at_once_on_a_rejected_key(status):
    calls = 0

    def handler(_req: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(status, json={"error": {"message": "invalid key"}})

    client, http = _client(handler)
    async with http:
        with pytest.raises(L.DeciderAuthError) as exc:
            await client.decide({})
    assert calls == 1
    assert KEY not in str(exc.value)


@pytest.mark.asyncio
async def test_client_retries_network_errors():
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("down", request=request)
        return httpx.Response(200, json=_fixture("one_call_generic"))

    client, http = _client(handler)
    async with http:
        resp = await client.decide({})
    assert attempts == 2 and resp.input_tokens == 2196


def test_client_refuses_to_start_without_a_key():
    with pytest.raises(L.DeciderError):
        L.DeciderClient("", client=httpx.AsyncClient())


@pytest.mark.asyncio
async def test_a_200_without_answers_is_a_decider_error():
    client, http = _client(lambda _r: httpx.Response(200, json={"usage": {}}))
    async with http:
        with pytest.raises(L.DeciderError):
            await client.decide({})


# --- answers -> labels --------------------------------------------------------
@pytest.mark.asyncio
@pytest.mark.parametrize("fixture, category, level, decided, shipped", [
    ("one_call_backend", "software_engineering", "senior", ["backend"], ["backend"]),
    ("one_call_generic", "software_engineering", "mid", [], []),
    ("one_call_research", "software_engineering", "mid", ["ai_research"], ["ai_research"]),
    # Every category's subcategories ship, not just Software Engineering's.
    ("one_call_sales", "business_ops", "senior", ["sales"], ["sales"]),
])
async def test_label_job_and_result_from_recorded_responses(
    fixture, category, level, decided, shipped
):
    client, http = _client(lambda _r: httpx.Response(200, json=_fixture(fixture)))
    rubric = L.Rubric.load()
    async with http:
        label = await L.label_job(client, _state(), rubric)
    assert (label.category, label.level, label.subcategories) == (category, level, decided)

    result = L.enrichment_result(
        job_listing_id="j1", source_id="s1", clean_description="Build APIs.",
        label=label, rubric=rubric,
    )
    assert result["category"] == category and result["level"] == level
    assert "subcategories" in result and result["subcategories"] == shipped
    assert result["subcategory_source"] == (None if shipped is None else "classify")
    if shipped:
        assert result["subcategory_confidence"] == label.subcategory_confidence
    else:
        assert result["subcategory_confidence"] is None
    # No `tags` key: Decider only classifies, so the writer keeps the row's tags.
    assert "tags" not in result and result["locations"] == []
    assert "raw_location" not in result  # never touch the job's locations
    assert result["judge"] == {"judged": False, "needs_human": False}
    assert result["taxonomy_version"] == rubric.provenance
    assert result["classify_confidence"] == label.confidence
    assert result["classify_reasoning"].startswith(f"decider {rubric.version}: category {category}")


@pytest.mark.asyncio
@pytest.mark.parametrize("sub_probs, shipped", [
    ({"none": 0.05, "product_design": 0.85, "ux_research": 0.10}, ["product_design"]),
    ({"none": 0.05, "ux_research": 0.65, "product_design": 0.30}, ["ux_research", "product_design"]),
    # A design leader over both: evaluated, no subcategory (TERMINAL `[]`).
    ({"none": 0.70, "product_design": 0.20, "ux_research": 0.10}, []),
])
async def test_a_design_answer_ships_the_design_subcategories(sub_probs, shipped):
    """The 7th category through the labeller: the r6 rubric asks `sub__design`,
    `label_job` keeps that answer because the call picked `design`, and the
    result ships the design slugs, primary first."""
    client, http = _client(lambda _r: httpx.Response(200, json=design_response(sub_probs)))
    rubric = L.Rubric.load()
    async with http:
        label = await L.label_job(client, _state(), rubric)
    assert label.category == "design"
    assert label.subcategories == shipped

    result = L.enrichment_result(
        job_listing_id="j1", source_id="s1", clean_description="Design the app.",
        label=label, rubric=rubric,
    )
    assert result["category"] == "design"
    assert result["subcategories"] == shipped
    assert result["subcategory_source"] == "classify"
    assert result["subcategory_confidence"] == (sub_probs[shipped[0]] if shipped else None)


def test_the_request_asks_the_design_question():
    """One call still: the design sub-question rides along with the others."""
    questions = L.first_call_questions(L.Rubric.load())
    assert "design" in questions["category"]["criteria"]
    assert set(questions["sub__design"]["criteria"]) == {"none", "product_design", "ux_research"}


@pytest.mark.asyncio
async def test_unknown_category_answer_is_a_decider_error():
    data = _fixture("one_call_backend")
    data["answers"]["category"]["choice"] = "astronaut"
    client, http = _client(lambda _r: httpx.Response(200, json=data))
    async with http:
        with pytest.raises(L.DeciderError):
            await L.label_job(client, _state(), L.Rubric.load())


@pytest.mark.parametrize("description, level, expected", [
    # No description: a level the title states keeps its own confidence...
    ("  ", "intern", 0.95),
    ("  ", "senior", 0.95),
    # ...but "mid" only means the title stated none, so it is clamped.
    ("  ", "mid", L.TITLE_ONLY_MAX_CONFIDENCE),
    ("Design the app.", "mid", 0.95),
])
def test_only_an_unstated_level_is_clamped_without_a_description(description, level, expected):
    label = L.DeciderLabel(
        category="growth", category_probs={"growth": 0.97}, level=level,
        level_probs={level: 0.95}, subcategories=[], subcategory_probs={},
    )
    result = L.enrichment_result(
        job_listing_id="j", source_id="s", clean_description=description, label=label,
        rubric=L.Rubric.load(),
    )
    assert result["classify_confidence"] == expected


def test_the_unstated_level_is_the_rubrics_default():
    """The clamp keys on the level the rubric falls back to. If a rubric change
    moves that default, the clamp has to move with it."""
    criteria = L.first_call_questions(L.Rubric.load())["level"]["criteria"]
    assert [slug for slug, text in criteria.items() if "the default" in text] == [L.UNSTATED_LEVEL]


@pytest.mark.parametrize("probs, expected", [
    ({"none": 0.9, "backend": 0.1}, []),
    ({"backend": 0.7, "full_stack": 0.3}, ["backend"]),          # full_stack never pairs
    ({"backend": 0.6, "ai_engineering": 0.3}, ["backend", "ai_engineering"]),
    ({"backend": 0.8, "ai_engineering": 0.2}, ["backend"]),       # below second_min_p
    ({"backend": 0.6, "none": 0.4}, ["backend"]),
])
def test_pick_subcategories_rules(probs, expected):
    assert L.pick_subcategories(probs, 0.25) == expected


@pytest.mark.parametrize("category, subs, expected", [
    ("software_engineering", [], []),
    ("software_engineering", ["backend", "ai_engineering"], ["backend", "ai_engineering"]),
    ("software_engineering", ["backend", "ai_research"], ["backend", "ai_research"]),
    ("software_engineering", ["low_level_systems"], ["low_level_systems"]),
    # A slug the category does not ship as primary -> NULL (not evaluated).
    ("software_engineering", ["future_slug", "backend"], None),
    # ...and as the second it is just dropped.
    ("software_engineering", ["backend", "future_slug"], ["backend"]),
    # Another category's slug is never shipped for this one.
    ("software_engineering", ["sales"], None),
    ("hardware_engineer", ["silicon_design", "silicon_verification"],
     ["silicon_design", "silicon_verification"]),
    ("hardware_engineer", [], []),
    ("growth", ["product_marketing"], ["product_marketing"]),
    ("growth", ["product_marketing", "backend"], ["product_marketing"]),
    ("business_ops", ["sales"], ["sales"]),
    ("business_ops", ["program_project_mgmt", "sales"], ["program_project_mgmt", "sales"]),
    ("business_ops", [], []),
    ("design", ["product_design"], ["product_design"]),
    ("design", ["ux_research", "product_design"], ["ux_research", "product_design"]),
    ("design", [], []),
    # A design slug is never shipped for another category, nor another's for design.
    ("growth", ["product_design"], None),
    ("software_engineering", ["ux_research"], None),
    ("design", ["brand_content_comms"], None),
    ("design", ["product_design", "frontend"], ["product_design"]),
    # Categories without subcategories: [] for "none", NULL for anything else.
    ("product_manager", [], []),
    ("product_manager", ["sales"], None),
    ("data_scientist", ["ml_engineering"], None),
    (None, ["backend"], None),
])
def test_deployable_subcategories_follow_the_backend_taxonomy(category, subs, expected):
    assert L.deployable_subcategories(category, subs) == expected


def test_committed_rubric_validates_against_the_backend_taxonomy_and_covers_every_slug():
    rubric = L.Rubric.load()
    assert rubric.version == "r6"
    assert rubric.model == "pplx-decider-v1.3"
    # The rubric asks EXACTLY what the backend ships, per category: a shipped
    # slug the rubric does not offer could never be labelled, and an offered
    # slug the backend does not ship is thrown away (kept only in reasoning).
    asked = {c: set(rubric.slugs(c)) for c in CATEGORY_SLUGS if rubric.slugs(c)}
    assert asked == {c: set(s) for c, s in SUBCATEGORIES_BY_CATEGORY.items()}
    # The stamp prod writes into job_enrichment.taxonomy_version. A rubric edit
    # changes it, and must re-run the eval (test_the_baseline_is_the_rubric_in_prod).
    assert rubric.provenance == "pplx-decider-v1.3+r6.f6e6acdfed"


def test_a_rubric_without_the_design_category_is_rejected(tmp_path):
    """`Rubric.validate` keys off `CATEGORY_SLUGS`: an r5-shaped category
    question (no `design`) no longer matches the backend's taxonomy."""
    raw = json.loads(L.RUBRIC_PATH.read_text())
    del raw["shared"]["category"]["criteria"]["design"]
    path = tmp_path / "rubric.json"
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="rubric category options"):
        L.Rubric.load(path)


def test_a_rubric_with_a_missing_level_is_rejected(tmp_path):
    raw = json.loads(L.RUBRIC_PATH.read_text())
    del raw["shared"]["level"]["criteria"]["manager"]
    path = tmp_path / "rubric.json"
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError):
        L.Rubric.load(path)


def test_a_two_call_rubric_is_rejected(tmp_path):
    raw = json.loads(L.RUBRIC_PATH.read_text())
    raw["design"] = "two_call"
    path = tmp_path / "rubric.json"
    path.write_text(json.dumps(raw))
    with pytest.raises(ValueError):
        L.Rubric.load(path)


def test_build_state_truncates_and_falls_back_to_the_title():
    long = "word " * 3000
    state = L.build_state(title="T", company="C", location=None, clean_description=long)
    assert len(state["description"]) < len(long)
    assert state["location"] == ""
    empty = L.build_state(title="T", company="C", location="L", clean_description="")
    assert empty["description"].startswith("(no description captured")


# --- clean (ported from the enricher's tests) ---------------------------------
def _has_residual_html(text: str) -> bool:
    return bool(re.search(r"<[a-zA-Z/][^>]*>", text))


def test_clean_strips_html_and_scripts():
    out = clean_description("<div><script>evil()</script><p>Build <b>backend</b> systems.</p></div>")
    assert "evil" not in out and "backend" in out and not _has_residual_html(out)


def test_clean_cuts_trailing_boilerplate():
    body = "We are hiring an engineer. " * 40
    html = f"<p>{body}</p><h2>Equal Opportunity</h2><p>We are an equal opportunity employer.</p>"
    out = clean_description(html)
    assert "equal opportunity" not in out.lower() and "engineer" in out.lower()


def test_clean_strips_double_escaped_html():
    html = (
        "<div>&lt;h2&gt;About You&lt;/h2&gt; "
        "&lt;li data-stringify-indent=&quot;0&quot;&gt;7+ years of TypeScript.&lt;/li&gt;</div>"
    )
    out = clean_description(html)
    assert not _has_residual_html(out)
    assert "7+ years of TypeScript." in out


def test_clean_keeps_escaped_code_samples():
    assert "Promise<T>" in clean_description("<p>Use <code>Promise&lt;T&gt;</code> daily.</p>")
    assert "<Button />" in clean_description("<p>Build the &lt;Button /&gt; one.</p>")


def test_clean_is_idempotent_and_handles_empty():
    once = clean_description("<p>Compare a &lt;b&gt;bold&lt;/b&gt; claim.</p>")
    assert clean_description(once) == once
    assert clean_description(None) == "" and clean_description("") == ""


def test_truncate_for_agent_budget():
    text = "sentence. " * 2000
    out = truncate_for_agent(text, char_budget=100)
    assert len(out) < len(text) and "truncated" in out
