#!/bin/bash
set -euo pipefail
: "${B:?R07 root}" "${W:?run root}" "${PANEL_PYTHON:?}" "${DEV:?}" "${BARS:?}" "${Y:?}" "${J:?}" "${PROXY:?}"
S=$(cd "$(dirname "$0")" && pwd -P)
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONDONTWRITEBYTECODE=1
cd "$B"
shasum -a 256 -c evidence/input.sha256 >/dev/null
cd "$W/dev"
sed 's/(subpath (param "SRC"))/(subpath (param "SRC")) (subpath (param "EXTRA")) (literal (param "PIT")) (literal (param "CONTROL"))/' "$B/dev.sb" > dev.sb
PYROOT=$("$PANEL_PYTHON" -B -c 'import sys;print(sys.base_prefix)')
VENV=$("$PANEL_PYTHON" -B -c 'import sys;print(sys.prefix)')
exec /usr/bin/sandbox-exec -D SRC="$B/src" -D EXTRA="$S" -D OUT="$W/dev/stats" -D PIT="$A/pit.zip" -D CONTROL="$A/stats/master.csv" -D PYROOT="$PYROOT" -D VENV="$VENV" -D BARS="$BARS" -D I="$DEV/intents.csv" -D C="$DEV/coverage.csv" -D D="$DEV/donors.csv" -D PROXY="$PROXY" -D J="$J" -D RAW="$Y/evidence/raw" -f dev.sb "$PANEL_PYTHON" -I -B "$S/replay.py" "$1"
