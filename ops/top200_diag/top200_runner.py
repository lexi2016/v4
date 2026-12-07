"""Run the diagnostic using physically pure files and frozen signal producers."""

import argparse
import csv
from datetime import date
import json
from pathlib import Path

import numpy as np

from top200_compute import compute, derived_feature_arrays, smoke_support
from top200_stage0 import FIRST, LAST, ROOT, SAFETY, sha
from top200_tape import (STRATEGIES, aligned_tape, b1_source, b3_source, common_factor_arrays,
                         frozen_modules, frozen_w2, pft_source, pure_receipt)

SMOKE_LAST_SIGNAL = date(2008, 1, 15)
SMOKE_LAST_QUOTE = date(2008, 1, 18)
RULES = {
    "nominal": "Outcome d ranks d common pool by C_d/exact-session C_d-1; expose h=1,2,3 and distinct any-hit union.",
    "nominal_any_observation": "Either an actual hit or known exact close pairs at all three outcome dates.",
    "buyable": "Starting D pool; D+1 open to D+h close or high; h=2,3; 30bp per side multiplicative.",
    "known_blocks": "Opening confirmed raw cent one-price up or exit close observed at the verified nominal lower band "
                    "are observable nonmembers, as is a positively identified suspension. Incomplete price or unresolved quote/limit state is unknown.",
    "nominal_return": "D+1 open through labelled close with the same executable quote proxy; h1 same-day mark, "
                      "any-hit uses the common H3 quote proxy.",
    "rank": "Net score descending, exact ties by ts_code ascending. D+3 boundary applies to all horizon labels.",
    "lift": "Same D common pool and decision-level observed labels, then weight random hit probability by "
            "per-day observable selected count. NOMINAL random numerator intersects D common pool.",
    "recall": "Actual ranked seats aligned to each available source day, including legitimate no-pick days.",
    "late_peak": "First highest observed H on a complete D+1..D+20 path; no early NOMINAL hit and first maximum "
                 "at D+5..D+20. D+4 and label/peak maturities recorded separately.",
    "portrait": "Post-label same-D winner/control among D common pool, with two causal snapshots D and D-1. "
                "Controls are observed nonmembers; Effect Size averages each valid winner's same-day "
                "(value-control mean)/sample SD. Report exact pooled sample quantiles within each split.",
    "ohlcv": "Approved B3 valid-stock-bar WHITE=EMA10(EMA10(C)), YELLOW mean of MA14/28/57/114; "
             "pos250 is average-tie closing percentile over 250 valid bars including current. "
             "V/MA20 and AMT20 use exact approved valid bars, q_pool on each feature day's own common pool. "
             "RET and AMP use exact previous market sessions, CLV=(C-L)/(H-L), flat .5; flat upper wick is unknown.",
    "limit": "Frozen B2/B3 opening proxy with raw cents and matching exact previous proportional factor; "
             "daily closing status uses the same nominal board bands and ROUND_HALF_UP, conservative ST ambiguity. "
             "No certified historical ST or executable market order provenance.",
    "tests": "Fixed descriptive comparison cells: IS/OOS by R1–R5, board, strategy, and feature time. "
             "No inference hypotheses or multiple-testing decision are used.",
}


def json_out(path, data):
    with path.open("x", encoding="utf-8") as output:
        json.dump(data, output, indent=2, ensure_ascii=False, allow_nan=False)
        output.write("\n")


def csv_out(path, rows):
    if not rows:
        raise ValueError(f"EMPTY_OUTPUT {path.name}")
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with path.open("x", encoding="utf-8", newline="") as output:
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def stage_smoke(directory):
    receipt = pure_receipt(directory)
    _, modules = frozen_modules()
    tape, flags = aligned_tape(directory, SMOKE_LAST_QUOTE, modules)
    first = int(np.searchsorted(tape.days, np.datetime64(FIRST)))
    end = int(np.searchsorted(tape.days, np.datetime64(SMOKE_LAST_SIGNAL), side="right"))
    evidence = smoke_support(tape, flags, first, end)
    evidence.update(safety=SAFETY, pure_stage0_sha256=sha(directory / "TOP200_STAGE0_PROJECTION_RECEIPT.json"),
                    observed_quote_days=len(tape.days), first_signal=FIRST.isoformat(),
                    last_signal=SMOKE_LAST_SIGNAL.isoformat(), last_quote=SMOKE_LAST_QUOTE.isoformat(),
                    decoded_post_2021_rows=0, stage0_pure_files=len(receipt["outputs"]),
                    gate_definition="Observed same-D common-pool stock x board labels/possible opportunities; "
                    "each board has a ranked denominator on each of the 10 decision days.")
    dst = ROOT / "smoke"
    dst.mkdir(exist_ok=True)
    json_out(dst / "TOP200_SMOKE_RECEIPT.json", evidence)
    print(json.dumps({k: evidence[k] for k in ("status", "effective_denominator_rate",
                                               "observed_stock_board_keys", "expected_stock_board_keys")}), flush=True)
    if evidence["status"] != "PASS":
        raise ValueError("TEN_SESSION_SMOKE_EFFECTIVE_DENOMINATOR_FAIL")


