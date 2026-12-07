"""Assemble and verify the bounded Drive ZIP from completed local results."""

from collections import OrderedDict
import csv
from datetime import datetime
import gzip
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from bind_is_incumbents import ROOT, digest, identify, load, write


IS = ROOT / "is/full"
OOS = ROOT / "oos/full"
DELIVERY = ROOT / "delivery"
LIMIT = 8_500_000
PACKAGE = "V4_W4_TOP200_WHITEBOX_RSI_LOOP_01_20261208.zip"
SAMPLE = "TOP200_RECENT_2025_2026_SAMPLES.csv.gz"
REPORT = "W4_RSI_LOOP_FINAL_REPORT_20261208.md"
LOCK = "W4_RSI_LOOP_FINAL_LOCK.json"
RECEIPT = "UNIT_TESTS_AND_SMOKE_RECEIPT.json"
TEMP = "TEMP_CLEANUP_RECEIPT.json"
CHECKSUMS = "CHECKSUMS_SHA256.json"
TABLES = {
    "BASELINE_WHITEBOX_AUTOPSY.csv": "BASELINE_WHITEBOX_AUTOPSY_IS_OOS.csv",
    "TOP200_MULTIDIM_PORTRAIT.csv": "TOP200_MULTIDIM_PORTRAIT_IS_OOS.csv",
    "RSI_SCORECARD.csv": "RSI_3ROUND_SCORECARD_IS_OOS.csv",
    "ANNUAL_RETURNS.csv": "ANNUAL_RETURNS_IS_OOS.csv",
    "TOP200_INDUSTRY_DIAGNOSTICS.csv": "TOP200_INDUSTRY_DIAGNOSTICS_IS_OOS.csv",
}


def joined_table(name):
    all_rows = []
    header = []
    for root in (IS, OOS):
        with (root / name).open(newline="", encoding="utf-8") as f:
            rows = csv.DictReader(f)
            if not rows.fieldnames or "split" not in rows.fieldnames:
                raise ValueError(f"Missing split field: {name}")
            header.extend(field for field in rows.fieldnames if field not in header)
            for row in rows:
                if None in row or None in row.values():
                    raise ValueError(f"Malformed CSV row: {name}")
                all_rows.append(row)
    return csv_bytes([header] + [[row.get(field, "") for field in header] for row in all_rows])


def csv_bytes(rows):
    stream = StringIO(newline="")
    csv.writer(stream, lineterminator="\n").writerows(rows)
    return stream.getvalue().encode("utf-8")


def sample_by_date(path):
    with gzip.open(path, "rt", newline="", encoding="utf-8") as stream:
        rows = csv.reader(stream)
        header = next(rows)
        date_index = header.index("trade_date")
        date_rows = {}
        for row in rows:
            if len(row) != len(header):
                raise ValueError("Malformed recent sample row")
            day = row[date_index]
            if not "2025-01-01" <= day <= "2026-12-04":
                raise ValueError("Sample outside requested period")
            date_rows.setdefault(day, []).append(row)
    if not date_rows:
        raise ValueError("Missing recent sample rows")
    return header, OrderedDict(sorted(date_rows.items()))


def sample_subset(header, grouped, sessions):
    dates = list(grouped)[-sessions:]
    rows = [header]
    rows.extend(row for day in dates for row in grouped[day])
    encoded = gzip.compress(csv_bytes(rows), compresslevel=9, mtime=0)
    return encoded, {"rows": len(rows) - 1, "sessions": sessions, "first_date": dates[0], "last_date": dates[-1]}


def serialize(obj):
    return (json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def zip_bytes(payload, source_layout):
    from io import BytesIO

    staging = BytesIO()
    checksum = {name: {"bytes": len(content), "sha256": sha256(content).hexdigest()}
                for name, content in payload.items()}
    payload = {**payload, CHECKSUMS: serialize({"members": checksum, "sample_scope": source_layout})}
    with ZipFile(staging, "w", compression=ZIP_DEFLATED, compresslevel=9, strict_timestamps=True) as archive:
        for name, content in sorted(payload.items()):
            info = ZipInfo(name, date_time=(2026, 12, 8, 0, 0, 0))
            info.compress_type = ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, content, compresslevel=9)
    return staging.getvalue(), checksum


def build():
    completed_is = load(IS / "RSI_FINDINGS.json")
    completed_oos = load(OOS / "RSI_FINDINGS.json")
    if not completed_is or not completed_oos:
        raise ValueError("Incomplete round findings")
    if not (ROOT / "oos/OOS_ANALYSIS_ATTEMPT_USED.json").is_file():
        raise ValueError("Missing single-pass OOS witness")
    lock_bytes = (IS / LOCK).read_bytes()
    (DELIVERY / LOCK).write_bytes(lock_bytes)
    scope_note = (DELIVERY / REPORT).read_bytes()
    if b"OWNER_AUTHORIZED_PROXY_RESEARCH" not in scope_note.split(b"\n\n", 2)[1] or b"pit_certified=false" not in scope_note:
        raise ValueError("Missing first-paragraph owner-authorized proxy disclosure")
    payload = {name: (DELIVERY / name).read_bytes() for name in (REPORT, LOCK, RECEIPT, TEMP)}
    for source, target in TABLES.items():
        if (IS / source).exists() and (OOS / source).exists():
            payload[target] = joined_table(source)
    required_tables = {TABLES[key] for key in ("BASELINE_WHITEBOX_AUTOPSY.csv", "TOP200_MULTIDIM_PORTRAIT.csv", "RSI_SCORECARD.csv")}
    if not required_tables <= payload.keys():
        raise ValueError("Missing mandatory IS/OOS table")

    header, grouped = sample_by_date(OOS / SAMPLE)
    full_session_count = len(grouped)
    low, high = 1, full_session_count
    selected = None
    while low <= high:
        mid = (low + high) // 2
        sample, scope = sample_subset(header, grouped, mid)
        scope["available_sessions"] = full_session_count
        scope["available_rows"] = sum(map(len, grouped.values()))
        scope["partition_rule"] = "Latest whole trading dates, no stock removal within a selected date"
        blob, checksums = zip_bytes({**payload, SAMPLE: sample}, scope)
        if len(blob) <= LIMIT:
            selected = (blob, checksums, scope)
            low = mid + 1
        else:
            high = mid - 1
    if selected is None:
        raise ValueError("ZIP cannot fit even one whole trading date under 8.5 MB")
    blob, checksums, scope = selected
    target = DELIVERY / PACKAGE
    with target.open("xb") as out:
        out.write(blob)
    with ZipFile(target) as archive:
        assert archive.testzip() is None
        assert set(archive.namelist()) == set(checksums) | {CHECKSUMS}
        for name, expected in checksums.items():
            content = archive.read(name)
            assert len(content) == expected["bytes"] and sha256(content).hexdigest() == expected["sha256"]
        assert archive.read(LOCK) == lock_bytes
    assert target.stat().st_size <= LIMIT
    receipt = {"status": "PASS", "zip": identify(target), "members": checksums,
               "sample_scope": scope, "testzip": "PASS", "max_bytes": LIMIT,
               "whole_date_partition_parity": True}
    write(DELIVERY / "LOCAL_PACKAGE_RECEIPT.json", receipt)
    print(json.dumps({"status": "PASS", "bytes": target.stat().st_size,
                      "sha256": digest(target), "members": len(checksums) + 1, "sample": scope}, ensure_ascii=False))


if __name__ == "__main__":
    build()
