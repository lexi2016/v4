"""Append one authorized 2026-12-07 observation to the immutable 20Y QFQ view."""

import argparse
from collections import Counter
import csv
from datetime import date
import hashlib
import io
import json
from pathlib import Path
import re

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

HOME = Path.home()
RUNS = HOME / "Desktop/学习/agents调试/_active_runs"
TASK = RUNS / "V4_W3_R05_PROP_QFQ_APPEND_AND_1208_UNHOLD"
HISTORY = RUNS / "V4_POOL_20Y_PROP_QFQ_20261207"
UPSTREAM = HOME / "Library/Application Support/com.lexi.v35.local/state"
PRODUCER = UPSTREAM / "research_panel_daily/a_formula_runs"
CACHE = UPSTREAM / "workspace/数据/runtime/cache/data_layer_daily_formula_increment_update_v1"
OLD = 20261204
NEW = 20261207
DAY = date(2026, 12, 7)
OLD_GENERATION = "fedc61d47d5f09e5d2a31c3f469d9fe8dfcd967317c3d96afc4af234f750c2c2"
NEW_GENERATION = "7a20cf5e2065fdb16c44275017a1d3b7a07850a52fe7d25b6d6d79a36a8b9c79"
PINS = {
    OLD_GENERATION: ("35b80d76ee308413392cdab32f8e5a50047f531d260b70a7b567e81554f5ebe9",
                     "942bfa3dfebf726b2eb70ec2ea47bdd7d635fb2e7d843c1b1c04d900d25d9d6c"),
    NEW_GENERATION: ("b552f76f8aff4bec9bc1bb47645aa70005ead96350ab4ac32af395dae8d5e8a4",
                     "6ad67d69c13cb986a6a8c4ff0743b1b7585baa406b37fb307c976ee717dc9b7f"),
}
ORIGINAL = HOME / "Desktop/待删除文件夹/V4_POOL_20Y_PROP_QFQ_20261207_ARCHIVE/v4/ops"
TC_SOURCE = RUNS / "TC_ACT129_UNIFIED_HIST_20261206/source"
BASE_NAME = "PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet"
POOL_NAME = "PK20Y_PROP_QFQ_COMMON_POOL_2006_2026.parquet"
BREADTH_NAME = "PK20Y_PROP_QFQ_BREADTH.csv"
STATIC_NAME = "PK20Y_PROP_QFQ_PINNED_STATIC_STATUS.csv"
ROUTE_NAME = "TC20Y_PROP_QFQ_DAILY_ROUTING.csv"
MANIFEST_NAME = "PK20Y_PROP_QFQ_POOL_MANIFEST.json"
ARCHIVE_RULE = "ARCHIVE_PRIMARY_NATIVE_MISSING_AND_TAIL_V2"
PRICES = ("open", "high", "low", "close")
RAW_NAMES = tuple("raw_" + name for name in PRICES)
MEASURES = (*PRICES, "amount", "volume")
CODE = re.compile(r"[0-9]{6}\.(SH|SZ|BJ)")
DAY_DTYPE = np.dtype([(name, "<u4") for name in ("date", *PRICES)]
                     + [("amount", "<f4"), ("volume", "<u4"), ("reserved", "<u4")])
FLAGS = {"RESEARCH_ONLY": True, "FIT": 0, "production_allowed": False,
         "buy_gate_updated": False, "orders_sent": False, "pit_certified": False,
         "port_accesses": {"8873": 0, "18874": 0}}


def file_sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verified_bytes(path, sha):
    value = path.read_bytes()
    if hashlib.sha256(value).hexdigest() != sha:
        raise ValueError(f"INPUT_SHA_MISMATCH {path}")
    return value


