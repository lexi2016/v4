import csv
import io
import json
from datetime import datetime
from hashlib import sha256
from types import SimpleNamespace

import pytest

from v4_core.config import V4Config
from v4_core.contracts.workflows import SAFE
from v4_core.runner import stage_a_shared_handoff as handoff, workflow_owner as workflow


DAY, TARGET, STAGE = "2026-12-10", "2026-12-11", "STAGE_1445_1500"
COMPACT, ROLE, PIN = DAY.replace("-", ""), f"stage/{STAGE}", "a" * 64


def at(clock):
    return datetime.fromisoformat(f"{DAY}T{clock}+08:00")


def registered_stage(tmp_path, monkeypatch, *, partial=False, wrong_proof=False, native_incomplete=False):
    config = V4Config(tmp_path, tmp_path / "data", tmp_path / "data/state.db",
                      tmp_path / "data/bars", tmp_path / "logs", api_port=18874, enable_native_workflows=True)
    owner = workflow.WorkflowOwner(config)
    monkeypatch.setattr(workflow, "require_capture_config", lambda *_args, **_kwargs: None)
    monkeypatch.setenv("V4_R21_STAGE_A_SCOPE", json.dumps({
        "stages": [STAGE], "owner_manifest_sha256": PIN, "effective_at": at("09:00:00").isoformat()}))

    count, requested = (295, 298) if partial else (298, 298)
    close = "14:59:00" if partial else "15:00:00"
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(("trade_date", "code", "last_price", "open_price", "high_price", "low_price", "volume",
                     "window_start", "window_end", "update_time", "bar_count", "temporal_cutoff_safe"))
    for i in range(1, count + 1):
        writer.writerow((COMPACT, f"SZ.{i:06d}", 10, 9, 11, 8, 100, f"{DAY} 14:46:00",
                         f"{DAY} {close}", f"{DAY} {close}", 14 if partial else 15, "True"))
    artifact = stream.getvalue().encode()
    raw = {**SAFE, "trade_date": COMPACT, "stage_id": STAGE, "market": "A_SHARE", "run_id": "raw-run",
           "role": "A_SHARE_1MIN_STAGE_1445_1500", "owner": "stage_center", "source_id": "pytdx_hq",
           "status": "PARTIAL_WITH_ROWS" if partial else "READY", "requested_rows": requested, "row_count": count,
           "cutoff_at": "15:00:00", "temporal_cutoff_safe": not partial, "artifact_sha256": sha256(artifact).hexdigest(),
           "manifest_sha256": "b" * 64}
    dispatch = {**SAFE, "RESEARCH_ONLY": True, "schema_version": "stage_center.runner.receipt.v1",
                "trade_date": COMPACT, "stage_id": STAGE, "dispatch_mode": "NATURAL", "runner": "stage_center",
                "recorded_at": at("15:01:46").isoformat(), "write_performed": True, "bundle_id": "bundle",
                "end_to_end_deadline": {"deadline_met": not partial, "natural_verified": not partial,
                    "events": [{"phase": "SCHEDULER_WAKE", "trade_date": COMPACT, "evaluated_at_is_synthetic": False,
                                "wall_time_utc": at("15:00:01").isoformat()},
                               {"phase": "RAW_PUBLISH_COMPLETED", "market": "A_SHARE",
                                "wall_time_utc": at("15:01:43").isoformat()}],
                    "final_receipt": {"receipt_durable": True}}}
    receipt_sha = "c" * 64
    bundle = {**SAFE, "owner": "stage_center", "trade_date": COMPACT, "stage_id": STAGE, "bundle_id": "bundle",
              "markets": {"A_SHARE": {"receipt_sha256": receipt_sha, "artifact_sha256": raw["artifact_sha256"],
                  "run_id": raw["run_id"], "manifest_sha256": raw["manifest_sha256"]}}}
    packet = handoff.build_stage_packet(dispatch, raw, "d" * 64, receipt_sha, artifact, bundle, "e" * 64,
        day=DAY, stage=STAGE, owner_manifest_sha=PIN, now=at("15:01:47"))
    mailbox = config.data_dir / handoff.relative_path(DAY, STAGE)
    mailbox.parent.mkdir(parents=True)
    mailbox.write_text(json.dumps(packet))
    d1 = {f"{i:06d}.SZ": {"name": f"Synthetic {i}"} for i in range(1, 10)}
    if native_incomplete:
        d1["999999.SZ"] = {"name": "Synthetic missing from shared source"}
    group, proof = handoff.stage_group_for_d1(packet, day=DAY, stage=STAGE, owner_manifest_sha=PIN,
                                             now=at("15:01:48"), d1=d1)
    proof = {"status": group["status"], **proof}
    market_counts = {"A": {"eligible_d1_rows": len(d1), "same_window_verified": len(group["candidate_rows"])}}
    source = {**SAFE, "role": ROLE, "trade_date": DAY, "capture_mode": workflow.REAL_CAPTURE,
              "source_timestamp": at(close).isoformat(), "observed_at": at("15:01:48").isoformat(),
              "markets": {"A": group}, "upstream_evidence": {"shared_stage_a": proof, "market_counts": market_counts}}
    native_raw = workflow.json_bytes(source)
    native_sha = sha256(native_raw).hexdigest()
    source_path = owner.inputs / DAY / f"inbox/payloads/{native_sha}.json"
    source_path.parent.mkdir(parents=True)
    source_path.write_bytes(native_raw)
    (owner.inputs / DAY / "manifest.json").write_text(json.dumps({**SAFE, "schema": "v4.native_workflow_inputs.v1",
        "trade_date": DAY, "sources": {ROLE: {"path": f"inbox/payloads/{native_sha}.json", "sha256": native_sha}}}))
    record = owner.publications.publish(DAY, "stage", STAGE, {"stage": STAGE, "markets": {},
        "shared_a_source": {**proof, "raw_artifact_sha256": "f" * 64} if wrong_proof else proof},
        input_sha256=native_sha, observed_at=at("15:01:49").isoformat(), mode="NATURAL", run_id="original")
    calendar = SimpleNamespace(session=lambda *_: True, next_session=lambda *_: SimpleNamespace(date=TARGET),
                               sha256="9" * 64)
    return owner, record, calendar, mailbox


