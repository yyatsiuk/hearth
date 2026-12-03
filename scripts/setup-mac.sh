#!/bin/bash
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$root"

[[ $(uname -s) == Darwin ]] || { echo "This setup script requires macOS." >&2; exit 1; }
command -v uv >/dev/null || { echo "Install uv: https://docs.astral.sh/uv/" >&2; exit 1; }

# Only a development checkout needs lint, type-check and test tools.
group=(--no-dev)
if [[ ${1:-} == --dev ]]; then
    group=(--group dev)
    shift
fi
uv sync --frozen --compile-bytecode "${group[@]}"
exec uv run --no-sync hearth setup "$@"
