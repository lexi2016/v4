"""Replay locked OLD28 inference with the approved, disclosed 12/04 holder carry."""

from datetime import date
import importlib
import json
import pickle
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from sklearn import __version__ as sklearn_version
from sklearn.ensemble import HistGradientBoostingRegressor
from threadpoolctl import threadpool_limits

from append_daily_prop_qfq import BASE_NAME, DAY, FLAGS, HISTORY, POOL_NAME, PRICES, ROUTE_NAME, TASK, csv_source, file_sha
from w3_r05_b1 import CANARY_DAY, DAY_FILES, SESSION_COUNT, apply_old_price_bridge, check_canary
from w3_r05_pft_gate import COMPOSITE, FINAL, GATE, MONTH, PINS


ROOT = FINAL / "model"
PROGRESS = ROOT / "same_start_progress.json"
PROGRESS_SHA = "53f07cb458efb2daa15b1deae06dcdabd872ec727789d8d2c82f34c7636965fb"
CANARY = ROOT / "fit_score_cache/MAIN/OLD28_2026.parquet"
CANARY_SHA = "7439e11715c99b87a765112f0f20bcd81f8d1d2f1707b056fb96c8f458ce6e0d"
BASIS = "ASOF_20261204_WEEKEND_CARRY_FORWARD_DISCLOSED"
FIELDS = [*PRICES, "volume", "amount"]


def no_fit(*args, **kwargs):
    raise RuntimeError("W3_R05_FIT_PROHIBITED")


def projected_quotes(prior, today, membership, dts, pro):
    quotes = pd.concat([prior, today], ignore_index=True)
    codes = np.array(sorted(quotes["ts_code"].unique()), dtype="U9")
    raw = np.full((len(codes), len(dts), len(FIELDS)), np.nan)
    days = quotes["trade_date"].to_numpy(dtype="datetime64[D]")
    d = pro.indices(days, dts, "quoted date")
    s = pro.indices(quotes["ts_code"].to_numpy(dtype="U9"), codes, "quoted code")
    if quotes.duplicated(["trade_date", "ts_code"]).any():
        raise ValueError("OLD28_QUOTE_KEYS_AMBIGUOUS")
    bars = quotes[FIELDS].to_numpy(dtype=float)
    prior_core = bars[:, :4]
    ok = ((np.isfinite(prior_core) & (prior_core > 0)).all(axis=1)
          & np.isfinite(bars[:, 4]) & (bars[:, 4] >= 0)
          & (bars[:, 1] >= np.maximum(bars[:, 0], bars[:, 3]))
          & (bars[:, 2] <= np.minimum(bars[:, 0], bars[:, 3])))
    raw[s[ok], d[ok], :5] = bars[ok, :5]
    activity = ok & np.isfinite(bars[:, 5]) & (bars[:, 5] > 0)
    raw[s[activity], d[activity], 5] = bars[activity, 5]
    tradable = np.zeros((len(dts), len(codes)), dtype=bool)
    ds = pro.indices(membership["trade_date"].to_numpy(dtype="datetime64[D]"), dts, "pool date")
    ss = pro.indices(membership["ts_code"].to_numpy(dtype="U9"), codes, "pool code")
    if membership.duplicated(["trade_date", "ts_code"]).any():
        raise ValueError("OLD28_POOL_KEYS_AMBIGUOUS")
    tradable[ds, ss] = True
    return raw, codes, tradable


def load_estimators(witness):
    if sklearn_version != "1.9.0" or witness["status"] != "FIT_PASS" or witness["fit_calls"] != 160:
        raise ValueError("OLD28_FROZEN_ESTIMATOR_ABI_OR_RECEIPT_CHANGED")
    models = {}
    weight_evidence = {}
    for record in witness["fit_records"]:
        key = record["slot"]
        if not key.startswith("MAIN/OLD28_2026_") or not record["weight_file"].startswith("weights_isolated/MAIN/"):
            continue
        lane = record["pool"], record["route"]
        path = ROOT / record["weight_file"]
        if (not path.is_relative_to(ROOT / "weights_isolated/MAIN")
                or path.stat().st_size != record["weight_bytes"]
                or file_sha(path) != record["weight_sha256"]
                or record["width"] != 28 or record["train_max_exit"] >= "2026-01-01"):
            raise ValueError(f"OLD28_FROZEN_WEIGHT_INVALID {lane}")
        with path.open("rb") as stream:
            model = pickle.load(stream)
        if (type(model) is not HistGradientBoostingRegressor or model.n_features_in_ != 28
                or model.n_iter_ != 150):
            raise ValueError(f"OLD28_FROZEN_WEIGHT_ABI_INVALID {lane}")
        models[lane] = model
        weight_evidence[key] = {"file": record["weight_file"], "sha256": record["weight_sha256"],
                                "train_max_exit": record["train_max_exit"]}
    if set(models) != {(p, route) for p in (0, 1) for route in ("WEAK", "OTHER")}:
        raise ValueError("OLD28_WEIGHT_CATALOG_INCOMPLETE")
    return models, weight_evidence


