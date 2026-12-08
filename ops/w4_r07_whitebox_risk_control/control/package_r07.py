"""Combine IS and revealed diagnostic tables and verify the small R07 ZIP."""

import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from custody_r07 import IS, LOCK, OOS, ROOT, digest, load, write


DELIVERY = ROOT / "delivery"
REPORT = "W4_R07_FINAL_REPORT_20261208.md"
SCORE = "WB_RISK_CONTROL_SCORECARD_IS_OOS.csv"
ANNUAL = "ANNUAL_RETURNS_IS_OOS.csv"
UNIT = "UNIT_TESTS_AND_SMOKE_RECEIPT.json"
CLEANUP = "TEMP_CLEANUP_RECEIPT.json"
LEDGER = "TRIAL_LEDGER.json"
ENGINEERING = "ENGINEERING_ACCEPTANCE.json"
CHECKSUM = "CHECKSUMS_SHA256.json"
NAME = "V4_W4_R07_WHITEBOX_RISK_CONTROL_20261208.zip"
LIMIT = 8_500_000


def rows(path):
    with Path(path).open(encoding="utf-8", newline="") as f:
        table = csv.DictReader(f)
        fields, items = table.fieldnames, list(table)
    if not fields or not items or len(set(fields)) != len(fields):
        raise ValueError(f"Empty data or repeated fields: {path}")
    if any(None in row or None in row.values() for row in items):
        raise ValueError(f"Invalid row width: {path}")
    return fields, items


def combine_table(name):
    all_fields, records, counts = [], [], {}
    for phase in (IS, OOS):
        fields, data = rows(phase / name)
        all_fields.extend(field for field in fields if field not in all_fields)
        records.extend(data)
        counts[phase.name] = len(data)
    stream = StringIO(newline="")
    csv_writer = csv.DictWriter(stream, all_fields, lineterminator="\n")
    csv_writer.writeheader()
    csv_writer.writerows(records)
    return stream.getvalue().encode("utf-8"), counts


def build():
    report = (DELIVERY / REPORT).read_text(encoding="utf-8")
    first_paragraph = report.split("\n\n", 2)[1]
    for expected in ("OWNER_AUTHORIZED_PROXY_RESEARCH", "pit_certified=false", "POST_REVEAL_EXPLORATION"):
        if expected not in first_paragraph:
            raise ValueError(f"Scope missing from report first paragraph: {expected}")
    lock = load(LOCK)
    if lock.get("FIT") != 0 or lock.get("IS_2022_plus_read_bytes") != 0:
        raise ValueError("FIT or IS zero-read acceptance missing")
    unit = load(DELIVERY / UNIT)
    if (unit.get("status") != "PASS" or unit["smoke_effective_denominator_rate"] < .80
            or unit["unit_tests"]["passed"] != unit["unit_tests"]["total"]):
        raise ValueError("Required unit and 10-day smoke proof missing")
    if load(DELIVERY / ENGINEERING).get("status") != "PASS":
        raise ValueError("Missing scoped six-point engineering acceptance")
    items = {REPORT: report.encode("utf-8"), LOCK.name: LOCK.read_bytes(), LEDGER: (IS / LEDGER).read_bytes()}
    for filename in (UNIT, CLEANUP, ENGINEERING):
        items[filename] = (DELIVERY / filename).read_bytes()
    row_counts = {}
    for filename in (SCORE, ANNUAL):
        items[filename], row_counts[filename] = combine_table(filename)
    checks = {name: {"bytes": len(body), "sha256": sha256(body).hexdigest()} for name, body in items.items()}
    checksum = {"members_excluding_checksum_manifest": checks, "phase_table_counts": row_counts}
    items[CHECKSUM] = (json.dumps(checksum, sort_keys=True, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    zipped = DELIVERY / NAME
    with ZipFile(zipped, "x", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(items.items()):
            entry = ZipInfo(name, date_time=(2026, 12, 8, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, data, compresslevel=9)
    if zipped.stat().st_size > LIMIT:
        raise ValueError("ZIP exceeds 8.5 MB cap")
    with ZipFile(zipped) as archive:
        if archive.testzip() is not None or set(archive.namelist()) != set(items):
            raise ValueError("ZIP CRC or manifest verification failed")
        for name, content in items.items():
            if archive.read(name) != content:
                raise ValueError(f"ZIP original member bytes differ: {name}")
    result = {"status": "PASS", "zip_path": str(zipped), "zip_bytes": zipped.stat().st_size,
              "zip_sha256": digest(zipped), "max_bytes": LIMIT, "members": len(items),
              "verified_original_member_bytes": True, **checksum}
    write(DELIVERY / "LOCAL_PACKAGE_RECEIPT.json", result)
    print(json.dumps({k: v for k, v in result.items() if k not in ("zip_path", "members_excluding_checksum_manifest")}))


if __name__ == "__main__":
    build()
