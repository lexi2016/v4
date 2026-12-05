#!/usr/bin/env python3
"""ACT-104 R8, disclosed non-PIT exploratory, frozen-code Mac runner.

One bounded V4 selector projection and eight archived T5 folds. No fitting.
Stdout is the aggregate receipt. Stderr carries compact progress checkpoints.
"""

from argparse import ArgumentParser
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date
import fcntl
from fractions import Fraction
from hashlib import sha256
import importlib.util
import json
from multiprocessing import get_context
from pathlib import Path
import sys
from time import monotonic

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

TASK = "ACT-104-R8-REAL-DEV-DISCLOSED-BASELINE-01"
SCOPE = "REAL_DEV_EXPLORATORY_NON_PIT_DISCLOSED_2022_2025"
FIRST, FIRST_EVAL, LAST = 20200117, 20220104, 20251231
ARCHIVE = Path("/Users/lexi/Desktop/待删除文件夹")
R7_PATH = ARCHIVE / "ACT104_R7_REAL_DEV_BASELINE_AND_MARKET_RHYTHM_01/output/ACT104_R7_RUN_SCRIPT.py"
R7_SHA = "ce86f3e37e201e8372f31be4f1eafc5fee3d3a4d35ba884eaeba5b32fa7ff506"
ACT091_CONTEXT = ARCHIVE / "PFT_ACT091_PATH_TREE_BUY_OOS_20261204.Yezcxr/ACT091_SIGNED_CONTEXT.npz"
ACT091_SHA = "5b9baad0a04f8f896eb80f3903471448057a28729c39daa6e2a07d0932892179"
ACT092 = ARCHIVE / "PFT_ACT092_TREE_V2_CLOSED_LOOP_20261204/tmp"
PRICE_FIELDS = ("open", "high", "low", "close", "volume", "amount", "pre_close", "pct_chg", "is_limit_down_est")
SELECTOR_FIELDS = ("ts_code", "trade_date", "market_type", "is_st_snapshot", "list_date", *PRICE_FIELDS)
SHAPE_FIELDS = ("open", "high", "low", "close", "volume")
LABELS = ("A", "A_SHARE")
BAR_ENVELOPE = 46
LISTING_MIN_PRIOR_SESSIONS = 60
CN_A_PREDICATE = {
    "market_label": LABELS,
    "code_regex": r"^(?:6[089][0-9]{4}\.SH|(?:00[0-3]|30[01])[0-9]{3}\.SZ|(?:4[03]|8[3-9]|92)[0-9]{4}\.BJ)$",
    "min_amount_exclusive": 0, "min_volume_exclusive": 0, "is_st_snapshot": 0,
    "min_prior_trading_sessions_since_list_date": LISTING_MIN_PRIOR_SESSIONS,
    "listing_unknown_policy": "retain and count",
    "left_censor_policy": "conservative age from first observed session when listing predates bounded axis",
}
EXECUTION_RULE = {
    "entry_session_offset": 1, "holding_sessions": (3, 4, 5), "delayed_replacement": False,
    "price": "QFQ_ASOF_20261204 scheduled open", "volume": "QFQ_EVENT_VOLUME",
    "board_limit_pct": {"MAIN": 10.0, "STAR_CHINEXT": 20.0, "BJ": 30.0},
    "ChiNext_20pct_from": 20200824, "one_word_high_low_tolerance_qfq": 1e-8,
    "near_limit_tolerance_pct_points": 0.2,
    "one_word_limit_inputs": "pct_chg percent points or open/pre_close fallback if finite positive",
    "known_unfilled": "no stock-day quote, missing open, zero volume, upper locked entry or lower locked exit",
    "lower_locked_exit": "R6 EXIT_UNFILLED_PENDING; no later exit substituted",
    "invalid_quote": "nonfinite/negative volume, infinite/nonpositive open with nonzero volume or invalid high/low",
    "missing_future_common_session": "UNMATURED",
}
ANCHORS = (20220426, 20221031, 20230828, 20240122, 20240205, 20240206, 20240924, 20241008, 20250407, 20250902)
EVENT_WINDOWS = {
    "2022-04_急跌": (20220401, 20220430, (20220426,)),
    "2024-01~02_小盘急杀": (20240101, 20240229, (20240122, 20240205, 20240206)),
    "2024-09~10_924及退潮": (20240901, 20241031, (20240924, 20241008)),
    "2025_轮动": (20250101, 20251231, (20250407, 20250902)),
}
MARKET_FEATURES = (
    "advancers", "decliners", "advance_share", "amount_change_5", "amount_change_20",
    "index_momentum_5", "index_momentum_20", "index_deviation_5", "index_deviation_20",
    "limit_down_count_est", "realized_volatility_5", "realized_volatility_20",
)
STATE = {}


def require(condition, code):
    if not condition:
        raise ValueError(code)


def digest(path):
    with path.open("rb") as stream:
        hasher = sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hasher.update(block)
        return hasher.hexdigest()