def bind_generation(generation, target):
    receipt_sha, snapshot_sha = PINS[generation]
    receipt_path = PRODUCER / f"qfq_{generation[:20]}" / "candidate_receipt.json"
    snapshot_path = CACHE / "adjustment_snapshots" / (snapshot_sha + ".json")
    receipt = json.loads(verified_bytes(receipt_path, receipt_sha))
    if (receipt["generation_id"] != generation or receipt["target_date"] != target
            or receipt["status"] != "CANDIDATE_READY"
            or receipt["adjustment_snapshot"] != {"path": str(snapshot_path), "sha256": snapshot_sha}):
        raise ValueError("GENERATION_RECEIPT_MISMATCH")
    snapshot = json.loads(verified_bytes(snapshot_path, snapshot_sha))
    if (snapshot["asof_date"] != target or snapshot["coverage_end_date"] != target
            or snapshot["historical_PIT"] is not False
            or any(v["event_coverage_complete"] is not True for v in snapshot["symbols"].values())):
        raise ValueError("GENERATION_FACTOR_COVERAGE_MISMATCH")
    evidence = [{"path": str(receipt_path), "sha256": receipt_sha},
                {"path": str(snapshot_path), "sha256": snapshot_sha}]
    return receipt, snapshot, evidence


def recover_signed_history_prefix(payload, expected_sha):
    if len(payload) < 2 * DAY_DTYPE.itemsize or len(payload) % DAY_DTYPE.itemsize:
        raise ValueError("OLD_NATIVE_PREFIX_INVALID_BOUNDARY")
    rows = np.frombuffer(payload, dtype=DAY_DTYPE)
    prefix = payload[:-DAY_DTYPE.itemsize]
    if (rows[-1]["date"] != NEW or rows[-2]["date"] > OLD
            or hashlib.sha256(prefix).hexdigest() != expected_sha):
        raise ValueError("OLD_NATIVE_PREFIX_CANNOT_BE_AUTHENTICATED")
    return prefix


def raw_series(symbol, raw_item, cutoff, cache, extensions=None, recovered=None):
    """Apply the signed builder's source precedence to native binary day records."""
    sources = []
    roles = Counter()
    archive_first = raw_item.get("raw_resolution") == ARCHIVE_RULE
    for ref in raw_item["raw_files"]:
        path, sha = Path(ref["path"]), ref["sha256"]
        if (not path.is_absolute() or ref.get("kind") is not None
                or "raw32_segments" in ref or "raw32_sha256" in ref):
            raise ValueError(f"RAW_SOURCE_UNSUPPORTED {symbol}")
        key = (path, sha)
        if key not in cache:
            candidate = (extensions or {}).get(path)
            if cutoff == OLD and candidate is not None and (path, candidate) in cache:
                current_bytes = cache[path, candidate]
                cache[key] = recover_signed_history_prefix(current_bytes, sha)
                recovered.append({"ts_code": symbol, "path": str(path), "prefix_sha256": sha,
                                  "full_sha256": candidate, "prefix_bytes": len(cache[key])})
            else:
                cache[key] = verified_bytes(path, sha)
        payload = cache[key]
        if not payload or len(payload) % DAY_DTYPE.itemsize:
            raise ValueError(f"RAW_RECORD_BOUNDARY {symbol}")
        rows = np.frombuffer(payload, dtype=DAY_DTYPE)
        dates = rows["date"].astype(np.int64)
        if dates[0] <= 19000101 or dates[-1] > cutoff or (np.diff(dates) <= 0).any():
            raise ValueError(f"RAW_DATES_OUTSIDE_SNAPSHOT {symbol}")
        role, lower = ref.get("source_role"), ref.get("from_date_exclusive", 0)
        if archive_first and (role not in ("archive", "native") or lower):
            raise ValueError(f"RAW_SOURCE_ROLE_CONFLICT {symbol}")
        roles[role] += 1
        sources.append((role, rows[dates > lower]))
    if not sources or (archive_first and max(roles.values()) > 1):
        raise ValueError(f"RAW_SOURCE_ROLE_AMBIGUOUS {symbol}")
    if archive_first:
        sources.sort(key=lambda item: item[0])
    rows = np.concatenate([data for _, data in sources])
    unique, first = np.unique(rows["date"], return_index=True)
    if not archive_first and len(first) != len(rows):
        canonical = rows[first][np.searchsorted(unique, rows["date"])]
        if any(np.any(rows[k] != canonical[k]) for k in MEASURES):
            raise ValueError(f"RAW_SOURCE_OVERLAP_CONFLICT {symbol}")
    return rows[first]


