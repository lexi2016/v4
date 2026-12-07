"""Append the omitted frozen B-factor OOS deciles after validating the official pass."""
from __future__ import annotations

import argparse
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "research"))
import run_w4
import run_w4_stage2 as stage2
from w4_core import decile_scorecard, deciles

APPEND_CSV = ROOT / "evidence/RESID_MOM_DECILES_OOS_B_APPEND.csv"
APPEND_RECEIPT = ROOT / "evidence/W4_OOS_B_DECILE_APPEND_RECEIPT.json"
MAIN_DECILE = ROOT / "evidence/RESID_MOM_DECILES_OOS.csv"
STAGE2_RECEIPT = ROOT / "evidence/W4_OOS_SINGLE_PASS_RECEIPT.json"


def digest(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def validate_original_pass() -> tuple[dict, dict, str]:
    if not STAGE2_RECEIPT.is_file() or not MAIN_DECILE.is_file():
        raise ValueError("W4_OFFICIAL_OOS_RECEIPT_AND_DECILES_REQUIRED")
    lock, winner = stage2.verify_lock()
    receipt_sha = digest(STAGE2_RECEIPT)
    receipt = json.loads(STAGE2_RECEIPT.read_bytes())
    if (receipt.get("status") != "OOS_SINGLE_PASS_COMPLETE"
            or receipt.get("assessment") != "REVEALED_DEV_OOT_2022_2026"
            or receipt.get("opened_after_is_lock") is not True
            or receipt.get("lock_sha256") != digest(stage2.LOCK_PATH)
            or receipt.get("is_result_sha256") != digest(stage2.IS_RESULTS)
            or receipt.get("oos_sessions") != 1192
            or receipt.get("oos_start") != "2022-01-04"
            or receipt.get("oos_end") != "2026-12-04"
            or receipt.get("FIT") != 0
            or receipt.get("RESEARCH_ONLY") is not True
            or receipt.get("orders_sent") is not False):
        raise ValueError("W4_OFFICIAL_OOS_RECEIPT_SCOPE_OR_STATUS_INVALID")
    if receipt.get("IS_2022_plus_read_bytes") != 0:
        raise ValueError("W4_IS_POST_CUTOFF_BYTES_NOT_ZERO")
    declared = receipt.get("output_sha256", {})
    for name in ("RESID_MOM_DECILES_OOS.csv", "GROUP_PK_SCORECARD_OOS.csv",
                 "INCREMENTAL_VS_B1_OLD28_OOS.csv", "INCREMENTAL_VS_B1_OLD28_OOS_DAILY.csv"):
        path = ROOT / "evidence" / name
        if not path.is_file() or declared.get(name) != digest(path):
            raise ValueError(f"W4_OFFICIAL_OOS_OUTPUT_HASH_INVALID:{name}")
    prior = pd.read_csv(MAIN_DECILE)
    expected_a = (prior["split"].eq("OOS") & prior["resid_variant"].eq("A"))
    if len(prior) != 300 or not expected_a.all():
        raise ValueError("W4_OFFICIAL_OOS_DECILE_FILE_NOT_EXACT_A_300_ROWS")
    if APPEND_CSV.exists() or APPEND_RECEIPT.exists():
        raise ValueError("W4_OOS_B_APPEND_ALREADY_EXISTS_OR_PARTIAL")
    return lock, receipt, receipt_sha


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="store_true")
    args = parser.parse_args()
    if not args.run:
        raise SystemExit("Pass --run to append frozen B-factor OOS deciles.")

    lock, original_receipt, original_receipt_sha = validate_original_pass()
    b_definition = lock.get("rule_interpretations", {}).get("factor_layer", "")
    if "B t-59..t-5 >=40" not in b_definition:
        raise ValueError("W4_LOCKED_RESID_B_DEFINITION_NOT_CONFIRMED")

    # The original official pass and its lock have been verified before opening OOS.
    manifest, route, tape, flags, label_mod, compute, strategy_modules, baselines = run_w4.load_bound_tape(
        stage2.OOS_MANIFEST, expected_end="2026-12-04", cutoff_end="2026-12-04")
    if (digest(stage2.OOS_MANIFEST) != original_receipt.get("oos_manifest_sha256")
            or {k: v["sha256"] for k, v in manifest["files"].items()}
            != original_receipt.get("oos_inputs_sha256")):
        raise ValueError("W4_OOS_MANIFEST_OR_INPUTS_DIFFER_FROM_OFFICIAL_PASS")

    data = run_w4.matrices(tape, flags, compute, strategy_modules, baselines,
                           start_date="2022-01-04", end_date="2026-12-04")
    first, stop = data["start"], data["stop"]
    outputs = []
    full_benchmarks = None
    views = {
        "SH_SZ_FULL_A_SIGNED_20Y": tape.ohlc_valid & tape.volume_positive,
        "COMMON_POOL_SIGNED_20Y": tape.common_pool,
    }
    for universe, universe_pool in views.items():
        hits, returns, benchmarks, _ = run_w4.build_targets(
            data, label_mod, first=first, stop=stop, universe=universe)
        if universe == "SH_SZ_FULL_A_SIGNED_20Y":
            full_benchmarks = benchmarks
        else:
            benchmarks = full_benchmarks
        b_bucket = deciles(data["resid"]["B"][first:stop], universe_pool[first:stop])
        regimes = data["routes"][first:stop]
        for target, hit in hits.items():
            rows = decile_scorecard(b_bucket, hit, returns, regimes, split="OOS",
                                    paired_benchmarks=benchmarks)
            for row in rows:
                row.update(universe=universe, resid_variant="B", target=target)
            outputs.extend(rows)

    if len(outputs) != 300:
        raise ValueError(f"W4_OOS_B_DECILE_ROW_COUNT_INVALID:{len(outputs)}")
    frame = pd.DataFrame(outputs)
    if (frame["split"].ne("OOS").any() or frame["resid_variant"].ne("B").any()
            or set(frame["universe"]) != set(views)
            or set(frame["target"]) != {"BUYABLE_CLOSE_H2", "BUYABLE_CLOSE_H3",
                                        "NOMINAL_H1", "NOMINAL_H2", "NOMINAL_H3"}):
        raise ValueError("W4_OOS_B_DECILE_DIMENSIONS_INVALID")
    frame.to_csv(APPEND_CSV, index=False)
    if digest(STAGE2_RECEIPT) != original_receipt_sha:
        raise ValueError("W4_ORIGINAL_OOS_RECEIPT_CHANGED_DURING_APPEND")
    receipt = {
        "status": "OOS_B_DECILE_APPEND_COMPLETE",
        "output_sha256": digest(APPEND_CSV),
        "lock_sha256": digest(stage2.LOCK_PATH),
        "oos_sessions": stop - first,
        "initial_oos_receipt_sha256": original_receipt_sha,
        "append_script_sha256": digest(Path(__file__)),
        "is_result_sha256": original_receipt["is_result_sha256"],
        "oos_manifest_sha256": original_receipt["oos_manifest_sha256"],
        "oos_inputs_sha256": original_receipt["oos_inputs_sha256"],
        "official_resid_variant": "A",
        "appended_resid_variant": "B",
        "b_factor_window": "t-59..t-5; N>=40",
        "row_count": len(outputs),
        "same_oos_scope": ["2022-01-04", "2026-12-04"],
        "same_benchmarks_and_labels_as_official_pass": True,
        "FIT": 0,
        "RESEARCH_ONLY": True,
        "orders_sent": False,
        "completed_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
    }
    APPEND_RECEIPT.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == "__main__":
    main()
