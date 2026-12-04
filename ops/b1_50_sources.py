"""Frozen source readers for the B1-50 comparison. No fitting or publishers."""

from concurrent.futures import ProcessPoolExecutor
import csv
from functools import lru_cache
from hashlib import file_digest, sha256
import io
import json
import multiprocessing
from pathlib import Path
import re
import sys
import warnings
from zipfile import ZipFile

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc


RUN = Path(__file__).resolve().parents[2]
INCOMING = RUN / "incoming"
E4_ARCHIVE = Path.home() / "Desktop/待删除文件夹/B1_46_20261204/output"
E4_NAME = "B1_46_SPLIT_TARGET_AND_BOOK_BLEND_VERDICT.json"
E4_PIN = "2772c544c9c287026e5d75ff4917a7eb9f6d37d10052fe238c09c06ac9b2633b"
SIGNALS_ZIP = "V192_V193_Independent_Model_Reproducible_Package_20261016.zip"
SIGNALS_PIN = "88366e82ba48c4cb94a3d6828f8edb6829f7d2a80eb77c6e14ddd325d2782c36"
SIGNALS_MEMBER = "outputs/daily_stock_predictions_and_returns_native60d_and_20261016.csv"
ORACLE_PIN = "d3ff447edc345a2aba778294bde365d4d02b636c7266f99c6d41451fc4659f72"
SELECTOR_PIN = "7c99132c3c843602b4d21c880ea3ba10320a123d59aa1e362bc7d912e979ad46"
KB_PIN = "5f5608d7567c1d6a55ea6d488774d8d8e4ff1679eb64361557805bc91d4cb986"
KB_MARKET_PIN = "794907ae23cc474f1de8e0d08f1e70453a256432155bda313fcf1122d1b22b7c"
V192_PIN = "afa3f533df5e8ff4de8b6089273f7bb5d71f4a23792f408b6a2a67b3929acce9"
V193_PIN = "0b637ef5d591964932921c8b3bdca3f258faf199d4cb0aed8cbfccd3edc1abd4"
FIRST = 20230103
LAST = 20261201
LIVE = 20261203
WARMUP = 20220104
PROXY_MARKET_FIELDS = ("market_up_count", "market_down_count", "is_limit_up_est")
ARM_NAMES = ("V192_RAW", "V192_KB_TIMING", "V192_M5_STRICT_PIT_RIDGE", "V193_RAW")
SYMBOL = re.compile(r"^[0-9]{6}\.(SH|SZ|BJ)$")
RAW_ROLE = "TEST_ONLY_BUY_CANDIDATE"
M5_COLUMN = "pred_h5_M5_Full_StrictPIT_NoCodeProxy_Ridge"


def _verified(path, expected):
    with path.open("rb") as source:
        if file_digest(source, "sha256").hexdigest() != expected:
            raise RuntimeError(f"B150_CHANGED_SOURCE_BYTES:{path.name}")
    return path


def _iso(day):
    raw = str(int(day))
    return f"{raw[:4]}-{raw[4:6]}-{raw[6:8]}"


def _flag(raw, key):
    value = raw[key]
    if value not in ("True", "False"):
        raise RuntimeError(f"B150_INVALID_FROZEN_FLAG:{key}")
    return value == "True"


def _rank(items, maximum=5):
    ordered = sorted(items, key=lambda item: (-item[1], item[0]))
    return [row[0][:6] for row in ordered[:maximum]]