def event_terms(item, cutoff):
    events = [(int(x["ex_date"]), float(x["a"]), float(x["b"])) for x in item["events"]]
    dates = [x[0] for x in events]
    if dates != sorted(set(dates)) or any(x > cutoff for x in dates):
        raise ValueError("EVENT_DATE_OUTSIDE_SNAPSHOT")
    if any(not np.isfinite(a) or a <= 0 or not np.isfinite(b) for _, a, b in events):
        raise ValueError("EVENT_TERMS_INVALID")
    return events


def closed_interval_factors(dates, closes, events):
    """Preserve the original proportional formula, with a terminal anchor slot."""
    multipliers = np.ones(len(dates) + 1, dtype=np.float64)
    last_slot = -1
    theoretical = np.nan
    for ex_date, a, b in events:
        slot = int(np.searchsorted(dates, ex_date))
        if not slot:
            continue
        previous = theoretical if last_slot == slot else closes[slot - 1]
        theoretical = a * previous + b
        if not np.isfinite(previous) or previous <= 0 or not np.isfinite(theoretical) or theoretical <= 0:
            raise ValueError("EVENT_REFERENCE_NOT_POSITIVE_FINITE")
        multipliers[slot] *= theoretical / previous
        last_slot = slot
    running = np.cumprod(multipliers)
    factors = running[-1] / running[:-1]
    if not np.isfinite(factors).all() or (factors <= 0).any():
        raise ValueError("PROPORTIONAL_FACTOR_NOT_POSITIVE_FINITE")
    return factors


def event_bridge(previous_close, new_events):
    """Multiplier for immutable old-vintage OHLC when read in the new vintage."""
    price = previous_close
    for _, a, b in new_events:
        price = a * price + b
    if not np.isfinite(previous_close) or previous_close <= 0 or not np.isfinite(price) or price <= 0:
        raise ValueError("BRIDGE_REFERENCE_NOT_POSITIVE_FINITE")
    return price / previous_close


def regime(breadth, five_sessions_ago):
    """The frozen TC temperatures source has the same thresholds and D-5 trend."""
    if not np.isfinite(breadth):
        raise ValueError("TODAY_BREADTH_UNKNOWN")
    if breadth < .20:
        return "R1"
    if breadth < .3491:
        return "R2"
    if breadth < .554590:
        return "R3"
    if not np.isfinite(five_sessions_ago):
        raise ValueError("D_MINUS_FIVE_BREADTH_UNKNOWN")
    return "R5" if breadth < five_sessions_ago else "R4"


def qualification(symbol, amount, volume, observations, status):
    if symbol.startswith(("688", "4", "8", "920")):
        return "MARKET_BOARD_EXCLUDED"
    if not np.isfinite(amount) or amount <= 0 or volume <= 0:
        return "NO_POSITIVE_RAW_VOLUME_AMOUNT"
    if observations < 20:
        return "OBSERVED_LT20"
    return "ELIGIBLE" if status == "STATIC_NON_ST" else status


