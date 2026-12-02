from base64 import b64encode
from datetime import datetime
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.workflows import SAFE
from v4_core.runner import native_capture_scope, native_d1
from v4_core.runner.native_capture import REAL_CAPTURE, STAGING_SCHEMA, collect_native_inputs
from v4_core.runner.state import json_bytes

PRIOR, TARGET = "2026-12-02", "2026-12-03"
NOW = datetime.fromisoformat("2026-12-02T23:36:34+08:00")
LANE = native_d1.TOP200_POOL
HASH = "1" * 64


def binding(monkeypatch, edit_original=lambda _: None):
    rows = [{
        "symbol": f"{600000 + i}.SH", "name": f"Fixture {i + 1}", "rank": i + 1, "exchange": "SSE",
        "source_date": PRIOR, "eligible_for_daily_gain_rank": True, "close": 10 + i / 100,
        "change_pct": 20 - i / 100, "identity_status": "NAME_CONFLICT" if i == 0 else "EXACT_CODE_NAME",
        "historical_pit_eligibility": "CANNOT_CONFIRM",
    } for i in range(200)]
    original = {
        "schema": "v4.a_share.overnight_close_top200_export.v1", "source_date": PRIOR, "observation_date": TARGET,
        "source_generation": "29000e46dd8bec70d08d9642435d747e3b7012762d67d2f557f14fafb5cbc218",
        "rank_basis": "ORIGINAL_CLOSE_GAIN_RANK", "execution_mode": "BACKFILL",
        "RESEARCH_ONLY": True, "FIT": 0, "history_calls": 0, "count": 200, "rows": rows,
        "owner_top200": {"sha256": HASH}, "official_input": {"sha256": HASH}, "rule": {"sha256": HASH}, **SAFE,
    }
    edit_original(original)
    raw = json_bytes(original)
    pin = sha256(raw).hexdigest()
    monkeypatch.setattr(native_d1, "TOP200_SOURCE_SHA256", pin)
    group = {
        "source_contract": native_d1.TOP200_ROLE, "source_drive_file_id": native_d1.TOP200_DRIVE_FILE_ID,
        "signal_date": PRIOR, "target_date": TARGET, "available_at": NOW.isoformat(),
        "source_json_b64": b64encode(raw).decode(), "source_sha256": pin, **SAFE,
    }
    calendar = {
        "prior_session": PRIOR, "target_date": TARGET, "source_sha256": native_d1._TOP200_CALENDAR_SHA256,
        "sessions": [{"trade_date": day, "is_session": True} for day in (PRIOR, TARGET)],
    }
    return {"schema": native_d1.SOURCE_SCHEMA, "calendars": {"A": calendar}, "lanes": {LANE: group}, **SAFE}


@pytest.mark.parametrize(("edit", "reason"), [
    (lambda original: original.update(observation_date=PRIOR), "D1_TOP200_ORIGINAL_CONTRACT_INVALID"),
    (lambda original: original["rows"][1].update(rank=1), "D1_TOP200_ORIGINAL_ROW_INVALID"),
    (lambda original: original["rows"][1].update(symbol="600000.SH"), "D1_TOP200_ORIGINAL_ROW_INVALID"),
    (lambda original: original["rows"].pop(), "D1_TOP200_ORIGINAL_COUNT_MISMATCH"),
])
def test_top200_rejects_invalid_ranked_roster(monkeypatch, edit, reason):
    pools, rejected = native_d1.build_d1(TARGET, binding(monkeypatch, edit), NOW)
    assert not pools
    assert rejected == {LANE: reason}


def test_top200_rejects_wrong_source_digest_and_premature_time(monkeypatch):
    source = binding(monkeypatch)
    source["lanes"][LANE]["source_sha256"] = HASH
    assert native_d1.build_d1(TARGET, source, NOW)[1] == {LANE: "D1_TOP200_SOURCE_IDENTITY_UNBOUND"}
    source = binding(monkeypatch)
    source["lanes"][LANE]["available_at"] = f"{PRIOR}T21:15:00+08:00"
    assert native_d1.build_d1(TARGET, source, NOW)[1] == {LANE: "D1_TOP200_SOURCE_TIME_UNBOUND"}


def test_top200_cannot_be_admitted_as_v192_main_pool(monkeypatch):
    source = binding(monkeypatch)
    source["lanes"]["a_share_main_pool"] = source["lanes"].pop(LANE)
    pools, rejected = native_d1.build_d1(TARGET, source, NOW)
    assert not pools
    assert rejected == {"a_share_main_pool": "D1_SOURCE_ROLE_OR_SESSION_MISMATCH"}


