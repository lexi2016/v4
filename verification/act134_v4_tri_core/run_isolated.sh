#!/bin/zsh
set -eu
writer=${0:A:h}
[[ $# == 1 ]]
panel_python="/Users/lexi/Desktop/学习/v4_app/.venv/bin/python"
case "${1:-}" in
  selftest|preflight) profile=preflight ;;
  stage1|stage2)
    profile="runtime_$1"
    "$panel_python" -B "$writer/profile.py" "$1"
    ;;
  *) print -u2 "Use selftest, preflight, stage1, or stage2"; exit 2 ;;
esac
export ACT134_SANDBOX_VERB=$1
export PYTHONNOUSERSITE=1 OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1
exec /usr/bin/sandbox-exec -f "$writer/$profile.sb" "$panel_python" -B "$writer/act134.py" "$1"
