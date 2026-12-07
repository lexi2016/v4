"""Read-only signed local histories. Imported only by the formal batch runner."""

from contextlib import contextmanager
import csv
from datetime import date
import hashlib
import importlib
import io
import json
import os
from pathlib import Path
import sys
from zipfile import ZipFile

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from b3_account import Candidate, Opening, StageAFlags

ARCHIVE = Path.home() / "Desktop/待删除文件夹"
TOP200 = ARCHIVE / "V4_DIAG_TOP200_PORTRAIT_01"
W2 = ARCHIVE / "V4_W2_R10_FINAL_INTEGRATION_20261207"
B3 = ARCHIVE / "V4_SUB_B2B3_DNA_EVENT_01"
SOURCE = Path.home() / "Desktop/学习/agents调试/_active_runs/V4_POOL_20Y_PROP_QFQ_20261207"
BASIS = "PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet"
POOL = "PK20Y_PROP_QFQ_COMMON_POOL_2006_2026.parquet"
ROUTING = "TC20Y_PROP_QFQ_DAILY_ROUTING.csv"
SOURCE_PINS = {
    BASIS: "31320677beb5bf2de8925d57f03318d1f0218a3727680f860f13dc849f0dc868",
    POOL: "0b90b21cfde5ffb065dd8110a997172f633e779ee83ed7ef82431e9282696c72",
    ROUTING: "cf2b0308da5cffbfebec349a7a0ea11090750db2bcd384bfa4898949b9ba6a12",
}
TOP200_PINS = {
    "top200_tape.py": "37412d9fb68c20e24cd9fba360b231b35e178737a9495045b11ae80831687ef8",
    "top200_stage0.py": "82751d2ecbb0fc22a592e3ffab1f52228e2b2375fc343970a6db1fe84d24107c",
    "top200_labels.py": "0c2c5a51bd580a49c382c32984a0de3f592c674b4f4636dfea10b61c80909a0e",
}
B3_LOCK_SHA = "f87a69bb02015ec5290a9a7de5b1752304b184e6cc6fc97fb92885397855efdd"
B3_OOS_RECEIPT_SHA = "5a3c5abb4b2d17230ac9ba82c7c3e8e66632d503865a051e6cc1668b8d745f81"
W2_ZIP_SHA = "77f129f34047c58359e6f552c8315abcc567af9900beb87e991d0da9185190cc"
W2_POLICY_SHA = "8b7afc48237cdc8542870398a0cdb361a8f3fc22daebe0434ca8af98945cdc84"
W2_REPLAY_SHA = "dd30a1dd6aa94c66d48be5d8a62ab0a677af5d04b2be81d1998557e07c978abd"
W2_NAV_MEMBER = "adjudication/TRACK_B/V4_CONTINUOUS_NAV_CURVES.csv"
W2_LEDGER = "replay/TRACK_B/W2_DAILY_LEDGER.csv"
W2_LOTS = "replay/TRACK_B/W2_LOT_EVENTS.csv"
WINDOWS = {"IS": ("2008-01-02", "2021-12-31", 3407), "OOS": ("2022-01-04", "2026-12-04", 1192)}
FIRST_QUOTE = "2006-01-04"
WARMUP = 483


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def identity(stat):
    return tuple(getattr(stat, key) for key in ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns"))


@contextmanager
def verified_file(path, expected):
    if not path.is_file() or path.is_symlink():
        raise ValueError(f"PINNED_SOURCE_NOT_A_DIRECT_FILE {path}")
    with path.open("rb") as stream:
        bound = identity(os.fstat(stream.fileno()))
        if identity(path.stat()) != bound or hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"PINNED_SOURCE_SHA_MISMATCH {path}")
        stream.seek(0)
        yield stream
        if identity(os.fstat(stream.fileno())) != bound or identity(path.stat()) != bound:
            raise ValueError(f"PINNED_SOURCE_CHANGED_DURING_READ {path}")


def checked_json(path, pin):
    with verified_file(path, pin) as stream:
        return json.load(stream)