def _published_picks(incoming, calendar):
    path = _verified(incoming / SIGNALS_ZIP, SIGNALS_PIN)
    m5, v193 = {}, {}
    canary = {20261015: [0, 0], 20261016: [0, 0]}
    seen = set()
    with ZipFile(path) as archive, archive.open(SIGNALS_MEMBER) as source:
        for row in csv.DictReader(io.TextIOWrapper(source, encoding="utf-8")):
            day, symbol = int(row["signal_date"]), row["ts_code"]
            if not SYMBOL.fullmatch(symbol) or (day, symbol) in seen:
                raise RuntimeError("B150_FROZEN_PREDICTION_DUPLICATE_OR_SYMBOL")
            seen.add((day, symbol))
            in_192 = _flag(row, "in_native_60d_192")
            in_193 = _flag(row, "in_native_60d_193")
            diagnostic = _flag(row, "in_diag_20261016")
            if diagnostic and day != 20261016:
                raise RuntimeError("B150_FROZEN_PREDICTION_DIAGNOSTIC_LEAK")
            if day in canary:
                canary[day][0] += in_192 or diagnostic
                canary[day][1] += in_193
            if not 20260716 <= day <= 20261015:
                continue
            if day not in calendar:
                raise RuntimeError(f"B150_NATIVE_DATE_NOT_EXCHANGE_SESSION:{day}")
            m5.setdefault(day, [])
            v193.setdefault(day, [])
            if in_192:
                forecast = float(row[M5_COLUMN])
                if not np.isfinite(forecast):
                    raise RuntimeError("B150_FROZEN_M5_PREDICTION_MISSING")
                m5[day].append((symbol, forecast))
            if in_193:
                score = float(row["score_193_priority"])
                if not np.isfinite(score):
                    raise RuntimeError("B150_FROZEN_V193_PRIORITY_MISSING")
                v193[day].append((symbol, score))
    expected_days = {int(day) for day in calendar if 20260716 <= day <= 20261015}
    if (canary != {20261015: [28, 0], 20261016: [45, 0]}
            or len(expected_days) != 60 or set(m5) != expected_days
            or sum(map(len, m5.values())) != 4329 or sum(map(len, v193.values())) != 37):
        raise RuntimeError(f"B150_NATIVE_SIGNAL_RECEIPT_MISMATCH:{canary}")
    return (
        {_iso(day): _rank(rows) for day, rows in m5.items()},
        {_iso(day): _rank(rows, len(rows)) for day, rows in v193.items()},
        {
            "archive": SIGNALS_ZIP, "archive_sha256": SIGNALS_PIN, "member": SIGNALS_MEMBER,
            "proof": "10-15 native canary 28/0; 10-16 diagnostic 45/0; first 60 sessions 4329/37",
            "M5_source_column": M5_COLUMN,
            "M5_signal_universe": "Exact native 192 roster, published H5 strict-PIT forecasts; same top 5 by score at H3 as execution sensitivity",
            "V193_signal_universe": "Exact archived native 193 roster, no signal relaxation; all true hits ranked by published score_193_priority",
            "fit": 0,
        },
    )


def _e4(archive, calendar):
    path = _verified(archive / E4_NAME, E4_PIN)
    receipt = json.loads(path.read_bytes())
    data = receipt["oos_daily_paired_input"]
    expected = [int(day) for day in calendar if FIRST <= day <= LAST]
    dates = data["calendar_dates"]
    daily = np.asarray(data["return_paths"]["E4"], dtype="<f8")
    breadth = np.asarray(data["breadth_ma60"], dtype=float)
    metrics = receipt["accounts"]["E4"]["fees"]["40"]["OOS_2023_2026"]
    sleeves = receipt["independent_book_blend"]["by_fee"]["40"]["half_sleeves"]
    left, right = (np.asarray(sleeves[name]["slots"], dtype=int) for name in ("D3_SIGNED", "E0"))
    if (dates != expected or len(dates) != 947 or metrics["sessions"] != 947
            or not (daily.shape == breadth.shape == left.shape == right.shape == (947,))
            or not np.isfinite(daily).all() or not np.isfinite(breadth).all()
            or (left < 0).any() or (right < 0).any()):
        raise RuntimeError("B150_E4_FROZEN_AXIS_MISMATCH")
    weak = breadth < .35
    flat = (left == 0) & (right == 0)
    weak_count, flat_count = int(weak.sum()), int((weak & flat).sum())
    return {
        "account": "B1_46_E4_REF", "status": "AVAILABLE_REFERENCE_ONLY",
        "source_file": E4_NAME, "source_sha256": E4_PIN, "first": _iso(dates[0]),
        "last": _iso(dates[-1]), "horizon": "T+30", "fee_bp": 40, "sessions": len(dates),
        "calendar_cagr": metrics["calendar_cagr"], "annualization_252": metrics["annualization_252"],
        "maxdd": metrics["maxdd"], "calmar": metrics["calmar"],
        "bear_flat_book_days": flat_count, "bear_days": weak_count,
        "bear_flat_book_rate": flat_count / weak_count,
        "bear_flat_book_definition": "B60<0.35 and both sleeves had zero EOD occupied positions",
        "daily_return_sha256": sha256(daily.tobytes()).hexdigest(),
        "fit_this_run": 0,
    }


