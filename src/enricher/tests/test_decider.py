"""The `decider` classify engine and the Decider experiment harness.

The HTTP layer is mocked with respx, and the 200 bodies are RECORDED Decider
responses (tests/fixtures/decider/*.json, captured 2026-11-27 from
pplx-decider-v1.3 on synthetic jobs; response bodies only, no headers or key).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import httpx
import pytest
import respx

from job_enricher import cli
from job_enricher import decider as dec
from job_enricher import enrich_config as ec
from job_enricher import taxonomy as tax
from job_enricher.engines import EngineError, build_engine
from job_enricher.eval import decider_eval as de
from job_enricher.writeback import write_back

FIXTURES = Path(__file__).parent / "fixtures" / "decider"
URL = "https://api.perplexity.ai/v1/decisions"
KEY = "test-key-not-real"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


def _client(**kw) -> dec.DeciderClient:
    return dec.DeciderClient(KEY, sleep=lambda s: kw.setdefault("slept", []).append(s))


_JOB = {"source_id": "gh", "job_listing_id": "1", "title": "Senior Backend Engineer, Payments",
        "company": "Example Corp", "raw_location": "Remote (US)",
        "clean_description": "Build the APIs and services behind payments. 6+ years."}


# ---- the client ---------------------------------------------------------------
@respx.mock
def test_client_posts_the_request_with_a_bearer_key_and_parses_answers():
    route = respx.post(URL).mock(return_value=httpx.Response(200, json=_fixture("one_call_backend")))
    resp = _client().decide({"model": "pplx-decider-v1.3", "state": {}, "questions": {}})
    assert route.calls.last.request.headers["authorization"] == f"Bearer {KEY}"
    assert resp.answers["category"]["choice"] == "software_engineering"
    assert resp.input_tokens > 0


@respx.mock
def test_client_retries_a_429_after_retry_after_then_succeeds():
    slept: list[float] = []
    respx.post(URL).mock(side_effect=[
        httpx.Response(429, headers={"retry-after": "2"}),
        httpx.Response(200, json=_fixture("one_call_backend")),
    ])
    resp = dec.DeciderClient(KEY, sleep=slept.append).decide({})
    assert resp.answers["category"]["choice"] == "software_engineering"
    assert slept == [2.0]


@respx.mock
def test_client_gives_up_after_repeated_5xx_and_never_puts_the_key_in_the_error():
    respx.post(URL).mock(return_value=httpx.Response(503))
    client = dec.DeciderClient(KEY, max_retries=2, sleep=lambda s: None)
    with pytest.raises(dec.DeciderError) as exc:
        client.decide({})
    assert "3 attempts" in str(exc.value)
    assert KEY not in str(exc.value)


@respx.mock
def test_client_fails_fast_on_a_400_with_the_api_message():
    route = respx.post(URL).mock(return_value=httpx.Response(
        400, json={"error": {"message": "unknown model", "type": "invalid_request_error"}}))
    with pytest.raises(dec.DeciderError, match="unknown model"):
        dec.DeciderClient(KEY, sleep=lambda s: None).decide({})
    assert route.call_count == 1


def test_client_refuses_to_start_without_a_key():
    with pytest.raises(dec.DeciderError, match="PERPLEXITY_API_KEY"):
        dec.DeciderClient("")


# ---- answers -> labels ----------------------------------------------------------
@respx.mock
@pytest.mark.parametrize("fixture, category, level, subs", [
    ("one_call_backend", "software_engineering", "senior", ["backend"]),
    ("one_call_sales", "business_ops", "senior", ["sales"]),
    ("one_call_research", "software_engineering", "mid", ["ai_research"]),
    ("one_call_generic", "software_engineering", "mid", []),
])
def test_label_job_keeps_only_the_chosen_categorys_subcategory(fixture, category, level, subs):
    respx.post(URL).mock(return_value=httpx.Response(200, json=_fixture(fixture)))
    label = dec.label_job(_client(), _JOB, dec.Rubric.load())
    assert (label.category, label.level, label.subcategories) == (category, level, subs)
    # every option's probability is kept for every question
    assert set(label.category_probs) == set(tax.CATEGORIES)
    assert set(label.sub_answers) == {"software_engineering", "hardware_engineer",
                                      "business_ops", "growth"}
    assert label.calls == 1


@respx.mock
def test_two_call_design_asks_only_the_chosen_categorys_subcategory_second():
    first = _fixture("one_call_sales")
    second = {"answers": {"sub__business_ops": first["answers"]["sub__business_ops"]},
              "usage": {"input_tokens": 900}}
    route = respx.post(URL).mock(side_effect=[
        httpx.Response(200, json=first), httpx.Response(200, json=second)])
    label = dec.label_job(_client(), _JOB, dec.Rubric.load(), design="two_call")
    first_q = json.loads(route.calls[0].request.content)["questions"]
    second_q = json.loads(route.calls[1].request.content)["questions"]
    assert set(first_q) == {"category", "level"}
    assert set(second_q) == {"sub__business_ops"}
    assert label.subcategories == ["sales"] and label.calls == 2


@pytest.mark.parametrize("probs, expected", [
    ({"backend": 0.6, "infrastructure_platform": 0.3, "none": 0.1}, ["backend", "infrastructure_platform"]),
    ({"backend": 0.8, "infrastructure_platform": 0.12, "none": 0.08}, ["backend"]),
    ({"none": 0.5, "backend": 0.45}, []),
    ({"backend": 0.6, "none": 0.3, "frontend": 0.1}, ["backend"]),
    ({"full_stack": 0.55, "frontend": 0.4}, ["full_stack"]),
    ({"backend": 0.5, "full_stack": 0.45}, ["backend"]),
])
def test_pick_subcategories_rules(probs, expected):
    assert dec.pick_subcategories(probs, 0.25) == expected


@pytest.mark.parametrize("category, subs, expected", [
    ("software_engineering", [], []),
    ("software_engineering", ["backend", "security"], ["backend", "security"]),
    ("software_engineering", ["backend", "ai_research"], ["backend"]),
    ("software_engineering", ["ai_research"], None),      # not shippable yet: leave unevaluated
    ("business_ops", ["sales"], None),                    # non-SWE slugs don't ship yet
    ("business_ops", [], []),
])
def test_deployable_subcategories_follow_the_shipped_list(category, subs, expected):
    assert dec.deployable_subcategories(category, subs) == expected


# ---- the rubric ---------------------------------------------------------------
def test_committed_rubric_is_valid_short_and_covers_every_shipped_slug():
    rubric = dec.Rubric.load()
    words = rubric.word_counts()
    assert words["shared"] <= 600
    assert all(n <= 400 for c, n in words.items() if c != "shared")
    assert tax.SUBCATEGORIES <= set(rubric.slugs("software_engineering"))
    assert rubric.slugs("product_manager") == [] and rubric.slugs("data_scientist") == []


def test_committed_rubric_quotes_no_golden_job_title_or_company():
    golden = de.read_jsonl(cli.DECIDER_GOLDEN_PATH)
    assert de.overfit_guard(json.dumps(dec.Rubric.load().raw, ensure_ascii=False), golden) == []


def _decider_run_argv(tmp_path, rubric_raw, *extra):
    rubric = tmp_path / "rubric.json"
    rubric.write_text(json.dumps(rubric_raw))
    golden = tmp_path / "golden.jsonl"
    golden.write_text(json.dumps({**_JOB, "company": "Zyxwave Robotics", "split": "tune"}) + "\n")
    seed = tmp_path / "seed.json"
    seed.write_text("[]")
    return ["decider-run", "--rubric", str(rubric), "--golden", str(golden), "--seed", str(seed),
            "--split", "tune", "--out", str(tmp_path / "pred.jsonl"), *extra]


@respx.mock
@pytest.mark.parametrize("where", ["shared", "software_engineering"])
def test_decider_run_refuses_a_rubric_over_its_word_cap_even_with_allow_quotes(
    tmp_path, monkeypatch, capsys, where
):
    from job_enricher import config

    monkeypatch.setattr(config.settings, "perplexity_api_key", KEY)
    route = respx.post(URL).mock(return_value=httpx.Response(200, json=_fixture("one_call_backend")))
    raw = json.loads(dec.RUBRIC_PATH.read_text())
    # EXPERIMENT.md caps: shared ~600 words, each sub-rubric ~400.
    q = raw["shared"]["level"] if where == "shared" else raw["subcategories"][where]
    q["instructions"] = (q.get("instructions") or "") + " word" * 650
    argv = _decider_run_argv(tmp_path, raw, "--allow-quotes")
    assert cli.main(argv) == 2
    assert "word cap" in capsys.readouterr().err
    assert not route.called and not (tmp_path / "pred.jsonl").exists()


@respx.mock
def test_decider_run_refuses_a_rubric_naming_a_golden_company_unless_allowed(
    tmp_path, monkeypatch, capsys
):
    from job_enricher import config

    monkeypatch.setattr(config.settings, "perplexity_api_key", KEY)
    route = respx.post(URL).mock(return_value=httpx.Response(200, json=_fixture("one_call_backend")))
    raw = json.loads(dec.RUBRIC_PATH.read_text())
    # Into the shortest sub-rubric, so the word caps never fire first whatever
    # headroom the committed shared rubric has.
    raw["subcategories"]["growth"]["instructions"] += " Roles like those at Zyxwave Robotics."
    assert cli.main(_decider_run_argv(tmp_path, raw)) == 2
    assert "company: Zyxwave Robotics" in capsys.readouterr().err
    assert not route.called

    assert cli.main(_decider_run_argv(tmp_path, raw, "--allow-quotes")) == 0
    assert route.call_count == 1


def test_a_rubric_with_a_missing_level_is_rejected(tmp_path):
    raw = json.loads(dec.RUBRIC_PATH.read_text())
    del raw["shared"]["level"]["criteria"]["intern"]
    p = tmp_path / "r.json"
    p.write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="level options"):
        dec.Rubric.load(p)


# ---- knobs + engine construction --------------------------------------------------
def test_decider_is_a_classify_engine_only_and_off_by_default(store):
    assert ec.get_classify_engine(store) == "ollama"
    assert ec.set_classify_engine(store, "decider") == "decider"
    with pytest.raises(ValueError):
        ec.set_judge_engine(store, "decider")
    assert ec.get_decider_model(store) == "pplx-decider-v1.3"
    with pytest.raises(ValueError):
        ec.set_decider_model(store, "gpt-5")
    assert ec.config_snapshot(store)["decider_model"] == "pplx-decider-v1.3"


class _Settings:
    perplexity_api_key = None
    decider_base_url = "https://api.perplexity.ai"
    engine_timeout_seconds = 30.0
    backfill_timeout_seconds = 30.0


def test_build_engine_needs_the_key_and_stamps_rubric_provenance():
    with pytest.raises(ValueError, match="PERPLEXITY_API_KEY"):
        build_engine("decider", model="pplx-decider-v1.3", settings_obj=_Settings())
    s = _Settings()
    s.perplexity_api_key = KEY
    eng = build_engine("decider", model="pplx-decider-v1.3", settings_obj=s)
    rubric = dec.Rubric.load()
    assert eng.provenance == f"pplx-decider-v1.3+{rubric.version}.{rubric.content_hash()}"
    assert dec.is_decider_model(eng.provenance)
    with pytest.raises(EngineError):
        eng.judge([{}])
    with pytest.raises(ValueError):
        build_engine("decider", model="pplx-decider-v1.3", settings_obj=s, lane="backfill")


# ---- the engine through the pipeline --------------------------------------------
def _seed(store, jid):
    store.enqueue_inbox([{
        "job_listing_id": jid, "source_id": "greenhouse", "title": "Senior Backend Engineer",
        "company": "acme", "raw_location": "Austin, TX", "description_html": "<p>APIs</p>",
        "details_json": None, "content_hash": "h" + jid,
    }])
    store.record_clean("greenhouse", jid, "Build the APIs and services behind payments.")


@respx.mock
def test_decider_rows_carry_labels_only_skip_the_judge_and_ship_no_tags_or_locations(
    store, monkeypatch, capsys
):
    from job_enricher import config

    respx.post(URL).mock(return_value=httpx.Response(200, json=_fixture("one_call_backend")))
    monkeypatch.setattr(config.settings, "perplexity_api_key", KEY)
    monkeypatch.setattr(cli, "Store", lambda: store)
    _seed(store, "1")
    store.start_tick()
    ec.set_classify_engine(store, "decider")
    ec.set_judge_scope(store, "all")           # judge everything ... except Decider rows
    ec.set_writeback_send_subcategories(store, True)

    assert cli._cmd_classify_queue(argparse.Namespace(limit=None)) == 0
    capsys.readouterr()
    assert cli._cmd_classify_run(argparse.Namespace(engine=None, chunk_file=None)) == 0
    assert "recorded=1" in capsys.readouterr().out

    with store.connect() as c:
        row = dict(c.execute("SELECT * FROM enrichments WHERE job_listing_id='1'").fetchone())
    assert (row["category"], row["level"]) == ("software_engineering", "senior")
    assert json.loads(row["subcategories"]) == ["backend"]
    assert row["subcategory_source"] == "classify"
    assert json.loads(row["tags"]) == [] and json.loads(row["locations"]) == []
    assert row["classify_model"].startswith("pplx-decider-v1.3+")
    assert not row["needs_human"]

    assert cli._cmd_judge_queue(argparse.Namespace(limit=None)) == 0
    assert json.loads(capsys.readouterr().out) == []

    class Jvn:
        def __init__(self):
            self.payloads = []

        def post_results(self, payload):
            self.payloads.append(payload)
            return {"written": len(payload), "failed": []}

    jvn = Jvn()
    assert write_back(store, client=jvn)["sent"] == 1
    (sent,) = jvn.payloads[0]
    assert sent["tags"] == [] and sent["locations"] == []
    assert sent["raw_location"] == "Austin, TX"
    assert sent["subcategories"] == ["backend"]


@respx.mock
def test_a_failed_decider_call_abandons_the_chunk_for_a_retry_next_tick(store, monkeypatch, capsys):
    from job_enricher import config

    respx.post(URL).mock(return_value=httpx.Response(400, json={"error": {"message": "bad"}}))
    monkeypatch.setattr(config.settings, "perplexity_api_key", KEY)
    monkeypatch.setattr(cli, "Store", lambda: store)
    _seed(store, "1")
    store.start_tick()
    ec.set_classify_engine(store, "decider")
    cli._cmd_classify_queue(argparse.Namespace(limit=None))
    capsys.readouterr()
    cli._cmd_classify_run(argparse.Namespace(engine=None, chunk_file=None))
    assert "abandoned=1" in capsys.readouterr().out
    with store.connect() as c:
        assert c.execute("SELECT COUNT(*) AS n FROM enrichments").fetchone()["n"] == 0
        assert c.execute("SELECT attempts FROM inbox").fetchone()["attempts"] == 1


@respx.mock
@pytest.mark.parametrize("bad", [
    {"answers": {"category": "software_engineering", "level": {"choice": "senior"}}},
    {"answers": {"category": {"probabilities": {"software_engineering": None}},
                 "level": {"choice": "senior"}}},
    {"answers": {"category": {"choice": "software_engineering", "confidence": "high"},
                 "level": {"choice": "senior"}}},
    {"answers": {"category": {"choice": "software_engineering"}, "level": {"choice": "senior"},
                 "sub__software_engineering": {"probabilities": {"backend": "lots"}}}},
    {"answers": {"category": {"choice": "software_engineering"}, "level": {"choice": "senior"}},
     "usage": {"input_tokens": "many"}},
    {"answers": {"category": {"choice": "software_engineering"}, "level": {"choice": "senior"}},
     "usage": ["not", "a", "dict"]},
])
def test_a_malformed_decider_answer_abandons_only_the_chunk(store, monkeypatch, capsys, bad):
    from job_enricher import config

    respx.post(URL).mock(return_value=httpx.Response(200, json=bad))
    monkeypatch.setattr(config.settings, "perplexity_api_key", KEY)
    monkeypatch.setattr(cli, "Store", lambda: store)
    _seed(store, "1")
    store.start_tick()
    ec.set_classify_engine(store, "decider")
    cli._cmd_classify_queue(argparse.Namespace(limit=None))
    capsys.readouterr()
    assert cli._cmd_classify_run(argparse.Namespace(engine=None, chunk_file=None)) == 0
    assert "abandoned=1" in capsys.readouterr().out
    with store.connect() as c:
        assert c.execute("SELECT COUNT(*) AS n FROM enrichments").fetchone()["n"] == 0


def test_subcategory_backfill_refuses_when_the_classify_engine_is_decider(
    store, monkeypatch, capsys
):
    from job_enricher import backfill as bfl

    monkeypatch.setattr(cli, "Store", lambda: store)
    ec.set_classify_engine(store, "decider")
    assert cli.main(["subcategory-backfill"]) == 2
    assert "decider" in capsys.readouterr().err
    assert not (store.db_path.parent / bfl.BACKFILL_LOCK_NAME).exists()


# ---- the experiment scorer ----------------------------------------------------------
def _g(jid, cat, lvl, subs, split="tune", fnc=False, prod=None):
    return {"source_id": "s", "job_listing_id": jid, "title": f"t{jid}", "split": split,
            "gold": {"category": cat, "level": lvl, "subcategories": subs,
                     "fits_no_category": fnc, "why": "w"},
            "prod": prod or {"category": None, "level": None, "subcategories": None}}


def _p(jid, cat, lvl, subs, conf=0.95):
    return {"source_id": "s", "job_listing_id": jid, "category": cat, "level": lvl,
            "subcategories": subs, "category_confidence": conf,
            "category_probs": {cat: 0.97}, "level_probs": {lvl: 0.9},
            "subcategory_probs": {(subs or ["none"])[0]: 0.8}, "input_tokens": 100,
            "cost_usd": 0.000002}


def test_score_follows_the_preregistered_definitions():
    golden = [
        _g("1", "software_engineering", "new_grad", ["backend"]),
        _g("2", "software_engineering", "senior", ["backend"]),
        _g("3", "business_ops", "mid", ["sales"]),
        _g("4", "growth", "mid", []),
        _g("5", "business_ops", "mid", [], fnc=True),   # never scored
    ]
    preds = [
        _p("1", "software_engineering", "entry", ["backend"]),       # entry for new_grad is a hit
        _p("2", "software_engineering", "senior", ["infrastructure_platform"]),
        _p("3", "software_engineering", "mid", ["backend"], conf=0.5),  # wrong category
        _p("4", "growth", "senior", []),
        _p("5", "growth", "mid", []),
    ]
    summary, errors = de.score(golden, preds)
    m = summary["metrics"]
    assert summary["n_scored"] == 4 and summary["n_excluded_fits_no_category"] == 1
    assert m["category_accuracy"] == 0.75
    assert m["level_accuracy_filter_consistent"] == 0.75
    # denominator: gold has a subcategory AND predicted category right -> rows 1, 2
    assert summary["n_subcategory_denominator"] == 2 and m["subcategory_primary_accuracy"] == 0.5
    assert m["category_accuracy_at_conf_0_9"] == 1.0 and m["conf_0_9_coverage"] == 0.75
    assert summary["per_slug"]["backend"] == {"precision": 0.5, "recall": 0.5, "f1": 0.5, "support": 2}
    assert {e["job_listing_id"] for e in errors} == {"2", "3", "4"}


def test_run_predictions_resumes_records_errors_and_stops_at_the_budget(tmp_path):
    out = tmp_path / "pred.jsonl"
    jobs = [{"source_id": "s", "job_listing_id": str(i)} for i in range(6)]

    def label(job):
        if job["job_listing_id"] == "2":
            raise dec.DeciderError("boom")
        return {"category": "growth", "cost_usd": 0.01}

    first = de.run_predictions(jobs[:3], label, out, concurrency=1)
    assert (first["labelled"], first["errors"]) == (2, 1)
    second = de.run_predictions(jobs, label, out, concurrency=1, budget_left_usd=0.015)
    # the failed job "2" is retried; only the two successes are skipped
    assert second["skipped_resume"] == 2 and second["stopped_for_budget"]
    rows = de.read_jsonl(out)
    assert [r["job_listing_id"] for r in rows if "error" in r] == ["2", "2"]
    assert len({r["job_listing_id"] for r in rows if "error" not in r}) < 5


# ---- the review queue ------------------------------------------------------------
from job_enricher.eval import decider_review as dr  # noqa: E402


def _rp(jid, cat, lvl, subs, cat_p=0.99):
    return {**_p(jid, cat, lvl, subs), "category_probs": {cat: cat_p}, "level_probs": {lvl: 0.95},
            "subcategory_probs": {(subs or ["none"])[0]: 0.9}, "rubric_version": "r1",
            "rubric_hash": "abc"}


def _review_fixture():
    golden, preds = [], []
    for i in range(30):   # 30 SWE disagreements on the primary subcategory
        golden.append(_g(f"s{i}", "software_engineering", "mid", ["backend"]))
        preds.append(_rp(f"s{i}", "software_engineering", "mid", ["frontend"]))
    for i in range(30):   # 30 business_ops category disagreements
        golden.append(_g(f"b{i}", "business_ops", "mid", ["sales"]))
        preds.append(_rp(f"b{i}", "growth", "mid", [], cat_p=0.6))
    golden.append(_g("ok", "growth", "mid", []))          # agreement: never queued
    preds.append(_rp("ok", "growth", "mid", []))
    golden.append(_g("lowc", "growth", "mid", []))        # agreement but unsure: queued
    preds.append(_rp("lowc", "growth", "mid", [], cat_p=0.7))
    return golden, preds


def test_queue_caps_at_50_spreads_categories_and_skips_agreements_and_reviewed():
    golden, preds = _review_fixture()
    queue = dr.build_queue(golden, preds)
    assert len(queue) == 50
    cats = [e["gold_category"] for e in queue]
    assert cats.count("software_engineering") >= 20 and cats.count("business_ops") >= 20
    assert "ok" not in {e["job_listing_id"] for e in queue}
    assert queue[0]["reasons"][0] == "category"
    reviewed = {("s", e["job_listing_id"]) for e in queue}
    again = dr.build_queue(golden, preds, reviewed=reviewed)
    assert not reviewed & {("s", e["job_listing_id"]) for e in again}


def test_review_page_embeds_job_text_as_inert_data():
    golden, preds = _review_fixture()
    golden[0]["clean_description"] = "</script><script>alert(1)</script> & <b>x</b>"
    html = dr.render_html(dr.build_queue(golden, preds), title="t", run_label="r")
    data = html.split('id="data">', 1)[1].split("</script>", 1)[0]
    assert "<" not in data and json.loads(data)["jobs"]


def test_review_server_saves_and_returns_decisions_and_rejects_bad_ones(tmp_path):
    import threading
    import urllib.error
    import urllib.request

    page = tmp_path / "q.html"
    page.write_text("<html>page</html>")
    decisions = tmp_path / "d.jsonl"
    server = dr.make_server(page, decisions, 0)
    port = server.server_address[1]
    assert server.server_address[0] == "127.0.0.1"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    try:
        assert urllib.request.urlopen(base + "/").read() == b"<html>page</html>"
        body = json.dumps([{"source_id": "s", "job_listing_id": "1", "pick": "decider",
                            "note": "level is senior"}]).encode()
        req = urllib.request.Request(base + "/api/decisions", data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Origin": base})
        assert json.loads(urllib.request.urlopen(req).read()) == {"saved": 1}
        for headers, code in (
            ({"Content-Type": "text/plain"}, 415),
            ({"Content-Type": "application/json", "Origin": "https://evil.example"}, 403),
        ):
            xs = urllib.request.Request(base + "/api/decisions", data=b"[]", method="POST",
                                        headers=headers)
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(xs)
            assert err.value.code == code
        assert json.loads(urllib.request.urlopen(base + "/api/decisions").read())[0]["pick"] == "decider"
        bad = urllib.request.Request(base + "/api/decisions", method="POST",
                                     data=json.dumps([{"pick": "maybe"}]).encode(),
                                     headers={"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(bad)
        assert len(dr.read_decisions(decisions)) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_review_server_keeps_decisions_for_jobs_outside_the_posted_list(tmp_path):
    import threading
    import urllib.request

    page = tmp_path / "q.html"
    page.write_text("<html>page</html>")
    decisions = tmp_path / "d.jsonl"
    dr.write_decisions(decisions, [
        {"source_id": "s", "job_listing_id": "old", "pick": "opus", "note": "earlier queue"},
        {"source_id": "s", "job_listing_id": "1", "pick": "opus", "note": None},
    ])
    server = dr.make_server(page, decisions, 0)
    base = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        body = json.dumps([{"source_id": "s", "job_listing_id": "1", "pick": "decider",
                            "note": "changed my mind"}]).encode()
        req = urllib.request.Request(base + "/api/decisions", data=body, method="POST",
                                     headers={"Content-Type": "application/json"})
        assert json.loads(urllib.request.urlopen(req).read()) == {"saved": 2}
    finally:
        server.shutdown()
        server.server_close()
    picks = {d["job_listing_id"]: d["pick"] for d in dr.read_decisions(decisions)}
    assert picks == {"old": "opus", "1": "decider"}


def test_overfit_guard_catches_quoted_and_punctuated_golden_text():
    golden = [{"title": "Staff Software Engineer, Payments", "company": "Acme"},
              {"title": "Ingénieur Logiciel Senior", "company": "Société Générale"}]
    for text in ("e.g. 'Staff Software Engineer, Payments' is backend",
                 '{"x": "staff software engineer, payments."}'):
        assert de.overfit_guard(text, golden[:1]) == ["title: Staff Software Engineer, Payments"]
    rubric = json.dumps({"x": "Ingénieur Logiciel Senior at Société Générale."}, ensure_ascii=False)
    assert de.overfit_guard(rubric, golden[1:]) == [
        "company: Société Générale", "title: Ingénieur Logiciel Senior"]
    assert de.overfit_guard("an acmes engineer", golden[:1]) == []


def test_apply_turns_picks_into_eval_rows_and_lists_neither(store, tmp_path, capsys):
    golden, preds = _review_fixture()
    queue = dr.build_queue(golden, preds)
    qpath = tmp_path / "q.queue.json"
    qpath.write_text(json.dumps(queue))
    a, b, c = queue[0], queue[1], queue[2]
    dpath = tmp_path / "d.jsonl"
    dr.write_decisions(dpath, [
        {"source_id": "s", "job_listing_id": a["job_listing_id"], "pick": "opus"},
        {"source_id": "s", "job_listing_id": b["job_listing_id"], "pick": "decider", "note": "n"},
        {"source_id": "s", "job_listing_id": c["job_listing_id"], "pick": "neither", "note": "both wrong"},
    ])
    out = tmp_path / "human.jsonl"
    cli._cmd_decider_review_apply(argparse.Namespace(queue=str(qpath), decisions=str(dpath), out=str(out)))
    res = json.loads(capsys.readouterr().out)
    assert res["picks"] == {"opus": 1, "decider": 1, "neither": 1}
    assert res["needs_label"][0]["note"] == "both wrong"
    rows = {r["job_listing_id"]: r for r in de.read_jsonl(out)}
    assert rows[a["job_listing_id"]]["category"] == a["opus"]["category"]
    assert rows[b["job_listing_id"]]["category"] == b["decider"]["category"]
    assert rows[b["job_listing_id"]]["label_source"] == "human_pick"


def test_compare_flags_a_per_slug_regression(tmp_path, capsys):
    base = {"metrics": {"category_accuracy": 0.95}, "per_slug": {"backend": {"f1": 0.8, "support": 10}}}
    new = {"metrics": {"category_accuracy": 0.96}, "per_slug": {"backend": {"f1": 0.6, "support": 10}}}
    (tmp_path / "b.json").write_text(json.dumps(base))
    (tmp_path / "n.json").write_text(json.dumps(new))
    rc = cli._cmd_decider_compare(argparse.Namespace(
        base=str(tmp_path / "b.json"), new=str(tmp_path / "n.json"), min_delta=0.01,
        fail_on_regression=True))
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["regressions"][0]["slug"] == "backend"
