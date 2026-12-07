"""Custody-only projection of signed sources to independently readable pure IS inputs."""

import csv
from datetime import date, datetime
import hashlib
import json
import os
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent
RUNS = ROOT.parent
ARCHIVE = Path.home() / "Desktop/待删除文件夹"
POOL_RUN = RUNS / "V4_POOL_20Y_PROP_QFQ_20261207"
W2 = ARCHIVE / "V4_W2_R10_FINAL_INTEGRATION_20261207"
B1 = ARCHIVE / "B1_60_FINAL_20261207/evidence"
QSTART = date(2006, 1, 4)
FIRST = date(2008, 1, 2)
LAST = date(2021, 12, 31)
DEV_ROWS = 3890
WARMUP = 483
SAFETY = {"RESEARCH_ONLY": True, "FIT": 0, "orders_sent": False, "production_allowed": False,
          "buy_gate_updated": False, "8873_18874_access": 0, "pit_certified": False}
PRICE_COLUMNS = ("trade_date", "ts_code", "open", "high", "low", "close", "volume", "amount",
                 "raw_open", "raw_high", "raw_low", "raw_close", "qfq_relative_factor")
PFT_COLUMNS = ("trade_date", "ts_code", "raw_score", "rank_in_pool", "top5_flag", "market_regime",
               "stock_guard_pass", "has_model_score", "target_position_weight")
B1_COLUMNS = ("signal_date", "raw_regime", "confirmed_regime", "entry_codes")
SIGNED = {
    POOL_RUN / "PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet":
        "31320677beb5bf2de8925d57f03318d1f0218a3727680f860f13dc849f0dc868",
    POOL_RUN / "PK20Y_PROP_QFQ_COMMON_POOL_2006_2026.parquet":
        "0b90b21cfde5ffb065dd8110a997172f633e779ee83ed7ef82431e9282696c72",
    POOL_RUN / "TC20Y_PROP_QFQ_DAILY_ROUTING.csv":
        "cf2b0308da5cffbfebec349a7a0ea11090750db2bcd384bfa4898949b9ba6a12",
    W2 / "W2_R10_DEV_SOURCE_PINS.json":
        "b1300c6c5e10453bc13269312a4ad53389f5155787f2a689f15dd606300e0187",
    B1 / "LOCKED_DEV_SIGNALS.parquet":
        "45620171cad44bc14f29e9cb24016a20427eef91e868a988dc36cba6f181ae0d",
}


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verified(path, expected):
    if path.is_symlink() or sha(path) != expected:
        raise ValueError(f"INPUT_SHA_CHANGED {path}")
    return path


def canonical_identity(path):
    meta = path.stat()
    return (meta.st_dev, meta.st_ino, meta.st_size, meta.st_mtime_ns, meta.st_ctime_ns)


def read_archived_physical_reader():
    # Reuse the exact audited byte allowlist without importing the strategy runner.
    path = W2 / "w2_inputs.py"
    policy_path = W2 / "W2_R10_POLICY_LOCK.json"
    policy = json.loads(policy_path.read_bytes())
    verified(path, policy["code_sha256"]["w2_inputs.py"])
    import ast
    import io
    import struct

    src = ast.parse(path.read_bytes())
    unit, = (node for node in src.body if isinstance(node, ast.ClassDef) and node.name == "PhysicalParquet")
    ns = {"io": io, "struct": struct, "os": os, "Path": Path}
    exec(compile(ast.Module(body=[unit], type_ignores=[]), str(path), "exec"), ns)
    return ns["PhysicalParquet"], {"path": str(path), "sha256": sha(path),
                                   "policy": str(policy_path), "policy_sha256": sha(policy_path)}


def daily(value):
    if isinstance(value, str):
        return date.fromisoformat(value)
    if isinstance(value, datetime):
        if value.hour or value.minute or value.second or value.microsecond:
            raise ValueError("INTRADAY_VALUE_IN_DAY_DATE_COLUMN")
        return value.date()
    if not isinstance(value, date):
        raise ValueError("UNSUPPORTED_DAILY_DATE_TYPE")
    return value


