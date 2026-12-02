from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys

from fastapi.testclient import TestClient
import pytest

from v4_core.api.app import create_app
from v4_core.api.workbench_formula_groups import APPROVED_FORMULA_SHA256
from v4_core.config import V4Config
from v4_core.publications import NativePublications
from v4_core.runner import native_workbench
from v4_core.runner.state import json_bytes

DAY = "2026-11-30"
TARGET = "2026-12-01"
STOCK = "600173.SH"
PEER = "600960.SH"


def _close_input(*, include_formula=True):
    symbols = [f"{code}.SH" for code in range(600000, 600201)] + [PEER]
    rows = [{"symbol": symbol, "close": 11.0, "reference_pre_close": 10.0, "amount_cny": 100_000} for symbol in symbols]
    rows[-1].update(name="渤海汽车", close=12.0)
    rows[173].update(name="卧龙新能")
    refs = {key: {"sha256": "a" * 64, "provenance": key} for key in ("selector_close", "security_master")}
    if include_formula:
        refs["formula_evaluation"] = {
            "sha256": "b" * 64, "provenance": "verified fixture original formula output", "evaluation_date": DAY,
            "evaluator_sha256": "b" * 64, "adjusted_history_sha256": "a" * 64, "adjustment_sha256": "c" * 64,
        }
        rows[173]["group_states"] = {"b23_entry": "TRUE", "pb2_confirm": "FALSE"}
        rows[-1]["group_states"] = {"b23_entry": "UNKNOWN", "pb2_confirm": "TRUE"}
    history = {
        code: [{"trade_date": DAY, "open": close, "high": close, "low": close, "close": close,
                "volume": 100, "amount_cny": 100_000}]
        for code, close in ((STOCK, 11.0), (PEER, 12.0))
    }
    return {"schema": native_workbench.INPUT_SCHEMA, "source_date": DAY, "observation_date": TARGET,
            "formula_sha256": APPROVED_FORMULA_SHA256, "source_refs": refs, "rows": rows, "history": history}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(native_workbench, "require_capture_config", lambda cfg, day, roles: None)
    return V4Config.from_env(tmp_path, api_port=18874, enable_native_workflows=True)


def _stage(home, payload):
    blob = json_bytes(payload)
    digest = sha256(blob).hexdigest()
    directory = home.data_dir / "native_inputs" / DAY / "staged"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / f"{digest}.json").write_bytes(blob)
    return digest


def _materialize(home, digest):
    return native_workbench.materialize_workbench(home, DAY, digest, clock=datetime.fromisoformat(TARGET + "T00:45:00+08:00"))


def test_workbench_drift_rebuild_reuses_other_stock(home, monkeypatch):
    digest = _stage(home, _close_input())
    first = _materialize(home, digest)
    assert first["history_checkpoints"] == {STOCK: "CREATED", PEER: "CREATED"}
    root = home.data_dir / "workbench_history"
    path = root / STOCK / f"{DAY}-{digest}.json"
    peer = root / PEER / f"{DAY}-{digest}.json"
    expected, peer_mtime = path.read_bytes(), peer.stat().st_mtime_ns
    get_identity = native_workbench.file_identity
    calls = 0

    def identity(current):
        nonlocal calls
        if current == path:
            calls += 1
            if calls == 2:
                path.write_bytes(b"{}")
        return get_identity(current)

    monkeypatch.setattr(native_workbench, "file_identity", identity)
    retry = _materialize(home, digest)
    assert retry["history_checkpoints"] == {STOCK: "REBUILT", PEER: "REUSED"}
    assert retry["publication_id"] == first["publication_id"]
    assert path.read_bytes() == expected
    assert peer.stat().st_mtime_ns == peer_mtime


def test_forever_drifting_history_does_not_abort_good_peer(home, monkeypatch):
    digest = _stage(home, _close_input())
    rebuild = native_workbench._materialize_stock_checkpoint

    def drift(root, day, symbol, rows, source, lease):
        if symbol == STOCK:
            raise native_workbench.HistoryDependencyMoved(f"HISTORY_CHECKPOINT_DEPENDENCY_MOVED:{symbol}")
        return rebuild(root, day, symbol, rows, source, lease)

    monkeypatch.setattr(native_workbench, "_materialize_stock_checkpoint", drift)
    result = _materialize(home, digest)
    assert result["status"] == "PARTIAL"
    assert result["cannot_confirm"] == [f"HISTORY_CHECKPOINT_DEPENDENCY_MOVED:{STOCK}"]
    assert result["history_checkpoints"] == {PEER: "CREATED"}


