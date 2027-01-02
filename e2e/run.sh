#!/bin/sh
# One end-to-end section: `e2e/run.sh --help` lists them and what each costs.
exec "$(dirname "$0")/../local" e2e "$@"
