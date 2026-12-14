#!/usr/bin/env bash
set -euo pipefail
exec /usr/bin/python3 -I -B "$(dirname -- "$(readlink -f -- "$0")")/install.py" "$@"