@lru_cache(maxsize=1)
def _oracle():
    folder = Path(__file__).resolve().parents[1] / "upstreams/v3_shared_data"
    _verified(folder / "shared_data/v192_oracle_bundle.py", ORACLE_PIN)
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))
    from shared_data import v192_oracle_bundle
    if Path(v192_oracle_bundle.__file__).resolve() != folder / "shared_data/v192_oracle_bundle.py":
        raise RuntimeError("B150_UNEXPECTED_ORACLE_MODULE_PATH")
    return v192_oracle_bundle


def _market_timing(up, down):
    denominator = up + down
    share = up / denominator.where(denominator > 0)
    return share


def _kb_mask(frame):
    oracle = _oracle()
    is_up = frame["pc_calc"] > 0
    is_down = frame["pc_calc"] < 0
    volume = frame["volume"]
    # The signed note states up-day volume > down-day volume in the latest 20 bars.
    upper = oracle.rolling(volume.where(is_up, 0).where(volume.notna()), frame["stock_code"], 20, 20, "sum")
    lower = oracle.rolling(volume.where(is_down, 0).where(volume.notna()), frame["stock_code"], 20, 20, "sum")
    share = _market_timing(frame["market_up_count"], frame["market_down_count"])
    route = ((share >= .60) & frame["primary_buy_signal"]) | ((share <= .40) & frame["secondary_buy_signal"])
    close_not_limit = frame["is_limit_up_est"].notna() & ~oracle.feature_truthy(frame["is_limit_up_est"])
    return route & (frame["zge_white_line"] > frame["zge_yellow_line"]) & (upper > lower) & close_not_limit, share.notna()


def _score_shard(tables, target, expected_codes):
    oracle = _oracle()
    raw = pa.concat_tables(tables).to_pandas()
    if raw.duplicated(["ts_code", "trade_date"]).any():
        raise RuntimeError("B150_DUPLICATE_SIGNED_SELECTOR_KEY")
    if not set(raw["ts_code"]) <= expected_codes:
        raise RuntimeError("B150_SELECTOR_UNIVERSE_ESCAPED")
    for field in PROXY_MARKET_FIELDS[:2]:
        raw[field] = pd.to_numeric(raw[field], errors="coerce")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", pd.errors.PerformanceWarning)
        features = oracle.vector_prepare_features(raw)
    first = ~features["stock_code"].duplicated()
    # The original scorer lagged one column globally. Guard the first row
    # of every symbol so an unrelated symbol's future MACD cannot score it.
    split = np.flatnonzero(first.to_numpy())
    first_features = features.iloc[split].copy()
    preceding = first_features.copy()
    preceding["macd_hist"] = np.nan
    doubled = pd.concat([first_features, preceding], ignore_index=True)
    doubled = doubled.iloc[np.ravel(np.column_stack((np.arange(len(split)) + len(split), np.arange(len(split)))))].reset_index(drop=True)
    v19 = oracle.score_v19(features)
    isolated_first = oracle.score_v19(doubled).iloc[1::2]
    for column in ("confirmation_score", "raw_score", "final_score", "actual_level"):
        v19.loc[features.index[first], column] = isolated_first[column].to_numpy()
    all_scored = oracle.score_multi_head(v19)
    candidates = all_scored.loc[all_scored["date8"].isin(target)].copy()
    kb, breadth_known = _kb_mask(features)
    kb = kb.loc[candidates.index]
    breadth_known = breadth_known.loc[candidates.index]
    raw_role = oracle.base_fmla04_role(candidates).eq(RAW_ROLE)
    columns = ["date8", "ts_code", "final_score"]
    return (candidates.loc[raw_role, columns].to_records(index=False).tolist(),
            candidates.loc[kb, columns].to_records(index=False).tolist(),
            candidates.groupby("date8")["ts_code"].size().to_dict(),
            candidates.loc[breadth_known].groupby("date8")["ts_code"].size().to_dict())


