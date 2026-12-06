"""Pinned inputs and physical Parquet projection for ACT-132."""
from collections import Counter
from contextlib import contextmanager
from datetime import date
import hashlib
import io
import json
import os
from pathlib import Path
import struct

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

TASK = Path(__file__).resolve().parent.parent
WORK = TASK / "writer"
OUTPUT = TASK / "output"
ORIGINAL = TASK.parent / "V4_POOL_20Y_PROP_QFQ_20261207"
ROOT = TASK.parents[2] / "v4_app"
BASE = ORIGINAL / "PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet"
POOL = ORIGINAL / "PK20Y_PROP_QFQ_COMMON_POOL_2006_2026.parquet"
V15 = ORIGINAL / "TC_ACT129_V15_PROP_QFQ_DAILY_SCORES_2006_2026.parquet"
WARM = ORIGINAL / "CHECKPOINT_PRE2006_WARMUP.parquet"
BREADTH = ORIGINAL / "PK20Y_PROP_QFQ_BREADTH.csv"
ROUTING = ORIGINAL / "TC20Y_PROP_QFQ_DAILY_ROUTING.csv"
INDUSTRY = ROOT / "artifacts/ACT088_V4_2_EVO_20261202.4R8nrr60/go/dot_v580_binding.json"
STAGE0 = TASK / "controller/STAGE0_INPUT_INTEGRITY_RECEIPT.json"
DISPATCH = TASK / "controller/dispatch.md"
CUTOFF = date(2021, 12, 31)
END = date(2026, 12, 4)
START = date(2006, 1, 4)
PINS = {
    BASE: (707972333, "31320677beb5bf2de8925d57f03318d1f0218a3727680f860f13dc849f0dc868"),
    POOL: (10734219, "0b90b21cfde5ffb065dd8110a997172f633e779ee83ed7ef82431e9282696c72"),
    V15: (104047598, "09406d83435fae4f625ef77fd7a2d69aaa7e1d94b345f35335c98a0722325af3"),
    WARM: (3085114, "c251483e0fb6c42ffea5fdff44e75c3f8564de3708ed656d66b2d13dad5e807e"),
    BREADTH: (127798, "5f27b2bdca6177e16e7e95f7c9ab430327cbb7c12749f1f43d1f2bcd8f183cf2"),
    INDUSTRY: (1611010, "bfba6cddd5e15c4c0cd937750d0ed9988ea09a271fb188beb3175ac1e68cf4a5"),
    STAGE0: (None, "8a8a81df80fc7429dfe7652b1a2677b8106fe61b32ab35d08bc296bbc83a0a1b"),
}
KEY = ["trade_date", "ts_code"]
TRADE = ["open", "high", "low", "close", "volume", "amount"]
RAW = ["raw_open", "raw_high", "raw_low", "raw_close"]
ENGINE_BASELINE = "4d375230bdfe91b96c749fd26c7eca7e4142a68a"
V15_MODEL = "36ad8aaf096b90dd49cebbd82ea37616c0a5f0a8"


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def file_stat(path):
    st = path.stat()
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


def check_pin(path):
    size, sha = PINS[path]
    if (size is not None and size != path.stat().st_size) or digest(path) != sha:
        raise RuntimeError(f"Input changed: {path.name}")


def save_json(path, obj):
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as target:
        json.dump(obj, target, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        target.write("\n")
    temp.replace(path)


class LockedPayload(io.RawIOBase):
    """No Arrow-requested read can cross the verified per-column spans."""
    def __init__(self, fd, size, safe_spans):
        self.fd = fd
        self.size = size
        self.pos = 0
        self.safe_spans = safe_spans
        self.requests = Counter()
        self.violations = 0

    def seekable(self):
        return True

    def readable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=os.SEEK_SET):
        anchor = {os.SEEK_SET: 0, os.SEEK_CUR: self.pos, os.SEEK_END: self.size}[whence]
        self.pos = anchor + offset
        if not 0 <= self.pos <= self.size:
            raise ValueError("Unsafe Parquet seek")
        return self.pos

    def read(self, size=-1):
        start, end = self.pos, self.pos + size
        if size < 0 or (size and not any(lo <= start <= end <= hi for lo, hi in self.safe_spans)):
            self.violations += 1
            raise RuntimeError(f"Parquet payload read outside admitted spans: [{start},{end})")
        payload = os.pread(self.fd, size, start)
        if len(payload) != size:
            raise IOError("Incomplete bounded Parquet read")
        self.pos = end
        self.requests[(start, end)] += 1
        return payload