def _load_top200():
    checked_json(W2 / "W2_R10_POLICY_LOCK.json", W2_POLICY_SHA)
    for name, pin in TOP200_PINS.items():
        with verified_file(TOP200 / name, pin):
            pass
    sys.path.insert(0, str(TOP200))
    try:
        stage0 = importlib.import_module("top200_stage0")
        tape = importlib.import_module("top200_tape")
    finally:
        sys.path.pop(0)
    for name in TOP200_PINS:
        if Path(sys.modules[Path(name).stem].__file__).resolve() != TOP200 / name:
            raise ValueError(f"FROZEN_IMPORT_PATH_MISMATCH {name}")
    return stage0, tape.frozen_modules()


def _project(path, pin, columns, audit_reader, stage0):
    """Use the admitted frozen column chunks in memory, with no on-disk mirror."""
    chunks, groups = [], []
    # The descriptor used to attest every byte and the physical reader must
    # resolve to the same immovable identity over the entire decode interval.
    with verified_file(path, pin) as stream, audit_reader(path) as physical:
        proof = identity(os.fstat(stream.fileno()))
        if identity(path.stat()) != proof or identity(os.fstat(physical.descriptor)) != proof:
            raise ValueError(f"PHYSICAL_SOURCE_IDENTITY_MISMATCH {path}")
        parquet = pq.ParquetFile(physical, pre_buffer=False)
        indices = [parquet.schema_arrow.names.index(k) for k in columns]
        admitted = []
        for i in range(parquet.num_row_groups):
            limits = stage0.within_day_group(parquet, i, "trade_date", date.fromisoformat(FIRST_QUOTE),
                                             date.fromisoformat(WINDOWS["OOS"][1]))
            if limits is None:
                raise ValueError("FROZEN_QUOTE_FILE_HAS_UNEXPECTED_EXTERNAL_ROW_GROUP")
            groups.append((i, limits))
            row = parquet.metadata.row_group(i)
            for j in indices:
                col = row.column(j)
                offset = min(x for x in (col.data_page_offset, col.dictionary_page_offset) if x is not None and x >= 4)
                end = offset + col.total_compressed_size
                if end > physical.footer_start:
                    raise ValueError("COLUMN_CHUNK_OVERLAPS_METADATA")
                admitted.append((offset, end))
        physical.admit(admitted)
        evidence = []
        for i, limits in groups:
            table = parquet.read_row_group(i, columns=list(columns), use_threads=False)
            dates = table["trade_date"]
            check = pc.min_max(dates).as_py()
            if dates.null_count or tuple(stage0.daily(check[k]) for k in ("min", "max")) != limits:
                raise ValueError(f"SOURCE_DAY_PAYLOAD_MISMATCH {path.name} {i}")
            chunks.append(table)
            evidence.append([i, *(item.isoformat() for item in limits), len(table)])
        witness = {"path": str(path), "sha256": pin, "signed_bytes": proof[2], "columns": list(columns),
                   "row_groups": evidence, "rows": sum(item[-1] for item in evidence),
                   "physical_reader_bytes_including_footer": physical.disk_bytes}
    return pa.concat_tables(chunks).to_pandas(split_blocks=True), witness


def _calendar():
    with verified_file(SOURCE / ROUTING, SOURCE_PINS[ROUTING]) as stream:
        data = stream.read()
    records = list(csv.DictReader(io.StringIO(data.decode("utf-8"))))
    days = [row["trade_date"] for row in records]
    regimes = [row["market_regime"] for row in records]
    if (len(days) != WARMUP + sum(v[2] for v in WINDOWS.values()) or days[0] != FIRST_QUOTE
            or any(a >= b for a, b in zip(days, days[1:])) or set(regimes) != {f"R{i}" for i in range(1, 6)}
            or any(date.fromisoformat(day).isoformat() != day for day in days)):
        raise ValueError("SIGNED_ROUTING_AXIS_MISMATCH")
    ranges = {}
    for split, (first, last, total) in WINDOWS.items():
        start, end = days.index(first), days.index(last) + 1
        if end - start != total:
            raise ValueError(f"WRONG_WINDOW_SESSION_COUNT {split}")
        ranges[split] = (start, end)
    if ranges["IS"][0] != WARMUP or ranges["IS"][1] != ranges["OOS"][0] or ranges["OOS"][1] != len(days):
        raise ValueError("WINDOWS_NOT_EXACTLY_CONTIGUOUS")
    return days, regimes, ranges, {"path": str(SOURCE / ROUTING), "sha256": SOURCE_PINS[ROUTING],
                                   "bytes": len(data), "rows": len(days), "fields_consumed": ["trade_date", "market_regime"]}


