"""One-shot, offline materialization of the owner's 2006–2026 research price basis."""

import argparse
from collections import Counter
from contextlib import contextmanager
from unittest.mock import patch
import csv
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
from zipfile import ZipFile

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from ops import research_panel_logical as logical
from ops.vendor.DATA_LAYER_INTERFACE import load_selector_ready_bounded
from ops.research_panel_qfq import HISTORY_RESOLUTION, raw32_payloads, raw32_source_sha

HOME = Path.home()
RUNS = HOME / "Desktop/学习/agents调试/_active_runs"
OUT = RUNS / "V4_POOL_20Y_PROP_QFQ_20261207"
RELEASE = RUNS / "V4_033F_UNIFIED_READER_20261206"
CUSTODY = RELEASE / "custody_data"
SOURCE = HOME / "Library/Application Support/com.lexi.v35.local/state"
CACHE = SOURCE / "workspace/数据/runtime/cache/data_layer_daily_formula_increment_update_v1"
ASOF = 20261204
START = 20060104
BASIS = "OWNER_AUTHORIZED_PROPORTIONAL_QFQ_ASOF_20261204"
GENERATION = "fedc61d47d5f09e5d2a31c3f469d9fe8dfcd967317c3d96afc4af234f750c2c2"
FLAGS = {"FIT": 0, "RESEARCH_ONLY": True, "orders_sent": False, "production_allowed": False,
         "buy_gate_updated": False, "pit_certified": False, "holdout_seal": "UNSEALED_BY_OWNER_20261207"}
SNAPSHOT_SHA = "942bfa3dfebf726b2eb70ec2ea47bdd7d635fb2e7d843c1b1c04d900d25d9d6c"
STATIC_SHA = "22682b921f81f999e5f54e07dbf814017320a19027c4ebd07ef10cbda3568adb"
MANIFEST_SHA = "857d1436eebbe915bfe7c7f3662bcee792b5b1b7d3714ccb3c47deca98dd7ea4"
DRIVER_SHA = "1b5f4caa099add5f0c369b72e0c6b9d8d80c964fe245a662290971e5142dcdae"
AUX_SHA = "7f3c4ed1fd71c5617e08606886722a84e219b6a13fbec91c132e13d01ed6aa67"
CAL_2026_SHA = "703bafff4c81f23e0b4a52418a34f78a8f79fad76064040c18e02031a36e6eb2"
REFERENCE_CAL_SHA = "6c8193bff2bfc4494cef768930267670dedaeaa50169e538f5f4e2281c33fec4"
CANDIDATE_SHA = "35b80d76ee308413392cdab32f8e5a50047f531d260b70a7b567e81554f5ebe9"
QUOTE_NAMES = ("open", "high", "low", "close")
RAW_NAMES = tuple("raw_" + name for name in QUOTE_NAMES)
DAY_DTYPE = np.dtype([(name, "<u4") for name in ("date", *QUOTE_NAMES)] +
                     [("amount", "<f4"), ("volume", "<u4"), ("reserved", "<u4")])
CODE = re.compile(r"[0-9]{6}\.(SH|SZ|BJ)")
SAMPLES = ("600519.SH", "000651.SZ", "601318.SH", "600036.SH", "600900.SH")
METADATA = {b"POOL_AND_PRICE_BASIS": BASIS.encode(), b"pit_certified": b"false",
            b"historical_st": b"PINNED_LATEST_NON_NULL_RETAINED_STATIC_THROUGH_20261204_UNKNOWN_EXCLUDED"}
QUOTE_FIELDS = ("trade_date", "ts_code", *QUOTE_NAMES, *RAW_NAMES, "volume", "amount",
                "qfq_relative_factor", "observed_sessions", "qualification")
BASE_SCHEMA = pa.schema(
    [("trade_date", pa.date32()), ("ts_code", pa.string())] +
    [(name, pa.float64()) for name in (*QUOTE_NAMES, *RAW_NAMES)] +
    [("volume", pa.uint32()), ("amount", pa.float32()), ("qfq_relative_factor", pa.float64()),
     ("observed_sessions", pa.int32()), ("qualification", pa.string())], metadata=METADATA)
