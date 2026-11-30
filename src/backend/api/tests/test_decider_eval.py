"""Tests for the Decider golden-set eval (``api/eval/decider_eval.py`` and
``decider_review.py``). No database, and never the real Perplexity API: ``run``
is driven through ``httpx.MockTransport`` with the Decider responses recorded on
2026-11-27 (``fixtures/decider/``).
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import httpx
import pytest

from api.config import settings
from api.eval import decider_eval as de
from api.eval import decider_review as dr
from api.services.decider.labels import RUBRIC_PATH, DeciderAuthError, DeciderError, Rubric
from api.services.enrichment_writer import CATEGORY_SLUGS, LEVEL_SLUGS

FIXTURES = Path(__file__).parent / "fixtures" / "decider"
KEY = "pplx-test-key-never-logged"


def _fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.json").read_text())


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


# --- the committed data -------------------------------------------------------------
def test_committed_golden_set_is_well_formed():
    golden = de.read_jsonl(de.GOLDEN_PATH)
    assert len(golden) >= 500
    assert {g["split"] for g in golden} == {"tune", "holdout"}
    assert len({de.key(g) for g in golden}) == len(golden)
    for g in golden:
        assert g["gold"]["category"] in CATEGORY_SLUGS
        assert g["gold"]["level"] in LEVEL_SLUGS
    seed = de.human_seed_jobs()
    assert len(seed) == 57
    assert all(r["category"] in CATEGORY_SLUGS and r["level"] in LEVEL_SLUGS for r in seed)


def test_committed_rubric_is_under_its_word_caps_and_quotes_no_golden_text():
    rubric = Rubric.load()
    assert de.over_word_caps(rubric) == {}
    golden = de.read_jsonl(de.GOLDEN_PATH) + de.human_seed_jobs()
    assert de.overfit_guard(json.dumps(rubric.raw, ensure_ascii=False), golden) == []


def test_the_baseline_is_the_rubric_in_prod():
    """The committed baseline was scored on r4, the rubric the task ships."""
    preds_rubric = Rubric.load()
    assert f"{preds_rubric.version}.{preds_rubric.content_hash()}" == "r4.7b443f0f8b"
    base = json.loads((de.DECIDER_DIR / "baseline" / "summary-tune.json").read_text())
    assert base["split"] == "tune" and base["all_thresholds_pass"] is True


# --- scoring ------------------------------------------------------------------------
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


def test_human_seed_scores_category_and_level_against_the_bars():
    seed = [{"source_id": "s", "job_listing_id": "1", "category": "growth", "level": "new_grad"},
            {"source_id": "s", "job_listing_id": "2", "category": "growth", "level": "mid"}]
    preds = [_p("1", "growth", "entry", []), _p("2", "business_ops", "mid", [])]
    res = de.score_human_seed(seed, preds)
    assert (res["n"], res["category_correct"], res["level_correct_filter_consistent"]) == (2, 1, 2)
    assert res["level_correct_exact"] == 1
    assert res["pass_category"] is False
    assert res["misses"] == [{"title": None, "gold": ["growth", "mid"],
                              "decider": ["business_ops", "mid"]}]


def test_compare_flags_a_per_slug_regression(tmp_path, capsys):
    base = {"metrics": {"category_accuracy": 0.95}, "per_slug": {"backend": {"f1": 0.8, "support": 10}}}
    new = {"metrics": {"category_accuracy": 0.96}, "per_slug": {"backend": {"f1": 0.6, "support": 10}}}
    (tmp_path / "b.json").write_text(json.dumps(base))
    (tmp_path / "n.json").write_text(json.dumps(new))
    rc = de.main(["compare", "--base", str(tmp_path / "b.json"), "--new", str(tmp_path / "n.json"),
                  "--fail-on-regression"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 1 and out["regressions"][0]["slug"] == "backend"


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


def test_overfit_guard_reads_a_common_word_company_as_a_word_not_a_name():
    """The golden set has a company named Factory, and the hardware sub-rubric says
    "Factory and process engineering ... factory automation". The word is not a
    quote; the name mid-sentence is. Real titles and distinctive company names
    are still caught in any case."""
    golden = [{"title": "Strategic Finance Lead", "company": "factory"},
              {"title": "Account Executive", "company": "stripe"}]
    assert "factory" in de.COMMON_WORD_COMPANIES
    assert "stripe" not in de.COMMON_WORD_COMPANIES
    for word in ("manufacturing and factory automation",
                 '{"manufacturing_process": "Factory and process engineering."}',
                 "Fabs included. Factory floors too."):
        assert de.overfit_guard(word, golden) == [], word
    for name in ("roles at Factory, the AI lab", "Stripe, Factory or Ramp"):
        assert de.overfit_guard(name, golden[:1]) == ["company: factory"], name
    assert de.overfit_guard("e.g. a strategic finance lead", golden) == [
        "title: Strategic Finance Lead"]
    assert de.overfit_guard("payments at stripe", golden) == ["company: stripe"]
    assert de.overfit_guard("payments at Stripe", golden) == ["company: stripe"]


# --- running ------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_run_predictions_resumes_records_errors_and_stops_at_the_budget(tmp_path):
    out = tmp_path / "pred.jsonl"
    jobs = [{"source_id": "s", "job_listing_id": str(i)} for i in range(6)]

    async def label(job):
        if job["job_listing_id"] == "2":
            raise DeciderError("boom")
        return {"category": "growth", "cost_usd": 0.01}

    first = await de.run_predictions(jobs[:3], label, out, concurrency=1)
    assert (first["labelled"], first["errors"]) == (2, 1)
    second = await de.run_predictions(jobs, label, out, concurrency=1, budget_left_usd=0.015)
    # the failed job "2" is retried; only the two successes are skipped
    assert second["skipped_resume"] == 2 and second["stopped_for_budget"]
    rows = de.read_jsonl(out)
    assert [r["job_listing_id"] for r in rows if "error" in r] == ["2", "2"]
    assert len({r["job_listing_id"] for r in rows if "error" not in r}) < 5


@pytest.mark.asyncio
async def test_run_predictions_stops_scheduling_at_a_rejected_key(tmp_path):
    calls = []

    async def label(job):
        calls.append(job["job_listing_id"])
        raise DeciderAuthError("Decider rejected the API key (HTTP 401)")

    jobs = [{"source_id": "s", "job_listing_id": str(i)} for i in range(5)]
    res = await de.run_predictions(jobs, label, tmp_path / "p.jsonl", concurrency=1)
    assert res["stopped_for_auth"] is True
    assert calls == ["0"]


def _golden_file(tmp_path: Path) -> Path:
    rows = [
        {"source_id": "greenhouse_api", "job_listing_id": "1", "title": "Senior Backend Engineer",
         "company": "Zyxwave Robotics", "raw_location": "Remote",
         "clean_description": "Build APIs.", "split": "tune",
         "gold": {"category": "software_engineering", "level": "senior",
                  "subcategories": ["backend"], "fits_no_category": False, "why": "w"},
         "prod": {"category": None, "level": None, "subcategories": None}},
        {"source_id": "greenhouse_api", "job_listing_id": "2", "title": "Senior Account Executive",
         "company": "Zyxwave Robotics", "raw_location": "NYC", "clean_description": "",
         "split": "tune",
         "gold": {"category": "business_ops", "level": "senior", "subcategories": ["sales"],
                  "fits_no_category": False, "why": "w"},
         "prod": {"category": None, "level": None, "subcategories": None}},
    ]
    path = tmp_path / "golden.jsonl"
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


class _FakeDecider:
    """MockTransport handler: the recorded response for the job title it carries."""

    def __init__(self, status: int = 200):
        self.requests: list[httpx.Request] = []
        self.status = status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "nope"}})
        title = json.loads(request.content)["state"]["title"]
        name = {"Senior Backend Engineer": "one_call_backend",
                "Senior Account Executive": "one_call_sales"}[title]
        return httpx.Response(200, json=_fixture(name))


@pytest.fixture
def fake_decider(monkeypatch):
    fake = _FakeDecider()
    monkeypatch.setattr(settings, "perplexity_api_key", KEY)
    monkeypatch.setattr(
        de, "_http_client",
        lambda: httpx.AsyncClient(transport=httpx.MockTransport(lambda req: fake(req))),
    )
    return fake


def _run_argv(tmp_path: Path, *extra: str) -> list[str]:
    seed = tmp_path / "seed.jsonl"
    seed.write_text("")
    return ["run", "--golden", str(_golden_file(tmp_path)), "--seed", str(seed),
            "--split", "tune", "--out", str(tmp_path / "pred.jsonl"), "--allow-quotes", *extra]


def test_run_labels_with_the_tasks_code_and_records_what_scoring_needs(
    tmp_path, fake_decider, capsys
):
    assert de.main(_run_argv(tmp_path)) == 0
    assert len(fake_decider.requests) == 2
    printed = capsys.readouterr()
    assert KEY not in printed.out + printed.err

    preds = {p["job_listing_id"]: p for p in de.read_jsonl(tmp_path / "pred.jsonl")}
    backend = preds["1"]
    recorded = _fixture("one_call_backend")["answers"]
    assert backend["category"] == "software_engineering" and backend["level"] == "senior"
    assert backend["subcategories"][0] == "backend"
    # The API's own confidence, not the top probability — the conf>=0.9 metric reads it.
    assert backend["category_confidence"] == recorded["category"]["confidence"]
    assert backend["category_confidence"] != backend["category_probs"]["software_engineering"]
    assert set(backend["sub_answers"]) == {"software_engineering", "hardware_engineer",
                                           "business_ops", "growth"}
    prod_rubric = Rubric.load()
    assert backend["rubric_version"] == prod_rubric.version
    assert backend["rubric_hash"] == prod_rubric.content_hash()
    assert backend["model"] == "pplx-decider-v1.3" and backend["cost_usd"] > 0
    # A slug the backend does not ship yet is still scored as Decider answered it.
    assert preds["2"]["category"] == "business_ops" and preds["2"]["subcategories"]
    title_only = json.loads(fake_decider.requests[1].content)["state"]["description"]
    assert "no description captured" in title_only

    summary_path = tmp_path / "summary.json"
    assert de.main(["score", "--golden", str(tmp_path / "golden.jsonl"), "--split", "tune",
                    "--pred", str(tmp_path / "pred.jsonl"), "--summary", str(summary_path)]) == 0
    summary = json.loads(summary_path.read_text())
    assert summary["n_scored"] == 2 and summary["metrics"]["category_accuracy"] == 1.0

    # A rerun resumes: nothing left to label, no new call.
    assert de.main(_run_argv(tmp_path)) == 0
    assert len(fake_decider.requests) == 2


def test_run_stops_with_exit_2_when_the_key_is_rejected(tmp_path, fake_decider, capsys):
    fake_decider.status = 401
    assert de.main(_run_argv(tmp_path, "--concurrency", "1")) == 2
    assert len(fake_decider.requests) == 1
    assert "rejected the API key" in capsys.readouterr().err


def test_run_refuses_without_a_key(tmp_path, fake_decider, monkeypatch, capsys):
    monkeypatch.setattr(settings, "perplexity_api_key", None)
    assert de.main(_run_argv(tmp_path)) == 2
    assert fake_decider.requests == []
    assert "PERPLEXITY_API_KEY" in capsys.readouterr().err


@pytest.mark.parametrize("where", ["shared", "software_engineering"])
def test_run_refuses_a_rubric_over_its_word_cap_even_with_allow_quotes(
    tmp_path, fake_decider, capsys, where
):
    raw = json.loads(RUBRIC_PATH.read_text())
    q = raw["shared"]["level"] if where == "shared" else raw["subcategories"][where]
    q["instructions"] = (q.get("instructions") or "") + " word" * 650
    rubric = tmp_path / "rubric.json"
    rubric.write_text(json.dumps(raw))
    assert de.main(_run_argv(tmp_path, "--rubric", str(rubric))) == 2
    assert "word cap" in capsys.readouterr().err
    assert fake_decider.requests == [] and not (tmp_path / "pred.jsonl").exists()


def test_run_refuses_a_rubric_naming_a_golden_company_unless_allowed(
    tmp_path, fake_decider, capsys
):
    raw = json.loads(RUBRIC_PATH.read_text())
    # Into the shortest sub-rubric, so the word caps never fire first.
    raw["subcategories"]["growth"]["instructions"] += " Roles like those at Zyxwave Robotics."
    rubric = tmp_path / "rubric.json"
    rubric.write_text(json.dumps(raw))
    argv = [a for a in _run_argv(tmp_path, "--rubric", str(rubric)) if a != "--allow-quotes"]
    assert de.main(argv) == 2
    assert "company: Zyxwave Robotics" in capsys.readouterr().err
    assert fake_decider.requests == []

    assert de.main(argv + ["--allow-quotes", "--limit", "1"]) == 0
    assert len(fake_decider.requests) == 1


# --- the review queue ---------------------------------------------------------------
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


def test_apply_turns_picks_into_eval_rows_and_lists_neither(tmp_path, capsys):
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
    assert de.main(["review-apply", "--queue", str(qpath), "--decisions", str(dpath),
                    "--out", str(out)]) == 0
    res = json.loads(capsys.readouterr().out)
    assert res["picks"] == {"opus": 1, "decider": 1, "neither": 1}
    assert res["needs_label"][0]["note"] == "both wrong"
    rows = {r["job_listing_id"]: r for r in de.read_jsonl(out)}
    assert rows[a["job_listing_id"]]["category"] == a["opus"]["category"]
    assert rows[b["job_listing_id"]]["category"] == b["decider"]["category"]
    assert rows[b["job_listing_id"]]["label_source"] == "human_pick"
