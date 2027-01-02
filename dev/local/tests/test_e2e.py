import json

import pytest

from dev.local import e2e, install, postgres, sample, template
from dev.local.checkout import Checkout
from dev.local.e2e import SECTIONS, Options, Run
from e2e.write_summary import NOT_REACHED, write

KILLED = "kill -9 $$"


def program(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return str(path)


@pytest.fixture
def run(tmp_path, monkeypatch):
    """A section without its servers and database, and with programs of our own as its tests."""

    def make(name, *, api="exit 0", ui="exit 0"):
        monkeypatch.setattr(e2e, "REPO", tmp_path)
        monkeypatch.setattr(e2e, "port_is_free", lambda _: True)
        monkeypatch.setattr(install, "node", lambda: tmp_path)
        monkeypatch.setattr(install, "ensure_playwright", lambda: None)
        monkeypatch.setattr(postgres, "start", lambda: None)
        for stack in ("_environment", "_start_servers"):
            monkeypatch.setattr(Run, stack, lambda _: {})
        monkeypatch.setattr(Run, "_checked", lambda *_: "")
        for step in ("copy_for", "prepare"):
            monkeypatch.setattr(template, step, lambda *_, **__: None)
        monkeypatch.setattr(template, "main_commit", lambda: "main")
        code = tmp_path / "e2e" / name
        (code / "api").mkdir(parents=True)
        (code / "playwright.config.ts").touch()
        program(tmp_path / "e2e/node_modules/.bin/playwright", ui)
        made = Run(Checkout(tmp_path, 0), SECTIONS[name], Options(artifacts=tmp_path / "out"))
        made._python = program(tmp_path / "python", api)
        return made

    return make


def report(folder, *statuses):
    """What Playwright leaves behind."""
    folder.mkdir(parents=True, exist_ok=True)
    specs = [{"title": f"case {n}", "tests": [{"status": s}]} for n, s in enumerate(statuses)]
    file = folder / "playwright-report.json"
    file.write_text(json.dumps({"suites": [{"title": "", "specs": specs}]}))


@pytest.mark.parametrize(
    ("api", "ui", "code"),
    [("exit 0", "exit 0", 0), (KILLED, "exit 0", 1), ("exit 0", KILLED, 1), ("exit 4", "exit 0", 1)],
)
def test_a_half_that_dies_is_a_failed_run(run, tmp_path, api, ui, code):
    report(tmp_path / "out/ui", "expected")
    assert run("onboarding", api=api, ui=ui).run() == code


@pytest.mark.parametrize(("ui", "code"), [("exit 0", 2), ("exit 1", 1)])
def test_pages_without_the_public_jobs_is_incomplete(run, tmp_path, monkeypatch, ui, code):
    def ensure(kind, **_):
        if kind == "public":
            raise postgres.Failure("no internet")

    monkeypatch.setattr(sample, "ensure", ensure)
    report(tmp_path / "out/ui", "expected")
    assert run("pages", ui=ui).run() == code
    (missed,) = json.loads((tmp_path / "out/summary.json").read_text())["missed"]
    assert "./local up --refresh" in missed
    assert "GREEN" not in (tmp_path / "out/summary.md").read_text()


def written(folder, exit_code=0):
    """The exit code, the counts and the last line of a summary."""
    code = write(
        folder, section="s", seconds=1, exit_code=exit_code, fast=False, interrupted=False,
        blocked=[], notes=[], missed=[],
    )  # fmt: skip
    counts = json.loads((folder / "summary.json").read_text())["counts"]
    return code, counts, (folder / "summary.md").read_text().splitlines()[-1]


def test_a_run_without_a_case_did_not_pass(tmp_path):
    code, _, verdict = written(tmp_path)
    assert code == 1
    assert verdict.startswith("**RED**")


def test_a_skipped_case_is_told_apart_from_one_that_was_never_reached(tmp_path):
    (tmp_path / "ui").mkdir()
    tests = [
        {"status": "unexpected", "results": [{"status": "failed"}]},
        {"status": "skipped", "results": [{"status": "skipped"}]},
        {"status": "skipped", "results": [{"status": "interrupted"}]},
        {"status": "skipped", "results": []},
    ]
    specs = [{"title": str(n), "tests": [test]} for n, test in enumerate(tests)]
    (tmp_path / "ui/playwright-report.json").write_text(json.dumps({"suites": [{"title": "", "specs": specs}]}))
    written(tmp_path, exit_code=1)
    cases = json.loads((tmp_path / "summary.json").read_text())["cases"]
    assert [(case["status"], case["detail"]) for case in cases] == [
        ("FAIL", ""), ("BLOCKED", ""), ("BLOCKED", NOT_REACHED), ("BLOCKED", NOT_REACHED),
    ]  # fmt: skip


def test_the_paid_live_view_is_read_from_its_own_folder(tmp_path):
    report(tmp_path / "ui-live", "expected")
    assert written(tmp_path) == (0, {"pass": 1, "fail": 0, "blocked": 0}, "**GREEN**")


def test_the_name_search_is_read_from_its_own_report(tmp_path):
    def verdicts(*names):
        cases = [
            {"key": f"c{n}", "verdict": v, "known_limitation": None, "actual": "a", "attempts": [{"seconds": 1.5}]}
            for n, v in enumerate(names)
        ]
        (tmp_path / "results.json").write_text(json.dumps({"cases": cases}))

    verdicts("PASS", "PASS")
    assert written(tmp_path) == (0, {"pass": 2, "fail": 0, "blocked": 0}, "**GREEN**")
    verdicts("PASS", "KNOWN", "SKIP")
    code, counts, verdict = written(tmp_path)
    assert (code, counts) == (0, {"pass": 1, "fail": 0, "blocked": 2})
    assert verdict.startswith("**BLOCKED**")
    verdicts("PASS", "FLAKY", "ERROR", "FAIL", "PASS?")
    code, counts, verdict = written(tmp_path, exit_code=1)
    assert (code, counts) == (1, {"pass": 1, "fail": 4, "blocked": 0})
    assert verdict.startswith("**RED**")
