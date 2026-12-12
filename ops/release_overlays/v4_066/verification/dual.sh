t=$(mktemp -d "$W/dual.XXXXXX")
export TMPDIR="$t" PYTHONPATH="$A:$W/../TOP200_HUB/03_ISOLATED_STAGING" PYTHONDONTWRITEBYTECODE=1
cd "$t"
sandbox-exec -p "(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (literal \"/dev/null\")(subpath \"$t\"))" "$PANEL_PYTHON" -B -m pytest -q -s -p no:cacheprovider --tb=short "$O/tests/test_dualcore.py"