def materialize_symbol(symbol, new_item, old_item, calendar, static, recovered=None):
    cache = {}
    bars = raw_series(symbol, new_item, NEW, cache)
    if not len(bars) or bars[-1]["date"] != NEW:
        raise ValueError("SIGNED_TARGET_RAW_KEY_MISSING")
    dates = bars["date"]
    events = event_terms(new_item, NEW)
    new_events = [event for event in events if event[0] > OLD]
    in_session = np.isin(dates, calendar)
    raw = np.column_stack([bars[n] for n in PRICES]).astype(np.float64) / 100
    o, h, low, close = raw.T
    ordered = (low > 0) & (low <= np.minimum(o, close)) & (h >= np.maximum(o, close))
    if not in_session[-1] or not ordered[-1]:
        raise ValueError("TARGET_RAW_BAR_INVALID")
    bridge, history_error = 1.0, 0.0
    factors = closed_interval_factors(dates, close, events)
    if old_item is not None:
        old_events = event_terms(old_item, OLD)
        if old_events != [x for x in events if x[0] <= OLD]:
            raise ValueError("HISTORIC_EVENT_TERMS_REVISED")
        extensions = {Path(ref["path"]): ref["sha256"] for ref in new_item["raw_files"]
                      if Path(ref["path"]).is_relative_to(UPSTREAM / "research_panel_daily/tdx/vipdoc")}
        old_bars = raw_series(symbol, old_item, OLD, cache, extensions,
                              [] if recovered is None else recovered)
        if (len(old_bars) != len(bars) - 1 or not np.array_equal(old_bars["date"], dates[:-1])
                or any(not np.array_equal(old_bars[n], bars[n][:-1], equal_nan=True) for n in MEASURES)):
            raise ValueError("HISTORIC_RAW_PREFIX_REVISED")
        if new_events:
            if not len(old_bars):
                raise ValueError("EX_DAY_PREVIOUS_RAW_BAR_MISSING")
            carried = [event for event in old_events if event[0] > dates[-2]]
            old_anchor_reference = close[-2] * event_bridge(close[-2], carried)
            bridge = event_bridge(old_anchor_reference, new_events)
            old_factors = closed_interval_factors(dates[:-1], close[:-1], old_events)
            history_error = float(np.max(np.abs(factors[:-1] / old_factors - bridge)))
            if history_error >= 1e-12:
                raise ValueError("OLD_TO_NEW_SCALE_BRIDGE_NOT_CONSTANT")
    elif new_events:
        raise ValueError("NEW_SOURCE_HAS_NO_OLD_EVENT_ANCHOR")
    adjusted = raw[-1] * factors[-1]
    error = float(np.max(np.abs(adjusted - raw[-1])))
    if error >= 1e-12 or factors[-1] != 1:
        raise ValueError("TODAY_ADJUSTED_RAW_EQUALITY_FAILED")
    closes = (close * factors)[ordered & in_session]
    ma_above = bool(closes[-1] > closes[-60:].mean(dtype=np.longdouble)) if len(closes) >= 60 else None
    volume, amount = int(bars["volume"][-1]), float(bars["amount"][-1])
    obs = int(in_session.sum())
    row = {"trade_date": DAY, "ts_code": symbol,
           **dict(zip(PRICES, adjusted, strict=True)),
           **dict(zip(RAW_NAMES, raw[-1], strict=True)),
           "volume": volume, "amount": amount, "qfq_relative_factor": float(factors[-1]),
           "observed_sessions": obs,
           "qualification": qualification(symbol, amount, volume, obs, static)}
    bridge_row = None
    if new_events:
        bridge_row = dict(ts_code=symbol, effective_date=DAY.isoformat(), previous_raw_date=int(dates[-2]),
                          previous_raw_close=float(close[-2]), old_history_to_new_scale=bridge,
                          new_qfq_factor_today=1.0, max_factor_bridge_error=history_error,
                          event_terms_json=json.dumps(new_events, separators=(",", ":")))
    return row, ma_above, error, bridge_row


