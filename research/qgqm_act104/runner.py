"""Run the frozen H1a synthetic gate and record prerequisite disposition."""

import csv
from datetime import datetime
import hashlib
import json
from pathlib import Path
import resource
import time

import numpy as np

from fixtures import FIXTURE_CONTRACT, TESTS
from h1a import HAC_LAG, MONTH_BLOCK_REPS, MONTH_BLOCK_SALT

HERE = Path(__file__).resolve().parent
BATCH = HERE.parents[2]
CONTRACTS = BATCH / "contracts"
CONTROLLER = BATCH / "controller"
RUN = BATCH / "run"
OUT = BATCH / "deliverables"
SOURCE_FILES = ("h1a.py", "fixtures.py", "runner.py")
OUTPUT_NAMES = {
    "summary": "ACT104_QGQM_V3_H1A_SUMMARY_20261202.json",
    "csv": "ACT104_QGQM_V3_H1A_DAILY_IC_2019_2023.csv",
    "report": "ACT104_QGQM_V3_H1A_REPORT_20261202.md",
}
COUNTERS = {
    "FIT": 0, "cumulative_FIT_frozen": 291, "model_fit_calls": 0,
    "parameter_search_runs": 0, "threshold_updates": 0, "RESEARCH_ONLY": True,
    "action_permission": "NONE", "production_allowed": False, "buy_gate_updated": False,
    "orders_sent": False, "OOS_UNLOCK_ALLOWED": False, "market_rows_decoded": 0,
    "later_market_rows_decoded": 0, "minute_payloads_read": 0, "PFT_V4_ZERO_CONTACT": True,
    "PFT_V4_contacts": 0, "cash_order_position_ledger_rows_read": 0,
    "historical_industry_PIT_rows_read": 0, "holdout_or_sealed_payloads_read": 0,
    "bootstrap_calls": 0,
}


def fingerprint(path):
    data = path.read_bytes()
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def read_json(path):
    return json.loads(path.read_bytes())


