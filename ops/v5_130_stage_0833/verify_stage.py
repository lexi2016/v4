"""Read the actual Stage research consumer at a fixed, explicit decision cutoff."""
from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import plistlib
import sys
from zoneinfo import ZoneInfo

from prepare_candidate import MAIN_ID, NEW_STAGE_ID, STAGE_LABEL, sha


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage-root", type=Path)
    parser.add_argument("--date", required=True, choices=["20261207", "20261208"])
    parser.add_argument("--cutoff", default="08:40:00", choices=["08:40:00", "09:10:00", "10:10:00"])
    args = parser.parse_args()
    if args.stage_root is None:
        plist_path = Path.home() / "Library/LaunchAgents" / f"{STAGE_LABEL}.plist"
    else:
        plist_path = args.stage_root / "forward.plist"
    plist = plistlib.loads(plist_path.read_bytes())
    if plist["Label"] != STAGE_LABEL:
        raise ValueError("WRONG_STAGE_OWNER")
    for key in ("V4_APP_ROOT", "STAGE_CENTER_CONFIG", "V4_RELEASE_ID",
                "V4_RELEASE_MANIFEST_PATH", "V4_RELEASE_MANIFEST_SHA256"):
        os.environ[key] = plist["EnvironmentVariables"][key]
    if args.stage_root is None and os.environ["V4_RELEASE_ID"] != NEW_STAGE_ID:
        raise ValueError("CURRENT_STAGE_RELEASE_IS_NOT_V5_130")
    app = Path(os.environ["V4_APP_ROOT"])
    if args.stage_root is not None and app != args.stage_root / "app":
        raise ValueError("STAGE_REPLAY_ROOT_MISMATCH")
    manifest = Path(os.environ["V4_RELEASE_MANIFEST_PATH"])
    if sha(manifest.read_bytes()) != os.environ["V4_RELEASE_MANIFEST_SHA256"]:
        raise ValueError("STAGE_LAUNCHER_MANIFEST_SHA_MISMATCH")
    config = json.loads(Path(os.environ["STAGE_CENTER_CONFIG"]).read_bytes())
    if args.stage_root is None and config["research_owner_binding"]["release_id"] != MAIN_ID:
        raise ValueError("STAGE_LAUNCHER_MAIN_RELEASE_MISMATCH")

    sys.path.insert(0, str(app))
    from stage_center.snapshot_selection import context_for_snapshot

    cutoff = datetime.strptime(args.date + args.cutoff, "%Y%m%d%H:%M:%S").replace(
        tzinfo=ZoneInfo("Asia/Shanghai"),
    )
    expected_slot = {"08:40:00": "0830", "09:10:00": "0900", "10:10:00": "1000"}[args.cutoff]
    report = {
        "requested_date": args.date, "cutoff": cutoff.isoformat(),
        "execution": "ISOLATED_STAGE_READ" if args.stage_root else "LIVE_STAGE_READ_ONLY",
        "RESEARCH_ONLY": True, "FIT": 0, "orders_sent": False,
        "production_allowed": False, "buy_gate_updated": False,
    }
    if config.get("v5_130_fixture_mode") is True:
        if (args.stage_root is None or args.date != "20261208"
            or Path(config["v4_research_data_root"]).parent != args.stage_root.parent
            or Path(config["research_scheduler_ledger_root"]).parent != args.stage_root.parent):
            raise ValueError("FIXTURE_ROOT_GUARD")
        from infrastructure import research_source_evidence

        class FixtureClock(datetime):
            @classmethod
            def now(cls, tz=None):
                return cutoff.astimezone(tz) if tz is not None else cutoff.replace(tzinfo=None)

        # Only the process wall clock is virtualized. All input, ownership,
        # payload, ledger, source-time and selection code reads actual files.
        research_source_evidence.datetime = FixtureClock
        report["execution"] = "ISOLATED_PHYSICAL_FIXTURE"
    try:
        result = context_for_snapshot(config, {"captured_at": cutoff.isoformat()})
        if result.get("slot") != expected_slot or result.get("fallback_used") is not False:
            errors = [failure["error"] for failure in result.get("fallback_rejections", [])]
            raise ValueError("UNEXPECTED_STAGE_SLOT_OR_FALLBACK:" + ",".join(errors))
        for key in ("RESEARCH_ONLY", "production_allowed", "buy_gate_updated", "orders_sent"):
            if result.get(key) is not report[key]:
                raise ValueError("RESEARCH_OBSERVATION_GOVERNANCE_INVALID")
        if not result["by_code"]:
            raise ValueError("EMPTY_RESEARCH_OBSERVATION_RESULT")
        values = dict(item.split("=", 1) for item in result["source_evidence"] if "=" in item)
        if args.date == "20261208" and expected_slot == "0830" and (
            values.get("v4_hourly_physical_dispatch_slot") != "0833"
            or not values.get("v4_hourly_original_fetch_receipt_sha256")
        ):
            raise ValueError("SPLIT_PHYSICAL_WITNESSES_REQUIRED")
        report.update(
            status="PASS", slot=result["slot"], actual_capture_as_of=result["actual_capture_as_of"],
            research_row_count=len(result["by_code"]), cannot_confirm=result["cannot_confirm"],
            provenance={key: value for key, value in values.items()
                        if ("manifest_sha256" in key or "sha256" in key or "owner_release_id" in key
                            or "dispatch_slot" in key or "event_cutoff" in key or "completed_at" in key
                            or key == "v4_morning_news_status")},
        )
    except (OSError, TypeError, ValueError) as error:
        report.update(status="FAIL", error=str(error))
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
