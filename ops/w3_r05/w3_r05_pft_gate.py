"""Record the frozen OLD28 input cutoff for the authorized R1 research route."""

from datetime import date, timedelta
import json

from append_daily_prop_qfq import DAY, FLAGS, HOME, RUNS, TASK, file_sha, verified_bytes


ARCHIVE = HOME / "Desktop/待删除文件夹"
FINAL = ARCHIVE / "PFT_FINAL_01_20261207"
MONTH = FINAL / "holder_incremental/HOLDER_ANNOUNCEMENTS_202612.json"
GATE = FINAL / "model/PFT_FINAL_GATE_LOCK.json"
COMPOSITE = FINAL / "model/final_fit.py"
DIRECT = ARCHIVE / "PFT_20261207_TONIGHT_DIRECT_20261206/output/PFT_20261207_DIRECT_CANDIDATES_RECEIPT.json"
OLD31 = RUNS / "PFT_20261207_OLD31_OWNER_RETRY_20261206/PFT_20261207_OLD31_OWNER_RETRY_RECEIPT.json"
PINS = {
    MONTH: "875ddc5e950057282e6565136ce2d9322ec32f8659eaa655381258d8ff61ad78",
    GATE: "f57c32b3c02b9521ca88b9dca2ba50c09e491389c48e855bd4e39cd7a572c41f",
    COMPOSITE: "fc60126d3ebdbb18087c4f38530d1a232f1d38700c9c989626420556f540e29f",
    DIRECT: "e8de9ecf44472904c76029a3cf16842446d5b1c3137c46a0ac5c269c45fb96c5",
    OLD31: "9d116222aeade3f51ee1e01772adb79f4ae8f496b9646a068e5da5ebe0f373e8",
}


def main():
    append_receipt = TASK / "day_20261207/W3_R05_1207_DATA_RECEIPT.json"
    receipt = json.loads(append_receipt.read_bytes())
    if receipt["date"] != DAY.isoformat() or receipt["market"]["market_regime"] != "R1":
        raise ValueError("W3_R05_PFT_R1_ROUTE_NOT_VERIFIED")
    for path, sha in PINS.items():
        if file_sha(path) != sha:
            raise ValueError(f"PFT_SOURCE_PIN_MISMATCH {path}")
    month = json.loads(verified_bytes(MONTH, PINS[MONTH]))
    monthly_file = MONTH.parent / month["artifact"]
    if file_sha(monthly_file) != month["sha256"] or monthly_file.stat().st_size != month["bytes"]:
        raise ValueError("PFT_HOLDER_MONTHLY_BYTES_UNVERIFIED")
    direct = json.loads(verified_bytes(DIRECT, PINS[DIRECT]))
    old31 = json.loads(verified_bytes(OLD31, PINS[OLD31]))
    coverage_end = date.fromisoformat(month["last_requested_date"])
    missing = [(coverage_end + timedelta(days=offset)).isoformat()
               for offset in range(1, (DAY - coverage_end).days)]
    if missing != ["2026-12-05", "2026-12-06"]:
        raise ValueError("PFT_HOLDER_DATE_COMPLETENESS_CHANGED")
    packet = {**FLAGS, "signal_date": DAY.isoformat(), "intended_trade_date": "2026-12-08",
              "market_regime": "R1", "leg": "PFT-FINAL", "model": "OLD28",
              "status": "CANNOT_CONFIRM_HOLDER_SOURCE_20261205_06", "entry_codes": [],
              "inference_executed": False, "holder_rule": "ann_date strictly before signal date",
              "signed_last_requested_date": coverage_end.isoformat(),
              "signed_ann_date_max": month["max_ann_date"], "signed_december_holder_rows": month["rows"],
              "unverified_announcement_dates": missing, "old_pending_execution_disposition":
              "Separate previous-signal execution governed by the frozen W2 state and its prior intents.",
              "adjacent_artifacts": {
                  "direct_status": direct["status"], "direct_holder_basis": direct["holder_source_label"],
                  "old31_status": old31["status"], "old31_raw_holder_latest_visible": "2026-12-01"},
              "input_pins": {str(p): d for p, d in PINS.items()}
              | {str(monthly_file): month["sha256"], str(append_receipt): file_sha(append_receipt)}}
    path = TASK / "strategy_20261207/W3_R05_1207_PFT_INTENT.json"
    path.parent.mkdir(exist_ok=True)
    with path.open("x") as out:
        json.dump(packet, out, indent=2, ensure_ascii=False)
        out.write("\n")
    print(packet["status"], file_sha(path))


if __name__ == "__main__":
    main()
