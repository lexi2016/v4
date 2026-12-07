#!/bin/zsh
set -eu
writer=${0:A:h}
[[ $# == 1 ]]
panel_python="/Users/lexi/Desktop/学习/v4_app/.venv/bin/python"
case "$1" in
  selftest|stage1|stage2) ;;
  *) print -u2 "Use selftest, stage1, or stage2"; exit 2 ;;
esac
export ACT134B_SANDBOX_VERB=$1
export PYTHONNOUSERSITE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
"$panel_python" -B "$writer/profile.py" "$1"
exec /usr/bin/sandbox-exec -f "$writer/runtime_$1.sb" "$panel_python" -B "$writer/act134b.py" "$1"
