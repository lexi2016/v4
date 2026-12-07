"""Pinned inputs and physical Parquet projection from ACT-132, commit 505b61a616f0973b26ab3f3947ed356231436731."""
from collections import Counter
from contextlib import contextmanager
from datetime import date
import hashlib
import io
import json
import os
from pathlib import Path
import struct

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
STAGE0 = TASK / "controller/STAGE0_PASS_WITH_OWNER_ERRATUM.json"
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
    ROUTING: (None, "cf2b0308da5cffbfebec349a7a0ea11090750db2bcd384bfa4898949b9ba6a12"),
    DISPATCH: (10312, "1fb6c325042d39d451cc6beb73c98539b698b36826916b36910a1beaba13395b"),
}
KEY = ["trade_date", "ts_code"]
TRADE = ["open", "high", "low", "close", "volume"]
RAW = ["raw_open", "raw_high", "raw_low", "raw_close"]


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
        item["admitted_payload_byte_spans"] = locked.safe_spans
        item["excluded_payload_column_spans"] = len(denied)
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
        before = file_stat(path)
        try:
            for batch in pq.ParquetFile(path, pre_buffer=False).iter_batches(columns=columns, use_threads=False):
                yield batch.to_pandas(date_as_object=False)
        finally:
            if before != file_stat(path):
                raise RuntimeError(f"Input identity changed during Stage 2: {path.name}")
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


