"""One locked OOS diagnostic run. Importing the module opens no research input."""

import argparse
from collections import defaultdict
import csv
from datetime import date
import json
from importlib.metadata import version
from pathlib import Path
import time

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from top200_compute import compute, derived_feature_arrays
from top200_runner import RULES, csv_out, json_out, portfolio_maps
from top200_stage0 import (B1, LAST, PFT_COLUMNS, PRICE_COLUMNS, ROOT, SAFETY, SIGNED, W2,
                           parquet_projection, read_archived_physical_reader, sha)
from top200_tape import (B3, B3_SHA, STRATEGIES, align_frames, b1_source, b3_source, common_factor_arrays,
                         frozen_modules, get_quotes, pft_source, pure_receipt, validate)

OOS_START = date(2022, 1, 4)
OOS_END = date(2026, 12, 4)
OOS_SESSIONS = 1192
B1_OOS_PIN = "f14a613906b661f459cd01caf09cd9995e979236c5515756e268c7260964a14c"
TASK = "V4-DIAG-TOP200-PORTRAIT-01"
W2_INTENT_RECEIPT_SHA = "08e9d077f3c852f0d713219ae6c0ce36e0d2dd04b3603631772ee63046f671b4"
W2_TRACK_B_RECEIPT_SHA = "dd30a1dd6aa94c66d48be5d8a62ab0a677af5d04b2be81d1998557e07c978abd"
B3_OOS_RECEIPT_SHA = "5a3c5abb4b2d17230ac9ba82c7c3e8e66632d503865a051e6cc1668b8d745f81"
STAGE1_EVIDENCE = {"TOP200_STAGE1_SANDBOX.sb", "TOP200_STAGE1_SANDBOX_WITNESS.json",
                   "pure_is/TOP200_STAGE0_PROJECTION_RECEIPT.json", "TOP200_STAGE0_ANNUAL_SIGNAL_ROSTER.json",
                   "smoke/TOP200_SMOKE_RECEIPT.json", "TOP200_STAGE0_PREFLIGHT_DISCLOSURE.json"}
STAGE1_FILES = {"TOP200_IS_DUALCORE_RECONCILIATION.json", "TOP200_IS_DUALCORE_SIGNALS.json",
                "TOP200_IS_HITRATE_DIAG.csv", "TOP200_IS_PRE_IGNITION_PORTRAIT.csv"}
CODE_NAMES = {"top200_stage0.py", "top200_stage0_roster.py", "top200_tape.py",
              "top200_labels.py", "top200_compute.py", "top200_runner.py", "top200_oos.py",
              "test_top200_labels.py", "test_top200_compute.py"}


def stage1_verified(expected):
    lock_path = ROOT / "TOP200_STAGE1_LOCK.json"
    lock = json.loads(validate(lock_path, expected).read_bytes())
    if (lock["task"] != TASK or lock["status"] != "LOCKED_BEFORE_OOS"
            or lock.get("safety") != SAFETY or set(lock["code_sha256"]) != CODE_NAMES):
        raise ValueError("OOS_LOCK_SCOPE_MISMATCH")
    for name, pin in lock["code_sha256"].items():
        if not name.endswith(".py") or Path(name).name != name:
            raise ValueError("OOS_PROGRAM_PIN_PATH_INVALID")
        validate(ROOT / name, pin)
    evidence = lock.get("stage1_evidence_sha256")
    if not isinstance(evidence, dict) or set(evidence) != STAGE1_EVIDENCE:
        raise ValueError("OOS_STAGE1_EVIDENCE_ROSTER_MISMATCH")
    for name, pin in evidence.items():
        validate(ROOT / name, pin)
    stage1 = ROOT / "stage1/TOP200_STAGE1_RESULTS_RECEIPT.json"
    receipt = json.loads(validate(stage1, lock["stage1_results_receipt_sha256"]).read_bytes())
    if (receipt["status"] != "IS_RESULTS_COMPLETE_PENDING_INDEPENDENT_LOCK_REVIEW"
            or receipt.get("opened_post_2021_quote_rows") != 0 or receipt["sessions"] != 3407
            or receipt["rules"] != RULES or set(receipt["files"]) != STAGE1_FILES):
        raise ValueError("IS_RESULTS_RECEIPT_INVALID_FOR_OOS")
    for name, ref in receipt["files"].items():
        if Path(name).name != name:
            raise ValueError("FROZEN_IS_RESULT_PATH_INVALID")
        path = stage1.parent / name
        if path.stat().st_size != ref["bytes"]:
            raise ValueError("FROZEN_IS_RESULT_LENGTH_DRIFT")
        validate(path, ref["sha256"])
    return lock, receipt


