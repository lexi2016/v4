"""B1-43 daily, offline replay of the frozen S5 shadow portfolio."""

from __future__ import annotations

import argparse
import builtins
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date, datetime, timedelta
import csv
import fcntl
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
import io
import json
import multiprocessing as mp
import os
from pathlib import Path
import pickle
import resource
import sys
import time
from types import ModuleType
from zoneinfo import ZoneInfo

sys.dont_write_bytecode = True
for variable in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS",
                 "VECLIB_MAXIMUM_THREADS", "ARROW_NUM_THREADS"):
    os.environ[variable] = "1"

import numpy as np
import pandas as pd
from threadpoolctl import threadpool_limits

WINDOW_START = 20261202
LOCKS = {"FORWARD_SHADOW_ONLY": True, "RESEARCH_ONLY": True, "FIT": 0,
         "NO_OOS_TUNING": True, "NO_AUTO_CODE_MUTATION": True, "production_allowed": False,
         "buy_gate_updated": False, "orders_sent": False, "TDX_WORK": "FORBIDDEN"}
OBSERVATION = Path.home() / "Desktop/待删除文件夹"
STUDY = Path.home() / "Desktop/学习"
CALENDAR_CONTRACTS = STUDY / "v4_app/contracts"
CALENDAR_CODE_SHA = "eca22a1e45271df45fc0a3b7cec28cec4e448d1af97b80371cc5c3c1953ec0f1"
CALENDAR_DATA_SHA = "9e2638b69e25495478cecb6ed551713178fcb989a63ebb4ecfd59689615f0acb"
OWNER = Path.home() / "Library/Application Support/com.lexi.v35.local/state/research_panel_daily"
ACTIVE = STUDY / "agents调试/_active_runs/B1_43_FORWARD_S5"
WEIGHT_PATH = OBSERVATION / "B1_40_20261203/models/hgb/2026_HGB_WITH_AMT.pkl"
WEIGHT_SHA = "d3c25a1e30fa8b69c2cff64c7c804ab8160b6e2a7136f0cbab409c1d26032a8c"
SCRIPT_SHA = sha256(Path(__file__).read_bytes()).hexdigest()
TACTICS = ("T1", "T2", "T5", "T6")
GATES = ("COUNTER_MA_R12", "L1_CLEAN", "PASS_R135")
COLUMNS = {
    "backtest": ("ts_code", "trade_date", "tradeable_basic", "limit_up_approx", "limit_down_approx"),
    "selector": ("ts_code", "trade_date", "name", "is_st_snapshot", "list_date",
                 "is_one_word_limit_up_est", "is_limit_up_est", "is_limit_down_est",
                 "limit_up_price_est", "limit_down_price_est"),
}
OUTPUTS = ("B1_43_FORWARD_S5_RSI_LEDGER_INIT.json", "B1_43_FORWARD_DAILY_DUAL_TABLE.csv",
           "B1_43_RSI_MISTAKE_BOOK_SCHEMA_AND_LOG.csv", "B1_43_FORWARD_RSI_OPERATIONS_BRIEF.md")
BASIS = {"amount_basis": "RAW_TURNOVER", "price_basis": "QFQ_ASOF", "volume_basis": "QFQ_EVENT_VOLUME"}
WORK = None
ARCHIVE_MODULES = {
    "B1_32_20261202/code/b132_data.py": "bc8c71ea4169a1c909af20f096abd8cd8254e2e755dd25e4d707151d6be938be",
    "B1_33_20261202/code/b133_data.py": "f27df0f4cff5d86d99b3afad4ccbb49ca9f0e2dd3377ba9ec8646fa30086b45f",
    "B1_35_20261203/code/b135_data.py": "3cf86b763b3b9d24e1222f322d02a39c9cb4b3cfb13be746751dcae2a8c78c3f",
    "B1_35_20261203/code/b135_stage_a.py": "cd349e487ed7f92334ffc654ddd84ee997c863ae011a660a18ad51196fc8f2d2",
    "B1_38_R1_20261203/code/b138_ab.py": "222d094e793032905874cbd47535cb0b94374ae74ae5eb506ccc4cc55e8b5ad4",
    "B1_39_20261203/code/b139_data.py": "b26b4de00dc4d5b724531ca7b7cd94e96f5bd1f0738c741bb9fb42daaf242d0b",
    "B1_39_20261203/code/b139_models.py": "ec4878c54f6d08aee58dae9fd1de3a9a74957e76c56a67f136af718524bdc971",
    "B1_40_20261203/code/b140_models.py": "f9f9250239995f6e3c22fd42c62a289a9e179660080f0513cf23287959eb7d82",
    "B1_41_20261204/code/b141_input.py": "2ba29d2082b77a75d98758b2e2200392d6d955f99450b3f9fbee1f68c1ca2026",
    "B1_42_20261204/code/b142_input.py": "9208dac2d0c3d9c5aa3b2054eacab4c0512e3b2f9b71a5c658617fd50db9bdb3",
}


def checked(path, expected=None):
    raw = Path(path).read_bytes()
    actual = sha256(raw).hexdigest()
    if expected is not None and actual != expected:
        raise RuntimeError(f"SOURCE_SHA_MISMATCH:{Path(path).name}")
    return raw, actual


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n").encode()


def finite(value):
    return float(value) if np.isfinite(value) else None


def serialize_quote(raw, scale, shift, flag, limit):
    if not np.isfinite(raw).all():
        return None
    return {"open": float(raw[0]), "close": float(raw[3]), "scale": float(scale), "shift": float(shift),
            "tradeable": bool(flag == 1), "limit_known": bool(limit[2]), "limit_up": bool(limit[0]),
            "limit_down": bool(limit[1])}


def dependencies(archive):
    """Bind only historical Path.home() archive prefixes to the retained bytes."""
    class HistoryHome(type(Path.home())):
        def __truediv__(self, part):
            prefix = Path("Desktop/待删除文件夹")
            path = Path(part)
            if path.is_relative_to(prefix):
                return archive / path.relative_to(prefix)
            return super().__truediv__(part)

    class FrozenPath(type(Path.home())):
        @classmethod
        def home(cls):
            return HistoryHome(Path.home())

    def frozen_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "pathlib" and tuple(fromlist or ()) == ("Path",):
            return type("FrozenModulePath", (), {"Path": FrozenPath})
        return builtins.__import__(name, globals, locals, fromlist, level)

    for relative, signature in ARCHIVE_MODULES.items():
        path = archive / relative
        raw, _ = checked(path, signature)
        if path.stem in sys.modules:
            if sys.modules[path.stem].__file__ != str(path):
                raise RuntimeError(f"FROZEN_MODULE_REBOUND:{path.stem}")
            continue
        module = ModuleType(path.stem)
        module.__file__ = str(path)
        module.__dict__["__builtins__"] = vars(builtins) | {"__import__": frozen_import}
        sys.modules[path.stem] = module
        try:
            exec(compile(raw, str(path), "exec"), vars(module))
        except BaseException:
            sys.modules.pop(path.stem, None)
            raise
    return tuple(sys.modules[name] for name in ("b139_data", "b139_models", "b138_ab", "b142_input"))


def load_weight(path, frozen):
    raw, digest = checked(path, WEIGHT_SHA)
    # A trusted local pickle is opened only after its prior signed digest matches.
    bundle = pickle.loads(raw)
    features = tuple(bundle["feature_names"])
    if features != (*frozen.RANK_NUMERIC, *frozen.RANK_TACTICS):
        raise RuntimeError("FROZEN_FEATURE_ORDER_MISMATCH")
    with threadpool_limits(1):
        prediction = bundle["model"].predict(bundle["smoke_design"])
    if not np.array_equal(prediction, bundle["smoke_expected"]):
        raise RuntimeError("FROZEN_SMOKE_PREDICTION_MISMATCH")
    return bundle, {"status": "MATCH", "file": str(path), "sha256": digest, "bytes": len(raw),
                    "fold": 4, "feature_semantic_count": 15, "design_columns": list(features),
                    "smoke_rows": len(prediction), "python": bundle["python"], "sklearn": bundle["sklearn"]}