def _b3_only_base(tape, formula):
    from numpy import flatnonzero

    raw = np.zeros(tape.close.shape, dtype=bool)
    amt20 = np.full(tape.close.shape, np.nan)
    for j in range(tape.close.shape[1]):
        idx = flatnonzero(tape.ohlc_valid[:, j] & tape.volume_positive[:, j])
        if not idx.size:
            continue
        opening, high, low, close, volume, amount = [a[idx, j] for a in
            (tape.open, tape.high, tape.low, tape.close, tape.volume, tape.amount)]
        white = formula._series(close).ewm(alpha=2 / 11, adjust=False).mean().ewm(alpha=2 / 11, adjust=False).mean().to_numpy()
        yellow = formula._mean(close, (14, 28, 57, 114))
        rising = (white > yellow) & (white > formula._lag(white)) & (yellow > formula._lag(yellow))
        prior_h20 = formula._series(high).rolling(20, min_periods=20).max().shift(1).to_numpy()
        key = (rising & (close >= formula._lag(close) * 1.05) & (close > prior_h20)
               & (volume >= 1.50 * formula._mean(volume, (20,))) & formula._wick_ok(opening, high, low, close))
        b3, _ = formula._pullback(opening, low, close, volume, white, rising, key)
        raw[idx[b3], j] = True
        amt20[idx, j] = formula._mean(np.where(np.isfinite(amount) & (amount > 0), amount, np.nan), (20,))
    # The frozen de-burst rule acts on per-market-day pool-admitted raw flags.
    q = pd.DataFrame(np.where(tape.common_pool, amt20, np.nan), copy=False).rank(axis=1, method="average", pct=True).to_numpy()
    base = formula._deburst(raw & tape.common_pool & (q >= .25), tape.warmup_sessions)
    return base, q


def _b3_only_factors(tape, formula):
    vcv = np.empty(tape.close.shape)
    convex = np.empty_like(vcv)
    for offset in range(0, tape.close.shape[1], 256):
        cols = slice(offset, offset + 256)
        good = tape.ohlc_valid[:, cols] & tape.volume_positive[:, cols]
        close = formula._positive(np.where(good, tape.close[:, cols], np.nan))
        amount = formula._positive(np.where(good, tape.amount[:, cols], np.nan))
        rolling = formula._rolling(amount, 20, 15)
        vcv[:, cols] = formula._ratio(rolling.std(ddof=1).to_numpy(), rolling.mean().to_numpy())
        returns = formula._ratio(close, formula._lag(close, 1)) - 1
        convex[:, cols] = formula._convex(close, returns)
    return vcv, convex


def _signals(tape, locked, modules):
    _, signal_module, factor_module = modules
    if locked["selected_factors"]["B3"] != ["CONVEX_Z", "VCV_20"]:
        raise ValueError("B3_FROZEN_FACTOR_LIST_CHANGED")
    base, q = _b3_only_base(tape, signal_module)
    vcv, convex = _b3_only_factors(tape, factor_module)
    chosen = np.zeros_like(base)
    signals = {}
    for i in range(tape.warmup_sessions, len(tape.days)):
        stocks = np.flatnonzero(base[i])
        if not len(stocks):
            continue
        pool = tape.common_pool[i]
        veto = factor_module.tail20(vcv[i], pool, side="HIGH") | factor_module.tail20(convex[i], pool, side="HIGH")
        stocks = stocks[~veto[stocks]]
        chosen[i, stocks] = True
        if len(stocks):
            signals[i] = tuple(Candidate(str(tape.codes[j]), float(q[i, j])) for j in stocks)
    return signals, base, chosen


def _table(ref, key):
    with verified_file(ref, key["sha256"]) as stream:
        if os.fstat(stream.fileno()).st_size != key["bytes"]:
            raise ValueError(f"FROZEN_EVIDENCE_BYTE_COUNT_MISMATCH {ref}")
        return pd.read_csv(stream)