def test_malformed_history_isolated_from_peer_and_close_roster(home):
    raw = _close_input()
    raw["history"][STOCK][-1]["close"] = 13.0
    result = _materialize(home, _stage(home, raw))
    assert result["status"] == "PARTIAL"
    assert result["cannot_confirm"] == [f"WORKBENCH_HISTORY_OHLC_INVALID:{STOCK}"]
    assert result["history_checkpoints"] == {PEER: "CREATED"}
    record = NativePublications(home.data_dir, home.logs_dir).read(DAY, "workbench", "daily")
    assert record["payload"]["close_reference"][STOCK]["price"] == 11.0
    assert set(record["payload"]["history_sha256"]) == {PEER}


def test_bad_history_index_key_is_quarantined_without_reranking_the_close(home):
    raw = _close_input()
    opaque_key = "../../bad-key"
    raw["history"][opaque_key] = raw["history"][STOCK]
    result = _materialize(home, _stage(home, raw))
    assert result["status"] == "PARTIAL"
    invalid_key_digest = sha256(json_bytes(opaque_key)).hexdigest()
    assert result["cannot_confirm"] == [f"WORKBENCH_HISTORY_SYMBOL_INVALID:{invalid_key_digest}"]
    assert result["history_checkpoints"] == {STOCK: "CREATED", PEER: "CREATED"}
    record = NativePublications(home.data_dir, home.logs_dir).read(DAY, "workbench", "daily")
    assert record["payload"]["top200"][0]["symbol"] == PEER
    assert record["payload"]["eligible_count"] == len(raw["rows"])


def test_required_groups_exact_revision_and_d1_name_api(home):
    digest = _stage(home, _close_input())
    published = _materialize(home, digest)
    assert published["status"] == "READY"
    native = NativePublications(home.data_dir, home.logs_dir)
    native.publish(TARGET, "pool", "d1", {
        "cannot_confirm": [], "pools": {"a_share_main_pool": {
            "market": "A", "rows": [{"symbol": PEER, "name": PEER, "signal_date": "20261130"}],
        }}}, input_sha256="d" * 64, observed_at=TARGET + "T09:25:00+08:00", mode="BACKFILL", run_id="pool-test")
    prefix = f"/api/v4/research/workbench/days/{DAY}"
    revision = published["publication_id"]
    with TestClient(create_app(config=home, default_ui_compat=True)) as api:
        responses = {name: api.get(prefix + name, params={"revision": revision}) for name in
                     ("", "/context", "/observations", "/top200", f"/single-research/{STOCK}",
                      f"/company/{STOCK}", f"/f10/{STOCK}", f"/formula-daily-k/{STOCK}")}
        assert all(r.status_code == 200 for r in responses.values())
        payload = responses[""].json()
        assert payload["formula_groups"]["group_counts"] == {"b23_entry": 1, "pb2_confirm": 1}
        assert [r["symbol"] for r in payload["rows"]] == [STOCK, PEER]
        for name in ("/context", "/observations"):
            related = responses[name].json()
            assert related["generation"] == revision and related["input_sha256"] == digest
        assert responses["/observations"].json()["coverage"]["status"] == "UNKNOWN_MISSING"
        assert api.get(prefix + "/observations", params={"observation_date": "2026-02-30"}).status_code == 422
        ranked = responses["/top200"].json()
        assert ranked["top200_count"] == 200 and ranked["top200"][0]["symbol"] == PEER
        history = api.get("/api/v4/research/workbench/history").json()["days"]
        day_version = next(d for d in history if d["source_date"] == DAY)
        assert day_version["revision"] == native.manifests.active().publication_id
        assert day_version["generation"] == revision
        assert api.get(prefix, params={"revision": day_version["revision"]}).json()["generation"] == revision
        assert api.get(prefix, params={"revision": "f" * 64}).status_code == 404
        pool = api.get("/api/v4/preselection-pools", params={"date": "20261201"}).json()["pools"][0]["rows"][0]
        assert pool["name"] == "渤海汽车" and pool["name_evidence"]["publication_id"] == revision


