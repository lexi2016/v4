set -eu
base=$1
mode=$2
work=$(mktemp -d "$PWD/$mode.XXXXXX")
echo "$work"
profile="(version 1)(allow default)(deny network*)(deny file-write*)(allow file-write* (subpath \"$work\"))"
env -i PATH=/usr/bin:/bin HOME="$work" TMPDIR="$work" PYTHONDONTWRITEBYTECODE=1 BASE="$base" /usr/bin/sandbox-exec -p "$profile" "$PANEL_PYTHON" -B replay.py "$work" "$mode"
