import json
import os
import subprocess
import sys

import pytest

from dev.local import cli, postgres
from dev.local.checkout import REPO, Checkout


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