def oos_projection(destination, expected_w2_policy):
    policy = json.loads(validate(W2 / "W2_R10_POLICY_LOCK.json", expected_w2_policy).read_bytes())
    pin_path = W2 / "W2_R10_CUSTODY_SOURCE_PINS.json"
    pins = json.loads(validate(pin_path, policy["custody_source_pins_sha256"]).read_bytes())
    if pins["cutoff"] != str(OOS_END):
        raise ValueError("OOS_CUSTODY_SCOPE_MISMATCH")
    reader, reader_proof = read_archived_physical_reader()
    base, pool, _, _, _ = SIGNED
    refs = [
        parquet_projection(base, destination / "OOS_QUOTES.parquet", SIGNED[base],
                           OOS_START, OOS_END, PRICE_COLUMNS, reader),
        parquet_projection(pool, destination / "OOS_COMMON_POOL.parquet", SIGNED[pool],
                           OOS_START, OOS_END, ("trade_date", "ts_code"), reader),
        parquet_projection(B1 / "LOCKED_OOS_SIGNALS_60.parquet", destination / "OOS_B160_SIGNALS.parquet",
                           B1_OOS_PIN, OOS_START, OOS_END, ("signal_date", "raw_regime", "entry_codes"), reader,
                           date_column="signal_date"),
    ]
    for y in range(2022, 2027):
        row = pins["pft_year_shards"][str(y)]
        path = Path(row["path"])
        if path.stat().st_size != row["bytes"]:
            raise ValueError(f"OOS_PFT_SIGNED_SOURCE_CHANGED {y}")
        refs.append(parquet_projection(path, destination / f"OOS_PFT_{y}.parquet", row["sha256"],
                                       max(OOS_START, date(y, 1, 1)), min(OOS_END, date(y, 12, 31)),
                                       PFT_COLUMNS, reader))
    receipt_path = validate(W2 / "frozen/W2_INTENT_RECEIPT.json", W2_INTENT_RECEIPT_SHA)
    receipt = json.loads(receipt_path.read_bytes())
    if receipt["status"] != "INTENT_FROZEN_NO_REPLAY" or receipt["policy_lock_sha256"] != expected_w2_policy:
        raise ValueError("OOS_WRONG_FROZEN_CALENDAR_RECEIPT")
    ref = receipt["outputs"]["frozen/W2_CALENDAR.csv"]
    calendar = validate(W2 / "frozen/W2_CALENDAR.csv", ref["sha256"])
    route = pd.read_csv(calendar, usecols=["trade_date", "market_regime"])
    dates = pd.to_datetime(route.trade_date)
    oos = route.loc[dates.ge(pd.Timestamp(OOS_START)) & dates.le(pd.Timestamp(OOS_END))]
    if (len(oos) != OOS_SESSIONS or oos.trade_date.duplicated().any()
            or oos.iloc[0]["trade_date"] != str(OOS_START) or oos.iloc[-1]["trade_date"] != str(OOS_END)):
        raise ValueError("OOS_FROZEN_CALENDAR_WRONG_SCOPE")
    oos.to_csv(destination / "OOS_CALENDAR.csv", mode="x", index=False)
    return {"outputs": refs, "reader": reader_proof, "calendar_sha256": sha(calendar),
            "source_pins_sha256": sha(pin_path), "projected_quote_maximum": OOS_END.isoformat()}