def test_complete_already_bound_a_mailbox_is_carried_as_source_only(tmp_path, monkeypatch):
    owner, original, calendar, _ = registered_stage(tmp_path, monkeypatch)
    receipt = owner.carry_stage7(DAY, stage_publication_id=original["publication_id"],
                                 asof=at("15:02:04"), calendar=calendar)
    product = owner.publications.read(TARGET, "pool", "d1_stage7")
    assert receipt["execution_mode"] == workflow.PREPARED_MODE
    assert product["payload"]["stage_publication_id"] == original["publication_id"]
    lane = product["payload"]["pool"]
    assert lane["status"] == "READY"
    assert lane["source_binding"]["raw_receipt_sha256"] == "c" * 64
    assert lane["source_binding"]["requested_count"] == lane["source_binding"]["source_count"] == 9
    assert lane["source_binding"]["shared_requested_rows"] == lane["source_binding"]["shared_raw_rows"] == 298
    assert {row["symbol"] for row in lane["rows"]} == {f"{i:06d}.SZ" for i in range(1, 10)}
    assert all(row["source_merge_role"] == "SOURCE_ONLY" and row["stage_selection_eligible"] is False
               for row in lane["rows"])


@pytest.mark.parametrize(("scenario", "reason"), [
    ("partial", "D1_STAGE7_SHARED_A_COVERAGE_UNVERIFIED"),
    ("native_incomplete", "D1_STAGE7_SHARED_A_COVERAGE_UNVERIFIED"),
    ("wrong_proof", "D1_STAGE7_SHARED_A_ORIGINAL_PROOF_UNBOUND"),
    ("too_late", "D1_STAGE7_SHARED_A_CARRY_WINDOW_CLOSED"),
    ("packet_after_original", "STAGE_A_HANDOFF_TIMING_INVALID"),
    ("recovery", "D1_STAGE7_EXACT_A_MINUTE_SOURCE_UNAVAILABLE"),
])
def test_unqualified_mailbox_cannot_publish_a_carry(tmp_path, monkeypatch, scenario, reason):
    owner, original, calendar, mailbox = registered_stage(
        tmp_path, monkeypatch, partial=scenario == "partial", wrong_proof=scenario == "wrong_proof",
        native_incomplete=scenario == "native_incomplete")
    if scenario == "packet_after_original":
        value = json.loads(mailbox.read_text())
        value["provided_at"] = at("15:01:50").isoformat()
        mailbox.write_text(json.dumps(value))
    with pytest.raises(ValueError, match=reason):
        owner.carry_stage7(DAY, stage_publication_id=original["publication_id"], calendar=calendar,
                           asof=at("15:04:00" if scenario == "too_late" else "15:02:04"),
                           recovery_sha=original["input_sha256"] if scenario == "recovery" else None)
    assert owner.publications.read(TARGET, "pool", "d1_stage7") is None