def portfolio_maps(tape, dual):
    by_day = {str(day): i for i, day in enumerate(tape.days)}
    by_code = dict(zip(tape.codes, range(len(tape.codes)), strict=True))
    return {by_day[day]: np.array([by_code[k] for k in codes], dtype=np.int64) for day, codes in dual.items()}


def stage1(directory):
    dst = ROOT / "stage1"
    if dst.exists():
        raise ValueError("STAGE1_ATTEMPT_ALREADY_EXISTS")
    receipt = pure_receipt(directory)
    smoke_path = ROOT / "smoke/TOP200_SMOKE_RECEIPT.json"
    if json.loads(smoke_path.read_bytes())["status"] != "PASS":
        raise ValueError("STAGE1_REQUIRES_SMOKE_PASS")
    dst.mkdir()
    dual, dual_evidence = frozen_w2(directory, ROOT / "TOP200_STAGE0_ANNUAL_SIGNAL_ROSTER.json")
    json_out(dst / "TOP200_IS_DUALCORE_SIGNALS.json", dual)
    json_out(dst / "TOP200_IS_DUALCORE_RECONCILIATION.json", dual_evidence)
    print("Frozen DUALCORE numerical witness complete", flush=True)
    lock, mods = frozen_modules()
    tape, limits = aligned_tape(directory, LAST, mods)
    _, signals, factor = mods
    calc = signals.compute_signals(tape)
    factor_arrays = common_factor_arrays(tape, factor)
    b3, b3_evidence = b3_source(tape, calc, factor_arrays, lock, factor)
    candidates = dict(zip(STRATEGIES, (b1_source(directory, tape), pft_source(directory, tape),
                                      portfolio_maps(tape, dual), b3), strict=True))
    result = {k: {"available_days": len(items), "signal_stock_keys": sum(len(ids) for ids in items.values())}
              for k, items in candidates.items()}
    profiles = derived_feature_arrays(tape, limits, calc, factor_arrays)
    print("Frozen strategies and 16 features complete", json.dumps(result), flush=True)
    hit_rows, portrait_rows = compute(tape, limits, profiles, candidates, split="IS",
                                      start=tape.warmup_sessions, stop=len(tape.days))
    csv_out(dst / "TOP200_IS_HITRATE_DIAG.csv", hit_rows)
    csv_out(dst / "TOP200_IS_PRE_IGNITION_PORTRAIT.csv", portrait_rows)
    outcome = {"status": "IS_RESULTS_COMPLETE_PENDING_INDEPENDENT_LOCK_REVIEW", "safety": SAFETY,
               "scope": "IS_PURE_CONTAINER_INPUTS", "rules": RULES, "source_coverage": result,
               "B3_reconciliation": b3_evidence, "DUALCORE_reconciliation": dual_evidence,
               "sessions": len(tape.days) - tape.warmup_sessions, "warmup_sessions": tape.warmup_sessions,
               "decisions": [str(tape.days[tape.warmup_sessions]), str(tape.days[-1])],
               "opened_post_2021_quote_rows": 0, "pure_stage0_path": str(directory),
               "pure_stage0_sha256": sha(directory / "TOP200_STAGE0_PROJECTION_RECEIPT.json"),
               "declared_annual_physical_inputs": 28, "smoke_receipt_sha256": sha(smoke_path),
               "stage0_files": len(receipt["outputs"]),
               "files": {p.name: {"bytes": p.stat().st_size, "sha256": sha(p)} for p in dst.iterdir()}}
    json_out(dst / "TOP200_STAGE1_RESULTS_RECEIPT.json", outcome)
    print(outcome["status"], flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("smoke", "stage1"))
    args = parser.parse_args()
    (stage_smoke if args.command == "smoke" else stage1)(ROOT / "pure_is")


if __name__ == "__main__":
    main()