def _b3_witness(tape, days, ranges, base, chosen, locked):
    outcomes = {}
    previous_oos = checked_json(B3 / "stage2/B2B3_STAGE2_RUN_RECEIPT.json", B3_OOS_RECEIPT_SHA)
    if (previous_oos["stage1_lock_sha256"] != B3_LOCK_SHA or previous_oos["number_of_oos_attempts"] != 1
            or previous_oos["post_lock_selection_calls"] != 0):
        raise ValueError("ARCHIVED_B3_OOS_STAGE_A_SOURCE_MISMATCH")
    day_indices = {d: i for i, d in enumerate(days)}
    stock_indices = {code: j for j, code in enumerate(tape.codes)}
    for split, (start, stop) in ranges.items():
        phase = B3 / ("stage1" if split == "IS" else "stage2")
        sources = locked["is_outputs"] if split == "IS" else previous_oos["final_outputs"]
        score_name = "B2B3_IS_ABLATION_SCORECARD.csv" if split == "IS" else "B2B3_ABLATION_SCORECARD.csv"
        dna_name = "B2B3_IS_DNA_SAMPLE.csv" if split == "IS" else "B2B3_DNA_SUBLEDGER_SAMPLE.csv"
        score = _table(phase / score_name, sources[score_name])
        relevant = score[(score.baseline == "B3") & (score.split == split)
                         & (score.holding_sessions == 3) & (score.cost_bp == 60)]
        counts = {}
        for arm, mask in (("BASE", base), ("OPT_COMBO", chosen)):
            true_counts = {f"R{i}": int(mask[start:stop][tape.regimes[start:stop] == f"R{i}"].sum()) for i in range(1, 6)}
            expected = relevant[relevant.arm == arm]
            if len(expected) != 5 or expected.set_index("regime").triggered_count.to_dict() != true_counts:
                raise ValueError(f"FROZEN_B3_EXACT_REGIME_COUNTS_CHANGED {split} {arm} {true_counts}")
            counts[arm] = true_counts
        dna = _table(phase / dna_name, sources[dna_name])
        subset = dna[(dna.split == split) & (dna.baseline == "B3")]
        if not len(subset) or subset.duplicated(["signal_date", "stock_code"]).any():
            raise ValueError(f"FROZEN_B3_DNA_SAMPLE_EMPTY_OR_DUPLICATED {split}")
        for sample in subset.itertuples(index=False):
            i = day_indices[sample.signal_date]
            j = stock_indices[sample.stock_code]
            if (not start <= i < stop or not base[i, j] or tape.regimes[i] != sample.regime
                    or bool(chosen[i, j]) != sample.combo_retains):
                raise ValueError(f"FROZEN_B3_DNA_SIGNAL_MISMATCH {split} {sample.signal_date} {sample.stock_code}")
        outcomes[split] = {"counts": counts, "matched_archived_b3_dna_samples": len(subset),
                           "dna_sha256": sources[dna_name]["sha256"], "scorecard_sha256": sources[score_name]["sha256"]}
    return outcomes


class HistoricalQuotes:
    def __init__(self, tape, quotes, stock_columns, loader):
        self.columns = {str(tape.codes[column]): i for i, column in enumerate(stock_columns)}
        day, stock = loader._axis_keys(quotes, tape.days, tape.codes)
        stock_lookup = np.full(len(tape.codes), -1, dtype=np.int32)
        stock_lookup[stock_columns] = np.arange(len(stock_columns), dtype=np.int32)
        local_columns = stock_lookup[stock]
        keep = local_columns >= 0
        sub_axes = day[keep], local_columns[keep]
        shape = (len(tape.days), len(stock_columns))
        self.raw_open = np.full(shape, np.nan)
        self.raw_close = np.full(shape, np.nan)
        self.raw_open[sub_axes] = quotes.raw_open.to_numpy(dtype=float)[keep]
        self.raw_close[sub_axes] = quotes.raw_close.to_numpy(dtype=float)[keep]
        self.adjusted_open = tape.open[:, stock_columns]
        self.adjusted_close = tape.close[:, stock_columns]
        self.tradable = tape.tradable[:, stock_columns]
        self.upper = tape.one_price_up[:, stock_columns]
        self.lower = tape.one_price_down[:, stock_columns]
        self.zero_volume = tape.volume[:, stock_columns] == 0

    def at_open(self, day, code):
        j = self.columns[code]
        if day == 0:
            return Opening(float(self.raw_open[day, j]), float("nan"), float(self.adjusted_open[day, j]))
        return Opening(float(self.raw_open[day, j]), float(self.raw_close[day - 1, j]),
                       float(self.adjusted_open[day, j]))

    def at_close(self, day, code):
        return float(self.adjusted_close[day, self.columns[code]])

    def stage_a_flags(self, day, code):
        j = self.columns[code]
        return StageAFlags(bool(self.tradable[day, j]), bool(self.upper[day, j]), bool(self.lower[day, j]))

    def post_close_zero_volume(self, day, code):
        return bool(self.zero_volume[day, self.columns[code]])


