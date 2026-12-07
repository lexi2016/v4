"""Bind existing physically pure 2008–2021 annual signal inputs to Stage1."""

from datetime import date
import json
from pathlib import Path

import pyarrow.parquet as pq

from top200_stage0 import DEV_ROWS, LAST, ROOT, SAFETY, SIGNED, W2, sha, verified, within_day_group


def main():
    inputs = W2 / "W2_R10_DEV_SOURCE_PINS.json"
    pins = json.loads(verified(inputs, SIGNED[inputs]).read_bytes())
    stage0 = ROOT / "pure_is/TOP200_STAGE0_PROJECTION_RECEIPT.json"
    report = json.loads(stage0.read_bytes())
    if report["sessions"] != DEV_ROWS or report["oos_economic_rows_decoded"]:
        raise ValueError("STAGE0_PROJECTION_NOT_VALID")
    audits = {}
    for field in ("b1_year_shards", "pft_year_shards"):
        roster = pins[field]
        if set(roster) != {str(y) for y in range(2008, 2022)}:
            raise ValueError("ANNUAL_DEV_ROSTER_SCOPE_INVALID")
        audits[field] = {}
        for year, item in sorted(roster.items()):
            path = Path(item["path"])
            y = int(year)
            if path.stat().st_size != item["bytes"]:
                raise ValueError(f"ANNUAL_DEV_ROSTER_BYTES_CHANGED {path}")
            verified(path, item["sha256"])
            parquet = pq.ParquetFile(path, pre_buffer=False)
            groups = []
            for i in range(parquet.num_row_groups):
                result = within_day_group(parquet, i, "trade_date", date(y, 1, 1), min(LAST, date(y, 12, 31)))
                if not result:
                    raise ValueError(f"ANNUAL_ROSTER_FOUND_NON_DEV_GROUP {path}:{i}")
                groups.append([v.isoformat() for v in result])
            audits[field][year] = {**item, "row_group_date_bounds": groups, "physical_rows": parquet.metadata.num_rows}
    source = ROOT / "TOP200_STAGE0_ANNUAL_SIGNAL_ROSTER.json"
    with source.open("x", encoding="utf-8") as stream:
        json.dump({"task": "V4-DIAG-TOP200-PORTRAIT-01", "safety": SAFETY,
                   "stage0_projection_sha256": sha(stage0), "signed_dev_pins_sha256": SIGNED[inputs],
                   "admitted_years": [2008, 2021], "decoded_economic_rows": 0,
                   **audits}, stream, indent=2, ensure_ascii=False)
        stream.write("\n")
    print(f"Stage1 annual pure IS allowlist 28 files {sha(source)}", flush=True)


if __name__ == "__main__":
    main()
