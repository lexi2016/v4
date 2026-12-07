"""Pure input tape and the frozen IS strategy sources."""

from datetime import date
from fractions import Fraction
import hashlib
import importlib
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from top200_labels import raw_limits
from top200_stage0 import ARCHIVE, FIRST, LAST, QSTART, ROOT, W2, sha

B3 = ARCHIVE / "V4_SUB_B2B3_DNA_EVENT_01"
B3_POLICY = B3 / "stage1/B2B3_STAGE1_LOCK.json"
B3_SHA = "f87a69bb02015ec5290a9a7de5b1752304b184e6cc6fc97fb92885397855efdd"
B3_STAGE0 = B3 / "B2B3_STAGE0_DICTIONARY.json"
B3_STAGE0_SHA = "23ea69d1c946ee5bbe27c9190b51ccdbc103bc60fd8898a4c0dc8cd8648cee36"
W2_EXPECTED = {"sessions": 3407, "cagr": .040614338114681514, "sharpe": .31913438249357123,
               "maxdd": -.5163591737311427, "calmar": .0786552078105008,
               "annualized_two_way_turnover": 17.772319585882467, "total_fee": .747177869854711,
               "fee_savings": .0012391260490868718, "max_accounting_error": 0.0}
STRATEGIES = ("B1-60", "PFT-OLD28_R1", "V4_DUALCORE", "B3_OPT")


def validate(path, expected):
    if sha(path) != expected or path.is_symlink():
        raise ValueError(f"BOUND_INPUT_CHANGED {path}")
    return path


def pure_receipt(directory):
    receipt_path = directory / "TOP200_STAGE0_PROJECTION_RECEIPT.json"
    receipt = json.loads(receipt_path.read_bytes())
    if receipt["last"] != str(LAST) or receipt["first_quote"] != str(QSTART) or receipt["oos_economic_rows_decoded"]:
        raise ValueError("STAGE1_PURE_INPUT_RECEIPT_INVALID")
    files = {item["projected_file"]: item for item in receipt["outputs"]}
    if set(files) != {"IS_QUOTES.parquet", "IS_COMMON_POOL.parquet", "IS_CALENDAR.csv", "IS_B160_SIGNALS.parquet",
                      *(f"IS_PFT_{y}.parquet" for y in range(2008, 2022))}:
        raise ValueError("STAGE1_PURE_FILE_ROSTER_INVALID")
    for name, item in files.items():
        if Path(name).name != name or (directory / name).stat().st_size != item["output_bytes"]:
            raise ValueError(f"PROJECTED_FILE_LENGTH_OR_NAME_INVALID {name}")
        validate(directory / name, item["output_sha256"])
    return receipt


def frozen_modules():
    lock = json.loads(validate(B3_POLICY, B3_SHA).read_bytes())
    dictionary = json.loads(validate(B3_STAGE0, B3_STAGE0_SHA).read_bytes())
    sources = dictionary["source_code_sha256"]
    for name in ("sub_inputs.py", "sub_signals.py", "sub_factors.py"):
        validate(B3 / name, sources[name])
    sys.path.insert(0, str(B3))
    mods = tuple(importlib.import_module(name) for name in ("sub_inputs", "sub_signals", "sub_factors"))
    sys.path.remove(str(B3))
    return lock, mods


def get_quotes(directory, last):
    columns = ["trade_date", "ts_code", "open", "high", "low", "close", "volume", "amount",
               "raw_open", "raw_high", "raw_low", "raw_close", "qfq_relative_factor"]
    q = pq.read_table(directory / "IS_QUOTES.parquet", columns=columns,
                      filters=[("trade_date", "<=", last)], use_threads=False).to_pandas()
    p = pq.read_table(directory / "IS_COMMON_POOL.parquet", columns=["trade_date", "ts_code"],
                      filters=[("trade_date", "<=", last)], use_threads=False).to_pandas()
    return q, p