def get_calendar(breadth):
    aux_path = RUNS.parent / "ACT084_01A_INVENTORY_20261130.Y10A1PGN/AUX_SOURCE_EVIDENCE.json"
    aux_pin = "7f3c4ed1fd71c5617e08606886722a84e219b6a13fbec91c132e13d01ed6aa67"
    cal_path = RUNS / "V4_PK2024_FIX_20261206/contracts/trading_calendar_2026.json"
    cal_pin = "703bafff4c81f23e0b4a52418a34f78a8f79fad76064040c18e02031a36e6eb2"
    early = json.loads(verified_bytes(aux_path, aux_pin))["SSE_calendar_reference"]["date_keys"]
    known_closed = json.loads(verified_bytes(cal_path, cal_pin))["known_non_trading_dates"]
    late = [int(day["trade_date"]) for day in breadth if int(day["trade_date"]) >= 20260101]
    axis = np.array([int(x) for x in early if int(x) < 20260101] + late + [NEW], dtype=np.int64)
    published = [int(day["trade_date"]) for day in breadth]
    if (axis[-2:].tolist() != [OLD, NEW] or (np.diff(axis) <= 0).any()
            or axis[(axis >= published[0]) & (axis <= OLD)].tolist() != published
            or NEW in {int(x) for x in known_closed} or DAY.weekday() > 4):
        raise ValueError("FROZEN_TRADE_DATE_CALENDAR_MISMATCH")
    return axis, [{"path": str(aux_path), "sha256": aux_pin}, {"path": str(cal_path), "sha256": cal_pin}]


def csv_source(path, digest):
    return list(csv.DictReader(io.StringIO(verified_bytes(path, digest).decode("utf-8-sig"))))


def write_csv(path, rows, columns):
    stream = io.StringIO()
    writer = csv.DictWriter(stream, fieldnames=columns)
    writer.writeheader()
    writer.writerows(rows)
    with path.open("x", encoding="utf-8") as out:
        out.write(stream.getvalue())