POOL_SCHEMA = pa.schema([("trade_date", pa.date32()), ("ts_code", pa.string())], metadata=METADATA)
SCOPE_DISCLOSURE = {
    "materialized_scope": "V4 raw-bound SH/SZ OHLC and original V/A only; no .BJ rows. Invalid or unverified quotes excluded. Offline research, no writeback.",
    "common_pool_scope": "Physically SH/SZ only; exclude 688*/4*/8*/920*, require positive finite OHLCVA, at least 20 observed sessions and known static non-ST. Unknown static status excluded.",
    "market_breadth_scope": "The frozen trade-model breadth sidecar consumes admitted raw-bound A-market SH/SZ/BJ observations. BJ contributes only to breadth; not to the physical daily base, the SH/SZ warm-up, the common pool or the score keys.",
    "unlabeled_raw_binding_role": "UNSPECIFIED_SOURCE_ROLE means null source_role in the original generation snapshot. Physical path, SHA-256, record boundary, date range and original .day layout still checked. No provider role inferred.",
    "nonstandard_code_scope": "689009.SH is retained under the frozen literal 688* exclusion and the prior issued pool. Local TDX metadata classifies it individual_stock; legal instrument subtype is CANNOT_CONFIRM from those local receipts.",
}
POOL_NAME = "PK20Y_PROP_QFQ_COMMON_POOL_2006_2026.parquet"
BASE_NAME = "PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet"


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def checked(path, identity):
    body = path.read_bytes()
    if hashlib.sha256(body).hexdigest() != identity:
        raise ValueError(f"Frozen input identity changed: {path}")
    return body


def check_file(path, identity, size=None):
    if path.resolve() != path or (size is not None and path.stat().st_size != size) or digest(path) != identity:
        raise ValueError(f"Frozen physical input identity changed: {path}")
    return path


def write_json(path, payload):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    tmp.rename(path)


def write_csv(path, rows):
    if not rows:
        raise ValueError(f"No rows for required table: {path.name}")
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    tmp.rename(path)


def file_record(path):
    return {"path": str(path), "bytes": path.stat().st_size, "sha256": digest(path)}


def calendar():
    aux = json.loads(checked(RUNS.parent / "ACT084_01A_INVENTORY_20261130.Y10A1PGN/AUX_SOURCE_EVIDENCE.json", AUX_SHA))
    index_dates = [int(x) for x in aux["SSE_calendar_reference"]["date_keys"] if int(x) < 20260101]
    path = HOME / ("Desktop/待删除文件夹/V4_CLOSED_BOOK_2015_2024_20261205_EVIDENCE/"
                   "V4_CLOSED_BOOK_2015_2024_20261205_R2_HOLD_EVIDENCE.zip")
    with ZipFile(path) as archive:
        official = archive.read("official_sse_calendar_evidence.json")
    if hashlib.sha256(official).hexdigest() != REFERENCE_CAL_SHA:
        raise ValueError("Official 2015–2024 calendar receipt mismatch")
    official_days = [int(x.replace("-", "")) for x in json.loads(official)["sessions"]]
    if [x for x in index_dates if 20150101 <= x < 20250101] != official_days:
        raise ValueError("Index calendar mismatches official 2015–2024 calendar")
    path = RUNS / "V4_PK2024_FIX_20261206/contracts/trading_calendar_2026.json"
    closed = {int(x) for x in json.loads(checked(path, CAL_2026_SHA))["known_non_trading_dates"]}
    new_days = [int(d.strftime("%Y%m%d")) for d in pd.bdate_range("2026-01-01", "2026-12-04")
                if int(d.strftime("%Y%m%d")) not in closed]
    axis = np.array(index_dates + new_days, dtype=np.uint32)
    if not len(axis) or np.any(np.diff(axis.astype(np.int64)) <= 0) or axis[-1] != ASOF or START not in axis:
        raise ValueError("Invalid session chronology")
    return axis


def inputs():
    candidate = SOURCE / f"research_panel_daily/a_formula_runs/qfq_{GENERATION[:20]}/candidate_receipt.json"
    receipt = json.loads(checked(candidate, CANDIDATE_SHA))
    ref = receipt["adjustment_snapshot"]
    expected = CACHE / "adjustment_snapshots" / (SNAPSHOT_SHA + ".json")
    if (receipt["generation_id"], receipt["target_date"], ref["path"], ref["sha256"]) != (
            GENERATION, ASOF, str(expected), SNAPSHOT_SHA):
        raise ValueError("V4 raw and factor owner bindings disagree")
    source = json.loads(checked(expected, SNAPSHOT_SHA))
    if source["asof_date"] != ASOF or source["historical_PIT"] is not False:
        raise ValueError("Unexpected source factor cutoff or PIT claim")
    static = RELEASE / "issuance/SELECTOR_2024_LAST_RETAINED_STATIC_SNAPSHOT.parquet"
    static_rows = pq.read_table(pa.BufferReader(checked(static, STATIC_SHA))).to_pylist()
    return source["symbols"], static_rows, receipt


