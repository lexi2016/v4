from datetime import date, timedelta
from hashlib import sha256

import pytest

from v4_core.contracts.workbench import SAFETY_FLAGS
from v4_core.read_models import workbench_native as reader
from v4_core.runner.state import json_bytes
from v4_core.runner.workbench_original_chart import (
    ORIGINAL_ENGINE_SHA256, ORIGINAL_FORMULA_SHA256, chart_rows_sha256,
)


@pytest.mark.parametrize("defect", (
    None, "wrong_sha", "wrong_date", "wrong_engine", "wrong_prefix", "wrong_prices", "wrong_indicator_date",
    "bad_indicator_type", "unsafe", "unknown_member", "invalid_mark",
))
def test_original_display_requires_a_bound_full_viewport(tmp_path, monkeypatch, defect):
    header = {"source_date": "2026-12-07", "observation_date": "2026-12-08", "source_input_sha256": "1" * 64,
              "authority_panel": {"generation": "2" * 64, "input_sha256": "3" * 64, "sha256": "4" * 64},
              "selector_sha256": "5" * 64, "history_price_basis": "QFQ_ASOF_20261207",
              "history_volume_basis": "QFQ_EVENT_VOLUME", "schema": "v4.workbench_bound_original_display.v1",
              "formula_sha256": ORIGINAL_FORMULA_SHA256, "engine_sha256": ORIGINAL_ENGINE_SHA256}
    day, symbol = header["source_date"], "300015.SZ"
    end = date.fromisoformat(day)
    bars = [{"trade_date": (end - timedelta(days=index)).strftime("%Y%m%d"), "open": 8.5, "high": 9.2,
             "low": 8.4, "close": 9.05, "volume": 100.0} for index in reversed(range(120))]
    prefix = {"sha256": "a" * 64, "prefix_sha256": "b" * 64}
    authority = header["authority_panel"]
    record = {"trade_date": day, "input_sha256": header["source_input_sha256"], "payload": {
        **SAFETY_FLAGS, "authority_panel": authority, "observation_date": header["observation_date"],
        "history_price_basis": header["history_price_basis"], "history_volume_basis": header["history_volume_basis"],
        "source_refs": {"selector_close": {"sha256": header["selector_sha256"]}},
    }}
    chart = {"source_date": day, "input_sha256": record["input_sha256"], "symbol": symbol,
             "price_basis": header["history_price_basis"], "volume_basis": header["history_volume_basis"],
             "status": reader.PARTIAL_POSITIVE_QFQ, "d35c_coverage": {"status": "CANNOT_CONFIRM"},
             "truncation": {"prefix": prefix, "authority_panel": authority}, "rows": bars, **SAFETY_FLAGS}
    points = lambda value: [{"trade_date": bar["trade_date"], "y": value} for bar in bars]
    item = {"status": "READY", "source_kind": "DERIVED_BOUND_SELECTOR_PREFIX", "source_sha256": prefix["prefix_sha256"],
            "chart_rows_sha256": chart_rows_sha256(bars), "unresolved_conditions": 0, "unresolved_by_trade_date": {},
            "marks": [], "lines": {"白线": points("8.55"), "黄线": points("8.44")}}
    indicators = {name: points(value) for name, value in (("BBI", "8.6"), ("K", "60"), ("D", "50"), ("J", "80"))}
    member = {"prefix_file_sha256": prefix["sha256"], "prefix_sha256": prefix["prefix_sha256"],
              "original_item": item, "original_indicators": indicators}
    asset = {**header, **SAFETY_FLAGS, "members": {symbol: member}}
    if defect == "wrong_date":
        asset["source_date"] = "2026-12-04"
    elif defect == "wrong_engine":
        asset["engine_sha256"] = "f" * 64
    elif defect == "wrong_prefix":
        member["prefix_file_sha256"] = "f" * 64
    elif defect == "wrong_prices":
        item["chart_rows_sha256"] = "f" * 64
    elif defect == "wrong_indicator_date":
        indicators["BBI"][-1]["trade_date"] = "20261206"
    elif defect == "bad_indicator_type":
        indicators["J"][-1]["y"] = True
    elif defect == "unsafe":
        asset["buy_gate_updated"] = True
    elif defect == "unknown_member":
        asset["members"] = {"000001.SZ": member}
    elif defect == "invalid_mark":
        item["marks"] = [{"trade_date": "20261207", "id": 23}]
    raw = json_bytes(asset)
    digest = sha256(raw).hexdigest()
    monkeypatch.setattr(reader, "_native_daily_chart", lambda root, record, symbol, limit, binding=None, release_projections=None: {
        **chart, "rows": bars[-limit:],
    })
    path = tmp_path / "assets/original-display.json"
    path.parent.mkdir()
    path.write_bytes(raw)
    projections = reader.WorkbenchReleaseProjections(tmp_path, {
        "original_display": {"path": "assets/original-display.json", "sha256": digest},
    })
    if defect == "wrong_sha":
        path.write_bytes(raw + b"\n")
    result = reader.native_daily_chart(tmp_path, record, symbol, 60, release_projections=projections)
    baseline = {**chart, "rows": bars[-60:]}
    if defect is not None:
        assert result == baseline
        return
    assert result["rows"] == baseline["rows"] and result["d35c_coverage"]["status"] == "CANNOT_CONFIRM"
    assert result["original_marks"]["sidecar"]["sha256"] == digest
    assert result["original_marks"]["lines"]["白线"] == points("8.55")[-60:]
    projection = result["original_display"]
    assert projection["sha256"] == digest and projection["source_sha256"] == prefix["prefix_sha256"]
    assert projection["indicators"] == {name: values[-60:] for name, values in indicators.items()}