def aligned_tape(directory, last, modules):
    route = pd.read_csv(directory / "IS_CALENDAR.csv", dtype={"trade_date": str})
    axis = route["trade_date"].to_numpy(dtype="datetime64[D]")
    within = axis <= np.datetime64(last)
    days, regimes = axis[within], route.loc[within, "market_regime"].to_numpy()
    if not len(days) or str(days[0]) != str(QSTART) or str(days[-1]) != str(last):
        raise ValueError("INCOMPLETE_PURE_CALENDAR")
    quote, pool = get_quotes(directory, last)
    return align_frames(quote, pool, days, regimes, modules, directory)


def align_frames(quote, pool, days, regimes, modules, directory):
    loader, _, _ = modules
    tape = loader._aligned(quote, pool, days, regimes, int(np.searchsorted(days, np.datetime64(FIRST))),
                           {"pure_input_directory": str(directory), "decoded_quote_max": str(days[-1])})
    qd, qs = loader._axis_keys(quote, days, tape.codes)
    raw = {}
    for field in ("open", "high", "low", "close", "qfq_relative_factor"):
        source = field if field == "qfq_relative_factor" else "raw_" + field
        raw[field] = np.full(tape.close.shape, np.nan)
        raw[field][qd, qs] = quote[source].to_numpy(dtype=float)
    confirmed = (tape.ohlc_valid & tape.volume_positive
                 & loader._bar_valid(raw["open"], raw["high"], raw["low"], raw["close"]))
    limits = raw_limits(days, tape.codes, confirmed, raw, raw["qfq_relative_factor"],
                        loader._opening_flags, loader._nominal_bands, loader.REFORM, tape.suspended)
    return tape, limits


def common_factor_arrays(tape, factor_module):
    good = tape.ohlc_valid & tape.volume_positive
    close = np.where(good, tape.close, np.nan)
    opening = np.where(good, tape.open, np.nan)
    amount = np.where(good, tape.amount, np.nan)
    values = factor_module.compute_daily_features(close, opening, amount, tape.common_pool_ew_return).values
    return {label: values[label] for label in ("VCV_20", "ASYM_ILLIQ", "NR_20", "CONVEX_Z")}


def b3_source(tape, signal_result, factors, lock, factor_module, *, begin=None):
    chosen = lock["selected_factors"]["B3"]
    if chosen != ["CONVEX_Z", "VCV_20"]:
        raise ValueError("FROZEN_B3_FACTOR_LIST_CHANGED")
    base = signal_result.base["B3"]
    options = {}
    counts = {f"R{i}": 0 for i in range(1, 6)}
    raw_counts = dict(counts)
    start = tape.warmup_sessions if begin is None else begin
    retained = {}
    for d in range(start, len(tape.days)):
        ids = np.flatnonzero(base[d])
        state = tape.regimes[d]
        raw_counts[state] += len(ids)
        if len(ids):
            passed = ~np.logical_or.reduce([
                factor_module.tail20(factors[name][d], tape.common_pool[d], side="HIGH")[ids] for name in chosen
            ])
            ids = ids[passed]
        counts[state] += len(ids)
        retained[d] = set(ids)
        options[d] = ids if state in {"R3", "R4"} else np.empty(0, dtype=np.int64)
    sample_count = 0
    if str(tape.days[-1]) == str(LAST):
        if list(raw_counts.values()) != [120, 411, 1114, 3085, 1040] or list(counts.values()) != [55, 157, 475, 1257, 297]:
            raise ValueError(f"FROZEN_B3_IS_TRIGGER_COUNT_MISMATCH {raw_counts} {counts}")
        sample_path = B3 / "stage1/B2B3_IS_DNA_SAMPLE.csv"
        sample = pd.read_csv(validate(sample_path, lock["is_outputs"][sample_path.name]["sha256"]))
        code_index = dict(zip(tape.codes, range(len(tape.codes)), strict=True))
        for event in sample.loc[sample["baseline"].eq("B3")].itertuples(index=False):
            d = int(np.searchsorted(tape.days, np.datetime64(event.signal_date, "D")))
            s = code_index[event.stock_code]
            if str(tape.days[d]) != event.signal_date or not base[d, s] or (s in retained[d]) != event.combo_retains:
                raise ValueError(f"FROZEN_B3_DNA_ROW_NOT_REPRODUCED {event.signal_date} {event.stock_code}")
            sample_count += 1
        if sample_count == 0:
            raise ValueError("FROZEN_B3_DNA_WITNESS_MISSING")
    return options, {"B3_BASE_by_regime": raw_counts, "B3_OPT_all_states_before_R3_R4_gate": counts,
                     "selected_factors": chosen, "frozen_source_sha256": B3_SHA,
                     "matched_archived_b3_dna_samples": sample_count,
                     "full_historical_per_stock_identity": "CANNOT_CONFIRM_NO_ARCHIVED_FULL_DAILY_EVENT_LEDGER"}