def bound_source(day, panel):
    receipt = OWNER / f"receipts/a-{day}.json"
    raw, receipt_sha = checked(receipt)
    publication = json.loads(raw)
    del raw
    f = publication["formula"]
    raw, manifest_sha = checked(f["generation_manifest_path"])
    manifest = json.loads(raw)
    pair = f["paired_publication"]
    pair_doc = json.loads(checked(pair["path"], pair["sha256"])[0])
    reader, reader_pin = panel.owner()._reader()
    if not (int(publication["target_date"]) == manifest["asof_date"] == day
            and f["generation_id"] == manifest["generation_id"] and pair_doc["id"] == pair["id"]
            and manifest["status"] == "CANDIDATE_READY"
            and publication["formula_input_mode"] == "ACCEPTED_ONLY"
            and publication["status"] in ("PASS", "PARTIAL", "READY", "COMPLETE")
            and f["authority"]["final_status"] == "PASS_QFQ_FULL_HISTORY"
            and manifest["market_basis"]["A"] == dict(BASIS, asof_date=day)
            and f["logical_reader_sha256"] == manifest["logical_reader_sha256"] == reader_pin["sha256"]
            and publication["production_allowed"] is False and publication["orders_sent"] is False):
        raise RuntimeError(f"OWNER_GENERATION_CONTRACT_FAILED:{day}")
    for role in COLUMNS:
        digest = publication[f"{role}_sha256"]
        if manifest["candidate_sha256"][role] != digest:
            raise RuntimeError(f"OWNER_POINTER_GENERATION_MISMATCH:{day}:{role}")
        checked(publication[role], digest)
    adjustment = f["adjustment_snapshot"]
    raw, adjustment_sha = checked(adjustment["path"], adjustment["sha256"])
    snapshot = json.loads(raw)
    del raw
    if int(snapshot["asof_date"]) != day:
        raise RuntimeError(f"OWNER_ADJUSTMENT_DATE_MISMATCH:{day}")
    observations = publication["sync"]["authority"]["symbol_reconciliation"]
    scope = {f"{row['symbol']}.{('SZ', 'SH')[row['market']]}" for row in observations if row["market"] in (0, 1)}
    accepted = {f"{row['symbol']}.{('SZ', 'SH')[row['market']]}" for row in observations
                if row["market"] in (0, 1) and row["classification"] == "ACCEPTED" and row["target_date_ready"]}
    unresolved = sum(row["market"] in (0, 1) for row in publication["scope_eligibility"]["unresolved_eligible"])
    proof = {"date": day, "market": "SH_SZ", "receipt": str(receipt), "receipt_sha256": receipt_sha,
             "generation": f["generation_id"], "manifest_sha256": manifest_sha,
             "pair_sha256": pair["sha256"], "adjustment_sha256": adjustment_sha,
             "reader_sha256": reader_pin["sha256"], "historical_pit_certified": False,
             "data_completeness": "PARTIAL" if unresolved or publication["status"] == "PARTIAL" else "COMPLETE",
             "accepted_sh_sz": len(accepted), "reconciled_sh_sz": len(scope),
             "coverage": len(accepted) / len(scope), "unresolved_eligible_sh_sz": unresolved,
             "backtest_sha256": publication["backtest_sha256"], "selector_sha256": publication["selector_sha256"]}
    return publication, snapshot["symbols"], reader, accepted, proof


def project(publication, reader, accepted, axis):
    pieces = {}
    for role, columns in COLUMNS.items():
        source = reader.LogicalFile(publication[role])
        date_type = str(source.schema_arrow.field("trade_date").type)
        cast = str if date_type in ("string", "large_string") else int
        filters = [("trade_date", ">=", cast(axis[0])), ("trade_date", "<=", cast(axis[-1]))]
        frame = source.read(columns=list(columns), filters=filters).to_pandas()
        frame["trade_date"] = pd.to_numeric(frame["trade_date"], errors="raise").astype("int64")
        frame = frame[frame["ts_code"].str.endswith((".SH", ".SZ"))]
        if not frame["trade_date"].isin(axis).all() or frame.duplicated(["ts_code", "trade_date"]).any():
            raise RuntimeError(f"OWNER_PROJECTED_KEYS_INVALID:{role}")
        if set(frame.loc[frame["trade_date"].eq(axis[-1]), "ts_code"]) != accepted:
            raise RuntimeError(f"OWNER_ACCEPTED_KEYS_CONFLICT:{role}:{axis[-1]}")
        pieces[role] = frame.set_index(["ts_code", "trade_date"])
    compatible = pieces["backtest"].join(pieces["selector"], how="left", validate="one_to_one")
    listing = pd.to_numeric(compatible["list_date"].astype("string").str.replace("-", "", regex=False),
                            errors="coerce")
    compatible["list_date"] = listing.where((listing >= 19901201) & (listing <= axis[-1]))
    return compatible


def init_worker(day, axis, warmup, archive):
    global WORK
    rank, _, watch, weather = dependencies(archive)
    owner = rank.base.B130.panel.owner()
    owner.END = day
    owner._codec.cache_clear()
    sys.addaudithook(rank.base.B130.prior.forbid_inet)
    WORK = rank, watch, weather, owner, axis, warmup


def stock(job):
    rank, watch, weather, owner, axis, warmup = WORK
    code, flags, pin, sector, board = job
    base = rank.base
    native, actions, _, read_bytes = owner.load_native(code, pin)
    if native is None or native.empty or actions is None:
        return code, "MISSING_NATIVE_OR_ACTION_LINEAGE", read_bytes
    if int(native.index[-1]) > axis[-1] or any(int(x[0]) > axis[-1] for x in actions):
        raise RuntimeError(f"POST_CUTOFF_NATIVE_OR_ADJUSTMENT:{code}")
    raw_days = native.index.to_numpy(np.int64)
    days = flags.index.to_numpy(np.int64)
    target = int(axis[-1])
    values = rank.FEATURES(code, native, actions, days, calendar=warmup)
    on_day = days[-1] == target and raw_days[-1] == target
    on = np.searchsorted(axis, days)
    breadth = np.zeros((2, len(axis)), np.int64)
    breadth[0, on], breadth[1, on] = values["above_ma60"] & values["ma60_known"], values["ma60_known"]
    volatility = np.full(len(axis), np.nan)
    returns = np.full((2, len(axis)), np.nan)
    volatility[on] = values["vol60"]
    returns[:, on] = [values["ret20"], values["ret60"]]
    # Reuse KB-06's signed SH/SZ bar/limit aggregation. It sees only D's
    # owner keys and affine actions on or before D; buckets do not drive orders.
    rank.WORK = {"records": {code: (0, flags, board)}, "calendar": axis[1:], "axis": axis}
    base.WORK = None, None, None, None, np.zeros(len(axis) - 1, dtype=np.int8)
    weather._EXTRA = {"daily": {name: np.zeros(len(axis), dtype=float)
                               for name in weather.TOTAL_FIELDS}, "rows": []}
    weather._stock_projection(code, native, actions, days, warmup)
    daily = weather._EXTRA["daily"]
    quote = None
    result = None
    if on_day:
        scale, shift = base.OLD._basis(raw_days, actions)
        row = native.loc[:, ["open", "high", "low", "close"]].to_numpy(dtype=float)
        valid = rank._valid_prices(row)
        if valid[-1]:
            up, down, known = [a[-1] for a in weather._EXTRA["rows"][0][2][:3]]
            flags_now = flags.iloc[-1]
            # A known listing exception cannot be a regular one-word limit.
            if daily["limit_excluded_listing"][-1]:
                up, down, known = False, False, True
            quote = serialize_quote(row[-1], scale[-1], shift[-1], flags_now["tradeable_basic"],
                                    (up, down, known))
        w, y, close, amount, vol, ret20, risk = [values[k][-1] for k in
             ("w", "y", "close", "amount20", "vol60", "ret20", "r135")]
        cy, trend = base.old._laggard_trend(np.array([close]), np.array([w]), np.array([y]))
        pool = board < 2 and close > 0 and 50_000_000 <= amount <= 200_000_000
        result = {"code": code, "name": str(flags.iloc[-1]["name"]), "amount20": finite(amount),
                  "cy": finite(cy[0]), "ret20": finite(ret20), "vol60": finite(vol),
                  "sector": sector, "trend": bool(trend[0]), "pool": bool(pool)}
        if pool:
            native_pos = np.searchsorted(warmup, raw_days)
            feature_pos = np.searchsorted(warmup, days)
            raw, scales, shifts, _ = base.old._world_prices(native, actions, warmup)
            white, yellow, raw_close = (np.full(len(warmup), np.nan) for _ in range(3))
            white[feature_pos], yellow[feature_pos] = values["w"], values["y"]
            valid_close = np.isfinite(row[:, 3]) & (row[:, 3] > 0)
            raw_close[native_pos[valid_close]] = row[valid_close, 3]
            _, stabilizes = watch._unrouted_shape(raw, raw_close, scales, shifts, white, yellow)
            rank.WORK.update(calendar=axis[-1:], geometry=[], market={
                name: np.zeros(len(axis), dtype=float) for name in (*rank.MARKET_INTEGER_FIELDS, "amount_sum")})
            # Geometry uses exactly the B139 signal-date calculation.
            rank._capture(code, native, actions, days, calendar=warmup)
            geometry = rank.WORK["geometry"][0][-1][-1]
            result.update(geometry=geometry, p250=base._p250(native, actions, days[-1:])[0],
                          t1=bool(values["track_states"][base.B130.RAW_IDX[1], -1] == 1),
                          t6=bool(base.old._first_turn(raw, white, yellow)[-1]),
                          raw_t2=int(values["track_states"][base.B130.RAW_IDX[0], -1]),
                          risk=int(risk), white=finite(w), yellow=finite(y),
                          stabilizes=bool(stabilizes[-1]))
    return code, result, quote, breadth, volatility, sector, returns, daily, read_bytes