def read_track_b(tape, begin, expected_w2_policy):
    replay = W2 / "replay/TRACK_B"
    receipt_path = validate(replay / "W2_REPLAY_RECEIPT.json", W2_TRACK_B_RECEIPT_SHA)
    rec = json.loads(receipt_path.read_bytes())
    if (rec["status"] != "REPLAY_COMPLETE" or rec["book_scope"] != "TRACK_B"
            or rec["policy_lock_sha256"] != expected_w2_policy
            or rec["replay_scope_dates"] != [str(OOS_START), str(OOS_END)]):
        raise ValueError("OOS_DUALCORE_WRONG_REPLAY_RECEIPT")
    targets = replay / "W2_TARGETS.csv"
    binding = rec["files"][str(targets.relative_to(W2))]
    validate(targets, binding["sha256"])
    options = {}
    with targets.open(encoding="utf-8", newline="") as stream:
        for event in csv.DictReader(stream):
            if event["arm"] != "V4_DUALCORE" or int(event["cost_bp"]) != 60:
                continue
            signal_date = date.fromisoformat(event["signal_date"])
            if event["book_scope"] != "TRACK_B" or not OOS_START <= signal_date <= OOS_END:
                raise ValueError("OOS_DUALCORE_TRACK_B_SCOPE_INVALID")
            selected = options.setdefault(signal_date.isoformat(), set())
            if float(event["target_notional"]) > 0:
                selected.update(json.loads(event["ordered_pick_codes"]))
    if sorted(options) != [str(d) for d in tape.days[begin:]]:
        raise ValueError("OOS_DUALCORE_EXACT_TRACK_B_AXIS_MISMATCH")
    return portfolio_maps(tape, {k: sorted(v) for k, v in options.items()}), {
        "source": "TRACK_B 60bp V4_DUALCORE exact portfolio intents",
        "replay_receipt_sha256": sha(replay / "W2_REPLAY_RECEIPT.json"),
        "target_sha256": binding["sha256"], "sessions": len(options)}


def b3_oos_witness(b3, tape, signal_result, evidence):
    stage2_ref = B3 / "stage2/B2B3_STAGE2_RUN_RECEIPT.json"
    source = json.loads(validate(stage2_ref, B3_OOS_RECEIPT_SHA).read_bytes())
    if (source["status"] != "OOS_COMPLETE_REVIEW_PENDING" or source["stage1_lock_sha256"] != B3_SHA
            or source["number_of_oos_attempts"] != 1 or source["post_lock_selection_calls"] != 0):
        raise ValueError("FROZEN_B3_OOS_RECEIPT_INVALID")
    # OOS fixed signal generation is evaluated against archived counts when
    # available, never used to choose thresholds or select factor alternatives.
    table = B3 / "stage2/B2B3_ABLATION_SCORECARD.csv"
    scorecard = pd.read_csv(validate(table, source["final_outputs"][table.name]["sha256"]))
    focus = scorecard.loc[(scorecard["split"] == "OOS") & (scorecard["baseline"] == "B3")
                          & (scorecard["holding_sessions"] == 3) & (scorecard["cost_bp"] == 60)]
    for arm, key in [("BASE", "B3_BASE_by_regime"), ("OPT_COMBO", "B3_OPT_all_states_before_R3_R4_gate")]:
        base = focus.loc[focus["arm"].eq(arm)].set_index("regime")["triggered_count"].to_dict()
        if base != evidence[key]:
            raise ValueError(f"FROZEN_B3_OOS_COUNTS_CHANGED {arm} {base} {evidence[key]}")
    dna_path = B3 / "stage2/B2B3_DNA_SUBLEDGER_SAMPLE.csv"
    dna = pd.read_csv(validate(dna_path, source["final_outputs"][dna_path.name]["sha256"]))
    check = dna.loc[(dna.split == "OOS") & (dna.baseline == "B3") & dna.regime.isin(["R3", "R4"])]
    code_index = dict(zip(tape.codes, range(len(tape.codes)), strict=True))
    for sample in check.itertuples(index=False):
        pos = int(np.searchsorted(tape.days, np.datetime64(sample.signal_date, "D")))
        code = code_index[sample.stock_code]
        if (not signal_result.base["B3"][pos, code] or bool(code in b3[pos]) != sample.combo_retains):
            raise ValueError(f"FROZEN_B3_OOS_DNA_SAMPLE_CHANGED {sample.signal_date} {sample.stock_code}")
    if not len(check):
        raise ValueError("B3_OOS_DNA_SAMPLE_MISSING")
    return {**evidence, "matched_oos_dna_r3_r4_samples": len(check), "scorecard_sha256": sha(table),
            "archived_oos_receipt_sha256": sha(stage2_ref), "all_archived_regime_counts_equal": True}