def _stream_shards(logical_files, columns, universe, first, last, shards, accepted_by_day):
    index = {code: offset for offset, code in enumerate(universe)}
    code_lookup = pa.array(universe, type=pa.string())
    selected = [[] for _ in range(shards)]
    raw_count = 0
    for source in logical_files:
        logical, dated = source if isinstance(source, tuple) else (source, None)
        missing = set(columns) - set(logical.schema_arrow.names)
        if missing:
            raise RuntimeError(f"B150_SIGNED_SELECTOR_REQUIRED_FIELDS:{sorted(missing)}")
        if dated is None:
            batches = logical.iter_batches(batch_size=131072, columns=list(columns))
        else:
            date_type = logical.schema_arrow.field("trade_date").type
            day = str(dated) if pa.types.is_string(date_type) or pa.types.is_large_string(date_type) else dated
            # Dated logical anchors contain the entire historical block family.
            # Read just the authenticated increment to avoid duplicate history.
            columns_selected = logical.read(columns=list(columns), filters=[("trade_date", "=", day)])
            batches = columns_selected.to_batches(max_chunksize=131072)
        for batch in batches:
            keys = pc.cast(batch["ts_code"], pa.string())
            memberships = pc.index_in(keys, value_set=code_lookup)
            raw_dates = pc.cast(pc.replace_substring(pc.cast(batch["trade_date"], pa.string()), "-", ""), pa.int32())
            valid = pc.and_(pc.is_valid(memberships), pc.and_(pc.greater_equal(raw_dates, first), pc.less_equal(raw_dates, last)))
            if not pc.any(valid).as_py():
                continue
            table = pa.Table.from_batches([batch])
            table = table.set_column(table.schema.get_field_index("trade_date"), "trade_date", raw_dates).filter(valid)
            memberships = pc.filter(memberships, valid).to_numpy()
            if accepted_by_day and np.any(table["trade_date"].to_numpy() > LAST):
                use = np.fromiter(
                    (day <= LAST or code in accepted_by_day.get(day, set())
                     for code, day in zip(table["ts_code"].to_pylist(), table["trade_date"].to_pylist(), strict=True)),
                    count=len(table), dtype=bool,
                )
                table, memberships = table.filter(use), memberships[use]
            group_ids = memberships % shards
            groups = np.argsort(group_ids, kind="stable")
            bounds = np.searchsorted(group_ids[groups], np.arange(shards + 1))
            raw_count += len(table)
            for shard in np.flatnonzero(np.diff(bounds)):
                offsets = groups[bounds[shard]:bounds[shard + 1]]
                selected[shard].append(table.take(offsets))
    return selected, [{code for code, index_value in index.items() if index_value % shards == shard}
                      for shard in range(shards)], raw_count