def static_status(retained_2024):
    path = CUSTODY / "BOUNDED_SHARD_DATE_MANIFEST.json"
    manifest = json.loads(checked(path, MANIFEST_SHA))
    admitted = {x["path"] for x in manifest["partitions"]
                if "2025-01-01" <= x["min_trade_date"] <= x["max_trade_date"] <= "2026-12-04"}
    opened = Counter()
    physical = logical._open_bounded_partition

    @contextmanager
    def guarded(root, rel, meta):
        if root != CUSTODY or rel.as_posix() not in admitted:
            raise ValueError("Static projection rejected an unexpected payload before opening")
        opened[rel.as_posix()] += 1
        with physical(root, rel, meta) as stream:
            yield stream

    with patch.object(logical, "_open_bounded_partition", guarded):
        latest = load_selector_ready_bounded(
            manifest_path=path, start_date="2025-01-01", max_trade_date="2026-12-04",
            expected_manifest_sha256=MANIFEST_SHA, expected_generation=GENERATION,
            expected_run_id=manifest["run_id"], expected_price_basis="QFQ_ASOF",
            columns=["name", "is_st_snapshot"],
        )
    if len(admitted) != 2 or opened != Counter(dict.fromkeys(admitted, 2)):
        raise ValueError("Static projection physical-open receipt mismatch")
    issuer_path = RELEASE / "issue_common_eligibility.py"
    scope = {"__name__": "retained_static_issuer", "__file__": str(issuer_path)}
    exec(compile(checked(issuer_path, "54a8d6464888a0b7116903e764eb8790c079b4e7f4381e24847b151994acbc81"),
                 str(issuer_path), "exec"), scope)
    new = scope["safe_status"](latest).set_index("ts_code")
    before = pd.DataFrame(retained_2024).set_index("ts_code")
    if not before.index.is_unique or not new.index.is_unique:
        raise ValueError("Static snapshot duplicate securities")
    columns = ["name", "name_observed_on", "is_st_snapshot", "st_observed_on"]
    retained = new[columns].combine_first(before[columns])
    for col in ("name_observed_on", "st_observed_on"):
        retained[col] = pd.to_datetime(retained[col]).dt.date
    retained["known_static_excluded"] = (
        retained["name"].str.strip().str.contains(r"^(?:\*ST|ST|S\*ST|SST|退市)|(?:退|退市整理)$",
                                                   case=False, regex=True, na=False)
        | retained["is_st_snapshot"].fillna(0).ne(0)
    )
    retained["static_evidence_known"] = retained["name"].notna() & retained["is_st_snapshot"].notna()
    statuses = {
        code: ("STATIC_EXCLUDED" if row.known_static_excluded else
               "STATIC_NON_ST" if row.static_evidence_known else "STATIC_UNKNOWN")
        for code, row in retained.iterrows()
    }
    retained["qualification"] = retained.index.map(statuses)
    out = OUT / "PK20Y_PROP_QFQ_PINNED_STATIC_STATUS.csv"
    retained.reset_index().to_csv(out, index=False)
    return statuses, out


def read_bound_raw(code, item):
    sources = []
    history = item.get("raw_resolution") == HISTORY_RESOLUTION
    expected_roles = Counter()
    for ref in item["raw_files"]:
        payload = b"".join(raw32_payloads(ref, owner=code))
        if hashlib.sha256(payload).hexdigest() != raw32_source_sha(ref):
            raise ValueError("RAW_LOGICAL_SHA")
        records = np.frombuffer(payload, dtype=DAY_DTYPE)
        dates = records["date"]
        if not len(dates) or np.any(dates <= 19000101) or np.any(np.diff(dates.astype(np.int64)) <= 0):
            raise ValueError("RAW_UNSORTED_OR_DUPLICATE_DATES")
        if dates[-1] > ASOF:
            raise ValueError("RAW_SOURCE_CROSSES_CUTOFF")
        role = ref.get("source_role")
        cutoff = ref.get("from_date_exclusive", 0)
        if history and (role not in ("archive", "native") or cutoff):
            raise ValueError("RAW_WHOLE_ROW_POLICY")
        expected_roles[role] += 1
        sources.append((role, records[dates > cutoff]))
    if not sources or (history and max(expected_roles.values()) > 1):
        raise ValueError("RAW_SOURCE_ROLES_EMPTY_OR_AMBIGUOUS")
    if history:
        arrays = [data for _, data in sorted(sources, key=lambda src: src[0])]
    else:
        arrays = [data for _, data in sources]
    combined = np.concatenate(arrays)
    _, first = np.unique(combined["date"], return_index=True)
    if not history and len(first) != len(combined):
        official = combined[first][np.searchsorted(combined["date"][first], combined["date"])]
        equal = np.logical_and.reduce([combined[n] == official[n] for n in (*QUOTE_NAMES, "amount", "volume")])
        if not equal.all():
            raise ValueError("RAW_OVERLAP_CONFLICT")
    return combined[first], expected_roles


