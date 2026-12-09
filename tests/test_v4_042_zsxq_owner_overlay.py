from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import plistlib
import shutil
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

LIVE_CANDIDATES = Path.home() / "Library/Application Support/com.lexi.v4.local/candidates"
BASE_RELEASE = LIVE_CANDIDATES / "v4-core-act032p-09cf224049bf-live-20261203"
OLD_OVERLAY = LIVE_CANDIDATES / "v4-034-noon-stock-master-20261208"
NEW_OVERLAY = LIVE_CANDIDATES / "v4-042-zsxq-owner-overlay-20261209"
OWNER_DATA_ROOT = Path.home() / "Library/Application Support/com.lexi.v35.local/state/data"
PLIST_PATH = Path.home() / "Library/LaunchAgents/com.lexi.v4.act032p.zsxq-owner-export-20261203.plist"
VENV_PYTHON = Path.home() / "Library/Application Support/com.lexi.v4.local/runtime/venvs/v4-mac/bin/python"


def _active_overlay_dir() -> Path:
    override = os.environ.get("V4_042_TEST_OVERLAY_DIR")
    return Path(override) if override else NEW_OVERLAY


def _load_overlay_module(overlay_dir: Path, name: str = "_v4_042_overlay_loader"):
    loader_path = overlay_dir / "run_zsxq_owner_export_overlay.py"
    spec = importlib.util.spec_from_file_location(name, loader_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _bootstrap_pinned_exporter(monkeypatch: pytest.MonkeyPatch, overlay_dir: Path):
    packet = json.loads((overlay_dir / "owner-overlay.json").read_bytes())
    seal = hashlib.sha256((overlay_dir / "owner-overlay.json").read_bytes()).hexdigest()
    monkeypatch.setenv("V4_CANDIDATE_COMMIT_SHA", packet["base_commit_sha"])
    monkeypatch.setenv("V4_RELEASE_MANIFEST_SHA256", packet["base_release_sha256"])

    # Clean cached modules so each test binds cleanly under supervisor
    for key in list(sys.modules):
        if key == "v4_core" or key.startswith("v4_core."):
            sys.modules.pop(key, None)

    prior_meta = sys.meta_path[:]
    overlay_mod = _load_overlay_module(overlay_dir)
    base_program, loaded_packet = overlay_mod.supervisor(overlay_dir, seal)
    commit, base_seal, calendar_path, calendar_sha = base_program["pinned_exporter"]()

    import v4_core.runner.zsxq_owner_export as zsxq_owner_export
    import v4_core.runner.native_capture as native_capture
    import v4_core.runner.workflow_owner as workflow_owner
    import v4_core.config as v4_config

    return {
        "overlay_mod": overlay_mod,
        "packet": loaded_packet,
        "seal": seal,
        "commit": commit,
        "base_seal": base_seal,
        "calendar_path": calendar_path,
        "calendar_sha": calendar_sha,
        "zsxq": zsxq_owner_export,
        "native_capture": native_capture,
        "workflow_owner": workflow_owner,
        "V4Config": v4_config.V4Config,
        "prior_meta": prior_meta,
    }


def _patch_sandbox_scope(monkeypatch: pytest.MonkeyPatch, env: dict) -> None:
    monkeypatch.setattr(env["zsxq"], "require_capture_config", lambda c, d, *, roles: None)
    monkeypatch.setattr(env["native_capture"], "require_capture_config", lambda c, d, *, roles: None)
    monkeypatch.setattr(env["workflow_owner"], "require_capture_config", lambda c, d, *, roles: None)


def _restore_meta_path(prior_meta):
    sys.meta_path[:] = prior_meta
    for key in list(sys.modules):
        if key == "v4_core" or key.startswith("v4_core."):
            sys.modules.pop(key, None)


def _setup_sandbox_home(tmp_path: Path, day: str) -> Path:
    home = tmp_path / "home"
    for rel in [
        "data/native_inputs",
        f"data/native_inputs/{day}/staged",
        f"data/native_inputs/{day}/inbox/payloads",
        f"data/publications/{day}",
        "logs/writer_assertions",
    ]:
        (home / rel).mkdir(parents=True, exist_ok=True)
    return home


def test_b2_scheduled_owner_slot_tolerates_launchd_jitter_and_fails_closed(monkeypatch: pytest.MonkeyPatch):
    overlay_dir = _active_overlay_dir()
    env = _bootstrap_pinned_exporter(monkeypatch, overlay_dir)
    try:
        zsxq = env["zsxq"]
        zone = zsxq.ZONE
        # Positive: nominal :05 wake, 4.5m jittered wake (:09:30), up to :24:59
        assert zsxq.scheduled_owner_slot("2026-12-09", datetime(2026, 12, 9, 17, 5, 10, tzinfo=zone)) == "1700"
        assert zsxq.scheduled_owner_slot("2026-12-09", datetime(2026, 12, 9, 17, 9, 30, tzinfo=zone)) == "1700"
        assert zsxq.scheduled_owner_slot("2026-12-09", datetime(2026, 12, 9, 17, 24, 59, tzinfo=zone)) == "1700"
        assert zsxq.scheduled_owner_slot("2026-12-09", datetime(2026, 12, 9, 15, 24, 59, tzinfo=zone)) == "1500"

        # Negative fail-closed: before :05, past 25m window, within 1m of next cutoff, wrong day
        assert zsxq.scheduled_owner_slot("2026-12-09", datetime(2026, 12, 9, 17, 4, 59, tzinfo=zone)) is None
        assert zsxq.scheduled_owner_slot("2026-12-09", datetime(2026, 12, 9, 17, 25, 0, tzinfo=zone)) is None
        assert zsxq.scheduled_owner_slot("2026-12-09", datetime(2026, 12, 9, 15, 29, 0, tzinfo=zone)) is None
        assert zsxq.scheduled_owner_slot("2026-12-09", datetime(2026, 12, 10, 17, 5, 10, tzinfo=zone)) is None
    finally:
        _restore_meta_path(env["prior_meta"])


def test_b1_slot_1500_stages_both_1530_and_1600_and_admits_via_native_capture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    overlay_dir = _active_overlay_dir()
    env = _bootstrap_pinned_exporter(monkeypatch, overlay_dir)
    try:
        zsxq = env["zsxq"]
        native_capture = env["native_capture"]
        V4Config = env["V4Config"]

        day = "2026-12-09"
        home = _setup_sandbox_home(tmp_path, day)
        cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)

        # Redirect capture scope fence strictly to sandbox tmp_path (never live home)
        _patch_sandbox_scope(monkeypatch, env)

        assert zsxq._next_role("1500") == "research/1530"
        assert zsxq._target_roles("1500") == ("research/1530", "research/1600")
        assert zsxq._target_roles("1700") == ("research/1800",)

        # Use real on-disk 20261209 15:00 owner drop if available; simulate observed_at <= now < 15:30 cutoff
        now_1505 = datetime(2026, 12, 9, 15, 5, 10, tzinfo=zsxq.ZONE)
        monkeypatch.setattr(
            zsxq,
            "_stock_master_at",
            lambda pubs, d, asof: ({"600519.SH": "贵州茅台"}, {"publication_id": "test", "available_at": "2026-12-09T14:55:00+08:00"}),
        )

        # Normalize owner file availability timestamps to 15:00:05 so 15:05 sandbox replay passes time bound deterministically
        orig_read_owner = zsxq._read_owner

        def bounded_read_owner(root: Path, relative: Path):
            of = orig_read_owner(root, relative)
            return zsxq.OwnerFile(of.raw, of.sha256, datetime(2026, 12, 9, 15, 0, 5, tzinfo=zsxq.ZONE))

        monkeypatch.setattr(zsxq, "_read_owner", bounded_read_owner)

        receipt = zsxq.export_owner(OWNER_DATA_ROOT, day, "1500", now_1505, cfg=cfg)
        assert receipt["status"] == "STAGED_EXISTING_OWNER_CAPTURE"
        assert receipt["next_role"] == "research/1530"

        secondary = receipt.get("secondary_staged_roles") or []
        sec_1600 = next((item for item in secondary if item.get("role") == "research/1600"), None)
        assert sec_1600 is not None and sec_1600["status"] == "STAGED_EXISTING_OWNER_CAPTURE"

        # Admit BOTH 15:30 and 16:00 through real native_capture.collect_window_inputs
        cap_1530 = native_capture.collect_window_inputs(
            cfg,
            datetime(2026, 12, 9, 15, 30, 0, tzinfo=zsxq.ZONE),
            datetime(2026, 12, 9, 15, 30, 5, tzinfo=zsxq.ZONE),
            requested_roles=frozenset({"research/1530"}),
        )
        assert cap_1530["status"] in {"READY", "PARTIAL"}
        assert cap_1530["new_capture_verified"] is True
        assert cap_1530["acquisition_mode"] == "OWNER_DROP_ADMISSION"
        assert cap_1530["stage_manifest_sha256"] == receipt["stage_manifest_sha256"]

        cap_1600 = native_capture.collect_window_inputs(
            cfg,
            datetime(2026, 12, 9, 16, 0, 0, tzinfo=zsxq.ZONE),
            datetime(2026, 12, 9, 16, 0, 5, tzinfo=zsxq.ZONE),
            requested_roles=frozenset({"research/1600"}),
        )
        assert cap_1600["status"] in {"READY", "PARTIAL"}
        assert cap_1600["new_capture_verified"] is True
        assert cap_1600["acquisition_mode"] == "OWNER_DROP_ADMISSION"
        assert cap_1600["stage_manifest_sha256"] == sec_1600["stage_manifest_sha256"]
    finally:
        _restore_meta_path(env["prior_meta"])


