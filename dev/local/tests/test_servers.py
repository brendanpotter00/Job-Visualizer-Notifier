import subprocess
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from dev.local import checkout, install, servers
from dev.local.checkout import Checkout, Registry
from dev.local.postgres import Failure


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setattr(checkout, "CACHE", tmp_path)
    return Registry(tmp_path / "slots.json")


@pytest.fixture
def process():
    started = subprocess.Popen(["sleep", "60"], start_new_session=True)
    yield started
    started.kill()
    started.wait()


def _record(registry: Registry, group: int, started: str) -> str:
    key = registry.checkout(Path("/repos/one")).key
    with registry.edit() as records:
        records[key]["processes"] = {"backend": {"group": group, "started": started}}
    return key


def test_stop_ends_what_was_recorded(registry, process):
    key = _record(registry, process.pid, servers._started(process.pid))
    assert servers.running(registry, key) == ["backend"]
    assert servers.stop(registry, key) == ["backend"]
    assert process.wait(timeout=5) != 0
    assert servers.running(registry, key) == []


def test_stop_leaves_a_process_alone_that_got_the_same_id_later(registry, process):
    key = _record(registry, process.pid, "Thu Jan  1 00:00:00 1970")
    assert servers.stop(registry, key) == []
    time.sleep(0.1)
    assert process.poll() is None


def test_the_folder_settings_are_read_from_must_be_empty(tmp_path):
    copy = Checkout(tmp_path, 0)
    cwd = servers.empty_cwd(copy)
    (cwd / ".env.local").write_text("DATABASE_URL=elsewhere")
    with pytest.raises(Failure, match="must stay empty"):
        servers.empty_cwd(copy)


def test_an_old_node_on_the_path_is_passed_over(tmp_path, monkeypatch):
    def fake_node(folder: Path, version: str) -> Path:
        folder.mkdir(parents=True)
        (folder / "node").write_text(f"#!/bin/sh\necho {version}\n")
        (folder / "node").chmod(0o755)
        return folder

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("PATH", str(fake_node(tmp_path / "bin", "v22.1.0")))
    with pytest.raises(Failure, match="Node 22.13"):
        install.node()
    fake_node(tmp_path / ".nvm/versions/node/v22.9.0/bin", "v22.9.0")
    newest = fake_node(tmp_path / ".nvm/versions/node/v22.14.0/bin", "v22.14.0")
    assert install.node() == newest


def test_a_start_time_one_second_off_is_the_same_process(process):
    started = datetime.strptime(servers._started(process.pid), "%a %b %d %H:%M:%S %Y")
    for seconds, alive in ((1, True), (60, False)):
        recorded = (started + timedelta(seconds=seconds)).strftime("%a %b %d %H:%M:%S %Y")
        assert servers.is_alive({"group": process.pid, "started": recorded}) is alive
