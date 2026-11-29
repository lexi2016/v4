"""ACT-027 regressions for exact read contracts and two owner-bound A pools."""
from importlib.util import module_from_spec, spec_from_file_location
import json
import os
from pathlib import Path
import sqlite3

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from v4_core.api.routes_stage import build_stage_router
from v4_core.storage.db import date_variants

BASE = Path(__file__).resolve().parent.parent / "candidate/content_projection"
STAGE_IDS = ["STAGE_0925", "STAGE_0930_0935", "STAGE_0935_0940", "STAGE_0940_0945",
             "STAGE_0945_1030", "STAGE_1300_1315", "STAGE_1445_1500", "STAGE_1545_1555"]


class OwnerReadOnlyStore:
    def __init__(self, db):
        self.db = db

    def get_preselection_pools(self, day):
        dates = date_variants(day)
        where = ",".join("?" for _ in dates)
        with sqlite3.connect(self.db.as_uri() + "?mode=ro&immutable=1", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            rows = []
            for item in conn.execute(f"SELECT * FROM preselection_pools WHERE trade_date IN ({where})", dates):
                row = dict(item)
                row["payload"] = json.loads(row.pop("payload_json"))
                rows.append(row)
        return rows

    def get_stage_selections(self, *args, **kwargs):
        return []

    def get_slot_executions(self, *args, **kwargs):
        return []


@pytest.fixture
def frozen_root(monkeypatch):
    root = os.environ.get("V4_R21_OVERLAY_ROOT")
    if root is None:
        pytest.skip("requires verified isolated input root")
    path = Path(root).resolve(strict=True)
    monkeypatch.syspath_prepend(str(path))
    return path


def module_for(name):
    spec = spec_from_file_location(f"content_projection.act027_{name}", BASE / f"{name}.py")
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stages_have_all_canonical_definitions_and_default_batch(frozen_root):
    app = FastAPI()
    app.include_router(build_stage_router(OwnerReadOnlyStore(frozen_root / "home/data/v4_state.sqlite3")))
    client = TestClient(app)
    meta = client.get("/api/v4/meta/stages").json()
    assert meta["stages"] == STAGE_IDS == [d["stage_id"] for d in meta["definitions"]]
    assert [d["cutoff"] for d in meta["definitions"]] == [
        "09:25:05", "09:35:05", "09:40:05", "09:45:05", "10:30:00", "13:15:00", "15:00:00", "15:55:00"]
    default = client.get("/api/v4/workbench/stage-batch?date=20261127")
    assert default.status_code == 200
    assert default.json()["stage_ids"] == STAGE_IDS
    explicit = client.get("/api/v4/workbench/stage-batch?date=20261127&stages=STAGE_1445_1500,STAGE_0925")
    assert explicit.status_code == 200
    assert explicit.json()["stage_ids"] == ["STAGE_1445_1500", "STAGE_0925"]
    assert default.json()["natural_verified"] is False


@pytest.mark.parametrize("day,expected_main,expected_a,expected_total,expected_raw_a", [
    ("20261127", 22, 261, 389, 289), ("20261130", 297, 646, 815, 715),
])
def test_pool_pagination_preserves_owner_rows_and_merges_aliases(frozen_root, day, expected_main, expected_a,
                                                              expected_total, expected_raw_a):
    module = module_for("read_preselection")
    data = frozen_root / "home/data"
    store = OwnerReadOnlyStore(data / "v4_state.sqlite3")
    projection = module.BoundPreselection(store, data / "r21_preselection_proof.json")
    pages = [projection.requested(f"date={day}&limit=200&offset={offset}")
             for offset in range(0, expected_total, 200)]
    a_rows = [row for page in pages for row in page["a_all_pool_rows"]]
    main = [row for page in pages for row in page["unified_rows"]]
    source = [row for page in pages for row in page["a_source_only_rows"]]
    raw = [row for page in pages for row in page["rows"]]
    hk = [row for row in raw if row["market"] == "HK"]
    assert len(raw) == expected_total and len(hk) == 100
    assert len({module.a_identity(row) for row in a_rows}) == len(a_rows) == expected_a
    assert {module.a_identity(row) for row in main}.isdisjoint(module.a_identity(row) for row in source)
    assert len(main) == expected_main and len(source) == expected_a - expected_main
    assert pages[0]["market_totals"] == {"A": expected_a, "HK": 100}
    assert pages[0]["market_raw_totals"] == {"A": expected_raw_a, "HK": 100}
    assert len({(row["pool_name"], row["symbol"]) for row in raw}) == expected_total
    duplicate = next(row for row in a_rows if len(row["source_pool_refs"]) > 1)
    assert duplicate["source_pool_refs"][0]["pool_id"] == duplicate["pool_name"]
    for row in main:
        merged = next(a for a in a_rows if module.a_identity(a) == module.a_identity(row))
        assert (merged["pool_rank"], merged["pool_score"], merged["display_name"]) == (
            row["pool_rank"], row["pool_score"], row["display_name"])
    assert projection.requested(f"date={day}&limit=300&offset=0")["market_raw_totals"] == pages[0]["market_raw_totals"]


@pytest.mark.parametrize("day,status", [("20261127", "READY_WITH_DECLARED_GAPS"),
                                        ("20261125", "READY_WITH_DECLARED_GAPS"),
                                        ("20261124", "NOT_MATERIALIZED"), ("20261130", "NOT_MATERIALIZED")])
def test_daily_command_exact_validation_is_structural_and_keeps_origin_unproven(frozen_root, day, status):
    module = module_for("read_overlay")
    app = FastAPI()

    @app.get(module.DAY)
    def exact_day(archive_date: str):
        return {"schema_version": "v3_5.research_day_product.v1", "status": "NOT_MATERIALIZED",
                "endpoint_mode": "EXACT", "archive_date": archive_date, "requested_date": archive_date,
                "resolved_date": None, "write_policy": "read_only", "recommendation_status": "RESEARCH_ONLY",
                "RESEARCH_ONLY": True, **dict.fromkeys(module.SAFETY, False)}

    adapter = module.ContentProjection.__new__(module.ContentProjection)
    adapter.app = app
    data = frozen_root / "home/data/r21_research_archive"
    archive = data / f"day_{day}.json"
    original = {**json.loads(archive.read_bytes()), "endpoint_mode": "EXACT"} if archive.exists() else None
    adapter.research_response = lambda key, dates: original
    client = TestClient(adapter)
    response = client.get(f"{module.DAY}?archive_date={day}")
    body = response.json()
    assert response.status_code == 200 and body["status"] == status
    assert body["archive_date"] == body["requested_date"] == day
    assert body["resolved_date"] == (day if original else None)
    assert body["date_mode"] == body["endpoint_mode"] == "EXACT"
    assert body["timezone"] == "Asia/Shanghai"
    assert body["contract_id"] == "v3_5.research_day_product.v1"
    assert body["workflow_name"] == "V4_DAILY_RESEARCH_AUTHORITY_V1"
    assert body["pass_signal"] == "V4_DAILY_RESEARCH_AUTHORITY_PASS_V1"
    assert "execution_origin" not in body
    assert all(body[key] is False for key in module.SAFETY)
    expected_missing = set()
    for key in ("evidence_rows", "mention_pairs", "stock_rollups", "high_priority"):
        assert isinstance(body[key], list) and len(body[key]) >= 0
        if not original or not isinstance(original.get(key), list):
            assert body[key] == []
            expected_missing.add(key)
    assert isinstance(body["counts"], dict)
    assert isinstance(body["high_priority_status"], dict)
    assert "registry" in body["high_priority_status"]
    if original:
        assert all(body[key] == value for key, value in original.items() if key != "cannot_confirm")
        assert set(original.get("cannot_confirm", [])) <= set(body.get("cannot_confirm", []))
    assert expected_missing <= set(body.get("read_contract_delivery_gaps", []))
    assert {f"ISOLATED_EXACT_DAY_FIELD_NOT_DELIVERED:{key}" for key in expected_missing} <= set(body.get("cannot_confirm", []))
    assert module.exact_research_day({**body, "resolved_date": "20261120"}, day)["resolved_date"] == "20261120"