def test_b2_jittered_1709_stages_1800_and_admits_via_native_capture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    overlay_dir = _active_overlay_dir()
    env = _bootstrap_pinned_exporter(monkeypatch, overlay_dir)
    try:
        zsxq = env["zsxq"]
        native_capture = env["native_capture"]
        V4Config = env["V4Config"]

        day = "2026-12-09"
        home = _setup_sandbox_home(tmp_path, day)
        cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
        _patch_sandbox_scope(monkeypatch, env)

        now_1709 = datetime(2026, 12, 9, 17, 9, 30, tzinfo=zsxq.ZONE)
        slot = zsxq.scheduled_owner_slot(day, now_1709)
        assert slot == "1700"

        orig_read_owner = zsxq._read_owner
        monkeypatch.setattr(
            zsxq,
            "_read_owner",
            lambda r, rel: zsxq.OwnerFile(
                orig_read_owner(r, rel).raw,
                orig_read_owner(r, rel).sha256,
                datetime(2026, 12, 9, 17, 0, 5, tzinfo=zsxq.ZONE),
            ),
        )
        monkeypatch.setattr(
            zsxq,
            "_stock_master_at",
            lambda pubs, d, asof: ({"600519.SH": "贵州茅台"}, {"publication_id": "test", "available_at": "2026-12-09T17:00:00+08:00"}),
        )

        receipt = zsxq.export_owner(OWNER_DATA_ROOT, day, slot, now_1709, cfg=cfg)
        assert receipt["status"] == "STAGED_EXISTING_OWNER_CAPTURE"
        assert receipt["next_role"] == "research/1800"

        cap_1800 = native_capture.collect_window_inputs(
            cfg,
            datetime(2026, 12, 9, 18, 0, 0, tzinfo=zsxq.ZONE),
            datetime(2026, 12, 9, 18, 0, 5, tzinfo=zsxq.ZONE),
            requested_roles=frozenset({"research/1800"}),
        )
        assert cap_1800["status"] in {"READY", "PARTIAL"}
        assert cap_1800["new_capture_verified"] is True
        assert cap_1800["stage_manifest_sha256"] == receipt["stage_manifest_sha256"]
    finally:
        _restore_meta_path(env["prior_meta"])


