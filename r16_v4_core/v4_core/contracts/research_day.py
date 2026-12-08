"""Stored V4 daily research product contract used by the native readers."""
from hashlib import sha256
import json

from v4_core.contracts.workflows import NATIVE_OWNER, SAFE, SHA256, aware_timestamp, timestamp


SCHEMA = "v3_5.research_day_product.v1"
WORKFLOW = "V4_DAILY_RESEARCH_AUTHORITY_V1"
PASS_SIGNAL = "V4_DAILY_RESEARCH_AUTHORITY_PASS_V1"
SLOTS = tuple(f"{hour:02d}00" for hour in range(10, 18))
COUNTS = ("raw_rows", "evidence_rows", "excluded_rows", "mention_pairs", "urls",
          "stock_rollups", "high_priority", "duplicate_pairs")
EXCLUSIONS = ("date_mismatch", "pit_violation", "invalid_row")
TRANSFER_WORKFLOW = "V35_DAILY_RESEARCH_AUTHORITY_V1"
TRANSFER_PASS_SIGNAL = "V35_DAILY_RESEARCH_AUTHORITY_PASS_V1"
HOURLY_REF_FIELDS = ("artifact_path", "artifact_sha256", "receipt_path", "receipt_sha256",
                     "source_input_sha256")


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _count(value):
    return type(value) is int and value >= 0


def _digest(value):
    return isinstance(value, str) and bool(SHA256.fullmatch(value))


def _records(value):
    return isinstance(value, list) and all(isinstance(row, dict) for row in value)


def _strings(value):
    return isinstance(value, list) and all(_text(item) for item in value)


def _nullable(record, keys, check):
    return all(key in record and (record[key] is None or check(record[key])) for key in keys)


def _slot(row):
    return (row.get("slot") in SLOTS and row.get("status") == "READY"
            and all(_count(row.get(key)) for key in ("raw_rows", "exact_rows", "excluded_rows"))
            and all(_text(row.get(key)) for key in ("artifact_path", "receipt_path"))
            and all(_digest(row.get(key)) for key in ("artifact_sha256", "receipt_sha256", "source_input_sha256")))


def _row(row, day):
    return (isinstance(row, dict) and row.get("archive_date") == day and row.get("slot") in SLOTS
            and _text(row.get("source_row_ref"))
            and all(key not in row or isinstance(row[key], str) for key in (
                "stock_code", "stock_name", "url", "evidence_level", "evidence_sentence")))


def _pair(row, day):
    return (all(isinstance(row.get(key), str) for key in (
                "pair_key", "normalized_url", "stock_code", "stock_name", "duplicate_reason"))
            and _row(row.get("winner"), day) and _records(row.get("source_refs"))
            and isinstance(row.get("tiebreaker"), dict)
            and all(_count(row.get(key)) for key in ("occurrence_count", "variant_count"))
            and all(_strings(row.get(key)) for key in ("source_slots", "article_ids", "dedupe_keys"))
            and row.get("recommendation_status") == "RESEARCH_ONLY")


def _rollup(row):
    return (_text(row.get("stock_code")) and isinstance(row.get("stock_name"), str)
            and all(_count(row.get(key)) for key in ("mention_pair_count", "evidence_row_count", "duplicate_pair_count"))
            and all(_strings(row.get(key)) for key in ("source_slots", "urls", "pair_keys"))
            and row.get("recommendation_status") == "RESEARCH_ONLY")


def _priority(row):
    return (all(_text(row.get(key)) for key in ("stock_code", "reason", "rule_id"))
            and _count(row.get("rank")) and row.get("recommendation_status") == "RESEARCH_ONLY")


def _lineage(value):
    return (isinstance(value, dict) and isinstance((refs := value.get("source_refs")), dict)
            and all(isinstance(ref, dict) for ref in refs.values())
            and all(_digest(value.get(key)) for key in (
                "artifact_sha256", "manifest_sha256", "receipt_sha256", "transformer_identity_sha256"))
            and _nullable(value, ("current_sha256",), _digest))


def _optional_diagnostics(payload):
    if "alerts" in payload:
        alerts = payload["alerts"]
        if not _records(alerts) or any(
            any(key in alert and not isinstance(alert[key], str) for key in (
                "alert_id", "severity", "code", "status", "message"))
            or ("slot" in alert and alert["slot"] is not None and not isinstance(alert["slot"], str))
            or any(key in alert and type(alert[key]) is not bool for key in ("blocks_publish", "blocks_consumer"))
            for alert in alerts
        ):
            return False
    if "hourly_latest" not in payload:
        return True
    hourly = payload["hourly_latest"]
    return (isinstance(hourly, dict) and hourly.get("endpoint_mode") in ("EXACT_SLOT", "LATEST_SLOT")
            and "slot" in hourly and (hourly["slot"] is None or _text(hourly["slot"]))
            and _count(hourly.get("row_count")) and hourly.get("is_full_day") is False)


