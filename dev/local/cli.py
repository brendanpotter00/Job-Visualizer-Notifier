"""``./local``: the whole app on this machine, apart from everything that is live.

Standard library only, because it runs before anything is installed.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import check, e2e, environment, flags, install, migration_log, postgres, sample, servers, template
from .checkout import (
    DATABASE_PREFIX,
    REPO,
    SECTIONS,
    Checkout,
    Registry,
    key_of,
    locked,
    port_is_free,
)

KINDS = ("user", "admin", "pro", "new", "again")
SCRAPERS = ("google", "apple", "microsoft", "amazon", "tiktok", "meta")
DEFAULT_PAGE = {"admin": "/admin/users"}


def up(registry: Registry, args: argparse.Namespace) -> None:
    """Always restarts the servers. It takes seconds, and servers that were left running
    can be broken, or older than the packages and migrations just installed."""
    if args.refresh and args.sample == "invented":
        raise postgres.Failure("--refresh copies the public jobs, so it does not go with --sample invented")
    checkout = registry.checkout()
    switches = flags.chosen(args.flag)
    install.ensure()
    postgres.start()
    servers.stop(registry, checkout.key)
    if args.sample or args.refresh or not _has_database(checkout):
        kind = args.sample or ("public" if args.refresh else _sample_in_use(checkout))
        _new_database(checkout, kind, refresh=args.refresh)
    else:
        _migrate(checkout)
    ports = checkout.ports()
    if not (port_is_free(ports.frontend) and port_is_free(ports.backend)):
        checkout = registry.move(checkout, is_free=port_is_free)
    _flags_file(checkout).write_text("".join(f"{name}={value}\n" for name, value in switches.items()))
    servers.start(registry, checkout, switches)
    _print_addresses(checkout)
    _print_edited_migrations(checkout)
    about = _about_database(checkout)
    if about["sample"] == "public" and sample.age_in_days(about) > sample.OLD_AFTER_DAYS:
        print(f"The jobs are {_days(about)} old. For today's: ./local up --refresh")


def reset(registry: Registry, args: argparse.Namespace) -> None:
    """A database as it was the first time, with this branch's migrations run again."""
    args.sample = args.sample or _sample_in_use(registry.checkout())
    args.refresh = False
    up(registry, args)


def down(registry: Registry, _: argparse.Namespace) -> None:
    checkout = registry.checkout()
    stopped = [*servers.stop(registry, checkout.key), *e2e.stop_all(checkout)]
    print(f"Stopped the {' and the '.join(stopped)}" if stopped else "Nothing was running")


def status(registry: Registry, _: argparse.Namespace) -> None:
    checkout = registry.checkout()
    running = servers.running(registry, checkout.key)
    print(f"running    {', '.join(running) or 'nothing (./local up)'}")
    if running:
        _print_addresses(checkout)
    if not (postgres.is_running() and _has_database(checkout)):
        print("database   none yet (./local up)")
        return
    about = _about_database(checkout)
    real = about["sample"] == "public"
    counts = ", ".join(f"{count:,} {name}" for name, count in about["counts"].items())
    print(f"database   {checkout.database()}, made with {counts}")
    if real:
        print(f"sample     {about['source']}, {_days(about)} old, taken at main {about['main_commit'][:8]}")
    else:
        print("sample     invented companies and jobs")
    if switches := _flags(checkout):
        print(f"flags      {', '.join(f'{name}={value}' for name, value in switches.items())}")
    print("invented   the accounts, their feedback, and how sure the labels are (0.95)")
    if real and about["added_companies"]:
        print(f"drift      on the site but in no migration: {', '.join(about['added_companies'])}")
    if about["skipped_columns"]:
        print(f"drift      in the sample but not in the schema: {', '.join(about['skipped_columns'])}")
    _print_edited_migrations(checkout)


def sign_in(registry: Registry, args: argparse.Namespace) -> None:
    checkout = registry.checkout()
    if "frontend" not in servers.running(registry, checkout.key):
        raise postgres.Failure("nothing is running: ./local up")
    app = f"http://127.0.0.1:{checkout.ports().frontend}"
    if args.token:
        with urllib.request.urlopen(f"{app}/api/__local/token/{args.kind}", timeout=10) as answer:
            print(json.load(answer)["token"])
    else:
        page = args.to or DEFAULT_PAGE.get(args.kind, "/jobs")
        print(f"{app}/__local?as={args.kind}&to={urllib.parse.quote(page, safe='/')}")


