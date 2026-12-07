"""Verify existing v35 HK owner output and stage exact natural-window handoffs."""
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import stat

from v4_core.contracts.workflows import SAFE, SHA256, aware_timestamp
from v4_core.runner.cache_lanes import HK_CACHE_ROLE, verify_hk_model_pit
from v4_core.runner.evidence import DatedInputs, FileEvidence, mapping, require
from v4_core.runner.native_capture import MEMBER_LIMIT, REAL_CAPTURE, STAGING_SCHEMA
from v4_core.runner.plan import CLAIM_WINDOW
from v4_core.runner.schedule import dispatch_evidence_deadline
from v4_core.runner.state import WriterBusy, json_bytes, publish_bytes, writer_lease

CAPTURE_OWNER = "v4_core.hk_original_owner_export"
LEGACY_RELEASE = "v4-r2-20261201-workbench-perfect-pattern-scheduler-r1"
DAILY_SPLIT_RELEASE = "v4-a-daily-symbol-isolation-20261207-4a3f65d50"
DAILY_SPLIT_RELEASE_SHA256 = "d689d5f4033e8f708c33290ea7eb87ecb7571bf050cf933b5cc4a3053e4aeb95"
DAILY_SPLIT_MANIFEST = Path("Library/Application Support/com.lexi.v4.local/candidates") / DAILY_SPLIT_RELEASE / "startup-manifest.json"
OWNER_STATE = Path("Library/Application Support/com.lexi.v35.local/state")
CACHE_STORE = Path("workspace/v3_shared_data/.runtime/data")
CACHE_FILES = {"artifact": "artifact.csv", "manifest": "manifest.json", "receipt": "receipt.json"}
_RUN_ID = re.compile(r"[a-zA-Z0-9_-]{1,120}")


class OriginalOwnerPending(LookupError):
    """The exact original output has not become visible within this window."""


def _safe(record):
    return all(record.get(key) is value for key, value in SAFE.items())


def _read(root, relative):
    path = root / relative
    require(path.resolve() == path and path.is_relative_to(root), "HK_ORIGINAL_OWNER_PATH_UNBOUND")
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        before = os.fstat(stream.fileno())
        require(stat.S_ISREG(before.st_mode) and before.st_uid == os.getuid()
                and not before.st_mode & 0o022 and before.st_size <= MEMBER_LIMIT, "HK_ORIGINAL_OWNER_MEMBER_UNBOUND")
        raw = stream.read(MEMBER_LIMIT + 1)
        after = os.fstat(stream.fileno())
    require((before.st_size, before.st_mtime_ns, before.st_ctime_ns)
            == (after.st_size, after.st_mtime_ns, after.st_ctime_ns) and len(raw) == before.st_size,
            "HK_ORIGINAL_OWNER_MEMBER_CHANGED")
    return raw


def _verify_original_time(finished, start, now, deadline, error):
    require(start <= finished < deadline, error)
    if finished > now:
        raise OriginalOwnerPending("HK_ORIGINAL_OWNER_RECEIPT_AFTER_POLL")


def dispatch_receipt_digest(dispatch):
    """Follow the installed original dispatch ledger's compact canonical bytes."""
    body = {key: value for key, value in dispatch.items() if key != "ledger_sha256"}
    raw = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return sha256(raw).hexdigest()


def panel_fields(dispatch_raw, panel_raw):
    return {"dispatch_receipt": dispatch_raw.decode("utf-8"), "panel_receipt": panel_raw.decode("utf-8"),
            "dispatch_sha256": sha256(dispatch_raw).hexdigest(), "panel_sha256": sha256(panel_raw).hexdigest()}


def verified_dispatch_release(dispatch, day):
    if dispatch.get("release_id") == LEGACY_RELEASE:
        return True
    # The original HK producer remains shared with the A-daily-isolation
    # scheduler. Verify the one reviewed successor's sealed manifest before
    # accepting its dated receipts, without opening an arbitrary receipt path.
    if dispatch.get("release_id") != DAILY_SPLIT_RELEASE or day < "2026-12-08":
        return False
    raw = _read(Path.home(), DAILY_SPLIT_MANIFEST)
    if sha256(raw).hexdigest() != DAILY_SPLIT_RELEASE_SHA256:
        return False
    seal = mapping(json.loads(raw), "HK_ORIGINAL_1720_SHARED_RELEASE_UNBOUND")
    return seal.get("release_id") == DAILY_SPLIT_RELEASE and seal.get("RESEARCH_ONLY") is True and _safe(seal)