def run():
    data_dir = TASK / "day_20261207"
    if data_dir.exists():
        raise ValueError(f"OUTPUT_ALREADY_EXISTS {data_dir}")
    manifest_pin = "b3900c17d07b52c9e71868a907d424c485792ef026dd8ae2be46771e9639512b"
    manifest_path = HISTORY / MANIFEST_NAME
    manifest = json.loads(verified_bytes(manifest_path, manifest_pin))
    if manifest["end"] != OLD or manifest["source_generation"] != OLD_GENERATION:
        raise ValueError("FROZEN_HISTORY_MANIFEST_WRONG_VINTAGE")
    frozen = {}
    for name in (BASE_NAME, POOL_NAME):
        path = HISTORY / name
        entry = manifest["files"][name]
        if path.stat().st_size != entry["bytes"] or file_sha(path) != entry["sha256"]:
            raise ValueError(f"OLD_PARQUET_SHA_MISMATCH {name}")
        frozen[name] = pq.ParquetFile(path).schema_arrow
    prior_breadth = csv_source(HISTORY / BREADTH_NAME, manifest["files"][BREADTH_NAME]["sha256"])
    records = csv_source(HISTORY / STATIC_NAME, manifest["files"][STATIC_NAME]["sha256"])
    statuses = {row["ts_code"]: row["qualification"] for row in records}
    if len(statuses) != len(records) or set(statuses.values()) - {"STATIC_NON_ST", "STATIC_EXCLUDED", "STATIC_UNKNOWN"}:
        raise ValueError("FROZEN_STATIC_EVIDENCE_INVALID")
    calendar, calendar_evidence = get_calendar(prior_breadth)
    prior_routing = csv_source(HISTORY / ROUTE_NAME,
                               "cf2b0308da5cffbfebec349a7a0ea11090750db2bcd384bfa4898949b9ba6a12")
    previous = [float(x["above_ma60"]) / int(x["valid_b60"]) for x in prior_breadth[-6:] if int(x["valid_b60"]) > 0]
    if len(previous) != 6 or prior_routing[-1]["trade_date"] != "2026-12-04":
        raise ValueError("FROZEN_REGIME_ALIGNMENT_INVALID")
    if any(regime(previous[i], previous[0] if i == 5 else np.nan) != r["market_regime"]
           for i, r in enumerate(prior_routing[-6:])):
        raise ValueError("FROZEN_REGIME_LITERAL_PARITY_FAILED")

    _, before, old_evidence = bind_generation(OLD_GENERATION, OLD)
    receipt, after, new_evidence = bind_generation(NEW_GENERATION, NEW)
    old_symbols, new_symbols = before["symbols"], after["symbols"]
    signed = {k for k, item in new_symbols.items() if item.get("history_end_date") == NEW}
    signed_total = receipt["counts"]["selector"]["target_date_symbols"]
    if len(signed) != signed_total or len(signed) != receipt["counts"]["backtest"]["target_date_symbols"]:
        raise ValueError("SIGNATURE_TARGET_KEY_DENOMINATOR_MISMATCH")
    absent_scope = set(after["original_target_codes"]) - signed
    if signed - set(after["original_target_codes"]):
        raise ValueError("SIGNED_CURRENT_KEYS_OUTSIDE_GENERATION_SCOPE")

    exchanges, qualifications, nonoverlap = Counter(), Counter(), Counter()
    source_gaps, recovered, bridge_rows, rows = [], [], [], []
    valid_b60 = above_b60 = 0
    max_error = 0.0
    for symbol in sorted(signed):
        if not CODE.fullmatch(symbol):
            raise ValueError(f"INVALID_SIGNED_STOCK_CODE {symbol}")
        try:
            row, ma_above, error, bridge_row = materialize_symbol(
                symbol, new_symbols[symbol], old_symbols.get(symbol), calendar,
                statuses.get(symbol, "STATIC_UNKNOWN"), recovered)
        except (ValueError, OSError, KeyError) as exc:
            source_gaps.append({"ts_code": symbol, "error": str(exc)})
            continue
        exchange = symbol[-2:]
        exchanges[exchange] += 1
        max_error = max(max_error, error)
        if bridge_row is not None:
            bridge_rows.append(bridge_row)
        if symbol not in old_symbols:
            nonoverlap[exchange] += 1
        if ma_above is not None:
            valid_b60 += 1
            above_b60 += int(ma_above)
        if exchange != "BJ":
            rows.append(row)
            qualifications[row["qualification"]] += 1
    if source_gaps or sum(exchanges.values()) != signed_total or not valid_b60:
        raise ValueError(f"SIGNED_CURRENT_SCOPE_INCOMPLETE gaps={len(source_gaps)} first={source_gaps[:8]}")
    if not qualifications["ELIGIBLE"]:
        raise ValueError("EMPTY_SIGNED_COMMON_POOL")
    if (sum(qualifications.values()) != len(rows) or any(row["ts_code"].endswith(".BJ") for row in rows)
            or len(rows) + exchanges["BJ"] != signed_total):
        raise ValueError("BASE_SCOPE_RECONCILIATION_FAILED")

    breadth = above_b60 / valid_b60
    five_days_ago = prior_breadth[-5]
    trend_reference = int(five_days_ago["above_ma60"]) / int(five_days_ago["valid_b60"])
    route = dict(trade_date=DAY.isoformat(), market_regime=regime(breadth, trend_reference),
                 breadth=breadth, breadth_valid=valid_b60, above_ma60=above_b60,
                 universe_quote_rows=signed_total, market_coverage=valid_b60 / signed_total,
                 d_minus_five=int(five_days_ago["trade_date"]), d_minus_five_breadth=trend_reference,
                 signed_qualified_rows=qualifications["ELIGIBLE"])

    builder = [(ORIGINAL / "research_prop_qfq_20y.py",
                "cd9bb9b5da45eac9ca10319549a03eec7d985ccfbd97a535ac94c99cfd359ec4"),
               (ORIGINAL / "research_prop_qfq_tc.py",
                "701f0469e5352d256981d11a39f907143c24537aa3153b7673a5c3289a3cf9ca"),
               (TC_SOURCE / "accounts109r.py", "d9244c1dac01db5578f160a7ee1ff684f7c7e32c14dfc3fc533ea2163d5610bf"),
               (TC_SOURCE / "cohort097.py", "306b996f270093fde576b6760501a91f80a0b305aa0683f87605cf05810da84e")]
    builder_evidence = []
    for path, digest in builder:
        verified_bytes(path, digest)
        builder_evidence.append({"path": str(path), "sha256": digest})

    data_dir.mkdir()
    columns_meta = {b"POOL_AND_PRICE_BASIS": b"OWNER_AUTHORIZED_PROPORTIONAL_QFQ_ASOF_20261207",
                    b"source_generation": NEW_GENERATION.encode(),
                    b"prior_scale_bridge": b"W3_R05_QFQ_SCALE_BRIDGE.csv"}
    base_name = "W3_R05_1207_PROP_QFQ_BASE.parquet"
    pool_name = "W3_R05_1207_COMMON_POOL.parquet"
    route_name = "W3_R05_1207_BREADTH_AND_REGIME.csv"
    bridge_name = "W3_R05_QFQ_SCALE_BRIDGE.csv"
    schema = frozen[BASE_NAME].with_metadata(dict(frozen[BASE_NAME].metadata or {}) | columns_meta)
    pq.write_table(pa.Table.from_pylist(rows, schema=schema), data_dir / base_name, compression="zstd")
    schema = frozen[POOL_NAME].with_metadata(dict(frozen[POOL_NAME].metadata or {}) | columns_meta)
    pq.write_table(pa.Table.from_pylist([r for r in rows if r["qualification"] == "ELIGIBLE"], schema=schema),
                   data_dir / pool_name, compression="zstd")
    write_csv(data_dir / route_name, [route], tuple(route))
    write_csv(data_dir / bridge_name, bridge_rows, ("ts_code", "effective_date", "previous_raw_date",
              "previous_raw_close", "old_history_to_new_scale", "new_qfq_factor_today",
              "max_factor_bridge_error", "event_terms_json"))
    names = (base_name, pool_name, route_name, bridge_name)
    report = {**FLAGS, "date": DAY.isoformat(), "status": "DATA_APPEND_COMPLETE_PENDING_INDEPENDENT_REVIEW",
              "old_generation": OLD_GENERATION, "new_generation": NEW_GENERATION,
              "adjustment_note": "New-date qfq equals raw; scale historical OHLC of rows with a bridge at query time. "
                                 "The default old-to-new factor for old symbols without an event is 1. "
                                 "The existing 2006–2026 Parquets are immutable.",
              "static_basis": "Exact frozen latest retained static name/ST classification through 2026-12-04; "
                              "fresh unknowns remain excluded; not PIT certified.",
              "admitted_current": signed_total, "admitted_raw_by_exchange": dict(exchanges),
              "raw_sha_failed_or_gaps_within_admitted": source_gaps,
              "old_native_prefix_recoveries": recovered,
              "raw_price_error_max": max_error, "all_current_days_factor_is_one": True,
              "overlap_with_prior_snapshot_excluding_effective_events": signed_total - len(bridge_rows) - sum(nonoverlap.values()),
              "new_in_snapshot_by_exchange": dict(nonoverlap),
              "today_effective_event_count": len(bridge_rows),
              "official_generation_universe_not_admitted": len(absent_scope),
              "original_target_keys_not_admitted": sorted(absent_scope),
              "raw_provider_status": "PARTIAL_EXISTING_OWNER_SCOPE",
              "base_rows": len(rows), "pool_rows": qualifications["ELIGIBLE"],
              "base_qualifications": dict(qualifications), "market": route,
              "source_evidence": old_evidence + new_evidence + calendar_evidence + builder_evidence,
              "historical_manifest": {"path": str(manifest_path), "sha256": manifest_pin},
              "historical_files": {k: manifest["files"][k] for k in (BASE_NAME, POOL_NAME, BREADTH_NAME, STATIC_NAME)},
              "old_routing_pin": "cf2b0308da5cffbfebec349a7a0ea11090750db2bcd384bfa4898949b9ba6a12",
              "files": {k: {"bytes": (data_dir / k).stat().st_size, "sha256": file_sha(data_dir / k)} for k in names}}
    with (data_dir / "W3_R05_1207_DATA_RECEIPT.json").open("x") as stream:
        json.dump(report, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    print(json.dumps({"admitted": signed_total, "base": len(rows), "pool": qualifications["ELIGIBLE"],
                      "bridges": len(bridge_rows), "today_max_price_error": max_error, **route}))


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    run()
