"""``./local check``: does this branch still work? What to run before a push.

It picks the checks from the changed files (``checks.toml``), runs them side by side
and ends with three lists: PASSED, FAILED and NOT CHECKED. The last one is the point.
It holds everything that was not proved, so that a green answer is never read as more
than it says. A check can add a fourth, LOOK AT, which comes first.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from e2e.write_summary import NOT_REACHED

from . import e2e, environment, install, postgres, template
from .checkout import REPO, Checkout, Registry

PASSED, FAILED, NOT_RUN = 0, 1, 2
Status = Literal["look at", "passed", "failed", "not checked"]
# Where a check writes what a person should see although nothing failed: see look_at.
_NOTES = "CHECK_NOTES"

# Longest first: two run at a time, so a long one at the end would run alone.
SECTIONS = (
    "add-companies", "live-view", "onboarding", "subcategories", "board-fetch",
    "pages", "company-categories", "email-digest", "billing",
)  # fmt: skip
# Costs money on every run, so never from here.
PAID = {"company-name-search": "about $0.27 of real searches: e2e/run.sh company-name-search"}
_TIMEOUT_SECONDS = 15 * 60
_STOP_SECONDS = 20


@dataclass(frozen=True)
class Rules:
    everything: list[str]
    nothing: list[str]
    checks: dict[str, list[str]]
    cannot: list[dict[str, Any]]

    @classmethod
    def read(cls) -> Rules:
        file = REPO / "dev" / "local" / "checks.toml"
        try:
            return cls(**tomllib.loads(file.read_text()))
        except (OSError, TypeError, ValueError) as error:
            raise postgres.Failure(f"{file} cannot be read: {error}") from None


@dataclass
class Plan:
    """``checks`` are names from ``checks.toml``."""

    checks: list[str]
    # File -> nothing: changed, and in no list.
    unmatched: list[str] = field(default_factory=list)
    cannot: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class Result:
    name: str
    status: Status
    # Why, or how much was run.
    text: str
    log: str | None = None
    seconds: int = 0
    # Should have run and could not: the answer is then not a yes.
    missed: bool = False


@dataclass(frozen=True)
class Command:
    name: str
    steps: Sequence[Sequence[str]]
    env: Mapping[str, str]
    cwd: Path
    # A suite that ran no test proves nothing, even with exit code 0.
    has_tests: bool = True


def look_at(text: str) -> None:
    """For the code of a check: put a line at the top of the final list, above PASSED.

    For a result that is not wrong by itself and still needs a person, such as how many
    jobs a changed rule moves. It does not change the exit code. Works from inside
    pytest, which hides what a passing test prints. Outside ``check`` it only prints.
    """
    line = " ".join(text.split())
    print(line)
    if file := os.environ.get(_NOTES):
        with open(file, "a") as notes:
            notes.write(line + "\n")


def plan(files: Iterable[str], rules: Rules, *, everything: bool = False) -> Plan:
    # A file that a check names in full is read by it, whatever ``nothing`` says.
    named = {pattern for patterns in rules.checks.values() for pattern in patterns}
    files = [file for file in files if file in named or not _in(file, rules.nothing)]
    everything = everything or any(_in(file, rules.everything) for file in files)
    known = [*rules.everything, *(pattern for patterns in rules.checks.values() for pattern in patterns)]
    known += [pattern for entry in rules.cannot for pattern in entry["files"]]
    return Plan(
        checks=[
            name
            for name, patterns in rules.checks.items()
            if everything or any(_in(file, patterns) for file in files)
        ],
        unmatched=[file for file in files if not _in(file, known)],
        cannot=[
            (entry["what"], entry["how"])
            for entry in rules.cannot
            if any(_in(file, entry["files"]) for file in files)
        ],
    )


def _in(file: str, patterns: Iterable[str]) -> bool:
    return any(PurePosixPath(file).full_match(pattern) for pattern in patterns)


def exit_code(results: Iterable[Result]) -> int:
    results = list(results)
    if any(result.status == "failed" for result in results):
        return FAILED
    return NOT_RUN if any(result.missed for result in results) else PASSED


def main(registry: Registry, args: argparse.Namespace) -> int:
    rules = Rules.read()
    base = template.merge_base()
    files = changed_files(base) if base else []
    todo = plan(files, rules, everything=args.all or base is None)
    if base is None:
        todo.cannot = [(entry["what"], entry["how"]) for entry in rules.cannot]
    if args.list:
        _print_plan(files, todo, rules)
        return PASSED
    checkout = registry.checkout()
    with e2e.only_one(checkout.run_dir / "check.lock", "./local check"):
        return Run(checkout, base, files, todo, rules).run()


class Run:
    def __init__(
        self, checkout: Checkout, base: str | None, files: list[str], todo: Plan, rules: Rules
    ) -> None:
        self._checkout = checkout
        self._base = base
        self._files = files
        self._plan = todo
        self._rules = rules
        self._out = checkout.run_dir / "check"
        self._running: set[subprocess.Popen[bytes]] = set()
        self._lock = threading.Lock()
        self._stopped = False

    def run(self) -> int:
        signal.signal(signal.SIGTERM, e2e.interrupt)
        started = time.monotonic()
        shutil.rmtree(self._out, ignore_errors=True)
        self._out.mkdir(parents=True)
        before = _fingerprint(self._base)
        results = self._not_possible()
        if self._plan.checks:
            install.ensure()
            try:
                results += self._run_checks()
            except KeyboardInterrupt:
                self._stop()
                print("\nStopped half way: this run says nothing")
                return e2e.INTERRUPTED
        if _fingerprint(self._base) != before:
            text = "files changed while this ran, so parts of it saw other code: run it again"
            results.append(Result("the final state of the files", "not checked", text, missed=True))
        code = exit_code(results)
        _print_results(results, self._files, int(time.monotonic() - started))
        self._save(results, code, int(time.monotonic() - started))
        return code

    def _run_checks(self) -> list[Result]:
        suites, sections, results = [], [], []
        try:
            postgres.start()
            for name in self._test_databases().values():
                if not postgres.exists(name):
                    postgres.create(name)
            database_problem = None
        except postgres.Failure as failure:
            database_problem = str(failure)
        for name in self._plan.checks:
            if name in PAID:
                results.append(Result(name, "not checked", PAID[name]))
                suites += self._suites()[name]
            elif name == "billing" and (reason := _billing_problem()):
                results.append(Result(name, "not checked", reason))
            elif name in SECTIONS or name in ("backend", "scripts", "local"):
                if database_problem:
                    results.append(Result(name, "not checked", database_problem, missed=True))
                elif name in SECTIONS:
                    sections.append(name)
                else:
                    suites += self._suites()[name]
            else:
                suites += self._suites()[name]
        suites = list({suite.name: suite for suite in suites}.values())
        sections.sort(key=SECTIONS.index)
        if sections:
            install.ensure_playwright()
        print(f"Running {', '.join([*(suite.name for suite in suites), *sections])}", flush=True)
        # Two sections at a time: each one is a backend, a frontend and a browser.
        with ThreadPoolExecutor(8) as first, ThreadPoolExecutor(2) as second:
            try:
                waiting = [first.submit(self._suite, suite) for suite in suites]
                listed = [second.submit(self._section, name) for name in sections]
                for one in waiting:
                    results += one.result()
                for many in listed:
                    results += many.result()
            except BaseException:
                self._stop()
                raise
        return results

    # The checks

    def _test_databases(self) -> dict[str, str]:
        """One each, since they run at the same time and both start by emptying it."""
        return {"backend": self._checkout.tests_database, "scripts": f"{self._checkout.tests_database}_scripts"}

    def _suites(self) -> dict[str, list[Command]]:
        node = install.node()
        binaries = install.VENV / "bin"
        pytest, mypy = str(binaries / "pytest"), str(binaries / "mypy")
        # Settings come from .env files in the current folder, so tests start in an empty one.
        empty = self._out / "empty"
        empty.mkdir(exist_ok=True)
        plain = environment.base(binaries, node) | {"NO_COLOR": "1"}
        # Node 25 and newer have a localStorage of their own, which hides the one of the
        # test browser. Older ones accept the flag too.
        web = plain | {"NODE_OPTIONS": "--no-experimental-webstorage"}
        in_python = plain | {"PYTHONPATH": os.pathsep.join([str(REPO / "src/backend"), str(REPO)])}

        def with_database(name: str) -> dict[str, str]:
            return plain | {"TEST_DATABASE_URL": environment.database_url(self._test_databases()[name])}

        backend, frontend, scripts = REPO / "src/backend", REPO / "src/frontend", REPO / "scripts"
        tools = REPO / "node_modules" / ".bin"
        searches = REPO / "e2e" / "company-name-search"
        recorded = max((searches / "recorded").glob("*.json"))
        backend_tests = [pytest, "-q", "-rs", "-c", str(backend / "pyproject.toml"), "--rootdir", str(backend)]
        # Part of the backend's tests, but it reads the files of the frontend and the scrapers.
        not_shipped = [] if "backend" in self._plan.checks else [
            Command(
                "nothing local is shipped",
                [[*backend_tests, str(backend / "api/tests/test_local_env_not_shipped.py")]],
                with_database("backend"), empty,
            )
        ]  # fmt: skip
        return {
            "frontend": [
                Command(
                    "frontend lint and types",
                    [
                        [str(tools / "eslint"), "src", "--max-warnings", "149"],
                        ["npm", "--prefix", str(REPO), "run", "type-check"],
                    ],
                    plain, frontend, has_tests=False,
                ),
                Command(
                    "frontend build",
                    [[str(tools / "vite"), "build", "--outDir", str(self._out / "dist")]],
                    plain, frontend, has_tests=False,
                ),
                Command("frontend tests", [[str(tools / "vitest"), "--run", "--maxWorkers", "6"]], web, frontend),
                *not_shipped,
            ],
            "backend": [
                Command("backend types", [[mypy]], plain, backend, has_tests=False),
                Command(
                    "backend tests",
                    [[*backend_tests, "-n", "4", "--dist", "loadfile", str(backend / "api/tests")]],
                    with_database("backend"), empty,
                ),
            ],
            "scripts": [
                Command(
                    "scraper tests",
                    [[pytest, "-q", "-rs", "-c", str(scripts / "pytest.ini"), "--rootdir", str(scripts), str(scripts / "tests")]],
                    with_database("scripts"), empty,
                ),
                *not_shipped,
            ],
            "company-name-search": [
                Command(
                    "company-name-search judge",
                    [
                        [str(binaries / "python"), f"{searches}/intent_test.py", "--validate-only"],
                        [str(binaries / "python"), f"{searches}/intent_test.py", "--replay", str(recorded)],
                        [pytest, "-q", "-rs", f"{searches}/test_judge.py"],
                    ],
                    in_python, empty,
                )
            ],
            "local": [
                Command(
                    "local command",
                    [
                        [mypy, "--config-file", "dev/local/mypy.ini", "dev/local"],
                        [str(tools / "tsc"), "-p", "dev/local"],
                        [pytest, "-q", "-rs", "dev/local/tests"],
                    ],
                    in_python | {"MYPYPATH": in_python["PYTHONPATH"]}, REPO,
                )
            ],
        }  # fmt: skip

    def _suite(self, suite: Command) -> list[Result]:
        log = self._out / f"{suite.name.replace(' ', '-')}.log"
        notes = log.with_suffix(".notes")
        started = time.monotonic()
        code = self._execute(suite.steps, {**suite.env, _NOTES: str(notes)}, suite.cwd, log)
        seconds = int(time.monotonic() - started)
        text, skipped = "", []
        if suite.has_tests:
            output = log.read_text(errors="replace")
            counts = count_tests(output)
            if number := counts.get("skipped"):
                why = "; ".join(skip_reasons(output)) or "no reason given"
                skipped = [Result(f"{suite.name}: {number} skipped", "not checked", why)]
            text = ", ".join(f"{counts[word]} {word}" for word in ("failed", "passed", "skipped") if counts.get(word))
            if not counts.get("passed"):
                code, text = code or FAILED, text or "it ran no test"
        said = notes.read_text().splitlines() if notes.exists() else []
        done = self._tell(Result(suite.name, "failed" if code else "passed", text, str(log), seconds))
        return [*(Result(suite.name, "look at", line) for line in said), done, *skipped]

    def _section(self, name: str) -> list[Result]:
        out = self._out / name
        log = self._out / f"{name}.log"
        fast = ["--fast"] if name == "add-companies" else []
        command = [str(REPO / "local"), "e2e", name, *fast, "--artifacts", str(out)]
        started = time.monotonic()
        # The section builds its own environment from nothing; only a Stripe key may pass.
        code = self._execute([command], os.environ, REPO, log)
        seconds = int(time.monotonic() - started)
        summary_file = out / "summary.json"
        summary = json.loads(summary_file.read_text()) if summary_file.exists() else None
        found = section_results(name, code, summary, str(log), seconds, reason(log.read_text(errors="replace")))
        for result in found:
            self._tell(result)
        return found

    def _execute(
        self, steps: Sequence[Sequence[str]], env: Mapping[str, str], cwd: Path, log: Path
    ) -> int:
        deadline = time.monotonic() + _TIMEOUT_SECONDS
        with open(log, "wb") as output:
            for step in steps:
                with self._lock:
                    if self._stopped:
                        return FAILED
                    process = subprocess.Popen(
                        step, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=output,
                        stderr=subprocess.STDOUT, start_new_session=True,
                    )  # fmt: skip
                    self._running.add(process)
                try:
                    code = process.wait(timeout=max(1, deadline - time.monotonic()))
                except subprocess.TimeoutExpired:
                    _end(process)
                    output.write(f"\nStopped after {_TIMEOUT_SECONDS // 60} minutes\n".encode())
                    return FAILED
                finally:
                    with self._lock:
                        self._running.discard(process)
                if code:
                    return code
        return 0

    def _stop(self) -> None:
        with self._lock:
            self._stopped = True
            running = list(self._running)
        for process in running:
            _end(process)

    # What it says

    def _tell(self, result: Result) -> Result:
        if result.seconds:
            print(f"  {result.status:<12} {result.name} ({result.seconds} s)", flush=True)
        return result

    def _not_possible(self) -> list[Result]:
        """What is known before anything runs."""
        results = [Result(what, "not checked", how) for what, how in self._plan.cannot]
        if self._plan.unmatched:
            text = f"{', '.join(self._plan.unmatched)} (add them to dev/local/checks.toml)"
            results.append(Result("changed files that no check knows", "not checked", text))
        if self._base is None:
            results.append(
                Result("what this branch changed", "not checked", "there is no origin/main here, so everything ran")
            )
        left_out = [name for name in self._rules.checks if name not in self._plan.checks]
        if left_out:
            text = "nothing of theirs changed; to run them too: ./local check --all"
            results.append(Result(", ".join(left_out), "not checked", text))
        return results

    def _save(self, results: list[Result], code: int, seconds: int) -> None:
        answer = {
            "commit": _git("rev-parse", "HEAD").strip(),
            "base": self._base,
            "files": self._files,
            "seconds": seconds,
            "exitCode": code,
            "results": [asdict(result) for result in results],
        }
        (self._checkout.run_dir / "check.json").write_text(json.dumps(answer, indent=1))


def section_results(
    name: str, code: int, summary: dict[str, Any] | None, log: str, seconds: int, why: str
) -> list[Result]:
    """One e2e run as results. Cases it skipped are not checked, whatever it says itself."""
    missed = summary["missed"] if summary else []
    if summary and missed and code == NOT_RUN:
        # The cases have an answer of their own.
        code = summary["exitCode"]
    if code == NOT_RUN or (code == 0 and summary is None):
        return [Result(name, "not checked", why, log, seconds, missed=True)]
    counts = summary["counts"] if summary else {"pass": 0, "fail": 0, "blocked": 0}
    if code == 0 and not counts["pass"]:
        return [Result(name, "failed", "it ran no case", log, seconds)]
    total = sum(counts.values())
    text = f"{counts['pass']} cases" if code == 0 else f"{counts['fail']} of {total} cases failed"
    if code and not counts["fail"]:
        text = f"it broke {'outside its cases' if total else 'before its first case'}: {why}"
    results = [Result(name, "failed" if code else "passed", text, log, seconds)]
    blocked = [case for case in summary["cases"] if case["status"] == "BLOCKED"] if summary else []
    if not_reached := [case for case in blocked if case["detail"] == NOT_REACHED]:
        results.append(Result(f"{name}: {len(not_reached)} more cases", "not checked", NOT_REACHED))
    for case in blocked:
        if case["detail"] != NOT_REACHED:
            results.append(Result(f"{name}: {case['name'].rpartition('::')[2]}", "not checked", case["detail"] or "skipped"))
    for note in summary["notes"] if summary else []:
        results.append(Result(name, "not checked", note))
    return results + [Result(name, "not checked", what, log, missed=True) for what in missed]


def count_tests(output: str) -> dict[str, int]:
    """By result, from the last line of pytest or Vitest that says so."""
    totals = re.findall(r"^(?:\s+Tests\s+|=+ |)\d+ \w+.*(?: in [\d.]+s|\(\d+\))", output, re.MULTILINE)
    return {word: int(number) for number, word in re.findall(r"(\d+) (\w+)", totals[-1])} if totals else {}


def skip_reasons(output: str) -> list[str]:
    """Each once, from what pytest prints with ``-rs``."""
    return list(dict.fromkeys(re.findall(r"^SKIPPED \[\d+\] \S+?: (.+)$", output, re.MULTILINE)))


def changed_files(base: str) -> list[str]:
    """Committed, uncommitted and new ones. A moved file counts under both names."""
    changed = _git("diff", "--name-only", "--no-renames", "-z", base)
    new = _git("ls-files", "--others", "--exclude-standard", "-z")
    return sorted({file for file in (changed + new).split("\0") if file})


def _fingerprint(base: str | None) -> str:
    """Of everything Git would see as changed."""
    parts = hashlib.sha256(_git("rev-parse", "HEAD").encode())
    for name in changed_files(base or "HEAD"):
        file = REPO / name
        parts.update(name.encode() + (file.read_bytes() if file.is_file() else b"gone"))
    return parts.hexdigest()


def _billing_problem() -> str | None:
    """Only a sandbox key from the calling shell: one in .env.local may be a real one."""
    how = "then e2e/run.sh billing"
    if not os.environ.get("STRIPE_SECRET_KEY", "").startswith(("sk_test_", "rk_test_")):
        return f"no Stripe sandbox key in this shell: export STRIPE_SECRET_KEY=sk_test_..., {how}"
    return None if shutil.which("stripe") else f"the Stripe CLI is not installed: brew install stripe/stripe-cli/stripe, {how}"


def _end(process: subprocess.Popen[bytes]) -> None:
    """Ask first: a section then stops its servers, which are in groups of their own."""
    for how in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(process.pid, how)
            process.wait(timeout=_STOP_SECONDS)
            return
        except ProcessLookupError:
            return
        except subprocess.TimeoutExpired:
            continue


def reason(output: str) -> str:
    """Why a section did not run its cases: the last error, or else the last line."""
    errors = re.findall(
        r"^(?:[\w.]+(?:Error|Exception|Refused): |error: |FAILED | +FAIL +\S+ raised ).*", output, re.MULTILINE
    )
    said = [line.strip() for line in output.split("\n") if line.strip() and not line.startswith("Result and logs: ")]
    return (errors or said or ["it said nothing"])[-1].strip().removeprefix("error: ")


def _git(*args: str) -> str:
    done = subprocess.run(["git", "-C", str(REPO), *args], capture_output=True, text=True, check=False)
    if done.returncode:
        raise postgres.Failure(f"git {args[0]} failed: {done.stderr.strip()}")
    return done.stdout


def _print_plan(files: list[str], todo: Plan, rules: Rules) -> None:
    print(f"{len(files)} changed files")
    print(f"runs        {', '.join(todo.checks) or 'nothing'}")
    print(f"leaves out  {', '.join(name for name in rules.checks if name not in todo.checks) or 'nothing'}")
    for what, how in todo.cannot:
        print(f"cannot tell {what} ({how})")
    for file in todo.unmatched:
        print(f"in no list  {file}")


def _print_results(results: list[Result], files: list[str], seconds: int) -> None:
    """Made to be pasted into a pull request."""
    print(f"\n./local check: {len(files)} changed files, {seconds // 60} min {seconds % 60} s")
    line: Callable[[Result], str] = lambda r: f"- {r.name}" + (f": {r.text}" if r.text else "")
    for status in ("look at", "passed", "failed", "not checked"):
        listed = [result for result in results if result.status == status]
        if status == "look at" and not listed:
            continue
        print(f"\n{status.upper()}{'' if listed else ': nothing'}")
        for result in listed:
            print(line(result))
            if result.log and (status == "failed" or result.missed):
                print(f"  log: {result.log}")