def load_history():
    stage0, (locked, modules) = _load_top200()
    days, regimes, ranges, calendar_evidence = _calendar()
    reader, reader_evidence = stage0.read_archived_physical_reader()
    loader, _, _ = modules
    print("signed routing and frozen dependencies verified", flush=True)
    quotes, quote_evidence = _project(SOURCE / BASIS, SOURCE_PINS[BASIS], stage0.PRICE_COLUMNS, reader, stage0)
    pool, pool_evidence = _project(SOURCE / POOL, SOURCE_PINS[POOL], ("trade_date", "ts_code"), reader, stage0)
    print("signed quote and common-pool columns in memory", flush=True)
    tape = loader._aligned(quotes, pool, np.array(days, dtype="datetime64[D]"), np.array(regimes), WARMUP,
                           {"stage_b_scope": [FIRST_QUOTE, days[-1]]})
    del pool
    signals, base, chosen = _signals(tape, locked, modules)
    witness = _b3_witness(tape, days, ranges, base, chosen, locked)
    active_codes = {candidate.code for row in signals.values() for candidate in row}
    stock_columns = np.flatnonzero(np.isin(tape.codes, tuple(active_codes)))
    compact = HistoricalQuotes(tape, quotes, stock_columns, loader)
    evidence = {"quotes": quote_evidence, "common_pool": pool_evidence, "routing": calendar_evidence,
                "physical_reader": reader_evidence, "top200_frozen_source_sha256": TOP200_PINS,
                "B3_stage_a_lock_sha256": B3_LOCK_SHA, "B3_stage_a_oos_receipt_sha256": B3_OOS_RECEIPT_SHA,
                "B3_factor_and_signal_witness": witness, "non_b3_signal_or_factor_calls": 0,
                "holdout_reexposure_disclosed": True}
    print("frozen B3 source validation complete", flush=True)
    return days, regimes, ranges, compact, signals, evidence


def _dualcore_rows(stream, *, has_scope):
    for row in csv.DictReader(stream):
        if row["arm"] == "V4_DUALCORE" and row["cost_bp"] == "60":
            if has_scope and row["book_scope"] != "TRACK_B":
                raise ValueError("DUALCORE_ROW_NOT_FROM_TRACK_B")
            yield row


@contextmanager
def _as_text(file):
    wrapper = io.TextIOWrapper(file, encoding="utf-8", newline="")
    try:
        yield wrapper
    finally:
        wrapper.detach()