def shard(items):
    start = time.process_time()
    totals, rows, failures = {}, [], []
    native_bytes = 0
    breadth = np.zeros((2, len(WORK[4])), dtype=np.int64)
    for item in items:
        try:
            out = stock(item)
        except (OSError, ValueError, RuntimeError) as error:
            if "POST_CUTOFF" in str(error):
                raise
            failures.append((item[0], f"{type(error).__name__}:{str(error).split(':')[0][:125]}"))
            continue
        if len(out) == 3:
            failures.append(out[:2])
            native_bytes += out[2]
            continue
        code, result, quote, b, vol, sector, returns, daily, byte_count = out
        native_bytes += byte_count
        breadth += b
        rows.append((code, result, quote, vol, sector, returns))
        for name, values in daily.items():
            if name not in totals:
                totals[name] = values.copy()
            else:
                totals[name] += values
    return rows, breadth, totals, failures, native_bytes, time.process_time() - start, os.getpid()


def ordered(rows):
    return sorted(rows, key=lambda row: (row["cy"] if row["cy"] is not None else np.inf, row["code"]))


def shortlist(records, market, rank, frozen, watch, bundle, industry_names):
    breadth, regime, turn = [market[key][-1] for key in ("breadth", "regime", "turn")]
    vol_cut = market["vol_terciles"][1, -1]
    by_code = {item["code"]: item for item in records if item is not None}
    current = list(by_code.values())
    n = len(current)
    if not n:
        raise RuntimeError("EMPTY_SIGNAL_PROJECTION")
    sector = np.array([row["sector"] for row in current])
    amount, returns, volatility = [np.asarray([row[key] for row in current], dtype=float)[:, None]
                                   for key in ("amount20", "ret20", "vol60")]
    laggards = rank.base.old._hot_laggards(
        amount, returns, volatility, sector, np.ones(n, bool), industry_names,
        market["hot_mask"][-1:, 1, 0, :], np.array([[row["trend"]] for row in current]))[:, 0]
    top10 = watch._top10(market)[-1]
    sector_percentile = rank._heat_percentile(market["industry_momentum"][:, 1, :])[-1]
    sector_return = market["industry_momentum"][-1, 0]
    route_bits = (("T5", "T6") if regime == 2 else ("T1",) if regime == 1
                  else ("T2",) if regime == 0 and turn == 1 else ())
    action, morph, near, rank_x, cohort = [], [], [], [], []
    for row, t5 in zip(current, laggards, strict=True):
        if not row["pool"]:
            continue
        s, cy = row["sector"], row["cy"]
        white, yellow, vol = (row[k] for k in ("white", "yellow", "vol60"))
        line = None if white is None or yellow is None else white < yellow
        clean = (line is True and cy is not None and cy < 0.15
                 and vol is not None and np.isfinite(vol_cut) and vol <= vol_cut)
        clean_failed = (line is False or (cy is not None and cy >= 0.15)
                        or (vol is not None and np.isfinite(vol_cut) and vol > vol_cut))
        passes = (row["raw_t2"] == 1, clean, row["risk"] == 0)
        matched = {"T1": row["t1"], "T2": all(passes), "T5": t5, "T6": row["t6"]}
        display = {k: row[k] for k in ("code", "name", "amount20", "cy")}
        display.update(dot_l2=industry_names[s] if s >= 0 else None,
                       hot60_top10=bool(s >= 0 and top10[s]),
                       hot60_top20=bool(s >= 0 and market["hot_mask"][-1, 1, 0, s]))
        cohort.append(row["code"])
        shape = [t for t in ("T1", "T5", "T6") if matched[t]]
        if shape:
            morph.append(display | {"tactics": shape})
        if (regime == 0 and row["raw_t2"] >= 0 and row["risk"] >= 0 and (clean or clean_failed)
                and row["stabilizes"] and sum(passes) == 2):
            near.append(display | {"passed_gates": [g for g, p in zip(GATES, passes) if p],
                                   "missing_gate": GATES[passes.index(False)]})
        active = [t for t in route_bits if matched[t]]
        if not active:
            continue
        action.append(display | {"tactics": active})
        wy, slope, r5, r20, v20, clv = row["geometry"]
        excess = r20 - sector_return[s] if s >= 0 else np.nan
        rank_x.append([cy, wy, slope, row["p250"], r5, r20, v20, vol, clv,
                       np.log(row["amount20"]), sector_percentile[s] if s >= 0 else np.nan,
                       excess, breadth, market["breadth_ma60_chg5"], *(t in active for t in TACTICS)])
    if rank_x:
        values = np.asarray(rank_x, dtype=float)
        model = bundle["model"]
        design = frozen._rank_design(values, np.zeros(len(values)), bundle["transform"])
        with threadpool_limits(1):
            scores = model.predict(design)
        if not np.isfinite(scores).all():
            raise RuntimeError("NONFINITE_FROZEN_PREDICTION")
        action = sorted((row | {"score": float(score)} for row, score in zip(action, scores, strict=True)),
                        key=lambda row: (-row["score"], row["cy"] if row["cy"] is not None else np.inf, row["code"]))
        for i, row in enumerate(action, 1):
            row["rank"] = i
    return action, ordered(morph)[:10], ordered(near)[:5], cohort, route_bits


