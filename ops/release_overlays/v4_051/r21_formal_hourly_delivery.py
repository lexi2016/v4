"""Transfer an already completed official shared archive to the native owner."""
import json
from datetime import date, datetime
from hashlib import sha256
import os
from pathlib import Path

from infrastructure.owned_io import SafeRoot

from .formal_hourly_archive import MAX_ARCHIVE, MAX_HANDOFF, SLOTS, ZONE, build_handoff, relative_path


def _now():
    return datetime.now(ZONE)


def _original(day, slot, ledger_root, source_root, now):
    from infrastructure.manager_input_attestation import _MAIN_RESEARCH_FILES, _release_manifest, read_hourly_attestation

    owner = Path(__file__).resolve().parents[1]
    release_path = os.environ.get("V4_RELEASE_MANIFEST_PATH", "")
    pin = os.environ.get("V4_RELEASE_MANIFEST_SHA256", "")
    release_id = os.environ.get("V4_RELEASE_ID", "")
    _release_manifest(owner, release_id, pin, (*_MAIN_RESEARCH_FILES, "ops/formal_hourly_archive.py",
                      "ops/r21_formal_hourly_delivery.py"), manifest_path=release_path)
    proof = read_hourly_attestation(data_root=source_root, owner_root=owner,
        date=day, slot=slot, mode="LIVE", as_of=now, scheduler_ledger_root=ledger_root,
        owner_manifest_path=release_path, owner_manifest_sha256=pin)
    return proof, pin, source_root


def deliver_for_completion(request, ledger_root, source_root, run_id):
    """Called only after a successful hour-specific dispatch receipt is committed."""
    root = os.environ.get("V4_R21_FORMAL_HOURLY_ARCHIVE_HOME")
    slots = set(os.environ.get("V4_R21_FORMAL_HOURLY_ARCHIVE_SLOTS", "").split(","))
    if not root or request.slot not in slots:
        return None
    if not slots <= SLOTS:
        raise ValueError("FORMAL_HOURLY_DELIVERY_SLOTS_INVALID")
    home = Path(root)
    if not home.is_absolute() or home.resolve() != home or not (home / "data").is_dir():
        raise ValueError("FORMAL_HOURLY_DELIVERY_HOME_INVALID")
    compact, slot = request.business_date, request.slot
    day = date.fromisoformat(compact).isoformat()
    proof, pin, source_root = _original(compact, slot, ledger_root, source_root, _now())
    if proof["completion_witness"]["run_id"] != run_id:
        raise ValueError("FORMAL_HOURLY_ORIGINAL_DISPATCH_RUN_MISMATCH")
    source = SafeRoot(source_root)
    incoming = source.read_bytes(f"research/incoming/{compact}/{slot}.json", max_bytes=16 * 1024 * 1024)
    if sha256(incoming).hexdigest() != proof["source_input_sha256"]:
        raise ValueError("FORMAL_HOURLY_SOURCE_INPUT_SHA_CHANGED")
    archive = source.read_bytes(proof["artifact_ref"], max_bytes=MAX_ARCHIVE)
    payload = build_handoff(proof, json.loads(incoming)["source_manifest"], archive,
                            day=day, slot=slot, owner_manifest_sha=pin, now=_now())
    raw = (json.dumps(payload, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode()
    if len(raw) > MAX_HANDOFF:
        raise ValueError("FORMAL_HOURLY_HANDOFF_TOO_LARGE")
    relative = relative_path(day, slot)
    SafeRoot(home / "data").write_bytes(relative, raw, require_absent=True)
    return {"status": "DELIVERED", "trade_date": day, "slot": slot, "run_id": run_id,
            "archive_sha256": proof["artifact_sha256"], "handoff_sha256": sha256(raw).hexdigest()}
