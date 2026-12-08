from datetime import date, timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest

from v4_core.contracts.workbench import SAFETY_FLAGS
from v4_core.read_models import workbench_native as reader
from v4_core.runner.state import json_bytes


@pytest.mark.parametrize("defect", (
    None, "owner_only", "unregistered", "missing", "wrong_sha", "symlink", "wrong_date", "wrong_source", "wrong_authority", "wrong_selector",
    "false_safety", "no_symbol", "ineligible", "quote_mismatch", "wrong_reason", "bad_bar", "bad_safety",
))
def test_bound_close_chart_projection_remains_price_only(tmp_path, monkeypatch, defect):
    day, next_day, symbol = "2026-12-07", "2026-12-08", "300015.SZ"
    source = "4e2009341fee913bf9c2e946a18a800729fd34a89edc630c9d3fa07a3869b590"
    selector = "b8f78a4d0d57803801d6098e3c4bd5255a4e07b74dd85d3e549970f706e38900"
    panel = {"generation": "7a20cf5e2065fdb16c44275017a1d3b7a07850a52fe7d25b6d6d79a36a8b9c79",
             "input_sha256": "20c6196298b7c51455f2947b8950e8821136a3217da6dab579c0c2396357740e",
             "sha256": "e1983b31819fdc633d79543491868f31d3854726bb64c202a62ca883e7262e06"}
    row = {"symbol": symbol, "eligible_candidate": True, "source_close": 9.05, "amount_cny": 1408574848.0}
    end = date.fromisoformat(day)
    bars = [
        {"trade_date": (end - timedelta(days=offset)).isoformat(), "open": 8.5, "high": 9.2, "low": 8.4,
         "close": 9.05, "volume": 100.0, "amount_cny": 1408574848.0}
        for offset in reversed(range(120))
    ]
    member = {"rows": bars, "prefix_file_sha256": "a" * 64, "prefix_sha256": "b" * 64,
              "full_prefix_rows": 4131, "positive_suffix_rows": 3304, "last_nonpositive_date": "2013-04-03"}
    attachment = {
        "schema": "v4.workbench_bound_close_chart_projection.v1", "source_date": day, "observation_date": next_day,
        "source_input_sha256": source, "selector_sha256": selector, "authority_panel": dict(panel),
        "history_price_basis": "QFQ_ASOF_20261207", "history_volume_basis": "QFQ_EVENT_VOLUME",
        "members": {symbol: member}, **SAFETY_FLAGS,
    }
    record = {"trade_date": day, "input_sha256": source, "publication_id": "c" * 64, "payload": {
        **SAFETY_FLAGS, "observation_date": next_day, "authority_panel": panel, "rows": [row],
        "history_price_basis": attachment["history_price_basis"],
        "history_volume_basis": attachment["history_volume_basis"], "history_sha256": {},
        "d35c_coverage": {"symbols": {symbol: {"status": "READY", "groups": ["b23_entry"]}}},
        "source_refs": {"selector_close": {"sha256": selector}, "formula_evaluation": {"sha256": "d" * 64}},
        "close_reference": {symbol: {"price": 9.05, "amount_source": 1408574848.0}},
        "display_readiness": {"reasons_by_symbol": {symbol: {"daily_k": "WORKBENCH_CURRENT_AUTHORITY_PREFIX_UNBOUND"}}},
    }}
    if defect == "wrong_date":
        attachment["source_date"] = "2026-12-04"
    if defect == "wrong_source":
        attachment["source_input_sha256"] = "e" * 64
    if defect == "wrong_authority":
        attachment["authority_panel"]["generation"] = "e" * 64
    if defect == "wrong_selector":
        attachment["selector_sha256"] = "e" * 64
    if defect == "false_safety":
        attachment["orders_sent"] = True
    if defect == "bad_safety":
        attachment["buy_gate_updated"] = 0
    if defect == "no_symbol":
        attachment["members"] = {"000001.SZ": member}
    if defect == "ineligible":
        row["eligible_candidate"] = False
    if defect == "quote_mismatch":
        record["payload"]["close_reference"][symbol]["price"] = 9.06
    if defect == "wrong_reason":
        record["payload"]["display_readiness"]["reasons_by_symbol"][symbol]["daily_k"] = "OTHER_GAP"
    if defect == "bad_bar":
        bars[0]["open"] = False
    raw = json_bytes(attachment)
    digest = "0" * 64 if defect == "wrong_sha" else sha256(raw).hexdigest()
    asset = tmp_path / "assets" / "close.json"
    asset.parent.mkdir()
    registration = {"close_prices": {"path": "assets/close.json", "sha256": digest}}
    if defect == "symlink":
        other = tmp_path / "copy.json"
        other.write_bytes(raw)
        asset.symlink_to(other)
    elif defect != "missing":
        asset.write_bytes(raw)
    if defect in {"missing", "wrong_sha", "symlink"}:
        with pytest.raises(ValueError):
            reader.WorkbenchReleaseProjections(tmp_path, registration)
        return

    binding = None
    if defect == "owner_only":
        binding = SimpleNamespace(requested_owner_id=record["publication_id"], identity=lambda: {"revision_scope": "OWNER_ONLY"})
    if defect == "unregistered":
        monkeypatch.setattr(reader, "__file__", str(tmp_path / "workbench_native.py"))
        (tmp_path / "workbench-close-20261207-charts.json").write_bytes(raw)
    release = reader.WorkbenchReleaseProjections(tmp_path, registration if defect != "unregistered" else {})
    chart = reader.native_daily_chart(tmp_path, record, symbol, 60, binding, release)
    assert "original_marks" not in chart
    if defect is None:
        assert chart["status"] == reader.PARTIAL_POSITIVE_QFQ and "chart_only" not in chart
        assert chart["chart_source_sha256"] == digest
        assert chart["historical_PIT"] is False
        assert chart["truncation"]["prefix"]["sha256"] == member["prefix_file_sha256"]
        assert chart["truncation"]["positive_suffix_rows"] == 3304
        assert chart["d35c_coverage"]["status"] == "CANNOT_CONFIRM"
        assert chart["d35c_coverage"]["groups"] == ["b23_entry"]
        uncertain = {**chart, "d35c_coverage": {"status": "READY", "groups": ["b23_entry"]}}
        assert reader._bound_close_chart_projection(record, symbol, 60, uncertain, release)["d35c_coverage"]["status"] == "CANNOT_CONFIRM"
        assert len(chart["rows"]) == 60 and chart["rows"][-1]["trade_date"] == "20261207"
        assert chart["rows"][-1]["close"] == 9.05
    else:
        assert chart["status"] == "CANNOT_CONFIRM" and chart["rows"] == []