def collect_day(day, previous, bundle, dependencies_, workers, canary, archive):
    begin = time.monotonic()
    rank, frozen, watch, kb = dependencies_
    panel = rank.base.B130.panel
    publication, symbols, reader, accepted, proof = bound_source(day, panel)
    start_raw = checked(panel.CALENDAR, panel.CALENDAR_SHA)[0]
    frozen_dates = json.loads(start_raw)["calendar_warmup_from_2019"]
    warmup = np.array([*frozen_dates, *previous, day], dtype=np.int64)
    if np.any(np.diff(warmup) <= 0):
        raise RuntimeError("NONCHRONOLOGICAL_OWNER_SESSION_AXIS")
    axis = warmup[-272:]
    views = project(publication, reader, accepted, axis)
    sectors, industry_names, sector_pin = rank.base.B130.prior._sector_manifest()
    if not sectors:
        raise RuntimeError("FROZEN_DOT_L2_SOURCE_MISSING")
    items = [(code, flags.droplevel("ts_code"), panel.native_pin(symbols.get(code)),
              sectors.get(code, -1), rank.base.B132._board_id(code))
             for code, flags in views.groupby(level="ts_code", sort=True, observed=True)]
    del views, symbols, publication
    if canary:
        sample = {"600000.SH", "000001.SZ", "300750.SZ", "688981.SH"}
        items = [item for item in items if item[0] in sample]
    if not items:
        raise RuntimeError("EMPTY_OWNER_SCOPE")
    print(json.dumps({"phase": "D_KEYS_VERIFIED", "day": day, "accepted": len(accepted),
                      "native_count": len(items), "workers": workers}, ensure_ascii=False), flush=True)
    rows, failures, pids = [], [], set()
    total = {k: np.zeros(len(axis), float) for k in kb.TOTAL_FIELDS}
    breadth = np.zeros((2, len(axis)), np.int64)
    read_bytes = cpu = 0
    shard_count = min(len(items), workers * 3)
    batches = [items[i::shard_count] for i in range(shard_count)]
    with ProcessPoolExecutor(max_workers=workers, mp_context=mp.get_context("spawn"),
                             initializer=init_worker, initargs=(day, axis, warmup, archive)) as pool:
        for number, (parts, b, partial, problems, byte_count, cost, pid) in enumerate(pool.map(shard, batches), 1):
            rows.extend(parts)
            failures.extend(problems)
            breadth += b
            for key, column in partial.items():
                total[key] += column
            read_bytes += byte_count
            cpu += cost
            pids.add(pid)
            if number == shard_count or number % workers == 0:
                print(json.dumps({"phase": "NATIVE_SHARDS", "day": day, "done": number,
                                  "total": shard_count, "errors": len(failures)}), flush=True)
    rows.sort(key=lambda row: row[0])
    if not rows:
        raise RuntimeError(f"NO_VERIFIED_NATIVE_SYMBOLS:{day}:{Counter(error for _, error in failures)}")
    vol = np.asarray([r[3] for r in rows])
    sector_sum = np.zeros((2, len(industry_names), len(axis)))
    sector_n = np.zeros_like(sector_sum, dtype=np.int64)
    for _, _, _, _, s, returns in rows:
        if s >= 0:
            good = np.isfinite(returns)
            sector_sum[:, s, :] += np.where(good, returns, 0)
            sector_n[:, s, :] += good
    market = rank.MARKET(breadth, vol, sector_sum, sector_n)
    day_data, kb_states = kb._market_state(total)
    last = float(market["breadth"][-1])
    change = last - float(market["breadth"][-6])
    market["breadth_ma60_chg5"] = change
    refined = watch._refine_market(market["breadth"], market["turn"], market["regime"])
    # The stock-level slots and benchmark use only the receipts already ready
    # at D. Subsequent source revisions never replace an historical snapshot.
    action, morph, near, cohort, route = shortlist([row[1] for row in rows], market, rank, frozen, watch,
                                                   bundle, industry_names)
    exact_quotes = {code: quote for code, _, quote, *_ in rows if quote is not None}
    measured = {code for code, signal, *_ in rows if signal is not None}
    failures_d = accepted - measured
    if failures_d:
        proof["data_completeness"] = "PARTIAL"
    proof.update(native_bars_verified_sh_sz=len(measured), accepted_d_feature_missing=len(failures_d),
                 native_coverage=len(measured) / len(accepted),
                 failure_reason_counts=dict(Counter(reason for _, reason in failures)),
                 failure_examples=failures[:10], dot_l2_pin=sector_pin,
                 dot_l2_scope="FROZEN_STATIC_B1_MAP_AS_OF_20261201",
                 canary=canary)
    market_day = {"breadth_ma60": finite(last), "breadth_ma60_chg5": finite(change),
                  "ma60_numerator": int(breadth[0, -1]), "ma60_denominator": int(breadth[1, -1]),
                  "weak_two_consecutive_decreases": bool(last < .3491 and
                       market["breadth"][-3] > market["breadth"][-2] > last),
                  "market_state": str(refined[-1]), "route": list(route),
                  "kb06": f"R{kb_states[-1]}" if kb_states[-1] else "UNKNOWN",
                  "limit_up_count": int(total["limit_up"][-1]),
                  "limit_down_count": int(total["limit_down"][-1]),
                  "limit_computable_count": int(total["limit_members"][-1]),
                  "limit_scissors": finite(day_data["SCISSOR"][-1])}
    compute = {"worker_pids": sorted(pids), "worker_cpu_seconds": cpu, "native_read_bytes": read_bytes,
               "wall_seconds": time.monotonic() - begin, "workers_requested": workers}
    return proof, market_day, action, morph, near, cohort, exact_quotes, compute


def available(quote, side):
    if not quote or not quote["limit_known"]:
        return "quote_or_limit_unconfirmed"
    if not quote["tradeable"]:
        return "market_untradeable"
    if side == "buy" and quote["limit_up"]:
        return "buy_blocked_limit_up"
    if side == "sell" and quote["limit_down"]:
        return "sell_delayed_limit_down"
    return None


def price_factor(entry, exit_quote, field):
    active_scale = exit_quote["scale"] / entry["scale"]
    basis = active_scale * (entry["open"] - entry["shift"]) + exit_quote["shift"]
    if basis <= 0 or exit_quote[field] <= 0:
        return None
    return exit_quote[field] / basis


def new_account(fee):
    return {"fee_total_bp": fee, "cash": 1_000_000.0, "nav": 1_000_000.0,
            "peak_nav": 1_000_000.0, "drawdown": 0., "max_drawdown": 0.,
            "held": [], "closed": []}


