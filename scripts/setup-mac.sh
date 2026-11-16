#!/bin/bash
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$root"

fail() { printf '%s\n' "$*" >&2; exit 1; }
[[ $(uname -s) == Darwin ]] || fail "This setup script requires macOS."
command -v uv >/dev/null || fail "Install uv: https://docs.astral.sh/uv/getting-started/installation/"
command -v docker >/dev/null || fail "Install Docker Desktop and start it."
docker compose version >/dev/null 2>&1 || fail "Docker Compose is unavailable; install Docker Desktop."
docker info >/dev/null 2>&1 || fail "Start Docker Desktop, then rerun this script."
command -v openssl >/dev/null || fail "Install openssl to generate the search service secret."

uv sync --frozen

if [[ ! -e .env ]]; then
  umask 077
  port=${HEARTH_SEARXNG_PORT:-8081}
  [[ $port =~ ^[0-9]+$ ]] && (( 10#$port >= 1 && 10#$port <= 65535 )) || fail "Invalid HEARTH_SEARXNG_PORT."
  # noclobber prevents replacing a file another setup process created.
  secret=$(openssl rand -hex 32) || fail "Could not generate a SearXNG secret."
  ( set -o noclobber; printf 'SEARXNG_SECRET=%s\nHEARTH_SEARXNG_PORT=%s\n' "$secret" "$port" > .env ) || fail "Could not create .env; existing files are never overwritten."
  unset secret
else
  port=$(awk -F= '$1 == "HEARTH_SEARXNG_PORT" {print $2}' .env | tail -1)
  port=${port:-8081}
  if [[ -n ${HEARTH_SEARXNG_PORT:-} && $HEARTH_SEARXNG_PORT != "$port" ]]; then
    fail "HEARTH_SEARXNG_PORT differs from .env; change .env deliberately before rerunning."
  fi
fi
[[ $port =~ ^[0-9]+$ ]] && (( 10#$port >= 1 && 10#$port <= 65535 )) || fail "Invalid HEARTH_SEARXNG_PORT in .env."
if ! grep -Eq '^SEARXNG_SECRET=.+$' .env || grep -q '^SEARXNG_SECRET=replace-with-64-hex-characters$' .env; then
  fail "Set a private SEARXNG_SECRET in .env before rerunning; existing files are never overwritten."
fi
export HEARTH_SEARXNG_PORT=$port
expected_url="http://127.0.0.1:$port"
if [[ -n ${HEARTH_SEARCH__SEARXNG_URL:-} && ${HEARTH_SEARCH__SEARXNG_URL%/} != "$expected_url" ]]; then
  fail "HEARTH_SEARCH__SEARXNG_URL must match $expected_url for this setup; update or unset it."
fi
# Compose reads the preserved secret from .env, not a conflicting shell variable.
unset SEARXNG_SECRET

# Persist an alternate port only for a new configuration; never rewrite user settings.
HEARTH_SETUP_PORT=$port uv run python - <<'PY'
import os
from pathlib import Path
from hearth.config import Settings, hearth_home

port = os.environ["HEARTH_SETUP_PORT"]
expected = f"http://127.0.0.1:{port}"
os.environ.pop("HEARTH_SEARCH__SEARXNG_URL", None)
config = hearth_home() / "config.toml"
if not config.exists() and port != "8081":
    config.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with config.open("x", encoding="utf-8") as output:
        output.write(f'[search]\nsearxng_url = "{expected}"\n')
actual = Settings().search.searxng_url.rstrip("/")
if actual != expected:
    raise SystemExit(f"Set search.searxng_url to {expected} in {config}, then rerun setup; existing configuration was preserved.")
PY

uv run python - <<'PY'
import asyncio
from hearth.config import Settings
from hearth.doctor import _chrome_check

check = asyncio.run(_chrome_check(Settings()))
if not check.passed:
    raise SystemExit(f"Chrome: {check.detail}")
print(f"Chrome: {check.detail}")
PY

# A checkout-specific project avoids taking over another checkout's containers.
project="hearth-$(printf '%s' "$root" | cksum | awk '{print $1}')"
if ! docker compose -p "$project" up -d --wait --wait-timeout 120 searxng; then
  fail "Could not start this checkout's SearXNG. Check whether port $port is occupied; choose a free port in .env and update search.searxng_url in Hearth config."
fi
uv run hearth doctor
