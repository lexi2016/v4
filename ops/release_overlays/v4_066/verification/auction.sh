set -eu
t=$(mktemp -d "$W/auction.XXXXXX")
export TMPDIR="$t" PYTHONDONTWRITEBYTECODE=1 HOME="$t"
cd "$t"
sandbox-exec -p "(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (literal \"/dev/null\")(subpath \"$t\"))" "$PANEL_PYTHON" -B "$O/tests/run_stage_tests.py" "$S" "$t/tmp" "$1"