def census(hit):
    numeric = ("signal_source_available_dates", "signal_source_unavailable_dates", "signals_selected_mature",
               "signals_label_observed", "signals_label_unknown", "hits", "immature_tail_dates",
               "immature_tail_signals", "effective_top200_seats", "random_support_observed",
               "random_support_hits", "lift_denominator_paired_signals",
               "weighted_expected_random_hits", "lift_paired_hits", "hit_net_n", "miss_net_n",
               "random_ew_60bp_executable_stock_observations", "random_ew_60bp_valid_dates",
               "mature_signal_dates", "top200_seats", "same_day_random_support_hits",
               "same_day_random_support_observed", "nominal_winner_open_status_known",
               "nominal_winner_one_price_limit_up", "q_pool_am20_classification_observed",
               "q_pool_am20_would_block", "white_yellow_classification_observed", "white_yellow_would_block",
               "peak_20_observed", "peak_20_not_observed", "peak_20_immature_tail",
               "peak_day_4_no_early_nominal", "late_peak_d5_d20_no_early_nominal")
    sums = defaultdict(lambda: defaultdict(float))
    for row in hit:
        key = row["regime"], row["board"], row["strategy"]
        for field in numeric:
            value = row.get(field)
            if value is not None and value != "":
                sums[key][field] += float(value)
        for count, mean in [("hit_net_n", "hit_net_mean"), ("miss_net_n", "miss_net_mean"),
                            ("random_ew_60bp_valid_dates", "random_ew_60bp_daily_net_mean")]:
            n, avg = row.get(count), row.get(mean)
            if n not in (None, "") and avg not in (None, ""):
                sums[key][mean] += float(n) * float(avg)
    result = []
    for (regime, label, strategy), row in sums.items():
        item = {"split": "FULL_CENSUS_NO_RELABELLING", "regime": regime, "board": label, "strategy": strategy,
                **{k: v if k == "weighted_expected_random_hits" else int(v)
                   for k, v in row.items() if k in numeric}}
        for field, numerator, denominator in [
            ("precision", "hits", "signals_label_observed"), ("recall", "hits", "effective_top200_seats"),
            ("same_day_observed_ew_precision", "weighted_expected_random_hits", "lift_denominator_paired_signals"),
            ("lift", "lift_paired_hits", "weighted_expected_random_hits"),
            ("hit_net_mean", "hit_net_mean", "hit_net_n"),
            ("miss_net_mean", "miss_net_mean", "miss_net_n"),
            ("random_ew_60bp_daily_net_mean", "random_ew_60bp_daily_net_mean", "random_ew_60bp_valid_dates"),
            ("q_pool_am20_would_block_rate", "q_pool_am20_would_block", "q_pool_am20_classification_observed"),
            ("white_yellow_would_block_rate", "white_yellow_would_block", "white_yellow_classification_observed"),
            ("nominal_winner_one_price_limit_up_rate", "nominal_winner_one_price_limit_up", "nominal_winner_open_status_known"),
            ("late_peak_d5_d20_no_early_nominal_rate", "late_peak_d5_d20_no_early_nominal", "peak_20_observed"),
        ]:
            if row.get(denominator):
                item[field] = row.get(numerator, 0.) / row[denominator]
        result.append(item)
    return result


