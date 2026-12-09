"""V4-041 regression tests: domino slot decoupling, Stage7 E2E chain, carry fallback, and LiveOwnerView recovery."""
from __future__ import annotations

import csv
import hashlib
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

APP_ROOT = Path(__file__).resolve().parents[1]
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))
UPSTREAMS = APP_ROOT / "upstreams"
V3_PKG = UPSTREAMS / "v3_shared_data"
for p in (UPSTREAMS, V3_PKG):
    if p.exists() and str(p) not in sys.path:
        sys.path.insert(0, str(p))

import ops.run_stage_center_nodes as rsn
from ops.stage7_shared_store_bridge import (
    STAGE7_POOL_ROLE,
    STAGE7_ROLE,
    export_stage7_preselection_input,
    publish_stage7_chain_from_stage1445,
    publish_stage7_shared_store,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _stage_cfg(tmp_path: Path, **extra) -> dict:
    cfg = {
        "receipt_root": str(tmp_path / "receipts"),
        "raw_root": str(tmp_path / "raw"),
        "selection_root": str(tmp_path / "selection"),
        "candidate_acquisition_root": str(tmp_path / "data"),
        "shared_data_root": str(V3_PKG),
        "node_max_attempts": 3,
        "node_retry_backoff_seconds": 60,
        "node_max_nodes_per_run": 10,
        "node_recovery_defer_before_natural_seconds": 360,
        "node_recovery_slot_timeout_seconds": 5.0,
    }
    cfg.update(extra)
    return cfg


def _mark_settled(cfg: dict, trade_date: str, stage_id: str) -> None:
    p = Path(cfg["receipt_root"]) / trade_date / stage_id / "receipt.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        json.dumps(
            {
                "schema_version": "stage_center.runner.receipt.v1",
                "trade_date": trade_date,
                "stage_id": stage_id,
                "status": "READY",
                "node_outcome": "SETTLED",
                "write_performed": True,
                "production_allowed": False,
                "buy_gate_updated": False,
                "orders_sent": False,
            }
        ),
        encoding="utf-8",
    )


def _mark_all_settled_except(cfg: dict, trade_date: str, unsettled: set[str]) -> None:
    for node in rsn.NODES:
        if node.stage_id and not node.is_prep and node.stage_id not in unsettled:
            _mark_settled(cfg, trade_date, node.stage_id)


def test_imminent_natural_defers_lagging_recovery_across_1459_boundary(tmp_path: Path) -> None:
    cfg = _stage_cfg(tmp_path)
    # 13:00 settled or unsettled in recovery, 14:45 natural cutoff in 60s at 14:59:00
    _mark_all_settled_except(cfg, "20261209", {"STAGE_0945_1030", "STAGE_1445_1500"})
    eval_1459 = datetime(2026, 12, 9, 14, 59, 0, tzinfo=SHANGHAI)
    cands = rsn._node_candidates("20261209", eval_1459, explicit_node=None, config=cfg)
    ids = [n.node_id for n in cands]
    assert "PRECAPTURE_STAGE_1445_1500" in ids
    assert "STAGE_0945_1030" not in ids


def test_natural_node_prioritized_ahead_of_lagging_recovery_at_1500(tmp_path: Path) -> None:
    cfg = _stage_cfg(tmp_path)
    _mark_all_settled_except(cfg, "20261209", {"STAGE_0945_1030", "STAGE_1445_1500"})
    eval_1500 = datetime(2026, 12, 9, 15, 0, 5, tzinfo=SHANGHAI)
    cands = rsn._node_candidates("20261209", eval_1500, explicit_node=None, config=cfg)
    ids = [n.node_id for n in cands]
    assert "STAGE_1445_1500" in ids
    assert "STAGE_0945_1030" in ids
    assert ids.index("STAGE_1445_1500") < ids.index("STAGE_0945_1030")


