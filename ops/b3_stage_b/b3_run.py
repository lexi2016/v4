"""Single authorized offline Stage B batch, bound to the approved appendix."""

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
import itertools
import json
from pathlib import Path
import time

from b3_account import OPEN_KNOWN, STAGE_A_PROXY, STRATEGIES, simulate
from b3_metrics import account_metrics, gate_results, synergy

ROOT = Path(__file__).resolve().parent
TASK = "V4-SUB-B3-STAGE-B-ACCOUNT-01"
APPENDIX = "B3_STAGE_B_APPENDIX.json"
SAFETY = {"RESEARCH_ONLY": True, "FIT": 0, "orders_sent": False, "production_allowed": False,
          "buy_gate_updated": False, "8873_18874_access": 0, "pit_certified": False}
STAGE_A_LOCK_SHA = "f87a69bb02015ec5290a9a7de5b1752304b184e6cc6fc97fb92885397855efdd"
BENCHMARK_ZIP_SHA = "77f129f34047c58359e6f552c8315abcc567af9900beb87e991d0da9185190cc"
CODE_NAMES = {"b3_run.py", "b3_account.py", "b3_metrics.py", "b3_history.py", "test_b3_account.py", "requirements.txt"}
VARIANTS = {"strategies": {key: {"regimes": sorted(states), "holding_sessions": horizon}
                         for key, (states, horizon) in STRATEGIES.items()},
            "execution": [OPEN_KNOWN, STAGE_A_PROXY], "slots": [10, 20], "cost_bp": [40, 60, 80],
            "windows": {"IS": ["2008-01-02", "2021-12-31", 3407], "OOS": ["2022-01-04", "2026-12-04", 1192]}}
NAV_OUTPUT = "B3_STAGE_B_NAV_AND_METRICS.csv"
SYNERGY_OUTPUT = "B3_DUALCORE_SYNERGY.csv"
REPLAY_CHECKPOINT = "B3_STAGE_B_BATCH"


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def appendix_verified(root, expected_sha):
    file = root / APPENDIX
    payload = file.read_bytes()
    if hashlib.sha256(payload).hexdigest() != expected_sha or file.is_symlink():
        raise ValueError("STAGE_B_APPENDIX_HASH_MISMATCH")
    data = json.loads(payload)
    if (data["task"] != TASK or data["status"] != "FROZEN_BEFORE_ACCOUNT_RUN" or data["safety"] != SAFETY
            or data["stage1_lock_sha256"] != STAGE_A_LOCK_SHA or data["benchmark_light_zip_sha256"] != BENCHMARK_ZIP_SHA
            or data["approved_variants"] != VARIANTS or not isinstance(data["rules"], dict) or not data["rules"]
            or set(data["code_sha256"]) != CODE_NAMES):
        raise ValueError("STAGE_B_APPENDIX_SCOPE_MISMATCH")
    for name, pin in data["code_sha256"].items():
        source = root / name
        if source.is_symlink() or sha(source) != pin:
            raise ValueError(f"STAGE_B_PROGRAM_HASH_MISMATCH {name}")
    return data