def report_md(path, hit, sources, coverage):
    summaries = [r for r in hit if r["split"] == "FULL_CENSUS_NO_RELABELLING"
                 and r["board"] == "BUYABLE_CLOSE_H3" and r["strategy"] in STRATEGIES]
    with path.open("x", encoding="utf-8") as out:
        out.write("# Top200 历史命中与爆发前画像\n\n")
        out.write("两套榜分别按结果日名义涨幅和历史报价可买代理排序。画像是事后标签反查特征，"
                  "使用信号时点可观察的日线。收益按来回 60bp 计，报价为历史代理。\n\n")
        out.write("IS 共 3,407 个交易日，OOS 共 1,192 个交易日，两段分别在终点截尾。"
                  "总期普查汇总两段可加计数及精确分母，分位及画像保留分段口径。"
                  "收益、命中率和画像分组均见 CSV。\n\n")
        out.write("| 策略 | 状态 | 已观测选股 | 命中 | Precision | Lift |\n")
        out.write("|---|---|---:|---:|---:|---:|\n")
        for line in summaries:
            precision = f"{line['precision']:.2%}" if line.get("precision") is not None else "NA"
            lift = f"{line['lift']:.2f}" if line.get("lift") is not None else "NA"
            out.write(f"| {line['strategy']} | {line['regime']} | {line.get('signals_label_observed', 0)} "
                      f"| {line.get('hits', 0)} | {precision} | {lift} |\n")
        out.write("\nOLD28 无冻结原分的历史日期单列来源不可用。B3 使用冻结因子与原日线规则复现，"
                  "已核对五态计数及存档 DNA 样本。历史 ST 和真实可成交性均未获 PIT 认证。\n")
        out.write(f"\nIS 信号来源覆盖为 {json.dumps(sources, ensure_ascii=False)}。"
                  f"OOS 信号来源覆盖为 {json.dumps(coverage, ensure_ascii=False)}。\n")