def predict_pair(raw, dts, codes, common, history, pro, replay, forms, models):
    helper, stock, holder, year_ago, rank, _ = forms
    chosen = np.flatnonzero(common.any(axis=1))
    focus = common.any(axis=1)
    if tuple(dts[focus].astype(str)) != (CANARY_DAY.isoformat(), DAY.isoformat()):
        raise ValueError("OLD28_HAS_UNEXPECTED_SCORE_DATES")
    with threadpool_limits(limits=8, user_api="blas"), threadpool_limits(limits=1, user_api="openmp"):
        market = replay.breadth_and_market(raw, helper)
        data, amt20, ret5, ret1 = replay.build_features(
            raw, dts.astype(np.int32), codes, focus, common, history, helper, stock, holder, year_ago)
        months = dts.astype("datetime64[M]")
        idx = int(np.searchsorted(months, months[chosen[-1]]))
        if idx < 60 or not np.all(months[chosen] == months[chosen[-1]]):
            raise ValueError("OLD28_PEER_MONTH_HISTORY_INCOMPLETE")
        past = ret1[idx - 60:idx]
        query = np.flatnonzero(np.isfinite(past).sum(axis=0) >= 40)
        graph = np.full((len(codes), 10), -1, dtype=np.int32)
        graph[query] = replay.peer_graph(past, query)
        results = []
        for row, d in enumerate(chosen):
            if not np.isfinite(market[d]).all():
                raise ValueError("OLD28_MARKET_FEATURE_MISSING")
            state = "WEAK" if market[d, 4] < .35 else "OTHER"
            amount = amt20[row]
            active = common[d] & (amount >= 50e6) & (amount < 500e6) & np.isfinite(data[row, :, 10])
            stocks = np.flatnonzero(active)
            if len(stocks) < 5:
                raise ValueError("OLD28_FROZEN_LIQUIDITY_DENOMINATOR_TOO_SMALL")
            slabs = (amount[stocks] >= 150e6).astype(int)
            frame = np.empty((len(stocks), 31), dtype=np.float32)
            frame[:, :23] = data[row, stocks]
            frame[:, 23:30] = market[d]
            frame[:, 30] = replay.peer_feature(graph[stocks], ret5[row], stocks)
            scores = np.full(len(stocks), np.nan)
            for pool in (0, 1):
                positions = np.flatnonzero(slabs == pool)
                if len(positions):
                    fields = np.ix_(positions, pro.STOCK_COLUMNS)
                    before = frame[fields]
                    transformed = rank(before)
                    if not np.array_equal(np.isnan(before), np.isnan(transformed)):
                        raise ValueError("OLD28_RANK_CHANGED_MISSING_INPUT")
                    frame[fields] = transformed
                    x = np.ascontiguousarray(frame[positions][:, pro.OLD28_MASK])
                    scores[positions] = models[pool, state].predict(x)
            if not np.isfinite(scores).all():
                raise ValueError("OLD28_FROZEN_MODEL_SCORES_MISSING")
            order = np.lexsort((stocks, -scores))
            outcomes = pd.DataFrame({"ts_code": codes[stocks[order]], "raw_score": scores[order],
                                     "rank_in_pool": np.arange(1, len(stocks) + 1),
                                     "amount20_rmb": amount[stocks[order]], "amount_pool": slabs[order],
                                     "model_route": state})
            results.append((outcomes, float(market[d, 4])))
    return tuple(results)