def test_unavailable_formula_stays_unknown_and_real_top200_retained(home):
    digest = _stage(home, _close_input(include_formula=False))
    result = _materialize(home, digest)
    assert result["status"] == "PARTIAL" and result["top200_count"] == 200
    with TestClient(create_app(config=home, default_ui_compat=True)) as api:
        day = api.get(f"/api/v4/research/workbench/days/{DAY}").json()
        assert day["formula_groups"]["group_counts"] == {"b23_entry": None, "pb2_confirm": None}
        assert day["rows"] == []
    falsified = _close_input(include_formula=False)
    falsified["rows"][0]["group_states"] = {"b23_entry": "TRUE", "pb2_confirm": "TRUE"}
    with pytest.raises(ValueError, match="WORKBENCH_FORMULA_EVIDENCE_UNBOUND"):
        _materialize(home, _stage(home, falsified))


@pytest.mark.parametrize("include_formula", [True, False])
def test_scheduled_workbench_materializes_admitted_native_source(home, include_formula):
    from v4_core.runner.workflow_owner import WorkflowOwner

    value = {**_close_input(include_formula=include_formula), "role": native_workbench.ROLE, "trade_date": DAY,
             "observed_at": DAY + "T16:00:00+08:00", "production_allowed": False,
             "buy_gate_updated": False, "orders_sent": False}
    raw = json_bytes(value)
    digest = sha256(raw).hexdigest()
    target = home.data_dir / "native_inputs" / DAY
    relative = "inbox/payloads/" + digest + ".json"
    path = target / relative
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    (target / "manifest.json").write_bytes(json_bytes({
        "schema": "v4.native_workflow_inputs.v1", "trade_date": DAY, "production_allowed": False,
        "buy_gate_updated": False, "orders_sent": False,
        "sources": {native_workbench.ROLE: {"path": relative, "sha256": digest}},
    }))
    clock = datetime.fromisoformat(DAY + "T16:10:01+08:00")
    result = WorkflowOwner(home).run_date(DAY, asof=clock, mode="NATURAL", run_id="native-wb-test",
                                         scheduled_for=clock, roles=frozenset({native_workbench.ROLE}))
    assert result["status"] == ("READY" if include_formula else "PARTIAL")
    if not include_formula:
        assert result["cannot_confirm"][native_workbench.ROLE] == "WORKBENCH_REQUIRED_FORMULA_GROUPS_UNAVAILABLE"
    assert result["publications"][0]["kind"] == "workbench"
    record = NativePublications(home.data_dir, home.logs_dir).read(DAY, native_workbench.KIND, native_workbench.SLOT)
    assert record["execution_mode"] == "NATURAL"
    assert len(record["payload"]["history_sha256"]) == 2


def test_native_workbench_cli_boots_without_prior_api_import(tmp_path):
    core = Path(__file__).resolve().parents[1]
    result = subprocess.run([
        sys.executable, "-B", "-c", "from v4_core.runner.cli import main; raise SystemExit(main())",
        "materialize-native-workbench", "--home", str(tmp_path), "--date", DAY, "--input-sha256", "a" * 64,
    ], env={**os.environ, "PYTHONPATH": str(core)}, cwd=core, capture_output=True, text=True, timeout=10)
    assert result.returncode == 2, result.stderr
    payload = json.loads(result.stdout)
    assert payload["status"] == "CANNOT_CONFIRM" and payload["reason"].startswith("CAPTURE_")


def test_rank_keeps_exact_percentage_order_before_turnover(home):
    event = _close_input()
    event["rows"][0].update(close=11.000001, amount_cny=1_000_000)
    event["rows"][1].update(close=11.000002, amount_cny=20)
    result = _materialize(home, _stage(home, event))
    native = NativePublications(home.data_dir, home.logs_dir).read(DAY, native_workbench.KIND, native_workbench.SLOT)
    assert result["status"] == "READY"
    assert [r["symbol"] for r in native["payload"]["top200"][:3]] == [PEER, "600001.SH", "600000.SH"]


