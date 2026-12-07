"""Verified input identities and bounded Arrow projection.

The Stage 1 byte gate follows ACT-133 writer/prior_bounded.py (itself derived
from ACT-132). Only exact footer bytes and admitted column chunks are read.
"""
from bisect import bisect_right
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime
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
CONTROLLER = TASK / "controller"
STAGE0 = CONTROLLER / "STAGE0_MANDATORY_INPUTS_SHA256.json"
EXTERNAL = CONTROLLER / "STAGE0_EXTERNAL_INPUTS.json"
DISPATCH = CONTROLLER / "dispatch.md"
DISPATCH_SHA = "7491aa756eeedc07ff86f076ec75c8357810e40b6d8aec2f53b8b467bac41548"
STAGE0_SHA = "e6fba05fded66776ee51f33823fce313e9186e45493a429579ce926d81b0a966"
ORIGINAL = TASK.parent / "V4_POOL_20Y_PROP_QFQ_20261207"
CUTOFF = date(2021, 12, 31)
HOLDOUT_START = date(2022, 1, 4)
START = date(2006, 1, 4)
END = date(2026, 12, 4)
PURGE = 10
PINS = {
    "base": ("PK20Y_PROP_QFQ_DAILY_BASE_2006_2026.parquet", 707972333,
             "31320677beb5bf2de8925d57f03318d1f0218a3727680f860f13dc849f0dc868"),
    "pool": ("PK20Y_PROP_QFQ_COMMON_POOL_2006_2026.parquet", 10734219,
             "0b90b21cfde5ffb065dd8110a997172f633e779ee83ed7ef82431e9282696c72"),
    "v15": ("TC_ACT129_V15_PROP_QFQ_DAILY_SCORES_2006_2026.parquet", 104047598,
            "09406d83435fae4f625ef77fd7a2d69aaa7e1d94b345f35335c98a0722325af3"),
}
KEY = ["trade_date", "ts_code"]
RAW = ["raw_open", "raw_high", "raw_low", "raw_close"]
QUOTES = ["open", "high", "low", "close", "volume", "amount", *RAW, "qfq_relative_factor"]


def digest(path):
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def file_identity(stat_obj):
    names = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns")
    return {name: getattr(stat_obj, name) for name in names}


def read_json(path):
    return json.loads(path.read_bytes())


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode()


