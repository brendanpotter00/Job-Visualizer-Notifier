import subprocess
import sys
from types import SimpleNamespace

import pytest

from dev.local import check, cli, postgres, template
from dev.local.check import Command, Plan, Result, Rules, Run, count_tests, exit_code, plan, reason, section_results
from dev.local.checkout import REPO
from dev.local.e2e import SECTIONS
from e2e.write_summary import NOT_REACHED

RULES = Rules(
    everything=["shared/**"],
    nothing=["**/*.md"],
    checks={"web": ["web/**"], "api": ["api/**"], "billing": ["api/billing.py", "web/pay/**"]},
    cannot=[{"what": "the real host", "how": "a deployment", "files": ["api/**", "host.json"]}],
)


def test_a_file_picks_every_list_it_is_in():
    assert plan(["web/pay/card.ts"], RULES).checks == ["web", "billing"]
    assert plan(["api/jobs.py"], RULES) == Plan(["api"], [], [("the real host", "a deployment")])


def test_a_shared_file_and_all_pick_everything():
    assert plan(["shared/db.py"], RULES).checks == ["web", "api", "billing"]
    assert plan([], RULES, everything=True).checks == ["web", "api", "billing"]


def test_words_need_nothing():
    assert plan(["web/README.md", "shared/README.md"], RULES) == Plan([])


def test_a_file_named_in_full_counts_although_it_is_words():
    rules = Rules([], ["**/*.md"], {"web": ["web/**"], "api": ["web/queries.md"]}, [])
    assert plan(["web/queries.md"], rules).checks == ["web", "api"]
    assert plan(["web/other.md"], rules).checks == []


@pytest.mark.parametrize(
    ("file", "suites"),
    [
        ("src/frontend/public/logos/icons/stripe.png", {"frontend", "backend"}),
        (".claude/skills/scraper-health-watch/SKILL.md", {"backend"}),
        (".claude/skills/run/SKILL.md", set()),
        ("src/backend/api/tests/fixtures/subcategory_filter_oracle.json", {"frontend", "backend"}),
        ("src/frontend/src/config/companies.ts", {"frontend", "local"}),
        (".github/workflows/ci.yml", {"scripts"}),
    ],
)
def test_a_file_picks_every_suite_that_reads_it(file, suites):
    assert set(plan([file], Rules.read()).checks) - set(SECTIONS) == suites


@pytest.mark.parametrize(
    ("file", "sections"),
    [
        ("e2e/live-view/standin.ts", {"live-view", "pages"}),
        ("e2e/company-name-search/recorded/20260905T021303Z.json", {"company-name-search", "pages"}),
        (
            "src/backend/api/data/company_categories.json",
            {"company-categories", "email-digest", "onboarding", "pages"},
        ),
        ("src/backend/api/services/enrichment_writer.py", {"subcategories", "pages"}),
        ("src/backend/api/services/companies_seed.py", {"company-categories", "email-digest", "pages"}),
        ("src/backend/api/tests/fixtures/captures/klarna_rsc_flight.html", {"add-companies", "pages"}),
        ("src/frontend/src/features/userCompanies/userCompaniesApi.ts", {"add-companies", "live-view", "pages"}),
        ("src/frontend/stripAnalytics.ts", set(SECTIONS)),
    ],
)
def test_a_file_picks_every_section_that_reads_it(file, sections):
    assert set(plan([file], Rules.read()).checks) & set(SECTIONS) == sections


@pytest.mark.parametrize(
    ("checks", "times"), [(["frontend"], 1), (["frontend", "scripts"], 1), (["frontend", "backend"], 0)]
)
def test_what_the_backend_tests_cover_does_not_run_beside_them(monkeypatch, tmp_path, checks, times):
    started = []
    monkeypatch.setattr(postgres, "start", lambda: None)
    monkeypatch.setattr(postgres, "exists", lambda _: True)
    monkeypatch.setattr(Run, "_suite", lambda _, suite: started.append(suite.name) or [])
    (tmp_path / "check").mkdir()
    checkout = SimpleNamespace(run_dir=tmp_path, tests_database="x")
    Run(checkout, None, [], Plan(checks), RULES)._run_checks()
    assert started.count("nothing local is shipped") == times


def test_without_a_base_everything_that_cannot_be_checked_is_listed(monkeypatch, capsys):
    monkeypatch.setattr(template, "merge_base", lambda: None)
    monkeypatch.setattr(Rules, "read", lambda: RULES)
    assert check.main(None, SimpleNamespace(all=False, list=True)) == 0
    printed = capsys.readouterr().out
    assert "web, api, billing" in printed
    assert "the real host (a deployment)" in printed