def column_span(column, footer_start):
    first = min(offset for offset in (column.dictionary_page_offset, column.data_page_offset)
                if offset is not None and offset > 0)
    last = first + column.total_compressed_size
    if column.file_path or not 4 <= first < last <= footer_start:
        raise RuntimeError("Parquet column chunk leaves its pinned payload")
    return first, last


def coalesce(spans):
    merged = []
    for lo, hi in sorted(spans):
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    return merged


@contextmanager
def dev_reader(path, columns, proof, latest=None):
    before = file_stat(path)
    if before[2] != PINS[path][0]:
        raise RuntimeError(f"Input length changed: {path.name}")
    with path.open("rb", buffering=0) as source:
        fd = source.fileno()
        size = before[2]
        trailer = os.pread(fd, 8, size - 8)
        if len(trailer) != 8 or trailer[4:] != b"PAR1":
            raise RuntimeError("Invalid Parquet trailer")
        start = size - 8 - struct.unpack("<I", trailer[:4])[0]
        if start < 4:
            raise RuntimeError("Invalid Parquet footer span")
        footer = os.pread(fd, size - 8 - start, start)
        if len(footer) != size - 8 - start:
            raise IOError("Incomplete footer")
        metadata = pq.read_metadata(pa.BufferReader(b"PAR1" + footer + trailer))
        allowed, denied, spans, stats = [], [], [(0, 4)], []
        for index in range(metadata.num_row_groups):
            group = metadata.row_group(index)
            bounds = group.column(0).statistics
            if group.column(0).path_in_schema != "trade_date" or not bounds or not bounds.has_min_max:
                raise RuntimeError("Row group has no authoritative date bounds")
            if bounds.min <= CUTOFF < bounds.max:
                raise RuntimeError("Row group straddles Stage 1 cutoff")
            chunks = {
                col.path_in_schema: column_span(col, start)
                for col in (group.column(n) for n in range(group.num_columns))
            }
            if bounds.max <= CUTOFF and (latest is None or bounds.min <= latest):
                allowed.append(index)
                spans.extend(chunks[name] for name in columns)
                stats.append({"index": index, "min": bounds.min.isoformat(),
                              "max": bounds.max.isoformat(), "rows": group.num_rows})
            else:
                denied.extend(chunks.values())
        if not allowed:
            raise RuntimeError("No bounded Stage 1 row groups")
        for lo, hi in spans:
            if any(lo < end and hi > begin for begin, end in denied):
                raise RuntimeError("Admitted and denied Parquet column bytes overlap")

        locked = LockedPayload(fd, size, coalesce(spans))
        mtimes = {"before": before}
        item = proof[path.name] = {"metadata_footer": [start, size], "allowed_groups": stats,
                                    "denied_groups": metadata.num_row_groups - len(allowed),
                                    "decoded_rows": 0, "post_2021_rows_read": 0, "file_identity": mtimes}
        try:
            with pa.PythonFile(locked, mode="r") as stream:
                parquet = pq.ParquetFile(stream, metadata=metadata, pre_buffer=False, buffer_size=0)
                yield parquet, allowed, item
        finally:
            mtimes["after"] = file_stat(path)
            item["payload_reads"] = [[lo, hi, count] for (lo, hi), count in sorted(locked.requests.items())]
            item["payload_bytes_read"] = sum((hi-lo)*n for (lo, hi), n in locked.requests.items())
            item["payload_read_blocked_violations"] = locked.violations
            if before != mtimes["after"]:
                raise RuntimeError(f"Input identity changed during Stage 1: {path.name}")


def projected(path, columns, phase, proof, latest=None):
    if phase == "stage2":
        for batch in pq.ParquetFile(path, pre_buffer=False).iter_batches(columns=columns, use_threads=False):
            yield batch.to_pandas(date_as_object=False)
        return
    with dev_reader(path, columns, proof, latest) as (parquet, groups, item):
        for batch in parquet.iter_batches(row_groups=groups, columns=columns, use_threads=False):
            frame = batch.to_pandas(date_as_object=False)
            dates = frame["trade_date"]
            item["decoded_rows"] += len(frame)
            item["decoded_min"] = min(item.get("decoded_min", "9999"), dates.min().date().isoformat())
            item["decoded_max"] = max(item.get("decoded_max", ""), dates.max().date().isoformat())
            item["post_2021_rows_read"] += int(dates.gt(pd.Timestamp(CUTOFF)).sum())
            if item["post_2021_rows_read"]:
                raise RuntimeError("Post-2021 decoded rows detected")
            yield frame
            if latest is not None and dates.max() > pd.Timestamp(latest):
                break