def _packed_codes(panel, raw_codes, day):
    """Verify the original owner partition when raw and packed row counts differ."""
    count = panel.get("row_count")
    require(type(count) is int and count > 0, "HK_ORIGINAL_1720_PANEL_ROWS_INVALID")
    if "packed_codes" not in panel and "quarantine" not in panel:
        require(len(raw_codes) == count, "HK_ORIGINAL_1720_PANEL_ROWS_INVALID")
        return raw_codes
    packed = panel.get("packed_codes")
    expected = panel.get("expected_price_codes")
    quarantine = panel.get("quarantine")
    require(isinstance(packed, list) and isinstance(expected, list) and isinstance(quarantine, list)
            and all(isinstance(code, str) for code in (*packed, *expected))
            and all(isinstance(row, dict) and isinstance(row.get("code"), str)
                    and row.get("trade_date") == day.replace("-", "") for row in quarantine),
            "HK_ORIGINAL_1720_PANEL_PARTITION_INVALID")
    packed_set = set(packed)
    isolated = {row["code"] for row in quarantine}
    require(len(packed) == len(packed_set) == count == panel.get("packed_code_count")
            and len(quarantine) == len(isolated) == panel.get("quarantined_code_count")
            and not packed_set & isolated
            and len(expected) == panel.get("expected_code_count") == len(raw_codes)
            and set(expected) == raw_codes == packed_set | isolated,
            "HK_ORIGINAL_1720_PANEL_PARTITION_INVALID")
    return packed_set


def verified_original_bars(day, start, now, source):
    authority = mapping(source.get("original_owner"), "HK_ORIGINAL_PANEL_OWNER_UNBOUND")
    dispatch_raw = authority["dispatch_receipt"].encode("utf-8")
    panel_raw = authority["panel_receipt"].encode("utf-8")
    require(authority == panel_fields(dispatch_raw, panel_raw), "HK_ORIGINAL_PANEL_RECEIPT_SHA_MISMATCH")
    dispatch = mapping(json.loads(dispatch_raw), "HK_ORIGINAL_1720_DISPATCH_INVALID")
    compact = day.replace("-", "")
    require(dispatch.get("ledger_sha256") == dispatch_receipt_digest(dispatch),
            "HK_ORIGINAL_1720_DISPATCH_LEDGER_SHA_MISMATCH")
    require(dispatch.get("slot") == "1720" and dispatch.get("mode") == "LIVE"
            and dispatch.get("status") == "SUCCEEDED" and verified_dispatch_release(dispatch, day)
            and all(dispatch.get(key) == compact for key in ("business_date", "scheduled_date", "target_date"))
            and _safe(dispatch),
            "HK_ORIGINAL_1720_DISPATCH_UNBOUND")
    finished = aware_timestamp(dispatch["finished_at"])
    _verify_original_time(finished, start, now, start + CLAIM_WINDOW, "HK_ORIGINAL_1720_RECEIPT_OUTSIDE_NATURAL_WINDOW")
    matches = [row for row in dispatch["workload_results"] if row.get("workload_id") == "research_panel_daily_hk"]
    require(len(matches) == 1 and matches[0].get("status") == "SUCCEEDED" and _safe(matches[0]),
            "HK_ORIGINAL_1720_WORKLOAD_UNBOUND")
    result = matches[0]["_authoritative_payload"]
    bound = result["lanes"]["HK"]
    require(result.get("target_date") == compact and result.get("lane") == "HK" and result.get("status") == "READY"
            and _safe(result) and bound.get("status") == "READY"
            and bound.get("receipt_bytes") == len(panel_raw) and bound.get("receipt_sha256") == authority["panel_sha256"],
            "HK_ORIGINAL_1720_PANEL_RECEIPT_NOT_CITED")
    panel = mapping(json.loads(panel_raw), "HK_ORIGINAL_PANEL_RECEIPT_INVALID")
    require(panel.get("schema_version") == "v3.macos.research_panel_receipt.v1"
            and panel.get("target_date") == compact and panel.get("lane") == "HK" and panel.get("status") == "READY"
            and _safe(panel) and SHA256.fullmatch(str(panel.get("source_sha256", ""))),
            "HK_ORIGINAL_1720_PANEL_SOURCE_UNBOUND")
    originals = panel["rows"]
    require(isinstance(originals, list) and originals, "HK_ORIGINAL_1720_PANEL_ROWS_INVALID")
    candidates = {}
    for item in originals:
        record = mapping(item, "HK_ORIGINAL_1720_PANEL_ROWS_INVALID")
        code = str(record.get("code", ""))
        require(re.fullmatch(r"HK\.[0-9]{5}", code) and code not in candidates
                and record.get("trade_date") == compact, "HK_ORIGINAL_1720_PANEL_ROWS_INVALID")
        candidates[code] = record
    packed = _packed_codes(panel, set(candidates), day)
    rows = [{"symbol": f"{code[3:]}.HK", "trade_date": day, "market": "HK", "amount": record["turnover"],
             **{key: record[key] for key in ("open", "high", "low", "close", "volume")}}
            for code, record in candidates.items() if code in packed]
    return finished, rows