def run_account(account, source, quotes, prior, market, day, day_slot):
    """Apply the pre-existing S5 trade clock and settled-cash order."""
    baseline = account["nav"]
    fee = account["fee_total_bp"] / 20_000.
    cash = account["cash"]
    holdings, closed = account["held"], account["closed"]
    log, signals = [], []
    unsettled = 0.

    def resolve_exit(lot, field):
        quote = quotes.get(lot["code"])
        block = available(quote, "sell")
        factor = price_factor(lot["entry"], quote, field) if block is None else None
        if factor is None:
            log.append({"code": lot["code"], "event": block or "exit_basis_unconfirmed", "phase": field})
            return None
        proceeds = lot["principal"] * factor * (1 - fee)
        closed.append(lot | {"exit_date": day, "exit_phase": field, "exit_price": quote[field],
                             "exit_reason": lot["pending"] or "T+30", "net_proceeds": proceeds,
                             "net_pnl": proceeds - lot["spent"]})
        log.append({"code": lot["code"], "event": "shadow_sell", "phase": field,
                    "price": quote[field], "net_rmb": proceeds,
                    "reason": lot["pending"] or "T+30"})
        return proceeds

    live = []
    for lot in holdings:
        net = resolve_exit(lot, "open") if lot["pending"] else None
        if net is None:
            live.append(lot)
        else:
            unsettled += net
    held = {lot["code"] for lot in live}
    bought = 0
    reserve = baseline * 0.02
    for row in prior["opening_plan"] if prior else ():
        if len(live) >= 10:
            break
        code = row["code"]
        if code in held:
            continue
        quote = quotes.get(code)
        block = available(quote, "buy")
        if block:
            log.append({"code": code, "event": block, "phase": "open"})
            continue
        spent = min(baseline * 0.098 * (1 + fee), cash - reserve)
        if spent <= 0:
            log.append({"code": code, "event": "cash_reserve", "phase": "open"})
            break
        cash -= spent
        live.append({"code": code, "signal_date": prior["date"], "signal_slot": day_slot - 1,
                     "entry_date": day, "entry_slot": day_slot, "entry": quote,
                     "spent": spent, "principal": spent / (1 + fee), "peak": 1.,
                     "mark": 1., "pending": None, "tactics": row["tactics"],
                     "amount20": row["amount20"], "entry_weather": prior["market"]["market_state"],
                     "entry_kb06": prior["market"]["kb06"]})
        held.add(code)
        bought += 1
        log.append({"code": code, "event": "shadow_buy", "phase": "open",
                    "price": quote["open"], "spent_rmb": spent})
    cash += unsettled
    holdings = []
    stale = 0
    for lot in live:
        elapsed = day_slot - lot["signal_slot"]
        if not lot["pending"] and elapsed >= 30:
            signals.append({"code": lot["code"], "reason": "T+30", "clock": "D_CLOSE"})
            net = resolve_exit(lot, "close")
            if net is not None:
                cash += net
                continue
        quote = quotes.get(lot["code"])
        mark = price_factor(lot["entry"], quote, "close") if quote else None
        if mark is not None:
            lot["mark"] = mark
            lot["peak"] = max(lot["peak"], mark)
        else:
            stale += 1
        days_held = day_slot - lot["entry_slot"] + 1
        if not lot["pending"] and elapsed < 30 and days_held >= 10:
            trail = mark is not None and lot["peak"] >= 1.15 and mark / lot["peak"] <= 0.92
            weak = market["weak_two_consecutive_decreases"]
            if trail or weak:
                lot["pending"] = "BOTH" if trail and weak else "PROFIT_TRAIL" if trail else "REGIME_WEAK"
                signals.append({"code": lot["code"], "reason": lot["pending"], "clock": "D_PLUS_1_OPEN"})
        holdings.append(lot)
    if cash < -1e-9 or len(holdings) > 10 or len({r["code"] for r in holdings}) != len(holdings):
        raise RuntimeError("SHADOW_ONE_SLOT_OR_CASH_INVARIANT")
    exposure = sum(lot["principal"] * lot["mark"] for lot in holdings)
    nav = cash + exposure
    if nav <= 0:
        raise RuntimeError("SHADOW_NAV_NONPOSITIVE")
    peak = max(nav, account["peak_nav"])
    drawdown = nav / peak - 1.
    amount = [lot["amount20"] for lot in holdings + closed]
    account.update(cash=cash, nav=nav, exposure=exposure, held=holdings, closed=closed,
                   peak_nav=peak, drawdown=drawdown, max_drawdown=min(drawdown, account["max_drawdown"]),
                   median_amount20=finite(np.median(amount)) if amount else None)
    return {"events": log, "exit_signals": signals, "bought": bought, "nav": nav,
            "prior_nav": baseline, "stale_marks": stale, "basis": "PARTIAL" if stale else source["data_completeness"]}


def peer_entry(codes, quotes):
    return {code: quotes[code] for code in dict.fromkeys(codes) if available(quotes.get(code), "buy") is None}


def peer_result(entries, quotes, exit_phase, excluded=None, fee=40):
    ratios = []
    for code, entry in entries.items():
        q = quotes.get(code)
        if code == excluded or available(q, "sell") is not None:
            continue
        factor = price_factor(entry, q, exit_phase)
        if factor is not None:
            ratios.append(factor * (1 - fee / 20000.) / (1 + fee / 20000.) - 1)
    return finite(np.mean(ratios)) if ratios else None, len(ratios)


def watch_cycle(book, prior, quote, day, account, day_log):
    if prior is None:
        return
    plan = {r["code"] for r in prior["opening_plan"]}
    old_held = {r["code"] for r in prior["accounts"]["40"]["held"]}
    selected = {row["code"] for row in day_log["events"] if row["event"] == "shadow_buy"}
    # Disjoint groups are fixed from the signal snapshot and actual opened slots.
    peers = peer_entry(prior["peer_cohort"], quote)
    replacements = {r["code"]: peers[r["code"]] for r in prior["ranked_candidates"]
                    if r["code"] in peers and r["code"] not in (plan | old_held | selected)}
    if selected:
        book["peer_batches"][str(prior["date"])] = {"entries": peers, "replacements": replacements,
                                                    "intended": len(prior["peer_cohort"])}
    observed = peer_entry([r["code"] for r in prior["morphology_watch"] + prior["near_t2_watch"]], quote)
    comparison, count = peer_result(observed, quote, "close")
    # The gate compares like-for-like D+1 intraday observation returns and the
    # complete contemporaneous shadow account NAV change.
    eligible = bool(count and plan and day_log["stale_marks"] == 0 and
                    not any(r["event"] == "quote_or_limit_unconfirmed" and r["phase"] == "open"
                            for r in day_log["events"]))
    if eligible and day_log["bought"] == 0:
        book["idle_streak"] = (book["idle_streak"] + [{"date": day, "observation_return": comparison,
                               "shadow_return": account["nav"] / day_log["prior_nav"] - 1,
                               "observation_count": count}])[-7:]
    else:
        book["idle_streak"] = []


def rsi_cycle(book, account, quotes, day, slot, day_log):
    new_entries = [row for row in account["held"] + account["closed"] if row["entry_date"] == day]
    closed_today = {row["code"] + str(row["signal_date"]): row for row in account["closed"] if row["exit_date"] == day}
    for trade in new_entries:
        key = trade["code"] + str(trade["signal_date"])
        book["pending"][key] = {"trade": trade.copy(), "t10_logged": False, "t30_logged": False,
                                "counterfactual_logged": False}
    for key, pending in list(book["pending"].items()):
        entered = pending["trade"]
        closed = closed_today.get(key)
        if closed:
            pending["trade"] = closed
        latest = pending["trade"]
        cohort = book["peer_batches"].get(str(entered["signal_date"]), {})
        measure = []
        if closed:
            measure.append(("MATURE_CLOSE", closed["exit_phase"],
                            closed["net_pnl"] / closed["spent"]))
        held_session = slot - entered["entry_slot"] + 1
        elapsed = slot - entered["signal_slot"]
        quote = quotes.get(entered["code"])
        factor = price_factor(entered["entry"], quote, "close") if available(quote, "sell") is None else None
        mark = factor * 0.998 / 1.002 - 1 if factor is not None else None
        if not pending["t10_logged"] and held_session >= 10:
            measure.append(("T+10_OBSERVATION", "close", mark if held_session == 10 else None))
            pending["t10_logged"] = True
        if not pending["t30_logged"] and elapsed >= 30:
            measure.append(("T+30_OBSERVATION", "close", mark if elapsed == 30 else None))
            pending["t30_logged"] = True
        for kind, phase, stock_return in measure:
            peers, peer_n = peer_result(cohort.get("entries", {}), quotes, phase, excluded=entered["code"])
            backup, backup_n = peer_result(cohort.get("replacements", {}), quotes, phase)
            book["residuals"].append({"kind": kind, "date": day, "code": entered["code"],
                "signal_date": entered["signal_date"], "tactics": entered["tactics"],
                "status": "MEASURED" if None not in (stock_return, peers, backup) else "PARTIAL",
                "actual_net_return": stock_return, "same_pool_equal_weight": peers, "replacement_equal_weight": backup,
                "actual_minus_pool": stock_return - peers if stock_return is not None and peers is not None else None,
                "actual_minus_replacement": stock_return - backup if stock_return is not None and backup is not None else None,
                "same_pool_n": peer_n, "same_pool_intended_n": cohort.get("intended"), "replacement_n": backup_n,
                "net_pnl_rmb": closed["net_pnl"] if kind == "MATURE_CLOSE" else None,
                "exit_rule": latest.get("exit_reason"), "market_state": entered["entry_weather"],
                "kb06": entered["entry_kb06"]})
        early = latest.get("exit_reason") in ("PROFIT_TRAIL", "REGIME_WEAK", "BOTH")
        if early and elapsed >= 30 and not pending["counterfactual_logged"] and factor is not None:
            hold = latest["principal"] * factor * 0.998 - latest["spent"]
            book["residuals"].append({"kind": "T+30_EXIT_COUNTERFACTUAL", "date": day, "code": entered["code"],
                "signal_date": entered["signal_date"], "exit_rule": latest["exit_reason"], "status": "MEASURED",
                "net_pnl_rmb": latest["net_pnl"], "hold_t30_net_pnl_rmb": hold,
                "exit_counterfactual_delta_rmb": latest["net_pnl"] - hold, "elapsed_sessions": elapsed})
            pending["counterfactual_logged"] = True
        if pending["t30_logged"] and latest.get("exit_date") and (not early or pending["counterfactual_logged"]):
            del book["pending"][key]
    active_batches = {str(row["trade"]["signal_date"]) for row in book["pending"].values()}
    book["peer_batches"] = {k: v for k, v in book["peer_batches"].items() if k in active_batches}
    weather = book["weather"].setdefault(market_key(day_log["market"]), {
        "days": 0, "pnl_rmb": 0., "max_observed_drawdown": 0., "nav_return_product": 1.})
    weather["days"] += 1
    weather["pnl_rmb"] += account["nav"] - day_log["prior_nav"]
    weather["max_observed_drawdown"] = min(weather["max_observed_drawdown"], account["drawdown"])
    weather["nav_return_product"] *= account["nav"] / day_log["prior_nav"]