def check_control():
    check_pin(STAGE0)
    preflight = json.loads(STAGE0.read_bytes())
    for path in (BASE, POOL, V15):
        assert preflight["input_files"][path.name] == dict(zip(("bytes", "sha256"), PINS[path], strict=True))


def industry_map():
    check_pin(INDUSTRY)
    pinned = json.loads(INDUSTRY.read_bytes())
    columns = pinned["columns"]
    code, l1, market = map(columns.index, ("symbol", "l1", "market"))
    if pinned["task"] != "V5-80-T1" or len(pinned["rows"]) != 5579:
        raise RuntimeError("Dot V5-80 authority changed")
    result = {}
    for row in pinned["rows"]:
        raw = row[code]
        if "." not in raw:
            market_code = {"SH": "SH", "SZ": "SZ", "BJ": "BJ"}.get(row[market])
            if market_code is None:
                raise RuntimeError(f"Unrecognized market key in industry snapshot: {row[market]!r}")
            raw = f"{raw}.{market_code}"
        if raw in result:
            raise RuntimeError(f"Duplicate industry binding: {raw}")
        result[raw] = row[l1] or "UNKNOWN_IND"
    return result


def load_arrays(phase, proof):
    latest = date(2006, 2, 16) if phase == "canary" else None
    quote_columns = [*KEY, *TRADE, *RAW] if phase != "stage1" else [*KEY, *TRADE]
    pool = pd.concat(projected(POOL, KEY, phase, proof, latest), ignore_index=True)
    warm = pd.concat(projected(WARM, [*KEY, *TRADE], phase, proof), ignore_index=True)
    check_pin(WARM)
    if latest:
        pool = pool.loc[pool.trade_date.le(pd.Timestamp(latest))].reset_index(drop=True)
    if pool.empty or pool.duplicated(KEY).any() or not pool.trade_date.is_monotonic_increasing:
        raise RuntimeError("Exact pool keys are missing, duplicate or out of chronological order")
    axis = pd.DatetimeIndex(np.union1d(warm.trade_date.to_numpy(), pool.trade_date.to_numpy()))
    sessions = pd.DatetimeIndex(pool.trade_date.unique())
    codes = pd.Index(sorted(pool.ts_code.unique()))
    cube = np.full((len(axis), len(codes), len(TRADE)), np.nan, dtype=np.float64)
    one_price = None if phase == "stage1" else np.zeros(cube.shape[:2], dtype=bool)

    def ingest(frame, primary):
        if latest:
            frame = frame.loc[frame.trade_date.le(pd.Timestamp(latest))]
        dates = axis.get_indexer(frame.trade_date)
        symbols = codes.get_indexer(frame.ts_code)
        if (dates < 0).any():
            raise RuntimeError("Quote date outside exact bounded axis")
        keep = symbols >= 0
        i, j = dates[keep], symbols[keep]
        if np.isfinite(cube[i, j, 0]).any() or len(np.unique(i * len(codes) + j)) != len(i):
            raise RuntimeError("Duplicate quote data key")
        cube[i, j] = frame.loc[keep, TRADE].to_numpy()
        if primary and one_price is not None:
            raw = frame.loc[keep, RAW].to_numpy()
            one_price[i, j] = (raw == raw[:, :1]).all(axis=1)

    ingest(warm, False)
    for frame in projected(BASE, quote_columns, phase, proof, latest):
        ingest(frame, True)
    date_ord = axis.get_indexer(pool.trade_date)
    code_ord = codes.get_indexer(pool.ts_code)
    if not np.isfinite(cube[date_ord, code_ord, 0]).all():
        raise RuntimeError("Missing bounded quote for common-pool key")
    if sessions[0].date() != START or (phase == "stage2" and (len(sessions), sessions[-1].date()) != (5082, END)):
        raise RuntimeError("Pool date endpoints do not agree with dispatch")
    if phase == "stage1" and sessions[-1].date() != CUTOFF:
        raise RuntimeError("Stage 1 failed to span the entire allowed range")
    return axis, sessions, codes, cube, one_price, date_ord, code_ord
