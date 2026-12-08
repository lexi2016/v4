"""Merge the phase results and verify all required V2 Drive members locally."""

import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from custody_v2 import IS, LOCK, OOS, ROOT, digest, load, write


REPORT = "W4_R06_FINAL_REPORT_20261208.md"
RECEIPT = "UNIT_TESTS_AND_SMOKE_RECEIPT.json"
CLEANUP = "TEMP_CLEANUP_RECEIPT.json"
CHECKSUM = "CHECKSUMS_SHA256.json"
COEFS = "WHITEBOX_MODEL_COEFFICIENTS.csv"
LEDGER = "TRIAL_LEDGER.json"
ZIP = "V4_W4_R06_WHITEBOX_TRAIN_AND_SURGERY_20261208.zip"
LIMIT = 8_500_000
DELIVERY = ROOT / "delivery"
TABLES = (
    "WHITEBOX_AND_SURGERY_SCORECARD_IS_OOS.csv", "ANNUAL_RETURNS_IS_OOS.csv",
    "TOP200_WIN_VS_FAIL_CONTRAST_IS_OOS.csv", "TOP200_POSTHOC_INDUSTRY_RESONANCE.csv",
)


def phase_table(root, name):
    paths = {root / name, root / name.replace("_IS_OOS", "")}
    found = [p for p in paths if p.is_file()]
    if len(found) != 1:
        raise ValueError(f"Missing or ambiguous {root.name} table: {name}")
    return found[0]


def rows(path):
    with Path(path).open(encoding="utf-8", newline="") as f:
        result = csv.DictReader(f)
        fields, payload = result.fieldnames, list(result)
    if not fields or len(fields) != len(set(fields)) or not payload:
        raise ValueError(f"Empty or ambiguous table: {path}")
    if any(None in row or None in row.values() for row in payload):
        raise ValueError(f"Bad row width: {path}")
    return fields, payload


def merge(name):
    columns, combined, stats = [], [], {}
    for root in (IS, OOS):
        fields, data = rows(phase_table(root, name))
        columns.extend(key for key in fields if key not in columns)
        combined.extend(data)
        stats[root.name] = len(data)
    f = StringIO(newline="")
    writer = csv.DictWriter(f, columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(combined)
    return f.getvalue().encode("utf-8"), stats


def package():
    final = load(LOCK)
    if final.get("IS_2022_plus_read_bytes") != 0 or final.get("unseen_test_claim") is not False:
        raise ValueError("Missing physical isolation or revealed-only declaration")
    report = (DELIVERY / REPORT).read_text(encoding="utf-8")
    first_body = report.split("\n\n", 2)[1]
    if "OWNER_AUTHORIZED_PROXY_RESEARCH" not in first_body or "pit_certified=false" not in first_body:
        raise ValueError("Report first paragraph omits owner-proxy declaration")
    if load(DELIVERY / RECEIPT)["smoke_effective_denominator_rate"] < .8:
        raise ValueError("Missing smoke evidence")
    members = {REPORT: report.encode("utf-8"), LOCK.name: LOCK.read_bytes()}
    for name in (RECEIPT, CLEANUP):
        members[name] = (DELIVERY / name).read_bytes()
    for name in (LEDGER, COEFS):
        members[name] = (IS / name).read_bytes()
    counts = {}
    for name in TABLES:
        members[name], counts[name] = merge(name)
    _, coefficients = rows(IS / COEFS)
    counts[COEFS] = {"is": len(coefficients)}
    manifest = {name: {"bytes": len(payload), "sha256": sha256(payload).hexdigest()}
                for name, payload in members.items()}
    fingerprint = {"members_excluding_checksum_manifest": manifest, "table_rows": counts}
    members[CHECKSUM] = (json.dumps(fingerprint, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode()
    location = DELIVERY / ZIP
    with ZipFile(location, "x", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for name, data in sorted(members.items()):
            entry = ZipInfo(name, date_time=(2026, 12, 8, 0, 0, 0))
            entry.compress_type = ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, data, compresslevel=9)
    if location.stat().st_size > LIMIT:
        raise ValueError("ZIP beyond 8.5 MB limit")
    with ZipFile(location) as archive:
        if archive.testzip() is not None or set(archive.namelist()) != set(members):
            raise ValueError("ZIP CRC/member index failed")
        for name, content in members.items():
            if archive.read(name) != content:
                raise ValueError(f"ZIP member original bytes mismatch: {name}")
    result = {"status": "PASS", "zip_path": str(location), "zip_bytes": location.stat().st_size,
              "zip_sha256": digest(location), "max_bytes": LIMIT, "member_count": len(members),
              "original_member_bytes_verified": True, **fingerprint}
    write(DELIVERY / "LOCAL_PACKAGE_RECEIPT.json", result)
    print(json.dumps({k: v for k, v in result.items() if k not in ("members_excluding_checksum_manifest", "zip_path")}))


if __name__ == "__main__":
    package()