def _selector_sources(mode, data, workers):
    import b1_47_source
    import b1_48_source

    _, engine, _, _ = b1_48_source._dependencies()
    files, _, calendar, _, owner = engine.panel.manifest()
    selector = files["selector"]
    if owner["panels"]["selector"]["sha256"] != SELECTOR_PIN:
        raise RuntimeError("B150_WRONG_SIGNED_SELECTOR")
    readers = [selector]
    accepted_by_day, dated = {}, {}
    if mode == "live":
        owner_module = engine.panel.owner()
        frozen_reader, _ = owner_module._reader()
        for day in (20261202, LIVE):
            accepted, _, proof = b1_47_source._project_accepted_date(day, owner_module, frozen_reader)
            receipt = b1_47_source._read_pinned(owner_module.OWNER / f"research_panel_daily/receipts/a-{day}.json",
                                                 proof["receipt_sha256"])
            readers.append((frozen_reader.LogicalFile(Path(receipt["selector"])), day))
            accepted_by_day[day] = set(accepted["ts_code"])
            dated[day] = proof
        targets = {LIVE}
        universe = sorted(accepted_by_day[LIVE] | accepted_by_day[20261202])
        first, last = 20260601, LIVE
    else:
        targets = {int(day) for day in calendar if FIRST <= day <= LAST}
        if len(targets) != 947 or {int(day) for day in data["calendar"] if FIRST <= day <= LAST} != targets:
            raise RuntimeError("B150_ORACLE_EXCHANGE_SESSIONS_MISMATCH")
        universe = sorted({str(code) for code in data["codes"]})
        first, last = WARMUP, LAST
    if not all(SYMBOL.fullmatch(code) for code in universe):
        raise RuntimeError("B150_SELECTOR_UNEXPECTED_A_SHARE_SYMBOL")
    columns = tuple(dict.fromkeys([*_oracle().REQUIRED_BASE_COLUMNS, *PROXY_MARKET_FIELDS]))
    shards = workers * 3
    groups, codes, row_count = _stream_shards(readers, columns, universe, first, last, shards, accepted_by_day)
    print(json.dumps({"phase": "B150_LEGACY_SELECTOR_PROJECTED", "mode": mode, "rows": row_count,
                      "shards": shards, "workers": workers}), flush=True)
    raw, kb, all_rows, kb_known = ({}, {}, {}, {})
    with ProcessPoolExecutor(max_workers=workers, mp_context=multiprocessing.get_context("spawn")) as pool:
        target_sets = (targets for _ in groups)
        for shard, (raw_rows, kb_rows, counts, known_counts) in enumerate(
            pool.map(_score_shard, groups, target_sets, codes, buffersize=workers), 1,
        ):
            for day, symbol, score in raw_rows:
                raw.setdefault(day, []).append((symbol, score))
            for day, symbol, score in kb_rows:
                kb.setdefault(day, []).append((symbol, score))
            for day, count in counts.items():
                all_rows[day] = all_rows.get(day, 0) + count
            for day, count in known_counts.items():
                kb_known[day] = kb_known.get(day, 0) + count
            groups[shard - 1].clear()
            if shard % workers == 0:
                print(json.dumps({"phase": "B150_LEGACY_SCORING", "mode": mode, "shards": shard,
                                  "total": shards}), flush=True)
    if set(all_rows) != targets or min(all_rows.values()) < 3000:
        raise RuntimeError("B150_SELECTOR_SESSIONS_NOT_FULLY_OBSERVED")
    known_days = {day for day, count in kb_known.items() if count > 0}
    return (
        {_iso(day): _rank(raw.get(day, [])) for day in sorted(targets)},
        {_iso(day): _rank(kb.get(day, [])) for day in sorted(known_days)},
        {
            "generation": owner["generation"], "selector_sha256": SELECTOR_PIN,
            "reader_sha256": owner["V4_Reader"]["sha256"], "oracle_sha256": ORACLE_PIN,
            "static_historical_ST": True, "published_KB_sha256": KB_PIN,
            "projection_rows": row_count, "workers": workers, "shards": shards,
            "universe": "frozen common A-share market code axis" if data is not None else "dated accepted SH/SZ",
            "upper_lower_tradability": "signed common market execution Reader, applied by portfolio simulator",
            "raw_rank": "frozen V4 v192_oracle_bundle FMLA04 TEST_ONLY_BUY_CANDIDATE, final_score descending, code ascending",
            "raw_first_stock_row": "same-score isolated initial MACD lag set to unknown at stock boundaries for causality",
            "kb_rank": "same final_score and ties; KB route uses primary/secondary independently of RAW role",
            "kb_route": "up / (up + down) >=.60 primary; <=.40 secondary; W>Y; 20-bar up-day volume sum > down-day sum; excludes signed close limit-up",
            "kb_unknown": "no known market breadth date stays unavailable; individual unknown close-limit states rejected",
            "kb_known_market_days": len(known_days),
            "kb_missing_market_days": sorted(_iso(day) for day in targets - known_days),
            "kb_min_known_market_rows": min(kb_known.values(), default=0),
            "signed_rows_per_day": {"min": min(all_rows.values()), "max": max(all_rows.values())},
            "dated_partial_receipts": dated,
        },
    )


