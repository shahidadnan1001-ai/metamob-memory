#!/usr/bin/env bash
# Fast test run: deterministic tests in order (~3 s), then the Claude-calling tests in parallel.
#   scripts/test.sh            all tests
#   scripts/test.sh -x         extra args are passed to both pytest runs
set -euo pipefail
cd "$(dirname "$0")/.."
PY=.venv/bin/python
echo "== deterministic tests (sequential) =="
$PY -m pytest -q -m "not llm" "$@"
echo "== Claude tests (parallel, 6 workers) =="
$PY -m pytest -q -m llm -n 6 "$@"