def _pointer_binding(target, pointer):
    require(pointer.get("owner") == "v3_shared_data" and pointer.get("status") == "READY"
            and isinstance(pointer.get("run_id"), str) and _RUN_ID.fullmatch(pointer["run_id"])
            and SHA256.fullmatch(str(pointer.get("idempotency_key", ""))), "HK_ORIGINAL_1730_CACHE_POINTER_UNBOUND")
    root = f"runs/{target.replace('-', '')}/{HK_CACHE_ROLE}/{pointer['run_id']}"
    refs = {}
    for kind, filename in CACHE_FILES.items():
        path = f"{root}/{filename}"
        digest = pointer.get(f"{kind}_sha256")
        require(pointer.get(f"{kind}_relative") == path and isinstance(digest, str) and SHA256.fullmatch(digest),
                "HK_ORIGINAL_1730_CACHE_PATH_UNBOUND")
        refs[kind] = {"path": path, "sha256": digest}
    return refs


def verified_original_cache(directory, day, target, start, now, source, digest):
    authority = mapping(source.get("original_owner"), "HK_ORIGINAL_CACHE_OWNER_UNBOUND")
    pointer = mapping(authority.get("pointer"), "HK_ORIGINAL_1730_CACHE_POINTER_UNBOUND")
    require(authority.get("pointer_sha256") == sha256(json_bytes(pointer)).hexdigest(),
            "HK_ORIGINAL_1730_CACHE_POINTER_SHA_MISMATCH")
    refs = _pointer_binding(target, pointer)
    content = mapping(source.get("files"), "HK_ORIGINAL_1730_CACHE_BYTES_UNBOUND")
    files = {}
    for kind, ref in refs.items():
        name = ref["path"]
        require(isinstance(content.get(name), str), "HK_ORIGINAL_1730_CACHE_BYTES_UNBOUND")
        raw = content[name].encode("utf-8")
        require(sha256(raw).hexdigest() == ref["sha256"], f"HK_CACHE_{kind.upper()}_SHA_MISMATCH")
        files[name] = (FileEvidence(name, ref["sha256"], raw), None)
    require(set(files) == set(content), "HK_ORIGINAL_1730_CACHE_BYTES_UNEXPECTED")
    entry = {"source_date": day, "target_date": target, **refs}
    inputs = DatedInputs(directory, day, {"hk_cache": entry}, digest, files)
    target_inputs = DatedInputs(directory, target, {}, digest, files)
    verified, rows = verify_hk_model_pit(target_inputs, entry, day)
    finished = aware_timestamp(verified["available_at"])
    _verify_original_time(finished, start, now, dispatch_evidence_deadline(start, "hk_cache_write"),
                          "HK_ORIGINAL_1730_RECEIPT_OUTSIDE_NATURAL_WINDOW")
    require(verified["run_id"] == pointer["run_id"] and aware_timestamp(pointer["updated_at"]) == finished,
            "HK_ORIGINAL_1730_CACHE_POINTER_RECEIPT_MISMATCH")
    manifest = files[refs["manifest"]["path"]][0].json()
    receipt = files[refs["receipt"]["path"]][0].json()
    require(manifest.get("schema_version") == "v3_shared_data.manifest.v1"
            and receipt.get("schema_version") == "v3_shared_data.receipt.v1"
            and receipt.get("owner") == "v3_shared_data", "HK_ORIGINAL_1730_CACHE_SCHEMA_UNBOUND")
    provenance = manifest["provenance"]
    proof = provenance.get("history_resolution_proof")
    require(provenance.get("source_contract") == "tdx_vipdoc_71_day_prob_active"
            and isinstance(proof, str) and proof.isascii() and len(rows) == 100,
            "HK_ORIGINAL_1730_CACHE_MODEL_AUTHORITY_UNBOUND")
    proof_sha = sha256(proof.encode("ascii")).hexdigest()
    require(all(row["history_resolution_identity"] == proof_sha for row in rows),
            "HK_ORIGINAL_1730_CACHE_HISTORY_PROOF_MISMATCH")
    return finished, inputs