def load_sources(mode, data, *, workers=18):
    """Return known dates only; a present empty list certifies no selections."""
    if mode not in {"history", "live"} or (mode == "history" and data is None):
        raise ValueError("B150_SOURCE_MODE")
    for name, pin in (("V192ORIG_UTF8.txt", V192_PIN), ("V193_ORIG_SNAPSHOT_UTF8.txt", V193_PIN),
                      ("OPTIMIZE_192_WITH_KB.md", KB_PIN)):
        _verified(INCOMING / name, pin)
    picks = {name: {} for name in ARM_NAMES}
    picks["V192_RAW"], _, selector = _selector_sources(mode, data, workers)
    selector["kb_exact_source_status"] = "UNAVAILABLE_ON_HOST"
    selector["kb_published_market_code_sha256"] = KB_MARKET_PIN
    selector["kb_exact_gap"] = (
        "Published market.py used the first 20 rows of an unordered main-board sample and "
        "rise count divided by all queried observations, including flat days. The historical "
        "ordered sample and its date-indexed breadth are absent. Whole-market selector counts "
        "and a nonflat denominator cannot stand in for the published source."
    )
    if mode == "history":
        picks["V192_M5_STRICT_PIT_RIDGE"], picks["V193_RAW"], published = _published_picks(INCOMING, data["calendar"])
        e4 = _e4(E4_ARCHIVE, data["calendar"])
        expected = 947
    else:
        published = {"status": "NO_FROZEN_2026-12-03_V193_OR_M5_SOURCE"}
        e4 = None
        expected = 1
    coverage = {}
    for name, rows in picks.items():
        count = len(rows)
        domain = "AVAILABLE_FULL" if count == expected else ("AVAILABLE_PARTIAL" if count else "UNAVAILABLE_ON_HOST")
        reason = {
            "V192_RAW": "Date-bounded signed V4 formula Reader",
            "V192_KB_TIMING": "Published sampled-main-board daily breadth roster/order and signed close-limit evidence unavailable",
            "V192_M5_STRICT_PIT_RIDGE": "Exact native 60-day frozen H5 strict-PIT forecasts; no later compatible output or fit",
            "V193_RAW": "Independent published native 60-day original candidate flags; no compatible broader native source",
        }[name]
        coverage[name] = {
            "status": domain, "known_sessions": count, "expected_sessions": expected, "reason": reason,
            "first": min(rows, default=None), "last": max(rows, default=None),
            "true_empty_sessions": sum(not symbols for symbols in rows.values()),
            "source_signals": sum(map(len, rows.values())),
        }
        if mode == "live" and count:
            coverage[name]["status"] = "AVAILABLE_PARTIAL_DATED_UNIVERSE"
    return {"picks": picks, "coverage": coverage, "metadata": {
        "selector": selector, "published_native": published, "v192_original_sha256": V192_PIN,
        "v193_original_sha256": V193_PIN, "FIT": 0,
    }, "e4": e4}