def test_convergence_rescan_catches_newly_due_natural_node_after_slow_node(tmp_path: Path, monkeypatch) -> None:
    cfg = _stage_cfg(tmp_path)
    _mark_all_settled_except(cfg, "20261209", {"STAGE_0945_1030", "STAGE_1445_1500"})
    # Pretend wake happens at 14:57:00 (recovery 0945_1030 runs), clock crosses 15:00:05 when it returns.
    clocks = iter([
        datetime(2026, 12, 9, 15, 0, 5, tzinfo=SHANGHAI),
        datetime(2026, 12, 9, 15, 0, 5, tzinfo=SHANGHAI),
        datetime(2026, 12, 9, 15, 0, 6, tzinfo=SHANGHAI),
    ])
    dispatched: list[str] = []

    monkeypatch.setattr(
        rsn,
        "_calendar_gate",
        lambda td, markets: {"status": "ELIGIBLE", "trade_date": td, "markets": list(markets), "production_allowed": False, "buy_gate_updated": False, "orders_sent": False},
    )
    monkeypatch.setattr(
        rsn,
        "materialize_candidate",
        lambda c, td, materializer=None: {"status": "READY", "run_id": "prep-1", "production_allowed": False, "buy_gate_updated": False, "orders_sent": False},
    )

    def fake_dispatch(config, trade_date, stage_id, evaluated_at, *, mode, runner=None, precaptures=None):
        dispatched.append(f"{stage_id}:{mode}")
        _mark_settled(config, trade_date, stage_id)
        return {
            "node_id": stage_id,
            "stage_id": stage_id,
            "trade_date": trade_date,
            "status": "READY",
            "node_outcome": "SETTLED",
            "dispatch_mode": mode,
            "write_performed": True,
            "production_allowed": False,
            "buy_gate_updated": False,
            "orders_sent": False,
        }

    monkeypatch.setattr(rsn, "_dispatch_stage", fake_dispatch)
    monkeypatch.setitem(sys.modules, "stage_center.snapshot_recovery", SimpleNamespace(after_natural_nodes=lambda c, td, r: {"status": "NOOP"}))

    res = rsn.run_nodes(
        cfg,
        trade_date="20261209",
        evaluated_at=datetime(2026, 12, 9, 14, 57, 0, tzinfo=SHANGHAI),
        sleep=lambda _s: None,
        clock=lambda: next(clocks, datetime(2026, 12, 9, 15, 0, 6, tzinfo=SHANGHAI)),
    )
    assert any(item == "STAGE_1445_1500:NATURAL" for item in dispatched), f"dispatched={dispatched}"
    assert res["convergence_passes"] >= 2