def market_key(market):
    return f"{market['market_state']}/{market['kb06']}"


def worst_weather(buckets):
    losses = [(values["pnl_rmb"], key) for key, values in buckets.items() if values["pnl_rmb"] < 0.]
    if not losses:
        return None
    pnl, key = min(losses)
    return {"bucket": key, "cumulative_pnl_rmb": pnl}


def gates(book, account):
    closed = account["closed"]
    samples, days = len(closed), len({t["exit_date"] for t in closed})
    maturity = samples >= 20 and days >= 10
    loss = account["drawdown"]
    alarm = "RED" if loss <= -.18 else "YELLOW" if loss <= -.12 else "CLEAR"
    idle = book["idle_streak"]
    shadow = np.prod([1 + r["shadow_return"] for r in idle]) - 1.
    observed = np.prod([1 + r["observation_return"] for r in idle]) - 1.
    selected = Counter()
    contributions = {}
    if maturity:
        for t in TACTICS:
            records = [r for r in book["residuals"] if r["kind"] == "MATURE_CLOSE" and t in r["tactics"]]
            measured = [r for r in records if r["actual_minus_pool"] is not None]
            selected[t] = {"trades": len(records), "pool_pairs": len(measured),
                           "win_rate": sum(r["actual_net_return"] > 0 for r in records) / len(records) if records else None,
                           "mean_pool_excess": float(np.mean([r["actual_minus_pool"] for r in measured])) if measured else None}
        for rule in ("PROFIT_TRAIL", "REGIME_WEAK", "BOTH"):
            paired = [r["exit_counterfactual_delta_rmb"] for r in book["residuals"]
                      if r["kind"] == "T+30_EXIT_COUNTERFACTUAL" and r["exit_rule"] == rule]
            contributions[rule] = {"pairs": len(paired), "sum_delta_rmb": sum(paired)}
    losers = []
    if alarm != "CLEAR":
        all_pnl = closed + [r | {"net_pnl": r["principal"] * r["mark"] - r["spent"], "exit_date": None}
                            for r in account["held"]]
        losers = [{k: r.get(k) for k in ("code", "tactics", "signal_date", "exit_date", "net_pnl",
                                         "entry_weather", "entry_kb06", "exit_reason")}
                  for r in sorted(all_pnl, key=lambda r: r["net_pnl"]) if r["net_pnl"] < 0][:5]
    return {"mature_sample": {"status": "TRIGGERED" if maturity else "COLLECTING",
                              "closed_trades": samples, "distinct_mature_exit_days": days,
                              "required_trades": 20, "required_days": 10,
                              "cycle_summary": {"by_tactic": dict(selected), "exit_contribution": contributions,
                                                "weather": book["weather"], "worst_weather": worst_weather(book["weather"])} if maturity else None},
            "drawdown": {"status": alarm, "latest": loss, "max_drawdown": account["max_drawdown"],
                         "threshold_yellow": -.12, "threshold_red": -.18, "top_loss": losers},
            "idle": {"status": "TRIGGERED" if len(idle) == 7 and shadow < observed else "COLLECTING",
                     "consecutive_opportunity_days": len(idle), "required_days": 7,
                     "shadow_return": float(shadow) if idle else None,
                     "watch_return": float(observed) if idle else None}}


def atomic_write(path, payload):
    tempfile = path.with_name(f".{path.name}.{os.getpid()}.partial")
    try:
        with tempfile.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tempfile, path)
        folder_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder_fd)
        finally:
            os.close(folder_fd)
    finally:
        tempfile.unlink(missing_ok=True)


def read_chain(directory):
    days = []
    previous = None
    for path in sorted(directory.glob("*.json")):
        envelope = json.loads(path.read_bytes())
        payload = envelope["payload"]
        digest = sha256(json_bytes(payload)).hexdigest()
        if (payload["date"] != int(path.stem) or envelope["sha256"] != digest
                or payload["previous_sha256"] != previous or payload["weight_sha256"] != WEIGHT_SHA):
            raise RuntimeError(f"IMMUTABLE_SNAPSHOT_CHAIN_MISMATCH:{path.name}")
        days.append(envelope)
        previous = digest
    return days