def identity(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def load_code(name, path, expected_sha):
    require(digest(path) == expected_sha, "SHA_MISMATCH:" + path.name)
    spec = importlib.util.spec_from_file_location(name, path)
    require(spec is not None and spec.loader is not None, "FROZEN_IMPORT_UNAVAILABLE:" + name)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    require(digest(path) == expected_sha, "SHA_DRIFT:" + path.name)
    return module


def checkpoint(phase, **fields):
    print(json.dumps({"phase": phase, **fields}, ensure_ascii=False), file=sys.stderr, flush=True)


def array_hash(values):
    return sha256(np.ascontiguousarray(values).view(np.uint8)).hexdigest()


def to_iso(session):
    text = str(int(session))
    return f"{text[:4]}-{text[4:6]}-{text[6:]}"


def cutoff(iso):
    return f"{iso}T15:30:00+08:00"


def finite_number(value):
    return float(value) if np.isfinite(value) else None


def source_dates_guard(values, lower=FIRST):
    require(len(values) and int(np.min(values)) >= lower and int(np.max(values)) <= LAST,
            "DATE_BOUNDARY_VIOLATION")
    require(not np.any(values >= 20260101), "DOWNSTREAM_2026_PLUS_ROWS")


def jsonable(value):
    if isinstance(value, Fraction):
        return float(value)
    if isinstance(value, dict):
        return {key: jsonable(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [jsonable(item) for item in value]
    if isinstance(value, np.generic):
        return value.item()
    return value


def read_panel(r7, reader, manifest):
    descriptor = manifest["roles"]["selector"]
    role_receipt, blocks, schema = r7._verify_role(reader, descriptor, manifest["identity"])
    require(set(SELECTOR_FIELDS).issubset(schema.names), "SELECTOR_PROJECTION_SCHEMA_DRIFT")
    require(pa.types.is_string(schema.field("trade_date").type), "SELECTOR_DATE_TYPE_DRIFT")
    minimum, maximum = str(FIRST), str(LAST)
    raw = reader.parquet.read_table(
        descriptor["path"], columns=list(SELECTOR_FIELDS),
        filters=[("trade_date", ">=", minimum), ("trade_date", "<=", maximum),
                 ("market_type", "in", list(LABELS))],
    )
    bounded = raw.filter(pc.and_kleene(
        pc.greater_equal(raw["trade_date"], minimum), pc.less_equal(raw["trade_date"], maximum),
    ))
    returned_rows = raw.num_rows
    del raw
    dates = bounded["trade_date"]
    require(dates.null_count == 0 and pc.all(pc.match_substring_regex(dates, r"^[0-9]{8}$")).as_py() is True,
            "SELECTOR_NONCANONICAL_DATE")
    date_numbers = pc.cast(dates, pa.int32()).to_numpy()
    source_dates_guard(date_numbers)
    market_types = bounded["market_type"]
    require(market_types.null_count == 0
            and pc.all(pc.is_in(market_types, value_set=pa.array(LABELS, type=market_types.type))).as_py() is True,
            "SELECTOR_NON_A_LEAK")
    # Follow the exchange suffix and A-share board prefixes; exclude Beijing/Shanghai/Shenzhen funds and B shares.
    match = pc.match_substring_regex(bounded["ts_code"], CN_A_PREDICATE["code_regex"])
    a_stock_rows = pc.sum(pc.cast(pc.fill_null(match, False), pa.int64())).as_py()
    table = bounded.filter(match)
    source_dates_guard(pc.cast(table["trade_date"], pa.int32()).to_numpy())
    evidence = {
        "role": role_receipt, "projected_columns": SELECTOR_FIELDS,
        "reader_return_rows": returned_rows, "post_hard_cutoff_rows": bounded.num_rows,
        "CN_A_stock_rows": int(a_stock_rows), "nonstock_A_label_rows_excluded": bounded.num_rows - a_stock_rows,
        "min_date": int(np.min(date_numbers)), "max_date": int(np.max(date_numbers)),
        "downstream_2026_plus_rows": 0, "physical_2026_plus_rows_decoded": None,
        "physical_pre_read_date_pruning_proven": False,
    }
    return table, blocks, evidence


def signed_context(r7):
    require(digest(ACT091_CONTEXT) == ACT091_SHA, "SHA_MISMATCH:ACT091_SIGNED_CONTEXT")
    with np.load(ACT091_CONTEXT, allow_pickle=False) as archive:
        axis = archive["days"]
        require(axis.ndim == 1 and np.all(np.diff(axis.astype(np.int64)) > 0), "SIGNED_CALENDAR_ORDER")
        lo, hi = map(int, np.searchsorted(axis, [FIRST, LAST], side="left"))
        if hi < len(axis) and axis[hi] == LAST:
            hi += 1
        bounded = axis[lo:hi].astype(np.int32, copy=True)
        source_dates_guard(bounded)
        codes = archive["codes"].astype("U9", copy=False)
    require(len(np.unique(codes)) == len(codes), "SIGNED_STOCK_KEYS_NOT_UNIQUE")
    model_path = r7.ACT098_DIR / "tmp/model/MODEL_RECEIPT.json"
    model = r7._read_checked_json(model_path, r7.ACT098_MODEL_SHA, "SHA_MISMATCH:OLD31_MODEL_RECEIPT")
    result = r7._read_checked_json(r7.ACT098_DIR / "output/ACT-098_RESULT.json", r7.ACT098_RESULT_SHA,
                                   "SHA_MISMATCH:ACT098_RESULT")
    require(model["sources"]["ACT091_context_sha256"] == ACT091_SHA
            and result["sources"]["model_receipt_sha256"] == r7.ACT098_MODEL_SHA
            and len(model["features"]) == 31, "OLD31_CONTEXT_CUSTODY_MISMATCH")
    return bounded, codes, lo, hi, model


def _numeric_column(table, name):
    return pc.cast(table[name], pa.float64()).to_numpy()


def panel_arrays(table, signed_days):
    source_days = pc.cast(table["trade_date"], pa.int32()).to_numpy()
    market_days = np.unique(source_days)
    sessions = np.union1d(market_days, signed_days)
    source_dates_guard(sessions)
    ndays = len(sessions)
    date_idx = np.searchsorted(sessions, source_days)
    encoded = pc.dictionary_encode(table["ts_code"].combine_chunks())
    unsorted_codes = np.asarray(encoded.dictionary.to_pylist(), dtype="U9")
    codes = np.sort(unsorted_codes)
    reorder = np.searchsorted(codes, unsorted_codes)
    stock_idx = reorder[encoded.indices.to_numpy()]
    keys = stock_idx * ndays + date_idx
    require(len(np.unique(keys)) == len(keys), "V4_DUPLICATE_STOCK_DATE")
    shape = (len(codes), ndays)
    panels = {}
    for field in PRICE_FIELDS:
        values = np.full(shape, np.nan, dtype=np.float64)
        values[stock_idx, date_idx] = _numeric_column(table, field)
        panels[field] = values
    present = np.zeros(shape, dtype=bool)
    present[stock_idx, date_idx] = True

    st = _numeric_column(table, "is_st_snapshot")
    listing = pc.replace_substring(table["list_date"], "-", "")
    canonical = pc.fill_null(pc.match_substring_regex(listing, r"^[0-9]{8}$"), False)
    listed_number = pc.cast(pc.if_else(canonical, listing, None), pa.int32()).to_numpy()
    listing_maturity = np.ones(len(listed_number), dtype=bool)
    known_listing = np.isfinite(listed_number) & (listed_number >= 19800101) & (listed_number <= 20991231)
    listing_days = np.unique(listed_number[known_listing]).astype(np.int32)
    ordinal = {}
    for day in np.union1d(sessions, listing_days):
        try:
            ordinal[int(day)] = date.fromisoformat(to_iso(day)).toordinal()
        except ValueError:
            ordinal[int(day)] = -1
    listing_ordinal = np.asarray([ordinal[int(day)] for day in listing_days], dtype=np.int32)
    listing_valid_count = 0
    listing_left_censored_count = 0
    if len(listing_days):
        key_refs = np.searchsorted(listing_days, listed_number[known_listing])
        lawful = listing_ordinal[key_refs] >= 0
        first_list_sessions = np.searchsorted(sessions, listing_days)
        prior_sessions = date_idx[known_listing] - first_list_sessions[key_refs]
        listing_maturity[known_listing] = (prior_sessions >= LISTING_MIN_PRIOR_SESSIONS) | ~lawful
        listing_valid_count = int(np.count_nonzero(lawful))
        listing_left_censored_count = int(np.count_nonzero(lawful & (listing_days[key_refs] < sessions[0])))
    require(all(ordinal[int(day)] > 0 for day in sessions), "NONCALENDAR_V4_OR_SIGNED_SESSION_DATE")
    eligible = np.zeros(shape, dtype=bool)
    volume, amount = panels["volume"], panels["amount"]
    eligible[stock_idx, date_idx] = ((st == 0) & listing_maturity
                                     & (volume[stock_idx, date_idx] > 0) & (amount[stock_idx, date_idx] > 0))
    o, h, l, c, v = (panels[field] for field in SHAPE_FIELDS)
    valid_shape = (np.isfinite(o) & np.isfinite(h) & np.isfinite(l) & np.isfinite(c) & np.isfinite(v)
                   & (o > 0) & (l > 0) & (c > 0) & (v >= 0)
                   & (h >= np.maximum(o, c)) & (l <= np.minimum(o, c)))
    audit = {
        "A_observed_sessions": len(market_days), "signed_context_sessions": len(signed_days),
        "union_sessions": len(sessions), "V4_only_sessions": np.setdiff1d(market_days, signed_days).tolist(),
        "signed_only_sessions": np.setdiff1d(signed_days, market_days).tolist(),
        "selector_stock_count": len(codes), "static_ST_null_rows": int(np.count_nonzero(~np.isfinite(st))),
        "listing_date_valid_rows": listing_valid_count,
        "listing_date_unknown_rows": len(listed_number) - listing_valid_count,
        "listing_left_censored_rows": listing_left_censored_count,
        "listing_maturity_excluded_rows": int(np.count_nonzero(~listing_maturity)),
        "malformed_or_absent_OHLCV_shape_rows": int(np.count_nonzero(present & ~valid_shape)),
    }
    return sessions, codes, panels, present, eligible, valid_shape, audit


def old_scores(r7, signed, codes, sessions):
    signed_days, signed_codes, lo, hi, model = signed
    stock_lookup = {code: index for index, code in enumerate(codes.tolist())}
    mapped = np.fromiter((stock_lookup.get(code, -1) for code in signed_codes.tolist()), dtype=np.int32)
    score = np.full((len(codes), len(sessions)), np.nan, dtype=np.float64)
    membership = np.zeros(score.shape, dtype=np.uint8)
    fold_receipt = []
    old_sha = r7.ACT098_MODEL_SHA
    references = {
        (row["pool"], row["year"]): row for row in model["folds"]
        if row["horizon"] == 5 and 2022 <= row["year"] <= 2025
    }
    require(len(references) == 8, "OLD31_EXPECTED_EIGHT_T5_FOLDS")
    regime_by_day = {}
    for pool, expected_pool_sha in enumerate(model["sources"]["signed_pool_key_sha256"]):
        path = ACT092 / f"keys_pool{pool}.npz"
        require(digest(path) == expected_pool_sha, "SHA_MISMATCH:ACT092_POOL_KEY")
        with np.load(path, allow_pickle=False) as archive:
            rows = archive["rows"]
            index_d = rows["d"]
            in_window = (index_d >= lo) & (index_d < hi)
            in_scope = in_window & rows["wall"] if pool == 0 else in_window
            eligible_refs = np.flatnonzero(in_scope)
            actual_days = signed_days[index_d[eligible_refs].astype(np.int64) - lo]
            source_dates_guard(actual_days)
            for year in range(2022, 2026):
                select = (actual_days // 10000 == year)
                refs = eligible_refs[select]
                ref_days = actual_days[select]
                source_dates_guard(ref_days, FIRST_EVAL)
                ref = references[pool, year]
                require(array_hash(refs) == ref["test_key_sha256"] and len(refs) == ref["test_rows"],
                        "OLD31_FOLD_INDEX_SHA_MISMATCH")
                file_name = f"T5/dual_pool{pool}_{year}.npz"
                require(ref["path"] == file_name, "OLD31_FOLD_PATH_DRIFT")
                fold_path = r7.ACT098_DIR / "tmp/model" / file_name
                require(digest(fold_path) == ref["score_sha256"], "SHA_MISMATCH:OLD31_SCORE_FOLD")
                with np.load(fold_path, allow_pickle=False) as fold:
                    require(np.array_equal(fold["index"], refs), "OLD31_SCORE_ORDER_MISMATCH")
                    state = fold["regime"]
                    values = fold["score"]
                    require(values.shape == state.shape == refs.shape and np.all(np.isin(state, [-1, 0, 1]))
                            and np.array_equal(np.isfinite(values), state >= 0), "OLD31_SCORE_REGIME_MASK_DRIFT")
                    for day, label in np.unique(np.column_stack((ref_days, state)), axis=0):
                        previous = regime_by_day.setdefault(int(day), int(label))
                        require(previous == int(label), "OLD31_SAME_SESSION_ROUTE_MASK_MISMATCH")
                    old_stocks = mapped[rows["stock"][refs]]
                    known = old_stocks >= 0
                    stocks = old_stocks[known]
                    day_columns = np.searchsorted(sessions, ref_days[known])
                    require(len(np.unique(stocks * len(sessions) + day_columns)) == len(stocks),
                            "OLD31_DUPLICATE_POOL_KEYS")
                    require(not np.any(membership[stocks, day_columns]), "OLD31_SIZE_POOL_OVERLAP")
                    membership[stocks, day_columns] = pool + 1
                    score[stocks, day_columns] = values[known]
                    fold_receipt.append({
                        "pool": ("A", "B")[pool], "year": year, "rows": len(refs),
                        "finite_score_rows": int(np.count_nonzero(np.isfinite(values))),
                        "V4_symbol_matched_rows": int(np.count_nonzero(known)),
                        "source_date_min": int(np.min(ref_days)), "source_date_max": int(np.max(ref_days)),
                        "test_key_sha256": ref["test_key_sha256"], "score_npz_sha256": ref["score_sha256"],
                    })
    return score, membership, {
        "ACT091_context_sha256": ACT091_SHA,
        "ACT098_model_receipt_sha256": old_sha,
        "ACT092_pool_key_sha256": model["sources"]["signed_pool_key_sha256"],
        "signed_size_pool_overlapping_symbol_sessions": 0,
        "folds": fold_receipt, "downstream_2026_plus_rows": 0,
        "rank_policy": "Original within-size-pool T5 percentile scores sorted jointly descending, ticker tie. "
                       "Finite scores first. Sparse fallback uses stable ticker order within the same signed coverage.",
    }


def market_proxy(sessions, iso, fields, valid_shape):
    prices = fields["close"]
    volumes = fields["volume"]
    amounts = fields["amount"]
    active = valid_shape & (volumes > 0)
    n = len(sessions)
    proxy_rows = []
    level = 100.0
    levels = np.full(n, np.nan)
    turnover = np.zeros(n)
    proxy_ret = np.full(n, np.nan)
    advancers, decliners, limits = np.zeros(n), np.zeros(n), np.full(n, np.nan)
    counts = []
    for j, day in enumerate(sessions):
        live = active[:, j]
        observed = fields["is_limit_down_est"][:, j]
        valid_limit = np.isfinite(observed) & live
        if np.any(valid_limit):
            limits[j] = np.count_nonzero(observed[valid_limit] == 1)
        values = amounts[live, j]
        turnover[j] = np.sum(values[np.isfinite(values) & (values > 0)])
        adjacent = live & active[:, j - 1] if j else live
        count = int(np.count_nonzero(adjacent))
        counts.append(count)
        if not count:
            continue
        if not j:
            prices_today = dict.fromkeys(SHAPE_FIELDS[:-1], level)
        else:
            previous_close = prices[adjacent, j - 1]
            prices_today = {field: level * float(np.mean(fields[field][adjacent, j] / previous_close))
                            for field in SHAPE_FIELDS[:-1]}
            changes = prices[adjacent, j] - previous_close
            advancers[j], decliners[j] = np.count_nonzero(changes > 0), np.count_nonzero(changes < 0)
            proxy_ret[j] = prices_today["close"] / level - 1
            level = prices_today["close"]
            prices_today["low"] = min(prices_today["low"], prices_today["open"], level)
            prices_today["high"] = max(prices_today["high"], prices_today["open"], level)
        levels[j] = level
        proxy_rows.append({
            "observation_date": iso[j], "available_at": iso[j] + "T15:00:00+08:00",
            **prices_today, "volume": float(np.sum(volumes[adjacent, j])),
        })
    features = {}
    for j in range(n):
        moved = advancers[j] + decliners[j]
        row = {
            "advancers": float(advancers[j]) if j and counts[j] else None,
            "decliners": float(decliners[j]) if j and counts[j] else None,
            "advance_share": float(advancers[j] / moved) if moved else None,
            "limit_down_count_est": finite_number(limits[j]),
        }
        for span in (5, 20):
            close_tail = levels[j + 1 - span:j + 1] if j >= span else ()
            daily_tail = proxy_ret[j + 1 - span:j + 1] if j >= span else ()
            row[f"amount_change_{span}"] = (
                float(turnover[j] / turnover[j - span] - 1)
                if j >= span and turnover[j - span] > 0 and turnover[j] > 0 else None
            )
            row[f"index_momentum_{span}"] = (
                finite_number(levels[j] / levels[j - span] - 1)
                if j >= span and np.isfinite(levels[j - span]) else None
            )
            row[f"index_deviation_{span}"] = (
                float(levels[j] / np.mean(close_tail) - 1)
                if len(close_tail) == span and np.all(np.isfinite(close_tail)) else None
            )
            row[f"realized_volatility_{span}"] = (
                float(np.std(daily_tail, ddof=1))
                if len(daily_tail) == span and np.all(np.isfinite(daily_tail)) else None
            )
        features[j] = row
    return proxy_rows, features, {
        "price_method": "Chained adjacent-session matched positive OHLCV CN_A common-stock names. Equal weight"
                        " on O/H/L/C divided by each name's preceding close; base 100. No future cap weights.",
        "volume_method": "Sum disclosed QFQ_EVENT_VOLUME across matched names",
        "amount_method": "Sum positive RAW_TURNOVER across all valid active CN_A names each D",
        "breadth_method": "Adjacent matched adjusted close comparison; advance share excludes unchanged names",
        "limit_down_method": "Count selector is_limit_down_est==1 over valid active names",
        "days_with_proxy_bar": len(proxy_rows), "zero_matched_stock_days": sum(count == 0 for count in counts),
        "minimum_positive_adjacent_names": min(count for count in counts if count > 0),
        "proxy_ohlcv_sha256": identity(proxy_rows),
    }


def prepare_common(sessions, codes, eligible, old, membership):
    common = {}
    evidence = []
    for j in np.flatnonzero(sessions >= FIRST_EVAL):
        j = int(j)
        selection = np.flatnonzero(eligible[:, j] & (membership[:, j] > 0))
        finite = np.isfinite(old[selection, j])
        finite_count = int(np.count_nonzero(finite))
        common[j] = selection
        candidates = codes[selection].tolist()
        evidence.append({
            "date": int(sessions[j]), "V4_all_A_eligible": int(np.count_nonzero(eligible[:, j])),
            "pool_A_intersection": int(np.count_nonzero(membership[selection, j] == 1)),
            "pool_B_intersection": int(np.count_nonzero(membership[selection, j] == 2)),
            "same_D_same_pool_count": len(selection), "old31_finite_scores": finite_count,
            "old31_nonfinite_or_missing_scores": len(selection) - finite_count,
            "old31_score_availability": (
                "NO_SIGNED_COMMON_NAMES" if not len(selection)
                else "ZERO_FINITE_SCORE_ALL_FALLBACK" if finite_count == 0
                else "SPARSE_FINITE_SCORES_FALLBACK" if finite_count < 5 else "AT_LEAST_FIVE_FINITE_SCORES"
            ),
            "pool_sha256": identity(candidates),
            "objective_anomaly": "COMMON_POOL_LT_5" if len(selection) < 5 else None,
        })
    return common, evidence


class StockHistory:
    """Dictionary-like lazy input source for the unchanged R3 entry point."""

    def __init__(self, session, *, future=False, untruncated=False):
        self.session = session
        self.future = future
        self.untruncated = untruncated

    def get(self, symbol, default):
        stock = STATE["stock_lookup"].get(symbol)
        if stock is None:
            return default
        all_dates = STATE["valid_per_stock"][stock]
        stop = np.searchsorted(all_dates, self.session, side="right")
        start = 0 if self.untruncated else max(0, stop - BAR_ENVELOPE)
        stop = len(all_dates) if self.future else stop
        dates = all_dates[start:stop]
        fields = STATE["fields"]
        iso = STATE["iso"]
        arrays = [fields[field][stock, dates] for field in SHAPE_FIELDS]
        return ({
            "observation_date": iso[j], "available_at": iso[j] + "T15:00:00+08:00",
            "open": float(o), "high": float(h), "low": float(l), "close": float(c), "volume": float(v),
        } for j, o, h, l, c, v in zip(dates, *arrays, strict=True))


def r3_run(session, *, future=False, untruncated=False, pool_indices=None):
    d = STATE["iso"][session]
    all_market = STATE["market"]
    market = all_market if future else [bar for bar in all_market if bar["observation_date"] <= d]
    indices = STATE["common"][session] if pool_indices is None else pool_indices
    pool = STATE["codes"][indices].tolist()
    return STATE["r3"].route_top5(
        market, StockHistory(session, future=future, untruncated=untruncated),
        pool, d=d, t_cut=cutoff(d), code_sha256=STATE["router_sha"],
    )


def phase_scores(result):
    return {symbol: (values["score"], values["stock_phase_id"], values["hard_veto_ids"])
            for symbol, values in result["stock_evidence"].items()}


def check_anchor(day):
    session = STATE["day_lookup"][day]
    prefix = r3_run(session, untruncated=True)
    future = r3_run(session, future=True, untruncated=True)
    phases = phase_scores(prefix)
    require(prefix == future, f"R3_PHYSICAL_PREFIX_MISMATCH:{day}")
    bounded = r3_run(session)
    require(phase_scores(bounded) == phases and bounded["market_evidence"] == prefix["market_evidence"],
            f"R3_46_BAR_PHASE_SCORE_EQUIVALENCE_MISMATCH:{day}")
    for longer, short in zip(prefix["slots"], bounded["slots"], strict=True):
        fields = ("symbol", "score", "rank", "stock_phase_id", "route_branch_id", "fallback_triggered", "fallback_reason")
        require(all(longer[field] == short[field] for field in fields), f"R3_46_BAR_ROUTE_EQUIVALENCE_MISMATCH:{day}")
    primary_tickets = [slot["ticket_sha256"] for slot in prefix["slots"]]
    primary_coverage = sum(ticket is not None for ticket in primary_tickets)
    witness = {
        "date": day, "same_market_regime": True, "same_full_stock_score_phase_witness": True,
        "same_top5_route_rank_ticket_sha256": True, "eligible_stock_witness_count": len(phases),
        "market_regime_id": prefix["market_regime_id"], "all_eligible_stock_evidence_sha256": identity(prefix["stock_evidence"]),
        "untruncated_ticket_sha256": primary_tickets,
        "bounded_46_ticket_sha256": [slot["ticket_sha256"] for slot in bounded["slots"]],
        "46_bar_equivalence": "SAME_PHASE_SCORES_RANK_ROUTE; OBSERVATION_COUNTS_AND_TICKET_SHA_NOT_COMPARED",
        "PK_common_pool_top5_coverage": primary_coverage,
        "PK_common_pool_five_ticket_witness_complete": primary_coverage == 5,
        "five_ticket_witness_scope": "PK_COMMON_POOL",
        "audit_only_witness": None,
    }
    if primary_coverage < 5:
        population, sample = STATE["audit_only_anchor_pools"][session]
        audit_prefix = r3_run(session, untruncated=True, pool_indices=sample)
        audit_future = r3_run(session, future=True, untruncated=True, pool_indices=sample)
        require(audit_prefix == audit_future, f"R3_AUDIT_ONLY_PHYSICAL_PREFIX_MISMATCH:{day}")
        audit_tickets = [slot["ticket_sha256"] for slot in audit_prefix["slots"]]
        require(len(audit_tickets) == 5 and all(audit_tickets), f"R3_AUDIT_ONLY_FIVE_TICKETS_MISSING:{day}")
        witness["five_ticket_witness_scope"] = "AUDIT_ONLY_OBSERVED_CN_A_POOL"
        witness["audit_only_witness"] = {
            "observed_same_D_population_count": population,
            "sample_count": len(sample), "stock_evidence_count": len(audit_prefix["stock_evidence"]),
            "market_regime_id": audit_prefix["market_regime_id"],
            "all_eligible_stock_evidence_sha256": identity(audit_prefix["stock_evidence"]),
            "untruncated_ticket_sha256": audit_tickets,
            "exact_full_vs_physical_prefix_dict_match": True,
            "PK_return_or_pool_effect": False,
        }
    return witness


def route_one(session):
    result = r3_run(session)
    return session, result["market_regime_id"], result["slots"]


def _board_limit(symbol, session):
    bands = EXECUTION_RULE["board_limit_pct"]
    if symbol.endswith(".BJ"):
        return bands["BJ"]
    if (symbol.startswith(("688", "689"))
            or (symbol.startswith(("300", "301")) and session >= EXECUTION_RULE["ChiNext_20pct_from"])):
        return bands["STAR_CHINEXT"]
    return bands["MAIN"]


def _open_outcome(stock, session, *, entry):
    ev = STATE["r6"]
    fields = STATE["fields"]
    if not STATE["present"][stock, session]:
        return ev.KNOWN_NOT_FILLED, None
    price, volume = (fields[name][stock, session] for name in ("open", "volume"))
    if np.isnan(price) or volume == 0:
        return ev.KNOWN_NOT_FILLED, None
    if not np.isfinite(price) or not np.isfinite(volume) or price <= 0 or volume < 0:
        return "DATA_ANOMALY", None
    high, low = fields["high"][stock, session], fields["low"][stock, session]
    if not np.isfinite(high) or not np.isfinite(low) or high < price or low > price:
        return "DATA_ANOMALY", None
    if abs(high - low) <= EXECUTION_RULE["one_word_high_low_tolerance_qfq"]:
        change = fields["pct_chg"][stock, session]
        if not np.isfinite(change):
            previous = fields["pre_close"][stock, session]
            if not np.isfinite(previous) or previous <= 0:
                return "UNKNOWN_EXEC", None
            change = 100 * (price / previous - 1)
        band = (_board_limit(STATE["codes"][stock], int(STATE["sessions"][session]))
                - EXECUTION_RULE["near_limit_tolerance_pct_points"])
        if (entry and change >= band) or (not entry and change <= -band):
            return ev.KNOWN_NOT_FILLED, None
    return ev.EXECUTABLE, str(float(price))


def execution(stock, signal):
    ev = STATE["r6"]
    iso = STATE["iso"]
    entry = signal + EXECUTION_RULE["entry_session_offset"]
    if entry >= len(iso):
        return ev.ExecutionEvidence("UNMATURED")
    status, entry_open = _open_outcome(stock, entry, entry=True)
    if status == ev.KNOWN_NOT_FILLED:
        return ev.ExecutionEvidence(status, no_fill_confirmed_session=iso[entry])
    if status != ev.EXECUTABLE:
        return ev.ExecutionEvidence(status)
    exits = {}
    for horizon in ev.HORIZONS:
        target = entry + horizon
        if target < len(iso):
            outcome, price = _open_outcome(stock, target, entry=False)
            exits[horizon] = ev.ExitObservation(iso[target], outcome, price)
    return ev.ExecutionEvidence(ev.EXECUTABLE, iso[entry], entry_open, exits)


def evaluator_inputs(routes, daily_evidence, old, r7):
    ev = STATE["r6"]
    common, issued, outcomes = [], {"R3": {}, "OLD_31": {}}, {"R3": {}, "OLD_31": {}}
    for (session, regime, slots), audit in zip(routes, daily_evidence, strict=True):
        iso = STATE["iso"][session]
        require(audit["date"] == STATE["sessions"][session], "COMMON_DATE_ORDER_DRIFT")
        choices = STATE["common"][session]
        codes = STATE["codes"]
        pool = tuple(codes[choices].tolist())
        common.append(ev.CommonDay(iso, regime, pool))
        audit["regime"] = regime
        for slot in slots:
            if slot["symbol"] is None:
                continue
            ticket = ev.Ticket(iso, slot["symbol"], slot["rank"], slot["ticket_sha256"], cutoff(iso),
                               cutoff(iso), regime, slot["stock_phase_id"], slot["route_branch_id"],
                               slot["fallback_triggered"], slot["fallback_reason"], slot["code_sha256"],
                               slot["config_sha256"])
            issued["R3"].setdefault(iso, []).append(ticket)
            outcomes["R3"][ticket.ticket_sha256] = execution(STATE["stock_lookup"][slot["symbol"]], session)
        values = old[choices, session]
        sortable = np.where(np.isfinite(values), -values, np.inf)
        order = np.lexsort((choices, sortable))[:5]
        for rank, position in enumerate(order, 1):
            idx = choices[position]
            symbol = str(codes[idx])
            value = finite_number(values[position])
            fallback = value is None
            branch = "OLD_31_SIGNED_POOL_SYMBOL_FALLBACK" if fallback else "OLD_31_T5_SCORE"
            fallback_reason = None
            if fallback:
                fallback_reason = ("NO_FINITE_ARCHIVED_SCORE_DAY" if audit["old31_finite_scores"] == 0
                                   else "FINITE_SCORE_SHORTAGE")
            signed_sha = identity([iso, symbol, rank, regime, value, r7.ACT098_MODEL_SHA, audit["pool_sha256"]])
            ticket = ev.Ticket(iso, symbol, rank, signed_sha, cutoff(iso), cutoff(iso), regime, "OLD_31_FROZEN_T5",
                               branch, fallback, fallback_reason, r7.ACT098_MODEL_SHA,
                               r7.ACT098_MODEL_SHA)
            issued["OLD_31"].setdefault(iso, []).append(ticket)
            outcomes["OLD_31"][ticket.ticket_sha256] = execution(idx, session)
    return common, issued, outcomes


def settled_metrics(days, cost, horizon):
    ev = STATE["r6"]
    statuses = Counter()
    routes = {label: Counter() for label in ("primary", "fallback")}
    executable_returns = []
    daily_returns = []
    hits = settled = 0
    for day in days:
        resolved = 0
        day_sum = 0.0
        for slot in day["slots"]:
            outcome = slot["outcomes"][horizon]
            label = outcome["status"]
            statuses[label] += 1
            net = outcome["by_cost"][cost]["net_return"]
            hit = outcome["by_cost"][cost]["hit"]
            if net is not None:
                value = float(net)
                day_sum += value
                executable_returns.append(value)
            if hit is not None:
                hits += hit
                settled += 1
                resolved += 1
            ticket = slot["ticket"]
            if ticket is not None:
                bucket = routes["fallback" if ticket.fallback_triggered else "primary"]
                bucket["issued"] += 1
                if hit is None:
                    bucket["unresolved"] += 1
                else:
                    bucket["settled"] += 1
                    bucket["hits"] += hit
        if resolved == 5:
            daily_returns.append((day["session"], day_sum / 5))
    nav = peak = 1.0
    max_drawdown = 0.0
    drawdown_end = None
    peak_day = None
    worst_from = None
    worst_day = min(daily_returns, key=lambda row: row[1]) if daily_returns else (None, None)
    for day, daily_return in daily_returns:
        nav = max(0.0, nav * (1 + daily_return))
        if nav >= peak:
            peak, peak_day = nav, day
        drawdown = 1 - nav / peak
        if drawdown > max_drawdown:
            max_drawdown, drawdown_end, worst_from = drawdown, day, peak_day
    denominator = 5 * len(days)
    issued = routes["primary"]["issued"] + routes["fallback"]["issued"]
    exit_pending = statuses[ev.EXIT_UNFILLED_PENDING]
    pending_only_base = settled + exit_pending
    return {
        "day_count": len(days), "fixed_denominator": denominator,
        "observed_hits": hits, "settled_slots": settled, "unsettled_slots": denominator - settled,
        "strict_hit_rate": hits / denominator if denominator and settled == denominator else None,
        "settled_only_hit_rate": hits / settled if settled else None,
        "identification_hit_lower": hits / denominator if denominator else None,
        "identification_hit_upper": (hits + denominator - settled) / denominator if denominator else None,
        "exit_pending_only_diagnostic_bound": {
            "resolved_plus_exit_pending_slots": pending_only_base,
            "exit_unfilled_pending_slots": exit_pending,
            "other_unresolved_slots_excluded": denominator - pending_only_base,
            "hit_lower": hits / pending_only_base if pending_only_base else None,
            "hit_upper": (hits + exit_pending) / pending_only_base if pending_only_base else None,
        },
        "settled_executable_mean_return": float(np.mean(executable_returns)) if executable_returns else None,
        "primary_share": routes["primary"]["issued"] / issued if issued else None,
        "fallback_share": routes["fallback"]["issued"] / issued if issued else None,
        "status_counts": {label: statuses[label] for label in ev.STATUS_CODES},
        "settled_branch_hit": {
            key: {"issued": route["issued"], "settled": route["settled"], "unresolved": route["unresolved"],
                  "hits": route["hits"], "settled_only_hit_rate": route["hits"] / route["settled"] if route["settled"] else None}
            for key, route in routes.items()
        },
        "complete_day_5_of_5_PnL_proxy": {
            "days_used": len(daily_returns), "day_count_total": len(days),
            "worst_day": worst_day[0], "worst_daily_1_over_5_contribution": worst_day[1],
            "max_peak_to_trough_drawdown": max_drawdown if daily_returns else None,
            "max_drawdown_peak_day": worst_from, "max_drawdown_trough_day": drawdown_end,
        },
    }


def group_metrics(days):
    return {cost: {h: settled_metrics(days, cost, h) for h in STATE["r6"].HORIZONS}
            for cost in STATE["r6"].COSTS_BPS}


def event_lags(ledger, anchors, end):
    records = []
    indices = {int(day["session"].replace("-", "")): i for i, day in enumerate(ledger)}
    for anchor in anchors:
        j = indices[anchor]
        baseline = ledger[j - 1]["regime"] if j else None
        first_switch = next((
            (i - j, day) for i, day in enumerate(ledger[j:], j)
            if int(day["session"].replace("-", "")) <= end and day["regime"] != baseline
        ), (None, None))
        offset, changed = first_switch
        records.append({
            "anchor": anchor, "previous_regime": baseline,
            "anchor_regime": ledger[j]["regime"], "sessions_to_first_changed_regime": offset,
            "changed_at": changed["session"] if changed else None, "changed_to": changed["regime"] if changed else None,
        })
    return records


def report_groups(report):
    ledger = report["ledger"]
    ev = STATE["r6"]
    by_year = {}
    years = (2022, 2023, 2024, 2025)
    for year in years:
        year_days = [day for day in ledger if day["session"].startswith(str(year))]
        by_year[year] = {regime: group_metrics([day for day in year_days if day["regime"] == regime])
                         for regime in ev.REGIMES}
    extreme = {}
    for window, (start, end, anchors) in EVENT_WINDOWS.items():
        days = [day for day in ledger if to_iso(start) <= day["session"] <= to_iso(end)]
        extreme[window] = {
            "inclusive_window": [start, end],
            "regime_counts": dict(Counter(day["regime"] for day in days)),
            "regime_switching_lag": event_lags(ledger, anchors, end),
            "metrics": group_metrics(days),
        }
    return {
        "strict_R6": report["scores"], "score_complete": report["score_complete"],
        "dispatch_slot_counts": report["dispatch_slot_counts"],
        "settled_and_identification_bounds": group_metrics(ledger),
        "by_regime_settled_and_bounds": {
            regime: group_metrics([day for day in ledger if day["regime"] == regime]) for regime in ev.REGIMES
        },
        "year_x_regime": by_year, "extreme_windows": extreme,
    }


def _slot_features(day, slot):
    observed = STATE["iso_lookup"][day["session"]]
    row = {**STATE["market_features"][observed], "stock_relative_strength_5": None, "stock_relative_strength_20": None}
    ticket = slot["ticket"]
    if ticket is None:
        return row
    index = STATE["stock_lookup"][ticket.security_id]
    prices = STATE["fields"]["close"][index]
    for span in (5, 20):
        market_return = row[f"index_momentum_{span}"]
        if observed >= span and market_return is not None and prices[observed] > 0 and prices[observed - span] > 0:
            row[f"stock_relative_strength_{span}"] = finite_number(prices[observed] / prices[observed - span] - 1 - market_return)
    return row


def _smd(hit_values, miss_values):
    hit = np.asarray([value for value in hit_values if value is not None and np.isfinite(value)])
    miss = np.asarray([value for value in miss_values if value is not None and np.isfinite(value)])
    standardized = None
    if len(hit) >= 2 and len(miss) >= 2:
        dispersion = float(np.sqrt((np.var(hit, ddof=1) + np.var(miss, ddof=1)) / 2))
        if dispersion > 0:
            standardized = float((np.mean(hit) - np.mean(miss)) / dispersion)
    return {
        "hits_observed_n": len(hit), "resolved_misses_observed_n": len(miss),
        "hit_missing_n": len(hit_values) - len(hit), "miss_missing_n": len(miss_values) - len(miss),
        "hit_mean": float(np.mean(hit)) if len(hit) else None,
        "resolved_miss_mean": float(np.mean(miss)) if len(miss) else None,
        "SMD": standardized,
    }


def residual_diagnostics(report):
    ev = STATE["r6"]
    subset = {regime: [] for regime in ev.REGIMES}
    for day in report["ledger"]:
        subset[day["regime"]].extend((slot, _slot_features(day, slot)) for slot in day["slots"])
    table = {}
    feature_names = (*MARKET_FEATURES, "stock_relative_strength_5", "stock_relative_strength_20")
    for regime, observations in subset.items():
        table[regime] = {}
        for cost in ev.COSTS_BPS:
            table[regime][cost] = {}
            for horizon in ev.HORIZONS:
                hits, misses = [], []
                unresolved = 0
                for slot, features in observations:
                    value = slot["outcomes"][horizon]["by_cost"][cost]["hit"]
                    if value is None:
                        unresolved += 1
                    else:
                        (hits if value else misses).append(features)
                table[regime][cost][horizon] = {
                    "unresolved_slots_excluded": unresolved, "known_no_fill_counted_as_resolved_miss": True,
                    "feature_SMD": {
                        name: _smd([row[name] for row in hits], [row[name] for row in misses])
                        for name in feature_names
                    },
                }
    return table


def next_single_variable(diagnostics):
    # Fixed descriptive priority on R3 40 bp H5. The same window proposes, never validates, a feature.
    candidates = []
    for regime, measures in diagnostics.items():
        for feature, row in measures[40][5]["feature_SMD"].items():
            hit, miss = row["hits_observed_n"], row["resolved_misses_observed_n"]
            observed = hit + miss
            missing = row["hit_missing_n"] + row["miss_missing_n"]
            if row["SMD"] is not None and min(hit, miss) >= 30 and missing * 5 <= observed + missing:
                candidates.append((abs(row["SMD"]), feature, regime, row["SMD"]))
    if not candidates:
        return {"decision": "NO_VARIABLE_MEETS_DESCRIPTIVE_COVERAGE", "feature": None}
    _, feature, regime, effect = sorted(candidates, key=lambda row: (-row[0], row[1], row[2]))[0]
    return {"decision": "ONE_DESCRIPTIVE_R9_HYPOTHESIS", "feature": feature, "regime": regime, "SMD": effect,
            "currency": "Primary 40 bp R3 H5 descriptive association; no tuning or causal claim"}


def run(workers, anchors_only):
    begin = monotonic()
    r7 = load_code("pft_act104_r7_custody", R7_PATH, R7_SHA)
    r3 = load_code("pft_act104_r8_frozen_r3", r7.ROUTER_PATH, r7.ROUTER_SHA)
    r6 = load_code("pft_act104_r8_frozen_r6", r7.EVALUATOR_PATH, r7.EVALUATOR_SHA)
    require(sha256(r3.config_json_bytes()).hexdigest() == r7.ROUTE_CONFIG_SHA, "SHA_MISMATCH:R3_CONFIG")
    require(r6.BLOCK_LENGTH == 5 and r6.BOOTSTRAP_SEED == 20261205 and r6.BOOTSTRAP_REPLICATES == 10_000,
            "R6_PREREGISTERED_CI_DRIFT")
    require(0 < workers <= 18, "WORKER_COUNT_OUT_OF_SCOPE")
    manifest_path = r7.PAIR / "generations" / (r7.GENERATION + ".json")
    lease = r7.PAIR / "leases" / (r7.GENERATION + ".lock")
    r7._regular_stamp(lease)
    with lease.open("rb") as handle:
        fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        r7._verify_pointer(manifest_path)
        manifest = r7._verify_manifest(manifest_path)
        owner = r7._verify_publisher(manifest)
        reader = r7._load_pinned_reader()
        require(manifest["identity"]["market_basis"]["A"]["price_basis"] == "QFQ_ASOF"
                and owner["asof_date"] == 20261204, "DISCLOSED_PRICE_VINTAGE_DRIFT")
        table, blocks, source_receipt = read_panel(r7, reader, manifest)
        r7._recheck_role(reader, manifest["roles"]["selector"], blocks)
        r7._verify_pointer(manifest_path)
    signed = signed_context(r7)
    sessions, codes, fields, present, eligible, valid, calendar_receipt = panel_arrays(table, signed[0])
    del table
    checkpoint("source_bound", rows=source_receipt["CN_A_stock_rows"], eval_days=int(np.count_nonzero(sessions >= FIRST_EVAL)),
               workers=workers, elapsed_s=round(monotonic() - begin, 2), downstream_2026_plus_rows=0)
    old, membership, fold_receipt = old_scores(r7, signed, codes, sessions)
    common, daily_evidence = prepare_common(sessions, codes, eligible, old, membership)
    checkpoint("OLD31_bound", folds=len(fold_receipt["folds"]), elapsed_s=round(monotonic() - begin, 2),
               anomalies=sum(row["objective_anomaly"] is not None for row in daily_evidence))
    del membership, eligible
    iso = tuple(map(to_iso, sessions))
    market, market_features, market_receipt = market_proxy(sessions, iso, fields, valid)
    day_lookup = {int(day): j for j, day in enumerate(sessions)}
    audit_only_anchor_pools = {}
    for anchor in ANCHORS:
        j = day_lookup.get(anchor)
        if j in common and len(common[j]) < 5:
            amount = fields["amount"][:, j]
            observed = np.flatnonzero(valid[:, j] & np.isfinite(amount) & (amount > 0))
            require(len(observed) >= 5, f"R3_AUDIT_ONLY_OBSERVED_POOL_LT_5:{anchor}")
            take = np.linspace(0, len(observed) - 1, min(64, len(observed)), dtype=np.int64)
            audit_only_anchor_pools[j] = (len(observed), observed[take])
    STATE.update({
        "r3": r3, "r6": r6, "router_sha": r7.ROUTER_SHA, "sessions": sessions, "iso": iso,
        "codes": codes, "fields": fields, "present": present, "common": common, "market": market,
        "stock_lookup": {code: j for j, code in enumerate(codes.tolist())},
        "iso_lookup": {day: j for j, day in enumerate(iso)},
        "day_lookup": day_lookup, "audit_only_anchor_pools": audit_only_anchor_pools,
        "valid_per_stock": tuple(np.flatnonzero(row) for row in valid), "market_features": market_features,
    })
    del valid
    require(all(day in STATE["day_lookup"] and STATE["day_lookup"][day] in common for day in ANCHORS),
            "REAL_ANCHOR_DATE_MISSING")
    require(all(sessions[j] <= LAST for j in common), "DOWNSTREAM_2026_PLUS_ROUTER")
    with ProcessPoolExecutor(max_workers=workers, mp_context=get_context("fork")) as executor:
        anchors = list(executor.map(check_anchor, ANCHORS, chunksize=1, buffersize=workers * 2))
        checkpoint("anchors", pass_count=len(anchors), elapsed_s=round(monotonic() - begin, 2))
        if anchors_only:
            return {"task_id": TASK, "evidence_scope": SCOPE, "anchors": anchors, "status": "ANCHORS_ONLY", "FIT": 0}
        routed = []
        for count, result in enumerate(executor.map(route_one, common, chunksize=2, buffersize=workers * 2), 1):
            routed.append(result)
            if count % 25 == 0 or count == len(common):
                checkpoint("routes", completed=count, total=len(common), elapsed_s=round(monotonic() - begin, 2))
    common_days, dispatch, evidence = evaluator_inputs(routed, daily_evidence, old, r7)
    reports = {key: r6.evaluate(iso, common_days, dispatch[key], evidence[key], as_of_session=iso[-1])
               for key in ("R3", "OLD_31")}
    diagnostics = {key: residual_diagnostics(report) for key, report in reports.items()}
    paired = {cost: r6.paired_block_ci(reports["R3"], reports["OLD_31"], cost_bps=cost, seed=20261205)
              for cost in r6.COSTS_BPS}
    shortage_days = sum(row["objective_anomaly"] is not None for row in daily_evidence)
    audit_anchor_count = sum(row["audit_only_witness"] is not None for row in anchors)
    report = {
        "task_id": TASK, "evidence_scope": SCOPE, "status": "DISCLOSED_EXPLORATORY_BASELINE_COMPLETE",
        "dataset_status": "PARTIAL_COMMON_COVERAGE" if shortage_days else "COMPLETE_COMMON_COVERAGE",
        "flags": {**r7.FLAGS, "STRICT_PIT": False, "pit_certified": False},
        "data_window_yyyymmdd": [FIRST, LAST], "common_evaluation_window_yyyymmdd": [FIRST_EVAL, LAST],
        "crown_authorized": False, "runnable_real_evaluation": False,
        "round_10": "SEALED_UNTOUCHED",
        "source_binding": {
            **source_receipt, "generation_manifest_sha256": r7.MANIFEST_SHA, "paired_generation_id": r7.GENERATION,
            "publisher_receipt_sha256": r7.PUBLISHER_SHA, "publisher_generation_id": owner["generation_id"],
            "V4_reader_sha256": r7.READER_SHA, "frozen_R7_custody_helpers_sha256": R7_SHA,
            "R3_route_sha256": r7.ROUTER_SHA, "R3_route_config_sha256": r7.ROUTE_CONFIG_SHA,
            "R6_evaluator_sha256": r7.EVALUATOR_SHA, "A_market_basis": manifest["identity"]["market_basis"]["A"],
            "publisher_pit_certified": owner["pit_certified"], "static_ST_basis": owner["field_basis"]["is_st_snapshot"],
        },
        "frozen_scope": {
            "CN_A_qualifier": CN_A_PREDICATE,
            "CN_A_predicate_sha256": identity(CN_A_PREDICATE),
            "same_pool": "V4 daily full-A eligibility intersect signed old T5 size pool A union B, disjoint by stock/D",
            "OLD31_hybrid_baseline": "Original finite T5 scores first. Remaining ranks use ascending ticker order "
                                     "within the same signed common pool, including all five on a zero-score day. "
                                     "No missing score is assigned a numeric value. Days with fewer than five "
                                     "common names retain the objective anomaly and five-slot ledger.",
            "calendar": "Union of observed V4 CN_A and bound ACT091 key calendar. Differences reported; no common days dropped.",
            "dispatch_time": "Disclosed same-D bars 15:00+08:00 and signal/cutoff 15:30+08:00; no certified availability.",
            "R3_observable_stock_bars": BAR_ENVELOPE,
            "R3_ticket_identity": "R3 evidence observation count is within the fixed 46-bar supplied window.",
            "anchor_audit_only_pool": "Where the PK common pool has fewer than five names, witness-only routing on "
                                      "valid same-D CN_A OHLCV and finite positive amount, at most 64 evenly spaced "
                                      "ascending tickers. No ST imputation, PK eligibility or return use.",
            "execution": "Same-D+1 scheduled open and actual entry+H scheduled exit. No delayed replacement. "
                         "Absent stock-day quote, missing open or zero volume unfilled. Invalid quotes unresolved. "
                         "One-word O=H=L same open bar approximation with 0.2 pct point tolerance near 10/20/30 pct board "
                         "limits. Entry upper lock unfilled, exit lower lock pending. No order-book certification.",
            "execution_rule": EXECUTION_RULE,
            "execution_rule_sha256": identity(EXECUTION_RULE),
            "day_drawdown": "Chronological equal 1/5 opportunity-return proxy after fees on only five-settled days; "
                            "R6 strict regime risk unmodified, descriptive proxy skips incomplete dates.",
            "market_event_lag": "First session at or after anchor with a changed R3 regime versus immediately before anchor.",
            "SMD": "Resolved hit versus known no-fill or executable net<=0. Equal group variance denominator. "
                   "Repeated market D across slots, descriptive dependence and selection; no causal, significance, or fitting claims.",
        },
        "common_calendar": {**calendar_receipt, "N_common_days": len(common_days),
                            "common_sessions_sha256": identity([day.D for day in common_days]),
                            "common_slots_per_horizon": 5 * len(common_days),
                            "PK_pool_at_least_five_days": len(common_days) - shortage_days,
                            "PK_pool_objective_shortage_days": shortage_days,
                            "old31_score_availability_days": dict(Counter(
                                row["old31_score_availability"] for row in daily_evidence
                            )),
                            "daily_coverage_and_pool_hash": daily_evidence},
        "OLD31_score_custody": fold_receipt, "market_proxy": market_receipt, "prefix_anchors": anchors,
        "anchor_witness_counts": {"exact_real_full_prefix_checks": len(anchors),
                                  "real_five_ticket_checks": len(anchors),
                                  "real_five_ticket_PK_common_pool": len(anchors) - audit_anchor_count,
                                  "real_five_ticket_audit_only_pool": audit_anchor_count},
        "R3_and_OLD31": {key: report_groups(report) for key, report in reports.items()},
        "paired_R6_CI": {"pre_registered_replicates": r6.BOOTSTRAP_REPLICATES, "by_cost_bps": paired},
        "residual_SMD": diagnostics,
        "one_R9_variable": next_single_variable(diagnostics["R3"]),
        "downstream_2026_plus_rows": {"V4": 0, "ACT091_context_dates": 0, "ACT092_key_join": 0,
                                      "OLD31_scoring": 0, "router": 0, "evaluator": 0, "diagnostics": 0},
        "not_run": {"strict_PIT_canonical_economic_evaluation": "NOT_RUN", "real_blind_cases_60": "NOT_RUN",
                    "JOINT54_cross_ledger_dedup": "NOT_RUN"},
        "workers": workers, "elapsed_seconds": round(monotonic() - begin, 3),
    }
    checkpoint("summary_ready", common_sessions=len(common_days), elapsed_s=report["elapsed_seconds"])
    return report


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--anchors-only", action="store_true")
    args = parser.parse_args()
    result = run(args.workers, args.anchors_only)
    print(json.dumps(jsonable(result), ensure_ascii=False, allow_nan=False))


if __name__ == "__main__":
    main()
