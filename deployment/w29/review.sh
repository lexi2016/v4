#!/bin/sh
case "$PWD" in *v4-049-8873*|*com.lexi.v35.local*) echo "FATAL: FORBIDDEN_8873_OR_V35_CWD" >&2; exit 99 ;; esac
set -eu
exec "$(dirname "$0")/run.sh" git -c core.fsmonitor=false status --short --branch -- deployment/w29
