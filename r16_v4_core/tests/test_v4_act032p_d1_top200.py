from base64 import b64encode
from datetime import datetime
from hashlib import sha256
import json
import shutil

import pytest
from fastapi.testclient import TestClient

from v4_core.api.app import create_app
from v4_core.config import V4Config
from v4_core.contracts.workflows import SAFE
from v4_core.runner import native_capture_scope, native_d1
from v4_core.runner.native_capture import REAL_CAPTURE, STAGING_SCHEMA, collect_native_inputs
from v4_core.runner.state import json_bytes
from test_v4_act032p_session_calendar import native_calendar, pinned_calendar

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


def test_exact_live_home_derives_roles_from_pinned_calendar(monkeypatch, tmp_path, native_calendar):
    scope = native_capture_scope
    workspace = tmp_path / "candidate"
    runtime = workspace / "runtime_source"
    home = workspace / "home"
    home.mkdir(parents=True, mode=0o700)
    monkeypatch.setattr(scope, "_LIVE_CANDIDATES", tmp_path)
    monkeypatch.setattr(scope, "__file__", str(runtime / "v4_core/runner/native_capture_scope.py"))

    class Clock(datetime):
        current = datetime.fromisoformat("2026-12-04T17:20:00+08:00")

        @classmethod
        def now(cls, tz):
            return cls.current.astimezone(tz)

    monkeypatch.setattr(scope, "datetime", Clock)
    files = {}
    config = json_bytes({"schema": "v4.plan_live_web_api.v1", "home": str(home), "port": 18874})
    legacy_roles = json_bytes({"schema": scope.NATIVE_CAPTURE_ROLES_SCHEMA, "home": str(home),
                               "production_switch": "NO_GO", "roles_by_date": {TARGET: ["pool/d1"]}})
    for name, body in [(scope._LIVE_API_PIN, config), (scope.NATIVE_CAPTURE_ROLES_PIN, legacy_roles),
                       (scope._CALENDAR_PIN, native_calendar.raw),
                       (scope.RESEARCH_DAY_BACKFILL_MEMBER, b"sealed-operator"),
                       *((name, b"fixture") for name in scope._LIVE_OWNER_FILES)]:
        path = runtime / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
        files[name] = sha256(body).hexdigest()
    commit = "a" * 40
    manifest = json_bytes({
        "schema": "v4.plan_candidate_bundle.v1", "track": "r21_isolated_readonly_18874",
        "candidate_commit_sha": commit, "production_switch": "NO_GO", "RESEARCH_ONLY": True,
        "live_api": scope._LIVE_API_PIN, "session_calendar": scope._CALENDAR_PIN,
        "native_capture_roles": scope.NATIVE_CAPTURE_ROLES_PIN, "files": files, **SAFE,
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

    today, next_session = "2026-12-04", "2026-12-07"
    regular = frozenset({"research/0900", "workbench/daily", "manager/workbench-research", "review/close",
                         "hk/1720", "hk/1730", "hk/1800"})
    assert scope.require_capture_home(home, today, roles=regular) == home
    assert scope.require_capture_home(home, next_session, roles=frozenset({"pool/d1", "pool/d1_stage7"})) == home
    for day, rejected in (
        (today, {"research/0910"}), (TARGET, {"pool/d1"}), (next_session, {"workbench/daily"}),
        ("2026-12-05", {"pool/d1"}), ("2026-12-08", {"pool/d1"}),
    ):
        with pytest.raises(ValueError, match="CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED"):
            scope.require_capture_home(home, day, roles=frozenset(rejected))
    with pytest.raises(ValueError, match="CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED"):
        scope.require_capture_home(workspace / "other-home", today, roles=frozenset({"pool/d1"}))

    Clock.current = datetime.fromisoformat("2026-12-04T09:00:00+08:00")
    with pytest.raises(ValueError, match="CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED"):
        scope.require_capture_home(home, next_session, roles=frozenset({"pool/d1"}))
    Clock.current = datetime.fromisoformat("2026-12-05T17:20:00+08:00")
    assert scope.require_capture_home(home, "2026-12-05") == home
    with pytest.raises(ValueError, match="CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED"):
        scope.require_capture_home(home, "2026-12-05", roles=regular)
    Clock.current = datetime.fromisoformat("2026-12-07T17:20:00+08:00")
    assert scope.require_capture_home(home, next_session, roles=regular) == home

    archive_pin = "e" * 64
    archive_role = frozenset({scope.RESEARCH_DAY_BACKFILL_ROLE})
    with pytest.raises(ValueError, match="CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED"):
        scope.require_capture_home(home, next_session, roles=archive_role, research_day_archive_sha256=archive_pin)

    policy_path = runtime / scope.NATIVE_CAPTURE_ROLES_PIN
    policy = {
        "schema": scope.NATIVE_CAPTURE_ROLES_SCHEMA, "home": str(home), "production_switch": "NO_GO",
        "roles_by_date": {TARGET: ["pool/d1"], next_session: [scope.RESEARCH_DAY_BACKFILL_ROLE]},
        "research_day_archive_sha256_by_date": {next_session: archive_pin},
    }
    policy_path.write_bytes(json_bytes(policy))

    refreshed = json.loads(manifest)
    refreshed["files"][scope.NATIVE_CAPTURE_ROLES_PIN] = sha256(policy_path.read_bytes()).hexdigest()
    sealed = json_bytes(refreshed)
    (runtime / "release_manifest.json").write_bytes(sealed)
    monkeypatch.setenv("V4_RELEASE_MANIFEST_SHA256", sha256(sealed).hexdigest())

    assert scope.require_capture_home(home, next_session, roles=archive_role,
                                      research_day_archive_sha256=archive_pin) == home
    assert scope.RESEARCH_DAY_BACKFILL_ROLE not in scope._calendar_roles(native_calendar, next_session, Clock.current)
    for day, roles, pin in (
        (next_session, archive_role, None),
        (next_session, archive_role, HASH),
        (next_session, archive_role | {"research/0900"}, archive_pin),
        (next_session, frozenset(), archive_pin),
        (today, archive_role, archive_pin),
    ):
        with pytest.raises(ValueError, match="CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED"):
            scope.require_capture_home(home, day, roles=roles, research_day_archive_sha256=pin)
    Clock.current = datetime.fromisoformat("2026-12-08T10:00:00+08:00")
    assert scope.require_capture_home(home, next_session, roles=archive_role,
                                      research_day_archive_sha256=archive_pin) == home
    with pytest.raises(ValueError, match="CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED"):
        scope.require_capture_home(home, next_session, roles=regular)
    sibling = tmp_path / "one-shot" / "runtime_source"
    shutil.copytree(runtime, sibling)
    owner_policy = json_bytes({
        "schema": scope.RESEARCH_DAY_BACKFILL_OWNER_SCHEMA,
        "home": str(home), "release_sha256": sha256(sealed).hexdigest(),
        "live_api_sha256": refreshed["files"][scope._LIVE_API_PIN],
        "marker_sha256": sha256(marker.read_bytes()).hexdigest(),
    })
    (sibling / scope.RESEARCH_DAY_BACKFILL_OWNER_PIN).write_bytes(owner_policy)
    sibling_release = json.loads(sealed)
    sibling_release["research_day_backfill_owner"] = scope.RESEARCH_DAY_BACKFILL_OWNER_PIN
    sibling_release["files"][scope.RESEARCH_DAY_BACKFILL_OWNER_PIN] = sha256(owner_policy).hexdigest()
    sibling_seal = json_bytes(sibling_release)
    (sibling / "release_manifest.json").write_bytes(sibling_seal)
    with monkeypatch.context() as one_shot:
        one_shot.setattr(scope, "__file__", str(sibling / "v4_core/runner/native_capture_scope.py"))
        one_shot.setenv("V4_RELEASE_MANIFEST_SHA256", sha256(sibling_seal).hexdigest())
        assert scope.require_capture_home(home, next_session, roles=archive_role,
                                          research_day_archive_sha256=archive_pin) == home
        with pytest.raises(ValueError, match="CAPTURE_LIVE_ROLE_SCOPE_UNAUTHORIZED"):
            scope.require_capture_home(home, next_session, roles=regular)
        with pytest.raises(ValueError, match="CAPTURE_LIVE_API_BINDING_INVALID"):
            scope.require_capture_home(tmp_path / "other-candidate" / "home", next_session, roles=archive_role,
                                       research_day_archive_sha256=archive_pin)
        marker_original = marker.read_bytes()
        marker.write_bytes(marker_original + b" ")
        with pytest.raises(ValueError, match="CAPTURE_RESEARCH_DAY_OWNER_MARKER_MISMATCH"):
            scope.require_capture_home(home, next_session, roles=archive_role, research_day_archive_sha256=archive_pin)
        marker.write_bytes(marker_original)
        live_api = runtime / scope._LIVE_API_PIN
        live_api.write_bytes(config + b" ")
        with pytest.raises(ValueError, match="CAPTURE_LIVE_FILE_DIGEST_MISMATCH"):
            scope.require_capture_home(home, next_session, roles=archive_role, research_day_archive_sha256=archive_pin)
        live_api.write_bytes(config)

    (runtime / scope.RESEARCH_DAY_BACKFILL_MEMBER).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="CAPTURE_LIVE_FILE_DIGEST_MISMATCH"):
        scope.require_capture_home(home, next_session, roles=archive_role, research_day_archive_sha256=archive_pin)
    Clock.current = datetime.fromisoformat("2026-12-07T17:20:00+08:00")

    (runtime / scope._CALENDAR_PIN).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="CAPTURE_LIVE_FILE_DIGEST_MISMATCH"):
        scope.require_capture_home(home, next_session, roles=regular)


def test_calendar_scope_keeps_a_and_hk_connect_sessions_separate(native_calendar):
    day = "2026-12-25"
    assert native_calendar.session("A", day) and native_calendar.session("HK_CONNECT", day) is None
    roles = native_capture_scope._calendar_roles(native_calendar, day, datetime.fromisoformat(day + "T17:20:00+08:00"))
    assert {"workbench/daily", "research/0900", "review/close"} <= roles
    assert not ({"manager/workbench-research", "hk/1720", "hk/1730", "hk/1800"} & roles)

    day = "2026-10-02"
    assert native_calendar.session("HK", day) and native_calendar.session("HK_CONNECT", day) is None
    roles = native_capture_scope._calendar_roles(native_calendar, day, datetime.fromisoformat(day + "T17:20:00+08:00"))
    assert "hk/1720" in roles
    assert not ({"manager/workbench-research", "hk/1730", "hk/1800"} & roles)