def run(registry: Registry, args: argparse.Namespace) -> int:
    checkout = registry.checkout()
    postgres.start()
    if not _has_database(checkout):
        raise postgres.Failure("there is no database yet: ./local up")
    if args.work == "scraper":
        install.ensure_scraper_browser()
    options = []
    if answer := getattr(args, "answer", None):
        # It runs in another folder, so a file needs its full path.
        options = [str(Path(answer).resolve()) if Path(answer).is_file() else answer]
    return subprocess.run(
        [
            str(install.VENV / "bin" / "python"), "-m", "dev.local.background", args.work,
            *([args.name] if "name" in args else []), *options,
        ],
        env=environment.stack(checkout, install.node(), flags=_flags(checkout)),
        cwd=servers.empty_cwd(checkout),
        check=False,
    ).returncode  # fmt: skip


def smoke(registry: Registry, args: argparse.Namespace) -> int:
    """Without a file, a first look. With one, the developer's own check of a feature."""
    checkout = registry.checkout()
    if "frontend" not in servers.running(registry, checkout.key):
        raise postgres.Failure("nothing is running: ./local up")
    install.ensure_playwright()
    modules = REPO / "e2e" / "node_modules"
    spec = Path(args.file).resolve() if args.file else REPO / "dev" / "local" / "smoke.spec.ts"
    if not spec.is_file():
        raise postgres.Failure(f"there is no {spec}; start from dev/local/example.spec.ts")
    result = subprocess.run(
        [modules / ".bin" / "playwright", "test", "--config", REPO / "dev" / "local" / "smoke.config.ts"],
        env=environment.stack(checkout, install.node(), flags=_flags(checkout))
        | {"NODE_PATH": str(modules), "SMOKE_FILE": str(spec)},
        cwd=checkout.run_dir,
        check=False,
    ).returncode
    if not args.file and result == 0:
        print("The pages open, and the admin API refuses strangers. "
              "This did not check your changes: ./local check does.")
    return result


def list_flags(registry: Registry, _: argparse.Namespace) -> None:
    now = _flags(registry.checkout())
    for name, on in flags.known().items():
        print(f"{'on ' if now.get(name, 'true' if on else 'false') == 'true' else 'off'}  {name}")
    print("Change one until the next up: ./local up --flag NAME, or NAME=false")


def env(registry: Registry, args: argparse.Namespace) -> None:
    """Shell assignments, for running something by hand: ``eval "$(./local env)"``."""
    checkout = registry.checkout()
    if args.section:
        values = e2e.addresses(checkout, args.section)
    else:
        postgres.start()
        if not postgres.exists(checkout.tests_database):
            postgres.create(checkout.tests_database)
        app = e2e.addresses(checkout)
        values = {
            "E2E_FRONTEND_URL": app["E2E_FRONTEND_URL"],
            "DATABASE_URL": environment.database_url(checkout.database()),
            "TEST_DATABASE_URL": environment.database_url(checkout.tests_database),
        }
    for name, value in values.items():
        print(f"export {name}={value}")


def clean(registry: Registry, args: argparse.Namespace) -> None:
    postgres.start()
    gone = {key: record for key, record in registry.read().items() if not Path(record["path"]).is_dir()}
    if not gone:
        print("Nothing to clean: every copy of the repo still exists")
        return
    for key, record in gone.items():
        databases = postgres.databases(DATABASE_PREFIX + key)
        left = [*databases, *servers.running(registry, key)]
        print(f"{record['path']} is gone. It left: {', '.join(left) or 'its ports'}")
        if args.yes:
            servers.stop(registry, key)
            for database in databases:
                postgres.drop(database)
            with registry.edit() as records:
                del records[key]
    print("Dropped and stopped" if args.yes else "Nothing touched yet. To do it: ./local clean --yes")


def _new_database(checkout: Checkout, kind: str, *, refresh: bool) -> None:
    file = sample.ensure(kind, refresh=refresh, main_commit=template.main_commit())
    cwd = servers.empty_cwd(checkout)
    about = {"sample": kind, "ready": False}
    _about_file(checkout).write_text(json.dumps(about))
    about |= template.copy_for(checkout, file)
    template.prepare(checkout, "new", run_cwd=cwd)
    _about_file(checkout).write_text(json.dumps(about | {"ready": True}))


def _migrate(checkout: Checkout) -> None:
    try:
        template.prepare(checkout, "again", run_cwd=servers.empty_cwd(checkout))
    except postgres.Failure as failure:
        if "Can't locate revision" in str(failure):
            raise postgres.Failure(
                "this database has a migration from another branch. For a fresh one: ./local reset"
            ) from None
        raise


def _has_database(checkout: Checkout) -> bool:
    """Only one that our note says was finished. A database without a note belonged to
    an earlier folder of the same name."""
    return (
        _about_file(checkout).exists()
        and bool(_about_database(checkout).get("ready"))
        and postgres.exists(checkout.database())
    )


