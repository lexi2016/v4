#!/bin/sh
set -eu
cd "$(dirname "$0")"
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 OMP_NUM_THREADS=1
: "${PANEL_PYTHON:?}" "${BREADTH:?}" "${PATHS:?}" "${OLDNAV:?}" "${NEWNAV:?}" "${OUT:?}"
"$PANEL_PYTHON" -B run.py --market "$BREADTH" --paths "$PATHS" --old "$OLDNAV" --other "$NEWNAV" --out "$OUT"
"$PANEL_PYTHON" -B summarize.py "$OUT"
