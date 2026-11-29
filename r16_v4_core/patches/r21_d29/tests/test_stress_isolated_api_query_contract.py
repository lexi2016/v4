"""The isolated frontend's read adapters reject malformed queries without changing valid absence."""
from importlib.util import module_from_spec, spec_from_file_location
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from v4_core.decoupled.manager_history import ManagerHistory, create_manager_app


def overlay(name):
    patches = Path(__file__).resolve().parents[2]
    candidate = patches / "r21_pre_d30/candidate/content_projection" / f"{name}.py"
    spec = spec_from_file_location(f"content_projection.stress_{name}", candidate)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_isolated_read_query_errors_and_valid_absence(monkeypatch):
    raw_root = os.environ.get("V4_R21_OVERLAY_ROOT")
    if raw_root is None:
        pytest.skip("V4_R21_OVERLAY_ROOT must point to the frozen isolated r21 inputs")
    root = Path(raw_root).resolve(strict=True)
    monkeypatch.syspath_prepend(str(root))
    manager = TestClient(create_manager_app(ManagerHistory(
        root / "home/data/r21_pre_d30/manager",
        "7d8377756faf893239977a822143160065252d4302a4f25ff8e439f6d292d621",
    )))
    base = "/api/v4/manager-workbench"
    plan = base + "/days/20261127/recommendations/US_MAPPING"
    catalogue = base + "/mapping-catalog"
    for path in (base + "/history?date=20260230", base + "/history?date=yesterday",
                 catalogue + "?limit=-1", catalogue + "?limit=10000000",
                 plan + "?symbol=HK.MALFORMED", plan + "?offset=-1", plan + "?offset=10000000",
                 plan + "?limit=%ZZ"):
        assert manager.get(path).status_code == 400
    assert manager.get(plan + "?run_id=ffffffffffffffffffffffffffffffff&view=compact").status_code == 404
    assert manager.get(base + "/stocks/HK.99999?date=20261127&run_id=9fe394240e73400aabbc86823c89feab").status_code == 404
    assert manager.get(catalogue + "?limit=25&offset=400").status_code == 200
    assert manager.get(plan + "?limit=2&offset=100000").json()["data"]["stocks"] == []

    f10 = overlay("followup_f10_reads")
    f10_client = TestClient(f10.F10ReferenceReads(FastAPI()))
    path = "/api/v4/research/workbench/f10-reference/300685.SZ?asof="
    assert f10_client.get(path + "2026-02-31").status_code == 400
    future = f10_client.get(path + "2099-11-29")
    assert future.status_code == 200 and future.json()["status"] == "CANNOT_CONFIRM"

    wechat = overlay("wechat_reads")
    wechat_client = TestClient(wechat.WechatReads())
    assert wechat_client.get(wechat.WECHAT_PREFIX + "?date=20260231").status_code == 400
    assert wechat_client.get(wechat.WECHAT_PREFIX + "/" + "f" * 64).status_code == 404
    assert wechat_client.get(wechat.WECHAT_PREFIX + "?date=20261124&limit=1").status_code == 200
