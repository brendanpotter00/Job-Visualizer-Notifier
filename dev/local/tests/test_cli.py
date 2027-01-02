import json
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from dev.local import cli, environment, install, postgres, servers
from dev.local.checkout import REPO, Checkout, Registry


@pytest.mark.parametrize(
    ("note", "counts"), [({"ready": True}, True), ({"ready": False}, False), ({}, False), (None, False)]
)
def test_a_half_made_database_is_made_again(tmp_path, monkeypatch, note, counts):
    monkeypatch.setattr(postgres, "exists", lambda _: True)
    copy = Checkout(tmp_path, 0)
    if note is not None:
        copy.run_dir.mkdir(parents=True)
        (copy.run_dir / "database.json").write_text(json.dumps({"sample": "invented", **note}))
    assert cli._has_database(copy) is counts


@pytest.mark.parametrize(
    "command", [("dev.local.prepare", "new"), ("dev.local.load_sample", "dev/local/invented_sample.json")]
)
def test_by_hand_they_refuse_a_database_that_is_not_ours(tmp_path, command):
    """They rewrite every job and account, and can be started without ./local."""
    module, argument = command
    answer = subprocess.run(
        [sys.executable, "-m", module, str(REPO / argument)],
        cwd=tmp_path,
        env={
            "PATH": os.defpath,
            "PYTHONPATH": os.pathsep.join([str(REPO / "src" / "backend"), str(REPO)]),
            # Nothing listens here, so a missing check cannot do harm either.
            "DATABASE_URL": "postgresql://nobody@127.0.0.1:9/jobscraper",
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert "'jobscraper' is not one of ours" in answer.stderr


@pytest.mark.parametrize(
    ("options", "made"),
    [
        (["--refresh"], ("public", True)),
        (["--sample", "public", "--refresh"], ("public", True)),
        (["--sample", "invented"], ("invented", False)),
    ],
)
def test_refresh_means_the_public_jobs(tmp_path, monkeypatch, options, made):
    """Even in a copy that uses the invented ones."""

    class Made(Exception):
        pass

    def new_database(_, kind, *, refresh):
        raise Made(kind, refresh)

    copy = Checkout(tmp_path, 0)
    copy.run_dir.mkdir(parents=True)
    (copy.run_dir / "database.json").write_text(json.dumps({"sample": "invented", "ready": True}))
    monkeypatch.setattr(install, "ensure", lambda: None)
    monkeypatch.setattr(postgres, "start", lambda: None)
    monkeypatch.setattr(servers, "stop", lambda *_: [])
    monkeypatch.setattr(cli, "_new_database", new_database)
    with pytest.raises(Made) as answer:
        cli.up(SimpleNamespace(checkout=lambda: copy), cli._parser().parse_args(["up", *options]))
    assert answer.value.args == made


def test_refresh_does_not_go_with_the_invented_jobs(monkeypatch, capsys):
    monkeypatch.setattr(install, "ensure", lambda: pytest.fail("it went on"))
    assert cli.main(["up", "--sample", "invented", "--refresh"]) == 2
    assert "--refresh" in capsys.readouterr().err


def test_env_prints_only_what_a_shell_can_read(tmp_path, monkeypatch, capsys):
    """Also when Docker has to be started first."""
    docker_info = iter([1, 0])

    def docker(*args, **_):
        code = next(docker_info) if args == ("info",) else 0
        return subprocess.CompletedProcess(args, code, stdout="running", stderr="")

    monkeypatch.setattr(postgres, "_docker", docker)
    monkeypatch.setattr(postgres, "sys", SimpleNamespace(platform="darwin", stderr=sys.stderr))
    monkeypatch.setattr(postgres, "subprocess", SimpleNamespace(run=lambda *_, **__: None))
    monkeypatch.setattr(postgres, "time", SimpleNamespace(sleep=lambda _: None))
    monkeypatch.setattr(postgres, "exists", lambda _: True)
    registry = Registry(tmp_path / "slots.json")
    cli.env(registry, cli._parser().parse_args(["env"]))

    copy = registry.checkout()
    printed = capsys.readouterr()
    assert printed.out.splitlines() == [
        f"export E2E_FRONTEND_URL=http://127.0.0.1:{copy.ports().frontend}",
        f"export DATABASE_URL={environment.database_url(copy.database())}",
        f"export TEST_DATABASE_URL={environment.database_url(copy.tests_database)}",
    ]
    assert "Starting Docker" in printed.err