def b1_source(directory, tape, *, filename="IS_B160_SIGNALS.parquet"):
    table = pq.read_table(directory / filename, columns=["signal_date", "raw_regime", "entry_codes"])
    d = table.to_pandas()
    d["signal_date"] = pd.to_datetime(d["signal_date"])
    result = {}
    day_map = {np.datetime64(q, "D"): i for i, q in enumerate(tape.days)}
    code_map = dict(zip(tape.codes, range(len(tape.codes)), strict=True))
    for day, route, supplied in d.itertuples(index=False, name=None):
        key = np.datetime64(day, "D")
        if key not in day_map:
            continue
        i = day_map[key]
        if i in result or tape.regimes[i] != f"R{route}":
            raise ValueError("B1_FROZEN_SIGNAL_SCOPE_OR_REGIME_MISMATCH")
        names = supplied.split("|") if isinstance(supplied, str) and supplied else ()
        if len(set(names)) != len(names):
            raise ValueError("B1_DUPLICATE_SIGNAL")
        result[i] = np.asarray([code_map[k] for k in names], dtype=np.int64)
    return result


def pft_source(directory, tape, *, first_year=2008, pattern="IS_PFT_{year}.parquet"):
    out = {}
    code_map = dict(zip(tape.codes, range(len(tape.codes)), strict=True))
    for y in range(first_year, int(str(tape.days[-1])[:4]) + 1):
        d = pq.read_table(directory / pattern.format(year=y),
                          columns=["trade_date", "ts_code", "rank_in_pool", "market_regime", "stock_guard_pass",
                                   "has_model_score", "target_position_weight"],
                          filters=[("trade_date", "<=", date.fromisoformat(str(tape.days[-1])))],
                          use_threads=False).to_pandas()
        d["trade_date"] = d["trade_date"].to_numpy(dtype="datetime64[D]")
        for day, items in d.groupby("trade_date", sort=True):
            i = int(np.searchsorted(tape.days, np.datetime64(day, "D")))
            state = tape.regimes[i]
            scored = items[items["has_model_score"]]
            if items["market_regime"].ne(state).any():
                raise ValueError("PFT_FROZEN_SIGNAL_REGIME_MISMATCH")
            if not len(scored):
                continue
            if state == "R1":
                selected = scored[scored["stock_guard_pass"]].sort_values("rank_in_pool", kind="stable").head(5)
                known = scored[scored["target_position_weight"] > 0].sort_values("rank_in_pool", kind="stable")
                if selected["ts_code"].tolist() != known["ts_code"].tolist():
                    raise ValueError("PFT_R1_RANK_OR_GUARD_PARITY_FAILED")
                out[i] = np.array([code_map[k] for k in selected["ts_code"]], dtype=np.int64)
            else:
                out[i] = np.empty(0, dtype=np.int64)
    return out


