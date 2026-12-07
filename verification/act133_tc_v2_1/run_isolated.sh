#!/bin/sh
set -eu
phase="${1:?requires selftest, canary, stage1 or stage2}"
case "$phase" in selftest|canary|stage1|stage2) ;; *) exit 64 ;; esac

writer="$(CDPATH= cd -- "$(dirname "$0")" && pwd -P)"
task="$(dirname "$writer")"
runs="$(dirname "$task")"
workroot="$(dirname "$(dirname "$runs")")"
original="$runs/V4_POOL_20Y_PROP_QFQ_20261207"
python="$workroot/v4_app/.venv/bin/python"
plan="$writer/$phase.sb"

cat > "$plan" <<EOF
(version 1)
(allow default)
(deny network*)
(deny file-read-data (subpath "$runs"))
(deny file-read-data (subpath "$workroot/v4_app/artifacts"))
(deny file-read-data (subpath "$HOME/Library/Application Support/com.lexi.v35.local/state"))
(deny file-read-data (subpath "$HOME/Library/Application Support/com.lexi.v4.local/state"))
(deny file-write* (subpath "$workroot"))
(allow file-read-data (subpath "$writer") (subpath "$task/controller"))
(allow file-read-data (literal "$task/output/TC_V2_1_GOLD_BRICK_YELLOW_FROZEN_DICT_20261207.json"))
(allow file-read-data (literal "$original/PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet"))
(allow file-read-data (literal "$original/PK20Y_PROP_QFQ_COMMON_POOL_2006_2026.parquet"))
(allow file-read-data (literal "$original/CHECKPOINT_PRE2006_WARMUP.parquet"))
(allow file-read-data (literal "$workroot/Z哥方法论/llm_wiki/sources/ten_charts/formula/ACTIVE_MA_USER_20261021.txt"))
(allow file-write* (subpath "$writer") (subpath "$task/output"))
EOF
if [ "$phase" = stage2 ]; then
    cat >> "$plan" <<EOF
(allow file-read-data (subpath "$task/output"))
(allow file-read-data (literal "$original/TC_ACT129_V15_PROP_QFQ_DAILY_SCORES_2006_2026.parquet"))
(allow file-read-data (literal "$original/PK20Y_PROP_QFQ_BREADTH.csv"))
(allow file-read-data (literal "$original/TC20Y_PROP_QFQ_DAILY_ROUTING.csv"))
EOF
fi

export ACT133_ISOLATION_PHASE="$phase"
export OPENBLAS_NUM_THREADS=1
export OMP_NUM_THREADS=1
export VECLIB_MAXIMUM_THREADS=1
export ARROW_NUM_THREADS=4
exec /usr/bin/sandbox-exec -f "$plan" "$python" -B -s "$writer/act133.py" "$phase"