def load_benchmark(expected_days, expected_regimes):
    replay = checked_json(W2 / "replay/TRACK_B/W2_REPLAY_RECEIPT.json", W2_REPLAY_SHA)
    if (replay["status"] != "REPLAY_COMPLETE" or replay["book_scope"] != "TRACK_B"
            or replay["policy_lock_sha256"] != W2_POLICY_SHA or replay["fit"] != 0
            or replay["replay_scope_dates"] != [WINDOWS["OOS"][0], WINDOWS["OOS"][1]]):
        raise ValueError("DUALCORE_REPLAY_RECEIPT_SCOPE_MISMATCH")
    path = W2 / "V4_W2_R10_LIGHT_AUDIT_BUNDLE_20261207.zip"
    with verified_file(path, W2_ZIP_SHA) as file, ZipFile(file) as archive:
        with archive.open(W2_NAV_MEMBER) as source:
            nav_rows = list(_dualcore_rows(io.TextIOWrapper(source, encoding="utf-8", newline=""), has_scope=False))
    ledger_pin = replay["files"][W2_LEDGER]
    with verified_file(W2 / W2_LEDGER, ledger_pin["sha256"]) as file, _as_text(file) as stream:
        if os.fstat(file.fileno()).st_size != ledger_pin["bytes"]:
            raise ValueError("DUALCORE_REPLAY_LEDGER_SIZE_MISMATCH")
        ledger = list(_dualcore_rows(stream, has_scope=True))
    if (len(ledger) != WINDOWS["OOS"][2] or [row["trade_date"] for row in ledger] != expected_days
            or [row["trade_date"] for row in nav_rows] != expected_days or nav_rows[0]["nav"] != "1.0"):
        raise ValueError("DUALCORE_1192_DAY_EXACT_AXIS_OR_INITIAL_CAPITAL_MISMATCH")
    for day, lean, full, regime in zip(expected_days, nav_rows, ledger, expected_regimes, strict=True):
        for field in ("nav", "cash", "holdings_value", "buy_notional", "sell_notional", "fee", "accounting_error"):
            if float(lean[field]) != float(full[field]):
                raise ValueError(f"DUALCORE_LIGHT_NAV_REPLAY_MISMATCH {day} {field}")
        if lean["market_regime"] != full["market_regime"] or full["market_regime"] != regime:
            raise ValueError(f"DUALCORE_REGIME_DIVERGENCE {day}")
    indices = {day: i for i, day in enumerate(expected_days)}
    holdings = [set() for _ in expected_days]
    closed, censored, bypassed = 0, 0, 0
    lot_pin = replay["files"][W2_LOTS]
    with verified_file(W2 / W2_LOTS, lot_pin["sha256"]) as file, _as_text(file) as stream:
        if os.fstat(file.fileno()).st_size != lot_pin["bytes"]:
            raise ValueError("DUALCORE_REPLAY_LOT_SIZE_MISMATCH")
        for lot in _dualcore_rows(stream, has_scope=True):
            entry, exit_, status = lot["entry_date"], lot["exit_date"], lot["status"]
            if status in {"CLOSED", "CLOSED_AFTER_DELAY"}:
                start, stop = indices[entry], indices[exit_]
                closed += 1
            elif status == "RIGHT_CENSORED_EXIT" and not exit_:
                start, stop = indices[entry], len(expected_days)
                censored += 1
            elif (status == "RIGHT_CENSORED_ENTRY" or status.startswith("REJECTED_BUY_")) and not (entry or exit_):
                bypassed += 1
                continue
            else:
                raise ValueError(f"DUALCORE_LOT_STATUS_DATE_CONFLICT {status} {entry} {exit_}")
            if not lot["code"] or not 0 <= start < stop:
                raise ValueError("DUALCORE_ACTIVE_LOT_DATES_INVALID")
            for d in range(start, stop):
                holdings[d].add(lot["code"])
    result = []
    prior_nav = 1.0
    for row, names in zip(nav_rows, holdings, strict=True):
        nav = float(row["nav"])
        if (abs(nav / prior_nav - 1 - float(row["net_return"])) >= 1e-12
                or (float(row["holdings_value"]) > 0) != bool(names)):
            raise ValueError(f'DUALCORE_LOT_NAV_WITNESS_FAILED {row["trade_date"]}')
        result.append({"trade_date": row["trade_date"], "nav": nav, "held_codes": tuple(sorted(names))})
        prior_nav = nav
    return result, {"light_zip_sha256": W2_ZIP_SHA, "NAV_member": W2_NAV_MEMBER, "NAV_matches_replay": True,
                    "track_b_replay_receipt_sha256": W2_REPLAY_SHA, "replay_ledger": ledger_pin, "lot_events": lot_pin,
                    "closed_lots": closed, "right_censored_held_lots": censored, "not_entered_lots": bypassed,
                    "holding_set_rule": "entry_date <= date < exit_date; right-censored held lots remain through end",
                    "sessions": len(result), "nonempty_holding_days": sum(bool(x["held_codes"]) for x in result)}
