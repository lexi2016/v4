"""Pass an exact naturally published StageCenter A-minute lane to the native owner."""
from datetime import date, datetime
from hashlib import sha256
import json
import os
from pathlib import Path

from infrastructure.owned_io import SafeRoot
from stage_center.raw_store import RawStore

from .stage_a_shared_handoff import MAX_ARTIFACT, MAX_PACKET, STAGES, ZONE, build_stage_packet, relative_path


def deliver_stage_a(config, compact, stage):
    root = os.environ.get("V4_R21_STAGE_A_HOME")
    if not root or stage not in STAGES:
        return None
    home = Path(root)
    if not home.is_absolute() or home.resolve() != home or not (home / "data").is_dir():
        raise ValueError("STAGE_A_DELIVERY_HOME_INVALID")
    from infrastructure.manager_input_attestation import _STAGE_RESEARCH_FILES, _release_manifest

    app = Path(__file__).resolve().parents[1]
    pin = os.environ.get("V4_RELEASE_MANIFEST_SHA256", "")
    _release_manifest(app, os.environ.get("V4_RELEASE_ID", ""), pin, (*_STAGE_RESEARCH_FILES,
        "ops/run_stage_center_nodes.py", "ops/r21_stage_a_delivery.py", "ops/stage_a_shared_handoff.py"),
        manifest_path=os.environ.get("V4_RELEASE_MANIFEST_PATH"))
    raw_root = Path(config["raw_root"])
    owner = RawStore(raw_root)
    raw = owner.verify_latest(compact, stage, "A_SHARE")["verified"]
    bundle = owner.read_verified_bundle(compact, stage)
    files = SafeRoot(raw_root)
    receipt = files.read_bytes(raw["receipt_relative"], max_bytes=2 * 1024 * 1024)
    if sha256(receipt).hexdigest() != raw["receipt_file_sha256"]:
        raise ValueError("STAGE_A_DELIVERY_RAW_RECEIPT_CHANGED")
    artifact = files.read_bytes(raw["artifact_relative"], max_bytes=MAX_ARTIFACT)
    dispatch = SafeRoot(config["receipt_root"]).read_bytes(f"{compact}/{stage}/receipt.json", max_bytes=2 * 1024 * 1024)
    day = date.fromisoformat(compact).isoformat()
    packet = build_stage_packet(json.loads(dispatch), json.loads(receipt), sha256(dispatch).hexdigest(),
        raw["receipt_sha256"], artifact, bundle["receipt"], bundle["receipt_sha256"], day=day, stage=stage,
        owner_manifest_sha=pin, now=datetime.now(ZONE))
    payload = (json.dumps(packet, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode()
    if len(payload) > MAX_PACKET:
        raise ValueError("STAGE_A_DELIVERY_PACKET_TOO_LARGE")
    SafeRoot(home / "data").write_bytes(relative_path(day, stage), payload, require_absent=True)
    return {"status": "DELIVERED", "stage_id": stage, "raw_artifact_sha256": raw["artifact_sha256"],
            "capsule_sha256": sha256(payload).hexdigest()}