@pytest.mark.parametrize("text", ["nothing = [", "unknown = 1", None])
def test_unreadable_lists_are_a_run_that_did_not_happen(monkeypatch, tmp_path, capsys, text):
    monkeypatch.setattr(check, "REPO", tmp_path)
    if text is not None:
        (tmp_path / "dev/local").mkdir(parents=True)
        (tmp_path / "dev/local/checks.toml").write_text(text)
    assert cli.main(["check", "--list"]) == 2
    assert "checks.toml cannot be read" in capsys.readouterr().err


@pytest.mark.parametrize("suite", ["backend", "scripts", "local"])
def test_without_docker_what_needs_a_database_did_not_run(monkeypatch, tmp_path, suite):
    def no_docker():
        raise postgres.Failure("no Docker")

    monkeypatch.setattr(postgres, "start", no_docker)
    checkout = SimpleNamespace(run_dir=tmp_path, tests_database="x")
    results = Run(checkout, None, [], Plan([suite]), RULES)._run_checks()
    assert [(r.name, r.status, r.text) for r in results] == [(suite, "not checked", "no Docker")]
    assert exit_code(results) == 2


def test_a_file_in_no_list_is_named():
    assert plan(["web/a.ts", "new/thing.py"], RULES).unmatched == ["new/thing.py"]
    # Known to be out of reach, which is something else than unknown.
    assert plan(["host.json"], RULES) == Plan([], [], [("the real host", "a deployment")])


@pytest.mark.parametrize(
    ("results", "code"),
    [
        ([], 0),
        ([Result("a", "passed", ""), Result("b", "not checked", "costs money")], 0),
        ([Result("a", "passed", ""), Result("b", "not checked", "no Docker", missed=True)], 2),
        ([Result("a", "failed", ""), Result("b", "not checked", "no Docker", missed=True)], 1),
    ],
)
def test_exit_codes(results, code):
    assert exit_code(results) == code


@pytest.mark.parametrize(
    ("output", "counts"),
    [
        ("4584 passed, 1 skipped, 367 warnings in 81.90s (0:01:21)", {"passed": 4584, "skipped": 1}),
        ("====== 962 passed, 12 deselected in 42.04s ======", {"passed": 962}),
        ("1 failed, 3 passed in 2.50s", {"failed": 1, "passed": 3}),
        (" Test Files  9 passed (9)\n      Tests  170 passed | 4 skipped (174)", {"passed": 170, "skipped": 4}),
        ("no tests ran in 0.01s", {}),
        ("", {}),
    ],
)
def test_counting_tests(output, counts):
    found = count_tests(output)
    assert {word: found[word] for word in ("failed", "passed", "skipped") if word in found} == counts


def summary(*cases, notes=(), missed=(), code=0):
    """``cases`` are (status, detail)."""
    counts = {name: sum(status == name.upper() for status, _ in cases) for name in ("pass", "fail", "blocked")}
    return {
        "counts": counts,
        "exitCode": code,
        "notes": list(notes),
        "missed": list(missed),
        "cases": [{"name": f"api::case{n}", "status": s, "detail": d} for n, (s, d) in enumerate(cases)],
    }


def test_cases_left_over_after_an_early_stop_are_one_line():
    found = section_results(
        "pages", 1, summary(("FAIL", ""), ("BLOCKED", NOT_REACHED), ("BLOCKED", NOT_REACHED), ("BLOCKED", "board is down")),
        "log", 5, "",
    )  # fmt: skip
    assert [(r.name, r.status, r.text) for r in found] == [
        ("pages", "failed", "1 of 4 cases failed"),
        ("pages: 2 more cases", "not checked", NOT_REACHED),
        ("pages: case3", "not checked", "board is down"),
    ]


def test_a_section_with_skipped_cases_did_not_check_them():
    found = section_results("adding", 0, summary(("PASS", ""), ("BLOCKED", "board is down")), "log", 5, "")
    assert [(r.name, r.status, r.text) for r in found] == [
        ("adding", "passed", "1 cases"),
        ("adding: case1", "not checked", "board is down"),
    ]
    assert exit_code(found) == 0


@pytest.mark.parametrize(
    ("code", "result", "status", "missed"),
    [
        (1, summary(("FAIL", "")), "failed", False),
        # It broke before the first case.
        (1, None, "failed", False),
        # Green, and nothing ran.
        (0, summary(("BLOCKED", "")), "failed", False),
        (0, None, "not checked", True),
        (2, None, "not checked", True),
    ],
)
def test_a_section_never_passes_without_a_passed_case(code, result, status, missed):
    first = section_results("s", code, result, "log", 5, "why")[0]
    assert (first.status, first.missed) == (status, missed)


@pytest.mark.parametrize(
    ("result", "text"),
    [
        (summary(("FAIL", ""), ("PASS", "")), "1 of 2 cases failed"),
        (summary(("PASS", "")), "it broke outside its cases: why"),
        (None, "it broke before its first case: why"),
    ],
)
def test_a_failed_section_says_what_failed(result, text):
    assert section_results("s", 1, result, "log", 5, "why")[0].text == text