def save_json(path, obj):
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("x", encoding="utf-8") as target:
        json.dump(obj, target, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
        target.write("\n")
    temp.replace(path)


def check_identity(item, stat_obj):
    if file_identity(stat_obj) != item["identity"] or stat_obj.st_size != item["bytes"]:
        raise RuntimeError(f"Pinned input identity changed: {item['path']}")


def sources(*, mandatory_only=False):
    if digest(DISPATCH) != DISPATCH_SHA or digest(STAGE0) != STAGE0_SHA:
        raise RuntimeError("Dispatch or mandatory Stage 0 receipt has changed")
    receipt = read_json(STAGE0)
    if receipt["status"] != "PASS" or receipt["dispatch_sha256"] != DISPATCH_SHA:
        raise RuntimeError("Stage 0 mandatory verification missing")
    by_path = {row["path"]: row for row in receipt["files"]}
    result = {}
    for role, (name, size, sha) in PINS.items():
        path = ORIGINAL / name
        item = by_path[str(path)]
        if (item["bytes"], item["sha256"], item["expected_sha256"]) != (size, sha, sha):
            raise RuntimeError(f"Mandatory Stage 0 {role} hash receipt did not pass")
        check_identity(item, path.stat())
        result[role] = {"status": "ADMITTED", **item}
    if mandatory_only:
        return {**result, "warm": {"status": "NOT_ADMITTED_FOR_PREFLIGHT"}}
    external = read_json(EXTERNAL) if EXTERNAL.exists() else {}
    for role in ("regime", "b1", "old28", "index", "warm"):
        item = external.get("sources", {}).get(role, {"status": "MISSING_STAGE0_RECEIPT"})
        if item["status"] == "ADMITTED":
            files = item.get("files", [item])
            if not files:
                raise RuntimeError(f"Empty admitted source bundle for {role}")
            for file in files:
                validate_external_pin(file, role)
        result[role] = item
    return result


def validate_external_pin(item, role):
    path = Path(item["path"])
    if path.suffix != ".parquet" or not path.is_absolute():
        raise RuntimeError(f"Stage 1 input {role} requires an absolute Parquet path")
    check_identity(item, path.stat())
    sha = item["sha256"]
    if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
        raise RuntimeError(f"Invalid external Stage 0 SHA for {role}")


def project_source(role, item, columns, stage, evidence):
    files = item.get("files")
    if files is None:
        yield from projected(role, item, columns, stage, evidence)
        return
    years = [int(file["year"]) for file in files]
    if years != sorted(set(years)):
        raise RuntimeError(f"Invalid sorted unique annual shards for {role}")
    bundle = evidence[role] = {"annual_shards": {}, "unopened_future_years": [], "decoded_rows": 0,
                               "post_2021_rows_read": 0}
    for file, year in zip(files, years, strict=True):
        if stage == 1 and year > CUTOFF.year:
            bundle["unopened_future_years"].append(year)
            continue
        shard = {**file, "status": "ADMITTED"}
        for frame in projected(str(year), shard, columns, stage, bundle["annual_shards"]):
            if not frame.trade_date.dt.year.eq(year).all():
                raise RuntimeError(f"Shard label conflicts with bounded dates in {role} {year}")
            yield frame
    for year_proof in bundle["annual_shards"].values():
        bundle["decoded_rows"] += year_proof["decoded_rows"]
        bundle["post_2021_rows_read"] += year_proof["post_2021_rows_read"]


class LockedPayload(io.RawIOBase):
    """Arrow-readable file that refuses any payload read outside the allowlist."""

    def __init__(self, fd, size, spans):
        self.fd = fd
        self.size = size
        self.pos = 0
        self.spans = coalesce(spans)
        self.starts = [lo for lo, _ in self.spans]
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
        position = anchor + offset
        if not 0 <= position <= self.size:
            raise ValueError("Unsafe Parquet seek")
        self.pos = position
        return self.pos

    def read(self, size=-1):
        if size == 0:
            return b""
        start, end = self.pos, self.pos + size
        index = bisect_right(self.starts, start) - 1
        if size < 0 or index < 0 or end > self.spans[index][1]:
            self.violations += 1
            raise RuntimeError(f"Parquet payload read outside admitted spans: [{start},{end})")
        payload = os.pread(self.fd, size, start)
        if len(payload) != size:
            raise IOError("Incomplete bounded Parquet read")
        self.pos = end
        self.requests[(start, end)] += 1
        return payload


def coalesce(spans):
    merged = []
    for lo, hi in sorted(spans):
        if merged and lo <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], hi)
        else:
            merged.append([lo, hi])
    return merged


def column_span(column, footer_start):
    first = min(offset for offset in (column.dictionary_page_offset, column.data_page_offset)
                if offset is not None and offset > 0)
    last = first + column.total_compressed_size
    if column.file_path or not 4 <= first < last <= footer_start:
        raise RuntimeError("Parquet column chunk leaves its pinned payload")
    return first, last