def _ingest_source(owner, day, start, now):
    compact = day.replace("-", "")
    dispatch_dir = Path("dispatcher/receipts/live") / compact / "1720"
    matches = []
    folder = owner / dispatch_dir
    if not folder.is_dir():
        raise OriginalOwnerPending("HK_EXACT_1720_OWNER_RECEIPT_UNAVAILABLE")
    for count, path in enumerate(folder.iterdir(), start=1):
        require(count <= 128, "HK_ORIGINAL_1720_RECEIPT_COUNT_EXCEEDED")
        if not re.fullmatch(r"[a-f0-9]{32}\.dispatch-receipt\.json", path.name):
            continue
        raw = _read(owner, dispatch_dir / path.name)
        body = mapping(json.loads(raw), "HK_ORIGINAL_1720_DISPATCH_INVALID")
        if body.get("status") == "SUCCEEDED" and body.get("run_id") == path.name.split(".")[0]:
            matches.append(raw)
    if not matches:
        raise OriginalOwnerPending("HK_EXACT_1720_OWNER_RECEIPT_UNAVAILABLE")
    require(len(matches) == 1, "HK_ORIGINAL_1720_DISPATCH_AMBIGUOUS")
    panel_path = Path("research_panel_daily/receipts") / f"hk-{compact}.json"
    source = {"original_owner": panel_fields(matches[0], _read(owner, panel_path))}
    finished, _ = verified_original_bars(day, start, now, source)
    return source, finished


def _cache_source(owner, day, target, start, now):
    latest = mapping(json.loads(_read(owner, CACHE_STORE / "latest.json")), "HK_ORIGINAL_1730_CACHE_INDEX_INVALID")
    require(latest.get("schema_version") == "v3_shared_data.latest.v1", "HK_ORIGINAL_1730_CACHE_INDEX_INVALID")
    entries = mapping(latest.get("entries"), "HK_ORIGINAL_1730_CACHE_INDEX_INVALID")
    pointer = entries.get(f"{target.replace('-', '')}/{HK_CACHE_ROLE}")
    if pointer is None:
        raise OriginalOwnerPending("HK_EXACT_1730_OWNER_CACHE_UNAVAILABLE")
    pointer = mapping(pointer, "HK_ORIGINAL_1730_CACHE_POINTER_UNBOUND")
    refs = _pointer_binding(target, pointer)
    source = {"original_owner": {"pointer": pointer, "pointer_sha256": sha256(json_bytes(pointer)).hexdigest()},
              "files": {ref["path"]: _read(owner, CACHE_STORE / ref["path"]).decode("utf-8") for ref in refs.values()}}
    finished, _ = verified_original_cache(owner, day, target, start, now, source, "")
    return source, finished


def active_cache_claim(ledger, day, start, now, release, *, attempt_id=None):
    event = ledger.read(day)["events"].get("fixed:1730:hk_cache_write")
    if not event or event["state"] != "RUNNING" or not event["attempts"]:
        raise OriginalOwnerPending("HK_ORIGINAL_1730_NATURAL_CLAIM_UNAVAILABLE")
    attempt = event["attempts"][-1]
    arrived = aware_timestamp(attempt["started_at"])
    spec = event["spec"]
    require(spec["execution_date"] == day and spec["key"] == "fixed:1730:hk_cache_write"
            and aware_timestamp(spec["scheduled_for"]) == start
            and attempt["status"] == "RUNNING" and attempt["execution_mode"] == "NATURAL"
            and (attempt_id is None or attempt["attempt_id"] == attempt_id)
            and attempt["release_sha256"] == release and start <= arrived < start + CLAIM_WINDOW
            and arrived <= now < aware_timestamp(attempt["lease_expires_at"]),
            "HK_ORIGINAL_1730_NATURAL_CLAIM_UNBOUND")
    return arrived


