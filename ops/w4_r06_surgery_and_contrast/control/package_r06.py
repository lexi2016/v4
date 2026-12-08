"""Validate phase receipts and assemble the locally verified R06 Drive bundle."""

import csv
from hashlib import sha256
from io import StringIO
import json
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from phase_inputs import LOCK, ROOT, digest, load, write


NAME = "V4_W4_R06_SURGERY_AND_CONTRAST_20261208.zip"
REPORT = "W4_R06_FINAL_REPORT_20261208.md"
UNIT = "UNIT_TESTS_AND_SMOKE_RECEIPT.json"
CLEANUP = "TEMP_CLEANUP_RECEIPT.json"
CHECKSUM = "CHECKSUMS_SHA256.json"
LIMIT = 8_500_000
DELIVERY = ROOT / "delivery"
TABLES = (
    "SURGERY_SCORECARD_IS_OOS.csv", "SURGERY_ANNUAL_RETURNS_IS_OOS.csv",
    "TOP200_WIN_VS_FAIL_CONTRAST_IS_OOS.csv", "TOP200_INDUSTRY_RESONANCE_CONTRAST_IS_OOS.csv",
)


def resolve_table(phase, name):
    alternatives = [ROOT / phase / name, ROOT / phase / name.replace("_IS_OOS", "")]
    found = [item for item in alternatives if item.is_file()]
    if len(found) != 1:
        raise ValueError(f"Missing or ambiguous {phase} deliverable: {name}")
    return found[0]


def join_csv(name):
    fields, records, counts = [], [], {}
    for phase in ("is", "oos"):
        with resolve_table(phase, name).open(encoding="utf-8", newline="") as user_file:
            rows = csv.DictReader(user_file)
            if not rows.fieldnames or len(set(rows.fieldnames)) != len(rows.fieldnames):
                raise ValueError(f"Unknown or duplicate CSV columns: {phase} {name}")
            fields.extend(field for field in rows.fieldnames if field not in fields)
            parsed = list(rows)
            if not parsed or any(None in row or None in row.values() for row in parsed):
                raise ValueError(f"Missing or malformed CSV rows: {phase} {name}")
            records.extend(parsed)
            counts[phase] = len(parsed)
    stream = StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
    writer.writeheader()
    writer.writerows(records)
    return stream.getvalue().encode("utf-8"), counts


def validate_receipts():
    lock = load(LOCK)
    proof = load(ROOT / "is/IS_SANDBOX_WITNESS_EXECUTION.json")
    if lock.get("IS_2022_plus_read_bytes") != 0 or proof["IS_2022_plus_parquet_footer_bytes"] != 0:
        raise ValueError("Missing required zero-byte physical isolation")
    report = (DELIVERY / REPORT).read_text(encoding="utf-8")
    first_paragraph = report.split("\n\n", 2)[1]
    if "OWNER_AUTHORIZED_PROXY_RESEARCH" not in first_paragraph or "pit_certified=false" not in first_paragraph:
        raise ValueError("Report first paragraph omits proxy boundary")
    unit = load(DELIVERY / UNIT)
    if unit["status"] != "PASS" or unit["smoke_effective_denominator_rate"] < .8:
        raise ValueError("Unit and 10-day smoke receipt unavailable")
    return report.encode("utf-8")


def build():
    report = validate_receipts()
    files = {REPORT: report, LOCK.name: LOCK.read_bytes(), UNIT: (DELIVERY / UNIT).read_bytes(),
             CLEANUP: (DELIVERY / CLEANUP).read_bytes()}
    row_counts = {}
    for table in TABLES:
        files[table], row_counts[table] = join_csv(table)
    summary = {name: {"bytes": len(data), "sha256": sha256(data).hexdigest()} for name, data in files.items()}
    checksums = {"members_excluding_checksum_manifest": summary, "IS_OOS_table_rows": row_counts}
    files[CHECKSUM] = (json.dumps(checksums, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
    target = DELIVERY / NAME
    with ZipFile(target, "x", compression=ZIP_DEFLATED, compresslevel=9) as z:
        for name, content in sorted(files.items()):
            item = ZipInfo(name, date_time=(2026, 12, 8, 0, 0, 0))
            item.compress_type = ZIP_DEFLATED
            item.external_attr = 0o644 << 16
            z.writestr(item, content, compresslevel=9)
    if target.stat().st_size > LIMIT:
        raise ValueError("Drive package exceeds hard limit")
    with ZipFile(target) as z:
        if z.testzip() is not None or set(z.namelist()) != set(files):
            raise ValueError("ZIP member/CRC verification failed")
        for name, original in files.items():
            if z.read(name) != original:
                raise ValueError(f"ZIP original bytes differ: {name}")
    result = {"status": "PASS", "zip_path": str(target), "zip_bytes": target.stat().st_size,
              "zip_sha256": digest(target), "member_count": len(files), "max_bytes": LIMIT,
              "original_member_bytes_verified": True, **checksums}
    write(DELIVERY / "LOCAL_PACKAGE_RECEIPT.json", result)
    print(json.dumps({k: v for k, v in result.items() if k not in ("members_excluding_checksum_manifest", "zip_path")}))


if __name__ == "__main__":
    build()