def date_bound(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        return date.fromisoformat(value)
    raise RuntimeError(f"No authoritative date bound of type {type(value).__name__}")


def footer_only(fd, size):
    trailer = os.pread(fd, 8, size - 8)
    if len(trailer) != 8 or trailer[4:] != b"PAR1":
        raise RuntimeError("Invalid Parquet trailer")
    start = size - 8 - struct.unpack("<I", trailer[:4])[0]
    if start < 4:
        raise RuntimeError("Invalid Parquet footer span")
    footer = os.pread(fd, size - 8 - start, start)
    if len(footer) != size - 8 - start:
        raise IOError("Incomplete footer")
    return pq.read_metadata(pa.BufferReader(b"PAR1" + footer + trailer)), start


@contextmanager
def dev_reader(fd, item, names, date_column, proof):
    size = item["bytes"]
    metadata, start = footer_only(fd, size)
    spans, excluded, allowed = [(0, 4)], [], []
    physical_groups = []
    for index in range(metadata.num_row_groups):
        group = metadata.row_group(index)
        columns = {col.path_in_schema: col for col in map(group.column, range(group.num_columns))}
        bounds = columns[date_column].statistics
        if not bounds or not bounds.has_min_max or bounds.null_count != 0:
            raise RuntimeError(f"Row group {index} has no authoritative non-null date bounds")
        lo, hi = date_bound(bounds.min), date_bound(bounds.max)
        chunks = {name: column_span(column, start) for name, column in columns.items()}
        if lo <= CUTOFF < hi:
            raise RuntimeError(f"Row group {index} straddles Stage 1 cutoff")
        if hi <= CUTOFF:
            allowed.append(index)
            spans.extend(chunks[name] for name in names)
            excluded.extend(chunk for name, chunk in chunks.items() if name not in names)
            physical_groups.append({"index": index, "min": lo.isoformat(),
                                    "max": hi.isoformat(), "rows": group.num_rows})
        else:
            excluded.extend(chunks.values())
    if not allowed:
        raise RuntimeError("No bounded Stage 1 row groups")
    locked = LockedPayload(fd, size, spans)
    for begin, end in excluded:
        previous = bisect_right(locked.starts, end - 1) - 1
        if previous >= 0 and begin < locked.spans[previous][1]:
            raise RuntimeError("Admitted and excluded Parquet column bytes overlap")
    proof.update({"footer": [start, size], "allowed_groups": physical_groups,
                  "future_groups_not_decoded": metadata.num_row_groups - len(allowed),
                  "admitted_payload_byte_spans": locked.spans})
    try:
        with pa.PythonFile(locked, mode="r") as stream:
            pfile = pq.ParquetFile(stream, metadata=metadata, pre_buffer=False, buffer_size=0)
            yield pfile, allowed
    finally:
        proof.update({"payload_reads": [[lo, hi, n] for (lo, hi), n in sorted(locked.requests.items())],
                      "payload_bytes_read": sum((hi-lo)*n for (lo, hi), n in locked.requests.items()),
                      "payload_read_blocked_violations": locked.violations})


def projected(role, item, columns, stage, evidence):
    """An input projection maps canonical column names to frozen physical names."""
    if stage not in (1, 2) or item["status"] != "ADMITTED":
        raise RuntimeError("Attempted an unauthorized projection")
    columns = {name: name for name in columns} if not isinstance(columns, dict) else columns
    names = list(columns.values())
    if "trade_date" not in columns or len(set(names)) != len(names):
        raise RuntimeError("Require a single authoritative date key and unique projection columns")
    date_column = columns["trade_date"]
    path = Path(item["path"])
    proof = evidence[role] = {"columns": columns, "decoded_rows": 0, "post_2021_rows_read": 0,
                              "identity": item["identity"], "sha256": item["sha256"]}
    with path.open("rb", buffering=0) as source:
        fd = source.fileno()
        check_identity(item, os.fstat(fd))
        if stage == 1:
            reader = dev_reader(fd, item, names, date_column, proof)
        else:
            reader = full_reader(source)
        try:
            with reader as (pfile, groups):
                batches = pfile.iter_batches(row_groups=groups, columns=names, use_threads=False)
                for batch in batches:
                    frame = batch.to_pandas(date_as_object=False)
                    frame.rename(columns={old: new for new, old in columns.items()}, inplace=True)
                    dates = pd.to_datetime(frame.trade_date, errors="raise")
                    if dates.isna().any() or (dates != dates.dt.normalize()).any():
                        raise RuntimeError(f"Null or nonnormalized dates in {role}")
                    frame["trade_date"] = dates
                    proof["decoded_rows"] += len(frame)
                    if not frame.empty:
                        proof["decoded_min"] = min(proof.get("decoded_min", "9999"), dates.min().date().isoformat())
                        proof["decoded_max"] = max(proof.get("decoded_max", ""), dates.max().date().isoformat())
                    proof["post_2021_rows_read"] += int(dates.gt(pd.Timestamp(CUTOFF)).sum())
                    if stage == 1 and proof["post_2021_rows_read"]:
                        raise RuntimeError(f"Post-2021 rows decoded in {role}")
                    yield frame
        finally:
            check_identity(item, os.fstat(fd))
            check_identity(item, path.stat())


@contextmanager
def full_reader(source):
    yield pq.ParquetFile(source, pre_buffer=False, buffer_size=0), None