def _check_staged_role(stage, day, role, pin):
    for checked, path in enumerate(stage.iterdir(), 1):
        require(checked <= 512, "HK_ORIGINAL_OWNER_STAGE_SEARCH_LIMIT")
        if (path.suffix != ".json" or not SHA256.fullmatch(path.stem)
                or path.is_symlink() or not path.is_file() or path.stat().st_size > 64 * 1024):
            continue
        raw = _read(stage, Path(path.name))
        body = json.loads(raw)
        if isinstance(body, dict) and body.get("schema") == STAGING_SCHEMA and role in body.get("sources", {}):
            require(body.get("trade_date") == day and sha256(raw).hexdigest() == path.stem,
                    "HK_ORIGINAL_OWNER_STAGE_GENERATION_UNBOUND")
            require(path.stem == pin, "HK_ORIGINAL_OWNER_STAGE_GENERATION_CONFLICT")


def stage_original(owner, home, calendar, slot, now, *, clock=None, claimed_at=None):
    hour, minute = int(slot[:2]), int(slot[2:])
    start = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    deadline = start + CLAIM_WINDOW
    if slot == "1730" and claimed_at is not None:
        require(start <= claimed_at < deadline and claimed_at <= now, "HK_ORIGINAL_1730_NATURAL_CLAIM_UNBOUND")
        deadline = dispatch_evidence_deadline(start, "hk_cache_write")
    require(slot in {"1720", "1730"} and start <= now < deadline, "HK_ORIGINAL_OWNER_OUTSIDE_NATURAL_WINDOW")
    day = now.date().isoformat()
    market = "HK" if slot == "1720" else "HK_CONNECT"
    session = calendar.session(market, day)
    require(session is not None and session.close_at < start, "HK_ORIGINAL_OWNER_MARKET_SESSION_UNBOUND")
    def read_original():
        if slot == "1720":
            return _ingest_source(owner, day, start, now)
        target = calendar.next_session(market, day).date
        return _cache_source(owner, day, target, start, now)

    source, finished = read_original()
    written_at = now if clock is None else clock()
    require(now <= written_at < deadline, "HK_ORIGINAL_OWNER_OUTSIDE_NATURAL_WINDOW")
    role = f"hk/{slot}"
    time = finished.isoformat()
    raw = json_bytes({**source, "trade_date": day, "role": role, "capture_mode": REAL_CAPTURE,
                      "observed_at": time, "source_timestamp": time, **SAFE})
    digest = sha256(raw).hexdigest()
    index = json_bytes({"schema": STAGING_SCHEMA, "trade_date": day, "capture_mode": REAL_CAPTURE,
                        "capture_owner": CAPTURE_OWNER, "sources": {role: {"path": f"{digest}.json", "sha256": digest}},
                        **SAFE})
    pin = sha256(index).hexdigest()
    stage = home / "data" / "native_inputs" / day / "staged"
    lock = stage / ".r16-writer.lock"
    require(stage.resolve() == stage and lock.resolve() == lock and len(raw) <= MEMBER_LIMIT,
            "HK_ORIGINAL_OWNER_STAGE_UNBOUND")
    try:
        with writer_lease(stage, home / "logs", f"native-hk-owner-export-{day}-{slot}") as lease:
            _check_staged_role(stage, day, role, pin)
            payload_path = stage / f"{digest}.json"
            if payload_path.exists():
                require(_read(stage, Path(payload_path.name)) == raw, "HK_ORIGINAL_OWNER_STAGE_COLLISION")
            else:
                publish_bytes(payload_path, raw, lease=lease, expected=None)
            index_path = stage / f"{pin}.json"
            if index_path.exists():
                require(_read(stage, Path(index_path.name)) == index, "HK_ORIGINAL_OWNER_STAGE_COLLISION")
            else:
                require(read_original() == (source, finished), "HK_ORIGINAL_OWNER_SOURCE_GENERATION_CHANGED")
                require(clock is None or now <= clock() < deadline, "HK_ORIGINAL_OWNER_OUTSIDE_NATURAL_WINDOW")
                publish_bytes(index_path, index, lease=lease, expected=None)
    except WriterBusy as exc:
        raise OriginalOwnerPending("HK_ORIGINAL_OWNER_STAGE_BUSY") from exc
    return {"status": "STAGED_EXISTING_OWNER_CAPTURE", "role": role, "trade_date": day, "source_sha256": digest,
            "staging_sha256": pin, "original_observed_at": time, **SAFE}
