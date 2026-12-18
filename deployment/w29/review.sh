#!/bin/sh
case "$PWD" in *v4-049-8873*|*com.lexi.v35.local*) echo "FATAL: FORBIDDEN_8873_OR_V35_CWD" >&2; exit 99 ;; esac
set -eu
case "$(pwd -P)" in *v4-049-8873*|*com.lexi.v35.local*|*/v4_app|*/v4_app/*) echo "FATAL: FORBIDDEN_8873_OR_V35_CWD" >&2; exit 99 ;; esac
root="$HOME/Desktop/学习/agents调试/_active_runs/W29_R02_18874_20261218/repo"
cd -P "$root"
test "$(pwd -P)" = "$root" && test "$(git rev-parse --show-toplevel)" = "$root" || exit 99
pwd
git rev-parse --show-toplevel
export PYTHONDONTWRITEBYTECODE=1 GIT_OPTIONAL_LOCKS=0
exec git -c core.fsmonitor=false status --short --branch -- deployment/w29 deployment/w29r02