def main():
    output = TASK / "strategy_20261207"
    result_file = output / "W3_R05_1207_PFT_CARRY_FORWARD_INTENT.json"
    score_file = output / "W3_R05_1207_OLD28_FROZEN_SCORES.csv"
    if result_file.exists() or score_file.exists():
        raise ValueError("OLD28_RESEARCH_OUTPUT_ALREADY_EXISTS")
    for path, expected in {PROGRESS: PROGRESS_SHA, CANARY: CANARY_SHA,
                           GATE: PINS[GATE], MONTH: PINS[MONTH], COMPOSITE: PINS[COMPOSITE]}.items():
        if file_sha(path) != expected:
            raise ValueError(f"OLD28_SOURCE_PIN_CHANGED {path}")
    append_receipt = DAY_FILES / "W3_R05_1207_DATA_RECEIPT.json"
    day_ref = json.loads(append_receipt.read_bytes())
    if day_ref["date"] != DAY.isoformat() or day_ref["market"]["market_regime"] != "R1":
        raise ValueError("OLD28_AUTHORIZED_R1_SCOPE_ONLY")
    for name, ref in day_ref["files"].items():
        if file_sha(DAY_FILES / name) != ref["sha256"]:
            raise ValueError(f"OLD28_APPEND_SOURCE_CHANGED {name}")
    for name in (BASE_NAME, POOL_NAME):
        if file_sha(HISTORY / name) != day_ref["historical_files"][name]["sha256"]:
            raise ValueError(f"OLD28_HISTORICAL_SOURCE_CHANGED {name}")
    month = json.loads(MONTH.read_bytes())
    if month["last_requested_date"] != CANARY_DAY.isoformat() or month["max_ann_date"] != CANARY_DAY.isoformat():
        raise ValueError("OLD28_WRONG_WEEKEND_CARRY_SOURCE_DATE")
    option = json.loads(GATE.read_bytes())["locks"]["OLD28"]["winner"]
    if (option["market"], option["stock_guard"]) != ("R1_PLUS_R2_LOW_BREADTH", "UNFILTERED"):
        raise ValueError("OLD28_STOCK_OR_MARKET_GATE_CHANGED")

    sys.path.insert(0, str(ROOT))
    owner = importlib.import_module("final_fit")
    _, pro, _ = owner.load_modules()
    replay = pro.load_replay()
    forms = pro.frozen_formulas(replay)
    if pro.OLD28_MASK != [*range(20), *range(23, 31)]:
        raise ValueError("OLD28_MODEL_MASK_CHANGED")
    routes = csv_source(HISTORY / ROUTE_NAME, day_ref["old_routing_pin"])
    dts = np.array([row["trade_date"] for row in routes][-SESSION_COUNT:] + [DAY.isoformat()],
                   dtype="datetime64[D]")
    start = date.fromisoformat(str(dts[0]))
    columns = ["trade_date", "ts_code", *FIELDS]
    prior = pq.read_table(HISTORY / BASE_NAME, columns=columns,
                          filters=[("trade_date", ">=", start), ("trade_date", "<=", CANARY_DAY)]).to_pandas()
    day_quotes = pq.read_table(DAY_FILES / "W3_R05_1207_PROP_QFQ_BASE.parquet", columns=columns).to_pandas()
    pool = pd.concat([
        pq.read_table(HISTORY / POOL_NAME, columns=["trade_date", "ts_code"],
                      filters=[("trade_date", "=", CANARY_DAY)]).to_pandas(),
        pq.read_table(DAY_FILES / "W3_R05_1207_COMMON_POOL.parquet",
                      columns=["trade_date", "ts_code"]).to_pandas()], ignore_index=True)
    bridge = pd.read_csv(DAY_FILES / "W3_R05_QFQ_SCALE_BRIDGE.csv").set_index("ts_code")
    apply_old_price_bridge(prior, bridge["old_history_to_new_scale"])
    raw, codes, common = projected_quotes(prior, day_quotes, pool, dts, pro)
    histories, holder_proof = owner.composite_holders(owner.holder_catalog(), codes, DAY)
    histories = {code: histories.get(code, []) for code in codes}
    HistGradientBoostingRegressor.fit = no_fit
    HistGradientBoostingRegressor.set_params = no_fit
    models, weights = load_estimators(json.loads(PROGRESS.read_bytes()))
    print("OLD28 data and 168 holder months verified", len(codes), len(dts), flush=True)
    (past, before_breadth), (today, now_breadth) = predict_pair(raw, dts, codes, common,
                                                             histories, pro, replay, forms, models)
    expected = pq.read_table(CANARY, filters=[("trade_date", "=", CANARY_DAY)]).to_pandas()
    error = check_canary(past, expected)
    today = today.assign(trade_date=DAY.isoformat(), market_regime="R1", stock_guard_pass=True)
    top = today["ts_code"].head(5).tolist()
    output.mkdir(exist_ok=True)
    today.to_csv(score_file, mode="x", index=False)
    result = {**FLAGS, "signal_date": DAY.isoformat(), "intended_trade_date": "2026-12-08",
              "status": "PFT_OLD28_FROZEN_RESEARCH_INTENT_FORMED", "model": "OLD28",
              "leg": "PFT-FINAL", "track": "MAIN", "market_regime": "R1",
              "execution_route": "OLD28_R1", "frozen_pft_final_gate": "R1_PLUS_R2_LOW_BREADTH",
              "frozen_stock_guard": "UNFILTERED", "holding_sessions": 5, "entry_candidates_top5": top,
              "score_rows": len(today), "score_sha256": file_sha(score_file),
              "shareholder_count_basis": BASIS, "holder_disclosure_date_cutoff": "strictly before D",
              "holder_vintage_last_requested_date": month["last_requested_date"],
              "holder_summary": holder_proof,
              "holder_columns_consumed_by_OLD28_weights": [],
              "old28_internal_b60_before": before_breadth, "old28_internal_b60_today": now_breadth,
              "witness_1204": {"rows": len(past), "max_raw_score_error": error, "exact_order": True,
                               "top5": past["ts_code"].head(5).tolist()},
              "causal_price_history_start": start.isoformat(), "causal_price_history_sessions": len(dts),
              "input_pins": {str(p): file_sha(p) for p in (GATE, MONTH, PROGRESS, CANARY, append_receipt)},
              "loaded_frozen_weights": weights}
    with result_file.open("x") as stream:
        json.dump(result, stream, indent=2, ensure_ascii=False, allow_nan=False)
        stream.write("\n")
    print(json.dumps({"status": result["status"], "rows": len(today), "top5": top,
                      "canary_max_raw_score_error": error, "internal_b60": now_breadth}))


if __name__ == "__main__":
    main()