def valid_daily_archive(payload, day: str) -> bool:
    """Check the whole authoritative or partial page DTO before projecting source bytes."""
    if not isinstance(payload, dict) or any(payload.get(key) != value for key, value in {
        "schema_version": SCHEMA, "contract_id": SCHEMA, "workflow_name": WORKFLOW, "pass_signal": PASS_SIGNAL,
        "archive_date": day, "date_mode": "EXACT", "timezone": "Asia/Shanghai", "expected_slots": list(SLOTS),
        "recommendation_status": "RESEARCH_ONLY", "write_policy": "read_only",
    }.items()):
        return False
    if any(payload.get(key) is not value for key, value in {"RESEARCH_ONLY": True, **SAFE}.items()):
        return False
    if ("error" in payload or not _strings(payload.get("cannot_confirm"))
            or any(key in payload and payload[key] is not True for key in ("is_full_day", "loading_complete"))
            or not _optional_diagnostics(payload)):
        return False

    coverage, counts = payload.get("coverage"), payload.get("counts")
    matrix = payload.get("slot_matrix")
    if (not isinstance(coverage, dict) or not isinstance(counts, dict)
            or not _records(matrix) or not all(_slot(row) for row in matrix)
            or any(not _count(counts.get(key)) for key in COUNTS)):
        return False
    ready = [row["slot"] for row in matrix]
    missing = [slot for slot in SLOTS if slot not in ready]
    coverage_matrix = coverage.get("slot_matrix")
    if (ready != [slot for slot in SLOTS if slot in ready] or coverage_matrix != matrix
            or not all(_slot(row) for row in coverage_matrix)
            or coverage.get("missing_slots") != missing or coverage.get("complete") is not (not missing)
            or not _count(coverage.get("expected_slots")) or coverage["expected_slots"] != len(SLOTS)
            or not _count(coverage.get("ready_slots")) or coverage["ready_slots"] != len(ready)):
        return False
    state = payload.get("status")
    if not (state == "READY" and payload.get("authoritative") is True and not missing
            or state == "READY_WITH_DECLARED_GAPS" and payload.get("authoritative") is False
            and payload["cannot_confirm"]):
        return False

    for field, check in (("evidence_rows", lambda row: _row(row, day)), ("mention_pairs", lambda row: _pair(row, day)),
                         ("stock_rollups", _rollup), ("high_priority", _priority)):
        rows = payload.get(field)
        if not _records(rows) or len(rows) != counts[field] or not all(check(row) for row in rows):
            return False
    excluded = payload.get("excluded_by_date")
    exclusions = payload.get("exclusions")
    if (not isinstance(excluded, dict) or not all(_count(value) for value in excluded.values())
            or "exclusions" in payload and (not isinstance(exclusions, dict)
                                            or not all(_count(exclusions.get(key)) for key in EXCLUSIONS))):
        return False

    priority, jyg = payload.get("high_priority_status"), payload.get("jyg_coverage")
    if (not isinstance(priority, dict) or not all(_text(priority.get(key)) for key in ("status", "registry"))
            or not _nullable(priority, ("rule_id", "cannot_confirm"), _text)
            or not isinstance(jyg, dict) or jyg.get("status") not in ("VALIDATED", "CANNOT_CONFIRM")
            or jyg.get("registry") not in ("VALIDATED", "MISSING")
            or not _nullable(jyg, ("articles", "expected_articles", "stock_mentions"), _count)
            or not _nullable(jyg, ("gap",), _text)):
        return False
    lineage = payload.get("lineage")
    return "lineage" in payload and (_lineage(lineage) or lineage is None and state == "READY_WITH_DECLARED_GAPS")


def bound_daily_archive(record: dict | None, day: str) -> dict | None:
    """Read a day from a verified native record, including sealed transfers."""
    if (not record or (record.get("trade_date"), record.get("kind"), record.get("slot"),
                       record.get("producer")) != (day, "research", "day", NATIVE_OWNER)
            or not _digest(record.get("input_sha256"))):
        return None
    archive = record["payload"]
    if not valid_daily_archive(archive, day.replace("-", "")):
        return None
    if "source_transfer" not in archive:
        return archive
    pin = record["input_sha256"]
    if (archive["source_transfer"] != {"workflow_name": TRANSFER_WORKFLOW, "pass_signal": TRANSFER_PASS_SIGNAL,
                                      "archive_sha256": pin}
            or archive.get("execution_origin") != "MANUAL_RECOVERY" or record["execution_mode"] != "BACKFILL"
            or archive["status"] != "READY_WITH_DECLARED_GAPS" or not archive["coverage"]["complete"]
            or not archive["counts"]["evidence_rows"] or not archive["lineage"]):
        return None
    try:
        if timestamp(record["observed_at"], day) > aware_timestamp(record.get("executed_at")):
            return None
    except (KeyError, ValueError):
        return None
    refs = archive["lineage"]["source_refs"]
    if refs != {row["slot"]: {key: row[key] for key in ("slot", *HOURLY_REF_FIELDS)}
                for row in archive["slot_matrix"]}:
        return None
    original = {key: value for key, value in archive.items() if key not in {"source_transfer", "execution_origin"}}
    original.update(workflow_name=TRANSFER_WORKFLOW, pass_signal=TRANSFER_PASS_SIGNAL)
    digest = sha256()
    encoder = json.JSONEncoder(ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    for chunk in encoder.iterencode(original):
        digest.update(chunk.encode("utf-8"))
    return archive if digest.hexdigest() == pin else None


def daily_row_matches_hourly_ref(row: dict, archive: dict) -> bool:
    slot = row["slot"]
    lineage = archive["lineage"]
    ref = lineage["source_refs"].get(slot) if lineage else None
    return bool(ref and ref.get("slot") == slot and row["source_row_ref"].startswith(f"{slot}:")
                and all(row.get(key if key == "source_input_sha256" else f"source_{key}") == ref.get(key)
                        and ref.get(key) is not None for key in HOURLY_REF_FIELDS))