def test_top200_publishes_through_the_existing_prepared_d1_owner(monkeypatch, capture_home):
    config = V4Config.from_env(capture_home, api_port=18874, enable_native_workflows=True)
    staged = config.data_dir / "native_inputs" / TARGET / "staged"
    staged.mkdir(parents=True)
    owner_input = {
        "trade_date": TARGET, "role": "pool/d1", "capture_mode": REAL_CAPTURE,
        "observed_at": NOW.isoformat(), "source_timestamp": NOW.isoformat(), "d1_preparation": True,
        "native_d1_inputs": binding(monkeypatch), **SAFE,
    }
    raw = json_bytes(owner_input)
    body_sha = sha256(raw).hexdigest()
    (staged / f"{body_sha}.json").write_bytes(raw)
    index_raw = json_bytes({
        "schema": STAGING_SCHEMA, "trade_date": TARGET, "capture_mode": REAL_CAPTURE,
        "capture_owner": "test-d1-top200-source",
        "sources": {"pool/d1": {"path": f"{body_sha}.json", "sha256": body_sha}}, **SAFE,
    })
    index_pin = sha256(index_raw).hexdigest()
    (staged / f"{index_pin}.json").write_bytes(index_raw)

    def admit():
        return collect_native_inputs(config, TARGET, staged_pin=index_pin, admit=True, materialize=True,
                                     prepare_d1=True, clock=lambda: NOW)

    prepared = admit()["materialization"]
    assert prepared["counts"] == {LANE: 200}
    assert prepared["publication_id"] == admit()["materialization"]["publication_id"]

    client = TestClient(create_app(config=config, default_ui_compat=True))
    response = client.get("/api/v4/preselection-pools", params={"date": "20261203", "limit": 200})
    assert response.status_code == 200
    payload = response.json()
    assert payload["execution_mode"] == native_d1.PREPARED_MODE
    assert payload["row_count"] == 200
    lane, = payload["pools"]
    assert lane["pool_id"] == LANE and lane["status"] == "PARTIAL_WITH_ROWS"
    assert [row["rank"] for row in lane["rows"]] == list(range(1, 201))
    assert lane["rows"][0]["recommendation_status"] == "WATCH_ONLY"
    assert lane["source_binding"]["source_execution_mode"] == "BACKFILL"
    assert lane["source_binding"]["source_sha256"] == native_d1.TOP200_SOURCE_SHA256


def test_exact_live_home_checks_release_pins_and_12_03_roles(monkeypatch, tmp_path):
    scope = native_capture_scope
    workspace = tmp_path / "candidate"
    runtime = workspace / "runtime_source"
    home = workspace / "home"
    home.mkdir(parents=True, mode=0o700)
    monkeypatch.setattr(scope, "_LIVE_RELEASE", workspace)
    monkeypatch.setattr(scope, "__file__", str(runtime / "v4_core/runner/native_capture_scope.py"))

    files = {}
    config = json_bytes({"schema": "v4.plan_live_web_api.v1", "home": str(home), "port": 18874})
    for name, body in [(scope._LIVE_API_PIN, config), *((name, b"fixture") for name in scope._LIVE_OWNER_FILES)]:
        path = runtime / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        files[name] = sha256(body).hexdigest()
    commit = "a" * 40
    manifest = json_bytes({
        "schema": "v4.plan_candidate_bundle.v1", "track": "r21_isolated_readonly_18874",
        "candidate_commit_sha": commit, "production_switch": "NO_GO", "RESEARCH_ONLY": True,
        "live_api": scope._LIVE_API_PIN, "files": files, **SAFE,
    })
    (runtime / "release_manifest.json").write_bytes(manifest)
    monkeypatch.setenv("V4_CANDIDATE_COMMIT_SHA", commit)
    monkeypatch.setenv("V4_RELEASE_MANIFEST_SHA256", sha256(manifest).hexdigest())
    marker = home / scope.MARKER_NAME
    marker.write_bytes(json_bytes({
        "schema": scope.MARKER_SCHEMA, "purpose": scope.PURPOSE, "workspace": str(workspace),
        "home": str(home), "production_allowed": False,
    }))
    marker.chmod(0o600)

    for role in ("pool/d1", "research/0900", "research/2300"):
        assert scope.require_capture_home(home, TARGET, roles=frozenset({role})) == home
    for rejected in (
        frozenset(), frozenset({"research/0900", "pool/d1"}), frozenset({"research/1600"}),
        frozenset({"announcements/exact"}), frozenset({"workbench/daily"}),
    ):
        with pytest.raises(ValueError, match="CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED"):
            scope.require_capture_home(home, TARGET, roles=rejected)
    with pytest.raises(ValueError, match="CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED"):
        scope.require_capture_home(home, PRIOR, roles=frozenset({"pool/d1"}))
    with pytest.raises(ValueError, match="CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED"):
        scope.require_capture_home(workspace / "other-home", TARGET, roles=frozenset({"pool/d1"}))
    (runtime / "launch/plan_tick.py").write_bytes(b"tampered")
    with pytest.raises(ValueError, match="CAPTURE_LIVE_FILE_DIGEST_MISMATCH"):
        scope.require_capture_home(home, TARGET, roles=frozenset({"pool/d1"}))