def test_negative_stale_observed_skips_secondary_and_tampered_overlay_rejected(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    overlay_dir = _active_overlay_dir()
    env = _bootstrap_pinned_exporter(monkeypatch, overlay_dir)
    try:
        zsxq = env["zsxq"]
        native_capture = env["native_capture"]
        V4Config = env["V4Config"]
        day = "2026-12-09"
        home = _setup_sandbox_home(tmp_path, day)
        cfg = V4Config.from_env(home, api_port=18874, enable_native_workflows=True)
        _patch_sandbox_scope(monkeypatch, env)
        monkeypatch.setattr(
            zsxq,
            "_stock_master_at",
            lambda pubs, d, asof: ({"600519.SH": "贵州茅台"}, {"publication_id": "test", "available_at": "2026-12-09T14:54:00+08:00"}),
        )
        monkeypatch.setattr(
            zsxq,
            "_load",
            lambda root, d, slot, before: (
                [{"topic_id": "12345678", "content": "贵州茅台 600519", "title": "测试", "create_time": "2026-12-09T14:50:00+08:00", "group": {"group_id": "15555851111822"}}],
                {"15555851111822": {"source_name": "小牛研报纪要", "completed_pages": 1, "topic_count": 1, "source_has_more": False, "reached_since": True}},
                {
                    "trade_date": day,
                    "owner_slot": slot,
                    "run_id": "20261209_150000_999999999999",
                    "owner_status": "READY",
                    "owner_fetched_at": "2026-12-09T15:00:05+08:00",
                    "source_cutoff": "2026-12-09T15:00:59+08:00",
                    "observed_at": "2026-12-09T14:54:00+08:00",
                    "owner_topics_sha256": "0" * 64,
                },
                datetime(2026, 12, 9, 15, 0, 59, tzinfo=zsxq.ZONE),
                datetime(2026, 12, 9, 14, 54, 0, tzinfo=zsxq.ZONE),
            ),
        )
        # 14:54 is 36m before 15:30 cutoff (valid for 15:30), but 66m before 16:00 cutoff (> 65m -> skipped fail-closed!)
        receipt = zsxq.export_owner(OWNER_DATA_ROOT, day, "1500", datetime(2026, 12, 9, 15, 5, 10, tzinfo=zsxq.ZONE), cfg=cfg)
        assert receipt["status"] == "STAGED_EXISTING_OWNER_CAPTURE"
        sec = receipt.get("secondary_staged_roles") or []
        assert sec and sec[0]["role"] == "research/1600"
        assert sec[0]["status"] == "SKIPPED_OUTSIDE_FRESH_WINDOW"
        staged_jsons = list((home / f"data/native_inputs/{day}/staged").glob("*.json"))
        # Only primary (data + manifest = 2 files) written, NOT 16:00!
        assert len(staged_jsons) == 2
    finally:
        _restore_meta_path(env["prior_meta"])

    # Tampered overlay member must fail closed with ZSXQ_OWNER_OVERLAY_SHA_MISMATCH,
    # and detached base-release directory must fail closed with ZSXQ_OWNER_OVERLAY_MEMBER_PATH_UNBOUND.
    copy_dir = tmp_path.resolve() / "tampered_overlay"
    shutil.copytree(overlay_dir, copy_dir)
    member = (copy_dir / "members/v4_core/runner/zsxq_owner_export.py").resolve()
    os.chmod(member, 0o600)
    member.write_text(member.read_text(encoding="utf-8") + "\n# tamper\n", encoding="utf-8")
    tamper_mod = _load_overlay_module(copy_dir, name="_v4_042_tampered_loader")
    packet = json.loads((copy_dir / "owner-overlay.json").read_bytes())
    expected_sha = packet["members"]["v4_core.runner.zsxq_owner_export"]["sha256"]
    with pytest.raises(ValueError, match="ZSXQ_OWNER_OVERLAY_SHA_MISMATCH"):
        tamper_mod._bound_bytes(member, expected_sha, tamper_mod.MAX_CODE_BYTES)
    seal = hashlib.sha256((copy_dir / "owner-overlay.json").read_bytes()).hexdigest()
    with pytest.raises(ValueError, match="ZSXQ_OWNER_OVERLAY_MEMBER_PATH_UNBOUND"):
        tamper_mod.supervisor(copy_dir, seal)


def test_launchd_plist_and_seal_cross_consistency():
    overlay_dir = _active_overlay_dir()
    if overlay_dir != NEW_OVERLAY:
        pytest.skip("Cross-consistency targets deployed NEW_OVERLAY")

    plist = plistlib.loads(PLIST_PATH.read_bytes())
    assert plist["ProcessType"] == "Standard"
    assert plist["ProgramArguments"][0] == str(VENV_PYTHON)
    assert plist["ProgramArguments"][1] == "-IBS"
    assert plist["ProgramArguments"][2] == str(NEW_OVERLAY / "run_zsxq_owner_export_overlay.py")

    manifest_raw = (NEW_OVERLAY / "owner-overlay.json").read_bytes()
    manifest = json.loads(manifest_raw)
    manifest_sha = hashlib.sha256(manifest_raw).hexdigest()
    assert plist["EnvironmentVariables"]["V4_ZSXQ_OWNER_OVERLAY_SHA256"] == manifest_sha

    base_manifest_sha = hashlib.sha256((BASE_RELEASE / "runtime_source/release_manifest.json").read_bytes()).hexdigest()
    assert plist["EnvironmentVariables"]["V4_RELEASE_MANIFEST_SHA256"] == base_manifest_sha
    assert manifest["base_release_sha256"] == base_manifest_sha

    export_sha = hashlib.sha256((NEW_OVERLAY / "members/v4_core/runner/zsxq_owner_export.py").read_bytes()).hexdigest()
    backfill_sha = hashlib.sha256((NEW_OVERLAY / "members/v4_core/runner/a_daily_verified_backfill.py").read_bytes()).hexdigest()
    assert manifest["members"]["v4_core.runner.zsxq_owner_export"]["sha256"] == export_sha
    assert manifest["members"]["v4_core.runner.a_daily_verified_backfill"]["sha256"] == backfill_sha

    # Ensure zero __pycache__ / .pyc in NEW_OVERLAY
    assert not list(NEW_OVERLAY.rglob("__pycache__"))
    assert not list(NEW_OVERLAY.rglob("*.pyc"))

    # Execute exact plist ProgramArguments cleanly outside launchd -> must fail closed deterministically with exit 0/NOOP
    proc = subprocess.run(
        plist["ProgramArguments"],
        env={
            "HOME": str(Path.home()),
            "PATH": "/usr/bin:/bin:/usr/sbin:/sbin",
            "TZ": "Asia/Shanghai",
            "V4_CANDIDATE_COMMIT_SHA": plist["EnvironmentVariables"]["V4_CANDIDATE_COMMIT_SHA"],
            "V4_RELEASE_MANIFEST_SHA256": plist["EnvironmentVariables"]["V4_RELEASE_MANIFEST_SHA256"],
            "V4_ZSXQ_OWNER_OVERLAY_LABEL": plist["EnvironmentVariables"]["V4_ZSXQ_OWNER_EXPORT_LABEL"],
            "V4_ZSXQ_OWNER_OVERLAY_SHA256": plist["EnvironmentVariables"]["V4_ZSXQ_OWNER_OVERLAY_SHA256"],
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert proc.returncode == 1
    out = json.loads(proc.stdout.strip())
    assert out["status"] == "NOT_RUN"
    assert out["reason"] == "ZSXQ_OWNER_EXPORT_SUPERVISOR_UNBOUND"
    assert out["exit_disposition"] == "FAILURE"
