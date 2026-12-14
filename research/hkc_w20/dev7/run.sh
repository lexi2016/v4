#!/bin/bash
set -euo pipefail
: "${B:?}" "${W:?}" "${DEV:?}" "${A:?}" "${SRC7:?}" "${PANEL_PYTHON:?}"
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
cd "$B"
shasum -a 256 -c evidence/input.sha256 >/dev/null
cd "$W/dev"
sed 's/(subpath (param "SRC"))/(subpath (param "SRC")) (subpath (param "EXTRA")) (literal (param "PIT"))/' "$B/dev.sb" > dev.sb
PYROOT=$("$PANEL_PYTHON" -B -c 'import sys;print(sys.base_prefix)')
VENV=$("$PANEL_PYTHON" -B -c 'import sys;print(sys.prefix)')
exec /usr/bin/sandbox-exec -D SRC="$B/src" -D EXTRA="$SRC7" -D OUT="$W/dev/stats" -D PIT="$A/pit.zip" -D PYROOT="$PYROOT" -D VENV="$VENV" -D BARS="$BARS" -D I="$DEV/intents.csv" -D C="$DEV/coverage.csv" -D D="$DEV/donors.csv" -D PROXY="$PROXY" -D J="$J" -D RAW="$Y/evidence/raw" -f "$W/dev/dev.sb" "$PANEL_PYTHON" -I -B "$SRC7/dev7/structure.py" "$1"
