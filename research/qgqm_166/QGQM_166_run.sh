#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
export OPENBLAS_NUM_THREADS=1 VECLIB_MAXIMUM_THREADS=1 OMP_NUM_THREADS=1
: "${PANEL_PYTHON:?}"
mode=${1:-test}
files=""
case "$mode" in
 run|attest|diagnostics) : "${DAILY:?}" "${EOD:?}"
 files="(literal \"$DAILY\") (literal \"$EOD\")"
 shasum -a 256 -c QGQM_166_LOCK.txt ;;
 test|verify|check) ;;
 *) exit 2 ;;
esac
profile="(version 1)(allow default)(deny network*)(deny file-read-data (subpath \"/Users\")(subpath \"/Volumes\"))(deny file-write*)
(allow file-read-data (subpath \"/System\")(subpath \"/usr\")(subpath \"/private/etc\")(subpath \"/dev\")
(subpath \"$HOME/Library/Application Support/com.lexi.v4.local/runtime\")(subpath \"$PWD\") $files)
(allow file-write* (subpath \"$PWD\") (literal \"/dev/null\"))"
entry=QGQM_166_main.py
case "$mode" in attest|diagnostics|check) entry="QGQM_166_${mode}.py" ;; esac
exec sandbox-exec -p "$profile" "$PANEL_PYTHON" -E -s -B "$entry" "$mode"
