"""``e2e/run.sh SECTION``: one end-to-end section, start to finish.

Every run gets a fresh database (the migrations of ``main``, then this branch's own
when the backend starts), its own two ports and an environment built from nothing.
So the answer does not depend on the hour, on an earlier run, on the calling shell
or on what runs in another worktree.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import runpy
import signal
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn

from e2e.write_summary import write as write_summary

from . import environment, install, postgres, sample, servers, template
from .checkout import REPO, Checkout, Ports, Registry, port_is_free

PASSED, FAILED, NOT_RUN, INTERRUPTED = 0, 1, 2, 130
# What a helper of a section ends with when something outside is missing or down.
_CANNOT_RUN = 3
_ADDS_COMPANIES = {
    "CUSTOM_COMPANY_SOURCES_ENABLED": "true",
    "CUSTOM_COMPANY_DISCOVERY_ENABLED": "true",
    "VITE_CUSTOM_COMPANIES_ENABLED": "true",
    "VITE_DISCOVERY_PROGRESS_ENABLED": "true",
}


@dataclass(frozen=True)
class Section:
    """A folder in ``e2e/``. Its ``seed.py``, ``api/`` and ``ui/`` run if it has them."""

    name: str
    cost: str = "$0"
    app: str = "e2e.shared.stack.e2e_app:app"
    env: Mapping[str, str] = field(default_factory=dict)
    frontend: bool = True
    config: str = "playwright.config.ts"
    # Seconds one API case may take.
    timeout: int = 120
    # What --fast leaves out: a pytest marker (@marker in a browser test's title), and the
    # browser tests.
    slow_marker: str | None = None
    fast_has_ui: bool = False
    # A backend for --fast that asks no real site anything.
    fast_app: str | None = None
    # The only values taken from the calling shell or .env.local.
    keys: tuple[str, ...] = ()


ALL = (
    Section(
        "add-companies",
        "about 3 paid Claude calls; $0 with --fast",
        env=_ADDS_COMPANIES,
        timeout=280,
        slow_marker="live",
        fast_has_ui=True,
        fast_app="e2e.add-companies.offline_app:app",
        keys=("ANTHROPIC_API_KEY",),
    ),
    Section(
        "company-name-search",
        "about $0.27 of Browserbase searches; $0 with --validate-only or --replay FILE",
        env={"CUSTOM_COMPANY_SOURCES_ENABLED": "true", "COMPANY_NAME_SEARCH_ENABLED": "true"},
        frontend=False,
        keys=("BROWSERBASE_API_KEY", "BROWSERBASE_PROJECT_ID"),
    ),
    Section("subcategories"),
    Section(
        "billing",
        "$0, in a Stripe sandbox; needs its key and `stripe login`",
        app="e2e.billing.stack_app:app",
        env={"VITE_ACCOUNT_PLAN_CARD_ENABLED": "false"},
        timeout=600,
        keys=("STRIPE_SECRET_KEY",),
    ),
    Section("onboarding"),
    Section("company-categories"),
    Section(
        "board-fetch",
        app="e2e.board-fetch.stack_app:app",
        env={
            # Nothing listens there: a board sent through the proxy by mistake fails.
            "WORKDAY_PROXY_URL": "http://unused:unused@127.0.0.1:9",
            # It removes every schedule, so there is no heartbeat to watch.
            "WORKER_WATCHDOG_ENABLED": "false",
        },
        frontend=False,
        slow_marker="slow",
    ),
    Section("live-view", "$0; one paid browser minute with --live", env=_ADDS_COMPANIES, fast_has_ui=True),
    Section("email-digest", frontend=False),
    # The switch is on in production. Locally it is off, since the search costs money; here
    # its answers are recorded ones.
    Section("pages", env={"VITE_COMPANY_NAME_SEARCH_ENABLED": "true"}, fast_has_ui=True),
)
SECTIONS = {section.name: section for section in ALL}

_LIVE_VIEW_FOR_REAL = Section(
    "live-view",
    "one paid browser minute, and a Claude call",
    env=_ADDS_COMPANIES | {"CAPTURE_USE_BROWSERBASE": "true"},
    config="playwright.live.config.ts",
    keys=("ANTHROPIC_API_KEY", "BROWSERBASE_API_KEY", "BROWSERBASE_PROJECT_ID"),
)


@dataclass(frozen=True)
class Options:
    fast: bool = False
    case: str | None = None
    keep_up: bool = False
    artifacts: Path | None = None
    extra: tuple[str, ...] = ()


def main(registry: Registry, arguments: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        prog="e2e/run.sh",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="what a run costs:\n" + "\n".join(f"  {s.name:<20} {s.cost}" for s in ALL),
    )
    parser.add_argument("section", choices=SECTIONS, metavar="SECTION")
    parser.add_argument("--fast", action="store_true", help="leave out the slow half")
    parser.add_argument("--case", help="one case, for example OB-03")
    parser.add_argument("--keep-up", action="store_true", help="leave the servers running (./local down)")
    parser.add_argument("--live", action="store_true", help="live-view only: a real, paid session")
    parser.add_argument("--artifacts", type=Path, help="where the logs go (default: e2e/SECTION/artifacts)")
    args, extra = parser.parse_known_args(arguments)
    section = SECTIONS[args.section]
    if args.live:
        if section.name != "live-view":
            parser.error("--live is for live-view")
        section = _LIVE_VIEW_FOR_REAL
    if extra and section.name != "company-name-search":
        parser.error(f"unknown: {' '.join(extra)}")

    signal.signal(signal.SIGTERM, interrupt)
    options = Options(args.fast, args.case, args.keep_up, args.artifacts, tuple(extra))
    install.ensure()
    if section.name == "company-name-search" and {"--validate-only", "--replay"} & set(extra):
        return _judge_recorded(registry.checkout(), extra)
    print(f"{section.name}: {section.cost}", flush=True)
    return Run(registry.checkout(), section, options).run()


def addresses(checkout: Checkout, section: str | None = None) -> dict[str, str]:
    """What the tests of a section read to find its servers and its database."""
    ports = checkout.ports(section)
    database = checkout.database(section)
    return {
        "E2E_FRONTEND_URL": f"http://127.0.0.1:{ports.frontend}",
        "E2E_BACKEND_URL": f"http://127.0.0.1:{ports.backend}",
        "E2E_DATABASE_URL": environment.database_url(database),
        "E2E_EXPECTED_DB": database,
    }


def stop_all(checkout: Checkout) -> list[str]:
    """Stop the servers that ``--keep-up`` left. A section that is running is not touched."""
    stopped = []
    for section in ALL:
        with contextlib.suppress(postgres.Failure), _only_run(checkout, section.name):
            if _stop_recorded(checkout, section.name):
                stopped.append(section.name)
    return stopped


class Run:
    def __init__(self, checkout: Checkout, section: Section, options: Options) -> None:
        self._checkout = checkout
        self._section = section
        self._options = options
        self._ports = checkout.ports(section.name)
        self._database = checkout.database(section.name)
        self._code = REPO / "e2e" / section.name
        self._run_dir = _run_dir(checkout, section.name)
        self._id = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        artifacts = options.artifacts or self._code / "artifacts" / self._id
        self._artifacts = artifacts.resolve()
        self._python = str(install.VENV / "bin" / "python")
        self._node = install.node()
        self._env: dict[str, str] = {}
        self._blocked: list[str] = []
        self._notes: list[str] = []
        # Should have been checked and could not be: the run is then incomplete.
        self._missed: list[str] = []

    def run(self) -> int:
        started = time.monotonic()
        with _only_run(self._checkout, self._section.name):
            _stop_recorded(self._checkout, self._section.name)
            busy = [port for port in (self._ports.frontend, self._ports.backend) if not port_is_free(port)]
            if busy:
                raise postgres.Failure(f"something else uses port {busy[0]}: lsof -i :{busy[0]}")
            self._env = self._environment()
            for folder in ("stack", "cases", "ui"):
                (self._artifacts / folder).mkdir(parents=True, exist_ok=True)
            code = NOT_RUN
            try:
                code = self._everything()
            except Broken as broken:
                print(f"FAILED {broken}", file=sys.stderr)
                code = FAILED
            except KeyboardInterrupt:
                print("Stopped half way: this run says nothing", file=sys.stderr)
                code = INTERRUPTED
            finally:
                if not self._options.keep_up:
                    _stop_recorded(self._checkout, self._section.name)
                code = write_summary(
                    self._artifacts,
                    section=self._section.name,
                    seconds=int(time.monotonic() - started),
                    exit_code=code,
                    fast=self._options.fast,
                    interrupted=code == INTERRUPTED,
                    blocked=self._blocked,
                    notes=self._notes,
                    missed=self._missed,
                )
                print(f"Result and logs: {self._artifacts}", flush=True)
            if self._options.keep_up:
                print(f'Still running. To aim a test at it: eval "$(./local env --section {self._section.name})"')
                print("To stop it: ./local down")
            return code or (NOT_RUN if self._missed else PASSED)

    def _everything(self) -> int:
        postgres.start()
        self._new_database()
        name = self._section.name
        if name == "email-digest":
            return self._tee(
                [
                    self._python, str(REPO / "src/backend/tools/email_digest_e2e.py"),
                    "--with-internal-key", "--out", str(self._artifacts),
                ]
            )  # fmt: skip
        if name == "billing":
            self._stripe("preflight")
        self._start_servers()
        if name != "pages":
            self._checked([self._python, "-m", "e2e.shared.db.known_users"], "adding the accounts")
        if name == "billing":
            self._forward_webhooks()
            self._stripe("cleanup")
        if name == "company-name-search":
            return self._tee(
                [
                    self._python, str(self._code / "intent_test.py"),
                    "--base-url", self._env["E2E_BACKEND_URL"],
                    "--json", str(self._artifacts / "results.json"),
                    *(["--case", self._options.case] if self._options.case else []),
                    *self._options.extra,
                ]
            )  # fmt: skip
        if name == "add-companies" and not self._options.fast:
            self._find_unreachable_boards()
        if self._options.fast:
            self._notes += [f"{part}: e2e/run.sh {name}, {self._section.cost.partition(';')[0]}" for part in self._left_out()]
        try:
            codes = [code for code in (self._api_tests(), self._ui_tests()) if code is not None]
            if not codes:
                raise postgres.Failure(f"{name} has no case {self._options.case}")
            return max(codes)
        finally:
            if name == "billing" and not self._options.keep_up:
                self._stripe("cleanup")

    # The stack

    def _environment(self) -> dict[str, str]:
        node = self._node
        cwd = self._cwd()
        if self._section.name == "pages":
            env = environment.stack(self._checkout, node, ports=self._ports, database=self._database)
            env["LOCAL_RUN_DIR"] = str(self._run_dir)
        else:
            env = environment.python(REPO, self._database, node) | environment.read_env_file(
                REPO / "e2e" / "shared" / "stack" / "env.e2e"
            )
        env |= self._section.env
        env |= addresses(self._checkout, self._section.name)
        keys = {} if self._is_free() else _keys(self._section.keys)
        return env | keys | {
            "CORS_ORIGINS": env["E2E_FRONTEND_URL"],
            "PUBLIC_APP_URL": env["E2E_FRONTEND_URL"],
            # Settings e2e_app.py accepts although they look like a credential.
            "E2E_ALLOWED_SETTINGS": ",".join(
                name.lower() for name in (*keys, *self._section.env, "STRIPE_WEBHOOK_SECRET")
            ),
            "E2E_APP": (self._options.fast and self._section.fast_app) or self._section.app,
            "E2E_RUN_ID": self._id,
            "E2E_ARTIFACTS_DIR": str(self._artifacts),
            "E2E_VITE_ENV_DIR": str(cwd),
            "E2E_VITE_CACHE_DIR": str(self._run_dir / "vite"),
            # board-fetch serves its stand-in job boards on the port it has no page for.
            "E2E_BOARDS_URL": env["E2E_FRONTEND_URL"],
        }  # fmt: skip

    def _is_free(self) -> bool:
        return self._section.name == "add-companies" and self._options.fast

    def _cwd(self) -> Path:
        """Settings are read from .env files in the current folder. This one has none."""
        cwd = self._run_dir / "cwd"
        cwd.mkdir(parents=True, exist_ok=True)
        return cwd

    def _new_database(self) -> None:
        if self._section.name != "pages":
            template.copy_for(self._checkout, None, self._section.name)
            return
        main = template.main_commit()
        try:
            jobs = sample.ensure("public", refresh=False, main_commit=main)
        except postgres.Failure as failure:
            print(failure, file=sys.stderr)
            self._missed.append(
                "this branch's migrations on real rows: the public jobs are not on this machine. "
                "To get them: ./local up --refresh"
            )
            jobs = sample.ensure("invented", refresh=False, main_commit=main)
        template.copy_for(self._checkout, jobs, "pages")
        with _or_broken():
            template.prepare(self._checkout, "new", run_cwd=self._cwd(), section="pages")

    def _start_servers(self) -> None:
        factory = ["--factory"] if self._section.name == "pages" else []
        app = "dev.local.stack_app:create_app" if factory else self._env["E2E_APP"]
        commands = {
            "backend": [
                self._python, "-m", "uvicorn", *factory, app,
                "--host", "127.0.0.1", "--port", str(self._ports.backend),
                "--timeout-graceful-shutdown", "3",
            ]
        }  # fmt: skip
        if self._section.frontend:
            config = "dev/local/vite.local.config.ts" if factory else "e2e/shared/stack/vite.e2e.config.ts"
            commands["frontend"] = [
                str(self._node / "node"), str(REPO / "node_modules/vite/bin/vite.js"),
                "--config", str(REPO / config),
            ]  # fmt: skip
        started = {name: self._spawn(name, command) for name, command in commands.items()}
        with _or_broken():
            for name, process in started.items():
                servers.wait(name, servers.address(self._ports, name), process, self._log(name))

    def _spawn(self, name: str, command: Sequence[str]) -> subprocess.Popen[bytes]:
        process = servers.spawn(command, self._env, self._cwd(), self._log(name))
        _remember(self._checkout, self._section.name, process)
        return process

    def _log(self, name: str) -> Path:
        return self._artifacts / "stack" / f"{name}.log"

    # The tests

    def _api_tests(self) -> int | None:
        """None when there was nothing to run."""
        if not (self._code / "api").is_dir():
            return None
        self._seed()
        select = []
        if self._options.case:
            # OB-03 is test_ob03_...
            select = ["-k", self._options.case.lower().replace("-", "")]
        elif self._options.fast and self._section.slow_marker:
            select = ["-m", f"not {self._section.slow_marker}"]
        code = self._tee(
            [
                self._python, "-m", "pytest", str(self._code / "api"), "-v",
                f"--timeout={self._section.timeout}", "-p", "no:cacheprovider", *select,
                f"--junitxml={self._artifacts / 'pytest-junit.xml'}",
            ]
        )  # fmt: skip
        nothing_selected = 5
        if self._options.case and code == nothing_selected:
            return None
        return FAILED if code else PASSED

    def _ui_tests(self) -> int | None:
        config = self._code / self._section.config
        skipped = self._options.fast and not self._section.fast_has_ui and not self._options.case
        select = [f"--grep={self._options.case}"] if self._options.case else []
        if self._options.fast and self._section.slow_marker:
            select += [f"--grep-invert=@{self._section.slow_marker}"]
        if not config.exists() or skipped:
            return None
        install.ensure_playwright()
        self._seed()
        output = self._artifacts / "playwright-stdout.txt"
        modules = REPO / "e2e" / "node_modules"
        code = self._tee(
            [
                str(modules / ".bin" / "playwright"), "test", "--config", str(config),
                *select,
            ],
            output,
            {"NODE_PATH": str(modules)},
        )  # fmt: skip
        if self._options.case and "No tests found" in output.read_text():
            return None
        return FAILED if code else PASSED

    def _left_out(self) -> list[str]:
        parts = [f"its cases marked {self._section.slow_marker}"] if self._section.slow_marker else []
        if not self._section.fast_has_ui and (self._code / self._section.config).exists():
            parts.append("its browser tests")
        return parts

    def _seed(self) -> None:
        if (self._code / "seed.py").exists():
            self._checked([self._python, str(self._code / "seed.py")], "the seed")

    def _find_unreachable_boards(self) -> None:
        """Their cases are skipped: an outage elsewhere is not a mistake here."""
        boards = {b.probe or b.url: b.label for b in runpy.run_path(str(self._code / "boards.py"))["ALL_BOARDS"]}
        answer = self._checked([self._python, "-m", "e2e.shared.stack.preflight", *boards], "the preflight", ok=(0, 1))
        (self._artifacts / "preflight.txt").write_text(answer)
        lines = [line.split("\t") for line in answer.splitlines()]
        self._blocked = [boards[line[-1]] for line in lines if line[0] == "BLOCKED"]
        self._env["E2E_BLOCKED_BOARDS"] = ",".join(self._blocked)

    # Stripe

    def _stripe(self, what: str) -> None:
        answer = self._checked([self._python, "-m", "e2e.billing.stripe_env", what], f"the Stripe {what}")
        if what == "preflight":
            # Prints the price it made as NAME=value.
            name, _, value = answer.strip().splitlines()[-1].partition("=")
            self._env[name] = value
            secret = subprocess.run(
                ["stripe", "listen", "--print-secret"], capture_output=True, text=True, check=False, env=self._env
            ).stdout.strip()
            if not secret.startswith("whsec_"):
                raise postgres.Failure("the Stripe CLI is not signed in to this sandbox: stripe login")
            self._env["STRIPE_WEBHOOK_SECRET"] = secret

    def _forward_webhooks(self) -> None:
        listener = self._spawn(
            "stripe-listen",
            [
                "stripe", "listen",
                "--forward-to", f"{self._env['E2E_BACKEND_URL']}/api/billing/webhook",
                # billing_service.HANDLED_EVENT_TYPES
                "--events", "checkout.session.completed,customer.subscription.created,"
                "customer.subscription.updated,customer.subscription.deleted,invoice.paid,"
                "invoice.payment_failed",
            ],
        )  # fmt: skip
        log = self._log("stripe-listen")
        for _ in range(150):
            if "Ready!" in log.read_text(errors="replace"):
                return
            if listener.poll() is not None:
                break
            time.sleep(0.2)
        raise postgres.Failure(f"stripe listen did not get ready, see {log}")

    # Processes

    def _checked(self, command: Sequence[str], what: str, ok: tuple[int, ...] = (0,)) -> str:
        done = subprocess.run(
            command, env=self._env, cwd=self._cwd(), capture_output=True, text=True, check=False
        )
        if done.returncode not in ok:
            said = f"{what} of {self._section.name}:\n{(done.stderr + done.stdout).strip()[-3000:]}"
            raise postgres.Failure(said) if done.returncode == _CANNOT_RUN else Broken(said)
        return done.stdout

    def _tee(self, command: Sequence[str], file: Path | None = None, more: Mapping[str, str] | None = None) -> int:
        """Show the output and keep it. The whole process group goes when we go."""
        process = subprocess.Popen(
            command,
            env={**self._env, **(more or {})},
            cwd=self._cwd(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            start_new_session=True,
        )
        assert process.stdout is not None
        try:
            with open(file or os.devnull, "w") as copy:
                for line in process.stdout:
                    print(line, end="", flush=True)
                    copy.write(line)
            return process.wait()
        finally:
            if process.poll() is None:
                servers.stop_group(process.pid)


class Broken(Exception):
    """This branch's code broke before the tests could start. That is a failed run, where
    a :class:`postgres.Failure` (no Docker, no key) is a run that did not happen."""


@contextlib.contextmanager
def _or_broken() -> Iterator[None]:
    try:
        yield
    except postgres.Failure as failure:
        raise Broken(str(failure)) from None


def _judge_recorded(checkout: Checkout, arguments: Sequence[str]) -> int:
    section = "company-name-search"
    return subprocess.run(
        [install.VENV / "bin" / "python", REPO / "e2e" / section / "intent_test.py", *arguments],
        env=environment.python(REPO, checkout.database(section)),
        check=False,
    ).returncode


def _keys(names: Sequence[str]) -> dict[str, str]:
    """From the calling shell, else from .env.local. Only for a run that is meant to use them."""
    file = REPO / ".env.local"
    saved = environment.read_env_file(file) if names and file.exists() else {}
    found = {name: os.environ.get(name) or saved.get(name, "").strip("'\"") for name in names}
    missing = [name for name, value in found.items() if not value]
    if missing:
        raise postgres.Failure(f"this run needs {' and '.join(missing)}, in the shell or in .env.local")
    return found


def _run_dir(checkout: Checkout, section: str) -> Path:
    return checkout.run_dir / "e2e" / section


def _only_run(checkout: Checkout, section: str) -> contextlib.AbstractContextManager[None]:
    """Two runs of one section in one checkout would share its ports and database."""
    return only_one(_run_dir(checkout, section) / "lock", section)


@contextlib.contextmanager
def only_one(lock: Path, what: str) -> Iterator[None]:
    """Refuse a second one. The system releases the lock when the process ends, however
    it ends."""
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise postgres.Failure(f"{what} is already running in this copy of the repo") from None
        yield


def _remember(checkout: Checkout, section: str, process: subprocess.Popen[bytes]) -> None:
    file = _run_dir(checkout, section) / "processes.json"
    records = json.loads(file.read_text()) if file.exists() else []
    file.write_text(json.dumps([*records, servers.record(process)]))


def _stop_recorded(checkout: Checkout, section: str) -> bool:
    file = _run_dir(checkout, section) / "processes.json"
    records = json.loads(file.read_text()) if file.exists() else []
    alive = [record for record in records if servers.is_alive(record)]
    for record in alive:
        servers.stop_group(record["group"])
    file.unlink(missing_ok=True)
    return bool(alive)


def interrupt(*_: object) -> NoReturn:
    raise KeyboardInterrupt
