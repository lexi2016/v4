"""One-shot revealed OOS pass, locked to the accepted W4 IS result."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "research"))
import run_w4
from w4_core import decile_scorecard, deciles, group_masks, paired_selection_rows, scorecard

LOCK_PATH = ROOT / "evidence/W4_TOP200_STAGE1_LOCK.json"
IS_RESULTS = ROOT / "evidence/W4_STAGE1_RESULTS.json"
OOS_RECEIPT = ROOT / "evidence/W4_OOS_SINGLE_PASS_RECEIPT.json"
OOS_MANIFEST = ROOT / "input_oos/inputs.json"
DECILE_CSV = ROOT / "evidence/RESID_MOM_DECILES_OOS.csv"
GROUP_CSV = ROOT / "evidence/GROUP_PK_SCORECARD_OOS.csv"
INCREMENT_CSV = ROOT / "evidence/INCREMENTAL_VS_B1_OLD28_OOS.csv"
DAILY_CSV = ROOT / "evidence/INCREMENTAL_VS_B1_OLD28_OOS_DAILY.csv"


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_lock() -> tuple[dict, str]:
    if not LOCK_PATH.is_file() or not IS_RESULTS.is_file():
        raise ValueError("W4_STAGE1_LOCK_AND_RESULTS_REQUIRED")
    lock = json.loads(LOCK_PATH.read_bytes())
    body = dict(lock)
    declared = body.pop("lock_sha256", None)
    actual = hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False,
                                      separators=(",", ":")).encode()).hexdigest()
    if declared != actual or lock.get("status") != "FROZEN_IS_ONLY":
        raise ValueError("W4_LOCK_HASH_OR_STATUS_INVALID")
    result_sha = digest(IS_RESULTS)
    if lock.get("is_result_sha256") != result_sha:
        raise ValueError("W4_LOCK_IS_RESULTS_HASH_MISMATCH")
    code_sha = lock.get("code_sha256", {})
    expected = {
        "research/run_w4.py": digest(ROOT / "research/run_w4.py"),
        "research/w4_core.py": digest(ROOT / "research/w4_core.py"),
        "research/test_w4_core.py": digest(ROOT / "research/test_w4_core.py"),
        "research/run_w4_stage2.py": digest(ROOT / "research/run_w4_stage2.py"),
    }
    if any(code_sha.get(name) != sha for name, sha in expected.items()):
        raise ValueError("W4_STAGE_CODE_SHA_MISMATCH")
    result = json.loads(IS_RESULTS.read_bytes())
    official = result["resid_decision"]["SH_SZ_FULL_A_SIGNED_20Y"]["official_resid_variant"]
    if lock.get("official_resid_variant") != official:
        raise ValueError("W4_LOCK_OFFICIAL_RESID_VARIANT_MISMATCH")
    if lock.get("bj_excluded_from_20y_history") is not True or lock.get("bj_in_breadth_only") is not True:
        raise ValueError("W4_LOCK_UNIVERSE_SCOPE_NOT_FROZEN")
    smoke = json.loads(run_w4.IS_SMOKE.read_bytes())
    if smoke.get("status") != "PASS" or smoke.get("2022_plus_quote_reads_bytes") != 0:
        raise ValueError("W4_LOCKED_SMOKE_OR_ISOLATION_RECEIPT_INVALID")
    witness_path = ROOT / "evidence/stage1_sandbox_witness.json"
    witness = json.loads(witness_path.read_bytes())
    if witness.get("actual_post_2021_bytes_read") != 0 or witness.get("post_2021_footer_bytes_read") != 0:
        raise ValueError("W4_LOCKED_STAGE1_SANDBOX_WITNESS_INVALID")
    universe_smoke_path = ROOT / "evidence/W4_TWO_UNIVERSE_SMOKE_WITNESS.json"
    universe_smoke = json.loads(universe_smoke_path.read_bytes())
    if (universe_smoke.get("status") != "PASS"
            or universe_smoke.get("IS_post_2021_quote_and_footer_bytes") != 0):
        raise ValueError("W4_LOCKED_TWO_UNIVERSE_SMOKE_WITNESS_INVALID")
    return lock, official


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if not args.run:
        raise SystemExit("Pass --run once after the IS lock has been approved.")
    lock, winner = verify_lock()
    if OOS_RECEIPT.exists() or any(path.exists() for path in
                                   (DECILE_CSV, GROUP_CSV, INCREMENT_CSV, DAILY_CSV)):
        raise ValueError("W4_OOS_ALREADY_OPENED_OR_COMPLETED_OR_PARTIAL")
    before = {
        path.name: digest(path)
        for path in (LOCK_PATH, IS_RESULTS, ROOT / "research/run_w4.py",
                     ROOT / "research/w4_core.py", ROOT / "research/test_w4_core.py",
                     ROOT / "research/run_w4_stage2.py")
    }
    # This is the first operation that opens the OOS manifest or its source files.
    manifest, route, tape, flags, label_mod, compute, strategy_modules, baselines = run_w4.load_bound_tape(
        OOS_MANIFEST, expected_end="2026-12-04", cutoff_end="2026-12-04")
    data = run_w4.matrices(tape, flags, compute, strategy_modules, baselines,
                           start_date="2022-01-04", end_date="2026-12-04")
    first, stop = data["start"], data["stop"]
    outputs = {"decile": [], "group": [], "increment": [], "increment_daily": []}
    full_benchmarks = None
    views = {
        "SH_SZ_FULL_A_SIGNED_20Y": tape.ohlc_valid & tape.volume_positive,
        "COMMON_POOL_SIGNED_20Y": tape.common_pool,
    }
    for view_name, view_pool in views.items():
        scoped_pool = view_pool[first:stop]
        features = {key: value[first:stop] for key, value in data["features"].items()}
        regimes = data["routes"][first:stop]
        target_hits, returns, benchmarks, _ = run_w4.build_targets(
            data, label_mod, first=first, stop=stop, universe=view_name)
        if view_name == "SH_SZ_FULL_A_SIGNED_20Y":
            full_benchmarks = benchmarks
        else:
            benchmarks = full_benchmarks
        resid = data["resid"][winner][first:stop]
        bucket = deciles(resid, scoped_pool)
        for target, hit in target_hits.items():
            rows = decile_scorecard(bucket, hit, returns, regimes, split="OOS",
                                    paired_benchmarks=benchmarks)
            for row in rows:
                row.update(universe=view_name, resid_variant=winner, target=target)
            outputs["decile"].extend(rows)
        masks, cells = group_masks(features, scoped_pool, resid, residual_top_cut=.80,
                                   asym_high_reject_cut=.20)
        masks.update(cells)
        for target, hit in target_hits.items():
            rows = scorecard(masks, resid, data["codes"], regimes, hit, returns,
                             random_pool=scoped_pool, paired_benchmarks=benchmarks)
            for row in rows:
                row.update(split="OOS", universe=view_name, resid_variant=winner, target=target)
            outputs["group"].extend(rows)
        for group, mask in masks.items():
            for baseline, rank in data["baseline_rank"].items():
                rank = rank[first:stop]
                pairs = paired_selection_rows(
                    np.isfinite(rank), mask, -rank, resid, data["codes"],
                    target_hits["BUYABLE_CLOSE_H3"], returns, k=5
                )
                date_values = tape.days[first:stop]
                for row, regime_value in zip(pairs, regimes, strict=True):
                    row.update({
                        "split": "OOS", "trade_date": str(date_values[row["day_index"]]),
                        "universe": view_name, "group": group,
                        "baseline": baseline, "regime": regime_value, "top_k": 5,
                        "new_selection_and_top200_hit": row["right_only_hits"],
                    })
                    outputs["increment_daily"].append(row)
                for regime, condition in (
                    ("ALL", np.ones(stop-first, bool)),
                    ("R1", regimes == "R1"),
                    ("NORMAL_R2_R5", np.isin(regimes, ("R2","R3","R4","R5"))),
                ):
                    selected = [row for row, keep in zip(pairs, condition, strict=True) if keep]
                    union = [row for row in selected if row["union"]]
                    item = {
                        "split": "OOS", "universe": view_name, "group": group,
                        "baseline": baseline, "regime": regime, "top_k": 5,
                        "paired_days": len(union),
                        "left_baseline_active_days": sum(row["left_selected"] > 0 for row in selected),
                        "right_group_active_days": sum(row["right_selected"] > 0 for row in selected),
                        "mean_jaccard_on_union_days": (
                            float(np.mean([row["jaccard"] for row in union])) if union else None),
                        "overlap_count": sum(row["intersection"] for row in union),
                        "union_count": sum(row["union"] for row in union),
                        "group_only_top200_hits": sum(row["right_only_hits"] for row in selected),
                        "baseline_only_top200_hits": sum(row["left_only_hits"] for row in selected),
                    }
                    for h, cost in returns:
                        key = f"delta_h{h}_{int(cost*10000)}"
                        vals = [row[key] for row in selected if row.get(key) is not None]
                        item[f"net_increment_h{h}_{int(cost*10000)}bp"] = float(np.mean(vals)) if vals else None
                        item[f"net_increment_h{h}_{int(cost*10000)}bp_n"] = len(vals)
                    outputs["increment"].append(item)
    # Ensure the approved source set and lock were unchanged during the pass.
    if any(digest(path) != value for path, value in (
        (LOCK_PATH, before[LOCK_PATH.name]), (IS_RESULTS, before[IS_RESULTS.name]),
        (ROOT / "research/run_w4.py", before["run_w4.py"]),
        (ROOT / "research/w4_core.py", before["w4_core.py"]),
        (ROOT / "research/test_w4_core.py", before["test_w4_core.py"]),
        (ROOT / "research/run_w4_stage2.py", before["run_w4_stage2.py"]),
    )):
        raise ValueError("W4_STAGE2_LOCKED_SOURCE_CHANGED_DURING_RUN")
    for path, key in ((DECILE_CSV, "decile"), (GROUP_CSV, "group"),
                      (INCREMENT_CSV, "increment"), (DAILY_CSV, "increment_daily")):
        pd.DataFrame(outputs[key]).to_csv(path, index=False)
    receipt = {
        "status": "OOS_SINGLE_PASS_COMPLETE",
        "assessment": "REVEALED_DEV_OOT_2022_2026",
        "opened_after_is_lock": True,
        "lock_sha256": digest(LOCK_PATH),
        "is_result_sha256": digest(IS_RESULTS),
        "oos_manifest_sha256": digest(OOS_MANIFEST),
        "oos_inputs_sha256": {k: v["sha256"] for k, v in manifest["files"].items()},
        "oos_sessions": stop-first, "oos_start": "2022-01-04", "oos_end": "2026-12-04",
        "IS_2022_plus_read_bytes": 0,
        "OOS_opened_after_lock": True,
        "bj_excluded_from_20y_history": True, "bj_in_breadth_only": True,
        "FIT": 0, "RESEARCH_ONLY": True, "orders_sent": False,
        "completed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "rows_written": {name: len(rows) for name, rows in outputs.items()},
        "output_sha256": {path.name: digest(path)
                          for path in (DECILE_CSV, GROUP_CSV, INCREMENT_CSV, DAILY_CSV)},
    }
    OOS_RECEIPT.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == "__main__":
    main()
