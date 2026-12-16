#!/usr/bin/env bash
# The gates every change must pass, in the order that fails fastest. CI runs this file.
#
#   ./scripts/check.sh          # lint, format, types, unit tests
#   ./scripts/check.sh --fix    # first let ruff fix what it can, then run the gates
#
# Quiet on success: one line per gate. On failure it prints the end of that gate's output
# (all of it in CI) and stops.
set -euo pipefail
cd "$(dirname "$0")/.."

if [[ "${1:-}" == "--fix" ]]; then
  uv run ruff check --fix --quiet . || true
  uv run ruff format --quiet .
fi

gate() {
  local name=$1 output
  shift
  if output=$("$@" 2>&1); then
    echo "ok    $name"
    return
  fi
  echo "FAIL  $name    ($*)"
  if [[ -n "${CI:-}" ]]; then echo "$output"; else echo "$output" | tail -n 60; fi
  exit 1
}

gate "ruff check" uv run ruff check .
gate "ruff format" uv run ruff format --check .
gate "mypy" uv run mypy
gate "mypy linux" uv run mypy --platform linux src
gate "mypy windows" uv run mypy --platform win32 src
gate "pytest" uv run pytest -q -n auto --dist load tests/unit
echo "All gates passed."