def _about_file(checkout: Checkout) -> Path:
    return checkout.run_dir / "database.json"


def _about_database(checkout: Checkout) -> dict[str, Any]:
    about: dict[str, Any] = json.loads(_about_file(checkout).read_text())
    return about


def _sample_in_use(checkout: Checkout) -> str:
    return str(_about_database(checkout)["sample"]) if _about_file(checkout).exists() else "public"


def _days(about: dict[str, Any]) -> str:
    age = sample.age_in_days(about)
    return f"{age} day{'' if age == 1 else 's'}"


def _flags_file(checkout: Checkout) -> Path:
    return checkout.run_dir / "flags"


def _flags(checkout: Checkout) -> dict[str, str]:
    file = _flags_file(checkout)
    return environment.read_env_file(file) if file.exists() else {}


def _print_edited_migrations(checkout: Checkout) -> None:
    for file in migration_log.changed_since_it_ran(checkout.database()):
        if template.reset_runs(file):
            print(f"migration  {file} changed after it ran here, and will not run again: ./local reset")
        else:
            print(f"migration  {file} is on main, so this edit of it never runs: write a new migration")


def _print_addresses(checkout: Checkout) -> None:
    ports = checkout.ports()
    print(f"app        http://127.0.0.1:{ports.frontend}")
    print(f"sign in    http://127.0.0.1:{ports.frontend}/__local")
    print(f"backend    http://127.0.0.1:{ports.backend}/docs")
    print(f"logs       {servers.log_file(checkout, '*')}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="./local", description="The whole app on this machine.")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    def command(name: str, action: Any, text: str) -> argparse.ArgumentParser:
        added = commands.add_parser(name, help=text, description=text)
        added.set_defaults(action=action)
        return added

    with_jobs = command("up", up, "Install, build the database, start both servers")
    with_jobs.add_argument("--sample", choices=("public", "invented"), help="which jobs; starts over")
    with_jobs.add_argument("--refresh", action="store_true", help="copy today's public jobs; starts over")
    with_jobs.add_argument(
        "--flag", action="append", default=[], metavar="NAME", help="turn a feature switch on; see flags"
    )
    command("down", down, "Stop this copy's servers")
    again = command("reset", reset, "A fresh database, then up")
    again.add_argument(
        "--sample", choices=("public", "invented"), help="which jobs (default: the same again)"
    )
    again.set_defaults(flag=[])
    command("status", status, "What runs, and where the jobs come from")
    signing = command("sign-in", sign_in, "Print a link that signs you in")
    signing.add_argument("kind", choices=KINDS)
    signing.add_argument("--to", help="the page to land on")
    signing.add_argument("--token", action="store_true", help="print a token for curl instead")
    works = command("run", run, "Do one piece of background work now").add_subparsers(
        dest="work", required=True, metavar="WORK"
    )
    board = works.add_parser("board", help="read one company's real job board")
    board.add_argument("name", metavar="COMPANY", help="its id, for example ramp")
    board.add_argument(
        "--answer", metavar="FILE|empty|error", help="pretend that the board answered this instead"
    )
    works.add_parser("scraper", help="run one scraper for a few jobs").add_argument(
        "name", choices=SCRAPERS
    )
    works.add_parser("digest", help="send today's email digest, to disk")
    command("smoke", smoke, "Is the running app up? Not a check of your changes").add_argument(
        "file", nargs="?", help="your own browser check instead; start from dev/local/example.spec.ts"
    )
    command("flags", list_flags, "List the feature switches, and which are on")
    command("env", env, "Print the database addresses, for running tests by hand").add_argument(
        "--section", choices=SECTIONS, help="the addresses of an e2e section instead"
    )
    checking = command("check", check.main, "Before a push: run what your changes could have broken")
    checking.add_argument("--all", action="store_true", help="run every free check")
    checking.add_argument("--list", action="store_true", help="only say what would run")
    command("e2e", lambda registry, args: e2e.main(registry, args.rest), "Run an end-to-end section").add_argument(
        "rest", nargs=argparse.REMAINDER, metavar="SECTION [--help]"
    )
    command("clean", clean, "Drop what deleted worktrees left behind").add_argument(
        "--yes", action="store_true", help="do it, not only list it"
    )
    return parser


def main(arguments: list[str]) -> int:
    if arguments == ["help"]:
        arguments = ["--help"]
    args = _parser().parse_args(arguments)
    # Two at once in one folder would drop each other's database.
    one_at_a_time = args.action in (up, reset, down)
    try:
        with locked(f"checkout-{key_of(REPO)}") if one_at_a_time else contextlib.nullcontext():
            return int(args.action(Registry(), args) or 0)
    except (postgres.Failure, urllib.error.URLError) as failure:
        print(f"error: {failure}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
