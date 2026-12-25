"""claude_auth.sh: the Claude sign-in helper the health-watch wrapper sources.

The wrapper runs `claude -p` unattended. The helper loads a long-lived token
from the Keychain (never exporting an empty one), warns before the claude.ai
sign-in ends, and names the cause of a failed run. Exercised through `sh` with
stub `security` and `claude` binaries; no real Keychain, no real claude.
"""
import json
import os
import stat
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

HELPER = Path(__file__).resolve().parents[2] / "health_watch" / "claude_auth.sh"


def executable(path: Path, body: str) -> Path:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return path


@pytest.fixture
def helper(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "security-calls.txt"

    def security(body):
        executable(bin_dir / "security", f'#!/bin/sh\necho "$@" >> "{calls}"\n{body}\n')

    def run(script, env=None):
        full = {k: v for k, v in os.environ.items() if k != "CLAUDE_CODE_OAUTH_TOKEN"}
        full.update({"PATH": f"{bin_dir}:{os.environ['PATH']}", **(env or {})})
        return subprocess.run(["sh", "-c", f'set -u; . "{HELPER}"; {script}'],
                              cwd=tmp_path, capture_output=True, text=True, env=full)

    run.security, run.calls, run.bin_dir, run.tmp = security, calls, bin_dir, tmp_path
    return run


SHOW = 'load_claude_oauth_token; echo "rc=$? token=${CLAUDE_CODE_OAUTH_TOKEN-unset}"'


def test_no_keychain_item_exports_nothing(helper):
    helper.security('echo "security: The specified item could not be found in the keychain." >&2; exit 44')
    out = helper(SHOW)
    assert out.stdout.strip() == "rc=1 token=unset"
    assert "-s claude-code-oauth-token -w" in helper.calls.read_text()


def test_empty_keychain_value_is_never_exported(helper):
    helper.security('echo ""')
    assert helper(SHOW).stdout.strip() == "rc=1 token=unset"


def test_token_found_is_exported_to_child_processes_and_never_printed(helper):
    helper.security('echo "sk-ant-oat01-test-token"')
    out = helper('load_claude_oauth_token >helper-output 2>&1; echo "rc=$?"; '
                 'sh -c \'echo "child=$CLAUDE_CODE_OAUTH_TOKEN"\'')
    assert out.stdout.splitlines() == ["rc=0", "child=sk-ant-oat01-test-token"]
    assert (helper.tmp / "helper-output").read_text() == ""


def test_token_already_in_environment_is_kept_without_a_keychain_lookup(helper):
    helper.security('echo "from-keychain"')
    out = helper(SHOW, env={"CLAUDE_CODE_OAUTH_TOKEN": "from-env"})
    assert out.stdout.strip() == "rc=0 token=from-env"
    assert not helper.calls.exists()


def stub_claude(helper, expires_at=None, raw=None):
    status = raw if raw is not None else json.dumps(
        {"loggedIn": True, "authMethod": "claude.ai",
         "loginExpiresAt": expires_at.isoformat(timespec="milliseconds").replace("+00:00", "Z")})
    status_file = helper.tmp / "status.json"
    status_file.write_text(status)
    return executable(helper.bin_dir / "claude",
                      f'#!/bin/sh\n[ "$1 $2" = "auth status" ] || exit 9\ncat "{status_file}"\n')


def expiring(helper, claude):
    out = helper(f'claude_login_expiring_within "{claude}" 72; echo "rc=$?"')
    return out.stdout.split()


def test_sign_in_ending_within_the_window_reports_hours_left(helper):
    claude = stub_claude(helper, datetime.now(timezone.utc) + timedelta(hours=44, minutes=30))
    assert expiring(helper, claude) == ["44", "rc=0"]


def test_sign_in_ending_later_than_the_window_is_quiet(helper):
    claude = stub_claude(helper, datetime.now(timezone.utc) + timedelta(days=20))
    assert expiring(helper, claude) == ["rc=1"]


def test_sign_in_that_already_ended_is_left_to_the_failure_text(helper):
    claude = stub_claude(helper, datetime.now(timezone.utc) - timedelta(hours=2))
    assert expiring(helper, claude) == ["rc=1"]


@pytest.mark.parametrize("raw", ["", "not json", json.dumps({"loggedIn": True}),
                                 json.dumps({"loginExpiresAt": "next tuesday"})])
def test_unreadable_auth_status_never_warns(helper, raw):
    assert expiring(helper, stub_claude(helper, raw=raw)) == ["rc=1"]


def test_missing_claude_binary_never_warns(helper):
    assert expiring(helper, helper.tmp / "no-such-claude") == ["rc=1"]


def reason(helper, stdout_text, stderr_text=""):
    (helper.tmp / "out").write_text(stdout_text)
    (helper.tmp / "err").write_text(stderr_text)
    out = helper('claude_failure_reason out err; echo "rc=$?"')
    return out.stdout.strip()


def test_failure_reason_names_an_expired_sign_in(helper):
    assert reason(helper, "Failed to authenticate: OAuth session expired and could not be refreshed\n") == (
        "Claude auth expired - run claude setup-token\nrc=0")


def test_failure_reason_names_a_usage_limit_and_when_it_resets(helper):
    assert reason(helper, "You've hit your 5-hour limit · resets 5:20pm (America/Chicago)\n") == (
        "Claude usage limit hit (5-hour limit · resets 5:20pm (America/Chicago))\nrc=0")


def test_failure_reason_ignores_the_routine_sign_in_warning(helper):
    warning = ("Warning: this sign-in can end at any time from now until 2026-12-13. Renewing it "
               "does not move that date. Run claude auth login now, or use claude setup-token "
               "for unattended jobs.\n")
    assert reason(helper, "", warning) == "rc=1"


def test_failure_reason_names_a_rejected_token(helper):
    assert reason(helper, "API Error: 401 OAuth token has expired. Run claude setup-token.\n") == (
        "Claude auth expired - run claude setup-token\nrc=0")


@pytest.mark.parametrize("summary", [
    "Checked Workday OAuth token refresh: fine. Heartbeat skipped.\n",
    "SendBlue answered: Invalid API key for this vendor.\n",
])
def test_failure_reason_does_not_read_an_agent_summary_as_an_auth_failure(helper, summary):
    assert reason(helper, summary) == "rc=1"


def test_failure_reason_names_claudes_invalid_key_error(helper):
    assert reason(helper, "Invalid API key · Please run /login\n") == (
        "Claude auth expired - run claude setup-token\nrc=0")