def frozen_w2(directory, roster_path):
    path = W2 / "W2_R10_POLICY_LOCK.json"
    policy = json.loads(path.read_bytes())
    if policy["alpha"] != .5 or policy["development_finish"] != str(LAST) or policy["purge_sessions"] != 10:
        raise ValueError("FROZEN_DUALCORE_POLICY_CHANGED")
    for filename in ("w2_inputs.py", "w2_book.py", "wave1_netting.py", "wave1_transition.py"):
        validate(W2 / filename, policy["code_sha256"][filename])
    for p, pin in policy["source_code_sha256"].items():
        validate(Path(p), pin)
    sys.path.insert(0, str(W2))
    original = importlib.import_module("w2_inputs")
    book = importlib.import_module("w2_book")
    sys.path.remove(str(W2))
    roster = json.loads(roster_path.read_bytes())
    if roster["stage0_projection_sha256"] != sha(directory / "TOP200_STAGE0_PROJECTION_RECEIPT.json"):
        raise ValueError("PURE_IS_W2_ANNUAL_ROSTER_NOT_BOUND")
    route = pd.read_csv(directory / "IS_CALENDAR.csv")
    days = route["trade_date"].to_numpy(dtype="datetime64[D]")
    states = route["market_regime"].str[1:].to_numpy(dtype=np.int8)
    source = roster["b1_year_shards"], roster["pft_year_shards"]

    def metadata(end):
        if end != LAST:
            raise ValueError("DUALCORE_IS_ADAPTER_FENCE")
        return {"routing_prefix_data_records": len(days), "b1_year_shards": source[0],
                "pft_year_shards": source[1]}, {}

    def cal(end, count):
        if end != LAST or count != len(days):
            raise ValueError("DUALCORE_IS_CALENDAR_CHANGED")
        return days, states, {"physically_pure": True, "max_trade_date": str(LAST)}

    mapping = {original.BASE: "IS_QUOTES.parquet", original.POOL: "IS_COMMON_POOL.parquet"}

    def quote_projection(path, columns, first, end):
        if end != LAST or path.parent != directory or path.name not in mapping:
            raise ValueError("DUALCORE_DEV_QUOTE_PATH_NOT_PURE")
        pure = directory / mapping[path.name]
        return pq.read_table(pure, columns=list(columns), use_threads=False).to_pandas(), {
            "path": str(pure), "max_trade_date": str(LAST), "physically_pure": True}

    def signed_annual(end, columns, records):
        if end != LAST or records not in source:
            raise ValueError("DUALCORE_UNAUTHORIZED_ANNUAL_SCORE_PROJECTION")
        for year, entry in sorted(records.items()):
            p = Path(entry["path"])
            if p.stat().st_size != entry["bytes"] or int(year) > 2021:
                raise ValueError("DUALCORE_ANNUAL_SCOPE")
            validate(p, entry["sha256"])
            yield pq.read_table(p, columns=list(columns), use_threads=False).to_pandas(), {
                "path": str(p), "sha256": entry["sha256"], "max_year": year, "physically_pure": True}

    original.SOURCE = directory
    original._metadata, original._route_days = metadata, cal
    original._projection, original._annual_scores = quote_projection, signed_annual
    tape = original.load_development()
    begin, stop = int(np.searchsorted(tape.days, np.datetime64(FIRST))), len(tape.days)
    outcome = book.simulate(tape, "V4_DUALCORE", Fraction(1, 2), 60, begin, stop, purge=10, keep_events=True)
    observed = book.score(outcome.daily)
    differences = {k: abs(float(observed[k]) - v) for k, v in W2_EXPECTED.items()}
    if any(v >= 1e-12 for v in differences.values()):
        raise ValueError(f"DUALCORE_FROZEN_DEVELOPMENT_REPLAY_MISMATCH {differences}")
    targets = {}
    for event in outcome.targets:
        key = event["signal_date"]
        names = targets.setdefault(key, set())
        if event["target_notional"] > 0:
            names.update(json.loads(event["ordered_pick_codes"]))
    if len(targets) != observed["sessions"]:
        raise ValueError("DUALCORE_TARGET_AXIS_INCOMPLETE")
    canonical = {key: sorted(value) for key, value in targets.items()}
    digest = hashlib.sha256(json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return canonical, {"w2_policy_sha256": sha(path), "matched_metrics": {k: observed[k] for k in differences},
                       "absolute_metric_differences": differences, "pure_target_keys_sha256": digest,
                       "annual_signal_roster_sha256": sha(roster_path)}
