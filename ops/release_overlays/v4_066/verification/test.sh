set -eu
tmp=$(mktemp -d "$W/test.XXXXXX")
export TMPDIR="$tmp" PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$S" HOME="$tmp"
export BOOT="import stage_center,sys,importlib;import stage_center.hk_stage8 as pkg;pkg.__path__.insert(0,'$O/stage_source/stage_center/hk_stage8');importlib.reload(pkg.rtdata);"
if [ "$1" = before ];then export BOOT="";fi
cd "$tmp"
sandbox-exec -p "(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (literal \"/dev/null\")(subpath \"$tmp\"))" "$PANEL_PYTHON" -B -c "${BOOT}import pytest,sys;sys.exit(pytest.main(['-q','-p','no:cacheprovider','--tb=short','$O/tests/test_lease.py']))" | cat
exit ${PIPESTATUS[0]}