def commit_day(directory, previous, date, projection, account, rsi):
    source, market, action, morph, near, cohort, quotes, compute = projection
    prior = previous[-1]["payload"] if previous else None
    slot = len(previous)
    logs = {fee: run_account(data, source, quotes, prior, market, date, slot)
            for fee, data in account.items()}
    logs["40"]["market"] = market
    watch_cycle(rsi, prior, quotes, date, account["40"], logs["40"])
    rsi_cycle(rsi, account["40"], quotes, date, slot, logs["40"])
    held = {row["code"] for row in account["40"]["held"]}
    free = 10 - len(held)
    model_candidates = [r for r in action if r["code"] not in held]
    plan = model_candidates[:free]
    dual = {"opening_plan": plan, "exit_signals": logs["40"]["exit_signals"],
            "morphology_watch": morph, "near_t2_watch": near}
    dual_sha = sha256(json_bytes(dual)).hexdigest()
    payload = {"date": date, "source": source, "market": market, "dual_table_sha256": dual_sha, **dual,
               "ranked_candidates": action, "peer_cohort": cohort, "matching": logs,
               "gates": gates(rsi, account["40"]), "accounts": account, "rsi": rsi, "compute": compute,
               "previous_sha256": previous[-1]["sha256"] if previous else None, "weight_sha256": WEIGHT_SHA,
               "producer_script_sha256": SCRIPT_SHA, "scope": LOCKS, "recorded_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat()}
    digest = sha256(json_bytes(payload)).hexdigest()
    path = directory / f"{date}.json"
    if path.exists():
        raise RuntimeError(f"IMMUTABLE_SNAPSHOT_EXISTS:{date}")
    atomic_write(path, json_bytes({"sha256": digest, "payload": payload}))
    # Detach the serialized day from mutable accounts used by the next session.
    return {"sha256": digest, "payload": json.loads(json_bytes(payload))}


def csv_bytes(rows, columns):
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
    writer.writeheader()
    for row in rows:
        writer.writerow({k: json.dumps(v, ensure_ascii=False, sort_keys=True) if isinstance(v, (list, dict)) else v
                         for k, v in row.items()})
    return stream.getvalue().encode()


def report(directory, output, chain, weight, calendar_receipt, argv, parent_cpu, wall):
    latest = chain[-1]["payload"]
    days = [x["payload"] for x in chain]
    tables, summaries = [], []
    for envelope, day in zip(chain, days, strict=True):
        source, market = day["source"], day["market"]
        meta = {"date": day["date"], "data_completeness": source["data_completeness"],
                "coverage": source["coverage"], "accepted_sh_sz": source["accepted_sh_sz"],
                "native_coverage": source["native_coverage"], "snapshot_sha256": envelope["sha256"],
                "dual_table_sha256": day["dual_table_sha256"], **market}
        lengths = {f"{key}_count": len(day[key]) for key in
                   ("opening_plan", "ranked_candidates", "morphology_watch", "near_t2_watch", "exit_signals")}
        summaries.append(meta | lengths | {"fills_40bp": day["matching"]["40"]["bought"],
                         "nav_40bp": day["matching"]["40"]["nav"], "nav_60bp": day["matching"]["60"]["nav"],
                         "shadow_day_status": day["matching"]["40"]["basis"]})
        tables.append(meta | lengths | {"table": "ACTION", "record": "SUMMARY"})
        tables.append(meta | lengths | {"table": "PRE_ROUTE_WATCH", "record": "SUMMARY"})
        for key, table, tag in (("opening_plan", "ACTION", "D_PLUS_1_OPEN_PLAN"),
                                 ("exit_signals", "ACTION", "EXIT_SIGNAL"),
                                 ("morphology_watch", "PRE_ROUTE_WATCH", "TOP10_MORPHOLOGY"),
                                 ("near_t2_watch", "PRE_ROUTE_WATCH", "TOP5_NEAR_T2")):
            tables.extend(meta | row | {"table": table, "record": tag, "rank": i}
                          for i, row in enumerate(day[key], start=1))
    trades = latest["rsi"]["residuals"]
    gate_rows = [{"date": latest["date"], "kind": f"GATE_{name.upper()}", "status": gate["status"], "detail": gate}
                 for name, gate in latest["gates"].items()]
    weather_rows = [{"date": latest["date"], "kind": "MARKET_WEATHER", "market_state": key,
                     "status": "MEASURED", "net_pnl_rmb": values["pnl_rmb"], "detail": values}
                    for key, values in latest["rsi"]["weather"].items()]
    worst = worst_weather(latest["rsi"]["weather"])
    weather_rows.append({"date": latest["date"], "kind": "MARKET_WEATHER_WORST",
                         "market_state": worst["bucket"] if worst else None,
                         "status": "NEGATIVE_BUCKET" if worst else "NO_NEGATIVE_BUCKET",
                         "net_pnl_rmb": worst["cumulative_pnl_rmb"] if worst else None,
                         "detail": worst})
    initial_rows = [] if trades else [
        {"date": latest["date"], "kind": label, "status": "WAITING_FOR_MATURITY",
         "detail": {"pending_trades": len(latest["rsi"]["pending"])}}
        for label in ("MATURE_CLOSE", "T+10_OBSERVATION", "T+30_OBSERVATION", "T+30_EXIT_COUNTERFACTUAL")]
    snapshot_names = [{"date": e["payload"]["date"], "sha256": e["sha256"],
                       "path": str(directory / f"{e['payload']['date']}.json")} for e in chain]
    account_views = {fee: {k: (len(val) if k == "closed" else val) for k, val in acct.items()}
                     for fee, acct in latest["accounts"].items()}
    initial = {"task": "B1-43", "CODEX_MAC_window": "7/10", "status": "FORWARD_SHADOW_ONLY",
               "window_start": WINDOW_START, "latest_owner_session": latest["date"], "scope": LOCKS,
               "weight": weight, "calendar": calendar_receipt, "weather_diagnostics": {
                   "by_bucket": latest["rsi"]["weather"], "worst_bucket": worst}, "coverage": [d["source"] for d in days], "dual_table_summary": summaries,
               "snapshots": snapshot_names, "shadow_accounts": account_views, "gates": latest["gates"],
               "readiness": "RUNNABLE", "snapshot_kind": "DATED_OWNER_GENERATION_BOOTSTRAP",
               "cash_and_execution": "40/60bp total round trip cost (20/30bp per side). "
                    "Open sells free a slot immediately, proceeds settle after D+1 opening buys. "
                    "Unconfirmed D+1 buy expires without a fill. Blocked sales stay pending.",
               "T30_basis": "T+30 uses signal session plus 30 sessions. Early exits compare same lot at the first eligible T+30-or-later close.",
               "compute": {"source_sessions": {str(d["date"]): d["compute"] for d in days},
                           "run_parent_cpu_seconds": parent_cpu, "run_wall_seconds_before_reporting": wall,
                           "parent_peak_rss_macos_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}}
    plain = [
        json_bytes(initial),
        csv_bytes(tables, ("date", "table", "record", "data_completeness", "coverage", "accepted_sh_sz",
                           "native_coverage", "snapshot_sha256", "dual_table_sha256", "market_state",
                           "breadth_ma60", "breadth_ma60_chg5", "ma60_numerator", "ma60_denominator",
                           "limit_up_count", "limit_down_count", "limit_computable_count", "limit_scissors", "kb06",
                           "route", "opening_plan_count", "ranked_candidates_count", "exit_signals_count",
                           "morphology_watch_count", "near_t2_watch_count", "rank", "code", "name", "tactics",
                           "dot_l2", "score", "amount20", "cy", "hot60_top10", "hot60_top20",
                           "passed_gates", "missing_gate", "reason", "clock")),
        csv_bytes(trades + initial_rows + weather_rows + gate_rows, ("date", "kind", "status", "code",
                   "signal_date", "market_state", "kb06", "tactics", "exit_rule", "actual_net_return",
                   "same_pool_equal_weight", "actual_minus_pool", "replacement_equal_weight",
                   "actual_minus_replacement", "same_pool_n", "same_pool_intended_n", "replacement_n",
                   "net_pnl_rmb", "hold_t30_net_pnl_rmb", "exit_counterfactual_delta_rmb", "elapsed_sessions", "detail")),
    ]
    import shlex
    market = latest["market"]
    pct = market["breadth_ma60"]
    percent = "未知" if pct is None else f"{pct:.2%}"
    brief = [
        "# B1-43 S5 每日盘后前瞻操作简报",
        "",
        "## 每日运行",
        "",
        "等权威 A 股日线生成当日回执后执行一次。脚本会核验签名并只处理尚未冻结的交易日。当前账户只记研究影子成交。",
        "",
        "V4 权威 A 股日历当前签名覆盖 2026 年。进入 2027 年前，应由日历 owner 发布新年度合同并验签接入。"
        "超出已签年度时，脚本停止推进快照和撮合。",
        "",
        "```sh", shlex.join(argv), "```",
        "",
        "## 本轮双表",
        "",
        f"已处理 {', '.join(str(d['date']) for d in days)}。最新 {latest['date']} 为 {market['market_state']}，"
        f"MA60 广度 {percent}，KB-06 {market['kb06']}。计划开仓 {len(latest['opening_plan'])}，"
        f"形态观察 {len(latest['morphology_watch'])}，准 T2 {len(latest['near_t2_watch'])}。",
        "",
        "PARTIAL 表基于当日已接受且原生行情可核的子集。报价或一字板缺证时不推算成交。",
        "",
        "## 错题本",
        "",
        "20 笔已平仓且分布在至少 10 个成熟交易日时生成周期诊断。回撤达到 -12% 或 -18% 分别提示黄灯和红灯。"
        "连续 7 个可评估机会日无开仓且落后于观察池时生成复核提醒。",
        "",
        "## 原件签名",
        "",
        "| 原件 | 字节数 | SHA-256 |",
        "|---|---:|---|",
        *(f"| {name} | {len(data)} | {sha256(data).hexdigest()} |" for name, data in zip(OUTPUTS[:3], plain, strict=True)),
        "",
        "`FORWARD_SHADOW_ONLY=true`、`RESEARCH_ONLY=true`、`FIT=0`、`NO_AUTO_CODE_MUTATION=true`、"
        "`production_allowed=false`、`buy_gate_updated=false`、`orders_sent=false`、`TDX_WORK=FORBIDDEN`。",
    ]
    all_bytes = [*plain, ("\n".join(brief) + "\n").encode()]
    if any(len(data) > 8_500_000 for data in all_bytes):
        raise RuntimeError("ORIGINAL_DELIVERY_FILE_EXCEEDS_8500000_BYTES")
    output.mkdir(parents=True, exist_ok=True)
    for name, data in zip(OUTPUTS, all_bytes, strict=True):
        atomic_write(output / name, data)
    return summaries


def market_calendar():
    code = CALENDAR_CONTRACTS / "trading_calendar.py"
    config = CALENDAR_CONTRACTS / "market_calendar_2026.json"
    raw, code_sha = checked(code, CALENDAR_CODE_SHA)
    _, config_sha = checked(config, CALENDAR_DATA_SHA)
    spec = spec_from_file_location("_b1_43_v4_calendar_contract", code)
    module = module_from_spec(spec)
    sys.modules[module.__name__] = module
    exec(compile(raw, str(code), "exec"), vars(module))
    return module, module.load_market_calendar(config), {
        "contract_path": str(code), "contract_sha256": code_sha,
        "market": "a_share", "calendar_path": str(config), "calendar_sha256": config_sha}


def select_days(end, now=None, receipts=None):
    module, calendar, provenance = market_calendar()
    now = now if now is not None else datetime.now(ZoneInfo(calendar.timezone))
    current = int(now.strftime("%Y%m%d"))
    if end and end > current:
        raise ValueError("REQUESTED_END_IN_FUTURE")
    limit = end or current
    if limit // 10000 != calendar.year:
        raise RuntimeError(f"V4_A_SHARE_CALENDAR_YEAR_NOT_CERTIFIED:{limit}")
    day = date.fromisoformat(str(WINDOW_START))
    stop = date.fromisoformat(str(limit))
    eligible = []
    while day <= stop:
        key = day.strftime("%Y%m%d")
        state = module.resolve_market_states(calendar, key)["a_share"]
        if state == module.TradingDayState.UNKNOWN:
            raise RuntimeError(f"V4_A_SHARE_SESSION_UNKNOWN:{key}")
        is_half = state == module.TradingDayState.HALF_TRADING_DAY_AM
        if is_half or state == module.TradingDayState.FULL_TRADING_DAY:
            close = calendar.markets["a_share"]["half_day_close" if is_half else "full_day_close"]
            if not close:
                raise RuntimeError(f"V4_A_SHARE_SESSION_CLOSE_UNKNOWN:{key}")
            if day < now.date() or now.strftime("%H%M") >= close:
                eligible.append(int(key))
        day += timedelta(days=1)
    directory = receipts if receipts is not None else OWNER / "receipts"
    present = {int(path.stem[2:]) for path in directory.glob("a-????????.json") if path.stem[2:].isdigit()}
    ready = [day for day in eligible if day in present]
    if ready and ready != eligible[:len(ready)]:
        expected = next(day for day in eligible if day < ready[-1] and day not in present)
        raise RuntimeError(f"DATED_OWNER_INTERNAL_SESSION_GAP:{expected}:LATER_RECEIPT:{ready[-1]}")
    receipt = provenance | {"contract_year": calendar.year,
                            "new_year_requires_verified_owner_calendar": True,
                            "owner_ready_contiguous_sessions": ready,
                            "waiting_for_owner_receipt": eligible[len(ready):]}
    return ready, receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state-dir", type=Path, default=ACTIVE / "daily")
    parser.add_argument("--output-dir", type=Path, default=ACTIVE / "output")
    parser.add_argument("--archive-root", type=Path, default=ACTIVE / "assets/archive")
    parser.add_argument("--weight", type=Path, default=ACTIVE / "assets/2026_HGB_WITH_AMT.pkl")
    parser.add_argument("--workers", type=int, default=max(1, min((os.cpu_count() or 2) - 4, 14)))
    parser.add_argument("--end", type=int, help="Optionally stop after this YYYYMMDD owner session.")
    parser.add_argument("--canary", action="store_true", help="Verify a four-code projection without writing state or reports.")
    args = parser.parse_args()
    try:
        if not 1 <= args.workers <= (os.cpu_count() or 1):
            raise ValueError("WORKER_COUNT_OUT_OF_RANGE")
        if args.state_dir.resolve() == args.output_dir.resolve():
            raise ValueError("STATE_AND_OUTPUT_DIRECTORIES_MUST_DIFFER")
        for directory in (args.state_dir.resolve(), args.output_dir.resolve()):
            if not directory.is_relative_to(ACTIVE.resolve()):
                raise ValueError("STATE_AND_OUTPUT_DIRS_MUST_BE_IN_B1_43_ACTIVE_ROOT")
        run(args)
    except (OSError, RuntimeError, KeyError, ValueError) as exc:
        parser.exit(1, f"B1_43_STOP: {exc}\n")


def run(args):
    args.archive_root = args.archive_root.resolve()
    dependencies_ = dependencies(args.archive_root)
    rank, frozen, _, _ = dependencies_
    sys.addaudithook(rank.base.B130.prior.forbid_inet)
    bundle, receipt = load_weight(args.weight, frozen)
    sessions, calendar_receipt = select_days(args.end)
    if not sessions or sessions[0] != WINDOW_START:
        raise RuntimeError("INITIAL_20261202_DATED_OWNER_GENERATION_MISSING")
    if args.canary:
        proof, _, *_ = collect_day(sessions[0], [], bundle, dependencies_, min(args.workers, 4), True, args.archive_root)
        print(json.dumps({"phase": "CANARY", "weight": receipt["status"],
                          "native_computed": proof["native_bars_verified_sh_sz"],
                          "failure_reasons": proof["failure_reason_counts"]}, ensure_ascii=False))
        return
    args.state_dir.mkdir(parents=True, exist_ok=True)
    parent_cpu, begin = time.process_time(), time.monotonic()
    with (args.state_dir / ".run.lock").open("a+b") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        chain = read_chain(args.state_dir)
        existing = [day["payload"]["date"] for day in chain]
        if existing != sessions[:len(existing)]:
            raise RuntimeError("DATED_OWNER_SESSION_SET_DIFFERS_FROM_IMMUTABLE_PREFIX")
        if chain:
            restored = json.loads(json_bytes(chain[-1]["payload"]))
            accounts, rsi = restored["accounts"], restored["rsi"]
        else:
            accounts = {str(fee): new_account(fee) for fee in (40, 60)}
            rsi = {"residuals": [], "pending": {}, "weather": {}, "peer_batches": {}, "idle_streak": []}
        for day in sessions[len(existing):]:
            data = collect_day(day, existing, bundle, dependencies_, args.workers, False, args.archive_root)
            snapshot = commit_day(args.state_dir, chain, day, data, accounts, rsi)
            chain.append(snapshot)
            existing.append(day)
            print(json.dumps({"phase": "DAY_FROZEN", "day": day,
                              "sha256": snapshot["sha256"]}, ensure_ascii=False), flush=True)
        daily = [sys.executable, "-B", str(Path(__file__).resolve()),
                 "--state-dir", str(args.state_dir), "--output-dir", str(args.output_dir),
                 "--weight", str(args.weight), "--archive-root", str(args.archive_root), "--workers", str(args.workers)]
        summaries = report(args.state_dir, args.output_dir, chain, receipt, calendar_receipt, daily,
                           time.process_time() - parent_cpu, time.monotonic() - begin)
        print(json.dumps({"phase": "REPORTS_READY", "days": existing, "outputs": list(OUTPUTS),
                          "latest": summaries[-1], "gates": chain[-1]["payload"]["gates"]}, ensure_ascii=False))


if __name__ == "__main__":
    main()
