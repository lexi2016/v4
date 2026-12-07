"""Verify and transfer a sealed exact-date research-day backfill into 18874."""

import argparse
from datetime import datetime
import json
from pathlib import Path

from infrastructure.data_store import _sha256
from infrastructure.research_store import HourlyResearchStore, ResearchArchiveStore
from v4_core.contracts.publication import trade_date
from v4_core.contracts.research_day import PASS_SIGNAL, SLOTS, WORKFLOW, valid_daily_archive
from v4_core.contracts.workflows import SHA256, ZONE, aware_timestamp
from v4_core.publications import NativePublications
from v4_core.runner.native_capture_scope import RESEARCH_DAY_BACKFILL_ROLE, require_capture_home


def checked(condition, reason):
    if not condition:
        raise ValueError(reason)


def verify_source(root, day, archive_pin):
    compact = day.replace("-", "")
    archive = ResearchArchiveStore(root).read_day_exact(compact)
    checked(archive is not None and _sha256(archive) == archive_pin, "SOURCE_ARCHIVE_SHA_MISMATCH")
    checked(archive["workflow_name"] == "V35_DAILY_RESEARCH_AUTHORITY_V1"
            and archive["pass_signal"] == "V35_DAILY_RESEARCH_AUTHORITY_PASS_V1", "SOURCE_ARCHIVE_IDENTITY_INVALID")
    checked(archive["status"] == "READY_WITH_DECLARED_GAPS" and archive["authoritative"] is False
            and archive["counts"]["evidence_rows"] > 0, "SOURCE_PARTIAL_STATUS_OR_EVIDENCE_MISSING")
    checked(archive["coverage"]["ready_slots"] == len(SLOTS) and archive["coverage"]["complete"] is True,
            "SOURCE_SLOT_COVERAGE_INVALID")
    lineage = archive["lineage"]["source_refs"]
    checked(set(lineage) == set(SLOTS), "SOURCE_SLOT_LINEAGE_INCOMPLETE")

    hourly = HourlyResearchStore(root)
    dates = []
    for row, slot in zip(archive["slot_matrix"], SLOTS, strict=True):
        ref = lineage[slot]
        artifact = hourly.read_exact(compact, slot, mode="LIVE")
        checked(artifact is not None, f"SOURCE_HOURLY_UNAVAILABLE:{slot}")
        artifact_path = hourly._relative(compact, slot, "LIVE")
        receipt_path = hourly._receipt_relative(compact, slot, "LIVE")
        artifact_sha = _sha256(artifact)
        receipt = hourly._receipt(artifact, artifact_sha, slot=slot, mode="LIVE")
        expected = {"slot": slot, "artifact_path": artifact_path, "receipt_path": receipt_path,
                    "artifact_sha256": artifact_sha, "receipt_sha256": _sha256(receipt),
                    "source_input_sha256": artifact["source_input_sha256"]}
        checked(ref == expected and all(row.get(key) == value for key, value in expected.items()),
                f"SOURCE_HOURLY_LINEAGE_MISMATCH:{slot}")
        observed = aware_timestamp(artifact["source_generated_at"])
        checked(observed.date().isoformat() == day, f"SOURCE_HOURLY_DATE_MISMATCH:{slot}")
        dates.append(observed)
    payload = {**archive, "workflow_name": WORKFLOW, "pass_signal": PASS_SIGNAL,
               "execution_origin": "MANUAL_RECOVERY", "source_transfer": {
                   "workflow_name": archive["workflow_name"], "pass_signal": archive["pass_signal"],
                   "archive_sha256": archive_pin,
               }}
    checked(valid_daily_archive(payload, compact), "DESTINATION_ARCHIVE_CONTRACT_INVALID")
    return payload, max(dates)


def transfer(home, source, day, expected_head, archive_pin):
    home = require_capture_home(home, day, roles=frozenset({RESEARCH_DAY_BACKFILL_ROLE}),
                                research_day_archive_sha256=archive_pin)
    payload, observed = verify_source(source, day, archive_pin)
    role = f"{day}/{RESEARCH_DAY_BACKFILL_ROLE}"
    destination = NativePublications(home / "data", home / "logs")
    executed = datetime.now(ZONE)
    checked(executed >= observed, "SOURCE_OBSERVED_AFTER_EXECUTION")
    with destination.transaction() as commit:
        before = destination.manifests.active()
        checked(before is not None and before.publication_id == expected_head, "DESTINATION_COMPOSITE_CHANGED")
        checked(role not in before.references, "DESTINATION_DAY_ALREADY_PRESENT")
        record = destination.publish(day, "research", "day", payload, input_sha256=archive_pin,
                                     observed_at=observed.isoformat(), executed_at=executed.isoformat(),
                                     mode="BACKFILL", run_id=f"research-day-backfill-{archive_pin[:16]}")
    after = destination.manifests.resolve(commit.publication_id)
    checked(after.references == {**before.references, role: record["publication_id"]}, "DESTINATION_COMPOSITE_DIFF_INVALID")
    verified = destination.read_pinned(after, day, "research", "day")
    checked(verified == record and verified["payload"] == payload, "DESTINATION_EXACT_READBACK_INVALID")
    return {**source_receipt(day, archive_pin, payload, observed),
            "previous_composite": expected_head, "publication_id": after.publication_id,
            "source_publication_id": record["publication_id"], "execution_mode": record["execution_mode"],
            "executed_at": record["executed_at"]}


def source_receipt(day, archive_pin, payload, observed):
    return {"date": day, "archive_sha256": archive_pin, "observed_at": observed.isoformat(),
            "status": payload["status"], "authoritative": payload["authoritative"], "counts": payload["counts"],
            "verified_slots": list(SLOTS), "cannot_confirm": payload["cannot_confirm"],
            "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="Archived source produced by the existing research-day materializer")
    parser.add_argument("--date", required=True, type=trade_date)
    parser.add_argument("--archive-sha256", required=True, help="Frozen canonical digest from the original day receipt")
    parser.add_argument("--apply-home", type=Path, help="Existing sealed isolated 18874 home. Omit for source verification only")
    parser.add_argument("--expected-composite", help="Exact active composite required for applying the transfer")
    args = parser.parse_args()
    if not SHA256.fullmatch(args.archive_sha256):
        parser.error("--archive-sha256 must be a SHA-256")
    if args.apply_home and not SHA256.fullmatch(args.expected_composite or ""):
        parser.error("--apply-home requires an exact --expected-composite")
    source = args.source.resolve(strict=True)
    if args.apply_home:
        receipt = transfer(args.apply_home, source, args.date, args.expected_composite, args.archive_sha256)
    else:
        archive, observed = verify_source(source, args.date, args.archive_sha256)
        receipt = source_receipt(args.date, args.archive_sha256, archive, observed)
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == "__main__":
    main()