def within_day_group(parquet, i, date_column, begin, stop):
    group = parquet.metadata.row_group(i)
    date_index = parquet.schema_arrow.names.index(date_column)
    stats = group.column(date_index).statistics
    if stats is None or not stats.has_min_max or stats.null_count:
        raise ValueError(f"DATE_STATISTICS_MISSING row_group={i}")
    lo, hi = daily(stats.min), daily(stats.max)
    if hi < begin or lo > stop:
        return None
    if lo < begin or hi > stop:
        raise ValueError(f"DATE_ROW_GROUP_REACHES_BEYOND_CUSTODY row_group={i} bounds={lo}..{hi}")
    return lo, hi


def parquet_projection(src, output, pin, begin, stop, columns, audit_reader, *, date_column="trade_date"):
    original_identity = canonical_identity(src)
    verified(src, pin)
    with audit_reader(src) as physical:
        parquet = pq.ParquetFile(physical, pre_buffer=False)
        schema = pa.schema([parquet.schema_arrow.field(k) for k in columns],
                           metadata=parquet.schema_arrow.metadata)
        eligible = []
        for group_id in range(parquet.num_row_groups):
            coverage = within_day_group(parquet, group_id, date_column, begin, stop)
            if coverage:
                eligible.append((group_id, coverage))
        if not eligible:
            raise ValueError(f"EMPTY_PHYSICAL_PROJECTION {src.name}")
        selected_indices = [parquet.schema_arrow.names.index(k) for k in columns]
        allowed = []
        for i, _ in eligible:
            group = parquet.metadata.row_group(i)
            for j in selected_indices:
                col = group.column(j)
                offset = min(x for x in (col.data_page_offset, col.dictionary_page_offset) if x is not None and x >= 4)
                end = offset + col.total_compressed_size
                if end > physical.footer_start:
                    raise ValueError("COLUMN_CHUNK_OVERLAPS_INPUT_METADATA")
                allowed.append((offset, end))
        physical.admit(allowed)
        chunks = []
        total = 0
        with output.open("xb") as stream, pq.ParquetWriter(stream, schema, compression="zstd") as writer:
            for i, (lo, hi) in eligible:
                view = parquet.read_row_group(i, columns=list(columns), use_threads=False)
                summary = pc.min_max(view[date_column]).as_py()
                obtained = daily(summary["min"]), daily(summary["max"])
                if view[date_column].null_count or obtained != (lo, hi):
                    raise ValueError(f"DATE_PAYLOAD_METADATA_DISAGREE {src.name} row_group={i}")
                total += len(view)
                chunks.append((i, lo.isoformat(), hi.isoformat(), len(view)))
                writer.write_table(view)
        witness = {"source": str(src), "source_sha256": pin, "signed_full_byte_read": original_identity[2],
                   "projected_file": output.name, "output_sha256": sha(output),
                   "output_bytes": output.stat().st_size, "admitted_rows": total,
                   "decoded_row_groups": chunks, "projected_columns": list(columns),
                   "parquet_projection_disk_bytes_including_footer": physical.disk_bytes,
                   "source_footer_start": physical.footer_start,
                   "decoded_post_2021_rows": total if begin > LAST else 0}
    if original_identity != canonical_identity(src):
        raise ValueError(f"PARQUET_SOURCE_CHANGED_DURING_CUSTODY {src.name}")
    return witness