def test_an_incomplete_section_keeps_its_cases_and_is_not_a_yes():
    found = section_results("pages", 2, summary(("PASS", ""), missed=["real rows"]), "log", 5, "")
    assert [(r.status, r.text, r.missed) for r in found] == [
        ("passed", "1 cases", False),
        ("not checked", "real rows", True),
    ]
    assert exit_code(found) == 2
    # It stopped between its cases, so the ones that passed are not the whole answer.
    stopped = section_results("pages", 2, summary(("PASS", ""), missed=["real rows"], code=2), "log", 5, "why")
    assert [(r.status, r.text, r.missed) for r in stopped] == [("not checked", "why", True)]


def test_the_reason_is_the_last_error():
    failed = "FAILED prepare failed:\n  File x\nsqlalchemy.exc.IntegrityError: row 7\n[SQL: ALTER]\nResult and logs: /x\n"
    assert reason(failed) == "sqlalchemy.exc.IntegrityError: row 7"
    assert reason("billing: $0\nerror: no Docker\n") == "no Docker"
    assert reason("  FAIL  3 raised KeyError: 'x'\n\nRESULT: FAIL (9 checks, 0 failed)\n") == "FAIL  3 raised KeyError: 'x'"
    assert reason("one\ntwo\nResult and logs: /x\n") == "two"
    assert reason("") == "it said nothing"


def in_pytest(tmp_path, code):
    """The results of a suite with this one test file, through the real pytest."""
    (tmp_path / "test_it.py").write_text(code)
    (tmp_path / "check").mkdir()
    run = Run(SimpleNamespace(run_dir=tmp_path), None, [], Plan([]), RULES)
    command = [sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider", str(tmp_path / "test_it.py")]
    return run._suite(Command("it", [command], {"PYTHONPATH": str(REPO)}, tmp_path))


def test_skipped_tests_of_a_suite_are_not_checked(tmp_path):
    results = in_pytest(
        tmp_path,
        "import pytest\n"
        "def test_a(): pass\n"
        "@pytest.mark.skipif(True, reason='needs: node')\n"
        "def test_b(): pass\n"
        "def test_c(): pytest.skip('no browser')\n"
        "def test_d(): pytest.skip('no browser')\n",
    )
    assert (results[0].name, results[0].status) == ("it", "passed")
    (skipped,) = results[1:]
    assert (skipped.name, skipped.status) == ("it: 3 skipped", "not checked")
    assert sorted(skipped.text.split("; ")) == ["needs: node", "no browser"]
    assert exit_code(results) == 0


def test_a_suite_that_dies_by_a_signal_failed(tmp_path):
    results = in_pytest(tmp_path, "import os\ndef test_a(): os.kill(os.getpid(), 9)\n")
    assert [result.status for result in results] == ["failed"]


def test_what_a_green_check_says_comes_first_in_the_list(tmp_path, capsys):
    """Through pytest, which hides the output of a test that passes."""
    results = in_pytest(
        tmp_path, "from dev.local.check import look_at\ndef test(): look_at('12 jobs\\n  move')\n"
    )

    assert [(r.status, r.text) for r in results] == [("look at", "12 jobs move"), ("passed", "1 passed")]
    assert exit_code(results) == 0
    capsys.readouterr()
    check._print_results(results, [], 5)
    printed = capsys.readouterr().out
    assert printed.index("LOOK AT\n- it: 12 jobs move") < printed.index("PASSED\n")
    check._print_results(results[1:], [], 5)
    assert "LOOK AT" not in capsys.readouterr().out


def tracked():
    return subprocess.run(
        ["git", "-C", REPO, "ls-files"], capture_output=True, text=True, check=True
    ).stdout.splitlines()


def test_the_real_lists_match_files_and_name_checks_that_exist():
    rules, files = Rules.read(), tracked()
    suites = {"frontend", "backend", "scripts", "local"}
    assert set(rules.checks) == suites | set(SECTIONS)
    assert set(check.SECTIONS) | set(check.PAID) == set(SECTIONS)
    patterns = [*rules.everything, *rules.nothing, *(p for entry in rules.cannot for p in entry["files"])]
    patterns += [pattern for listed in rules.checks.values() for pattern in listed]
    assert [pattern for pattern in patterns if not any(check._in(file, [pattern]) for file in files)] == []


def test_every_file_of_the_app_is_in_a_list():
    apps = ("src/", "scripts/", "api/", "e2e/", "dev/")
    assert plan([file for file in tracked() if file.startswith(apps)], Rules.read()).unmatched == []


def test_billing_wants_a_sandbox_key_from_the_shell(monkeypatch):
    monkeypatch.setattr(check.shutil, "which", lambda _: "/bin/stripe")
    for key, allowed in (("", False), ("sk_live_x", False), ("sk_test_x", True)):
        monkeypatch.setenv("STRIPE_SECRET_KEY", key)
        assert (check._billing_problem() is None) is allowed