def test_recovery_slot_timeout_isolated_does_not_block_next_natural_slot(tmp_path: Path, monkeypatch) -> None:
    cfg = _stage_cfg(tmp_path, node_recovery_slot_timeout_seconds=0.15)
    _mark_all_settled_except(cfg, "20261209", {"STAGE_0945_1030", "STAGE_1445_1500"})
    monkeypatch.setattr(
        rsn,
        "_calendar_gate",
        lambda td, markets: {"status": "ELIGIBLE", "trade_date": td, "markets": list(markets), "production_allowed": False, "buy_gate_updated": False, "orders_sent": False},
    )

    class FakeRunner:
        config = SimpleNamespace(receipt_root=Path(cfg['receipt_root']), selection_root=Path(cfg['selection_root']))
        def _receipt_path(self, td, st):
            p = Path(cfg["receipt_root"]) / td / st / "receipt.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            return p

        def _write_receipt(self, payload, td, st):
            p = self._receipt_path(td, st)
            full = {"schema_version": "stage_center.runner.receipt.v1", "runner": "stage_center", **payload, "production_allowed": False, "buy_gate_updated": False, "orders_sent": False}
            p.write_text(json.dumps(full), encoding="utf-8")
            return full

        def due_decisions(self, td, evaluated_at, historical_backfill=False):
            return [SimpleNamespace(status="DUE" if st == "STAGE_1445_1500" else "LATE_CATCHUP_REPLAY", scheduled_at=evaluated_at, trade_date=td, stage_id=st, allow=True, mode="NATURAL" if st == "STAGE_1445_1500" else "RECOVERY", blocking_reason=None) for st in ("STAGE_0945_1030", "STAGE_1445_1500")]

        def _run_one(self, decision):
            if decision.stage_id == "STAGE_0945_1030":
                time.sleep(0.6)
            return {
                "status": "READY",
                "trade_date": decision.trade_date,
                "stage_id": decision.stage_id,
                "markets": {"A_SHARE": {"status": "READY", "selection_status": "READY", "selected_rows": 1}},
                "write_performed": True,
            }

    monkeypatch.setattr(rsn, "_build_runner", lambda c: FakeRunner())
    monkeypatch.setattr(rsn, "materialize_candidate", lambda c, td, materializer=None: {"status": "READY", "production_allowed": False, "buy_gate_updated": False, "orders_sent": False})
    monkeypatch.setitem(sys.modules, "infrastructure.stage_completion_hooks", SimpleNamespace(deliver=lambda **kw: None))
    monkeypatch.setitem(sys.modules, "stage_center.snapshot_recovery", SimpleNamespace(after_natural_nodes=lambda c, td, r: {"status": "NOOP"}))

    res = rsn.run_nodes(cfg, trade_date="20261209", evaluated_at=datetime(2026, 12, 9, 15, 0, 5, tzinfo=SHANGHAI), sleep=lambda _s: None)
    by_stage = {item.get("stage_id"): item for item in res["nodes"] if item.get("stage_id")}
    assert by_stage["STAGE_1445_1500"]["status"] == "READY"
    assert by_stage["STAGE_0945_1030"]["status"] == "CANNOT_CONFIRM"
    assert by_stage["STAGE_0945_1030"].get("slot_timeout_isolated") is True
    assert by_stage["STAGE_0945_1030"].get("first_failed_layer") == "SLOT_TIMEOUT_ISOLATED"


def _sample_stage7_rows(trade_date: str = "20261209") -> list[dict]:
    return [
        {
            "trade_date": trade_date,
            "bar_time": "14:59:00",
            "window_start": f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]} 14:45:00",
            "window_end": f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]} 15:00:00",
            "code": "SZ.000536",
            "name": "闽东电力",
            "open_price": 4.34,
            "high_price": 4.57,
            "low_price": 4.34,
            "last_price": 4.48,
            "volume": 12000.0,
            "temporal_cutoff_safe": True,
        },
        {
            "trade_date": trade_date,
            "bar_time": "15:00:00",
            "window_start": f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]} 14:45:00",
            "window_end": f"{trade_date[:4]}-{trade_date[4:6]}-{trade_date[6:8]} 15:00:00",
            "code": "SH.600519",
            "name": "贵州茅台",
            "open_price": 1500.0,
            "high_price": 1520.0,
            "low_price": 1495.0,
            "last_price": 1510.0,
            "volume": 3400.0,
            "temporal_cutoff_safe": True,
        },
    ]


