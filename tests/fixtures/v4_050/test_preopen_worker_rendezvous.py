"""The native owner can consume only its exact independent headless attempt."""
from datetime import datetime
from hashlib import sha256

import pytest

from v4_core.contracts.workflows import SAFE
from v4_core.runner import preopen_board_gate as gate
from v4_core.runner.state import json_bytes


DAY = "2026-12-10"
RUN = "0123456789abcdef0123456789abcdef"
RELEASE = "a" * 64
POLICY = "b" * 64
ACTION = {"path": "plan_ledger", "event_key": "fixed:0700:preopen_research", "origin": "NATURAL_ADMITTED_OWNER"}
STARTED = "2026-12-10T07:00:05+08:00"
FINISHED = "2026-12-10T07:00:29+08:00"


def at(value):
    return datetime.fromisoformat(value)


@pytest.fixture
def packet(tmp_path, monkeypatch):
    policy = {"policy_sha256": POLICY, "helper_sha256": "c" * 64, "renderer_sha256": "d" * 64}
    identity = {"observation_date": DAY, "window": "0700", "attempt_id": RUN, "release_manifest_sha256": RELEASE}
    scope = tmp_path / "preopen_natural_renderer" / DAY
    scope.mkdir(parents=True, mode=0o700)
    scope.parent.chmod(0o700)
    path = scope / f"{RUN}.json"
    result = {"observation_date": DAY, "source_date": "2026-12-09", "composite_publication_id": "d"*64,
              "status": "PASS_WITH_STAGE7_GAP",
              "checks": {"d35c": {"status": "PASS", "bars": 120, "marks": 282, "overlay_status": "READY",
                                   "painted": {"white": 446, "yellow": 459}, "generation": "e"*64},
                         "perfect_group": {"status": "PASS", "count": 178, "original_links": 3},
                         "stage7": {"status": "GAP_ONLY", "reason": "D1_STAGE7_SHARED_REPLAY_DISPLAY_ONLY",
                                    "rows": 502, "sampled_rows": 3, "source_sha256": "f"*64}}}
    value = {"schema": "v4.preopen_natural_renderer_receipt.v1", "origin": "NATURAL_DELEGATED_OBSERVER",
        "plan_ref": ACTION, "policy_sha256": POLICY, "helper_sha256": "c" * 64, "renderer_sha256": "d" * 64,
        "started_at": STARTED, "finished_at": FINISHED, "result": result, **identity,
        "history": {"source_date": "2026-12-09", "composite_publication_id": "d"*64, "sha256": "b"*64},
        "broker": {"forwarded": 60, "refused": 9, "responses": 60, "redirects": 0,
                   "provenance_rejections": 0, "received": 69, "response_bytes": 486322},
        "RESEARCH_ONLY": True, **SAFE}
    now = at("2026-12-10T07:00:31+08:00")
    monkeypatch.setattr(gate, "_now", lambda: now)
    deadline = at("2026-12-10T07:02:00+08:00")
    monkeypatch.setattr(gate, "_bound_plan", lambda *_args, **_kw: (
        deadline, {"started_at": "2026-12-10T07:00:02+08:00"}))
    return tmp_path, policy, identity, path, value


def test_exact_natural_helper_proof_remains_a_gap_and_binds_whole_bytes(packet):
    logs, policy, identity, path, value = packet
    raw = json_bytes(value)
    path.write_bytes(raw)
    path.chmod(0o600)
    result = gate.read_natural_renderer_result(logs, ACTION, identity, policy)
    assert result["status"] == "PASS_WITH_STAGE7_GAP"
    assert result["checks"]["stage7"]["reason"] == "D1_STAGE7_SHARED_REPLAY_DISPLAY_ONLY"
    assert result["renderer_evidence"]["receipt_sha256"] == sha256(raw).hexdigest()
    assert result["renderer_evidence"]["finished_at"] == FINISHED


@pytest.mark.parametrize(("field", "bad"), [
    ("origin", "CONTROLLED_REPLAY"), ("attempt_id", "other-attempt"), ("policy_sha256", "0" * 64),
    ("renderer_sha256", "0" * 64), ("release_manifest_sha256", "5" * 64),
    ("finished_at", "2026-12-10T07:02:00+08:00"), ("finished_at", "2026-12-10T07:01:00+08:00"),
    ("started_at", "2026-12-10T07:00:01+08:00"), ("RESEARCH_ONLY", False),
])
def test_old_controlled_wrong_release_future_or_late_helper_proof_fails_closed(packet, field, bad):
    logs, policy, identity, path, value = packet
    path.write_bytes(json_bytes({**value, field: bad}))
    path.chmod(0o600)
    with pytest.raises(ValueError, match="PREOPEN_NATURAL_RENDERER_"):
        gate.read_natural_renderer_result(logs, ACTION, identity, policy)


def test_missing_worker_receipt_waits_and_symlinks_are_never_consumed(packet):
    logs, policy, identity, path, value = packet
    assert gate.read_natural_renderer_result(logs, ACTION, identity, policy) is None
    alternative = logs / "other.json"
    alternative.write_bytes(json_bytes(value))
    path.symlink_to(alternative)
    with pytest.raises(ValueError, match="PREOPEN_NATURAL_RENDERER_"):
        gate.read_natural_renderer_result(logs, ACTION, identity, policy)


@pytest.mark.parametrize(("field", "bad"), [
    ("history", {"source_date": "2026-12-09", "composite_publication_id": "1"*64, "sha256": "2"*64}),
    ("broker", {"forwarded": 60, "provenance_rejections": 1}),
    ("result", {"observation_date": DAY, "status": "PASS_WITH_STAGE7_GAP",
                "checks": {"d35c": {"status": "PASS"}, "perfect_group": {"status": "PASS"},
                           "stage7": {"status": "GAP_ONLY"}}}),
])
def test_mailbox_cannot_confirm_picture_without_same_composite_and_actual_rendering(packet, field, bad):
    logs, policy, identity, path, value = packet
    path.write_bytes(json_bytes({**value, field: bad}))
    path.chmod(0o600)
    with pytest.raises(ValueError, match="PREOPEN_NATURAL_RENDERER_"):
        gate.read_natural_renderer_result(logs, ACTION, identity, policy)
