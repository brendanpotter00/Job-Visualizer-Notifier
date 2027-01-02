import subprocess
import sys
from types import SimpleNamespace

import pytest

from dev.local import check
from dev.local.check import Command, Plan, Result, Rules, Run, count_tests, exit_code, plan, reason, section_results
from dev.local.checkout import REPO
from dev.local.e2e import SECTIONS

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


def summary(*cases, notes=()):
    """``cases`` are (status, detail)."""
    counts = {name: sum(status == name.upper() for status, _ in cases) for name in ("pass", "fail", "blocked")}
    return {
        "counts": counts,
        "notes": list(notes),
        "cases": [{"name": f"api::case{n}", "status": s, "detail": d} for n, (s, d) in enumerate(cases)],
    }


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


def test_the_reason_is_the_last_error():
    failed = "FAILED prepare failed:\n  File x\nsqlalchemy.exc.IntegrityError: row 7\n[SQL: ALTER]\nResult and logs: /x\n"
    assert reason(failed) == "sqlalchemy.exc.IntegrityError: row 7"
    assert reason("billing: $0\nerror: no Docker\n") == "no Docker"
    assert reason("one\ntwo\n") == "two"
    assert reason("") == "it said nothing"


def test_what_a_green_check_says_comes_first_in_the_list(tmp_path, capsys):
    """Through pytest, which hides the output of a test that passes."""
    test = tmp_path / "test_rule.py"
    test.write_text("from dev.local.check import look_at\ndef test(): look_at('12 jobs\\n  move')\n")
    (tmp_path / "check").mkdir()
    run = Run(SimpleNamespace(run_dir=tmp_path), None, [], Plan([]), RULES)
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(test)]
    results = run._suite(Command("rules", [command], {"PYTHONPATH": str(REPO)}, tmp_path))

    assert [(r.status, r.text) for r in results] == [("look at", "12 jobs move"), ("passed", "1 passed")]
    assert exit_code(results) == 0
    capsys.readouterr()
    check._print_results(results, [], 5)
    printed = capsys.readouterr().out
    assert printed.index("LOOK AT\n- rules: 12 jobs move") < printed.index("PASSED\n")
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
