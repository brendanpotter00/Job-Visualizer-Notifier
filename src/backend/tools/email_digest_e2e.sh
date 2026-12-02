#!/usr/bin/env bash
# Local end-to-end run of the daily email digest. See
# docs/implementations/emailDigest/E2E.md. Any flags go to the Python runner
# (--help lists them).
set -euo pipefail
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
repo="$(cd "$here/../../.." && pwd)"
py="$repo/.venv/bin/python"
if [ ! -x "$py" ]; then
  py="$(command -v python3)"
fi
exec "$py" "$here/email_digest_e2e.py" "$@"
