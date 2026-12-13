#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
: "${DEV:?signed dev directory}" "${BARS:?isolated DEV bars}" "${PANEL_PYTHON:?}"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
PYROOT=$("$PANEL_PYTHON" -B -c 'import sys;print(sys.base_prefix)')
VENV=$("$PANEL_PYTHON" -B -c 'import sys;print(sys.prefix)')
exec /usr/bin/sandbox-exec -D SRC="$PWD/src" -D OUT="$PWD/stats" -D PYROOT="$PYROOT" -D VENV="$VENV" -D BARS="$BARS" -D I="$DEV/intents.csv" -D C="$DEV/coverage.csv" -D D="$DEV/donors.csv" -D PROXY="$PROXY" -D J="$J" -D RAW="$Y/evidence/raw" -f dev.sb "$PANEL_PYTHON" -B -s "$PWD/src/bench.py" "$@"