def proportional_factors(dates, close, actions):
    """A multiplier starts at the first traded date on/after the ex-date in HFQ."""
    ex_dates = [int(event["ex_date"]) for event in actions]
    if any(ex > ASOF for ex in ex_dates) or ex_dates != sorted(set(ex_dates)):
        raise ValueError("EVENT_DATE_OUTSIDE_CONTRACT_OR_DUPLICATED")
    multipliers = np.ones(len(dates) + 1, dtype=np.float64)
    previous_slot, previous_reference = None, None
    used = 0
    for event, ex_date in zip(actions, ex_dates, strict=True):
        slot = int(np.searchsorted(dates, ex_date))
        if not slot:
            # No observed row precedes the action, so there is no earlier bar to adjust.
            continue
        a, b = float(event["a"]), float(event["b"])
        reference = previous_reference if previous_slot == slot else close[slot - 1]
        if not np.isfinite(reference) or reference <= 0 or not np.isfinite(a) or a <= 0 or not np.isfinite(b):
            raise ValueError("ACTION_REFERENCE_OR_TERMS_INVALID")
        ex_reference = a * reference + b
        ratio = ex_reference / reference
        if not np.isfinite(ratio) or ratio <= 0:
            raise ValueError("ACTION_NONPOSITIVE_THEORETICAL_REFERENCE")
        multipliers[slot] *= ratio
        previous_slot, previous_reference = slot, ex_reference
        used += 1
    accumulated = np.cumprod(multipliers)
    forward = accumulated[-1] / accumulated[:-1]
    if not (np.isfinite(forward) & (forward > 0)).all():
        raise ValueError("ADJUSTMENT_FACTOR_NOT_FINITE_POSITIVE")
    return forward, 1.0 / accumulated[:-1], used


def quote_series(code, item, calendar_days):
    if item["event_coverage_complete"] is not True:
        raise ValueError("ACTION_COVERAGE_UNVERIFIED")
    bars, refs = read_bound_raw(code, item)
    dates = bars["date"]
    if not bars.size:
        raise ValueError("RAW_SERIES_EMPTY")
    # The sealed original A-market reader treats .day prices as unsigned cents,
    # turnover as unscaled float32 and volume as the source uint32.
    raw = np.column_stack([bars[name] for name in QUOTE_NAMES]).astype(np.float64) / 100
    ordered = ((raw > 0).all(axis=1) & (raw[:, 2] <= np.minimum(raw[:, 0], raw[:, 3])) &
               (raw[:, 1] >= np.maximum(raw[:, 0], raw[:, 3])))
    f, h, n = proportional_factors(dates, raw[:, 3], item["events"])
    adjusted = raw * f[:, None]
    if not (np.isfinite(adjusted[ordered]) & (adjusted[ordered] > 0)).all():
        raise ValueError("FINAL_NONPOSITIVE_OR_NONFINITE_OHLC")
    sessions = np.isin(dates, calendar_days)
    observed = np.cumsum(sessions, dtype=np.int32)
    return bars, raw, adjusted, ordered, sessions, observed, f, h, n, refs


def canaries(symbols, axis):
    result = []
    for code in SAMPLES:
        bars, raw, adjusted, ordered, sessions, _, _, h, n, _ = quote_series(code, symbols[code], axis)
        dates = bars["date"]
        keep = ordered & sessions & (dates >= START) & (dates <= 20141231)
        q = adjusted[keep, 3]
        old = raw[keep, 3] * h[keep]
        error = float(np.max(np.abs(q[:, None] / q[None, :] - old[:, None] / old[None, :])))
        minimum = float(adjusted[keep].min())
        if len(q) < 1000 or error >= 1e-10 or minimum <= 0:
            raise ValueError(f"High-dividend canary failed: {code}")
        result.append({"code": code, "valid_stock_days": len(q), "minimum_all_adjusted_ohlc": minimum,
                       "all_pair_return_max_error": error, "event_multipliers": n,
                       "start": int(dates[keep][0]), "end": int(dates[keep][-1])})
    return result


def independent_forward_hfq(bars, events):
    """Walk forward one raw bar at a time and form HFQ without QFQ accumulators."""
    position, scale, pending_ref, previous_day = 0, 1.0, None, None
    cash = None
    series = []
    for row in bars:
        day = int(row["date"])
        close = float(row["close"]) / 100.0
        original_reference = pending_ref
        actions_in_gap = 0
        while position < len(events) and int(events[position]["ex_date"]) <= day:
            event = events[position]
            position += 1
            if pending_ref is None:
                continue
            a, b = float(event["a"]), float(event["b"])
            theoretical = pending_ref * a + b
            if not np.isfinite(theoretical) or theoretical <= 0:
                raise ValueError("Independent HFQ source event has nonpositive theoretical close")
            scale *= pending_ref / theoretical
            actions_in_gap += 1
            ex_date = int(event["ex_date"])
            if (cash is None and START <= ex_date <= 20141231 and a == 1.0 and b < 0
                    and actions_in_gap == 1):
                cash = {"event_ex_date": ex_date, "source_affine_a": a, "source_affine_b": b,
                        "prior_observed_trade_date": previous_day, "next_observed_trade_date": day,
                        "prior_observed_raw_close": original_reference, "theoretical_ex_reference": theoretical,
                        "qfq_pre_ex_multiplier": theoretical / pending_ref}
            pending_ref = theoretical
        series.append(close * scale)
        pending_ref, previous_day = close, day
    return np.asarray(series, dtype=np.float64), cash


