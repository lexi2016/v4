"""Immutable inputs, output provenance and bounded research storage."""
import hashlib
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

pa.set_cpu_count(1)
pa.set_io_thread_count(1)
ROOT = Path(os.environ["HTFZ_RUN"])
ARCHIVE = ROOT / "archive"
PIT = ROOT / "pit_is"
END = "2021-12-31"
START = "2006-01-04"
if not __debug__:
    raise RuntimeError("assertions required")


def read(path):
    return json.loads(Path(path).read_bytes())


def plain(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(type(value))


def save(path, data):
    payload = json.dumps(data, default=plain, allow_nan=False, ensure_ascii=False, indent=2)
    with Path(path).open("x", encoding="utf-8") as stream:
        stream.write(payload + "\n")


def sha(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def record(path):
    path = Path(path)
    return dict(path=str(path), bytes=path.stat().st_size, sha256=sha(path))


def verified(spec):
    path = Path(spec["path"])
    if path.is_symlink() or record(path) != {k: spec[k] for k in ("path", "bytes", "sha256")}:
        raise ValueError(f"SHA mismatch {path.name}")
    return path


def table(name, frame, folder=ARCHIVE):
    path = folder / (name + ".parquet")
    with path.open("xb") as stream:
        pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), stream, compression="zstd")
    return record(path)


def dates_ok(dates):
    if not len(dates) or min(dates) < START or max(dates) > END:
        raise ValueError("outside IS")


def gate_required():
    gate = read(ROOT / "checks" / "gate.json")
    assert gate["status"] == "PASS" and gate["input_sha"] == sha(ROOT / "inputs.json")
    for name, digest in gate["kernel"].items():
        assert sha(Path(__file__).parent / name) == digest, name
    return gate


INPUT = read(ROOT / "inputs.json")

