"""Use the bound B1-59 D2 scorer and B1-60 overlay for the next research intent."""

import argparse
import csv
from datetime import date
import importlib.util
import json
import os
from pathlib import Path
import sys

for variable in ("OMP_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "OPENBLAS_NUM_THREADS",
                 "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
    os.environ[variable] = "1"

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from append_daily_prop_qfq import (
    BASE_NAME, DAY, FLAGS, HISTORY, HOME, MANIFEST_NAME, NEW, OLD, POOL_NAME, PRICES,
    ROUTE_NAME, STATIC_NAME, TASK, csv_source, file_sha, verified_bytes,
)

ARCHIVE = HOME / "Desktop/待删除文件夹"
B159 = ARCHIVE / "B1_59_20Y_PROP_QFQ_20261207"
B160 = ARCHIVE / "B1_60_FINAL_20261207"
CANARY_DAY = date(2026, 12, 4)
SESSION_COUNT = 400
INPUT_PINS = {
    B159 / "b159_input.py": "d2f37e55e87dc76c65d8cf7009d162a190c53a672cc402d9478eee3b25f06a19",
    B159 / "weights_20y_prop_qfq/D2_2026_BEAR.json": "32792dc5d91ad0f7a445f43c5dfa7c22b01c7ce90cf48bba4ac54e6c1f2d9a0d",
    B159 / "output/B1_59_D2_PROP_QFQ_20Y_SCORES_2026.parquet": "a9b2793c9fd4b482bae2acfca8f17d18b02fec00e3806916196c987c0c91e738",
    B160 / "b160_engine.py": "27d22dcac453d9dd94c6d5e9ce40fa03415d7f8ab941bff894f4c0eede986128",
    B160 / "vendor/edge_rolling.py": "6686485bb97b394a724a09e2e7d66999631a36e63dab1add71da351ba0419ca4",
}
DAY_FILES = TASK / "day_20261207"


def import_bound(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def day_number(value):
    return int(value.strftime("%Y%m%d"))


def apply_old_price_bridge(frame, factors):
    """Remap historic OHLC in memory. Raw price and activity fields are preserved."""
    factor = frame["ts_code"].map(factors).fillna(1).astype(float)
    frame.loc[:, list(PRICES)] = frame[list(PRICES)].mul(factor, axis=0)


def compute_bear_rank(projection, day, scorer, model):
    idx = int(np.searchsorted(projection["axis"], day))
    if projection["axis"][idx] != day:
        raise ValueError("B1_TARGET_NOT_ON_FROZEN_AXIS")
    breadth = projection["b60"][idx]
    if not np.isfinite(breadth) or breadth >= .35:
        raise ValueError(f"B1_FROZEN_BEAR_LANE_NOT_ESTABLISHED {day} {breadth}")
    mask = projection["sig"] == idx
    codes = projection["codes"][projection["code"][mask]]
    raw = scorer._predict(model, projection["x"][mask])
    if len(raw) < 5 or not np.isfinite(raw).all():
        raise ValueError(f"B1_SCORE_NUMERATOR_INCOMPLETE {day}")
    positions = np.arange(len(raw))
    order = np.lexsort((positions, -scorer._rank_block(raw)))
    return pd.DataFrame({"ts_code": codes[order], "raw_score": raw[order],
                         "rank_in_pool": np.arange(len(order)) + 1}), float(breadth)


def overlay(frozen_edge, quotes, order, days):
    recent = quotes.loc[quotes["trade_date"].ge(days[-20]), ["trade_date", "ts_code", *PRICES]]
    good_codes = set(order["ts_code"])
    val = {}
    for code, bars in recent.groupby("ts_code", sort=False):
        if code in good_codes:
            dense = bars.set_index("trade_date", verify_integrity=True).reindex(days[-20:])
            with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
                val[code] = frozen_edge(dense[list(PRICES)], window=20).iat[-1]
    estimates = order["ts_code"].map(val)
    percentile = estimates.rank(method="average", pct=True)
    keep = percentile.le(.80)
    if keep.sum() < 5:
        raise ValueError("B160_FROZEN_EDGE_FIVE_ROWS_MISSING")
    result = order.assign(trade_date=DAY.isoformat(), edge_20=estimates, edge_rank_pct=percentile,
                          edge_eligible=keep)
    result["b160_entry_rank"] = np.where(keep, keep.cumsum(), np.nan)
    return result


def check_canary(actual, expected, atol=1e-12):
    known = expected.sort_values("rank_in_pool")
    if list(actual["ts_code"]) != list(known["ts_code"]):
        raise ValueError("B159_1204_EXACT_CANDIDATE_RANK_PARITY_FAILED")
    worst = float(np.max(np.abs(actual["raw_score"].to_numpy() - known["raw_score"].to_numpy())))
    if worst >= atol:
        raise ValueError(f"B159_1204_RAW_SCORE_PARITY_FAILED {worst}")
    return worst


def main(workers):
    dst = TASK / "strategy_20261207"
    out_csv = dst / "W3_R05_1207_B160_FROZEN_SCORES.csv"
    out_b1 = dst / "W3_R05_1207_B160_INTENT.json"
    out_b3 = dst / "W3_R05_1207_B3_INTENT.json"
    if any(p.exists() for p in (out_csv, out_b1, out_b3)):
        raise ValueError("STRATEGY_OUTPUT_ALREADY_EXISTS")
    for path, sha in INPUT_PINS.items():
        if file_sha(path) != sha:
            raise ValueError(f"FROZEN_ABI_INVALID {path}")
    append_path = DAY_FILES / "W3_R05_1207_DATA_RECEIPT.json"
    evidence = json.loads(append_path.read_bytes())
    if evidence["date"] != DAY.isoformat() or evidence["raw_price_error_max"] >= 1e-12:
        raise ValueError("APPEND_GOVERNANCE_OR_DATE_FAILURE")
    for name, ref in evidence["files"].items():
        if file_sha(DAY_FILES / name) != ref["sha256"]:
            raise ValueError(f"APPEND_FILE_CHANGED {name}")
    manifest = json.loads(verified_bytes(HISTORY / MANIFEST_NAME, evidence["historical_manifest"]["sha256"]))
    for name in (BASE_NAME, POOL_NAME, "CHECKPOINT_PRE2006_WARMUP.parquet", STATIC_NAME):
        if file_sha(HISTORY / name) != manifest["files"][name]["sha256"]:
            raise ValueError(f"HISTORIC_SOURCE_CHANGED {name}")
    routing = csv_source(HISTORY / ROUTE_NAME, evidence["old_routing_pin"])
    dates = [date.fromisoformat(row["trade_date"]) for row in routing][-SESSION_COUNT:] + [DAY]
    route_name = evidence["market"]["market_regime"]
    engine = import_bound(B160 / "b160_engine.py", "w3_r05_b160_engine")
    state = int(engine.confirm_states(np.array([int(row["market_state"]) for row in routing]
                                               + [int(route_name[-1])]))[-1])
    if state not in range(1, 6):
        raise ValueError("B160_UNDEFINED_TIER_STATE")
    allocation = (1., .5, 0., .5, 0.)[state - 1]
    if route_name == "R1":
        stage0 = ARCHIVE / "V4_SUB_B2B3_DNA_EVENT_01/B2B3_STAGE0_DICTIONARY.json"
        stage1 = stage0.parent / "stage1/B2B3_STAGE1_LOCK.json"
        pins = ("23ea69d1c946ee5bbe27c9190b51ccdbc103bc60fd8898a4c0dc8cd8648cee36",
                "f87a69bb02015ec5290a9a7de5b1752304b184e6cc6fc97fb92885397855efdd")
        if tuple(file_sha(path) for path in (stage0, stage1)) != pins:
            raise ValueError("B3_FROZEN_SOURCES_CHANGED")
        dst.mkdir(exist_ok=True)
        with out_b3.open("x") as out:
            json.dump({**FLAGS, "signal_date": DAY.isoformat(), "intended_trade_date": "2026-12-08",
                       "market_regime": route_name, "status": "SKIPPED_BY_AUTHORIZED_R1_GATE",
                       "trigger_count": 0, "entry_codes": [],
                       "stage0_sha256": pins[0], "stage1_sha256": pins[1]}, out, indent=2)
            out.write("\n")
    else:
        raise ValueError("B3_R1_GATE_SCOPE_ONLY")

    columns = ["trade_date", "ts_code", *PRICES, "volume", "amount"]
    prior = pq.read_table(HISTORY / BASE_NAME, columns=columns,
                          filters=[("trade_date", ">=", dates[0]), ("trade_date", "<=", CANARY_DAY)]).to_pandas()
    day_quotes = pq.read_table(DAY_FILES / "W3_R05_1207_PROP_QFQ_BASE.parquet",
                               columns=columns).to_pandas()
    membership = pd.concat([
        pq.read_table(HISTORY / POOL_NAME, columns=["trade_date", "ts_code"],
                      filters=[("trade_date", "=", CANARY_DAY)]).to_pandas(),
        pq.read_table(DAY_FILES / "W3_R05_1207_COMMON_POOL.parquet",
                      columns=["trade_date", "ts_code"]).to_pandas()], ignore_index=True)
    if (day_quotes["trade_date"].ne(DAY).any() or prior["trade_date"].max() != CANARY_DAY
            or day_quotes["ts_code"].duplicated().any()
            or membership.duplicated(["trade_date", "ts_code"]).any()
            or sorted(membership["trade_date"].unique()) != [CANARY_DAY, DAY]):
        raise ValueError("B1_QUOTE_OR_POOL_DATE_KEY_ERROR")
    bridges = pd.read_csv(DAY_FILES / "W3_R05_QFQ_SCALE_BRIDGE.csv").set_index("ts_code")
    apply_old_price_bridge(prior, bridges["old_history_to_new_scale"])
    active_frame = pd.concat([prior, day_quotes], ignore_index=True)
    del prior
    print("Bound dated inputs", len(active_frame), "two output days", flush=True)
    sys.path.insert(0, str(B159))
    import b159_input
    b159_input.WARM = HISTORY / "CHECKPOINT_PRE2006_WARMUP.parquet"
    b159_input.STATIC = HISTORY / STATIC_NAME
    b159_input.DAY0 = OLD
    _, scorer, _ = b159_input.frozen()
    model_path = B159 / "weights_20y_prop_qfq/D2_2026_BEAR.pkl"
    meta = json.loads((model_path.with_suffix(".json")).read_bytes())
    if meta["train_max_exit"] >= 20260101 or meta["year"] != 2026 or meta["regime"] != "BEAR":
        raise ValueError("FROZEN_B1_MODEL_LANE_OR_TRAIN_DATES_INVALID")
    model = scorer._load_model(model_path, meta["sha256"])
    for frame in (active_frame, membership):
        frame["trade_date"] = frame["trade_date"].map(day_number).astype(np.int32)
    projection = b159_input.projections(active_frame, membership, NEW, workers)
    known = pq.read_table(B159 / "output/B1_59_D2_PROP_QFQ_20Y_SCORES_2026.parquet",
                          filters=[("trade_date", "=", CANARY_DAY)]).to_pandas()
    actual, past_breadth = compute_bear_rank(projection, OLD, scorer, model)
    max_error = check_canary(actual, known)
    new, today_breadth = compute_bear_rank(projection, NEW, scorer, model)
    edge = import_bound(B160 / "vendor/edge_rolling.py", "w3_r05_frozen_edge").edge_rolling
    route_ints = [day_number(d) for d in dates]
    frozen_scores = overlay(edge, active_frame, new, route_ints)
    planned = frozen_scores.loc[frozen_scores["b160_entry_rank"].le(5), "ts_code"].tolist()
    frozen_scores.to_csv(out_csv, index=False, mode="x")
    result = {**FLAGS, "signal_date": DAY.isoformat(), "intended_trade_date": "2026-12-08",
              "status": "B160_FROZEN_RESEARCH_INTENT_FORMED", "strategy": "H10_BASE_EDGE_TIER",
              "score_source": "B1-59 2026 BEAR inference only", "model_sha256": meta["sha256"],
              "model_train_max_exit": meta["train_max_exit"], "market_regime": route_name,
              "confirmed_regime": f"R{state}", "tier_fraction": allocation,
              "b1_bear_breadth_1204": past_breadth, "b1_bear_breadth_1207": today_breadth,
              "score_rows": len(new), "edge_eligible": int(frozen_scores["edge_eligible"].sum()),
              "entry_candidates_top5": planned if allocation > 0 else [],
              "holding_sessions": 10, "planned_capital_fraction_per_top5_ticket": allocation / 10 / 5,
              "witness_1204": {"rows": len(actual), "max_raw_score_error": max_error,
                                "exact_order": True, "top5": actual["ts_code"].head(5).tolist()},
              "append_receipt_sha256": file_sha(append_path),
              "bounded_history_start": dates[0].isoformat(), "bounded_history_sessions": len(dates),
              "scores_sha256": file_sha(out_csv),
              "source_pins": {str(path): sha for path, sha in INPUT_PINS.items()}}
    with out_b1.open("x") as out:
        json.dump(result, out, indent=2)
        out.write("\n")
    print(json.dumps({"status": result["status"], "rows": len(new), "entry": planned,
                      "canary_max_raw_score_error": max_error, "b1_bear_breadth_1207": today_breadth}))


if __name__ == "__main__":
    argument = argparse.ArgumentParser()
    argument.add_argument("--workers", type=int, default=10, choices=range(1, 15))
    main(argument.parse_args().workers)