def route_projection(src, output, pin):
    original_identity = canonical_identity(src)
    verified(src, pin)
    seen = []
    records = []
    with src.open("rb", buffering=0) as stream:
        header = stream.readline()
        fieldnames = next(csv.reader([header.decode().rstrip("\r\n")]))
        at = [fieldnames.index(k) for k in ("trade_date", "market_regime", "breadth")]
        for _ in range(DEV_ROWS):
            line = stream.readline()
            if not line:
                raise ValueError("ROUTING_PREFIX_TOO_SHORT")
            values = next(csv.reader([line.decode().rstrip("\r\n")]))
            day, regime, breadth = (values[pos] for pos in at)
            when = date.fromisoformat(day)
            if not QSTART <= when <= LAST or regime not in {"R1", "R2", "R3", "R4", "R5"}:
                raise ValueError(f"UNPERMITTED_ROUTING_ROW {when}")
            if seen and when <= seen[-1]:
                raise ValueError("ROUTING_PREFIX_NOT_UNIQUE_SORTED")
            seen.append(when)
            records.append((day, regime, breadth))
        read_bytes = stream.tell()
    if (seen[0], seen[WARMUP], seen[-1]) != (QSTART, FIRST, LAST) or canonical_identity(src) != original_identity:
        raise ValueError("ROUTING_PREFIX_SCOPE_INVALID")
    with output.open("x", encoding="utf-8", newline="") as dst:
        writer = csv.writer(dst)
        writer.writerow(("trade_date", "market_regime", "breadth"))
        writer.writerows(records)
    return {"source": str(src), "source_sha256": pin, "signed_full_byte_read": original_identity[2],
            "projected_file": output.name, "output_sha256": sha(output), "output_bytes": output.stat().st_size,
            "admitted_rows": len(records), "routing_prefix_read_bytes_including_header": read_bytes,
            "warmup_rows": WARMUP, "decoded_post_2021_rows": 0}


def main():
    pure = ROOT / "pure_is"
    pending = ROOT / "pure_is.pending"
    if pure.exists() or pending.exists():
        raise ValueError("PURE_IS_ALREADY_EXISTS_OR_PREVIOUS_FAILURE_CHECKPOINT")
    pending.mkdir()
    reader, reader_pin = read_archived_physical_reader()
    base, pool, route, upstream, signals = SIGNED
    witnesses = [
        parquet_projection(base, pending / "IS_QUOTES.parquet", SIGNED[base], QSTART, LAST, PRICE_COLUMNS, reader),
        parquet_projection(pool, pending / "IS_COMMON_POOL.parquet", SIGNED[pool], QSTART, LAST,
                           ("trade_date", "ts_code"), reader),
        route_projection(route, pending / "IS_CALENDAR.csv", SIGNED[route]),
        parquet_projection(signals, pending / "IS_B160_SIGNALS.parquet", SIGNED[signals], FIRST, LAST,
                           B1_COLUMNS, reader, date_column="signal_date"),
    ]
    pins = json.loads(verified(upstream, SIGNED[upstream]).read_bytes())
    if (pins["cutoff"] != LAST.isoformat() or int(pins["routing_prefix_data_records"]) != DEV_ROWS
            or set(pins["pft_year_shards"]) != {str(y) for y in range(2008, 2022)}):
        raise ValueError("UPSTREAM_PROVEN_PURE_DEV_PINS_CHANGED")
    for year, ref in sorted(pins["pft_year_shards"].items()):
        y = int(year)
        path = Path(ref["path"])
        if path.stat().st_size != ref["bytes"]:
            raise ValueError(f"PFT_PHYSICAL_SCOPE_BYTES_CHANGED {year}")
        witnesses.append(parquet_projection(path, pending / f"IS_PFT_{year}.parquet", ref["sha256"],
                                            max(FIRST, date(y, 1, 1)), date(y, 12, 31),
                                            PFT_COLUMNS, reader))
    receipt = {"task": "V4-DIAG-TOP200-PORTRAIT-01", "stage": "STAGE0_CUSTODY_PROJECTION",
               "first_quote": QSTART.isoformat(), "first_signal": FIRST.isoformat(), "last": LAST.isoformat(),
               "sessions": DEV_ROWS, "warmup_sessions": WARMUP, "oos_economic_rows_decoded": 0,
               "safety": SAFETY, "reader": reader_pin, "source_pins_sha256": SIGNED[upstream],
               "source_boundaries": "Stage0 custody SHA reads mixed input bytes and projected metadata only. "
               "No future economic row was decoded. Stage1 uses only the physically pure outputs.",
               "outputs": witnesses}
    with (pending / "TOP200_STAGE0_PROJECTION_RECEIPT.json").open("x", encoding="utf-8") as stream:
        json.dump(receipt, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    pending.rename(pure)
    print(f"Stage0 pure IS projection files={len(witnesses)} bytes={sum(w['output_bytes'] for w in witnesses)}",
          flush=True)


if __name__ == "__main__":
    main()
