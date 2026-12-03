"""Verify that HK chart and manager read the same checkpoint and that unknowns stay explicit."""
from dataclasses import asdict
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from test_v4_act032p_session_calendar import pinned_calendar
from v4_core.api.routes_research import _manager_display_stock
from v4_core.contracts.workbench import HK_HISTORY_BASIS, HK_TENCENT_HISTORY_BASIS, SAFETY_FLAGS
from v4_core.publications import NativePublications
from v4_core.read_models.workbench_native import native_hk_daily_chart
from v4_core.runner import native_workbench
from v4_core.runner.workflow_owner import WorkflowOwner


def test_unified_hk_chart_and_manager_use_same_published_checkpoints(tmp_path, monkeypatch, pinned_calendar):
    data = tmp_path / "data"
    logs = tmp_path / "logs"
    cfg = SimpleNamespace(base_dir=tmp_path, data_dir=data, logs_dir=logs, min_free_gib=0)
    monkeypatch.setattr(native_workbench, "require_capture_config", lambda *_a, **_k: None)
    native = NativePublications(data, logs)
    day, previous = "2026-12-01", "2026-11-30"
    now = datetime.fromisoformat(day + "T15:00:00+08:00")
    catalog = [f"{i:05d}.HK" for i in range(1, 101)]
    group = {"status": "READY", "source_binding": {"role": "HK_CONNECT_D1_TOP100_0_2", "signal_date": previous},
             "rows": [{"symbol": symbol, "name": symbol} for symbol in catalog]}

    def publish(kind, slot, payload, digest):
        return native.publish(day, kind, slot, payload, input_sha256=digest * 64,
                              observed_at=now.isoformat(), mode="BACKFILL", run_id=slot, executed_at=now.isoformat())

    publish("pool", "d1", {"pools": {"hk_connect_pool": group}}, "a")
    authority = publish("announcements", "connect-membership", {"membership_effective_date": day,
        "providers": {k: {"members": catalog} for k in ("SSE", "SZSE")}}, "b")
    market = publish("workbench", "market-context", {"us_issuer_observations": {"rows": [{
        "us_symbol": "TEST", "hk_symbol": catalog[0], "name": "TEST", "quote": {
            "change_pct": 2, "close": 10, "trade_date": previous}}]}}, "c")
    last = date.fromisoformat(previous)
    start = (last - timedelta(days=120)).isoformat()
    sessions = pinned_calendar.session_window("HK", start, previous)
    full = [{"trade_date": session, "open": 4, "high": 10, "low": 3, "close": 4, "adjusted_close": 2,
             "volume": 100} for session in sessions[-61:]]
    full[-1]["volume"] = 200
    calendar_ref = {"path": f"{pinned_calendar.sha256}.json", "sha256": pinned_calendar.sha256,
                    "provenance": "archived exchange calendar fixtures"}
    staged = data / "native_inputs" / day / "staged"
    staged.mkdir(parents=True)
    (staged / calendar_ref["path"]).write_bytes(pinned_calendar.raw)
    contexts = {market: pinned_calendar.date_context(market, now, observation_session=day)
                for market in ("HK", "HK_CONNECT")}
    source = {"schema": native_workbench.HK_INPUT_SCHEMA_V2,
        "observation_date": day, "source_date": previous, "captured_at": now.isoformat(),
        "source_timestamp": contexts["HK"].source_close_at,
        "date_context": {market: asdict(context) for market, context in contexts.items()},
        "source_refs": {"calendar": calendar_ref},
        "calendar": {"sessions": sessions, "sha256": pinned_calendar.sha256,
                     "source_url": pinned_calendar.authority_url("HK", previous)},
        "securities": [
            {"symbol": symbol, "source_sha256": "e" * 64, "data_currency": "HKD", "adjustment": HK_HISTORY_BASIS,
             "source_url": "https://query1.finance.yahoo.com/chart", "bars": bars}
            for symbol, bars in ((catalog[0], full), (catalog[1], full[-24:]))
        ], **SAFETY_FLAGS}
    result = native_workbench._materialize_hk_workbench(cfg, day, source, "f" * 64, now)
    assert result["core_chart_count"] == 2 and result["window_gaps"] == {catalog[1]: "HK_WORKBENCH_EXACT_61_SESSIONS_UNAVAILABLE"}
    chart = native_hk_daily_chart(SimpleNamespace(native=native), previous, catalog[0], 120)
    assert chart["input_sha256"] == "f" * 64 and chart["rows"][-1]["close"] == 4
    short = native_hk_daily_chart(SimpleNamespace(native=native), previous, catalog[1], 120)
    assert len(short["rows"]) == 24 and short["window_limit"]
    owner = WorkflowOwner(cfg)
    input_refs = {"schema": "v4.native_workbench_manager_input.v1", "observed_at": now.isoformat(),
                  "hk_history_publication_id": result["publication_id"],
                  "membership_publication_id": authority["publication_id"],
                  "market_context_publication_id": market["publication_id"]}
    plan = owner._workbench_manager(day, "workbench-research", input_refs, now)
    oversold = plan["lanes"]["oversold"]
    assert oversold["coverage"]["assessed_count"] == 1 and oversold["coverage"]["unassessed_count"] == 99
    assert oversold["rows"][0]["decision"] == "SELECTED"
    assert oversold["rows"][0]["metrics"]["max_high_60"] == "10.0"
    assert plan["lanes"]["us_mapping"]["rows"][0]["decision"] == "OBSERVATION_ONLY"
    assert plan["workbench_bindings"]["hk_history"] == chart["generation"]


