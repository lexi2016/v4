from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path

import pytest

from v4_core.config import V4Config
from v4_core.contracts.workflows import SAFE, ZONE
from v4_core.runner import zsxq_owner_export as export
from v4_core.runner.native_capture import _staged


DAY = "2026-12-02"
AT = datetime(2026, 12, 2, 15, 0, tzinfo=ZONE)
NOW = AT + timedelta(minutes=5)


@pytest.fixture
def artifacts(tmp_path, monkeypatch):
    primary, secondary = sorted(export.GROUPS)
    run = tmp_path / "external_sources/zsxq_hourly/20261202_150000_150000111111"
    fetch = run / "zsxq_recent_topics_fetch_result.json"
    topics = run / "zsxq_recent_topics.json"
    status = tmp_path / (
        "research_module/runtime_outputs/zsxq_hourly/20261202/1500/v35_zsxq_hourly_status_20261202_1500.json"
    )
    objects = {
        fetch: {"mode": export.OWNER_MODE, "ok": True, "success": True, "count": 3, "page_count": 2,
                "groups": [
                    {"group_id": primary, "group_name": "one", "page_count": 1, "deduped_count": 2,
                     "source_has_more": True, "reached_since": False},
                    {"group_id": secondary, "group_name": "two", "page_count": 1, "deduped_count": 1,
                     "source_has_more": False, "reached_since": True},
                ], **SAFE},
        topics: {
            "count": 3, "topics_brief": [
                {"topic_id": "12345", "group": {"group_id": primary}, "owner": {"private": "unused"},
                 "create_time": (AT - timedelta(minutes=10)).isoformat(), "content": "today"},
                {"topic_id": "12346", "group": {"group_id": primary},
                 "create_time": (AT - timedelta(days=1)).isoformat(), "content": "previous"},
                {"topic_id": "12347", "group": {"group_id": secondary},
                 "create_time": (AT + timedelta(minutes=2)).isoformat(), "content": "future"},
            ],
        },
        status: {
            "schema_version": "v3_5.zsxq_hourly_delta.v1", "trade_date": "20261202", "slot": "1500",
            "fetch_ok": True, "source": "zsxq", "write_policy": "read_only", "status": "PARTIAL",
            "latest_run_id": run.name, "fetched_at": AT.isoformat(), "topic_count": 3, "page_count": 2,
            "source_cutoff": (AT + timedelta(seconds=59)).isoformat(),
            "source_since": (AT - timedelta(days=1)).isoformat(),
            "paths": {"fetch_result": str(fetch), "recent_topics": str(topics)}, **SAFE,
        },
    }

    def read(root, name):
        assert root == tmp_path
        key = root / name
        raw = json.dumps(objects[key]).encode()
        return export.OwnerFile(raw, sha256(raw).hexdigest(), AT + timedelta(seconds=22))

    monkeypatch.setattr(export, "_read_owner", read)
    monkeypatch.setattr(export, "_installed_binary_identity", lambda: {"observed_installed_cli_sha256": "a" * 64})
    return tmp_path, objects, status, fetch, topics


def test_archive_has_method_receipts_and_no_process_claims(artifacts):
    root, *_ = artifacts
    receipt = export.export_owner(root, DAY, "1500", NOW)
    assert receipt["status"] == "ARCHIVE_VERIFIED_NO_LIVE_PROMOTION"
    assert receipt["owner_topic_count"] == 3 and receipt["exact_day_bounded_rows"] == 1
    assert receipt["next_role"] == "research/1530"
    assert receipt["provider_completed_page_calls"] == 2
    assert receipt["provider_attempted_calls"] is None
    assert receipt["whole_tree_coverage"] == "UNKNOWN"
    assert receipt["capture_performed"] is False and receipt["exporter_network_calls"] == 0
    assert not list(root.iterdir())


