set -eu
cd "${0:A:h}"
export PYTHONDONTWRITEBYTECODE=1 OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
shasum -a 256 -c PLAN.sha256
/usr/bin/time -l sandbox-exec -D OUT="$PWD" -f offline.sb "$PANEL_PYTHON" -B -u "$@"