def hfq_witness():
    manifest_path = OUT / "PK20Y_PROP_QFQ_POOL_MANIFEST.json"
    manifest = json.loads(manifest_path.read_bytes())
    base_row = manifest["files"][BASE_NAME]
    path = check_file(OUT / BASE_NAME, base_row["sha256"], base_row["bytes"])
    sample_quotes = {}
    quote_file = pq.ParquetFile(path)
    # Annual physical row groups 2006–2014; preserve all actual emitted sample rows.
    for index in range(9):
        qfq_tape = quote_file.read_row_group(index, columns=["trade_date", "ts_code", "close"]).to_pandas()
        qfq_tape = qfq_tape.loc[qfq_tape["ts_code"].isin(SAMPLES)]
        for code, frame in qfq_tape.groupby("ts_code"):
            sample_quotes.setdefault(code, []).append(frame)
    symbols, _, _ = inputs()
    records = []
    for code in SAMPLES:
        item = symbols[code]
        raw, _ = read_bound_raw(code, item)
        published = pd.concat(sample_quotes[code], ignore_index=True).sort_values("trade_date")
        dates = pd.DatetimeIndex(published["trade_date"]).strftime("%Y%m%d").astype("uint32")
        hfq, cash = independent_forward_hfq(raw, item["events"])
        indexes = np.searchsorted(raw["date"], dates)
        if not np.array_equal(raw["date"][indexes], dates) or not cash:
            raise ValueError(f"Independent HFQ witness lacks raw binding or cash event: {code}")
        q = published["close"].to_numpy()
        h = hfq[indexes]
        difference = float(np.max(np.abs(q[:, None] / q[None, :] - h[:, None] / h[None, :])))
        if difference >= 1e-10 or not (q > 0).all():
            raise ValueError(f"Independent same-basis HFQ parity failed: {code}")
        records.append({"code": code, "paired_dates": len(q), "cash_only_action": cash,
                        "all_ordered_date_pairs": int(len(q) ** 2), "max_abs_return_error": difference,
                        "raw_source_refs": [{"sha256": raw32_source_sha(ref), "role": ref.get("source_role")}
                                            for ref in item["raw_files"]]})
    write_json(OUT / "PROPORTIONAL_QFQ_INDEPENDENT_HFQ_WITNESS.json", {
        **FLAGS, "scope": "Same-basis proportional HFQ via independently forward-walked source ledger versus published physical QFQ",
        "old_vendor_affine_hfq_replay": False, "external_provider_hfq_identity": "UNVERIFIED",
        "source_adjustment_snapshot_sha256": SNAPSHOT_SHA, "base_sha256": base_row["sha256"],
        "pool_manifest_sha256": digest(manifest_path), "samples": records,
        "max_abs_return_error": max(r["max_abs_return_error"] for r in records),
    })


def comparison_shard(year, allowed, current, scope):
    item = allowed[year]
    rel = PurePosixPath(item["path"])
    if (rel.is_absolute() or ".." in rel.parts or len(rel.parts) != 3
            or rel.parts[0] not in {"shards_le_20241231", "shards_2025_holdout_sealed", "shards_ge_20260101"}
            or item["max_trade_date"] > "2026-12-04"):
        raise ValueError("Rejected original comparison payload before open")
    old = pq.ParquetFile(check_file(CUSTODY / str(rel), item["sha256"], item["bytes"])).read(
                         columns=["trade_date", "ts_code", *QUOTE_NAMES]).to_pandas()
    if len(old) != item["rows"] or old.duplicated(["trade_date", "ts_code"]).any():
        raise ValueError("Old reference shard identity or uniqueness changed")
    if set(old["trade_date"]) != set(scope):
        raise ValueError(f"Original comparison trading dates mismatch: {year}")
    old = old.loc[old.ts_code.str.fullmatch(r"[0-9]{6}\.(SH|SZ)", na=False) &
                  ~old.ts_code.str.startswith(("688", "4", "8", "920"), na=False)]
    old_ohlc = old[list(QUOTE_NAMES)].to_numpy()
    old_nonpos = (np.isfinite(old_ohlc) & (old_ohlc <= 0)).any(axis=1)
    admitted = current.set_index(["trade_date", "ts_code"])
    key = pd.MultiIndex.from_frame(old[["trade_date", "ts_code"]])
    match = admitted["close"].reindex(key).to_numpy()
    known = np.isfinite(match)
    found = old_nonpos & known
    passed = found & (match > 0)
    if not np.array_equal(found, passed):
        raise ValueError("Recovered nonpositive source did not produce positive quote")
    counts = {"original_scope_quote_rows": len(old), "original_scope_nonpositive_rows": int(old_nonpos.sum()),
              "paired_old_nonpositive_rows_recovered": int(passed.sum()),
              "old_nonpositive_rows_without_new_proven_quote": int((old_nonpos & ~known).sum()),
              "recovered_distinct_codes": int(old.loc[passed, "ts_code"].nunique()),
              "sample_whitehorse_recovered_rows": int((passed & old.ts_code.isin(SAMPLES).to_numpy()).sum())}
    if year in (2023, 2024):
        positive = known & np.isfinite(old_ohlc[:, 3]) & (old_ohlc[:, 3] > 0)
        ratio = match[positive] / old_ohlc[positive, 3]
        if not len(ratio):
            raise ValueError("No paired positive scale witnesses")
        counts["scale"] = {"paired_positive_close_rows": len(ratio),
                           "new_to_old_close_ratio_q05": float(np.quantile(ratio, .05)),
                           "new_to_old_close_ratio_median": float(np.median(ratio)),
                           "new_to_old_close_ratio_q95": float(np.quantile(ratio, .95)),
                           "new_to_old_close_ratio_min": float(ratio.min()),
                           "new_to_old_close_ratio_max": float(ratio.max()),
                           "close_equal_abs_1e8_rows": int((np.abs(ratio - 1.0) < 1e-8).sum())}
    return counts