def _json_new(path, obj):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(obj, stream, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def _csv_new(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def _daily_row(tags, row):
    return {"record_type": "DAILY_NAV", **tags, **{key: row[key] for key in
            ("trade_date", "regime", "nav", "cash", "holdings_value", "buy_notional", "sell_notional", "fee",
             "missing_close_marks", "accounting_error")}, "held_count": len(row["held_codes"])}


def run(root, expected_sha):
    lock = appendix_verified(root, expected_sha)
    started = time.monotonic()
    checkpoint = root / REPLAY_CHECKPOINT
    if (root / NAV_OUTPUT).exists() or (root / SYNERGY_OUTPUT).exists():
        raise ValueError("STAGE_B_FINAL_OUTPUT_PATH_ALREADY_USED")
    checkpoint.mkdir()
    _json_new(checkpoint / "B3_STAGE_B_ATTEMPT.json", {"task": TASK, "attempt": 1, "appendix_sha256": expected_sha,
              "started_at_utc": datetime.now(timezone.utc).isoformat(), "safety": SAFETY})
    from b3_history import load_benchmark, load_history

    days, regimes, ranges, quotes, signals, history = load_history()
    _json_new(checkpoint / "B3_STAGE_B_HISTORY_WITNESS.json", history)
    start, stop = ranges["OOS"]
    benchmark, benchmark_proof = load_benchmark(days[start:stop], regimes[start:stop])
    print("signed 1192-session dualcore benchmark and exact holding sets verified", flush=True)
    _csv_new(checkpoint / "B3_STAGE_B_DUALCORE_BASELINE_1192.csv",
             [{**row, "held_codes": "|".join(row["held_codes"])} for row in benchmark])
    records, synergy_rows, arm_summaries, diagnostics, fixed_position_history = [], [], [], [], []
    arms = itertools.product(ranges, STRATEGIES, VARIANTS["execution"], VARIANTS["slots"], VARIANTS["cost_bp"])
    for split, name, execution, slots, cost in arms:
        states, horizon = STRATEGIES[name]
        start, stop = ranges[split]
        tags = {"split": split, "strategy": name, "execution": execution, "slots": slots, "cost_bp": cost,
                "holding_sessions": horizon}
        account = simulate(days, regimes, quotes, signals, start=start, stop=stop, states=states,
                           horizon=horizon, slots=slots, cost_bp=cost, execution=execution)
        metrics = account_metrics(account)
        promoted_scope = split == "OOS" and execution == OPEN_KNOWN and slots == 10 and cost == 60
        if promoted_scope:
            gates = gate_results(metrics)
            metrics.update(gates, promotion_status=("REFERENCE_NOT_ELIGIBLE" if name == "ALL_STATES_H20" else
                           "SHADOW_RESEARCH_READY" if all(gates.values()) else "DO_NOT_PROMOTE"))
            synergy_rows.append({**tags, **synergy(account, benchmark)})
            fixed_position_history.extend({**tags, "trade_date": row["trade_date"],
                                          "held_codes": "|".join(row["held_codes"])} for row in account.daily)
        arm_summaries.append({**tags, **metrics})
        records.append({"record_type": "WINDOW_METRICS", **tags, **metrics})
        records.extend(_daily_row(tags, row) for row in account.daily)
        explanations = Counter((event.status, event.reason) for event in account.events if event.reason)
        zero_volume_fill_counts = Counter()
        zero_volume_fill_examples = []
        if execution == OPEN_KNOWN:
            for event in account.events:
                if (event.status.startswith(("ENTRY_FILLED", "EXIT_FILLED"))
                        and quotes.post_close_zero_volume(event.day, event.code)):
                    zero_volume_fill_counts[event.status] += 1
                    zero_volume_fill_examples.append({"trade_date": days[event.day], "code": event.code,
                                                     "status": event.status})
        diagnostics.append({**tags, "disposition_reason_counts": [dict(status=s, reason=r, count=n)
                            for (s, r), n in sorted(explanations.items())],
                            "post_close_zero_volume_open_proxy_fills": dict(zero_volume_fill_counts),
                            "post_close_zero_volume_open_proxy_examples": zero_volume_fill_examples})
        if execution == OPEN_KNOWN and slots == 10 and cost == 60:
            print(json.dumps({**tags, "final_nav": metrics["final_nav"], "cagr": metrics["cagr"],
                              "promotion_status": metrics.get("promotion_status")}), flush=True)
    _csv_new(checkpoint / "B3_STAGE_B_FIXED_MAIN_HOLDINGS.csv", fixed_position_history)
    _json_new(checkpoint / "B3_STAGE_B_EXECUTION_DIAGNOSTICS.json", diagnostics)
    _json_new(checkpoint / "B3_STAGE_B_ARM_METRICS.json", arm_summaries)
    if len(arm_summaries) != 96 or len(records) != 220848 or len(synergy_rows) != 4:
        raise ValueError(f"STAGE_B_RESULT_MATRIX_INCOMPLETE {len(arm_summaries)} {len(records)} {len(synergy_rows)}")
    appendix_verified(root, expected_sha)
    _csv_new(root / NAV_OUTPUT, records)
    _csv_new(root / SYNERGY_OUTPUT, synergy_rows)
    files = [root / NAV_OUTPUT, root / SYNERGY_OUTPUT] + sorted(checkpoint.iterdir())
    result = {"task": TASK, "status": "STAGE_B_COMPUTE_COMPLETE_PENDING_INDEPENDENT_REVIEW",
              "appendix_sha256": expected_sha, "stage1_lock_sha256": STAGE_A_LOCK_SHA, "attempts": 1,
              "safety": lock["safety"], "wall_seconds": round(time.monotonic() - started, 3),
              "benchmark": benchmark_proof, "historical_scope": VARIANTS["windows"],
              "metrics_rows": len(arm_summaries), "daily_nav_rows": len(records) - len(arm_summaries),
              "synergy_rows": len(synergy_rows),
              "files": {str(p.relative_to(root)): {"sha256": sha(p), "bytes": p.stat().st_size} for p in files}}
    _json_new(checkpoint / "B3_STAGE_B_COMPUTE_RECEIPT.json", result)
    print("account batch complete", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--appendix-sha", required=True)
    run(ROOT, parser.parse_args().appendix_sha)