def write_json(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def clock():
    return datetime.now().astimezone().isoformat()


def seal_and_test():
    files = {name: fingerprint(HERE / name) for name in SOURCE_FILES}
    inputs = {name: fingerprint(CONTRACTS / name) for name in ("SOP.txt", "pool.json", "mode_a_core.json")}
    for name in ("scope.json", "source_gate.json", "mode_a_gate.json", "act086_rule_spec.json"):
        inputs[f"controller/{name}"] = fingerprint(CONTROLLER / name)
    specs = {"suite": "ACT104_T1_T3", "sealed_at": clock(), "numpy_version": np.__version__,
             "source_files": files, "input_files": inputs, "synthetic_fixture_inputs": FIXTURE_CONTRACT,
             "statistical_spec": {"HAC": {"lag": HAC_LAG, "kernel": "Bartlett", "clock": "official sessions",
                                         "interval": "normal 0.025/0.975"},
                                  "month_block_bootstrap": {"count": MONTH_BLOCK_REPS, "generator": "PCG64",
                                                            "seed_salt": MONTH_BLOCK_SALT,
                                                            "seed": "unsigned big-endian SHA-256 of UTF8(salt)",
                                                            "months": "whole natural months with valid estimation days",
                                                            "average": "equal weight per sampled valid date",
                                                            "percentile_interpolation": "linear"}}}
    write_json(RUN / "fixture_input_and_implementation_seal.json", specs)
    started = time.perf_counter()
    results = []
    pure = 0.0
    for name, test in zip(FIXTURE_CONTRACT, TESTS, strict=True):
        t0 = time.perf_counter()
        result = test()
        result["pure_compute_seconds"] = time.perf_counter() - t0
        pure += result["pure_compute_seconds"]
        if result["test"] != name:
            raise RuntimeError("wrong fixture identity")
        result["finished_at"] = clock()
        write_json(RUN / (name.split("_", 1)[0] + "_result.json"), result)
        results.append(result)
        if result["status"] != "PASS":
            break
    write_json(RUN / "test_gate.json",
               {"all_pass": len(results) == len(TESTS) and all(r["status"] == "PASS" for r in results),
                "completed_at": clock(), "pure_compute_seconds": pure,
                "fixture_stage_wall_seconds": time.perf_counter() - started,
                "fixture_peak_rss_MB": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1_000_000,
                "tests": results, "seal": fingerprint(RUN / "fixture_input_and_implementation_seal.json")})


def write_failure_delivery():
    gate = read_json(RUN / "test_gate.json")
    scope = read_json(CONTROLLER / "scope.json")
    source = read_json(CONTROLLER / "source_gate.json")
    mode_gate = read_json(CONTROLLER / "mode_a_gate.json")
    if gate["all_pass"] and mode_gate["status"] == "PASS" and source["status"] == "PASS":
        raise RuntimeError("prerequisites passed, failure-only entry is inapplicable")
    failures = []
    if not gate["all_pass"]:
        failures.append({"code": "SYNTHETIC_GATE_FAILED", "reason": "T1–T3 纯合成门禁失败"})
    if source["status"] != "PASS":
        failures.append({"code": "SOURCE_GATE_FAILED", "reason": "Ventoy 原字节验签未通过"})
    failures.extend(mode_gate.get("blockers", []))
    source_rss = source["peak_rss_bytes"] / 1_000_000
    delivery_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1_000_000
    timing = {"wall_seconds": time.time() - scope["local_start_epoch"],
              "pure_compute_seconds": gate["pure_compute_seconds"],
              "pure_compute_scope": "T1–T3 only, no market data decoded or IC computed",
              "wall_scope": "local dispatch until failure delivery assembly",
              "fixture_peak_rss_MB": gate["fixture_peak_rss_MB"],
              "delivery_peak_rss_MB": delivery_rss,
              "source_auth_wall_seconds": source["opaque_validation_wall_seconds"],
              "source_auth_peak_rss_MB": source_rss,
              "peak_rss_MB": max(source_rss, gate["fixture_peak_rss_MB"], delivery_rss),
              "peak_rss_scope": "maximum measured process peak across source, fixture, and delivery phases",
              "numpy_version": np.__version__}
    summary = {
        "task": "ACT-104", "status": "FAIL_CLOSED", "protocol_mode": "DEVELOPMENT_DIAGNOSTIC_H1A",
        "source_authentication": source, "allowed_pool": mode_gate["allowed_pool"],
        "mode_a_core_authentication": mode_gate, "failure_detail": failures,
        "synthetic_gate": gate,
        "real_market_run": {"status": "NOT_RUN", "candidate_events": None, "deduplicated_events": None,
                            "valid_IC_days": None, "coverage": None, "IC_S60_mean": None, "IC_RV60_mean": None,
                            "delta_IC": None, "HAC_95CI": None, "MonthBoot_95CI": None,
                            "win_rate": None, "yearly": None, "read_only_conditions": None},
        "timing": timing, "temporary_cache": {"files_remaining": 0, "bytes_remaining": 0},
        "governance": COUNTERS,
    }
    write_json(OUT / OUTPUT_NAMES["summary"], summary)
    with (OUT / OUTPUT_NAMES["csv"]).open("x", encoding="utf-8", newline="") as stream:
        csv.writer(stream, lineterminator="\n").writerow(["D", "n_events", "IC_S60", "IC_RV60", "delta_IC"])
    failure_text = "\n".join(f"- **{issue['code']}**。{issue['reason']}" for issue in failures)
    passed = sum(result["status"] == "PASS" for result in gate["tests"])
    report = (
        "# ACT-104｜S60 对 RV60 下行风险排序前置快验\n\n"
        f"执行状态为 FAIL_CLOSED。T1–T3 纯合成自检通过 {passed}/3。\n\n"
        f"{failure_text}\n\n"
        "真实事件数和覆盖率未测。日 IC 表仅有表头，ΔIC 和两个区间均未计算。"
        "S60 是否优于 RV60，以及五个年度是否稳定，均没有实测结论。"
        "本轮没有形成推进 H1a 的统计依据。\n\n"
        "2024+ 行情解码、PFT 接触与 FIT 均为 0，累计冻结 291。\n"
    )
    with (OUT / OUTPUT_NAMES["report"]).open("x", encoding="utf-8") as stream:
        stream.write(report)
    manifest = {key: {"name": name, **fingerprint(OUT / name)} for key, name in OUTPUT_NAMES.items()}
    write_json(RUN / "preupload_exact_manifest.json", manifest)
    print(json.dumps({"status": "FAIL_CLOSED", "tests_passed": passed, "timing": timing,
                      "artifacts": manifest}, ensure_ascii=False))


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("synthetic", "failure-delivery"))
    args = parser.parse_args()
    if args.stage == "synthetic":
        seal_and_test()
    else:
        write_failure_delivery()