def test_tencent_forward_adjusted_capture_preserves_one_series_and_anchor():
    day = "2026-11-30"
    source = {"adjustment": HK_TENCENT_HISTORY_BASIS, "volume_unit": "TENCENT_REPORTED_VOLUME",
              "provider_series_key": "qfqday",
              "data_currency": "HKD", "source_sha256": "e" * 64, "anchor_close": 7.6000001,
              "source_url": "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param=hk00001%2Cday%2C2026-08-03%2C2026-11-30%2C100%2Cqfq",
              "bars": [{"trade_date": day, "open": 7.3, "high": 8, "low": 7.2, "close": 7.6,
                        "adjusted_close": 7.6, "volume": 400}]}
    assert native_workbench._hk_source_profile(source, "00001.HK", day) == (
        HK_TENCENT_HISTORY_BASIS, "TENCENT_REPORTED_VOLUME")
    actual, quarantined = native_workbench._hk_checkpoint_rows(source, [day])
    assert actual[0]["close"] == 7.6 and actual[0]["volume"] == 400 and not quarantined
    with pytest.raises(ValueError, match="ANCHOR_CLOSE_MISMATCH"):
        native_workbench._hk_checkpoint_rows({**source, "anchor_close": 7.61}, [day])


def test_manager_display_preserves_bound_membership_and_labels_us_return():
    date, cutoff = "20261201", "2026-12-01T15:50:00+08:00"
    row = {"symbol": "09988.HK", "membership_status": "IN",
           "membership": {"verification": "VERIFIED", "eligible": True, "sha256": "a" * 64,
           "owner": "native", "effective_from": date, "effective_through": date, "available_at": cutoff}}
    assert _manager_display_stock(row, "OVERSOLD", date=date, cutoff=cutoff)["membership_status"] == "IN"
    stale = _manager_display_stock(row, "OVERSOLD", date="20261202", cutoff=cutoff)
    assert stale["membership_status"] is None and stale["lane_decisions"]["OVERSOLD"][0]["membership_status"] is None
    assert _manager_display_stock(row, "OVERSOLD", date=date, cutoff=None)["membership_status"] is None
    mapping = {**row, "relation_type": "SAME_ISSUER_CROSS_LISTING",
               "quote": {"trade_date": "2026-11-30", "currency": "USD", "change_pct": -1.84}}
    display = _manager_display_stock(mapping, "US_MAPPING", date=date, cutoff=cutoff)
    assert display["changed"] == "美股 2026-11-30 收盘 -1.84%"
    assert "available_at" not in display
    for unbound in ("2026-11-31", "2026-12-01", "2026-12-02"):
        source = {**mapping, "changed": display["changed"], "quote": {**mapping["quote"], "trade_date": unbound}}
        stale = _manager_display_stock(source, "US_MAPPING", date=date, cutoff=cutoff)
        assert stale["changed"] is None and stale["lane_decisions"]["US_MAPPING"][0]["changed"] is None