def base_sources():
    manifest = json.loads(checked(CUSTODY / "BOUNDED_SHARD_DATE_MANIFEST.json", MANIFEST_SHA))
    if manifest["generation_id"] != GENERATION:
        raise ValueError("Original comparison is not the same pinned generation")
    return {int(x["min_trade_date"][:4]): x for x in manifest["partitions"]
            if x["min_trade_date"] >= "2006-01-04" and x["max_trade_date"] <= "2026-12-04"}


def compile_base():
    axes = calendar()
    universe, retained_2024, _ = inputs()
    static, static_file = static_status(retained_2024)
    witnesses = canaries(universe, axes)
    print("Five raw/action canaries PASS", witnesses, flush=True)
    write_json(OUT / "PROPORTIONAL_QFQ_FIVE_SYMBOL_CANARIES.json", witnesses)

    all_parts, sources, gaps, market_counts = [], Counter(), [], Counter()
    base_rows_by_market, base_codes_by_market = Counter(), Counter()
    pool_rows_by_market, pool_codes_by_market = Counter(), Counter()
    observed_count = np.zeros(len(axes), dtype=np.int32)
    breadth_count = observed_count.copy()
    breadth_above = observed_count.copy()
    old_shards = base_sources()
    if set(old_shards) != set(range(2006, 2027)):
        raise ValueError("No exactly one old comparison shard per frozen year")
    for num, (code, item) in enumerate(sorted(universe.items()), 1):
        if not CODE.fullmatch(code):
            raise ValueError(f"Invalid source security code: {code}")
        try:
            bars, raw, adjusted, ordered, sessions, obs, factor, _, _, refs = quote_series(code, item, axes)
        except (OSError, ValueError, KeyError, RuntimeError) as exc:
            gaps.append({"ts_code": code, "reason": str(exc)})
            continue
        d = bars["date"]
        idx = np.searchsorted(axes, d[sessions])
        observed_count[idx] += 1
        scope = ordered & sessions
        ok_idx = np.searchsorted(axes, d[scope])
        close = adjusted[scope, 3]
        if len(close) >= 60:
            avg = np.lib.stride_tricks.sliding_window_view(close, 60).mean(axis=1, dtype=np.longdouble)
            breadth_count[ok_idx[59:]] += 1
            breadth_above[ok_idx[59:]] += close[59:] > avg
        sources.update(refs)
        market_counts[code[-2:]] += 1
        if code.endswith(".BJ"):
            # Quotes still enter frozen A-market breadth; the signed pool is SH/SZ.
            continue
        amt_ok = np.isfinite(bars["amount"]) & (bars["amount"] > 0)
        vol_ok = bars["volume"] > 0
        board_ok = not code.startswith(("688", "4", "8", "920"))
        status = static.get(code, "STATIC_UNKNOWN")
        non_st = status == "STATIC_NON_ST"
        p = np.select(
            [np.full(len(d), not board_ok), ~(amt_ok & vol_ok), obs < 20, np.full(len(d), not non_st)],
            ["MARKET_BOARD_EXCLUDED", "NO_POSITIVE_RAW_VOLUME_AMOUNT", "OBSERVED_LT20", status],
            default="ELIGIBLE",
        )
        live = (d >= START) & (d <= ASOF)
        if np.any(live & ~sessions):
            # Retain the source exception in evidence and leave the row out of the session axis.
            gaps.append({"ts_code": code, "reason": "OFF_AXIS_RAW_DATES", "rows": int((live & ~sessions).sum())})
        if np.any(live & ~ordered):
            gaps.append({"ts_code": code, "reason": "INVALID_RAW_OHLC", "rows": int((live & ~ordered).sum())})
        ix = scope & live
        exchange = code[-2:]
        admitted = ix & (p == "ELIGIBLE")
        base_rows_by_market[exchange] += int(ix.sum())
        base_codes_by_market[exchange] += int(ix.any())
        pool_rows_by_market[exchange] += int(admitted.sum())
        pool_codes_by_market[exchange] += int(admitted.any())
        warm = np.flatnonzero(scope & (d < START))[-59:]
        ix[warm] = True
        numeric = {"trade_date": d[ix], "ts_code": code}
        numeric.update(zip(QUOTE_NAMES, adjusted[ix].T, strict=True))
        numeric.update(zip(RAW_NAMES, raw[ix].T, strict=True))
        numeric.update(volume=bars["volume"][ix], amount=bars["amount"][ix], qfq_relative_factor=factor[ix],
                       observed_sessions=obs[ix], qualification=p[ix])
        all_parts.append(pd.DataFrame(numeric))
        if num % 1000 == 0:
            print("Raw sources checked", num, "gaps", len(gaps), flush=True)

    frame = pd.concat(all_parts, ignore_index=True)
    del all_parts
    if (frame[list(QUOTE_NAMES)] <= 0).any().any() or not np.isfinite(frame[list(QUOTE_NAMES)]).all().all():
        raise ValueError("Materialized OHLC hard positive assertion")
    frame["trade_date"] = pd.to_datetime(frame["trade_date"], format="%Y%m%d").dt.date
    frame["year"] = pd.DatetimeIndex(frame["trade_date"]).year
    if frame.duplicated(["trade_date", "ts_code"]).any():
        raise ValueError("Duplicate stock/date in the 20Y output")
    chronology = {year: set(pd.to_datetime(axes[(axes // 10000) == year], format="%Y%m%d").date)
                  for year in range(2006, 2027)}
    yearly, scale, daily = [], [], []
    bp = OUT / BASE_NAME
    pp = OUT / POOL_NAME
    with pq.ParquetWriter(bp.with_suffix(".tmp"), BASE_SCHEMA, compression="zstd") as store, \
            pq.ParquetWriter(pp.with_suffix(".tmp"), POOL_SCHEMA, compression="zstd") as pool:
        warm = frame.loc[frame["year"].lt(2006), QUOTE_FIELDS]
        pq.write_table(pa.Table.from_pandas(warm, schema=BASE_SCHEMA, preserve_index=False),
                       OUT / "CHECKPOINT_PRE2006_WARMUP.parquet", compression="zstd")
        for year, batch in frame.loc[frame["year"].ge(2006)].groupby("year", sort=True):
            batch = batch.sort_values(["trade_date", "ts_code"])
            eligible = batch.loc[batch["qualification"].eq("ELIGIBLE")]
            sessions = chronology[year]
            if set(batch["trade_date"]) != sessions or set(eligible["trade_date"]) != sessions:
                raise ValueError(f"Raw/eligible session axis incomplete: {year}")
            coverage = comparison_shard(year, old_shards, batch, sessions)
            scale_stats = coverage.pop("scale", None)
            if scale_stats:
                scale.append({"year": year, **scale_stats})
            store.write_table(pa.Table.from_pandas(batch[list(QUOTE_FIELDS)], schema=BASE_SCHEMA, preserve_index=False))
            pool.write_table(pa.Table.from_pandas(eligible[list(POOL_SCHEMA.names)], schema=POOL_SCHEMA, preserve_index=False))
            by_day = eligible.groupby("trade_date").size()
            unknown = batch.loc[batch["qualification"].eq("STATIC_UNKNOWN")]
            daily.extend({"trade_date": d.isoformat(), "eligible_keys": int(n)}
                         for d, n in by_day.items())
            yearly.append({"year": year, "quote_sessions": len(sessions), "quote_rows": len(batch),
                           "quote_distinct_codes": batch["ts_code"].nunique(), "positive_adjusted_price_rows": len(batch),
                           "nonpositive_adjusted_price_rows": 0, "eligible_sessions": by_day.size,
                           "eligible_rows": len(eligible), "eligible_distinct_codes": eligible["ts_code"].nunique(),
                           "min_daily_eligible": int(by_day.min()), "max_daily_eligible": int(by_day.max()),
                           "unknown_static_excluded_stock_days": len(unknown),
                           "unknown_static_excluded_codes": unknown["ts_code"].nunique(), **coverage})
            print("Annual base", year, len(batch), len(eligible), flush=True)
    bp.with_suffix(".tmp").rename(bp)
    pp.with_suffix(".tmp").rename(pp)
    coverage_file = OUT / "PK20Y_PROP_QFQ_ANNUAL_COVERAGE.csv"
    write_csv(coverage_file, yearly)
    scale_file = OUT / "PK20Y_PROP_QFQ_COMPARE_PRICE_SCALE_2023_2024.csv"
    write_csv(scale_file, scale)
    daily_file = OUT / "PK20Y_PROP_QFQ_DAILY_COVERAGE.csv"
    write_csv(daily_file, daily)
    market_file = OUT / "PK20Y_PROP_QFQ_BREADTH.csv"
    write_csv(market_file, [{"trade_date": int(d), "valid_b60": int(valid), "above_ma60": int(above),
                             "source_observed": int(total)}
                            for d, valid, above, total in zip(axes, breadth_count, breadth_above, observed_count, strict=True)
                            if d >= 20050701])
    write_json(OUT / "PROP_QFQ_QUOTE_GAPS.json", gaps)
    write_json(OUT / "PK20Y_PROP_QFQ_POOL_MANIFEST.json", {
        **FLAGS, "POOL_AND_PRICE_BASIS": BASIS, "source_generation": GENERATION,
        "status": "CANDIDATE_FOR_INDEPENDENT_REVIEW", "start": START, "end": ASOF,
        **SCOPE_DISCLOSURE,
        "factor_definition": "r_e=(a_e*previous_raw_close + b_e)/previous_raw_close; multiply all pre-ex OHLC by product of r_e and anchor through 20261204; chained theoretical reference for multiple actions between trading bars",
        "factor_definition_cumulative": "F_t = reciprocal product of r_e on or before t; F_t/F_20261204 consistently scales each OHLC",
        "amount_volume_definition": "native .day original uint32 V and float32 amount, no adjustment; uint32 bytes match frozen V4 decoder",
        "warmup_definition": "raw available prestart observed rows count toward 20. Up to 59 final positive prestart trades per code drive frozen 60-session snapshots; no warmup row in full price or pool.",
        "static_basis": "Latest retained name and ST flag through cutoff from physically admitted 2025–26 partitions, with 033F retained 2024 per-field fallback. Known positive risk evidence excluded; unknown fields excluded. PIT false.",
        "source_pins": {"latest_candidate_sha256": CANDIDATE_SHA, "latest_adjustment_snapshot_sha256": SNAPSHOT_SHA,
                        "raw_decoder_sha256": DRIVER_SHA, "static_snapshot_sha256": STATIC_SHA,
                        "old_snapshot_manifest_sha256": MANIFEST_SHA, "SSE_reference_2015_24_sha256": REFERENCE_CAL_SHA,
                        "pre2015_2025_index_receipt_sha256": AUX_SHA, "trading_calendar_2026_sha256": CAL_2026_SHA},
        "calendar_note": "2006–2014 and 2025 frozen SSE index sessions; 2015–2024 verified SSE calendar; 2026 existing V4 closure file; all match physical former panel and new pool dates",
        "counts": {"base_rows": sum(r["quote_rows"] for r in yearly),
                   "pool_rows": sum(r["eligible_rows"] for r in yearly),
                   "sessions": len(daily), "nonpositive_ohlc_rows": 0,
                   "raw_file_references": {k if k is not None else "UNSPECIFIED_SOURCE_ROLE": v for k, v in sources.items()},
                   "market_breadth_source_codes_by_exchange": market_counts,
                   "materialized_base_rows_by_exchange": {**base_rows_by_market, "BJ": 0},
                   "materialized_base_codes_by_exchange": {**base_codes_by_market, "BJ": 0},
                   "physical_pool_rows_by_exchange": {**pool_rows_by_market, "BJ": 0},
                   "physical_pool_codes_by_exchange": {**pool_codes_by_market, "BJ": 0},
                   "gaps_by_reason": Counter(x["reason"].split(":")[0] for x in gaps)},
        "files": {p.name: file_record(p) for p in (bp, pp, coverage_file, scale_file, daily_file, market_file, static_file,
                                                   OUT / "PROPORTIONAL_QFQ_FIVE_SYMBOL_CANARIES.json",
                                                   OUT / "PROP_QFQ_QUOTE_GAPS.json",
                                                   OUT / "CHECKPOINT_PRE2006_WARMUP.parquet")},
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--canary", action="store_true", help="check only the five source/action witnesses")
    mode.add_argument("--hfq-witness", action="store_true", help="cross-check published sample QFQ against a forward HFQ walk")
    args = parser.parse_args()
    if args.hfq_witness:
        hfq_witness()
    elif args.canary:
        symbols, _, _ = inputs()
        print(json.dumps(canaries(symbols, calendar()), ensure_ascii=False))
    else:
        compile_base()


if __name__ == "__main__":
    main()