def test_owner_handoff_uses_existing_digest_bound_intake(artifacts, monkeypatch):
    root, *_ = artifacts
    cfg = V4Config.from_env(root / "fixture_home", api_port=18874, enable_native_workflows=True)
    called = []
    monkeypatch.setattr(export, "assert_disk_space", lambda *_: None)
    monkeypatch.setattr(export, "require_capture_config", lambda *args, **kwargs: called.append(kwargs))
    monkeypatch.setattr(export, "window_staged_pin", lambda *_a, **_k: None)
    receipt = export.export_owner(root, DAY, "1500", NOW, cfg=cfg)
    assert receipt["status"] == "STAGED_EXISTING_OWNER_CAPTURE"
    assert receipt["capture_performed"] is False
    assert called == [{"roles": frozenset({"research/1530"})}]
    staged = cfg.data_dir / "native_inputs" / DAY / "staged"
    members, evidence = _staged(staged, receipt["stage_manifest_sha256"], DAY, NOW, frozenset({"research/1530"}))
    source = json.loads(members["research/1530"])
    assert source["status"] == "PARTIAL_WITH_ROWS" and source["stock_master"] == {}
    assert [row["raw_id"] for row in source["source_rows"]] == ["zsxq-12345"]
    assert not any("private" in str(row) for row in source["source_rows"])
    assert evidence["research/1530"]["capture_owner"] == export.ZSXQ_CAPTURE_OWNER
    assert export.export_owner(root, DAY, "1500", NOW, cfg=cfg)["stage_manifest_sha256"] == receipt["stage_manifest_sha256"]


def test_competing_native_owner_index_is_not_replaced(artifacts, monkeypatch):
    root, *_ = artifacts
    cfg = V4Config.from_env(root / "fixture_home", api_port=18874, enable_native_workflows=True)
    monkeypatch.setattr(export, "assert_disk_space", lambda *_: None)
    monkeypatch.setattr(export, "require_capture_config", lambda *_a, **_k: None)
    monkeypatch.setattr(export, "window_staged_pin", lambda *_a, **_k: "f" * 64)
    receipt = export.export_owner(root, DAY, "1500", NOW, cfg=cfg)
    assert receipt["reason"] == "ZSXQ_NATIVE_SLOT_ALREADY_BOUND"
    assert not list((cfg.data_dir / "native_inputs" / DAY / "staged").glob("*.json"))


def test_expired_archive_may_not_be_staged(artifacts, monkeypatch):
    root, *_ = artifacts
    monkeypatch.setattr(export, "require_capture_config", lambda *_a, **_k: pytest.fail("expired archive"))
    receipt = export.export_owner(root, DAY, "1500", AT + timedelta(minutes=30), cfg=object())
    assert receipt["reason"] == "ZSXQ_NATIVE_SLOT_OUTSIDE_FRESH_OWNER_WINDOW"
    assert export._next_role("2300") is None


@pytest.mark.parametrize(
    "target,change,reason",
    [
        ("status", {"production_allowed": True}, "ZSXQ_OWNER_STATUS_BINDING_INVALID"),
        ("status", {"paths": {"fetch_result": "/outside/a", "recent_topics": "/outside/b"}},
         "ZSXQ_OWNER_STATUS_PATH_MISMATCH"),
        ("fetch", {"mode": "omitted"}, "ZSXQ_OWNER_PROVIDER_IDENTITY_UNBOUND"),
        ("fetch", {"count": 1}, "ZSXQ_OWNER_EVIDENCE_COUNTS_MISMATCH"),
    ],
)
def test_owner_handoff_rejects_unbound_provenance(artifacts, target, change, reason):
    root, docs, status, fetch, _ = artifacts
    docs[status if target == "status" else fetch].update(change)
    with pytest.raises(ValueError, match=reason):
        export.export_owner(root, DAY, "1500", NOW)


def test_read_never_follows_symlink(tmp_path):
    accepted = tmp_path / "owner.json"
    accepted.write_text("{}")
    assert export._read_owner(tmp_path, Path(accepted.name)).raw == b"{}"
    bad = tmp_path / "alias.json"
    bad.symlink_to(accepted)
    with pytest.raises(OSError):
        export._read_owner(tmp_path, Path(bad.name))


def test_schedule_uses_next_unexpired_same_date_role():
    assert export.scheduled_owner_slot(DAY, NOW) == "1500"
    assert export.scheduled_owner_slot(DAY, AT + timedelta(minutes=8)) is None
    assert export.scheduled_owner_slot(DAY, NOW + timedelta(days=1)) is None
    assert export.scheduled_owner_slot(DAY, AT.replace(hour=23) + timedelta(minutes=5)) is None
