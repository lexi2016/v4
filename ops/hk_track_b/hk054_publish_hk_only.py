"""Upload the two verified HK054 premarket files using only the HK Drive folder."""
from __future__ import annotations

import argparse
from datetime import datetime, time
import json
from pathlib import Path
import subprocess
import tempfile

from hk057_live_job import DRIVE_ID, GoogleDrive, emit, exclusive_date_lock, manifest_bytes
from hk_premarket_independent_merger import (
    HK_FOLDER, HK_TZ, LOCKS, iso_date, output_bytes, read_radar, require, source_bytes, source_seal,
)


AUDIT_LOCKS = {
    "RESEARCH_ONLY": True, "WATCH_ONLY": True, "NO_GO": True, "FIT": 0,
    "orders_sent": False, "production_allowed": False, "buy_gate_updated": False,
    "P5_15": "0/0/0/0", "VAL12_read_count": 0, "VAULT_read_count": 0,
    "port_8873_touch": 0, "port_18874_touch": 0,
}
AUDIT_TESTS = ("1_CSV_FORMAT", "2_FUTU_PARITY", "3_ASOF_AND_LOCKS")


def verified_blobs(root, session):
    key = session.strftime("%Y%m%d")
    csv_name, futu_name = f"LINE_HK_PREMARKET_{key}.csv", f"LINE_HK_PREMARKET_{key}_FUTU.txt"
    audit = json.loads(source_bytes(root / "evidence" / "scoring_acceptance.json"))
    require(audit["task_id"] == "HK-054 v2" and iso_date(audit["target_trade_date"]) == session
            and iso_date(audit["latest_data_date"]) < session, "invalid HK054 frozen audit identity or cutoff")
    require(all(audit["tests"].get(key) == "PASS" for key in AUDIT_TESTS), "HK054 source tests did not pass")
    require(all(type(audit["status_locks"].get(key)) is type(expected)
                and audit["status_locks"][key] == expected for key, expected in AUDIT_LOCKS.items()),
            "HK054 research and isolation locks not proved")
    cutoff = datetime.combine(session, time(9), HK_TZ)
    frozen = datetime.fromisoformat(audit["frozen_ts"])
    require(frozen.utcoffset() is not None and frozen.astimezone(HK_TZ).date() == session and frozen < cutoff,
            "invalid HK054 audit freeze time")
    require(set(audit["local_files"]) == {csv_name, futu_name}, "unexpected HK054 source artifact list")
    payloads = {}
    for name in (csv_name, futu_name):
        raw = source_bytes(root / name)
        upstream = audit["local_files"][name]
        require(source_seal(raw) == {key: upstream[key] for key in ("bytes", "sha256")},
                f"HK054 audit SHA-256 mismatch for {name}")
        payloads[name] = raw
    radar = read_radar(payloads[csv_name], cutoff)
    require(all(datetime.fromisoformat(item["frozen_ts"]) == frozen for item in radar.values()),
            "mixed HK054 freeze timestamp")
    expected = ("\n".join(radar) + ("\n" if radar else "")).encode("ascii")
    require(payloads[futu_name] == expected, "HK054 CSV and FUTU code sequence do not match")
    return payloads


def publish_verified(root, session, drive):
    root = Path(root)
    evidence = root / "evidence"
    ack_path = evidence / "drive_ack_hk_only.json"
    with exclusive_date_lock(evidence / ".hk054_hk_only_publish.lock"):
        blobs = verified_blobs(root, session)
        if ack_path.exists() or ack_path.is_symlink():
            acks = json.loads(source_bytes(ack_path))
            require(len(acks) == len(blobs) and {row["name"] for row in acks} == set(blobs)
                    and len({row["file_id"] for row in acks}) == len(blobs),
                    "invalid existing HK054 acknowledgment set")
            for row in acks:
                require(row["route"] == "A" and row["folder_id"] == HK_FOLDER
                        and DRIVE_ID.fullmatch(row["file_id"]) is not None
                        and source_seal(blobs[row["name"]]) == {key: row[key] for key in ("bytes", "sha256")},
                        "existing HK054 acknowledgment binding failed")
            return "REUSED_LOCAL_SUCCESS_RECEIPT", acks
        with tempfile.TemporaryDirectory(prefix=".hk054-verified-publish-", dir=evidence) as staging:
            paths = []
            for name, raw in blobs.items():
                path = Path(staging) / name
                output_bytes(path, raw)
                paths.append(path)
            receipts = drive.publish(paths)
        acks = [{
            "name": name, "route": "A", "folder_id": HK_FOLDER, "file_id": receipt["id"],
            "url": receipt["url"], "bytes": receipt["bytes"], "sha256": receipt["sha256"],
        } for name, receipt in receipts.items()]
        require(len(acks) == len(blobs) and {row["name"] for row in acks} == set(blobs)
                and len({row["file_id"] for row in acks}) == len(blobs), "invalid HK-only acknowledgment set")
        output_bytes(ack_path, manifest_bytes(acks))
        return "COMPLETE", acks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", required=True, type=Path)
    parser.add_argument("--trade-date", required=True)
    parser.add_argument("--gws-executable", required=True, type=Path)
    args = parser.parse_args()
    try:
        state, acks = publish_verified(args.source_dir, iso_date(args.trade_date), GoogleDrive(args.gws_executable))
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError) as exc:
        emit({**LOCKS, "status": "FAILED", "stage": "hk054_hk_only_publish", "error": str(exc)})
        return 2
    emit({**LOCKS, "status": state, "folder_id": HK_FOLDER, "acks": acks})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
