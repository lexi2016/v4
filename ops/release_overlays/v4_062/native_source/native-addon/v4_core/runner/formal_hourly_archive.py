"""One handoff contract for the sealed shared publisher and native archive reader."""
from datetime import date, datetime, timedelta
from hashlib import file_digest, sha256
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
_SCOPE_ENV = "V4_R21_FORMAL_HOURLY_ARCHIVE_SCOPE"
_ROLE = "main_formal_hourly_to_native"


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


def _registration():
    if not (setting := os.environ.get(_SCOPE_ENV)):
        return None
    scope = json.loads(setting)
    validate_registration(scope)
    return scope


def _validate_handoff_bytes(value, day, slot, scope):
    if not scope:
        return
    if "current_owner_effective_at" not in scope:
        return
    if _start(day, slot) < _instant(scope["current_owner_effective_at"]):
        body = value
        expected = scope["historical_handoff_sha256"].get(f"{day}/{slot}")
    else:
        body = {key: item for key, item in value.items() if key != "handoff_payload_sha256"}
        expected = value.get("handoff_payload_sha256")
    canonical = (json.dumps(body, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode()
    _require(_sha(expected) and sha256(canonical).hexdigest() == expected, "HANDOFF_SHA_MISMATCH")


def _current_contract(scope, day, slot):
    if scope and "current_owner_contract" in scope and slot in scope["slots"]:
        if _start(day, slot) >= _instant(scope["current_owner_effective_at"]):
            return scope["current_owner_contract"]
    return None


def _original_file(root, relative, expected, limit, *, decode=False):
    """Read exact owner bytes from a registered root without following links."""
    path = Path(root) / relative
    _require(path.resolve() == path, "ORIGINAL_PATH_INVALID")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
        before = os.fstat(handle.fileno())
        _require(stat.S_ISREG(before.st_mode) and before.st_uid == os.getuid() and before.st_nlink == 1
                 and not before.st_mode & 0o022 and 0 < before.st_size <= limit, "ORIGINAL_PATH_INVALID")
        raw = handle.read(limit + 1) if decode else None
        observed = file_digest(handle, "sha256").hexdigest() if raw is None else sha256(raw).hexdigest()
        after = os.fstat(handle.fileno())
        _require((before.st_size, before.st_mtime_ns, before.st_ctime_ns)
                 == (after.st_size, after.st_mtime_ns, after.st_ctime_ns)
                 and (raw is None or len(raw) == before.st_size), "ORIGINAL_PATH_CHANGED")
    _require(observed == expected, "ORIGINAL_SHA_MISMATCH")
    return json.loads(raw) if raw is not None else None


def _compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _verify_original_publication(contract, handoff, proof, day, slot):
    # The role pins the source roots and exact producer contract leaves.
    # Historic manifest SHA text survives solely as capsule provenance.
    completion = proof["completion_witness"]
    release_id = contract["release_id"]
    _require(completion["release_id"] == release_id
             and proof["materializer_sha256"] == contract["materializer_sha256"],
             "ORIGINAL_ROLE_MISMATCH")
    dispatch = _original_file(contract["ledger_root"], completion["receipt_ref"],
                              completion["receipt_sha256"], 16 * 1024 * 1024, decode=True)
    _require(isinstance(dispatch, dict), "ORIGINAL_DISPATCH_UNBOUND")
    signed = {key: item for key, item in dispatch.items() if key != "ledger_sha256"}
    _require(dispatch.get("schema_version") == "v3_5.dispatch.v1" and _safe(dispatch)
             and dispatch.get("ledger_sha256") == completion["ledger_sha256"] == sha256(_compact(signed)).hexdigest()
             and dispatch.get("release_id") == release_id and dispatch.get("mode") == "LIVE"
             and dispatch.get("run_id") == completion["run_id"] and dispatch.get("slot") == slot
             and dispatch.get("receipt_path") == completion["receipt_ref"]
             and dispatch.get("finished_at") == completion["finished_at"]
             and all(dispatch.get(key) == day for key in ("business_date", "scheduled_date", "target_date"))
             and all("hourly_research" in dispatch.get(key, ()) for key in
                     ("selected_workload_ids", "invoked_workload_ids", "started_workload_ids", "succeeded_workload_ids")),
             "ORIGINAL_DISPATCH_UNBOUND")
    matches = [row for row in dispatch["workload_results"] if row.get("workload_id") == "hourly_research"]
    _require(len(matches) == 1 and matches[0].get("status") == "SUCCEEDED"
             and type(matches[0].get("exit_code")) is int and matches[0]["exit_code"] == 0
             and _safe(matches[0]), "ORIGINAL_WORKLOAD_UNBOUND")
    authority = matches[0].get("_authoritative_payload")
    publication = {key: item for key, item in proof.items() if key != "completion_witness"}
    _require(isinstance(authority, dict) and _safe(authority)
             and authority.get("schema_version") == "v3_5.hourly_research_run.v1"
             and authority.get("capture_origin") == ORIGIN and authority.get("status") == "SUCCEEDED"
             and authority.get("hourly_publication") == publication
             and authority.get("payload_path") == proof["artifact_ref"]
             and authority.get("external_source_sha256") == proof["source_input_sha256"],
             "ORIGINAL_WORKLOAD_UNBOUND")
    source = contract["data_root"]
    _original_file(source, f"research/hourly/publication/live/{day}/{slot}.json",
                   sha256(_compact(publication) + b"\n").hexdigest(), 1024 * 1024)
    _original_file(source, proof["receipt_ref"], proof["receipt_sha256"], 2 * 1024 * 1024)
    _original_file(source, proof["artifact_ref"], proof["artifact_sha256"], MAX_ARCHIVE)
    incoming = f"research/incoming/{day}/{slot}.json"
    input_publication = _original_file(source, incoming + ".publication.json", proof["input_publication_sha256"],
                                      2 * 1024 * 1024, decode=True)
    _require(isinstance(input_publication, dict)
             and input_publication.get("owner_code", {}).get("publication_writer_sha256")
             == contract["publication_writer_sha256"], "ORIGINAL_ROLE_MISMATCH")
    original_input = _original_file(source, incoming, proof["source_input_sha256"],
                                    16 * 1024 * 1024, decode=True)
    manifest = original_input.get("source_manifest")
    _require(isinstance(manifest, dict)
             and manifest.get("trade_date") in {day, handoff["trade_date"]}
             and manifest.get("hourly_slot") == slot
             and manifest.get("capture_origin") == handoff["source_origin"]
             and manifest.get("publication_clock_contract") == handoff["publication_clock_contract"]
             and manifest.get("pit_cutoff") == handoff["source_cutoff_at"]
             and manifest.get("original_time_capture") is handoff["source_original_time_capture"]
             and manifest.get("natural_execution_verified") is handoff["source_self_reports_natural_verified"]
             and input_publication.get("source_manifest_sha256")
             == sha256(_compact(manifest) + b"\n").hexdigest(), "ORIGINAL_SOURCE_MANIFEST_UNBOUND")


def _validate_capsule(value, day, slot, owner_manifest_sha, now):
    scope = _registration()
    contract = _current_contract(scope, day, slot)
    _validate_handoff_bytes(value, day, slot, scope)
    start = _start(day, slot)
    compact = day.replace("-", "")
    proof = value.get("shared_publication", {})
    completion = proof.get("completion_witness", {})
    _require(value.get("schema") == SCHEMA and value.get("trade_date") == day and value.get("slot") == slot
             and _safe(value) and value.get("RESEARCH_ONLY") is True and _sha(owner_manifest_sha)
             and _sha(value.get("owner_manifest_sha256"))
             and owner_manifest_sha == (contract["role_sha256"] if contract else value["owner_manifest_sha256"]),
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
    if contract:
        try:
            _verify_original_publication(contract, value, proof, compact, slot)
        except (OSError, AttributeError, KeyError, TypeError, json.JSONDecodeError) as error:
            raise ValueError("FORMAL_HOURLY_ORIGINAL_EVIDENCE_INVALID") from error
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
            "shared_publication": proof,
            **({"source_owner_role_sha256": contract["role_sha256"],
                "source_handoff_reported_manifest_sha256": value["owner_manifest_sha256"],
                "source_handoff_manifest_verified": False}
               if contract else {"source_owner_manifest_sha256": owner_manifest_sha}),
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
    capsule = json.loads(raw)
    _require((json.dumps(capsule, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode() == raw,
             "MAILBOX_NONCANONICAL")
    product = _validate_capsule(capsule, day, slot, owner_manifest_sha, now)
    return product, sha256(raw).hexdigest()


def enabled_owner_pin(day, slot):
    """Select historical enrollment or the current producer role."""
    if slot not in SLOTS or not (scope := _registration()):
        return None
    start = _start(day, slot)
    if slot not in scope["slots"] or start <= _instant(scope["effective_at"]):
        return None
    if "current_owner_effective_at" in scope and start >= _instant(scope["current_owner_effective_at"]):
        if contract := _current_contract(scope, day, slot):
            return contract["role_sha256"]
        return scope["current_owner_manifest_sha256"]
    return scope["owner_manifest_sha256"]


def validate_registration(scope):
    legacy = {"owner_manifest_sha256", "effective_at", "slots"}
    activation = {"current_owner_effective_at", "historical_handoff_sha256"}
    old = activation | {"current_owner_manifest_sha256"}
    role = activation | {"current_owner_contract"}
    _require(isinstance(scope, dict) and set(scope) in (legacy, legacy | old, legacy | role)
             and _sha(scope["owner_manifest_sha256"]) and isinstance(scope["slots"], list)
             and bool(scope["slots"]) and set(scope["slots"]) <= SLOTS
             and len(scope["slots"]) == len(set(scope["slots"])), "REGISTRATION_INVALID")
    enrolled_at = _instant(scope["effective_at"])
    if activation <= scope.keys():
        _require(_instant(scope["current_owner_effective_at"]) > enrolled_at
                 and isinstance(scope["historical_handoff_sha256"], dict)
                 and all(re.fullmatch(r"\d{4}-\d{2}-\d{2}/\d{4}", key) and _sha(value)
                         for key, value in scope["historical_handoff_sha256"].items()), "REGISTRATION_INVALID")
    if old <= scope.keys():
        _require(_sha(scope["current_owner_manifest_sha256"]), "REGISTRATION_INVALID")
    if role <= scope.keys():
        contract = scope["current_owner_contract"]
        _require(isinstance(contract, dict)
                 and set(contract) == {"role", "version", "role_sha256", "release_id", "data_root", "ledger_root",
                                       "materializer_sha256", "publication_writer_sha256"}
                 and contract["role"] == _ROLE and type(contract["version"]) is int and contract["version"] == 1
                 and isinstance(contract["release_id"], str) and bool(contract["release_id"])
                 and all(_sha(contract[key]) for key in ("role_sha256", "materializer_sha256", "publication_writer_sha256"))
                 and all(isinstance(contract[key], str) and Path(contract[key]).is_absolute()
                         and ".." not in Path(contract[key]).parts for key in ("data_root", "ledger_root")),
                 "REGISTRATION_INVALID")
