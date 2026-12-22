#!/usr/bin/env bash
# Convenience wrapper for sotalog.py.
# Uses .venv/ if it exists, otherwise the system python3. All arguments are
# passed through, e.g.:  ./run.sh -d ~/my-logs   or   ./run.sh --load FILE.adi
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
script="$here/sotalog.py"

if [ -x "$here/.venv/bin/python" ]; then
    exec "$here/.venv/bin/python" "$script" "$@"
fi

exec python3 "$script" "$@"