def run(expected):
    started = time.monotonic()
    lock, is_receipt = stage1_verified(expected)
    phase = ROOT / "stage2"
    if phase.exists():
        raise ValueError("ONE_OOS_RUN_ALREADY_STARTED")
    for name in ("TOP200_HITRATE_DIAG.csv", "TOP200_PRE_IGNITION_PORTRAIT.csv",
                 "TOP200_DIAG_SUMMARY.md", "TOP200_DIAG_RECEIPT.json"):
        if (ROOT / name).exists():
            raise ValueError(f"FINAL_FILENAME_ALREADY_USED {name}")
    phase.mkdir()
    json_out(phase / "TOP200_OOS_ATTEMPT.json", {"task": TASK, "stage1_lock_sha256": expected,
                                              "attempt": 1, "safety": SAFETY})
    pure_oos = phase / "pure_oos"
    pure_oos.mkdir()
    expected_w2_policy = is_receipt["DUALCORE_reconciliation"]["w2_policy_sha256"]
    projection = oos_projection(pure_oos, expected_w2_policy)
    json_out(phase / "TOP200_OOS_PROJECTION_RECEIPT.json", projection)
    pure_is = ROOT / "pure_is"
    pure_receipt(pure_is)
    prior_quote, prior_pool = get_quotes(pure_is, LAST)
    quote = pd.concat([prior_quote, pq.read_table(pure_oos / "OOS_QUOTES.parquet").to_pandas()], ignore_index=True)
    common = pd.concat([prior_pool, pq.read_table(pure_oos / "OOS_COMMON_POOL.parquet").to_pandas()], ignore_index=True)
    del prior_quote, prior_pool
    cal = pd.concat([pd.read_csv(pure_is / "IS_CALENDAR.csv"), pd.read_csv(pure_oos / "OOS_CALENDAR.csv")],
                    ignore_index=True)
    days = cal.trade_date.to_numpy(dtype="datetime64[D]")
    if cal.trade_date.duplicated().any() or np.any(np.diff(days.astype(int)) <= 0):
        raise ValueError("OOS_HISTORY_AND_SCORING_DATES_NOT_ORDERED")
    begin = int(np.searchsorted(days, np.datetime64(OOS_START)))
    b3_policy, mods = frozen_modules()
    tape, limits = align_frames(quote, common, days, cal["market_regime"].to_numpy(), mods, pure_oos)
    del quote, common
    _, signal_module, factor_module = mods
    signals = signal_module.compute_signals(tape)
    factors = common_factor_arrays(tape, factor_module)
    selected_b3, b3_raw = b3_source(tape, signals, factors, b3_policy, factor_module, begin=begin)
    proof_b3 = b3_oos_witness(selected_b3, tape, signals, b3_raw)
    dual, dual_report = read_track_b(tape, begin, expected_w2_policy)
    groups = dict(zip(STRATEGIES, (b1_source(pure_oos, tape, filename="OOS_B160_SIGNALS.parquet"),
                                  pft_source(pure_oos, tape, first_year=2022, pattern="OOS_PFT_{year}.parquet"),
                                  dual, selected_b3), strict=True))
    profiles = derived_feature_arrays(tape, limits, signals, factors)
    hit, portrait = compute(tape, limits, profiles, groups, split="OOS", start=begin, stop=len(tape.days))
    csv_out(phase / "TOP200_OOS_HITRATE_DIAG.csv", hit)
    csv_out(phase / "TOP200_OOS_PRE_IGNITION_PORTRAIT.csv", portrait)
    stage1_verified(expected)
    with (ROOT / "stage1/TOP200_IS_HITRATE_DIAG.csv").open(newline="", encoding="utf-8") as stream:
        hit_is = list(csv.DictReader(stream))
    with (ROOT / "stage1/TOP200_IS_PRE_IGNITION_PORTRAIT.csv").open(newline="", encoding="utf-8") as stream:
        portrait_is = list(csv.DictReader(stream))
    combined = hit_is + hit
    pooled = census(combined)
    names = ("TOP200_HITRATE_DIAG.csv", "TOP200_PRE_IGNITION_PORTRAIT.csv", "TOP200_DIAG_SUMMARY.md",
             "TOP200_STAGE1_LOCK.json")
    csv_out(ROOT / names[0], combined + pooled)
    csv_out(ROOT / names[1], portrait_is + portrait)
    coverage = {k: {"available_days": len(v), "signals": sum(len(ids) for ids in v.values())}
                for k, v in groups.items()}
    report_md(ROOT / names[2], pooled, is_receipt["source_coverage"], coverage)
    stage1_verified(expected)
    final_receipt = {"task": TASK, "status": "INDEPENDENT_FIXED_OOS_COMPUTE_COMPLETE",
                     "safety": SAFETY, "IS_receipt_sha256": lock["stage1_results_receipt_sha256"],
                     "OOS_START": str(OOS_START), "OOS_END": str(OOS_END), "OOS_sessions": len(days) - begin,
                     "OOS_attempt_count": 1, "OOS_runtime_seconds": round(time.monotonic() - started, 3),
                     "OOS_projection_receipt_sha256": sha(phase / "TOP200_OOS_PROJECTION_RECEIPT.json"),
                     "IS_stage_files_after_oos_match_frozen_hashes": True, "OOS_source_coverage": coverage,
                     "OOS_DUALCORE_witness": dual_report, "OOS_B3_witness": proof_b3,
                     "dependency_versions": {name: version(name) for name in ("numpy", "pandas", "pyarrow")},
                     "synthetic_tests": lock.get("synthetic_tests"),
                     "stage1_evidence_sha256": lock["stage1_evidence_sha256"],
                     "raw_prices_certification": "HISTORICAL_DAILY_QUOTE_PROXY_ONLY",
                     "artifacts": {k: {"bytes": (ROOT / k).stat().st_size, "sha256": sha(ROOT / k)} for k in names}}
    json_out(ROOT / "TOP200_DIAG_RECEIPT.json", final_receipt)
    print(json.dumps(coverage, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage1-sha", required=True)
    run(parser.parse_args().stage1_sha)
