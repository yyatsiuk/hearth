#!/bin/bash
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$root"

[[ $(uname -s) == Darwin ]] || { echo "This setup script requires macOS." >&2; exit 1; }
command -v uv >/dev/null || { echo "Install uv: https://docs.astral.sh/uv/" >&2; exit 1; }

uv sync --frozen
exec uv run --frozen hearth setup "$@"
