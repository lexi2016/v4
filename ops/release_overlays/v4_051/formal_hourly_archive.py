"""One handoff contract for the sealed shared publisher and native archive reader."""
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat
from zoneinfo import ZoneInfo

SCHEMA = "v4.r21_formal_hourly_archive.v1"
DIRECTORY = "registered_hourly_archives"
CLOCK = "ACTUAL_COMPLETION_V1"
ORIGIN = "ORIGINAL_SLOT"
SCOPE = "HOURLY_RESEARCH_ONLY_NO_STAGE_SELECTION"
ZONE = ZoneInfo("Asia/Shanghai")
SHA = re.compile(r"[0-9a-f]{64}")
RUN = re.compile(r"[0-9a-f]{32}")
SLOTS = frozenset(f"{hour:02}00" for hour in range(9, 24))
SAFE = {"production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
MAX_ARCHIVE = 3 * 1024 * 1024
MAX_HANDOFF = 5 * 1024 * 1024


def _require(condition, reason):
    if not condition:
        raise ValueError(f"FORMAL_HOURLY_{reason}")


def _sha(value):
    return isinstance(value, str) and SHA.fullmatch(value) is not None


def _safe(value):
    return all(value.get(key) is False for key in SAFE)


def _instant(value):
    point = datetime.fromisoformat(value)
    _require(point.utcoffset() is not None, "TIMING_INVALID")
    return point.astimezone(ZONE)


def _start(day, slot):
    _require(date.fromisoformat(day).isoformat() == day and slot in SLOTS, "SCOPE_INVALID")
    return _instant(f"{day}T{slot[:2]}:{slot[2:]}:00+08:00")


def _validate_capsule(value, day, slot, owner_manifest_sha, now):
    start = _start(day, slot)
    compact = day.replace("-", "")
    proof = value.get("shared_publication", {})
    completion = proof.get("completion_witness", {})
    _require(value.get("schema") == SCHEMA and value.get("trade_date") == day and value.get("slot") == slot
             and _safe(value) and value.get("RESEARCH_ONLY") is True and _sha(owner_manifest_sha)
             and value.get("owner_manifest_sha256") == owner_manifest_sha,
             "SCOPE_INVALID")
    _require(value.get("publication_clock_contract") == CLOCK and value.get("source_origin") == ORIGIN
             and value.get("native_stage_eligible") is False and value.get("source_original_time_capture") is True
             and type(value.get("source_self_reports_natural_verified")) is bool, "ORIGIN_INVALID")
    _require(proof.get("schema_version") == "v4.hourly_research_publication.v1" and _safe(proof)
             and proof.get("RESEARCH_ONLY") is True and proof.get("mode") == "LIVE"
             and proof.get("trade_date") == compact and proof.get("slot") == slot
             and proof.get("artifact_ref") == f"research/hourly/live/{compact}/{slot}.json"
             and proof.get("receipt_ref") == f"receipts/research/hourly/live/{compact}/{slot}.json"
             and all(_sha(proof.get(field)) for field in ("artifact_sha256", "receipt_sha256", "source_input_sha256",
                 "input_publication_sha256", "materializer_sha256")), "PUBLICATION_INVALID")
    run = completion.get("run_id")
    _require(isinstance(run, str) and RUN.fullmatch(run)
             and completion.get("kind") == "ORIGINAL_SCHEDULER_LOCAL_COMPLETION_UPPER_BOUND"
             and isinstance(completion.get("release_id"), str) and bool(completion["release_id"])
             and completion.get("receipt_ref") == f"receipts/live/{compact}/{slot}/{run}.dispatch-receipt.json"
             and _sha(completion.get("ledger_sha256")) and _sha(completion.get("receipt_sha256")),
             "COMPLETION_INVALID")
    cutoff = _instant(value["source_cutoff_at"])
    provided = _instant(value["handoff_at"])
    _require(start <= _instant(proof["input_available_at"]) <= _instant(proof["available_at"])
             <= _instant(completion["finished_at"]) <= provided <= now < start + timedelta(minutes=2)
             and start <= cutoff <= start + timedelta(seconds=59), "TIMING_INVALID")
    archive = value.get("archive_raw")
    _require(isinstance(archive, str), "ARCHIVE_INVALID")
    raw = archive.encode("utf-8")
    _require(0 < len(raw) <= MAX_ARCHIVE and sha256(raw).hexdigest() == proof["artifact_sha256"], "ARCHIVE_SHA_MISMATCH")
    archive = json.loads(raw)
    _require(archive.get("schema_version") == "v3_5.research_archive.v1" and _safe(archive)
             and archive.get("archive_date") == compact and archive.get("status") in {"READY", "PARTIAL_WITH_ROWS"}
             and archive.get("recommendation_status") == "RESEARCH_ONLY" and archive.get("write_policy") == "read_only"
             and archive.get("source_input_sha256") == proof["source_input_sha256"], "ARCHIVE_INVALID")
    _require(start <= _instant(archive["source_generated_at"]) <= _instant(proof["input_available_at"])
             and _instant(archive["source_generated_at"]) <= cutoff, "TIMING_INVALID")
    articles, pool = archive.get("articles"), archive.get("stock_pool")
    _require(isinstance(articles, list) and isinstance(pool, list) and isinstance(archive.get("cannot_confirm"), list)
             and len(articles) == archive.get("article_count") and len(pool) == archive.get("stock_pool_count")
             and bool(articles), "COUNTS_INVALID")
    article_keys, article_codes, pool_codes = set(), set(), set()
    for row in articles:
        code, key = row.get("stock_code"), row.get("dedupe_key")
        _require(isinstance(code, str) and bool(code) and isinstance(key, str) and bool(key)
                 and key not in article_keys and row.get("archive_date") == compact
                 and row.get("recommendation_status") == "RESEARCH_ONLY", "ARTICLE_INVALID")
        _require(_instant(row["published_at"]) <= start and _instant(row["published_at"])
                 <= _instant(row["first_seen_at"]) <= _instant(row["collected_at"]) <= cutoff,
                 "ARTICLE_CUTOFF_INVALID")
        article_keys.add(key)
        article_codes.add(code)
    for row in pool:
        code = row.get("stock_code")
        _require(isinstance(code, str) and code in article_codes and code not in pool_codes
                 and row.get("archive_date") == compact and row.get("recommendation_status") == "RESEARCH_ONLY",
                 "POOL_SCOPE_INVALID")
        pool_codes.add(code)
    return {**archive, "status": "READY" if archive["status"] == "READY" else "PARTIAL",
            "source_status": archive["status"], "source_mode": "ATTESTED_SHARED_SAME_HOUR_ARCHIVE",
            "source_cutoff_at": cutoff.isoformat(), "source_observed_at": proof["available_at"],
            "archive_scope": SCOPE, "selection_eligible": False, "natural_execution_verified": True,
            "shared_publication": proof, "source_owner_manifest_sha256": owner_manifest_sha,
            "source_self_reports_natural_verified": value["source_self_reports_natural_verified"],
            "original_handoff_at": provided.isoformat(), "market_articles": [], "machine_cards": [], **SAFE}


def build_handoff(proof, source_manifest, archive, *, day, slot, owner_manifest_sha, now):
    _require(source_manifest.get("trade_date") in {day, day.replace("-", "")}
             and source_manifest.get("hourly_slot") == slot and source_manifest.get("capture_origin") == ORIGIN
             and source_manifest.get("original_time_capture") is True
             and type(source_manifest.get("natural_execution_verified")) is bool
             and source_manifest.get("publication_clock_contract") == CLOCK, "ORIGIN_INVALID")
    value = {"schema": SCHEMA, "trade_date": day, "slot": slot, "RESEARCH_ONLY": True, **SAFE,
             "owner_manifest_sha256": owner_manifest_sha, "shared_publication": proof,
             "native_stage_eligible": False, "source_origin": ORIGIN, "publication_clock_contract": CLOCK,
             "handoff_at": now.isoformat(), "source_cutoff_at": source_manifest.get("pit_cutoff"),
             "source_original_time_capture": source_manifest["original_time_capture"],
             "source_self_reports_natural_verified": source_manifest["natural_execution_verified"],
             "archive_raw": archive.decode("utf-8")}
    _validate_capsule(value, day, slot, owner_manifest_sha, now)
    return value


def relative_path(day, slot):
    _start(day, slot)
    return f"{DIRECTORY}/{day}/{slot}.json"


def read_handoff(data_root, day, slot, owner_manifest_sha, now):
    path = Path(data_root) / relative_path(day, slot)
    if path.resolve() != path:
        raise ValueError("FORMAL_HOURLY_MAILBOX_PATH_INVALID")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        info = os.fstat(handle.fileno())
        _require(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
                 and not info.st_mode & 0o022 and info.st_size <= MAX_HANDOFF, "MAILBOX_PATH_INVALID")
        raw = handle.read(MAX_HANDOFF + 1)
    _require(0 < len(raw) <= MAX_HANDOFF, "MAILBOX_PATH_INVALID")
    product = _validate_capsule(json.loads(raw), day, slot, owner_manifest_sha, now)
    return product, sha256(raw).hexdigest()


def enabled_owner_pin(day, slot):
    """The launcher injects only a manifest-backed scope into the native owner."""
    if slot not in SLOTS or not (raw := os.environ.get("V4_R21_FORMAL_HOURLY_ARCHIVE_SCOPE")):
        return None
    scope = json.loads(raw)
    validate_registration(scope)
    return (scope["owner_manifest_sha256"] if slot in scope["slots"]
            and _start(day, slot) > _instant(scope["effective_at"]) else None)


def validate_registration(scope):
    _require(isinstance(scope, dict) and set(scope) == {"owner_manifest_sha256", "effective_at", "slots"}
             and _sha(scope["owner_manifest_sha256"]) and isinstance(scope["slots"], list)
             and bool(scope["slots"]) and set(scope["slots"]) <= SLOTS
             and len(scope["slots"]) == len(set(scope["slots"])), "REGISTRATION_INVALID")
    _instant(scope["effective_at"])