def test_stage7_e2e_chain_shared_store_pool_and_preselection_input(tmp_path: Path) -> None:
    if not (UPSTREAMS / "review_core" / "stage7_pool.py").is_file() or not (V3_PKG / "shared_data" / "store.py").is_file():
        pytest.skip("local review_core / v3_shared_data upstreams required")
    shared_store = tmp_path / "v3_shared"
    stage7_store = tmp_path / "stage7_store"
    pre_inputs = tmp_path / "preselection_inputs"
    res = publish_stage7_chain_from_stage1445(
        shared_store,
        stage7_store,
        pre_inputs,
        "20261209",
        "20261210",
        _sample_stage7_rows("20261209"),
        upstream_manifest_sha256="a" * 64,
        source_status="PARTIAL_WITH_ROWS",
        shared_package_root=V3_PKG,
        review_core_package_root=UPSTREAMS,
    )
    assert res["status"] == "READY"
    assert res["hop2_shared_store"]["row_count"] == 2
    assert res["hop25_stage7_pool"]["status"] == "READY"
    assert res["hop3_preselection_input"]["status"] == "READY"
    assert res["hop3_preselection_input"]["row_count"] == 2
    man = json.loads((pre_inputs / "20261210/stage7.manifest.json").read_text(encoding="utf-8"))
    assert man["status"] == "STAGE7_TAIL_POOL_READY"
    assert man["source_role"] == "real_d1_stage7_tail_replay"
    assert man["production_allowed"] is False and man["buy_gate_updated"] is False and man["orders_sent"] is False
    with (pre_inputs / "20261210/stage7.csv").open("r", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert [r["symbol"] for r in rows] == ["A.000536", "A.600519"]
    assert all(r["source_merge_role"] == "SOURCE_ONLY" for r in rows)


def test_stage7_bridge_fail_closed_negative_cases(tmp_path: Path) -> None:
    bad_window = _sample_stage7_rows("20261209")
    bad_window[0]["bar_time"] = "14:44:00"
    with pytest.raises(ValueError, match="STAGE7_RAW_ROW_WINDOW_OUT_OF_BOUNDS"):
        publish_stage7_shared_store(tmp_path / "s1", "20261209", bad_window, shared_package_root=V3_PKG)

    bad_cutoff = _sample_stage7_rows("20261209")
    bad_cutoff[0]["temporal_cutoff_safe"] = False
    with pytest.raises(ValueError, match="STAGE7_RAW_ROW_TEMPORAL_CUTOFF_UNSAFE"):
        publish_stage7_shared_store(tmp_path / "s2", "20261209", bad_cutoff, shared_package_root=V3_PKG)

    bad_date = _sample_stage7_rows("20261208")
    with pytest.raises(ValueError, match="STAGE7_RAW_ROW_TRADE_DATE_MISMATCH"):
        publish_stage7_shared_store(tmp_path / "s3", "20261209", bad_date, shared_package_root=V3_PKG)

    # Hop 3 tamper check
    stage7_store = tmp_path / "s7"
    cur = stage7_store / "current" / "20261210" / STAGE7_POOL_ROLE / "current.json"
    cur.parent.mkdir(parents=True, exist_ok=True)
    cur.write_text(json.dumps({
        "trade_date": "20261210",
        "role": STAGE7_POOL_ROLE,
        "status": "READY",
        "artifact_relative": "runs/missing/artifact.json",
        "artifact_sha256": "0" * 64,
        "manifest_sha256": "0" * 64,
        "receipt_sha256": "0" * 64,
        "production_allowed": False,
        "buy_gate_updated": False,
        "orders_sent": False,
    }), encoding="utf-8")
    out = export_stage7_preselection_input(stage7_store, tmp_path / "pre", "20261210")
    assert out["status"] == "CANNOT_CONFIRM"


def test_addon_carry_stage7_shared_store_fallback_positive_and_negative(tmp_path: Path, monkeypatch) -> None:
    """Verify v4-041-hk-stage-addon _carry_stage7_from_verified_shared_store reads shared store cleanly and fails closed on unsafe rows."""
    import importlib.util
    act_src = Path("/Users/lexi/Library/Application Support/com.lexi.v4.local/candidates/v4-core-act032p-09cf224049bf-live-20261203/runtime_source")
    addon_pno = Path("/Users/lexi/Library/Application Support/com.lexi.v4.local/candidates/v4-041-hk-stage-addon-20261209/addon/v4_core/runner/plan_native_owner.py")
    if not act_src.is_dir() or not addon_pno.is_file():
        pytest.skip("local act032p / v4-041 addon required")
    if str(act_src) not in sys.path:
        sys.path.insert(0, str(act_src))
    origin = str(act_src / "v4_core" / "runner" / "plan_native_owner.py")
    spec = importlib.util.spec_from_file_location("v4_core.runner.plan_native_owner", origin)
    mod = importlib.util.module_from_spec(spec)
    sys.modules["v4_core.runner.plan_native_owner"] = mod
    exec(compile(addon_pno.read_bytes(), origin, "exec"), mod.__dict__)

    shared_store = tmp_path / "v3_shared"
    publish_stage7_shared_store(shared_store, "20261209", _sample_stage7_rows("20261209"), shared_package_root=V3_PKG)

    from v4_core.config import V4Config
    from v4_core.contracts.session_calendar import SessionCalendar

    home_dir = tmp_path / "home"
    cfg = V4Config.from_env(home_dir / "data", api_port=18874, enable_native_workflows=True)
    cfg.ensure_dirs()
    scope_file = cfg.data_dir / "native_capture_scope.json"
    scope_file.write_text(json.dumps({
        "schema": "v4.native_capture_scope.v1",
        "dates": {"2026-12-10": ["pool/d1_stage7"]},
    }), encoding="utf-8")

    class FakeTx:
        publication_id = "c" * 64
        def __enter__(self): return self
        def __exit__(self, *a): return False

    published_records = []
    class FakePubs:
        def transaction(self): return FakeTx()
        def publish(self, day, kind, slot, body, **kw):
            rec = {"trade_date": day, "kind": kind, "slot": slot, "payload": body, "execution_mode": kw["mode"], "publication_id": "d" * 64}
            published_records.append(rec)
            return rec

    class FakeCal:
        def session(self, market, d): return None
    # Use real SessionCalendar if available via next_market_session_binding monkeypatch
    monkeypatch.setattr("v4_core.runner.native_d1.next_market_session_binding", lambda d, m, c: {"target_date": "2026-12-10", "signal_date": d})
    monkeypatch.setattr(mod, "require_capture_config", lambda *a, **kw: None)
    monkeypatch.setenv("V3_SHARED_DATA_STORE_ROOT", str(shared_store))

    owner = SimpleNamespace(config=cfg, publications=FakePubs())
    res = mod._carry_stage7_from_verified_shared_store(
        owner, "2026-12-09", "e" * 64, SimpleNamespace(), datetime(2026, 12, 9, 15, 2, 0, tzinfo=SHANGHAI)
    )
    assert res["status"] == "READY"
    assert res["execution_mode"] == "PREPARED_D1"
    assert res["row_count"] == 2
    assert len(published_records) == 1
    assert published_records[0]["payload"]["pool"]["data_origin"] == "VERIFIED_STAGE_CENTER_SHARED_STORE_STAGE7_MINUTES"

    # Negative: missing shared store fails closed
    monkeypatch.setenv("V3_SHARED_DATA_STORE_ROOT", str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="D1_STAGE7_EXACT_A_MINUTE_SOURCE_UNAVAILABLE"):
        mod._carry_stage7_from_verified_shared_store(
            owner, "2026-12-09", "e" * 64, SimpleNamespace(), datetime(2026, 12, 9, 15, 2, 0, tzinfo=SHANGHAI)
        )


def test_offline_18874_live_owner_view_includes_repair_fallback() -> None:
    lov = Path("/Users/lexi/Library/Application Support/com.lexi.v4.local/candidates/v4-041-offline-18874-web-20261209/source/r16_v4_core/v4_core/read_models/live_owner_view.py")
    if not lov.is_file():
        pytest.skip("offline 18874 candidate required")
    txt = lov.read_text(encoding="utf-8")
    assert "repair=True" in txt
    assert "OWNER_RECOVERY_READ_ONLY" in txt


def test_stage7_bridge_accepts_hyphenated_trade_date_and_rejects_mismatch(tmp_path: Path) -> None:
    if not (V3_PKG / "shared_data" / "store.py").is_file():
        pytest.skip("local v3_shared_data required")
    hyph_rows = _sample_stage7_rows("20261209")
    for r in hyph_rows:
        r["trade_date"] = "2026-12-09"
    res = publish_stage7_shared_store(
        tmp_path / "hyph_store", "20261209", hyph_rows, shared_package_root=V3_PKG
    )
    assert res["status"] == "READY"
    assert res["row_count"] == 2

    bad_hyph = _sample_stage7_rows("20261209")
    bad_hyph[0]["trade_date"] = "2026-12-08"
    with pytest.raises(ValueError, match="STAGE7_RAW_ROW_TRADE_DATE_MISMATCH"):
        publish_stage7_shared_store(tmp_path / "bad_hyph_store", "20261209", bad_hyph, shared_package_root=V3_PKG)
