#!/bin/bash
set -euo pipefail
exec /usr/bin/python3 -I "$(dirname "$(readlink -f "$0")")/install.py" "$@"
