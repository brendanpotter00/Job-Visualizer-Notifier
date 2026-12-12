# Claude sign-in helpers for the launchd wrappers. SOURCED, never executed:
#   . scripts/health_watch/claude_auth.sh
# Shared by scripts/health_watch/wrapper.sh and scripts/north_star_loop/wrapper.sh
# so the two cannot drift. POSIX sh; every function is safe under `set -u`.
#
# Why: `claude -p` under launchd used the interactive claude.ai sign-in, which
# ends about every 30 days (2026-10-15/16: 21h blind, 2026-11-14, 2026-12-13).
# A long-lived `claude setup-token` token kept in the macOS Keychain replaces it.
# One-time setup: scripts/health_watch/README.md, "Claude sign-in".
#
# Never print the token: not to stdout, not to the logs.

CLAUDE_TOKEN_KEYCHAIN_SERVICE="claude-code-oauth-token"

# Run "$@", killed after $1 seconds, so a hung lookup can never wedge a wrapper
# before its own timeout starts.
_claude_auth_timeout() {
  _cat_secs="$1"; shift
  perl -e 'alarm shift; exec @ARGV or exit 127' "$_cat_secs" "$@"
}

# Export CLAUDE_CODE_OAUTH_TOKEN from the Keychain. Returns 0 when a token is
# set (already in the environment, or found and non-empty), 1 otherwise. On 1
# nothing is exported, so claude falls back to the stored claude.ai sign-in.
# A locked keychain (e.g. after a reboot, before login) is just a failed lookup.
load_claude_oauth_token() {
  [ -n "${CLAUDE_CODE_OAUTH_TOKEN:-}" ] && return 0
  _cat_token=$(_claude_auth_timeout 10 security find-generic-password \
    -s "$CLAUDE_TOKEN_KEYCHAIN_SERVICE" -w 2>/dev/null) || _cat_token=""
  if [ -n "$_cat_token" ]; then
    CLAUDE_CODE_OAUTH_TOKEN="$_cat_token"
    export CLAUDE_CODE_OAUTH_TOKEN
    unset _cat_token
    return 0
  fi
  unset _cat_token
  return 1
}

# $1 = claude binary, $2 = window in hours. Prints the whole hours left on the
# stored claude.ai sign-in and returns 0 only when it ends within the window
# and has not ended yet. Any failure to read or parse `claude auth status`
# returns 1 and prints nothing: no warning is better than a wrong one.
claude_login_expiring_within() {
  _cat_hours=$(_claude_auth_timeout 30 "$1" auth status 2>/dev/null | python3 -c '
import json, sys, time
from datetime import datetime
expires = json.load(sys.stdin)["loginExpiresAt"]
ts = datetime.fromisoformat(expires.replace("Z", "+00:00")).timestamp()
print(int((ts - time.time()) // 3600))
' 2>/dev/null) || return 1
  case "$_cat_hours" in ''|-*|*[!0-9]*) return 1 ;; esac
  [ "$_cat_hours" -lt "$2" ] || return 1
  echo "$_cat_hours"
}

# Read a failed run's captured output (file arguments) and print a short
# reason for the failure text. Returns 1 when no known cause matches.
claude_failure_reason() {
  # Only claude's own error shapes, so an agent summary that mentions OAuth or
  # a vendor's API key is never read as our sign-in failing.
  if grep -Eqs 'Failed to authenticate|OAuth session expired|OAuth token (has )?(expired|been revoked|revoked)|Invalid API key.*/login|authentication_error' "$@"; then
    echo "Claude auth expired - run claude setup-token"
    return 0
  fi
  # "You've hit your 5-hour limit · resets 5:20pm (America/Chicago)"
  _cat_limit=$(grep -Ehos 'hit your [^.]*limit.*' "$@" | head -1 | sed 's/^hit your //')
  if [ -n "$_cat_limit" ]; then
    echo "Claude usage limit hit ($_cat_limit)"
    return 0
  fi
  return 1
}