def test_original_d35c_overlay_binds_source_roster_chart_identity_and_exact_bars(home):
    from v4_core.runner.workbench_original_chart import (
        ORIGINAL_ENGINE_SHA256, ORIGINAL_FORMULA_SHA256, ORIGINAL_MARK_SCHEMA, chart_rows_sha256,
    )

    payload = _close_input()
    payload["history_price_basis"] = "QFQ_ASOF_20261130"
    payload["history_volume_basis"] = "QFQ_EVENT_VOLUME"
    refs = payload["source_refs"]
    refs["history"] = {"sha256": "d" * 64, "provenance": "fixture QFQ"}
    refs["formula_evaluation"].update(numeric_generation="e" * 64, numeric_input_sha256="f" * 64,
                                      numeric_manifest_sha256="1" * 64, numeric_selector_sha256="2" * 64,
                                      parser_sha256=ORIGINAL_ENGINE_SHA256)
    bundle = {
        "schema": ORIGINAL_MARK_SCHEMA, "formula_sha256": ORIGINAL_FORMULA_SHA256,
        "engine_sha256": ORIGINAL_ENGINE_SHA256, "source_date": DAY,
        "generation": "e" * 64, "input_sha256": "f" * 64, "formula_group_sha256": "b" * 64,
        "numeric_manifest": {"sha256": "1" * 64}, "selector": {"sha256": "2" * 64},
        "snapshot": {"sha256": "a" * 64}, "price_basis": payload["history_price_basis"],
        "volume_basis": payload["history_volume_basis"], "historical_PIT": False,
        "RESEARCH_ONLY": True, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False,
        "roster_symbols_sha256": sha256(json.dumps(sorted((STOCK, PEER)), separators=(",", ":")).encode()).hexdigest(),
        "items": {},
    }
    compact = DAY.replace("-", "")
    earlier = {**payload["history"][STOCK][0], "trade_date": "2026-11-27", "volume": 90}
    payload["history"][STOCK].insert(0, earlier)
    for symbol in (STOCK, PEER):
        bars = payload["history"][symbol]
        dates = [row["trade_date"].replace("-", "") for row in bars]
        lines = {key: [{"trade_date": day, "y": point} for day in dates]
                 for key, point in (("白线", "10.1"), ("黄线", "10.2"))}
        bundle["items"][symbol] = {
            "status": "READY", "unresolved_conditions": 0, "source_kind": "DERIVED_BOUND_SELECTOR_PREFIX",
            "source_sha256": "3" * 64, "chart_rows_sha256": chart_rows_sha256(bars),
            "marks": [{"trade_date": compact, "id": 1, "kind": "DRAWICON", "styles": [], "payload": "1", "y": "9.4"}],
            "lines": lines,
        }
    # A valid original bundle for a viewport with one mismatched series leaves that overlay unavailable.
    bundle["items"][PEER]["chart_rows_sha256"] = "4" * 64
    artifact = _stage(home, bundle)
    refs["original_d35c"] = {"sha256": artifact, "provenance": "fixture original main chart"}
    digest = _stage(home, payload)
    result = _materialize(home, digest)
    assert result["status"] == "PARTIAL"
    assert result["cannot_confirm"] == [f"WORKBENCH_D35C_CHART_UNBOUND:{PEER}"]
    with TestClient(create_app(config=home, default_ui_compat=True)) as api:
        base = f"/api/v4/research/workbench/days/{DAY}/formula-daily-k"
        full = api.get(f"{base}/{STOCK}").json()
        cropped = api.get(f"{base}/{STOCK}", params={"limit": 1}).json()
        peer = api.get(f"{base}/{PEER}").json()
        marks = full["original_marks"]
        assert marks["sidecar"]["sha256"] == artifact
        assert marks["lines"]["白线"][-1] == {"trade_date": compact, "y": "10.1"}
        assert marks["lines"]["黄线"][-1] == {"trade_date": compact, "y": "10.2"}
        assert marks["marks"][0]["payload"] == "1"
        for key in ("symbol", "source_date", "generation", "input_sha256", "numeric_manifest",
                    "selector", "snapshot", "formula_group_sha256", "price_basis", "volume_basis"):
            assert marks[key] == full[key]
        assert len(cropped["original_marks"]["lines"]["白线"]) == len(cropped["rows"]) == 1
        assert "original_marks" not in peer and peer["status"] == "READY"
        staged = home.data_dir / "native_inputs" / DAY / "staged" / (artifact + ".json")
        staged.write_bytes(b"{}")
        assert "original_marks" not in api.get(f"{base}/{STOCK}").json()
