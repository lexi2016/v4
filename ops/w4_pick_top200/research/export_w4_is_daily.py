"""Export date-level IS selection overlap using the frozen Stage 1 winner only."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "research"))
import run_w4
from w4_core import group_masks, paired_selection_rows

RESULT = ROOT / "evidence/W4_STAGE1_RESULTS.json"
OUT = ROOT / "evidence/INCREMENTAL_VS_B1_OLD28_IS_DAILY.csv"


def sha(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if not args.run:
        raise SystemExit("Run only after the official Stage 1 result exists.")
    if not RESULT.is_file() or OUT.exists():
        raise ValueError("W4_IS_RESULT_REQUIRED_OR_DAILY_EXPORT_EXISTS")
    result_sha = sha(RESULT)
    result = json.loads(RESULT.read_bytes())
    winner = result["resid_decision"]["SH_SZ_FULL_A_SIGNED_20Y"]["official_resid_variant"]
    manifest, route, tape, flags, label_mod, compute, strategy_modules, baselines = run_w4.load_bound_tape(
        run_w4.IS_MANIFEST, expected_end="2021-12-31", cutoff_end="2021-12-31")
    data = run_w4.matrices(tape, flags, compute, strategy_modules, baselines,
                           start_date="2008-01-02", end_date="2021-12-31")
    first, stop = data["start"], data["stop"]
    hits, returns, _, _ = run_w4.build_targets(
        data, label_mod, first=first, stop=stop, universe="SH_SZ_FULL_A_SIGNED_20Y")
    feature = {k: v[first:stop] for k, v in data["features"].items()}
    pool = (tape.ohlc_valid & tape.volume_positive)[first:stop]
    regimes = data["routes"][first:stop]
    resid = data["resid"][winner][first:stop]
    masks, cells = group_masks(feature, pool, resid, residual_top_cut=.80,
                               asym_high_reject_cut=.20)
    masks.update(cells)
    rows = []
    for group, mask in masks.items():
        for baseline, rank in data["baseline_rank"].items():
            pairs = paired_selection_rows(
                np.isfinite(rank[first:stop]), mask, -rank[first:stop], resid,
                data["codes"], hits["BUYABLE_CLOSE_H3"], returns, k=5)
            for idx, pair in enumerate(pairs):
                row = dict(pair)
                row.update({
                    "split": "IS", "trade_date": str(tape.days[first + idx]),
                    "universe": "SH_SZ_FULL_A_SIGNED_20Y", "group": group,
                    "baseline": baseline, "regime": regimes[idx], "top_k": 5,
                    "new_selection_and_top200_hit": pair["right_only_hits"],
                })
                rows.append(row)
    if sha(RESULT) != result_sha:
        raise ValueError("W4_IS_RESULT_CHANGED_DURING_DAILY_EXPORT")
    pd.DataFrame(rows).to_csv(OUT, index=False)
    receipt = {
        "status": "IS_DAILY_EXPORT_COMPLETE", "split": "IS_ONLY",
        "official_resid_variant": winner,
        "stage1_result_sha256": result_sha,
        "IS_manifest_sha256": sha(run_w4.IS_MANIFEST),
        "IS_input_sha256": {k: v["sha256"] for k, v in manifest["files"].items()},
        "OOS_manifest_opened": False, "OOS_input_bytes_read": 0,
        "rows": len(rows), "output_sha256": sha(OUT),
        "FIT": 0, "RESEARCH_ONLY": True, "orders_sent": False,
    }
    (ROOT / "evidence/INCREMENTAL_VS_B1_OLD28_IS_DAILY_RECEIPT.json").write_text(
        json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == "__main__":
    main()
